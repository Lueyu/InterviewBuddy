"""Monotonic deadline, cancellation, remaining-budget clamping, and mid-turn state guards for ReAct (IB-14 & IB-08)."""
from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.harness.loop.react_helpers import (
    BoundedReActBudget,
    ReActStepRecord,
    _append_synthetic_observation,
    _is_readonly_unlock_blocked,
)
from app.ai.harness.loop.turn_fuse import CancelCheck, TurnFuse
from app.ai.harness.tools import AgentToolContext, AgentToolSpec
from app.ai.harness.tools.validation import extract_tool_target
from app.models.study_chat import StudyMessage


def remaining_wall_seconds(wall_deadline: float | None, *, now: float | None = None) -> float | None:
    """Return remaining monotonic seconds until `wall_deadline` (>= 0.0), or None when unbounded."""
    if wall_deadline is None:
        return None
    return TurnFuse(wall_deadline=float(wall_deadline)).remaining_wall_seconds(now=now)


SYNTHESIS_RESERVE_MIN_WALL_SECONDS = 30.0
MAX_SYNTHESIS_RESERVE_SECONDS = 15.0


def should_enter_synthesis_reserve(
    wall_deadline: float | None,
    max_wall_seconds: float | None,
    *,
    now: float | None = None,
) -> bool:
    """Return True when a long turn enters its final synthesis reserve window (<= min(15s, 15% wall)).

    Triggers graceful `tool_choice='none'` wrap-up BEFORE hard expiration so gathered tool evidence
    is synthesized instead of discarded as an empty string on `wall_time_exhausted`. Short budgets
    (<30s) and already-expired deadlines (`rem <= 0`) return False to preserve immediate fail-closed stops.
    """
    if wall_deadline is None or max_wall_seconds is None or max_wall_seconds < SYNTHESIS_RESERVE_MIN_WALL_SECONDS:
        return False
    rem = remaining_wall_seconds(wall_deadline, now=now)
    if rem is None or rem <= 0.0:
        return False
    reserve = min(MAX_SYNTHESIS_RESERVE_SECONDS, float(max_wall_seconds) * 0.15)
    return rem <= reserve


def resolve_llm_error_stop_reason(
    current_stop_reason: str,
    result: Any,
    wall_deadline: float | None,
) -> str:
    """Preserve `wall_time_exhausted` and `stream_idle_timeout` instead of masking them as `llm_error`."""
    if current_stop_reason == "wall_time_exhausted":
        return "wall_time_exhausted"
    err = getattr(result, "error", None)
    err_kind = str(err.get("kind") or "") if isinstance(err, Mapping) else ""
    meta = getattr(result, "meta", None)
    stream_err = str(meta.get("stream_error") or "") if isinstance(meta, Mapping) else ""
    if err_kind == "stream_idle_timeout" or stream_err == "stream_idle_timeout":
        return "stream_idle_timeout"
    if err_kind in {"timeout", "budget_or_deadline_exhausted"}:
        rem = remaining_wall_seconds(wall_deadline)
        if rem is not None and rem <= 0.0:
            return "wall_time_exhausted"
    return "llm_error"


async def is_turn_cancelled(cancel_check: CancelCheck | None) -> bool:
    """Evaluate task cancellation and optional sync/async cancellation callback fail-safe."""
    return await TurnFuse(wall_deadline=float("inf"), cancel_check=cancel_check).is_cancelled()


async def check_before_action(
    *,
    wall_deadline: float | None,
    cancel_check: CancelCheck | None = None,
) -> tuple[str | None, float | None]:
    """Re-check cancellation and monotonic deadline immediately before dispatching any action.

    Returns `(stop_reason, remaining_seconds)`. When `stop_reason` is non-None, callers MUST NOT dispatch.
    """
    if wall_deadline is None:
        if await is_turn_cancelled(cancel_check):
            return "cancelled", 0.0
        return None, None
    stop_reason, rem = await TurnFuse(wall_deadline=float(wall_deadline), cancel_check=cancel_check).check()
    return stop_reason, rem


