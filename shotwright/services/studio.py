"""E-commerce Studio: build a reviewable product-ad project from one simple form.

This is the first vertical slice of the commercial product.  It deliberately
reuses the existing SKU/product-master services instead of introducing a second
data model: the user supplies one product, one selling point and a CTA, and gets
back a normal Shotwright project that can be reviewed, edited and rendered in
the existing editor.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from shotwright.config import Settings
from shotwright.core import languages
from shotwright.core.models import Aspect, Project, VoiceSettings
from shotwright.core.store import ProjectStore, read_json, sha256_file, write_json
from shotwright.providers.base import LLMProvider, ProviderError
from shotwright.services import ad_variants, localize, product_ads, visuals
from shotwright.services import inspect as inspect_service
from shotwright.services.library import BrandPack, Library
from shotwright.services.local_runtime import vision_block_reason
from shotwright.services.storyboard import _extract_json

log = logging.getLogger("shotwright.studio")

PACK_ASPECTS: tuple[Aspect, ...] = ("9:16", "16:9")
STUDIO_MARKER = "studio.json"
STUDIO_PACK = "studio-pack.json"


def remember_master(store: ProjectStore, project_id: str) -> None:
    """Mark a project as a Studio master so it can be reopened later."""
    write_json(
        store.project_dir(project_id) / STUDIO_MARKER,
        {"schema": "shotwright-studio-package/1", "created_at": time.time()},
    )


def remember_master_error(store: ProjectStore, project_id: str, error: str) -> None:
    """Persist a failure to start the master render so reopening can report it."""
    path = store.project_dir(project_id) / STUDIO_MARKER
    marker = read_json(path) or {"schema": "shotwright-studio-package/1", "created_at": time.time()}
    marker["render_error"] = error
    write_json(path, marker)


def remember_pack(
    store: ProjectStore,
    project_id: str,
    result: dict,
    *,
    second_language: str,
    render_errors: dict[str, str] | None = None,
) -> None:
    """Persist the latest Studio variant batch pointer next to the master."""
    write_json(
        store.project_dir(project_id) / STUDIO_PACK,
        {
            "schema": "shotwright-studio-pack/1",
            "created_at": time.time(),
            "second_language": second_language,
            "pack": {**result, "render_errors": render_errors or {}},
        },
    )


def current_product_review(
    store: ProjectStore,
    project: Project,
    render_id: str,
) -> tuple[dict | None, str | None]:
    """Return the review bound to this project revision and video, plus its verified digest."""
    directory = store.render_dir(project.id, render_id)
    review = read_json(directory / "product-review.json")
    video = directory / "video.mp4"
    if not (
        review
        and review.get("render_id") == render_id
        and review.get("revision") == project.revision
        and video.is_file()
    ):
        return None, None
    video_sha256 = sha256_file(video)
    if review.get("video_sha256") != video_sha256:
        return None, None
    return review, video_sha256


def delivery_manifest(
    project: Project,
    *,
    render_id: str,
    review: dict,
    video_sha256: str,
) -> dict:
    """Build the same traceable delivery record for single exports and bundles."""
    if project.product_ad is None:
        raise ValueError("只有商品母版项目可以生成 Studio 交付清单")
    return {
        "schema": "shotwright-studio-delivery/1",
        "project_id": project.id,
        "render_id": render_id,
        "revision": project.revision,
        "video_sha256": video_sha256,
        "sku": project.product_ad.sku,
        "sku_revision": project.product_ad.sku_revision,
        "rights": project.product_ad.rights,
        "template": project.product_ad.template,
        "language": project.language,
        "aspect": project.canvas.aspect,
        "review": {
            "reviewer": review["reviewer"],
            "reviewed_at": review["reviewed_at"],
            "approved": review["approved"],
            "shots": review["shots"],
        },
        "generated_at": time.time(),
    }


class LocaleCopy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_name: str = Field(min_length=1, max_length=120)
    selling_points: list[str] = Field(min_length=2, max_length=2)
    cta: str = Field(min_length=1, max_length=120)

    @field_validator("product_name", "cta", mode="before")
    @classmethod
    def _clean_text(cls, value):
        return str(value).strip()

    @field_validator("selling_points", mode="before")
    @classmethod
    def _clean_points(cls, value):
        return [str(item).strip() for item in value]


class PackCopy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locales: dict[str, LocaleCopy]


class StudioBriefDraft(BaseModel):
    """Fields that can be safely extracted from a creator's free-form brief."""

    model_config = ConfigDict(extra="forbid")

    product_name: str = Field("", max_length=120)
    sku: str = Field("", max_length=64)
    selling_point: str = Field("", max_length=120)
    cta: str = Field("", max_length=120)
    price: str = Field("", max_length=40)
    brand_name: str = Field("", max_length=60)

    @field_validator("product_name", "sku", "selling_point", "cta", "price", "brand_name", mode="before")
    @classmethod
    def _clean_fields(cls, value):
        return str(value or "").strip()


