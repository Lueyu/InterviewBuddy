"""Admission, lease renewal and cancellation for one study reply."""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from contextlib import suppress
from datetime import timedelta

from app.ai.harness.loop import run_turn
from app.ai.telemetry.http_middleware import bind_correlation_context, current_correlation_id, current_trace_id
from app.ai.telemetry.tracing import derive_otel_trace_id
from app.domains.study.chat.capacity import generation_event
from app.domains.study.chat.channels import execution_slots
from app.domains.study.chat.ports import StudyTurnRuntimePorts, build_study_turn_hooks
from app.models.study_chat import StudyMessage
from app.platform.i18n.core import message as localized_message
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError


def _pkg():
    return sys.modules[__package__]


async def _keep_generation_lease(message_id: int, attempt: int, stop_at: float):
    """Renew only this attempt, including when the provider is quiet."""
    while (started := time.monotonic()) < stop_at:
        remaining = stop_at - started
        extension = timedelta(seconds=min(remaining, _pkg().GENERATION_LEASE_SECONDS))
        try:
            async with asyncio.timeout(min(remaining, _pkg().GENERATION_HEARTBEAT_SECONDS)):
                if not await _pkg().publish(message_id, attempt, expires_at=func.statement_timestamp() + extension):
                    return
        except (SQLAlchemyError, TimeoutError) as exc:
            logging.getLogger(__name__).warning(
                "study lease renewal failed for message %s attempt %s (%s)", message_id, attempt, type(exc).__name__)
        await asyncio.sleep(max(0, started + _pkg().GENERATION_HEARTBEAT_SECONDS - time.monotonic()))


async def generate_reply(
    message_id: int,
    attempt: int,
    *,
    submitted_at=None,
    accepted_at=None,
    correlation_id: str | None = None,
    trace_id: str | None = None,
):
    current_task = asyncio.current_task()
    if current_task is not None:
        _pkg()._ACTIVE_GENERATIONS.add(current_task)
    try:
        async with _pkg().SessionLocal() as session:
            record = (await session.execute(select(StudyMessage, func.clock_timestamp()).where(
                StudyMessage.id == message_id, StudyMessage.attempt == attempt,
                StudyMessage.status == "generating", StudyMessage.expires_at > func.clock_timestamp(),
            ))).one_or_none()
        if record is None:
            return
        reply, checked_at = record
        saved_trace = (reply.coach or {}).get("trace") or {}
        resolved_corr = correlation_id or saved_trace.get("correlation_id") or current_correlation_id()
        raw_trace = trace_id if trace_id is not None else (saved_trace.get("trace_id") or current_trace_id())
        resolved_trace = str(raw_trace or "").strip() or derive_otel_trace_id(None)
        with bind_correlation_context(resolved_corr, resolved_trace):
            slots = execution_slots()
            remaining = (reply.expires_at - checked_at).total_seconds()
            try:
                settings = _pkg().get_settings()
                if _pkg()._WAITING_GENERATIONS >= settings.study_generation_global_limit:
                    raise TimeoutError
                _pkg()._WAITING_GENERATIONS += 1
                try:
                    await asyncio.wait_for(slots.acquire(), min(settings.study_generation_wait_seconds, max(0, remaining)))
                finally:
                    _pkg()._WAITING_GENERATIONS -= 1
            except (TimeoutError, asyncio.CancelledError) as exc:
                coach = {**reply.coach, "trace": dict((reply.coach or {}).get("trace") or {})}
                cancelled = isinstance(exc, asyncio.CancelledError)
                trace = coach["trace"]
                trace.update(stage="interrupted" if cancelled else "failed", error_kind="cancelled" if cancelled else "capacity")
                generation_event(trace, "cancelled" if cancelled else "failed", attempt)
                with suppress(Exception):
                    async with asyncio.timeout(2):
                        await _pkg().publish(
                            message_id,
                            attempt,
                            coach=coach,
                            status="interrupted" if cancelled else "failed",
                            expires_at=None,
                            error=localized_message(
                                "study.error.interrupted" if cancelled else "study.error.failed",
                                coach.get("response_language", "zh-CN"),
                            ),
                        )
                if cancelled:
                    raise
                return
            try:
                await _pkg()._execute_reply(message_id, attempt, submitted_at=submitted_at, accepted_at=accepted_at)
            finally:
                slots.release()
    finally:
        if current_task is not None:
            _pkg()._ACTIVE_GENERATIONS.discard(current_task)


async def _generate(turn, settings, deadline, trace, save, fail, language):
    """Delegate Study turn generation into `app.ai.harness.loop.run_turn`."""
    await run_turn(
        turn,
        settings,
        deadline,
        trace,
        save,
        fail,
        language,
        ports=StudyTurnRuntimePorts(_pkg()),
        hooks=build_study_turn_hooks(),
    )


__all__ = ["_generate", "_keep_generation_lease", "generate_reply"]
