"""Cloud TTS (Text-to-Speech) client supporting MiniMax Speech, OpenAI-compatible, and SiliconFlow.

All outbound calls pass through `app.platform.security.outbound` (SSRF & DNS rebinding protection).
Per-workspace API keys are stored encrypted via `app.platform.auth.secret_storage` (`tts:{ws_id}`).
"""
from __future__ import annotations

import base64
import os
import time
from typing import Any

import httpx
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AppSetting
from app.platform.auth.secret_storage import open_setting, seal_setting
from app.platform.security.outbound import OutboundPolicyError, model_client, validate_model_url
from app.platform.tts_stream import (
    DEFAULT_PCM_SAMPLE_RATE,
    DEFAULT_TTS_BASE_URL,
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_VOICE,
    DEFAULT_TTS_VOICE_SECONDARY,
    TTS_PRESETS,
    AudioFormat,
    SpeechAudioStream,
    open_minimax_sse_stream,
    open_raw_speech_stream,
)

DEFAULT_TTS_PROVIDER = "siliconflow"
DEFAULT_OPENAI_INSTRUCTIONS = (
    "Speak naturally like a warm, articulate technical podcast host with conversational pacing and brief pauses."
)
TTS_REQUEST_TIMEOUT_SECONDS = 60.0

_PRESET_BY_ID = {str(p["id"]): p for p in TTS_PRESETS}


class TtsError(RuntimeError):
    """Typed fail-closed error for remote TTS config, outbound policy, or upstream failures."""

    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _mask_key(raw: str) -> str:
    clean = (raw or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}…{clean[-4:]}"


def _is_minimax(provider: str, base_url: str) -> bool:
    p = (provider or "").strip().lower()
    u = (base_url or "").strip().lower()
    return p == "minimax" or "minimaxi.com" in u or "minimax.chat" in u or "minimax.cn" in u or "minimax.io" in u or "/t2a_v2" in u


def _is_siliconflow(provider: str, base_url: str) -> bool:
    p = (provider or "").strip().lower()
    u = (base_url or "").strip().lower()
    return p == "siliconflow" or "siliconflow.cn" in u or "siliconflow.com" in u


def _default_voices_for(provider: str, model: str) -> tuple[str, str]:
    preset = _PRESET_BY_ID.get((provider or "").strip().lower())
    if preset and preset["id"] != "custom":
        return str(preset["voice"]), str(preset["voice_secondary"])
    if "cosyvoice" in (model or "").lower():
        return DEFAULT_TTS_VOICE, DEFAULT_TTS_VOICE_SECONDARY
    if "speech-" in (model or "").lower():
        return "male-qn-jingying", "female-shaonv"
    return "alloy", "nova"


def resolve_tts_config(overrides: dict[str, Any] | None = None) -> dict[str, str]:
    """Resolve effective remote TTS config from explicit overrides or environment variables."""
    ov = overrides or {}
    # An explicit empty credential must never fall through to an operator key.
    env = os.environ if overrides is None else {}
    api_key = str(ov.get("api_key") or env.get("TTS_API_KEY") or env.get("SILICONFLOW_API_KEY") or "").strip()
    provider = str(ov.get("provider") or env.get("TTS_PROVIDER") or DEFAULT_TTS_PROVIDER).strip() or DEFAULT_TTS_PROVIDER
    preset = _PRESET_BY_ID.get(provider.lower())
    preset_url = str(preset["base_url"]) if preset and preset["base_url"] else DEFAULT_TTS_BASE_URL
    preset_model = str(preset["model"]) if preset and preset["model"] else DEFAULT_TTS_MODEL
    base_url = str(ov.get("base_url") or env.get("TTS_BASE_URL") or preset_url).strip()
    model = str(ov.get("model") or env.get("TTS_MODEL") or preset_model).strip() or preset_model
    default_v1, default_v2 = _default_voices_for(provider, model)
    voice = str(ov.get("voice") or env.get("TTS_VOICE") or default_v1).strip() or default_v1
    voice_secondary = (
        str(ov.get("voice_secondary") or env.get("TTS_VOICE_SECONDARY") or default_v2).strip() or default_v2
    )
    instructions = str(ov.get("instructions") or env.get("TTS_INSTRUCTIONS") or "").strip()
    return {
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "voice": voice,
        "voice_secondary": voice_secondary,
        "instructions": instructions,
        "api_key": api_key,
    }


