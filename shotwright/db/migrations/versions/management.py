from alembic import op
from sqlalchemy.exc import OperationalError

revision = "0004"
down_revision = "0003"


def upgrade():
    op.execute("""CREATE TABLE project_preferences(project_id TEXT PRIMARY KEY,
        favorite INTEGER NOT NULL DEFAULT 0,pinned INTEGER NOT NULL DEFAULT 0,
        tags TEXT NOT NULL DEFAULT '[]',opened REAL)""")
    op.execute("CREATE TABLE project_search(project_id TEXT PRIMARY KEY,body TEXT NOT NULL)")
    try:
        op.execute("CREATE VIRTUAL TABLE project_fts USING fts5(body,tokenize='trigram')")
    except OperationalError as exc:
        if "no such module" not in str(exc) and "no such tokenizer" not in str(exc):
            raise
    else:
        op.execute("""CREATE TRIGGER search_insert AFTER INSERT ON project_search BEGIN
          INSERT INTO project_fts(rowid,body) VALUES(new.rowid,new.body); END""")
        op.execute("""CREATE TRIGGER search_delete AFTER DELETE ON project_search BEGIN
          DELETE FROM project_fts WHERE rowid=old.rowid; END""")
