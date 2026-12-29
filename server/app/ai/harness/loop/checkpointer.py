"""Zero-ORM durable checkpoint serialization, JSONB-canonical SHA-256, HITL resume, and Time-Travel diffing (G2)."""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from decimal import Decimal
from typing import Any
from uuid import uuid4

from app.ai.harness.loop.plan_state import format_unfinished_plan_recitation
from app.ai.telemetry.diagnostics import redact_sensitive_text

CHECKPOINT_STATE_SCHEMA_VERSION = 1

# Only genuine secret/credential keys are redacted — never domain identifiers like `session_id`
# or protocol counters like `fencing_token` / `token_budget`.
_EXACT_SECRET_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "proxy_authorization",
        "password",
        "passwd",
        "secret",
        "client_secret",
        "private_key",
        "cookie",
        "set_cookie",
        "access_token",
        "refresh_token",
        "id_token",
        "session_token",
        "auth_token",
        "bearer_token",
        "github_token",
        "pat",
    }
)


class CheckpointIntegrityError(ValueError):
    """Raised fail-closed when a persisted checkpoint fails SHA-256 integrity verification."""


def new_checkpoint_id() -> str:
    return f"ckpt_{uuid4().hex[:24]}"


def _is_secret_key(key: str) -> bool:
    low = key.strip().lower().replace("-", "_")
    if low in _EXACT_SECRET_KEYS:
        return True
    if low.endswith(("_api_key", "_secret", "_password", "_private_key", "_access_token", "_refresh_token")):
        return True
    return False


def _strip_transient_fields(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, Mapping):
            continue
        cleaned.append({k: v for k, v in msg.items() if k != "reasoning_content"})
    return cleaned


def _canonicalize_number(val: int | float | Decimal) -> int | float | None:
    """Normalize numbers so Python -> PostgreSQL JSONB -> Python round-trips byte-identically."""
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, Decimal):
        if not val.is_finite():
            return None
        dec = val.normalize()
        if dec == 0:
            return 0
        if dec == dec.to_integral_value():
            return int(dec)
        return float(dec)
    if not math.isfinite(val):
        return None
    if val == 0.0:
        return 0
    if val.is_integer():
        return int(val)
    return float(val)


def _scrub_and_canonicalize(value: Any, *, key_name: str | None = None) -> Any:
    """Scrub secrets & NUL bytes and canonicalize JSONB types without mutating typed collections."""
    if key_name is not None and _is_secret_key(key_name):
        return "[REDACTED]" if value not in (None, "") else value
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return _canonicalize_number(value)
    if isinstance(value, str):
        return redact_sensitive_text(value.replace("\x00", ""))
    if isinstance(value, Mapping):
        return {
            str(k).replace("\x00", ""): _scrub_and_canonicalize(v, key_name=str(k))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scrub_and_canonicalize(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_scrub_and_canonicalize(item) for item in value), key=lambda x: json.dumps(x, sort_keys=True, default=str))
    return redact_sensitive_text(str(value).replace("\x00", ""))


def sanitize_checkpoint_value(value: Any) -> Any:
    """Redact secrets & NUL bytes and canonicalize JSONB-safe primitives."""
    return _scrub_and_canonicalize(value)


def sanitize_checkpoint_state(state_json: Mapping[str, Any]) -> dict[str, Any]:
    """Produce a redacted, PG-JSONB-safe, deterministic copy of `state_json`."""
    raw = dict(state_json or {})
    if isinstance(raw.get("messages_history"), list):
        raw["messages_history"] = _strip_transient_fields(raw["messages_history"])
    sanitized = _scrub_and_canonicalize(raw)
    return sanitized if isinstance(sanitized, dict) else {}


def _hash_normalize(value: Any) -> Any:
    """Normalize numeric representations for byte-identical SHA-256 across PG JSONB round-trips."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        norm = _canonicalize_number(value)
        if norm is None:
            return None
        if isinstance(norm, int):
            return norm
        dec = Decimal(str(norm)).normalize()
        if dec == dec.to_integral_value():
            return int(dec)
        return float(dec)
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, Mapping):
        return {str(k): _hash_normalize(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_hash_normalize(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_hash_normalize(item) for item in value), key=lambda x: json.dumps(x, sort_keys=True, default=str))
    return str(value)


def compute_checkpoint_sha256(state_json: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 digest invariant across PostgreSQL JSONB encode/decode."""
    normalized = _hash_normalize(state_json)
    canonical = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_checkpoint_integrity(checkpoint: Mapping[str, Any]) -> bool:
    """Return True iff `checkpoint['state_sha256']` matches canonical digest of `checkpoint['state_json']`."""
    expected = str(checkpoint.get("state_sha256") or "").strip().lower()
    state = checkpoint.get("state_json")
    if not expected or not isinstance(state, Mapping):
        return False
    return compute_checkpoint_sha256(state) == expected


