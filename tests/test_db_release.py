import json
import subprocess
import sys
import threading

import pytest
from fastapi.testclient import TestClient

from shotwright.api.app import create_app
from shotwright.core.models import Project
from shotwright.db.catalog import rebuild
from shotwright.db.engine import reader
from shotwright.db.index import backup_database, run_command, summaries


def test_restore_snapshot_keeps_current_database_and_json(store, capsys):
    p = store.create(Project(title="old"))
    root = store.root
    rebuild(root)
    with reader(root) as db:
        backup = backup_database(root, db)
    p.title = "new"
    store.save(p)
    rebuild(root)
    assert run_command(root, "restore", backup) == 0
    result = json.loads(capsys.readouterr().out)
    with reader(root) as db:
        assert next(summaries(db))["title"] == "old"
    assert store.load(p.id).title == "new"
    assert run_command(root, "verify") == 1
    assert run_command(root, "restore", backup.parent / result["previous_backup"]) == 0
    assert run_command(root, "verify") == 0


def test_restore_rejects_foreign_workspace(store, tmp_path):
    rebuild(store.root)
    other = tmp_path / "other"
    other.mkdir()
    rebuild(other)
    with reader(other) as db:
        backup = backup_database(other, db)
    with pytest.raises(ValueError, match="工作区"):
        run_command(store.root, "restore", backup)
    assert run_command(store.root, "verify") == 0


def test_background_build_does_not_block_first_page(settings, monkeypatch):
    settings.database_mode = "on"
    app = create_app(settings)
    app.state.store.create(Project(title="first"))
    started = threading.Event()
    allow = threading.Event()

    def slow(root):
        started.set()
        assert allow.wait(10)
        return rebuild(root)

    monkeypatch.setattr("shotwright.db.catalog.rebuild", slow)
    with TestClient(app) as client:
        try:
            assert started.wait(5)
            assert client.get("/api/v2/projects/page").json()["total"] == 1
            assert not app.state.catalog.ready
        finally:
            allow.set()
    assert app.state.catalog.ready


def test_project_lock_across_processes(store):
    script = """
import sys
from shotwright.core.store import ProjectStore
from filelock import Timeout
try:
    with ProjectStore(sys.argv[1]).lock("locked").acquire(timeout=0.2):
        print("acquired")
except Timeout:
    print("blocked")
"""

    def probe():
        return subprocess.check_output(
            [sys.executable, "-c", script, str(store.root)], timeout=15, text=True
        ).strip()

    with store.lock("locked"), store.lock("locked"):
        assert probe() == "blocked"
    assert probe() == "acquired"


def test_missing_dates_and_external_render(store):
    from shotwright.db.catalog import Catalog

    directory = store.project_dir("legacy")
    directory.mkdir()
    path = directory / "project.json"
    path.write_text('{"id":"legacy"}', encoding="utf8")
    catalog = Catalog(store, "on")
    catalog._observe_media()

    def page():
        return catalog.page("create", "", None, 20)[1][0]

    first = page()
    assert first["created_at"] == first["updated_at"] == path.stat().st_mtime
    assert run_command(store.root, "verify") == 0
    render = store.render_dir("legacy", "new")
    video = render / "video.mp4"
    video.touch()
    (render / "render.json").write_text('{"render_id":"new","revision":0}', encoding="utf8")
    catalog._observe_media()
    assert page()["render"]["id"] == "new"
    video.unlink()
    catalog._observe_media()
    assert page() == first


def test_writer_process_crash_rolls_back(store):
    from shotwright.db.engine import writer

    rebuild(store.root)
    script = """
import os, sys
from pathlib import Path
from shotwright.db.engine import writer
with writer(Path(sys.argv[1])) as db:
    db.execute("INSERT INTO project_preferences(project_id) VALUES ('interrupted')")
    os._exit(17)
"""
    child = subprocess.run([sys.executable, "-c", script, str(store.root)], timeout=45)
    assert child.returncode == 17
    with writer(store.root) as db:
        assert not db.execute("SELECT 1 FROM project_preferences").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        db.execute("INSERT INTO project_preferences(project_id) VALUES ('next')")
    with reader(store.root) as db:
        assert db.execute("SELECT project_id FROM project_preferences").fetchall() == [("next",)]


def test_restore_protects_unresolved_requests(store):
    from shotwright.db.engine import writer
    from shotwright.db.index import restore_database

    rebuild(store.root)
    with reader(store.root) as db:
        clean = backup_database(store.root, db)
    with writer(store.root) as db:
        db.execute(
            "INSERT INTO provider_requests VALUES ('r','p','s','video','mock',NULL,'unknown',1,1,'hash')"
        )
    with reader(store.root) as db:
        pending = backup_database(store.root, db)
    with pytest.raises(ValueError, match="远程请求"):
        restore_database(store.root, clean)
    with writer(store.root) as db:
        db.execute("UPDATE provider_requests SET state='completed'")
    with pytest.raises(ValueError, match="远程请求"):
        restore_database(store.root, pending)
    with reader(store.root) as db:
        assert db.execute("SELECT state FROM provider_requests").fetchone() == ("completed",)
