"""Single outer physical safety fuse shared across an entire AI turn (streams, tools, subagents)."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import inspect
import time

CancelCheck = Callable[[], bool | Awaitable[bool]]

DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS = 90.0
DEFAULT_OUTER_MAX_ROUNDS = 30
DEFAULT_OUTER_MAX_TOOL_CALLS = 64
DEFAULT_OUTER_MAX_TOTAL_TOKENS = 256_000
DEFAULT_SUBAGENT_RESERVE_RATIO = 0.25


@dataclass(frozen=True)
class TurnFuse:
    """One outer physical safety boundary replacing stacked per-layer timers and micro-caps.

    Enforces only physical/runaway bounds:
    1. `wall_deadline`: single monotonic wall-clock deadline for the whole turn.
    2. `stream_idle_timeout`: max silent gap without any SSE delta (content/reasoning/tool).
    3. `cancel_check`: cooperative user/lease cancellation predicate.
    4. High runaway ceilings (`max_rounds`, `max_tool_calls`, `max_total_tokens`) that never
       interfere with normal multi-step reasoning, plus `subagent_reserve_ratio` reserving
       parent synthesis headroom.
    """

    wall_deadline: float
    stream_idle_timeout: float = DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS
    max_rounds: int = DEFAULT_OUTER_MAX_ROUNDS
    max_tool_calls: int = DEFAULT_OUTER_MAX_TOOL_CALLS
    max_total_tokens: int = DEFAULT_OUTER_MAX_TOTAL_TOKENS
    subagent_reserve_ratio: float = DEFAULT_SUBAGENT_RESERVE_RATIO
    cancel_check: CancelCheck | None = None

    @classmethod
    def from_timeout(
        cls,
        timeout_seconds: float,
        *,
        stream_idle_timeout: float = DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS,
        max_rounds: int = DEFAULT_OUTER_MAX_ROUNDS,
        max_tool_calls: int = DEFAULT_OUTER_MAX_TOOL_CALLS,
        max_total_tokens: int = DEFAULT_OUTER_MAX_TOTAL_TOKENS,
        subagent_reserve_ratio: float = DEFAULT_SUBAGENT_RESERVE_RATIO,
        cancel_check: CancelCheck | None = None,
    ) -> TurnFuse:
        return cls(
            wall_deadline=time.monotonic() + max(0.0, float(timeout_seconds)),
            stream_idle_timeout=max(1.0, float(stream_idle_timeout)),
            max_rounds=max(1, int(max_rounds)),
            max_tool_calls=max(1, int(max_tool_calls)),
            max_total_tokens=max(1024, int(max_total_tokens)),
            subagent_reserve_ratio=min(0.5, max(0.0, float(subagent_reserve_ratio))),
            cancel_check=cancel_check,
        )

    def remaining_wall_seconds(self, *, now: float | None = None) -> float:
        ref = time.monotonic() if now is None else float(now)
        return max(0.0, float(self.wall_deadline) - ref)

    def effective_stream_idle_timeout(self, *, now: float | None = None) -> float:
        rem = self.remaining_wall_seconds(now=now)
        if rem <= 0.0:
            return 0.0
        return min(max(0.05, float(self.stream_idle_timeout)), rem)

    async def is_cancelled(self) -> bool:
        task = asyncio.current_task()
        if task is not None and task.cancelling() > 0:
            return True
        if self.cancel_check is None:
            return False
        res = self.cancel_check()
        if inspect.isawaitable(res):
            res = await res
        return bool(res)

    async def check(self) -> tuple[str | None, float]:
        """Check cancellation and monotonic deadline before dispatching any action."""
        if await self.is_cancelled():
            return "cancelled", 0.0
        rem = float(self.wall_deadline) - time.monotonic()
        if rem <= 0.0:
            return "wall_time_exhausted", 0.0
        return None, rem

    def subagent_wall_deadline(self, *, cap_seconds: float | None = None, now: float | None = None) -> float:
        """Allocate a subagent deadline while reserving `subagent_reserve_ratio` for parent synthesis."""
        ref = time.monotonic() if now is None else float(now)
        rem = max(0.0, float(self.wall_deadline) - ref)
        usable = rem * (1.0 - self.subagent_reserve_ratio)
        if cap_seconds is not None:
            usable = min(usable, max(1.0, float(cap_seconds)))
        return ref + max(0.0, usable)

    def subagent_token_cap(self, parent_remaining_tokens: int, *, cap_tokens: int) -> int:
        """Allocate subagent token cap while reserving `subagent_reserve_ratio` for parent synthesis."""
        usable = int(max(0, int(parent_remaining_tokens)) * (1.0 - self.subagent_reserve_ratio))
        return min(usable, max(0, int(cap_tokens)))


__all__ = [
    "CancelCheck",
    "DEFAULT_OUTER_MAX_ROUNDS",
    "DEFAULT_OUTER_MAX_TOOL_CALLS",
    "DEFAULT_OUTER_MAX_TOTAL_TOKENS",
    "DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_SUBAGENT_RESERVE_RATIO",
    "TurnFuse",
]