async def resolve_workspace_tts_config(session: AsyncSession, workspace_id: int) -> dict[str, Any]:
    """Use browser-local BYOK first, then local self-hosted workspace settings; never store BYOK on cloud DB."""
    from app.platform.runtime.local_byok import resolve_local_byok_tts
    from app.platform.runtime.profile import get_profile_defaults

    local_tts = resolve_local_byok_tts()
    if local_tts is not None:
        return {**resolve_tts_config(local_tts), "source": "local_byok"}

    if get_profile_defaults().allows_cloud_byok_persistence:
        key = f"tts:{workspace_id}"
        row = await session.get(AppSetting, key)
        if row is not None:
            cfg = resolve_tts_config(open_setting(key, row.value))
            return {**cfg, "source": "workspace"}
    from app.platform.asr import resolve_asr_config

    asr = await resolve_asr_config(session, workspace_id)
    if (
        asr.get("source") in ("workspace", "local_byok")
        and asr.get("provider") == "siliconflow"
        and asr.get("base_url", "").rstrip("/")
        in {
            "https://api.siliconflow.cn/v1",
            "https://api.siliconflow.cn/v1/audio/transcriptions",
        }
    ):
        return {**resolve_tts_config({"api_key": asr["api_key"]}), "source": asr["source"]}
    return {**resolve_tts_config({}), "source": "none"}


def _validate_ascii_api_key(api_key: str) -> str:
    clean = (api_key or "").strip()
    if not clean:
        raise TtsError("TTS_API_KEY_REQUIRED", "请填写语音合成 API Key（如 MiniMax / OpenAI / 硅基流动 Key）。", 422)
    if any(not 33 <= ord(ch) <= 126 for ch in clean):
        raise TtsError(
            "TTS_INVALID_API_KEY",
            "语音合成 API Key 包含无效字符（如空格、换行、省略号或中文），请粘贴完整原始密钥。",
            422,
        )
    return clean


async def _has_cloud_tts_key(session: AsyncSession, workspace_id: int) -> bool:
    from app.platform.runtime.profile import get_profile_defaults

    if not get_profile_defaults().allows_cloud_byok_persistence:
        return False
    ws_key = f"tts:{workspace_id}"
    row = await session.get(AppSetting, ws_key)
    if row is None:
        return False
    raw = open_setting(ws_key, row.value)
    return isinstance(raw, dict) and bool(str(raw.get("api_key") or "").strip())


async def serialize_tts_settings(session: AsyncSession, workspace_id: int) -> dict[str, Any]:
    from app.platform.runtime.profile import get_profile_defaults

    cfg = await resolve_workspace_tts_config(session, workspace_id)
    configured = bool(cfg.get("api_key"))
    has_cloud_key = await _has_cloud_tts_key(session, workspace_id)
    return {
        "configured": configured,
        "active": configured,
        "api_key_set": configured,
        "has_cloud_key": has_cloud_key,
        "inherited_from_asr": bool(configured and not has_cloud_key and cfg.get("source") == "workspace"),
        "local_byok_only": not get_profile_defaults().allows_cloud_byok_persistence,
        "provider": cfg.get("provider") or DEFAULT_TTS_PROVIDER,
        "base_url": cfg.get("base_url") or DEFAULT_TTS_BASE_URL,
        "model": cfg.get("model") or DEFAULT_TTS_MODEL,
        "voice": cfg.get("voice") or DEFAULT_TTS_VOICE,
        "voice_secondary": cfg.get("voice_secondary") or DEFAULT_TTS_VOICE_SECONDARY,
        "instructions": cfg.get("instructions") or "",
        "key_masked": _mask_key(str(cfg.get("api_key") or "")),
        "source": cfg.get("source") or "none",
        "presets": list(TTS_PRESETS),
    }


def resolve_reused_tts_key(existing: dict[str, Any], *, provider: str, base_url: str, supplied_key: str | None) -> str:
    clean_key = (supplied_key or "").strip()
    if clean_key:
        return _validate_ascii_api_key(clean_key)
    prev_key = str(existing.get("api_key") or "").strip()
    if not prev_key:
        raise TtsError("TTS_API_KEY_REQUIRED", "请填写语音合成 API Key（如 MiniMax / OpenAI / 硅基流动 Key）。", 422)
    prev_p = str(existing.get("provider") or "").strip().lower()
    next_p = (provider or "").strip().lower()
    prev_u = _normalize_speech_url(str(existing.get("base_url") or ""), provider=prev_p)
    next_u = _normalize_speech_url(base_url, provider=next_p)
    if prev_p != next_p or prev_u != next_u:
        raise TtsError("TTS_ENDPOINT_KEY_REQUIRED", "更改语音合成服务商或接口地址时，请重新填写新端点对应的 API Key。", 422)
    return _validate_ascii_api_key(prev_key)


