"""Multi-step ReAct trajectory capture & persistence utilities (R1)."""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.diagnostics import redact_sensitive_payload, redact_sensitive_text
from app.models.trajectory import AgentTrajectory, AgentTrajectoryStep

TRAJECTORY_REDACT_MAX_ITEMS = 512
TRAJECTORY_REDACT_MAX_DEPTH = 16
_INLINE_IMAGE_DATA_URL_RE = re.compile(r"(data:image/[a-zA-Z0-9.+-]+;base64,)[A-Za-z0-9+/=\s]{64,}")


def _strip_ephemeral_image_data_urls(value: Any, *, _depth: int = 0) -> Any:
    if _depth > TRAJECTORY_REDACT_MAX_DEPTH or value is None:
        return value
    if isinstance(value, str):
        if "data:image/" in value and ";base64," in value:
            return _INLINE_IMAGE_DATA_URL_RE.sub(
                lambda m: f"{m.group(1)}[omitted_ephemeral_image len={len(m.group(0))}]",
                value,
            )
        return value
    if isinstance(value, list):
        return [_strip_ephemeral_image_data_urls(item, _depth=_depth + 1) for item in value]
    if isinstance(value, Mapping):
        return {k: _strip_ephemeral_image_data_urls(v, _depth=_depth + 1) for k, v in value.items()}
    return value


def redact_trajectory_value(value: Any) -> Any:
    """Redact secrets and ephemeral base64 images from trajectory payloads without truncating arrays."""
    if value is None:
        return None
    stripped = _strip_ephemeral_image_data_urls(value)
    if isinstance(stripped, str):
        return redact_sensitive_text(stripped)
    return redact_sensitive_payload(
        stripped,
        max_items=TRAJECTORY_REDACT_MAX_ITEMS,
        max_depth=TRAJECTORY_REDACT_MAX_DEPTH,
    )


def serialize_tool_calls(tool_calls: Sequence[Any] | None) -> list[dict[str, Any]]:
    """Serialize `ToolCallItem` or OpenAI wire dicts to canonical trajectory step format."""
    if not tool_calls:
        return []
    out: list[dict[str, Any]] = []
    for tc in tool_calls:
        if hasattr(tc, "id") and hasattr(tc, "name") and hasattr(tc, "arguments"):
            tc_id = str(tc.id or "")
            tc_name = str(tc.name or "")
            tc_args = str(tc.arguments or "")
            tc_type = str(getattr(tc, "type", "function") or "function")
        elif isinstance(tc, Mapping):
            fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
            tc_id = str(tc.get("id") or "")
            tc_name = str(tc.get("name") or fn.get("name") or "")
            raw_args = tc.get("arguments") if "arguments" in tc else fn.get("arguments")
            tc_args = raw_args if isinstance(raw_args, str) else str(raw_args or "")
            tc_type = str(tc.get("type") or "function")
        else:
            continue
        out.append(
            {
                "id": tc_id,
                "name": tc_name,
                "arguments": redact_sensitive_text(tc_args),
                "type": tc_type,
            }
        )
    return out


def build_tool_observation_entry(
    *,
    tool_call_id: str,
    tool_name: str,
    side_effect_level: str,
    status: str,
    error_code: str | None,
    truncated: bool,
    elapsed_ms: float,
    content: Any,
) -> dict[str, Any]:
    """Build a normalized, redacted tool observation dictionary for trajectory persistence."""
    safe_content = (
        redact_sensitive_text(content)
        if isinstance(content, str)
        else redact_trajectory_value(content)
    )
    return {
        "tool_call_id": str(tool_call_id),
        "tool_name": str(tool_name),
        "side_effect_level": str(side_effect_level),
        "status": str(status),
        "error_code": str(error_code) if error_code else None,
        "truncated": bool(truncated),
        "elapsed_ms": round(float(elapsed_ms or 0.0), 2),
        "content": safe_content,
    }


@dataclass
class TrajectoryStepCapture:
    step_index: int
    round_no: int
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any | None = None
    model: str | None = None
    prompt_version: str | None = None
    prompt_sha256: str | None = None
    assistant_content: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_observations: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    replayed_from_step_id: int | None = None


