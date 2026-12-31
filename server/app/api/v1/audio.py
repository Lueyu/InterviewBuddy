"""Workspace-scoped Cloud ASR audio transcription and sentence-level Cloud TTS speech endpoints."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.registry import get_harness_registry
from app.ai.packs import resolve_pack_id_for_workspace
from app.ai.telemetry.http_middleware import get_logger
from app.api.deps import get_workspace
from app.db import get_session
from app.models import Project, ProjectCard, Workspace
from app.platform.asr import (
    ALLOWED_AUDIO_CONTENT_TYPES,
    ALLOWED_AUDIO_EXTENSIONS,
    MAX_ASR_AUDIO_BYTES,
    AsrError,
    resolve_asr_config,
    transcribe_audio_bytes,
)
from app.platform.auth.secret_storage import SecretStorageError
from app.platform.tts import TtsError, open_speech_stream, resolve_workspace_tts_config, synthesize_speech

router = APIRouter(prefix="/audio", tags=["语音转写与合成"])

async def _audio_config(session, workspace_id: int, *, tts: bool = False):
    try:
        if tts:
            return await resolve_workspace_tts_config(session, workspace_id)
        return await resolve_asr_config(session, workspace_id)
    except (SQLAlchemyError, SecretStorageError):
        raise HTTPException(503, {"code": "AUDIO_CONFIG_UNAVAILABLE", "message": "无法读取工作区语音配置，请稍后重试。"}) from None


MAX_TTS_SPOKEN_CHARS = 1200
MIN_VAD_SPEECH_MS = 180

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?(?:```|$)")
_TAG_BLOCK_RE = re.compile(
    r"<(untrusted_[a-zA-Z0-9_-]*|system|context|tool_call|dsml[^>\s]*)[^>]*>[\s\S]*?</\1>",
    re.IGNORECASE,
)
_ANY_XML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9_-]*(?:\s[^<>]*)?/?>")
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:https?://|/)[^)]+\)")
_URL_RE = re.compile(r"https?://[^\s<>()]+")
_CITATION_RE = re.compile(r"\[\^?\d+(?:\s*,\s*\d+)*\]")
_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
_INLINE_CODE_RE = re.compile(r"`([^`\n]{1,80})`")
_MD_HEADING_OR_QUOTE_RE = re.compile(r"^\s*(?:#{1,6}\s+|>\s+|[-*•]\s+)", re.MULTILINE)
_MD_ORDERED_LIST_CJK_RE = re.compile(r"^\s*(\d{1,2})\.\s+(?=[\u3400-\u9fff])", re.MULTILINE)
_MD_EMPHASIS_RE = re.compile(r"(?:\*\*|__|~~|\*)")
_CJK_PUNCT_SPACE_RE = re.compile(r"[ \t]*([，。！？；：、])[ \t]*")
_ELLIPSIS_RE = re.compile(r"(?:…{1,}|\.{3,}|—{2,})")
_ARROW_CJK_MIXED_RE = re.compile(
    r"(?:(?<=[\u3400-\u9fff])\s*(?:->|=>|→|↔)\s*(?=[\u3400-\u9fffA-Za-z0-9])"
    r"|(?<=[A-Za-z0-9])\s*(?:->|=>|→|↔)\s*(?=[\u3400-\u9fff]))"
)
_ARROW_LATIN_RE = re.compile(r"(?<=[A-Za-z0-9])\s*(?:->|=>|→|↔)\s*(?=[A-Za-z0-9])")
_ARROW_ANY_RE = re.compile(r"\s*(?:->|=>|→|↔)\s*")
_REPEAT_TERMINAL_RE = re.compile(r"([。！？])\1+")
_MULTI_NL_RE = re.compile(r"\n{2,}")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")


class SpeechSynthesisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=4000)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    voice: str | None = Field(default=None, max_length=160)
    stream: bool = Field(default=False)
    response_format: Literal["mp3", "pcm"] = Field(default="mp3")


def strip_for_speech(text: str) -> str:
    """Clean markdown code blocks, tables, citations, URLs, untrusted tags, and pause-triggering punctuation."""
    if not text:
        return ""
    cleaned = _FENCED_CODE_RE.sub(" ", text)
    cleaned = _TAG_BLOCK_RE.sub(" ", cleaned)
    cleaned = _ANY_XML_TAG_RE.sub(" ", cleaned)
    cleaned = _MARKDOWN_LINK_RE.sub(r"\1", cleaned)
    cleaned = _URL_RE.sub("", cleaned)
    cleaned = _CITATION_RE.sub("", cleaned)

    lines: list[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _TABLE_LINE_RE.match(line) or _TABLE_SEP_RE.match(line):
            continue
        if re.fullmatch(r"[-*_]{3,}", line):
            continue
        lines.append(line)
    cleaned = "\n".join(lines)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = cleaned.replace("`", "")
    cleaned = _MD_HEADING_OR_QUOTE_RE.sub("", cleaned)
    cleaned = _MD_EMPHASIS_RE.sub("", cleaned)
    cleaned = _MD_ORDERED_LIST_CJK_RE.sub(r"\1、", cleaned)
    cleaned = _ARROW_CJK_MIXED_RE.sub("到", cleaned)
    cleaned = _ARROW_LATIN_RE.sub(" to ", cleaned)
    cleaned = _ARROW_ANY_RE.sub("，", cleaned)
    cleaned = _ELLIPSIS_RE.sub("，", cleaned)
    cleaned = _REPEAT_TERMINAL_RE.sub(r"\1", cleaned)
    cleaned = _CJK_PUNCT_SPACE_RE.sub(r"\1", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned)
    cleaned = _MULTI_NL_RE.sub("\n", cleaned)
    return cleaned.strip()


async def _collect_workspace_hotwords(session: AsyncSession, ws: Workspace) -> list[str]:
    """Union active Pack hotwords and workspace ProjectCard/Project identifiers."""
    words: list[str] = []
    seen: set[str] = set()

    def _add(raw: object) -> None:
        if not isinstance(raw, str):
            return
        val = raw.strip()
        if len(val) < 2 or len(val) > 64:
            return
        low = val.lower()
        if low not in seen:
            seen.add(low)
            words.append(val)

    from app.ai.packs.overlay import resolve_effective_loaded_pack
    from app.domains.authoring.plugin import _hydrate_workspace_overlays

    await _hydrate_workspace_overlays(session, ws.id)
    reg = get_harness_registry().packs
    if not reg.all():
        try:
            reg.load_default_packs()
        except Exception:
            pass
    pack_id = resolve_pack_id_for_workspace(ws, registry=reg)
    loaded_pack = resolve_effective_loaded_pack(pack_id, workspace_id=ws.id, registry=reg) or reg.get_loaded(pack_id)
    if loaded_pack is not None:
        for hw in loaded_pack.asr_hotwords:
            _add(hw)

    card_rows = (
        await session.execute(
            select(ProjectCard.repo_name, ProjectCard.card_json)
            .where(ProjectCard.workspace_id == ws.id)
            .order_by(ProjectCard.id.desc())
            .limit(20)
        )
    ).all()
    for repo_name, raw_cj in card_rows:
        _add(repo_name)
        cj = raw_cj if isinstance(raw_cj, dict) else {}
        repo = cj.get("repo") if isinstance(cj.get("repo"), dict) else {}
        _add(repo.get("name"))
        for mod in cj.get("modules") or ():
            if isinstance(mod, dict):
                _add(mod.get("key"))
                _add(mod.get("name"))

    project_rows = (
        await session.execute(
            select(Project.name, Project.repo)
            .where(Project.workspace_id == ws.id, Project.archived_at.is_(None))
            .order_by(Project.id.desc())
            .limit(20)
        )
    ).all()
    for proj_name, proj_repo in project_rows:
        _add(proj_name)
        _add(proj_repo)

    return words


@router.get("/capabilities")
async def get_audio_capabilities(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Report whether server-side Cloud TTS / ASR are configured so browsers can fall back cleanly without 503s."""
    is_demo = bool(ws.is_demo or ws.slug == "demo")
    tts_cfg = await _audio_config(session, ws.id, tts=True)
    asr_cfg = await _audio_config(session, ws.id)
    tts_key = str((tts_cfg.get("api_key") if isinstance(tts_cfg, dict) else getattr(tts_cfg, "api_key", "")) or "").strip()
    asr_key = str((asr_cfg.get("api_key") if isinstance(asr_cfg, dict) else getattr(asr_cfg, "api_key", "")) or "").strip()
    return {
        "tts_configured": (not is_demo) and bool(tts_key),
        "asr_configured": (not is_demo) and bool(asr_key),
        "browser_fallback": True,
        "tts_streaming": True,
        "tts_pcm_streaming": True,
        "tts_billing_source": "byok" if tts_key else "unavailable",
        "asr_billing_source": "byok" if asr_key else "unavailable",
        "platform_audio_enabled": False,
    }