async def save_workspace_tts_settings(
    session: AsyncSession,
    workspace_id: int,
    *,
    provider: str,
    base_url: str,
    model: str,
    voice: str = "",
    voice_secondary: str = "",
    instructions: str = "",
    api_key: str | None = None,
) -> dict[str, Any]:
    clean_provider = (provider or DEFAULT_TTS_PROVIDER).strip()[:40]
    clean_url = base_url.strip()
    if not clean_url:
        raise TtsError("TTS_INVALID_URL", "请填写云端语音合成接口地址。", 422)
    try:
        await validate_model_url(_normalize_speech_url(clean_url, provider=clean_provider))
    except OutboundPolicyError as exc:
        raise TtsError("TTS_OUTBOUND_BLOCKED", _outbound_detail(exc), 422) from exc

    ws_key = f"tts:{workspace_id}"
    row = await session.get(AppSetting, ws_key)
    existing = open_setting(ws_key, row.value) if row is not None else {}
    effective_key = resolve_reused_tts_key(existing, provider=clean_provider, base_url=clean_url, supplied_key=api_key)

    default_v1, default_v2 = _default_voices_for(clean_provider, model)
    payload = {
        "provider": clean_provider,
        "base_url": clean_url[:300],
        "model": (model or DEFAULT_TTS_MODEL).strip()[:160],
        "voice": (voice or default_v1).strip()[:160],
        "voice_secondary": (voice_secondary or default_v2).strip()[:160],
        "instructions": (instructions or "").strip()[:400],
        "api_key": effective_key[:512],
    }
    sealed = seal_setting(ws_key, payload)
    if row is None:
        session.add(AppSetting(key=ws_key, value=sealed))
    else:
        row.value = sealed
    await session.commit()
    return await serialize_tts_settings(session, workspace_id)


async def reset_workspace_tts_settings(session: AsyncSession, workspace_id: int) -> dict[str, Any]:
    await session.execute(delete(AppSetting).where(AppSetting.key == f"tts:{workspace_id}"))
    await session.commit()
    return await serialize_tts_settings(session, workspace_id)


def _normalize_speech_url(raw_url: str, *, provider: str = "") -> str:
    url = raw_url.strip().rstrip("/")
    if not url:
        raise TtsError("TTS_INVALID_URL", "请配置云端语音合成接口地址。", 422)
    if _is_minimax(provider, url):
        if url.endswith("/t2a_v2"):
            return url
        return f"{url}/t2a_v2" if url.endswith("/v1") else url
    if url.endswith("/audio/speech"):
        return url
    return f"{url}/audio/speech" if url.endswith("/v1") else url


def _outbound_detail(exc: OutboundPolicyError) -> str:
    detail = exc.detail
    if isinstance(detail, dict) and detail.get("message"):
        return str(detail["message"])
    return str(detail or "TTS 地址被出站安全策略拒绝。")


