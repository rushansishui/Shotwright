import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

import pytest
from fastapi.testclient import TestClient

from shotwright.api.app import create_app
from shotwright.api.durable_jobs import DurableJobs
from shotwright.api.jobs import IdempotencyConflict, Job
from shotwright.core.models import Project, Shot
from shotwright.core.store import write_json
from shotwright.db.engine import reader, writer
from shotwright.db.index import rebuild
from shotwright.db.requests import restore_pending, tracked_generate
from shotwright.db.resources import financials, reconcile, record_charge
from shotwright.providers.base import ProviderError


class Manual:
    def __init__(self):
        self.calls = []

    def submit(self, fn, *args):
        self.calls.append((fn, args))

    def shutdown(self, **kwargs):
        pass


def test_claim_lease_and_idempotency(store, settings):
    p = store.create(Project())
    one = DurableJobs(store, settings, Manual())
    two = DurableJobs(store, settings, Manual())
    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(lambda m: m.submit(p.id, idempotency_key="render").id, (one, two)))
    assert ids[0] == ids[1]
    with pytest.raises(IdempotencyConflict):
        two.submit(p.id, allow_paid=True, idempotency_key="render")
    job = one.claim(ids[0], "one")
    assert job and two.claim(job.id, "two") is None
    assert two.cancel(job.id)
    job.state = "cancelled"
    assert not two.finish(job, "two")
    assert one.finish(job, "one")
    assert not one.finish(job, "one")
    assert two.get(job.id).state == "cancelled"
    expired = one.submit(p.id)
    lost = one.claim(expired.id, "lost")
    with writer(store.root) as db:
        db.execute("UPDATE jobs SET lease_until=0")
    lost.state = "done"
    assert not one.finish(lost, "lost")
    two._interrupted(lost)
    assert two.finish(lost, "lost", expired=True)
    assert one.get(lost.id).state == "failed"


def test_legacy_no_execution(store, settings):
    p = store.create(Project())
    job = Job("legacy", p.id, allow_paid=True)
    write_json(store.root / ".render-jobs" / "legacy.json", asdict(job))
    for _ in range(2):
        executor = Manual()
        jobs = DurableJobs(store, settings, executor)
        assert len(jobs.list()) == 1 and jobs.get("legacy").state == "failed"
        assert not executor.calls
    with reader(store.root) as db:
        assert db.execute("SELECT count(*) FROM job_events").fetchone()[0] == 1


def test_task_center_results_and_paid_retry_guard(store, settings):
    settings.database_mode = "on"
    project = store.create(Project(title="Task center"))
    paid = Job("paid", project.id, state="failed", allow_paid=True, error="interrupted")
    done = Job(
        "done", project.id, state="done", finished_at=100, result={"render_id": "film", "duration": 23}
    )
    for job in (paid, done):
        write_json(store.root / ".render-jobs" / f"{job.id}.json", asdict(job))
    executor = Manual()
    queue = DurableJobs(store, settings, executor)
    with writer(store.root) as db:
        db.execute(
            "INSERT INTO provider_requests VALUES ('gen',?,'shot','image_gen','demo',NULL,'completed',1,2,'hash')",
            (project.id,),
        )
    with TestClient(create_app(settings, job_manager=queue)) as client:
        path = "/api/v2/workspace/jobs"
        result = client.get(path).json()
        jobs = {item["id"]: item for item in result["items"]}
        assert jobs["done"]["render_id"] == "film"
        assert jobs["done"]["duration"] == 23
        assert jobs["done"]["finished"] == 100
        assert jobs["paid"]["error"] == "interrupted"
        assert result["generation"][0]["id"] == "gen"
        assert not result["pending"]
        assert client.post(path + "/paid/retry").status_code == 409
        assert not executor.calls


def test_request_unknown_and_callback_crash(store, settings):
    settings.database_mode = "on"
    shot = Shot(text="test")
    p = store.create(Project(shots=[shot]))
    sent = []

    def ambiguous(text):
        sent.append(text)
        raise TimeoutError

    generate = tracked_generate(store, settings, p.id, shot.id, "image_gen", "fakeimg", ambiguous)
    with pytest.raises(TimeoutError):
        generate("private text")
    with pytest.raises(ProviderError):
        generate("private text")
    assert len(sent) == 1

    def accepted(text, on_task):
        on_task("remote123")

    def crash(task):
        raise RuntimeError

    video = tracked_generate(store, settings, p.id, shot.id, "video_gen", "fakevid", accepted)
    with pytest.raises(RuntimeError):
        video("private", on_task=crash)
    restore_pending(store)
    restore_pending(store)
    assert store.load(p.id).shot(shot.id).visual.pending.task_id == "remote123"
    with reader(store.root) as db:
        assert sorted(db.execute("SELECT state FROM provider_requests").fetchall()) == [
            ("accepted",),
            ("unknown",),
        ]
        assert "private" not in str(db.execute("SELECT * FROM provider_requests").fetchall())


