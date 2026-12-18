"""Study Chat 工具适配与装配快照薄兼容转发壳（逻辑已迁入 `app.ai.harness.context.tool_fit`）。"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.ai.harness.context.tool_fit import attach_prompt_debug as _core_attach_prompt_debug
from app.ai.harness.context.tool_fit import fit_candidate_with_tools as _core_fit_candidate_with_tools
from app.ai.harness.context.tool_fit import refresh_prompt_assembly_snapshot as _core_refresh_prompt_assembly_snapshot
from app.ai.harness.context.tool_gating import LAYER2_PULL_TOOL_NAMES, _classify_turn_profile, new_fit_meta
from app.domains.authoring.plugin import resolve_workspace_authored_pack_contract
from app.domains.study.chat.channels import _messages_tokens, fit_messages
from app.ai.harness.context.debug_snapshot import build_prompt_debug_payload

__all__ = ["LAYER2_PULL_TOOL_NAMES", "_classify_turn_profile", "attach_prompt_debug", "fit_candidate_with_tools", "new_fit_meta", "refresh_prompt_assembly_snapshot"]


def fit_candidate_with_tools(
    candidate: Any, system: str, remaining_budget: int, *,
    fit_messages_fn: Callable[..., Any] = fit_messages,
    messages_tokens_fn: Callable[..., int] = _messages_tokens,
    resolve_authored_pack_fn: Callable[[int, str], Any] | None = resolve_workspace_authored_pack_contract,
    **kwargs: Any,
):
    """Fit prompt messages and pinned constant session toolset with headroom protection."""
    return _core_fit_candidate_with_tools(
        candidate, system, remaining_budget, fit_messages_fn=fit_messages_fn,
        messages_tokens_fn=messages_tokens_fn, resolve_authored_pack_fn=resolve_authored_pack_fn, **kwargs,
    )


def refresh_prompt_assembly_snapshot(
    trace: dict[str, Any], *, messages_tokens_fn: Callable[..., int] | None = None, **kwargs: Any,
) -> dict[str, Any] | None:
    """Compute an honest `prompt_assembly_snapshot` directly from the real fitted wire messages & tools."""
    return _core_refresh_prompt_assembly_snapshot(trace, messages_tokens_fn=messages_tokens_fn or _messages_tokens, **kwargs)


def attach_prompt_debug(trace: dict[str, Any], **kwargs: Any) -> None:
    """Exclude temporary source material from the prompt inspector."""
    _core_attach_prompt_debug(trace, messages_tokens_fn=_messages_tokens, build_debug_payload_fn=build_prompt_debug_payload, **kwargs)
