"""AI Live 组卷后台主协程：多批次生成、局部失败自愈补题与题库无缝补齐编排。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from app import db as app_db
from app.ai.llm.billing import BudgetPolicyError
from app.ai.telemetry.diagnostics import record_diagnostic
from app.domains.assessment.exams import (
    InterviewExamConfig,
    QuestionFormat,
    resolve_live_exam_llm_config,
    validate_and_build_live_question_detailed,
)
from app.domains.assessment.live_tasks.batch_stream import _stream_single_batch, resolve_live_exam_grounding
from app.domains.assessment.live_tasks.persistence import finalize_or_fail_live_exam_run
from app.domains.assessment.live_tasks.state import (
    _HARD_NO_BANK_FALLBACK_CODES,
    BATCH_SIZE,
    MAX_AUTO_RECOVERY_ROUNDS,
    MAX_THINKING_ENTRIES,
    _checkpoint,
    _default_stages,
    _mark_stage,
    _mix_summary,
    _utc_now,
    dynamic_timeout_seconds,
    plan_batches,
)
from app.models.background_task import BackgroundTask
from app.models.question import Question
from app.models.system_diagnostic import SystemDiagnostic
from app.platform.errors import build_error_object, classify_llm_error
from app.platform.i18n.core import Locale, using_language
from app.platform.security.outbound import OutboundPolicyError


async def _run_live_exam_task(
    task_id: str,
    workspace_id: int,
    config_payload: dict[str, Any],
    lang: str,
    correlation_id: str | None,
) -> None:
    """Background coroutine executing streaming generation + automatic partial recovery + exam persistence."""
    locale: Locale = "en" if lang == "en" else "zh-CN"
    lang_ctx = using_language(locale)
    lang_ctx.__enter__()
    english = locale == "en"
    started_at = _utc_now()
    t_start = time.monotonic()

    interview_cfg = InterviewExamConfig.model_validate(config_payload["interview_agent"])
    target_mix = interview_cfg.target_mix(int(config_payload.get("question_count") or 5))
    target_total = sum(target_mix.values())
    timeout_sec = dynamic_timeout_seconds(target_total)
    deadline = t_start + timeout_sec

    stages = _default_stages(english, target_total)
    thinking_log: list[dict[str, Any]] = []

    def append_log(kind: str, text: str) -> None:
        ts_ms = int((time.monotonic() - t_start) * 1000)
        thinking_log.append({"ts_ms": ts_ms, "kind": kind, "text": text[:360], "progress_only": True})
        if len(thinking_log) > MAX_THINKING_ENTRIES:
            del thinking_log[:-MAX_THINKING_ENTRIES]

    try:
        # Stage 1: Preparing
        t_stage = time.monotonic()
        await _checkpoint(
            task_id,
            status=BackgroundTask.STATUS_RUNNING,
            stage="preparing",
            progress_pct=5,
            stages=stages,
            thinking_log=thinking_log,
            started_at=started_at,
            event_type="stage",
        )

        cfg = await resolve_live_exam_llm_config(workspace_id)
        if cfg.get("source") == "none" or not all(cfg.get(k) for k in ("provider", "base_url", "model", "api_key")):
            err_obj = build_error_object("AI_LIVE_LLM_UNCONFIGURED", lang=lang, request_id=correlation_id)
            stages = _mark_stage(stages, "preparing", "failed", detail=err_obj["title"])
            await record_diagnostic(
                category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
                outcome=SystemDiagnostic.OUTCOME_FAILED,
                severity="error",
                correlation_id=correlation_id,
                workspace_id=workspace_id,
                source_task_id=task_id,
                error_code="AI_LIVE_LLM_UNCONFIGURED",
                duration_ms=int((time.monotonic() - t_start) * 1000),
                summary={"target_count": target_total, "ai_total_count": 0, "bank_filled_count": 0},
                repro_payload={"input": {"config": config_payload}, "stages": stages, "thinking_log": thinking_log},
            )
            await _checkpoint(
                task_id,
                status=BackgroundTask.STATUS_FAILED,
                stage="failed",
                stages=stages,
                thinking_log=thinking_log,
                error_detail=err_obj,
                finished_at=_utc_now(),
                event_type="failed",
            )
            return

        model_name = str(cfg.get("model") or "")
        from app.domains.assessment.exams.note_mastery import load_note_exam_generation_context

        async with app_db.SessionLocal() as db:
            grounding = await resolve_live_exam_grounding(db, workspace_id, interview_cfg.topic, skill_key=interview_cfg.skill_key)
            note_exam_ctx = await load_note_exam_generation_context(
                db, workspace_id, interview_cfg.source_note_id, exam_phase=interview_cfg.exam_phase,
            )
            skill_id = grounding["skill_id"]
            skill_key = grounding["skill_key"]
            skill_name = grounding["skill_name"]

        prep_ms = int((time.monotonic() - t_stage) * 1000)
        stages = _mark_stage(stages, "preparing", "done", detail=model_name, duration_ms=prep_ms)

        # Stage 2: Planning
        t_plan = time.monotonic()
        stages = _mark_stage(stages, "planning", "running")
        mix_text = _mix_summary(target_mix, english)
        batches = plan_batches(target_mix, BATCH_SIZE)
        append_log(
            "plan",
            (
                f"Target {target_total} questions ({mix_text}); split into {len(batches)} streaming batch(es), time limit {timeout_sec} seconds."
                if english
                else f"目标共 {target_total} 题（{mix_text}），按 {len(batches)} 个流式批次生成并逐题校验；最长等待 {timeout_sec} 秒。"
            ),
        )
        plan_ms = int((time.monotonic() - t_plan) * 1000)
        stages = _mark_stage(stages, "planning", "done", detail=mix_text[:64], duration_ms=plan_ms)
        stages = _mark_stage(stages, "generating", "running", detail=f"0/{target_total}")
        await _checkpoint(
            task_id,
            stage="generating",
            progress_pct=12,
            model_name=model_name,
            stages=stages,
            thinking_log=thinking_log,
            event_type="stage",
        )

        # Stage 3 & 4: Streaming Generation + Automatic Partial-Success Recovery
        t_gen = time.monotonic()
        remaining_mix: dict[QuestionFormat, int] = dict(target_mix)
        accepted_questions: list[Question] = []
        prior_note_titles = list((note_exam_ctx or {}).get("avoid_titles") or [])
        accepted_titles_norm: set[str] = {t.casefold() for t in prior_note_titles if t}
        accepted_titles_raw: list[str] = list(prior_note_titles)
        last_validation_issues: list[str] = []
        last_llm_result: Any = None
        fatal_error_obj: dict[str, Any] | None = None

        # 4-layer developer diagnostic accumulators (never shown to end users on seamless fallback)
        diag_llm_rounds: list[dict[str, Any]] = []
        diag_validation_items: list[dict[str, Any]] = []
        diag_failing_fields: list[str] = []
        diag_repairs_applied: list[str] = []
        diag_finish_reasons: list[str] = []
        diag_input_messages: Any = None
        diag_prompt_version: str | None = None
        diag_prompt_sha256: str | None = None
        diag_first_ttft_ms: int | None = None
        first_round_accepted = 0

        # Lightweight detached Skill proxy for _build_question_from_live_item dry-run validation
        from types import SimpleNamespace
        skill_proxy = SimpleNamespace(id=skill_id, key=skill_key, name=skill_name) if skill_id is not None else None

        round_idx = 0
        while any(v > 0 for v in remaining_mix.values()) and round_idx <= MAX_AUTO_RECOVERY_ROUNDS:
            remaining_time = deadline - time.monotonic()
            if remaining_time < 15.0:
                fatal_error_obj = build_error_object(
                    "AI_LIVE_GENERATION_TIMEOUT",
                    lang=lang,
                    context={
                        "provider": cfg.get("provider"),
                        "model": model_name,
                        "completed_count": len(accepted_questions),
                        "target_count": target_total,
                        "timeout_seconds": timeout_sec,
                    },
                    request_id=correlation_id,
                )
                break

            is_repair_round = round_idx > 0
            if is_repair_round:
                missing_total = sum(remaining_mix.values())
                missing_desc = _mix_summary(remaining_mix, english)
                stages = _mark_stage(
                    stages,
                    "generating",
                    "done",
                    detail=f"{len(accepted_questions)}/{target_total}",
                    duration_ms=int((time.monotonic() - t_gen) * 1000),
                )
                stages = _mark_stage(
                    stages,
                    "repairing",
                    "running",
                    detail=(
                        f"Round {round_idx}/{MAX_AUTO_RECOVERY_ROUNDS} · {missing_total} left"
                        if english
                        else f"第 {round_idx}/{MAX_AUTO_RECOVERY_ROUNDS} 轮 · 补齐 {missing_total} 题"
                    ),
                )
                append_log(
                    "repair",
                    (
                        f"↻ Retained {len(accepted_questions)}/{target_total} valid items; auto-regenerating {missing_total} missing/failed item(s) ({missing_desc}, round {round_idx}/{MAX_AUTO_RECOVERY_ROUNDS})..."
                        if english
                        else f"↻ 已保留校验通过的 {len(accepted_questions)}/{target_total} 题，自动定向补齐/替换剩余 {missing_total} 题（{missing_desc}，第 {round_idx}/{MAX_AUTO_RECOVERY_ROUNDS} 轮）…"
                    ),
                )
                await _checkpoint(
                    task_id,
                    stage="repairing",
                    retry_round=round_idx,
                    completed_count=len(accepted_questions),
                    progress_pct=12 + int((len(accepted_questions) / target_total) * 76),
                    stages=stages,
                    thinking_log=thinking_log,
                    event_type="stage",
                )

            round_batches = plan_batches(remaining_mix, BATCH_SIZE)
            round_issues: list[str] = []
            round_hard_fatal = False

            for b_idx, planned_batch_mix in enumerate(round_batches, start=1):
                batch_mix: dict[QuestionFormat, int] = {
                    fmt: min(cnt, remaining_mix.get(fmt, 0))
                    for fmt, cnt in planned_batch_mix.items()
                    if remaining_mix.get(fmt, 0) > 0 and cnt > 0
                }
                if not batch_mix:
                    continue
                remaining_time = deadline - time.monotonic()
                if remaining_time < 15.0:
                    fatal_error_obj = build_error_object(
                        "AI_LIVE_GENERATION_TIMEOUT",
                        lang=lang,
                        context={
                            "provider": cfg.get("provider"),
                            "model": model_name,
                            "completed_count": len(accepted_questions),
                            "target_count": target_total,
                            "timeout_seconds": timeout_sec,
                        },
                        request_id=correlation_id,
                    )
                    round_hard_fatal = True
                    break

                seen_in_batch = 0

                async def on_question_seen() -> None:
                    nonlocal seen_in_batch
                    seen_in_batch += 1
                    provisional_idx = min(target_total, len(accepted_questions) + seen_in_batch)
                    append_log(
                        "stream",
                        (
                            f"Received item {provisional_idx}/{target_total}, awaiting validation."
                            if english
                            else f"已收到第 {provisional_idx}/{target_total} 题，等待校验。"
                        ),
                    )
                    pct = 12 + int((min(target_total, len(accepted_questions) + seen_in_batch * 0.6) / target_total) * 76)
                    await _checkpoint(
                        task_id,
                        progress_pct=pct,
                        thinking_log=thinking_log,
                        event_type="thinking",
                    )

                try:
                    raw_items, llm_res, llm_err, round_trace = await _stream_single_batch(
                        task_id=task_id,
                        workspace_id=workspace_id,
                        cfg=cfg,
                        config=interview_cfg,
                        skill_name=skill_name,
                        batch_mix=batch_mix,
                        avoid_titles=accepted_titles_raw,
                        repair_feedback=last_validation_issues,
                        round_idx=round_idx,
                        batch_idx=b_idx,
                        remaining_deadline_sec=remaining_time,
                        on_question_seen=on_question_seen,
                        grounding=grounding,
                        note_exam_ctx=note_exam_ctx,
                    )
                except OutboundPolicyError as exc:
                    fatal_error_obj = build_error_object(
                        getattr(exc, "reason_code", None) or "MODEL_OUTBOUND_POLICY",
                        lang=lang,
                        context={
                            "provider": cfg.get("provider"),
                            "base_url": cfg.get("base_url"),
                            "model": model_name,
                            "completed_count": len(accepted_questions),
                            "target_count": target_total,
                        },
                        request_id=correlation_id,
                    )
                    append_log("error", fatal_error_obj["message"])
                    round_hard_fatal = True
                    break
                except BudgetPolicyError as exc:
                    fatal_error_obj = build_error_object(
                        exc.code,
                        lang=lang,
                        context={
                            **(getattr(exc, "error_context", {}) or {}),
                            "completed_count": len(accepted_questions),
                            "target_count": target_total,
                        },
                        request_id=correlation_id,
                    )
                    append_log("error", fatal_error_obj["message"])
                    round_hard_fatal = True
                    break

                if round_trace.get("messages") and diag_input_messages is None:
                    diag_input_messages = round_trace.pop("messages")
                else:
                    round_trace.pop("messages", None)
                if round_trace.get("prompt_bundle_version") and diag_prompt_version is None:
                    diag_prompt_version = str(round_trace["prompt_bundle_version"])
                if round_trace.get("prompt_sha256") and diag_prompt_sha256 is None:
                    diag_prompt_sha256 = str(round_trace["prompt_sha256"])
                if round_trace.get("ttft_ms") is not None and diag_first_ttft_ms is None:
                    diag_first_ttft_ms = int(round_trace["ttft_ms"])
                if round_trace.get("finish_reason"):
                    diag_finish_reasons.append(str(round_trace["finish_reason"]))
                elif round_trace.get("stream_error") == "output_truncated":
                    diag_finish_reasons.append("length")
                diag_llm_rounds.append(round_trace)

                last_llm_result = llm_res

                # Check for non-retryable upstream errors (auth, insufficient balance, model not found, outbound policy)
                if llm_err and not raw_items:
                    err_code, err_ctx, err_retry = classify_llm_error(
                        llm_err,
                        cfg=cfg,
                        upstream_error=getattr(llm_res, "upstream_error", None),
                        stream_error=(getattr(llm_res, "meta", None) or {}).get("stream_error"),
                    )
                    err_ctx["completed_count"] = len(accepted_questions)
                    err_ctx["target_count"] = target_total
                    err_obj = build_error_object(
                        err_code,
                        lang=lang,
                        context=err_ctx,
                        retry_after=err_retry,
                        request_id=correlation_id,
                    )
                    append_log("error", err_obj["message"])
                    if err_code in _HARD_NO_BANK_FALLBACK_CODES:
                        fatal_error_obj = err_obj
                        round_hard_fatal = True
                        break
                    round_issues.append(f"Upstream transient error ({err_code}): {err_obj['message']}")
                    continue

                # Validate every item individually & retain all valid ones matching remaining quotas!
                batch_accepted = 0
                batch_rejected = 0
                expected_fmts = [f for f, qty in batch_mix.items() if qty > 0]
                for raw_item in raw_items:
                    outcome = validate_and_build_live_question_detailed(
                        raw_item,
                        workspace_id=workspace_id,
                        skill=skill_proxy,  # type: ignore[arg-type]
                        config=interview_cfg,
                        model_name=model_name,
                        expected_formats=expected_fmts,
                        live_generation=True,
                    )
                    if outcome.repairs_applied:
                        diag_repairs_applied.extend(outcome.repairs_applied)
                    if outcome.question is None:
                        batch_rejected += 1
                        diag_failing_fields.extend(outcome.error_fields)
                        diag_validation_items.append({
                            "round": round_idx,
                            "batch": b_idx,
                            "passed": False,
                            "repairs_applied": outcome.repairs_applied,
                            "error_fields": outcome.error_fields,
                            "error_detail": outcome.error_message,
                            "raw_item": raw_item,
                        })
                        round_issues.append(f"Rejected item: {outcome.error_message}")
                        continue
                    q = outcome.question
                    q_fmt: QuestionFormat = (q.generation_meta or {}).get("format", "open")
                    if remaining_mix.get(q_fmt, 0) <= 0:
                        continue
                    norm_title = q.title.strip().casefold()
                    if norm_title in accepted_titles_norm:
                        batch_rejected += 1
                        diag_failing_fields.append("title:duplicate")
                        diag_validation_items.append({
                            "round": round_idx,
                            "batch": b_idx,
                            "passed": False,
                            "repairs_applied": outcome.repairs_applied,
                            "error_fields": ["title:duplicate"],
                            "error_detail": f"Duplicate question title skipped: {q.title[:80]}",
                            "raw_item": raw_item,
                        })
                        round_issues.append(f"Duplicate question title skipped: {q.title[:48]}")
                        continue
                    # Reset proxy skill before DB attach later (skill_id is preserved on q.skill_id)
                    q.skill = None
                    accepted_questions.append(q)
                    accepted_titles_norm.add(norm_title)
                    accepted_titles_raw.append(q.title[:100])
                    remaining_mix[q_fmt] = remaining_mix[q_fmt] - 1
                    batch_accepted += 1
                    if round_idx == 0:
                        first_round_accepted += 1
                    diag_validation_items.append({
                        "round": round_idx,
                        "batch": b_idx,
                        "passed": True,
                        "format": q_fmt,
                        "repairs_applied": outcome.repairs_applied,
                        "error_fields": [],
                        "error_detail": None,
                        "title": q.title[:140],
                    })

                if batch_accepted > 0 or batch_rejected > 0:
                    append_log(
                        "validate",
                        (
                            f"✓ Validated batch {b_idx}/{len(round_batches)}: +{batch_accepted} accepted ({len(accepted_questions)}/{target_total})"
                            + (f", {batch_rejected} queued for auto-fill." if batch_rejected else ".")
                            if english
                            else f"✓ 第 {b_idx}/{len(round_batches)} 批校验完成：通过 +{batch_accepted} 题（累计 {len(accepted_questions)}/{target_total}）"
                            + (f"，{batch_rejected} 题未通过校验，将自动补齐。" if batch_rejected else "。")
                        ),
                    )
                cur_stage = "repairing" if is_repair_round else "generating"
                stages = _mark_stage(stages, cur_stage, "running", detail=f"{len(accepted_questions)}/{target_total}")
                await _checkpoint(
                    task_id,
                    stage=cur_stage,
                    completed_count=len(accepted_questions),
                    progress_pct=12 + int((len(accepted_questions) / target_total) * 76),
                    stages=stages,
                    thinking_log=thinking_log,
                    event_type="progress",
                )

            if round_hard_fatal:
                break
            last_validation_issues = round_issues
            round_idx += 1

        await finalize_or_fail_live_exam_run(
            task_id=task_id,
            workspace_id=workspace_id,
            config_payload=config_payload,
            interview_cfg=interview_cfg,
            lang=lang,
            english=english,
            correlation_id=correlation_id,
            t_start=t_start,
            cfg=cfg,
            model_name=model_name,
            skill_name=skill_name,
            target_total=target_total,
            first_round_accepted=first_round_accepted,
            accepted_questions=accepted_questions,
            accepted_titles_norm=accepted_titles_norm,
            remaining_mix=remaining_mix,
            round_idx=round_idx,
            diag_failing_fields=diag_failing_fields,
            diag_repairs_applied=diag_repairs_applied,
            diag_finish_reasons=diag_finish_reasons,
            diag_prompt_version=diag_prompt_version,
            diag_prompt_sha256=diag_prompt_sha256,
            diag_input_messages=diag_input_messages,
            diag_llm_rounds=diag_llm_rounds,
            diag_validation_items=diag_validation_items,
            diag_first_ttft_ms=diag_first_ttft_ms,
            fatal_error_obj=fatal_error_obj,
            last_llm_result=last_llm_result,
            stages=stages,
            thinking_log=thinking_log,
            append_log=append_log,
        )
    except asyncio.CancelledError:
        append_log("cancelled", "Task cancelled by user." if english else "用户已手动取消该组卷任务。")
        running_stage = next((s["key"] for s in stages if s.get("status") == "running"), "generating")
        stages = _mark_stage(stages, running_stage, "cancelled")
        await _checkpoint(
            task_id,
            status=BackgroundTask.STATUS_CANCELLED,
            stage="cancelled",
            stages=stages,
            thinking_log=thinking_log,
            finished_at=_utc_now(),
            event_type="cancelled",
        )
        raise
    except Exception:
        err_obj = build_error_object("INTERNAL_ERROR", lang=lang, request_id=correlation_id)
        append_log("error", err_obj["message"])
        await _checkpoint(
            task_id,
            status=BackgroundTask.STATUS_FAILED,
            stage="failed",
            stages=stages,
            thinking_log=thinking_log,
            error_detail=err_obj,
            finished_at=_utc_now(),
            event_type="failed",
        )
    finally:
        lang_ctx.__exit__(None, None, None)

