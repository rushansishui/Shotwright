"""Workspace queries over the local SQLite catalog."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from shotwright.api.context import ApiContext
from shotwright.db.engine import reader, writer
from shotwright.db.requests import transition
from shotwright.db.resources import financials, media, reconcile, rows


class Settlement(BaseModel):
    confirmed_micros: int = Field(ge=0, le=10**15)
    refund_micros: int = Field(default=0, ge=0, le=10**15)


def register(api: APIRouter, ctx: ApiContext):
    root = ctx.store.root

    def enabled():
        if ctx.settings.database_mode != "on":
            raise HTTPException(409, "工作区需要开启 SQLite (database.mode = on)")

    def sync():
        enabled()
        with ctx.catalog.lock:
            ctx.catalog._sync()

    @api.get("/workspace/assets")
    def assets(
        q: str = Query("", max_length=512),
        kind: Literal["", "image", "video", "audio"] = "",
        status: Literal["", "duplicates", "missing"] = "",
        limit: int = Query(36, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ):
        sync()
        with reader(root) as db:
            data = media(db, q.strip(), kind, status, limit + 1, offset)
            return {"items": data[:limit], "has_more": len(data) > limit}

    @api.get("/workspace/costs")
    def costs(project_id: str = ""):
        sync()
        with reader(root) as db:
            db.execute("BEGIN")
            return financials(db, project_id)

    @api.put("/workspace/costs/{key}")
    def settlement(key: str, body: Settlement):
        enabled()
        if body.refund_micros > body.confirmed_micros:
            raise HTTPException(422, "退款不能超过确认金额")
        with writer(root) as db:
            if not reconcile(db, key, body.confirmed_micros, body.refund_micros):
                raise HTTPException(404, "没有对应费用记录")
        return {"ok": True}

    @api.get("/workspace/jobs")
    def jobs():
        enabled()
        with reader(root) as db:
            data = rows(
                db,
                """SELECT j.id,j.project_id,j.state,j.created,j.cancel_requested,
            json_extract(j.payload,'$.finished_at') AS finished,
            json_extract(j.payload,'$.error') AS error,
            json_extract(j.payload,'$.result.render_id') AS render_id,
            json_extract(j.payload,'$.result.duration') AS duration,
            p.title,json_extract(j.payload,'$.allow_paid') AS allow_paid,json_extract(j.payload,'$.progress') AS progress,json_extract(j.payload,'$.message') AS message
            FROM jobs j LEFT JOIN project_index p ON p.project_id=j.project_id
            ORDER BY j.state IN ('running','queued') DESC, j.created DESC LIMIT 200""",
            )
            pending = rows(
                db,
                """SELECT id,project_id,shot_id,provider,kind,remote_id,state,updated
            FROM provider_requests WHERE state IN ('unknown','accepted','submitting') ORDER BY updated DESC""",
            )
            generation = rows(
                db,
                """SELECT r.id,r.project_id,r.shot_id,r.provider,r.kind,r.remote_id,r.state,
                r.created,r.updated,p.title FROM provider_requests r
                LEFT JOIN project_index p ON p.project_id=r.project_id
                ORDER BY r.updated DESC LIMIT 200""",
            )
            return {"items": data, "pending": pending, "generation": generation}

    @api.get("/workspace/jobs/{job_id}")
    def history(job_id: str):
        enabled()
        with reader(root) as db:
            return {
                "events": rows(
                    db, "SELECT state,at,message FROM job_events WHERE job_id=? ORDER BY id", (job_id,)
                ),
                "attempts": rows(
                    db,
                    "SELECT started,heartbeat,ended,state FROM job_attempts WHERE job_id=? ORDER BY id",
                    (job_id,),
                ),
            }

    @api.post("/workspace/jobs/{job_id}/retry")
    def retry(job_id: str):
        enabled()
        job = ctx.jobs.get(ctx.id(job_id))
        if not job or not ctx.store.exists(job.project_id):
            raise HTTPException(404, "找不到任务或项目")
        if job.state not in ("failed", "cancelled") or job.allow_paid:
            raise HTTPException(409, "仅允许重新执行已结束的非付费失败或取消任务")
        return ctx.jobs.submit(
            job.project_id,
            quality=job.quality,
            sample=job.sample,
            offline=job.offline,
            idempotency_key="retry:" + job.id,
        ).to_dict()

    @api.post("/workspace/requests/{rid}/resolve")
    def resolve(rid: str, outcome: Literal["failed", "completed"]):
        enabled()
        with writer(root) as db:
            if not db.execute(
                "SELECT 1 FROM provider_requests WHERE id=? AND state='unknown'", (rid,)
            ).fetchone():
                raise HTTPException(409, "仅可核对状态不明的请求")
            transition(db, rid, outcome)
        return {"ok": True}
