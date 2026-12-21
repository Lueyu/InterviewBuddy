"""Aggregated workspace library summary endpoint for single-request Library home loading."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace
from app.api.v1.exams import _exam_history_scope
from app.db import get_session
from app.domains.bank.practice import bank_list_question_clause
from app.domains.bank.wrong_book import count_unresolved_wrong_questions
from app.domains.learning.dream_report import get_latest_dream_report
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
from app.models.study_notes import StudyCard, StudyNote, StudyNoteVersion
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


async def _build_library_curriculum_summary(
    session: AsyncSession, workspace_id: int
) -> dict | None:
    """Return lightweight interactive curriculum summary for /library Bento card."""
    rows = (
        await session.execute(
            select(
                StudyNote.id,
                StudyNote.title,
                StudyNote.order_no,
                StudyNote.mastery_status,
                StudyNote.last_study_session_id,
            )
            .where(
                StudyNote.workspace_id == workspace_id,
                StudyNote.kind == "curriculum",
                StudyNote.current_version_id.is_not(None),
            )
            .order_by(StudyNote.order_no.asc().nulls_last(), StudyNote.id.asc())
        )
    ).all()
    if not rows:
        return None

    total_lessons = len(rows)
    mastered_lessons = sum(1 for r in rows if r.mastery_status == "MASTERED")
    in_progress_lessons = sum(1 for r in rows if r.mastery_status == "IN_PROGRESS")
    next_row = next((r for r in rows if r.mastery_status == "IN_PROGRESS"), None) or next(
        (r for r in rows if r.mastery_status != "MASTERED"), rows[0]
    )

    now_utc = datetime.now(timezone.utc)
    note_ids = [r.id for r in rows]
    card_rows = (
        await session.execute(
            select(StudyCard.note_id, StudyCard.next_review_at, StudyCard.lapses).where(
                StudyCard.workspace_id == workspace_id,
                StudyCard.note_id.in_(note_ids),
                StudyCard.status == "ACTIVE",
            )
        )
    ).all()
    due_cards = 0
    weak_cards = 0
    for _nid, next_rev, lapses in card_rows:
        if next_rev is not None:
            nr = next_rev if next_rev.tzinfo is not None else next_rev.replace(tzinfo=timezone.utc)
            if nr <= now_utc:
                due_cards += 1
        if (lapses or 0) > 0:
            weak_cards += 1

    return {
        "total_lessons": int(total_lessons),
        "mastered_lessons": int(mastered_lessons),
        "in_progress_lessons": int(in_progress_lessons),
        "due_cards": int(due_cards),
        "weak_cards": int(weak_cards),
        "next_lesson_id": int(next_row.id),
        "next_lesson_title": str(next_row.title or ""),
        "next_lesson_order_no": next_row.order_no,
        "last_study_session_id": next_row.last_study_session_id,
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
            select(
                MemoryItem.mtype,
                MemoryItem.tier,
                MemoryItem.status,
                MemoryItem.content,
            )
            .where(MemoryItem.workspace_id == ws.id)
            .order_by(MemoryItem.updated_at.desc(), MemoryItem.id.desc())
        )
    ).all()
    durable_memory_count = 0
    core_memory_count = 0
    latest_memory_preview: str | None = None
    for mtype, tier, status, content in memory_rows:
        is_durable, is_core = _is_durable_memory(mtype, tier, status)
        if is_durable:
            durable_memory_count += 1
            if is_core:
                core_memory_count += 1
            if latest_memory_preview is None and isinstance(content, str) and content.strip():
                clean_mem = " ".join(content.split())
                latest_memory_preview = clean_mem[:72] + ("…" if len(clean_mem) > 72 else "")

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
    recent_note_rows = (
        await session.execute(
            select(StudyNote.id, StudyNote.title, StudyNote.updated_at)
            .select_from(StudyNote)
            .join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
            .where(StudyNote.workspace_id == ws.id)
            .order_by(StudyNote.updated_at.desc(), StudyNote.id.desc())
            .limit(20)
        )
    ).all()
    recent_note_titles = [
        str(note_title) for _note_id, note_title, _updated in recent_note_rows[:2] if note_title
    ]

    project_rows = (
        await session.execute(
            select(Project.id, Project.name, Project.last_scanned_at, Project.created_at)
            .where(
                Project.workspace_id == ws.id,
                Project.archived_at.is_(None),
            )
            .order_by(Project.created_at.desc(), Project.id.desc())
            .limit(20)
        )
    ).all()

    sources: list[dict[str, str]] = []
    for note_id, note_title, note_updated in recent_note_rows:
        sources.append(
            {
                "source_id": f"NOTE-{note_id}",
                "kind": "note",
                "title": str(note_title or f"学习笔记 #{note_id}"),
                "updated_at": note_updated.date().isoformat() if note_updated else "",
                "to": f"/library/materials?note={note_id}",
            }
        )
    for proj_id, proj_name, proj_scanned, proj_created in project_rows:
        proj_ts = proj_scanned or proj_created
        sources.append(
            {
                "source_id": f"PROJ-{proj_id}",
                "kind": "project",
                "title": str(proj_name or f"项目 #{proj_id}"),
                "updated_at": proj_ts.date().isoformat() if proj_ts else "",
                "to": "/library/projects",
            }
        )
    seen_set_ids: set[str] = set()
    for meta in import_metas:
        for item in (meta or {}).get("interview_sets") or []:
            if not isinstance(item, dict):
                continue
            raw_sid = str(item.get("id") or "").strip()
            if not raw_sid or raw_sid in seen_set_ids:
                continue
            seen_set_ids.add(raw_sid)
            sources.append(
                {
                    "source_id": f"SET-{raw_sid}",
                    "kind": "set",
                    "title": str(
                        item.get("title")
                        or item.get("project_name")
                        or f"面经合集 {raw_sid}"
                    ),
                    "updated_at": "",
                    "to": "/library/notes",
                }
            )
            if len(seen_set_ids) >= 20:
                break
        if len(seen_set_ids) >= 20:
            break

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

    wrong_questions_count = await count_unresolved_wrong_questions(session, ws.id)

    dream_pending_count = 0
    dream_last_date: str | None = None
    try:
        async with session.begin_nested():
            dream_report = await get_latest_dream_report(session, ws)
    except SQLAlchemyError:
        dream_report = None
    if isinstance(dream_report, dict):
        raw_date = dream_report.get("date_shanghai")
        if isinstance(raw_date, str) and raw_date.strip():
            dream_last_date = raw_date.strip()
        proposal = dream_report.get("tool_proposal")
        if isinstance(proposal, dict) and proposal.get("status") == "PENDING_APPROVAL":
            args = proposal.get("arguments")
            if isinstance(args, dict) and isinstance(args.get("proposals"), list):
                dream_pending_count = len(args["proposals"])
            elif isinstance(proposal.get("diff_fields"), list):
                dream_pending_count = len(proposal["diff_fields"])
            elif isinstance(dream_report.get("proposed_items"), list):
                dream_pending_count = len(dream_report["proposed_items"])

    audio_capabilities = await _safe_audio_capabilities(session, ws)
    curriculum_summary = await _build_library_curriculum_summary(session, ws.id)

    response.headers.update(PRIVATE_HEADERS)
    return {
        "counts": {
            "memory": int(durable_memory_count),
            "core_memory": int(core_memory_count),
            "projects": int(projects_count),
            "questions": int(questions_count),
            "wrong_questions": int(wrong_questions_count),
            "admitted_notes": int(admitted_notes_count),
            "interview_sets": int(interview_sets_count),
            "notes": int(admitted_notes_count + interview_sets_count),
            "study_notes": int(study_notes_count),
            "curriculum_lessons": int((curriculum_summary or {}).get("total_lessons", 0)),
            "podcasts_previewable": int(podcasts_previewable_count),
            "materials": int(study_notes_count + podcasts_previewable_count),
            "history": int(history_count),
            "dream_pending": int(dream_pending_count),
        },
        "curriculum": curriculum_summary,
        "latest_memory_preview": latest_memory_preview,
        "dream_last_date": dream_last_date,
        "recent_note_titles": recent_note_titles,
        "sources": sources,
        "audio_capabilities": audio_capabilities,
        "podcasts": {
            "episodes": episodes,
            "playlists": playlists,
        },
    }
