"""项目存储：每个项目一个目录。

    <root>/<project_id>/
        project.json        项目状态（原子写入）
        assets/             素材，按来源分子目录，文件名为 <sha256 前 16 位><扩展名>，自动去重
            ai-video/       AI 生成的视频（Seedance 等）
            ai-image/       AI 生成的图片（Seedream 等）
            stock/          素材库下载（Pixabay、Pexels）
            upload/         用户上传的画面和音频
            other/          其他来源
        cache/              渲染缓存，按指纹命名，可随时删除
        renders/<id>/       每次渲染的产出

所有路径都通过 :meth:`ProjectStore.project_dir` 和 :meth:`asset_path` 解析，
并校验结果仍在项目目录内。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from filelock import FileLock

from shotwright.core.models import ASSET_FOLDERS, Asset, AssetFolder, AssetKind, Project, validate_id


class RevisionConflict(ValueError):
    pass


class ProjectNotFound(KeyError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


ATOMIC_REPLACE_ATTEMPTS = 6
"""``os.replace`` 的重试次数。

Windows 上只要有别的线程正打开着 ``project.json``（Python 的 ``open`` 不带
``FILE_SHARE_DELETE``），替换就会抛 ``WinError 5``。读文件的时刻都很短，退避重试
基本一次就能过；重试完还失败才把错误抛给调用方。
"""


def _replace_with_retry(temp: str, path: Path) -> None:
    for attempt in range(ATOMIC_REPLACE_ATTEMPTS):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            # 只在 Windows 上会因为别的线程在读而失败；最后一次不再等待，把错误抛出去。
            if attempt == ATOMIC_REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.01 * (attempt + 1))


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


class ProjectStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, FileLock] = {}
        self._locks_guard = threading.Lock()
        self.index_failed = False

    # ---- 路径 ---------------------------------------------------------------

    def project_dir(self, project_id: str) -> Path:
        path = (self.root / validate_id(project_id)).resolve()
        if path.parent != self.root:
            raise ValueError("项目路径越界")
        return path

    def _inside(self, project_id: str, *parts: str) -> Path:
        base = self.project_dir(project_id)
        path = base.joinpath(*parts).resolve()
        if base != path and base not in path.parents:
            raise ValueError("路径越界")
        return path

    def assets_dir(self, project_id: str) -> Path:
        return self._inside(project_id, "assets")

    def cache_dir(self, project_id: str, kind: str) -> Path:
        path = self._inside(project_id, "cache", validate_id(kind))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def render_dir(self, project_id: str, render_id: str) -> Path:
        path = self._inside(project_id, "renders", validate_id(render_id))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def asset_path(self, project: Project, asset_id: str) -> Path:
        asset = project.assets[validate_id(asset_id)]
        if asset.folder:
            return self._inside(project.id, "assets", asset.folder, asset.filename)
        legacy = self._inside(project.id, "assets", asset.filename)
        if not legacy.exists():
            # 旧项目整理到一半（文件已移动、project.json 还没保存）时，到子目录里找。
            for folder in ASSET_FOLDERS:
                moved = self._inside(project.id, "assets", folder, asset.filename)
                if moved.exists():
                    return moved
        return legacy

    def organize_assets(self, project: Project, folder_of: Callable[[Asset], AssetFolder]) -> bool:
        """把旧项目直接放在 ``assets/`` 下的素材移到按来源划分的子目录。

        先移动文件再保存项目；中途中断时 :meth:`asset_path` 仍能找到文件，下次继续整理。
        返回是否有改动（有改动时已保存项目）。
        """
        with self.lock(project.id):
            changed = False
            for asset in project.assets.values():
                if asset.folder:
                    continue
                folder = folder_of(asset)
                src = self._inside(project.id, "assets", asset.filename)
                dst = self._inside(project.id, "assets", folder, asset.filename)
                if src.is_file() and not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(src, dst)
                if dst.is_file():
                    asset.folder = folder  # type: ignore[assignment]
                    changed = True
            if changed:
                self.save(project)
            return changed

    def lock(self, project_id: str) -> FileLock:
        # Keep locks outside project directories so deletion and staged imports work on Windows.
        validate_id(project_id)
        with self._locks_guard:
            if project_id not in self._locks:
                path = self.root / ".locks" / f"{project_id}.lock"
                if path.resolve() != path:
                    raise ValueError("项目锁路径越界")
                self._locks[project_id] = FileLock(path, timeout=15, is_singleton=True)
            return self._locks[project_id]

    # ---- 项目 ---------------------------------------------------------------

    def exists(self, project_id: str) -> bool:
        return (self.project_dir(project_id) / "project.json").is_file()

    def _check_writable(self, pid: str) -> None:
        trash = self.root / ".trash"
        if any((trash / (pid + suffix)).exists() for suffix in ("", ".purge", ".purged")):
            raise ProjectNotFound(pid)

    def create(self, project: Project) -> Project:
        with self.lock(project.id):
            self._check_writable(project.id)
            directory = self.project_dir(project.id)
            if (directory / "project.json").exists():
                raise FileExistsError(project.id)
            assets = directory / "assets"
            created = not directory.exists()
            made_assets = not assets.exists()
            try:
                assets.mkdir(parents=True, exist_ok=True)
                return self._write_project(project)
            except Exception:
                # Never remove pre-existing files, including staged assets.
                for path, made in ((assets, made_assets), (directory, created)):
                    if made:
                        try:
                            path.rmdir()
                        except OSError:
                            pass
                raise

    def load(self, project_id: str) -> Project:
        path = self.project_dir(project_id) / "project.json"
        if not path.is_file():
            raise ProjectNotFound(project_id)
        project = Project.model_validate_json(path.read_text(encoding="utf-8"))
        # Older files without timestamps must retain a stable position across reads.
        if "updated_at" not in project.model_fields_set:
            project.updated_at = path.stat().st_mtime
        if "created_at" not in project.model_fields_set:
            project.created_at = project.updated_at
        return project

    def save(self, project: Project) -> Project:
        with self.lock(project.id):
            self._check_writable(project.id)
            if self.exists(project.id):
                if self.load(project.id).revision != project.revision:
                    raise RevisionConflict(project.id)
            elif project.revision:
                raise ProjectNotFound(project.id)
            else:
                # Compatibility for callers saving a new revision-zero object.
                return self.create(project)
            return self._write_project(project)

    def _write_project(self, project: Project) -> Project:
        updated = project.model_copy(update={"revision": project.revision + 1, "updated_at": time.time()})
        atomic_write_text(self.project_dir(project.id) / "project.json", updated.model_dump_json(indent=2))
        project.revision, project.updated_at = updated.revision, updated.updated_at
        self.invalidate_summary(project.id)
        return project

    def invalidate_summary(self, project_id: str) -> None:
        """独立标记让 CLI 和其他进程的修改在下次列表查询时可见。"""
        try:
            changes = self.root / ".shotwright" / "changes"
            if changes.is_dir() and changes.resolve() == changes:
                (changes / f"{validate_id(project_id)}.{uuid.uuid4().hex}").touch(exist_ok=False)
        except OSError:
            self.index_failed = True
            logging.getLogger(__name__).warning("无法登记项目索引变化", exc_info=True)

    def list(self) -> list[Project]:
        projects = []
        for child in sorted(self.root.iterdir()):
            if (child / "project.json").is_file():
                try:
                    projects.append(self.load(child.name))
                except (ValueError, OSError):
                    continue
        projects.sort(key=lambda item: item.updated_at, reverse=True)
        return projects

    def delete(self, project_id: str) -> None:
        with self.lock(project_id):
            directory = self.project_dir(project_id)
            if not (directory / "project.json").is_file():
                raise ProjectNotFound(project_id)
            shutil.rmtree(directory)
            self.invalidate_summary(project_id)

    # ---- 素材 ---------------------------------------------------------------

    def add_asset(
        self,
        project: Project,
        source_file: Path,
        *,
        kind: AssetKind,
        source: str,
        suffix: str | None = None,
        width: int | None = None,
        height: int | None = None,
        duration: float | None = None,
        meta: dict[str, str] | None = None,
        move: bool = False,
        folder: AssetFolder = "other",
    ) -> Asset:
        """把文件放进项目素材目录并登记到 ``project.assets``。

        内容相同（SHA-256 相同）的文件只存一份，返回已有的素材记录。
        调用方负责随后 :meth:`save` 项目。
        """
        source_file = Path(source_file)
        digest = sha256_file(source_file)
        asset_id = digest[:16]
        if asset_id in project.assets:
            if move:
                source_file.unlink(missing_ok=True)
            return project.assets[asset_id]
        ext = (suffix or source_file.suffix or "").lower()
        if ext and (not ext.startswith(".") or len(ext) > 8 or not ext[1:].isalnum()):
            raise ValueError(f"不支持的扩展名：{ext}")
        filename = f"{asset_id}{ext}"
        target = self._inside(project.id, "assets", folder, filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        if move:
            shutil.move(str(source_file), target)
        else:
            shutil.copyfile(source_file, target)
        asset = Asset(
            id=asset_id,
            kind=kind,
            source=source,
            filename=filename,
            folder=folder,
            sha256=digest,
            width=width,
            height=height,
            duration=duration,
            meta=meta or {},
        )
        project.assets[asset_id] = asset
        return asset


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(path: Path, value: object) -> None:
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2))
