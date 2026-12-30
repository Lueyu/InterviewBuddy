"""Domain-layer `exam.start_retest` workflow action for ASSESSMENT_PLUGIN (no `app.api` imports)."""
from __future__ import annotations

import datetime as dt
import time
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.search_links import build_exam_url
from app.ai.telemetry.tracing import add_span, emit_event, finish_trace, start_trace
from app.domains.assessment.retest_auto_mapper import (
    apply_auto_retest_mappings,
    propose_auto_retest_mappings_for_task_id,
)
from app.domains.assessment.retest_targets import load_retest_plan
from app.domains.assessment.versions import question_snapshot
from app.domains.bank.selection import select_questions_for_exam
from app.domains.learning.loop import retest_fields
from app.domains.project.assessment_freeze import freeze_assessment
from app.models import (
    Exam,
    ExamQuestion,
    JobStandard,
    JobStandardTarget,
    LearningTask,
    Skill,
    Workspace,
)

_LOCAL_TZ = dt.timezone(dt.timedelta(hours=8))


class ExamStartRetestArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: int = Field(gt=0)


def _err(code: str, message: str, *suggestions: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error_code": code,
        "message": message,
        "suggestions": list(suggestions),
    }


def _retest_ready_payload(
    *,
    exam: Exam,
    check: LearningTask,
    reused: bool,
) -> dict[str, Any]:
    url = build_exam_url(exam.id) or f"/exam/{exam.id}"
    action_label = "已复用进行中的复测场次" if reused else "已创建独立异题复测场次"
    summary = f"{action_label}：{check.title}（/exam/{exam.id}）"
    return {
        "ok": True,
        "exam_id": int(exam.id),
        "task_id": int(check.id),
        "title": exam.title,
        "status": exam.status,
        "mode": (check.content or {}).get("verification_mode", "delayed"),
        "reused": reused,
        "navigate_url": url,
        "url": url,
        "summary": summary,
        "client_effects": [{"type": "refresh_context"}],
        "_ui_config_card": {
            "card_kind": "status_card",
            "reason_code": "RETEST_READY",
            "message": summary,
            "risk_tier": "T1",
            "ui_navigate": url,
            "link_to": url,
            "approval_channel": "web",
        },
    }