def clamp_step_budget(budget: BoundedReActBudget, rem_wall: float | None) -> BoundedReActBudget:
    """Return a step budget whose `per_tool_timeout_seconds` never exceeds `rem_wall`."""
    if rem_wall is None:
        return budget
    rem_cap = max(0.001, float(rem_wall))
    if budget.per_tool_timeout_seconds is None:
        return replace(budget, per_tool_timeout_seconds=rem_cap)
    clamped = min(float(budget.per_tool_timeout_seconds), rem_cap)
    if clamped == budget.per_tool_timeout_seconds:
        return budget
    return replace(budget, per_tool_timeout_seconds=clamped)


def clamp_registry_timeouts(
    registry: Mapping[str, AgentToolSpec],
    rem_wall: float | None,
) -> Mapping[str, AgentToolSpec]:
    """Ensure no tool's declared `timeout_seconds` exceeds the remaining monotonic deadline."""
    if rem_wall is None:
        return registry
    cap = max(0.001, float(rem_wall))
    changed = False
    out: dict[str, AgentToolSpec] = {}
    for name, spec in registry.items():
        if spec.timeout_seconds is not None and spec.timeout_seconds > cap:
            out[name] = replace(spec, timeout_seconds=cap)
            changed = True
        else:
            out[name] = spec
    return out if changed else registry


def append_unexecuted_gate_observation(
    *,
    reason: str,
    tool_wire_msgs: list[dict[str, Any]],
    steps: list[ReActStepRecord],
    step_observations: list[dict[str, Any]],
    round_no: int,
    tc_id: str,
    tc_name: str,
    on_step: Callable[[ReActStepRecord], None] | None = None,
) -> None:
    """Record a zero-dispatch gate observation for an unstarted tool call when cancelled or expired."""
    is_cancel = reason == "cancelled"
    err_code = "turn_cancelled" if is_cancel else "wall_time_exhausted"
    msg = (
        "Turn cancelled before tool dispatch; action was not started."
        if is_cancel
        else "Monotonic deadline expired before tool dispatch; action was not started."
    )
    _append_synthetic_observation(
        tool_wire_msgs=tool_wire_msgs,
        steps=steps,
        step_observations=step_observations,
        round_no=round_no,
        tc_id=tc_id,
        tc_name=tc_name,
        side_effect_level="BUDGET_GATE",
        step_status="cancelled" if is_cancel else "error",
        obs_status="cancelled" if is_cancel else "error",
        error_code=err_code,
        payload={
            "ok": False,
            "status": "cancelled" if is_cancel else "error",
            "error_code": err_code,
            "dispatched": False,
            "message": msg,
        },
        on_step=on_step,
    )


def _executor_accepts_kwarg(executor: Callable[..., Any], kwarg: str) -> bool:
    try:
        sig = inspect.signature(executor)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kwarg:
            return True
    return False


