"""Bounded in-process grading with the requesting browser's ephemeral BYOK context."""
from __future__ import annotations

import asyncio
import logging
from contextvars import Context
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from app.domains.assessment import jobs
from app.domains.assessment.worker import execute_claim, reconcile
from app.models import ScoringRun, ScoringStep
from app.platform.runtime.local_byok import (
    LocalByokBundle, bind_local_byok, get_request_local_byok, resolve_local_byok_llm,
)

log = logging.getLogger("interviewbuddy.assessment_worker")


@dataclass
class _Runner:
    owner: str
    epoch: str
    task: asyncio.Task | None = None
    started: bool = False


_active: dict[int, _Runner] = {}


async def _pending_delay(factory, run_id: int, runner: _Runner) -> float | None:
    # A skipped workspace lock is not an empty queue. Never hold a connection
    # during backoff. Distinguish a scheduled provider wait from lock contention.
    async with factory() as session:
        run = await session.get(ScoringRun, run_id)
        if not run or not jobs.current_browser_run(run, runner.epoch, runner.owner):
            return None
        rows = (await session.execute(
            select(ScoringStep.status, ScoringStep.next_retry_at)
            .where(ScoringStep.run_id == run_id, ScoringStep.status.in_(jobs.ACTIVE))
        )).all()
    if not rows or any(status == "RUNNING" for status, _ in rows):
        return None
    at = jobs.now()
    return min((retry_at - at).total_seconds() if retry_at else 0 for _, retry_at in rows)


async def _interrupt(run_id, runner, factory) -> None:
    """Revoke this generation only. Preserve a different process's live claim."""
    try:
        async with asyncio.timeout(5):
            async with factory() as session:
                run, exam = await jobs.lock_run(session, run_id)
                if not run or not jobs.current_browser_run(run, runner.epoch, runner.owner) or (
                    exam.active_scoring_run_id != run_id or exam.scoring_generation != run.generation
                ):
                    return
                pending = (await session.scalars(select(ScoringStep).where(
                    ScoringStep.run_id == run_id, ScoringStep.status.in_(jobs.ACTIVE)
                ).with_for_update())).all()
                if any(s.status == "RUNNING" and s.lease_owner != runner.owner for s in pending):
                    return
                jobs.interrupt_local_steps(pending, jobs.now())
                await session.commit()
            await reconcile(factory)
    except Exception as err:
        log.error("Local grading cleanup failed for run %s (%s)", run_id, type(err).__name__)


async def _grade(run_id: int, factory, runner: _Runner | None = None, bundle=None) -> None:
    runner = runner or _Runner(f"local-byok-{uuid4().hex}", "")
    clock = asyncio.get_running_loop().time
    idle = jobs.LOCAL_GRADING_IDLE.total_seconds()
    max_backoff = jobs.LOCAL_RETRY_LIMIT.total_seconds()
    deadline = clock() + idle
    limit = deadline + max_backoff
    while True:
        async with factory() as session:
            claim = await jobs.claim_step(session, runner.owner, only_run_id=run_id, local_epoch=runner.epoch)
        if claim is not None:
            with bind_local_byok(bundle):
                await execute_claim(claim, runner.owner, factory)
            deadline = clock() + idle
            limit = deadline + max_backoff
            continue
        delay = await _pending_delay(factory, run_id, runner)
        if delay is None:
            break
        if delay > max_backoff:
            raise TimeoutError("provider backoff exceeds browser retention limit")
        if delay > 0:
            # Bound even repeated waits against a stalled or adjusted DB clock.
            deadline = min(limit, max(deadline, clock() + delay + idle))
        remaining = deadline - clock()
        if remaining <= 0:
            raise TimeoutError("local grading idle")
        await asyncio.sleep(min(remaining, max(0.25, min(delay + 0.1, 8.0))))
    await reconcile(factory)


def schedule_ephemeral_local_grading(run_id: int | None, run_meta: dict[str, Any] | None) -> bool:
    """Deduplicate in-process. Claim fencing also applies across API processes."""
    if not run_id or not run_meta or not run_meta.get("ephemeral_local_byok"):
        return False
    bundle = get_request_local_byok()
    if bundle is None:
        return False
    if bundle.models or bundle.fast_llm or bundle.tts or bundle.asr:
        primary = resolve_local_byok_llm()
        if primary is None:
            return False
        bundle = LocalByokBundle(llm=primary)

    from app.db import SessionLocal

    epoch = run_meta.get("local_grading_epoch") or ""
    owner = jobs.browser_owner(epoch) if epoch else f"local-byok-{run_id}-{uuid4().hex}"
    if run_meta.get("local_grading_owner") not in (None, owner):
        return False
    previous = _active.get(run_id)
    if previous and previous.task and not previous.task.done():
        if previous.epoch == epoch:
            return False
        previous.task.cancel()
    runner = _Runner(owner, epoch)

    async def _run() -> None:
        nonlocal bundle
        runner.started = True
        cancelled = False
        try:
            if previous and previous.task:
                await asyncio.gather(previous.task, return_exceptions=True)
            await _grade(run_id, SessionLocal, runner, bundle)
        except asyncio.CancelledError:
            cancelled = True
        except Exception as err:
            log.error("Local grading interrupted for run %s (%s)", run_id, type(err).__name__)
        else:
            return
        finally:
            del bundle
        await _interrupt(run_id, runner, SessionLocal)
        if cancelled:
            raise asyncio.CancelledError

    def done(_task) -> None:
        if _active.get(run_id) is runner:
            _active.pop(run_id)

    _active[run_id] = runner
    runner.task = asyncio.create_task(_run(), context=Context())
    runner.task.add_done_callback(done, context=Context())
    return True


async def shutdown_local_grading() -> None:
    from app.db import SessionLocal

    entries = list(_active.items())
    tasks = [runner.task for _, runner in entries if runner.task]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    # A coroutine cancelled before its first turn cannot execute its own cleanup.
    await asyncio.gather(*(
        _interrupt(run_id, runner, SessionLocal) for run_id, runner in entries if not runner.started
    ))
