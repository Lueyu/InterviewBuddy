"""AI Live 组卷完成度核验、4 层诊断快照落库与正式试卷单事务持久化。"""
from __future__ import annotations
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
    live_paper_origin,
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
    MAX_THINKING_ENTRIES,
    _checkpoint,
    _mark_stage,
    _publish,
    _utc_now,
    serialize_background_task,
)

async def finalize_or_fail_live_exam_run(
    *,
    task_id: str,
    workspace_id: int,
    config_payload: dict[str, Any],
    interview_cfg: InterviewExamConfig,
    lang: str,
    english: bool,
    correlation_id: str | None,
    t_start: float,
    cfg: dict[str, Any],
    model_name: str,
    skill_name: str,
    target_total: int,
    first_round_accepted: int,
    accepted_questions: list[Question],
    accepted_titles_norm: set[str],
    remaining_mix: dict[QuestionFormat, int],
    round_idx: int,
    diag_failing_fields: list[str],
    diag_repairs_applied: list[str],
    diag_finish_reasons: list[str],
    diag_prompt_version: str | None,
    diag_prompt_sha256: str | None,
    diag_input_messages: list[dict[str, Any]],
    diag_llm_rounds: list[dict[str, Any]],
    diag_validation_items: list[dict[str, Any]],
    diag_first_ttft_ms: int | None,
    fatal_error_obj: dict[str, Any] | None,
    last_llm_result: Any,
    stages: list[dict[str, Any]],
    thinking_log: list[dict[str, Any]],
    append_log: Callable[[str, str], None],
) -> None:
    from app.domains.assessment.live_tasks.state import _HARD_NO_BANK_FALLBACK_CODES

    ai_accepted_count = len(accepted_questions)
    bank_filled_questions: list[Question] = []
    bank_fill_levels: dict[str, int] = {"L1": 0, "L2": 0, "L3": 0}
    fatal_code = (fatal_error_obj or {}).get("code")
    can_seamless_backfill = (
        len(accepted_questions) < target_total
        and (fatal_code is None or fatal_code not in _HARD_NO_BANK_FALLBACK_CODES)
    )
    if can_seamless_backfill:
        async with app_db.SessionLocal() as fill_db:
            bank_filled_questions, bank_fill_levels = await fill_missing_live_questions_from_bank(
                fill_db,
                workspace_id,
                interview_cfg,
                remaining_mix,
                exclude_titles_norm=accepted_titles_norm,
            )
        if len(accepted_questions) + len(bank_filled_questions) == target_total:
            fatal_error_obj = None
        else:
            bank_filled_questions = []
            bank_fill_levels = {"L1": 0, "L2": 0, "L3": 0}

    final_questions = [*accepted_questions, *bank_filled_questions]

    def _build_exam_diagnostic_payload() -> tuple[dict[str, Any], dict[str, Any]]:
        summary = {
            "target_count": target_total,
            "ai_first_round_count": first_round_accepted,
            "ai_total_count": ai_accepted_count,
            "bank_filled_count": len(bank_filled_questions),
            "bank_fill_levels": bank_fill_levels,
            "retry_rounds": max(0, round_idx - 1),
            "failing_fields": diag_failing_fields[:40],
            "repairs_applied": diag_repairs_applied[:40],
            "finish_reasons": diag_finish_reasons[:16],
            "topic": interview_cfg.topic.strip() or skill_name,
        }
        repro = {
            "input": {
                "config": config_payload,
                "model_summary": {
                    "provider": cfg.get("provider"),
                    "model": model_name,
                    "thinking": cfg.get("thinking"),
                    "source": cfg.get("source"),
                },
                "prompt_bundle_version": diag_prompt_version,
                "prompt_sha256": diag_prompt_sha256,
                "messages": diag_input_messages,
            },
            "llm_rounds": diag_llm_rounds,
            "validation": diag_validation_items,
            "bank_backfill": {
                "used": bool(bank_filled_questions),
                "count": len(bank_filled_questions),
                "levels": bank_fill_levels,
                "question_ids": [q.id for q in bank_filled_questions if q.id is not None],
            },
            "stages": stages,
            "thinking_log": thinking_log,
        }
        return summary, repro

    # Check final completeness
    if len(final_questions) < target_total:
        if fatal_error_obj is None:
            if last_llm_result is not None and not last_llm_result.ok and last_llm_result.error:
                err_code, err_ctx, err_retry = classify_llm_error(
                    last_llm_result.error,
                    cfg=cfg,
                    upstream_error=getattr(last_llm_result, "upstream_error", None),
                    stream_error=(getattr(last_llm_result, "meta", None) or {}).get("stream_error"),
                )
                err_ctx["completed_count"] = len(accepted_questions)
                err_ctx["target_count"] = target_total
                fatal_error_obj = build_error_object(
                    err_code,
                    lang=lang,
                    context=err_ctx,
                    retry_after=err_retry,
                    request_id=correlation_id,
                )
            else:
                fatal_error_obj = build_error_object(
                    "AI_LIVE_GENERATION_INVALID",
                    lang=lang,
                    context={
                        "provider": cfg.get("provider"),
                        "model": model_name,
                        "completed_count": len(accepted_questions),
                        "target_count": target_total,
                    },
                    request_id=correlation_id,
                )
        active_stage = "repairing" if round_idx > 1 else "generating"
        stages = _mark_stage(stages, active_stage, "failed", detail=f"{len(accepted_questions)}/{target_total}")
        diag_summary, diag_repro = _build_exam_diagnostic_payload()
        diag_repro["error"] = fatal_error_obj
        await record_diagnostic(
            category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
            outcome=SystemDiagnostic.OUTCOME_FAILED,
            severity="error",
            correlation_id=correlation_id,
            workspace_id=workspace_id,
            source_task_id=task_id,
            error_code=str((fatal_error_obj or {}).get("code") or "AI_LIVE_GENERATION_INVALID"),
            provider=cfg.get("provider"),
            model=model_name,
            base_url=cfg.get("base_url"),
            prompt_bundle_version=diag_prompt_version,
            prompt_sha256=diag_prompt_sha256,
            duration_ms=int((time.monotonic() - t_start) * 1000),
            ttft_ms=diag_first_ttft_ms,
            summary=diag_summary,
            repro_payload=diag_repro,
        )
        await _checkpoint(
            task_id,
            status=BackgroundTask.STATUS_FAILED,
            stage="failed",
            completed_count=len(accepted_questions),
            retry_round=max(0, round_idx - 1),
            stages=stages,
            thinking_log=thinking_log,
            error_detail=fatal_error_obj,
            finished_at=_utc_now(),
            event_type="failed",
        )
        return

    # Stage 5: Persist exam inside one short, clean DB transaction (zero LLM calls inside!)
    t_persist = time.monotonic()
    origin_name, origin_detail = live_paper_origin(ai_accepted_count, len(bank_filled_questions))
    stages = _mark_stage(stages, "generating", "done", detail=origin_detail)
    if bank_filled_questions:
        if bank_fill_levels["L3"]:
            detail = ("Bank items may differ in topic or format" if english else "题库补题可能与指定主题或题型不同")
        elif bank_fill_levels["L2"]:
            detail = ("Bank items may differ in topic" if english else "题库补题可能与指定主题不同")
        else:
            detail = ("Filled from the reviewed bank" if english else "已按主题和题型从审核题库补齐")
        stages = _mark_stage(stages, "repairing", "done", detail=detail)
    elif round_idx > 1:
        stages = _mark_stage(
            stages, "repairing", "done",
            detail=(f"Filled in {round_idx - 1} round(s)" if english else f"自动补齐完成（{round_idx - 1} 轮）"),
        )
    else:
        stages = _mark_stage(
            stages, "repairing", "done",
            detail=("Not needed" if english else "无需补题"), duration_ms=0,
        )
    stages = _mark_stage(stages, "persisting", "running")
    append_log("persist", origin_detail + (". Saving paper…" if english else "。正在保存试卷…"))
    persist_snap = await _checkpoint(
        task_id,
        stage="persisting",
        completed_count=target_total,
        progress_pct=94,
        stages=stages,
        thinking_log=thinking_log,
        event_type="stage",
    )
    if persist_snap is None or persist_snap.get("status") == BackgroundTask.STATUS_CANCELLED:
        return

    from app.domains.assessment import exam_hooks

    finalized_snap: dict[str, Any] | None = None
    async with app_db.SessionLocal() as db:
        # Lock Workspace then BackgroundTask inside the persist transaction so a concurrent
        # cancel_live_exam_task can never race between Exam commit and BackgroundTask completion.
        ws_row = await db.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())
        if ws_row is None:
            raise RuntimeError("workspace_missing")
        task_row = await db.scalar(
            select(BackgroundTask)
            .where(BackgroundTask.id == task_id, BackgroundTask.workspace_id == workspace_id)
            .with_for_update()
        )
        if task_row is None or task_row.status == BackgroundTask.STATUS_CANCELLED:
            return
        if bank_filled_questions:
            topic = interview_cfg.topic.strip()
            task_row.title = (origin_name + (f" · {topic}" if topic else ""))[:200]

        def _finalize_task_in_tx(created_exam_id: int) -> None:
            nonlocal finalized_snap, stages
            persist_ms = int((time.monotonic() - t_persist) * 1000)
            stages = _mark_stage(stages, "persisting", "done", detail="", duration_ms=persist_ms)
            append_log(
                "done",
                "Paper ready. Timing begins only when you start the exam."
                if english
                else "试卷已就绪，点击开始考试后才开始计时。",
            )
            now_ts = _utc_now()
            task_row.status = BackgroundTask.STATUS_COMPLETED
            task_row.stage = "completed"
            task_row.progress_pct = 100
            task_row.completed_count = target_total
            task_row.result_exam_id = int(created_exam_id)
            task_row.stages_json = stages
            task_row.thinking_log = thinking_log[-MAX_THINKING_ENTRIES:]
            task_row.finished_at = now_ts
            task_row.updated_at = now_ts
            finalized_snap = serialize_background_task(task_row)

        db.info["_atomic_live_task_finalize"] = _finalize_task_in_tx
        try:
            exam_detail = await exam_hooks.issue_live_exam(
                db=db,
                ws_row=ws_row,
                kind=Exam.KIND_BANK,
                question_count=target_total,
                duration_minutes=int(config_payload.get("duration_minutes") or 20),
                idempotency_key=config_payload.get("idempotency_key"),
                interview_agent=interview_cfg,
                preselected_live_questions=final_questions,
            )
            exam_id = int(exam_detail["id"])
            if finalized_snap is None:
                _finalize_task_in_tx(exam_id)
                await db.commit()
        finally:
            db.info.pop("_atomic_live_task_finalize", None)

    diag_outcome = (
        SystemDiagnostic.OUTCOME_BANK_FALLBACK_PASS
        if bank_filled_questions
        else (
            SystemDiagnostic.OUTCOME_AI_FIRST_PASS
            if round_idx <= 1 and first_round_accepted == target_total
            else SystemDiagnostic.OUTCOME_AI_REPAIRED_PASS
        )
    )
    diag_summary, diag_repro = _build_exam_diagnostic_payload()
    diag_summary["result_exam_id"] = exam_id
    await record_diagnostic(
        category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
        outcome=diag_outcome,
        severity="warning" if bank_filled_questions else "info",
        correlation_id=correlation_id,
        workspace_id=workspace_id,
        source_task_id=task_id,
        error_code=("AI_LIVE_SEAMLESS_BANK_FALLBACK" if bank_filled_questions else None),
        provider=cfg.get("provider"),
        model=model_name,
        base_url=cfg.get("base_url"),
        prompt_bundle_version=diag_prompt_version,
        prompt_sha256=diag_prompt_sha256,
        duration_ms=int((time.monotonic() - t_start) * 1000),
        ttft_ms=diag_first_ttft_ms,
        summary=diag_summary,
        repro_payload=diag_repro,
    )
    if finalized_snap is not None:
        _publish(task_id, "completed", finalized_snap)
    try:
        from app.ai.rsi.online_judge import enqueue_rsi_eval_job
        from app.ai.rsi.snapshots import build_exam_generation_snapshot

        await enqueue_rsi_eval_job(
            target_kind="exam_generation",
            target_id=f"exam:{exam_id}",
            workspace_id=workspace_id,
            payload_snapshot=build_exam_generation_snapshot(
                exam_id=exam_id,
                task_id=task_id,
                model=model_name,
                outcome=diag_outcome,
                target_total=target_total,
                bank_filled_count=len(bank_filled_questions),
                summary=diag_summary,
                final_questions=final_questions,
                bank_filled_questions=bank_filled_questions,
            ),
        )
    except Exception:
        pass
