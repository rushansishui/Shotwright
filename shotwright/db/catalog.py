"""Synchronize pending changes before reading an indexed project list."""

import logging
import sqlite3
import threading
import time
from pathlib import Path

from shotwright.core.models import ASSET_FOLDERS
from shotwright.core.store import ProjectStore
from shotwright.services.project_summary import summarize

from . import resources
from .engine import database_path, reader, writer
from .index import insert_summary, rebuild, summaries

log = logging.getLogger(__name__)


def changed_projects(store: ProjectStore) -> set[str]:
    """Reconcile direct JSON imports, edits and removals without parsing unchanged projects."""
    with reader(store.root) as db:
        indexed = {
            pid: (mtime, size)
            for pid, mtime, size in db.execute(
                "SELECT project_id,mtime_ns,size FROM index_state JOIN project_search USING(project_id)"
            )
        }
    changed = set()
    for child in store.root.iterdir():
        if child.name.startswith(".") or not child.is_dir():
            continue
        path = child / "project.json"
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        if indexed.pop(child.name, None) != (stat.st_mtime_ns, stat.st_size):
            changed.add(child.name)
    return changed.union(indexed)


def refresh(store: ProjectStore, markers: list[Path], changed: set[str]):
    pending: dict[str, list[Path]] = {pid: [] for pid in changed}
    for marker in markers:
        pid, _, token = marker.name.rpartition(".")
        if pid and len(token) == 32 and token.isalnum() and marker.is_file():
            pending.setdefault(pid, []).append(marker)
    for pid, files in pending.items():
        path = store.project_dir(pid) / "project.json"
        try:
            stat = path.stat()
        except FileNotFoundError:
            stat = None
        if stat:
            if path.resolve() != path:
                raise ValueError("项目文件路径异常")
            project = store.load(pid)
            if project.id != pid:
                raise ValueError("项目 ID 与目录不匹配")
            item = summarize(store, project)
            details = resources.collect(store, project)
        with writer(store.root) as db:
            # Another process may have consumed these markers during the file read.
            if not all(f.exists() for f in files):
                raise RuntimeError("项目索引正在并发刷新")
            if stat:
                current = path.stat()
                if (current.st_mtime_ns, current.st_size) != (stat.st_mtime_ns, stat.st_size):
                    raise RuntimeError("项目在索引过程中已变更")
            elif path.exists():
                raise RuntimeError("项目在索引过程中已恢复")
            for table in ("project_index", "project_render_summary", "index_state"):
                db.execute(f"DELETE FROM {table} WHERE project_id=?", (pid,))
            if stat:
                insert_summary(db, item, project.revision, stat.st_mtime_ns, stat.st_size, time.time())
                resources.sync(db, pid, details, item["created_at"])
            else:
                db.execute("DELETE FROM project_assets WHERE project_id=?", (pid,))
                db.execute("UPDATE renders SET available=0 WHERE project_id=?", (pid,))
                db.execute(
                    "UPDATE projects SET lifecycle='missing' WHERE id=? AND lifecycle='active'", (pid,)
                )
            resources.cleanup(db)
        for marker in files:
            marker.unlink(missing_ok=True)


def media_stamp(directory: Path) -> tuple:
    """Check directory entries and render outputs without decoding media or project files."""

    def stamp(path):
        try:
            st = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        return st.st_mtime_ns, st.st_size

    assets = directory / "assets"
    renders = directory / "renders"
    entries = [stamp(directory), stamp(directory / "cache" / "transcripts"), stamp(assets), stamp(renders)]
    entries.extend(stamp(assets / name) for name in ASSET_FOLDERS)
    if renders.is_dir():
        for child in sorted(renders.iterdir()):
            if child.is_dir() and child.resolve().parent == renders:
                entries.extend((child.name, stamp(child / "render.json"), stamp(child / "video.mp4")))
    return tuple(entries)


