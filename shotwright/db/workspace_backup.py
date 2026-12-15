"""Verified local snapshots. Restore always creates a separate workspace."""

import json
import shutil
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

from filelock import FileLock

from shotwright.core.store import sha256_file

from .engine import check_workspace, database_path, maintenance_lock, reader
from .index import check, require_idle


def safe(path):
    if path.resolve() != path:
        raise ValueError("备份目录不能包含链接或重定向")
    return path


def container(root):
    return safe(root.parent / ("." + root.name + "-backups"))


def manifests(root):
    result = []
    for p in container(root).glob("*/manifest.json"):
        if p.parent.name.startswith("."):
            continue
        try:
            meta = read_manifest(p.parent)
            if uuid.UUID(hex=p.parent.name).hex != p.parent.name:
                continue
            result.append(
                dict(
                    automatic=meta.get("automatic") is True,
                    source_id=meta.get("source_id"),
                    **{k: meta[k] for k in ("id", "created", "count", "bytes")},
                )
            )
        except (ValueError, OSError):
            result.append(dict(id=p.parent.name, created=0, count=0, bytes=0, damaged=True))
    return sorted(result, key=lambda r: r["created"], reverse=True)


def read_manifest(source):
    data = json.loads(safe(source / "manifest.json").read_text(encoding="utf8"))
    hashes = data.get("hashes") if isinstance(data, dict) else None
    if (
        not isinstance(hashes, dict)
        or data.get("id") != source.name
        or data.get("count") != len(hashes)
        or type(data.get("bytes")) is not int
        or data["bytes"] < 0
        or type(data.get("created")) not in (float, int)
        or not 0 < data["created"] < 8640000000000
        or database_path(source / "projects").relative_to(source).as_posix() not in hashes
    ):
        raise ValueError("备份清单损坏")
    return data


def files(base, live=False):
    for section in ("projects", "library"):
        folder = (
            base if live and section == "projects" else base.parent / "library" if live else base / section
        )
        if not safe(folder).is_dir():
            continue
        for item in folder.iterdir():
            if live and section == "projects" and item.name in (".locks", ".shotwright"):
                continue
            safe(item)
            for f in [item] if item.is_file() else item.rglob("*"):
                if safe(f).is_file():
                    st = f.stat()
                    yield (section + "/" + f.relative_to(folder).as_posix(), f, st.st_size, st.st_mtime_ns)


def create(root, *, automatic=False):
    base = container(root)
    base.mkdir(exist_ok=True)
    key = uuid.uuid4().hex
    with FileLock(base / "backup.lock", timeout=0), tempfile.TemporaryDirectory(dir=base) as temp:
        work = Path(temp) / "snapshot"
        work.mkdir()

        def inventory():
            return {name: (path, size, stamp) for name, path, size, stamp in files(root, True)}

        with reader(root) as db:
            require_idle(db)
            db_bytes = (
                db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
            )
        original = inventory()
        required = sum(size for _, size, _ in original.values()) + db_bytes
        if shutil.disk_usage(base).free < required:
            raise ValueError("磁盘空间不足，无法创建完整备份")
        hashes = {}
        for name, (path, _, _) in original.items():
            dest = work / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            hashes[name] = sha256_file(dest)
        dest = database_path(work / "projects")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with maintenance_lock(root), reader(root) as db, closing(sqlite3.connect(dest)) as copy:
            require_idle(db)
            source_id, source_root = db.execute("SELECT workspace_id,root FROM workspace_meta").fetchone()
            db.backup(copy)
            check(copy)
            expected = {
                path.parent.name: (stamp, size)
                for path, size, stamp in original.values()
                if path.name == "project.json"
                and path.parent.parent == root
                and not path.parent.name.startswith(".")
            }
            indexed = {
                pid: (stamp, size)
                for pid, stamp, size in copy.execute(
                    "SELECT project_id,mtime_ns,size FROM index_state JOIN project_index USING(project_id)"
                )
            }
            if expected != indexed:
                raise ValueError("项目文件与索引不一致，未发布备份，请刷新后重试")
            copy.execute("PRAGMA journal_mode=DELETE")
        if inventory() != original:
            raise ValueError("备份期间文件发生变化，请暂停编辑后重试")
        hashes[dest.relative_to(work).as_posix()] = sha256_file(dest)
        meta = dict(
            id=key,
            automatic=automatic,
            source_id=source_id,
            source_root=source_root,
            created=time.time(),
            count=len(hashes),
            bytes=sum((work / name).stat().st_size for name in hashes),
        )
        (work / "manifest.json").write_text(json.dumps(dict(meta, hashes=hashes)), encoding="utf8")
        work.rename(base / key)
        return meta


def restore_copy(root, key, *, relocate=False):
    with FileLock(container(root) / "backup.lock", timeout=0):
        return _restore_copy(root, key, relocate=relocate)


def _restore_copy(root, key, *, relocate):
    if uuid.UUID(hex=key).hex != key:
        raise ValueError("备份 ID 无效")
    base = container(root)
    source = safe(base / key)
    data = read_manifest(source)
    hashes = data["hashes"]
    inventory = {name: size for name, _, size, _ in files(source)}
    if inventory.keys() != hashes.keys() or sum(inventory.values()) != data["bytes"]:
        raise ValueError("备份文件与清单不符")
    if shutil.disk_usage(root.parent).free < data["bytes"]:
        raise ValueError("磁盘空间不足，无法恢复副本")
    target = safe(root.parent / ("restored-" + uuid.uuid4().hex))
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        work = Path(temp) / "copy"
        for name, digest in hashes.items():
            rel = Path(name)
            if rel.anchor or ".." in rel.parts or len(rel.parts) < 2 or rel.as_posix() != name or ":" in name:
                raise ValueError("Invalid backup path")
            path = safe(source / name)
            if not path.is_relative_to(source) or path.relative_to(source).parts[0] not in (
                "projects",
                "library",
            ):
                raise ValueError("备份路径无效")
            dest = work / path.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            if sha256_file(dest) != digest:
                raise ValueError("备份校验失败，未恢复")
        with closing(sqlite3.connect(database_path(work / "projects"))) as db:
            identities = db.execute("SELECT workspace_id,root FROM workspace_meta").fetchall()
            if len(identities) != 1:
                raise ValueError("备份工作区身份异常")
            source_id, source_root = identities[0]
            if (
                not source_id
                or not source_root
                or data.get("source_id", source_id) != source_id
                or data.get("source_root", source_root) != source_root
            ):
                raise ValueError("备份清单与数据库身份不匹配")
            if relocate:
                # Only the verified temporary copy is rebound. Never write to the recorded path.
                db.execute("UPDATE workspace_meta SET root=?", (str(root.resolve()),))
            check_workspace(db, root)
            check(db)
            require_idle(db)
            db.execute(
                "UPDATE workspace_meta SET root=?,workspace_id=?",
                (str(target / "projects"), uuid.uuid4().hex),
            )
            db.commit()
        work.rename(target)
    return {"directory": str(target / "projects")}
