"""运行配置：读取 config.toml，并允许用环境变量覆盖。

查找顺序：参数 → 环境变量 ``SHOTWRIGHT_CONFIG`` → 当前目录的 ``config.toml``。
文件不存在时使用默认值，因此不配置任何东西也能离线跑通（静音配音 + 纯色画面）。

Provider 字段可以用环境变量覆盖，格式为
``SHOTWRIGHT_<类别>_<ID>_<字段>``，例如 ``SHOTWRIGHT_STOCK_PEXELS_API_KEY``。
"""

from __future__ import annotations

import os
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_FONTS_DIR = ROOT_DIR / "resources" / "fonts"

PROVIDER_KINDS = ("llm", "tts", "stock", "video_gen", "image_gen", "music", "asr")

DEFAULT_PROVIDERS = {
    "llm": "doubao",
    "tts": "edge",
    "stock": "pixabay",
    "video_gen": "seedance",
    "image_gen": "seedream",
    "music": "archive",
    "asr": "faster_whisper",
}


@dataclass
class Settings:
    storage_dir: Path = field(default_factory=lambda: Path("storage/projects"))
    fonts_dir: Path = DEFAULT_FONTS_DIR
    database_mode: str = "off"
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    proxy: str | None = None
    defaults: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PROVIDERS))
    providers: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)
    vision_provider: str = ""
    """图片/视频分析的 Provider；为空时跟随默认文字模型。"""
    local_only_analysis: bool = False
    """开启后禁止把图片/视频素材发给非本机、非内网的 Provider。"""
    whole_short_video: bool = False
    material_analysis_transcribe: bool = False
    """分析视频时是否同时转写原声口播（需要可用的语音识别 Provider）。"""
    auto_fetch_visuals: bool = True
    """渲染时为没有素材的镜头自动检索一次素材；关闭后直接用纯色画面。"""
    cors_origins: list[str] = field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    allowed_hosts: list[str] = field(default_factory=list)
    """额外放行的 Host（例如局域网部署时的 192.168.x.x）。本机地址始终放行。"""
    shot_concurrency: int = 3
    ai_concurrency: int = 4
    """同时调用 AI 视频 / 图片服务的上限。几个项目一起一键生成时，避免同时猛打收费接口。"""
    asr_concurrency: int = 1
    """同时在本机做语音识别的上限。faster-whisper 吃 CPU，默认一次只跑一个。"""
    config_path: Path | None = None
    """读取的 config.toml 路径；在设置页修改配置时写回这个文件。为空时不能在界面里改配置。"""

    def provider_settings(self, kind: str, provider_id: str) -> dict[str, str]:
        values = dict(self.providers.get(kind, {}).get(provider_id, {}))
        prefix = f"SHOTWRIGHT_{kind}_{provider_id}_".upper()
        for name, value in os.environ.items():
            if name.upper().startswith(prefix) and value:
                values[name[len(prefix) :].lower()] = value
        return values

    def default_provider(self, kind: str) -> str:
        override = os.environ.get(f"SHOTWRIGHT_DEFAULT_{kind}".upper())
        return override or self.defaults.get(kind, "")


def _resolve_tool(name: str, configured: str | None) -> str:
    if configured:
        return configured
    return shutil.which(name) or name


def _positive_int(value, fallback: int) -> int:
    """配置里的并发数：非正整数（含留空、写错）时用默认值。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return number if number >= 1 else fallback


def _flag(value, fallback: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return fallback
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def load_settings(path: str | Path | None = None) -> Settings:
    candidate = path or os.environ.get("SHOTWRIGHT_CONFIG") or "config.toml"
    data: dict = {}
    config_path = Path(candidate)
    if config_path.is_file():
        with config_path.open("rb") as handle:
            data = tomllib.load(handle)
    elif path is not None:
        raise FileNotFoundError(config_path)

    app = data.get("app", {})
    settings = Settings()
    mode = os.environ.get("SHOTWRIGHT_DATABASE_MODE") or data.get("database", {}).get("mode", "off")
    if mode not in ("off", "shadow", "on"):
        raise ValueError("database.mode 必须是 off、shadow 或 on")
    settings.database_mode = mode
    settings.config_path = config_path.resolve()
    storage = os.environ.get("SHOTWRIGHT_STORAGE") or app.get("storage_dir")
    if storage:
        settings.storage_dir = Path(storage)
    if app.get("fonts_dir"):
        settings.fonts_dir = Path(app["fonts_dir"])
    settings.ffmpeg = _resolve_tool("ffmpeg", app.get("ffmpeg"))
    settings.ffprobe = _resolve_tool("ffprobe", app.get("ffprobe"))
    settings.proxy = app.get("proxy") or None
    settings.vision_provider = (
        os.environ.get("SHOTWRIGHT_VISION_PROVIDER") or str(app.get("vision_provider") or "")
    ).strip()
    settings.local_only_analysis = _flag(
        os.environ.get("SHOTWRIGHT_LOCAL_ONLY_ANALYSIS", app.get("local_only_analysis")),
        settings.local_only_analysis,
    )
    settings.whole_short_video = _flag(
        os.environ.get("SHOTWRIGHT_WHOLE_SHORT_VIDEO", app.get("whole_short_video")),
        settings.whole_short_video,
    )
    settings.material_analysis_transcribe = _flag(
        os.environ.get("SHOTWRIGHT_MATERIAL_ANALYSIS_TRANSCRIBE", app.get("material_analysis_transcribe")),
        settings.material_analysis_transcribe,
    )
    settings.auto_fetch_visuals = bool(app.get("auto_fetch_visuals", True))
    if isinstance(app.get("cors_origins"), list):
        settings.cors_origins = [str(item) for item in app["cors_origins"]]
    if isinstance(app.get("allowed_hosts"), list):
        settings.allowed_hosts = [str(item) for item in app["allowed_hosts"]]
    settings.shot_concurrency = _positive_int(app.get("shot_concurrency"), settings.shot_concurrency)
    settings.ai_concurrency = _positive_int(app.get("ai_concurrency"), settings.ai_concurrency)
    settings.asr_concurrency = _positive_int(app.get("asr_concurrency"), settings.asr_concurrency)

    defaults = data.get("defaults", {})
    for kind in PROVIDER_KINDS:
        if isinstance(defaults.get(kind), str):
            settings.defaults[kind] = defaults[kind]

    providers = data.get("providers", {})
    for kind, entries in providers.items():
        if not isinstance(entries, dict):
            continue
        settings.providers[kind] = {
            provider_id: {key: str(value) for key, value in values.items()}
            for provider_id, values in entries.items()
            if isinstance(values, dict)
        }
    return settings