class Catalog:
    def __init__(self, store: ProjectStore, mode: str):
        self.store = store
        self.mode = mode
        self.lock = threading.Lock()
        self.ready = False
        self.next_check = 0.0
        self.worker: threading.Thread | None = None
        self.watcher: threading.Thread | None = None
        self.scheduler: threading.Thread | None = None
        self.last_check = 0.0
        self.stopped = threading.Event()
        self.stamps = {}
        self.indexed_at = {}

    def start(self):
        if self.mode != "off":
            self.stopped.clear()
            if self.mode == "on" and database_path(self.store.root).is_file():
                try:
                    with reader(self.store.root) as db:
                        self.ready = bool(db.execute("SELECT 1 FROM project_index LIMIT 1").fetchone())
                    if self.ready:
                        self._changes()
                        self.next_check = time.monotonic() + 60
                except (sqlite3.Error, ValueError, OSError):
                    self.ready = False
            self.worker = threading.Thread(target=self._prepare, name="project-index", daemon=True)
            self.worker.start()
            self.watcher = threading.Thread(target=self._monitor, name="media-index", daemon=True)
            self.watcher.start()
            if self.mode == "on":
                self.scheduler = threading.Thread(target=self._schedule, name="backup-schedule", daemon=True)
                self.scheduler.start()

    def _prepare(self):
        try:
            warm = self.ready
            if warm:
                with reader(self.store.root) as db:
                    self.indexed_at = dict(db.execute("SELECT project_id,indexed_at FROM index_state"))
                changes = changed_projects(self.store)
                for pid in changes:
                    self.store.invalidate_summary(pid)
            self._observe_media()
            self.indexed_at = {}
            with self.lock:
                self._sync()
        except Exception:  # noqa: BLE001 - keep the file-backed list available
            log.warning("后台建立项目索引失败", exc_info=True)

    def _observe_media(self):
        current = {}
        for directory in self.store.root.iterdir():
            if self.stopped.is_set():
                return
            if directory.name.startswith(".") or not (directory / "project.json").is_file():
                continue
            pid = directory.name
            stamp = media_stamp(self.store.project_dir(pid))
            current[pid] = stamp
            since = self.indexed_at.get(pid)
            modified = since is not None and any(
                entry and entry[0] > since * 1e9 for entry in stamp if not isinstance(entry, str)
            )
            if modified or (pid in self.stamps and self.stamps[pid] != stamp):
                self.store.invalidate_summary(pid)
        self.stamps = current

    def _schedule(self):
        from .maintenance import tick

        while not self.stopped.is_set():
            try:
                self.last_check = time.time()
                tick(self)
            except Exception:
                log.warning("备份计划检查失败", exc_info=True)
            self.stopped.wait(60)

    def _monitor(self):
        while not self.stopped.wait(60):
            try:
                if self.worker and self.worker.is_alive():
                    continue
                if not self.ready:
                    with self.lock:
                        self._sync()
                self._observe_media()
            except Exception:
                log.warning("媒体目录核对失败", exc_info=True)

    def close(self):
        self.stopped.set()
        if self.worker:
            self.worker.join()
        if self.watcher:
            self.watcher.join()
        if self.scheduler:
            self.scheduler.join()

    def _changes(self):
        root = self.store.root
        changes = database_path(root).parent.parent / "changes"
        if changes.resolve() != changes:
            raise ValueError("索引目录路径异常")
        changes.mkdir(parents=True, exist_ok=True)
        return changes

    def _sync(self):
        root = self.store.root
        changes = self._changes()
        changed = set()
        if not self.ready or self.store.index_failed or not database_path(root).is_file():
            self.ready = False
            self.store.index_failed = False
            if rebuild(root)["errors"]:
                raise ValueError("部分项目无法建立索引")
            self.ready = True
        elif time.monotonic() >= self.next_check:
            changed = changed_projects(self.store)
        refresh(self.store, list(changes.iterdir()), changed)
        if time.monotonic() >= self.next_check:
            self.next_check = time.monotonic() + 60

    def page(self, origin, query, after, limit):
        if not self.ready and self.worker and self.worker.is_alive():
            return self._files(origin, query, after, limit)
        if self.mode != "off":
            try:
                with self.lock:
                    self._sync()
                with reader(self.store.root) as db:
                    db.execute("BEGIN")
                    total = db.execute(
                        "SELECT count(*) FROM project_index i JOIN projects p ON i.project_id=p.id WHERE i.origin=? AND p.lifecycle='active'",
                        (origin,),
                    ).fetchone()[0]
                    rows = list(summaries(db, origin=origin, query=query, after=after, limit=limit + 1))
                if self.mode == "on":
                    return total, rows
            except Exception:  # noqa: BLE001 - a derived index cannot prevent file access
                log.warning("项目索引不可用，使用文件列表", exc_info=True)
            else:
                files = self._files(origin, query, after, limit)
                if (total, rows) != files:
                    log.warning("项目索引与文件列表不一致")
                return files
        return self._files(origin, query, after, limit)

    def _files(self, origin, query, after, limit):
        rows = [summarize(self.store, p) for p in self.store.list()]
        rows = [row for row in rows if row["origin"] == origin]
        total = len(rows)
        rows = [
            r
            for r in rows
            if query in r["title"].lower()
            and (not after or (-r["updated_at"], r["id"]) > (-after[0], after[1]))
        ]
        return total, rows[: limit + 1]
