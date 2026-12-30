"""Declarative Tier-A CapabilityPlugin registration for the Assessment domain (`ASSESSMENT_PLUGIN`)."""
from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, WorkflowSpec
from app.ai.telemetry.tracing import add_span, emit_event, finish_trace, start_trace
from app.domains.assessment.retest_workflow import ExamStartRetestArgs, start_retest_exam_wf
from app.domains.assessment.versions import question_snapshot
from app.domains.bank.selection import select_questions_for_exam
from app.domains.project.assessment_freeze import freeze_assessment
from app.domains.study.exam_context import (
    build_exam_overview_dict,
    build_question_detail_dict,
    load_exam_with_questions,
)
from app.models import Exam, ExamQuestion, JobStandard, JobStandardTarget, Workspace

_EXAM_TITLES: dict[str, str] = {
    Exam.KIND_DIAGNOSIS: "独立诊断",
    Exam.KIND_FOCUSED: "专项考试",
    Exam.KIND_BANK: "面经考试",
    Exam.KIND_PROJECT: "项目面试",
}


class ExamItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    kind: str
    status: str
    score: float | None = None


class ExamCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["diagnosis", "focused", "bank", "project"] = Exam.KIND_DIAGNOSIS
    question_count: int = Field(default=3, ge=1, le=20)
    duration_minutes: int = Field(default=30, ge=1, le=240)
    skill_key: str | None = Field(default=None, max_length=64)


class ExamStatusArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exam_id: int | None = Field(default=None, gt=0)


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


async def list_exams_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    f = filters or {}
    stmt = select(Exam).where(Exam.workspace_id == _ws_id(ctx))
    if f.get("status"):
        stmt = stmt.where(Exam.status == str(f["status"]).upper())
    limit = max(1, min(int(f.get("limit") or 10), 50))
    rows = (await session.scalars(stmt.order_by(Exam.created_at.desc(), Exam.id.desc()).limit(limit))).all()
    out: list[dict[str, Any]] = []
    for ex in rows:
        weak = []
        if isinstance(ex.summary, dict):
            ov = ex.summary.get("overall") if isinstance(ex.summary.get("overall"), dict) else {}
            weak = list(ov.get("weak") or [])[:4]
        out.append({
            "id": ex.id,
            "exam_id": ex.id,
            "title": ex.title,
            "kind": ex.kind,
            "status": ex.status,
            "score": ex.score,
            "duration_minutes": ex.duration_minutes,
            "weak_domains": weak,
            "created_at": ex.created_at.isoformat() if ex.created_at else None,
            "completed_at": ex.completed_at.isoformat() if ex.completed_at else None,
        })
    return out


async def get_exam_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    raw_id = str(resource_id or "").strip()
    order_no: int | None = None
    try:
        if ":" in raw_id:
            eid_str, order_str = raw_id.split(":", 1)
            eid = int(eid_str)
            order_no = int(order_str)
        else:
            eid = int(raw_id)
    except (TypeError, ValueError):
        return None
    exam, skill_names = await load_exam_with_questions(session, _ws_id(ctx), eid)
    if exam is None:
        return None
    if exam.kind == Exam.KIND_VOICE_MOCK:
        from app.domains.study.exam_attachments import load_voice_mock_resource_dict

        voice_res = await load_voice_mock_resource_dict(session, _ws_id(ctx), exam)
        if voice_res is not None:
            return voice_res
    if exam.status in (Exam.STATUS_CREATED, Exam.STATUS_ACTIVE):
        return {
            "exam_id": exam.id,
            "title": exam.title,
            "kind": exam.kind,
            "status": exam.status,
            "duration_minutes": exam.duration_minutes,
            "question_count": len(exam.questions),
            "started_at": exam.started_at.isoformat() if exam.started_at else None,
            "restricted_reason": (
                "该试卷尚未交卷，出于闭卷防透题保护，当前不向对话暴露题干、选项与参考答案。"
            ),
        }
    overview = build_exam_overview_dict(exam, skill_names)
    overview["user_answer_provenance"] = "user_statement"
    if order_no is not None:
        eq = next((x for x in exam.questions if x.order_no == order_no), None)
        if eq is None:
            return None
        overview["question"] = build_question_detail_dict(eq, skill_names)
    elif exam.questions:
        sorted_eqs = sorted(exam.questions, key=lambda x: x.order_no)
        first_eq = sorted_eqs[0]
        overview["question"] = build_question_detail_dict(first_eq, skill_names)
        if len(sorted_eqs) > 1:
            remaining = [f"{exam.id}:{x.order_no}" for x in sorted_eqs[1:]]
            overview["hint"] = (
                f"当前 `question` 字段仅展开了第 {first_eq.order_no} 题完整详情；"
                f"其余题未展开不代表未作答（以每题 `has_user_answer` 为准），"
                f"请并发调用 get_resource(kind='exam', id='<exam_id>:<order_no>') 读取完整作答原文与评分细则"
                f"（例如：{', '.join(remaining[:8])}）。"
            )
    return overview


