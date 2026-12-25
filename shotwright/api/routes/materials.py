"""新建视频前分析图片、视频素材内容，结果交给诉求、脚本和分镜使用。"""

from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from shotwright.api.context import MAX_UPLOAD, ApiContext
from shotwright.api.uploads import save_upload
from shotwright.providers.base import ProviderError
from shotwright.services import material_analysis

MAX_ANALYZE_FILES = 20


def register(api: APIRouter, ctx: ApiContext) -> None:
    settings = ctx.settings

    @api.post("/materials/analyze")
    def analyze_materials(
        files: list[UploadFile] = File(...),
        language: str = Form("zh-CN"),
    ):
        """只读取画面内容并给出说明，不创建项目、不保存文件。"""
        if not files:
            raise HTTPException(422, "请先选择要识别的图片或视频")
        if len(files) > MAX_ANALYZE_FILES:
            raise HTTPException(422, f"一次最多识别 {MAX_ANALYZE_FILES} 个素材")
        items = []
        with tempfile.TemporaryDirectory(prefix="shotwright-material-analysis-") as temp:
            folder = Path(temp)
            for index, file in enumerate(files):
                filename = Path(file.filename or "").name
                if not filename:
                    items.append({"ok": False, "error": "上传的素材缺少文件名"})
                    continue
                kind = material_analysis.visual_kind(filename, file.content_type or "")
                if kind is None:
                    items.append({"ok": False, "error": "目前只支持分析图片和视频素材"})
                    continue
                target = folder / f"material-{index}{Path(filename).suffix.lower()[:8]}"
                try:
                    save_upload(file, target, max_bytes=MAX_UPLOAD, too_large=f"{filename} 超过 500MB")
                    analysis, cached = material_analysis.analyze_visual(
                        settings, target, kind=kind, language=language
                    )
                except HTTPException:
                    raise
                except ProviderError as exc:
                    items.append({"ok": False, "error": str(exc)})
                    continue
                except (OSError, ValueError) as exc:
                    items.append({"ok": False, "error": str(exc) or "素材分析失败"})
                    continue
                items.append(
                    {
                        "ok": True,
                        "kind": kind,
                        "summary": analysis.text(),
                        "analysis": analysis.to_dict(),
                        "cached": cached,
                    }
                )
        return {"items": items}
