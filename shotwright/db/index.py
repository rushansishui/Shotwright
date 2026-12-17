"""Offline index commands. Build the snapshot before opening the write transaction."""

import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

from shotwright.core.store import ProjectStore
from shotwright.services.project_summary import summarize

from . import resources
from .engine import check_workspace, database_path, maintenance_lock, reader, writer


def scan(root, *, inventory=None, progress=None):
    store = ProjectStore(root)
    records = []
    errors = []
    directories = sorted(d for d in root.iterdir() if not d.name.startswith("."))

    def inspect(directory):
        path = directory / "project.json"
        try:
            if not path.is_file():
                return None
            if path.resolve() != path:
                raise ValueError("项目文件路径异常")
            stat = path.stat()
            project = store.load(directory.name)
            if project.id != directory.name:
                raise ValueError("项目 ID 与目录不匹配")
            data = summarize(store, project)
            assets = resources.collect(store, project) if inventory is not None else None
            return (data, project.revision, stat.st_mtime_ns, stat.st_size), assets
        except (OSError, ValueError, KeyError) as exc:
            return {"directory": directory.name, "error": type(exc).__name__}

    # Bound outstanding disk reads and keep all SQLite writes on the caller thread.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0, len(directories), 64):
            batch = directories[start : start + 64]
            results = pool.map(inspect, batch) if len(directories) >= 100 else map(inspect, batch)
            for count, result in enumerate(results, start + 1):
                if progress:
                    progress("scan", count, len(directories))
                if isinstance(result, dict):
                    errors.append(result)
                elif result is not None:
                    row, assets = result
                    records.append(row)
                    if inventory is not None:
                        inventory[row[0]["id"]] = assets
    return records, errors


def rebuild(root, progress=None):
    root = root.resolve(strict=True)
    inventory = {}
    rows, errors = scan(root, inventory=inventory, progress=progress)
    # Never replace a good snapshot with a partial one.
    if errors:
        return {"indexed": 0, "valid": len(rows), "errors": errors}
    with writer(root) as db:
        for table in ("project_index", "project_render_summary", "index_state"):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM project_assets")
        db.execute("UPDATE renders SET available=0")
        now = time.time()
        db.execute("UPDATE projects SET lifecycle='missing' WHERE lifecycle='active'")
        for count, (item, revision, mtime, size) in enumerate(rows):
            if progress:
                progress("write", count, len(rows))
            insert_summary(db, item, revision, mtime, size, now)
            resources.sync(db, item["id"], inventory[item["id"]], item["created_at"])
        resources.cleanup(db)
        # Abort the transaction if files changed while the snapshot was built.
        observed = {}
        for directory in root.iterdir():
            if directory.name.startswith("."):
                continue
            path = directory / "project.json"
            if path.is_file():
                stat = path.stat()
                observed[directory.name] = (stat.st_mtime_ns, stat.st_size)
        if observed != {item["id"]: (mtime, size) for item, _, mtime, size in rows}:
            raise ValueError("重建期间项目发生变化，已回滚。请暂停编辑后重试")
    return {"indexed": len(rows), "errors": []}


def insert_summary(db, item, revision, mtime, size, now):
    pid = item["id"]
    db.execute(
        """INSERT INTO projects(id,relative_path,registered_at) VALUES (?,?,?)
        ON CONFLICT(id) DO UPDATE SET lifecycle='active' WHERE lifecycle='missing'""",
        (pid, pid, now),
    )
    db.execute(
        """INSERT INTO project_index VALUES
        (:id,:title,:origin,:language,:group,:aspect,:shots,:source_asset,:cover,
        :revision,:created_at,:updated_at)""",
        dict(item, revision=revision),
    )
    if render := item["render"]:
        db.execute(
            "INSERT INTO project_render_summary VALUES (?,?,?,?,?)",
            (pid, render["id"], render["duration"], render["created_at"], render["stale"]),
        )
    db.execute("INSERT INTO index_state VALUES (?,?,?,1,?)", (pid, mtime, size, now))


