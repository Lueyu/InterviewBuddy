"""Hierarchical TreeBudget allocation, parallel sibling reservation, and concurrency backpressure (G3)."""
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from app.ai.harness.loop.turn_fuse import (
    DEFAULT_MAX_CONCURRENT_SUBAGENTS,
    DEFAULT_OUTER_MAX_TOTAL_TOKENS,
    DEFAULT_SUBAGENT_RESERVE_RATIO,
)

DEFAULT_MAX_CONCURRENT_CHILDREN = DEFAULT_MAX_CONCURRENT_SUBAGENTS


class SubagentBudgetError(Exception):
    """Raised when TreeBudget rejects spawning a child subagent."""

    def __init__(self, error_code: str, message: str | None = None) -> None:
        self.error_code = error_code
        super().__init__(message or error_code)


@dataclass
class TreeBudget:
    """Hierarchical outer-fuse budget shared across parent ReAct loop and parallel read-only subagents.

    Enforces ONLY outer physical invariants (no hardcoded internal round/tool-call micro-caps):
    1. `max_tokens` + `parent_reserve_ratio`: mathematically reserves parent final-synthesis headroom
       even when multiple sibling subagents fan out concurrently via `asyncio.gather`.
    2. `wall_deadline` + `parent_reserve_ratio`: reserves wall-clock time for parent synthesis.
    3. `max_concurrent_children`: physical concurrency backpressure semaphore (queues overflow
       cleanly instead of rejecting or capping how many parallel tasks the model may dispatch).
    4. `max_depth`: structural DAG invariant preventing infinite recursion.
    """

    max_tokens: int = DEFAULT_OUTER_MAX_TOTAL_TOKENS
    used_tokens: int = 0
    max_rounds: int | None = None
    used_rounds: int = 0
    max_tool_calls: int | None = None
    used_tool_calls: int = 0
    wall_deadline: float | None = None
    depth: int = 0
    max_depth: int = 1
    parent_reserve_ratio: float = DEFAULT_SUBAGENT_RESERVE_RATIO
    reserved_tokens: int = 0
    reserved_tool_calls: int = 0
    active_children: int = 0
    pending_fanout_count: int = 1
    max_concurrent_children: int = DEFAULT_MAX_CONCURRENT_CHILDREN
    _reserved_from_parent: int = field(default=0, repr=False, compare=False)
    _reserved_calls_from_parent: int = field(default=0, repr=False, compare=False)
    _settled_to_parent: bool = field(default=False, repr=False, compare=False)
    _reserve_clamped_tokens: bool = field(default=False, repr=False, compare=False)
    _reserve_clamped_wall: bool = field(default=False, repr=False, compare=False)
    _child_semaphore: asyncio.Semaphore | None = field(default=None, repr=False, compare=False)
    _child_semaphore_loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False, compare=False)

    @property
    def remaining_tokens(self) -> int:
        return max(0, int(self.max_tokens) - int(self.used_tokens))

    @property
    def synthesis_reserve_floor(self) -> int:
        reserve = min(0.5, max(0.0, float(self.parent_reserve_ratio)))
        return int(max(0, int(self.max_tokens)) * reserve)

    @property
    def available_child_tokens(self) -> int:
        """Token headroom usable by new child subagents without breaching parent synthesis reserve."""
        return max(0, int(self.max_tokens) - self.synthesis_reserve_floor - int(self.used_tokens) - int(self.reserved_tokens))

    @property
    def remaining_rounds(self) -> int | None:
        if self.max_rounds is None:
            return None
        return max(0, int(self.max_rounds) - int(self.used_rounds))

    @property
    def tool_calls_reserve_floor(self) -> int:
        if self.max_tool_calls is None:
            return 0
        reserve = min(0.5, max(0.0, float(self.parent_reserve_ratio)))
        return int(max(0, int(self.max_tool_calls)) * reserve)

    @property
    def available_child_tool_calls(self) -> int | None:
        """Tool-call headroom usable by child subagents without breaching parent synthesis reserve."""
        if self.max_tool_calls is None:
            return None
        return max(
            0,
            int(self.max_tool_calls)
            - self.tool_calls_reserve_floor
            - int(self.used_tool_calls)
            - int(self.reserved_tool_calls),
        )

    @property
    def remaining_tool_calls(self) -> int | None:
        if self.max_tool_calls is None:
            return None
        return max(0, int(self.max_tool_calls) - int(self.used_tool_calls) - int(self.reserved_tool_calls))

    @property
    def remaining_wall_seconds(self) -> float | None:
        if self.wall_deadline is None:
            return None
        return max(0.0, float(self.wall_deadline) - time.monotonic())

    def compute_child_wall_deadline(
        self,
        *,
        cap_wall_seconds: float | None = None,
        now: float | None = None,
    ) -> float | None:
        """Compute child wall deadline right as execution starts (after any semaphore queue wait)."""
        reserve = min(0.5, max(0.0, float(self.parent_reserve_ratio)))
        ref = time.monotonic() if now is None else float(now)
        if self.wall_deadline is not None:
            rem_wall = float(self.wall_deadline) - ref
            usable_wall = rem_wall * (1.0 - reserve)
            if usable_wall < 2.0:
                raise SubagentBudgetError(
                    "parent_budget_exhausted",
                    "Parent wall-clock budget has less than 2.0s usable after synthesis reserve.",
                )
            if cap_wall_seconds is not None:
                return ref + min(usable_wall, max(1.0, float(cap_wall_seconds)))
            return ref + usable_wall
        if cap_wall_seconds is not None:
            return ref + max(1.0, float(cap_wall_seconds))
        return None

    def _get_child_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._child_semaphore is None or self._child_semaphore_loop is not loop:
            self._child_semaphore = asyncio.Semaphore(max(1, int(self.max_concurrent_children)))
            self._child_semaphore_loop = loop
        return self._child_semaphore

    @asynccontextmanager
    async def acquire_child_slot(self, wait_ms_out: list[float] | None = None) -> AsyncIterator[None]:
        """Apply physical concurrency backpressure by queuing excess parallel children cleanly."""
        sem = self._get_child_semaphore()
        t_wait = time.monotonic()
        async with sem:
            if wait_ms_out is not None:
                wait_ms_out.append(round(max(0.0, (time.monotonic() - t_wait) * 1000.0), 2))
            self.active_children += 1
            try:
                yield
            finally:
                self.active_children = max(0, self.active_children - 1)


