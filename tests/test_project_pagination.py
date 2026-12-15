import pytest
from fastapi.testclient import TestClient

from shotwright.api.app import create_app
from shotwright.core.models import Project
from shotwright.core.store import ProjectStore

PAGE = "/api/v2/projects/page"


@pytest.mark.parametrize("mode", ["off", "shadow", "on"])
def test_pages(settings, mode):
    settings.database_mode = mode
    app = create_app(settings)
    store = app.state.store
    with TestClient(app) as client:
        app.state.catalog.close()  # wait for the initial build before exercising the indexed path
        assert client.get(PAGE).json()["items"] == []
        for stamp, title in enumerate(("早期ABC%", "其他", "最近"), start=1):
            project = store.create(Project(title=title))
            project.updated_at = float(stamp)
            (store.project_dir(project.id) / "project.json").write_text(
                project.model_dump_json(), encoding="utf8"
            )
        store.create(Project(origin="cut", title="剪辑"))
        first = client.get(PAGE, params={"limit": 2}).json()
        assert first["total"] == 3
        assert [p["title"] for p in first["items"]] == ["最近", "其他"]
        token = first["next_cursor"]
        second = client.get(PAGE, params={"cursor": token}).json()
        assert not second["has_more"]
        assert second["items"][0]["title"] == "早期ABC%"
        assert client.get(PAGE, params={"q": "abc%"}).json()["items"] == second["items"]
        assert client.get(PAGE, params={"origin": "cut"}).json()["total"] == 1
        for bad in ({"cursor": token, "q": "x"}, {"cursor": "bad"}, {"limit": 101}, {"limit": 0}):
            assert client.get(PAGE, params=bad).status_code == 422
        assert len(client.get("/api/v2/projects").json()) == 4
        assert (store.root / ".shotwright").exists() == (mode != "off")


def test_warm_and_incremental(settings, monkeypatch):
    settings.database_mode = "on"
    app = create_app(settings)
    store = app.state.store
    other = ProjectStore(store.root)
    with TestClient(app) as client:
        app.state.catalog.close()  # wait for the initial build before exercising the indexed path
        project = store.create(Project(title="old"))
        first = client.get(PAGE).json()
        assert first["total"] == 1
        with monkeypatch.context() as patch:
            patch.setattr(store, "list", lambda: pytest.fail("full scan"))
            patch.setattr(ProjectStore, "load", lambda *a: pytest.fail("JSON read"))
            assert client.get(PAGE).json() == first
        project.title = "new"
        other.save(project)
        assert client.get(PAGE).json()["items"][0]["title"] == "new"
        assert store.load(project.id).revision == project.revision
        other.delete(project.id)
        assert client.get(PAGE).json()["items"] == []


def test_database_fallback(settings, monkeypatch):
    settings.database_mode = "on"
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.catalog.close()  # wait for the initial build before exercising the indexed path
        p = app.state.store.create(Project(title="仍可读"))

        def fail(*args):
            raise OSError

        monkeypatch.setattr("shotwright.db.catalog.reader", fail)
        assert client.get(PAGE).json()["items"][0]["id"] == p.id


def test_external_json_and_archive(store, tmp_path):
    from shotwright.db.catalog import Catalog
    from shotwright.services import archive

    catalog = Catalog(store, "on")
    project = store.create(Project(title="first"))

    def rows():
        return catalog.page("create", "", None, 20)[1]

    assert len(rows()) == 1
    path = store.project_dir(project.id) / "project.json"
    project.title = "changed externally"
    path.write_text(project.model_dump_json(), encoding="utf8")
    catalog.next_check = 0
    assert rows()[0]["title"] == project.title
    target = tmp_path / "export.zip"
    archive.export_project(store, project, target)
    copy = archive.import_project(store, target, title="copy")
    assert {p["id"] for p in rows()} == {project.id, copy.id}
    path.unlink()
    catalog.next_check = 0
    assert [p["id"] for p in rows()] == [copy.id]


def test_tied_cursor(settings):
    settings.database_mode = "on"
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.catalog.close()  # wait for the initial build before exercising the indexed path
        store = app.state.store
        for pid in ("z", "a", "b"):
            p = store.create(Project(id=pid))
            p.updated_at = 123.5
            (store.project_dir(pid) / "project.json").write_text(p.model_dump_json(), encoding="utf8")
        first = client.get(PAGE, params={"limit": 2}).json()
        last = client.get(PAGE, params={"cursor": first["next_cursor"]}).json()
        assert [p["id"] for p in first["items"] + last["items"]] == ["a", "b", "z"]