def verify_and_extract_resume_state(checkpoint: Mapping[str, Any]) -> dict[str, Any]:
    """Verify SHA-256 integrity fail-closed and return a deep-copied state dict ready for resume/fork."""
    if not verify_checkpoint_integrity(checkpoint):
        ckpt_id = str(checkpoint.get("checkpoint_id") or "unknown")
        raise CheckpointIntegrityError(f"Checkpoint {ckpt_id} failed SHA-256 integrity check.")
    return deepcopy(dict(checkpoint["state_json"]))


def build_react_checkpoint_state(
    *,
    working_messages: Sequence[Mapping[str, Any]],
    rounds_used: int,
    tool_calls_executed: int,
    non_visual_tool_calls_executed: int,
    total_tokens: int,
    budget_tokens: int,
    base_prompt_tokens: int,
    seen_tool_signatures: Sequence[tuple[str, str]] | set[tuple[str, str]],
    tool_name_counts: Mapping[str, int],
    evidence_sources: Sequence[Mapping[str, Any]] = (),
    proposal_blocks: Sequence[Mapping[str, Any]] = (),
    visual_blocks: Sequence[Mapping[str, Any]] = (),
    stop_reason: str | None = None,
    final_text: str | None = None,
    workflow_snapshot: Mapping[str, Any] | None = None,
    active_plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Capture minimal deterministic ReAct execution state required to resume without re-running prior rounds."""
    sorted_sigs = sorted([list(sig) for sig in seen_tool_signatures])
    msgs_copy = _strip_transient_fields(working_messages)
    clean_final = (final_text or "").strip()
    if clean_final:
        last_msg = msgs_copy[-1] if msgs_copy else None
        if not (isinstance(last_msg, Mapping) and last_msg.get("role") == "assistant" and str(last_msg.get("content") or "").strip() == clean_final):
            msgs_copy.append({"role": "assistant", "content": clean_final})
    payload: dict[str, Any] = {
        "schema_version": CHECKPOINT_STATE_SCHEMA_VERSION,
        "messages_history": msgs_copy,
        "rounds_used": max(0, int(rounds_used)),
        "tool_calls_executed": max(0, int(tool_calls_executed)),
        "non_visual_tool_calls_executed": max(0, int(non_visual_tool_calls_executed)),
        "total_tokens": max(0, int(total_tokens)),
        "budget_tokens": max(0, int(budget_tokens)),
        "base_prompt_tokens": max(0, int(base_prompt_tokens)),
        "seen_tool_signatures": sorted_sigs,
        "tool_name_counts": {str(k): int(v) for k, v in sorted(tool_name_counts.items())},
        "evidence_sources": [dict(s) for s in evidence_sources if isinstance(s, Mapping)],
        "proposal_blocks": [dict(p) for p in proposal_blocks if isinstance(p, Mapping)],
        "visual_blocks": [dict(v) for v in visual_blocks if isinstance(v, Mapping)],
        "stop_reason": stop_reason,
    }
    if clean_final:
        payload["final_text"] = clean_final
    if workflow_snapshot is not None:
        payload["workflow_snapshot"] = dict(workflow_snapshot)
    if isinstance(active_plan, Mapping):
        payload["active_plan"] = dict(active_plan)
    return sanitize_checkpoint_state(payload)


def extract_pending_approval_ids(proposal_blocks: Sequence[Mapping[str, Any]]) -> list[int]:
    """Extract persisted `ToolInvocation.id` values from pending HITL proposal blocks."""
    out: list[int] = []
    for blk in proposal_blocks:
        if not isinstance(blk, Mapping):
            continue
        raw_id = blk.get("invocation_id") or blk.get("tool_invocation_id") or blk.get("id")
        if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0:
            if raw_id not in out:
                out.append(raw_id)
    return out


def init_react_counters_from_resume(resume_state: Mapping[str, Any]) -> dict[str, Any]:
    """Hydrate ReAct loop accumulators (including visual dedup keys & proposals) from verified checkpoint."""
    raw_msgs = resume_state.get("messages_history")
    working_messages = [dict(m) for m in raw_msgs if isinstance(m, Mapping)] if isinstance(raw_msgs, list) else []
    raw_sigs = resume_state.get("seen_tool_signatures") or []
    seen_sigs: set[tuple[str, str]] = set()
    for item in raw_sigs:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            seen_sigs.add((str(item[0]), str(item[1])))
    raw_counts = resume_state.get("tool_name_counts") or {}
    counts = {str(k): max(0, int(v)) for k, v in raw_counts.items() if isinstance(v, int) and not isinstance(v, bool)} if isinstance(raw_counts, Mapping) else {}
    raw_ev = resume_state.get("evidence_sources") or []
    ev_sources = [dict(e) for e in raw_ev if isinstance(e, Mapping)] if isinstance(raw_ev, list) else []
    raw_vis = resume_state.get("visual_blocks") or []
    vis_blocks = [dict(v) for v in raw_vis if isinstance(v, Mapping)] if isinstance(raw_vis, list) else []
    raw_props = resume_state.get("proposal_blocks") or []
    prop_blocks = [dict(p) for p in raw_props if isinstance(p, Mapping)] if isinstance(raw_props, list) else []
    seen_visual_keys: set[tuple[str, str]] = set()
    for blk in vis_blocks:
        btype = str(blk.get("type") or "").strip()
        title = " ".join(str(blk.get("title") or "").strip().lower().split())
        if btype and title:
            seen_visual_keys.add((btype, title))
    raw_plan = resume_state.get("active_plan")
    active_plan = deepcopy(dict(raw_plan)) if isinstance(raw_plan, Mapping) else None
    return {
        "working_messages": working_messages,
        "rounds_used": max(0, int(resume_state.get("rounds_used") or 0)),
        "tool_calls_executed": max(0, int(resume_state.get("tool_calls_executed") or 0)),
        "non_visual_tool_calls_executed": max(0, int(resume_state.get("non_visual_tool_calls_executed") or 0)),
        "total_tokens": max(0, int(resume_state.get("total_tokens") or 0)),
        "budget_tokens": max(0, int(resume_state.get("budget_tokens") or 0)),
        "base_prompt_tokens": max(0, int(resume_state.get("base_prompt_tokens") or 0)),
        "seen_tool_signatures": seen_sigs,
        "tool_name_counts": counts,
        "evidence_sources": ev_sources,
        "visual_blocks": vis_blocks,
        "proposal_blocks": prop_blocks,
        "seen_visual_keys": seen_visual_keys,
        "active_plan": active_plan,
    }


def apply_hitl_resolution_to_state(
    state_json: Mapping[str, Any],
    *,
    invocation_id: int,
    tool_name: str,
    decision: str,
    result_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a DB-verified approved/rejected HITL resolution into a checkpoint copy for clean resume."""
    updated = deepcopy(dict(state_json))
    msgs = list(updated.get("messages_history") or [])
    summary = {
        "event": "hitl_approval_resolved",
        "invocation_id": int(invocation_id),
        "tool": str(tool_name),
        "decision": str(decision).upper(),
        "result": dict(result_payload) if isinstance(result_payload, Mapping) else {},
    }
    plan_note = format_unfinished_plan_recitation(
        updated.get("active_plan") if isinstance(updated.get("active_plan"), Mapping) else None,
        context="hitl_resume",
    )
    resume_content = (
        f"[HITL_RESOLUTION] Tool invocation #{invocation_id} (`{tool_name}`) was "
        f"{summary['decision']}. Result: {json.dumps(summary['result'], ensure_ascii=False)}. "
        "Continue from the checkpointed state without repeating already-completed tool calls."
    )
    if plan_note:
        resume_content = f"{resume_content}\n{plan_note}"
    msgs.append({"role": "user", "content": resume_content})
    updated["messages_history"] = msgs
    updated["last_hitl_resolution"] = summary
    return sanitize_checkpoint_state(updated)


def compute_checkpoint_diff(
    parent_state: Mapping[str, Any],
    child_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Summarize state delta between a parent checkpoint and a forked/resumed child checkpoint."""
    p_msgs = parent_state.get("messages_history") if isinstance(parent_state.get("messages_history"), list) else []
    c_msgs = child_state.get("messages_history") if isinstance(child_state.get("messages_history"), list) else []
    changed_keys = sorted(
        k for k in (set(parent_state.keys()) | set(child_state.keys()))
        if parent_state.get(k) != child_state.get(k)
    )
    return {
        "changed_keys": changed_keys,
        "messages_before": len(p_msgs),
        "messages_after": len(c_msgs),
        "messages_delta": len(c_msgs) - len(p_msgs),
        "rounds_before": int(parent_state.get("rounds_used") or 0),
        "rounds_after": int(child_state.get("rounds_used") or 0),
        "tool_calls_before": int(parent_state.get("tool_calls_executed") or 0),
        "tool_calls_after": int(child_state.get("tool_calls_executed") or 0),
    }


async def emit_react_checkpoint(
    on_checkpoint: Any,
    *,
    working_messages: Sequence[Mapping[str, Any]],
    rounds_used: int,
    tool_calls_executed: int,
    non_visual_tool_calls_executed: int,
    total_tokens: int,
    budget_tokens: int,
    base_prompt_tokens: int,
    seen_tool_signatures: set[tuple[str, str]],
    tool_name_counts: Mapping[str, int],
    evidence_sources: Sequence[Mapping[str, Any]],
    proposal_blocks: Sequence[Mapping[str, Any]],
    visual_blocks: Sequence[Mapping[str, Any]],
    node_kind: str,
    status: str,
    step_no: int,
    stop_reason: str | None = None,
    final_text: str | None = None,
    active_plan: Mapping[str, Any] | None = None,
) -> str | None:
    """Build and emit a redacted checkpoint snapshot to `on_checkpoint` when configured."""
    if on_checkpoint is None:
        return None
    state = build_react_checkpoint_state(
        working_messages=working_messages,
        rounds_used=rounds_used,
        tool_calls_executed=tool_calls_executed,
        non_visual_tool_calls_executed=non_visual_tool_calls_executed,
        total_tokens=total_tokens,
        budget_tokens=budget_tokens,
        base_prompt_tokens=base_prompt_tokens,
        seen_tool_signatures=seen_tool_signatures,
        tool_name_counts=tool_name_counts,
        evidence_sources=evidence_sources,
        proposal_blocks=proposal_blocks,
        visual_blocks=visual_blocks,
        stop_reason=stop_reason,
        final_text=final_text,
        active_plan=active_plan,
    )
    approvals = extract_pending_approval_ids(proposal_blocks)
    return await on_checkpoint(
        state,
        node_kind=node_kind,
        status=status,
        step_no=step_no,
        pending_approval_ids=approvals,
    )


def check_resume_budget_preconditions(
    *,
    rem_wall: float | None,
    min_remaining_wall_seconds: float,
    rounds_used: int,
    non_visual_tool_calls_executed: int,
    budget_tokens: int,
    max_rounds: int | None,
    max_tool_calls: int | None,
    max_total_tokens: int,
) -> str | None:
    """Return a stop reason if a resumed checkpoint has already exhausted outer physical/explicit budgets."""
    if rem_wall is not None and rem_wall < min_remaining_wall_seconds:
        return "wall_time_exhausted"
    if max_rounds is not None and rounds_used >= max_rounds:
        return "max_rounds_reached"
    if max_tool_calls is not None and non_visual_tool_calls_executed >= max_tool_calls:
        return "tool_budget_exhausted"
    if budget_tokens >= max_total_tokens:
        return "token_budget_exhausted"
    return None


__all__ = [
    "CHECKPOINT_STATE_SCHEMA_VERSION",
    "CheckpointIntegrityError",
    "apply_hitl_resolution_to_state",
    "build_react_checkpoint_state",
    "check_resume_budget_preconditions",
    "compute_checkpoint_diff",
    "compute_checkpoint_sha256",
    "emit_react_checkpoint",
    "extract_pending_approval_ids",
    "init_react_counters_from_resume",
    "new_checkpoint_id",
    "sanitize_checkpoint_state",
    "sanitize_checkpoint_value",
    "verify_and_extract_resume_state",
    "verify_checkpoint_integrity",
]
