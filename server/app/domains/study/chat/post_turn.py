"""Study Chat 回答后记忆生命周期薄兼容转发壳（逻辑已迁入 `app.ai.memory.post_turn`）。"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.ai.memory.post_turn import (
    _extract_prefix_pin_patch,
    _has_dirty_prefix_pins,
    persist_session_prefix_pins_via_port,
    run_post_turn_memory_lifecycle,
)
from app.domains.study.chat.ports import StudySessionMemoryStore, apply_prefix_pins_to_session
from app.domains.study.chat.ports import resolve_fast_post_turn_cfg as _resolve_fast_post_turn_cfg

__all__ = ["_apply_prefix_pins", "_extract_prefix_pin_patch", "_has_dirty_prefix_pins", "_resolve_fast_post_turn_cfg", "persist_session_prefix_pins", "run_post_turn_memory_consolidation"]


async def _apply_prefix_pins(session: Any, turn: dict[str, Any]) -> None:
    pins = _extract_prefix_pin_patch(turn)
    if pins:
        await apply_prefix_pins_to_session(session, session_id=int(turn["row"].id), pins=pins)


async def persist_session_prefix_pins(pkg: Any, turn: dict[str, Any]) -> None:
    """Persist session-level byte-stable prompt/toolset pins cleanly when post-turn hook is skipped."""
    await persist_session_prefix_pins_via_port(StudySessionMemoryStore(pkg), turn)


async def run_post_turn_memory_consolidation(
    *, pkg: Any, message_id: int, turn: dict[str, Any], coach: dict[str, Any], notify_stream_fn: Callable[[Any], None],
) -> None:
    """Persist prefix pins, async Epoch compaction checkpoint, and autonomous memories post-turn."""
    await run_post_turn_memory_lifecycle(
        StudySessionMemoryStore(pkg, notify_stream_fn=notify_stream_fn),
        turn=turn, message_id=message_id, assistant_text=turn.get("final_content") or "", coach=coach,
        resolve_fast_llm_cfg=lambda: _resolve_fast_post_turn_cfg(pkg, turn, coach),
        adapter_factory=lambda: pkg.AgentAdapter(),
    )