@router.post("/transcribe")
async def transcribe_audio(
    file: Annotated[UploadFile, File(...)],
    language: Annotated[str | None, Form()] = None,
    speech_ms: Annotated[int | None, Form()] = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Receive recorded audio (<=5MB) and transcribe via configured Cloud ASR + deterministic hotword normalization."""
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    filename = Path(file.filename or "voice.webm").name[:120]
    ext = Path(filename).suffix.lower()
    raw_ct = (file.content_type or "audio/webm").split(";")[0].strip().lower()
    if raw_ct not in ALLOWED_AUDIO_CONTENT_TYPES and ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise HTTPException(
            422,
            {"code": "ASR_UNSUPPORTED_FORMAT", "message": f"不支持的音频格式：{raw_ct or ext}"},
        )

    t_req = time.perf_counter()
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_ASR_AUDIO_BYTES:
            raise HTTPException(
                413,
                {"code": "ASR_AUDIO_TOO_LARGE", "message": "单次录音不能超过 5MB（约 180 秒 24kbps Opus）。"},
            )
        chunks.append(chunk)

    data = b"".join(chunks)
    read_body_ms = round((time.perf_counter() - t_req) * 1000, 1)
    if not data:
        raise HTTPException(
            422,
            {"code": "ASR_EMPTY_AUDIO", "message": "未采集到有效音频内容，请说话后再发送。"},
        )
    if speech_ms is not None and speech_ms < MIN_VAD_SPEECH_MS:
        raise HTTPException(
            422,
            {"code": "ASR_AUDIO_TOO_SHORT", "message": "有效语音过短，已忽略以避免误触。"},
        )

    cfg = await _audio_config(session, ws.id)
    t_hw0 = time.perf_counter()
    hotwords = await _collect_workspace_hotwords(session, ws)
    hotwords_ms = round((time.perf_counter() - t_hw0) * 1000, 1)
    try:
        result = await transcribe_audio_bytes(
            cfg,
            filename=filename,
            content_type=raw_ct or "audio/webm",
            data=data,
            language=language,
            hotwords=hotwords,
        )
        get_logger("interviewbuddy.audio").info(
            "asr.transcribe.completed",
            provider=result.get("provider"),
            model=result.get("model"),
            audio_bytes=len(data),
            content_type=(raw_ct or "audio/webm")[:64],
            read_body_ms=read_body_ms,
            upstream_ms=result.get("duration_ms"),
            hotwords_ms=hotwords_ms,
            total_ms=round((time.perf_counter() - t_req) * 1000, 1),
        )
        return {**result, "billing_source": "byok", "cost_cny": None}
    except AsrError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc


@router.post("/speech")
async def synthesize_speech_audio(
    body: SpeechSynthesisRequest,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Synthesize a single cleaned spoken sentence via Cloud TTS (returns MP3 bytes)."""
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            403,
            {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"},
        )

    spoken = strip_for_speech(body.text)
    if not spoken:
        raise HTTPException(
            422,
            {"code": "TTS_EMPTY_INPUT", "message": "清洗后待合成口语内容为空。"},
        )
    if len(spoken) > MAX_TTS_SPOKEN_CHARS:
        raise HTTPException(
            422,
            {
                "code": "TTS_TEXT_TOO_LONG",
                "message": f"单次语音合成文本不能超过 {MAX_TTS_SPOKEN_CHARS} 字，请分段发送。",
            },
        )

    tts_cfg = await _audio_config(session, ws.id, tts=True)
    if not tts_cfg.get("api_key"):
        raise HTTPException(503, {"code": "TTS_UNCONFIGURED", "message": "请先配置工作区语音 Key。"})
    try:
        if body.stream:
            stream_kwargs: dict = {
                "cfg": tts_cfg,
                "voice": body.voice,
                "speed": body.speed,
            }
            if body.response_format != "mp3":
                stream_kwargs["response_format"] = body.response_format
            chunk_iter = await open_speech_stream(spoken, **stream_kwargs)
            actual_format = getattr(chunk_iter, "audio_format", body.response_format)
            actual_sample_rate = getattr(chunk_iter, "sample_rate", 24000)
            media_type = getattr(chunk_iter, "media_type", "audio/mpeg")
            resp_headers = {
                "X-Billing-Source": "byok",
                "X-Audio-Stream": "chunked",
                "X-Audio-Format": str(actual_format),
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            }
            if actual_format == "pcm":
                resp_headers["X-Audio-Sample-Rate"] = str(actual_sample_rate)
            return StreamingResponse(
                chunk_iter,
                media_type=media_type,
                headers=resp_headers,
            )
        if body.response_format == "pcm":
            raise HTTPException(
                422,
                {"code": "TTS_PCM_REQUIRES_STREAM", "message": "PCM 原始音频流需同时开启 stream=true。"},
            )
        mp3_bytes = await synthesize_speech(
            spoken,
            cfg=tts_cfg,
            voice=body.voice,
            speed=body.speed,
        )
    except TtsError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc

    return Response(content=mp3_bytes, media_type="audio/mpeg", headers={"X-Billing-Source": "byok"})