async def create_exam_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, ExamCreateArgs) else ExamCreateArgs.model_validate(params or {})
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        raise ValueError("工作区不存在。")
    title = _EXAM_TITLES.get(args.kind, "独立诊断")
    exam = Exam(
        workspace_id=ws.id,
        title=title,
        kind=args.kind,
        status=Exam.STATUS_CREATED,
        duration_minutes=args.duration_minutes,
        started_at=None,
    )
    session.add(exam)
    await session.flush()

    t0 = time.perf_counter()
    trace = await start_trace(session, ws.id, "exam_creation", f"创建考试: {title}", short_code=f"TR-E{exam.id}")
    questions, reason = await select_questions_for_exam(
        session, ws.id, exam, args.question_count, skill_key=args.skill_key
    )
    if not questions:
        raise ValueError("当前能力域暂无可用于正式出卷的题目，请先补充题库或更换能力域。")
    exam.project_assessment = await freeze_assessment(session, ws.id, questions, None)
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
            "id": standard.id,
            "role": standard.role,
            "level": standard.level,
            "version": str(standard.version),
            "status": "CONFIGURED" if targets else "INCOMPLETE",
            "is_seed": standard.is_seed,
            "calibration_status": "SEED_ASSUMPTION",
            "scope_note": "冻结的岗位目标是种子假设，尚未人工校准。",
            "targets": [
                {"skill_id": t.skill_id, "skill_key": t.skill.key, "skill_name": t.skill.name, "target_level": t.target_level, "weight_pct": t.weight_pct}
                for t in targets
            ],
        }
    else:
        standard_snapshot = {
            "id": None,
            "role": ws.target_role or "AI Agent 应用开发工程师",
            "level": None,
            "version": None,
            "status": "NOT_CONFIGURED",
            "calibration_status": "UNCALIBRATED",
            "targets": [],
            "scope_note": "未配置岗位目标标准；仅记录独立作答表现。",
        }
    snapshots = [question_snapshot(q, standard_snapshot) for q in questions]
    add_span(session, trace, "select_questions", int((time.perf_counter() - t0) * 1000), detail={"count": len(questions), "reason": reason})
    await finish_trace(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
    exam.selection_reason = reason
    for idx, (q, snap) in enumerate(zip(questions, snapshots), start=1):
        session.add(ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=idx, creation_snapshot=snap))
    await emit_event(session, ws.id, "exam.created", {"exam_id": exam.id, "kind": exam.kind}, "exam", exam.id)
    await session.flush()
    return {
        "ok": True,
        "exam_id": exam.id,
        "title": exam.title,
        "kind": exam.kind,
        "status": exam.status,
        "duration_minutes": exam.duration_minutes,
        "question_count": len(questions),
        "navigate_url": f"/exam/{exam.id}",
        "client_effects": [{"type": "refresh_context"}],
    }


async def status_exam_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, ExamStatusArgs) else ExamStatusArgs.model_validate(params or {})
    ws_id = _ws_id(ctx)
    stmt = select(Exam).where(Exam.workspace_id == ws_id)
    if args.exam_id is not None:
        stmt = stmt.where(Exam.id == args.exam_id)
    else:
        stmt = stmt.order_by(Exam.id.desc()).limit(1)
    exam = await session.scalar(stmt)
    if exam is None:
        return {"ok": True, "has_exam": False}
    return {
        "ok": True,
        "has_exam": True,
        "exam_id": exam.id,
        "title": exam.title,
        "kind": exam.kind,
        "status": exam.status,
        "score": exam.score,
        "duration_minutes": exam.duration_minutes,
    }


ASSESSMENT_PLUGIN = CapabilityPlugin(
    id="assessment",
    description="Read-only exam reports and quota-gated diagnosis exam creation workflow.",
    resources=(
        ResourceKind(
            kind="exam",
            description=(
                "独立诊断与考试记录（只读，严禁篡改试卷或评分）。"
                "get_resource 支持 id='<exam_id>'（整卷概览+首题）或 id='<exam_id>:<order_no>'（指定题号完整作答原文与评分细则）。"
            ),
            item_model=ExamItemModel,
            list_handler=list_exams_res,
            get_handler=get_exam_res,
            ops={},
            readonly=True,
        ),
    ),
    workflows=(
        WorkflowSpec(
            name="exam",
            description="正式独立诊断与专项考试工作流（create / status / start_retest）。",
            actions={
                "create": OpSpec(
                    name="create",
                    args_model=ExamCreateArgs,
                    risk="T1",
                    handler=create_exam_wf,
                    quota_gated=True,
                    ui_navigate="/exam",
                    description="创建一场新的独立诊断或专项考试。",
                ),
                "status": OpSpec(
                    name="status",
                    args_model=ExamStatusArgs,
                    risk="T0",
                    handler=status_exam_wf,
                    readonly=True,
                    description="查看当前或指定考试状态。",
                ),
                "start_retest": OpSpec(
                    name="start_retest",
                    args_model=ExamStartRetestArgs,
                    risk="T1",
                    handler=start_retest_exam_wf,
                    quota_gated=True,
                    ui_navigate="/exam",
                    description="为到期复测任务或已完成学习任务创建/复用独立异题复测场次，返回 /exam/<id> 链接。",
                ),
            },
        ),
    ),
)