async def execute_guarded_tool_call(
    effective_tool_executor: Callable[..., Awaitable[tuple[dict[str, Any], ReActStepRecord, dict[str, Any] | None]]],
    session_factory: async_sessionmaker[AsyncSession],
    ctx: AgentToolContext,
    *,
    tc_id: str,
    tc_name: str,
    tc_arguments: Any,
    round_no: int,
    registry: Mapping[str, AgentToolSpec],
    budget: BoundedReActBudget,
    rem_wall: float | None,
    wall_deadline: float | None = None,
) -> tuple[dict[str, Any], ReActStepRecord, dict[str, Any] | None, bool]:
    """Dispatch a single tool bounded by remaining monotonic wall time; returns `(wire, step, prop, wall_expired)`."""
    step_budget = clamp_step_budget(budget, rem_wall)
    step_registry = clamp_registry_timeouts(registry, rem_wall)
    extra_kwargs: dict[str, Any] = {}
    if rem_wall is not None and _executor_accepts_kwarg(effective_tool_executor, "remaining_budget_seconds"):
        extra_kwargs["remaining_budget_seconds"] = rem_wall
    started = time.monotonic()
    spec = registry.get(tc_name)
    declared_timeout: float | None = (
        float(spec.timeout_seconds)
        if spec is not None and spec.timeout_seconds is not None
        else (float(budget.per_tool_timeout_seconds) if budget.per_tool_timeout_seconds is not None else None)
    )
    clamped_by_wall = rem_wall is not None and (declared_timeout is None or rem_wall <= declared_timeout)

    async def _invoke() -> tuple[dict[str, Any], ReActStepRecord, dict[str, Any] | None]:
        return await effective_tool_executor(
            session_factory,
            ctx,
            tc_id=tc_id,
            tc_name=tc_name,
            tc_arguments=tc_arguments,
            round_no=round_no,
            registry=step_registry,
            budget=step_budget,
            **extra_kwargs,
        )

    try:
        if wall_deadline is not None:
            async with asyncio.timeout_at(float(wall_deadline)):
                wire_msg, step_rec, prop_blk = await _invoke()
        elif rem_wall is not None:
            async with asyncio.timeout(max(0.001, float(rem_wall))):
                wire_msg, step_rec, prop_blk = await _invoke()
        else:
            wire_msg, step_rec, prop_blk = await _invoke()
    except TimeoutError:
        elapsed = round((time.monotonic() - started) * 1000.0, 2)
        side_effect = spec.side_effect_level if spec is not None else "READ_ONLY"
        payload = {
            "ok": False,
            "status": "error",
            "error_code": "tool_timeout",
            "tool": tc_name,
            "timeout_seconds": round(float(rem_wall or 0.0), 3),
            "outcome_unknown": True,
            "check_receipt_before_retry": True,
            "recovery_hint": (
                "Deadline elapsed while tool execution was in-flight; outcome is unknown. "
                "Verify existing receipts/state before retrying any side-effecting action."
            ),
        }
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(payload, ensure_ascii=False)},
            ReActStepRecord(
                round_no=round_no,
                tool_call_id=tc_id,
                tool_name=tc_name,
                tool_target=extract_tool_target(tc_name, tc_arguments),
                side_effect_level=side_effect,
                status="error",
                elapsed_ms=elapsed,
                error_code="tool_timeout",
            ),
            None,
            True,
        )

    wall_expired = bool(
        (wall_deadline is not None and time.monotonic() >= float(wall_deadline))
        or (step_rec.error_code == "tool_timeout" and clamped_by_wall)
    )
    if step_rec.error_code == "tool_timeout" and isinstance(wire_msg, dict) and isinstance(wire_msg.get("content"), str):
        try:
            parsed = json.loads(wire_msg["content"])
            if isinstance(parsed, dict) and not parsed.get("outcome_unknown"):
                parsed["outcome_unknown"] = True
                parsed["check_receipt_before_retry"] = True
                wire_msg = {**wire_msg, "content": json.dumps(parsed, ensure_ascii=False)}
        except Exception:
            pass
    return wire_msg, step_rec, prop_blk, wall_expired


def sync_ctx_after_step(ctx: AgentToolContext, step_rec: ReActStepRecord) -> AgentToolContext:
    """Propagate mid-turn state updates (imported project_id, tightened readonly write_mode) to subsequent tools."""
    updated = ctx
    if step_rec.imported_project_id is not None:
        updated = replace(updated, project_id=int(step_rec.imported_project_id))
    if step_rec.status == "applied" and step_rec.config_cards:
        for card in step_rec.config_cards:
            if not (isinstance(card, Mapping) and card.get("card_kind") == "receipt"):
                continue
            sp = card.get("setting_path")
            after_low = str(card.get("after_summary") or "").strip().lower()
            if sp == "session.write_mode" and after_low == "readonly":
                next_settings = {**dict(updated.settings_values or {}), "session.write_mode": "readonly"}
                updated = replace(updated, session_write_mode="readonly", settings_values=next_settings)
            elif sp == "web_search.enabled" and after_low in ("true", "false"):
                enabled_val = after_low == "true"
                next_settings = {**dict(updated.settings_values or {}), "web_search.enabled": enabled_val}
                updated = replace(updated, web_search_enabled=enabled_val, settings_values=next_settings)
    return updated


def make_db_turn_cancel_check(
    session_factory: Any,
    *,
    message_id: int | None,
    attempt: int | None,
) -> CancelCheck:
    """Build an async DB-backed cancellation check verifying StudyMessage is still actively generating."""
    async def _check() -> bool:
        if session_factory is None or message_id is None or attempt is None:
            return False
        try:
            async with session_factory() as checking:
                active = await checking.scalar(
                    select(StudyMessage.id).where(
                        StudyMessage.id == message_id,
                        StudyMessage.status == "generating",
                        StudyMessage.attempt == attempt,
                        StudyMessage.expires_at > func.now(),
                    )
                )
            return active is None
        except Exception:
            return False

    return _check


