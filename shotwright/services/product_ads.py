"""Reusable SKU revisions and the first offline product-display template."""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from shotwright.core.models import Overlay, ProductAdSnapshot, ProductSource, Project, ShotVisual, validate_id
from shotwright.core.store import ProjectStore, sha256_file, write_json
from shotwright.media.ffmpeg import MediaError, probe
from shotwright.services import storyboard
from shotwright.services.library import Library

TEMPLATE = "product-display-v1"
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Role = Literal["primary", "detail"]


class SkuImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    name: Text
    rights: Text
    assets: dict[Role, str]

    _safe_sku = field_validator("sku")(validate_id)


class SkuAsset(BaseModel):
    file: str
    sha256: str
    kind: Literal["video", "image"]
    width: int
    height: int
    duration: float | None


class SkuRevision(BaseModel):
    sku: str
    name: str
    rights: str
    revision: str
    assets: dict[Role, SkuAsset]


class ProductMaster(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    revision: str = Field(pattern=r"^[a-f0-9]{24}$")
    brand_id: str
    template: Literal["product-display-v1"] = TEMPLATE
    selling_point: Text
    cta: Text
    price: Text | None = None
    background: str | None = None

    _safe_ids = field_validator("sku", "brand_id")(validate_id)


class ProductBackground(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: str | None


def _revisions(library: Library, sku: str) -> Path:
    return library.root / "skus" / validate_id(sku)


def revisions(library: Library, sku: str) -> list[SkuRevision]:
    return [
        SkuRevision.model_validate_json(path.read_text(encoding="utf-8"))
        for path in sorted(_revisions(library, sku).glob("*.json"))
    ]


def import_sku(library: Library, store: ProjectStore, project: Project, request: SkuImport) -> SkuRevision:
    if "primary" not in request.assets:
        raise ValueError("必须指定商品主素材")
    sources = {}
    for role, asset_id in request.assets.items():
        asset = project.assets[asset_id]
        if asset.source != "upload" or asset.kind not in ("image", "video"):
            raise ValueError("SKU 素材必须是已上传的图片或视频")
        path = store.asset_path(project, asset.id)
        if not path.is_file() or sha256_file(path) != asset.sha256:
            raise ValueError(f"素材 {asset.id} 缺失或已被修改")
        try:
            info = probe(path)
        except MediaError as exc:
            raise ValueError(f"素材 {asset.id} 无法解码") from exc
        if not info.has_video or not info.width or not info.height:
            raise ValueError(f"素材 {asset.id} 没有有效画面")
        sources[role] = SkuAsset(
            file=library._add_file(path),
            sha256=asset.sha256,
            kind=asset.kind,
            width=info.width,
            height=info.height,
            duration=info.duration,
        )
    identity = [
        "sku-v1",
        request.sku,
        request.name,
        request.rights,
        {role: source.sha256 for role, source in sources.items()},
    ]
    revision = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    path = _revisions(library, request.sku) / f"{revision}.json"
    if path.is_file():
        return SkuRevision.model_validate_json(path.read_text(encoding="utf-8"))
    item = SkuRevision(
        sku=request.sku, name=request.name, rights=request.rights, revision=revision, assets=sources
    )
    write_json(path, item.model_dump(mode="json"))
    return item


def build_master(library: Library, store: ProjectStore, project: Project, request: ProductMaster) -> None:
    if project.shots or project.script or project.overlays or project.product_ad is not None:
        raise ValueError("请使用没有镜头的新项目创建商品母版")
    path = _revisions(library, request.sku) / f"{request.revision}.json"
    if not path.is_file():
        raise KeyError(request.revision)
    sku = SkuRevision.model_validate_json(path.read_text(encoding="utf-8"))
    brand = library.brand(request.brand_id)
    if brand is None:
        raise KeyError(request.brand_id)
    if brand.logo and library.file_path(brand.logo) is None:
        raise ValueError("品牌 Logo 文件缺失")
    project.title = sku.name
    project.video_type = "product_ad"
    project.script = [sku.name, request.selling_point, request.cta]
    project.shots = storyboard.plain_storyboard(project.script, title=sku.name).shots
    library.apply_brand(store, project, brand)
    project.look.grade = "natural"
    project.overlays = []
    if brand.logo:
        logo = store.add_asset(
            project, library.files / Path(brand.logo).name, kind="image", source="upload", folder="upload"
        )
        project.overlays.append(Overlay(image=logo.id, position="top", size=48))
    if request.price:
        project.overlays.append(Overlay(text=request.price, position="middle", size=48))
    project.overlays.append(Overlay(text=request.cta, position="bottom", size=48))

    bound = {}
    for shot, role in zip(project.shots[:2], ("primary", "detail"), strict=True):
        source = sku.assets.get(role, sku.assets["primary"])
        path = library.file_path(source.file)
        if path is None or sha256_file(path) != source.sha256:
            raise ValueError(f"SKU {sku.sku} 的 {role} 素材缺失或已被修改")
        asset = store.add_asset(
            project,
            path,
            kind=source.kind,
            source="upload",
            folder="upload",
            width=source.width,
            height=source.height,
            duration=source.duration,
        )
        shot.role = "product" if role == "primary" else "demo"
        shot.visual = ShotVisual(
            mode="upload", selected=asset.id, candidates=[asset.id], fit="contain", locked=True
        )
        bound[shot.id] = ProductSource(asset_id=asset.id, sha256=asset.sha256)
    project.shots[-1].role = "cta"
    background = product_background(project, request.background)
    if any(source.asset_id == background for source in bound.values()):
        raise ValueError("商品原素材不能用作场景背景")
    project.product_ad = ProductAdSnapshot(
        sku=sku.sku,
        sku_revision=sku.revision,
        rights=sku.rights,
        template=request.template,
        brand=brand.to_dict(),
        sources=bound,
        background=background,
    )


def product_background(project: Project, asset_id: str | None) -> str | None:
    """Select an image already present in the project as the approved scene."""
    if asset_id is not None:
        asset_id = validate_id(asset_id)
        if asset_id not in project.assets or project.assets[asset_id].kind != "image":
            raise ValueError("请选择项目中已审核的场景图片")
        if project.product_ad and any(
            source.asset_id == asset_id for source in project.product_ad.sources.values()
        ):
            raise ValueError("商品原素材不能用作场景背景")
    return asset_id
