"""成片完成后的标题候选与背景音乐推荐：只生成建议，由用户逐项确认应用。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException

from shotwright.api.context import ApiContext
from shotwright.providers import registry
from shotwright.services import music, titles

log = logging.getLogger("shotwright.postproduction")


def register(api: APIRouter, ctx: ApiContext) -> None:
    store = ctx.store
    settings = ctx.settings
    _id = ctx.id

    @api.post("/projects/{project_id}/post-production/suggest")
    def suggest_post_production(project_id: str):
        """并行独立尝试标题与 BGM 建议；一项失败不影响另一项，不自动应用任何建议。"""
        pid = _id(project_id)
        project = store.load(pid)
        if not project.shots:
            raise HTTPException(409, "项目里还没有镜头")
        result: dict = {"titles": None, "bgm": None, "errors": {}}
        try:
            llm = registry.create("llm", None, settings)
            headlines, subtitle, _shot_titles = titles.suggest_titles(llm, project)  # type: ignore[arg-type]

            result["titles"] = {"headlines": headlines, "intro_subtitle": subtitle}
        except Exception as exc:  # noqa: BLE001 - BGM recommendation should still be returned
            log.info("项目 %s 标题候选生成失败：%s", pid, exc)
            result["errors"]["titles"] = str(exc) or type(exc).__name__
        try:
            candidates, query = music.search_bgm_candidates(
                settings, project, query=(project.bgm.query or "").strip() or None
            )
            result["bgm"] = {
                "query": query,
                "candidates": [
                    {
                        "provider": candidate.provider,
                        "remote_id": candidate.remote_id,
                        "url": candidate.url,
                        "preview_url": candidate.preview_url,
                        "title": candidate.title,
                        "duration": candidate.duration,
                        "author": candidate.author,
                        "meta": candidate.meta,
                    }
                    for candidate in candidates
                ],
            }
        except Exception as exc:  # noqa: BLE001 - title candidates should still be returned
            log.info("项目 %s BGM 推荐失败：%s", pid, exc)
            result["errors"]["bgm"] = str(exc) or type(exc).__name__
        return result
