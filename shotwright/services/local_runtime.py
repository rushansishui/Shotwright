"""图片/视频分析用的 Provider 选择和本地运行判断。"""

from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlparse

from shotwright.config import Settings
from shotwright.providers import registry
from shotwright.providers.base import ProviderError


def _is_local_host(host: str | None) -> bool:
    if not host:
        return False
    name = host.strip("[]").lower()
    if name in {"localhost", "127.0.0.1", "::1"} or name.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local


def provider_is_local(settings: Settings, kind: str, provider_id: str) -> bool:
    """明确离线运行的 Provider，或 base_url 指向本机/内网的 OpenAI 兼容服务，都视为本地。"""
    if not provider_id:
        return False
    try:
        spec = registry.spec(kind, provider_id)
    except ProviderError:
        return False
    if spec.offline:
        return True
    base_url = settings.provider_settings(kind, provider_id).get("base_url", "").strip()
    if not base_url:
        return False
    return _is_local_host(urlparse(base_url).hostname)


def vision_provider_id(settings: Settings) -> str:
    """图片/视频分析使用独立的视觉 Provider；未指定时跟随默认文字模型。"""
    override = os.environ.get("SHOTWRIGHT_VISION_PROVIDER", "").strip()
    return override or (settings.vision_provider or "").strip() or settings.default_provider("llm")


def vision_block_reason(settings: Settings) -> str | None:
    """当前不能做图片/视频分析的原因；None 表示可用。"""
    provider_id = vision_provider_id(settings)
    if not provider_id:
        return "还没有配置看图模型：请在「服务设置」里选择图片/视频分析 Provider 并填写 vision_model"
    try:
        spec = registry.spec("llm", provider_id)
    except ProviderError as exc:
        return str(exc)
    if settings.local_only_analysis and not provider_is_local(settings, "llm", provider_id):
        return (
            f"已开启「图片/视频分析仅本地」，但当前分析的 Provider「{spec.name}」不在本机或内网，"
            "已拒绝把客户素材发出去。请在「服务设置」里把图片/视频分析改为本地 Provider（如 Ollama），"
            "或关闭这个限制。"
        )
    values = settings.provider_settings("llm", provider_id)
    has_vision_field = any(field.key == "vision_model" for field in spec.fields)
    if has_vision_field and not values.get("vision_model", "").strip():
        return f"Provider「{spec.name}」还没有填写 vision_model（看图模型）"
    if not registry.is_configured(spec, settings):
        return f"Provider「{spec.name}」缺少必要配置，请到「服务设置」里填写"
    return None


def vision_status(settings: Settings) -> dict:
    provider_id = vision_provider_id(settings)
    try:
        spec = registry.spec("llm", provider_id) if provider_id else None
    except ProviderError:
        spec = None
    values = settings.provider_settings("llm", provider_id) if provider_id else {}
    reason = vision_block_reason(settings)
    return {
        "provider": provider_id,
        "provider_name": spec.name if spec is not None else "",
        "vision_model": values.get("vision_model", ""),
        "configured": reason is None,
        "local": provider_is_local(settings, "llm", provider_id) if spec is not None else False,
        "local_only": bool(settings.local_only_analysis),
        "reason": reason or "",
    }
