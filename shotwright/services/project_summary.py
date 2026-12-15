"""首页摘要。列表与离线索引共用相同的分类和封面规则。"""

from pathlib import Path

from shotwright.core import languages
from shotwright.core.models import Project
from shotwright.core.store import ProjectStore
from shotwright.services import publish


def _origin(store: ProjectStore, p: Project) -> str:
    """任务来自创作还是剪辑。旧版剪辑页建的项目没有记 origin：有原声镜头、或识别过原片的算剪辑。"""
    if p.origin == "cut" or any(s.speech == "original" for s in p.shots):
        return "cut"
    transcripts = store.project_dir(p.id) / "cache" / "transcripts"
    if not p.subject and not p.idea and transcripts.is_dir() and any(transcripts.iterdir()):
        return "cut"
    return "create"


def cover_source(store: ProjectStore, project: Project, latest: dict | None) -> tuple[Path, str] | None:
    """封面取自哪个文件：最近的成片，没有成片时用第一个有画面的镜头。返回（文件, 缓存键）。"""
    if latest:
        video = store.project_dir(project.id) / "renders" / latest["render_id"] / "video.mp4"
        return video, f"r{latest['render_id']}"
    for shot in project.shots:
        visual = shot.visual
        asset = project.assets.get(visual.selected or "") if visual.mode != "color" else None
        if asset is not None and asset.kind in ("image", "video"):
            path = store.asset_path(project, asset.id)
            if path.is_file():
                return path, f"a{asset.id}"
    return None


def summarize(store: ProjectStore, p: Project) -> dict:
    latest = publish.latest_render(store, p.id)
    source = cover_source(store, p, latest)
    return {
        "id": p.id,
        "title": p.title or p.subject or "未命名项目",
        "shots": len(p.shots),
        "aspect": p.canvas.aspect,
        "language": languages.normalize(p.language),
        "group": p.group or p.id,
        "origin": _origin(store, p),
        "updated_at": p.updated_at,
        "created_at": p.created_at,
        # 最近一次成片：时长、生成时间，以及之后有没有再改过项目。
        "render": (
            {
                "id": latest["render_id"],
                "duration": latest.get("duration"),
                "created_at": latest["created_at"],
                "stale": latest.get("revision") != p.revision,
            }
            if latest
            else None
        ),
        # 剪辑任务还没生成镜头时，从任务列表回到剪辑页要用到原片的素材 id。
        "source_asset": next((a.id for a in p.assets.values() if a.kind in ("video", "audio")), None)
        if not p.shots
        else None,
        # 封面：最近的成片或第一个有画面的镜头；地址带上来源，换了来源浏览器会重新取。
        "cover": f"/api/v2/projects/{p.id}/cover?k={source[1]}" if source else None,
    }
