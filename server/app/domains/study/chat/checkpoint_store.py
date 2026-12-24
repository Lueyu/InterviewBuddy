"""PostgreSQL durable AgentCheckpoint store, Time-Travel Fork, and ReAct Resume runtime (G2)."""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from typing import Any

from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.harness.loop import (
    CheckpointIntegrityError,
    apply_hitl_resolution_to_state,
    compute_checkpoint_diff,
    compute_checkpoint_sha256,
    new_checkpoint_id,
    sanitize_checkpoint_state,
    sanitize_checkpoint_value,
    verify_and_extract_resume_state,
    verify_checkpoint_integrity,
)
from app.models.checkpoint import AgentCheckpoint
from app.platform.security.chat_secret_guard import redact_telemetry_text

log = logging.getLogger(__name__)

RESUMABLE_STATUSES: tuple[str, ...] = (
    AgentCheckpoint.STATUS_ACTIVE,
    AgentCheckpoint.STATUS_WAITING_APPROVAL,
    AgentCheckpoint.STATUS_INTERRUPTED,
    AgentCheckpoint.STATUS_FORKED,
)

# Allowlisted mutable keys for Time-Travel `state_patch` (prevents counter corruption or system-prompt injection).
_ALLOWED_FORK_PATCH_KEYS = frozenset({"workflow_snapshot", "evidence_sources", "custom_notes"})


