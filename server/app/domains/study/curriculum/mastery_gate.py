"""In-chat ruthless 3-question mastery gate workflow (`run_workflow("study_mastery", ...)`, Slice 2)."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope
from app.ai.packs import resolve_pack_id_for_workspace
from app.domains.study.curriculum.mastery_rubric import (
    DEFAULT_REQUIRED_DIMENSIONS,
    MASTERY_JUDGE_SYSTEM,
    MasteryAbortArgs,
    MasteryEvaluateArgs,
    MasteryGateLLMOutput,
    MasteryPeekArgs,
    MasteryRecordTurnArgs,
    MasteryStartArgs,
    apply_deterministic_mastery_verdict,
    build_degraded_mastery_verdict,
    resolve_pack_mastery_rubric,
)
from app.domains.study.curriculum.srs import (
    ReviewRating,
    apply_srs_review,
    recompute_note_mastery_status,
    serialize_study_card,
    utcnow,
)
from app.models import StudyMessage, StudySession, Workspace
from app.models.study_notes import StudyCard, StudyCardEvent, StudyNote, StudyNoteVersion


def _ctx_ws(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _ctx_sid(ctx: Any) -> int:
    sid = getattr(ctx, "session_id", None)
    if sid is None:
        raise ValueError("3 问通关工作流需要绑定当前学习会话（session_id）。")
    return int(sid)


def _parse_iso(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


async def _load_session_and_ws(
    db: AsyncSession, workspace_id: int, session_id: int, *, lock: bool = False
) -> tuple[StudySession, Workspace]:
    stmt = select(StudySession).where(
        StudySession.id == session_id, StudySession.workspace_id == workspace_id
    )
    srow = await db.scalar(stmt.with_for_update() if lock else stmt)
    if srow is None:
        raise ValueError(f"会话 #{session_id} 不存在或不属于当前工作区。")
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise ValueError(f"工作区 #{workspace_id} 不存在。")
    return srow, ws


async def start_mastery_gate(
    db: AsyncSession,
    workspace_id: int,
    session_id: int,
    *,
    note_id: int,
    card_id: int | None = None,
) -> dict[str, Any]:
    """Start or restart an in-chat 3-question mastery gate for a lesson or specific card."""
    srow, ws = await _load_session_and_ws(db, workspace_id, session_id, lock=True)
    note = await db.scalar(
        select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id)
    )
    if note is None:
        raise ValueError(f"精讲笔记 #{note_id} 不存在或不属于当前工作区。")

    all_cards = list(
        (
            await db.scalars(
                select(StudyCard)
                .where(
                    StudyCard.workspace_id == workspace_id,
                    StudyCard.note_id == note_id,
                    StudyCard.status == "ACTIVE",
                )
                .order_by(StudyCard.next_review_at.asc().nulls_first(), StudyCard.id.asc())
            )
        ).all()
    )
    if card_id is not None:
        target_cards = [c for c in all_cards if c.id == card_id]
        if not target_cards:
            raise ValueError(f"抽查卡片 #{card_id} 不存在、未激活或不属于该讲。")
    else:
        target_cards = all_cards[:3]

    card_req_keys: list[str] = []
    for c in target_cards:
        for k in (c.requires_dimensions or []):
            s = str(k).strip()
            if s and s not in card_req_keys:
                card_req_keys.append(s)

    from app.domains.authoring.plugin import _hydrate_workspace_overlays; await _hydrate_workspace_overlays(db, workspace_id)
    rubric = resolve_pack_mastery_rubric(ws, card_required_keys=card_req_keys)
    now = utcnow()
    ctx_data = dict(srow.context or {})
    prev = ctx_data.get("study_mastery") if isinstance(ctx_data.get("study_mastery"), dict) else {}
    state: dict[str, Any] = {
        "active": True,
        "status": "in_progress",
        "run_id": f"mg-{uuid4().hex[:12]}",
        "revision": int(prev.get("revision") or 0) + 1,
        "started_at": now.isoformat(),
        "note_id": note.id,
        "note_title": note.title,
        "source_repo": note.source_repo,
        "card_ids": [c.id for c in target_cards],
        "primary_card_id": target_cards[0].id if target_cards else None,
        "card_prompts": [
            {"id": c.id, "knowledge_point": c.knowledge_point, "question": c.question}
            for c in target_cards
        ],
        "pack_id": rubric["pack_id"],
        "questions_per_gate": rubric["questions_per_gate"],
        "pass_score": rubric["pass_score"],
        "missing_dimension_score_cap": rubric["missing_dimension_score_cap"],
        "custom_relaxed_rubric": bool(rubric.get("custom_relaxed_rubric", False)),
        "relaxed_rubric_reasons": list(rubric.get("relaxed_rubric_reasons") or []),
        "required_dimensions": rubric["required_dimensions"],
        "current_round": 1,
        "peeked": False,
        "peeked_at": None,
        "turns": [],
        "last_verdict": prev.get("last_verdict") if prev.get("note_id") == note.id else None,
    }

    srow.context = {**ctx_data, "study_mastery": state}
    note.last_study_session_id = session_id
    if note.mastery_status == "UNSTARTED":
        note.mastery_status = "IN_PROGRESS"
    await db.flush()

    return {
        "ok": True,
        "status": "in_progress",
        "state": state,
        "next_allowed_actions": ["record_turn", "evaluate", "mark_peeked", "abort"],
        "client_effects": [
            {"type": "refresh_session"},
            {"type": "navigate", "target": f"/chat/{session_id}?study_note={note.id}&tab=srs"},
        ],
    }


async def record_mastery_turn(
    db: AsyncSession,
    workspace_id: int,
    session_id: int,
    *,
    round_no: int,
    question_text: str,
    user_answer: str,
    probe_focus: str = "",
    source_fact_checked: bool = False,
) -> dict[str, Any]:
    """Record a candidate's response for round 1..N and advance the mastery gate stage."""
    srow, _ws = await _load_session_and_ws(db, workspace_id, session_id, lock=True)
    ctx_data = dict(srow.context or {})
    cur = dict(ctx_data.get("study_mastery") or {})
    if not cur.get("active"):
        raise ValueError("当前会话没有进行中的 3 问通关，请先调用 action='start'。")

    turns = [t for t in (cur.get("turns") or []) if int(t.get("round_no") or 0) != round_no]
    turns.append(
        {
            "round_no": int(round_no),
            "question_text": question_text.strip(),
            "user_answer": user_answer.strip(),
            "probe_focus": probe_focus.strip(),
            "source_fact_checked": bool(source_fact_checked),
            "recorded_at": utcnow().isoformat(),
        }
    )
    turns.sort(key=lambda t: int(t.get("round_no") or 0))
    total_q = int(cur.get("questions_per_gate") or 3)
    next_round = min(total_q + 1, max(int(cur.get("current_round") or 1), int(round_no) + 1))

    nxt = {
        **cur,
        "turns": turns,
        "current_round": next_round,
        "ready_for_verdict": len(turns) >= total_q,
        "revision": int(cur.get("revision") or 0) + 1,
    }
    srow.context = {**ctx_data, "study_mastery": nxt}
    await db.flush()
    return {
        "ok": True,
        "status": "ready_for_verdict" if nxt["ready_for_verdict"] else "in_progress",
        "state": nxt,
        "next_allowed_actions": ["evaluate", "abort"] if nxt["ready_for_verdict"] else ["record_turn", "evaluate", "abort"],
        "client_effects": [{"type": "refresh_session"}],
    }


