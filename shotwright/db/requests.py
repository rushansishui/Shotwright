"""Record visual generation before a network call. Never replay an ambiguous submission."""

import hashlib
import sqlite3
import time
import uuid

from filelock import FileLock, Timeout

from shotwright.core.models import PendingTask
from shotwright.providers.base import ProviderError, ReferenceImagesUnsupported, RemoteTaskFailed

from .engine import database_path, reader, writer


def request_lock(store, pid, sid):
    digest = hashlib.sha256(f"{pid}:{sid}".encode()).hexdigest()
    return FileLock(database_path(store.root).parent / f"call-{digest}.lock", timeout=0)


def transition(db, rid, state, remote=None):
    now = time.time()
    if state in ("failed", "unknown"):
        db.execute(
            """INSERT OR IGNORE INTO cost_records
            (event_key,project_id,provider,model,category,currency,estimate,created)
            SELECT 'review:'||id,project_id,provider,model,'review','CNY',0,started
            FROM model_calls WHERE id=?""",
            (rid,),
        )
    db.execute(
        "UPDATE provider_requests SET state=?,updated=?,remote_id=coalesce(?,remote_id) WHERE id=?",
        (state, now, remote, rid),
    )
    db.execute(
        "UPDATE model_calls SET state=?,finished=? WHERE id=?",
        (state, None if state == "accepted" else now, rid),
    )


def tracked_generate(store, settings, pid, sid, kind, provider_id, generate):
    if settings.database_mode != "on":
        return generate
    provider_id = provider_id or kind
    model = settings.provider_settings(kind, provider_id).get("model", provider_id)

    def submit(prompt, **kwargs):
        try:
            with request_lock(store, pid, sid):
                return execute(prompt, kwargs)
        except Timeout as exc:
            raise ProviderError("该镜头正在提交或恢复任务") from exc

    def execute(prompt, kwargs):
        rid = uuid.uuid4().hex
        now = time.time()
        fingerprint = hashlib.sha256(str(prompt).encode()).hexdigest()
        try:
            with store.lock(pid), writer(store.root) as db:
                store.load(pid)
                db.execute(
                    "INSERT INTO provider_requests VALUES(?,?,?,?,?,NULL,'submitting',?,?,?)",
                    (rid, pid, sid, kind, provider_id, now, now, fingerprint),
                )
                db.execute(
                    "INSERT INTO model_calls VALUES(?,?,?,?,?,?,NULL,'submitting',?,?,NULL,NULL)",
                    (
                        rid,
                        pid,
                        provider_id,
                        model,
                        kind,
                        now,
                        kwargs.get("duration"),
                        int(kind == "image_gen"),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ProviderError("该镜头有尚未确认的请求，请先在工作区核对，避免重复扣费") from exc
        callback = kwargs.get("on_task")
        accepted = False
        if callback:

            def received(task_id):
                nonlocal accepted
                with writer(store.root) as db:
                    transition(db, rid, "accepted", task_id)
                accepted = True
                callback(task_id)

            kwargs["on_task"] = received
        try:
            result = generate(prompt, **kwargs)
        except (RemoteTaskFailed, ReferenceImagesUnsupported):
            with writer(store.root) as db:
                transition(db, rid, "failed")
            raise
        except BaseException:
            if not accepted:
                with writer(store.root) as db:
                    transition(db, rid, "unknown")
            raise
        with writer(store.root) as db:
            transition(db, rid, "completed")
        return result

    return submit


def restore_pending(store):
    """Repair the crash window between recording an ID and saving the shot."""
    with reader(store.root) as db:
        records = db.execute("""SELECT id,project_id,shot_id,state,provider,remote_id
            FROM provider_requests WHERE state IN ('submitting','accepted')""").fetchall()
    for rid, pid, sid, state, provider, remote in records:
        try:
            with request_lock(store, pid, sid):
                with reader(store.root) as db:
                    if not db.execute(
                        "SELECT 1 FROM provider_requests WHERE id=? AND state=?", (rid, state)
                    ).fetchone():
                        continue
                if state == "submitting":
                    with writer(store.root) as db:
                        transition(db, rid, "unknown")
                elif remote:
                    with store.lock(pid):
                        project = store.load(pid)
                        visual = project.shot(sid).visual
                        if visual.pending is None:
                            # The project save can commit just before the journal update.
                            if any(
                                (asset := project.assets.get(aid)) is not None
                                and asset.source == provider
                                and asset.meta.get("resumed_from") == remote
                                and store.asset_path(project, aid).is_file()
                                for aid in visual.candidates
                            ):
                                with writer(store.root) as db:
                                    transition(db, rid, "completed")
                                continue
                            visual.pending = PendingTask(provider=provider, task_id=remote, kind="video_gen")
                            store.save(project)
        except (Timeout, KeyError, ValueError, OSError):
            continue


def recovered(store, pid, sid, remote, success):
    with writer(store.root) as db:
        for (rid,) in db.execute(
            """SELECT id FROM provider_requests WHERE project_id=? AND shot_id=?
                AND remote_id=? AND state='accepted'""",
            (pid, sid, remote),
        ).fetchall():
            transition(db, rid, "completed" if success else "failed")


def llm_observer(root, provider):
    """Provider usage when reported. Never persist a prompt, response or credential."""

    def observe(model, started, state, usage):
        try:
            with writer(root) as db:
                db.execute(
                    """INSERT INTO model_calls VALUES(?,?,?,?,?,?,?,?,NULL,NULL,?,?)""",
                    (
                        uuid.uuid4().hex,
                        "",
                        provider,
                        model,
                        "llm",
                        started,
                        time.time(),
                        state,
                        usage.get("prompt_tokens", usage.get("input_tokens")),
                        usage.get("completion_tokens", usage.get("output_tokens")),
                    ),
                )
        except Exception:  # noqa: BLE001 - do not retry a completed model call for a statistics failure
            import logging

            logging.getLogger(__name__).exception("无法记录模型用量")

    return observe
