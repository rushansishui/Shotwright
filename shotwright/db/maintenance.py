"""Opt-in local backup schedule and read-only workspace checks."""

import logging
import os
import shutil
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

from filelock import FileLock, Timeout
from pydantic import BaseModel, Field

from shotwright.core.store import atomic_write_text

from . import workspace_backup as backups
from .engine import HEAD, check_workspace, database_path, maintenance_lock, reader, writer
from .index import backup_database, check, rebuild, require_idle

log = logging.getLogger(__name__)


class Policy(BaseModel):
    enabled: bool = False
    hours: int = Field(24, ge=1, le=720)
    keep: int = Field(3, ge=1, le=30)


class Schedule(Policy):
    last: float = 0
    retry: float = 0
    pending_mirror: str = ""
    error: str = ""


def location(root):
    return backups.safe(database_path(root).parent / "schedule.json")


def read(root):
    path = location(root)
    return Schedule.model_validate_json(path.read_bytes()) if path.is_file() else Schedule()


def configure(root, policy):
    with FileLock(location(root).with_suffix(".lock"), timeout=0):
        state = read(root)
        updated = Schedule(
            **policy.model_dump(),
            last=state.last,
            pending_mirror=state.pending_mirror,
            retry=state.retry if state.pending_mirror else 0,
        )
        atomic_write_text(location(root), updated.model_dump_json())
        return updated


def sync(catalog):
    with catalog.lock:
        catalog.next_check = 0
        catalog._sync()


def rotate(root, keep):
    base = backups.container(root)
    with FileLock(base / "backup.lock", timeout=0):
        _rotate(root, base, keep)


def _rotate(root, base, keep):
    with reader(root) as db:
        identity = db.execute("SELECT workspace_id FROM workspace_meta").fetchone()[0]
    # Migrated copies and old manifests without a recorded identity are never pruned.
    items = [
        item
        for item in backups.manifests(root)
        if item.get("automatic") and item.get("source_id") == identity
    ]
    for item in items[keep:]:
        key = item["id"]
        if uuid.UUID(hex=key).hex != key:
            raise ValueError("备份编号异常")
        folder = backups.safe(base / key)
        meta = backups.read_manifest(folder)
        if meta.get("automatic") is not True or meta.get("source_id") != identity:
            continue
        # Leave unexpected files and manually modified backup folders alone.
        actual = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if backups.safe(p).is_file()}
        if actual != set(meta["hashes"]) | {"manifest.json"}:
            continue
        retired = base / (".expired-" + key)
        folder.rename(retired)
        shutil.rmtree(retired)


def tick(catalog):
    root = catalog.store.root
    if catalog.mode != "on" or not location(root).is_file():
        return
    try:
        with FileLock(location(root).with_suffix(".lock"), timeout=0):
            state = read(root)
            now = time.time()
            if (
                not state.enabled
                or now < state.retry
                or (not state.pending_mirror and now < state.last + state.hours * 3600)
            ):
                return
            try:
                if (
                    state.pending_mirror
                    and now < state.last + state.hours * 3600
                    and (target := os.getenv("SHOTWRIGHT_BACKUP_MIRROR"))
                ):
                    mirror(root, state.pending_mirror, Path(target))
                    state.pending_mirror = ""
                    state.error = ""
                    state.retry = 0
                    rotate(root, state.keep)
                    atomic_write_text(location(root), state.model_dump_json())
                    return
                sync(catalog)
                meta = backups.create(root, automatic=True)
                state.last = meta["created"]
                target = os.getenv("SHOTWRIGHT_BACKUP_MIRROR")
                state.pending_mirror = meta["id"] if target else ""
                rotate(root, state.keep)
                if target:
                    mirror(root, meta["id"], Path(target))
                state.pending_mirror = ""
                state.error = ""
                state.retry = 0
            except Exception as exc:
                log.warning("自动备份或轮换失败", exc_info=True)
                state.error = str(exc)[:300]
                state.retry = time.time() + 900
            atomic_write_text(location(root), state.model_dump_json())
    except Timeout:
        return


