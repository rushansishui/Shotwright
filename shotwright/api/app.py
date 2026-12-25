"""HTTP API（/api/v2）与前端静态文件。

启动：``shotwright serve``，或 ``uvicorn shotwright.api.app:create_app --factory``。
"""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager, nullcontext

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from filelock import Timeout
from starlette.exceptions import HTTPException as StarletteHTTPException

from shotwright import __version__
from shotwright.api import errors
from shotwright.api.context import ApiContext
from shotwright.api.durable_jobs import DurableJobs
from shotwright.api.jobs import JobManager
from shotwright.api.routes import (
    assets,
    generation,
    library,
    management,
    materials,
    postproduction,
    projects,
    renders,
    shots,
    studio,
    system,
    transcripts,
    workspace,
)
from shotwright.api.routes import settings as app_settings
from shotwright.config import ROOT_DIR, Settings, load_settings
from shotwright.core import limits
from shotwright.core.store import ProjectNotFound, ProjectStore, RevisionConflict
from shotwright.db import requests as request_journal
from shotwright.db.catalog import Catalog
from shotwright.logs import setup_logging
from shotwright.media import ffmpeg
from shotwright.providers.base import ChargeConfirmationRequired, ProviderError, RemoteTaskFailed
from shotwright.services import batch as batch_service
from shotwright.services import visuals

log = logging.getLogger("shotwright.api")

WEB_DIST = ROOT_DIR / "web" / "dist"


def _host_allowed(host_header: str, settings: Settings) -> bool:
    """校验 Host 头，阻止 DNS rebinding。

    只接受本机地址；``allowed_hosts`` 配置里可以额外放行（例如局域网部署时填的 IP）。
    没有 Host 头的请求（命令行工具、测试客户端）直接放行。
    """
    if not host_header:
        return True
    value = host_header.strip()
    if value.startswith("["):
        # [::1]:8000 或 [::1]
        hostname = value[1 : value.index("]")] if "]" in value else value.strip("[]")
    elif value.count(":") > 1:
        # 裸 IPv6（RFC 上 Host 头应当加方括号，这里宽容处理）
        hostname = value
    else:
        hostname = value.rsplit(":", 1)[0]
    allowed = {"localhost", "127.0.0.1", "::1"}
    allowed.update(item.lower() for item in settings.allowed_hosts)
    return hostname.lower() in allowed


def _origin_allowed(request: Request, settings: Settings) -> bool:
    """校验 Origin 头，挡住来自其他网页的跨站写请求。

    只读请求（GET / HEAD / OPTIONS）不检查：同源页面加载资源时不一定带 Origin。
    没有 Origin 头时放行（命令行、原生客户端、同源导航都不会带）。
    """
    origin = request.headers.get("origin", "")
    if not origin:
        return True
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    from urllib.parse import urlsplit

    host = (urlsplit(origin).hostname or "").lower()
    if not host:
        # "null"（沙箱 iframe、file://）这类来源一律拒绝写操作。
        return False
    allowed = {"localhost", "127.0.0.1", "::1"}
    allowed.update(item.lower() for item in settings.allowed_hosts)
    return host in allowed