async def _prepare_tts_request(
    text: str,
    *,
    cfg: dict[str, Any] | None = None,
    voice: str | None = None,
    speed: float = 1.0,
    response_format: AudioFormat = "mp3",
    sample_rate: int = DEFAULT_PCM_SAMPLE_RATE,
    stream: bool = False,
) -> tuple[bool, str, dict[str, str], dict[str, Any]]:
    clean_text = (text or "").strip()
    if not clean_text:
        raise TtsError("TTS_EMPTY_INPUT", "待合成文本不能为空。", 422)

    resolved = resolve_tts_config(cfg)
    if not resolved["api_key"]:
        raise TtsError("TTS_UNCONFIGURED", "尚未配置云端语音合成 API Key，请前往「设置 → 语音与播客音色」配置。", 503)
    resolved["api_key"] = _validate_ascii_api_key(resolved["api_key"])

    is_mm = _is_minimax(resolved["provider"], resolved["base_url"])
    is_sf = _is_siliconflow(resolved["provider"], resolved["base_url"])
    url = _normalize_speech_url(resolved["base_url"], provider=resolved["provider"])
    try:
        await validate_model_url(url)
    except OutboundPolicyError as exc:
        raise TtsError("TTS_OUTBOUND_BLOCKED", _outbound_detail(exc), 422) from exc

    eff_voice = (voice or resolved["voice"]).strip() or resolved["voice"]
    eff_speed = max(0.5, min(2.0, float(speed)))
    headers = {"Authorization": f"Bearer {resolved['api_key']}", "Content-Type": "application/json"}

    if is_mm:
        audio_setting: dict[str, Any] = (
            {"sample_rate": sample_rate, "format": "pcm", "channel": 1}
            if response_format == "pcm"
            else {"sample_rate": 32000, "bitrate": 128000, "format": "mp3", "channel": 1}
        )
        payload: dict[str, Any] = {
            "model": resolved["model"],
            "text": clean_text,
            "stream": bool(stream),
            "output_format": "hex",
            "voice_setting": {
                "voice_id": eff_voice,
                "speed": eff_speed,
                "vol": 1.0,
                "pitch": 0,
            },
            "audio_setting": audio_setting,
        }
        if stream:
            payload["stream_options"] = {"exclude_aggregated_audio": True}
    else:
        payload = {
            "model": resolved["model"],
            "input": clean_text,
            "voice": eff_voice,
            "response_format": response_format,
            "speed": eff_speed,
        }
        if is_sf:
            if response_format == "pcm":
                payload["sample_rate"] = sample_rate
            if stream:
                payload["stream"] = True
        eff_instructions = resolved["instructions"] or (
            DEFAULT_OPENAI_INSTRUCTIONS if "4o-mini-tts" in resolved["model"].lower() else ""
        )
        if eff_instructions:
            payload["instructions"] = eff_instructions
    return is_mm, url, headers, payload


def _raise_for_tts_status(status_code: int) -> None:
    if status_code in (401, 403):
        raise TtsError("TTS_AUTH_FAILED", "云端语音合成 API Key 无效或无权限，请检查配置。", 502)
    if status_code == 429:
        raise TtsError("TTS_RATE_LIMITED", "云端语音合成触发限流，请稍后再试。", 429)
    if status_code >= 400:
        raise TtsError("TTS_UPSTREAM_ERROR", f"云端语音合成失败（HTTP {status_code}），请检查模型与音色配置。", 502)