def source_read_scope(ctx: AgentToolContext, signature: tuple[str, str]) -> tuple[int | None, str] | None:
    """Group identical selectors on one live device, never conflating implicit and named roots."""
    name, arguments = signature
    if name not in {"run_readonly_command", "code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text"}:
        return None
    if ctx.has_ephemeral_code_upload or len(ctx.online_devices or ()) != 1:
        return None
    try:
        values = json.loads(arguments)
    except (ValueError, RecursionError):
        return None
    if not isinstance(values, dict):
        return None
    repo = values.get("repo")
    if repo is not None and not isinstance(repo, str):
        return None
    return ctx.project_id, (repo or "").strip()


TRANSIENT_RETRYABLE_ERROR_CODES = frozenset({
    "EDGE_RPC_TIMEOUT",
    "EVIDENCE_FINALIZE_FAILED",
    "timeout",
    "network",
    "unavailable",
    "rate_limited",
})


def record_signature_outcome(
    tc_sig: tuple[str, str],
    step_rec: ReActStepRecord,
    *,
    seen_tool_signatures: set[tuple[str, str]],
    failed_tool_signatures: dict[tuple[str, str], str],
    retried_transient_sigs: set[tuple[str, str]],
) -> None:
    """Allow one clean retry for transient tool errors; record deterministic failures so retries never masquerade as ok."""
    if step_rec.status == "error" or step_rec.error_code:
        err_code = str(step_rec.error_code or "tool_error")
        if (
            step_rec.side_effect_level == "READ_ONLY"
            and err_code in TRANSIENT_RETRYABLE_ERROR_CODES
            and tc_sig not in retried_transient_sigs
        ):
            retried_transient_sigs.add(tc_sig)
            seen_tool_signatures.discard(tc_sig)
            failed_tool_signatures.pop(tc_sig, None)
        else:
            failed_tool_signatures[tc_sig] = err_code
    else:
        failed_tool_signatures.pop(tc_sig, None)


