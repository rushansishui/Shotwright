"""Local project organization, version snapshots and recycle bin."""

import gzip
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
import zlib
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from shotwright.api.context import ApiContext
from shotwright.core.models import Project, validate_id
from shotwright.core.store import atomic_write_text, sha256_file
from shotwright.db.engine import reader, writer
from shotwright.db.resources import rows


class Preferences(BaseModel):
    favorite: bool | None = None
    pinned: bool | None = None
    tags: list[str] | None = Field(default=None, max_length=30)


def checked(path):
    if path.resolve() != path:
        raise HTTPException(409, "目录已重定向，无法操作")
    return path


def idle(ctx, pid):
    with reader(ctx.store.root) as db:
        if db.execute(
            """SELECT 1 FROM jobs WHERE project_id=? AND state IN ('running','queued')
            UNION ALL SELECT 1 FROM provider_requests WHERE project_id=? AND state IN ('accepted','submitting','unknown')""",
            (pid, pid),
        ).fetchone():
            raise HTTPException(409, "请先结束渲染或核对生成任务")
    with ctx.in_progress_lock:
        active = any(k[0] == pid for k in ctx.in_progress)
    if active:
        raise HTTPException(409, "生成任务尚未结束")


def trash(ctx, pid):
    store = ctx.store
    with store.lock(pid):
        idle(ctx, pid)
        project = store.load(pid)
        if any(s.visual.pending for s in project.shots):
            raise HTTPException(409, "项目有未恢复的生成任务")
        folder = checked(store.root / ".trash" / pid)
        if folder.exists():
            raise HTTPException(409, "回收站已有同名项目")
        folder.parent.mkdir(exist_ok=True)
        source = checked(store.root / pid)
        atomic_write_text(source / ".deleted", str(time.time()))
        source.rename(folder)
        store.invalidate_summary(pid)


def preserve_assets(store, project, *, restoring=False):
    """Keep one verified copy per digest. Never overwrite conflicting live media."""
    archive = checked(store.project_dir(project.id) / "history" / "media")
    copies = {}
    for key, asset in project.assets.items():
        digest = asset.sha256.lower()
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise HTTPException(409, "素材缺少有效的 SHA-256，无法保护版本")
        live = store.asset_path(project, key)
        if not live.is_relative_to(store.project_dir(project.id) / "assets"):
            raise HTTPException(409, "素材路径已重定向")
        saved = checked(archive / digest)
        source, target = (saved, live) if restoring else (live, saved)
        if target.is_file():
            if sha256_file(target) != digest:
                raise HTTPException(409, "素材内容冲突，未覆盖已有文件")
            continue
        if target in copies and copies[target][1] != digest:
            raise HTTPException(409, "版本中存在同名不同内容的素材")
        if not source.is_file():
            raise HTTPException(409, "缺少素材及可用副本，操作已取消")
        copies[target] = (source, digest)
    for target, (source, digest) in copies.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(uuid.uuid4().hex + ".tmp")
        try:
            shutil.copyfile(source, temp)
            if sha256_file(temp) != digest:
                raise HTTPException(409, "素材校验失败")
            # Windows rename refuses an existing destination. POSIX rename replaces it.
            if os.name == "nt":
                temp.rename(target)
            else:
                os.link(temp, target)
        except OSError as exc:
            raise HTTPException(409, "素材保存失败，请检查磁盘空间和文件占用") from exc
        finally:
            temp.unlink(missing_ok=True)


def read_version(file, pid):
    try:
        with gzip.open(checked(file), "rt", encoding="utf8") as f:
            meta = json.load(f)
        project = Project.model_validate(meta["project"])
        if project.id != pid or not isinstance(meta["note"], str):
            raise ValueError
        return project, meta["note"]
    except (ValueError, KeyError, TypeError, OSError, EOFError, zlib.error) as exc:
        raise HTTPException(409, "历史版本已损坏或与项目不匹配") from exc


def snapshot(store, pid, note):
    p = store.load(pid)
    folder = checked(store.project_dir(pid) / "history")
    folder.mkdir(exist_ok=True)
    preserve_assets(store, p)
    key = uuid.uuid4().hex
    temp = folder / (key + ".tmp")
    try:
        with gzip.open(temp, "wt", encoding="utf8") as f:
            json.dump(
                {"note": note, "revision": p.revision, "project": p.model_dump(mode="json")},
                f,
                ensure_ascii=False,
            )
        temp.rename(folder / (key + ".json.gz"))
    except OSError as exc:
        raise HTTPException(409, "版本写入失败，请检查可用空间") from exc
    finally:
        temp.unlink(missing_ok=True)
    return key


