"""Helper types, tool-execution wrapper, and budget/dedup utilities for Bounded ReAct Loop."""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.harness.context import masking as _masking
from app.ai.harness.loop.evidence_sync import extract_tool_evidence_sources
from app.ai.harness.loop.part_stream import build_observation_preview, summarize_tool_result
from app.ai.harness.loop.telemetry_preview import (
    format_tool_args_telemetry,
    format_tool_result_telemetry,
    format_tool_result_telemetry_with_truncation,
)
from app.ai.harness.loop.trajectory import build_tool_observation_entry
from app.ai.harness.loop.turn_fuse import (
    DEFAULT_MAX_CONCURRENT_SUBAGENTS,
    DEFAULT_OUTER_MAX_ROUNDS,
    DEFAULT_OUTER_MAX_TOOL_CALLS,
    DEFAULT_OUTER_MAX_TOTAL_TOKENS,
)
from app.ai.harness.loop.visual_parts import VISUAL_FOLLOWUP_GUIDANCE as _VISUAL_FOLLOWUP_GUIDANCE  # noqa: F401
from app.ai.harness.tools import AgentToolContext, AgentToolSpec, validate_tool_arguments
from app.ai.harness.tools.generic.errors import source_read_error
from app.ai.harness.tools.generic.workflow_tool import resolve_effective_side_effect_level
from app.ai.harness.tools.validation import extract_tool_target, extract_validation_fields
from app.ai.llm.adapter.types import LLMCallResult
from app.ai.primitives.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.primitives.untrusted_envelope import source_json
from app.platform.security.chat_secret_guard import scrub_chat_secrets

PER_TOOL_OUTPUT_BUDGET = _masking.BASE_REACT_TOOL_BUDGET


@dataclass(frozen=True)
class BoundedReActBudget:
    """Outer physical fuse limits for ReAct (no arbitrary internal round/tool-call magic caps)."""
    max_rounds: int | None = DEFAULT_OUTER_MAX_ROUNDS
    max_tool_calls: int | None = DEFAULT_OUTER_MAX_TOOL_CALLS
    max_total_tokens: int = DEFAULT_OUTER_MAX_TOTAL_TOKENS
    per_tool_timeout_seconds: float | None = None
    min_remaining_wall_seconds: float = 0.5
    max_visual_followup_retries: int = 1
    max_web_search_calls_per_turn: int | None = None
    max_visual_schema_retries: int = 2
    max_visual_blocks_per_turn: int = 3
    max_concurrent_subagents: int = DEFAULT_MAX_CONCURRENT_SUBAGENTS
    tool_output_budget: _masking.ToolOutputBudget = PER_TOOL_OUTPUT_BUDGET
    context_window_tokens: int | None = None
    observation_mask_watermark_chars: int | None = None

DEFAULT_REACT_BUDGET = BoundedReActBudget()

@dataclass
class ReActStepRecord:
    round_no: int
    tool_call_id: str
    tool_name: str
    side_effect_level: str
    status: str  # "ok" | "error" | "pending_approval" | "rendered" | "duplicate_skipped"
    elapsed_ms: float
    truncated: bool = False
    error_code: str | None = None
    idempotency_key: str | None = None
    arguments_preview: str = ""
    result_preview: str = ""
    ui_result_summary: str = ""
    tool_target: str = ""
    validation_fields: list[str] = field(default_factory=list)
    memory_event: dict[str, Any] | None = None
    project_import: dict[str, Any] | None = None
    imported_project_id: int | None = None
    config_cards: list[dict[str, Any]] = field(default_factory=list)
    client_effects: list[dict[str, Any]] = field(default_factory=list)
    visual_blocks: list[dict[str, Any]] = field(default_factory=list)
    evidence_sources: list[dict[str, Any]] = field(default_factory=list)
    observation_preview: dict[str, Any] | None = None
    plan_update: dict[str, Any] | None = None
    subagent_meta: dict[str, Any] | None = None
    preview_truncated: bool = False


