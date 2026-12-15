"""项目导出与导入：把整个项目（设置、镜头、素材）打成一个 zip，换台机器也能接着做。

打包内容：

    项目名.shotwright.zip
        project.json        项目状态
        meta.json           导出格式版本、项目标题、导出时间
        assets/<子目录>/…    素材文件（和项目目录里的结构一致）

不打包渲染缓存和成片：缓存可以删了重算，成片体积大且能重新渲染。导入时给项目换一个
新 id，重复导入会在库里创建独立项目。
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import time
import zipfile
import zlib
from pathlib import Path

from shotwright.core.ids import new_id
from shotwright.core.models import Project
from shotwright.core.store import ProjectStore

log = logging.getLogger("shotwright.archive")

FORMAT_VERSION = 1
"""导出包的格式版本；以后改结构时用来判断能不能导入。"""
MAX_ENTRIES = 10_000
MAX_EXPANDED_BYTES = 4 * 1024**3
MAX_JSON_BYTES = 16 * 1024**2
MANIFEST = "meta.json"
"""包里的说明文件。"""


def safe_name(text: str, fallback: str = "shotwright-project") -> str:
    """把标题变成安全的文件名：去掉路径分隔符和 Windows 不允许的字符。"""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", (text or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned or fallback)[:80]


def export_project(store: ProjectStore, project: Project, target: Path) -> Path:
    """把项目导出成 ``target``（zip）。返回实际写入的路径。"""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    directory = store.project_dir(project.id)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            MANIFEST,
            json.dumps(
                {
                    "format": FORMAT_VERSION,
                    "title": project.title,
                    "exported_at": time.time(),
                    "shots": len(project.shots),
                    "assets": len(project.assets),
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        archive.write(directory / "project.json", "project.json")
        assets_dir = directory / "assets"
        if assets_dir.is_dir():
            for path in sorted(assets_dir.rglob("*")):
                if path.is_file() and not path.name.startswith(".tmp"):
                    archive.write(path, str(Path("assets") / path.relative_to(assets_dir)))
    log.info("项目 %s 导出到 %s（%d 个素材）", project.id, target, len(project.assets))
    return target


class ArchiveError(ValueError):
    """项目包无效、超过导入上限或无法导入。"""


def read_manifest(source: Path) -> dict:
    """读导出包的说明；不是项目包时抛 :class:`ArchiveError`。"""
    try:
        with zipfile.ZipFile(source) as archive:
            names = set(archive.namelist())
            if "project.json" not in names:
                raise ArchiveError("这个文件里没有 project.json，不是镜匠导出的项目包")
            data = read_json_from(archive, MANIFEST) if MANIFEST in names else {}
    except zipfile.BadZipFile as exc:
        raise ArchiveError("不是有效的 zip 文件") from exc
    return data or {}


def read_json_from(archive: zipfile.ZipFile, name: str) -> dict | None:
    try:
        entry = archive.getinfo(name)
        if entry.file_size > MAX_JSON_BYTES:
            raise ArchiveError("项目包 JSON 超过大小上限")
        data = json.loads(archive.read(entry).decode("utf-8"))
    except (KeyError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def import_project(store: ProjectStore, source: Path, *, title: str | None = None) -> Project:
    """导入一个导出包，返回新项目（新 id）。

    解包完成后才将项目移入正式目录。
    """
    source = Path(source)
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise ArchiveError("项目包条目数超过上限")
            if sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES:
                raise ArchiveError("项目包解压后超过大小上限")
            if "project.json" not in archive.namelist():
                raise ArchiveError("这个文件里没有 project.json，不是镜匠导出的项目包")
            meta = read_json_from(archive, MANIFEST) or {}
            raw = read_json_from(archive, "project.json")
            if raw is None:
                raise ArchiveError("项目包里的 project.json 读不出来")
            # 换一个新 id，避免和已有项目撞。
            raw["id"] = new_id()
            raw["group"] = None
            raw["revision"] = 0
            raw["cost_credits"] = 0.0
            raw["created_at"] = raw["updated_at"] = time.time()
            try:
                project = Project.model_validate(raw)
            except ValueError as exc:
                raise ArchiveError(f"项目包里的项目数据有问题：{exc}") from exc
            for shot in project.shots:
                shot.visual.pending = None
                shot.status, shot.error = "draft", None
            if title and title.strip():
                project.title = title.strip()[:120]
            elif meta.get("title"):
                project.title = str(meta["title"])[:120] or project.title

            with tempfile.TemporaryDirectory(prefix=".import-", dir=store.root) as temp:
                staging = ProjectStore(temp)
                staging.create(project)
                assets = staging.assets_dir(project.id)
                restored = 0
                for entry in entries:
                    member = entry.filename
                    if not member.startswith("assets/") or entry.is_dir():
                        continue
                    relative = Path(member.removeprefix("assets/"))
                    if relative.anchor or ".." in relative.parts or ":" in str(relative):
                        continue
                    if not relative.name or relative.name.startswith(".tmp"):
                        continue
                    destination = assets / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(entry) as src, destination.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    restored += 1

                with store.lock(project.id):
                    target = store.project_dir(project.id)
                    if target.exists():
                        raise ArchiveError("导入项目 ID 已存在")
                    staging.project_dir(project.id).rename(target)
                    store.invalidate_summary(project.id)
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError) as exc:
        raise ArchiveError("不是有效的 zip 文件，或项目包无法解压") from exc
    except OSError as exc:
        raise ArchiveError("无法写入项目包素材，请检查文件名、磁盘空间和目录权限") from exc
    log.info("导入项目为 %s（%d 个素材文件）", project.id, restored)
    return store.load(project.id)


__all__ = ["ArchiveError", "export_project", "import_project", "read_manifest", "safe_name"]
