"""渲染任务和成片下载。"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from shotwright.api.context import ApiContext
from shotwright.api.jobs import IdempotencyConflict
from shotwright.api.responses import temporary_file_response
from shotwright.api.schemas import RenderRequest
from shotwright.core.store import ProjectNotFound, read_json, sha256_file, write_json
from shotwright.providers import registry
from shotwright.providers.base import ProviderError
from shotwright.services import publish, readiness, spend
from shotwright.services import studio as studio_service


class ProductShotReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["pass", "reject"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class ProductReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    shots: dict[str, ProductShotReview] = Field(min_length=1, max_length=60)


def register(api: APIRouter, ctx: ApiContext) -> None:
    store = ctx.store
    jobs = ctx.jobs
    _id = ctx.id

    # ---- 渲染 ---------------------------------------------------------------

    @api.post("/projects/{project_id}/renders", status_code=202)
    def start_render(
        project_id: str,
        body: RenderRequest | None = None,
        idempotency_key: Annotated[
            str | None, Header(alias="Idempotency-Key", max_length=128, pattern=r"^[!-~]+$")
        ] = None,
    ):
        """``confirm_charge: true`` 时，没有画面的 AI 镜头会提交收费生成；否则改用素材检索。

        ``sample: true`` 是整片样片：一律不收费、用草稿档，先把整片跑一遍确认节奏和文案。
        """
        if not store.exists(_id(project_id)):
            raise ProjectNotFound(project_id)
        body = body or RenderRequest()

        def validate_new() -> None:
            if (
                body.confirm_charge
                and not body.sample
                and readiness.generation_locked(store.load(project_id))
            ):
                raise HTTPException(409, readiness.LOCKED_MESSAGE)

        try:
            return jobs.submit(
                project_id,
                allow_paid=body.confirm_charge and not body.sample,
                quality=body.quality,
                sample=body.sample,
                idempotency_key=idempotency_key,
                validate_new=validate_new,
            ).to_dict()
        except IdempotencyConflict as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get("/projects/{project_id}/renders")
    def list_renders(project_id: str):
        directory = store.project_dir(_id(project_id)) / "renders"
        finished = []
        if directory.is_dir():
            for child in directory.iterdir():
                data = read_json(child / "render.json")
                if data:
                    finished.append({**data, "created_at": data.get("created_at", child.stat().st_mtime)})
        finished.sort(key=lambda item: item["created_at"], reverse=True)
        return {"jobs": [j.to_dict() for j in jobs.list(project_id)], "renders": finished}

    @api.get("/renders/{job_id}")
    def get_job(job_id: str):
        job = jobs.get(_id(job_id))
        if job is None:
            raise HTTPException(404, "任务不存在")
        return job.to_dict()

    @api.post("/renders/{job_id}/cancel")
    def cancel_job(job_id: str):
        if not jobs.cancel(_id(job_id)):
            raise HTTPException(409, "任务已结束或不存在")
        return {"ok": True}

    @api.get("/projects/{project_id}/renders/{render_id}/product-review")
    def get_product_review(project_id: str, render_id: str):
        with store.lock(_id(project_id)):
            project = store.load(project_id)
            directory = store.project_dir(project_id) / "renders" / _id(render_id)
            review = read_json(directory / "product-review.json")
            if not review:
                raise HTTPException(404, "此成片还没有商品审核记录")
            current, _ = studio_service.current_product_review(store, project, render_id)
            review["current"] = current is not None
            return review

    @api.put("/projects/{project_id}/renders/{render_id}/product-review")
    def save_product_review(project_id: str, render_id: str, body: ProductReview):
        with store.lock(_id(project_id)):
            project = store.load(project_id)
            directory = store.project_dir(project_id) / "renders" / _id(render_id)
            output = read_json(directory / "render.json")
            video = directory / "video.mp4"
            if not output or not video.is_file():
                raise HTTPException(404, "成片不存在")
            if output["revision"] != project.revision:
                raise HTTPException(409, "项目已修改，请重新渲染后审核")
            if project.product_ad is None or set(body.shots) != set(project.product_ad.sources):
                raise HTTPException(422, "请逐一审核所有受保护商品镜头")
            review = {
                **body.model_dump(mode="json"),
                "render_id": render_id,
                "revision": project.revision,
                "video_sha256": sha256_file(video),
                "approved": all(shot.verdict == "pass" for shot in body.shots.values()),
                "reviewed_at": time.time(),
            }
            write_json(directory / "product-review.json", review)
            return {**review, "current": True}

    @api.get("/projects/{project_id}/renders/{render_id}/{name}")
    def render_file(project_id: str, render_id: str, name: str):
        if name not in ("video.mp4", "subtitles.srt"):
            raise HTTPException(404, "文件不存在")
        path = store.project_dir(_id(project_id)) / "renders" / _id(render_id) / name
        if not path.is_file():
            raise HTTPException(404, "文件不存在")
        media_type = "video/mp4" if name.endswith(".mp4") else "application/x-subrip"
        return FileResponse(path, media_type=media_type, filename=f"shotwright-{render_id}-{name}")

    # ---- 发布包 -------------------------------------------------------------

    def _text_llm():
        """配了文字模型就用它拟标题和话题；没配时发布包用兜底文案。"""
        try:
            return registry.create("llm", None, ctx.settings)
        except (ProviderError, KeyError, ValueError):
            return None

    @api.get("/projects/{project_id}/publish")
    def get_publish(project_id: str):
        """发布包里会用到的文字（标题、简介、话题标签），先给界面看一眼，不打包。"""
        project = store.load(_id(project_id))
        latest = publish.latest_render(store, project.id)
        duration = float((latest or {}).get("duration") or 0.0)
        return publish.plan_pack(project, llm=_text_llm(), duration=duration).to_dict()

    @api.get("/projects/{project_id}/publish.zip")
    def download_publish(project_id: str):
        """发布包：成片、封面、字幕和 publish.json 打成一个 zip。用最近一次成片。"""
        project = store.load(_id(project_id))
        latest = publish.latest_render(store, project.id)
        if latest is None:
            raise HTTPException(404, "还没有成片，先渲染一次")
        directory = store.project_dir(project.id) / "renders" / latest["render_id"]
        video = directory / "video.mp4"
        if not video.is_file():
            raise HTTPException(404, "成片文件不存在")
        review = None
        video_sha256 = None
        if project.product_ad is not None:
            review, video_sha256 = studio_service.current_product_review(store, project, latest["render_id"])
            if review is None or video_sha256 is None or not review.get("approved"):
                raise HTTPException(409, "商品审核未通过或已失效，请重新审核当前成片后再导出发布包")
        subtitles = directory / "subtitles.srt"
        pack = publish.plan_pack(project, llm=_text_llm(), duration=float(latest.get("duration") or 0.0))
        cost_path = directory / "cost.json"
        if not cost_path.is_file():
            try:
                spend.write_receipt(store, project, render_id=latest["render_id"])
            except OSError:
                pass
        manifest = None
        if project.product_ad is not None and review is not None and video_sha256 is not None:
            manifest = studio_service.delivery_manifest(
                project,
                render_id=latest["render_id"],
                review=review,
                video_sha256=video_sha256,
            )
        temp = Path(tempfile.mkdtemp(prefix="shotwright-publish-"))
        target = temp / publish.pack_name(pack)
        publish.build_pack(
            project,
            video=video,
            subtitles=subtitles if subtitles.is_file() else None,
            pack=pack,
            target=target,
            cost=cost_path,
            manifest=manifest,
        )
        return temporary_file_response(
            target,
            media_type="application/zip",
            filename=target.name,
        )
