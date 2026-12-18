"""AI Live 任务取消、重试、错误清理、崩溃恢复与实时 SSE 订阅流。"""
from __future__ import annotations
from app.domains.assessment.live_tasks.state import _elapsed_ms_for, _map_status, create_live_exam_task
import asyncio
import datetime as dt
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.errors import (
    StructuredHttpError,
    build_error_object,
    classify_llm_error,
    sanitize_upstream_text,
)
from app import db as app_db
from app.platform.i18n.generation import with_output_language
from app.platform.i18n.core import Locale, request_language, using_language
from app.models.app_setting import AppSetting
from app.models.assessment import ScoringRun
from app.models.background_task import BackgroundTask
from app.models.exam import Exam
from app.models.podcast import PodcastEpisode
from app.models.project import Project
from app.models.project_analysis import ProjectAnalysis
from app.models.question import Question
from app.models.system_diagnostic import SystemDiagnostic
from app.models.workspace import Workspace
from app.ai.telemetry.http_middleware import current_correlation_id
from app.ai.telemetry.diagnostics import record_diagnostic, record_user_action, redact_sensitive_text
from app.domains.assessment.exams import (
    InterviewExamConfig,
    LiveExamPaperSchema,
    QuestionFormat,
    _resolve_live_skill,
    build_live_exam_system_prompt,
    fill_missing_live_questions_from_bank,
    resolve_live_exam_llm_config,
    validate_and_build_live_question_detailed,
)
from app.ai.llm.adapter import adapter as llm_adapter
from app.ai.llm.adapter import prompt_messages
from app.ai.llm.dialect import resolve_dialect
from app.platform.security.outbound import OutboundPolicyError
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.structured_output import _is_endpoint_schema_unsupported, _mark_endpoint_schema_unsupported, compile_strict_response_format, extract_json_text

from app.domains.assessment.live_tasks.state import (
    _ACTIVE_TASKS,
    _SUBSCRIBERS,
    _checkpoint,
    _default_stages,
    _mark_stage,
    _publish,
    _spawn_task_runner,
    _utc_now,
    count_active_live_exam_tasks,
    MAX_CONCURRENT_LIVE_EXAM_TASKS,
    serialize_background_task,
)

async def shutdown_active_tasks() -> None:
    """Gracefully cancel in-flight live-exam background tasks during FastAPI lifespan shutdown."""
    tasks_to_stop = list(_ACTIVE_TASKS.values())
    for task in tasks_to_stop:
        if not task.done():
            task.cancel()
    for task in tasks_to_stop:
        with suppress(BaseException):
            await asyncio.wait_for(task, timeout=2.0)
    _ACTIVE_TASKS.clear()
    _SUBSCRIBERS.clear()


async def cancel_live_exam_task(session: AsyncSession, workspace_id: int, task_id: str) -> dict[str, Any]:
    row = await session.scalar(
        select(BackgroundTask)
        .where(BackgroundTask.id == task_id, BackgroundTask.workspace_id == workspace_id)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404, "Background task not found")
    if row.status in (BackgroundTask.STATUS_COMPLETED, BackgroundTask.STATUS_FAILED, BackgroundTask.STATUS_CANCELLED):
        return serialize_background_task(row)

    row.status = BackgroundTask.STATUS_CANCELLED
    row.stage = "cancelled"
    row.finished_at = _utc_now()
    row.updated_at = _utc_now()
    await session.commit()

    active_task = _ACTIVE_TASKS.get(task_id)
    if active_task is not None and not active_task.done():
        active_task.cancel()

    await session.refresh(row)
    snap = serialize_background_task(row)
    _publish(task_id, "cancelled", snap)
    return snap


def _dismissed_setting_key(workspace_id: int) -> str:
    return f"ws:{workspace_id}:task_errors_dismissed"


