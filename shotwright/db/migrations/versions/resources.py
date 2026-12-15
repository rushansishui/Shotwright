"""Global media references, model requests and billing events."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    for sql in (
        """CREATE TABLE asset_contents(sha256 TEXT PRIMARY KEY,kind TEXT,width INTEGER,height INTEGER,
        duration REAL,bytes INTEGER)""",
        """CREATE TABLE asset_files(path TEXT PRIMARY KEY,sha256 TEXT NOT NULL REFERENCES asset_contents,
        present INTEGER NOT NULL,mtime_ns INTEGER)""",
        "CREATE INDEX content_paths ON asset_files(sha256)",
        """CREATE TABLE project_assets(project_id TEXT NOT NULL,asset_id TEXT NOT NULL,
        path TEXT NOT NULL REFERENCES asset_files,source TEXT,metadata TEXT,PRIMARY KEY(project_id,asset_id))""",
        "CREATE INDEX references_by_path ON project_assets(path)",
        """CREATE TABLE model_calls(id TEXT PRIMARY KEY,project_id TEXT NOT NULL,provider TEXT,model TEXT,
        kind TEXT NOT NULL,started REAL NOT NULL,finished REAL,state TEXT NOT NULL,
        seconds REAL,images INTEGER,input_tokens INTEGER,output_tokens INTEGER)""",
        """CREATE TABLE cost_records(event_key TEXT PRIMARY KEY,project_id TEXT NOT NULL,
        provider TEXT,model TEXT,category TEXT NOT NULL,currency TEXT NOT NULL,
        estimate INTEGER NOT NULL,confirmed INTEGER,refund INTEGER NOT NULL DEFAULT 0,
        created REAL NOT NULL, CHECK(refund>=0))""",
        "CREATE INDEX costs_project ON cost_records(project_id,currency,created)",
    ):
        op.execute(sql)