def allocate_child_budget(
    parent: TreeBudget,
    *,
    cap_tokens: int | None = None,
    cap_rounds: int | None = None,
    cap_tool_calls: int | None = None,
    cap_wall_seconds: float | None = None,
    fanout_count: int | None = None,
) -> TreeBudget:
    """Atomically reserve a bounded child TreeBudget from `parent` without arbitrary default micro-caps.

    When `fanout_count > 1` (explicit or via `parent.pending_fanout_count`), splits the wave's total
    child pool equally (`base_pool // fanout_count`, clamped to current `available_child_tokens`) so
    there is zero geometric decay and combined allocations never breach `parent.synthesis_reserve_floor`.
    """
    if parent.depth >= parent.max_depth:
        raise SubagentBudgetError(
            "subagent_max_depth_exceeded",
            f"Cannot spawn subagent at depth {parent.depth} (max_depth={parent.max_depth}).",
        )
    reserve = min(0.5, max(0.0, float(getattr(parent, "parent_reserve_ratio", DEFAULT_SUBAGENT_RESERVE_RATIO))))
    pool_tokens = parent.available_child_tokens
    if fanout_count is not None:
        effective_fanout = max(1, int(fanout_count))
        base_pool = max(0, int(parent.max_tokens) - parent.synthesis_reserve_floor - int(parent.used_tokens))
        share_tokens = max(512, base_pool // effective_fanout) if base_pool >= 512 else base_pool
        usable_tokens = min(pool_tokens, share_tokens)
    else:
        effective_fanout = max(1, int(getattr(parent, "pending_fanout_count", 1)))
        if effective_fanout > 1:
            share_tokens = max(512, pool_tokens // effective_fanout) if pool_tokens >= 512 else pool_tokens
            usable_tokens = min(pool_tokens, share_tokens)
        else:
            usable_tokens = pool_tokens

    rem_rounds = parent.remaining_rounds
    if rem_rounds is not None:
        usable_rounds: int | None = max(1, int(rem_rounds * (1.0 - reserve))) if rem_rounds >= 2 else rem_rounds
    else:
        usable_rounds = None

    avail_calls = parent.available_child_tool_calls
    if avail_calls is not None:
        if avail_calls < 1:
            usable_calls: int | None = 0
        elif fanout_count is not None and effective_fanout > 1:
            base_calls_pool = max(
                0,
                int(parent.max_tool_calls or 0) - parent.tool_calls_reserve_floor - int(parent.used_tool_calls),
            )
            share_calls = max(1, base_calls_pool // effective_fanout) if base_calls_pool >= 1 else 0
            usable_calls = min(avail_calls, share_calls)
        elif effective_fanout > 1:
            share_calls = max(1, avail_calls // effective_fanout)
            usable_calls = min(avail_calls, share_calls)
        else:
            usable_calls = avail_calls
    else:
        usable_calls = None

    if usable_tokens < 512 or (usable_calls is not None and usable_calls < 1) or (usable_rounds is not None and usable_rounds < 1):
        raise SubagentBudgetError(
            "parent_budget_exhausted",
            "Parent TreeBudget has insufficient remaining tokens, rounds, or tool calls after synthesis reserve.",
        )

    child_deadline = parent.compute_child_wall_deadline(cap_wall_seconds=cap_wall_seconds)
    child_max_tokens = min(usable_tokens, max(512, int(cap_tokens))) if cap_tokens is not None else usable_tokens
    reserve_clamped_tokens = (
        parent.synthesis_reserve_floor > 0
        and child_max_tokens == usable_tokens
        and usable_tokens < parent.remaining_tokens
    )
    reserve_clamped_wall = (
        parent.wall_deadline is not None
        and reserve > 0.0
        and (cap_wall_seconds is None or (parent.remaining_wall_seconds or 0.0) * (1.0 - reserve) < float(cap_wall_seconds))
    )
    if usable_rounds is not None and cap_rounds is not None:
        child_max_rounds: int | None = min(usable_rounds, max(1, int(cap_rounds)))
    elif cap_rounds is not None:
        child_max_rounds = max(1, int(cap_rounds))
    else:
        child_max_rounds = usable_rounds

    if usable_calls is not None and cap_tool_calls is not None:
        child_max_calls: int | None = min(usable_calls, max(1, int(cap_tool_calls)))
    elif cap_tool_calls is not None:
        child_max_calls = max(1, int(cap_tool_calls))
    else:
        child_max_calls = usable_calls

    parent.reserved_tokens += child_max_tokens
    reserved_calls = int(child_max_calls) if (parent.max_tool_calls is not None and child_max_calls is not None) else 0
    parent.reserved_tool_calls += reserved_calls
    if fanout_count is None and parent.pending_fanout_count > 1:
        parent.pending_fanout_count = max(1, parent.pending_fanout_count - 1)

    return TreeBudget(
        max_tokens=child_max_tokens,
        used_tokens=0,
        max_rounds=child_max_rounds,
        used_rounds=0,
        max_tool_calls=child_max_calls,
        used_tool_calls=0,
        wall_deadline=child_deadline,
        depth=parent.depth + 1,
        max_depth=parent.max_depth,
        parent_reserve_ratio=reserve,
        max_concurrent_children=parent.max_concurrent_children,
        _reserved_from_parent=child_max_tokens,
        _reserved_calls_from_parent=reserved_calls,
        _reserve_clamped_tokens=reserve_clamped_tokens,
        _reserve_clamped_wall=reserve_clamped_wall,
    )


def deduct_from_parent(parent: TreeBudget, child: TreeBudget) -> None:
    """Atomically release `child` reservation and charge actual usage back onto `parent` (idempotent)."""
    if child._settled_to_parent:
        return
    child._settled_to_parent = True
    if child._reserved_from_parent > 0:
        parent.reserved_tokens = max(0, int(parent.reserved_tokens) - int(child._reserved_from_parent))
    if child._reserved_calls_from_parent > 0:
        parent.reserved_tool_calls = max(0, int(parent.reserved_tool_calls) - int(child._reserved_calls_from_parent))
    clamped_tokens = min(max(0, int(child.used_tokens)), max(0, int(child.max_tokens)))
    clamped_calls = max(0, int(child.used_tool_calls))
    if child.max_tool_calls is not None:
        clamped_calls = min(clamped_calls, max(0, int(child.max_tool_calls)))
    parent.used_tokens = min(int(parent.max_tokens), int(parent.used_tokens) + clamped_tokens)
    if parent.max_tool_calls is not None:
        parent.used_tool_calls = min(int(parent.max_tool_calls), int(parent.used_tool_calls) + clamped_calls)
    else:
        parent.used_tool_calls = int(parent.used_tool_calls) + clamped_calls


_ACTIVE_TREE_BUDGET: ContextVar[TreeBudget | None] = ContextVar("cp_active_tree_budget", default=None)


@contextmanager
def use_tree_budget(budget: TreeBudget) -> Iterator[TreeBudget]:
    token = _ACTIVE_TREE_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _ACTIVE_TREE_BUDGET.reset(token)


def get_active_tree_budget() -> TreeBudget | None:
    return _ACTIVE_TREE_BUDGET.get()
