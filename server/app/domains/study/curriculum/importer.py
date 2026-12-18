"""Idempotent curriculum lesson & SRS seed importer preserving personal notes and SRS progress."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.study.curriculum.sections import extract_sections
from app.models import Workspace
from app.models.study_notes import StudyCard, StudyNote, StudyNoteVersion


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CurriculumCardIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    external_card_key: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=1, max_length=3000)
    answer: str = Field(min_length=1, max_length=8000)
    knowledge_point: str = Field(min_length=1, max_length=180)
    card_kind: Literal["concept", "tradeoff", "code_mechanism", "failure_mode", "metric"] = "concept"
    requires_dimensions: list[str] = Field(default_factory=list, max_length=8)


class CurriculumLessonIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    external_key: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=160)
    domain_id: str | None = Field(default=None, max_length=64)
    topic_id: str | None = Field(default=None, max_length=80)
    order_no: int | None = Field(default=None, ge=0, le=9999)
    source_repo: str | None = Field(default=None, max_length=200)
    body_markdown: str = Field(min_length=1, max_length=120_000)
    cards: list[CurriculumCardIn] = Field(default_factory=list, max_length=40)


class CurriculumImportBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[CurriculumLessonIn] = Field(min_length=1, max_length=50)


class PersonalNotesPatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    personal_notes_md: str = Field(default="", max_length=80_000)
    expected_updated_at: datetime | None = None


def _ensure_writable_workspace(ws: Workspace) -> None:
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式，不允许导入或修改课程精讲。")


async def import_curriculum_items(
    db: AsyncSession,
    ws: Workspace,
    items: list[CurriculumLessonIn],
) -> dict[str, Any]:
    """Idempotently upsert curriculum notes and seed cards without overwriting personal notes or SRS state."""
    _ensure_writable_workspace(ws)
    now = _utcnow()
    imported = 0
    updated = 0
    unchanged = 0
    touched_note_ids: list[int] = []
    results: list[dict[str, Any]] = []

    for item in items:
        existing = await db.scalar(
            select(StudyNote)
            .where(StudyNote.workspace_id == ws.id, StudyNote.external_key == item.external_key)
            .with_for_update()
        )
        status_label = "unchanged"
        if existing is None:
            note = StudyNote(
                workspace_id=ws.id,
                origin_session_id=None,
                title=item.title,
                kind="curriculum",
                external_key=item.external_key,
                domain_id=item.domain_id,
                topic_id=item.topic_id or item.external_key,
                order_no=item.order_no,
                source_repo=item.source_repo,
                mastery_status="UNSTARTED",
                personal_notes_md="",
                updated_at=now,
            )
            db.add(note)
            await db.flush()
            ver = StudyNoteVersion(
                note_id=note.id,
                title=item.title,
                body=item.body_markdown,
                author="CURRICULUM_IMPORT",
                model="curriculum_import",
                sources=[],
                session_ids=[],
                coverage=[],
                conflict=False,
                cards_generated=bool(item.cards),
            )
            db.add(ver)
            await db.flush()
            note.current_version_id = ver.id
            imported += 1
            status_label = "imported"
            touched_note_ids.append(note.id)
        else:
            note = existing
            note.kind = "curriculum"
            note.domain_id = item.domain_id
            note.topic_id = item.topic_id or item.external_key
            note.order_no = item.order_no
            note.source_repo = item.source_repo
            active_ver = (
                await db.get(StudyNoteVersion, note.current_version_id)
                if note.current_version_id is not None
                else None
            )
            content_changed = (
                active_ver is None
                or active_ver.title != item.title
                or active_ver.body != item.body_markdown
            )
            if content_changed:
                ver = StudyNoteVersion(
                    note_id=note.id,
                    base_version_id=note.current_version_id,
                    source_version_id=note.current_version_id,
                    title=item.title,
                    body=item.body_markdown,
                    author="CURRICULUM_IMPORT",
                    model="curriculum_import",
                    sources=[],
                    session_ids=[],
                    coverage=[],
                    conflict=False,
                    cards_generated=bool(item.cards),
                )
                db.add(ver)
                await db.flush()
                note.current_version_id = ver.id
                note.title = item.title
                note.updated_at = now
                updated += 1
                status_label = "updated"
                touched_note_ids.append(note.id)
            else:
                ver = active_ver
                unchanged += 1

        cards_created = 0
        cards_updated = 0
        for c_in in item.cards:
            existing_card = await db.scalar(
                select(StudyCard)
                .where(
                    StudyCard.workspace_id == ws.id,
                    StudyCard.note_id == note.id,
                    StudyCard.external_card_key == c_in.external_card_key,
                )
                .with_for_update()
            )
            if existing_card is None:
                db.add(
                    StudyCard(
                        workspace_id=ws.id,
                        note_id=note.id,
                        version_id=ver.id,
                        external_card_key=c_in.external_card_key,
                        topic_id=note.topic_id,
                        card_kind=c_in.card_kind,
                        question=c_in.question,
                        answer=c_in.answer,
                        knowledge_point=c_in.knowledge_point,
                        status="ACTIVE",
                        stage=0,
                        interval_days=0,
                        lapses=0,
                        streak=0,
                        requires_dimensions=list(c_in.requires_dimensions),
                        weak_tags=[],
                        next_review_at=now,
                    )
                )
                await db.flush()
                cards_created += 1
            else:
                # Preserve SRS scheduling progress (stage, interval_days, lapses, streak, next_review_at, weak_tags).
                existing_card.version_id = ver.id
                existing_card.topic_id = note.topic_id
                existing_card.card_kind = c_in.card_kind
                existing_card.question = c_in.question
                existing_card.answer = c_in.answer
                existing_card.knowledge_point = c_in.knowledge_point
                existing_card.requires_dimensions = list(c_in.requires_dimensions)
                if existing_card.status == "DELETED":
                    existing_card.status = "ACTIVE"
                    existing_card.next_review_at = now
                cards_updated += 1

        results.append(
            {
                "external_key": item.external_key,
                "note_id": note.id,
                "version_id": ver.id,
                "status": status_label,
                "cards_created": cards_created,
                "cards_updated": cards_updated,
                "section_count": len(extract_sections(item.body_markdown)),
            }
        )

    await db.commit()
    for nid in touched_note_ids:
        try:
            from app.ai.rag.knowledge_indexer import schedule_study_note_index

            schedule_study_note_index(ws.id, nid)
        except Exception:
            pass

    return {
        "imported": imported,
        "updated": updated,
        "unchanged": unchanged,
        "items": results,
    }


async def list_curriculum_lessons(db: AsyncSession, workspace_id: int) -> dict[str, Any]:
    """Return workspace curriculum lessons ordered by order_no with SRS card counters."""
    now = _utcnow()
    stmt = (
        select(StudyNote, StudyNoteVersion)
        .join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
        .where(StudyNote.workspace_id == workspace_id, StudyNote.kind == "curriculum")
        .order_by(StudyNote.order_no.asc().nulls_last(), StudyNote.id.asc())
    )
    rows = (await db.execute(stmt)).all()
    note_ids = [n.id for n, _ in rows]

    card_stats: dict[int, dict[str, int]] = {
        nid: {"total": 0, "due": 0, "mastered": 0} for nid in note_ids
    }
    if note_ids:
        card_rows = (
            await db.scalars(
                select(StudyCard).where(
                    StudyCard.workspace_id == workspace_id,
                    StudyCard.note_id.in_(note_ids),
                    StudyCard.status != "DELETED",
                )
            )
        ).all()
        for c in card_rows:
            bucket = card_stats.setdefault(c.note_id, {"total": 0, "due": 0, "mastered": 0})
            bucket["total"] += 1
            if c.stage >= 4:
                bucket["mastered"] += 1
            if c.status == "ACTIVE" and c.next_review_at is not None and c.next_review_at <= now:
                bucket["due"] += 1

    total_due = sum(b["due"] for b in card_stats.values())
    items = []
    for note, ver in rows:
        stats = card_stats.get(note.id, {"total": 0, "due": 0, "mastered": 0})
        sections = extract_sections(ver.body)
        items.append(
            {
                "id": note.id,
                "note_id": note.id,
                "external_key": note.external_key,
                "title": note.title,
                "domain_id": note.domain_id,
                "topic_id": note.topic_id,
                "order_no": note.order_no,
                "source_repo": note.source_repo,
                "mastery_status": note.mastery_status,
                "last_study_session_id": note.last_study_session_id,
                "has_personal_notes": bool((note.personal_notes_md or "").strip()),
                "section_count": len(sections),
                "due_cards_count": stats["due"],
                "total_cards_count": stats["total"],
                "mastered_cards_count": stats["mastered"],
                "version_id": ver.id,
                "updated_at": note.updated_at,
            }
        )
    return {"items": items, "total_due_cards": total_due}


async def update_personal_notes(
    db: AsyncSession,
    ws: Workspace,
    note_id: int,
    body: PersonalNotesPatchIn,
) -> dict[str, Any]:
    """Update the isolated personal_notes_md layer on a StudyNote with optional optimistic lock."""
    _ensure_writable_workspace(ws)
    note = await db.scalar(
        select(StudyNote)
        .where(StudyNote.id == note_id, StudyNote.workspace_id == ws.id)
        .with_for_update()
    )
    if note is None:
        raise HTTPException(404, "未找到该学习笔记或精讲。")
    if body.expected_updated_at is not None and note.personal_notes_updated_at is not None:
        cur_ts = note.personal_notes_updated_at.replace(tzinfo=timezone.utc) if note.personal_notes_updated_at.tzinfo is None else note.personal_notes_updated_at
        exp_ts = body.expected_updated_at.replace(tzinfo=timezone.utc) if body.expected_updated_at.tzinfo is None else body.expected_updated_at
        if abs((cur_ts - exp_ts).total_seconds()) > 1:
            raise HTTPException(409, "个人笔记已在别处更新，请刷新后合并再保存。")
    now = _utcnow()
    note.personal_notes_md = body.personal_notes_md
    note.personal_notes_updated_at = now
    await db.commit()
    return {
        "id": note.id,
        "personal_notes_md": note.personal_notes_md,
        "personal_notes_updated_at": note.personal_notes_updated_at,
    }
