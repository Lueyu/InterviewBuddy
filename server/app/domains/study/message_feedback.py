"""One active feedback choice per reply and its outstanding review evidence."""
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.context import current_rsi_attribution
from app.models.eval import EvalFeedbackSnapshot
from app.models.rsi import MessageFeedback, RsiEvalJob
from app.models.study_chat import StudyMessage
from app.models.system_diagnostic import SystemDiagnostic
from app.models.workspace import Workspace


async def _retire_previous(
    db: AsyncSession, workspace_id: int, message_id: int, now: datetime, rating: str | None,
) -> None:
    """Close stale pending work in the same transaction as the vote. Preserve resolved history."""
    kinds = {"chat_like", "chat_dislike"}
    if rating:
        kinds.remove("chat_like" if rating == "up" else "chat_dislike")
    await db.execute(
        update(EvalFeedbackSnapshot)
        .where(
            EvalFeedbackSnapshot.workspace_id == workspace_id,
            EvalFeedbackSnapshot.message_id == message_id,
            EvalFeedbackSnapshot.source_kind.in_(kinds),
            EvalFeedbackSnapshot.status.in_(("NEW", "TRIAGED", "IN_PROGRESS")),
        )
        .values(
            status="DISMISSED",
            resolved_note=f"user_switched_to_thumbs_{rating}" if rating else "feedback_revoked",
            resolved_at=now,
        )
    )
    await db.execute(
        update(SystemDiagnostic)
        .where(
            SystemDiagnostic.workspace_id == workspace_id,
            SystemDiagnostic.category == SystemDiagnostic.CATEGORY_STUDY_CHAT,
            SystemDiagnostic.source_task_id == f"study_msg:{message_id}",
            SystemDiagnostic.outcome == SystemDiagnostic.OUTCOME_FAILED,
            SystemDiagnostic.error_code.startswith("USER_FEEDBACK_", autoescape=True),
        )
        .values(
            outcome=SystemDiagnostic.OUTCOME_SUPERSEDED,
            user_action="feedback_changed" if rating else "feedback_revoked",
            user_action_at=now,
        )
    )


async def save_choice(
    db: AsyncSession, ws: Workspace, reply: StudyMessage, *, rating: str, reason_tag: str | None,
    note: str | None, now: datetime,
) -> MessageFeedback:
    """The caller locks the owned reply for the whole change, including snapshot capture."""
    existing = await db.scalar(select(MessageFeedback).where(
        MessageFeedback.workspace_id == ws.id, MessageFeedback.message_id == reply.id,
    ))
    await _retire_previous(db, ws.id, reply.id, now, rating)
    if existing is not None:
        existing.rating = rating
        existing.reason_tag = reason_tag
        existing.note = note
        existing.is_eval = bool(ws.is_eval)
        existing.updated_at = now
        return existing

    attr = current_rsi_attribution()
    trace = (reply.coach or {}).get("trace")
    rsi = trace.get("rsi") if isinstance(trace, dict) else None
    rsi = rsi if isinstance(rsi, dict) else {}
    release_sha = rsi.get("release_sha") or attr.release_sha
    experiment_id = rsi.get("experiment_id")
    if experiment_id is None:
        experiment_id = attr.experiment_id
    variant = rsi.get("variant") or attr.variant
    if experiment_id is None:
        job = await db.scalar(select(RsiEvalJob).where(
            RsiEvalJob.workspace_id == ws.id,
            RsiEvalJob.target_kind == "study_chat", RsiEvalJob.target_id == f"msg:{reply.id}",
        ))
        if job is not None:
            release_sha = release_sha or job.release_sha
            experiment_id, variant = job.experiment_id, job.variant
    choice = MessageFeedback(
        workspace_id=ws.id, session_id=reply.session_id, message_id=reply.id,
        rating=rating, reason_tag=reason_tag, note=note,
        release_sha=release_sha, experiment_id=experiment_id, variant=variant,
        is_eval=bool(ws.is_eval), created_at=now, updated_at=now,
    )
    db.add(choice)
    return choice


async def revoke_choice(db: AsyncSession, workspace_id: int, message_id: int, now: datetime) -> bool:
    deleted_id = await db.scalar(
        delete(MessageFeedback).where(
            MessageFeedback.workspace_id == workspace_id, MessageFeedback.message_id == message_id,
        ).returning(MessageFeedback.id)
    )
    await _retire_previous(db, workspace_id, message_id, now, None)
    return deleted_id is not None
