from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shotwright.api.app import create_app
from shotwright.db.engine import reader
from shotwright.db.index import run_command
from shotwright.db.workspace_backup import container

W = "/api/v2/workspace"


@pytest.fixture
def managed(settings):
    settings.database_mode = "on"
    with TestClient(create_app(settings)) as c:
        p = c.post(
            "/api/v2/projects",
            json={"mode": "split", "script": "森林里的小松鼠。", "voice": {"provider": "silent"}},
        ).json()
        yield c, p["id"]


def test_management(managed, settings, monkeypatch):
    c, pid = managed
    path = W + "/projects/" + pid
    original = "/api/v2/projects/" + pid
    for q in ("松", "松鼠", "小松鼠"):
        assert c.get(W + "/projects", params={"q": q}).json()["items"][0]["id"] == pid
    assert c.patch(path, json={"tags": [" test ", "test"], "favorite": True, "pinned": True}).is_success
    root = settings.storage_dir
    assert run_command(root, "rebuild-index") == 0
    assert c.get(W + "/projects?view=favorites&tag=test").json()["items"][0]["tags"] == ["test"]
    key = c.post(path + "/versions").json()["id"]
    store = c.app.state.store
    p = store.load(pid)
    p.title = "changed"
    p.cost_credits = 123
    revision = store.save(p).revision
    assert c.post(path + "/versions/" + key + "/restore").json()["revision"] > revision
    assert store.load(pid).title != "changed" and store.load(pid).cost_credits == 123
    assert len(c.get(path + "/versions").json()) == 2
    assert c.delete(original).is_success
    assert run_command(root, "rebuild-index") == 0
    assert not c.get(W + "/projects").json()["items"]
    assert c.get(W + "/trash").json()[0]["id"] == pid
    trash = W + "/trash/" + pid
    assert c.post(trash + "/restore").is_success
    assert c.get(original).is_success
    assert c.delete(original).is_success
    assert c.delete(trash + "?confirm=no").status_code == 409
    with monkeypatch.context() as patch:

        def interrupt(path):
            (path / "project.json").unlink()
            raise PermissionError()

        patch.setattr("shotwright.api.routes.management.shutil.rmtree", interrupt)
        assert c.delete(trash + "?confirm=" + pid).status_code == 409
    assert c.get(W + "/trash").json()[0]["purging"]
    assert c.post(trash + "/restore").status_code == 409
    assert c.delete(trash + "?confirm=" + pid).is_success


def test_backup(managed, settings):
    c, pid = managed
    root = settings.storage_dir
    b = c.post(W + "/backups")
    assert b.is_success, b.text
    key = b.json()["id"]
    url = W + "/backups/" + key + "/restore"
    r = c.post(url)
    assert r.is_success, r.text
    restored = Path(r.json()["directory"])
    assert restored != root and (restored / pid / "project.json").is_file()
    with reader(restored) as db:
        assert db.execute("select count(*) from project_index").fetchone()[0] == 1
    (container(root) / key / "projects" / pid / "project.json").write_bytes(b"bad")
    assert c.post(url).status_code == 409


def test_search_without_fts(settings, monkeypatch):
    from alembic import op
    from sqlalchemy.exc import OperationalError

    execute = op.execute

    def unavailable(sql, *args, **kwargs):
        if "CREATE VIRTUAL TABLE project_fts" in str(sql):
            raise OperationalError(sql, {}, RuntimeError("no such module: fts5"))
        return execute(sql, *args, **kwargs)

    monkeypatch.setattr(op, "execute", unavailable)
    settings.database_mode = "on"
    with TestClient(create_app(settings)) as c:
        p = c.post(
            "/api/v2/projects",
            json={"mode": "split", "script": "测试长短词搜索", "voice": {"provider": "silent"}},
        ).json()
        assert c.get(W + "/projects", params={"q": "长短词"}).json()["items"][0]["id"] == p["id"]
        with reader(settings.storage_dir) as db:
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='project_fts'").fetchone()


