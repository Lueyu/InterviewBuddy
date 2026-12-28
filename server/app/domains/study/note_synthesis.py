"""Thin adapter for curriculum split-pane Markdown note synthesis backed by the unified note_compiler."""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select

from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.ai.memory.short_term.pinned_facts import load_pinned_facts
from app.domains.study.note_compiler import (
    NoteCompileError,
    build_snapshot_entries,
    compile_session_note,
    extract_blocks_text,
    normalize_for_match,
)
from app.domains.study.note_store import own_note
from app.models.study_chat import StudyMessage
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message

__all__ = [
    "AgentAdapter",
    "extract_blocks_text",
    "normalize_for_match",
    "synthesize_session_note_draft",
]


async def synthesize_session_note_draft(
    db,
    workspace_id: int,
    session_id: int,
    *,
    focus_message_id: int | None = None,
    note_id: int | None = None,
    language: Locale = "zh-CN",
    own_session_fn,
    resolve_llm_config_fn,
    generation_error_cls,
) -> dict:
    """Synthesize a concise, grounded Markdown study note draft via the unified session note compiler."""
    chat = await own_session_fn(db, workspace_id, session_id)
    lesson_title: str | None = None
    existing_notes_md = ""
    if note_id is not None:
        note = await own_note(db, workspace_id, note_id)
        lesson_title = note.title
        existing_notes_md = (note.personal_notes_md or "").strip()

    rows = (
        await db.scalars(
            select(StudyMessage)
            .where(StudyMessage.session_id == chat.id, StudyMessage.status == "completed")
            .order_by(StudyMessage.id.asc())
        )
    ).all()
    if not rows:
        raise HTTPException(409, localized_message("errors.this_session_has_no_complete_messages_to_organize_yet"))

    snapshot = build_snapshot_entries(
        rows,
        include_interrupted=False,
        focus_message_id=focus_message_id,
        output_language=language,
    )
    if focus_message_id is not None:
        idx = next((i for i, item in enumerate(snapshot) if int(item["id"]) == focus_message_id), None)
        if idx is None:
            raise HTTPException(404, localized_message("errors.the_saved_study_message_could_not_be_found_in"))
        start = max(0, idx - 2)
        end = min(len(snapshot), idx + 2)
        snapshot = snapshot[start:end]

    if not snapshot:
        raise HTTPException(409, localized_message("errors.this_session_has_no_complete_messages_to_organize_yet"))

    billing_scope = BillingScope(workspace_id, f"study_note_synth:{session_id}")
    cfg = await resolve_llm_config_fn(billing_scope, session=db)
    if not cfg.get("provider") or not cfg.get("api_key"):
        raise generation_error_cls(localized_message("errors.no_model_is_configured_for_this_study_tier_check"))

    fallback_title = lesson_title or chat.title or "学习笔记"
    pinned_facts = load_pinned_facts(chat.context if isinstance(chat.context, dict) else None)
    # Release Phase 1 DB transaction before entering potentially multi-call LLM compilation.
    await db.commit()
    try:
        compiled = await compile_session_note(
            snapshot,
            profile="curriculum",
            language=language,
            cfg=cfg,
            billing_scope=billing_scope,
            session=None,
            fallback_title=fallback_title,
            lesson_title=lesson_title,
            existing_personal_notes_md=existing_notes_md,
            pinned_facts=pinned_facts,
            focus_message_id=focus_message_id,
            timeout_seconds=120.0,
        )
    except NoteCompileError as exc:
        raise generation_error_cls(exc.message) from exc

    return {
        "markdown": compiled.body,
        "model": compiled.model,
        "message_count": len(snapshot),
        "focus_message_id": focus_message_id,
        "generation_mode": compiled.generation_mode,
        "tokens_used": compiled.tokens_used,
        "strategy": compiled.strategy,
    }