async def mark_mastery_peeked(
    db: AsyncSession,
    workspace_id: int,
    session_id: int,
    *,
    card_id: int | None = None,
) -> dict[str, Any]:
    """Record an explicit peek (locked with workspace answer-exposure lock) & mark gate peeked."""
    await db.scalar(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())
    srow, _ws = await _load_session_and_ws(db, workspace_id, session_id, lock=True)
    ctx_data = dict(srow.context or {})
    cur = dict(ctx_data.get("study_mastery") or {})
    if not cur.get("active"):
        raise ValueError("当前会话没有进行中的 3 问通关。")

    target_ids = [card_id] if card_id is not None else [int(cid) for cid in (cur.get("card_ids") or [])]
    if target_ids:
        existing_cards = (
            await db.scalars(
                select(StudyCard).where(
                    StudyCard.workspace_id == workspace_id,
                    StudyCard.id.in_(target_ids),
                    StudyCard.status != "DELETED",
                )
            )
        ).all()
        for card in existing_cards:
            db.add(StudyCardEvent(card_id=card.id, kind="REVEAL"))

    nxt = {
        **cur,
        "peeked": True,
        "peeked_at": utcnow().isoformat(),
        "revision": int(cur.get("revision") or 0) + 1,
    }
    srow.context = {**ctx_data, "study_mastery": nxt}
    await db.flush()
    return {"ok": True, "status": "peeked", "peeked": True, "state": nxt, "client_effects": [{"type": "refresh_session"}]}