def test_media_recovery_and_conflicts(managed, tmp_path):
    c, pid = managed
    store = c.app.state.store
    project = store.load(pid)
    original = tmp_path / "example.png"
    original.write_bytes(b"original")
    asset = store.add_asset(project, original, kind="image", source="upload")
    store.save(project)
    media = store.asset_path(project, asset.id)
    versions = W + "/projects/" + pid + "/versions"
    key = c.post(versions).json()["id"]
    assert c.post(versions).is_success
    history = store.project_dir(pid) / "history"
    assert len(list((history / "media").iterdir())) == 1
    restore = versions + "/" + key + "/restore"
    media.unlink()
    assert c.post(restore).is_success
    assert media.read_bytes() == b"original"
    revision = store.load(pid).revision
    media.write_bytes(b"conflict")
    assert c.post(restore).status_code == 409
    assert media.read_bytes() == b"conflict"
    assert store.load(pid).revision == revision
    media.unlink()
    (history / "media" / asset.sha256).write_bytes(b"broken")
    assert c.post(restore).status_code == 409
    assert not media.exists()
    (history / (key + ".json.gz")).write_bytes(b"broken")
    entries = c.get(versions).json()
    assert len(entries) == 3 and sum(bool(v.get("damaged")) for v in entries) == 1
    assert c.post(restore).status_code == 409


def test_backup_isolates_broken_manifest(managed, settings):
    c, pid = managed
    root = settings.storage_dir
    url = W + "/backups"
    key = c.post(url).json()["id"]
    other = c.post(url).json()["id"]
    (container(root) / key / "manifest.json").write_text("{", encoding="utf8")
    items = c.get(url).json()["items"]
    assert len(items) == 2 and items[-1]["damaged"]
    assert c.post(url + "/" + key + "/restore").status_code == 409
    assert not list(root.parent.glob("restored-*"))
    assert c.post(url + "/" + other + "/restore").is_success


def test_backup_refreshes_stale_catalog(managed, settings):
    from shotwright.db.engine import writer
    from shotwright.db.workspace_backup import create

    c, pid = managed
    root = settings.storage_dir
    assert c.get(W + "/projects").is_success
    with writer(root) as db:
        db.execute("UPDATE index_state SET mtime_ns=0 WHERE project_id=?", (pid,))
    with pytest.raises(ValueError, match="索引不一致"):
        create(root)
    assert not list(container(root).glob("*/manifest.json"))
    result = c.post(W + "/backups")
    assert result.is_success, result.text
    with reader(root) as db:
        stamp = db.execute("SELECT mtime_ns FROM index_state WHERE project_id=?", (pid,)).fetchone()[0]
        assert stamp == (root / pid / "project.json").stat().st_mtime_ns


def test_auto_backup_retention(managed, settings, monkeypatch):
    from shotwright.core.store import atomic_write_text
    from shotwright.db import maintenance

    c, pid = managed
    root = settings.storage_dir
    path = W + "/schedule"
    assert not c.get(path).json()["enabled"]
    assert c.put(path, json={"enabled": True, "keep": 0}).status_code == 422
    manual = c.post(W + "/backups").json()["id"]
    assert c.put(path, json={"enabled": True, "hours": 1, "keep": 1}).is_success
    maintenance.tick(c.app.state.catalog)
    state = maintenance.read(root)
    assert state.last and not state.error
    first = c.get(W + "/backups").json()["items"]
    assert len(first) == 2
    maintenance.tick(c.app.state.catalog)
    assert c.get(W + "/backups").json()["items"] == first
    state.last = 0
    atomic_write_text(maintenance.location(root), state.model_dump_json())
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise OSError("disk full")

        patch.setattr(maintenance.backups, "create", fail)
        maintenance.tick(c.app.state.catalog)
        assert maintenance.read(root).retry > 0
        assert c.get(W + "/backups").json()["items"] == first
    atomic_write_text(maintenance.location(root), state.model_dump_json())
    maintenance.tick(c.app.state.catalog)
    last = c.get(W + "/backups").json()["items"]
    assert len(last) == 2 and last != first
    assert [x["id"] for x in last if not x["automatic"]] == [manual]
    assert c.put(path, json={"enabled": False}).is_success