async def start_retest_exam_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    """Create or reuse an independent focused retest Exam for a due RETEST/completed task."""
    args = params if isinstance(params, ExamStartRetestArgs) else ExamStartRetestArgs.model_validate(params or {})
    ws_id = int(ctx.workspace_id)
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        return _err("WORKSPACE_NOT_FOUND", "工作区不存在。")

    today = dt.datetime.now(_LOCAL_TZ).date()
    # Phase A: propose semantic behavioral-equivalence mappings BEFORE row locks.
    retest_proposal = None
    try:
        retest_proposal = await propose_auto_retest_mappings_for_task_id(session, ws, args.task_id, today=today)
    except HTTPException as exc:
        if exc.status_code not in (404, 409):
            raise

    # Phase B: canonical lock order (Workspace -> LearningTask).
    await session.execute(select(Workspace.id).where(Workspace.id == ws_id).with_for_update())
    task = await session.scalar(
        select(LearningTask)
        .where(LearningTask.id == args.task_id, LearningTask.workspace_id == ws_id)
        .with_for_update(of=LearningTask)
        .execution_options(populate_existing=True)
    )
    if task is None:
        return _err("TASK_NOT_FOUND", f"未找到任务 #{args.task_id} 或不属于当前工作区。", "先调用 query_resources(kind='daily_plan') 查看可用复测任务 ID")

    if task.kind == LearningTask.KIND_RETEST:
        check = task
        if task.status == LearningTask.STATUS_DONE:
            return _err("RETEST_ALREADY_DONE", "该复测已完成评分，请直接查看已有报告。")
        if task.due_date and task.due_date > today:
            return _err(
                "RETEST_NOT_DUE",
                f"该延迟复测尚未到期（到期日：{task.due_date.isoformat()}），到期后再启动验证。",
                f"如需提前调整日期，请使用 plan_task.reschedule（task_id={task.id}）。",
            )
        if task.retest_of is not None:
            parent = await session.scalar(
                select(LearningTask).where(LearningTask.id == task.retest_of, LearningTask.workspace_id == ws_id)
            )
            if parent is None:
                return _err("PARENT_TASK_NOT_FOUND", "关联的学习任务不存在或不属于当前工作区。")
            if parent.status != LearningTask.STATUS_DONE:
                return _err("PARENT_TASK_OPEN", "请先完成对应的学习任务，再启动关联复测。")
    elif task.status != LearningTask.STATUS_DONE:
        return _err("TASK_NOT_COMPLETED", "请先标记该学习任务完成，再启动即时异题复测。")

    # Phase B writes run inside a savepoint so failure paths never leave orphan tasks/status/traces.
    async with session.begin_nested() as sp:
        if task.kind == LearningTask.KIND_RETEST:
            check = task
        else:
            check = await session.scalar(
                select(LearningTask).where(
                    LearningTask.workspace_id == ws_id,
                    LearningTask.retest_of == task.id,
                    LearningTask.kind == LearningTask.KIND_RETEST,
                    LearningTask.retest_round == 0,
                )
            )
            if check is None:
                check = LearningTask(
                    **retest_fields(task),
                    title=f"即时检查：{task.title}",
                    retest_round=0,
                    due_date=today,
                    content={"observation": (task.content or {}).get("observation", {}), "verification_mode": "immediate"},
                )
                session.add(check)
                await session.flush()

        if not check.skill_id:
            await sp.rollback()
            return _err("RETEST_MISSING_SKILL", "该复测任务未绑定能力域，无法自动抽题。")

        skill = await session.get(Skill, check.skill_id)
        if skill is None:
            await sp.rollback()
            return _err("RETEST_MISSING_SKILL", "复测任务关联的能力域不存在。")

        if check.status == LearningTask.STATUS_PENDING:
            check.status = "IN_PROGRESS"
        await session.flush()

        attempts = (
            await session.scalars(
                select(Exam)
                .where(Exam.workspace_id == ws_id, Exam.retest_task_id == check.id)
                .order_by(Exam.id.desc())
            )
        ).all()
        reusable = next((item for item in attempts if item.status not in ("ABORTED", "EXPIRED")), None)
        if reusable is not None:
            return _retest_ready_payload(exam=reusable, check=check, reused=True)

        if retest_proposal is not None and retest_proposal.mappings:
            await apply_auto_retest_mappings(session, ws_id, retest_proposal)

        excluded = list(
            (
                await session.scalars(
                    select(ExamQuestion.question_id).join(Exam).where(Exam.workspace_id == ws_id)
                )
            ).all()
        )
        retest_plan = await load_retest_plan(session, ws, check)
        idem_key = f"retest-{check.id}-{len(attempts) + 1}"

        exam = Exam(
            workspace_id=ws_id,
            title="专项考试",
            kind=Exam.KIND_FOCUSED,
            status=Exam.STATUS_CREATED,
            duration_minutes=20,
            started_at=None,
            retest_task_id=check.id,
            idempotency_key=idem_key,
        )
        session.add(exam)
        await session.flush()

        t0 = time.perf_counter()
        trace = await start_trace(
            session, ws_id, "exam_creation", f"创建复测: {check.title}",
            short_code=f"TR-E{exam.id}-{uuid4().hex[:6]}",
        )
        questions, reason = await select_questions_for_exam(
            session,
            ws_id,
            exam,
            1,
            skill_key=skill.key,
            exclude_question_ids=excluded,
            retest_plan=retest_plan,
            exclude_exposed=True,
        )
        if not questions:
            await sp.rollback()
            return _err(
                "NO_UNSEEN_RETEST_QUESTION",
                f"能力域「{skill.name}」暂无未曝光的新题可用于独立复测，请先补充题库。",
                "/library/questions",
            )

        exam.project_assessment = await freeze_assessment(session, ws_id, questions, None)
        standard = await session.scalar(
            select(JobStandard)
            .where(JobStandard.role == (ws.target_role or "AI Agent 应用开发工程师"), JobStandard.is_seed.is_(True))
            .order_by(JobStandard.id.desc())
            .limit(1)
        )
        if standard:
            targets = (
                await session.scalars(
                    select(JobStandardTarget)
                    .where(JobStandardTarget.standard_id == standard.id)
                    .order_by(JobStandardTarget.skill_id, JobStandardTarget.id)
                )
            ).all()
            standard_snapshot: dict[str, Any] = {
                "id": standard.id, "role": standard.role, "level": standard.level, "version": str(standard.version),
                "status": "CONFIGURED" if targets else "INCOMPLETE", "is_seed": standard.is_seed,
                "calibration_status": "SEED_ASSUMPTION",
                "scope_note": "冻结的岗位目标是种子假设，尚未人工校准。",
                "targets": [
                    {"skill_id": t.skill_id, "skill_key": t.skill.key, "skill_name": t.skill.name, "target_level": t.target_level, "weight_pct": t.weight_pct}
                    for t in targets
                ],
            }
        else:
            standard_snapshot = {
                "id": None, "role": ws.target_role or "AI Agent 应用开发工程师", "level": None, "version": None,
                "status": "NOT_CONFIGURED", "calibration_status": "UNCALIBRATED", "targets": [],
                "scope_note": "未配置岗位目标标准；仅记录独立作答表现。",
            }
        try:
            snapshots = [question_snapshot(q, standard_snapshot) for q in questions]
        except HTTPException as exc:
            await sp.rollback()
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            return _err(
                str(detail.get("code") or "RUBRIC_REVIEW_REQUIRED"),
                str(detail.get("message") or "所选复测题目缺少有效评分细则，请先补齐评分标准。"),
                "/library/questions",
            )
        covered = retest_plan.freeze(snapshots)
        scope = (
            "本次出卷已冻结原失分评分项的审核映射；结果仅验证这次作答。"
            if covered
            else "本次可以练习同能力域新题，原失分评分项缺少审核映射，待验证。"
        )
        check.content = {**(check.content or {}), "source_criterion_covered": covered, "assessment_scope": scope}
        exam.selection_reason = f"{reason} {scope}"
        add_span(session, trace, "select_questions", int((time.perf_counter() - t0) * 1000), detail={"count": len(questions), "retest_task_id": check.id})
        await finish_trace(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
        for idx, (q, snap) in enumerate(zip(questions, snapshots), start=1):
            session.add(ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=idx, creation_snapshot=snap))
        await emit_event(session, ws_id, "exam.created", {"exam_id": exam.id, "kind": exam.kind, "retest_task_id": check.id}, "exam", exam.id)
        await session.flush()
        return _retest_ready_payload(exam=exam, check=check, reused=False)


__all__ = ["ExamStartRetestArgs", "start_retest_exam_wf"]