async def abort_mastery_gate(
    db: AsyncSession,
    workspace_id: int,
    session_id: int,
    *,
    reason: str = "",
) -> dict[str, Any]:
    """Abort an active mastery gate cleanly without mutating SRS card stages."""
    srow, _ws = await _load_session_and_ws(db, workspace_id, session_id, lock=True)
    ctx_data = dict(srow.context or {})
    cur = dict(ctx_data.get("study_mastery") or {})
    if not cur:
        return {"ok": True, "status": "idle", "state": None, "client_effects": [{"type": "refresh_session"}]}

    nxt = {
        **cur,
        "active": False,
        "status": "aborted",
        "aborted_reason": reason.strip(),
        "ended_at": utcnow().isoformat(),
        "revision": int(cur.get("revision") or 0) + 1,
    }
    srow.context = {**ctx_data, "study_mastery": nxt}
    await db.flush()
    return {"ok": True, "status": "aborted", "state": nxt, "client_effects": [{"type": "refresh_session"}]}


async def _collect_db_peeked(db: AsyncSession, card_ids: list[int], started_at: datetime | None) -> bool:
    if not card_ids or started_at is None:
        return False
    found = await db.scalar(
        select(StudyCardEvent.id)
        .where(StudyCardEvent.card_id.in_(card_ids), StudyCardEvent.kind == "REVEAL", StudyCardEvent.created_at >= started_at)
        .limit(1)
    )
    return found is not None


async def _build_eval_transcript(
    db: AsyncSession, session_id: int, cur: dict[str, Any], transcript_override: str | None
) -> list[dict[str, Any]]:
    if transcript_override and transcript_override.strip():
        return [{"round_no": 1, "user_answer": transcript_override.strip(), "question_text": "综合口述作答"}]
    if cur.get("turns"):
        return list(cur["turns"])
    started_at = _parse_iso(cur.get("started_at"))
    stmt = (
        select(StudyMessage.role, StudyMessage.content)
        .where(StudyMessage.session_id == session_id, StudyMessage.status == "completed")
        .order_by(StudyMessage.id.desc())
        .limit(12)
    )
    if started_at is not None:
        stmt = stmt.where(StudyMessage.created_at >= started_at)
    rows = list(reversed((await db.execute(stmt)).all()))
    return [{"role": role, "content": (content or "")[:2000]} for role, content in rows if (content or "").strip()]


async def _load_active_target_cards(
    db: AsyncSession, workspace_id: int, note_id: int, card_ids: list[int], *, lock: bool = False
) -> list[StudyCard]:
    stmt = select(StudyCard).where(
        StudyCard.workspace_id == workspace_id,
        StudyCard.id.in_(card_ids) if card_ids else StudyCard.note_id == note_id,
        StudyCard.status == "ACTIVE",
    )
    if lock:
        stmt = stmt.order_by(StudyCard.id.asc()).with_for_update()
    return list((await db.scalars(stmt)).all())


