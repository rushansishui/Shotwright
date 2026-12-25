"""E-commerce Studio entry point: one product package with minimal inputs."""

from __future__ import annotations

import tempfile
import time
import zipfile
from pathlib import Path
from typing import Annotated, get_args

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from shotwright.api.context import MAX_UPLOAD, ApiContext
from shotwright.api.responses import temporary_file_response
from shotwright.api.uploads import save_upload
from shotwright.core import languages
from shotwright.core.models import Aspect
from shotwright.core.store import read_json
from shotwright.providers import registry
from shotwright.services import ad_variants, publish
from shotwright.services import studio as studio_service
from shotwright.services.library import Library

ASPECTS = get_args(Aspect)


class VariantPackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    second_language: str = "en-US"
    auto_render: bool = True


class StudioBriefRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brief: str = Field(min_length=2, max_length=4000)


def _upload_to(file: UploadFile | None, folder: Path, stem: str) -> tuple[Path, str] | None:
    """Copy an optional upload into a temporary file, keeping its extension."""
    if file is None or not file.filename:
        return None
    filename = Path(file.filename).name
    suffix = Path(filename).suffix.lower()[:8]
    target = folder / f"{stem}{suffix}"
    save_upload(
        file,
        target,
        max_bytes=MAX_UPLOAD,
        too_large=f"{filename} 超过 500MB",
        empty=f"{filename} 是空文件",
    )
    return target, filename


