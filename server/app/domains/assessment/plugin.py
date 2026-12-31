"""Declarative Tier-A CapabilityPlugin registration for the Assessment domain (`ASSESSMENT_PLUGIN`)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, WorkflowSpec
from app.domains.assessment.create_workflow import ExamCreateArgs, create_exam_wf
from app.domains.assessment.retest_workflow import ExamStartRetestArgs, start_retest_exam_wf
from app.domains.study.exam_context import (
    build_exam_overview_dict,
    build_question_detail_dict,
    load_exam_with_questions,
)
from app.models import Exam


class ExamItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    kind: str
    status: str
    score: float | None = None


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
    if order_no is not None:
        eq = next((x for x in exam.questions if x.order_no == order_no), None)
        if eq is None:
            return None
        return {
            "exam_id": exam.id,
            "title": exam.title,
            "kind": exam.kind,
            "status": exam.status,
            "score": exam.score,
            "question_count": len(exam.questions),
            "user_answer_provenance": "user_statement",
            "question": build_question_detail_dict(eq, skill_names),
        }
    overview = build_exam_overview_dict(exam, skill_names)
    overview["user_answer_provenance"] = "user_statement"
    if exam.questions:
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
                    description=(
                        "创建一场新的独立诊断或专项考试。针对某讲义/今日学习切片出后测时，请传入 note_id、topic、tags 或 question_ids；"
                        "若题库未命中切片，会诚实返回 NO_SCOPED_QUESTIONS 与 selection_scope，绝不静默改用通用题冒充。"
                    ),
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

__all__ = ["ASSESSMENT_PLUGIN", "ExamCreateArgs", "create_exam_wf"]