def create_app(settings: Settings | None = None, *, job_manager: JobManager | None = None) -> FastAPI:
    settings = settings or load_settings()
    log_path = setup_logging(settings)
    log.info("Shotwright %s 启动，日志写入 %s", __version__, log_path)
    ffmpeg.configure(settings.ffmpeg, settings.ffprobe)
    store = ProjectStore(settings.storage_dir)
    catalog = Catalog(store, settings.database_mode)
    if settings.database_mode != "on":
        visuals.organize_all(store)
    # 一键生成的进度写在项目目录里，重启后能看出上次跑到哪。
    batch_service.configure(store)
    # 同时在跑的收费生成和本地识别各有上限，几个项目一起跑时不会一起猛打接口。
    limits.configure(ai=settings.ai_concurrency, asr=settings.asr_concurrency)
    degraded = False
    try:
        jobs = job_manager or (DurableJobs if settings.database_mode == "on" else JobManager)(store, settings)
    except Exception:  # noqa: BLE001 - allow file-based browsing without starting another queue
        if settings.database_mode != "on":
            raise
        log.exception("任务库初始化失败，仅允许浏览项目，请修复数据库后重启")
        degraded = True
        catalog.mode = "off"
        jobs = None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 启动后把上次没取回结果的收费任务捞回来，避免用户以为白花了钱。
        if degraded:
            yield
            return
        threading.Thread(target=_resume_all, name="shotwright-resume", daemon=True).start()
        catalog.start()
        if isinstance(jobs, DurableJobs):
            jobs.start()
        try:
            yield
        finally:
            jobs.shutdown()
            catalog.close()

    def _resume_all() -> None:
        """扫描所有项目里带 pending 的镜头，逐个继续轮询。

        恢复成功的素材要一并写回项目，否则登记到内存里的结果会随进程丢失。
        只有远端明确失败时才清掉 pending，暂时取不到结果时保留任务以便继续恢复。
        """
        if settings.database_mode == "on":
            request_journal.restore_pending(store)
        for project in store.list():
            if settings.database_mode == "on" and any(not a.folder for a in project.assets.values()):
                try:
                    with store.lock(project.id):
                        project = store.load(project.id)
                        store.organize_assets(project, visuals.asset_folder)
                except (ProjectNotFound, ValueError, OSError):
                    log.warning("跳过已变更或不可用的项目 %s", project.id)
                    continue
            pending_shots = [s for s in project.shots if s.visual.pending is not None]
            if not pending_shots:
                continue
            for shot in pending_shots:
                _resume_one(project, shot)

    def _resume_one(project, shot, rid=None):
        pending = shot.visual.pending
        if pending is None:
            return None
        guard = (
            request_journal.request_lock(store, project.id, shot.id)
            if settings.database_mode == "on"
            else nullcontext()
        )
        try:
            with guard:
                if store.load(project.id).shot(shot.id).visual.pending != pending:
                    return None
                task_id = pending.task_id
                if rid:
                    with request_journal.reader(store.root) as db:
                        if not db.execute(
                            """SELECT 1 FROM provider_requests WHERE id=? AND state='accepted'
                        AND kind='video_gen' AND project_id=? AND shot_id=? AND remote_id=? AND provider=?""",
                            (rid, project.id, shot.id, task_id, pending.provider),
                        ).fetchone():
                            return None
                recovered: list[str] = []
                try:
                    recovered = visuals.resume_pending(store, settings, project, shot)
                    if not recovered:
                        if rid:
                            raise HTTPException(409, "当前供应商不支持取回该任务，已保留记录")
                        return None
                except HTTPException:
                    raise
                except RemoteTaskFailed as exc:
                    log.warning("收费任务 %s 已在远端失败：%s", task_id, exc)
                except ProviderError as exc:
                    if rid:
                        raise HTTPException(409, "供应商暂未返回结果，请检查配置或稍后取回") from exc
                    log.warning(
                        "项目 %s 镜头 %s 的收费任务 %s 恢复失败：%s",
                        project.id,
                        shot.id,
                        task_id,
                        exc,
                    )
                    return None
                except Exception as exc:  # noqa: BLE001 - 后台线程不能因单个镜头崩掉
                    log.exception("恢复收费任务时出错：%s", exc)
                    return None
                try:
                    with store.lock(project.id):
                        latest = store.load(project.id)
                        try:
                            target = latest.shot(shot.id)
                        except KeyError:
                            return None
                        if target.visual.pending != pending:
                            return None
                        for asset_id in recovered:
                            if asset_id in project.assets:
                                latest.assets.setdefault(asset_id, project.assets[asset_id])
                        if recovered:
                            merged = [*target.visual.candidates]
                            for asset_id in recovered:
                                if asset_id not in merged:
                                    merged.append(asset_id)
                            target.visual.candidates = merged[-visuals.MAX_CANDIDATES :]
                            target.visual.selected = recovered[0]
                            known = {item.asset_id for item in target.visual.takes}
                            target.visual.takes = [
                                item
                                for item in target.visual.takes
                                if item.asset_id in target.visual.candidates
                            ] + [
                                item
                                for item in shot.visual.takes
                                if item.asset_id in recovered and item.asset_id not in known
                            ]
                            latest.cost_credits = round(
                                latest.cost_credits
                                + sum(item.cost for item in shot.visual.takes if item.asset_id in recovered),
                                4,
                            )
                        target.visual.pending = None
                        store.save(latest)
                        if settings.database_mode == "on":
                            request_journal.recovered(store, project.id, shot.id, task_id, bool(recovered))
                    return bool(recovered)
                except OSError as exc:
                    if rid:
                        raise HTTPException(409, "结果保存失败，请检查磁盘和权限后重试") from exc
                    log.warning("保存恢复结果失败：%s", exc)

        except Timeout as exc:
            if rid:
                raise HTTPException(409, "任务正在取回，请等待完成") from exc
            return None
        except KeyError:
            return None

    app = FastAPI(title="Shotwright", version=__version__, lifespan=lifespan)
    app.state.catalog = catalog
    app.state.settings, app.state.store, app.state.jobs = settings, store, jobs
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 本地服务只监听本机，但要防 DNS rebinding：浏览器访问恶意域名时，域名会
    # 解析到 127.0.0.1，随后以该域名作为 Host 发请求。校验 Host / Origin 阻止这种访问。
    @app.middleware("http")
    async def _check_host(request: Request, call_next):
        if not _host_allowed(request.headers.get("host", ""), settings):
            log.warning("拒绝来自 Host=%s 的请求", request.headers.get("host", ""))
            return JSONResponse(
                status_code=403, content={"detail": errors.translate("不允许的访问来源", request)}
            )
        # Origin 只在跨域写请求里出现；校验它可以挡住来自恶意网页的 CSRF。
        if not _origin_allowed(request, settings):
            log.warning("拒绝来自 Origin=%s 的 %s 请求", request.headers.get("origin", ""), request.method)
            return JSONResponse(
                status_code=403, content={"detail": errors.translate("不允许的访问来源", request)}
            )
        if (
            degraded
            and request.url.path.startswith("/api/v2/")
            and (
                request.method not in ("GET", "HEAD", "OPTIONS")
                or request.url.path.startswith(("/api/v2/workspace/", "/api/v2/renders/"))
                or request.url.path.endswith("/renders")
            )
        ):
            return JSONResponse(
                status_code=503, content={"detail": "数据库不可用，已暂停任务和编辑，请修复后重启"}
            )
        return await call_next(request)

    @app.exception_handler(RevisionConflict)
    async def _stale(request: Request, exc: RevisionConflict):
        return JSONResponse(status_code=409, content={"detail": "项目已被其他操作修改，请刷新后重试"})

    @app.exception_handler(ProjectNotFound)
    async def _not_found(request: Request, exc: ProjectNotFound):
        return JSONResponse(status_code=404, content={"detail": errors.translate("项目不存在", request)})

    @app.exception_handler(ChargeConfirmationRequired)
    async def _charge_required(request: Request, exc: ChargeConfirmationRequired):
        return JSONResponse(
            status_code=402,
            content={"detail": errors.translate(str(exc), request), "code": "confirm_charge"},
        )

    @app.exception_handler(ProviderError)
    async def _provider_error(request: Request, exc: ProviderError):
        log.warning("%s %s 失败：%s", request.method, request.url.path, exc)
        return JSONResponse(status_code=502, content={"detail": errors.translate(str(exc), request)})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        """HTTPException 的 detail 默认原样返回；这里补上英文对照。"""
        detail = exc.detail
        if isinstance(detail, str):
            detail = errors.translate(detail, request)
        return JSONResponse(status_code=exc.status_code, content={"detail": detail})

    api = APIRouter(prefix="/api/v2")
    ctx = ApiContext(settings=settings, store=store, jobs=jobs, catalog=catalog)
    for module in (
        system,
        app_settings,
        projects,
        shots,
        transcripts,
        generation,
        assets,
        library,
        studio,
        management,
        materials,
        postproduction,
        renders,
        workspace,
    ):
        module.register(api, ctx)

    @api.post("/workspace/requests/{rid}/resume")
    def resume_request(rid: str):
        if settings.database_mode != "on":
            raise HTTPException(409, "请启用 SQLite")
        with request_journal.reader(store.root) as db:
            row = db.execute(
                """SELECT project_id,shot_id FROM provider_requests WHERE id=?
                AND state='accepted' AND kind='video_gen' AND remote_id IS NOT NULL AND remote_id!=''""",
                (rid,),
            ).fetchone()
        if not row:
            raise HTTPException(409, "仅可取回已受理且有远程编号的视频")
        try:
            project = store.load(row[0])
            result = _resume_one(project, project.shot(row[1]), rid)
        except (KeyError, ProjectNotFound, OSError, ValueError) as exc:
            raise HTTPException(409, "项目或镜头已变化，请刷新") from exc
        if result is None:
            raise HTTPException(409, "未取回结果，请检查任务状态、服务配置或稍后重试")
        return {"state": "completed" if result else "failed"}

    app.include_router(api)

    @app.api_route(
        "/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False
    )
    def unknown_api(path: str):
        # 不存在的接口统一返回带说明的 JSON 404；有前端页面时也不会落到下面的静态文件上
        # （那里只会返回 405 Method Not Allowed）。没有构建前端（例如 CI）时行为一致。
        raise HTTPException(404, "接口不存在")

    if WEB_DIST.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="web")

    return app