@dataclass
class BoundedReActOutcome:
    final_result: LLMCallResult
    final_text: str
    rounds_used: int
    tool_calls_executed: int
    total_tokens_used: int
    stop_reason: str  # "completed" | "max_rounds_reached" | "tool_budget_exhausted" | "token_budget_exhausted" | "wall_time_exhausted" | "llm_error"
    steps: list[ReActStepRecord] = field(default_factory=list)
    visual_blocks: list[dict[str, Any]] = field(default_factory=list)
    visual_warnings: list[str] = field(default_factory=list)
    proposal_blocks: list[dict[str, Any]] = field(default_factory=list)
    memory_events: list[dict[str, Any]] = field(default_factory=list)
    project_import: dict[str, Any] | None = None
    config_cards: list[dict[str, Any]] = field(default_factory=list)
    client_effects: list[dict[str, Any]] = field(default_factory=list)
    evidence_sources: list[dict[str, Any]] = field(default_factory=list)
    messages_history: list[dict[str, Any]] = field(default_factory=list)
    non_visual_tool_calls_executed: int = 0
    budget_tokens_used: int = 0
    active_plan: dict[str, Any] | None = None
    obs_masking_count: int = 0


LLMCaller = Callable[
    [list[dict[str, Any]], Sequence[Mapping[str, Any]] | None, str | None, int],
    Awaitable[LLMCallResult],
]

_BUDGET_EXHAUSTED_GUIDANCE = (
    "Tool or round budget reached. Synthesize the final prose answer directly now "
    "without calling any further tools."
)


_NON_ERR_FALSE_OK = frozenset({"pending_approval", "queued", "deferred", "degraded_no_llm"})


def _is_tool_error(raw: Any) -> bool:
    st = str(raw.get("status") or "").strip().lower() if isinstance(raw, Mapping) else ""
    return isinstance(raw, Mapping) and (st == "error" or (raw.get("ok") is False and st not in _NON_ERR_FALSE_OK))