def summaries(db, *, origin=None, query="", after=None, limit=None):
    sql = """SELECT i.project_id, i.title,i.shot_count,i.aspect,i.language,
            i.group_id,i.origin,i.updated_at,i.created_at,i.source_asset_id,i.cover,
            r.render_id,r.duration,r.created_at,r.stale
        FROM project_index i JOIN projects p ON p.id=i.project_id
        LEFT JOIN project_render_summary r ON r.project_id=i.project_id
        WHERE p.lifecycle='active' """
    params = []
    if origin:
        sql += " AND i.origin=?"
        params.append(origin)
    if query:
        db.create_function("lower_title", 1, str.lower)
        sql += " AND instr(lower_title(i.title),?) > 0"
        params.append(query)
    if after:
        sql += " AND (i.updated_at < ? OR (i.updated_at = ? AND i.project_id > ?))"
        params.extend((after[0], after[0], after[1]))
    sql += " ORDER BY i.updated_at DESC,i.project_id"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    cursor = db.execute(sql, params)
    keys = (
        "id",
        "title",
        "shots",
        "aspect",
        "language",
        "group",
        "origin",
        "updated_at",
        "created_at",
        "source_asset",
        "cover",
    )
    for row in cursor:
        item = dict(zip(keys, row[:11], strict=True))
        item["render"] = (
            None
            if row[11] is None
            else dict(id=row[11], duration=row[12], created_at=row[13], stale=bool(row[14]))
        )
        yield item


def check(db):
    if (
        db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("数据库完整性检查失败")


def backup_database(root, db):
    directory = database_path(root).parent / "backups"
    if directory.resolve() != directory:
        raise ValueError("备份路径异常")
    directory.mkdir(exist_ok=True)
    tmp = directory / (uuid.uuid4().hex + ".tmp")
    try:
        with closing(sqlite3.connect(tmp)) as target:
            db.backup(target)
            check(target)
        return tmp.rename(tmp.with_suffix(".db"))
    finally:
        tmp.unlink(missing_ok=True)


def require_idle(db, *, saved=False):
    if db.execute("""SELECT 1 FROM jobs WHERE state IN ('queued','running')
        UNION ALL SELECT 1 FROM provider_requests
        WHERE state IN ('submitting','accepted','unknown') LIMIT 1""").fetchone():
        raise ValueError(
            ("备份含" if saved else "当前工作区含")
            + "排队或运行中的任务，或尚未核对的远程请求，无法备份或恢复"
        )


def restore_database(root, source):
    """Offline only. SQLite's backup transaction handles WAL without copying sidecar files."""
    path = database_path(root)
    source = source.resolve(strict=True)
    if not source.is_file() or (path.exists() and path.samefile(source)):
        raise ValueError("请指定独立的 SQLite 备份文件")
    with maintenance_lock(root), closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as saved:
        saved.execute("BEGIN")
        check_workspace(saved, root)
        check(saved)
        # Require the complete expected schema before touching the destination.
        list(summaries(saved, limit=1))
        saved.execute("SELECT project_id,mtime_ns,size,index_version FROM index_state LIMIT 1")
        # A snapshot may predate a completed, paid submission. Never replay it on restore.
        require_idle(saved, saved=True)
        previous = None
        if path.exists():
            with reader(root) as current:
                identity = "SELECT workspace_id FROM workspace_meta"
                if saved.execute(identity).fetchone() != current.execute(identity).fetchone():
                    raise ValueError("备份与当前工作区身份不匹配")
                require_idle(current)
                previous = str(backup_database(root, current))
        with closing(sqlite3.connect(path)) as dest:
            saved.backup(dest)
            check_workspace(dest, root)
            check(dest)
        return {"restored": str(source), "previous_backup": previous}


def run_command(root: Path, action: str, source: Path | None = None) -> int:
    root = root.resolve(strict=True)
    result = {"database": str(database_path(root))}
    if action == "migrate":
        with writer(root) as db:
            result["revision"] = db.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    elif action == "restore":
        if source is None:
            raise ValueError("恢复需要 --file 指定备份")
        result.update(restore_database(root, source))
    elif action == "rebuild-index":
        result.update(rebuild(root))
    else:
        with reader(root) as db:
            result["indexed"] = db.execute("SELECT count(*) FROM project_index").fetchone()[0]
            if action == "verify":
                check(db)
                rows, errors = scan(root)
                actual = {r["id"]: r for r in summaries(db)}
                expected = {r["id"]: r for r, *_ in rows}
                states = {
                    pid: (revision, mtime, size, version)
                    for pid, revision, mtime, size, version in db.execute(
                        """SELECT project_id, revision, mtime_ns, size, index_version
                        FROM project_index JOIN index_state USING(project_id)"""
                    )
                }
                stale = {
                    r["id"]
                    for r, revision, mtime, size in rows
                    if states.get(r["id"]) != (revision, mtime, size, 1)
                }
                result.update(
                    errors=errors,
                    differences=sorted(
                        stale
                        | {k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k)}
                    ),
                )
            elif action == "backup":
                result["backup"] = str(backup_database(root, db))
    print(json.dumps(result, ensure_ascii=False))
    return int(bool(result.get("errors") or result.get("differences")))
