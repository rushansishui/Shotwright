"""SQLite-backed render queue. Only newly queued work can be executed."""

import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from hashlib import sha256

from shotwright.core.ids import new_id
from shotwright.core.models import validate_id
from shotwright.core.store import read_json
from shotwright.db.engine import reader, writer

from .jobs import IdempotencyConflict, Job, JobManager

log = logging.getLogger(__name__)
LEASE = 45
HEARTBEAT = 2


def encode(job):
    return json.dumps(asdict(job), ensure_ascii=False)


def decode(row):
    return Job(**json.loads(row[0])) if row else None


def event(db, job):
    db.execute(
        "INSERT INTO job_events(job_id,state,at,message) VALUES(?,?,?,?)",
        (job.id, job.state, time.time(), job.message[:300]),
    )


def insert(db, job):
    if db.execute(
        """INSERT OR IGNORE INTO jobs(id,project_id,request_key_hash,state,created,payload)
        VALUES (?,?,?,?,?,?)""",
        (job.id, job.project_id, job.request_key_hash, job.state, job.created_at, encode(job)),
    ).rowcount:
        event(db, job)
        return True
    return False


class DurableJobs(JobManager):
    def __init__(self, store, settings, executor=None):
        self.store, self.settings, self.root = store, settings, store.root
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="render")
        self._checks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="inspection")
        self.closed = threading.Event()
        self.wake = threading.Event()
        self._scheduled = set()
        self._lock = threading.Lock()
        self.worker = None
        self._import_history()

    def _import_history(self):
        history = []
        for path in (self.root / ".render-jobs").glob("*.json"):
            try:
                job = Job(**(read_json(path) or {}))
                if validate_id(job.id) != path.stem or not self.store.exists(job.project_id):
                    continue
                if job.state in ("queued", "running"):
                    self._interrupted(job)
                history.append(job)
            except (ValueError, TypeError, OSError):
                log.warning("跳过异常任务记录 %s", path.name)
        with writer(self.root) as db:
            for job in history:
                insert(db, job)

    def _interrupted(self, job):
        folder = self.store.project_dir(job.project_id) / "renders" / validate_id(job.id)
        result = read_json(folder / "render.json")
        job.finished_at = time.time()
        if result and (folder / "video.mp4").is_file():
            job.state, job.message, job.progress, job.result = "done", "完成", 1.0, result
        else:
            job.state, job.error, job.message = "failed", "执行中断", "任务已中断，未自动重复提交"

    def start(self):
        self.worker = threading.Thread(target=self._dispatch, daemon=True, name="render-dispatch")
        self.worker.start()

    def _dispatch(self):
        while not self.closed.is_set():
            try:
                with reader(self.root) as db:
                    expired = db.execute(
                        "SELECT payload,owner FROM jobs WHERE state='running' AND lease_until<?",
                        (time.time(),),
                    ).fetchall()
                    queued = db.execute(
                        "SELECT id FROM jobs WHERE state='queued' ORDER BY created,id LIMIT 50"
                    ).fetchall()
                for payload, owner in expired:
                    job = decode((payload,))
                    self._interrupted(job)
                    self.finish(job, owner, expired=True)
                for (jid,) in queued:
                    self._schedule(jid)
            except Exception:  # noqa: BLE001
                log.exception("任务调度失败，将重试")
            self.wake.wait(3)
            self.wake.clear()

    def _schedule(self, jid):
        with self._lock:
            if jid in self._scheduled or self.closed.is_set():
                return
            self._scheduled.add(jid)
        try:
            self._executor.submit(self._run, jid)
        except RuntimeError:
            with self._lock:
                self._scheduled.discard(jid)
            raise

    def submit(
        self,
        project_id,
        *,
        allow_paid=False,
        quality="final",
        sample=False,
        idempotency_key=None,
        validate_new=None,
        offline=False,
    ):
        if self.closed.is_set():
            raise RuntimeError("任务队列已关闭")
        if sample:
            allow_paid, quality = False, "draft"
        digest = sha256(idempotency_key.encode()).hexdigest() if idempotency_key else None
        job = Job(
            id=new_id(),
            project_id=project_id,
            allow_paid=allow_paid,
            quality=quality,
            sample=sample,
            request_key_hash=digest,
            offline=offline,
        )

        def existing(db):
            result = decode(
                db.execute(
                    "SELECT payload FROM jobs WHERE project_id=? AND request_key_hash=?", (project_id, digest)
                ).fetchone()
            )
            if result and (result.allow_paid, result.quality, result.sample, result.offline) != (
                allow_paid,
                quality,
                sample,
                offline,
            ):
                raise IdempotencyConflict("请求键已用于不同的渲染参数")
            return result

        if digest:
            with reader(self.root) as db:
                if old := existing(db):
                    return old
        with self.store.lock(project_id):
            self.store.load(project_id)
            if validate_new:
                validate_new()
            with writer(self.root) as db:
                if not insert(db, job):
                    if old := existing(db):
                        return old
                    raise RuntimeError("任务 ID 冲突")
        self._schedule(job.id)
        return self.get(job.id)

    def get(self, job_id):
        with reader(self.root) as db:
            return decode(db.execute("SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone())

    def list(self, project_id=None):
        with reader(self.root) as db:
            return [
                decode(r)
                for r in db.execute(
                    "SELECT payload FROM jobs WHERE (? IS NULL OR project_id=?) ORDER BY created DESC LIMIT 200",
                    (project_id, project_id),
                )
            ]

    def cancel(self, job_id):
        with writer(self.root) as db:
            job = decode(db.execute("SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone())
            if not job or job.state not in ("queued", "running"):
                return False
            job.message = "取消中"
            if job.state == "queued":
                job.state, job.message, job.finished_at = "cancelled", "已取消", time.time()
            db.execute(
                "UPDATE jobs SET cancel_requested=1,state=?,payload=? WHERE id=?",
                (job.state, encode(job), job_id),
            )
            event(db, job)
            return True

    def claim(self, jid, owner):
        with writer(self.root) as db:
            job = decode(
                db.execute(
                    "SELECT payload FROM jobs WHERE id=? AND state='queued' AND cancel_requested=0", (jid,)
                ).fetchone()
            )
            if not job:
                return None
            now = time.time()
            job.state, job.message = "running", "开始渲染"
            db.execute(
                "UPDATE jobs SET state='running',owner=?,lease_until=?,payload=? WHERE id=?",
                (owner, now + LEASE, encode(job), jid),
            )
            db.execute(
                "INSERT INTO job_attempts(job_id,owner,started,heartbeat,state) VALUES(?,?,?,?,'running')",
                (jid, owner, now, now),
            )
            event(db, job)
            return job

    def finish(self, job, owner, expired=False):
        with writer(self.root) as db:
            now = time.time()
            condition = "lease_until<?" if expired else "lease_until>=?"
            changed = db.execute(
                """UPDATE jobs SET state=?,payload=?,owner=NULL,lease_until=NULL
               WHERE id=? AND state='running' AND owner=? AND """
                + condition,
                (job.state, encode(job), job.id, owner, now),
            ).rowcount
            if changed:
                if job.state == "done" and job.result:
                    db.execute(
                        """INSERT OR REPLACE INTO renders VALUES (?,?,?,?,?,1)""",
                        (job.project_id, job.id, job.result.get("revision"), job.result.get("duration"), now),
                    )
                db.execute(
                    "UPDATE job_attempts SET ended=?,state=? WHERE job_id=? AND owner=?",
                    (now, job.state, job.id, owner),
                )
                event(db, job)
            return bool(changed)

    def _pulse(self, job, owner, stop, cancel):
        while not stop.wait(HEARTBEAT):
            if self.closed.is_set():
                cancel.set()
            try:
                with writer(self.root) as db:
                    now = time.time()
                    row = db.execute(
                        "SELECT cancel_requested FROM jobs WHERE id=? AND state='running' AND owner=? AND lease_until>=?",
                        (job.id, owner, now),
                    ).fetchone()
                    if not row:
                        cancel.set()
                        return
                    if row[0]:
                        cancel.set()
                    snapshot = asdict(job)
                    if snapshot["state"] == "running":
                        db.execute(
                            "UPDATE jobs SET lease_until=?,payload=? WHERE id=?",
                            (now + LEASE, json.dumps(snapshot), job.id),
                        )
                        db.execute(
                            "UPDATE job_attempts SET heartbeat=? WHERE job_id=? AND owner=?",
                            (now, job.id, owner),
                        )
            except Exception:  # noqa: BLE001
                log.exception("无法续约，停止任务 %s", job.id)
                cancel.set()
                return

    def _run(self, job_id):
        try:
            owner = uuid.uuid4().hex
            if self.closed.is_set() or not (job := self.claim(job_id, owner)):
                return
            stop, cancel = threading.Event(), threading.Event()
            pulse = threading.Thread(target=self._pulse, args=(job, owner, stop, cancel), daemon=True)
            pulse.start()
            try:
                self._execute(job, cancel)
            finally:
                stop.set()
                pulse.join()
            if self.finish(job, owner):
                self._queue_check(job)
        except Exception:  # noqa: BLE001
            log.exception("渲染任务 %s 持久化失败", job_id)
        finally:
            with self._lock:
                self._scheduled.discard(job_id)

    def _save_check(self, job):
        with writer(self.root) as db:
            db.execute("UPDATE jobs SET payload=? WHERE id=? AND state='done'", (encode(job), job.id))

    def shutdown(self):
        self._checks.shutdown(wait=False, cancel_futures=True)
        self.closed.set()
        self.wake.set()
        if self.worker:
            self.worker.join()
        self._executor.shutdown(wait=False, cancel_futures=True)
