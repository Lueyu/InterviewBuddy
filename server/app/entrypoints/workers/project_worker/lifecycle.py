"""统一后台 Worker 心跳上报与优雅排空（drain）。"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from contextvars import ContextVar
import os
import sys

from sqlalchemy.dialects.postgresql import insert

from app.models import WorkerHeartbeat
from app.ai.telemetry.http_middleware import get_logger

_CURRENT_STOP_EVENT: ContextVar[asyncio.Event | None] = ContextVar('_project_stop_event', default=None)


def _pkg():
    return sys.modules[__package__]


async def worker_heartbeat(factory, worker_id, step_id=None, *, presence_only=False):
    jobs = _pkg().jobs
    async with factory() as session:
        deployment = os.environ.get('INTERVIEWBUDDY_DEPLOYMENT') or os.environ.get('CAREERPILOT_DEPLOYMENT') or 'default'
        from app.ai.telemetry.alerts.config import AlertConfig
        AlertConfig(deployment=deployment)
        stmt = insert(WorkerHeartbeat).values(
            worker_id=worker_id,
            pid=os.getpid(),
            last_seen_at=jobs.utcnow(),
            current_step_id=step_id,
            role='project_worker',
            deployment=deployment,
        )
        updates = {'last_seen_at': jobs.utcnow(), 'role': 'project_worker', 'deployment': deployment}
        if not presence_only:
            updates['current_step_id'] = step_id
        await session.execute(stmt.on_conflict_do_update(index_elements=['worker_id'], set_=updates))
        await session.commit()


async def worker_presence(factory, worker_id, heartbeat_seconds, stop_event: asyncio.Event | None = None):
    """Combined-worker metadata only, independent of scoring/project leases."""
    from app.platform.runtime.failure_signals import FailureCode, record_failure
    pw = _pkg()
    while not (stop_event is not None and stop_event.is_set()):
        await _sleep_or_stop(heartbeat_seconds, stop_event)
        if stop_event is not None and stop_event.is_set():
            return
        try:
            async with asyncio.timeout(max(1, heartbeat_seconds)):
                await pw.worker_heartbeat(factory, worker_id, presence_only=True)
        except Exception:
            record_failure(FailureCode.WORKER_BEAT)


async def _sleep_or_stop(seconds: float, stop_event: asyncio.Event | None) -> None:
    if seconds <= 0:
        return
    if stop_event is None:
        await asyncio.sleep(seconds)
        return
    if stop_event.is_set():
        return
    with suppress(TimeoutError):
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)


async def _run_drainable(
    coro,
    stop_event: asyncio.Event | None,
    drain_timeout_seconds: float,
    force_cancel_event: asyncio.Event | None = None,
):
    from app.domains.assessment import worker as assessment_worker

    proj_token = _CURRENT_STOP_EVENT.set(stop_event)
    assess_token = assessment_worker._CURRENT_STOP_EVENT.set(stop_event)
    try:
        if stop_event is None:
            return await coro
        task = asyncio.create_task(coro)
        stop_waiter = asyncio.create_task(stop_event.wait())
        try:
            done, _ = await asyncio.wait({task, stop_waiter}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise
        finally:
            if not stop_waiter.done():
                stop_waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await stop_waiter
        if task in done:
            return await task

        # Shutdown requested while step is in flight: drain cleanly up to drain_timeout_seconds,
        # unless a second signal triggers immediate cancellation.
        get_logger('interviewbuddy.project_worker').info(
            'worker.drain.waiting',
            drain_timeout_seconds=drain_timeout_seconds,
        )
        wait_targets: set[asyncio.Task] = {task}
        force_waiter = asyncio.create_task(force_cancel_event.wait()) if force_cancel_event is not None else None
        if force_waiter is not None:
            wait_targets.add(force_waiter)
        try:
            if drain_timeout_seconds > 0:
                await asyncio.wait(wait_targets, timeout=drain_timeout_seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if force_waiter is not None and not force_waiter.done():
                force_waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await force_waiter
        if task.done():
            return await task
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return None
    finally:
        _CURRENT_STOP_EVENT.reset(proj_token)
        assessment_worker._CURRENT_STOP_EVENT.reset(assess_token)