def check_non_visual_dispatch_gates(
    *,
    ctx: AgentToolContext,
    tc_id: str,
    tc_name: str,
    tc_arguments: Any,
    tc_sig: tuple[str, str],
    seen_tool_signatures: set[tuple[str, str]],
    failed_tool_signatures: Mapping[tuple[str, str], str] | None = None,
    non_visual_tool_calls_executed: int,
    tool_name_counts: Mapping[str, int],
    source_denied: bool = False,
    readonly_violation_seen: bool,
    batch_size: int,
    budget: BoundedReActBudget,
    registry: Mapping[str, AgentToolSpec],
    tool_wire_msgs: list[dict[str, Any]],
    steps: list[ReActStepRecord],
    step_observations: list[dict[str, Any]],
    round_no: int,
    on_step: Callable[[ReActStepRecord], None] | None = None,
) -> str | None:
    """Enforce duplicate, tool-call budget, repeat-cap, and readonly-unlock gates before dispatch.

    Return the blocking reason or None. A denied read never counts as a successful observation.
    """
    if source_denied and tc_name in registry:
        code = "SOURCE_DISCLOSURE_NOT_AUTHORIZED"
        _append_synthetic_observation(
            tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
            round_no=round_no, tc_id=tc_id, tc_name=tc_name, side_effect_level="POLICY_GATE",
            step_status="error", obs_status="error", error_code=code, on_step=on_step,
            payload={
                "ok": False, "status": "error", "executed": False, "error_code": code,
                "message": "已跳过，未发往设备，不计入尝试或读取次数。同批的先前请求已确认此仓库未获授权。",
                "recovery_hint": "没有新源码证据。请说明缺少本机读取授权。勿代写授权命令、罗列工具或错误码，不要再试其他命令。",
                "ui_navigate": "/settings?tab=devices",
            },
        )
        return "source_denied"
    if tc_sig in seen_tool_signatures:
        dup_side_effect = registry[tc_name].side_effect_level if tc_name in registry else "READ_ONLY"
        if failed_tool_signatures and tc_sig in failed_tool_signatures:
            prior_code = failed_tool_signatures[tc_sig]
            _append_synthetic_observation(
                tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                round_no=round_no, tc_id=tc_id, tc_name=tc_name, side_effect_level=dup_side_effect,
                step_status="error", obs_status="error", error_code="duplicate_failed_call",
                payload={
                    "ok": False, "status": "error", "error_code": "duplicate_failed_call",
                    "prior_error_code": prior_code, "tool": tc_name,
                    "message": f"与本轮此前失败的 {tc_name} 调用参数完全相同（上次错误：{prior_code}），已阻止重复失败。",
                    "recovery_hint": "请根据上次报错修正参数后再调用，或如实向用户说明未能完成，勿重复完全相同的失败调用。",
                },
                on_step=on_step,
            )
            return "duplicate"
        _append_synthetic_observation(
            tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
            round_no=round_no, tc_id=tc_id, tc_name=tc_name, side_effect_level=dup_side_effect,
            step_status="duplicate_skipped", obs_status="duplicate_skipped",
            payload={
                "ok": True, "status": "duplicate_skipped", "tool": tc_name,
                "recovery_hint": "Identical tool call already executed this turn; reuse prior observation and synthesize answer.",
            },
            on_step=on_step,
        )
        return "duplicate"
    if budget.max_tool_calls is not None and non_visual_tool_calls_executed >= budget.max_tool_calls:
        _append_synthetic_observation(
            tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
            round_no=round_no, tc_id=tc_id, tc_name=tc_name, side_effect_level="BUDGET_GATE",
            step_status="error", obs_status="error", error_code="tool_call_budget_exhausted",
            payload={
                "ok": False, "status": "error", "error_code": "tool_call_budget_exhausted",
                "max_tool_calls": budget.max_tool_calls,
                "recovery_hint": "Tool call budget reached; synthesize final answer from gathered observations now.",
            },
            on_step=on_step,
        )
        return "budget"
    if tc_name == "web_search" and budget.max_web_search_calls_per_turn is not None:
        web_cap = max(1, int(budget.max_web_search_calls_per_turn))
        if tool_name_counts.get(tc_name, 0) >= web_cap:
            payload: dict[str, Any] = {
                "ok": False,
                "status": "error",
                "error_code": "web_search_turn_cap_reached",
                "tool": tc_name,
                "max_web_search_calls_per_turn": web_cap,
                "recovery_hint": (
                    "Per-turn web_search limit reached; synthesize the final answer immediately "
                    "from gathered evidence without calling web_search again."
                ),
            }
            _append_synthetic_observation(
                tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
                round_no=round_no, tc_id=tc_id, tc_name=tc_name, side_effect_level="BUDGET_GATE",
                step_status="error", obs_status="error", error_code="web_search_turn_cap_reached",
                payload=payload,
                on_step=on_step,
            )
            return "repeat_cap"
    if _is_readonly_unlock_blocked(
        ctx, tc_name, tc_arguments, violation_seen=readonly_violation_seen,
        prior_calls=non_visual_tool_calls_executed, batch_size=batch_size,
    ):
        _append_synthetic_observation(
            tool_wire_msgs=tool_wire_msgs, steps=steps, step_observations=step_observations,
            round_no=round_no, tc_id=tc_id, tc_name=tc_name, side_effect_level="POLICY_GATE",
            step_status="error", obs_status="error", error_code="SESSION_READONLY",
            payload={
                "ok": False, "status": "error", "error_code": "SESSION_READONLY",
                "message": "只读会话锁定期间严禁通过 Agent 自动解除只读，请拒绝写入请求。",
            },
            on_step=on_step,
        )
        return "readonly"
    return None


__all__ = [
    "CancelCheck",
    "append_unexecuted_gate_observation",
    "check_before_action",
    "check_non_visual_dispatch_gates",
    "clamp_registry_timeouts",
    "clamp_step_budget",
    "execute_guarded_tool_call",
    "is_turn_cancelled",
    "make_db_turn_cancel_check",
    "remaining_wall_seconds",
    "resolve_llm_error_stop_reason",
    "should_enter_synthesis_reserve",
    "source_read_scope",
    "sync_ctx_after_step",
]
