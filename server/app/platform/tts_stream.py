"""Streaming Cloud TTS transport helpers: raw PCM/MP3 chunked streams and MiniMax SSE hex decoding."""
from __future__ import annotations

import contextlib
import json
import re
import struct
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal

import httpx

from app.platform.security.outbound import OutboundPolicyError

AudioFormat = Literal["mp3", "pcm"]
DEFAULT_PCM_SAMPLE_RATE = 24000
STREAM_CHUNK_BYTES = 4096
MP3_MEDIA_TYPE = "audio/mpeg"
_PCM_RATE_RE = re.compile(r"(?:^|[;\s])rate\s*=\s*(\d{4,6})(?:$|[;\s])", re.IGNORECASE)

DEFAULT_TTS_BASE_URL = "https://api.siliconflow.cn/v1"
DEFAULT_TTS_MODEL = "FunAudioLLM/CosyVoice2-0.5B"
DEFAULT_TTS_VOICE = "FunAudioLLM/CosyVoice2-0.5B:alex"
DEFAULT_TTS_VOICE_SECONDARY = "FunAudioLLM/CosyVoice2-0.5B:anna"

TTS_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "minimax",
        "label_zh": "MiniMax Speech-2.8（真人播客推荐）",
        "label_en": "MiniMax Speech-2.8 (Recommended)",
        "base_url": "https://api.minimaxi.com/v1/t2a_v2",
        "model": "speech-2.8-turbo",
        "voice": "male-qn-jingying",
        "voice_secondary": "female-shaonv",
        "voices": [
            {"id": "male-qn-jingying", "label_zh": "精英男声 · 沉稳面试官", "label_en": "Warm Male Host"},
            {"id": "female-shaonv", "label_zh": "温柔女声 · 自然伴学", "label_en": "Warm Female Co-Host"},
            {"id": "female-yujie", "label_zh": "知性女声 · 深度架构", "label_en": "Articulate Female"},
            {"id": "male-qn-qingse", "label_zh": "清朗男声 · 对谈搭档", "label_en": "Clear Male"},
            {"id": "presenter_male", "label_zh": "播客男主播", "label_en": "Male Presenter"},
            {"id": "presenter_female", "label_zh": "播客女主播", "label_en": "Female Presenter"},
        ],
    },
    {
        "id": "openai",
        "label_zh": "OpenAI gpt-4o-mini-tts（自然口语）",
        "label_en": "OpenAI gpt-4o-mini-tts",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini-tts",
        "voice": "coral",
        "voice_secondary": "ash",
        "voices": [
            {"id": "coral", "label_zh": "Coral · 温暖自然女声", "label_en": "Coral (Warm Female)"},
            {"id": "ash", "label_zh": "Ash · 沉稳技术男声", "label_en": "Ash (Calm Male)"},
            {"id": "sage", "label_zh": "Sage · 清澈播客声", "label_en": "Sage (Clear Host)"},
            {"id": "alloy", "label_zh": "Alloy · 均衡中性", "label_en": "Alloy (Balanced)"},
            {"id": "nova", "label_zh": "Nova · 轻快明朗", "label_en": "Nova (Bright)"},
        ],
    },
    {
        "id": "siliconflow",
        "label_zh": "硅基流动 CosyVoice2（高性价比）",
        "label_en": "SiliconFlow CosyVoice2",
        "base_url": DEFAULT_TTS_BASE_URL,
        "model": DEFAULT_TTS_MODEL,
        "voice": DEFAULT_TTS_VOICE,
        "voice_secondary": DEFAULT_TTS_VOICE_SECONDARY,
        "voices": [
            {"id": "FunAudioLLM/CosyVoice2-0.5B:alex", "label_zh": "Alex · 沉稳男声", "label_en": "Alex (Male)"},
            {"id": "FunAudioLLM/CosyVoice2-0.5B:anna", "label_zh": "Anna · 清晰女声", "label_en": "Anna (Female)"},
            {"id": "FunAudioLLM/CosyVoice2-0.5B:benjamin", "label_zh": "Benjamin · 低沉男声", "label_en": "Benjamin (Deep)"},
            {"id": "FunAudioLLM/CosyVoice2-0.5B:charles", "label_zh": "Charles · 磁性男声", "label_en": "Charles (Warm)"},
            {"id": "FunAudioLLM/CosyVoice2-0.5B:david", "label_zh": "David · 轻快男声", "label_en": "David (Bright)"},
            {"id": "FunAudioLLM/CosyVoice2-0.5B:bella", "label_zh": "Bella · 活力女声", "label_en": "Bella (Lively)"},
            {"id": "FunAudioLLM/CosyVoice2-0.5B:claire", "label_zh": "Claire · 柔和女声", "label_en": "Claire (Soft)"},
            {"id": "FunAudioLLM/CosyVoice2-0.5B:diana", "label_zh": "Diana · 明朗女声", "label_en": "Diana (Clear)"},
        ],
    },
    {
        "id": "custom",
        "label_zh": "自定义 OpenAI 兼容 / MiniMax",
        "label_en": "Custom OpenAI-Compatible",
        "base_url": "",
        "model": DEFAULT_TTS_MODEL,
        "voice": DEFAULT_TTS_VOICE,
        "voice_secondary": DEFAULT_TTS_VOICE_SECONDARY,
        "voices": [],
    },
)


