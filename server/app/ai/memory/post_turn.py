"""回答后异步记忆生命周期编排（Zero-ORM）：前缀钉选持久化、Epoch 检查点压缩与长期记忆沉淀。"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from app.ai.memory.ports import SessionMemoryStorePort

_COMPACTION_SEMAPHORE = asyncio.Semaphore(2)
_POST_TURN_COMPACTION_SEMAPHORE = _COMPACTION_SEMAPHORE

_TURN_PIN_KEY_MAP: tuple[tuple[str, str], ...] = (
    ("authored_agent_md_to_pin", "authored_agent_md"),
    ("pinned_profile_card_to_save", "pinned_profile_card"),
    ("pinned_prompt_action_to_save", "pinned_prompt_action"),
    ("pinned_pack_id_to_save", "pinned_pack_id"),
    ("pinned_pack_system_prompt_to_save", "pinned_pack_system_prompt"),
    ("pinned_pack_overlay_sha_to_save", "pinned_pack_overlay_sha"),
    ("pinned_core_memories_to_save", "pinned_core_memories"),
    ("pinned_skill_index_to_save", "pinned_skill_index"),
    ("last_four_zone_fp_to_save", "last_four_zone_fp"),
)
_SESSION_CONTEXT_PIN_KEYS: tuple[str, ...] = (
    "authored_agent_md", "pinned_profile_card", "pinned_prompt_action", "pinned_pack_id",
    "pinned_pack_system_prompt", "pinned_pack_overlay_sha",
    "pinned_core_memories", "pinned_skill_index", "toolset_pinned_flags",
    "toolset_fingerprint", "auto_retake_cards_count", "last_four_zone_fp",
)


def _extract_prefix_pin_patch(turn: dict[str, Any]) -> dict[str, Any]:
    pins: dict[str, Any] = {
        ctx_key: turn[turn_key]
        for turn_key, ctx_key in _TURN_PIN_KEY_MAP
        if turn.get(turn_key) is not None
    }
    if turn.get("toolset_pins_to_save") is not None:
        p_flags, p_fp = turn["toolset_pins_to_save"]
        pins["toolset_pinned_flags"] = p_flags
        pins["toolset_fingerprint"] = p_fp
    if turn.get("auto_retake_cards_count_next") is not None:
        pins["auto_retake_cards_count"] = int(turn["auto_retake_cards_count_next"])
    sess_ctx = turn.get("session_context")
    if isinstance(sess_ctx, dict) and sess_ctx.get("_prefix_pins_dirty"):
        for ctx_key in _SESSION_CONTEXT_PIN_KEYS:
            if ctx_key not in pins and sess_ctx.get(ctx_key) is not None:
                pins[ctx_key] = sess_ctx[ctx_key]
    return pins


def _clear_dirty_prefix_pins(turn: dict[str, Any]) -> None:
    sess_ctx = turn.get("session_context")
    if isinstance(sess_ctx, dict) and sess_ctx.get("_prefix_pins_dirty"):
        sess_ctx["_prefix_pins_dirty"] = False


async def persist_session_prefix_pins_via_port(store: SessionMemoryStorePort, turn: dict[str, Any]) -> None:
    """Persist session-level byte-stable prompt/toolset pins cleanly via port."""
    pins = _extract_prefix_pin_patch(turn)
    if not pins:
        return
    row = turn.get("row")
    session_id = getattr(row, "id", None) if row is not None else turn.get("session_id")
    if session_id is None:
        return
    try:
        await store.persist_prefix_pins(session_id=int(session_id), pins=pins)
        _clear_dirty_prefix_pins(turn)
    except Exception as pin_exc:
        logging.getLogger(__name__).debug("session prefix pin persistence skipped (%s)", type(pin_exc).__name__)


def _build_completed_branch_turns(
    turn: dict[str, Any], message_id: int, assistant_text: str | None = None,
) -> tuple[list[dict[str, Any]], set[int]]:
    raw_turns = [{"id": m.id, "speaker": m.role, "text": m.content} for m in reversed(turn.get("history") or [])]
    final_text = str((assistant_text if assistant_text is not None else turn.get("final_content")) or "").strip()
    if final_text and not any(t.get("id") == message_id for t in raw_turns):
        raw_turns.append({"id": int(message_id), "speaker": "assistant", "text": final_text})
    ancestors = {int(t["id"]) for t in raw_turns if isinstance(t.get("id"), int)}
    return raw_turns, ancestors


async def run_async_epoch_compaction_via_port(
    store: SessionMemoryStorePort,
    *,
    turn: dict[str, Any],
    message_id: int,
    assistant_text: str | None = None,
    llm_cfg: dict[str, Any] | None,
    adapter: Any,
    raw_turns: list[dict[str, Any]] | None = None,
    ancestor_ids: set[int] | None = None,
) -> bool:
    """Execute bounded single-call post-turn Epoch compaction and monotonic checkpoint writeback via port."""
    if raw_turns is None or ancestor_ids is None:
        raw_turns, ancestor_ids = _build_completed_branch_turns(turn, message_id, assistant_text)
    if llm_cfg is None or len(raw_turns) < 6:
        return False
    row = turn["row"]
    sess_id, ws_id = int(row.id), getattr(row, "workspace_id", None)
    ctx_snapshot = dict(getattr(row, "context", None) or {})
    from app.ai.llm.billing import BillingScope
    from app.ai.memory.short_term import compact_session_memory_epoch_v2, merge_session_checkpoint

    async with _COMPACTION_SEMAPHORE:
        facts, summary, tel = await compact_session_memory_epoch_v2(
            raw_turns, context=ctx_snapshot, adapter=adapter, llm_config=llm_cfg,
            billing_scope=BillingScope(ws_id, f"study_chat:epoch_compact:{sess_id}:{message_id}"),
            context_capacity=llm_cfg.get("context_limit"), ancestor_ids=ancestor_ids,
        )
    if not tel.get("epoch_compacted") or summary is None:
        return False
    latest_ctx = await store.load_session_context(session_id=sess_id)
    merged = merge_session_checkpoint(
        latest_ctx or {}, covered_until_message_id=int(summary["covered_until_message_id"]),
        pinned_facts=facts, rolling_summary=summary, branch_ancestor_ids=ancestor_ids,
    )
    await store.save_epoch_checkpoint(session_id=sess_id, merged_context=merged)
    return True


def _build_effective_user_text(turn: dict[str, Any], raw_content: str) -> str:
    grill_ctx = turn.get("grill_state") if isinstance(turn.get("grill_state"), dict) else None
    if grill_ctx and grill_ctx.get("active"):
        stage_idx = int(grill_ctx.get("current_stage_index") or 0)
        stages = grill_ctx.get("stages") or []
        stage_label = stages[stage_idx].get("label_zh") if 0 <= stage_idx < len(stages) else ""
        return (
            f"[Grill 场景 | 对象={grill_ctx.get('target')} | 阶段={stage_label} | 卡壳={bool(grill_ctx.get('stalled_this_turn'))}]\n"
            f"{raw_content}"
        )
    return raw_content


async def run_post_turn_memory_lifecycle(
    store: SessionMemoryStorePort,
    *,
    turn: dict[str, Any],
    message_id: int,
    assistant_text: str,
    coach: dict[str, Any],
    resolve_fast_llm_cfg: Callable[[], Awaitable[dict[str, Any] | None]],
    adapter_factory: Callable[[], Any],
) -> None:
    """Persist prefix pins, async Epoch compaction checkpoint, and long-term memories post-turn via port."""
    try:
        from app.ai.memory.long_term.conflict import classify_memory_turn_intent
        from app.ai.memory.short_term import should_trigger_epoch_compaction

        user_msg = turn["history"][0]
        existing_events = list(coach.get("memory_events") or [])
        raw_user_text = (user_msg.content or "").strip()
        effective_user_text = _build_effective_user_text(turn, user_msg.content)

        pins_patch = _extract_prefix_pin_patch(turn)
        pinned_dirty = bool(pins_patch)
        needs_memory_consolidation = classify_memory_turn_intent(raw_user_text) != "none"
        raw_turns, ancestor_ids = _build_completed_branch_turns(turn, message_id, assistant_text)
        needs_epoch_compaction, _, _, _ = should_trigger_epoch_compaction(
            raw_turns, context=getattr(turn["row"], "context", None) or {}, ancestor_ids=ancestor_ids,
        )
        if not needs_memory_consolidation and not needs_epoch_compaction and not pinned_dirty:
            return

        consolidator_cfg = await resolve_fast_llm_cfg() if (needs_memory_consolidation or needs_epoch_compaction) else None
        if consolidator_cfg is None and not pinned_dirty:
            return

        row = turn["row"]
        sess_id, ws_id = int(row.id), getattr(row, "workspace_id", None)
        if pinned_dirty:
            await store.persist_prefix_pins(session_id=sess_id, pins=pins_patch)
            _clear_dirty_prefix_pins(turn)
        if needs_epoch_compaction and consolidator_cfg is not None:
            await run_async_epoch_compaction_via_port(
                store, turn=turn, message_id=message_id, assistant_text=assistant_text,
                llm_cfg=consolidator_cfg, adapter=adapter_factory(),
                raw_turns=raw_turns, ancestor_ids=ancestor_ids,
            )
        new_events = (
            await store.run_long_term_consolidation(
                turn={**turn, "_effective_user_text": effective_user_text},
                message_id=message_id, assistant_text=assistant_text, llm_cfg=consolidator_cfg,
            )
            if (needs_memory_consolidation and consolidator_cfg is not None)
            else []
        )
        if new_events:
            combined_events = [*existing_events, *new_events]
            coach["memory_events"] = combined_events
            await store.persist_memory_writes(
                message_id=message_id, memory_writes=combined_events,
                session_id=sess_id, workspace_id=str(ws_id or ""), user_id=getattr(user_msg, "id", None),
            )
    except Exception as mem_exc:
        logging.getLogger(__name__).warning(
            "post-turn memory consolidation skipped for message %s (%s)", message_id, type(mem_exc).__name__,
        )


__all__ = [
    "persist_session_prefix_pins_via_port",
    "run_async_epoch_compaction_via_port",
    "run_post_turn_memory_lifecycle",
]
