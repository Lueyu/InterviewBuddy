"""ResourceKind (`srs_card`) read handlers & declaration for STUDY_PLUGIN."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.ai.harness.contracts import OpSpec, ResourceKind
from app.ai.harness.tools.generic.search_links import build_srs_card_url
from app.domains.study.curriculum.srs import MAX_SRS_STAGE, is_card_due, preview_rating_intervals, utcnow
from app.domains.study.srs_ops import (
    SrsCardCreateArgs,
    SrsCardDeleteArgs,
    SrsCardReviewArgs,
    SrsCardUpdateArgs,
    create_srs_card_op,
    delete_srs_card_op,
    iso_utc,
    positive_int,
    review_srs_card_op,
    undo_create_srs_card,
    undo_delete_srs_card,
    undo_review_srs_card,
    undo_update_srs_card,
    update_srs_card_op,
)
from app.models import StudyCard, StudyNote, StudySession


class SrsCardItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    note_id: int
    note_title: str
    question: str
    knowledge_point: str
    status: str
    stage: int
    interval_days: int
    lapses: int
    streak: int
    is_due: bool
    weak_tags: list[str] = Field(default_factory=list)
    next_review_at: str | None = None
    url: str | None = None


def _card_list_item(card: StudyCard, note_title: str, *, now: datetime, scope: str) -> dict[str, Any]:
    flt = "weak" if scope == "weak" else "due"
    stage = max(0, min(MAX_SRS_STAGE, int(card.stage or 0)))
    return {
        "id": int(card.id),
        "note_id": int(card.note_id),
        "note_title": note_title,
        "question": card.question,
        "knowledge_point": card.knowledge_point,
        "card_kind": card.card_kind or "concept",
        "status": card.status,
        "stage": stage,
        "interval_days": int(card.interval_days or 0),
        "lapses": int(card.lapses or 0),
        "streak": int(card.streak or 0),
        "weak_tags": [str(t) for t in (card.weak_tags or []) if str(t).strip()],
        "is_due": is_card_due(card, now=now),
        "is_mastered": stage >= MAX_SRS_STAGE,
        "next_review_at": iso_utc(card.next_review_at),
        "has_answer": True,
        "url": build_srs_card_url(card.note_id, srs_filter=flt),
    }


async def list_srs_cards_res(
    session: AsyncSession,
    ctx: Any,
    filters: dict[str, Any] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """List workspace SRS cards without exposing full answers (anti-spoiler)."""
    ws_id = int(ctx.workspace_id)
    f = filters or {}
    now = utcnow()
    raw_scope = str(f.get("scope") or "due").strip().lower()
    scope = raw_scope if raw_scope in ("due", "weak", "all") else "due"
    capped_limit = max(1, min(50, int(limit or 20)))
    note_id = positive_int(f.get("note_id"))
    q = str(f.get("query") or f.get("q") or "").strip()[:120]

    due_total = int(
        (
            await session.scalar(
                select(func.count(StudyCard.id)).where(
                    StudyCard.workspace_id == ws_id,
                    StudyCard.status == "ACTIVE",
                    StudyCard.next_review_at.is_not(None),
                    StudyCard.next_review_at <= now,
                )
            )
        )
        or 0
    )

    preds = [StudyCard.workspace_id == ws_id, StudyCard.status != "DELETED"]
    if note_id is not None:
        preds.append(StudyCard.note_id == note_id)
    if scope == "due":
        preds.extend([StudyCard.status == "ACTIVE", StudyCard.next_review_at.is_not(None), StudyCard.next_review_at <= now])
    elif scope == "weak":
        preds.append(StudyCard.status == "ACTIVE")
    if q:
        # Never search hidden `answer` column in list queries (prevents boolean-oracle spoiler leaks).
        preds.append(
            or_(
                StudyCard.question.icontains(q, autoescape=True),
                StudyCard.knowledge_point.icontains(q, autoescape=True),
                StudyNote.title.icontains(q, autoescape=True),
            )
        )

    stmt = (
        select(StudyCard, StudyNote.title)
        .join(StudyNote, StudyNote.id == StudyCard.note_id)
        .options(defer(StudyCard.answer))
        .where(*preds)
        .order_by(StudyCard.next_review_at.asc().nulls_first(), StudyCard.id.asc())
    )
    if scope == "weak":
        rows = (await session.execute(stmt.limit(1000))).all()
        filtered = [
            (card, ntitle)
            for card, ntitle in rows
            if int(card.lapses or 0) > 0 or any(str(t).strip() for t in (card.weak_tags or []))
        ]
        filtered.sort(
            key=lambda pair: (
                -int(pair[0].lapses or 0),
                -len(pair[0].weak_tags or []),
                0 if is_card_due(pair[0], now=now) else 1,
                pair[0].id,
            )
        )
        total_matched = len(filtered)
        selected_rows = filtered[:capped_limit]
    else:
        count_stmt = select(func.count(StudyCard.id)).join(StudyNote, StudyNote.id == StudyCard.note_id).where(*preds)
        total_matched = int((await session.scalar(count_stmt)) or 0)
        selected_rows = (await session.execute(stmt.limit(capped_limit))).all()

    return {
        "items": [_card_list_item(card, ntitle, now=now, scope=scope) for card, ntitle in selected_rows],
        "total": total_matched,
        "scope": scope,
        "due_total": due_total,
        "answer_spoiler_guard": "列表已隐藏参考答案；需要核对时请先让用户作答，或调用 get_resource(kind='srs_card', id=<card_id>)。",
    }


async def _is_card_locked_by_mastery_gate(
    session: AsyncSession,
    ws_id: int,
    ctx: Any,
    card: StudyCard,
    last_study_session_id: int | None,
) -> bool:
    """Return True if an active 3-question mastery gate protects this card from unlogged peeking."""
    candidate_sids = {
        sid
        for sid in (getattr(ctx, "session_id", None), last_study_session_id)
        if isinstance(sid, int) and sid > 0
    }
    if not candidate_sids:
        return False
    rows = (
        await session.scalars(
            select(StudySession.context).where(
                StudySession.workspace_id == ws_id,
                StudySession.id.in_(candidate_sids),
            )
        )
    ).all()
    for ctx_data in rows:
        gate = (ctx_data or {}).get("study_mastery") if isinstance(ctx_data, dict) else None
        if not isinstance(gate, dict) or not gate.get("active"):
            continue
        raw_ids = gate.get("card_ids") or []
        gate_card_ids = {int(x) for x in raw_ids if isinstance(x, int) or (isinstance(x, str) and x.isdigit())}
        gate_note_id = positive_int(gate.get("note_id"))
        if int(card.id) in gate_card_ids or (gate_note_id is not None and int(card.note_id) == gate_note_id):
            return True
    return False


async def get_srs_card_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    """Return SRS card details (hides answer while an active mastery gate locks this card)."""
    cid = positive_int(resource_id)
    if cid is None:
        return None
    ws_id = int(ctx.workspace_id)
    row = (
        await session.execute(
            select(StudyCard, StudyNote.title, StudyNote.last_study_session_id)
            .join(StudyNote, StudyNote.id == StudyCard.note_id)
            .where(
                StudyCard.id == cid,
                StudyCard.workspace_id == ws_id,
                StudyCard.status != "DELETED",
            )
        )
    ).first()
    if row is None:
        return None
    card, note_title, last_study_sid = row
    now = utcnow()
    item = _card_list_item(card, note_title, now=now, scope="due" if is_card_due(card, now=now) else "all")
    item["next_intervals"] = preview_rating_intervals(card, now=now, include_easy=True)
    if await _is_card_locked_by_mastery_gate(session, ws_id, ctx, card, last_study_sid):
        item["answer_restricted"] = True
        item["restricted_reason"] = "当前会话正在进行 3 问通关考核，答题期间暂不展示参考答案。"
    else:
        item["answer"] = card.answer
    return item


SRS_CARD_RESOURCE_KIND = ResourceKind(
    kind="srs_card",
    description="FSRS-4.5 到期/薄弱闪卡抽查闭环（列表隐藏参考答案防透题；支持评分更新曲线、新建易错点卡、编辑与删除）。",
    query_scope="默认 scope='due' 返回到期活跃卡片（不含答案正文）；scope='weak' 返回易错/遗忘卡；scope='all' 返回全部未删卡。",
    item_model=SrsCardItemModel,
    list_handler=list_srs_cards_res,
    get_handler=get_srs_card_res,
    ops={
        "create": OpSpec(
            name="create", args_model=SrsCardCreateArgs, risk="T2", handler=create_srs_card_op,
            undo=undo_create_srs_card, description="基于聊天易错点或指定笔记新建 SRS 闪卡（T2 审批+可撤销）。",
        ),
        "review": OpSpec(
            name="review", args_model=SrsCardReviewArgs, risk="T1", handler=review_srs_card_op,
            undo=undo_review_srs_card, description="按用户作答记录 FSRS-4.5 评分（again/hard/good/easy）并更新复习间隔（T1 可撤销）。",
        ),
        "update": OpSpec(
            name="update", args_model=SrsCardUpdateArgs, risk="T1", handler=update_srs_card_op,
            undo=undo_update_srs_card, description="修改闪卡问题、答案、知识点或激活/跳过状态（T1 可撤销）。",
        ),
        "delete": OpSpec(
            name="delete", args_model=SrsCardDeleteArgs, risk="T2", handler=delete_srs_card_op,
            undo=undo_delete_srs_card, description="删除多余或过时闪卡（T2 审批+可撤销）。",
        ),
    },
)

__all__ = [
    "SRS_CARD_RESOURCE_KIND",
    "SrsCardCreateArgs",
    "SrsCardDeleteArgs",
    "SrsCardItemModel",
    "SrsCardReviewArgs",
    "SrsCardUpdateArgs",
    "create_srs_card_op",
    "delete_srs_card_op",
    "get_srs_card_res",
    "list_srs_cards_res",
    "review_srs_card_op",
    "undo_create_srs_card",
    "undo_delete_srs_card",
    "undo_review_srs_card",
    "undo_update_srs_card",
    "update_srs_card_op",
]
