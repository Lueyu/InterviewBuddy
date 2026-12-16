"""Authenticated product feedback shared by the native API and registered gateway."""
import hashlib
from datetime import timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.models.product_feedback import FeedbackAttempt, FeedbackSubmission
from app.platform.i18n.core import message as localized_message
from app.platform.security import feedback_delivery

_MAX_BODY_BYTES = 32 * 1024
_WORKSPACE_LIMIT = 5
_GLOBAL_LIMIT = 100
_WINDOW = timedelta(hours=1)
# Serializes quota checks and reservation writes across all processes on this database.
_RESERVATION_LOCK = text("SELECT pg_advisory_xact_lock(725806112)")
_CONFLICT = "Feedback delivery is in progress or its outcome cannot be confirmed."
_UNAVAILABLE = "Feedback delivery is temporarily unavailable."
_REJECTED = "Feedback content was rejected."


class FeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    submission_id: UUID
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


async def _read_feedback(request: Request) -> FeedbackInput:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(422, "Expected a JSON feedback submission.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY_BYTES:
            raise HTTPException(413, "Feedback request is too large.")
        body.extend(chunk)
    try:
        return FeedbackInput.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid feedback submission.") from None


async def _reserve(
    db: AsyncSession, workspace_id: int, body: FeedbackInput
) -> FeedbackSubmission | None:
    digest = hashlib.sha256(body.message.encode()).hexdigest()
    await db.execute(_RESERVATION_LOCK)
    row = await db.get(FeedbackSubmission, (workspace_id, body.submission_id))
    if row is not None:
        if row.message_digest != digest:
            raise HTTPException(409, "Submission ID was already used with different feedback.")
        if row.status == "sent":
            return None
        if row.status == "rejected":
            raise HTTPException(422, _REJECTED)
        if row.status != "retryable":
            raise HTTPException(409, _CONFLICT)

    cutoff = await db.scalar(select(func.clock_timestamp())) - _WINDOW
    await db.execute(delete(FeedbackAttempt).where(FeedbackAttempt.created_at <= cutoff))
    total, workspace_total = (
        await db.execute(select(
            func.count(),
            func.count().filter(FeedbackAttempt.workspace_id == workspace_id),
        ).select_from(FeedbackAttempt))
    ).one()
    if total >= _GLOBAL_LIMIT or workspace_total >= _WORKSPACE_LIMIT:
        raise HTTPException(429, "Feedback quota exceeded.")
    db.add(FeedbackAttempt(workspace_id=workspace_id))
    if row is None:
        row = FeedbackSubmission(
            workspace_id=workspace_id,
            submission_id=body.submission_id,
            message_digest=digest,
            status="in_progress",
        )
        db.add(row)
    else:
        row.status = "in_progress"
    await db.commit()
    return row


def _extract_referer_route(request: Request) -> str:
    referer = (request.headers.get("referer") or "").strip()
    if referer:
        try:
            parts = urlsplit(referer)
            raw = f"{parts.path or '/'}{f'?{parts.query}' if parts.query else ''}"
            if raw.startswith("/"):
                return raw[:255]
        except ValueError:
            pass
    return "/"


async def submit(request: Request, db: AsyncSession, workspace_id: int) -> dict[str, Any]:
    # Release the auth connection before receiving the body.
    await db.rollback()
    body = await _read_feedback(request)
    row = await _reserve(db, workspace_id, body)
    if row is None:
        return {"status": "sent"}

    delivery_mode: str | None = None
    snapshot_id: int | None = None
    try:
        await feedback_delivery.review_and_send(body.message, body.submission_id)
    except feedback_delivery.FeedbackRejected:
        row.status = "rejected"
    except feedback_delivery.FeedbackMailNotConfigured:
        # Mail relay is not configured on this instance; store the redacted feedback in the
        # built-in EvalFeedbackSnapshot inbox so all authenticated users can submit suggestions
        # directly into the RSI flywheel.
        from app.models.workspace import Workspace

        ws = await db.get(Workspace, workspace_id)
        if ws is None:
            row.status = "retryable"
        else:
            snap = await persist_feedback_snapshot(
                db,
                workspace=ws,
                payload=FeedbackSnapshotInput(
                    source_kind="global_feedback",
                    route=_extract_referer_route(request),
                    viewport="unknown",
                    note=body.message,
                    context_summary={
                        "submission_id": str(body.submission_id),
                        "delivery": "inbox",
                    },
                ),
                commit=False,
            )
            delivery_mode = "inbox"
            snapshot_id = snap.id
            row.status = "sent"
    except feedback_delivery.FeedbackUnavailable:
        row.status = "retryable"
    except feedback_delivery.FeedbackDeliveryUnknown:
        row.status = "unknown"
    except Exception:
        # An unexpected exception provides no proof that SMTP did not accept.
        row.status = "unknown"
    else:
        row.status = "sent"
        delivery_mode = "smtp"

    status = row.status
    try:
        await db.commit()
    except (SQLAlchemyError, OSError):
        raise HTTPException(409, _CONFLICT) from None

    if status == "rejected":
        raise HTTPException(422, _REJECTED)
    if status == "retryable":
        raise HTTPException(503, _UNAVAILABLE)
    if status == "unknown":
        raise HTTPException(409, _CONFLICT)
    if delivery_mode == "smtp":
        try:
            from app.models.workspace import Workspace

            ws = await db.get(Workspace, workspace_id)
            if ws is not None:
                snap = await persist_feedback_snapshot(
                    db,
                    workspace=ws,
                    payload=FeedbackSnapshotInput(
                        source_kind="global_feedback",
                        route=_extract_referer_route(request),
                        viewport="unknown",
                        note=body.message,
                        context_summary={
                            "submission_id": str(body.submission_id),
                            "delivery": "smtp",
                        },
                    ),
                    commit=True,
                )
                snapshot_id = snap.id
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
    if delivery_mode == "inbox":
        return {"status": "sent", "delivery": "inbox", "snapshot_id": snapshot_id}
    return {"status": "sent"}


class FeedbackRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def feedback_handler(request: Request):
            try:
                return await handle(request)
            except (SQLAlchemyError, OSError):
                raise HTTPException(503, _UNAVAILABLE) from None

        return feedback_handler


Database = Annotated[AsyncSession, Depends(get_session)]


class FeedbackSnapshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_kind: Literal["chat_dislike", "chat_like", "global_feedback", "exam_ambiguity"]
    session_id: int | None = None
    message_id: int | None = None
    trace_id: str | None = Field(default=None, max_length=128)
    route: str = Field(min_length=1, max_length=255)
    viewport: str = Field(min_length=3, max_length=32)
    reason_tag: str | None = Field(default=None, max_length=48)
    note: str | None = Field(default=None, max_length=2000)
    context_summary: dict[str, Any] = Field(default_factory=dict)


async def persist_feedback_snapshot(
    session: AsyncSession,
    *,
    workspace: Any,
    payload: FeedbackSnapshotInput,
    commit: bool = True,
):
    """Persist one redacted `EvalFeedbackSnapshot` row into the unified defect pool."""
    from app.ai.telemetry.diagnostics import redact_sensitive_payload, redact_sensitive_text
    from app.models.eval import EvalFeedbackSnapshot
    from app.models.study_chat import StudyMessage, StudySession

    resolved_trace_id = (payload.trace_id or "").strip()[:128] or None
    resolved_session_id = payload.session_id if isinstance(payload.session_id, int) and payload.session_id > 0 else None

    raw_ctx = dict(payload.context_summary or {})
    if payload.message_id is not None:
        # Message evidence comes from this workspace's reply, even for clients
        # that send a stale session, trace or rating from an earlier turn.
        msg = await session.scalar(
            select(StudyMessage)
            .join(StudySession, StudyMessage.session_id == StudySession.id)
            .where(
                StudyMessage.id == payload.message_id,
                StudyMessage.role == "assistant",
                StudySession.workspace_id == workspace.id,
                StudySession.hidden_at.is_(None),
            )
        )
        if msg is None:
            raise HTTPException(404, localized_message("errors.reply_not_found"))
        resolved_session_id = msg.session_id
        coach = msg.coach if isinstance(msg.coach, dict) else {}
        trace = coach.get("trace") if isinstance(coach.get("trace"), dict) else {}
        trace_value = trace.get("otel_trace_id") or trace.get("trace_id") or trace.get("correlation_id")
        resolved_trace_id = str(trace_value or "").strip()[:128] or None
        raw_ctx.update(
            session_id=msg.session_id, message_id=msg.id, action=msg.action,
            mode=coach.get("mode"), model=msg.model or coach.get("model_id"),
        )
        raw_ctx.pop("trace_id", None)
        if payload.source_kind in ("chat_like", "chat_dislike"):
            raw_ctx["rating"] = "up" if payload.source_kind == "chat_like" else "down"
    safe_ctx = redact_sensitive_payload(raw_ctx, max_str_bytes=2048)
    if not isinstance(safe_ctx, dict):
        safe_ctx = {}
    if resolved_session_id is not None and isinstance(resolved_session_id, int):
        safe_ctx["session_id"] = resolved_session_id

    safe_note: str | None = None
    if payload.note:
        cleaned = redact_sensitive_text(payload.note, max_bytes=2000).strip()
        safe_note = cleaned[:2000] or None

    resolved_msg_id = payload.message_id if isinstance(payload.message_id, int) and payload.message_id > 0 else None
    submission_id_val = str(safe_ctx.get("submission_id") or "").strip()

    # Deduplicate/enrich when the frontend companion snapshot arrives after /product-feedback inbox save
    if payload.source_kind == "global_feedback" and submission_id_val:
        existing_snap = await session.scalar(
            select(EvalFeedbackSnapshot)
            .where(
                EvalFeedbackSnapshot.workspace_id == workspace.id,
                EvalFeedbackSnapshot.source_kind == "global_feedback",
                EvalFeedbackSnapshot.context_summary["submission_id"].astext == submission_id_val,
            )
            .order_by(EvalFeedbackSnapshot.id.desc())
            .limit(1)
        )
        if existing_snap is not None:
            if payload.route and (existing_snap.route == "/" or payload.route != "/"):
                existing_snap.route = payload.route[:255]
            if payload.viewport and payload.viewport != "unknown":
                existing_snap.viewport = payload.viewport[:32]
            if resolved_session_id is not None:
                existing_snap.session_id = resolved_session_id
            if resolved_trace_id is not None:
                existing_snap.trace_id = resolved_trace_id
            if payload.reason_tag:
                existing_snap.reason_tag = payload.reason_tag[:48]
            if safe_note:
                existing_snap.note = safe_note
            merged_ctx = dict(existing_snap.context_summary or {})
            merged_ctx.update(safe_ctx)
            existing_snap.context_summary = merged_ctx
            await session.flush()
            if commit:
                await session.commit()
                await session.refresh(existing_snap)
            return existing_snap

    # Deduplicate repeated edits of an unresolved chat feedback snapshot for the same message
    if payload.source_kind in ("chat_dislike", "chat_like") and resolved_msg_id is not None:
        existing_msg_snap = await session.scalar(
            select(EvalFeedbackSnapshot)
            .where(
                EvalFeedbackSnapshot.workspace_id == workspace.id,
                EvalFeedbackSnapshot.source_kind == payload.source_kind,
                EvalFeedbackSnapshot.message_id == resolved_msg_id,
                EvalFeedbackSnapshot.status == "NEW",
            )
            .order_by(EvalFeedbackSnapshot.id.desc())
            .limit(1)
        )
        if existing_msg_snap is not None:
            existing_msg_snap.route = payload.route[:255]
            existing_msg_snap.viewport = payload.viewport[:32]
            if resolved_session_id is not None:
                existing_msg_snap.session_id = resolved_session_id
            existing_msg_snap.trace_id = resolved_trace_id
            existing_msg_snap.reason_tag = payload.reason_tag[:48] if payload.reason_tag else None
            existing_msg_snap.note = safe_note
            merged_ctx = dict(existing_msg_snap.context_summary or {})
            merged_ctx.update(safe_ctx)
            existing_msg_snap.context_summary = merged_ctx
            await session.flush()
            if commit:
                await session.commit()
                await session.refresh(existing_msg_snap)
            return existing_msg_snap

    row = EvalFeedbackSnapshot(
        workspace_id=workspace.id,
        is_eval=bool(getattr(workspace, "is_eval", False)),
        source_kind=payload.source_kind,
        session_id=resolved_session_id,
        message_id=resolved_msg_id,
        trace_id=resolved_trace_id,
        route=payload.route[:255],
        viewport=payload.viewport[:32],
        reason_tag=(payload.reason_tag[:48] if payload.reason_tag else None),
        note=safe_note,
        context_summary=safe_ctx,
        status="NEW",
    )
    session.add(row)
    await session.flush()
    if commit:
        await session.commit()
        await session.refresh(row)
    return row