def test_maintenance_and_shared_history(managed, tmp_path):
    c, pid = managed
    store = c.app.state.store
    p = store.load(pid)
    file = tmp_path / "media.png"
    file.write_bytes(b"my media")
    asset = store.add_asset(p, file, kind="image", source="upload")
    store.save(p)
    for rebuild in ("true", "false"):
        r = c.post(W + "/maintenance?rebuild=" + rebuild)
        assert r.is_success, r.text
        assert r.json()["consistent"] and r.json()["project_index"] == 1
    path = W + "/projects/" + pid
    url = path + "/history-space"
    keys = [c.post(path + "/versions").json()["id"] for _ in range(2)]
    for key in keys:
        assert c.post(url).json()["unused"] == 0
        endpoint = path + "/versions/" + key
        assert c.delete(endpoint + "?confirm=wrong").status_code == 409
        assert c.delete(endpoint + "?confirm=" + key).is_success
    assert c.post(url).json()["unused"] == 8
    assert c.post(url + "?confirm=" + pid).json()["removed"] == 8
    assert c.post(url).json()["bytes"] == 0
    assert store.asset_path(p, asset.id).read_bytes() == b"my media"


def test_deleted_id_cannot_be_recreated_or_resaved(managed):
    from shotwright.core.store import ProjectNotFound, ProjectStore

    c, pid = managed
    store = c.app.state.store
    stale = store.load(pid)
    trash = W + "/trash/" + pid
    assert c.get(W + "/projects").is_success
    assert c.delete("/api/v2/projects/" + pid).is_success
    with pytest.raises(ProjectNotFound):
        store.create(stale)
    assert not store.project_dir(pid).exists()
    assert c.post(trash + "/restore").is_success
    assert c.delete("/api/v2/projects/" + pid).is_success
    assert c.delete(trash + "?confirm=" + pid).is_success
    other = ProjectStore(store.root)
    for revision in (stale.revision, 0):
        stale.revision = revision
        with pytest.raises(ProjectNotFound):
            other.save(stale)
    with pytest.raises(ProjectNotFound):
        c.app.state.jobs.submit(pid)
    assert not store.project_dir(pid).exists()
    assert c.get(W + "/projects").json()["items"] == []
    assert c.app.state.catalog.page("create", "", None, 20) == (0, [])


def test_stale_revision_and_recent_open(managed):
    from shotwright.core.store import RevisionConflict

    c, pid = managed
    store = c.app.state.store
    a, b = store.load(pid), store.load(pid)
    a.title = "latest"
    store.save(a)
    with pytest.raises(RevisionConflict):
        store.save(b)
    assert c.get("/api/v2/projects/" + pid).json()["title"] == "latest"
    assert not c.get(W + "/projects?view=recent").json()["items"]
    path = W + "/projects/" + pid + "/opened"
    assert c.post(path).json()["recorded"]
    assert not c.post(path).json()["recorded"]
    assert c.get(W + "/projects?view=recent").json()["items"][0]["id"] == pid


def test_migrated_backup(managed, tmp_path):
    import json
    import shutil

    from shotwright.db.workspace_backup import restore_copy

    c, pid = managed
    root = c.app.state.store.root
    key = c.post(W + "/backups").json()["id"]
    other = tmp_path / "other" / "projects"
    other.mkdir(parents=True)
    copy = container(other) / key
    shutil.copytree(container(root) / key, copy)
    with pytest.raises(ValueError):
        restore_copy(other, key)
    restored = Path(restore_copy(other, key, relocate=True)["directory"])
    assert restored.parent.parent == other.parent
    assert (restored / pid / "project.json").read_bytes() == (root / pid / "project.json").read_bytes()
    with reader(root) as a, reader(restored) as b:
        sql = "SELECT workspace_id FROM workspace_meta"
        assert a.execute(sql).fetchone() != b.execute(sql).fetchone()
    manifest = copy / "manifest.json"
    meta = json.loads(manifest.read_text(encoding="utf8"))
    meta["source_id"] = "wrong"
    manifest.write_text(json.dumps(meta), encoding="utf8")
    with pytest.raises(ValueError):
        restore_copy(other, key, relocate=True)
    assert len(list(other.parent.glob("restored-*"))) == 1


def test_backup_checks_before_copy(managed, monkeypatch):
    from shotwright.db import workspace_backup as wb
    from shotwright.db.engine import writer

    c, _ = managed
    root = c.app.state.store.root
    monkeypatch.setattr(wb.shutil, "copy2", lambda *_: pytest.fail("copy before preflight"))
    with writer(root) as db:
        db.execute(
            "INSERT INTO provider_requests VALUES ('r','p','s','video','mock',NULL,'unknown',1,1,'hash')"
        )
    with pytest.raises(ValueError, match="远程请求"):
        wb.create(root)
    with writer(root) as db:
        db.execute("DELETE FROM provider_requests")
    from types import SimpleNamespace

    monkeypatch.setattr(wb.shutil, "disk_usage", lambda *_: SimpleNamespace(free=0))
    with pytest.raises(ValueError, match="空间不足"):
        wb.create(root)


