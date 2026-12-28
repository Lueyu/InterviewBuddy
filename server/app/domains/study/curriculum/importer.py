"""Idempotent curriculum lesson & SRS seed importer preserving personal notes and SRS progress."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.eval.curriculum_validator import (
    MAX_EXPLORABLE_HTML_BYTES,
    validate_and_extract_explorable_html,
)
from app.domains.study.curriculum.html_frame import format_html_validation_errors
from app.domains.study.curriculum.sections import extract_sections
from app.models import Workspace
from app.models.study_notes import StudyCard, StudyNote, StudyNoteVersion

_TOPIC_ID_MAX_LEN = 80
_PG_UNSAFE_TEXT_RE = re.compile(r"[\x00\ud800-\udfff]")


def _sanitize_pg_text(value: Any) -> Any:
    if isinstance(value, str):
        return _PG_UNSAFE_TEXT_RE.sub("", value)
    return value


def _resolve_topic_id(topic_id: str | None, external_key: str) -> str:
    raw = _sanitize_pg_text(topic_id or external_key).strip()
    if len(raw) <= _TOPIC_ID_MAX_LEN:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{raw[: _TOPIC_ID_MAX_LEN - 9]}_{digest}"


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

    @field_validator("external_card_key", "question", "answer", "knowledge_point", mode="before")
    @classmethod
    def _clean_text_fields(cls, v: Any) -> Any:
        return _sanitize_pg_text(v)

    @field_validator("requires_dimensions", mode="before")
    @classmethod
    def _clean_dimensions(cls, v: Any) -> Any:
        if isinstance(v, (list, tuple)):
            return [_sanitize_pg_text(item) for item in v]
        return v


class CurriculumLessonIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    external_key: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=160)
    domain_id: str | None = Field(default=None, max_length=64)
    topic_id: str | None = Field(default=None, max_length=80)
    order_no: int | None = Field(default=None, ge=0, le=9999)
    source_repo: str | None = Field(default=None, max_length=200)
    content_format: Literal["markdown", "html_explorable"] = "markdown"
    body_markdown: str | None = Field(default=None, max_length=120_000)
    body_html: str | None = Field(default=None, max_length=MAX_EXPLORABLE_HTML_BYTES)
    cards: list[CurriculumCardIn] = Field(default_factory=list, max_length=40)

    @field_validator("external_key", "title", "domain_id", "topic_id", "source_repo", "body_markdown", mode="before")
    @classmethod
    def _clean_text_fields(cls, v: Any) -> Any:
        return _sanitize_pg_text(v)

    @model_validator(mode="after")
    def _check_format_payload(self) -> CurriculumLessonIn:
        if self.content_format == "html_explorable":
            if not (self.body_html and self.body_html.strip()):
                raise ValueError("content_format='html_explorable' 时必须提供非空的 body_html。")
            if self.body_markdown is not None and self.body_markdown.strip():
                raise ValueError("content_format='html_explorable' 时请只传 body_html，勿同时传 body_markdown。")
        else:
            if not (self.body_markdown and self.body_markdown.strip()):
                raise ValueError("content_format='markdown' 时必须提供非空的 body_markdown。")
            if self.body_html is not None and self.body_html.strip():
                raise ValueError("content_format='markdown' 时请勿传 body_html（若导入 HTML 讲义请设 content_format='html_explorable'）。")
        return self


class CurriculumImportBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[CurriculumLessonIn] = Field(min_length=1, max_length=50)


class PersonalNotesPatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    personal_notes_md: str = Field(default="", max_length=80_000)
    expected_updated_at: datetime | None = None

    @field_validator("personal_notes_md", mode="before")
    @classmethod
    def _clean_personal_notes(cls, v: Any) -> Any:
        return _sanitize_pg_text(v)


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
        if item.content_format == "html_explorable":
            html_res = validate_and_extract_explorable_html(item.body_html or "")
            if not html_res.valid:
                raise HTTPException(422, detail=format_html_validation_errors(html_res.issues))
            stored_body = item.body_html or ""
            stored_plain_text: str | None = html_res.plain_text
            stored_toc_json: list[dict[str, Any]] | None = html_res.toc
            item_sections = html_res.toc
        else:
            stored_body = item.body_markdown or ""
            stored_plain_text = None
            stored_toc_json = None
            item_sections = extract_sections(stored_body)
        section_ids = [s["section_id"] for s in item_sections]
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
                topic_id=_resolve_topic_id(item.topic_id, item.external_key),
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
                body=stored_body,
                content_format=item.content_format,
                plain_text=stored_plain_text,
                toc_json=stored_toc_json,
                author="CURRICULUM_IMPORT",
                model="curriculum_import",
                sources=[],
                session_ids=[],
                coverage=section_ids,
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
            note.topic_id = _resolve_topic_id(item.topic_id, item.external_key)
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
                or active_ver.body != stored_body
                or (getattr(active_ver, "content_format", "markdown") or "markdown") != item.content_format
            )
            if content_changed:
                ver = StudyNoteVersion(
                    note_id=note.id,
                    base_version_id=note.current_version_id,
                    source_version_id=note.current_version_id,
                    title=item.title,
                    body=stored_body,
                    content_format=item.content_format,
                    plain_text=stored_plain_text,
                    toc_json=stored_toc_json,
                    author="CURRICULUM_IMPORT",
                    model="curriculum_import",
                    sources=[],
                    session_ids=[],
                    coverage=section_ids,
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
                if ver is not None and not ver.coverage and section_ids:
                    ver.coverage = section_ids
                if ver is not None and item.content_format == "html_explorable":
                    if not ver.plain_text and stored_plain_text:
                        ver.plain_text = stored_plain_text
                    if not ver.toc_json and stored_toc_json:
                        ver.toc_json = stored_toc_json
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
                "content_format": item.content_format,
                "status": status_label,
                "cards_created": cards_created,
                "cards_updated": cards_updated,
                "section_count": len(item_sections),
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
    """Return workspace curriculum lessons ordered by order_no with SRS card counters (no full body load)."""
    now = _utcnow()
    stmt = (
        select(
            StudyNote.id,
            StudyNote.external_key,
            StudyNote.title,
            StudyNote.domain_id,
            StudyNote.topic_id,
            StudyNote.order_no,
            StudyNote.source_repo,
            StudyNote.mastery_status,
            StudyNote.last_study_session_id,
            (func.length(func.trim(func.coalesce(StudyNote.personal_notes_md, ""))) > 0).label("has_personal_notes"),
            StudyNote.updated_at,
            StudyNoteVersion.id.label("version_id"),
            StudyNoteVersion.content_format.label("content_format"),
            StudyNoteVersion.coverage.label("version_coverage"),
        )
        .join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
        .where(StudyNote.workspace_id == workspace_id, StudyNote.kind == "curriculum")
        .order_by(StudyNote.order_no.asc().nulls_last(), StudyNote.id.asc())
    )
    rows = (await db.execute(stmt)).all()
    note_ids = [r.id for r in rows]

    card_stats: dict[int, dict[str, int]] = {
        nid: {"total": 0, "due": 0, "mastered": 0} for nid in note_ids
    }
    if note_ids:
        card_rows = (
            await db.execute(
                select(
                    StudyCard.note_id,
                    StudyCard.status,
                    StudyCard.stage,
                    StudyCard.next_review_at,
                ).where(
                    StudyCard.workspace_id == workspace_id,
                    StudyCard.note_id.in_(note_ids),
                    StudyCard.status != "DELETED",
                )
            )
        ).all()
        for c_note_id, c_status, c_stage, c_next_review in card_rows:
            bucket = card_stats.setdefault(c_note_id, {"total": 0, "due": 0, "mastered": 0})
            bucket["total"] += 1
            if (c_stage or 0) >= 4:
                bucket["mastered"] += 1
            if c_status == "ACTIVE" and c_next_review is not None and c_next_review <= now:
                bucket["due"] += 1

    legacy_empty_ver_ids = [
        r.version_id for r in rows if not (isinstance(r.version_coverage, list) and len(r.version_coverage) > 0)
    ]
    legacy_section_counts: dict[int, int] = {}
    if legacy_empty_ver_ids:
        legacy_bodies = (
            await db.execute(
                select(
                    StudyNoteVersion.id,
                    func.coalesce(StudyNoteVersion.plain_text, StudyNoteVersion.body),
                ).where(StudyNoteVersion.id.in_(legacy_empty_ver_ids))
            )
        ).all()
        for vid, vbody in legacy_bodies:
            legacy_section_counts[int(vid)] = len(extract_sections(vbody or ""))

    total_due = sum(b["due"] for b in card_stats.values())
    items = []
    for r in rows:
        stats = card_stats.get(r.id, {"total": 0, "due": 0, "mastered": 0})
        cov = r.version_coverage if isinstance(r.version_coverage, list) else []
        sec_count = len(cov) if cov else legacy_section_counts.get(int(r.version_id), 0)
        items.append(
            {
                "id": r.id,
                "note_id": r.id,
                "external_key": r.external_key,
                "title": r.title,
                "domain_id": r.domain_id,
                "topic_id": r.topic_id,
                "order_no": r.order_no,
                "source_repo": r.source_repo,
                "content_format": r.content_format or "markdown",
                "mastery_status": r.mastery_status,
                "last_study_session_id": r.last_study_session_id,
                "has_personal_notes": bool(r.has_personal_notes),
                "section_count": sec_count,
                "due_cards_count": stats["due"],
                "total_cards_count": stats["total"],
                "mastered_cards_count": stats["mastered"],
                "version_id": r.version_id,
                "updated_at": r.updated_at,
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
