"""用看图模型说明用户上传的图片和视频素材内容，供诉求、脚本和分镜参考。"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from shotwright.config import Settings
from shotwright.core import languages
from shotwright.core.store import read_json, sha256_file, write_json
from shotwright.media.ffmpeg import MediaError, extract_frame, probe, run_ffmpeg
from shotwright.providers import registry
from shotwright.providers.base import ProviderError
from shotwright.services import inspect as inspect_service
from shotwright.services.local_runtime import (
    provider_is_local,
    vision_block_reason,
    vision_provider_id,
)
from shotwright.services.transcribe import _extract_audio, join_words

log = logging.getLogger("shotwright.material_analysis")

ANALYSIS_VERSION = "2"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}

ANALYSIS_PROMPT = """你是视频素材分析员。{source}。
请只根据实际看到的画面，用{language}提取给编导参考的事实信息：
- summary：主要主体、数量、外观、位置、动作变化、光线和景别，写成一段客观说明（300 字以内）；
- subjects：画面中的主要主体，每项一句外观描述；
- scene：场景和背景；
- on_screen_text：清晰可见的文字或 Logo，按原样列出；看不清不要猜；
- limitations：因为模糊、遮挡或帧数有限而无法确认的内容。
不要写营销话术、卖点、建议或画面中没有的内容；不确定的不要猜。不超过 300 字。
只输出 JSON：{{"summary": "...", "subjects": ["..."], "scene": "...", "on_screen_text": ["..."], "limitations": ["..."]}}"""


@dataclass
class VisualAnalysis:
    summary: str = ""
    subjects: list[str] = field(default_factory=list)
    scene: str = ""
    on_screen_text: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    transcript: str = ""

    def text(self) -> str:
        parts = [self.summary.strip()]
        if self.subjects:
            parts.append("主体：" + "；".join(self.subjects))
        if self.scene.strip():
            parts.append("场景：" + self.scene.strip())
        if self.on_screen_text:
            parts.append("画面文字：" + "；".join(self.on_screen_text))
        if self.transcript.strip():
            parts.append("口播转写：" + self.transcript.strip())
        if self.limitations:
            parts.append("不确定：" + "；".join(self.limitations))
        return "\n".join(part for part in parts if part).strip()[:800]

    def to_dict(self) -> dict:
        return asdict(self)


def visual_kind(filename: str, content_type: str = "") -> str | None:
    """按扩展名或 MIME 判断可分析的素材类型。"""
    suffix = Path(filename).suffix.lower()
    if suffix in IMAGE_SUFFIXES or content_type.startswith("image/"):
        return "image"
    if suffix in VIDEO_SUFFIXES or content_type.startswith("video/"):
        return "video"
    return None


def _clean_list(value, *, limit: int = 8, chars: int = 160) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip()[:chars] for item in value if str(item).strip()][:limit]


def _parse_analysis(reply: str) -> VisualAnalysis:
    cleaned = reply.strip()
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    data = None
    if match:
        try:
            data = json.loads(match.group(0))
        except ValueError:
            data = None
    if not isinstance(data, dict) or not any(
        data.get(key) for key in ("summary", "subjects", "scene", "on_screen_text", "limitations")
    ):
        return VisualAnalysis(summary=cleaned[:800])
    return VisualAnalysis(
        summary=str(data.get("summary") or "").strip()[:600],
        subjects=_clean_list(data.get("subjects"), limit=8, chars=160),
        scene=str(data.get("scene") or "").strip()[:200],
        on_screen_text=_clean_list(data.get("on_screen_text"), limit=8, chars=160),
        limitations=_clean_list(data.get("limitations"), limit=6, chars=160),
    )


def _from_dict(data: dict) -> VisualAnalysis:
    return VisualAnalysis(
        summary=str(data.get("summary") or ""),
        subjects=_clean_list(data.get("subjects")),
        scene=str(data.get("scene") or ""),
        on_screen_text=_clean_list(data.get("on_screen_text")),
        limitations=_clean_list(data.get("limitations")),
        transcript=str(data.get("transcript") or ""),
    )


def _cache_path(settings: Settings, path: Path, *, kind: str, language: str, transcribe: bool) -> Path:
    provider_id = vision_provider_id(settings)
    llm_values = settings.provider_settings("llm", provider_id)
    asr_id = settings.default_provider("asr") if transcribe and kind == "video" else ""
    asr_values = settings.provider_settings("asr", asr_id) if asr_id else {}
    payload = [
        ANALYSIS_VERSION,
        ("scene-v1", settings.whole_short_video) if kind == "video" else None,
        sha256_file(path),
        kind,
        language,
        provider_id,
        llm_values.get("vision_model", ""),
        bool(transcribe and kind == "video"),
        asr_id,
        asr_values.get("model", ""),
        bool(settings.local_only_analysis),
    ]
    key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return Path(settings.storage_dir) / "cache" / "material-analysis" / f"{key}.json"


def _transcribe(settings: Settings, path: Path, language: str) -> tuple[str, str]:
    """可选地转写视频口播；失败或无本地 ASR 时只返回提示，不影响画面分析。"""
    provider_id = settings.default_provider("asr")
    if not provider_id:
        return "", "未配置语音识别服务，未做口播转写"
    if settings.local_only_analysis and not provider_is_local(settings, "asr", provider_id):
        return "", "语音识别不是本机或内网服务，已按「仅本地分析」设置跳过口播转写"
    try:
        asr = registry.create("asr", provider_id, settings)
        with tempfile.TemporaryDirectory(prefix="shotwright-material-asr-") as temp:
            audio = Path(temp) / "speech.mp3"
            _extract_audio(path, audio)
            result = asr.transcribe(audio, language=language, progress=None)  # type: ignore[union-attr]
    except ProviderError as exc:
        return "", f"口播转写未完成：{exc}"
    except (MediaError, OSError, ValueError) as exc:
        return "", f"口播转写未完成：{exc}"
    transcript = join_words([word.text for word in result.words]).strip()[:1600]
    return transcript, ""


def _scene_frames(path: Path, work: Path, duration: float) -> list[Path]:
    # 限制密集切镜，并为长镜头补帧。
    interval = duration / 12
    selection = (
        f"select='eq(n,0)+gte(t-prev_selected_t,{interval})"
        f"+gt(scene,0.3)*gte(t-prev_selected_t,{interval / 2})'"
    )
    run_ffmpeg(
        [
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-an",
            "-vf",
            f"setpts=PTS-STARTPTS,scale=768:-2,{selection}",
            "-fps_mode",
            "vfr",
            "-frames:v",
            "24",
            str(work / "scene-%03d.jpg"),
        ]
    )
    frames = sorted(work.glob("scene-*.jpg"))
    if not frames:
        raise MediaError("没有提取到视频画面")
    return frames


def analyze_visual(
    settings: Settings,
    path: Path,
    *,
    kind: str,
    language: str = "zh-CN",
) -> tuple[VisualAnalysis, bool]:
    """分析一张图片或一段视频，返回（分析结果，是否来自缓存）。"""
    reason = vision_block_reason(settings)
    if reason:
        raise ProviderError(reason)
    if kind not in ("image", "video"):
        raise ValueError("目前只支持分析图片和视频素材")
    transcribe = bool(settings.material_analysis_transcribe and kind == "video")
    cache_path = _cache_path(settings, path, kind=kind, language=language, transcribe=transcribe)
    cached = read_json(cache_path)
    if isinstance(cached, dict) and "summary" in cached:
        return _from_dict(cached), True

    llm = inspect_service.vision_llm(settings)
    if llm is None:
        raise ProviderError(vision_block_reason(settings) or "还没有配置看图模型")
    try:
        info = probe(path)
    except MediaError as exc:
        raise ProviderError("素材无法读取或格式不支持") from exc
    with tempfile.TemporaryDirectory(prefix="shotwright-material-analysis-") as temp:
        work = Path(temp)
        try:
            if kind == "video" and info.has_video:
                duration = max(info.duration or 1.0, 0.1)
                if (
                    settings.whole_short_video
                    and path.suffix.lower() == ".mp4"
                    and info.duration
                    and duration <= 60
                    and path.stat().st_size <= 7_000_000
                ):
                    if not hasattr(llm, "see_video"):
                        raise ProviderError("当前服务不支持整段视频，请关闭短视频整段分析或切换服务")
                    prompt = ANALYSIS_PROMPT.format(
                        source="请按时间顺序分析整段视频", language=languages.get(language).prompt_name
                    )
                    reply = llm.see_video(prompt, path)
                    return _finish_analysis(settings, path, language, reply, cache_path, transcribe)
                if duration > 60 or settings.whole_short_video:
                    frames = _scene_frames(path, work, duration)
                    frame_note = "（按时间顺序提供镜头切换和长镜头采样画面）"
                else:
                    frames = [
                        extract_frame(path, work / f"frame-{index}.jpg", at=duration * fraction, width=1024)
                        for index, fraction in enumerate((0.2, 0.5, 0.8))
                    ]
                    frame_note = "（按时间顺序抽取了 20%、50%、80% 三帧）"
                kind_name = "视频"
            else:
                frames = [extract_frame(path, work / "frame-0.jpg", at=0.0, width=1024)]
                kind_name = "图片"
                frame_note = ""
        except MediaError as exc:
            raise ProviderError("素材无法解码为画面") from exc
        prompt = ANALYSIS_PROMPT.format(
            source=f"下面 {len(frames)} 张图来自用户上传的一份{kind_name}素材{frame_note}",
            language=languages.get(language).prompt_name,
        )
        reply = llm.see(prompt, frames)
    return _finish_analysis(settings, path, language, reply, cache_path, transcribe)


def _finish_analysis(
    settings: Settings, path: Path, language: str, reply: str, cache_path: Path, transcribe: bool
) -> tuple[VisualAnalysis, bool]:
    analysis = _parse_analysis(reply)
    if not analysis.text():
        raise ProviderError("看图模型没有返回素材说明")

    cacheable = True
    if transcribe:
        transcript, limitation = _transcribe(settings, path, language)
        if transcript:
            analysis.transcript = transcript
        elif limitation:
            analysis.limitations = [*analysis.limitations, limitation][:6]
            cacheable = False
    if cacheable:
        try:
            write_json(cache_path, analysis.to_dict())
        except OSError:
            log.warning("素材分析缓存写入失败：%s", cache_path)
    return analysis, False