async def execute_single_agent_tool(
    session_factory: async_sessionmaker[AsyncSession],
    ctx: AgentToolContext,
    *,
    tc_id: str,
    tc_name: str,
    tc_arguments: str | Mapping[str, Any],
    round_no: int,
    registry: Mapping[str, AgentToolSpec],
    budget: BoundedReActBudget,
) -> tuple[dict[str, Any], ReActStepRecord, dict[str, Any] | None]:
    """Validate and execute one agent tool call safely, returning `(wire_msg, step_record, proposal_block)`."""
    t0 = time.monotonic()
    arg_preview = format_tool_args_telemetry(tc_arguments)
    tool_target = extract_tool_target(tc_name, tc_arguments)

    spec = registry.get(tc_name)
    if spec is None:
        err_payload = {
            "ok": False, "status": "error", "error_code": "unknown_or_forbidden_tool",
            "tool": tc_name, "allowed_tools": sorted(registry.keys()),
            "recovery_hint": "Only whitelisted tools in `allowed_tools` may be invoked.",
        }
        elapsed = round((time.monotonic() - t0) * 1000.0, 2)
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(err_payload, ensure_ascii=False)},
            ReActStepRecord(
                round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, tool_target=tool_target,
                side_effect_level="FORBIDDEN", status="error", elapsed_ms=elapsed, error_code="unknown_or_forbidden_tool",
                arguments_preview=arg_preview,
                result_preview=format_tool_result_telemetry(tc_name, err_payload, status="error", error_code="unknown_or_forbidden_tool"),
                ui_result_summary=summarize_tool_result(tc_name, err_payload, status="error", error_code="unknown_or_forbidden_tool"),
            ),
            None,
        )

    parsed_args, val_error = validate_tool_arguments(spec, tc_arguments)
    if val_error is not None or parsed_args is None:
        elapsed = round((time.monotonic() - t0) * 1000.0, 2)
        v_code = str((val_error or {}).get("error_code") or "invalid_tool_arguments")
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(val_error, ensure_ascii=False)},
            ReActStepRecord(
                round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, tool_target=tool_target,
                side_effect_level=spec.side_effect_level, status="error", elapsed_ms=elapsed, error_code=v_code,
                validation_fields=extract_validation_fields(val_error),
                arguments_preview=format_tool_args_telemetry(tc_arguments, error_code=v_code),
                result_preview=format_tool_result_telemetry(tc_name, val_error, status="error", error_code=v_code),
                ui_result_summary=summarize_tool_result(tc_name, val_error, status="error", error_code=v_code),
            ),
            None,
        )

    eff_side_effect = resolve_effective_side_effect_level(tc_name, tc_arguments, spec)
    call_ctx = replace(ctx, tool_call_id=tc_id)
    idem_key, tool_timeout = spec.compute_idempotency_key(call_ctx, parsed_args), (spec.timeout_seconds if spec.timeout_seconds is not None else budget.per_tool_timeout_seconds)
    try:
        async with (asyncio.timeout(tool_timeout) if tool_timeout is not None else nullcontext()):
            async with session_factory() as tool_session:
                if tc_name == "deep_dive_project_source":
                    from app.ai.harness.subagents.project_deep_dive import use_subagent_session_factory
                    with use_subagent_session_factory(session_factory):
                        raw_out = await spec.handler(tool_session, call_ctx, parsed_args)
                else:
                    raw_out = await spec.handler(tool_session, call_ctx, parsed_args)
                sess_info = getattr(tool_session, "info", None)
                should_commit = not _is_tool_error(raw_out) and (
                    eff_side_effect in ("PROPOSAL_WRITE", "AUTONOMOUS_MEMORY_WRITE")
                    or (isinstance(sess_info, Mapping) and bool(sess_info.get("commit_audit_events")))
                )
                await (tool_session.commit() if should_commit else tool_session.rollback())
    except TimeoutError:
        elapsed = round((time.monotonic() - t0) * 1000.0, 2)
        timeout_obs = {
            "ok": False,
            "status": "error",
            "error_code": "tool_timeout",
            "tool": tc_name,
            "timeout_seconds": tool_timeout,
            "recovery_hint": "Narrow the search query or line range, or synthesize from available evidence.",
        }
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(timeout_obs, ensure_ascii=False)},
            ReActStepRecord(
                round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, tool_target=tool_target,
                side_effect_level=spec.side_effect_level, status="error", elapsed_ms=elapsed,
                error_code="tool_timeout", idempotency_key=idem_key,
                arguments_preview=arg_preview,
                result_preview=format_tool_result_telemetry(tc_name, timeout_obs, status="error", error_code="tool_timeout"),
                ui_result_summary=summarize_tool_result(tc_name, timeout_obs, status="error", error_code="tool_timeout"),
            ),
            None,
        )
    except Exception as exc:
        elapsed = round((time.monotonic() - t0) * 1000.0, 2)
        clean_msg = scrub_chat_secrets(str(exc)).scrubbed_text[:300]
        err_obs = {
            "ok": False,
            "status": "error",
            "error_code": "tool_execution_failed",
            "tool": tc_name,
            "reason": type(exc).__name__,
            "message": clean_msg or type(exc).__name__,
            "recovery_hint": "Adjust parameters or continue with existing context.",
        }
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(err_obs, ensure_ascii=False)},
            ReActStepRecord(
                round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, tool_target=tool_target,
                side_effect_level=spec.side_effect_level, status="error", elapsed_ms=elapsed,
                error_code="tool_execution_failed", idempotency_key=idem_key,
                arguments_preview=arg_preview,
                result_preview=format_tool_result_telemetry(tc_name, err_obs, status="error", error_code="tool_execution_failed"),
                ui_result_summary=summarize_tool_result(tc_name, err_obs, status="error", error_code="tool_execution_failed"),
            ),
            None,
        )

    elapsed = round((time.monotonic() - t0) * 1000.0, 2)
    if eff_side_effect == "READ_ONLY" and isinstance(raw_out, dict) and _is_tool_error(raw_out):
        raw_out = source_read_error(call_ctx, tc_name, raw_out)
    proposal_block = raw_out.pop("_ui_proposal_block", None) if isinstance(raw_out, dict) else None
    subagent_meta = raw_out.pop("_subagent_trace_meta", None) if isinstance(raw_out, dict) else None
    memory_event = raw_out.pop("_ui_memory_event", None) if isinstance(raw_out, dict) else None
    project_import_payload = raw_out.pop("_ui_project_import", None) if isinstance(raw_out, dict) else None
    plan_update = raw_out.pop("_plan_update", None) if isinstance(raw_out, dict) else None
    raw_cfg_cards = raw_out.pop("_ui_config_card", None) if isinstance(raw_out, dict) else None
    cfg_cards = [c for c in raw_cfg_cards if isinstance(c, dict)] if isinstance(raw_cfg_cards, list) else ([raw_cfg_cards] if isinstance(raw_cfg_cards, dict) else [])
    raw_effects = raw_out.pop("_client_effects", None) if isinstance(raw_out, dict) else None
    client_effects = [e for e in raw_effects if isinstance(e, dict)] if isinstance(raw_effects, list) else []
    raw_vis = raw_out.pop("_ui_visual_block", None) if isinstance(raw_out, dict) else None
    visual_blocks = [v for v in raw_vis if isinstance(v, dict)] if isinstance(raw_vis, list) else ([raw_vis] if isinstance(raw_vis, dict) else [])
    status = "error" if _is_tool_error(raw_out) else str((raw_out.get("status") if isinstance(raw_out, Mapping) else None) or ("ok" if (raw_out.get("ok", True) if isinstance(raw_out, Mapping) else True) else "error"))
    error_code = str(raw_out["error_code"]) if isinstance(raw_out, dict) and raw_out.get("error_code") else None
    raw_pid = raw_out.get("project_id") if isinstance(raw_out, Mapping) else None
    imported_pid = (
        int(raw_pid)
        if (
            isinstance(raw_out, Mapping)
            and raw_out.get("ok", True)
            and isinstance(raw_pid, int)
            and not isinstance(raw_pid, bool)
            and raw_pid > 0
            and (
                (tc_name == "propose_resource_change" and raw_out.get("kind") == "project")
                or (tc_name == "run_workflow" and raw_out.get("workflow") == "ingest")
            )
        )
        else None
    )

    serialized = source_json(raw_out)
    bounded = _masking.bound_tool_output(
        serialized,
        **_masking.extract_provenance_from_output(raw_out),
        budget=_masking.resolve_tool_output_budget(tc_name, raw_out, default_budget=budget.tool_output_budget),
    )
    res_prev, res_prev_truncated = format_tool_result_telemetry_with_truncation(tc_name, raw_out, status=status, error_code=error_code)
    return (
        {"role": "tool", "tool_call_id": tc_id, "content": bounded.content},
        ReActStepRecord(
            round_no=round_no,
            tool_call_id=tc_id,
            tool_name=tc_name, tool_target=extract_tool_target(tc_name, tc_arguments, raw_out if isinstance(raw_out, Mapping) else None),
            side_effect_level=eff_side_effect,
            status=status,
            elapsed_ms=elapsed,
            truncated=bounded.truncated,
            error_code=error_code, validation_fields=extract_validation_fields(raw_out) if status == "error" else [],
            idempotency_key=idem_key,
            arguments_preview=format_tool_args_telemetry(tc_arguments, error_code=error_code),
            result_preview=res_prev,
            preview_truncated=res_prev_truncated,
            ui_result_summary=summarize_tool_result(tc_name, raw_out, status=status, error_code=error_code),
            observation_preview=build_observation_preview(
                tc_name, raw_out, status=status, error_code=error_code, total_bytes=len(serialized.encode("utf-8")),
            ),
            memory_event=memory_event if isinstance(memory_event, dict) else None,
            project_import=project_import_payload if isinstance(project_import_payload, dict) else None,
            imported_project_id=imported_pid,
            config_cards=cfg_cards,
            client_effects=client_effects,
            visual_blocks=visual_blocks,
            evidence_sources=extract_tool_evidence_sources(tc_name, raw_out, project_id=call_ctx.project_id),
            plan_update=plan_update if isinstance(plan_update, dict) else None,
            subagent_meta=subagent_meta if isinstance(subagent_meta, dict) else None,
        ),
        proposal_block,
    )


