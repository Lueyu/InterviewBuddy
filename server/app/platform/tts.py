"""Cloud TTS (Text-to-Speech) OpenAI-compatible speech synthesis client.

Default preset: SiliconFlow (`FunAudioLLM/CosyVoice2-0.5B`) via
`POST https://api.siliconflow.cn/v1/audio/speech` returning MP3 audio bytes.
All outbound calls pass through `app.platform.security.outbound` (SSRF & DNS rebinding protection).
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from app.platform.security.outbound import OutboundPolicyError, model_client, validate_model_url

DEFAULT_TTS_PROVIDER = "siliconflow"
DEFAULT_TTS_BASE_URL = "https://api.siliconflow.cn/v1"
DEFAULT_TTS_MODEL = "FunAudioLLM/CosyVoice2-0.5B"
DEFAULT_TTS_VOICE = "FunAudioLLM/CosyVoice2-0.5B:alex"
TTS_REQUEST_TIMEOUT_SECONDS = 60.0

TTS_PRESETS: tuple[dict[str, str], ...] = (
    {
        "id": "siliconflow",
        "label_zh": "硅基流动 SiliconFlow（推荐）",
        "label_en": "SiliconFlow (Recommended)",
        "base_url": DEFAULT_TTS_BASE_URL,
        "model": DEFAULT_TTS_MODEL,
        "voice": DEFAULT_TTS_VOICE,
    },
    {
        "id": "openai",
        "label_zh": "OpenAI TTS",
        "label_en": "OpenAI TTS",
        "base_url": "https://api.openai.com/v1",
        "model": "tts-1",
        "voice": "alloy",
    },
    {
        "id": "custom",
        "label_zh": "自定义 OpenAI 兼容 TTS",
        "label_en": "Custom OpenAI-Compatible TTS",
        "base_url": "",
        "model": DEFAULT_TTS_MODEL,
        "voice": DEFAULT_TTS_VOICE,
    },
)


class TtsError(RuntimeError):
    """Typed fail-closed error for remote TTS config, outbound policy, or upstream failures."""

    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def resolve_tts_config(overrides: dict[str, Any] | None = None) -> dict[str, str]:
    """Resolve effective remote TTS config from explicit overrides or environment variables."""
    ov = overrides or {}
    # An explicit empty credential must never fall through to an operator key.
    env = os.environ if overrides is None else {}
    api_key = str(ov.get("api_key") or env.get("TTS_API_KEY") or env.get("SILICONFLOW_API_KEY") or "").strip()
    base_url = str(ov.get("base_url") or env.get("TTS_BASE_URL") or DEFAULT_TTS_BASE_URL).strip()
    model = str(ov.get("model") or env.get("TTS_MODEL") or DEFAULT_TTS_MODEL).strip() or DEFAULT_TTS_MODEL
    provider = str(ov.get("provider") or env.get("TTS_PROVIDER") or DEFAULT_TTS_PROVIDER).strip() or DEFAULT_TTS_PROVIDER
    default_voice = DEFAULT_TTS_VOICE if "cosyvoice" in model.lower() else "alloy"
    voice = str(ov.get("voice") or env.get("TTS_VOICE") or default_voice).strip() or default_voice
    return {"provider": provider, "base_url": base_url, "model": model, "voice": voice, "api_key": api_key}


async def resolve_workspace_tts_config(session, workspace_id: int) -> dict[str, Any]:
    """Use encrypted workspace speech settings only; platform audio is unavailable."""
    from app.models import AppSetting
    from app.platform.auth.secret_storage import open_setting
    key = f"tts:{workspace_id}"
    row = await session.get(AppSetting, key)
    if row is not None:
        cfg = resolve_tts_config(open_setting(key, row.value))
        return {**cfg, "source": "workspace"}
    # The workspace's SiliconFlow speech credential covers both SenseVoice and
    # CosyVoice. Do not reuse arbitrary endpoints or keys across providers.
    from app.platform.asr import resolve_asr_config
    asr = await resolve_asr_config(session, workspace_id)
    if asr.get("source") == "workspace" and asr.get("provider") == "siliconflow" and asr.get("base_url", "").rstrip("/") in {
        "https://api.siliconflow.cn/v1", "https://api.siliconflow.cn/v1/audio/transcriptions"
    }:
        return {**resolve_tts_config({"api_key": asr["api_key"]}), "source": "workspace"}
    return {**resolve_tts_config({}), "source": "none"}


def _normalize_speech_url(raw_url: str) -> str:
    url = raw_url.strip().rstrip("/")
    if not url:
        raise TtsError("TTS_INVALID_URL", "请配置云端语音合成接口地址。", 422)
    if url.endswith("/audio/speech"):
        return url
    return f"{url}/audio/speech" if url.endswith("/v1") else url


def _outbound_detail(exc: OutboundPolicyError) -> str:
    detail = exc.detail
    if isinstance(detail, dict) and detail.get("message"):
        return str(detail["message"])
    return str(detail or "TTS 地址被出站安全策略拒绝。")


async def synthesize_speech(
    text: str,
    *,
    cfg: dict[str, Any] | None = None,
    voice: str | None = None,
    speed: float = 1.0,
    timeout: float = TTS_REQUEST_TIMEOUT_SECONDS,
) -> bytes:
    """Synthesize speech via OpenAI-compatible `/v1/audio/speech` and return MP3 bytes."""
    clean_text = (text or "").strip()
    if not clean_text:
        raise TtsError("TTS_EMPTY_INPUT", "待合成文本不能为空。", 422)

    resolved = resolve_tts_config(cfg)
    if not resolved["api_key"]:
        raise TtsError("TTS_UNCONFIGURED", "尚未配置云端语音合成 API Key，请配置 TTS_API_KEY 或 SILICONFLOW_API_KEY。", 503)

    url = _normalize_speech_url(resolved["base_url"])
    try:
        await validate_model_url(url)
    except OutboundPolicyError as exc:
        raise TtsError("TTS_OUTBOUND_BLOCKED", _outbound_detail(exc), 422) from exc

    payload: dict[str, Any] = {
        "model": resolved["model"],
        "input": clean_text,
        "voice": (voice or resolved["voice"]).strip() or resolved["voice"],
        "response_format": "mp3",
        "speed": max(0.5, min(2.0, float(speed))),
    }
    headers = {"Authorization": f"Bearer {resolved['api_key']}", "Content-Type": "application/json"}

    try:
        async with model_client(url, timeout=timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
    except OutboundPolicyError as exc:
        raise TtsError("TTS_OUTBOUND_BLOCKED", _outbound_detail(exc), 422) from exc
    except httpx.TimeoutException as exc:
        raise TtsError("TTS_TIMEOUT", "云端语音合成超时，请缩短讲稿或稍后重试。", 504) from exc
    except httpx.HTTPError as exc:
        raise TtsError("TTS_NETWORK_ERROR", f"云端语音服务连接失败：{type(exc).__name__}", 502) from exc

    if resp.status_code in (401, 403):
        raise TtsError("TTS_AUTH_FAILED", "云端语音合成 API Key 无效或无权限，请检查配置。", 502)
    if resp.status_code == 429:
        raise TtsError("TTS_RATE_LIMITED", "云端语音合成触发限流，请稍后再试。", 429)
    if resp.status_code >= 400:
        raise TtsError("TTS_UPSTREAM_ERROR", f"云端语音合成失败（HTTP {resp.status_code}），请检查模型与音色配置。", 502)
    if not resp.content:
        raise TtsError("TTS_EMPTY_AUDIO", "云端语音服务返回了空音频，请重试。", 502)
    return resp.content