async def _load_dismissed_state(session: AsyncSession, workspace_id: int) -> tuple[dt.datetime | None, set[str]]:
    row = await session.get(AppSetting, _dismissed_setting_key(workspace_id))
    val = row.value if row and isinstance(row.value, dict) else {}
    cleared_raw = val.get("cleared_before")
    cleared_dt: dt.datetime | None = None
    if isinstance(cleared_raw, str) and cleared_raw.strip():
        with suppress(ValueError):
            parsed = dt.datetime.fromisoformat(cleared_raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            cleared_dt = parsed
    raw_ids = val.get("dismissed_ids")
    dismissed_ids = {str(x) for x in raw_ids if isinstance(x, str)} if isinstance(raw_ids, list) else set()
    return cleared_dt, dismissed_ids


async def _save_dismissed_state(
    session: AsyncSession,
    workspace_id: int,
    *,
    cleared_before: dt.datetime | None,
    dismissed_ids: set[str],
) -> None:
    key = _dismissed_setting_key(workspace_id)
    row = await session.get(AppSetting, key)
    payload = {
        "cleared_before": cleared_before.isoformat() if cleared_before else None,
        "dismissed_ids": sorted(dismissed_ids)[-500:],
    }
    if row is None:
        session.add(AppSetting(key=key, value=payload))
    else:
        row.value = payload


def _fallback_diag_snapshot_from_bg_task(row: BackgroundTask) -> dict[str, Any]:
    err = row.error_detail if isinstance(row.error_detail, dict) else {}
    return {
        "category": SystemDiagnostic.CATEGORY_EXAM_GENERATION,
        "outcome": SystemDiagnostic.OUTCOME_FAILED if row.status == BackgroundTask.STATUS_FAILED else "cancelled",
        "severity": "error" if row.status == BackgroundTask.STATUS_FAILED else "info",
        "workspace_id": row.workspace_id,
        "error_code": err.get("code") if isinstance(err, dict) else None,
        "model": row.model_name,
        "duration_ms": _elapsed_ms_for(row),
        "summary": {
            "target_count": row.target_count,
            "ai_total_count": row.completed_count,
            "retry_rounds": row.retry_round,
            "title": row.title,
        },
        "repro_payload": {
            "input": {"config": dict(row.config_json or {})},
            "stages": list(row.stages_json or []),
            "thinking_log": list(row.thinking_log or []),
            "error": err,
        },
    }


async def retry_live_exam_task(session: AsyncSession, ws: Workspace, task_id: str) -> dict[str, Any]:
    # Lock Workspace BEFORE BackgroundTask (matching persistence.py & state.py lock order) to prevent AB-BA deadlocks
    await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    row = await session.scalar(
        select(BackgroundTask)
        .where(BackgroundTask.id == task_id, BackgroundTask.workspace_id == ws.id)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404, "Background task not found")
    if row.kind != BackgroundTask.KIND_AI_LIVE_EXAM:
        raise HTTPException(409, "此任务不支持重新出卷，请在原入口重新提交材料。")
    if row.status in (BackgroundTask.STATUS_QUEUED, BackgroundTask.STATUS_RUNNING):
        return serialize_background_task(row)
    cfg_json = dict(row.config_json or {})
    ia_cfg = InterviewExamConfig.model_validate(cfg_json["interview_agent"])
    q_count = int(cfg_json.get("question_count") or row.target_count or 5)
    duration_min = int(cfg_json.get("duration_minutes") or 20)
    fallback_snap = _fallback_diag_snapshot_from_bg_task(row)

    deleted_id = await session.scalar(
        delete(BackgroundTask)
        .where(
            BackgroundTask.id == task_id,
            BackgroundTask.workspace_id == ws.id,
            BackgroundTask.status.notin_((BackgroundTask.STATUS_QUEUED, BackgroundTask.STATUS_RUNNING)),
        )
        .returning(BackgroundTask.id)
    )
    if deleted_id is None:
        raise HTTPException(409, "Background task was already retried or removed")
    await session.flush()

    # Archive/annotate developer diagnostic once this caller has atomically claimed the retry
    await record_user_action(task_id, "retried", workspace_id=ws.id, fallback_snapshot=fallback_snap)

    created = await create_live_exam_task(
        session,
        ws,
        config=ia_cfg,
        question_count=q_count,
        duration_minutes=duration_min,
        idempotency_key=None,
    )
    created["replaced_task_id"] = task_id
    return created


async def delete_or_dismiss_task(session: AsyncSession, workspace_id: int, task_id: str) -> dict[str, Any]:
    """Physically delete a non-running BackgroundTask or dismiss an aggregated failed task from Task Center,
    while guaranteeing developer diagnostic retention in system_diagnostics."""
    if ":" not in task_id:
        row = await session.scalar(
            select(BackgroundTask)
            .where(BackgroundTask.id == task_id, BackgroundTask.workspace_id == workspace_id)
            .with_for_update()
        )
        if row is None:
            raise HTTPException(404, "Background task not found")
        if row.status in (BackgroundTask.STATUS_QUEUED, BackgroundTask.STATUS_RUNNING):
            raise HTTPException(409, "Cancel active task before deleting")
        fallback_snap = _fallback_diag_snapshot_from_bg_task(row)
        await record_user_action(task_id, "deleted", workspace_id=workspace_id, fallback_snapshot=fallback_snap)
        await session.delete(row)
        await session.commit()
        return {"ok": True, "deleted_id": task_id, "mode": "deleted"}

    prefix, _, raw_id = task_id.partition(":")
    if prefix not in {"scoring", "project_analysis", "podcast"} or not raw_id.isdigit():
        raise HTTPException(404, "Task not found")
    item_id = int(raw_id)
    cat_map = {
        "scoring": SystemDiagnostic.CATEGORY_EXAM_SCORING,
        "project_analysis": SystemDiagnostic.CATEGORY_PROJECT_ANALYSIS,
        "podcast": SystemDiagnostic.CATEGORY_PODCAST,
    }
    err_msg: str | None = None
    if prefix == "scoring":
        sr = await session.scalar(select(ScoringRun).where(ScoringRun.id == item_id, ScoringRun.workspace_id == workspace_id))
        if sr is None:
            raise HTTPException(404, "Task not found")
        err_msg = sr.error
    elif prefix == "project_analysis":
        pa = await session.scalar(select(ProjectAnalysis).where(ProjectAnalysis.id == item_id, ProjectAnalysis.workspace_id == workspace_id))
        if pa is None:
            raise HTTPException(404, "Task not found")
        err_msg = pa.error
    else:
        ep = await session.scalar(select(PodcastEpisode).where(PodcastEpisode.id == item_id, PodcastEpisode.workspace_id == workspace_id))
        if ep is None:
            raise HTTPException(404, "Task not found")
        err_msg = ep.error

    await record_user_action(
        task_id,
        "deleted",
        workspace_id=workspace_id,
        fallback_snapshot={
            "category": cat_map[prefix],
            "outcome": SystemDiagnostic.OUTCOME_FAILED,
            "severity": "error",
            "workspace_id": workspace_id,
            "error_code": f"{prefix.upper()}_FAILED",
            "summary": {"message": err_msg or "failed"},
            "repro_payload": {"source_task_id": task_id, "error": err_msg},
        },
    )
    cleared_before, dismissed_ids = await _load_dismissed_state(session, workspace_id)
    dismissed_ids.add(task_id)
    await _save_dismissed_state(session, workspace_id, cleared_before=cleared_before, dismissed_ids=dismissed_ids)
    await session.commit()
    return {"ok": True, "deleted_id": task_id, "mode": "dismissed"}


async def clear_workspace_task_errors(
    session: AsyncSession,
    workspace_id: int,
    *,
    client_errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Archive all failed tasks & client errors into system_diagnostics, physically delete failed
    BackgroundTasks, and persist workspace error clear watermark for aggregated business tables."""
    now_utc = _utc_now()

    # 1. Archive & physically delete failed BackgroundTask rows
    failed_bg = (
        await session.scalars(
            select(BackgroundTask).where(
                BackgroundTask.workspace_id == workspace_id,
                BackgroundTask.status == BackgroundTask.STATUS_FAILED,
            )
        )
    ).all()
    for row in failed_bg:
        await record_user_action(
            row.id,
            "cleared",
            workspace_id=workspace_id,
            fallback_snapshot=_fallback_diag_snapshot_from_bg_task(row),
        )
    deleted_bg_count = len(failed_bg)
    if failed_bg:
        await session.execute(
            delete(BackgroundTask).where(
                BackgroundTask.workspace_id == workspace_id,
                BackgroundTask.status == BackgroundTask.STATUS_FAILED,
            )
        )

    # 2. Archive & dismiss failed aggregated tasks (ScoringRun, ProjectAnalysis, PodcastEpisode)
    cleared_before, dismissed_ids = await _load_dismissed_state(session, workspace_id)
    dismissed_now = 0

    scoring_rows = (
        await session.scalars(select(ScoringRun).where(ScoringRun.workspace_id == workspace_id).order_by(ScoringRun.created_at.desc()).limit(30))
    ).all()
    for sr in scoring_rows:
        if _map_status(sr.status) == "failed":
            tid = f"scoring:{sr.id}"
            if tid not in dismissed_ids:
                await record_user_action(
                    tid,
                    "cleared",
                    workspace_id=workspace_id,
                    fallback_snapshot={
                        "category": SystemDiagnostic.CATEGORY_EXAM_SCORING,
                        "outcome": SystemDiagnostic.OUTCOME_FAILED,
                        "severity": "error",
                        "workspace_id": workspace_id,
                        "error_code": "EXAM_SCORING_FAILED",
                        "summary": {"exam_id": sr.exam_id, "message": sr.error},
                        "repro_payload": {"exam_id": sr.exam_id, "error": sr.error},
                    },
                )
                dismissed_ids.add(tid)
                dismissed_now += 1

    pa_rows = (
        await session.scalars(select(ProjectAnalysis).where(ProjectAnalysis.workspace_id == workspace_id).order_by(ProjectAnalysis.created_at.desc()).limit(30))
    ).all()
    for pa in pa_rows:
        if _map_status(pa.status) == "failed":
            tid = f"project_analysis:{pa.id}"
            if tid not in dismissed_ids:
                await record_user_action(
                    tid,
                    "cleared",
                    workspace_id=workspace_id,
                    fallback_snapshot={
                        "category": SystemDiagnostic.CATEGORY_PROJECT_ANALYSIS,
                        "outcome": SystemDiagnostic.OUTCOME_FAILED,
                        "severity": "error",
                        "workspace_id": workspace_id,
                        "error_code": "PROJECT_ANALYSIS_FAILED",
                        "summary": {"project_id": pa.project_id, "message": pa.error},
                        "repro_payload": {"project_id": pa.project_id, "error": pa.error},
                    },
                )
                dismissed_ids.add(tid)
                dismissed_now += 1

    pod_rows = (
        await session.scalars(
            select(PodcastEpisode).where(
                PodcastEpisode.workspace_id == workspace_id,
                PodcastEpisode.status.in_(("script_failed", "audio_failed")),
            )
        )
    ).all()
    for ep in pod_rows:
        tid = f"podcast:{ep.id}"
        if tid not in dismissed_ids:
            await record_user_action(
                tid,
                "cleared",
                workspace_id=workspace_id,
                fallback_snapshot={
                    "category": SystemDiagnostic.CATEGORY_PODCAST,
                    "outcome": SystemDiagnostic.OUTCOME_FAILED,
                    "severity": "error",
                    "workspace_id": workspace_id,
                    "error_code": f"PODCAST_{ep.status.upper()}",
                    "summary": {"episode_id": ep.id, "title": ep.title, "message": ep.error},
                    "repro_payload": {"episode_id": ep.id, "status": ep.status, "error": ep.error},
                },
            )
            dismissed_ids.add(tid)
            dismissed_now += 1

    # 3. Archive any purely client-side captured error records before clearing
    archived_client_errors = 0
    for ce in (client_errors or [])[:30]:
        if not isinstance(ce, dict):
            continue
        err_obj = ce.get("error") if isinstance(ce.get("error"), dict) else {}
        code = str(err_obj.get("code") or ce.get("code") or "CLIENT_ERROR")[:64]
        task_ref = str(ce.get("taskId") or ce.get("id") or "")[:64] or f"client_err:{uuid4().hex[:12]}"
        await record_user_action(
            task_ref,
            "cleared",
            workspace_id=workspace_id,
            fallback_snapshot={
                "category": SystemDiagnostic.CATEGORY_API_ERROR,
                "outcome": SystemDiagnostic.OUTCOME_FAILED,
                "severity": "warning",
                "correlation_id": err_obj.get("request_id") or ce.get("request_id"),
                "workspace_id": workspace_id,
                "error_code": code,
                "summary": {
                    "request_path": ce.get("path"),
                    "http_method": ce.get("method"),
                    "message": err_obj.get("message") or ce.get("message"),
                },
                "repro_payload": {"client_error": ce},
            },
        )
        archived_client_errors += 1

    await _save_dismissed_state(session, workspace_id, cleared_before=now_utc, dismissed_ids=dismissed_ids)
    await session.commit()
    return {
        "ok": True,
        "deleted_background_tasks": deleted_bg_count,
        "dismissed_aggregated_tasks": dismissed_now,
        "archived_client_errors": archived_client_errors,
        "cleared_at": now_utc.isoformat(),
    }


async def recover_interrupted() -> int:
    """Mark any queued/running background tasks from a prior crashed process as failed on startup."""
    now = _utc_now()
    err_obj = build_error_object("TASK_INTERRUPTED_BY_RESTART", lang="zh-CN")
    async with app_db.SessionLocal() as db:
        res = await db.execute(
            update(BackgroundTask)
            .where(BackgroundTask.status.in_((BackgroundTask.STATUS_QUEUED, BackgroundTask.STATUS_RUNNING)))
            .values(
                status=BackgroundTask.STATUS_FAILED,
                stage="failed",
                error_detail=err_obj,
                finished_at=now,
                updated_at=now,
            )
            .returning(BackgroundTask.id, BackgroundTask.workspace_id, BackgroundTask.title)
        )
        rows = res.all()
        await db.commit()
    for task_id, ws_id, title in rows:
        await record_diagnostic(
            category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
            outcome=SystemDiagnostic.OUTCOME_FAILED,
            severity="warning",
            workspace_id=ws_id,
            source_task_id=task_id,
            error_code="TASK_INTERRUPTED_BY_RESTART",
            summary={
                "title": title,
                "message": err_obj.get("message"),
            },
            repro_payload={
                "error": err_obj,
            },
        )
    return len(rows)


async def stream_task_events(workspace_id: int, task_id: str) -> AsyncIterator[str]:
    """Yield SSE frames for a BackgroundTask, starting with current DB snapshot and streaming live updates."""
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
    _SUBSCRIBERS.setdefault(task_id, set()).add(queue)
    try:
        async with app_db.SessionLocal() as db:
            row = await db.scalar(
                select(BackgroundTask).where(BackgroundTask.id == task_id, BackgroundTask.workspace_id == workspace_id)
            )
            if row is None:
                yield "event: error\ndata: " + json.dumps({"code": "NOT_FOUND"}, ensure_ascii=False) + "\n\n"
                return
            initial = serialize_background_task(row)

        yield f"event: snapshot\ndata: {json.dumps(initial, ensure_ascii=False)}\n\n"
        if initial["status"] in (
            BackgroundTask.STATUS_COMPLETED,
            BackgroundTask.STATUS_FAILED,
            BackgroundTask.STATUS_CANCELLED,
        ):
            return
        while True:
            try:
                msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                evt = msg["event"]
                data = msg["data"]
                yield f"event: {evt}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                if data.get("status") in (
                    BackgroundTask.STATUS_COMPLETED,
                    BackgroundTask.STATUS_FAILED,
                    BackgroundTask.STATUS_CANCELLED,
                ):
                    return
            except TimeoutError:
                yield ": keepalive\n\n"
                async with app_db.SessionLocal() as db:
                    cur = await db.scalar(
                        select(BackgroundTask).where(
                            BackgroundTask.id == task_id, BackgroundTask.workspace_id == workspace_id
                        )
                    )
                    if cur is None:
                        return
                    if cur.status in (
                        BackgroundTask.STATUS_COMPLETED,
                        BackgroundTask.STATUS_FAILED,
                        BackgroundTask.STATUS_CANCELLED,
                    ):
                        snap = serialize_background_task(cur)
                        yield f"event: {cur.status}\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n"
                        return
    finally:
        subs = _SUBSCRIBERS.get(task_id)
        if subs is not None:
            subs.discard(queue)
            if not subs:
                _SUBSCRIBERS.pop(task_id, None)

