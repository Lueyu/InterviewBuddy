"""统一后台 Worker 主轮询循环（评分队列 + 笔记队列 + 项目分析阶段队列）与进程信号入口。"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
import logging
import os
from pathlib import Path
import signal
import sys
import time
from uuid import uuid4

from app.db import engine
from app.entrypoints.runtime_assembly import assemble_worker_runtime, register_runtime_hooks
from app.entrypoints.workers.project_worker.lifecycle import _run_drainable, _sleep_or_stop, worker_presence
from app.models import AppSetting
from app.ai.telemetry.http_middleware import configure_logging, get_logger
from app.platform.runtime.recovery_control import RecoveryBlocked, require_normal

log = logging.getLogger('interviewbuddy.project_worker')
register_runtime_hooks()

def _pkg():
    return sys.modules[__package__]

async def serve(
    poll_seconds=2,
    lease_seconds=None,
    heartbeat_seconds=10,
    once=False,
    factory=None,
    *,
    ready_file=None,
    stop_event: asyncio.Event | None = None,
    force_cancel_event: asyncio.Event | None = None,
    drain_timeout_seconds: float = 15.0,
    stop_file: Path | None = None,
):
    from app.config import get_settings
    get_settings().require_secure_personal_startup()
    assemble_worker_runtime()
    pw = _pkg()
    if factory is None:
        factory = pw.SessionLocal
    jobs = pw.jobs
    analysis = pw.analysis
    async def allowed():
        try:
            async with factory() as session:
                await pw.require_normal(session)
        except RecoveryBlocked:
            log.warning('Worker stopped: RECOVERY_QUARANTINED; jobs and leases unchanged')
            return False
        return True
    if not await allowed():
        return
    # Allow longer host scheduling stalls during streamed project analysis.
    # An explicit lease override still applies to both kinds of job.
    scoring_lease = 45 if lease_seconds is None else lease_seconds
    project_lease = 180 if lease_seconds is None else lease_seconds
    if heartbeat_seconds >= min(scoring_lease, project_lease):
        raise ValueError('heartbeat must be shorter than lease')
    worker_id=f'{os.getpid()}-{analysis.PROMPT_BUNDLE_VERSION}-{uuid4().hex}'

    if stop_file is not None:
        stop_event = stop_event or asyncio.Event()
        with suppress(OSError):
            stop_file.unlink(missing_ok=True)

    async def watch_stop_file():
        while stop_file is not None and not stop_event.is_set():
            if stop_file.exists():
                get_logger('interviewbuddy.project_worker').info('worker.stop_file.detected', stop_file=str(stop_file))
                stop_event.set()
                return
            await asyncio.sleep(0.15)

    def _stopping() -> bool:
        return stop_event is not None and stop_event.is_set()

    async def announce_worker():
        nonlocal ready_file
        await pw.worker_heartbeat(factory, worker_id)
        if ready_file is not None:
            ready_file.touch(exist_ok=False)
            ready_file = None

    stop_watcher = asyncio.create_task(watch_stop_file()) if stop_file is not None else None
    try:
        # An upgraded worker may be launched by the ordinary personal startup
        # during the drain. Advertise its version without touching old checkpoints.
        while not _stopping():
            if not await allowed():
                return
            async with factory() as session:
                handoff = await session.get(AppSetting, jobs.HANDOFF_KEY)
            if not handoff or handoff.value.get('target_prompt') != analysis.PROMPT_BUNDLE_VERSION:
                break
            await announce_worker()
            if once or _stopping():
                break
            await _sleep_or_stop(poll_seconds, stop_event)
        if _stopping():
            return
    except BaseException:
        if stop_watcher is not None:
            stop_watcher.cancel()
            with suppress(asyncio.CancelledError):
                await stop_watcher
        raise
    else:
        if _stopping() and stop_watcher is not None:
            stop_watcher.cancel()
            with suppress(asyncio.CancelledError):
                await stop_watcher
    presence=asyncio.create_task(worker_presence(factory,worker_id,heartbeat_seconds,stop_event))
    from app.ai.telemetry.metrics import disable_worker_metric_rollup, enable_worker_metric_rollup, flush_worker_metric_rollups
    enable_worker_metric_rollup(worker_id)
    next_outbox_sweep=0.0
    next_expired_exam_sweep=0.0
    next_metrics_flush=0.0

    async def _flush_metrics_now() -> None:
        nonlocal next_metrics_flush
        with suppress(Exception):
            async with factory() as metrics_session:
                await flush_worker_metric_rollups(metrics_session)
        next_metrics_flush=time.monotonic()+15.0

    try:
        while not _stopping():
            if not await allowed():
                return
            await announce_worker()
            if time.monotonic()>=next_metrics_flush:
                await _flush_metrics_now()
            from app.domains.assessment import jobs as assessment_jobs
            from app.domains.assessment import worker as assessment_worker
            if time.monotonic()>=next_outbox_sweep:
                async with factory() as session:
                    database_identity=str(session.get_bind().url)
                await assessment_worker.sweep_outbox(factory,database_identity)
                next_outbox_sweep=time.monotonic()+60
            if time.monotonic()>=next_expired_exam_sweep:
                from app.domains.assessment.expiration import sweep_expired_exams
                try:
                    await sweep_expired_exams(factory)
                except (asyncio.CancelledError, RecoveryBlocked):
                    raise
                except Exception:
                    log.exception("worker.expired_exam_sweep_failed")
                finally:
                    next_expired_exam_sweep=time.monotonic()+15.0
            await assessment_worker.reconcile(factory)
            if _stopping():
                break
            async with factory() as session:
                grading=await assessment_jobs.claim_step(session,worker_id,scoring_lease)
            if grading:
                await _run_drainable(
                    assessment_worker.execute_claim(grading,worker_id,factory,scoring_lease,heartbeat_seconds),
                    stop_event,
                    drain_timeout_seconds,
                    force_cancel_event,
                )
                await assessment_worker.reconcile(factory)
                await _flush_metrics_now()
                if once or _stopping():return
            if _stopping():
                break
            from app.domains.study.notes import process_next_note_job
            note = await _run_drainable(
                process_next_note_job(factory),
                stop_event,
                drain_timeout_seconds,
                force_cancel_event,
            )
            if note:
                await _flush_metrics_now()
            if _stopping():
                return
            if note and once:
                return
            if once:
                return
            if not (grading or note):
                from app.ai.rag.knowledge_indexer import process_next_knowledge_index_job
                kb_ran = await _run_drainable(
                    process_next_knowledge_index_job(factory, worker_id),
                    stop_event,
                    drain_timeout_seconds,
                    force_cancel_event,
                )
                if kb_ran:
                    await _flush_metrics_now()
                if _stopping():
                    return
                if kb_ran and once:
                    return
                from app.ai.rsi.online_judge import process_next_rsi_eval_job
                rsi_ran = await _run_drainable(
                    process_next_rsi_eval_job(factory, worker_id),
                    stop_event,
                    drain_timeout_seconds,
                    force_cancel_event,
                )
                if rsi_ran:
                    await _flush_metrics_now()
                if _stopping():
                    return
                if rsi_ran and once:
                    return
                dream_ran = False
                if not (kb_ran or rsi_ran):
                    from app.entrypoints.workers.dream_jobs import process_next_dream_job
                    dream_ran = await _run_drainable(
                        process_next_dream_job(factory, worker_id),
                        stop_event,
                        drain_timeout_seconds,
                        force_cancel_event,
                    )
                    if dream_ran:
                        await _flush_metrics_now()
                if not (kb_ran or rsi_ran or dream_ran):
                    await _sleep_or_stop(poll_seconds, stop_event)
    finally:
        if stop_watcher is not None:
            stop_watcher.cancel()
            with suppress(asyncio.CancelledError):await stop_watcher
        if presence:
            presence.cancel()
            with suppress(asyncio.CancelledError):await presence
        if _stopping():
            with suppress(Exception):
                async with asyncio.timeout(2):
                    await pw.worker_heartbeat(factory, worker_id, step_id=None)
        with suppress(Exception):
            async with asyncio.timeout(2):
                async with factory() as final_metrics_session:
                    await flush_worker_metric_rollups(final_metrics_session)
        disable_worker_metric_rollup()

def main():
    from app.config import get_settings
    get_settings().require_secure_personal_startup()
    assemble_worker_runtime()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--poll-seconds',type=float,default=2)
    parser.add_argument('--lease-seconds',type=float,help='override the lease for both scoring and project stages')
    parser.add_argument('--heartbeat-seconds',type=float,default=10)
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--ready-file', type=Path, help='create this file after the first persisted heartbeat')
    parser.add_argument('--drain-timeout', dest='drain_timeout_seconds', type=float, default=15.0,
                        help='seconds to wait for in-flight work before cancelling and releasing leases')
    parser.add_argument('--stop-file', type=Path, help='cooperative shutdown flag file (used on Windows)')
    args=parser.parse_args()
    settings = get_settings()
    worker_log = (
        "logs/interviewbuddy-worker.log"
        if "LOG_FILE" not in os.environ and settings.log_file == "logs/interviewbuddy.log"
        else None
    )
    configure_logging(settings, log_file=worker_log)
    async def run():
        from app.platform.security.outbound import close_model_clients
        stop = asyncio.Event()
        force_cancel = asyncio.Event()
        stop_triggered = False
        loop = asyncio.get_running_loop()
        previous = {}

        def _on_signal(*_):
            nonlocal stop_triggered
            if not stop_triggered and not stop.is_set():
                stop_triggered = True
                loop.call_soon_threadsafe(stop.set)
            else:
                loop.call_soon_threadsafe(force_cancel.set)

        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, _on_signal)
        try:
            await serve(
                **vars(args),
                stop_event=stop,
                force_cancel_event=force_cancel,
            )
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            await close_model_clients()
            await engine.dispose()
    asyncio.run(run())