@dataclass
class TrajectoryCapture:
    model: str | None = None
    provider: str | None = None
    prompt_bundle_version: str | None = None
    prompt_sha256: str | None = None
    tool_schema_sha256: str | None = None
    stop_reason: str | None = None
    final_text: str | None = None
    total_tokens: int = 0
    steps_by_index: dict[int, TrajectoryStepCapture] = field(default_factory=dict)

    def record_step(
        self,
        *,
        step_index: int,
        round_no: int,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: Any | None = None,
        result: Any = None,
        model: str | None = None,
        provider: str | None = None,
        prompt_version: str | None = None,
        prompt_sha256: str | None = None,
        tool_schema_sha256: str | None = None,
        tool_observations: Sequence[Mapping[str, Any]] | None = None,
        replayed_from_step_id: int | None = None,
        reset_following: bool = False,
    ) -> TrajectoryStepCapture:
        if reset_following:
            for idx in [k for k in self.steps_by_index if k > step_index]:
                del self.steps_by_index[idx]

        res_meta = getattr(result, "meta", None) if result is not None else None
        meta_dict = res_meta if isinstance(res_meta, Mapping) else {}

        eff_model = model or meta_dict.get("reported_model") or self.model
        if eff_model is not None:
            eff_model = str(eff_model)[:200]
            self.model = eff_model
        if provider is not None:
            self.provider = str(provider)[:64]

        eff_prompt_ver = prompt_version or meta_dict.get("prompt_bundle_version") or self.prompt_bundle_version
        if eff_prompt_ver is not None:
            eff_prompt_ver = str(eff_prompt_ver)[:80]
            self.prompt_bundle_version = eff_prompt_ver

        eff_prompt_sha = prompt_sha256 or meta_dict.get("prompt_sha256") or self.prompt_sha256
        if eff_prompt_sha is not None:
            eff_prompt_sha = str(eff_prompt_sha)[:64]
            self.prompt_sha256 = eff_prompt_sha

        eff_tool_sha = tool_schema_sha256 or meta_dict.get("tool_schema_sha256") or self.tool_schema_sha256
        if eff_tool_sha is not None:
            eff_tool_sha = str(eff_tool_sha)[:64]
            self.tool_schema_sha256 = eff_tool_sha

        raw_content = getattr(result, "content", None) if result is not None else None
        safe_content = redact_sensitive_text(raw_content) if isinstance(raw_content, str) else raw_content
        raw_tcs = getattr(result, "tool_calls", None) if result is not None else None
        raw_finish = getattr(result, "finish_reason", None) if result is not None else None
        raw_usage = getattr(result, "usage", None) if result is not None else None

        safe_messages = redact_trajectory_value([dict(m) for m in messages])
        safe_tools = redact_trajectory_value([dict(t) for t in tools]) if tools is not None else None
        safe_tool_choice = redact_trajectory_value(tool_choice) if tool_choice is not None else None
        safe_usage = redact_trajectory_value(dict(raw_usage)) if isinstance(raw_usage, Mapping) else None
        safe_obs = (
            [redact_trajectory_value(dict(o)) for o in tool_observations]
            if tool_observations
            else []
        )

        step = TrajectoryStepCapture(
            step_index=int(step_index),
            round_no=int(round_no),
            messages=safe_messages if isinstance(safe_messages, list) else [],
            tools=safe_tools if isinstance(safe_tools, list) or safe_tools is None else None,
            tool_choice=safe_tool_choice,
            model=eff_model,
            prompt_version=eff_prompt_ver,
            prompt_sha256=eff_prompt_sha,
            assistant_content=safe_content,
            tool_calls=serialize_tool_calls(raw_tcs),
            tool_observations=safe_obs,
            finish_reason=str(raw_finish)[:32] if raw_finish else None,
            usage=safe_usage if isinstance(safe_usage, dict) else None,
            replayed_from_step_id=replayed_from_step_id,
        )
        self.steps_by_index[int(step_index)] = step
        return step

    def attach_observations(self, step_index: int, observations: Sequence[Mapping[str, Any]]) -> None:
        step = self.steps_by_index.get(int(step_index))
        if step is None:
            return
        step.tool_observations = [redact_trajectory_value(dict(o)) for o in observations]

    def copy_inherited_step(self, parent_step: Any) -> TrajectoryStepCapture:
        if isinstance(parent_step, Mapping):
            step_idx = int(parent_step["step_index"])
            round_no = int(parent_step.get("round_no") or (step_idx + 1))
            messages = parent_step.get("messages") or []
            tools = parent_step.get("tools")
            tool_choice = parent_step.get("tool_choice")
            model = parent_step.get("model")
            prompt_version = parent_step.get("prompt_version")
            prompt_sha256 = parent_step.get("prompt_sha256")
            assistant_content = parent_step.get("assistant_content")
            tool_calls = parent_step.get("tool_calls") or []
            tool_observations = parent_step.get("tool_observations") or []
            finish_reason = parent_step.get("finish_reason")
            usage = parent_step.get("usage")
            parent_step_id = parent_step.get("id")
        else:
            step_idx = int(parent_step.step_index)
            round_no = int(parent_step.round_no or (step_idx + 1))
            messages = parent_step.messages or []
            tools = parent_step.tools
            tool_choice = parent_step.tool_choice
            model = parent_step.model
            prompt_version = parent_step.prompt_version
            prompt_sha256 = parent_step.prompt_sha256
            assistant_content = parent_step.assistant_content
            tool_calls = parent_step.tool_calls or []
            tool_observations = parent_step.tool_observations or []
            finish_reason = parent_step.finish_reason
            usage = parent_step.usage
            parent_step_id = getattr(parent_step, "id", None)

        copied = TrajectoryStepCapture(
            step_index=step_idx,
            round_no=round_no,
            messages=redact_trajectory_value(list(messages)),
            tools=redact_trajectory_value(list(tools)) if tools is not None else None,
            tool_choice=redact_trajectory_value(tool_choice) if tool_choice is not None else None,
            model=model,
            prompt_version=prompt_version,
            prompt_sha256=prompt_sha256,
            assistant_content=redact_sensitive_text(assistant_content) if isinstance(assistant_content, str) else assistant_content,
            tool_calls=redact_trajectory_value(list(tool_calls)),
            tool_observations=redact_trajectory_value(list(tool_observations)),
            finish_reason=finish_reason,
            usage=redact_trajectory_value(dict(usage)) if isinstance(usage, Mapping) else None,
            replayed_from_step_id=int(parent_step_id) if parent_step_id is not None else None,
        )
        self.steps_by_index[step_idx] = copied
        return copied

    def ordered_steps(self) -> list[TrajectoryStepCapture]:
        return [self.steps_by_index[k] for k in sorted(self.steps_by_index)]

    def compute_total_tokens(self) -> int:
        if self.total_tokens and self.total_tokens > 0:
            return int(self.total_tokens)
        total = 0
        for step in self.ordered_steps():
            u = step.usage or {}
            tot = int(u.get("total_tokens") or 0)
            if tot <= 0:
                tot = int(u.get("prompt_tokens") or 0) + int(u.get("completion_tokens") or 0)
            total += max(0, tot)
        return total