async def evaluate_mastery_gate(
    db: AsyncSession,
    workspace_id: int,
    session_id: int,
    *,
    request_id: str | None = None,
    transcript_override: str | None = None,
    llm_config_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run real LLM structured evaluation + Python hard cap + SRS persistence (two-phase lock-free I/O)."""
    # Phase 1: lock-free snapshot read before any external LLM call (prevents 98s row-lock hold on 2C2G ECS).
    srow, ws = await _load_session_and_ws(db, workspace_id, session_id, lock=False)
    cur = dict((srow.context or {}).get("study_mastery") or {})
    if not cur or not cur.get("note_id"):
        raise ValueError("当前会话没有待终评的 3 问通关记录。")

    note_id = int(cur["note_id"])
    card_ids = [int(cid) for cid in (cur.get("card_ids") or [])]
    if cur.get("status") == "completed" and isinstance(cur.get("last_verdict"), dict):
        cards_now = await _load_active_target_cards(db, workspace_id, note_id, card_ids, lock=False)
        note_now = await db.scalar(select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id))
        return {
            "ok": True,
            "status": "completed",
            "idempotent_replay": True,
            **dict(cur["last_verdict"]),
            "updated_cards": [serialize_study_card(c) for c in cards_now],
            "note_mastery_status": note_now.mastery_status if note_now else None,
            "state": cur,
            "client_effects": [{"type": "refresh_session"}],
        }
    if not cur.get("active"):
        raise ValueError("当前 3 问通关已结束或已中止，无法重复终评；请先重新开考。")

    run_id = str(cur.get("run_id") or f"mg-{uuid4().hex[:10]}")
    started_at = _parse_iso(cur.get("started_at"))
    snap_cards = await _load_active_target_cards(db, workspace_id, note_id, card_ids, lock=False)
    note = await db.scalar(select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id))
    ver = await db.get(StudyNoteVersion, note.current_version_id) if (note and note.current_version_id) else None
    note_excerpt = (ver.semantic_body or "")[:3000] if ver is not None else ""
    required_dims = list(cur.get("required_dimensions") or DEFAULT_REQUIRED_DIMENSIONS)
    pass_score = int(cur.get("pass_score") or 80)
    score_cap = int(cur.get("missing_dimension_score_cap") or 60)
    transcript = await _build_eval_transcript(db, session_id, cur, transcript_override)
    if not transcript:
        raise ValueError("尚未收到任何作答内容，无法进行 3 问通关终评。")

    adapter = AgentAdapter()
    cfg = await adapter._effective_for_workspace(workspace_id, session=db) if llm_config_override is None else dict(llm_config_override)
    if not cfg or not cfg.get("provider") or not cfg.get("api_key"):
        srow_l, _ = await _load_session_and_ws(db, workspace_id, session_id, lock=True)
        ctx_l = dict(srow_l.context or {})
        cur_l = dict(ctx_l.get("study_mastery") or {})
        if not cur_l.get("active") or str(cur_l.get("run_id") or "") != run_id:
            raise ValueError("当前 3 问通关状态已变化，请重试。")
        cards_l = await _load_active_target_cards(db, workspace_id, note_id, card_ids, lock=True)
        peeked_l = bool(cur_l.get("peeked")) or await _collect_db_peeked(db, [c.id for c in cards_l], started_at)
        degraded = build_degraded_mastery_verdict(
            run_id=run_id, required_dimensions=required_dims, peeked=peeked_l, evaluated_at_iso=utcnow().isoformat()
        )
        nxt = {**cur_l, "active": False, "status": "degraded_no_llm", "peeked": peeked_l, "last_verdict": degraded,
               "revision": int(cur_l.get("revision") or 0) + 1}
        srow_l.context = {**ctx_l, "study_mastery": nxt}
        await db.flush()
        note_l = await db.scalar(select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id))
        return {
            "ok": True, "status": "degraded_no_llm", **degraded,
            "updated_cards": [serialize_study_card(c) for c in cards_l],
            "note_mastery_status": note_l.mastery_status if note_l else None,
            "state": nxt, "client_effects": [{"type": "refresh_session"}],
        }

    eval_payload = {
        "lesson_title": cur.get("note_title") or (note.title if note else ""),
        "pack_id": cur.get("pack_id") or resolve_pack_id_for_workspace(ws),
        "required_dimensions": required_dims,
        "reference_cards": [
            {"id": c.id, "knowledge_point": c.knowledge_point, "question": c.question, "reference_answer": c.answer[:1600]}
            for c in snap_cards
        ],
        "lesson_excerpt": note_excerpt,
        "candidate_transcript": transcript,
    }
    eval_cfg = {**cfg, "thinking": "disabled"}

    # Release read-only DB transaction/connection back to pool before external LLM I/O.
    # Use commit (not rollback) so expire_on_commit=False preserves caller ORM instances.
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        await db.commit()

    try:
        structured = await asyncio.wait_for(
            adapter.complete_structured(
                prompt_messages(MASTERY_JUDGE_SYSTEM, json.dumps(eval_payload, ensure_ascii=False)),
                MasteryGateLLMOutput,
                cfg=eval_cfg,
                inject_schema_hint=True,
                repair_shots=1,
                timeout=45.0,
                billing_scope=BillingScope(workspace_id, f"mastery_gate:{note_id}"),
            ),
            timeout=110.0,
        )
    except asyncio.TimeoutError:
        return {
            "ok": False, "status": "evaluation_failed", "error_code": "MASTERY_GATE_TIMEOUT",
            "generation_mode": "error", "llm_calls": 1, "tokens_used": 0,
            "error": "模型终评超时（>110s），已中止本次评判且未修改 SRS 进度，请重试。",
        }
    if not structured.ok or structured.parsed is None:
        err_detail = getattr(getattr(structured, "last_result", None), "error", None) or "; ".join(structured.validation_errors) or "模型终评返回不完整，请重试。"
        return {
            "ok": False, "status": "evaluation_failed", "error_code": "MASTERY_EVALUATION_FAILED",
            "generation_mode": "error", "llm_calls": int(structured.calls or 0),
            "tokens_used": int((structured.usage or {}).get("total_tokens") or 0),
            "error": str(err_detail)[:400],
        }

    # Phase 2: short locked write-back; re-verify run_id/active & re-check mid-eval DB peeks.
    # Lock StudyNote BEFORE StudyCard (parent-first canonical order matching importer.py) to prevent AB-BA deadlocks.
    srow2, _ = await _load_session_and_ws(db, workspace_id, session_id, lock=True)
    ctx2 = dict(srow2.context or {})
    cur2 = dict(ctx2.get("study_mastery") or {})
    if not cur2.get("active") or str(cur2.get("run_id") or "") != run_id:
        return {
            "ok": False, "status": "aborted_during_evaluation", "error_code": "MASTERY_GATE_ABORTED",
            "generation_mode": "llm", "error": "本轮 3 问通关在终评等待期间已被中止或重启，未写入 SRS 进度。",
        }
    await db.execute(select(StudyNote.id).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id).with_for_update())
    target_cards = await _load_active_target_cards(db, workspace_id, note_id, card_ids, lock=True)
    peeked = bool(cur2.get("peeked")) or await _collect_db_peeked(db, [c.id for c in target_cards], started_at)

    usage = structured.usage or {}
    tokens_used = int(usage.get("total_tokens") or (int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)))
    verdict_data = apply_deterministic_mastery_verdict(
        structured.parsed,
        required_dimensions=required_dims,
        pass_score=pass_score,
        missing_dimension_score_cap=score_cap,
        peeked=peeked,
    )

    now = utcnow()
    base_req_id = (request_id or f"gate-{run_id}").strip()[:80]
    verdict_rating: ReviewRating = verdict_data["verdict"]
    for card in target_cards:
        ev_req_id = f"{base_req_id}:c{card.id}"[:100]
        existing_ev = await db.scalar(
            select(StudyCardEvent).where(StudyCardEvent.card_id == card.id, StudyCardEvent.request_id == ev_req_id)
        )
        if existing_ev is None:
            apply_srs_review(
                card, verdict_rating, now=now,
                add_weak_tags=verdict_data["weak_tags"] if verdict_rating != "good" else (),
                clear_weak_tags=(verdict_rating == "good"),
            )
            db.add(StudyCardEvent(card_id=card.id, kind="MASTERY_GATE", rating=verdict_rating, request_id=ev_req_id))

    note_status = await recompute_note_mastery_status(db, workspace_id, note_id)
    full_verdict = {
        "run_id": run_id, "generation_mode": "llm", "llm_calls": max(1, int(structured.calls or 1)),
        "tokens_used": tokens_used, "model": cfg.get("model"),
        "cost_cny": round(float(structured.cost_cny or 0.0), 6),
        "custom_relaxed_rubric": bool(cur2.get("custom_relaxed_rubric", False)),
        "relaxed_rubric_reasons": list(cur2.get("relaxed_rubric_reasons") or []), **verdict_data, "evaluated_at": now.isoformat(),
    }
    nxt = {
        **cur2, "active": False, "status": "completed", "peeked": peeked,
        "last_verdict": full_verdict, "ended_at": now.isoformat(), "revision": int(cur2.get("revision") or 0) + 1,
    }
    srow2.context = {**ctx2, "study_mastery": nxt}
    await db.flush()
    return {
        "ok": True, "status": "completed", **full_verdict,
        "updated_cards": [serialize_study_card(c, now=now) for c in target_cards],
        "note_mastery_status": note_status, "state": nxt, "client_effects": [{"type": "refresh_session"}],
    }


async def _wf_start(db: AsyncSession, ctx: Any, args: MasteryStartArgs) -> dict[str, Any]:
    return await start_mastery_gate(db, _ctx_ws(ctx), _ctx_sid(ctx), note_id=args.note_id, card_id=args.card_id)


async def _wf_record_turn(db: AsyncSession, ctx: Any, args: MasteryRecordTurnArgs) -> dict[str, Any]:
    return await record_mastery_turn(
        db, _ctx_ws(ctx), _ctx_sid(ctx), round_no=args.round_no, question_text=args.question_text,
        user_answer=args.user_answer, probe_focus=args.probe_focus, source_fact_checked=args.source_fact_checked,
    )


async def _wf_evaluate(db: AsyncSession, ctx: Any, args: MasteryEvaluateArgs) -> dict[str, Any]:
    return await evaluate_mastery_gate(
        db, _ctx_ws(ctx), _ctx_sid(ctx), request_id=args.request_id, transcript_override=args.transcript_override
    )


async def _wf_mark_peeked(db: AsyncSession, ctx: Any, args: MasteryPeekArgs) -> dict[str, Any]:
    return await mark_mastery_peeked(db, _ctx_ws(ctx), _ctx_sid(ctx), card_id=args.card_id)


async def _wf_abort(db: AsyncSession, ctx: Any, args: MasteryAbortArgs) -> dict[str, Any]:
    return await abort_mastery_gate(db, _ctx_ws(ctx), _ctx_sid(ctx), reason=args.reason)


STUDY_MASTERY_WORKFLOW_SPEC = WorkflowSpec(
    name="study_mastery",
    description="精讲课程闭卷无情 3 问通关状态机（start / record_turn / evaluate / mark_peeked / abort），按职业包 mastery_rubric 硬封顶判题并更新 5 阶 SRS。",
    actions={
        "start": OpSpec(name="start", args_model=MasteryStartArgs, risk="T1", handler=_wf_start, description="启动本讲或单张抽查卡的 3 问通关并锁定正文防偷看遮罩。"),
        "record_turn": OpSpec(name="record_turn", args_model=MasteryRecordTurnArgs, risk="T1", handler=_wf_record_turn, description="记录第 1..3 问的用户作答并推进至下一追问维度。"),
        "evaluate": OpSpec(name="evaluate", args_model=MasteryEvaluateArgs, risk="T1", handler=_wf_evaluate, description="调用结构化评审模型按职业包必填维度评分，缺失维度或偷看讲义强制封顶 60 判重来并回写 SRS。"),
        "mark_peeked": OpSpec(name="mark_peeked", args_model=MasteryPeekArgs, risk="T1", handler=_wf_mark_peeked, description="记录用户在通关期间主动偷看讲义/答案。"),
        "abort": OpSpec(name="abort", args_model=MasteryAbortArgs, risk="T1", handler=_wf_abort, description="中止当前 3 问通关并解除正文遮罩（不修改 SRS 进度）。"),
    },
)
