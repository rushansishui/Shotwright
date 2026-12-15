import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from shotwright.cli import main
from shotwright.core.models import Project
from shotwright.core.store import ProjectStore
from shotwright.db.engine import database_path, reader, writer
from shotwright.db.index import rebuild, run_command, summaries
from shotwright.services.project_summary import summarize


def test_snapshot(tmp_path, monkeypatch, capsys):
    store = ProjectStore(tmp_path)
    p = store.create(Project(title="视频"))
    file = store.project_dir(p.id) / "project.json"
    original = file.read_bytes()
    folder = store.render_dir(p.id, "result")
    (folder / "video.mp4").touch()
    (folder / "render.json").write_text('{"render_id":"result","duration":2,"revision":0}')
    monkeypatch.setenv("SHOTWRIGHT_STORAGE", str(tmp_path))
    assert main(["db", "rebuild-index"]) == 0
    assert rebuild(tmp_path)["indexed"] == 1
    with reader(tmp_path) as db:
        assert list(summaries(db)) == [summarize(store, p)]
    assert file.read_bytes() == original
    assert run_command(tmp_path, "verify") == 0
    capsys.readouterr()
    assert run_command(tmp_path, "backup") == 0
    backup = Path(json.loads(capsys.readouterr().out)["backup"])
    with closing(sqlite3.connect(backup)) as db:
        assert len(list(summaries(db))) == 1
    p.title = "修改"
    store.save(p)
    assert run_command(tmp_path, "verify") == 1
    file.write_text("{")
    assert rebuild(tmp_path)["errors"]
    with reader(tmp_path) as db:
        assert list(summaries(db))[0]["title"] == "视频"


def test_isolation_and_rollback(tmp_path):
    for name in ("projects", "e2e-projects"):
        root = tmp_path / name
        root.mkdir()
        assert not database_path(root).exists()
        assert rebuild(root)["indexed"] == 0
        with pytest.raises(RuntimeError), writer(root) as db:
            db.execute("DELETE FROM workspace_meta")
            raise RuntimeError
        assert run_command(root, "verify") == 0
    assert len(list(tmp_path.rglob("shotwright.db"))) == 2


def test_verify_revision_and_reject_newer_schema(tmp_path):
    store = ProjectStore(tmp_path)
    store.create(Project())
    rebuild(tmp_path)
    with writer(tmp_path) as conn:
        conn.execute("UPDATE project_index SET revision=revision+1")
    assert run_command(tmp_path, "verify") == 1
    with writer(tmp_path) as conn:
        conn.execute("UPDATE alembic_version SET version_num='9999'")
    with pytest.raises(ValueError, match="版本"):
        rebuild(tmp_path)
    with closing(sqlite3.connect(database_path(tmp_path))) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("9999",)
