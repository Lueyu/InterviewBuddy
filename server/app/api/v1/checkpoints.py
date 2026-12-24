"""Developer/Owner-only Durable Checkpoint Inspection, Time-Travel Fork & Resume API (`/api/v1/ops/checkpoints`)."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.loop import CheckpointIntegrityError
from app.ai.harness.tools import AgentToolContext, get_agent_openai_tools
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.api.deps import require_developer_workspace
from app.db import SessionLocal, get_session
from app.domains.study.chat.checkpoint_store import PgCheckpointStore, resume_checkpoint_react
from app.models import Workspace

router = APIRouter(
    prefix="/ops/checkpoints",
    tags=["持久化检查点与时间旅行"],
)

Db = Annotated[AsyncSession, Depends(get_session)]
DevWs = Annotated[Workspace, Depends(require_developer_workspace)]


class StrictCheckpointBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CheckpointForkIn(StrictCheckpointBody):
    state_patch: dict[str, Any] | None = None
    append_user_message: str | None = Field(default=None, max_length=4000)
    reason: str | None = Field(default=None, max_length=200)


class HitlResolutionIn(StrictCheckpointBody):
    invocation_id: int = Field(gt=0)
    tool_name: str = Field(min_length=1, max_length=80)
    decision: Literal["APPROVED", "REJECTED"] = "APPROVED"
    result_payload: dict[str, Any] = Field(default_factory=dict)


class CheckpointResumeIn(StrictCheckpointBody):
    hitl_resolution: HitlResolutionIn | None = None
    include_tools: bool = True


@router.get("")
@router.get("/")
async def list_checkpoints_endpoint(
    ws: DevWs,
    thread_key: str | None = Query(default=None, max_length=96),
    session_id: int | None = Query(default=None, gt=0),
    message_id: int | None = Query(default=None, gt=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    store = PgCheckpointStore(SessionLocal)
    items = await store.list_checkpoints(
        ws.id,
        thread_key=thread_key,
        session_id=session_id,
        message_id=message_id,
        limit=limit,
    )
    return {"items": items, "count": len(items)}


@router.get("/{checkpoint_id}")
async def get_checkpoint_detail_endpoint(
    checkpoint_id: str,
    ws: DevWs,
) -> dict[str, Any]:
    store = PgCheckpointStore(SessionLocal)
    try:
        ckpt = await store.get_checkpoint(ws.id, checkpoint_id)
    except CheckpointIntegrityError as exc:
        raise HTTPException(status_code=409, detail={"code": "CHECKPOINT_INTEGRITY_FAILED", "message": str(exc)}) from exc
    if ckpt is None:
        raise HTTPException(status_code=404, detail={"code": "CHECKPOINT_NOT_FOUND", "message": "Checkpoint not found."})
    lineage = await store.get_lineage(ws.id, checkpoint_id)
    return {"checkpoint": ckpt, "lineage": lineage}


@router.post("/{checkpoint_id}/fork")
async def fork_checkpoint_endpoint(
    checkpoint_id: str,
    body: CheckpointForkIn,
    ws: DevWs,
) -> dict[str, Any]:
    store = PgCheckpointStore(SessionLocal)
    try:
        forked, diff = await store.fork_checkpoint(
            ws.id,
            checkpoint_id,
            state_patch=body.state_patch,
            append_user_message=body.append_user_message,
            reason=body.reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={"code": "CHECKPOINT_NOT_FOUND", "message": str(exc)}) from exc
    except CheckpointIntegrityError as exc:
        raise HTTPException(status_code=409, detail={"code": "CHECKPOINT_INTEGRITY_FAILED", "message": str(exc)}) from exc
    return {"checkpoint": forked, "diff": diff}


@router.post("/{checkpoint_id}/resume")
async def resume_checkpoint_endpoint(
    checkpoint_id: str,
    body: CheckpointResumeIn,
    ws: DevWs,
) -> dict[str, Any]:
    store = PgCheckpointStore(SessionLocal)
    try:
        source = await store.get_checkpoint(ws.id, checkpoint_id)
    except CheckpointIntegrityError as exc:
        raise HTTPException(status_code=409, detail={"code": "CHECKPOINT_INTEGRITY_FAILED", "message": str(exc)}) from exc
    if source is None:
        raise HTTPException(status_code=404, detail={"code": "CHECKPOINT_NOT_FOUND", "message": "Checkpoint not found."})

    adapter = AgentAdapter()
    tools = get_agent_openai_tools(include_proposal_tools=True) if body.include_tools else None
    ctx = AgentToolContext(
        workspace_id=ws.id,
        session_id=source.get("session_id"),
        message_id=source.get("message_id"),
        is_owner=True,
        account_tier="developer",
    )

    async def _llm_caller(msgs, call_tools, tool_choice, _round_no):
        return await adapter.complete(
            msgs,
            tools=call_tools,
            tool_choice=tool_choice,
            billing_scope=BillingScope(ws.id, f"checkpoint_resume:{checkpoint_id}"),
            cache_prefix=True,
        )

    res = await resume_checkpoint_react(
        SessionLocal,
        workspace_id=ws.id,
        checkpoint_id=checkpoint_id,
        llm_caller=_llm_caller,
        ctx=ctx,
        tools=tools,
        hitl_resolution=body.hitl_resolution.model_dump() if body.hitl_resolution else None,
    )
    return res
