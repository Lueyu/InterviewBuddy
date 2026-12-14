"""Post-turn autonomous memory consolidation hook for completed study chat turns."""
from __future__ import annotations

import logging
from typing import Any, Callable

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, array

from app.ai.llm.billing import BillingScope
from app.ai.memory.long_term import consolidate_turn_memories
from app.ai.memory.long_term.conflict import classify_memory_turn_intent
from app.models.study_chat import StudyMessage, StudySession


async def _apply_prefix_pins(session: Any, turn: dict[str, Any]) -> None:
    if (
        turn.get("authored_agent_md_to_pin") is None
        and turn.get("pinned_profile_card_to_save") is None
        and turn.get("toolset_pins_to_save") is None
        and turn.get("pinned_prompt_action_to_save") is None
        and turn.get("pinned_pack_id_to_save") is None
        and turn.get("auto_retake_cards_count_next") is None
    ):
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
    if turn.get("toolset_pins_to_save") is not None:
        p_flags, p_fp = turn["toolset_pins_to_save"]
        pin_expr = func.jsonb_set(pin_expr, array(["toolset_pinned_flags"]), literal(p_flags, type_=JSONB), True)
        pin_expr = func.jsonb_set(pin_expr, array(["toolset_fingerprint"]), literal(p_fp, type_=JSONB), True)
    if turn.get("auto_retake_cards_count_next") is not None:
        pin_expr = func.jsonb_set(pin_expr, array(["auto_retake_cards_count"]), literal(int(turn["auto_retake_cards_count_next"]), type_=JSONB), True)
    await session.execute(update(StudySession).where(StudySession.id == turn["row"].id).values(context=pin_expr))


async def persist_session_prefix_pins(pkg: Any, turn: dict[str, Any]) -> None:
    """Persist session-level byte-stable prompt/toolset pins cleanly when post-turn hook is skipped."""
    if (
        turn.get("authored_agent_md_to_pin") is None
        and turn.get("pinned_profile_card_to_save") is None
        and turn.get("toolset_pins_to_save") is None
        and turn.get("pinned_prompt_action_to_save") is None
        and turn.get("pinned_pack_id_to_save") is None
        and turn.get("auto_retake_cards_count_next") is None
    ):
        return
    try:
        async with pkg.SessionLocal() as pin_session:
            await _apply_prefix_pins(pin_session, turn)
            await pin_session.commit()
    except Exception as pin_exc:
        logging.getLogger(__name__).debug("session prefix pin persistence skipped (%s)", type(pin_exc).__name__)


async def run_post_turn_memory_consolidation(
    *,
    pkg: Any,
    message_id: int,
    turn: dict[str, Any],
    coach: dict[str, Any],
    notify_stream_fn: Callable[[Any], None],
) -> None:
    """Persist post-turn autonomous memories and broadcast SSE memory_events."""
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
        pinned_dirty = (
            turn.get("authored_agent_md_to_pin") is not None
            or turn.get("pinned_profile_card_to_save") is not None
            or turn.get("toolset_pins_to_save") is not None
            or turn.get("pinned_prompt_action_to_save") is not None
            or turn.get("pinned_pack_id_to_save") is not None
            or turn.get("auto_retake_cards_count_next") is not None
        )
        raw_user_text = (user_msg.content or "").strip()
        turn_intent = classify_memory_turn_intent(raw_user_text)
        needs_memory_consolidation = turn_intent != "none"
        if not needs_memory_consolidation and not pinned_dirty:
            return

        consolidator_cfg = None
        is_owner_ws = bool(turn.get("is_owner_ws", True))
        if needs_memory_consolidation:
            try:
                from app.ai.llm.model_registry import resolve_effective_llm_config

                ws_id = getattr(turn["row"], "workspace_id", None)
                override_mid = coach.get("model_id") or (getattr(turn["row"], "context", None) or {}).get("active_model_id")
                resolved = await resolve_effective_llm_config(
                    ws_id, slot="fast", override_model_id=override_mid, is_owner=is_owner_ws
                )
                if isinstance(resolved, dict) and resolved.get("api_key") and resolved.get("model"):
                    consolidator_cfg = {
                        **resolved,
                        "thinking": "disabled",
                        "thinking_mode": "disabled",
                        "enable_thinking": False,
                    }
            except Exception:
                consolidator_cfg = None
            if consolidator_cfg is None and is_owner_ws:
                try:
                    base_cfg = await pkg.get_llm_config()
                    if isinstance(base_cfg, dict) and base_cfg.get("api_key") and base_cfg.get("model"):
                        consolidator_cfg = {
                            **base_cfg,
                            "thinking": "disabled",
                            "thinking_mode": "disabled",
                            "enable_thinking": False,
                        }
                except Exception:
                    consolidator_cfg = None
        if consolidator_cfg is None and not pinned_dirty:
            return
        scope_mem_billing = (
            BillingScope(turn["row"].workspace_id, "memory:consolidate")
            if consolidator_cfg
            else None
        )
        async with pkg.SessionLocal() as mem_session:
            if pinned_dirty:
                await _apply_prefix_pins(mem_session, turn)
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
            if pinned_dirty or new_events or mem_session.dirty:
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