def test_scheduler_survives_failed_initial_index(store, monkeypatch):
    import threading

    from shotwright.db import maintenance
    from shotwright.db.catalog import Catalog

    bad = store.root / "broken" / "project.json"
    bad.parent.mkdir()
    bad.write_text("{")
    event = threading.Event()
    monkeypatch.setattr(maintenance, "tick", lambda _: event.set())
    catalog = Catalog(store, "on")
    catalog.start()
    try:
        catalog.worker.join(5)
        assert not catalog.ready and event.wait(5)
        bad.unlink()
        maintenance.sync(catalog)
        assert catalog.ready and catalog.scheduler.is_alive() and catalog.watcher.is_alive()
    finally:
        catalog.close()
    assert not catalog.scheduler.is_alive()


def test_restart_uses_existing_catalog(store, monkeypatch):
    from shotwright.core.models import Project
    from shotwright.db.catalog import Catalog, rebuild

    p = store.create(Project(title="before"))
    rebuild(store.root)
    p.title = "offline edit"
    store.save(p)
    monkeypatch.setattr("shotwright.db.catalog.rebuild", lambda *_: pytest.fail("full rebuild"))
    catalog = Catalog(store, "on")
    catalog.start()
    try:
        catalog.worker.join(5)
        assert catalog.ready
        assert catalog.page("create", "", None, 20)[1][0]["title"] == "offline edit"
    finally:
        catalog.close()


def test_rotation_excludes_other_workspaces(managed, tmp_path):
    import shutil

    from shotwright.db import maintenance, workspace_backup
    from shotwright.db.catalog import rebuild

    c, _ = managed
    local = c.app.state.store.root
    maintenance.sync(c.app.state.catalog)
    foreign = tmp_path / "second" / "projects"
    foreign.mkdir(parents=True)
    rebuild(foreign)
    imported = workspace_backup.create(foreign, automatic=True)["id"]
    shutil.copytree(container(foreign) / imported, container(local) / imported)
    workspace_backup.create(local, automatic=True)
    newest = workspace_backup.create(local, automatic=True)["id"]
    maintenance.rotate(local, 1)
    assert {x["id"] for x in workspace_backup.manifests(local)} == {imported, newest}


def test_failed_create_leaves_no_directory(store, monkeypatch):
    from shotwright.core.models import Project

    p = Project()

    def fail(*args):
        raise OSError("full")

    monkeypatch.setattr("shotwright.core.store.atomic_write_text", fail)
    with pytest.raises(OSError):
        store.create(p)
    assert not store.project_dir(p.id).exists()
    assert p.revision == 0


def test_archive_compact_and_mirror(managed, tmp_path, monkeypatch):
    from shotwright.db import maintenance
    from shotwright.db.engine import database_path

    c, pid = managed
    root = c.app.state.store.root
    target = tmp_path / "mirror"
    target.mkdir()
    monkeypatch.setenv("SHOTWRIGHT_BACKUP_MIRROR", str(target))
    maintenance.configure(root, maintenance.Policy(enabled=True))
    maintenance.tick(c.app.state.catalog)
    copy = next(target.glob("*/manifest.json"))
    assert maintenance.backups.read_manifest(copy.parent)["automatic"]
    for flag in ("false", "true"):
        result = c.post(W + "/maintenance/archive?compact=" + flag)
        assert result.is_success, result.text
        assert (database_path(root).parent / "backups" / result.json()["archive"]).is_file()
        report = c.post(W + "/maintenance").json()
        assert report["consistent"] and "jobs" in report["tables"]
        assert report["archives"][0]["size"] > 0
        assert report["reusable"] >= 0
        assert c.app.state.store.load(pid).id == pid
    assert c.get(W + "/maintenance/progress").json() is None
    assert c.post(W + "/requests/unknown/resume").status_code == 409


