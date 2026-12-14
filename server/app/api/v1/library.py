"""Aggregated workspace library summary endpoint for single-request Library home loading."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace
from app.api.v1.exams import _exam_history_scope
from app.db import get_session
from app.domains.bank.practice import bank_list_question_clause
from app.domains.podcast import library as podcast_library
from app.models import (
    Exam,
    ImportSession,
    MemoryItem,
    Project,
    Question,
    Workspace,
)
from app.models.curation_trace import CurationDecisionTrace
from app.models.podcast import PodcastEpisode
from app.models.study_notes import StudyNote, StudyNoteVersion
from app.platform.asr import resolve_asr_config
from app.platform.auth.secret_storage import SecretStorageError
from app.platform.tts import resolve_workspace_tts_config

router = APIRouter(prefix="/library", tags=["library"])

PRIVATE_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}
_PREVIEWABLE_PODCAST_STATUSES = frozenset({"draft", "synthesizing", "ready", "audio_failed"})


def _resolve_memory_tier(mtype: str | None, tier: str | None) -> str:
    if tier in ("core", "long_term", "short_term"):
        return tier
    if mtype in ("Identity", "StandingRule"):
        return "core"
    if mtype == "WorkingFocus":
        return "short_term"
    return "long_term"


def _is_durable_memory(mtype: str | None, tier: str | None, status: str | None) -> tuple[bool, bool]:
    norm_status = (status or "ACTIVE").upper()
    if norm_status in ("DISMISSED", "SUPERSEDED"):
        return False, False
    if mtype == "WorkingFocus":
        return False, False
    resolved_tier = _resolve_memory_tier(mtype, tier)
    if resolved_tier not in ("core", "long_term"):
        return False, False
    return True, resolved_tier == "core"


async def _safe_audio_capabilities(session: AsyncSession, ws: Workspace) -> dict[str, bool]:
    if ws.is_demo or ws.slug == "demo":
        return {"tts_configured": False, "asr_configured": False}
    tts_configured = False
    asr_configured = False
    try:
        async with session.begin_nested():
            tts_cfg = await resolve_workspace_tts_config(session, ws.id)
        tts_key = str(
            (tts_cfg.get("api_key") if isinstance(tts_cfg, dict) else getattr(tts_cfg, "api_key", ""))
            or ""
        ).strip()
        tts_configured = bool(tts_key)
    except (SQLAlchemyError, SecretStorageError):
        tts_configured = False
    try:
        async with session.begin_nested():
            asr_cfg = await resolve_asr_config(session, ws.id)
        asr_key = str(
            (asr_cfg.get("api_key") if isinstance(asr_cfg, dict) else getattr(asr_cfg, "api_key", ""))
            or ""
        ).strip()
        asr_configured = bool(asr_key)
    except (SQLAlchemyError, SecretStorageError):
        asr_configured = False
    return {
        "tts_configured": tts_configured,
        "asr_configured": asr_configured,
    }


@router.get("/summary")
async def get_library_summary(
    response: Response,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Return all LibraryHome counts, recent study note titles, audio readiness, and podcast previews in one call."""
    memory_rows = (
        await session.execute(
            select(MemoryItem.mtype, MemoryItem.tier, MemoryItem.status).where(
                MemoryItem.workspace_id == ws.id
            )
        )
    ).all()
    durable_memory_count = 0
    core_memory_count = 0
    for mtype, tier, status in memory_rows:
        is_durable, is_core = _is_durable_memory(mtype, tier, status)
        if is_durable:
            durable_memory_count += 1
            if is_core:
                core_memory_count += 1

    projects_count = (
        await session.scalar(
            select(func.count(Project.id)).where(
                Project.workspace_id == ws.id,
                Project.archived_at.is_(None),
            )
        )
        or 0
    )

    questions_count = (
        await session.scalar(
            select(func.count(Question.id)).where(
                bank_list_question_clause(ws.id, mine=False)
            )
        )
        or 0
    )

    admitted_metas = (
        await session.scalars(
            select(Question.generation_meta)
            .select_from(CurationDecisionTrace)
            .join(Question, Question.id == CurationDecisionTrace.admitted_question_id)
            .where(
                CurationDecisionTrace.workspace_id == ws.id,
                Question.workspace_id == ws.id,
                CurationDecisionTrace.admitted_question_id.is_not(None),
                CurationDecisionTrace.explicit_reward >= 0,
            )
        )
    ).all()
    admitted_notes_count = sum(
        1 for meta in admitted_metas if not bool((meta or {}).get("archived"))
    )

    import_metas = (
        await session.scalars(
            select(ImportSession.meta).where(
                ImportSession.workspace_id == ws.id,
                ImportSession.meta["interview_sets"].as_string().is_not(None),
            )
        )
    ).all()
    interview_sets_count = sum(
        len((meta or {}).get("interview_sets") or []) for meta in import_metas
    )

    study_notes_count = (
        await session.scalar(
            select(func.count(StudyNote.id))
            .select_from(StudyNote)
            .join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
            .where(StudyNote.workspace_id == ws.id)
        )
        or 0
    )
    recent_note_titles = list(
        (
            await session.scalars(
                select(StudyNote.title)
                .select_from(StudyNote)
                .join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
                .where(StudyNote.workspace_id == ws.id)
                .order_by(StudyNote.updated_at.desc(), StudyNote.id.desc())
                .limit(2)
            )
        ).all()
    )

    podcast_rows = await session.execute(
        podcast_library.episode_rows(ws.id).order_by(
            PodcastEpisode.source_id.desc(),
            PodcastEpisode.part,
        )
    )
    episodes = [podcast_library.episode_payload(*row) for row in podcast_rows]
    playlists = await podcast_library.list_playlists(
        session, ws.id, {ep["id"] for ep in episodes}
    )
    podcasts_previewable_count = sum(
        1 for ep in episodes if ep.get("status") in _PREVIEWABLE_PODCAST_STATUSES
    )

    history_count = (
        await session.scalar(
            select(func.count(Exam.id)).where(*_exam_history_scope(ws))
        )
        or 0
    )

    audio_capabilities = await _safe_audio_capabilities(session, ws)

    response.headers.update(PRIVATE_HEADERS)
    return {
        "counts": {
            "memory": int(durable_memory_count),
            "core_memory": int(core_memory_count),
            "projects": int(projects_count),
            "questions": int(questions_count),
            "admitted_notes": int(admitted_notes_count),
            "interview_sets": int(interview_sets_count),
            "notes": int(admitted_notes_count + interview_sets_count),
            "study_notes": int(study_notes_count),
            "podcasts_previewable": int(podcasts_previewable_count),
            "materials": int(study_notes_count + podcasts_previewable_count),
            "history": int(history_count),
        },
        "recent_note_titles": recent_note_titles,
        "audio_capabilities": audio_capabilities,
        "podcasts": {
            "episodes": episodes,
            "playlists": playlists,
        },
    }
