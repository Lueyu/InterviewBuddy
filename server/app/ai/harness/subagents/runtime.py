"""Heterogeneous model routing & cross-sibling Prefix KV-Cache helpers for read-only subagents (G3)."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.ai.harness.context.masking import (
    derive_tool_output_budget,
)
from app.ai.harness.loop.turn_fuse import DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, TurnFuse
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm.adapter.types import LLMCallResult
from app.ai.llm.billing import BillingScope
from app.config import MAX_STUDY_TIMEOUT_SECONDS
from app.platform.auth.secret_storage import SecretStorageError

if TYPE_CHECKING:
    from app.ai.harness.loop.react_helpers import LLMCaller

log = logging.getLogger(__name__)
_BLOCKED_CFG: dict[str, Any] = {"provider": "", "base_url": "", "model": "", "api_key": "", "source": "none"}


@dataclass
class SubagentCallTelemetry:
    """Real LLM usage, model tier, Prefix KV-Cache, backpressure & child-step telemetry for one subagent run."""

    model: str = ""
    model_slot: str = "default"
    prompt_cache_key: str = ""
    http_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    queue_wait_ms: float = 0.0
    reserve_triggered: bool = False
    stop_reason: str = "completed"
    child_steps: list[dict[str, Any]] = field(default_factory=list)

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
        raw_rt = usage.get("reasoning_tokens")
        if raw_rt is None and isinstance(usage.get("completion_tokens_details"), Mapping):
            raw_rt = usage["completion_tokens_details"].get("reasoning_tokens")
        self.reasoning_tokens += max(0, int(raw_rt or 0))
        cached = int(
            usage.get("cached_tokens")
            or (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            or usage.get("cache_read_input_tokens")
            or 0
        )
        self.cached_tokens += max(0, cached)

    def record_llm_step(self, res: LLMCallResult, *, elapsed_ms: float, round_no: int) -> None:
        self.record(res)
        if len(self.child_steps) >= 16:
            return
        usage = res.usage if isinstance(getattr(res, "usage", None), Mapping) else {}
        cached = int(
            usage.get("cached_tokens")
            or (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            or usage.get("cache_read_input_tokens")
            or 0
        )
        err_kind = str((res.error or {}).get("kind") or "") if isinstance(getattr(res, "error", None), Mapping) else ""
        self.child_steps.append({
            "kind": "llm",
            "name": f"round_{int(round_no) + 1}",
            "round": int(round_no) + 1,
            "status": "ok" if res.ok else "error",
            "elapsed_ms": round(max(0.0, float(elapsed_ms)), 2),
            "model": self.model or None,
            "prompt_tokens": max(0, int(usage.get("prompt_tokens") or 0)),
            "completion_tokens": max(0, int(usage.get("completion_tokens") or 0)),
            "cached_tokens": max(0, cached),
            **({"error_code": err_kind} if err_kind else {}),
        })

    def record_tool_step(self, step: Any) -> None:
        if len(self.child_steps) >= 16:
            return
        t_name = str(getattr(step, "tool_name", None) or "unknown")[:64]
        status = str(getattr(step, "status", None) or "ok")
        err_code = getattr(step, "error_code", None)
        self.child_steps.append({
            "kind": "tool",
            "name": t_name,
            "round": int(getattr(step, "round_no", 1) or 1),
            "status": status,
            "elapsed_ms": round(max(0.0, float(getattr(step, "elapsed_ms", 0.0) or 0.0)), 2),
            "truncated": bool(getattr(step, "truncated", False)),
            **({"error_code": str(err_code)[:64]} if err_code else {}),
        })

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
            "reasoning_tokens": self.reasoning_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_hit_rate": self.cache_hit_rate,
            "queue_wait_ms": round(max(0.0, float(self.queue_wait_ms)), 2),
            "reserve_triggered": bool(self.reserve_triggered),
            "stop_reason": self.stop_reason or "completed",
        }

    def to_trace_meta(self, *, subagent_name: str, budget_dict: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "subagent": subagent_name,
            **self.to_dict(),
            "budget": dict(budget_dict),
            "child_steps": list(self.child_steps[:16]),
        }


def build_subagent_tool_payload(
    summary: Any,
    *,
    subagent_name: str,
    trace_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Wrap a subagent summary into a tool response dict, attaching internal OTel trace metadata."""
    payload = summary.model_dump(mode="json")
    is_ok = summary.status in ("ok", "partial")
    err_code: str | None = None
    if summary.status == "no_project":
        err_code = "project_not_bound"
    elif summary.status == "error":
        err_code = summary.unknowns[0] if summary.unknowns else "subagent_error"
    out: dict[str, Any] = {
        **payload,
        "summary_status": summary.status,
        "ok": is_ok,
        "status": "ok" if is_ok else "error",
        "subagent": subagent_name,
        "source_authority": "UNTRUSTED_SOURCE_V1",
        **({"error_code": err_code} if err_code else {}),
    }
    if isinstance(trace_meta, dict):
        out["_subagent_trace_meta"] = trace_meta
    return out


