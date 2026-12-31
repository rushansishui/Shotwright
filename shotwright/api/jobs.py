"""渲染任务队列（进程内执行，任务记录落盘）。

同一时间只渲染一个任务，其余排队；WebUI、API、CLI 提交的任务都在这里。
多进程或多机部署时可以换成 Redis 队列，接口保持不变。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from typing import Literal

from shotwright.config import Settings
from shotwright.core.ids import new_id
from shotwright.core.store import ProjectStore, read_json, write_json
from shotwright.pipeline.render import RenderCancelled, Renderer
from shotwright.services import spend

log = logging.getLogger(__name__)

JobState = Literal["queued", "running", "done", "failed", "cancelled"]

MAX_FINISHED_JOBS = 200
"""保留的已结束任务数；超过时按创建时间丢弃最旧的，避免长跑服务内存持续增长。"""


class IdempotencyConflict(ValueError):
    """同一项目的请求键已用于其他渲染参数。"""


@dataclass
class Job:
    id: str
    project_id: str
    state: JobState = "queued"
    progress: float = 0.0
    message: str = "排队中"
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    error: str | None = None
    result: dict | None = None
    allow_paid: bool = False
    quality: str = "final"
    """draft：低分辨率快速预览；final：正常成片。"""
    sample: bool = False
    """整片样片：先用免费方式把整片跑一遍，确认节奏和文案后再正式出片。"""

    offline: bool = False
    request_key_hash: str | None = field(default=None, repr=False)

    def to_dict(self) -> dict:
        data = asdict(self)
        del data["request_key_hash"]
        del data["offline"]
        return data


class JobManager:
    def __init__(self, store: ProjectStore, settings: Settings, executor: Executor | None = None):
        self.store = store
        self.settings = settings
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="render")
        self._checks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="inspection")
        self._jobs: dict[str, Job] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._history = store.root / ".render-jobs"
        self._restore()

    def _record(self, job: Job) -> None:
        write_json(self._history / f"{job.id}.json", asdict(job))

    def _restore(self) -> None:
        for path in self._history.glob("*.json"):
            raw = read_json(path)
            if raw is None:
                log.warning("无法读取渲染任务记录 %s", path.name)
                continue
            try:
                job = Job(**raw)
                if job.id != path.stem or not self.store.exists(job.project_id):
                    continue
                if job.state in ("queued", "running"):
                    output = self.store.project_dir(job.project_id) / "renders" / job.id
                    result = read_json(output / "render.json")
                    job.finished_at = time.time()
                    if result and (output / "video.mp4").is_file():
                        job.state, job.progress, job.message, job.result = "done", 1.0, "完成", result
                    else:
                        job.state, job.message = "failed", "服务重启，渲染任务已中断"
                        job.error = job.message
                    self._record(job)
                if job.result and job.result.get("inspection_state") in ("pending", "running"):
                    path_result = self.store.project_dir(job.project_id) / "renders" / job.id / "render.json"
                    saved = read_json(path_result)
                    if saved:
                        job.result = saved
                        if saved.get("inspection_state") in ("pending", "running"):
                            job.result["inspection_state"] = "failed"
                            write_json(path_result, job.result)
                        self._record(job)
                self._jobs[job.id] = job
            except (TypeError, ValueError):
                log.warning("忽略无效渲染任务记录 %s", path.name)
        self._prune()

    def submit(
        self,
        project_id: str,
        *,
        allow_paid: bool = False,
        quality: str = "final",
        sample: bool = False,
        idempotency_key: str | None = None,
        validate_new: Callable[[], None] | None = None,
    ) -> Job:
        if sample:
            # 样片永远不花钱：AI 镜头改用素材检索或纯色，先把节奏和文案确认下来。
            allow_paid, quality = False, "draft"
        key_hash = sha256(idempotency_key.encode("utf-8")).hexdigest() if idempotency_key else None
        with self._lock:
            if key_hash is not None:
                for existing in self._jobs.values():
                    if existing.project_id != project_id or existing.request_key_hash != key_hash:
                        continue
                    if (existing.allow_paid, existing.quality, existing.sample) != (
                        allow_paid,
                        quality,
                        sample,
                    ):
                        raise IdempotencyConflict("请求键已用于不同的渲染参数")
                    return existing
            if validate_new is not None:
                validate_new()
            job = Job(
                id=new_id(),
                project_id=project_id,
                allow_paid=allow_paid,
                quality=quality,
                sample=sample,
                request_key_hash=key_hash,
            )
            self._record(job)
            self._jobs[job.id] = job
            self._cancel[job.id] = threading.Event()
            self._prune()
        try:
            self._executor.submit(self._run, job.id)
        except RuntimeError:
            with self._lock:
                job.state, job.message, job.finished_at = "failed", "无法提交渲染任务", time.time()
                job.error = job.message
                self._record(job)
            raise
        return job

    def _prune(self) -> None:
        """丢弃最旧的已结束任务，只保留 :data:`MAX_FINISHED_JOBS` 个。调用方需持有锁。"""
        finished = [job for job in self._jobs.values() if job.state in ("done", "failed", "cancelled")]
        excess = len(finished) - MAX_FINISHED_JOBS
        if excess <= 0:
            return
        for job in sorted(finished, key=lambda item: item.created_at)[:excess]:
            (self._history / f"{job.id}.json").unlink(missing_ok=True)
            self._jobs.pop(job.id, None)
            self._cancel.pop(job.id, None)

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, project_id: str | None = None) -> list[Job]:
        with self._lock:
            jobs = [j for j in self._jobs.values() if project_id is None or j.project_id == project_id]
        return sorted(jobs, key=lambda j: j.created_at, reverse=True)

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            event = self._cancel.get(job_id)
            job = self._jobs.get(job_id)
            if event is None or job is None or job.state in ("done", "failed", "cancelled"):
                return False
            event.set()
            if job.state == "queued":
                job.state, job.message, job.finished_at = "cancelled", "已取消", time.time()
                self._record(job)
        return True

    def _run(self, job_id: str) -> None:
        with self._lock:
            # 已取消的排队任务可能在回调启动前被历史清理移除。
            job = self._jobs.get(job_id)
            cancel = self._cancel.get(job_id)
            if job is None or cancel is None or cancel.is_set():
                return
            job.state, job.message = "running", "开始渲染"
        self._execute(job, cancel)
        with self._lock:
            if job.id in self._jobs:
                self._record(job)
            self._prune()
        self._queue_check(job)

    def _execute(self, job: Job, cancel: threading.Event) -> None:
        log.info(
            "渲染任务 %s 开始：项目 %s，允许收费生成 %s",
            job.id,
            job.project_id,
            "是" if job.allow_paid else "否",
        )

        def progress(value: float, message: str) -> None:
            job.progress, job.message = round(value, 3), message

        try:
            renderer = Renderer(
                self.store,
                replace(self.settings, auto_fetch_visuals=False) if job.offline else self.settings,
                progress=progress,
                cancel=cancel,
                allow_paid=job.allow_paid,
                quality=job.quality,  # type: ignore[arg-type]
            )
            renderer.defer_inspection = True
            result = renderer.render(job.project_id, render_id=job.id)
        except RenderCancelled:
            job.state, job.message = "cancelled", "已取消"
            log.info("渲染任务 %s 已取消", job.id)
        except Exception as exc:  # noqa: BLE001 - 失败原因展示给用户
            job.state, job.error, job.message = "failed", str(exc) or type(exc).__name__, "渲染失败"
            log.exception("渲染任务 %s 失败", job.id)
        else:
            job.result = {**result.to_dict(), "created_at": time.time()}
            job.progress, job.message, job.state = 1.0, "完成", "done"
            try:
                if result.project_snapshot is not None:
                    spend.write_receipt(self.store, result.project_snapshot, result.render_id)
            except Exception:  # noqa: BLE001 - 回执写不出来不影响成片
                log.exception("渲染任务 %s 写花费回执失败", job.id)
            reused = sum(1 for s in result.stages if s.reused)
            log.info(
                "渲染任务 %s 完成：%.1f 秒成片，复用缓存 %d/%d，提示 %d 条",
                job.id,
                result.duration,
                reused,
                len(result.stages),
                len(result.warnings),
            )
            for warning in result.warnings:
                log.warning("渲染任务 %s：%s", job.id, warning)
        finally:
            job.finished_at = time.time()

    def _queue_check(self, job: Job) -> None:
        if job.state == "done" and job.result and job.result.get("inspection_state") == "pending":
            self._checks.submit(self._check_video, job)

    def _save_check(self, job: Job) -> None:
        with self._lock:
            if job.id in self._jobs:
                self._record(job)

    def _check_video(self, job: Job) -> None:
        from shotwright.services import inspect

        result = job.result
        if not result:
            return
        folder = self.store.project_dir(job.project_id) / "renders" / job.id
        timings = result["timings"]
        failed = False

        def progress(count: int, ok: bool) -> None:
            nonlocal failed
            failed = failed or not ok
            job.result = {**result, "inspection_state": "running", "checked": count}
            self._save_check(job)

        try:
            progress(0, True)
            issues = inspect.inspect_final(
                self.settings,
                folder / "video.mp4",
                [t["start"] for t in timings],
                [t["duration"] for t in timings],
                progress=progress,
            )
            warnings = list(result["warnings"])
            for item in issues:
                warnings.append(f"成片检查：镜头 {item['shot']}：{'；'.join(item['issues'])}")
            updated = {
                **result,
                "inspection": issues,
                "warnings": warnings,
                "inspection_state": "partial" if failed else "done",
            }
        except Exception:
            log.exception("成片 %s 后台核查失败", job.id)
            updated = {**result, "inspection_state": "failed"}
        try:
            with self.store.lock(job.project_id):
                path = folder / "render.json"
                if not path.is_file():
                    return
                write_json(path, updated)
                job.result = updated
                self._save_check(job)
        except Exception:
            job.result = {**result, "inspection_state": "failed"}
            log.exception("成片 %s 保存核查结果失败", job.id)

    def shutdown(self) -> None:
        self._checks.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            for event in self._cancel.values():
                event.set()
        self._executor.shutdown(wait=False, cancel_futures=True)
