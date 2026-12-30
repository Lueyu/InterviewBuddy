"""Write & undo handlers (`create`, `review`, `update`, `delete`) for `srs_card` in STUDY_PLUGIN."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.search_links import build_srs_card_url
from app.ai.telemetry.diagnostics import redact_sensitive_payload
from app.domains.study.curriculum.srs import apply_srs_review, recompute_note_mastery_status, utcnow
from app.models import StudyCard, StudyCardEvent, StudyMessage, StudyNote, StudyNoteVersion, StudySession, Workspace

_CORRUPTED_AUDIT_MARKERS = ("[REDACTED]", "[TRUNCATED_AT_64KB]")


def _ctx_ws(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _ctx_sid(ctx: Any) -> int | None:
    sid = getattr(ctx, "session_id", None)
    return int(sid) if sid is not None else None


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    aware = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return aware.isoformat()


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    dt = datetime.fromisoformat(raw)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def positive_int(raw: Any) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        val = int(raw.strip())
        return val if val > 0 else None
    return None


def _has_corrupted_marker(val: Any) -> bool:
    if isinstance(val, str):
        return any(m in val for m in _CORRUPTED_AUDIT_MARKERS)
    if isinstance(val, dict):
        return any(_has_corrupted_marker(v) for v in val.values())
    if isinstance(val, list):
        return any(_has_corrupted_marker(v) for v in val)
    return False


def _audit_roundtrip_safe(payload: dict[str, Any]) -> bool:
    """Return True only when persisted ConfigAuditLog redaction/truncation preserves exact values."""
    redacted = redact_sensitive_payload(payload, max_str_bytes=4096)
    return redacted == payload


def card_audit_snapshot(card: StudyCard) -> dict[str, Any]:
    """Deterministic conflict-check snapshot (excludes volatile sibling-dependent note_mastery_status)."""
    return {
        "id": int(card.id),
        "note_id": int(card.note_id),
        "status": str(card.status),
        "question": str(card.question),
        "answer_sha256": hashlib.sha256(str(card.answer).encode("utf-8")).hexdigest(),
        "knowledge_point": str(card.knowledge_point),
        "stage": int(card.stage or 0),
        "interval_days": int(card.interval_days or 0),
        "lapses": int(card.lapses or 0),
        "streak": int(card.streak or 0),
        "weak_tags": [str(t) for t in (card.weak_tags or [])],
        "last_reviewed_at": iso_utc(card.last_reviewed_at),
        "next_review_at": iso_utc(card.next_review_at),
    }


class SrsCardCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=3000)
    answer: str = Field(min_length=1, max_length=5000)
    note_id: int | None = Field(default=None, gt=0)
    knowledge_point: str | None = Field(default=None, max_length=180)
    card_kind: Literal["concept", "pitfall", "tradeoff", "code"] = "concept"
    activate_immediately: bool = True


class SrsCardReviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    card_id: int = Field(gt=0)
    rating: Literal["again", "hard", "good", "easy"]
    weak_tag: str | None = Field(default=None, max_length=64)
    request_id: str | None = Field(default=None, max_length=100)


class SrsCardUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    card_id: int = Field(gt=0)
    question: str | None = Field(default=None, min_length=1, max_length=3000)
    answer: str | None = Field(default=None, min_length=1, max_length=5000)
    knowledge_point: str | None = Field(default=None, min_length=1, max_length=180)
    status: Literal["ACTIVE", "SKIPPED"] | None = None


class SrsCardDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    card_id: int = Field(gt=0)


async def _lock_card_with_note(
    session: AsyncSession, ws_id: int, card_id: int, *, include_deleted: bool = False,
) -> tuple[StudyNote, StudyCard] | None:
    """Acquire parent StudyNote FOR UPDATE before StudyCard FOR UPDATE (canonical lock order)."""
    note_id = await session.scalar(
        select(StudyCard.note_id).where(StudyCard.id == card_id, StudyCard.workspace_id == ws_id)
    )
    if note_id is None:
        return None
    note = await session.scalar(
        select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == ws_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    preds = [StudyCard.id == card_id, StudyCard.workspace_id == ws_id]
    if not include_deleted:
        preds.append(StudyCard.status != "DELETED")
    card = await session.scalar(
        select(StudyCard).where(*preds).with_for_update().execution_options(populate_existing=True)
    )
    return (note, card) if (note is not None and card is not None) else None


def _require_clean_expected(
    card: StudyCard, before: dict[str, Any], expected_after: dict[str, Any] | None, *, action_label: str,
) -> None:
    if not expected_after or _has_corrupted_marker(before) or _has_corrupted_marker(expected_after):
        raise HTTPException(409, f"缺少完整的原闪卡快照（或已被脱敏/截断），无法安全撤销{action_label}。")
    if card_audit_snapshot(card) != expected_after:
        raise HTTPException(409, f"闪卡已有后续修改或复习记录，无法撤销本次{action_label}。")


async def _resolve_target_note_and_version(
    session: AsyncSession, ctx: Any, args: SrsCardCreateArgs,
) -> tuple[StudyNote, StudyNoteVersion, int | None, bool]:
    ws_id = _ctx_ws(ctx)
    now = utcnow()
    if args.note_id is not None:
        note = await session.scalar(
            select(StudyNote).where(StudyNote.id == args.note_id, StudyNote.workspace_id == ws_id).with_for_update()
        )
        if note is None:
            raise ValueError(f"未找到笔记 #{args.note_id} 或不属于当前工作区。")
        ver = await session.get(StudyNoteVersion, note.current_version_id) if note.current_version_id else None
        if ver is None:
            ver = await session.scalar(
                select(StudyNoteVersion).where(StudyNoteVersion.note_id == note.id).order_by(StudyNoteVersion.id.desc()).limit(1)
            )
        if ver is None:
            ver = StudyNoteVersion(
                note_id=note.id, title=note.title, body=args.question, author="HITL_APPROVED",
                model="plugin", sources=[], session_ids=[], coverage=[],
            )
            session.add(ver)
            await session.flush()
            note.current_version_id = ver.id
        return note, ver, None, False

    sid = _ctx_sid(ctx)
    if sid is not None:
        existing_note = await session.scalar(
            select(StudyNote).where(StudyNote.workspace_id == ws_id, StudyNote.origin_session_id == sid).with_for_update()
        )
        if existing_note is not None:
            ver = (
                await session.get(StudyNoteVersion, existing_note.current_version_id)
                if existing_note.current_version_id
                else await session.scalar(
                    select(StudyNoteVersion).where(StudyNoteVersion.note_id == existing_note.id).order_by(StudyNoteVersion.id.desc()).limit(1)
                )
            )
            if ver is not None:
                return existing_note, ver, None, False

    title = (args.knowledge_point or args.question).strip()[:80] or "对话易错点闪卡"
    anchor = StudySession(
        workspace_id=ws_id, title=title, hidden_at=now,
        context={"origin": "plugin_srs_card", "parent_session_id": sid},
    )
    session.add(anchor)
    await session.flush()
    note = StudyNote(workspace_id=ws_id, origin_session_id=anchor.id, title=title, updated_at=now)
    session.add(note)
    await session.flush()
    ver = StudyNoteVersion(
        note_id=note.id, title=title, body=f"## 易错点卡片\n\n{args.question}",
        author="HITL_APPROVED", model="plugin", sources=[], session_ids=[anchor.id], coverage=[],
    )
    session.add(ver)
    await session.flush()
    note.current_version_id = ver.id
    await session.flush()
    return note, ver, int(note.id), True


async def create_srs_card_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, SrsCardCreateArgs) else SrsCardCreateArgs.model_validate(params)
    ws_id = _ctx_ws(ctx)
    now = utcnow()
    note, ver, created_note_id, created_anchor_session = await _resolve_target_note_and_version(session, ctx, args)
    kp = (args.knowledge_point or args.question[:60]).strip()[:180]
    card = StudyCard(
        workspace_id=ws_id, note_id=note.id, version_id=ver.id, topic_id=note.topic_id,
        card_kind=args.card_kind, question=args.question.strip(), answer=args.answer.strip(),
        knowledge_point=kp, status="ACTIVE" if args.activate_immediately else "CANDIDATE",
        next_review_at=now if args.activate_immediately else None,
    )
    session.add(card)
    await session.flush()
    await recompute_note_mastery_status(session, ws_id, note.id)
    # Use boolean flag (never `*_session_id`, which audit redaction replaces with "[REDACTED]").
    before = {"card_id": int(card.id), "note_id": int(note.id), "created_note_id": created_note_id, "created_anchor_session": created_anchor_session}
    after = card_audit_snapshot(card)
    return {
        "ok": True, "summary": f"已创建闪卡：{kp}", "target_ref": f"srs_card:{card.id}",
        "url": build_srs_card_url(note.id, srs_filter="due"),
        "before": before, "after": after,
        "undo_supported": _audit_roundtrip_safe(before) and _audit_roundtrip_safe(after),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_create_srs_card(
    session: AsyncSession, ctx: Any, before: dict[str, Any], *, expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ws_id = _ctx_ws(ctx)
    cid = positive_int(before.get("card_id"))
    locked = await _lock_card_with_note(session, ws_id, cid) if cid else None
    if locked is None:
        raise HTTPException(404, "找不到该闪卡，无法撤销创建。")
    note, card = locked
    _require_clean_expected(card, before, expected_after, action_label="创建")
    card.status = "DELETED"
    card.next_review_at = None
    await session.flush()
    if before.get("created_note_id") == note.id:
        remaining = await session.scalar(
            select(StudyCard.id).where(StudyCard.note_id == note.id, StudyCard.status != "DELETED").limit(1)
        )
        if remaining is None:
            anchor_id = note.origin_session_id if before.get("created_anchor_session") else None
            await session.delete(note)
            await session.flush()
            if anchor_id and anchor_id != _ctx_sid(ctx):
                anchor = await session.scalar(
                    select(StudySession).where(
                        StudySession.id == int(anchor_id),
                        StudySession.workspace_id == ws_id,
                        StudySession.hidden_at.is_not(None),
                    ).with_for_update()
                )
                if (
                    anchor is not None
                    and (anchor.context or {}).get("origin") == "plugin_srs_card"
                    and not await session.scalar(select(StudyMessage.id).where(StudyMessage.session_id == anchor.id).limit(1))
                ):
                    await session.delete(anchor)
                    await session.flush()
            return {"ok": True, "client_effects": [{"type": "refresh_context"}]}
    await recompute_note_mastery_status(session, ws_id, note.id)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def review_srs_card_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, SrsCardReviewArgs) else SrsCardReviewArgs.model_validate(params)
    ws_id = _ctx_ws(ctx)
    locked = await _lock_card_with_note(session, ws_id, args.card_id)
    if locked is None:
        raise ValueError(f"未找到闪卡 #{args.card_id} 或不属于当前工作区。")
    note, card = locked
    if card.status != "ACTIVE":
        raise ValueError("该闪卡尚未加入复习队列，请先激活后再评分。")

    req_id = (args.request_id or "").strip() or f"chat-{uuid4().hex[:16]}"
    existing_ev = await session.scalar(
        select(StudyCardEvent).where(StudyCardEvent.card_id == card.id, StudyCardEvent.request_id == req_id)
    )
    if existing_ev is not None:
        if existing_ev.rating != args.rating:
            raise ValueError("该复习请求已提交过不同评分，请使用新的评分请求。")
        return {
            "ok": True, "deduplicated": True, "card_id": int(card.id), "rating": args.rating,
            "stage": int(card.stage or 0), "interval_days": int(card.interval_days or 0),
            "next_review_at": iso_utc(card.next_review_at),
            "url": build_srs_card_url(card.note_id, srs_filter="due"),
            "undo_supported": False,
            "summary": f"已幂等记录闪卡 #{card.id} 评分：{args.rating}",
            "client_effects": [{"type": "refresh_context"}],
        }

    before = {**card_audit_snapshot(card), "card_id": int(card.id)}
    add_tags = (args.weak_tag,) if (args.weak_tag and args.rating in ("again", "hard")) else ()
    tr = apply_srs_review(
        card, args.rating, now=utcnow(), add_weak_tags=add_tags, clear_weak_tags=(args.rating in ("good", "easy")),
    )
    ev = StudyCardEvent(card_id=card.id, kind="CHAT_REVIEW", rating=args.rating, request_id=req_id)
    session.add(ev)
    await session.flush()
    before["event_id"] = int(ev.id)
    new_mastery = await recompute_note_mastery_status(session, ws_id, note.id)
    after = card_audit_snapshot(card)
    interval_desc = f"{tr.delay_minutes} 分钟后" if tr.interval_days == 0 else f"{tr.interval_days} 天后"
    return {
        "ok": True, "card_id": int(card.id), "note_id": int(card.note_id), "rating": args.rating,
        "stage": tr.stage, "interval_days": tr.interval_days, "delay_minutes": tr.delay_minutes,
        "next_review_at": iso_utc(card.next_review_at), "note_mastery_status": new_mastery,
        "url": build_srs_card_url(card.note_id, srs_filter="due"),
        "summary": f"已记录闪卡「{card.knowledge_point}」评分 {args.rating}，下次复习：{interval_desc}",
        "target_ref": f"srs_card:{card.id}", "before": before, "after": after,
        "undo_supported": _audit_roundtrip_safe(before) and _audit_roundtrip_safe(after),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_review_srs_card(
    session: AsyncSession, ctx: Any, before: dict[str, Any], *, expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ws_id = _ctx_ws(ctx)
    cid = positive_int(before.get("card_id"))
    locked = await _lock_card_with_note(session, ws_id, cid) if cid else None
    if locked is None:
        raise HTTPException(404, "找不到该闪卡，无法撤销评分。")
    note, card = locked
    _require_clean_expected(card, before, expected_after, action_label="评分")
    card.stage = int(before.get("stage", 0))
    card.interval_days = int(before.get("interval_days", 0))
    card.lapses = int(before.get("lapses", 0))
    card.streak = int(before.get("streak", 0))
    card.weak_tags = list(before.get("weak_tags") or [])
    card.last_reviewed_at = _parse_iso_utc(before.get("last_reviewed_at"))
    card.next_review_at = _parse_iso_utc(before.get("next_review_at"))
    ev_id = positive_int(before.get("event_id"))
    if ev_id is not None:
        ev = await session.get(StudyCardEvent, ev_id)
        if ev is not None and ev.card_id == card.id and ev.kind == "CHAT_REVIEW":
            await session.delete(ev)
    await session.flush()
    await recompute_note_mastery_status(session, ws_id, note.id)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def update_srs_card_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, SrsCardUpdateArgs) else SrsCardUpdateArgs.model_validate(params)
    ws_id = _ctx_ws(ctx)
    if args.answer is not None:
        # Match study_notes.py:lock_answer_exposure canonical order (Workspace -> StudyNote -> StudyCard).
        await session.scalar(select(Workspace.id).where(Workspace.id == ws_id).with_for_update())
    locked = await _lock_card_with_note(session, ws_id, args.card_id)
    if locked is None:
        raise ValueError(f"未找到闪卡 #{args.card_id} 或不属于当前工作区。")
    note, card = locked
    before = {**card_audit_snapshot(card), "card_id": int(card.id)}
    if args.answer is not None:
        before["prev_answer"] = card.answer
    if args.question is not None:
        card.question = args.question.strip()
    if args.answer is not None:
        card.answer = args.answer.strip()
        edit_ev = StudyCardEvent(card_id=card.id, kind="EDIT_ANSWER")
        session.add(edit_ev)
        await session.flush()
        before["edit_event_id"] = int(edit_ev.id)
    if args.knowledge_point is not None:
        card.knowledge_point = args.knowledge_point.strip()[:180]
    if args.status is not None:
        if args.status == "ACTIVE" and card.status != "ACTIVE":
            card.next_review_at = utcnow()
        elif args.status == "SKIPPED":
            card.next_review_at = None
        card.status = args.status
    await session.flush()
    await recompute_note_mastery_status(session, ws_id, note.id)
    after = card_audit_snapshot(card)
    can_undo = _audit_roundtrip_safe(before) and _audit_roundtrip_safe(after)
    if not can_undo:
        before.pop("prev_answer", None)
    return {
        "ok": True, "summary": f"已更新闪卡「{card.knowledge_point}」", "target_ref": f"srs_card:{card.id}",
        "url": build_srs_card_url(card.note_id, srs_filter="due"),
        "before": before, "after": after, "undo_supported": can_undo,
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_update_srs_card(
    session: AsyncSession, ctx: Any, before: dict[str, Any], *, expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ws_id = _ctx_ws(ctx)
    cid = positive_int(before.get("card_id"))
    locked = await _lock_card_with_note(session, ws_id, cid) if cid else None
    if locked is None:
        raise HTTPException(404, "找不到该闪卡，无法撤销更新。")
    note, card = locked
    _require_clean_expected(card, before, expected_after, action_label="更新")
    if "question" in before:
        card.question = str(before["question"])
    if "prev_answer" in before:
        card.answer = str(before["prev_answer"])
    if "knowledge_point" in before:
        card.knowledge_point = str(before["knowledge_point"])
    if "status" in before:
        card.status = str(before["status"])
    if "next_review_at" in before:
        card.next_review_at = _parse_iso_utc(before["next_review_at"])
    ev_id = positive_int(before.get("edit_event_id"))
    if ev_id is not None:
        ev = await session.get(StudyCardEvent, ev_id)
        if ev is not None and ev.card_id == card.id and ev.kind == "EDIT_ANSWER":
            await session.delete(ev)
    await session.flush()
    await recompute_note_mastery_status(session, ws_id, note.id)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def delete_srs_card_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, SrsCardDeleteArgs) else SrsCardDeleteArgs.model_validate(params)
    ws_id = _ctx_ws(ctx)
    locked = await _lock_card_with_note(session, ws_id, args.card_id)
    if locked is None:
        raise ValueError(f"未找到闪卡 #{args.card_id} 或不属于当前工作区。")
    note, card = locked
    before = {"card_id": int(card.id), "prev_status": card.status, "prev_next_review_at": iso_utc(card.next_review_at)}
    card.status = "DELETED"
    card.next_review_at = None
    await session.flush()
    await recompute_note_mastery_status(session, ws_id, note.id)
    after = card_audit_snapshot(card)
    return {
        "ok": True, "summary": f"已删除闪卡「{card.knowledge_point}」", "target_ref": f"srs_card:{card.id}",
        "before": before, "after": after,
        "undo_supported": _audit_roundtrip_safe(before) and _audit_roundtrip_safe(after),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_delete_srs_card(
    session: AsyncSession, ctx: Any, before: dict[str, Any], *, expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ws_id = _ctx_ws(ctx)
    cid = positive_int(before.get("card_id"))
    locked = await _lock_card_with_note(session, ws_id, cid, include_deleted=True) if cid else None
    if locked is None:
        raise HTTPException(404, "找不到原闪卡，无法撤销删除。")
    note, card = locked
    _require_clean_expected(card, before, expected_after, action_label="删除")
    card.status = str(before.get("prev_status") or "ACTIVE")
    card.next_review_at = _parse_iso_utc(before.get("prev_next_review_at"))
    await session.flush()
    await recompute_note_mastery_status(session, ws_id, note.id)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}
