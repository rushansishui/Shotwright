"""Workspace and disposable project summaries."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    for statement in (
        """CREATE TABLE workspace_meta (
            id INTEGER PRIMARY KEY CHECK(id=1), workspace_id TEXT UNIQUE NOT NULL,
            root TEXT NOT NULL, created_at REAL NOT NULL)""",
        """CREATE TABLE projects (
            id TEXT PRIMARY KEY NOT NULL, relative_path TEXT UNIQUE NOT NULL,
            registered_at REAL NOT NULL, lifecycle TEXT NOT NULL DEFAULT 'active')""",
        """CREATE TABLE project_index (
            project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id),
            title TEXT NOT NULL, origin TEXT NOT NULL, language TEXT NOT NULL,
            group_id TEXT NOT NULL, aspect TEXT NOT NULL, shot_count INTEGER NOT NULL,
            source_asset_id TEXT, cover TEXT, revision INTEGER NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL)""",
        "CREATE INDEX by_recent ON project_index(updated_at DESC, project_id)",
        "CREATE INDEX by_origin ON project_index(origin, updated_at DESC, project_id)",
        "CREATE INDEX by_group ON project_index(group_id)",
        """CREATE TABLE project_render_summary (
            project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id),
            render_id TEXT NOT NULL, duration REAL, created_at REAL NOT NULL, stale INTEGER NOT NULL)""",
        """CREATE TABLE index_state (
            project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id),
            mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL, index_version INTEGER NOT NULL,
            indexed_at REAL NOT NULL)""",
    ):
        op.execute(statement)


def downgrade():
    raise RuntimeError("禁止直接删除工作区数据，请恢复升级前备份")