def media_type_for_format(audio_format: AudioFormat, sample_rate: int = DEFAULT_PCM_SAMPLE_RATE) -> str:
    if audio_format == "pcm":
        return f"audio/pcm;rate={sample_rate};encoding=signed-int;bits=16;channels=1"
    return MP3_MEDIA_TYPE


class SpeechAudioStream:
    """Async byte-chunk stream carrying negotiated audio format & sample rate metadata."""

    def __init__(
        self,
        iterator: AsyncIterator[bytes],
        *,
        audio_format: AudioFormat = "mp3",
        sample_rate: int = DEFAULT_PCM_SAMPLE_RATE,
        closer: Callable[[], Any] | None = None,
    ) -> None:
        self._iterator = iterator
        self._closer = closer
        self.audio_format: AudioFormat = audio_format
        self.sample_rate = sample_rate
        self.media_type = media_type_for_format(audio_format, sample_rate)

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._iterator

    async def aclose(self) -> None:
        if self._closer is not None:
            fn = self._closer
            self._closer = None
            await fn()
        elif hasattr(self._iterator, "aclose"):
            await self._iterator.aclose()


def _parse_wav_pcm_header(chunk: bytes) -> tuple[int, int] | None:
    """Parse a standard RIFF/WAVE PCM header; return `(sample_rate, data_offset)` for 16-bit mono PCM."""
    if len(chunk) < 44 or chunk[:4] != b"RIFF" or chunk[8:12] != b"WAVE":
        return None
    pos = 12
    fmt_sr: int | None = None
    while pos + 8 <= len(chunk):
        sub_id = chunk[pos : pos + 4]
        sub_size = struct.unpack_from("<I", chunk, pos + 4)[0]
        data_start = pos + 8
        if sub_id == b"fmt " and sub_size >= 16 and data_start + 16 <= len(chunk):
            audio_fmt, channels, sr, _br, _ba, bits = struct.unpack_from("<HHIIHH", chunk, data_start)
            if audio_fmt != 1 or channels != 1 or bits != 16 or not (8000 <= sr <= 96000):
                return None
            fmt_sr = sr
        elif sub_id == b"data":
            return (fmt_sr, data_start) if fmt_sr is not None else None
        pos = data_start + sub_size + (sub_size & 1)
    return None


def _looks_like_json_error(chunk: bytes) -> bool:
    stripped = chunk.lstrip()
    if not stripped or stripped[0:1] != b"{":
        return False
    try:
        parsed = json.loads(stripped.decode("utf-8"))
    except Exception:
        return False
    return isinstance(parsed, dict) and any(k in parsed for k in ("error", "message", "code", "base_resp", "detail"))