async def synthesize_speech(
    text: str,
    *,
    cfg: dict[str, Any] | None = None,
    voice: str | None = None,
    speed: float = 1.0,
    timeout: float = TTS_REQUEST_TIMEOUT_SECONDS,
) -> bytes:
    """Synthesize speech via MiniMax T2A v2 or OpenAI-compatible `/v1/audio/speech` and return MP3 bytes."""
    is_mm, url, headers, payload = await _prepare_tts_request(text, cfg=cfg, voice=voice, speed=speed)

    try:
        async with model_client(url, timeout=timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
    except OutboundPolicyError as exc:
        raise TtsError("TTS_OUTBOUND_BLOCKED", _outbound_detail(exc), 422) from exc
    except httpx.TimeoutException as exc:
        raise TtsError("TTS_TIMEOUT", "云端语音合成超时，请缩短讲稿或稍后重试。", 504) from exc
    except httpx.HTTPError as exc:
        raise TtsError("TTS_NETWORK_ERROR", f"云端语音服务连接失败：{type(exc).__name__}", 502) from exc

    _raise_for_tts_status(resp.status_code)

    if is_mm:
        try:
            body = resp.json()
        except ValueError as exc:
            raise TtsError("TTS_UPSTREAM_ERROR", "MiniMax 语音返回格式异常，请检查接口地址。", 502) from exc
        base_resp = body.get("base_resp") if isinstance(body, dict) else None
        status_code = int(base_resp.get("status_code", 0)) if isinstance(base_resp, dict) else 0
        if status_code != 0:
            err_msg = str(base_resp.get("status_msg") or f"code={status_code}")[:120]
            if status_code in (1004, 2049):
                raise TtsError("TTS_AUTH_FAILED", f"MiniMax API Key 鉴权失败（{err_msg}）。", 502)
            raise TtsError("TTS_UPSTREAM_ERROR", f"MiniMax 语音合成失败：{err_msg}", 502)
        audio_hex = str(((body.get("data") or {}) if isinstance(body, dict) else {}).get("audio") or "").strip()
        if not audio_hex:
            raise TtsError("TTS_EMPTY_AUDIO", "MiniMax 未返回有效音频数据，请检查音色与额度。", 502)
        try:
            audio_bytes = bytes.fromhex(audio_hex)
        except ValueError as exc:
            raise TtsError("TTS_UPSTREAM_ERROR", "MiniMax 返回的音频编码无法解码。", 502) from exc
        if not audio_bytes:
            raise TtsError("TTS_EMPTY_AUDIO", "MiniMax 返回了空音频，请重试。", 502)
        return audio_bytes

    if not resp.content:
        raise TtsError("TTS_EMPTY_AUDIO", "云端语音服务返回了空音频，请重试。", 502)
    return resp.content


async def open_speech_stream(
    text: str,
    *,
    cfg: dict[str, Any] | None = None,
    voice: str | None = None,
    speed: float = 1.0,
    response_format: AudioFormat = "mp3",
    sample_rate: int = DEFAULT_PCM_SAMPLE_RATE,
    timeout: float = TTS_REQUEST_TIMEOUT_SECONDS,
) -> SpeechAudioStream:
    """Stream PCM or MP3 audio chunks from MiniMax SSE or SiliconFlow/OpenAI `/v1/audio/speech`."""
    is_mm, url, headers, payload = await _prepare_tts_request(
        text,
        cfg=cfg,
        voice=voice,
        speed=speed,
        response_format=response_format,
        sample_rate=sample_rate,
        stream=True,
    )
    if is_mm:
        return await open_minimax_sse_stream(
            url=url,
            headers=headers,
            payload=payload,
            audio_format=response_format,
            sample_rate=sample_rate,
            timeout=timeout,
            client_factory=model_client,
            raise_for_status=_raise_for_tts_status,
            outbound_detail=_outbound_detail,
            error_cls=TtsError,
        )

    try:
        return await open_raw_speech_stream(
            url=url,
            headers=headers,
            payload=payload,
            requested_format=response_format,
            sample_rate=sample_rate,
            timeout=timeout,
            client_factory=model_client,
            raise_for_status=_raise_for_tts_status,
            outbound_detail=_outbound_detail,
            error_cls=TtsError,
        )
    except TtsError as exc:
        # Custom OpenAI-compatible relays may not accept `response_format="pcm"`; fall back once to mp3.
        resolved_provider = resolve_tts_config(cfg)["provider"].strip().lower()
        if response_format == "pcm" and resolved_provider == "custom" and exc.code == "TTS_UPSTREAM_ERROR":
            _, fb_url, fb_headers, fb_payload = await _prepare_tts_request(
                text,
                cfg=cfg,
                voice=voice,
                speed=speed,
                response_format="mp3",
                sample_rate=sample_rate,
                stream=True,
            )
            return await open_raw_speech_stream(
                url=fb_url,
                headers=fb_headers,
                payload=fb_payload,
                requested_format="mp3",
                sample_rate=sample_rate,
                timeout=timeout,
                client_factory=model_client,
                raise_for_status=_raise_for_tts_status,
                outbound_detail=_outbound_detail,
                error_cls=TtsError,
            )
        raise


async def test_tts_connection(
    cfg: dict[str, Any],
    *,
    sample_text: str = "你好，这是 InterviewBuddy 真人播客音色试听，祝你面试顺利。",
    voice: str | None = None,
) -> dict[str, Any]:
    """Synthesize a short sample clip to verify TTS credentials, latency, and audible voice quality."""
    resolved = resolve_tts_config(cfg)
    if not resolved["api_key"]:
        raise TtsError("TTS_UNCONFIGURED", "请先填写语音合成 API Key。", 422)
    started = time.perf_counter()
    audio = await synthesize_speech(
        sample_text.strip()[:120] or "你好，这是播客音色试听。",
        cfg=resolved,
        voice=(voice or resolved["voice"]).strip() or resolved["voice"],
        timeout=25.0,
    )
    latency_ms = round((time.perf_counter() - started) * 1000, 1)
    return {
        "ok": True,
        "provider": resolved["provider"],
        "model": resolved["model"],
        "voice": (voice or resolved["voice"]).strip() or resolved["voice"],
        "latency_ms": latency_ms,
        "bytes": len(audio),
        "content_type": "audio/mpeg",
        "audio_base64": base64.b64encode(audio).decode("ascii"),
    }
