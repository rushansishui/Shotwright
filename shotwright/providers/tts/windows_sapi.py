"""Windows 本地离线语音：使用系统已安装的 SAPI 语音，免 Key、不联网。"""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

from shotwright.core import languages
from shotwright.providers import registry
from shotwright.providers.base import ConfigField, ProviderError, ProviderSpec, SpeechResult

_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")


def _language_for(text: str, voice: str) -> str:
    """SAPI 需要语言标签；已有声音名优先，中英混排时按可读文字选择。"""
    lang = languages.voice_language(voice) or ""
    if not lang:
        return "zh-CN" if _CJK.search(text) else "en-US"
    if lang.lower().startswith("zh") and not _CJK.search(text):
        return "en-US"
    return lang


def _powershell_executable() -> str | None:
    if sys.platform != "win32":
        return None
    return shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")


_SAPI_SCRIPT = r"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voices = @($s.GetInstalledVoices() | Where-Object { $_.Enabled })
$pick = $null
$wanted = $env:SW_VOICE
if ($wanted) {
  $pick = $voices | Where-Object { $_.VoiceInfo.Name -eq $wanted } | Select-Object -First 1
}
$lang = $env:SW_LANG
if (-not $pick -and $lang) {
  $prefix = $lang.Split('-')[0]
  $pick = $voices | Where-Object { $_.VoiceInfo.Culture.Name.StartsWith($prefix) } | Select-Object -First 1
}
if (-not $pick) { throw "No installed Windows speech voice for language $lang" }
$s.SelectVoice($pick.VoiceInfo.Name)
$s.Rate = [int]$env:SW_RATE
$s.Volume = [int]$env:SW_VOLUME
$s.SetOutputToWaveFile($env:SW_OUTPUT)
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:SW_TEXT))
$s.Speak($text)
$s.Dispose()
"""


class WindowsSapiTTS:
    """调用 Windows 内置 SAPI 语音；没有额外 Python 依赖，可完全离线。"""

    def __init__(self, settings: dict[str, str]):
        self.voice = (settings.get("voice") or "").strip()
        self.timeout = float(settings.get("timeout", "120"))

    def synthesize(self, text: str, *, voice: str, rate: float, volume: float, output: Path) -> SpeechResult:
        if sys.platform != "win32":
            raise ProviderError("Windows 本地语音仅支持 Windows")
        executable = _powershell_executable()
        if not executable:
            raise ProviderError("找不到 PowerShell，无法调用 Windows 本地语音")
        output = output.with_suffix(".wav")
        output.unlink(missing_ok=True)
        lang = _language_for(text, self.voice or voice)
        script = base64.b64encode(_SAPI_SCRIPT.encode("utf-16-le")).decode("ascii")
        env = os.environ.copy()
        env.update(
            {
                "SW_VOICE": self.voice,
                "SW_LANG": lang,
                "SW_RATE": str(max(-10, min(10, round((rate - 1.0) * 5)))),
                "SW_VOLUME": str(max(0, min(100, round(volume * 100)))),
                "SW_OUTPUT": str(output),
                "SW_TEXT": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            }
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            result = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-EncodedCommand", script],
                env=env,
                capture_output=True,
                timeout=self.timeout,
                creationflags=flags,
            )
        except subprocess.TimeoutExpired as exc:
            output.unlink(missing_ok=True)
            raise ProviderError("Windows 本地语音合成超时") from exc
        if result.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
            output.unlink(missing_ok=True)
            detail = (result.stderr or result.stdout).decode("utf-8", "replace").strip()[:200]
            raise ProviderError(f"Windows 本地语音合成失败：{detail or '没有生成音频'}")
        try:
            with wave.open(str(output), "rb") as audio:
                duration = audio.getnframes() / audio.getframerate()
        except (wave.Error, EOFError, OSError) as exc:
            output.unlink(missing_ok=True)
            raise ProviderError("Windows 本地语音返回的音频无法解码") from exc
        if duration <= 0:
            output.unlink(missing_ok=True)
            raise ProviderError("Windows 本地语音返回了空音频")
        return SpeechResult(path=output, duration=round(duration, 3))


registry.register(
    ProviderSpec(
        kind="tts",
        id="windows_sapi",
        name="Windows 本地语音（离线）",
        name_en="Windows local speech (offline)",
        fields=(ConfigField("voice", "指定系统声音（留空按语言自动选择）"),),
        free=True,
        offline=True,
        prompt_languages=("zh", "en"),
    ),
    WindowsSapiTTS,
)
