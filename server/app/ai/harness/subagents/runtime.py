"""Heterogeneous model routing & cross-sibling Prefix KV-Cache helpers for read-only subagents (G3)."""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm.adapter.types import LLMCallResult
from app.ai.llm.billing import BillingScope

if TYPE_CHECKING:
    from app.ai.harness.loop.react_helpers import LLMCaller


@dataclass
class SubagentCallTelemetry:
    """Real LLM usage, model tier, and Prefix KV-Cache telemetry captured for one subagent run."""

    model: str = ""
    model_slot: str = "default"
    prompt_cache_key: str = ""
    http_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0

    def record(self, res: LLMCallResult) -> None:
        self.http_calls += 1
        meta = res.meta if isinstance(getattr(res, "meta", None), Mapping) else {}
        if not self.model:
            reported = str(meta.get("reported_model") or meta.get("model") or "").strip()
            if reported:
                self.model = reported
        usage = res.usage if isinstance(getattr(res, "usage", None), Mapping) else {}
        self.prompt_tokens += max(0, int(usage.get("prompt_tokens") or 0))
        self.completion_tokens += max(0, int(usage.get("completion_tokens") or 0))
        cached = int(
            usage.get("cached_tokens")
            or (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            or usage.get("cache_read_input_tokens")
            or 0
        )
        self.cached_tokens += max(0, cached)

    @property
    def cache_hit_rate(self) -> float:
        if self.prompt_tokens <= 0:
            return 0.0
        return round(min(1.0, self.cached_tokens / self.prompt_tokens), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model or None,
            "model_slot": self.model_slot,
            "prompt_cache_key": self.prompt_cache_key or None,
            "http_calls": self.http_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_hit_rate": self.cache_hit_rate,
        }


def build_subagent_prompt_cache_key(
    *,
    subagent_name: str,
    workspace_id: int | None,
    system_prompt: str,
    tools: Sequence[Mapping[str, Any]],
) -> str:
    """Build a deterministic cache key shared across rounds AND parallel sibling subagents."""
    canonical = json.dumps(
        {"subagent": subagent_name, "system": system_prompt, "tools": list(tools)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    ws_part = int(workspace_id) if workspace_id is not None else 0
    return f"cp:sub:{subagent_name}:{ws_part}:{digest}"[:64]


def _cfg_is_ready(cfg: Mapping[str, Any] | None) -> bool:
    return isinstance(cfg, Mapping) and bool(cfg.get("provider")) and bool(cfg.get("api_key")) and bool(cfg.get("model"))


async def resolve_subagent_llm_config(ctx: AgentToolContext) -> tuple[dict[str, Any] | None, str]:
    """Resolve Economy/Flash (`fast`) slot for read-only subagents with transparent primary fallback."""
    try:
        from app.ai.llm.adapter.config_store import resolve_model_for_slot

        fast_cfg = await resolve_model_for_slot(
            "fast",
            workspace_id=ctx.workspace_id,
            is_owner=ctx.is_owner,
        )
        primary_cfg = await resolve_model_for_slot(
            "primary",
            workspace_id=ctx.workspace_id,
            is_owner=ctx.is_owner,
        )
        if _cfg_is_ready(fast_cfg):
            fast_dict = dict(fast_cfg)
            same_as_primary = (
                _cfg_is_ready(primary_cfg)
                and str(fast_dict.get("model") or "") == str(primary_cfg.get("model") or "")
                and str(fast_dict.get("provider") or "") == str(primary_cfg.get("provider") or "")
            )
            return fast_dict, ("primary_same" if same_as_primary else "fast")
        if _cfg_is_ready(primary_cfg):
            return dict(primary_cfg), "primary_fallback"
    except Exception:
        return None, "default"
    return None, "default"


def build_subagent_llm_caller(
    ctx: AgentToolContext,
    wall_deadline: float | None,
    *,
    subagent_name: str,
    system_prompt: str,
    tools: Sequence[Mapping[str, Any]],
    telemetry: SubagentCallTelemetry,
) -> LLMCaller:
    """Create a default LLMCaller routing read-only subagents to `fast` tier with shared Prefix KV-Cache."""
    from app.ai.llm.adapter import AgentAdapter

    adapter = AgentAdapter()
    cache_key = build_subagent_prompt_cache_key(
        subagent_name=subagent_name,
        workspace_id=ctx.workspace_id,
        system_prompt=system_prompt,
        tools=tools,
    )
    telemetry.prompt_cache_key = cache_key
    resolved_state: dict[str, Any] = {"loaded": False, "cfg": None}

    async def _caller(
        msgs: list[dict[str, Any]],
        call_tools: Sequence[Mapping[str, Any]] | None,
        tool_choice: str | None,
        _round_no: int,
    ) -> LLMCallResult:
        if not resolved_state["loaded"]:
            cfg, slot_label = await resolve_subagent_llm_config(ctx)
            resolved_state["loaded"] = True
            resolved_state["cfg"] = cfg
            telemetry.model_slot = slot_label
            if isinstance(cfg, Mapping) and cfg.get("model"):
                telemetry.model = str(cfg["model"])
        rem = (wall_deadline - time.monotonic()) if wall_deadline is not None else 180.0
        if rem < 0.5:
            return LLMCallResult(ok=False, error={"kind": "timeout"})
        return await adapter.complete(
            msgs,
            cfg=resolved_state["cfg"],
            tools=call_tools,
            tool_choice=tool_choice,
            timeout=max(0.5, rem),
            billing_scope=BillingScope(ctx.workspace_id, f"subagent:{subagent_name}:{ctx.session_id or 0}"),
            cache_prefix=True,
            prompt_cache_key=cache_key,
        )

    return _caller


__all__ = [
    "SubagentCallTelemetry",
    "build_subagent_llm_caller",
    "build_subagent_prompt_cache_key",
    "resolve_subagent_llm_config",
]