def _estimate_turn_tokens(
    res: LLMCallResult, msgs: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None,
) -> int:
    usage = res.usage or {}
    tot = int(usage.get("total_tokens") or 0)
    if tot > 0:
        return tot
    pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    if pt + ct > 0:
        return pt + ct
    est_in = DEFAULT_TOKEN_COUNTER.count_messages(list(msgs), tools=tools).tokens
    est_out = max(1, len(res.content or "") // 4) + sum(len(tc.arguments or "") // 4 for tc in (res.tool_calls or ()))
    return est_in + est_out


def _estimate_round_budget_tokens(
    res: LLMCallResult, msgs: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] | None, *, base_prompt_tokens: int = 0,
) -> tuple[int, int, int]:
    """Return `(raw_turn_tokens, incremental_budget_tokens, prompt_tokens)` without double-counting cached prefixes."""
    raw, usage = _estimate_turn_tokens(res, msgs, tools), (res.usage or {})
    pt, ct, tot = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), int(usage.get("total_tokens") or 0)
    if pt <= 0 and ct <= 0 and tot > 0:
        return raw, raw, base_prompt_tokens
    if pt <= 0:
        pt = DEFAULT_TOKEN_COUNTER.count_messages(list(msgs), tools=tools).tokens
        ct = ct if ct > 0 else max(0, raw - pt)
    elif ct <= 0 and tot > pt:
        ct = tot - pt
    cached = max(int(usage.get("cached_tokens") or 0), int((res.meta or {}).get("cached_tokens") or 0))
    cache_explicit = ("cached_tokens" in usage) or bool((res.meta or {}).get("cache_reported")) or (cached > 0)
    overlap = min(pt, max(0, cached)) if cache_explicit else min(pt, max(0, base_prompt_tokens))
    return raw, max(0, pt - overlap) + max(0, ct), pt