AssetRole = Literal["primary", "detail", "background", "other"]


class AssetSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=1, le=8)
    role: AssetRole
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=200)


class AssetSuggestions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AssetSuggestion]


ASSET_PROMPT = """你是电商商品广告素材整理员。用户会上传若干图片，按顺序编号 1 到 {count}。请逐张根据画面判断它最适合放在一个商品广告的哪里：
- primary：最适合作为商品主图的高清主体图，商品完整清晰；
- detail：商品细节、另一角度、局部材质或包装补充图；
- background：适合作为场景背景/氛围图，不要求有商品主体；
- other：人物、Logo、文字截图、无关或画质不适合的素材。
只根据你实际看到的画面和顺序编号，不得根据文件名猜测；每张图必须且只能出现一次。只输出合法 JSON：
{{"items":[{{"index":1,"role":"primary","confidence":0.92,"reason":"简短中文原因"}}]}}
confidence 为 0 到 1；每项 reason 用简短中文。"""


def classify_asset_roles(settings: Settings, paths: list[Path]) -> list[AssetSuggestion]:
    """Use the configured vision model to suggest photo roles without changing files."""
    if not paths:
        raise ValueError("请先选择要识别的图片")
    if len(paths) > 8:
        raise ValueError("一次最多识别 8 张图片")
    llm = inspect_service.vision_llm(settings)
    if llm is None:
        raise ProviderError(
            vision_block_reason(settings) or "还没有配置看图模型，请先在服务设置里配置 vision_model"
        )
    try:
        reply = llm.see(ASSET_PROMPT.format(count=len(paths)), list(paths))  # type: ignore[union-attr]
    except ProviderError:
        raise
    except Exception as exc:  # noqa: BLE001 - report a useful provider error to the Studio UI
        raise ProviderError(f"看图模型识别素材失败：{exc}") from exc
    try:
        result = AssetSuggestions.model_validate(_extract_json(reply))
    except (ValueError, TypeError) as exc:
        raise ProviderError("看图模型返回的素材分类格式不正确，请重试") from exc
    expected = set(range(1, len(paths) + 1))
    actual = {item.index for item in result.items}
    if actual != expected or len(result.items) != len(paths):
        raise ProviderError("看图模型没有返回每张图片的唯一用途，请重试")
    return sorted(result.items, key=lambda item: item.index)


BRIEF_PROMPT = """你是电商广告制作助理。请从用户的一段诉求中只抽取已经明确写出的信息，缺失的字段返回空字符串，不得猜测、补全或编造。
输出 JSON，字段：product_name（商品名称）、sku（明确写出的 SKU/型号编号；没写为空）、selling_point（一个核心卖点，尽量保留原文）、cta（明确的行动引导；没写为空）、price（原样保留币种和数字；没写为空）、brand_name（明确写出的品牌；没写为空）。
不要输出任何解释或 Markdown。"""


def extract_studio_brief(llm: LLMProvider, brief: str) -> StudioBriefDraft:
    """Extract only explicitly stated fields from a short Studio brief."""
    text = brief.strip()
    if not text:
        raise ProviderError("请先写一句商品广告诉求")
    reply = llm.complete(
        [{"role": "system", "content": BRIEF_PROMPT}, {"role": "user", "content": text[:4000]}],
        json_mode=True,
    )
    try:
        return StudioBriefDraft.model_validate(_extract_json(reply))
    except (ValueError, TypeError) as exc:
        raise ProviderError("文字模型返回的诉求解析格式不正确，请重试") from exc


