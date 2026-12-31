"""Lightweight 48-hour recent study anchor for Z4 dynamic turn context (<= 120 tokens)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.exam import Exam
from app.models.study_notes import StudyNote

RECENT_ANCHOR_WINDOW_HOURS = 48
_MAX_LESSONS = 3
_MAX_EXAMS = 2
_MAX_TITLE_CHARS = 56


def _clip(text: str | None, limit: int = _MAX_TITLE_CHARS) -> str:
    clean = " ".join(str(text or "").split()).strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


async def load_recent_study_anchor(
    session: AsyncSession,
    workspace_id: int,
    *,
    hours: int = RECENT_ANCHOR_WINDOW_HOURS,
    exclude_note_id: int | None = None,
) -> dict[str, Any] | None:
    """Fetch a compact 48h study anchor (recent active lessons + completed exams) for Z4 tail injection."""
    if not isinstance(session, AsyncSession):
        return None
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours)))
    note_stmt = (
        select(StudyNote.id, StudyNote.title, StudyNote.kind, StudyNote.mastery_status)
        .where(
            StudyNote.workspace_id == workspace_id,
            StudyNote.kind.in_(("curriculum", "session_note")),
            StudyNote.current_version_id.is_not(None),
            StudyNote.updated_at >= cutoff,
        )
        .order_by(StudyNote.updated_at.desc(), StudyNote.id.desc())
        .limit(_MAX_LESSONS + 1)
    )
    note_rows = (await session.execute(note_stmt)).all()
    lessons: list[dict[str, Any]] = []
    for row in note_rows:
        if exclude_note_id is not None and int(row.id) == int(exclude_note_id):
            continue
        title = _clip(row.title)
        if not title:
            continue
        lessons.append({
            "note_id": int(row.id),
            "title": title,
            "kind": str(row.kind or "curriculum"),
        })
        if len(lessons) >= _MAX_LESSONS:
            break

    exam_stmt = (
        select(Exam.id, Exam.title, Exam.score)
        .where(
            Exam.workspace_id == workspace_id,
            Exam.status == Exam.STATUS_COMPLETED,
            Exam.completed_at.is_not(None),
            Exam.completed_at >= cutoff,
        )
        .order_by(Exam.completed_at.desc(), Exam.id.desc())
        .limit(_MAX_EXAMS)
    )
    exam_rows = (await session.execute(exam_stmt)).all()
    exams = [
        {
            "exam_id": int(row.id),
            "title": _clip(row.title),
            **({"score": round(float(row.score), 1)} if row.score is not None else {}),
        }
        for row in exam_rows
        if _clip(row.title)
    ]

    if not lessons and not exams:
        return None
    return {
        "window_hours": int(hours),
        **({"lessons": lessons} if lessons else {}),
        **({"exams": exams} if exams else {}),
    }


def format_recent_study_anchor_hint(anchor: dict[str, Any]) -> str:
    """Return compact Z4 guidance for resolving ambiguous short domain references across sessions."""
    parts: list[str] = []
    lessons = anchor.get("lessons") or []
    exams = anchor.get("exams") or []
    if lessons:
        parts.append("lessons: " + "; ".join(f"#{x['note_id']} {x['title']}" for x in lessons[:_MAX_LESSONS]))
    if exams:
        parts.append("exams: " + "; ".join(f"#{x['exam_id']} {x['title']}" for x in exams[:_MAX_EXAMS]))
    summary = " | ".join(parts)
    return (
        f"Recent 48h workspace study activity ({summary}). "
        "Ignore when the user's question is already specific and unrelated. "
        "When the user uses an ambiguous short domain phrase (e.g. '外层闸门', '刚学的', '那道题') "
        "that could match multiple mechanisms in the repo, cross-check these recent lessons/exams first "
        "and explicitly confirm or cover the recent study topic before assuming an unrelated module."
    )
