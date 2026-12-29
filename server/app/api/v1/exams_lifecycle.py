"""考试作答生命周期、交卷冻结、终局发布与详情查询。"""
from __future__ import annotations

import datetime as dt
import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.tracing import add_span, emit_event, finish_trace, start_trace
from app.api.deps import get_workspace
from app.api.v1.exams_reports import _exam_report
from app.api.v1.exams_shared import (
    SaveAnswerReq,
    SubmitExamReq,
    _answer_excerpt,
    _assessment_question,
    _delivered_source,
    _exam_deadline,
    _expire_or_auto_submit,
    _get_own_exam,
    _is_bank_practice,
    _is_experienced_practice,
    _parent_attr,
    _submitted_answer,
)
from app.db import get_session
from app.domains.assessment.competency import clamp_question_difficulty, recompute_skill_states
from app.domains.assessment.exams import localized
from app.domains.assessment.report_scores import feedback_object
from app.domains.learning.loop import complete_retest_for_exam
from app.domains.learning.planner import plan_tasks_for_exam
from app.models import Evidence, Exam, Workspace
from app.platform.i18n.core import message as localized_message

router = APIRouter()


@router.get("/exams/{exam_id}")
async def get_exam(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await _parent_attr("_exam_detail", _exam_detail)(session, ws, exam_id)


@router.post("/exams/{exam_id}/start")
async def start_exam(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """开始考试: CREATED → ACTIVE 并正式启动计时（已 ACTIVE 时幂等返回，绝不重置计时）。"""
    get_own_exam = _parent_attr("_get_own_exam", _get_own_exam)
    exam_detail_fn = _parent_attr("_exam_detail", _exam_detail)
    emit_event_fn = _parent_attr("emit_event", emit_event)
    _dt = _parent_attr("dt", dt)

    exam = await get_own_exam(session, ws, exam_id, lock=True)
    if exam.kind == Exam.KIND_VOICE_MOCK:
        raise HTTPException(
            409,
            localized("语音模拟面请通过口述面试入口开始。", "Voice mocks must be started from the voice interview panel."),
        )
    if exam.status == Exam.STATUS_CREATED:
        exam.status = Exam.STATUS_ACTIVE
        exam.started_at = _dt.datetime.now(_dt.timezone.utc)
        await emit_event_fn(session, ws.id, "exam.started", {"exam_id": exam.id, "kind": exam.kind}, "exam", exam.id)
        await session.commit()
        return await exam_detail_fn(session, ws, exam.id)
    if exam.status == Exam.STATUS_ACTIVE:
        if exam.started_at is None:
            exam.started_at = _dt.datetime.now(_dt.timezone.utc)
            await session.commit()
        return await exam_detail_fn(session, ws, exam.id)
    raise HTTPException(
        409,
        localized("当前答卷状态不支持开始考试。", "This paper cannot be started in its current status."),
    )


@router.post("/exams/{exam_id}/answers")
async def save_answer(
    exam_id: int,
    req: SaveAnswerReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    get_own_exam = _parent_attr("_get_own_exam", _get_own_exam)
    deadline_fn = _parent_attr("_exam_deadline", _exam_deadline)
    expire_or_submit = _parent_attr("_expire_or_auto_submit", _expire_or_auto_submit)
    _dt = _parent_attr("dt", dt)

    exam = await get_own_exam(session, ws, exam_id, lock=True)
    if exam.status == Exam.STATUS_CREATED:
        raise HTTPException(
            status_code=409,
            detail=localized("考试尚未开始，请先点击开始考试。", "Start the exam before saving answers."),
        )
    if exam.status != Exam.STATUS_ACTIVE:
        raise HTTPException(status_code=409, detail=f"exam status is {exam.status}, cannot save answers")
    eq = next((q for q in exam.questions if q.order_no == req.order_no), None)
    if eq is None:
        raise HTTPException(status_code=404, detail="question not found in exam")

    deadline = deadline_fn(exam)
    if deadline and _dt.datetime.now(_dt.timezone.utc) >= deadline:
        run = await expire_or_submit(session, ws, exam)
        await session.commit()
        if run is not None:
            from app.domains.assessment.local_runner import schedule_ephemeral_local_grading

            schedule_ephemeral_local_grading(run.id, run.meta)
        raise HTTPException(409, localized_message("errors.the_exam_has_timed_out_your_saved_answers_are"))
    from app.domains.assessment.versions import save_revision
    answer = await save_revision(session, eq, req)
    await session.commit()
    return {"ok": True, "revision": answer.revision, "saved_at": _dt.datetime.now(_dt.timezone.utc).isoformat()}


@router.post("/exams/{exam_id}/submit", status_code=202)
async def submit_exam(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
    req: SubmitExamReq | None = None,
):
    """Atomically save the last edits and freeze; independent Worker grades later."""
    from app.domains.assessment import jobs
    from app.domains.assessment.local_runner import schedule_ephemeral_local_grading
    from app.domains.assessment.versions import save_revision

    get_own_exam = _parent_attr("_get_own_exam", _get_own_exam)
    exam_report_fn = _parent_attr("_exam_report", _exam_report)
    deadline_fn = _parent_attr("_exam_deadline", _exam_deadline)
    expire_or_submit = _parent_attr("_expire_or_auto_submit", _expire_or_auto_submit)
    is_bank_practice = _parent_attr("_is_bank_practice", _is_bank_practice)
    _dt = _parent_attr("dt", dt)

    exam = await get_own_exam(session, ws, exam_id, lock=True)
    if exam.kind == Exam.KIND_VOICE_MOCK:
        raise HTTPException(409, "语音练习不能通过正式考试入口评分，请核对并保存练习记录。")
    if exam.status == "COMPLETED":
        await session.commit()
        return await exam_report_fn(session, ws, exam.id)
    if exam.active_scoring_run_id:
        from app.models import ScoringRun
        run = await session.get(ScoringRun, exam.active_scoring_run_id)
        await session.commit()
        return jobs.ack(run)
    deadline = deadline_fn(exam)
    overdue = (
        exam.status == Exam.STATUS_ACTIVE
        and deadline is not None
        and _dt.datetime.now(_dt.timezone.utc) >= deadline
    )
    if overdue or exam.status == Exam.STATUS_EXPIRED:
        if req and req.answers:
            run = await expire_or_submit(session, ws, exam, allow_expired_recovery=False)
            await session.commit()
            if run is not None:
                schedule_ephemeral_local_grading(run.id, run.meta)
            raise HTTPException(409, localized_message("errors.the_exam_time_limit_was_reached_saved_answers_have"))
        run = await expire_or_submit(session, ws, exam, allow_expired_recovery=True)
        await session.commit()
        if run is None:
            raise HTTPException(409, localized_message("errors.the_exam_time_limit_was_reached_saved_answers_have"))
        schedule_ephemeral_local_grading(run.id, run.meta)
        return jobs.ack(run)
    if exam.status == Exam.STATUS_CREATED:
        raise HTTPException(
            409,
            localized("考试尚未开始，无法交卷。", "Start the exam before submitting."),
        )
    if req and req.auto_timeout and not req.answers:
        from app.domains.assessment.expiration import can_auto_submit_expired

        if not can_auto_submit_expired(exam):
            await session.commit()
            raise HTTPException(409, localized_message("errors.the_exam_time_limit_was_reached_saved_answers_have"))
    if exam.status not in ("ACTIVE", "SUBMITTED", "SCORING_FAILED"):
        raise HTTPException(409, localized_message("errors.the_exam_is_locked_answers_cannot_be_resubmitted"))
    if req and req.answers:
        if exam.status != "ACTIVE":
            raise HTTPException(409, localized_message("errors.this_answer_is_locked_and_cannot_be_edited"))
        by_order = {eq.order_no: eq for eq in exam.questions}
        if len({a.order_no for a in req.answers}) != len(req.answers):
            raise HTTPException(422, localized_message("errors.the_submitted_batch_contains_duplicate_question_numbers"))
        for item in req.answers:
            if item.order_no not in by_order:
                raise HTTPException(404, localized_message("errors.the_question_number_does_not_belong_to_this_exam"))
            await save_revision(session, by_order[item.order_no], item)
    run = await jobs.enqueue(session, ws, exam, mode="PRACTICE" if is_bank_practice(exam) else "OFFICIAL")
    await session.commit()
    schedule_ephemeral_local_grading(run.id, run.meta)
    return jobs.ack(run)


@router.post("/exams/{exam_id}/abort")
async def abort_exam(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """放弃考试: CREATED/ACTIVE/SUBMITTED → ABORTED(不可恢复)。"""
    get_own_exam = _parent_attr("_get_own_exam", _get_own_exam)
    start_trace_fn = _parent_attr("start_trace", start_trace)
    add_span_fn = _parent_attr("add_span", add_span)
    finish_trace_fn = _parent_attr("finish_trace", finish_trace)
    emit_event_fn = _parent_attr("emit_event", emit_event)

    exam = await get_own_exam(session, ws, exam_id, lock=True)
    if exam.active_scoring_run_id and exam.status in ("SCORING", "SCORING_RETRY_WAIT", "SCORING_FAILED", "NEEDS_REVIEW"):
        from app.domains.assessment.jobs import cancel
        await cancel(session, ws, exam)
        await session.commit()
        return {"id": exam.id, "status": exam.status}
    if exam.status not in (Exam.STATUS_CREATED, Exam.STATUS_ACTIVE, Exam.STATUS_SUBMITTED):
        raise HTTPException(status_code=409, detail=f"exam status is {exam.status}, cannot abort")
    exam.status = Exam.STATUS_ABORTED
    t0 = time.perf_counter()
    trace = await start_trace_fn(session, ws.id, "exam_abort", f"放弃考试: {exam.title}", trigger="user", trigger_ref=f"exam:{exam.id}")
    add_span_fn(session, trace, "abort", 5, detail={"status": "ABORTED"})
    await finish_trace_fn(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
    await emit_event_fn(session, ws.id, "exam.aborted", {"exam_id": exam.id}, "exam", exam.id)
    await session.commit()
    return {"id": exam.id, "status": Exam.STATUS_ABORTED}


@router.post("/exams/{exam_id}/rescore", status_code=202)
async def rescore_exam(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Retry only failed frozen inputs; completed historical grades are immutable."""
    from app.domains.assessment import jobs

    get_own_exam = _parent_attr("_get_own_exam", _get_own_exam)
    exam_report_fn = _parent_attr("_exam_report", _exam_report)

    exam = await get_own_exam(session, ws, exam_id, lock=True)
    if exam.status == "COMPLETED":
        await session.commit()
        return await exam_report_fn(session, ws, exam.id)
    if exam.status not in ("SCORING_FAILED", "NEEDS_REVIEW", "SCORING", "SCORING_RETRY_WAIT"):
        raise HTTPException(409, localized_message("errors.there_is_no_scoring_job_to_resume_in_this"))
    try:
        run = await jobs.resume(session, ws, exam)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    await session.commit()
    from app.domains.assessment.local_runner import schedule_ephemeral_local_grading

    schedule_ephemeral_local_grading(run.id, run.meta)
    return jobs.ack(run)


async def _exam_detail(session: AsyncSession, ws: Workspace, exam_id: int) -> dict:
    # Expiration mutates state: serialize with submit, then refresh any stale
    # ACTIVE identity-map value before deciding whether the exam is overdue.
    get_own_exam = _parent_attr("_get_own_exam", _get_own_exam)
    expire_or_submit = _parent_attr("_expire_or_auto_submit", _expire_or_auto_submit)
    deadline_fn = _parent_attr("_exam_deadline", _exam_deadline)
    is_exp_fn = _parent_attr("_is_experienced_practice", _is_experienced_practice)
    delivered_src_fn = _parent_attr("_delivered_source", _delivered_source)
    assess_q = _parent_attr("_assessment_question", _assessment_question)
    _dt = _parent_attr("dt", dt)

    exam = await get_own_exam(session, ws, exam_id, lock=True)
    deadline = deadline_fn(exam)
    if exam.status == Exam.STATUS_ACTIVE and deadline and _dt.datetime.now(_dt.timezone.utc) >= deadline:
        run = await expire_or_submit(session, ws, exam)
        await session.commit()
        if run is not None:
            from app.domains.assessment.local_runner import schedule_ephemeral_local_grading

            schedule_ephemeral_local_grading(run.id, run.meta)
    is_unstarted = exam.status == Exam.STATUS_CREATED
    return {
        "id": exam.id,
        "title": exam.title,
        "kind": exam.kind,
        "experienced_bank_practice": is_exp_fn(exam),
        "status": exam.status,
        "duration_minutes": exam.duration_minutes,
        "selection_reason": exam.selection_reason,
        "interview_set_id": next(((eq.creation_snapshot or {}).get("interview_set", {}).get("interview_set_id")
                                  for eq in exam.questions if (eq.creation_snapshot or {}).get("interview_set")), None),
        "started_at": exam.started_at.isoformat() if exam.started_at else None,
        "deadline_at": deadline.isoformat() if deadline else None,
        "server_now": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "origin_session_id": (exam.interview_config or {}).get("origin_session_id"),
        "source_note_id": exam.source_note_id,
        "exam_phase": exam.exam_phase,
        "interview_agent": bool(exam.interview_config),
        "source": delivered_src_fn(exam),
        "questions": [
            {
                "order_no": eq.order_no,
                "short_code": None if is_unstarted else q.short_code,
                "title": "" if is_unstarted else q.title,
                "qtype": q.qtype,
                "answer_format": q.answer_format,
                "options": None if is_unstarted else q.options,
                "code_snippet": None if is_unstarted else q.code_snippet,
                "code_language": q.code_language,
                "starter_code": None if is_unstarted else q.starter_code,
                "blanks_count": q.blanks_count,
                "ai_live": q.ai_live,
                "difficulty": q.difficulty,
                "skill": q.skill.name if q.skill else None,
                "rubric_visible": False,  # 答题中不暴露 rubric
                "answer": (
                    None
                    if is_unstarted
                    else (
                        {
                            "choice_index": eq.answer.choice_index,
                            "text_answer": eq.answer.text_answer,
                            "structured_answer": eq.answer.structured_answer,
                            "transcript": eq.answer.transcript,
                            "revision": eq.answer.revision,
                        }
                        if eq.answer
                        else None
                    )
                ),
            }
            for eq in exam.questions
            for q in [assess_q(eq)]
        ],
    }


async def _finalize_exam(session: AsyncSession, ws: Workspace, exam: Exam, trace, t0: float) -> None:
    """全部题评分成功后的收尾: COMPLETED + 报告小结 + 证据 + 重算能力 + 学习任务。"""
    if exam.kind == Exam.KIND_VOICE_MOCK:
        raise ValueError("语音练习不能发布正式评分证据")
    _dt = _parent_attr("dt", dt)
    assess_q = _parent_attr("_assessment_question", _assessment_question)
    submitted_ans = _parent_attr("_submitted_answer", _submitted_answer)
    answer_excerpt = _parent_attr("_answer_excerpt", _answer_excerpt)
    recompute_fn = _parent_attr("recompute_skill_states", recompute_skill_states)
    plan_tasks_fn = _parent_attr("plan_tasks_for_exam", plan_tasks_for_exam)
    complete_retest_fn = _parent_attr("complete_retest_for_exam", complete_retest_for_exam)
    add_span_fn = _parent_attr("add_span", add_span)
    finish_trace_fn = _parent_attr("finish_trace", finish_trace)
    emit_event_fn = _parent_attr("emit_event", emit_event)

    exam.status = Exam.STATUS_COMPLETED
    exam.completed_at = _dt.datetime.now(_dt.timezone.utc)
    exam.summary = {
        "verdicts": [
            {"order_no": eq.order_no, "title": assess_q(eq).title[:40], "verdict": eq.answer.verdict if eq.answer else "WRONG"}
            for eq in exam.questions
        ],
        "score": exam.score,
        "judges": {
            "judge_v1": sum(1 for eq in exam.questions if eq.answer and eq.answer.judge_version == "judge-v1"),
            "rule_v1": sum(1 for eq in exam.questions if eq.answer and eq.answer.judge_version == "rule-v1"),
            "judge_v2": sum(1 for eq in exam.questions if eq.answer and eq.answer.judge_version == "judge-v2"),
            "rule_v2": sum(1 for eq in exam.questions if eq.answer and eq.answer.judge_version == "rule-v2"),
            "rule_semantic_v2": sum(1 for eq in exam.questions if eq.answer and eq.answer.judge_version == "rule-semantic-v2"),
        },
    }

    if exam.questions and all((eq.frozen_snapshot or {}).get("interview_set") for eq in exam.questions):
        exam.summary = {**exam.summary, "observations": [], "learning_tasks": []}
        from app.domains.learning.task_memory import sync_exam_completion_memory
        await sync_exam_completion_memory(session, ws.id)
        await finish_trace_fn(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
        await emit_event_fn(session, ws.id, "exam.completed", {"exam_id": exam.id, "score": exam.score}, "exam", exam.id)
        return

    from app.domains.learning.task_memory import sync_exam_completion_memory
    await sync_exam_completion_memory(session, ws.id)

    # 6) 写证据(完成后才有资格作为能力证据)
    evidence_t0 = time.perf_counter()
    observations = []
    for eq in exam.questions:
        q = assess_q(eq)
        answer = eq.answer
        submitted = submitted_ans(eq)
        fb = feedback_object(answer.feedback) if answer else {}

        def normalize(values):
            return [str(p.get("title", "") if isinstance(p, dict) else p) for p in values]

        missed = normalize(fb.get("missed_points") or [])
        hits = normalize(fb.get("hit_points") or [])
        criteria = [{"criterion_id": str(i), "title": title,
                     "status": "missing" if title in missed else ("hit" if title in hits else "unassessed")}
                    for i, title in enumerate(normalize((q.rubric or {}).get("points") or []), 1)]
        if fb.get("criterion_scores"):
            names = {c["criterion_id"]: c["title"] for c in (q.rubric or {}).get("criteria", [])}
            criteria = [{**row, "title": names.get(row["criterion_id"], row.get("title", row["criterion_id"])),
                         "status": "hit" if row["score"] >= 3 else "missing"} for row in fb["criterion_scores"]]
        meta = {
            "assessed": True, "exam_id": exam.id, "exam_question_id": eq.id,
            "question_id": q.id, "canonical_question_id": ((eq.frozen_snapshot or {}).get("independence") or {}).get(
                "canonical_question_id", q.canonical_question_id),
            "score": answer.points, "max_points": answer.max_points, "judge_version": answer.judge_version,
            "qtype": q.qtype,
            "difficulty": int(round(clamp_question_difficulty(
                (eq.frozen_snapshot or {}).get("difficulty")
                if (eq.frozen_snapshot or {}).get("difficulty") is not None
                else getattr(q, "difficulty", None)
            ))),
            "ai_live": q.ai_live,
            "blank_answer": answer_excerpt(submitted) == "未作答",
            "criteria": criteria,
            "missed_criteria": missed,
            "answer_excerpt": answer_excerpt(submitted)[:1000],
            "reasoning": fb.get("judge_reasoning") or fb.get("advice"),
            "answer_revision_id": (eq.frozen_snapshot or {}).get("answer_revision_id"),
            "question_version": (eq.frozen_snapshot or {}).get("question_version"),
            "rubric_version": (q.rubric or {}).get("rubric_version", "legacy-unversioned"),
            "scoring_run_id": getattr(exam, "active_scoring_run_id", None),
            "calibration_status": fb.get("calibration_status", "LEGACY_UNCALIBRATED"),
            "validation_status": fb.get("validation_status", "LEGACY_NOT_REVALIDATED"),
            "critical_errors": fb.get("critical_errors", []),
            "assessment_mode": (eq.frozen_snapshot or {}).get("assessment_mode", "OFFICIAL"),
            "independent": ((eq.frozen_snapshot or {}).get("independence") or {}).get("eligible_for_independent_verification"),
            "assistance": (eq.frozen_snapshot or {}).get("assistance") or {},
        }
        verdict = answer.verdict if answer else "WRONG"
        support = {"CORRECT": 0.6, "PARTIAL": 0.15, "WRONG": -0.4}.get(verdict, 0.0)
        grade = "VERIFIED" if verdict == "CORRECT" else ("MEDIUM" if verdict == "PARTIAL" else "LOW")
        if answer.judge_version in ("judge-v2", "rule-v2", "rule-semantic-v2") and fb.get("validation_status") == "VALID" \
                and fb.get("calibration_status") not in ("CALIBRATED", "HUMAN_CALIBRATED"):
            # Structural validation and a high answer score do not establish
            # calibrated reliability. Retain the scored observation for the
            # independent-question coverage heuristic without a trust label.
            grade, support = "OBSERVED_UNCALIBRATED", 0.0
            meta["evidence_interpretation"] = "本次作答观察；评分尚未校准，不表示能力已验证或招聘判断可靠。"
        ev = Evidence(
            short_code=f"EV-X{exam.id}-{eq.order_no}",
            workspace_id=ws.id,
            skill_id=q.skill_id,
            kind="EXAM_ANSWER",
            title=f"{exam.title} Q{eq.order_no}: {q.title[:60]}",
            detail=f"判定 {verdict}, 得分 {answer.points if answer else 0}",
            grade=grade,
            support=support,
            source_ref=f"exam:{exam.id}#q{eq.order_no}",
            occurred_at=exam.completed_at,
            meta=meta,
        )
        session.add(ev)
        observations.append({**meta, "evidence_ref": ev.short_code, "order_no": eq.order_no,
                             "skill_key": q.skill.key, "skill_name": q.skill.name})
        if answer is not None:
            answer.evidence_refs = [ev.short_code]
    await session.flush()  # SessionLocal disables autoflush; queries must see this evidence.
    add_span_fn(session, trace, "write_evidence", int((time.perf_counter() - evidence_t0) * 1000), detail={"evidence": len(exam.questions)})

    # 7) 重算能力 + 生成学习任务
    plan_t0 = time.perf_counter()
    await recompute_fn(session, ws.id)
    tasks = await plan_tasks_fn(session, ws.id, exam)
    await complete_retest_fn(session, exam)
    exam.summary = {**exam.summary, "observations": observations,
                    "learning_tasks": [{"id": task.id, "title": task.title, "source_criterion": task.source_criterion,
                                        "source_exam_question_id": task.source_exam_question_id,
                                        "criterion_id": (task.content or {}).get("observation", {}).get("criterion_id")}
                                       for task in tasks]}
    add_span_fn(session, trace, "recompute_and_plan", int((time.perf_counter() - plan_t0) * 1000), detail={"tasks": len(tasks)})

    await finish_trace_fn(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
    await emit_event_fn(session, ws.id, "exam.completed", {"exam_id": exam.id, "score": exam.score}, "exam", exam.id)
