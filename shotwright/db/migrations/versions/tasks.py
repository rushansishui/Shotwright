"""Durable render queue and provider submission journal."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    for sql in (
        """CREATE TABLE jobs(
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL, request_key_hash TEXT,
        state TEXT NOT NULL, created REAL NOT NULL, payload TEXT NOT NULL,
        owner TEXT, lease_until REAL, cancel_requested INTEGER NOT NULL DEFAULT 0,
        UNIQUE(project_id, request_key_hash))""",
        "CREATE INDEX jobs_state ON jobs(state,created)",
        """CREATE TABLE job_events(id INTEGER PRIMARY KEY,job_id TEXT NOT NULL REFERENCES jobs(id),
        state TEXT NOT NULL, at REAL NOT NULL, message TEXT NOT NULL)""",
        """CREATE TABLE job_attempts(id INTEGER PRIMARY KEY,job_id TEXT NOT NULL REFERENCES jobs(id),
        owner TEXT NOT NULL, started REAL NOT NULL, heartbeat REAL NOT NULL, ended REAL, state TEXT NOT NULL)""",
        """CREATE TABLE provider_requests(id TEXT PRIMARY KEY,project_id TEXT NOT NULL,shot_id TEXT NOT NULL,
        kind TEXT NOT NULL,provider TEXT NOT NULL,remote_id TEXT,state TEXT NOT NULL,
        created REAL NOT NULL,updated REAL NOT NULL,request_hash TEXT NOT NULL)""",
        """CREATE UNIQUE INDEX outstanding ON provider_requests(project_id,shot_id,kind)
        WHERE state IN ('submitting','unknown','accepted')""",
        """CREATE TABLE renders(project_id TEXT NOT NULL,render_id TEXT NOT NULL,revision INTEGER,
        duration REAL,created REAL NOT NULL,available INTEGER NOT NULL, PRIMARY KEY(project_id,render_id))""",
    ):
        op.execute(sql)