COPY_PROMPT = """你是商品广告本地化编辑。根据已批准的商品名、卖点、CTA 和价格，为每个目标语言生成广告包文案。

严格规则：
- 只能使用输入里的商品事实，不得新增参数、认证、功效、折扣、价格或品牌背书。
- 每个语言必须给出恰好两个 selling_points：第一个必须忠实于原卖点或其准确翻译；第二个必须是同一已批准事实的另一种表达/侧重点，不能虚构新事实。原语言的第一条卖点和 CTA 必须与输入完全一致。
- product_name 在原语言必须原样返回；其他语言只做自然翻译，不翻译或改写品牌专有名词。无法确定译名时保留原文。
- cta 要短、自然；价格由独立叠加层保留，不在此处输出，也不得改价或换算币种。
- 输出每个目标语言的 locales[语言代码]，全部使用目标语言的文字。只输出合法 JSON：
{"locales":{"zh-CN":{"product_name":"...","selling_points":["...","..."],"cta":"..."},"en-US":{"product_name":"...","selling_points":["...","..."],"cta":"..."}}}
"""


def suggest_pack_copy(
    llm: LLMProvider,
    project: Project,
    *,
    second_language: str,
) -> PackCopy:
    """Ask the configured LLM for two faithful copy angles in two languages.

    The source language's first selling point, CTA and product name are forced
    back to the already-approved master values.  All LLM text is still subject
    to per-variant human review before export.
    """
    if project.product_ad is None or len(project.shots) != 3:
        raise ValueError("商品母版不存在或结构不完整，无法生成变体包")
    source = languages.get(project.language).code
    target = languages.normalize(second_language)
    if target == source:
        raise ValueError("第二语言不能与商品母版的主语言相同")
    name, point, cta = (shot.text.strip() for shot in project.shots)
    price_texts = [
        overlay.text.strip()
        for overlay in project.overlays
        if overlay.enabled and overlay.text.strip() and overlay.text.strip() != cta
    ]
    lang_codes = [source, target]
    user = (
        f"原语言：{source}（{languages.get(source).prompt_name}）\n"
        f"目标语言：{source}、{target}（{languages.get(target).prompt_name}）\n"
        f"商品名：{name}\n已批准卖点：{point}\nCTA：{cta}\n"
        f"价格（仅保留，不翻译、不改价）：{'、'.join(price_texts) or '无'}"
    )
    reply = llm.complete(
        [{"role": "system", "content": COPY_PROMPT}, {"role": "user", "content": user}],
        json_mode=True,
    )
    try:
        copy = PackCopy.model_validate(_extract_json(reply))
    except (ValueError, TypeError) as exc:
        raise ProviderError("文字模型返回的变体文案格式不正确，请重试") from exc
    if set(copy.locales) != set(lang_codes):
        raise ProviderError("文字模型没有返回所需的两种语言文案")
    source_copy = copy.locales[source]
    # Never let the model "improve" already-approved source copy.
    source_copy.product_name = name
    source_copy.selling_points[0] = point
    source_copy.cta = cta
    for locale in copy.locales.values():
        if any(not item for item in locale.selling_points):
            raise ProviderError("文字模型返回了空的卖点表达")
    return copy


def pack_variants(
    project: Project,
    copy: PackCopy,
    *,
    second_language: str,
) -> ad_variants.AdVariants:
    """Compile the two copy angles × two languages × two aspects matrix."""
    if project.product_ad is None or len(project.shots) != 3:
        raise ValueError("商品母版不存在或结构不完整，无法生成变体包")
    source = languages.get(project.language).code
    target = languages.normalize(second_language)
    if set(copy.locales) != {source, target} or source == target:
        raise ValueError("变体文案语言与目标语言不一致")
    name_shot, _, cta_shot = project.shots
    original_cta = cta_shot.text.strip()
    cta_overlay_ids = {
        overlay.id for overlay in project.overlays if overlay.enabled and overlay.text.strip() == original_cta
    }
    text_overlays = {
        overlay.id: overlay.text for overlay in project.overlays if overlay.enabled and overlay.text.strip()
    }
    variants: list[ad_variants.AdVariant] = []
    for language in (source, target):
        locale = copy.locales[language]
        for angle in range(2):
            for aspect in PACK_ASPECTS:
                variants.append(
                    ad_variants.AdVariant(
                        title=f"{locale.product_name} · {language} · {aspect} · {angle + 1}",
                        language=language,
                        aspect=aspect,
                        shots={
                            name_shot.id: {"text": locale.product_name},
                            project.shots[1].id: {"text": locale.selling_points[angle]},
                            cta_shot.id: {"text": locale.cta},
                        },
                        overlays={
                            overlay_id: (locale.cta if overlay_id in cta_overlay_ids else original)
                            for overlay_id, original in text_overlays.items()
                        },
                    )
                )
    return ad_variants.AdVariants(variants=variants)


