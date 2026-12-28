"""Voice Companion post-session study note synthesis backed by the unified note_compiler."""
from __future__ import annotations

from contextvars import Context
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.ai.memory.short_term.pinned_facts import load_pinned_facts
from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner
from app.domains.study.note_compiler import (
    ExistingNoteContext,
    NoteCompileError,
    build_snapshot_entries,
    compile_session_note,
)
from app.domains.study.note_store import create_note, utcnow
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyNote, StudyNoteVersion
from app.platform.i18n.core import Locale
from app.platform.security.outbound import OutboundPolicyError

_MAX_SAVED_RECEIPTS = 16


class VoiceCompanionNoteError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def build_voice_transcript_snapshot(messages: list[StudyMessage]) -> list[dict[str, Any]]:
    """Build active-branch transcript snapshot including non-empty interrupted voice turns."""
    return build_snapshot_entries(messages, include_interrupted=True)


async def _resolve_voice_note_llm_config(
    db: AsyncSession,
    workspace_id: int,
    preferred_model_id: str | None = None,
) -> dict[str, Any]:
    is_owner = await resolve_workspace_is_owner(db, workspace_id)
    cfg = await resolve_effective_llm_config(
        workspace_id,
        tier="chat",
        override_model_id=preferred_model_id,
        is_owner=is_owner,
        session=db,
    )
    if not isinstance(cfg, dict) or not cfg.get("provider") or not cfg.get("api_key"):
        raise VoiceCompanionNoteError(
            "LLM_UNCONFIGURED",
            "尚未配置可用的大语言模型 Key，无法生成语音学习笔记。",
            status_code=503,
        )
    return {
        **cfg,
        "thinking": "disabled",
        "thinking_mode": "disabled",
        "enable_thinking": False,
        "output_limit": 6000,
    }


async def _hydrate_receipt_payload(
    db: AsyncSession,
    receipt: dict[str, Any],
    *,
    session_id: int,
    session_status: str,
) -> dict[str, Any]:
    """Hydrate a compact idempotency receipt from persisted StudyNoteVersion rows."""
    legacy = receipt.get("payload")
    if isinstance(legacy, dict) and legacy.get("version_id") is not None:
        return dict(legacy)
    version_id = receipt.get("version_id")
    note_id = receipt.get("note_id")
    if not isinstance(version_id, int) or not isinstance(note_id, int):
        raise VoiceCompanionNoteError(
            "RECEIPT_INVALID",
            "历史笔记回执不完整，请更换请求编号重试。",
            status_code=409,
        )
    version = await db.scalar(
        select(StudyNoteVersion)
        .where(StudyNoteVersion.id == version_id, StudyNoteVersion.note_id == note_id)
        .execution_options(populate_existing=True)
    )
    if version is None:
        raise VoiceCompanionNoteError(
            "NOTE_VERSION_NOT_FOUND",
            "历史笔记版本不存在，请更换请求编号重试。",
            status_code=404,
        )
    return {
        "ok": True,
        "session_id": session_id,
        "session_status": str(receipt.get("session_status") or session_status),
        "note_id": version.note_id,
        "version_id": version.id,
        "title": version.title,
        "body": version.body,
        "sources": list(version.sources or []),
        "model": version.model or receipt.get("model"),
        "conflict": bool(version.conflict if version.conflict is not None else receipt.get("conflict", False)),
        "message_count": int(receipt.get("message_count") or len(version.coverage or [])),
        "strategy": str(receipt.get("strategy") or "single_pass"),
        "generation_mode": str(receipt.get("generation_mode") or "llm"),
        "side_effects": {"srs_cards_created": 0, "memories_created": 0},
    }


