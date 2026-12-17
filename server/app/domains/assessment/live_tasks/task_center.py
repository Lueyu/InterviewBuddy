"""工作空间统一任务中心聚合器（AI 实时出卷 + 考试判分 + 项目分析 + 播客合成）。"""
from __future__ import annotations
from app.domains.assessment.live_tasks.state import MAX_CONCURRENT_LIVE_EXAM_TASKS, _utc_now, count_active_live_exam_tasks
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

from app.domains.assessment.live_tasks.lifecycle import _load_dismissed_state
from app.domains.assessment.live_tasks.state import _map_status, serialize_background_task


async def list_unified_workspace_tasks(
    session: AsyncSession,
    workspace_id: int,
    *,
    limit: int = 40,
) -> dict[str, Any]:
    """Return unified Task Center payload: native BackgroundTasks + aggregated existing async jobs."""
    english = request_language() == "en"
    active_live = await count_active_live_exam_tasks(session, workspace_id)
    cleared_before, dismissed_ids = await _load_dismissed_state(session, workspace_id)

    def _is_dismissed_aggregated(tid: str, status_val: str, ts: dt.datetime | None) -> bool:
        if tid in dismissed_ids:
            return True
        if status_val == "failed" and cleared_before is not None and ts is not None:
            norm_ts = ts if ts.tzinfo is not None else ts.replace(tzinfo=dt.timezone.utc)
            if norm_ts <= cleared_before:
                return True
        return False

    native_rows = (
        await session.scalars(
            select(BackgroundTask)
            .where(BackgroundTask.workspace_id == workspace_id)
            .order_by(BackgroundTask.created_at.desc())
            .limit(limit)
        )
    ).all()
    items: list[dict[str, Any]] = [serialize_background_task(r) for r in native_rows]

    # Aggregate recent exam scoring runs (read-only adapter)
    scoring_rows = (
        await session.scalars(
            select(ScoringRun)
            .where(ScoringRun.workspace_id == workspace_id)
            .order_by(ScoringRun.created_at.desc())
            .limit(10)
        )
    ).all()
    for sr in scoring_rows:
        st = _map_status(sr.status)
        tid = f"scoring:{sr.id}"
        if _is_dismissed_aggregated(tid, st, sr.updated_at or sr.completed_at or sr.created_at):
            continue
        score_val = (sr.report or {}).get("total_score") if isinstance(sr.report, dict) else None
        stage_lbl = (
            f"{score_val} pts" if score_val is not None and english
            else f"{score_val} 分" if score_val is not None
            else ("Scoring in progress" if st in {"queued", "running"} and english else "自动评分中" if st in {"queued", "running"} else st)
        )
        items.append({
            "id": f"scoring:{sr.id}",
            "source": "exam_scoring",
            "kind": "exam_scoring",
            "status": st,
            "title": ("Exam scoring" if english else "答卷自动评分"),
            "stage": stage_lbl,
            "progress_pct": 100 if st == "completed" else (55 if st == "running" else 0),
            "target_count": 0,
            "completed_count": 0,
            "retry_round": 0,
            "max_retry_rounds": 0,
            "timeout_seconds": 0,
            "elapsed_ms": int(((sr.completed_at or _utc_now()) - sr.created_at).total_seconds() * 1000) if sr.created_at else 0,
            "model_name": None,
            "origin_session_id": None,
            "result_exam_id": sr.exam_id,
            "result_url": f"/exam/{sr.exam_id}/report",
            "stages": [],
            "thinking_log": [],
            "error_detail": build_error_object("HTTP_ERROR", lang=request_language(), message_override=sanitize_upstream_text(sr.error, max_len=200)) if sr.error else None,
            "can_cancel": False,
            "can_retry": False,
            "can_fallback_bank": False,
            "config": {},
            "created_at": sr.created_at.isoformat() if sr.created_at else None,
            "started_at": sr.created_at.isoformat() if sr.created_at else None,
            "updated_at": sr.updated_at.isoformat() if sr.updated_at else None,
            "finished_at": sr.completed_at.isoformat() if sr.completed_at else None,
        })

    # Aggregate recent project analyses (read-only adapter)
    pa_rows = (
        await session.execute(
            select(ProjectAnalysis, Project.name)
            .join(Project, (Project.id == ProjectAnalysis.project_id) & (Project.workspace_id == workspace_id))
            .where(ProjectAnalysis.workspace_id == workspace_id)
            .order_by(ProjectAnalysis.created_at.desc())
            .limit(8)
        )
    ).all()
    for pa, proj_name in pa_rows:
        st = _map_status(pa.status)
        tid = f"project_analysis:{pa.id}"
        if _is_dismissed_aggregated(tid, st, pa.updated_at or pa.finished_at or pa.created_at):
            continue
        items.append({
            "id": f"project_analysis:{pa.id}",
            "source": "project_analysis",
            "kind": "project_analysis",
            "status": st,
            "title": (f"Project analysis · {proj_name}" if english else f"项目深度分析 · {proj_name}"),
            "stage": pa.status,
            "progress_pct": 100 if st == "completed" else (50 if st == "running" else 0),
            "target_count": 0,
            "completed_count": 0,
            "retry_round": 0,
            "max_retry_rounds": 0,
            "timeout_seconds": 0,
            "elapsed_ms": int(((pa.finished_at or _utc_now()) - pa.created_at).total_seconds() * 1000) if pa.created_at else 0,
            "model_name": None,
            "origin_session_id": None,
            "result_exam_id": None,
            "result_url": "/library",
            "stages": [],
            "thinking_log": [],
            "error_detail": build_error_object("HTTP_ERROR", lang=request_language(), message_override=sanitize_upstream_text(pa.error, max_len=200)) if pa.error else None,
            "can_cancel": False,
            "can_retry": False,
            "can_fallback_bank": False,
            "config": {},
            "created_at": pa.created_at.isoformat() if pa.created_at else None,
            "started_at": pa.started_at.isoformat() if pa.started_at else None,
            "updated_at": pa.updated_at.isoformat() if pa.updated_at else None,
            "finished_at": pa.finished_at.isoformat() if pa.finished_at else None,
        })

    # Aggregate active/failed podcast episodes (read-only adapter)
    pod_rows = (
        await session.scalars(
            select(PodcastEpisode)
            .where(
                PodcastEpisode.workspace_id == workspace_id,
                PodcastEpisode.status.in_(("generating", "synthesizing", "script_failed", "audio_failed")),
            )
            .order_by(PodcastEpisode.id.desc())
            .limit(6)
        )
    ).all()
    for ep in pod_rows:
        st = _map_status(ep.status)
        tid = f"podcast:{ep.id}"
        if tid in dismissed_ids:
            continue
        items.append({
            "id": f"podcast:{ep.id}",
            "source": "podcast",
            "kind": "podcast",
            "status": st,
            "title": (f"Podcast · {ep.title}" if english else f"通勤播客生成 · {ep.title}")[:200],
            "stage": ep.status,
            "progress_pct": 60 if ep.status == "synthesizing" else (25 if ep.status == "generating" else 0),
            "target_count": 0,
            "completed_count": 0,
            "retry_round": 0,
            "max_retry_rounds": 0,
            "timeout_seconds": 0,
            "elapsed_ms": 0,
            "model_name": None,
            "origin_session_id": None,
            "result_exam_id": None,
            "result_url": "/library/podcasts",
            "stages": [],
            "thinking_log": [],
            "error_detail": build_error_object("HTTP_ERROR", lang=request_language(), message_override=sanitize_upstream_text(ep.error, max_len=200)) if ep.error else None,
            "can_cancel": False,
            "can_retry": False,
            "can_fallback_bank": False,
            "config": {},
            "created_at": None,
            "started_at": None,
            "updated_at": None,
            "finished_at": None,
        })

    # Aggregate live local Edge Deep Scan jobs (real-time SSE backed)
    from app.domains.project.edge_deep_scan import get_edge_scan_job_store

    for scan_task in get_edge_scan_job_store().list_tasks_for_workspace(workspace_id, english=english):
        if scan_task["id"] not in dismissed_ids:
            items.append(scan_task)

    # Sort: active tasks first, then newest updated/created
    active_items = sorted([i for i in items if i["status"] in ("running", "queued")], key=lambda x: x.get("created_at") or "", reverse=True)
    inactive_items = sorted([i for i in items if i["status"] not in ("running", "queued")], key=lambda x: x.get("updated_at") or x.get("created_at") or "", reverse=True)
    ordered = [*active_items, *inactive_items][:limit]

    return {
        "concurrency": {
            "active": active_live,
            "limit": MAX_CONCURRENT_LIVE_EXAM_TASKS,
        },
        "tasks": ordered,
    }
