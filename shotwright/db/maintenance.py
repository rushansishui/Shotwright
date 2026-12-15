"""Opt-in local backup schedule and read-only workspace checks."""

import logging
import shutil
import time
import uuid

from filelock import FileLock, Timeout
from pydantic import BaseModel, Field

from shotwright.core.store import atomic_write_text

from . import workspace_backup as backups
from .engine import database_path, reader, writer
from .index import check, rebuild

log = logging.getLogger(__name__)


class Policy(BaseModel):
    enabled: bool = False
    hours: int = Field(24, ge=1, le=720)
    keep: int = Field(3, ge=1, le=30)


class Schedule(Policy):
    last: float = 0
    retry: float = 0
    error: str = ""


def location(root):
    return backups.safe(database_path(root).parent / "schedule.json")


def read(root):
    path = location(root)
    return Schedule.model_validate_json(path.read_bytes()) if path.is_file() else Schedule()


def configure(root, policy):
    with FileLock(location(root).with_suffix(".lock"), timeout=0):
        state = read(root)
        updated = Schedule(**policy.model_dump(), last=state.last)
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
            if not state.enabled or now < max(state.retry, state.last + state.hours * 3600):
                return
            try:
                sync(catalog)
                meta = backups.create(root, automatic=True)
                state.last = meta["created"]
                state.error = ""
                state.retry = 0
                rotate(root, state.keep)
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
            result = rebuild(root)
            if result["errors"]:
                raise ValueError("部分项目无法读取，原索引已保留")
            catalog.ready = True
            with writer(root) as db:
                db.execute("PRAGMA optimize")
    else:
        sync(catalog)
    with reader(root) as db:
        db.execute("BEGIN")
        check(db)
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
        pending=pending,
        consistent=not missing and counts["project_index"] == counts["project_search"],
        database=database_path(root).stat().st_size,
        free=shutil.disk_usage(root).free,
    )
