"""Owner-only Developer Inspector API for ReAct Trajectory Replay & Step-K Fork (`/api/v1/ops/trajectories/*`)."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.loop.replay_service import (
    fork_trajectory_at_step,
    replay_trajectory,
)
from app.ai.harness.loop.trajectory import redact_trajectory_value
from app.api.deps import require_local_owner
from app.db import get_session
from app.models.trace import Trace
from app.models.trajectory import AgentTrajectory, AgentTrajectoryStep

router = APIRouter(
    prefix="/ops/trajectories",
    tags=["轨迹回放与分叉"],
    dependencies=[Depends(require_local_owner)],
)

Db = Annotated[AsyncSession, Depends(get_session)]


class StrictTrajectoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TrajectoryReplayIn(StrictTrajectoryInput):
    model_override: str | None = Field(default=None, max_length=200)
    provider_override: str | None = Field(default=None, max_length=64)
    system_prompt_override: str | None = Field(default=None, max_length=64000)
    freeze_tools: bool = True
    replay_mode: Literal["frozen_recorded", "frozen_tools"] = "frozen_recorded"
    tool_replay_policy: Literal["frozen_only", "frozen_or_readonly"] = "frozen_only"


class TrajectoryForkIn(StrictTrajectoryInput):
    fork_from_step: int = Field(ge=0)
    model_override: str | None = Field(default=None, max_length=200)
    provider_override: str | None = Field(default=None, max_length=64)
    system_prompt_override: str | None = Field(default=None, max_length=64000)
    freeze_tools: bool = True
    tool_replay_policy: Literal["frozen_only", "frozen_or_readonly"] = "frozen_only"


def _serialize_trajectory_summary(row: AgentTrajectory, trace_short_code: str | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "short_code": row.short_code,
        "workspace_id": row.workspace_id,
        "trace_id": row.trace_id,
        "trace_short_code": trace_short_code,
        "session_id": row.session_id,
        "message_id": row.message_id,
        "kind": row.kind,
        "status": row.status,
        "model": row.model,
        "provider": row.provider,
        "prompt_bundle_version": row.prompt_bundle_version,
        "prompt_sha256": row.prompt_sha256,
        "tool_schema_sha256": row.tool_schema_sha256,
        "parent_trajectory_id": row.parent_trajectory_id,
        "fork_from_step": row.fork_from_step,
        "replay_mode": row.replay_mode,
        "total_steps": row.total_steps,
        "total_tokens": row.total_tokens,
        "stop_reason": row.stop_reason,
        "final_text": redact_trajectory_value(row.final_text),
        "decision_diff": redact_trajectory_value(row.decision_diff) if row.decision_diff is not None else None,
        "is_eval": bool(row.is_eval),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _serialize_step(step: AgentTrajectoryStep) -> dict[str, Any]:
    return {
        "id": step.id,
        "trajectory_id": step.trajectory_id,
        "step_index": step.step_index,
        "round_no": step.round_no,
        "messages": redact_trajectory_value(step.messages or []),
        "tools": redact_trajectory_value(step.tools) if step.tools is not None else None,
        "tool_choice": redact_trajectory_value(step.tool_choice) if step.tool_choice is not None else None,
        "model": step.model,
        "prompt_version": step.prompt_version,
        "prompt_sha256": step.prompt_sha256,
        "assistant_content": redact_trajectory_value(step.assistant_content),
        "tool_calls": redact_trajectory_value(step.tool_calls or []),
        "tool_observations": redact_trajectory_value(step.tool_observations or []),
        "finish_reason": step.finish_reason,
        "usage": redact_trajectory_value(step.usage) if step.usage is not None else None,
        "replayed_from_step_id": step.replayed_from_step_id,
        "created_at": step.created_at.isoformat() if step.created_at else None,
    }


async def _load_ordered_steps(session: AsyncSession, trajectory_id: int) -> list[AgentTrajectoryStep]:
    return list(
        (
            await session.execute(
                select(AgentTrajectoryStep)
                .where(AgentTrajectoryStep.trajectory_id == trajectory_id)
                .order_by(AgentTrajectoryStep.step_index.asc())
            )
        ).scalars().all()
    )


@router.get("")
@router.get("/")
async def list_trajectories(
    session: Db,
    kind: str | None = Query(default=None, max_length=32),
    model: str | None = Query(default=None, max_length=200),
    trace_id: int | None = Query(default=None, ge=1),
    q: str | None = Query(default=None, max_length=120),
    include_eval: bool = Query(default=False),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=5000),
) -> dict[str, Any]:
    filters = []
    if not include_eval:
        filters.append(AgentTrajectory.is_eval.is_(False))
    if kind:
        filters.append(AgentTrajectory.kind == kind)
    if model:
        filters.append(AgentTrajectory.model == model)
    if trace_id is not None:
        filters.append(AgentTrajectory.trace_id == trace_id)
    q_raw = (q or "").strip()
    if q_raw:
        escaped = q_raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{escaped}%"
        filters.append(
            or_(
                AgentTrajectory.short_code.ilike(pat, escape="\\"),
                AgentTrajectory.model.ilike(pat, escape="\\"),
                Trace.short_code.ilike(pat, escape="\\"),
                Trace.otel_trace_id.ilike(pat, escape="\\"),
            )
        )

    total_stmt = (
        select(func.count(AgentTrajectory.id))
        .select_from(AgentTrajectory)
        .outerjoin(Trace, AgentTrajectory.trace_id == Trace.id)
    )
    items_stmt = (
        select(AgentTrajectory, Trace.short_code)
        .outerjoin(Trace, AgentTrajectory.trace_id == Trace.id)
        .order_by(AgentTrajectory.created_at.desc(), AgentTrajectory.id.desc())
        .limit(limit)
        .offset(offset)
    )
    for cond in filters:
        total_stmt = total_stmt.where(cond)
        items_stmt = items_stmt.where(cond)

    total = int((await session.execute(total_stmt)).scalar() or 0)
    rows = list((await session.execute(items_stmt)).all())
    return {
        "items": [_serialize_trajectory_summary(r, tr_sc) for r, tr_sc in rows],
        "total": total,
    }


@router.get("/{trajectory_id}")
async def get_trajectory_detail(
    trajectory_id: int,
    session: Db,
) -> dict[str, Any]:
    row = await session.get(AgentTrajectory, trajectory_id)
    if row is None:
        raise HTTPException(status_code=404, detail="trajectory not found")
    trace_sc = (
        await session.scalar(select(Trace.short_code).where(Trace.id == row.trace_id))
        if row.trace_id is not None
        else None
    )
    steps = await _load_ordered_steps(session, row.id)
    parent_summary = None
    if row.parent_trajectory_id is not None:
        parent = await session.get(AgentTrajectory, row.parent_trajectory_id)
        if parent is not None:
            p_trace_sc = (
                trace_sc
                if parent.trace_id == row.trace_id
                else (
                    await session.scalar(select(Trace.short_code).where(Trace.id == parent.trace_id))
                    if parent.trace_id is not None
                    else None
                )
            )
            parent_summary = _serialize_trajectory_summary(parent, p_trace_sc)

    payload = _serialize_trajectory_summary(row, trace_sc)
    return {
        "trajectory": payload,
        "steps": [_serialize_step(s) for s in steps],
        "decision_diff": payload["decision_diff"],
        "parent": parent_summary,
    }


@router.post("/{trajectory_id}/replay")
async def trigger_trajectory_replay(
    trajectory_id: int,
    body: TrajectoryReplayIn,
    session: Db,
) -> dict[str, Any]:
    try:
        child, _captured_steps, diff = await replay_trajectory(
            session,
            trajectory_id,
            model_override=body.model_override,
            provider_override=body.provider_override,
            system_prompt_override=body.system_prompt_override,
            freeze_tools=body.freeze_tools,
            replay_mode=body.replay_mode,
            tool_replay_policy=body.tool_replay_policy,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await session.commit()
    trace_sc = (
        await session.scalar(select(Trace.short_code).where(Trace.id == child.trace_id))
        if child.trace_id is not None
        else None
    )
    steps = await _load_ordered_steps(session, child.id)
    return {
        "trajectory": _serialize_trajectory_summary(child, trace_sc),
        "steps": [_serialize_step(s) for s in steps],
        "diff": redact_trajectory_value(diff),
    }


@router.post("/{trajectory_id}/fork")
async def trigger_trajectory_fork(
    trajectory_id: int,
    body: TrajectoryForkIn,
    session: Db,
) -> dict[str, Any]:
    parent = await session.get(AgentTrajectory, trajectory_id)
    if parent is None:
        raise HTTPException(status_code=404, detail="trajectory not found")

    try:
        fork_traj, _captured_steps, diff = await fork_trajectory_at_step(
            session,
            trajectory_id,
            fork_from_step=body.fork_from_step,
            model_override=body.model_override,
            provider_override=body.provider_override,
            system_prompt_override=body.system_prompt_override,
            freeze_tools=body.freeze_tools,
            tool_replay_policy=body.tool_replay_policy,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await session.commit()
    trace_sc = (
        await session.scalar(select(Trace.short_code).where(Trace.id == fork_traj.trace_id))
        if fork_traj.trace_id is not None
        else None
    )
    steps = await _load_ordered_steps(session, fork_traj.id)
    return {
        "parent": _serialize_trajectory_summary(parent, trace_sc),
        "fork": _serialize_trajectory_summary(fork_traj, trace_sc),
        "steps": [_serialize_step(s) for s in steps],
        "diff": redact_trajectory_value(diff),
    }