def _normalize_visual_title(title: Any) -> str:
    return " ".join(str(title or "").strip().lower().split())


def _canonical_tool_signature(tc_name: str, tc_arguments: str | Mapping[str, Any]) -> tuple[str, str]:
    if isinstance(tc_arguments, Mapping):
        try:
            canon = json.dumps(dict(tc_arguments), ensure_ascii=False, sort_keys=True)
        except Exception:
            canon = str(tc_arguments)
    elif isinstance(tc_arguments, str):
        try:
            parsed = json.loads(tc_arguments)
            canon = json.dumps(parsed, ensure_ascii=False, sort_keys=True)
        except Exception:
            canon = tc_arguments.strip()
    else:
        canon = str(tc_arguments)
    return (tc_name, canon)


def _extract_visual_dedup_key(tc_name: str, tc_arguments: str | Mapping[str, Any]) -> tuple[str, str]:
    args_dict: Mapping[str, Any] | None = None
    if isinstance(tc_arguments, Mapping):
        args_dict = tc_arguments
    elif isinstance(tc_arguments, str):
        try:
            parsed = json.loads(tc_arguments)
            if isinstance(parsed, Mapping):
                args_dict = parsed
        except Exception:
            args_dict = None
    if args_dict is not None:
        if tc_name == "render_visual":
            kind = str(args_dict.get("kind") or "").strip()
            raw_spec = args_dict.get("spec")
            if isinstance(raw_spec, str):
                try:
                    raw_spec = json.loads(raw_spec)
                except Exception:
                    raw_spec = None
            spec = raw_spec if isinstance(raw_spec, Mapping) else args_dict
            norm_title = _normalize_visual_title(spec.get("title") if isinstance(spec, Mapping) else "")
            if norm_title:
                return (f"render_visual:{kind}", norm_title)
            return (f"render_visual:{kind}", _canonical_tool_signature(tc_name, tc_arguments)[1])
        norm_title = _normalize_visual_title(args_dict.get("title"))
        if norm_title:
            return (tc_name, norm_title)
    return _canonical_tool_signature(tc_name, tc_arguments)


def execute_visual_render_call(
    tc_name: str,
    tc_arguments: str | Mapping[str, Any],
    *,
    sources: Sequence[Mapping[str, Any]],
    position: int,
    fallback_validator: Callable[..., tuple[dict[str, Any] | None, str | None]] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | str | None]:
    """Validate and materialize either generic `render_visual(kind, spec)` or legacy `render_*` calls."""
    if tc_name == "render_visual":
        from app.ai.harness.tools.generic.visual_tool import execute_render_visual_arguments

        return execute_render_visual_arguments(
            tc_arguments, sources, position, fallback_validator=fallback_validator,
        )
    if fallback_validator is None:
        return None, f"visual_validator_unavailable:{tc_name}"
    return fallback_validator(tc_name, tc_arguments, list(sources), position)