def test_media_and_costs(store, settings, tmp_path):
    settings.database_mode = "on"
    image = tmp_path / "test.png"
    image.write_bytes(b"content")
    projects = []
    for title in ("first", "second"):
        p = store.create(Project(title=title, cost_credits=2))
        asset = store.add_asset(p, image, kind="image", source="upload", meta={"author": "Alice"})
        projects.append(store.save(p))
        for rid in ("r1", "r2"):
            folder = store.render_dir(p.id, rid)
            write_json(folder / "cost.json", {"total": 2, "currency": "CNY"})
            write_json(folder / "render.json", {"render_id": rid, "revision": 1})
    for _ in range(2):
        assert not rebuild(store.root)["errors"]
    with TestClient(create_app(settings)) as client:
        base = "/api/v2/workspace"
        assets = client.get(base + "/assets?q=ALICE&status=duplicates").json()["items"]
        assert len(assets) == 2
        assert client.get(base + "/costs").json()["totals"][0]["net_micros"] == 4000000
        store.asset_path(p, asset.id).unlink()
        store.invalidate_summary(p.id)
        assert len(client.get(base + "/assets?status=missing").json()["items"]) == 1
        assert client.get(base + "/jobs").status_code == 200
        with writer(store.root) as db:
            for _ in range(2):
                record_charge(db, "event", p.id, "fake", "unit", "image_gen", 1.5, time.time(), "USD")
            reconcile(db, "event", 1200000, 200000)
            report = financials(db, p.id)
            assert {r["currency"]: r["net_micros"] for r in report["totals"]} == {
                "USD": 1000000,
                "CNY": 2000000,
            }
            assert db.execute("SELECT count(*) FROM renders").fetchone()[0] == 4


def test_old_catalog_upgrade_and_backup(store):
    import sqlite3
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import URL, create_engine

    from shotwright.db import engine

    path = engine.database_path(store.root)
    path.parent.mkdir(parents=True)
    config = Config()
    config.set_main_option("script_location", str(Path(engine.__file__).with_name("migrations")))
    old = create_engine(URL.create("sqlite", database=str(path)))
    with old.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0001")
        conn.exec_driver_sql("INSERT INTO workspace_meta VALUES(1,'w',?,0)", (str(store.root),))
    old.dispose()
    rebuild(store.root)
    with reader(store.root) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("0004",)
    (backup,) = (path.parent / "backups").glob("*.db")
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("0001",)


def test_llm_usage(store, monkeypatch):
    import httpx

    from shotwright.db.requests import llm_observer
    from shotwright.providers.llm.openai_compat import OpenAICompatibleLLM

    instance = OpenAICompatibleLLM({"api_key": "test-credential"})
    instance.usage_observer = llm_observer(store.root, "mock")
    monkeypatch.setattr(
        instance,
        "_post",
        lambda *_: httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "answer"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            },
        ),
    )
    assert instance.complete([{"role": "user", "content": "private prompt"}]) == "answer"
    with reader(store.root) as db:
        assert db.execute("SELECT input_tokens,output_tokens FROM model_calls").fetchone() == (12, 8)


def test_queued_recovery_and_cancellation(store, settings, monkeypatch):
    from shotwright.pipeline.render_types import RenderResult

    p = store.create(Project())
    old = DurableJobs(store, settings, Manual())
    queued = old.submit(p.id)
    cancelled = old.submit(p.id)
    assert old.cancel(cancelled.id)
    executed = []

    def render(self, project_id, render_id):
        executed.append(render_id)
        return RenderResult(render_id, project_id, 1, "video.mp4", None, 1.0, [], [])

    monkeypatch.setattr("shotwright.api.jobs.Renderer.render", render)
    current = DurableJobs(store, settings)
    current.start()
    try:
        for _ in range(100):
            if current.get(queued.id).state == "done":
                break
            time.sleep(0.05)
        assert current.get(queued.id).state == "done"
        assert current.get(cancelled.id).state == "cancelled"
        assert executed == [queued.id]
        with reader(store.root) as db:
            assert db.execute(
                "SELECT state FROM job_events WHERE job_id=? ORDER BY id", (queued.id,)
            ).fetchall() == [("queued",), ("running",), ("done",)]
    finally:
        current.shutdown()


def test_restore_never_replays_queued_task(store, settings):
    from shotwright.db.index import backup_database, restore_database

    p = store.create(Project())
    queue = DurableJobs(store, settings, Manual())
    job = queue.submit(p.id, allow_paid=True)
    with reader(store.root) as db:
        backup = backup_database(store.root, db)
    queue.cancel(job.id)
    with pytest.raises(ValueError, match="备份含"):
        restore_database(store.root, backup)
    assert queue.get(job.id).state == "cancelled"


def test_unavailable_queue_preserves_browsing(store, settings):
    settings.database_mode = "on"
    p = store.create(Project())
    with writer(store.root) as db:
        db.execute("UPDATE alembic_version SET version_num='9999'")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v2/projects/page").json()["total"] == 1
        assert client.post(f"/api/v2/projects/{p.id}/renders", json={}).status_code == 503
