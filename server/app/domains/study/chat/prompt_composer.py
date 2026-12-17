"""Study Chat 上下文装配薄兼容转发壳（逻辑已迁入 `app.ai.harness.context.assembler`）。"""
from __future__ import annotations

import sys
from typing import Any

from app.ai.harness.context.assembler import compose_context_request
from app.ai.harness.context.tool_gating import compact_skill_index_prompt, resolve_turn_tool_gating
from app.domains.authoring.plugin import overlay_workspace_skills
from app.domains.study.builtin_skills import SKILL_SPECS, get_skill_spec
from app.domains.study.chat.ports import build_study_context_hooks
from app.domains.study.chat.turn_model_config import attempt_deadline, resolve_turn_llm_config
from app.platform.i18n.core import Locale


def _pkg():
    return sys.modules[__package__]


def _compact_skill_index_prompt(
    language: Locale, *, pack_id: str | None = None, workspace_id: int | None = None,
) -> str:
    """Return compact skill index (command + short description only, never full bodies)."""
    return compact_skill_index_prompt(
        language, pack_id=pack_id, workspace_id=workspace_id,
        overlay_skills_fn=overlay_workspace_skills,
        builtin_skill_lookup_fn=get_skill_spec,
        fallback_specs=SKILL_SPECS,
    )


def _compose_request(turn: dict[str, Any], trace: dict[str, Any], language: Locale) -> None:
    """Assemble byte-stable session system prefix + dynamic per-turn `request_data['turn_directives']`."""
    pkg = _pkg()
    render_fn = getattr(pkg, "render_conversation", None)
    compose_context_request(turn, trace, language, hooks=build_study_context_hooks(render_conversation_fn=render_fn))


__all__ = [
    "_compact_skill_index_prompt",
    "_compose_request",
    "attempt_deadline",
    "resolve_turn_llm_config",
    "resolve_turn_tool_gating",
]