def _add_product_image(
    store: ProjectStore,
    project: Project,
    path: Path,
    filename: str,
    *,
    role: str,
) -> str:
    """Register an uploaded image for a product role and reject non-images."""
    asset = visuals.add_upload(store, project, path, filename=filename)
    if asset.kind != "image":
        raise ValueError(f"{role}必须是图片文件（PNG、JPG 或 WebP）")
    return asset.id


def create_product_package(
    store: ProjectStore,
    settings: Settings,
    library: Library,
    *,
    sku: str,
    name: str,
    rights: str,
    selling_point: str,
    cta: str,
    primary_path: Path,
    primary_name: str,
    detail_path: Path | None = None,
    detail_name: str = "",
    background_path: Path | None = None,
    background_name: str = "",
    price: str | None = None,
    brand_name: str = "",
    aspect: Aspect = "9:16",
    language: str = "zh-CN",
) -> Project:
    """Create one protected 3C product-master project from simple inputs.

    The created project uses the existing product-master contract: the primary
    and optional detail photos are bound to protected shots, the original
    pixels are rendered without AI redraw, and price/CTA are explicit overlays.
    If any step fails, the partially created project is removed.
    """
    code = languages.get(language).code
    provider = settings.default_provider("tts") or "edge"
    project = Project(
        title=name[:120],
        video_type="product_ad",
        language=code,
        voice=VoiceSettings(provider=provider),
    )
    project.canvas.aspect = aspect
    localize.apply_language(project, code)
    project = store.create(project)

    brand: BrandPack | None = None
    try:
        with store.lock(project.id):
            current = store.load(project.id)
            primary_id = _add_product_image(store, current, primary_path, primary_name, role="商品主图")
            asset_roles = {"primary": primary_id}
            detail_id: str | None = None
            if detail_path is not None:
                detail_id = _add_product_image(store, current, detail_path, detail_name, role="商品细节图")
                asset_roles["detail"] = detail_id
            background_id: str | None = None
            if background_path is not None:
                background_id = _add_product_image(
                    store, current, background_path, background_name, role="场景背景"
                )

            revision = product_ads.import_sku(
                library,
                store,
                current,
                product_ads.SkuImport(sku=sku, name=name, rights=rights, assets=asset_roles),
            )
            brand = library.save_brand(BrandPack(name=(brand_name.strip() or name)[:60]))
            product_ads.build_master(
                library,
                store,
                current,
                product_ads.ProductMaster(
                    sku=revision.sku,
                    revision=revision.revision,
                    brand_id=brand.id,
                    template=product_ads.TEMPLATE,
                    selling_point=selling_point,
                    cta=cta,
                    price=(price or "").strip() or None,
                    background=background_id,
                ),
            )
            current.video_type = "product_ad"
            saved = store.save(current)
        remember_master(store, saved.id)
        log.info(
            "E-commerce Studio 商品包已创建：project=%s sku=%s revision=%s protected_shots=%s",
            saved.id,
            sku,
            revision.revision,
            len(saved.product_ad.sources) if saved.product_ad else 0,
        )
        return saved
    except Exception:
        # A failed package must not leave a half-made project or brand behind.
        if brand is not None:
            try:
                library.delete_brand(brand.id)
            except OSError:
                log.warning("清理 Studio 临时品牌失败：%s", brand.id)
        try:
            store.delete(project.id)
        except OSError:
            log.warning("清理 Studio 半成品项目失败：%s", project.id)
        raise