def test_manual_recovery(managed, monkeypatch, tmp_path):
    from shotwright.core.models import PendingTask
    from shotwright.db import requests as journal
    from shotwright.db.engine import writer
    from shotwright.providers.base import ProviderError
    from shotwright.services import visuals

    c, pid = managed
    store = c.app.state.store
    project = store.load(pid)
    shot = project.shots[0]
    shot.visual.pending = PendingTask(provider="fakevid", task_id="remote", kind="video_gen")
    store.save(project)
    with writer(store.root) as db:
        db.execute(
            "INSERT INTO provider_requests VALUES(?,?,?,?,?,?,'accepted',1,1,'hash')",
            ("r", pid, shot.id, "video_gen", "fakevid", "remote"),
        )
    url = W + "/requests/r/resume"
    calls = []

    def resume(store, settings, project, shot):
        calls.append(shot.visual.pending.task_id)
        if len(calls) == 1:
            raise ProviderError("offline")
        path = tmp_path / "result.mp4"
        path.write_bytes(b"video")
        return [
            store.add_asset(project, path, kind="video", source="fakevid", meta={"resumed_from": "remote"}).id
        ]

    monkeypatch.setattr(visuals, "resume_pending", resume)
    with journal.request_lock(store, pid, shot.id):
        assert c.post(url).status_code == 409
    assert c.post(url).status_code == 409
    assert store.load(pid).shots[0].visual.pending
    with monkeypatch.context() as patch:

        def fail_save(*args):
            raise OSError("disk full")

        patch.setattr(store, "save", fail_save)
        assert c.post(url).status_code == 409
        assert store.load(pid).shots[0].visual.pending
    assert c.post(url).json() == {"state": "completed"}
    assert c.post(url).status_code == 409
    assert calls == ["remote", "remote", "remote"]
    saved = store.load(pid)
    assert saved.shots[0].visual.selected in saved.assets
    with writer(store.root) as db:
        db.execute("UPDATE provider_requests SET state='accepted' WHERE id='r'")
    journal.restore_pending(store)
    assert store.load(pid).shots[0].visual.pending is None
    with journal.reader(store.root) as db:
        assert db.execute("SELECT state FROM provider_requests WHERE id='r'").fetchone() == ("completed",)


def test_retry_mirror_without_duplicate_backup(managed, tmp_path, monkeypatch):
    from shotwright.db import maintenance

    c, _ = managed
    catalog = c.app.state.catalog
    root = catalog.store.root
    target = tmp_path / "unmounted"
    monkeypatch.setenv("SHOTWRIGHT_BACKUP_MIRROR", str(target))
    maintenance.configure(root, maintenance.Policy(enabled=True))
    maintenance.tick(catalog)
    state = maintenance.read(root)
    key = state.pending_mirror
    assert key and state.retry and not target.exists()
    target.mkdir()
    state.retry = 0
    maintenance.location(root).write_text(state.model_dump_json(), encoding="utf8")
    maintenance.tick(catalog)
    assert (target / key / "manifest.json").is_file()
    assert not maintenance.read(root).pending_mirror
    assert len(maintenance.backups.manifests(root)) == 1


def test_rebuild_rolls_back_changed_snapshot(managed):
    import pytest

    from shotwright.db.engine import reader
    from shotwright.db.index import rebuild

    c, pid = managed
    root = c.app.state.store.root
    assert c.post(W + "/maintenance").is_success
    path = root / pid / "project.json"

    def race(phase, done, total):
        if phase == "write":
            path.write_bytes(path.read_bytes() + b" ")

    with pytest.raises(ValueError, match="回滚"):
        rebuild(root, progress=race)
    with reader(root) as db:
        assert db.execute("SELECT count(*) FROM project_index").fetchone() == (1,)


def test_mirror_failure_keeps_local_retention(managed, monkeypatch):
    from shotwright.db import maintenance

    c, _ = managed
    catalog = c.app.state.catalog
    root = catalog.store.root
    monkeypatch.setenv("SHOTWRIGHT_BACKUP_MIRROR", str(root))
    maintenance.configure(root, maintenance.Policy(enabled=True, keep=1))
    for _ in range(2):
        maintenance.tick(catalog)
        state = maintenance.read(root)
        assert state.pending_mirror and state.error
        state.last = state.retry = 0
        maintenance.location(root).write_text(state.model_dump_json(), encoding="utf8")
    assert len(maintenance.backups.manifests(root)) == 1
    with catalog.lock:
        assert c.post(W + "/maintenance/archive?compact=true").status_code == 409
