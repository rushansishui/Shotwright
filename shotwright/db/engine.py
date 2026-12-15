"""One SQLite catalog per project root. Only explicit builds initialize a catalog."""

import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from threading import Lock

from alembic import command
from alembic.config import Config
from filelock import FileLock
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool


def database_path(root: Path) -> Path:
    path = root.resolve() / ".shotwright" / "database" / "shotwright.db"
    if path.resolve() != path:
        raise ValueError("数据库路径包含重定向")
    return path


HEAD = "0004"
_MIGRATION_LOCK = Lock()


def check_workspace(conn, root, version=HEAD):
    if conn.execute("SELECT version_num FROM alembic_version").fetchall() != [(version,)]:
        raise ValueError("不支持的数据库版本")
    if conn.execute("SELECT root FROM workspace_meta").fetchall() != [(str(root.resolve()),)]:
        raise ValueError("数据库与工作区不匹配")


@contextmanager
def reader(root):
    path = database_path(root)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        check_workspace(conn, root)
        yield conn


def maintenance_lock(root):
    return FileLock(database_path(root).with_suffix(".lock"), timeout=10)


@contextmanager
def writer(root):
    with maintenance_lock(root):
        with _writer(root) as db:
            yield db


@lru_cache(maxsize=16)
def _engine(path):
    # Reuse SQLAlchemy configuration, never retain open file handles between transactions.
    engine = create_engine(URL.create("sqlite", database=str(path)), poolclass=NullPool)

    @event.listens_for(engine, "connect")
    def configure(conn, _):
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")

    return engine


@contextmanager
def _writer(root):
    path = database_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _engine(path).connect() as db:
        if db.exec_driver_sql("PRAGMA journal_mode=WAL").scalar() != "wal":
            raise RuntimeError("无法启用 WAL")
        raw = db.connection.driver_connection
        existing = raw.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone()
        if existing:
            versions = raw.execute("SELECT version_num FROM alembic_version").fetchall()
            if len(versions) != 1 or versions[0][0] not in ("0001", "0002", "0003", HEAD):
                raise ValueError("不支持的数据库版本")
            version = versions[0][0]
            check_workspace(raw, root, version)
            if version != HEAD:
                from .index import backup_database

                backup_database(root, raw)
        db.exec_driver_sql("BEGIN IMMEDIATE")
        if not existing or version != HEAD:
            cfg = Config()
            cfg.set_main_option(
                "script_location", str(Path(__file__).with_name("migrations")).replace("%", "%%")
            )
            cfg.attributes["connection"] = db
            with _MIGRATION_LOCK:
                command.upgrade(cfg, "head")
        if not existing:
            raw.execute(
                "INSERT INTO workspace_meta VALUES (1,?,?,?)",
                (uuid.uuid4().hex, str(root.resolve()), time.time()),
            )
        check_workspace(raw, root)
        yield raw
        db.commit()
