"""Post-turn autonomous memory consolidation, prefix pin persistence & async Epoch compaction."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, array

from app.ai.llm.billing import BillingScope
from app.ai.memory.long_term import consolidate_turn_memories
from app.ai.memory.long_term.conflict import classify_memory_turn_intent
from app.ai.memory.short_term import (
    compact_session_memory_epoch_v2,
    merge_session_checkpoint,
    should_trigger_epoch_compaction,
)
from app.models.study_chat import StudyMessage, StudySession

_POST_TURN_COMPACTION_SEMAPHORE = asyncio.Semaphore(2)


def _has_dirty_prefix_pins(turn: dict[str, Any]) -> bool:
    return any(
        turn.get(key) is not None
        for key in (
            "authored_agent_md_to_pin",
            "pinned_profile_card_to_save",
            "toolset_pins_to_save",
            "pinned_prompt_action_to_save",
            "pinned_pack_id_to_save",
            "pinned_core_memories_to_save",
            "pinned_skill_index_to_save",
            "auto_retake_cards_count_next",
        )
    )


async def _apply_prefix_pins(session: Any, turn: dict[str, Any]) -> None:
    if not _has_dirty_prefix_pins(turn):
        return
    from sqlalchemy import text as sql_text

    await session.execute(sql_text("SET LOCAL lock_timeout = '80ms'"))
    pin_expr = func.coalesce(StudySession.context, literal({}, type_=JSONB))
    if turn.get("authored_agent_md_to_pin") is not None:
        pin_expr = func.jsonb_set(pin_expr, array(["authored_agent_md"]), literal(turn["authored_agent_md_to_pin"], type_=JSONB), True)
    if turn.get("pinned_profile_card_to_save") is not None:
        pin_expr = func.jsonb_set(pin_expr, array(["pinned_profile_card"]), literal(turn["pinned_profile_card_to_save"], type_=JSONB), True)
    if turn.get("pinned_prompt_action_to_save") is not None:
        pin_expr = func.jsonb_set(pin_expr, array(["pinned_prompt_action"]), literal(turn["pinned_prompt_action_to_save"], type_=JSONB), True)
    if turn.get("pinned_pack_id_to_save") is not None:
        pin_expr = func.jsonb_set(pin_expr, array(["pinned_pack_id"]), literal(turn["pinned_pack_id_to_save"], type_=JSONB), True)
    if turn.get("pinned_core_memories_to_save") is not None:
        pin_expr = func.jsonb_set(pin_expr, array(["pinned_core_memories"]), literal(turn["pinned_core_memories_to_save"], type_=JSONB), True)
    if turn.get("pinned_skill_index_to_save") is not None:
        pin_expr = func.jsonb_set(pin_expr, array(["pinned_skill_index"]), literal(turn["pinned_skill_index_to_save"], type_=JSONB), True)
    if turn.get("toolset_pins_to_save") is not None:
        p_flags, p_fp = turn["toolset_pins_to_save"]
        pin_expr = func.jsonb_set(pin_expr, array(["toolset_pinned_flags"]), literal(p_flags, type_=JSONB), True)
        pin_expr = func.jsonb_set(pin_expr, array(["toolset_fingerprint"]), literal(p_fp, type_=JSONB), True)
    if turn.get("auto_retake_cards_count_next") is not None:
        pin_expr = func.jsonb_set(pin_expr, array(["auto_retake_cards_count"]), literal(int(turn["auto_retake_cards_count_next"]), type_=JSONB), True)
    await session.execute(update(StudySession).where(StudySession.id == turn["row"].id).values(context=pin_expr))


async def persist_session_prefix_pins(pkg: Any, turn: dict[str, Any]) -> None:
    """Persist session-level byte-stable prompt/toolset pins cleanly when post-turn hook is skipped."""
    if not _has_dirty_prefix_pins(turn):
        return
    try:
        async with pkg.SessionLocal() as pin_session:
            await _apply_prefix_pins(pin_session, turn)
            await pin_session.commit()
    except Exception as pin_exc:
        logging.getLogger(__name__).debug("session prefix pin persistence skipped (%s)", type(pin_exc).__name__)


async def _resolve_fast_post_turn_cfg(pkg: Any, turn: dict[str, Any], coach: dict[str, Any]) -> dict[str, Any] | None:
    is_owner_ws = bool(turn.get("is_owner_ws", True))
    cfg: dict[str, Any] | None = None
    try:
        from app.ai.llm.model_registry import resolve_effective_llm_config

        ws_id = getattr(turn["row"], "workspace_id", None)
        override_mid = coach.get("model_id") or (getattr(turn["row"], "context", None) or {}).get("active_model_id")
        resolved = await resolve_effective_llm_config(
            ws_id, slot="fast", override_model_id=override_mid, is_owner=is_owner_ws
        )
        if isinstance(resolved, dict) and resolved.get("api_key") and resolved.get("model"):
            cfg = {**resolved, "thinking": "disabled", "thinking_mode": "disabled", "enable_thinking": False}
    except Exception:
        cfg = None
    if cfg is None and is_owner_ws:
        try:
            base_cfg = await pkg.get_llm_config()
            if isinstance(base_cfg, dict) and base_cfg.get("api_key") and base_cfg.get("model"):
                cfg = {**base_cfg, "thinking": "disabled", "thinking_mode": "disabled", "enable_thinking": False}
        except Exception:
            cfg = None
    return cfg


def _build_completed_branch_turns(turn: dict[str, Any], message_id: int) -> tuple[list[dict[str, Any]], set[int]]:
    raw_turns = [
        {"id": m.id, "speaker": m.role, "text": m.content}
        for m in reversed(turn.get("history") or [])
    ]
    final_text = str(turn.get("final_content") or "").strip()
    if final_text and not any(t.get("id") == message_id for t in raw_turns):
        raw_turns.append({"id": int(message_id), "speaker": "assistant", "text": final_text})
    ancestors = {int(t["id"]) for t in raw_turns if isinstance(t.get("id"), int)}
    return raw_turns, ancestors


async def _run_async_epoch_compaction(
    mem_session: Any,
    *,
    pkg: Any,
    message_id: int,
    turn: dict[str, Any],
    cfg: dict[str, Any] | None,
    raw_turns: list[dict[str, Any]],
    ancestor_ids: set[int],
) -> bool:
    """Execute bounded single-call post-turn Epoch compaction and monotonic checkpoint writeback."""
    if cfg is None or len(raw_turns) < 6:
        return False
    sess_id = turn["row"].id
    ws_id = turn["row"].workspace_id
    ctx_snapshot = dict(turn["row"].context or {})
    async with _POST_TURN_COMPACTION_SEMAPHORE:
        facts, summary, tel = await compact_session_memory_epoch_v2(
            raw_turns,
            context=ctx_snapshot,
            adapter=pkg.AgentAdapter(),
            llm_config=cfg,
            billing_scope=BillingScope(ws_id, f"study_chat:epoch_compact:{sess_id}:{message_id}"),
            context_capacity=cfg.get("context_limit"),
            ancestor_ids=ancestor_ids,
        )
    if not tel.get("epoch_compacted") or summary is None:
        return False

    from sqlalchemy import text as sql_text

    await mem_session.execute(sql_text("SET LOCAL lock_timeout = '150ms'"))
    latest_ctx = (
        await mem_session.scalar(select(StudySession.context).where(StudySession.id == sess_id))
    ) or {}
    merged = merge_session_checkpoint(
        latest_ctx,
        covered_until_message_id=int(summary["covered_until_message_id"]),
        pinned_facts=facts,
        rolling_summary=summary,
        branch_ancestor_ids=ancestor_ids,
    )
    ctx_expr = func.coalesce(StudySession.context, literal({}, type_=JSONB))
    for key in ("context_checkpoints", "pinned_facts", "rolling_summary"):
        if key in merged:
            ctx_expr = func.jsonb_set(ctx_expr, array([key]), literal(merged[key], type_=JSONB), True)
    await mem_session.execute(update(StudySession).where(StudySession.id == sess_id).values(context=ctx_expr))
    return True


async def run_post_turn_memory_consolidation(
    *,
    pkg: Any,
    message_id: int,
    turn: dict[str, Any],
    coach: dict[str, Any],
    notify_stream_fn: Callable[[Any], None],
) -> None:
    """Persist prefix pins, async Epoch compaction checkpoint, and autonomous memories post-turn."""
    try:
        user_msg = turn["history"][0]
        existing_events = list(coach.get("memory_events") or [])
        grill_ctx = turn.get("grill_state") if isinstance(turn.get("grill_state"), dict) else None
        effective_user_text = user_msg.content
        if grill_ctx and grill_ctx.get("active"):
            stage_idx = int(grill_ctx.get("current_stage_index") or 0)
            stages = grill_ctx.get("stages") or []
            stage_label = stages[stage_idx].get("label_zh") if 0 <= stage_idx < len(stages) else ""
            effective_user_text = (
                f"[Grill 场景 | 对象={grill_ctx.get('target')} | 阶段={stage_label} | 卡壳={bool(grill_ctx.get('stalled_this_turn'))}]\n"
                f"{user_msg.content}"
            )
        pinned_dirty = _has_dirty_prefix_pins(turn)
        raw_user_text = (user_msg.content or "").strip()
        turn_intent = classify_memory_turn_intent(raw_user_text)
        needs_memory_consolidation = turn_intent != "none"

        raw_turns, ancestor_ids = _build_completed_branch_turns(turn, message_id)
        needs_epoch_compaction, _, _, _ = should_trigger_epoch_compaction(
            raw_turns,
            context=turn["row"].context or {},
            ancestor_ids=ancestor_ids,
        )
        if not needs_memory_consolidation and not needs_epoch_compaction and not pinned_dirty:
            return

        consolidator_cfg = (
            await _resolve_fast_post_turn_cfg(pkg, turn, coach)
            if (needs_memory_consolidation or needs_epoch_compaction)
            else None
        )
        if consolidator_cfg is None and not pinned_dirty:
            return

        scope_mem_billing = (
            BillingScope(turn["row"].workspace_id, "memory:consolidate")
            if (needs_memory_consolidation and consolidator_cfg)
            else None
        )
        async with pkg.SessionLocal() as mem_session:
            if pinned_dirty:
                await _apply_prefix_pins(mem_session, turn)
            epoch_saved = False
            if needs_epoch_compaction and consolidator_cfg is not None:
                epoch_saved = await _run_async_epoch_compaction(
                    mem_session,
                    pkg=pkg,
                    message_id=message_id,
                    turn=turn,
                    cfg=consolidator_cfg,
                    raw_turns=raw_turns,
                    ancestor_ids=ancestor_ids,
                )
            new_events = (
                await consolidate_turn_memories(
                    mem_session,
                    workspace_id=turn["row"].workspace_id,
                    session_id=turn["row"].id,
                    user_message_id=user_msg.id,
                    user_text=effective_user_text,
                    assistant_text=turn.get("final_content") or "",
                    existing_turn_events=existing_events,
                    llm_adapter=pkg.AgentAdapter(),
                    llm_config=consolidator_cfg,
                    billing_scope=scope_mem_billing,
                )
                if (needs_memory_consolidation and consolidator_cfg is not None)
                else []
            )
            if new_events:
                combined_events = [*existing_events, *new_events]
                coach["memory_events"] = combined_events
                await mem_session.execute(
                    update(StudyMessage)
                    .where(StudyMessage.id == message_id)
                    .values(
                        coach=func.jsonb_set(
                            func.coalesce(StudyMessage.coach, literal({}, type_=JSONB)),
                            array(["memory_events"]),
                            literal(combined_events, type_=JSONB),
                            True,
                        )
                    )
                )
            if pinned_dirty or epoch_saved or new_events or mem_session.dirty:
                await mem_session.commit()
            if new_events:
                updated_row = await mem_session.scalar(
                    select(StudyMessage).where(StudyMessage.id == message_id)
                )
                if updated_row is not None:
                    notify_stream_fn(updated_row)
    except Exception as mem_exc:
        logging.getLogger(__name__).warning(
            "post-turn memory consolidation skipped for message %s (%s)",
            message_id,
            type(mem_exc).__name__,
        )