def parse_minimax_sse_line(
    raw_line: str,
    *,
    error_cls: type[Exception],
    saw_incremental: bool,
) -> tuple[bytes, bool]:
    """Decode one MiniMax t2a_v2 SSE line into `(audio_bytes, is_incremental_chunk)`.

    Skips non-data lines and guards against MiniMax's trailing `status == 2` aggregated-audio
    reflection so streamed speech is never duplicated back-to-back.
    """
    line = (raw_line or "").strip()
    if not line or line.startswith((":", "event:", "id:", "retry:")):
        return b"", False
    if line.startswith("data:"):
        line = line[5:].strip()
    if not line or line == "[DONE]":
        return b"", False

    try:
        body = json.loads(line)
    except ValueError as exc:
        raise error_cls("TTS_UPSTREAM_ERROR", "MiniMax 流式语音返回格式异常，请检查接口地址。", 502) from exc

    if not isinstance(body, dict):
        return b"", False

    base_resp = body.get("base_resp")
    status_code = int(base_resp.get("status_code", 0)) if isinstance(base_resp, dict) else 0
    if status_code != 0:
        err_msg = str(base_resp.get("status_msg") or f"code={status_code}")[:120]
        if status_code in (1004, 2049):
            raise error_cls("TTS_AUTH_FAILED", f"MiniMax API Key 鉴权失败（{err_msg}）。", 502)
        raise error_cls("TTS_UPSTREAM_ERROR", f"MiniMax 语音合成失败：{err_msg}", 502)

    data = body.get("data")
    if not isinstance(data, dict):
        return b"", False
    audio_hex = str(data.get("audio") or "").strip()
    chunk_status = data.get("status")
    if not audio_hex:
        return b"", False
    # MiniMax t2a_v2 streams incremental chunks with status=1 and may echo the full
    # aggregated audio on status=2 unless excluded; skip duplicate reflection.
    if chunk_status == 2 and saw_incremental:
        return b"", False
    try:
        audio_bytes = bytes.fromhex(audio_hex)
    except ValueError as exc:
        raise error_cls("TTS_UPSTREAM_ERROR", "MiniMax 返回的流式音频编码无法解码。", 502) from exc
    return audio_bytes, chunk_status != 2


async def open_minimax_sse_stream(
    *,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    audio_format: AudioFormat,
    sample_rate: int,
    timeout: float,
    client_factory: Callable[..., Any],
    raise_for_status: Callable[[int], None],
    outbound_detail: Callable[[OutboundPolicyError], str],
    error_cls: type[Exception],
) -> SpeechAudioStream:
    """Open a true HTTP SSE stream to MiniMax t2a_v2 and decode hex audio chunks incrementally."""
    stack = contextlib.AsyncExitStack()
    try:
        client = await stack.enter_async_context(client_factory(url, timeout=timeout))
        resp = await stack.enter_async_context(client.stream("POST", url, headers=headers, json=payload))
        raise_for_status(resp.status_code)
        line_iter = resp.aiter_lines()
        first_chunk = b""
        saw_incremental = False
        async for raw_line in line_iter:
            chunk, is_inc = parse_minimax_sse_line(
                raw_line,
                error_cls=error_cls,
                saw_incremental=saw_incremental,
            )
            if is_inc and chunk:
                saw_incremental = True
            if chunk:
                first_chunk = chunk
                break
        if not first_chunk:
            raise error_cls("TTS_EMPTY_AUDIO", "MiniMax 未返回有效流式音频数据，请检查音色与额度。", 502)
    except error_cls:
        await stack.aclose()
        raise
    except OutboundPolicyError as exc:
        await stack.aclose()
        raise error_cls("TTS_OUTBOUND_BLOCKED", outbound_detail(exc), 422) from exc
    except httpx.TimeoutException as exc:
        await stack.aclose()
        raise error_cls("TTS_TIMEOUT", "云端语音合成超时，请缩短讲稿或稍后重试。", 504) from exc
    except httpx.HTTPError as exc:
        await stack.aclose()
        raise error_cls("TTS_NETWORK_ERROR", f"云端语音服务连接失败：{type(exc).__name__}", 502) from exc
    except BaseException:
        await stack.aclose()
        raise

    async def _stream_chunks() -> AsyncIterator[bytes]:
        nonlocal saw_incremental
        try:
            yield first_chunk
            async for raw_line in line_iter:
                chunk, is_inc = parse_minimax_sse_line(
                    raw_line,
                    error_cls=error_cls,
                    saw_incremental=saw_incremental,
                )
                if is_inc and chunk:
                    saw_incremental = True
                if chunk:
                    yield chunk
        finally:
            await stack.aclose()

    return SpeechAudioStream(
        _stream_chunks(),
        audio_format=audio_format,
        sample_rate=sample_rate,
        closer=stack.aclose,
    )