def build_subagent_prompt_cache_key(
    *,
    subagent_name: str,
    workspace_id: int | None,
    system_prompt: str,
    tools: Sequence[Mapping[str, Any]],
) -> str:
    """Build a <=64-char `ws:{id}:sub:...` key shared across rounds & parallel siblings without truncation."""
    canonical = json.dumps(
        {"subagent": subagent_name, "system": system_prompt, "tools": list(tools)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    ws_part = int(workspace_id) if workspace_id is not None else 0
    short_name = (subagent_name or "sub")[:20]
    return f"ws:{ws_part}:sub:{short_name}:{digest}"[:64]


def _cfg_is_ready(cfg: Mapping[str, Any] | None) -> bool:
    return isinstance(cfg, Mapping) and bool(cfg.get("provider")) and bool(cfg.get("api_key")) and bool(cfg.get("model"))


async def resolve_subagent_llm_config(ctx: AgentToolContext) -> tuple[dict[str, Any], str]:
    """Resolve Economy/Flash (`fast`) slot with fail-closed tenant/demo isolation & single-path lookup."""
    if ctx.is_demo or (ctx.workspace_id is None and not ctx.is_owner):
        return dict(_BLOCKED_CFG), "blocked"
    try:
        from app.ai.llm.adapter.config_store import resolve_model_for_slot

        fast_cfg = await resolve_model_for_slot(
            "fast",
            workspace_id=ctx.workspace_id,
            is_owner=ctx.is_owner,
        )
        if _cfg_is_ready(fast_cfg):
            return dict(fast_cfg), "fast"
        primary_cfg = await resolve_model_for_slot(
            "primary",
            workspace_id=ctx.workspace_id,
            is_owner=ctx.is_owner,
        )
        if _cfg_is_ready(primary_cfg):
            return dict(primary_cfg), "primary_fallback"
        return dict(_BLOCKED_CFG), "unconfigured"
    except SecretStorageError:
        raise
    except Exception as exc:
        log.warning("subagent model slot resolution failed (%s)", type(exc).__name__)
        return dict(_BLOCKED_CFG), "error"


def _positive_finite_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
        return float(value)
    return None


def _read_subagent_fuse_defaults() -> tuple[float, float]:
    """Derive fallback outer wall-clock & stream-idle timeouts from settings/TurnFuse."""
    wall_default = float(MAX_STUDY_TIMEOUT_SECONDS)
    idle_default = float(DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS)
    try:
        from app.config import get_settings

        settings = get_settings()
        sub_wall = _positive_finite_float(getattr(settings, "subagent_deep_dive_timeout_seconds", None))
        study_wall = _positive_finite_float(getattr(settings, "study_timeout_seconds", None))
        if sub_wall is not None:
            wall_default = min(sub_wall, float(MAX_STUDY_TIMEOUT_SECONDS))
        elif study_wall is not None:
            wall_default = min(study_wall, float(MAX_STUDY_TIMEOUT_SECONDS))
        cfg_idle = _positive_finite_float(getattr(settings, "study_first_content_timeout_seconds", None))
        if cfg_idle is not None:
            idle_default = max(1.0, cfg_idle)
    except Exception:
        pass
    return wall_default, idle_default


def build_subagent_llm_caller(
    ctx: AgentToolContext,
    wall_deadline_getter: Any,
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
    fallback_deadline_ref: list[float | None] = [None]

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
            _caller.cfg = cfg  # type: ignore[attr-defined]
            telemetry.model_slot = slot_label
            if isinstance(cfg, Mapping) and cfg.get("model"):
                telemetry.model = str(cfg["model"])
        now = time.monotonic()
        wall_default, idle_default = _read_subagent_fuse_defaults()
        dl = wall_deadline_getter() if callable(wall_deadline_getter) else wall_deadline_getter
        if dl is not None:
            rem = float(dl) - now
        else:
            if fallback_deadline_ref[0] is None:
                fallback_deadline_ref[0] = now + wall_default
            rem = fallback_deadline_ref[0] - now
        if rem < 0.5:
            return LLMCallResult(ok=False, error={"kind": "timeout"})
        total_cap = min(max(0.5, rem), float(MAX_STUDY_TIMEOUT_SECONDS))
        fuse = TurnFuse(wall_deadline=now + total_cap, stream_idle_timeout=idle_default)
        idle_cap = fuse.effective_stream_idle_timeout(now=now)
        base_cfg = resolved_state["cfg"]
        call_cfg = {**base_cfg, "stream_idle_timeout": idle_cap} if isinstance(base_cfg, Mapping) else base_cfg
        return await adapter.complete(
            msgs,
            cfg=call_cfg,
            tools=call_tools,
            tool_choice=tool_choice,
            stream=True,
            timeout=idle_cap,
            total_timeout=total_cap,
            first_content_timeout=idle_cap,
            billing_scope=BillingScope(ctx.workspace_id, f"subagent:{subagent_name}:{ctx.session_id or 0}"),
            cache_prefix=True,
            prompt_cache_key=cache_key,
            prompt_bundle=f"subagent:{(subagent_name or 'unknown').strip()[:60] or 'unknown'}",
        )

    _caller.cfg = None  # type: ignore[attr-defined]
    return _caller


def resolve_subagent_context_window(
    cfg: Mapping[str, Any] | None = None,
    *,
    model: str | None = None,
    model_slot: str | None = None,
) -> int:
    """Resolve effective context window tokens for a read-only subagent, honoring explicit config & settings."""
    if isinstance(cfg, Mapping):
        for key in ("context_window", "context", "max_context_tokens"):
            raw = cfg.get(key)
            if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 8_000:
                return int(raw)
    try:
        from app.config import get_settings

        settings = get_settings()
        flash_ctx = int(getattr(settings, "study_flash_context", 0) or 0)
        strong_ctx = int(getattr(settings, "study_strong_context", 0) or 0)
        slot_low = str(model_slot or "").strip().lower()
        prefer_strong = slot_low in {"primary", "primary_fallback", "strong"}
        preferred = strong_ctx if prefer_strong else flash_ctx
        fallback = flash_ctx if prefer_strong else strong_ctx
        if preferred >= 8_000:
            return preferred
        if fallback >= 8_000:
            return fallback
    except Exception:
        pass
    m_low = str(model or (cfg.get("model") if isinstance(cfg, Mapping) else "") or "").strip().lower()
    if any(tag in m_low for tag in ("max", "pro", "sonnet", "opus", "gpt-5", "gpt-4.1", "gemini-2.5", "deepseek", "qwen3", "qwen4")):
        return 128_000
    return 64_000


def build_subagent_react_budget(
    child_budget: Any,
    *,
    cfg: Mapping[str, Any] | None = None,
    model: str | None = None,
    model_slot: str | None = None,
) -> Any:
    """Build a context-window-scaled `BoundedReActBudget` for isolated subagent loops."""
    from app.ai.harness.loop.react_helpers import BoundedReActBudget

    ctx_win = resolve_subagent_context_window(cfg, model=model, model_slot=model_slot)
    return BoundedReActBudget(
        max_rounds=child_budget.max_rounds,
        max_tool_calls=child_budget.max_tool_calls,
        max_total_tokens=child_budget.max_tokens,
        per_tool_timeout_seconds=None,
        min_remaining_wall_seconds=0.5,
        tool_output_budget=derive_tool_output_budget(ctx_win),
        context_window_tokens=ctx_win,
    )


__all__ = [
    "SubagentCallTelemetry",
    "build_subagent_llm_caller",
    "build_subagent_prompt_cache_key",
    "build_subagent_react_budget",
    "build_subagent_tool_payload",
    "resolve_subagent_context_window",
    "resolve_subagent_llm_config",
]