def new_trajectory_short_code() -> str:
    return f"TRJ-{uuid4().hex[:12].upper()}"


async def persist_trajectory_capture(
    session: AsyncSession,
    capture: TrajectoryCapture,
    *,
    workspace_id: int,
    trace_id: int | None = None,
    session_id: int | None = None,
    message_id: int | None = None,
    kind: str = "study_chat_react",
    status: str = "COMPLETED",
    parent_trajectory_id: int | None = None,
    fork_from_step: int | None = None,
    replay_mode: str | None = "live",
    stop_reason: str | None = None,
    final_text: str | None = None,
    total_tokens: int | None = None,
    decision_diff: dict[str, Any] | None = None,
    is_eval: bool = False,
) -> AgentTrajectory:
    """Persist a captured `TrajectoryCapture` into `agent_trajectories` and `agent_trajectory_steps`."""
    ordered = capture.ordered_steps()
    eff_final_text = final_text if final_text is not None else capture.final_text
    if eff_final_text is None and ordered:
        eff_final_text = ordered[-1].assistant_content
    if isinstance(eff_final_text, str):
        eff_final_text = redact_sensitive_text(eff_final_text)

    eff_tokens = int(total_tokens) if total_tokens is not None else capture.compute_total_tokens()
    traj = AgentTrajectory(
        short_code=new_trajectory_short_code(),
        workspace_id=int(workspace_id),
        trace_id=trace_id,
        session_id=session_id,
        message_id=message_id,
        kind=kind[:32],
        status=status[:24],
        model=capture.model[:200] if capture.model else None,
        provider=capture.provider[:64] if capture.provider else None,
        prompt_bundle_version=capture.prompt_bundle_version[:80] if capture.prompt_bundle_version else None,
        prompt_sha256=capture.prompt_sha256[:64] if capture.prompt_sha256 else None,
        tool_schema_sha256=capture.tool_schema_sha256[:64] if capture.tool_schema_sha256 else None,
        parent_trajectory_id=parent_trajectory_id,
        fork_from_step=fork_from_step,
        replay_mode=replay_mode[:24] if replay_mode else None,
        total_steps=len(ordered),
        total_tokens=eff_tokens,
        stop_reason=(stop_reason or capture.stop_reason or "completed")[:48],
        final_text=eff_final_text,
        decision_diff=redact_trajectory_value(decision_diff) if decision_diff is not None else None,
        is_eval=bool(is_eval),
    )
    session.add(traj)
    await session.flush()

    for step in ordered:
        row = AgentTrajectoryStep(
            trajectory_id=traj.id,
            step_index=step.step_index,
            round_no=step.round_no,
            messages=step.messages,
            tools=step.tools,
            tool_choice=step.tool_choice,
            model=step.model,
            prompt_version=step.prompt_version,
            prompt_sha256=step.prompt_sha256,
            assistant_content=step.assistant_content,
            tool_calls=step.tool_calls,
            tool_observations=step.tool_observations,
            finish_reason=step.finish_reason,
            usage=step.usage,
            replayed_from_step_id=step.replayed_from_step_id,
        )
        session.add(row)
    await session.flush()
    return traj