async def open_raw_speech_stream(
    *,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    requested_format: AudioFormat,
    sample_rate: int,
    timeout: float,
    client_factory: Callable[..., Any],
    raise_for_status: Callable[[int], None],
    outbound_detail: Callable[[OutboundPolicyError], str],
    error_cls: type[Exception],
) -> SpeechAudioStream:
    """Open a raw chunked HTTP audio stream (PCM or MP3) with upfront first-chunk validation."""
    stack = contextlib.AsyncExitStack()
    try:
        client = await stack.enter_async_context(client_factory(url, timeout=timeout))
        resp = await stack.enter_async_context(client.stream("POST", url, headers=headers, json=payload))
        raise_for_status(resp.status_code)
        resp_headers = getattr(resp, "headers", None) or {}
        upstream_ct = str(resp_headers.get("content-type") or "").lower()
        if "application/json" in upstream_ct or upstream_ct.startswith("text/"):
            raise error_cls("TTS_UPSTREAM_ERROR", "云端语音服务返回了非音频错误响应，请检查模型与音色配置。", 502)

        actual_format: AudioFormat = requested_format
        actual_rate = sample_rate
        if requested_format == "pcm":
            if "audio/mpeg" in upstream_ct or "audio/mp3" in upstream_ct:
                actual_format = "mp3"
            else:
                rate_match = _PCM_RATE_RE.search(upstream_ct)
                if rate_match:
                    parsed_sr = int(rate_match.group(1))
                    if 8000 <= parsed_sr <= 96000:
                        actual_rate = parsed_sr

        byte_iter = resp.aiter_bytes(chunk_size=STREAM_CHUNK_BYTES)
        first_chunk = b""
        async for chunk in byte_iter:
            if chunk:
                first_chunk = chunk
                break
        if not first_chunk:
            raise error_cls("TTS_EMPTY_AUDIO", "云端语音服务返回了空音频，请重试。", 502)
        if _looks_like_json_error(first_chunk):
            raise error_cls("TTS_UPSTREAM_ERROR", "云端语音服务返回了非音频错误响应，请检查模型与音色配置。", 502)

        if actual_format == "pcm" and (
            "audio/wav" in upstream_ct or "audio/x-wav" in upstream_ct or first_chunk[:4] == b"RIFF"
        ):
            wav_info = _parse_wav_pcm_header(first_chunk)
            if wav_info is None:
                raise error_cls("TTS_UPSTREAM_ERROR", "云端语音服务返回了不支持的 WAV 流格式。", 502)
            actual_rate, data_offset = wav_info
            first_chunk = first_chunk[data_offset:]
            while not first_chunk:
                async for chunk in byte_iter:
                    if chunk:
                        first_chunk = chunk
                        break
                else:
                    raise error_cls("TTS_EMPTY_AUDIO", "云端语音服务返回了空音频，请重试。", 502)
    except error_cls:
        await stack.aclose()
        raise
    except OutboundPolicyError as exc:
        await stack.aclose()
        raise error_cls("TTS_OUTBOUND_BLOCKED", outbound_detail(exc), 422) from exc
    except httpx.TimeoutException as exc:
        await stack.aclose()
        raise error_cls("TTS_TIMEOUT", "云端语音合成超时，请缩短讲稿或稍后重试。", 504) from exc
    except httpx.HTTPError as exc:
        await stack.aclose()
        raise error_cls("TTS_NETWORK_ERROR", f"云端语音服务连接失败：{type(exc).__name__}", 502) from exc
    except BaseException:
        await stack.aclose()
        raise

    async def _stream_chunks() -> AsyncIterator[bytes]:
        try:
            yield first_chunk
            async for chunk in byte_iter:
                if chunk:
                    yield chunk
        finally:
            await stack.aclose()

    return SpeechAudioStream(
        _stream_chunks(),
        audio_format=actual_format,
        sample_rate=actual_rate,
        closer=stack.aclose,
    )
