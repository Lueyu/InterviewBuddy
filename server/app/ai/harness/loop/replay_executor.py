"""Frozen tool executor for deterministic trajectory replay and Step-K fork (R1)."""
from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.harness.loop.react_helpers import BoundedReActBudget, ReActStepRecord, execute_single_agent_tool
from app.ai.harness.tools import AgentToolContext, AgentToolSpec
from app.ai.llm.adapter.replay_transport import ToolReplayPolicy, _extract_step_dict, canonical_json


class FrozenToolExecutor:
    """Replays recorded tool observations without side effects during trajectory replay/fork."""

    def __init__(
        self,
        steps: Sequence[Any],
        *,
        policy: ToolReplayPolicy = "frozen_only",
        step_index_offset: int = 0,
    ) -> None:
        self.policy: ToolReplayPolicy = policy
        self.step_index_offset = int(step_index_offset)
        self._by_step_tc_id: dict[tuple[int, str], deque[tuple[str, dict[str, Any]]]] = defaultdict(deque)
        self._by_step_sig: dict[tuple[int, str, str], deque[dict[str, Any]]] = defaultdict(deque)
        self._by_sig: dict[tuple[str, str], deque[dict[str, Any]]] = defaultdict(deque)
        self._consumed_cache: dict[tuple[int, str, str], dict[str, Any]] = {}

        for raw_step in steps:
            st = _extract_step_dict(raw_step)
            step_idx = st["step_index"]
            args_by_tc_id: dict[str, str] = {}
            for tc in st.get("tool_calls") or []:
                if isinstance(tc, Mapping):
                    tc_id = str(tc.get("id") or "").strip()
                    fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
                    raw_args = tc.get("arguments") if "arguments" in tc else fn.get("arguments", "")
                    if tc_id:
                        args_by_tc_id[tc_id] = canonical_json(raw_args)
            for obs in st.get("tool_observations") or []:
                if not isinstance(obs, Mapping):
                    continue
                obs_copy = dict(obs)
                obs_tc_id = str(obs_copy.get("tool_call_id") or "").strip()
                obs_name = str(obs_copy.get("tool_name") or "").strip()
                canon_args = args_by_tc_id.get(obs_tc_id, "")
                if obs_tc_id:
                    self._by_step_tc_id[(step_idx, obs_tc_id)].append((canon_args, obs_copy))
                if obs_name:
                    self._by_step_sig[(step_idx, obs_name, canon_args)].append(obs_copy)
                    self._by_sig[(obs_name, canon_args)].append(obs_copy)

    def _lookup_frozen(self, *, step_index: int, tc_id: str, tc_name: str, canon_args: str) -> dict[str, Any] | None:
        tc_queue = self._by_step_tc_id.get((step_index, tc_id))
        if tc_queue:
            rec_args, rec_obs = tc_queue[0]
            if rec_obs.get("tool_name") == tc_name and (not rec_args or rec_args == canon_args):
                tc_queue.popleft()
                return rec_obs
        step_sig_queue = self._by_step_sig.get((step_index, tc_name, canon_args))
        if step_sig_queue:
            obs = step_sig_queue.popleft()
            self._consumed_cache[(step_index, tc_name, canon_args)] = obs
            return obs
        global_queue = self._by_sig.get((tc_name, canon_args))
        if global_queue:
            obs = global_queue.popleft()
            self._consumed_cache[(-1, tc_name, canon_args)] = obs
            return obs
        return self._consumed_cache.get((step_index, tc_name, canon_args)) or self._consumed_cache.get((-1, tc_name, canon_args))

    async def execute_tool(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        ctx: AgentToolContext,
        *,
        tc_id: str,
        tc_name: str,
        tc_arguments: str | Mapping[str, Any],
        round_no: int,
        registry: Mapping[str, AgentToolSpec],
        budget: BoundedReActBudget,
    ) -> tuple[dict[str, Any], ReActStepRecord, dict[str, Any] | None]:
        step_index = self.step_index_offset + max(0, int(round_no) - 1)
        canon_args = canonical_json(tc_arguments)
        arg_preview = (
            tc_arguments[:180]
            if isinstance(tc_arguments, str)
            else json.dumps(dict(tc_arguments), ensure_ascii=False)[:180]
        )

        frozen = self._lookup_frozen(step_index=step_index, tc_id=tc_id, tc_name=tc_name, canon_args=canon_args)
        if frozen is not None:
            raw_content = frozen.get("content")
            wire_content = raw_content if isinstance(raw_content, str) else json.dumps(raw_content, ensure_ascii=False)
            spec = registry.get(tc_name)
            side_effect = str(frozen.get("side_effect_level") or (spec.side_effect_level if spec is not None else "READ_ONLY"))
            error_code = str(frozen["error_code"]) if frozen.get("error_code") else None
            return (
                {"role": "tool", "tool_call_id": tc_id, "content": wire_content},
                ReActStepRecord(
                    round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level=side_effect,
                    status=str(frozen.get("status") or "ok"), elapsed_ms=0.0,
                    truncated=bool(frozen.get("truncated", False)), error_code=error_code, arguments_preview=arg_preview,
                ),
                None,
            )

        if self.policy == "frozen_or_readonly":
            spec = registry.get(tc_name)
            if spec is not None and spec.side_effect_level == "READ_ONLY":
                return await execute_single_agent_tool(
                    session_factory, ctx, tc_id=tc_id, tc_name=tc_name,
                    tc_arguments=tc_arguments, round_no=round_no, registry=registry, budget=budget,
                )
            if spec is not None and spec.side_effect_level != "READ_ONLY":
                blocked_obs = {
                    "ok": False, "status": "error", "error_code": "frozen_replay_write_blocked",
                    "tool": tc_name, "side_effect_level": spec.side_effect_level,
                    "recovery_hint": "Write tools are blocked during trajectory replay; synthesize from read-only evidence.",
                }
                return (
                    {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(blocked_obs, ensure_ascii=False)},
                    ReActStepRecord(
                        round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level=spec.side_effect_level,
                        status="error", elapsed_ms=0.0, error_code="frozen_replay_write_blocked", arguments_preview=arg_preview,
                    ),
                    None,
                )

        miss_obs = {
            "ok": False, "status": "error", "error_code": "frozen_replay_tool_miss", "tool": tc_name,
            "recovery_hint": "No frozen tool observation matches this tool and arguments; answer using available evidence or recorded tool calls.",
        }
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(miss_obs, ensure_ascii=False)},
            ReActStepRecord(
                round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="FROZEN_MISS",
                status="error", elapsed_ms=0.0, error_code="frozen_replay_tool_miss", arguments_preview=arg_preview,
            ),
            None,
        )


__all__ = ["FrozenToolExecutor"]