def record_study_step0(
    turn: dict[str, Any],
    *,
    messages: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]] | None,
    result: Any,
    model: str | None,
    provider: str | None,
) -> TrajectoryCapture | None:
    """Retain replay inputs only for turns without temporary source grants."""
    if turn.get("has_ephemeral_code_upload"):
        turn.pop("trajectory_capture", None)
        return None
    capture = turn.get("trajectory_capture")
    if not isinstance(capture, TrajectoryCapture):
        capture = TrajectoryCapture()
        turn["trajectory_capture"] = capture
    capture.record_step(
        step_index=0,
        round_no=1,
        messages=messages,
        tools=tools,
        tool_choice="auto" if tools else None,
        result=result,
        model=model,
        provider=provider,
        reset_following=True,
    )
    return capture


def finalize_study_trajectory(
    turn: Mapping[str, Any],
    *,
    final_text: str | None,
    react_outcome: Any = None,
    fallback_stop_reason: str = "completed",
) -> None:
    """Finalize `final_text`, `stop_reason`, and `total_tokens` on `turn['trajectory_capture']`."""
    capture = turn.get("trajectory_capture")
    if not isinstance(capture, TrajectoryCapture):
        return
    capture.final_text = final_text
    if react_outcome is not None:
        capture.stop_reason = getattr(react_outcome, "stop_reason", None) or fallback_stop_reason
        capture.total_tokens = int(getattr(react_outcome, "total_tokens_used", 0) or 0)
    else:
        capture.stop_reason = fallback_stop_reason
        capture.total_tokens = capture.compute_total_tokens()


async def persist_study_chat_trajectory_safe(
    session: AsyncSession,
    turn: Mapping[str, Any] | None,
    *,
    otel_trace: Any,
    row: Any,
    message_id: int,
    status: str,
) -> tuple[int | None, str | None]:
    """Fail-open savepoint persistence for `study_chat` trajectories linked to `otel_trace`."""
    if not isinstance(turn, Mapping) or turn.get("has_ephemeral_code_upload"):
        return None, None
    traj_capture = turn.get("trajectory_capture")
    if traj_capture is None or not getattr(traj_capture, "steps_by_index", None):
        return None, None
    try:
        async with session.begin_nested():
            traj = await persist_trajectory_capture(
                session,
                traj_capture,
                workspace_id=row.workspace_id,
                trace_id=otel_trace.id,
                session_id=row.id,
                message_id=message_id,
                kind="study_chat_react",
                status="COMPLETED" if status == "completed" else "FAILED",
                replay_mode="live",
                is_eval=bool(getattr(otel_trace, "is_eval", False) or turn.get("is_eval")),
            )
            return traj.id, traj.short_code
    except Exception as exc:
        logging.getLogger(__name__).warning("study_chat trajectory persistence skipped (%s)", type(exc).__name__)
        return None, None
