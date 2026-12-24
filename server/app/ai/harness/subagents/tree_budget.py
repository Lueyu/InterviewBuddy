"""Hierarchical TreeBudget allocation & atomic parent deduction for read-only subagents (R3)."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import time


class SubagentBudgetError(Exception):
    """Raised when TreeBudget rejects spawning a child subagent."""

    def __init__(self, error_code: str, message: str | None = None) -> None:
        self.error_code = error_code
        super().__init__(message or error_code)


@dataclass
class TreeBudget:
    """Hierarchical resource budget shared across parent ReAct loop and read-only subagent."""

    max_tokens: int = 256_000
    used_tokens: int = 0
    max_rounds: int = 30
    used_rounds: int = 0
    max_tool_calls: int = 64
    used_tool_calls: int = 0
    wall_deadline: float | None = None
    depth: int = 0
    max_depth: int = 1
    parent_reserve_ratio: float = 0.25

    @property
    def remaining_tokens(self) -> int:
        return max(0, int(self.max_tokens) - int(self.used_tokens))

    @property
    def remaining_rounds(self) -> int:
        return max(0, int(self.max_rounds) - int(self.used_rounds))

    @property
    def remaining_tool_calls(self) -> int:
        return max(0, int(self.max_tool_calls) - int(self.used_tool_calls))

    @property
    def remaining_wall_seconds(self) -> float | None:
        if self.wall_deadline is None:
            return None
        return max(0.0, float(self.wall_deadline) - time.monotonic())


def allocate_child_budget(
    parent: TreeBudget,
    *,
    cap_tokens: int = 48_000,
    cap_rounds: int = 12,
    cap_tool_calls: int = 24,
    cap_wall_seconds: float = 90.0,
) -> TreeBudget:
    """Allocate a bounded child TreeBudget while reserving 25% of parent budget for synthesis."""
    if parent.depth >= parent.max_depth:
        raise SubagentBudgetError(
            "subagent_max_depth_exceeded",
            f"Cannot spawn subagent at depth {parent.depth} (max_depth={parent.max_depth}).",
        )
    reserve = min(0.5, max(0.0, float(getattr(parent, "parent_reserve_ratio", 0.25))))
    usable_tokens = int(parent.remaining_tokens * (1.0 - reserve))
    usable_rounds = max(1, int(parent.remaining_rounds * (1.0 - reserve))) if parent.remaining_rounds >= 2 else parent.remaining_rounds
    usable_calls = max(1, int(parent.remaining_tool_calls * (1.0 - reserve))) if parent.remaining_tool_calls >= 2 else parent.remaining_tool_calls
    if usable_tokens < 512 or usable_calls < 1 or usable_rounds < 1:
        raise SubagentBudgetError(
            "parent_budget_exhausted",
            "Parent TreeBudget has insufficient remaining tokens, rounds, or tool calls after synthesis reserve.",
        )

    now = time.monotonic()
    if parent.wall_deadline is not None:
        rem_wall = parent.wall_deadline - now
        usable_wall = rem_wall * (1.0 - reserve)
        if usable_wall < 2.0:
            raise SubagentBudgetError(
                "parent_budget_exhausted",
                "Parent wall-clock budget has less than 2.0s usable after synthesis reserve.",
            )
        child_deadline = now + min(usable_wall, max(1.0, float(cap_wall_seconds)))
    else:
        child_deadline = now + max(1.0, float(cap_wall_seconds))

    return TreeBudget(
        max_tokens=min(usable_tokens, max(512, int(cap_tokens))),
        used_tokens=0,
        max_rounds=min(usable_rounds, max(1, int(cap_rounds))),
        used_rounds=0,
        max_tool_calls=min(usable_calls, max(1, int(cap_tool_calls))),
        used_tool_calls=0,
        wall_deadline=child_deadline,
        depth=parent.depth + 1,
        max_depth=parent.max_depth,
        parent_reserve_ratio=reserve,
    )


def deduct_from_parent(parent: TreeBudget, child: TreeBudget) -> None:
    """Atomically charge `child` actual usage (clamped to allocation) back onto `parent`."""
    clamped_tokens = min(max(0, int(child.used_tokens)), max(0, int(child.max_tokens)))
    clamped_calls = min(max(0, int(child.used_tool_calls)), max(0, int(child.max_tool_calls)))
    parent.used_tokens = min(int(parent.max_tokens), int(parent.used_tokens) + clamped_tokens)
    parent.used_tool_calls = min(int(parent.max_tool_calls), int(parent.used_tool_calls) + clamped_calls)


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
