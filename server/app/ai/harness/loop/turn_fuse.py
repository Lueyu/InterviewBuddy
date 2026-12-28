"""Single outer physical safety fuse shared across an entire AI turn (streams, tools, subagents)."""
from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

CancelCheck = Callable[[], bool | Awaitable[bool]]

DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS = 90.0
# Outer physical fuses ONLY: no arbitrary round or tool-call magic numbers by default.
# Explicit numeric caps may still be passed by callers/tests/experiments when needed.
DEFAULT_OUTER_MAX_ROUNDS: int | None = None
DEFAULT_OUTER_MAX_TOOL_CALLS: int | None = None
# Incremental cache-deduplicated outer token ceiling (shared by TurnFuse, TreeBudget, ReAct).
DEFAULT_OUTER_MAX_TOTAL_TOKENS = 600_000
DEFAULT_CONTEXT_WINDOW_TOKEN_MULTIPLIER = 4
DEFAULT_MAX_SCALED_OUTER_TOKENS = 2_000_000
DEFAULT_SUBAGENT_RESERVE_RATIO = 0.25
DEFAULT_MAX_CONCURRENT_SUBAGENTS = 3


@dataclass(frozen=True)
class TurnFuse:
    """One outer physical safety boundary replacing stacked per-layer timers and magic micro-caps.

    Enforces only physical/runaway bounds:
    1. `wall_deadline`: single monotonic wall-clock deadline for the whole turn.
    2. `stream_idle_timeout`: max silent gap without any SSE delta (content/reasoning/tool).
    3. `cancel_check`: cooperative user/lease cancellation predicate.
    4. `max_total_tokens`: outer physical token/cost fuse; `max_rounds` & `max_tool_calls`
       default to `None` (unconstrained beyond wall time, tokens, and zero-progress detection).
    5. `subagent_reserve_ratio` & `max_concurrent_subagents`: anti-starvation synthesis reserve
       and physical concurrency backpressure semaphore for parallel subagents.
    """

    wall_deadline: float
    stream_idle_timeout: float = DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS
    max_rounds: int | None = DEFAULT_OUTER_MAX_ROUNDS
    max_tool_calls: int | None = DEFAULT_OUTER_MAX_TOOL_CALLS
    max_total_tokens: int = DEFAULT_OUTER_MAX_TOTAL_TOKENS
    subagent_reserve_ratio: float = DEFAULT_SUBAGENT_RESERVE_RATIO
    max_concurrent_subagents: int = DEFAULT_MAX_CONCURRENT_SUBAGENTS
    cancel_check: CancelCheck | None = None

    @classmethod
    def from_timeout(
        cls,
        timeout_seconds: float,
        *,
        stream_idle_timeout: float = DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS,
        max_rounds: int | None = DEFAULT_OUTER_MAX_ROUNDS,
        max_tool_calls: int | None = DEFAULT_OUTER_MAX_TOOL_CALLS,
        max_total_tokens: int = DEFAULT_OUTER_MAX_TOTAL_TOKENS,
        subagent_reserve_ratio: float = DEFAULT_SUBAGENT_RESERVE_RATIO,
        max_concurrent_subagents: int = DEFAULT_MAX_CONCURRENT_SUBAGENTS,
        cancel_check: CancelCheck | None = None,
    ) -> TurnFuse:
        return cls(
            wall_deadline=time.monotonic() + max(0.0, float(timeout_seconds)),
            stream_idle_timeout=max(1.0, float(stream_idle_timeout)),
            max_rounds=max(1, int(max_rounds)) if max_rounds is not None else None,
            max_tool_calls=max(1, int(max_tool_calls)) if max_tool_calls is not None else None,
            max_total_tokens=max(1024, int(max_total_tokens)),
            subagent_reserve_ratio=min(0.5, max(0.0, float(subagent_reserve_ratio))),
            max_concurrent_subagents=max(1, int(max_concurrent_subagents)),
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

    def subagent_token_cap(self, parent_remaining_tokens: int, *, cap_tokens: int | None = None) -> int:
        """Allocate subagent token headroom while reserving `subagent_reserve_ratio` for parent synthesis."""
        usable = int(max(0, int(parent_remaining_tokens)) * (1.0 - self.subagent_reserve_ratio))
        if cap_tokens is not None:
            return min(usable, max(0, int(cap_tokens)))
        return usable

    def effective_max_total_tokens(self, context_window: int | None = None) -> int:
        """Scale the outer incremental token fuse with model context window while respecting explicit lower caps."""
        base = max(1024, int(self.max_total_tokens))
        if isinstance(context_window, int) and not isinstance(context_window, bool) and context_window > 0:
            if base >= DEFAULT_OUTER_MAX_TOTAL_TOKENS:
                scaled = min(
                    DEFAULT_MAX_SCALED_OUTER_TOKENS,
                    int(context_window) * DEFAULT_CONTEXT_WINDOW_TOKEN_MULTIPLIER,
                )
                return max(base, scaled)
            return max(base, min(DEFAULT_MAX_SCALED_OUTER_TOKENS, int(context_window)))
        return base


__all__ = [
    "CancelCheck",
    "DEFAULT_CONTEXT_WINDOW_TOKEN_MULTIPLIER",
    "DEFAULT_MAX_CONCURRENT_SUBAGENTS",
    "DEFAULT_MAX_SCALED_OUTER_TOKENS",
    "DEFAULT_OUTER_MAX_ROUNDS",
    "DEFAULT_OUTER_MAX_TOOL_CALLS",
    "DEFAULT_OUTER_MAX_TOTAL_TOKENS",
    "DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_SUBAGENT_RESERVE_RATIO",
    "TurnFuse",
]