def _validate_fork_state_patch(state_patch: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for raw_k, raw_v in state_patch.items():
        key = str(raw_k)
        if key not in _ALLOWED_FORK_PATCH_KEYS:
            raise ValueError(
                f"state_patch key {key!r} is forbidden; allowed keys: {sorted(_ALLOWED_FORK_PATCH_KEYS)}"
            )
        if key == "workflow_snapshot" and not isinstance(raw_v, Mapping):
            raise ValueError("workflow_snapshot patch must be an object.")
        if key == "evidence_sources" and not isinstance(raw_v, list):
            raise ValueError("evidence_sources patch must be a list.")
        out[key] = deepcopy(raw_v)
    return out


def serialize_checkpoint_row(row: AgentCheckpoint, *, include_state: bool = True) -> dict[str, Any]:
    """Serialize an `AgentCheckpoint` ORM row with live SHA-256 integrity status."""
    base: dict[str, Any] = {
        "id": row.id,
        "checkpoint_id": row.checkpoint_id,
        "parent_checkpoint_id": row.parent_checkpoint_id,
        "workspace_id": row.workspace_id,
        "session_id": row.session_id,
        "message_id": row.message_id,
        "thread_key": row.thread_key,
        "attempt": row.attempt,
        "step_no": row.step_no,
        "node_kind": row.node_kind,
        "status": row.status,
        "state_sha256": row.state_sha256,
        "pending_approval_ids": list(row.pending_approval_ids or []),
        "metadata_json": sanitize_checkpoint_value(row.metadata_json or {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    raw_for_verify = {"checkpoint_id": row.checkpoint_id, "state_json": row.state_json or {}, "state_sha256": row.state_sha256}
    base["integrity_verified"] = verify_checkpoint_integrity(raw_for_verify)
    if include_state:
        base["state_json"] = row.state_json or {}
    return base


class PgCheckpointStore:
    """PostgreSQL implementation of `CheckpointStorePort` with SHA-256 tamper checks."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def save_checkpoint(
        self,
        *,
        workspace_id: int,
        thread_key: str,
        step_no: int,
        node_kind: str,
        status: str,
        state_json: dict[str, Any],
        parent_checkpoint_id: str | None = None,
        session_id: int | None = None,
        message_id: int | None = None,
        attempt: int = 1,
        pending_approval_ids: list[int] | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> str:
        clean_state = sanitize_checkpoint_state(state_json)
        digest = compute_checkpoint_sha256(clean_state)
        ckpt_id = new_checkpoint_id()
        clean_meta = sanitize_checkpoint_value(dict(metadata_json or {}))
        approvals = [int(x) for x in (pending_approval_ids or []) if isinstance(x, int) and not isinstance(x, bool) and x > 0]
        row = AgentCheckpoint(
            checkpoint_id=ckpt_id,
            parent_checkpoint_id=parent_checkpoint_id,
            workspace_id=int(workspace_id),
            session_id=int(session_id) if session_id is not None else None,
            message_id=int(message_id) if message_id is not None else None,
            thread_key=str(thread_key)[:96],
            attempt=max(1, int(attempt)),
            step_no=max(0, int(step_no)),
            node_kind=str(node_kind)[:32],
            status=str(status)[:24],
            state_json=clean_state,
            state_sha256=digest,
            pending_approval_ids=approvals,
            metadata_json=clean_meta if isinstance(clean_meta, dict) else {},
        )
        async with self._session_factory() as db:
            db.add(row)
            await db.commit()
        return ckpt_id

    async def get_checkpoint(self, workspace_id: int, checkpoint_id: str) -> dict[str, Any] | None:
        async with self._session_factory() as db:
            row = (
                await db.scalars(
                    select(AgentCheckpoint).where(
                        AgentCheckpoint.workspace_id == int(workspace_id),
                        AgentCheckpoint.checkpoint_id == str(checkpoint_id),
                    )
                )
            ).first()
            if row is None:
                return None
            data = serialize_checkpoint_row(row, include_state=True)
            if not data["integrity_verified"]:
                raise CheckpointIntegrityError(f"Checkpoint {checkpoint_id} failed SHA-256 verification.")
            return data

    async def get_latest_resumable(
        self,
        workspace_id: int,
        *,
        thread_key: str | None = None,
        message_id: int | None = None,
        session_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Inspect the single latest checkpoint for the thread/message and return it only if still resumable."""
        stmt = select(AgentCheckpoint).where(AgentCheckpoint.workspace_id == int(workspace_id))
        if thread_key:
            stmt = stmt.where(AgentCheckpoint.thread_key == str(thread_key))
        if message_id is not None:
            stmt = stmt.where(AgentCheckpoint.message_id == int(message_id))
        if session_id is not None:
            stmt = stmt.where(AgentCheckpoint.session_id == int(session_id))
        stmt = stmt.order_by(desc(AgentCheckpoint.step_no), desc(AgentCheckpoint.id)).limit(1)
        async with self._session_factory() as db:
            row = (await db.scalars(stmt)).first()
            if row is None or row.status not in RESUMABLE_STATUSES:
                return None
            data = serialize_checkpoint_row(row, include_state=True)
            if not data["integrity_verified"]:
                raise CheckpointIntegrityError(f"Checkpoint {row.checkpoint_id} failed SHA-256 verification.")
            return data

    async def list_checkpoints(
        self,
        workspace_id: int,
        *,
        thread_key: str | None = None,
        session_id: int | None = None,
        message_id: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        stmt = select(AgentCheckpoint).where(AgentCheckpoint.workspace_id == int(workspace_id))
        if thread_key:
            stmt = stmt.where(AgentCheckpoint.thread_key == str(thread_key))
        if session_id is not None:
            stmt = stmt.where(AgentCheckpoint.session_id == int(session_id))
        if message_id is not None:
            stmt = stmt.where(AgentCheckpoint.message_id == int(message_id))
        stmt = stmt.order_by(desc(AgentCheckpoint.id)).limit(max(1, min(200, int(limit))))
        async with self._session_factory() as db:
            rows = list((await db.scalars(stmt)).all())
        return [serialize_checkpoint_row(r, include_state=False) for r in rows]

    async def get_lineage(
        self,
        workspace_id: int,
        checkpoint_id: str,
        *,
        max_depth: int = 64,
    ) -> list[dict[str, Any]]:
        """Walk parent_checkpoint_id links back to root (returned root -> target order)."""
        chain: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur_id: str | None = str(checkpoint_id)
        async with self._session_factory() as db:
            while cur_id and cur_id not in seen and len(chain) < max_depth:
                seen.add(cur_id)
                row = (
                    await db.scalars(
                        select(AgentCheckpoint).where(
                            AgentCheckpoint.workspace_id == int(workspace_id),
                            AgentCheckpoint.checkpoint_id == cur_id,
                        )
                    )
                ).first()
                if row is None:
                    break
                chain.append(serialize_checkpoint_row(row, include_state=False))
                cur_id = row.parent_checkpoint_id
        chain.reverse()
        return chain

    async def fork_checkpoint(
        self,
        workspace_id: int,
        source_checkpoint_id: str,
        *,
        state_patch: Mapping[str, Any] | None = None,
        append_user_message: str | None = None,
        reason: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Create an immutable Time-Travel branched checkpoint from `source_checkpoint_id`."""
        source = await self.get_checkpoint(workspace_id, source_checkpoint_id)
        if source is None:
            raise LookupError(f"Checkpoint {source_checkpoint_id} not found.")
        parent_state = verify_and_extract_resume_state(source)
        forked_state = deepcopy(parent_state)
        if isinstance(state_patch, Mapping) and state_patch:
            validated_patch = _validate_fork_state_patch(state_patch)
            forked_state.update(validated_patch)
        if append_user_message and append_user_message.strip():
            msgs = list(forked_state.get("messages_history") or [])
            msgs.append({"role": "user", "content": append_user_message.strip()})
            forked_state["messages_history"] = msgs
        forked_state = sanitize_checkpoint_state(forked_state)
        diff = compute_checkpoint_diff(parent_state, forked_state)
        meta = dict(source.get("metadata_json") or {})
        meta.update({"fork_source": source_checkpoint_id, "fork_reason": (reason or "time_travel_fork")[:200]})
        new_id = await self.save_checkpoint(
            workspace_id=workspace_id,
            thread_key=str(source["thread_key"]),
            step_no=int(source["step_no"]) + 1,
            node_kind="time_travel_fork",
            status=AgentCheckpoint.STATUS_FORKED,
            state_json=forked_state,
            parent_checkpoint_id=source_checkpoint_id,
            session_id=source.get("session_id"),
            message_id=source.get("message_id"),
            attempt=int(source.get("attempt") or 1),
            pending_approval_ids=list(source.get("pending_approval_ids") or []),
            metadata_json=meta,
        )
        created = await self.get_checkpoint(workspace_id, new_id)
        assert created is not None
        return created, diff


async def save_workflow_transition_checkpoint(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    workspace_id: int,
    session_id: int,
    workflow_kind: str,
    workflow_state: Mapping[str, Any],
    message_id: int | None = None,
) -> str | None:
    """Atomically persist an immutable `workflow_transition` checkpoint chained under a thread advisory lock."""
    try:
        thread_key = f"workflow:{workflow_kind}:{int(session_id)}"
        lock_key = int.from_bytes(
            hashlib.blake2b(f"{workspace_id}:{thread_key}".encode(), digest_size=8, person=b"cp-ckpt-wf").digest(),
            signed=True,
        )
        clean_state = sanitize_checkpoint_state({"workflow_kind": workflow_kind, "workflow_snapshot": dict(workflow_state)})
        digest = compute_checkpoint_sha256(clean_state)
        ckpt_id = new_checkpoint_id()
        async with session_factory() as db:
            async with db.begin():
                if getattr(getattr(db.bind, "dialect", None), "name", "postgresql") == "postgresql":
                    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_key})
                prev = (
                    await db.scalars(
                        select(AgentCheckpoint)
                        .where(AgentCheckpoint.workspace_id == int(workspace_id), AgentCheckpoint.thread_key == thread_key)
                        .order_by(desc(AgentCheckpoint.step_no), desc(AgentCheckpoint.id))
                        .limit(1)
                    )
                ).first()
                row = AgentCheckpoint(
                    checkpoint_id=ckpt_id,
                    parent_checkpoint_id=prev.checkpoint_id if prev is not None else None,
                    workspace_id=int(workspace_id),
                    session_id=int(session_id),
                    message_id=int(message_id) if message_id is not None else None,
                    thread_key=thread_key[:96],
                    attempt=1,
                    step_no=(int(prev.step_no) + 1) if prev is not None else 1,
                    node_kind="workflow_transition",
                    status=AgentCheckpoint.STATUS_ACTIVE,
                    state_json=clean_state,
                    state_sha256=digest,
                    pending_approval_ids=[],
                    metadata_json={"workflow_kind": workflow_kind},
                )
                db.add(row)
        return ckpt_id
    except Exception as exc:
        log.warning(
            "workflow checkpoint persistence skipped (%s: %s)",
            type(exc).__name__,
            redact_telemetry_text(str(exc), max_len=180),
        )
        return None


async def resume_checkpoint_react(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    workspace_id: int,
    checkpoint_id: str,
    llm_caller: Callable[..., Awaitable[Any]],
    ctx: Any,
    tools: Sequence[Mapping[str, Any]] | None = None,
    budget: Any = None,
    wall_deadline: float | None = None,
    hitl_resolution: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resume ReAct execution from a verified resumable checkpoint without re-running prior rounds."""
    from app.ai.harness.loop import DEFAULT_REACT_BUDGET, run_bounded_react_loop

    store = PgCheckpointStore(session_factory)
    source = await store.get_checkpoint(workspace_id, checkpoint_id)
    if source is None:
        raise LookupError(f"Checkpoint {checkpoint_id} not found.")
    if str(source.get("status") or "") not in RESUMABLE_STATUSES:
        raise ValueError(
            f"Checkpoint {checkpoint_id} has terminal status {source.get('status')!r}; fork it before resuming."
        )
    state = verify_and_extract_resume_state(source)
    if isinstance(hitl_resolution, Mapping) and hitl_resolution.get("invocation_id"):
        state = apply_hitl_resolution_to_state(
            state,
            invocation_id=int(hitl_resolution["invocation_id"]),
            tool_name=str(hitl_resolution.get("tool_name") or "tool"),
            decision=str(hitl_resolution.get("decision") or "APPROVED"),
            result_payload=hitl_resolution.get("result_payload") if isinstance(hitl_resolution.get("result_payload"), Mapping) else None,
        )

    parent_ref = [str(source["checkpoint_id"])]
    step_cursor = [int(source["step_no"])]
    saved_ids: list[str] = []

    async def _on_ckpt(ckpt_state: dict[str, Any], *, node_kind: str, status: str, step_no: int, pending_approval_ids: list[int]) -> str:
        next_step = max(step_cursor[0] + 1, int(step_no))
        step_cursor[0] = next_step
        new_id = await store.save_checkpoint(
            workspace_id=workspace_id,
            thread_key=str(source["thread_key"]),
            step_no=next_step,
            node_kind=node_kind,
            status=status,
            state_json=ckpt_state,
            parent_checkpoint_id=parent_ref[0],
            session_id=source.get("session_id"),
            message_id=source.get("message_id"),
            attempt=int(source.get("attempt") or 1),
            pending_approval_ids=pending_approval_ids,
            metadata_json={**(source.get("metadata_json") or {}), "resumed_from": checkpoint_id},
        )
        parent_ref[0] = new_id
        saved_ids.append(new_id)
        return new_id

    allow_proposals = bool(getattr(ctx, "session_write_mode", "readonly") == "normal" and not getattr(ctx, "is_demo", False))
    outcome = await run_bounded_react_loop(
        initial_result=None,
        base_messages=state.get("messages_history") or [],
        tools=tools,
        llm_caller=llm_caller,
        session_factory=session_factory,
        ctx=ctx,
        include_proposal_tools=allow_proposals,
        budget=budget or DEFAULT_REACT_BUDGET,
        wall_deadline=wall_deadline,
        resume_state=state,
        on_checkpoint=_on_ckpt,
    )
    return {
        "resumed_from": checkpoint_id,
        "latest_checkpoint_id": parent_ref[0],
        "created_checkpoint_ids": saved_ids,
        "stop_reason": outcome.stop_reason,
        "final_text": outcome.final_text,
        "rounds_used": outcome.rounds_used,
        "tool_calls_executed": outcome.tool_calls_executed,
        "total_tokens_used": outcome.total_tokens_used,
    }


__all__ = [
    "PgCheckpointStore",
    "RESUMABLE_STATUSES",
    "resume_checkpoint_react",
    "save_workflow_transition_checkpoint",
    "serialize_checkpoint_row",
]