def register(api: APIRouter, ctx: ApiContext):
    store = ctx.store
    settings = ctx.settings
    _id = ctx.id

    @api.post("/studio/brief/parse")
    def parse_studio_brief(body: StudioBriefRequest):
        """Extract only explicitly stated form fields from a free-form brief."""
        llm = registry.create("llm", None, settings)
        return studio_service.extract_studio_brief(llm, body.brief).model_dump()  # type: ignore[arg-type]

    @api.post("/studio/assets/classify")
    def classify_studio_assets(files: list[UploadFile] = File(...)):
        """Suggest which uploaded photo should be primary/detail/background."""
        if len(files) > 8:
            raise HTTPException(422, "一次最多识别 8 张图片")
        with tempfile.TemporaryDirectory(prefix="shotwright-studio-assets-") as temp:
            folder = Path(temp)
            paths: list[Path] = []
            for index, file in enumerate(files, 1):
                if not file.filename:
                    raise HTTPException(422, "上传的图片缺少文件名")
                saved = _upload_to(file, folder, f"asset-{index}")
                assert saved is not None
                paths.append(saved[0])
            try:
                result = studio_service.classify_asset_roles(settings, paths)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        return {"items": [item.model_dump() for item in result]}

    @api.get("/studio/product-packages")
    def list_studio_packages(limit: int = 12):
        """Recent Studio masters, newest first; generated variants are excluded."""
        items = []
        for project in store.list():
            if len(items) >= max(1, min(limit, 50)):
                break
            marker = read_json(store.project_dir(project.id) / studio_service.STUDIO_MARKER)
            if not marker or project.product_ad is None:
                continue
            items.append(
                {
                    "id": project.id,
                    "title": project.title,
                    "language": project.language,
                    "aspect": project.canvas.aspect,
                    "sku": project.product_ad.sku,
                    "updated_at": project.updated_at,
                }
            )
        return {"items": items}

    @api.get("/studio/product-packages/{project_id}")
    def get_studio_package(project_id: str):
        """Reopen a saved Studio master with its latest render and variant batch."""
        pid = _id(project_id)
        project = store.load(pid)
        marker = read_json(store.project_dir(pid) / studio_service.STUDIO_MARKER)
        if not marker or project.product_ad is None:
            raise HTTPException(404, "找不到 Studio 商品母版")
        jobs = ctx.jobs.list(pid)
        latest_job = jobs[0] if jobs else None
        stored = read_json(store.project_dir(pid) / studio_service.STUDIO_PACK)
        pack = None
        if stored and stored.get("pack"):
            stored_pack = stored["pack"]
            variant_jobs = []
            for item in stored_pack.get("variants", []):
                variant_job = ctx.jobs.list(item["id"])
                if variant_job:
                    variant_jobs.append(variant_job[0].to_dict())
            pack = {
                **stored_pack,
                "jobs": variant_jobs,
                "render_errors": stored_pack.get("render_errors") or {},
                "second_language": stored.get("second_language"),
            }
        return {
            "project": project,
            "job": latest_job.to_dict() if latest_job else None,
            "render_error": "" if latest_job is not None else marker.get("render_error", ""),
            "pack": pack,
        }

    @api.post("/studio/product-packages", status_code=201)
    def create_product_package(
        name: Annotated[str, Form()] = "",
        sku: Annotated[str, Form()] = "",
        rights: Annotated[str, Form()] = "",
        selling_point: Annotated[str, Form()] = "",
        cta: Annotated[str, Form()] = "",
        price: Annotated[str, Form()] = "",
        brand_name: Annotated[str, Form()] = "",
        aspect: Annotated[str, Form()] = "9:16",
        language: Annotated[str, Form()] = "zh-CN",
        auto_render: Annotated[bool, Form()] = True,
        primary: Annotated[UploadFile, File()] = None,  # type: ignore[assignment]
        detail: Annotated[UploadFile | None, File()] = None,
        background: Annotated[UploadFile | None, File()] = None,
    ):
        """Create a protected 3C product-master project from simple inputs.

        Every uploaded picture is kept as a real project asset.  The response is
        a normal Shotwright project plus, when requested, the render job ID.
        The existing editor/review/render pipeline is the single source of truth.
        """
        values = {
            "name": name.strip(),
            "sku": sku.strip(),
            "rights": rights.strip(),
            "selling_point": selling_point.strip(),
            "cta": cta.strip(),
        }
        missing = [
            label
            for key, label in (
                ("name", "商品名称"),
                ("sku", "SKU 编号"),
                ("rights", "素材权属"),
                ("selling_point", "核心卖点"),
                ("cta", "CTA"),
            )
            if not values[key]
        ]
        if missing:
            raise HTTPException(422, "请填写：" + "、".join(missing))
        if aspect not in ASPECTS:
            raise HTTPException(422, "画幅只能是 9:16、16:9 或 1:1")
        if primary is None or not primary.filename:
            raise HTTPException(422, "请上传商品主图")

        library = Library(settings.storage_dir)
        with tempfile.TemporaryDirectory(prefix="shotwright-studio-") as temp:
            folder = Path(temp)
            try:
                primary_saved = _upload_to(primary, folder, "primary")
                detail_saved = _upload_to(detail, folder, "detail")
                background_saved = _upload_to(background, folder, "background")
                assert primary_saved is not None
                project = studio_service.create_product_package(
                    store,
                    settings,
                    library,
                    sku=values["sku"],
                    name=values["name"],
                    rights=values["rights"],
                    selling_point=values["selling_point"],
                    cta=values["cta"],
                    primary_path=primary_saved[0],
                    primary_name=primary_saved[1],
                    detail_path=detail_saved[0] if detail_saved else None,
                    detail_name=detail_saved[1] if detail_saved else "",
                    background_path=background_saved[0] if background_saved else None,
                    background_name=background_saved[1] if background_saved else "",
                    price=price.strip() or None,
                    brand_name=brand_name.strip(),
                    aspect=aspect,  # type: ignore[arg-type]
                    language=language,
                )
            except HTTPException:
                raise
            except (ValueError, KeyError, OSError) as exc:
                raise HTTPException(422, str(exc) or "无法创建商品包") from exc

        job = None
        render_error = ""
        if auto_render:
            try:
                job = ctx.jobs.submit(project.id, allow_paid=False, quality="final")
            except Exception as exc:  # noqa: BLE001 - the product was created; report render failure separately
                render_error = str(exc) or type(exc).__name__
        if render_error:
            studio_service.remember_master_error(store, project.id, render_error)
        return {
            "project": project,
            "job": job.to_dict() if job is not None else None,
            "render_error": render_error,
        }

    @api.post("/studio/product-packages/{project_id}/variants", status_code=201)
    def create_variant_pack(project_id: str, body: VariantPackRequest):
        """Generate 2 angles × 2 languages × 2 aspects from a Studio master.

        The text model supplies translations and a second wording of the same
        approved fact.  Existing ad-variant idempotency and independent project
        copies are reused; nothing is generated on the master itself.
        """
        pid = _id(project_id)
        master = store.load(pid)
        if master.product_ad is None:
            raise HTTPException(409, "请先用 E-commerce Studio 创建商品母版")
        llm = registry.create("llm", None, settings)
        target = languages.normalize(body.second_language)
        try:
            copy = studio_service.suggest_pack_copy(llm, master, second_language=target)  # type: ignore[arg-type]
            request = studio_service.pack_variants(master, copy, second_language=target)
            key = f"studio-pack:{master.id}:{master.revision}:{target}:{body.auto_render}"
            result = ad_variants.submit(store, master.id, request, key)
            studio_service.remember_pack(store, master.id, result, second_language=target)
        except ad_variants.BatchConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ad_variants.VariantError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

        jobs = []
        render_errors: dict[str, str] = {}
        if body.auto_render:
            for item in result["variants"]:
                try:
                    job = ctx.jobs.submit(
                        item["id"],
                        allow_paid=False,
                        quality="final",
                        idempotency_key=f"studio-pack-render:{item['id']}",
                    )
                    jobs.append(job.to_dict())
                except Exception as exc:  # noqa: BLE001 - keep the created variant list visible
                    render_errors[item["id"]] = str(exc) or type(exc).__name__
        if body.auto_render:
            studio_service.remember_pack(
                store,
                master.id,
                result,
                second_language=target,
                render_errors=render_errors,
            )
        return {**result, "jobs": jobs, "render_errors": render_errors}

    @api.get("/studio/product-packages/{project_id}/export.zip")
    def export_studio_bundle(project_id: str):
        """Export all eight approved variant renders as one sellable ad pack.

        Every variant must have a fresh human approval bound to its current
        render and project revision.  A single missing/stale/rejected approval
        blocks the whole bundle instead of shipping an incomplete package.
        """
        pid = _id(project_id)
        master = store.load(pid)
        stored = read_json(store.project_dir(pid) / studio_service.STUDIO_PACK)
        if not stored or not stored.get("pack") or not stored["pack"].get("variants"):
            raise HTTPException(404, "这个商品母版还没有可交付的变体批次")
        stored_pack = stored["pack"]
        ready = []
        blocked = []
        for index, item in enumerate(stored_pack["variants"], 1):
            variant_id = _id(item["id"])
            variant = store.load(variant_id)
            latest = publish.latest_render(store, variant.id)
            if latest is None:
                blocked.append(f"#{index} {variant.language}/{variant.canvas.aspect} 未渲染")
                continue
            render_id = latest["render_id"]
            directory = store.project_dir(variant.id) / "renders" / render_id
            review, video_sha = studio_service.current_product_review(store, variant, render_id)
            if review is None or video_sha is None or not review.get("approved"):
                blocked.append(f"#{index} {variant.language}/{variant.canvas.aspect} 未通过当前审核")
                continue
            ready.append((index, item, variant, latest, directory, review, video_sha))
        if blocked:
            raise HTTPException(409, "整套广告包还不能交付：" + "；".join(blocked))

        temp = Path(tempfile.mkdtemp(prefix="shotwright-studio-bundle-"))
        target = temp / f"shotwright-studio-pack-{master.id}.zip"
        pack_manifest = {
            "schema": "shotwright-studio-pack-delivery/1",
            "master_id": master.id,
            "master_revision": stored_pack.get("master_revision"),
            "batch_id": stored_pack.get("batch_id"),
            "generated_at": time.time(),
            "variants": [],
        }
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for index, _item, variant, latest, directory, review, video_sha in ready:
                label = f"{variant.language}-{str(variant.canvas.aspect).replace(':', 'x')}"
                folder = f"variants/{index:02d}-{label}"
                video = directory / "video.mp4"
                archive.write(video, f"{folder}/video.mp4")
                for name in ("subtitles.srt", "cost.json"):
                    path = directory / name
                    if path.is_file():
                        archive.write(path, f"{folder}/{name}")
                delivery = studio_service.delivery_manifest(
                    variant,
                    render_id=latest["render_id"],
                    review=review,
                    video_sha256=video_sha,
                )
                publish.write_json_member(archive, f"{folder}/delivery.json", delivery)
                publish_info = publish.plan_pack(
                    variant,
                    llm=None,
                    duration=float(latest.get("duration") or 0.0),
                ).to_dict()
                publish.write_json_member(archive, f"{folder}/publish.json", publish_info)
                pack_manifest["variants"].append(
                    {
                        "index": index,
                        "id": variant.id,
                        "title": variant.title,
                        "language": variant.language,
                        "aspect": variant.canvas.aspect,
                        "render_id": latest["render_id"],
                        "video_sha256": video_sha,
                        "folder": folder,
                        "reviewer": review["reviewer"],
                        "reviewed_at": review["reviewed_at"],
                    }
                )
            publish.write_json_member(archive, "delivery-pack.json", pack_manifest)
        return temporary_file_response(
            target,
            media_type="application/zip",
            filename=target.name,
        )
