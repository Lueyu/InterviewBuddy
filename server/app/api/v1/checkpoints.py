"""Developer/Owner-only Durable Checkpoint Inspection, Time-Travel Fork & Resume API (`/api/v1/ops/checkpoints`)."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.ai.harness.loop import CheckpointIntegrityError, TurnFuse
from app.ai.harness.tools import AgentToolContext, get_agent_openai_tools, get_agent_tool_registry
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.api.deps import get_workspace_principal, require_developer_workspace
from app.config import get_settings
from app.db import SessionLocal
from app.domains.study.chat.checkpoint_store import PgCheckpointStore, resume_checkpoint_react
from app.models import Workspace
from app.models.study_chat import StudySession
from app.models.tool_invocation import ToolInvocation
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.auth.secret_storage import SecretStorageError
from app.platform.runtime.spend_fuse import is_spend_fuse_tripped
from app.platform.security.outbound import OutboundPolicyError

router = APIRouter(
    prefix="/ops/checkpoints",
    tags=["持久化检查点与时间旅行"],
)

DevWs = Annotated[Workspace, Depends(require_developer_workspace)]
_DECIDED_INVOCATION_STATUSES = frozenset({"APPROVED", "EXECUTED", "REJECTED"})


class StrictCheckpointBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CheckpointForkIn(StrictCheckpointBody):
    state_patch: dict[str, Any] | None = None
    append_user_message: str | None = Field(default=None, max_length=4000)
    reason: str | None = Field(default=None, max_length=200)


class CheckpointResumeIn(StrictCheckpointBody):
    hitl_invocation_id: int | None = Field(default=None, gt=0)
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
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_STATE_PATCH", "message": str(exc)}) from exc
    except CheckpointIntegrityError as exc:
        raise HTTPException(status_code=409, detail={"code": "CHECKPOINT_INTEGRITY_FAILED", "message": str(exc)}) from exc
    return {"checkpoint": forked, "diff": diff}


@router.post("/{checkpoint_id}/resume")
async def resume_checkpoint_endpoint(
    checkpoint_id: str,
    body: CheckpointResumeIn,
    ws: DevWs,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    store = PgCheckpointStore(SessionLocal)
    try:
        source = await store.get_checkpoint(ws.id, checkpoint_id)
    except CheckpointIntegrityError as exc:
        raise HTTPException(status_code=409, detail={"code": "CHECKPOINT_INTEGRITY_FAILED", "message": str(exc)}) from exc
    if source is None:
        raise HTTPException(status_code=404, detail={"code": "CHECKPOINT_NOT_FOUND", "message": "Checkpoint not found."})

    # Fail-closed principal & session context hydration (never elevate developer -> owner).
    eff_p = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    if not isinstance(eff_p, AuthenticatedPrincipal):
        raise HTTPException(status_code=403, detail={"code": "PRINCIPAL_REQUIRED", "message": "Authenticated principal required."})

    verified_hitl: dict[str, Any] | None = None
    hydrated_project_id: int | None = None
    session_write_mode = "readonly"  # fail-closed unless an active normal session confirms otherwise
    async with SessionLocal() as db:
        spend_tripped = await is_spend_fuse_tripped(db)
        if source.get("session_id") is not None:
            sess_row = (
                await db.scalars(
                    select(StudySession).where(
                        StudySession.id == int(source["session_id"]),
                        StudySession.workspace_id == ws.id,
                    )
                )
            ).first()
            if sess_row is not None:
                hydrated_project_id = getattr(sess_row, "project_id", None)
                sess_ctx = sess_row.context if isinstance(sess_row.context, dict) else {}
                is_readonly = sess_ctx.get("write_mode") == "readonly" or sess_ctx.get("session_write_mode") == "readonly"
                session_write_mode = "readonly" if is_readonly else "normal"
        if body.hitl_invocation_id is not None:
            pending_ids = set(source.get("pending_approval_ids") or [])
            if body.hitl_invocation_id not in pending_ids:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "HITL_INVOCATION_MISMATCH", "message": "Invocation ID is not referenced by this checkpoint."},
                )
            inv = (
                await db.scalars(
                    select(ToolInvocation).where(
                        ToolInvocation.id == int(body.hitl_invocation_id),
                        ToolInvocation.workspace_id == ws.id,
                    )
                )
            ).first()
            if inv is None:
                raise HTTPException(status_code=404, detail={"code": "TOOL_INVOCATION_NOT_FOUND", "message": "Tool invocation not found."})
            if source.get("session_id") is not None and inv.session_id != int(source["session_id"]):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "HITL_INVOCATION_MISMATCH", "message": "Tool invocation does not belong to checkpoint session."},
                )
            if str(inv.status or "").upper() not in _DECIDED_INVOCATION_STATUSES:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "HITL_INVOCATION_NOT_DECIDED", "message": f"Tool invocation is still {inv.status!r}."},
                )
            verified_hitl = {
                "invocation_id": int(inv.id),
                "tool_name": str(inv.tool_name),
                "decision": "REJECTED" if str(inv.status).upper() == "REJECTED" else "APPROVED",
                "result_payload": dict(inv.result_json) if isinstance(getattr(inv, "result_json", None), dict) else {},
            }

    settings = get_settings()
    outer_timeout = min(float(getattr(settings, "study_attempt_timeout_seconds", 180) or 180), 180.0)
    fuse = TurnFuse.from_timeout(outer_timeout)
    adapter = AgentAdapter()
    allow_proposals = bool(body.include_tools and session_write_mode == "normal" and not bool(ws.is_demo))
    if body.include_tools:
        raw_tools = get_agent_openai_tools(include_proposal_tools=allow_proposals)
        if allow_proposals:
            tools = raw_tools
        else:
            ro_reg = get_agent_tool_registry(include_proposal_tools=False)
            tools = [
                t
                for t in raw_tools
                if (spec := ro_reg.get(str((t.get("function") or {}).get("name") or ""))) is not None
                and spec.side_effect_level == "READ_ONLY"
            ]
    else:
        tools = None
    ctx = AgentToolContext(
        workspace_id=ws.id,
        session_id=source.get("session_id"),
        message_id=source.get("message_id"),
        project_id=hydrated_project_id,
        is_owner=bool(eff_p.is_owner),
        account_id=eff_p.account_id,
        account_tier=str(eff_p.account_tier or "standard"),
        auth_method=str(eff_p.auth_method or "pat"),
        channel="web",
        is_demo=bool(ws.is_demo),
        session_write_mode=session_write_mode,
        settings_values={"session.write_mode": session_write_mode},
        spend_fuse_tripped=spend_tripped,
    )

    async def _llm_caller(msgs, call_tools, tool_choice, _round_no):
        rem = fuse.remaining_wall_seconds()
        if rem < 0.5:
            from app.ai.llm.adapter.types import LLMCallResult

            return LLMCallResult(ok=False, error={"kind": "timeout"})
        return await adapter.complete(
            msgs,
            tools=call_tools,
            tool_choice=tool_choice,
            timeout=max(1.0, rem),
            billing_scope=BillingScope(ws.id, f"checkpoint_resume:{checkpoint_id}"),
            cache_prefix=True,
        )

    try:
        return await resume_checkpoint_react(
            SessionLocal,
            workspace_id=ws.id,
            checkpoint_id=checkpoint_id,
            llm_caller=_llm_caller,
            ctx=ctx,
            tools=tools,
            wall_deadline=fuse.wall_deadline,
            hitl_resolution=verified_hitl,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail={"code": "CHECKPOINT_NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"code": "CHECKPOINT_NOT_RESUMABLE", "message": str(exc)}) from exc
    except CheckpointIntegrityError as exc:
        raise HTTPException(status_code=409, detail={"code": "CHECKPOINT_INTEGRITY_FAILED", "message": str(exc)}) from exc
    except BudgetPolicyError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)}) from exc
    except OutboundPolicyError as exc:
        raise HTTPException(status_code=403, detail={"code": exc.code, "message": str(exc)}) from exc
    except SecretStorageError as exc:
        raise HTTPException(status_code=503, detail={"code": "LLM_SECRET_UNAVAILABLE", "message": "Model credentials unavailable."}) from exc
