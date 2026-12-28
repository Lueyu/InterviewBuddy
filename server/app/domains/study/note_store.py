"""Workspace-scoped storage and version views for native study notes."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select

from app.domains.study.curriculum.html_frame import build_explorable_frame_url
from app.domains.study.curriculum.sections import extract_sections
from app.domains.study.note_compiler import select_active_branch_messages, slice_incremental_entries
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyCard, StudyNote, StudyNoteVersion
from app.platform.i18n.core import message as localized_message


class EditIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_version_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=160)
    body: str = Field(min_length=1, max_length=80000)
    source_version_id: int | None = Field(default=None, gt=0)


def utcnow():
    return datetime.now(timezone.utc)


async def create_note(db, workspace_id, origin_session_id, title):
    note = StudyNote(workspace_id=workspace_id, origin_session_id=origin_session_id, title=title)
    db.add(note)
    await db.flush()
    return note


async def own_note(db, workspace_id, note_id, *, lock=False):
    stmt = select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise HTTPException(404, localized_message("errors.note_not_found"))
    return row


async def own_version(db, note_id, version_id, *, lock=False):
    stmt = select(StudyNoteVersion).where(StudyNoteVersion.id == version_id, StudyNoteVersion.note_id == note_id)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise HTTPException(404, localized_message("errors.note_version_not_found"))
    return row


def version_view(row):
    msg_ids = [x for x in (row.coverage or []) if isinstance(x, int)] if isinstance(row.coverage, list) else []
    fmt = getattr(row, "content_format", "markdown") or "markdown"
    return {"id": row.id, "version_id": row.id, "note_id": row.note_id, "title": row.title,
            "content_format": fmt, "author": row.author, "model": row.model, "created_at": row.created_at,
            "base_version_id": row.base_version_id, "source_version_id": row.source_version_id,
            "session_ids": row.session_ids, "message_ids": msg_ids, "conflict": row.conflict}


async def list_notes(db, workspace_id, q: str = "", kind: str | None = None):
    stmt = (select(StudyNote, StudyNoteVersion).join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
            .where(StudyNote.workspace_id == workspace_id))
    if kind in ("session_note", "curriculum"):
        stmt = stmt.where(StudyNote.kind == kind)
    if kind == "curriculum":
        stmt = stmt.order_by(StudyNote.order_no.asc().nulls_last(), StudyNote.id.asc())
    else:
        stmt = stmt.order_by(StudyNote.updated_at.desc(), StudyNote.id.desc())
    if q.strip():
        term = q.strip()[:300]
        searchable_body = func.coalesce(StudyNoteVersion.plain_text, StudyNoteVersion.body)
        stmt = stmt.where(or_(StudyNote.title.icontains(term, autoescape=True),
                              searchable_body.icontains(term, autoescape=True)))
    rows = (await db.execute(stmt)).all()
    return {"items": [{
        "id": n.id, "title": n.title, "version_id": v.id, "session_ids": v.session_ids,
        "kind": n.kind, "content_format": getattr(v, "content_format", "markdown") or "markdown",
        "external_key": n.external_key, "domain_id": n.domain_id,
        "topic_id": n.topic_id, "order_no": n.order_no, "source_repo": n.source_repo,
        "mastery_status": n.mastery_status, "last_study_session_id": n.last_study_session_id,
        "has_personal_notes": bool((n.personal_notes_md or "").strip()),
        "updated_at": n.updated_at,
    } for n, v in rows]}


async def get_note(db, workspace_id, note_id: int):
    note = await own_note(db, workspace_id, note_id)
    if not note.current_version_id:
        raise HTTPException(404, localized_message("errors.this_note_has_no_generated_version_yet"))
    versions = (await db.scalars(select(StudyNoteVersion).where(StudyNoteVersion.note_id == note.id)
                                 .order_by(StudyNoteVersion.id.desc()))).all()
    active = next(v for v in versions if v.id == note.current_version_id)
    fmt = getattr(active, "content_format", "markdown") or "markdown"
    is_html = fmt == "html_explorable"
    semantic_body = active.semantic_body
    sections = (
        list(active.toc_json)
        if is_html and isinstance(active.toc_json, list)
        else extract_sections(semantic_body)
    )
    now = utcnow()
    cards = (await db.scalars(
        select(StudyCard).where(
            StudyCard.workspace_id == workspace_id,
            StudyCard.note_id == note.id,
            StudyCard.status != "DELETED",
        )
    )).all()
    due_count = sum(1 for c in cards if c.status == "ACTIVE" and c.next_review_at is not None and c.next_review_at <= now)
    mastery_loop = None
    if note.kind == "curriculum":
        from app.domains.assessment.exams.note_mastery import build_note_mastery_loop_summary

        mastery_loop = await build_note_mastery_loop_summary(db, workspace_id, note.id)
    return {
        **version_view(active),
        "body": semantic_body if is_html else active.body,
        "explorable_url": (
            build_explorable_frame_url(workspace_id=workspace_id, note_id=note.id, version_id=active.id)
            if is_html
            else None
        ),
        "sources": active.sources,
        "id": note.id,
        "kind": note.kind,
        "external_key": note.external_key,
        "domain_id": note.domain_id,
        "topic_id": note.topic_id,
        "order_no": note.order_no,
        "source_repo": note.source_repo,
        "mastery_status": note.mastery_status,
        "last_study_session_id": note.last_study_session_id,
        "personal_notes_md": note.personal_notes_md or "",
        "personal_notes_updated_at": note.personal_notes_updated_at,
        "sections": sections,
        "due_cards_count": due_count,
        "total_cards_count": len(cards),
        "mastery_loop": mastery_loop,
        "updated_at": note.updated_at,
        "versions": [version_view(v) for v in versions],
    }


async def get_version(db, workspace_id, note_id: int, version_id: int):
    await own_note(db, workspace_id, note_id)
    row = await own_version(db, note_id, version_id)
    is_html = (getattr(row, "content_format", "markdown") or "markdown") == "html_explorable"
    return {**version_view(row), "body": row.semantic_body if is_html else row.body, "sources": row.sources}


async def edit_note(db, workspace_id, note_id: int, body: EditIn):
    note = await own_note(db, workspace_id, note_id, lock=True)
    if note.current_version_id != body.expected_version_id:
        raise HTTPException(409, localized_message("errors.this_note_changed_keep_your_edits_and_compare_them"))
    source = await own_version(db, note.id, body.source_version_id or note.current_version_id)
    if (getattr(source, "content_format", "markdown") or "markdown") == "html_explorable":
        raise HTTPException(409, "原生可交互 HTML 讲义不支持纯文本直接编辑，请通过重新导入 HTML 更新。")
    next_coverage = (
        [str(s["section_id"]) for s in extract_sections(body.body) if s.get("section_id")]
        if note.kind == "curriculum"
        else source.coverage
    )
    version = StudyNoteVersion(note_id=note.id, title=body.title, body=body.body, author="USER",
                               base_version_id=note.current_version_id, source_version_id=source.id,
                               session_ids=source.session_ids, coverage=next_coverage, sources=source.sources)
    db.add(version)
    await db.flush()
    note.current_version_id, note.title, note.updated_at = version.id, version.title, utcnow()
    await db.commit()
    try:
        from app.ai.rag.knowledge_indexer import schedule_study_note_index

        schedule_study_note_index(workspace_id, note.id)
    except ModuleNotFoundError:
        pass
    return await get_note(db, workspace_id, note.id)


async def get_session_note_summary(db, workspace_id: int, session_id: int) -> dict:
    """Compute live session-level note sync status (watermark coverage & pending new turns)."""
    messages = (
        await db.scalars(
            select(StudyMessage)
            .join(StudySession, StudySession.id == StudyMessage.session_id)
            .where(
                StudySession.workspace_id == workspace_id,
                StudyMessage.session_id == session_id,
                StudyMessage.status == "completed",
            )
            .order_by(StudyMessage.id.asc())
        )
    ).all()
    active_msgs = select_active_branch_messages(messages, include_interrupted=False)
    active_ids = [int(m.id) for m in active_msgs]
    all_session_ids = [int(m.id) for m in messages]
    assistant_count = sum(1 for m in active_msgs if m.role == "assistant")

    note = await db.scalar(
        select(StudyNote).where(
            StudyNote.origin_session_id == session_id,
            StudyNote.workspace_id == workspace_id,
        )
    )
    active_version: StudyNoteVersion | None = None
    if note and note.current_version_id:
        candidate = await db.get(StudyNoteVersion, note.current_version_id)
        if candidate is not None and candidate.note_id == note.id:
            active_version = candidate

    covered_ids: list[int] = []
    if active_version and isinstance(active_version.coverage, list):
        covered_ids = [int(x) for x in active_version.coverage if isinstance(x, int)]

    if active_version is not None:
        _cov, new_entries, _anchor = slice_incremental_entries(
            [{"id": mid} for mid in active_ids],
            covered_ids,
            session_all_ids=all_session_ids,
        )
        new_id_set = {int(e["id"]) for e in new_entries}
        new_message_count = len(new_entries)
        new_turn_count = sum(1 for m in active_msgs if int(m.id) in new_id_set and m.role == "assistant")
    else:
        new_message_count = len(active_ids)
        new_turn_count = assistant_count

    return {
        "has_note": active_version is not None,
        "note_id": note.id if active_version is not None and note is not None else None,
        "note_title": active_version.title if active_version is not None else None,
        "version_id": active_version.id if active_version is not None else None,
        "updated_at": note.updated_at if active_version is not None and note is not None else None,
        "active_message_count": len(active_ids),
        "covered_message_count": len([mid for mid in active_ids if mid in set(covered_ids)]),
        "new_message_count": new_message_count,
        "new_turn_count": new_turn_count,
        "can_organize": assistant_count > 0,
    }
