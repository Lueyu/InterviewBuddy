"""考试中心 API: 状态机 CREATED→ACTIVE→SUBMITTED→TRANSCRIPT_CONFIRMED→FROZEN→SCORING→COMPLETED。

提交原子保存并冻结后返回任务；独立 Worker 逐题评分并持久化，最后原子发布报告、证据、画像和学习任务。
"""
from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import adapter as llm_adapter
from app.ai.llm.adapter import prompt_messages
from app.ai.packs import resolve_pack_id_for_workspace
from app.ai.telemetry.tracing import add_span, emit_event, finish_trace, start_trace
from app.api.deps import get_workspace, require_developer_workspace
from app.api.v1.exams_creation import (
    create_exam,
    issue_exam,
)
from app.api.v1.exams_creation import router as _creation_router
from app.api.v1.exams_lifecycle import (
    _exam_detail,
    _finalize_exam,
    abort_exam,
    get_exam,
    rescore_exam,
    save_answer,
    start_exam,
    submit_exam,
)
from app.api.v1.exams_lifecycle import router as _lifecycle_router
from app.api.v1.exams_reports import (
    DEEP_DIAG_FIX,
    DEEP_DIAG_SYSTEM,
    _deep_coverage,
    _exam_report,
    _norm_pq_key,
    _overall_diagnosis,
    _sanitize_pq,
    _skill_breakdown,
    _states_map,
    create_shadow_review,
    exam_report,
    exam_report_deep,
    get_shadow_reviews,
)
from app.api.v1.exams_reports import router as _reports_router
from app.api.v1.exams_shared import (
    EXAM_HISTORY_PAGE_SIZE,
    EXAM_KINDS,
    CreateExamReq,
    SaveAnswerReq,
    ShadowReviewReq,
    SubmitExamReq,
    _answer_excerpt,
    _assessment_question,
    _bank_practice_filter,
    _delivered_source,
    _exam_deadline,
    _exam_history_query,
    _exam_history_scope,
    _exam_list_data,
    _expire_or_auto_submit,
    _frozen_rubric_summary,
    _get_own_exam,
    _interim_feedback,
    _is_bank_practice,
    _is_experienced_practice,
    _maybe_expire,
    _strip_html,
    _submitted_answer,
)
from app.db import get_session
from app.domains.assessment.competency import recompute_skill_states
from app.domains.assessment.exams import select_interview_paper
from app.domains.assessment.retest_targets import load_retest_plan
from app.domains.bank.selection import select_questions_for_exam
from app.domains.learning.loop import complete_retest_for_exam
from app.domains.learning.planner import plan_tasks_for_exam
from app.models import Exam, Workspace
from app.platform.runtime.product_boundary import require_new_pack

router = APIRouter()


@router.get("/exams")
async def list_exams(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    recent_ids = select(Exam.id).where(Exam.workspace_id == ws.id).order_by(Exam.id.desc()).correlate(None)
    recent_exams = recent_ids.where(Exam.kind != "practice").limit(EXAM_HISTORY_PAGE_SIZE)
    recent_practice = recent_ids.where(_bank_practice_filter()).limit(EXAM_HISTORY_PAGE_SIZE)
    active_diagnosis = recent_ids.where(
        Exam.kind == Exam.KIND_DIAGNOSIS,
        Exam.status.in_((Exam.STATUS_CREATED, Exam.STATUS_ACTIVE)),
    ).limit(1)
    history = (await session.scalars(select(Exam).where(
        Exam.id.in_(recent_exams) | Exam.id.in_(recent_practice) | Exam.id.in_(active_diagnosis)
    ).order_by(Exam.id.desc()))).all()
    return _exam_list_data(history, Counter(exam.kind for exam in history))


@router.get("/exams/history")
async def list_exam_history(
    before_id: Annotated[int | None, Query(ge=1, le=2_147_483_647)] = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    query = _exam_history_query(ws)
    if before_id is not None:
        query = query.where(Exam.id < before_id)
    rows = (await session.scalars(query.limit(EXAM_HISTORY_PAGE_SIZE + 1))).all()
    page = rows[:EXAM_HISTORY_PAGE_SIZE]
    count_rows = await session.execute(
        select(Exam.kind, func.count()).where(*_exam_history_scope(ws)).group_by(Exam.kind)
    )
    counts = {kind: count for kind, count in count_rows}
    return {
        **_exam_list_data(page, counts),
        "total_count": sum(counts.values()),
        "next_cursor": page[-1].id if len(rows) > EXAM_HISTORY_PAGE_SIZE else None,
    }


router.include_router(_creation_router)
router.include_router(_lifecycle_router)
router.include_router(_reports_router)

__all__ = [
    "CreateExamReq",
    "DEEP_DIAG_FIX",
    "DEEP_DIAG_SYSTEM",
    "EXAM_HISTORY_PAGE_SIZE",
    "EXAM_KINDS",
    "SaveAnswerReq",
    "ShadowReviewReq",
    "SubmitExamReq",
    "_answer_excerpt",
    "_assessment_question",
    "_bank_practice_filter",
    "_deep_coverage",
    "_delivered_source",
    "_exam_deadline",
    "_exam_detail",
    "_exam_history_query",
    "_exam_history_scope",
    "_exam_list_data",
    "_exam_report",
    "_expire_or_auto_submit",
    "_finalize_exam",
    "_frozen_rubric_summary",
    "_get_own_exam",
    "_interim_feedback",
    "_is_bank_practice",
    "_is_experienced_practice",
    "_maybe_expire",
    "_norm_pq_key",
    "_overall_diagnosis",
    "_sanitize_pq",
    "_skill_breakdown",
    "_states_map",
    "_strip_html",
    "_submitted_answer",
    "abort_exam",
    "add_span",
    "complete_retest_for_exam",
    "create_exam",
    "create_shadow_review",
    "dt",
    "emit_event",
    "exam_report",
    "exam_report_deep",
    "finish_trace",
    "get_exam",
    "get_session",
    "get_shadow_reviews",
    "get_workspace",
    "issue_exam",
    "list_exam_history",
    "list_exams",
    "llm_adapter",
    "load_retest_plan",
    "plan_tasks_for_exam",
    "prompt_messages",
    "recompute_skill_states",
    "require_developer_workspace",
    "require_new_pack",
    "rescore_exam",
    "resolve_pack_id_for_workspace",
    "router",
    "save_answer",
    "select_interview_paper",
    "select_questions_for_exam",
    "start_exam",
    "start_trace",
    "submit_exam",
]