def health(catalog, repair=False):
    root = catalog.store.root
    if repair:
        with catalog.lock:

            def update(phase, done, total):
                catalog.progress = dict(phase=phase, done=done, total=total)

            try:
                result = rebuild(root, progress=update)
            finally:
                catalog.progress = None
            if result["errors"]:
                errors = result["errors"]
                examples = "、".join(e["directory"] for e in errors[:5])
                raise ValueError(f"{len(errors)} 个项目无法读取，原索引已保留。请检查 {examples}")
            catalog.ready = True
            with writer(root) as db:
                db.execute("PRAGMA optimize")
    else:
        sync(catalog)
    with reader(root) as db:
        db.execute("BEGIN")
        check(db)
        stats = statistics(db)
        counts = {
            table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("project_index", "project_search")
        }
        pending = db.execute(
            "SELECT count(*) FROM provider_requests WHERE state IN ('submitting','unknown','accepted')"
        ).fetchone()[0]
        missing = db.execute(
            "SELECT count(*) FROM project_index LEFT JOIN project_search USING(project_id) WHERE project_search.project_id IS NULL"
        ).fetchone()[0]
    return dict(
        **counts,
        **stats,
        pending=pending,
        consistent=not missing and counts["project_index"] == counts["project_search"],
        archives=archive_history(root),
        database=database_path(root).stat().st_size,
        free=shutil.disk_usage(root).free,
    )


def statistics(db):
    tables = (
        "jobs",
        "job_events",
        "project_assets",
        "asset_contents",
        "model_calls",
        "cost_records",
        "provider_requests",
        "renders",
    )
    return dict(
        schema=HEAD,
        sqlite=sqlite3.sqlite_version,
        reusable=db.execute("PRAGMA freelist_count").fetchone()[0]
        * db.execute("PRAGMA page_size").fetchone()[0],
        tables={name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in tables},
    )


def preserve(catalog, compact):
    root = catalog.store.root
    path = database_path(root)
    if not catalog.lock.acquire(blocking=False):
        raise ValueError("索引或数据库维护正在进行，请稍后重试")
    try:
        catalog.progress = dict(phase="compact" if compact else "archive", done=0, total=1)
        with maintenance_lock(root):
            return _preserve(root, path, compact)
    finally:
        catalog.progress = None
        catalog.lock.release()


def _preserve(root, path, compact):
    before = path.stat().st_size
    if shutil.disk_usage(root).free < before * (4 if compact else 2):
        raise ValueError("磁盘可用空间不足")
    with reader(root) as db:
        require_idle(db)
        check(db)
        snapshot = backup_database(root, db)
    if compact:
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            check_workspace(db, root)
            db.execute("VACUUM")
            check(db)
    return dict(archive=snapshot.name, before=before, after=path.stat().st_size)


def mirror(root, key, target):
    if uuid.UUID(hex=key).hex != key:
        raise ValueError("无效的镜像编号")
    if not target.is_absolute() or not target.is_dir():
        raise ValueError("请挂载并配置独立的备份目录")
    target = backups.safe(target)
    base = backups.container(root)
    if any(
        target.is_relative_to(d) or d.is_relative_to(target) for d in (root, base, root.parent / "library")
    ):
        raise ValueError("镜像目录不能位于工作区或本地备份内")
    source = backups.safe(base / key)
    data = backups.read_manifest(source)
    if shutil.disk_usage(target).free < data["bytes"]:
        raise ValueError("镜像目录可用空间不足")
    with tempfile.TemporaryDirectory(dir=target) as temp:
        stage = Path(temp) / key
        stage.mkdir()
        for name, digest in data["hashes"].items():
            src = backups.safe(source / name)
            if (
                Path(name).anchor
                or ".." in Path(name).parts
                or not src.is_relative_to(source)
                or src == source
            ):
                raise ValueError("备份文件路径无效")
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            if backups.sha256_file(dest) != digest:
                raise ValueError("镜像校验失败")
        shutil.copyfile(source / "manifest.json", stage / "manifest.json")
        if backups.read_manifest(stage) != data:
            raise ValueError("备份清单已变更")
        stage.rename(target / key)


def archive_history(root):
    directory = backups.safe(database_path(root).parent / "backups")
    history = []
    for path in directory.glob("*.db"):
        if not path.is_symlink() and path.is_file():
            stat = path.stat()
            history.append(dict(created=stat.st_mtime, size=stat.st_size))
    return sorted(history, key=lambda row: row["created"], reverse=True)[:12]


def overview(catalog):
    root = catalog.store.root
    disk = shutil.disk_usage(root)
    data = dict(
        ready=False, free=disk.free, total=disk.total, mirror=bool(os.getenv("SHOTWRIGHT_BACKUP_MIRROR"))
    )
    if catalog.ready:
        try:
            with reader(root) as db:
                db.execute("BEGIN")
                data.update(
                    projects=db.execute("SELECT count(*) FROM project_index").fetchone()[0],
                    assets=db.execute("SELECT count(*) FROM asset_contents").fetchone()[0],
                    jobs=db.execute("SELECT count(*) FROM jobs").fetchone()[0],
                    bytes=database_path(root).stat().st_size,
                    ready=True,
                    schema=HEAD,
                )
        except (OSError, sqlite3.Error, ValueError):
            pass
    return data
