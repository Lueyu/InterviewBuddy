"""Side-question sub-thread prompt directive & lightweight read-only toolset contract (Zero-ORM)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SIDE_QUESTION_TOOL_ORDER: tuple[str, ...] = (
    "query_resources",
    "get_resource",
    "search_knowledge",
    "render_visual",
)


def is_side_question_context(ctx: Mapping[str, Any] | None) -> bool:
    """Return True when a StudySession context represents an isolated side-question child thread."""
    if not isinstance(ctx, Mapping):
        return False
    sq = ctx.get("side_question")
    return isinstance(sq, Mapping) and bool(sq.get("parent_session_id") or sq.get("quoted_text"))


def build_side_question_directive(side_ctx: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Build dynamic Z4 turn directive for a focused, isolated side-question child thread."""
    if not isinstance(side_ctx, Mapping):
        return None
    quoted = str(side_ctx.get("quoted_text") or "").strip()[:1200]
    raw_snap = side_ctx.get("parent_context_snapshot")
    snapshot: list[dict[str, Any]] = []
    if isinstance(raw_snap, list):
        for entry in raw_snap[:6]:
            if not isinstance(entry, Mapping):
                continue
            excerpt = str(entry.get("excerpt") or "").strip()[:600]
            if not excerpt:
                continue
            snapshot.append({
                "role": str(entry.get("role") or "assistant"),
                "excerpt": excerpt,
            })
    if not quoted and not snapshot:
        return None
    payload: dict[str, Any] = {
        "quoted_text": quoted,
        "anchor_role": str(side_ctx.get("anchor_role") or "assistant"),
        "parent_context_snapshot": snapshot,
        "guidance": (
            "This is an isolated side-question sub-thread anchored to `quoted_text` from the user's main chat. "
            "Use `quoted_text` and `parent_context_snapshot` as read-only background to answer the user's side question "
            "directly, clearly, and concisely. Stay focused on the side question; do NOT attempt to switch main-chat modes, "
            "run workflows, navigate pages, or modify workspace resources."
        ),
    }
    return payload


__all__ = [
    "SIDE_QUESTION_TOOL_ORDER",
    "build_side_question_directive",
    "is_side_question_context",
]
