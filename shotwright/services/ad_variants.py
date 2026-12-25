"""Create independently editable ad variants from an approved master."""

import hashlib
import json
import re
import shutil
import sqlite3
from functools import partial
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from shotwright.core import languages
from shotwright.core.ids import new_id
from shotwright.core.models import Aspect, Project, VoiceSettings
from shotwright.core.store import ProjectStore, write_json
from shotwright.services import localize
from shotwright.services.duplicate import duplicate_project


class ShotCopy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(None, max_length=2000)
    title: str | None = Field(None, max_length=60)


class AdVariant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    language: str | None = None
    aspect: Aspect | None = None
    shots: dict[str, ShotCopy] = Field(default_factory=dict)
    overlays: dict[str, Annotated[str, StringConstraints(max_length=200)]] = Field(default_factory=dict)
    headline: str | None = Field(None, max_length=80)
    intro_title: str | None = Field(None, max_length=80)
    intro_subtitle: str | None = Field(None, max_length=80)
    voice: VoiceSettings | None = None
    budget: float | None = Field(None, ge=0, le=1_000_000)


class AdVariants(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variants: list[AdVariant] = Field(min_length=1, max_length=20)


class VariantError(ValueError):
    pass


def _validate(project: Project, spec: AdVariant) -> None:
    if spec.language is not None and spec.language not in languages.LANGUAGES:
        raise VariantError(f"Unsupported language: {spec.language}")
    unknown = (spec.shots.keys() - {shot.id for shot in project.shots}) | (
        spec.overlays.keys() - {overlay.id for overlay in project.overlays}
    )
    if unknown:
        raise VariantError(f"Unknown shot or overlay IDs: {', '.join(sorted(unknown))}")
    if spec.language is None or spec.language == languages.normalize(project.language):
        return
    missing = []
    for shot in project.shots:
        patch = spec.shots.get(shot.id, ShotCopy())
        if (shot.text or shot.speech == "original") and patch.text is None:
            missing.append(f"shots.{shot.id}.text")
        if shot.title and patch.title is None:
            missing.append(f"shots.{shot.id}.title")
    missing.extend(
        f"overlays.{overlay.id}"
        for overlay in project.overlays
        if overlay.enabled and overlay.text and overlay.id not in spec.overlays
    )
    headline, intro = project.titles.headline, project.titles.intro
    if headline.enabled and headline.text and spec.headline is None:
        missing.append("headline")
    if intro.enabled:
        if intro.text and spec.intro_title is None:
            missing.append("intro_title")
        if intro.subtitle and spec.intro_subtitle is None:
            missing.append("intro_subtitle")
    if missing:
        raise VariantError(f"{spec.title}: missing localized copy for {', '.join(missing)}")


def _apply(spec: AdVariant, project: Project) -> None:
    if spec.language and spec.language != languages.normalize(project.language):
        localize.apply_language(project, spec.language)
        project.pronunciations = []
        project.titles.candidates = []
    if spec.aspect is not None:
        project.canvas.aspect = spec.aspect
    if spec.voice is not None:
        project.voice = spec.voice.model_copy(deep=True)
        for shot in project.shots:
            shot.voice = None
    if "budget" in spec.model_fields_set:
        project.budget = spec.budget
    for shot in project.shots:
        for take in shot.visual.takes:
            take.cost = 0
        patch = spec.shots.get(shot.id)
        if patch is None:
            continue
        if patch.title is not None:
            shot.title = patch.title
        if patch.text is not None:
            shot.text = patch.text
            if shot.speech == "original":
                shot.speech = "tts"
                shot.visual.source_volume = 0.0
    for overlay in project.overlays:
        if overlay.id in spec.overlays:
            overlay.text = spec.overlays[overlay.id]
    if spec.headline is not None:
        project.titles.headline.text = spec.headline
    if spec.intro_title is not None:
        project.titles.intro.text = spec.intro_title
    if spec.intro_subtitle is not None:
        project.titles.intro.subtitle = spec.intro_subtitle


def create_variants(store: ProjectStore, project_id: str, request: AdVariants) -> list[Project]:
    with store.lock(project_id):
        project = store.load(project_id)
        if project.video_type != "product_ad" or not project.shots:
            raise VariantError("The master must be a product ad with at least one shot")
        for spec in request.variants:
            _validate(project, spec)
        created = []
        try:
            for spec in request.variants:
                created.append(
                    duplicate_project(store, project, title=spec.title, prepare=partial(_apply, spec))
                )
        except (OSError, ValueError):
            for variant in created:
                store.delete(variant.id)
            raise
        return created


class BatchConflict(VariantError):
    pass


def submit(
    store: ProjectStore, project_id: str, request: AdVariants, idempotency_key: str | None = None
) -> dict:
    if idempotency_key is None:
        return result(create_variants(store, project_id, request))
    if not re.fullmatch(r"[!-~]{1,128}", idempotency_key):
        raise VariantError("Idempotency-Key 必须为 1–128 个可见 ASCII 字符")
    with store.lock(project_id):
        store.load(project_id)
        directory = store.project_dir(project_id) / "ad-batches"
        directory.mkdir(exist_ok=True)
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest()
        receipt = directory / f"{key_hash}.json"
        payload = request.model_dump(mode="json", exclude_unset=True)
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        # Serialize API and CLI writers. The receipt reserves copy IDs before any files are copied.
        connection = sqlite3.connect(directory / "writer.sqlite3", timeout=60)
        try:
            connection.execute("BEGIN IMMEDIATE")
            project = store.load(project_id)
            if receipt.is_file():
                record = json.loads(receipt.read_text(encoding="utf-8"))
                if record["request"] != digest:
                    raise BatchConflict("同一个 Idempotency-Key 已用于另一份变体请求")
                if record.get("response") is not None:
                    return record["response"]
                if record["master_revision"] != project.revision:
                    raise BatchConflict("母版已修改，无法恢复旧批次；请核对现有变体后用新键提交")
            else:
                if project.video_type != "product_ad" or not project.shots:
                    raise VariantError("The master must be a product ad with at least one shot")
                for spec in request.variants:
                    _validate(project, spec)
                record = {
                    "batch_id": new_id(),
                    "request": digest,
                    "master_revision": project.revision,
                    "projects": [new_id() for _ in request.variants],
                    "variants": [],
                }
                write_json(receipt, record)

            for index, (copy_id, spec) in enumerate(zip(record["projects"], request.variants, strict=True)):
                if index < len(record["variants"]):
                    continue
                if store.exists(copy_id):
                    copy = store.load(copy_id)
                else:
                    partial_dir = store.project_dir(copy_id)
                    if partial_dir.exists():
                        shutil.rmtree(partial_dir)
                    copy = duplicate_project(
                        store, project, title=spec.title, prepare=partial(_apply, spec), copy_id=copy_id
                    )
                record["variants"].extend(result([copy])["variants"])
                write_json(receipt, record)

            response = {
                "batch_id": record["batch_id"],
                "master_revision": record["master_revision"],
                "variants": record["variants"],
            }
            record["response"] = response
            write_json(receipt, record)
            return response
        finally:
            connection.close()


def result(projects: list[Project]) -> dict:
    return {
        "variants": [
            {
                "id": project.id,
                "title": project.title,
                "language": project.language,
                "aspect": project.canvas.aspect,
                "budget": project.budget,
            }
            for project in projects
        ]
    }