async def finish_voice_companion_note(
    db: AsyncSession,
    workspace_id: int,
    session_id: int,
    *,
    request_id: str,
    note_id: int | None = None,
    end_session: bool = True,
    language: Locale = "zh-CN",
) -> dict[str, Any]:
    """Generate and persist a de-spokenized StudyNote via the unified note_compiler.

    Strict guarantees:
    - Releases DB locks before the external LLM call.
    - Idempotent by `(session_id, request_id)` without duplicate LLM calls.
    - Real LLM compilation only (zero silent template fallback) with Map-Reduce & watermark merge.
    - Strictly NO automatic writes to `StudyCard` (SRS) or `MemoryItem`.
    """
    # Phase 1: short lock to validate ownership, replay idempotency, and snapshot transcript.
    srow = await db.scalar(
        select(StudySession)
        .where(StudySession.id == session_id, StudySession.workspace_id == workspace_id)
        .with_for_update()
    )
    if srow is None:
        raise VoiceCompanionNoteError("SESSION_NOT_FOUND", "学习会话不存在或不属于当前工作区。", status_code=404)

    ctx = dict(srow.context or {})
    receipts = dict(ctx.get("voice_note_receipts") or {}) if isinstance(ctx.get("voice_note_receipts"), dict) else {}
    existing_receipt = receipts.get(request_id)
    if isinstance(existing_receipt, dict):
        saved_nid = existing_receipt.get("requested_note_id")
        if saved_nid != note_id:
            raise VoiceCompanionNoteError("REQUEST_ID_CONFLICT", "该请求编号已用于另一份笔记。", status_code=409)
        replayed_payload = await _hydrate_receipt_payload(
            db, existing_receipt, session_id=session_id, session_status=srow.status
        )
        await db.commit()
        return {**replayed_payload, "replayed": True}

    existing_note_row: StudyNote | None = None
    if note_id is not None:
        existing_note_row = await db.scalar(
            select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id)
        )
        if existing_note_row is None:
            raise VoiceCompanionNoteError("NOTE_NOT_FOUND", "目标学习笔记不存在。", status_code=404)
    else:
        existing_note_row = await db.scalar(
            select(StudyNote).where(
                StudyNote.origin_session_id == session_id,
                StudyNote.workspace_id == workspace_id,
            )
        )

    messages = list(
        (
            await db.scalars(
                select(StudyMessage)
                .where(StudyMessage.session_id == session_id)
                .order_by(StudyMessage.id.asc())
            )
        ).all()
    )
    snapshot = build_voice_transcript_snapshot(messages)
    if not snapshot:
        raise VoiceCompanionNoteError(
            "EMPTY_SESSION",
            "当前语音会话还没有可整理的有效对话内容。",
            status_code=409,
        )

    base_version_id: int | None = existing_note_row.current_version_id if existing_note_row else None
    existing_ctx: ExistingNoteContext | None = None
    if existing_note_row and existing_note_row.current_version_id:
        base_ver = await db.get(StudyNoteVersion, existing_note_row.current_version_id)
        if base_ver is not None and base_ver.note_id == existing_note_row.id:
            if getattr(base_ver, "content_format", "markdown") == "html_explorable":
                raise VoiceCompanionNoteError(
                    "EXPLORABLE_HTML_READONLY",
                    "可交互 HTML 讲义不支持语音笔记直接覆盖，请保存为独立笔记或使用精讲更新任务。",
                    status_code=409,
                )
            if base_ver.semantic_body.strip():
                existing_ctx = ExistingNoteContext(
                    title=base_ver.title or srow.title,
                    body=base_ver.semantic_body,
                    covered_message_ids=tuple(int(x) for x in (base_ver.coverage or []) if isinstance(x, int)),
                    sources=tuple(dict(s) for s in (base_ver.sources or []) if isinstance(s, dict)),
                    is_user_edited=(base_ver.author == "USER"),
                    session_all_message_ids=tuple(int(m.id) for m in messages),
                )

    preferred_model_id = str(ctx.get("active_model_id") or "").strip() or None
    session_title = srow.title
    pinned_facts = load_pinned_facts(ctx)
    llm_cfg = await _resolve_voice_note_llm_config(db, workspace_id, preferred_model_id)
    # Release row locks and expire identity map before external LLM call so Phase 3 reads fresh DB state.
    await db.commit()
    db.expire_all()

    # Phase 2: Real LLM note compilation (no DB locks held).
    try:
        compiled = await compile_session_note(
            snapshot,
            profile="voice",
            language=language,
            cfg=llm_cfg,
            billing_scope=BillingScope(workspace_id, f"voice_companion_note:{session_id}"),
            fallback_title=session_title or "语音伴学笔记",
            existing_note=existing_ctx,
            pinned_facts=pinned_facts,
            timeout_seconds=160.0,
        )
    except BudgetPolicyError as exc:
        raise VoiceCompanionNoteError("BUDGET_EXCEEDED", str(exc), status_code=402) from exc
    except OutboundPolicyError as exc:
        raise VoiceCompanionNoteError("OUTBOUND_BLOCKED", str(exc), status_code=403) from exc
    except NoteCompileError as exc:
        code = "NOTE_EMPTY" if exc.code == "EMPTY_OUTPUT" else "NOTE_GENERATION_FAILED"
        raise VoiceCompanionNoteError(code, exc.message, status_code=exc.status_code) from exc

    body = compiled.body
    sources = compiled.sources
    title = compiled.title.strip()[:160]
    model_used = compiled.model or (str(llm_cfg.get("model") or "") or None)

    # Phase 3: short atomic writeback with populate_existing=True so concurrent edits/receipts are never masked.
    db.expire_all()
    srow = await db.scalar(
        select(StudySession)
        .where(StudySession.id == session_id, StudySession.workspace_id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if srow is None:
        raise VoiceCompanionNoteError("SESSION_NOT_FOUND", "学习会话不存在。", status_code=404)

    ctx = dict(srow.context or {})
    receipts = dict(ctx.get("voice_note_receipts") or {}) if isinstance(ctx.get("voice_note_receipts"), dict) else {}
    phase3_receipt = receipts.get(request_id)
    if isinstance(phase3_receipt, dict):
        if phase3_receipt.get("requested_note_id") != note_id:
            await db.commit()
            raise VoiceCompanionNoteError("REQUEST_ID_CONFLICT", "该请求编号已用于另一份笔记。", status_code=409)
        replayed_payload = await _hydrate_receipt_payload(
            db, phase3_receipt, session_id=session_id, session_status=srow.status
        )
        await db.commit()
        return {**replayed_payload, "replayed": True}

    if note_id is not None:
        note = await db.scalar(
            select(StudyNote)
            .where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if note is None:
            await db.commit()
            raise VoiceCompanionNoteError("NOTE_NOT_FOUND", "目标学习笔记不存在。", status_code=404)
    else:
        note = await db.scalar(
            select(StudyNote)
            .where(StudyNote.origin_session_id == session_id, StudyNote.workspace_id == workspace_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if note is None:
        note = await create_note(db, workspace_id, session_id, title)

    base = (
        await db.scalar(
            select(StudyNoteVersion)
            .where(StudyNoteVersion.id == note.current_version_id, StudyNoteVersion.note_id == note.id)
            .execution_options(populate_existing=True)
        )
        if note.current_version_id
        else None
    )
    if base is not None and getattr(base, "content_format", "markdown") == "html_explorable":
        await db.commit()
        raise VoiceCompanionNoteError(
            "EXPLORABLE_HTML_READONLY",
            "可交互 HTML 讲义不支持语音笔记直接覆盖，请保存为独立笔记或使用精讲更新任务。",
            status_code=409,
        )
    # Only a true concurrent edit during Phase 2 LLM generation sets conflict=True.
    conflict = note.current_version_id != base_version_id
    session_ids = sorted({session_id, *(base.session_ids if base else [])})
    version = StudyNoteVersion(
        note_id=note.id,
        base_version_id=base_version_id,
        author="MODEL",
        model=model_used,
        title=title,
        body=body,
        sources=sources,
        session_ids=session_ids,
        coverage=[int(m["id"]) for m in snapshot],
        conflict=conflict,
    )
    db.add(version)
    await db.flush()
    if not conflict:
        note.title = title
        note.current_version_id = version.id
        note.updated_at = utcnow()
    note.last_study_session_id = session_id

    if end_session and srow.status == "active":
        srow.status = "ended"

    response_payload = {
        "ok": True,
        "session_id": session_id,
        "session_status": srow.status,
        "note_id": note.id,
        "version_id": version.id,
        "title": title,
        "body": body,
        "sources": sources,
        "model": model_used,
        "conflict": conflict,
        "message_count": len(snapshot),
        "strategy": compiled.strategy,
        "generation_mode": compiled.generation_mode,
        "side_effects": {"srs_cards_created": 0, "memories_created": 0},
        "replayed": False,
    }
    receipts[request_id] = {
        "requested_note_id": note_id,
        "note_id": note.id,
        "version_id": version.id,
        "session_status": srow.status,
        "model": model_used,
        "conflict": conflict,
        "message_count": len(snapshot),
        "strategy": compiled.strategy,
        "generation_mode": compiled.generation_mode,
    }
    if len(receipts) > _MAX_SAVED_RECEIPTS:
        for old_key in list(receipts.keys())[:-_MAX_SAVED_RECEIPTS]:
            receipts.pop(old_key, None)
    srow.context = {**ctx, "voice_note_receipts": receipts}
    saved_note_id = note.id
    await db.commit()

    if not conflict:
        try:
            from app.ai.rag.knowledge_indexer import schedule_study_note_index

            Context().run(schedule_study_note_index, workspace_id, saved_note_id)
        except Exception:
            pass
    return response_payload


__all__ = [
    "AgentAdapter",
    "VoiceCompanionNoteError",
    "build_voice_transcript_snapshot",
    "finish_voice_companion_note",
]
