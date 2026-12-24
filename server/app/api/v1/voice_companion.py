"""Bedside Voice Companion session bootstrap and post-session study note API."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace
from app.db import get_session
from app.domains.study.chat.turn_memory import _load_project_dossier_summary
from app.domains.study.voice_companion import (
    VOICE_COMPANION_CHANNEL,
    load_active_workspace_jd,
    load_voice_companion_project_cards,
)
from app.domains.study.voice_companion_notes import (
    VoiceCompanionNoteError,
    finish_voice_companion_note,
)
from app.models import Project, StudySession, Workspace
from app.platform.asr import resolve_asr_config
from app.platform.i18n.core import request_language
from app.platform.tts import resolve_workspace_tts_config

router = APIRouter(prefix="/voice-companion", tags=["语音伴学"])

Owner = Annotated[Workspace, Depends(get_workspace)]
Db = Annotated[AsyncSession, Depends(get_session)]


def _guard_demo(ws: Workspace) -> None:
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})


class VoiceCompanionSessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    session_id: int | None = Field(default=None, gt=0)
    project_id: int | None = Field(default=None, gt=0)
    mode: Literal["auto", "flash", "strong"] = "auto"
    title: str | None = Field(default=None, min_length=1, max_length=160)
    resume_latest: bool = True


class VoiceCompanionFinishNoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request_id: str = Field(min_length=1, max_length=100)
    note_id: int | None = Field(default=None, gt=0)
    end_session: bool = True


async def _audio_status_summary(session: AsyncSession, workspace_id: int) -> dict[str, Any]:
    try:
        asr_cfg = await resolve_asr_config(session, workspace_id)
    except Exception:
        asr_cfg = {}
    try:
        tts_cfg = await resolve_workspace_tts_config(session, workspace_id)
    except Exception:
        tts_cfg = {}
    asr_key = str((asr_cfg.get("api_key") if isinstance(asr_cfg, dict) else getattr(asr_cfg, "api_key", "")) or "").strip()
    tts_key = str((tts_cfg.get("api_key") if isinstance(tts_cfg, dict) else getattr(tts_cfg, "api_key", "")) or "").strip()
    return {
        "asr_configured": bool(asr_key),
        "tts_configured": bool(tts_key),
        "asr_provider": str((asr_cfg.get("provider") if isinstance(asr_cfg, dict) else "") or ""),
        "asr_model": str((asr_cfg.get("model") if isinstance(asr_cfg, dict) else "") or ""),
        "tts_provider": str((tts_cfg.get("provider") if isinstance(tts_cfg, dict) else "") or ""),
        "tts_model": str((tts_cfg.get("model") if isinstance(tts_cfg, dict) else "") or ""),
    }


@router.post("/sessions")
async def start_or_resume_voice_companion_session(
    body: VoiceCompanionSessionIn,
    ws: Owner,
    db: Db,
) -> dict[str, Any]:
    """Start or resume a Bedside Voice Companion StudySession with project & JD grounding preview."""
    _guard_demo(ws)
    if body.project_id is not None:
        proj = await db.scalar(
            select(Project).where(
                Project.id == body.project_id,
                Project.workspace_id == ws.id,
                Project.archived_at.is_(None),
            )
        )
        if proj is None:
            raise HTTPException(
                404,
                {"code": "PROJECT_NOT_FOUND", "message": "指定的项目不存在、不属于当前工作区或已归档。"},
            )

    resumed = False
    row: StudySession | None = None
    if body.session_id is not None:
        explicit = await db.scalar(
            select(StudySession).where(
                StudySession.id == body.session_id,
                StudySession.workspace_id == ws.id,
            )
        )
        if explicit is None:
            raise HTTPException(
                404,
                {"code": "SESSION_NOT_FOUND", "message": "指定的学习会话不存在或不属于当前工作区。"},
            )
        ectx = explicit.context if isinstance(explicit.context, dict) else {}
        if explicit.status == "active" and explicit.active_mode != "voice_mock" and not ectx.get("voice_mock"):
            row = explicit
            resumed = True
    elif body.resume_latest:
        candidates = (
            await db.scalars(
                select(StudySession)
                .where(StudySession.workspace_id == ws.id, StudySession.status == "active")
                .order_by(desc(StudySession.updated_at), desc(StudySession.id))
                .limit(12)
            )
        ).all()
        for cand in candidates:
            cctx = cand.context if isinstance(cand.context, dict) else {}
            if cctx.get("channel") == VOICE_COMPANION_CHANNEL and not cctx.get("voice_mock"):
                if body.project_id is not None and cctx.get("project_id") != body.project_id:
                    continue
                row = cand
                resumed = True
                break

    if row is None:
        default_title = "语音伴学" if request_language() != "en" else "Voice Companion"
        ctx: dict[str, Any] = {
            "channel": VOICE_COMPANION_CHANNEL,
            "mode": body.mode,
            "topic": "",
            "source_type": "free",
        }
        if body.project_id is not None:
            ctx["project_id"] = body.project_id
        row = StudySession(
            workspace_id=ws.id,
            title=(body.title or default_title)[:160],
            status="active",
            active_mode="free",
            context=ctx,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)

    project_id = body.project_id or (row.context or {}).get("project_id")
    dossiers = await _load_project_dossier_summary(db, ws.id, project_id=project_id) or []
    cards = await load_voice_companion_project_cards(db, ws.id, project_id=project_id)
    jd = await load_active_workspace_jd(db, ws.id)
    audio = await _audio_status_summary(db, ws.id)

    return {
        "ok": True,
        "session_id": row.id,
        "resumed": resumed,
        "title": row.title,
        "status": row.status,
        "channel": VOICE_COMPANION_CHANNEL,
        "grounding": {
            "project_names": [str(d.get("name") or "") for d in dossiers if d.get("name")],
            "project_cards_count": len(cards),
            "active_jd_title": jd.title if jd is not None else None,
        },
        "audio": audio,
    }


@router.post("/sessions/{session_id}/finish-note")
async def finish_session_and_generate_note(
    session_id: int,
    body: VoiceCompanionFinishNoteIn,
    ws: Owner,
    db: Db,
) -> dict[str, Any]:
    """Finish a voice companion session and synthesize a clean, interview-ready StudyNote (no SRS/memory writes)."""
    _guard_demo(ws)
    try:
        return await finish_voice_companion_note(
            db,
            ws.id,
            session_id,
            request_id=body.request_id,
            note_id=body.note_id,
            end_session=body.end_session,
            language=request_language(),
        )
    except VoiceCompanionNoteError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc
