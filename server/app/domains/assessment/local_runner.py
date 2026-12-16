"""Bounded in-process grading with the requesting browser's ephemeral BYOK context."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select

from app.domains.assessment import jobs
from app.domains.assessment.worker import execute_claim, reconcile
from app.models import ScoringRun, ScoringStep
from app.platform.runtime.local_byok import bind_local_byok, get_request_local_byok

_active: set[asyncio.Task] = set()
log = logging.getLogger("interviewbuddy.assessment_worker")


async def _pending_delay(factory, run_id: int) -> float | None:
    # SKIP LOCKED can miss every step during another short transaction.
    # Observe without taking another lock and never hold a connection during backoff.
    async with factory() as session:
        rows = (await session.execute(
            select(ScoringStep.next_retry_at)
            .join(ScoringRun)
            .where(ScoringRun.id == run_id, ScoringRun.status.in_(jobs.ACTIVE),
                   ScoringStep.status.in_(("QUEUED", "RETRY_WAIT")))
        )).scalars().all()
    if not rows:
        return None
    at = jobs.now()
    due = min((retry_at - at).total_seconds() if retry_at else 0 for retry_at in rows)
    return max(0.25, min(due + 0.1, 8.0))


async def _grade(run_id: int, factory) -> None:
    owner = f"local-byok-{run_id}"
    clock = asyncio.get_running_loop().time
    idle_since = clock()
    while clock() - idle_since < jobs.LOCAL_GRADING_IDLE.total_seconds():
        async with factory() as session:
            claim = await jobs.claim_step(session, owner, only_run_id=run_id)
        if claim is not None:
            await execute_claim(claim, owner, factory)
            idle_since = clock()
            continue
        delay = await _pending_delay(factory, run_id)
        if delay is None:
            break
        await asyncio.sleep(delay)
    await reconcile(factory)


def schedule_ephemeral_local_grading(run_id: int | None, run_meta: dict[str, Any] | None) -> bool:
    """Keep credentials in memory only. Durable worker reconciliation handles process loss."""
    if not run_id or not (run_meta or {}).get("ephemeral_local_byok"):
        return False
    captured_bundle = get_request_local_byok()
    if captured_bundle is None:
        return False

    from app.db import SessionLocal

    async def _run() -> None:
        try:
            with bind_local_byok(captured_bundle):
                await _grade(run_id, SessionLocal)
        except Exception as err:
            # Do not log SQL parameters, credentials or raw model responses.
            log.error("Local grading interrupted for run %s (%s)", run_id, type(err).__name__)

    task = asyncio.create_task(_run())
    _active.add(task)
    task.add_done_callback(_active.discard)
    return True