def register(api: APIRouter, ctx: ApiContext):
    store = ctx.store
    root = store.root

    def enabled():
        if ctx.settings.database_mode != "on":
            raise HTTPException(409, "请开启 SQLite（database.mode = on）")

    @api.get("/workspace/projects")
    def projects(
        q: str = Query("", max_length=512),
        view: Literal["all", "favorites", "recent"] = "all",
        tag: str = "",
        offset: int = Query(0, ge=0),
    ):
        enabled()
        with ctx.catalog.lock:
            ctx.catalog._sync()
        with reader(root) as db:
            db.create_function("fold", 1, str.casefold)
            term = q.strip().casefold()
            match = "instr(s.body,?)"
            value = term
            if (
                len(term) >= 3
                and "\x00" not in term
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_fts'"
                ).fetchone()
            ):
                match = "s.rowid IN (SELECT rowid FROM project_fts WHERE project_fts MATCH ?)"
                value = '"' + term.replace('"', '""') + '"'
            join = "JOIN project_search s USING(project_id)" if term else ""
            search = (
                f"AND ({match} OR instr(fold(i.title),?) OR instr(fold(coalesce(p.tags,'')),?))"
                if term
                else ""
            )
            params = (value, term, term) if term else ()
            data = rows(
                db,
                f"""SELECT i.project_id AS id,i.title,i.shot_count,i.updated_at,i.origin,i.revision,i.cover,
                coalesce(p.favorite,0) AS favorite,coalesce(p.pinned,0) AS pinned,coalesce(p.tags,'[]') AS tags,p.opened
                FROM project_index i JOIN projects active ON active.id=i.project_id AND active.lifecycle='active' LEFT JOIN project_preferences p USING(project_id)
                {join}
                WHERE (?!='favorites' OR p.favorite=1) AND (?!='recent' OR p.opened IS NOT NULL)
                AND (?='' OR EXISTS(SELECT 1 FROM json_each(p.tags) WHERE value=?))
                {search}
                ORDER BY CASE WHEN ?='recent' THEN p.opened ELSE coalesce(p.pinned,0) END DESC,
                i.updated_at DESC,i.project_id LIMIT 31 OFFSET ?""",
                (view, view, tag, tag, *params, view, offset),
            )
            tags = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT value FROM project_preferences p JOIN project_index USING(project_id),json_each(p.tags) ORDER BY value"
                )
            ]
        for row in data:
            row["tags"] = json.loads(row["tags"])
        return {"items": data[:30], "has_more": len(data) > 30, "tags": tags}

    @api.post("/workspace/projects/{pid}/opened")
    def opened(pid: str):
        if ctx.catalog.mode != "on":
            return {"recorded": False}
        pid = ctx.id(pid)
        with store.lock(pid):
            store.load(pid)
            now = time.time()
            with reader(root) as db:
                last = db.execute(
                    "SELECT opened FROM project_preferences WHERE project_id=?", (pid,)
                ).fetchone()
                if last and last[0] and 0 <= now - last[0] < 300:
                    return {"recorded": False}
            with writer(root) as db:
                db.execute(
                    """INSERT INTO project_preferences(project_id,opened) VALUES(?,?)
                    ON CONFLICT(project_id) DO UPDATE SET opened=excluded.opened""",
                    (pid, now),
                )
        return {"recorded": True}

    @api.patch("/workspace/projects/{pid}")
    def preferences(pid: str, body: Preferences):
        enabled()
        pid = ctx.id(pid)
        with store.lock(pid):
            store.load(pid)
            with writer(root) as db:
                db.execute("INSERT OR IGNORE INTO project_preferences(project_id) VALUES(?)", (pid,))
                tags = None
                if body.tags is not None:
                    unique = list(dict.fromkeys(t.strip() for t in body.tags if t.strip()))
                    if any(len(t) > 40 for t in unique):
                        raise HTTPException(422, "每个标签最多40个字符")
                    tags = json.dumps(unique, ensure_ascii=False)
                db.execute(
                    """UPDATE project_preferences SET favorite=coalesce(?,favorite),
                    pinned=coalesce(?,pinned),tags=coalesce(?,tags) WHERE project_id=?""",
                    (body.favorite, body.pinned, tags, pid),
                )
        return {"ok": True}

    @api.get("/workspace/trash")
    def deleted():
        enabled()
        folder = checked(root / ".trash")
        items = []
        if folder.is_dir():
            pending = set()
            for marker in folder.glob("*.purge"):
                if marker.is_file() and marker.resolve() == marker:
                    try:
                        pid = validate_id(marker.stem)
                        pending.add(pid)
                        items.append(dict(id=pid, title=pid, deleted=marker.stat().st_mtime, purging=True))
                    except (ValueError, OSError):
                        continue
            for path in folder.iterdir():
                if path.name in pending:
                    continue
                if not path.is_dir() or path.resolve() != path:
                    continue
                try:
                    pid = validate_id(path.name)
                    p = Project.model_validate_json(checked(path / "project.json").read_bytes())
                    items.append(
                        dict(
                            id=pid,
                            title=p.title or p.subject or pid,
                            deleted=checked(path / ".deleted").stat().st_mtime,
                        )
                    )
                except (ValueError, OSError):
                    continue
        return sorted(items, key=lambda i: i["deleted"], reverse=True)

    @api.post("/workspace/trash/{pid}/restore")
    def restore(pid: str):
        enabled()
        pid = ctx.id(pid)
        with store.lock(pid):
            folder = checked(root / ".trash" / pid)
            target = checked(root / pid)
            if any((folder.parent / (pid + suffix)).exists() for suffix in (".purge", ".purged")):
                raise HTTPException(409, "Purge in progress")
            if not (folder / ".deleted").is_file() or target.exists():
                raise HTTPException(409, "项目不存在或目标目录已占用")
            if Project.model_validate_json(checked(folder / "project.json").read_bytes()).id != pid:
                raise HTTPException(409, "项目 ID 不匹配")
            folder.rename(target)
            (target / ".deleted").unlink(missing_ok=True)
            store.invalidate_summary(pid)
        return {"ok": True}

    @api.delete("/workspace/trash/{pid}")
    def purge(pid: str, confirm: str):
        enabled()
        pid = ctx.id(pid)
        with store.lock(pid):
            idle(ctx, pid)
            folder = checked(root / ".trash" / pid)
            marker = checked(folder.parent / (pid + ".purge"))
            if confirm != pid or store.exists(pid):
                raise HTTPException(409, "Check project ID")
            if not marker.is_file():
                if (
                    not (folder / ".deleted").is_file()
                    or Project.model_validate_json(checked(folder / "project.json").read_bytes()).id != pid
                ):
                    raise HTTPException(409, "Invalid trash entry")
            with writer(root) as db:
                if db.execute(
                    "SELECT 1 FROM project_assets WHERE project_id<>? AND substr(path,1,?)=?",
                    (pid, len(pid) + 1, pid + "/"),
                ).fetchone():
                    raise HTTPException(409, "项目文件仍被引用")
                atomic_write_text(marker, pid)
                db.execute("DELETE FROM project_preferences WHERE project_id=?", (pid,))
                db.execute("UPDATE projects SET lifecycle='purged' WHERE id=?", (pid,))
            store.invalidate_summary(pid)
            try:
                if folder.exists():
                    shutil.rmtree(folder)
                marker.replace(checked(folder.parent / (pid + ".purged")))
            except OSError as exc:
                raise HTTPException(409, "Purge interrupted. Close open files and retry.") from exc
        return {"ok": True}

    @api.get("/workspace/projects/{pid}/versions")
    def versions(pid: str):
        enabled()
        pid = ctx.id(pid)
        store.load(pid)
        data = []
        for file in checked(store.project_dir(pid) / "history").glob("*.json.gz"):
            try:
                project, note = read_version(file, pid)
            except HTTPException:
                data.append(
                    dict(id=file.name[:-8], note="", revision=0, created=file.lstat().st_mtime, damaged=True)
                )
                continue
            data.append(
                dict(
                    id=file.name[:-8],
                    note=note,
                    revision=project.revision,
                    created=file.stat().st_mtime,
                )
            )
        return sorted(data, key=lambda r: r["created"], reverse=True)

    @api.post("/workspace/projects/{pid}/versions")
    def create_version(pid: str, note: str = Query("", max_length=100)):
        enabled()
        pid = ctx.id(pid)
        with store.lock(pid):
            return {"id": snapshot(store, pid, note)}

    @api.post("/workspace/projects/{pid}/versions/{key}/restore")
    def revert(pid: str, key: str):
        enabled()
        pid = ctx.id(pid)
        with store.lock(pid):
            idle(ctx, pid)
            current = store.load(pid)
            file = checked(store.project_dir(pid) / "history" / (ctx.id(key) + ".json.gz"))
            if not file.is_file():
                raise HTTPException(404, "找不到该版本")
            p, _ = read_version(file, pid)
            if p.id != pid or any(s.visual.pending for s in current.shots):
                raise HTTPException(409, "版本不匹配或任务未结束")
            preserve_assets(store, p, restoring=True)
            snapshot(store, pid, "恢复前自动保存")
            for shot in p.shots:
                shot.visual.pending = None
            p.cost_credits = current.cost_credits
            p.revision = current.revision
            return {"revision": store.save(p).revision}

    from shotwright.db import maintenance, workspace_backup

    @api.get("/workspace/schedule")
    def schedule():
        enabled()
        state = maintenance.read(root)
        return dict(
            **state.model_dump(),
            running=bool(ctx.catalog.scheduler and ctx.catalog.scheduler.is_alive()),
            checked=ctx.catalog.last_check,
            due=max(state.retry, state.last + state.hours * 3600)
            if state.enabled and state.last and not state.pending_mirror
            else state.retry,
        )

    @api.put("/workspace/schedule")
    def save_schedule(policy: maintenance.Policy):
        enabled()
        try:
            maintenance.configure(root, policy)
            return schedule()
        except (OSError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/workspace/maintenance/overview")
    def overview():
        enabled()
        return maintenance.overview(ctx.catalog)

    @api.get("/workspace/maintenance/progress")
    def progress():
        enabled()
        return getattr(ctx.catalog, "progress", None)

    @api.post("/workspace/maintenance/archive")
    def archive(compact: bool = False):
        enabled()
        try:
            return maintenance.preserve(ctx.catalog, compact)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/workspace/maintenance")
    def inspect_database(rebuild: bool = False):
        enabled()
        try:
            return maintenance.health(ctx.catalog, rebuild)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.delete("/workspace/projects/{pid}/versions/{key}")
    def delete_version(pid: str, key: str, confirm: str):
        enabled()
        pid = ctx.id(pid)
        with store.lock(pid):
            store.load(pid)
            folder = checked(store.project_dir(pid) / "history")
            file = checked(folder / (ctx.id(key) + ".json.gz"))
            if confirm != key or not file.is_file():
                raise HTTPException(409, "请先核对版本编号")
            file.unlink()
        return {"ok": True}

    @api.post("/workspace/projects/{pid}/history-space")
    def history_space(pid: str, confirm: str = ""):
        enabled()
        pid = ctx.id(pid)
        with store.lock(pid):
            store.load(pid)
            folder = checked(store.project_dir(pid) / "history")
            media = checked(folder / "media")
            used = set()
            size = 0
            for file in folder.glob("*.json.gz"):
                version, _ = read_version(file, pid)
                used.update(a.sha256.lower() for a in version.assets.values())
                size += file.stat().st_size
            unused = []
            for file in media.glob("*"):
                if re.fullmatch("[0-9a-f]{64}", file.name) and checked(file).is_file():
                    size += file.stat().st_size
                    if file.name not in used:
                        unused.append(file)
            reclaimable = sum(file.stat().st_size for file in unused)
            if confirm:
                if confirm != pid:
                    raise HTTPException(409, "请核对项目编号")
                for file in unused:
                    file.unlink()
            return {"bytes": size, "unused": reclaimable, "removed": reclaimable if confirm else 0}

    @api.get("/workspace/backups")
    def backups():
        enabled()
        return {"directory": str(workspace_backup.container(root)), "items": workspace_backup.manifests(root)}

    @api.post("/workspace/backups")
    def backup():
        enabled()
        try:
            # The background catalog may still be indexing a newly created project.
            maintenance.sync(ctx.catalog)
            return workspace_backup.create(root)
        except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/workspace/backups/{key}/restore")
    def restore_backup(key: str, relocate: bool = False):
        enabled()
        try:
            return workspace_backup.restore_copy(root, key, relocate=relocate)
        except (ValueError, OSError, sqlite3.Error) as exc:
            raise HTTPException(409, str(exc)) from exc