def _extract_allowed_tool_names(tools: Sequence[Mapping[str, Any]]) -> set[str]:
    names: set[str] = set()
    for item in tools:
        if not isinstance(item, Mapping):
            continue
        fn = item.get("function")
        if isinstance(fn, Mapping) and isinstance(fn.get("name"), str) and fn["name"]:
            names.add(fn["name"])
        elif isinstance(item.get("name"), str) and item["name"]:
            names.add(item["name"])
    return names


def _append_synthetic_observation(
    *,
    tool_wire_msgs: list[dict[str, Any]],
    steps: list[ReActStepRecord],
    step_observations: list[dict[str, Any]],
    round_no: int,
    tc_id: str,
    tc_name: str,
    side_effect_level: str,
    step_status: str | None,
    obs_status: str,
    payload: Mapping[str, Any],
    error_code: str | None = None,
    elapsed_ms: float = 0.0,
    on_step: Callable[[ReActStepRecord], None] | None = None,
    tool_target: str = "",
    validation_fields: Sequence[str] = (),
    arguments_preview: str = "",
    result_preview: str = "",
) -> None:
    content = json.dumps(dict(payload), ensure_ascii=False)
    tool_wire_msgs.append({"role": "tool", "tool_call_id": tc_id, "content": content})
    step_rec: ReActStepRecord | None = None
    if step_status is not None:
        step_rec = ReActStepRecord(
            round_no=round_no,
            tool_call_id=tc_id,
            tool_name=tc_name,
            tool_target=tool_target,
            side_effect_level=side_effect_level,
            status=step_status,
            elapsed_ms=elapsed_ms,
            error_code=error_code,
            validation_fields=list(validation_fields),
            arguments_preview=arguments_preview,
            result_preview=result_preview,
        )
        steps.append(step_rec)
    step_observations.append(
        build_tool_observation_entry(
            tool_call_id=tc_id,
            tool_name=tc_name,
            side_effect_level=side_effect_level,
            status=obs_status,
            error_code=error_code,
            truncated=False,
            elapsed_ms=elapsed_ms,
            content=content,
        )
    )
    if step_rec is not None and on_step is not None:
        on_step(step_rec)


def _sanitize_tool_call_wire(tc: Any) -> dict[str, Any]:
    wire = tc.to_wire()
    fn = wire.get("function") if isinstance(wire, dict) else None
    raw_args = fn.get("arguments") if isinstance(fn, dict) else None
    if isinstance(raw_args, str):
        try:
            json.loads(raw_args)
        except Exception:
            fn["arguments"] = json.dumps({"_raw_invalid_arguments": raw_args[:500]}, ensure_ascii=False)
    return wire


def _strip_transient_reasoning(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        ({k: v for k, v in m.items() if k != "reasoning_content"} if "reasoning_content" in m else dict(m))
        for m in messages
    ]


def _is_readonly_unlock_blocked(
    ctx: AgentToolContext,
    tc_name: str,
    tc_arguments: Any,
    *,
    violation_seen: bool,
    prior_calls: int,
    batch_size: int,
) -> bool:
    """Prevent ReAct self-escalation unlocking `session.write_mode='normal'` during a readonly session."""
    if getattr(ctx, "session_write_mode", "normal") != "readonly" or tc_name != "propose_settings_patch":
        return False
    args: dict[str, Any] = {}
    if isinstance(tc_arguments, Mapping):
        args = dict(tc_arguments)
    elif isinstance(tc_arguments, str):
        try:
            parsed = json.loads(tc_arguments)
            if isinstance(parsed, Mapping):
                args = dict(parsed)
        except Exception:
            args = {}
    if args.get("path") != "session.write_mode" or str(args.get("value") or "").strip().lower() == "readonly":
        return False
    return bool(violation_seen or prior_calls > 0 or batch_size > 1)
