"""考试中心 API: 状态机 CREATED→ACTIVE→SUBMITTED→TRANSCRIPT_CONFIRMED→FROZEN→SCORING→COMPLETED。

提交原子保存并冻结后返回任务；独立 Worker 逐题评分并持久化，最后原子发布报告、证据、画像和学习任务。
"""
from __future__ import annotations

from app.platform.runtime.product_boundary import require_new_pack
from app.ai.packs import resolve_pack_id_for_workspace

import datetime as dt
import html as _html
import json as _json
import re as _re
import time
from collections import Counter
from collections.abc import Sequence
from copy import deepcopy
from types import SimpleNamespace
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import request_language
from app.platform.runtime.input_contracts import InputModel
from app.api.deps import get_workspace
from app.db import get_session
from app.models import (
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    LearningTask,
    Question,
    Skill,
    SkillState,
    Workspace,
)
from app.domains.bank.practice import bank_list_question_clause, is_bank_practice_snapshot, is_private_library_question, is_shared_public_bank_allowed, visible_question_workspace_clause
from app.domains.assessment.competency import recompute_skill_states
from app.domains.bank.experienced_pack import catalog_questions, is_owned_question, load_catalog
from app.platform.i18n.generation import with_output_language
from app.domains.assessment.exams import (
    CANONICAL_FORMATS, InterviewExamConfig, answer_format, live_paper_origin, localized, select_interview_paper,
)
from app.domains.learning.loop import complete_retest_for_exam
from app.ai.llm.adapter import adapter as llm_adapter
from app.ai.llm.adapter import prompt_messages
from app.domains.learning.planner import plan_tasks_for_exam
from app.domains.assessment.retest_targets import load_retest_plan
from app.domains.bank.selection import select_questions_for_exam
from app.ai.telemetry.tracing import add_span, emit_event, finish_trace, start_trace

router = APIRouter()


class CreateExamReq(BaseModel):
    kind: str = Exam.KIND_DIAGNOSIS
    question_count: int = Field(default=3, ge=1, le=20)
    duration_minutes: int = Field(default=30, ge=1, le=240)
    skill_key: str | None = None
    exclude_question_ids: list[int] = Field(default_factory=list)
    retest_task_id: int | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)
    question_ids: list[int] = Field(default_factory=list, max_length=20)
    project_generation_id: int | None = None
    experienced_bank: bool = False
    interview_agent: InterviewExamConfig | None = None


class SaveAnswerReq(BaseModel):
    order_no: int
    choice_index: int | None = Field(default=None,strict=True,ge=0)
    text_answer: str | None = Field(default=None,max_length=30000)
    structured_answer: dict | None = None
    transcript: str | None = Field(default=None,max_length=30000)
    expected_revision: int | None = Field(default=None,ge=0)


class SubmitExamReq(BaseModel):
    answers: list[SaveAnswerReq] = Field(default_factory=list,max_length=20)


class ShadowReviewReq(InputModel):
    route: Literal["default", "study_strong"] = "default"
    use_cache: bool = False


EXAM_KINDS = {
    Exam.KIND_DIAGNOSIS: {"title": "独立诊断", "desc": "自适应选题, 定位当前能力差距", "default_minutes": 30},
    Exam.KIND_FOCUSED: {"title": "专项考试", "desc": "针对单一能力域的深入验证", "default_minutes": 20},
    Exam.KIND_BANK: {"title": "面经考试", "desc": "用面经题库组卷实战演练", "default_minutes": 45},
    Exam.KIND_PROJECT: {"title": "项目面试", "desc": "围绕项目经历的深挖式问答", "default_minutes": 40},
}
EXAM_HISTORY_PAGE_SIZE = 20


def _is_experienced_practice(exam: Exam) -> bool:
    return exam.kind == 'practice' and any(
        (question.creation_snapshot or {}).get('experienced_bank_practice') is True
        for question in exam.questions
    )


def _is_bank_practice(exam: Exam) -> bool:
    return exam.kind == 'practice' and any(
        is_bank_practice_snapshot(question.creation_snapshot or {}) for question in exam.questions
    )


def _bank_practice_filter():
    snapshot = ExamQuestion.creation_snapshot
    return (Exam.kind == "practice") & Exam.questions.any(
        snapshot.contains({"experienced_bank_practice": True}) | snapshot.contains({"bank_practice": True})
    )


@router.get("/exams")
async def list_exams(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    recent_ids = select(Exam.id).where(Exam.workspace_id == ws.id).order_by(Exam.id.desc()).correlate(None)
    recent_exams = recent_ids.where(Exam.kind != "practice").limit(EXAM_HISTORY_PAGE_SIZE)
    recent_practice = recent_ids.where(_bank_practice_filter()).limit(EXAM_HISTORY_PAGE_SIZE)
    active_diagnosis = recent_ids.where(Exam.kind == Exam.KIND_DIAGNOSIS, Exam.status == Exam.STATUS_ACTIVE).limit(1)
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


def _exam_history_scope(ws: Workspace):
    return Exam.workspace_id == ws.id, or_(Exam.kind != "practice", _bank_practice_filter())


def _exam_history_query(ws: Workspace):
    return select(Exam).where(*_exam_history_scope(ws)).order_by(Exam.id.desc())


def _exam_list_data(history: Sequence[Exam], counts: dict[str, int]) -> dict:
    # Match the locked detail endpoint on read. Loading the list must not change rows.
    now = dt.datetime.now(dt.timezone.utc)

    def summary(e: Exam) -> dict:
        deadline = _exam_deadline(e) if e.status == Exam.STATUS_ACTIVE and e.kind != Exam.KIND_VOICE_MOCK else None
        return {
            "id": e.id,
            "title": e.title,
            "kind": e.kind,
            "experienced_bank_practice": _is_experienced_practice(e),
            "status": Exam.STATUS_EXPIRED if deadline and now >= deadline else e.status,
            "deadline_at": deadline.isoformat() if deadline else None,
            "question_count": len(e.questions),
            "score": e.score,
            "created_at": e.created_at.isoformat(),
            "started_at": e.started_at.isoformat() if e.started_at else None,
            "completed_at": e.completed_at.isoformat() if e.completed_at else None,
            **({"interview_agent": True, "origin_session_id": e.interview_config.get("origin_session_id")}
               if e.interview_config else {}),
        }

    return {
        "kinds": [
            {
                "kind": kind,
                "title": meta["title"],
                "desc": meta["desc"],
                "default_minutes": meta["default_minutes"],
                "history_count": counts.get(kind, 0),
            }
            for kind, meta in EXAM_KINDS.items()
        ],
        "history": [summary(e) for e in history],
    }


@router.post("/exams")
async def create_exam(
    req: CreateExamReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await issue_exam(req, ws, session)


async def issue_exam(
    req,
    ws,
    session,
    *,
    study_practice=None,
    interview_set=None,
    preselected_live_questions: list[Question] | None = None,
):
    require_new_pack(resolve_pack_id_for_workspace(ws))
    config = req.interview_agent
    if config and (
        req.kind != Exam.KIND_BANK or req.question_ids or req.retest_task_id or req.skill_key
        or req.exclude_question_ids or req.project_generation_id is not None or req.experienced_bank
        or study_practice is not None or interview_set is not None
    ):
        raise HTTPException(422, localized("聊天组卷不能与其他选题参数混用。",
                                           "Interview Agent configuration cannot be combined with other selectors."))
    # A report's focused retest is a timed bank assessment, not an adaptive
    # diagnosis. Keep scheduled retests and explicit exclusions on their own selectors.
    focus_skill = None
    if (req.kind == Exam.KIND_FOCUSED and req.skill_key and not req.retest_task_id
            and not req.exclude_question_ids and not req.question_ids and not req.experienced_bank
            and req.project_generation_id is None and study_practice is None and interview_set is None):
        focus_skill = req.skill_key
        config = InterviewExamConfig(mode="test", source="bank", question_types=list(CANONICAL_FORMATS))
    effective_count = (
        sum(config.question_mix.values())
        if config and config.question_mix
        else req.question_count
    )
    effective_duration = (
        config.duration_minutes
        if config and config.duration_minutes is not None
        else req.duration_minutes
    )
    config_snapshot = (
        {**config.model_dump(), "question_count": effective_count, "duration_minutes": effective_duration}
        if config else None
    )
    if focus_skill and config_snapshot is not None:
        config_snapshot["focus_skill_key"] = focus_skill
    if req.experienced_bank and (
        req.kind != Exam.KIND_BANK or not req.question_ids or req.retest_task_id is not None
        or req.project_generation_id is not None or interview_set is not None or study_practice is not None
    ):
        raise HTTPException(422, localized_message("errors.start_a_separate_practice_session_and_select_a_question"))
    if req.kind not in EXAM_KINDS:
        raise HTTPException(status_code=400, detail=f"unknown exam kind '{req.kind}'")
    if req.question_ids and (req.retest_task_id or req.kind != Exam.KIND_BANK):
        raise HTTPException(422, localized_message("errors.specific_questions_are_only_available_for_interview_practice_a"))
    if req.project_generation_id is not None and (not req.question_ids or req.kind != Exam.KIND_BANK or req.retest_task_id):
        raise HTTPException(422, localized_message("errors.select_an_approved_question_from_this_project_batch_for"))

    # CRITICAL: Never hold `workspaces FOR UPDATE` across external LLM calls!
    # Inside `llm_adapter.complete()`, `_record_metric()` / `private_model_billing` open separate DB sessions
    # whose FK checks on `workspaces(id)` acquire `FOR KEY SHARE`, which self-deadlocks against `FOR UPDATE`.
    if config and config.source == "ai_live" and preselected_live_questions is None:
        if req.idempotency_key:
            existing_pre = (await session.execute(select(Exam).where(
                Exam.workspace_id == ws.id, Exam.idempotency_key == req.idempotency_key,
            ))).scalar_one_or_none()
            if existing_pre:
                if (config or existing_pre.interview_config) and existing_pre.interview_config != config_snapshot:
                    raise HTTPException(409, localized("本次重试的组卷设置已改变。", "This retry has different paper settings."))
                return await _exam_detail(session, ws, existing_pre.id)
        if config.origin_session_id is not None:
            from app.domains.study.practice import owned_session
            await owned_session(session, ws.id, config.origin_session_id)
        preselected_live_questions, _ = await select_interview_paper(
            session, ws.id, config, effective_count, persist=False
        )

    # Serialize retries and concurrent creates in the workspace transaction (DB writes only).
    await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    experienced_rows = None
    if req.experienced_bank:
        if not await is_shared_public_bank_allowed(session, ws.id):
            raise HTTPException(404, localized_message("errors.the_selected_question_does_not_exist_in_this_workspace"))
        experienced_rows = (await session.scalars(
            select(Question).where(Question.id.in_(req.question_ids))
        )).all()
        catalog = catalog_questions(load_catalog(), experienced_rows)
        catalog_ids = {entry["id"] for entries in catalog.values() for entry in entries}
        if catalog_ids != set(req.question_ids):
            raise HTTPException(422, localized_message("errors.the_selected_question_is_not_in_the_default_bank"))

    if req.idempotency_key:
        existing = (await session.execute(select(Exam).where(
            Exam.workspace_id == ws.id, Exam.idempotency_key == req.idempotency_key,
        ))).scalar_one_or_none()
        if existing:
            if (config or existing.interview_config) and existing.interview_config != config_snapshot:
                raise HTTPException(409, localized("本次重试的组卷设置已改变。", "This retry has different paper settings."))
            if req.experienced_bank and (
                not _is_experienced_practice(existing)
                or {question.question_id for question in existing.questions} != catalog_ids
            ):
                raise HTTPException(409, localized_message("errors.the_repeated_request_does_not_match_the_existing_practice"))
            await session.commit()
            return await _exam_detail(session, ws, existing.id)
    if config and config.origin_session_id is not None:
        from app.domains.study.practice import owned_session
        await owned_session(session, ws.id, config.origin_session_id)
    skill_key = req.skill_key
    excluded = list(req.exclude_question_ids)
    task = None
    retest_plan = None
    study_topic = None
    if study_practice is not None:
        from app.domains.study.practice import assert_retest_ready, resolve_retest_skill, skill_snapshot, taught_question_ids
        if study_practice.retest_exam_id:
            previous = await _get_own_exam(session, ws, study_practice.retest_exam_id, lock=True)
            _maybe_expire(previous)
            if previous.status not in ('ABORTED', 'EXPIRED'):
                return await _exam_detail(session, ws, previous.id)
            prior = (study_practice.source or {}).get('closed_retests', [])
            study_practice.source = {**study_practice.source, 'closed_retests':
                [*prior, {'exam_id': previous.id, 'status': previous.status}]}
        skill = await resolve_retest_skill(session, study_practice)
        if skill is None:
            raise HTTPException(409, localized_message("errors.link_the_exercise_to_a_skill_domain_before_scheduling"))
        await assert_retest_ready(session, study_practice, skill)
        skill_key = skill.key
        study_topic = study_practice.knowledge_point
        if study_practice.source.get('question_id'):
            excluded.append(study_practice.source['question_id'])
        excluded.extend(await taught_question_ids(session, study_practice))
        attempted = await session.scalars(select(ExamQuestion.question_id).join(Exam).where(Exam.workspace_id == ws.id))
        excluded.extend(attempted)
        study_practice.source = {**study_practice.source,
            'skill_state_before': await skill_snapshot(session, ws.id, skill.id)}
    if req.retest_task_id:
        task = (await session.execute(select(LearningTask).where(
            LearningTask.id == req.retest_task_id, LearningTask.workspace_id == ws.id,
        ))).scalar_one_or_none()
        if task is None:
            raise HTTPException(status_code=404, detail="retest task not found")
        if not task.skill_id:
            raise HTTPException(status_code=409, detail="retest task has no assessed skill")
        if task.kind != "RETEST":
            raise HTTPException(status_code=409, detail="retest_task_id must reference a retest task")
        if task.status == "DONE":
            raise HTTPException(status_code=409, detail="this retest is already scored; open its existing report")
        if task.kind == "RETEST" and task.due_date and task.due_date > dt.date.today():
            raise HTTPException(status_code=409, detail="scheduled retest is not due")
        skill = await session.get(Skill, task.skill_id)
        if skill_key and skill_key != skill.key:
            raise HTTPException(status_code=400, detail="retest must assess the source skill")
        skill_key = skill.key
        attempted = (await session.execute(select(ExamQuestion.question_id).join(Exam).where(Exam.workspace_id == ws.id))).scalars().all()
        excluded.extend(attempted)
        retest_plan = await load_retest_plan(session, ws, task)
    selected = None
    experienced_practice = False
    private_practice = False
    if req.question_ids:
        rows = experienced_rows
        if rows is None:
            rows = (await session.scalars(select(Question).where(
                Question.id.in_(req.question_ids),
                visible_question_workspace_clause(ws.id),
            ))).all()
        by_id = {q.id: q for q in rows}
        if set(by_id) != set(req.question_ids):
            raise HTTPException(404, localized_message("errors.the_selected_question_does_not_exist_in_this_workspace"))
        experienced_ids = {q.id for q in rows if is_owned_question(q)}
        experienced_practice = req.experienced_bank or bool(experienced_ids)
        if not req.experienced_bank and experienced_practice and (
            experienced_ids != set(by_id) or req.project_generation_id is not None or interview_set or study_practice
        ):
            raise HTTPException(422, localized_message("errors.start_a_separate_practice_session_for_the_default_bank"))
        private_practice = (
            not experienced_practice and len(req.question_ids) == req.question_count == 1
            and req.project_generation_id is None and interview_set is None and study_practice is None
            and is_private_library_question(rows[0], ws.id)
        )
        selected, seen = [], set()
        for qid in req.question_ids:
            q = by_id[qid]
            if (q.generation_meta or {}).get('assessment_use') == 'PRACTICE_ONLY' and (
                not (experienced_practice or private_practice)
                and (not interview_set or q.generation_meta.get('interview_set_id') != interview_set['id'])
            ):
                raise HTTPException(409, localized_message("errors.this_practice_question_has_already_been_seen_and_cannot"))
            if q.qtype not in ("open", "mcq", "single_choice", "multi_choice", "fill_blank", "spot_bug", "code") or (skill_key and (not q.skill or q.skill.key != skill_key)):
                raise HTTPException(422, localized_message("errors.the_selected_question_does_not_match_the_skill_or"))
            root, visited = q, set()
            while root.canonical_question_id and root.id not in visited:
                visited.add(root.id)
                root = await session.get(Question, root.canonical_question_id)
                if not root or root.workspace_id not in (None, ws.id):
                    raise HTTPException(409, localized_message("errors.the_question_s_source_record_is_unavailable"))
            if qid in excluded or root.id in excluded:
                raise HTTPException(422, localized_message("errors.the_selected_question_was_excluded_from_this_exercise"))
            if root.id not in seen:
                selected.append(q)
                seen.add(root.id)
    source_project = None
    bank_ids: set[int] = set()
    if preselected_live_questions is not None:
        # Generated rows are transient until this flush. Capture bank membership first,
        # even when a reused bank item was originally created by a previous AI run.
        bank_ids = {q.id for q in preselected_live_questions if q.id is not None}
        bank_rows = {}
        if bank_ids:
            bank_rows = {q.id: q for q in (await session.scalars(
                select(Question).where(Question.id.in_(bank_ids), bank_list_question_clause(ws.id))
            )).all()}
            if set(bank_rows) != bank_ids:
                raise HTTPException(409, localized_message("errors.the_question_s_source_record_is_unavailable"))
        attached: list[Question] = []
        for q in preselected_live_questions:
            if q.id is not None:
                q = bank_rows[q.id]
            if q.skill_id is not None and q.skill is None:
                q.skill = await session.get(Skill, q.skill_id)
            elif q.skill is not None and q.skill not in session:
                q.skill = await session.merge(q.skill, load=True)
            session.add(q)
            attached.append(q)
        await session.flush()
        selected = attached
    elif config:
        selected, source_project = await select_interview_paper(
            session, ws.id, config, effective_count, focus_skill_key=focus_skill,
        )
    bank_practice = experienced_practice or private_practice or bool(config and config.mode == "practice")
    meta = EXAM_KINDS[req.kind]

    exam = Exam(
        workspace_id=ws.id,
        title=("题库练习" if bank_practice
               else interview_set['title'] if interview_set else meta["title"]),
        kind='practice' if bank_practice else req.kind,
        status=Exam.STATUS_ACTIVE,
        duration_minutes=effective_duration or meta["default_minutes"],
        started_at=dt.datetime.now(dt.timezone.utc),
        retest_task_id=req.retest_task_id,
        idempotency_key=req.idempotency_key,
        interview_config=config_snapshot,
    )
    if config:
        topic_suffix = f" · {config.topic.strip()}" if config.topic.strip() else ""
        live_suffix = ""
        if config.source == "ai_live":
            name, origin_detail = live_paper_origin(len(selected) - len(bank_ids), len(bank_ids))
            live_suffix = f" ({name})"
        base_title = localized("模拟考试", "Mock exam") if config.mode == "test" else localized("限时练习", "Timed practice")
        if focus_skill:
            base_title = localized("定向微复测", "Focused retest")
            topic_suffix = f" · {selected[0].skill.name}"
        exam.title = f"{base_title}{live_suffix}{topic_suffix}"[:200]
    session.add(exam)
    await session.flush()

    # 选题 + trace
    t0 = time.perf_counter()
    trace_title = f"创建练习: {exam.title}" if bank_practice else f"创建考试: {meta['title']}"
    trace = await start_trace(session, ws.id, "exam_creation", trace_title, short_code=f"TR-E{exam.id}")
    if selected is not None:
        questions, reason = selected, "用户选择已入库题目进行真实作答练习；同源变体只计一道独立题，阅读答案不构成能力证明。"
    else:
        questions, reason = await select_questions_for_exam(session, ws.id, exam, req.question_count,
                                                          skill_key=skill_key, exclude_question_ids=excluded,
                                                          retest_plan=retest_plan,
                                                          exclude_exposed=bool(task or study_practice),
                                                          study_topic=(study_practice.source.get('retest_topic') or study_topic)
                                                          if study_practice else study_topic)
    if not questions:
        await session.rollback()
        raise HTTPException(status_code=409, detail=localized_message("errors.this_skill_domain_has_no_unused_question_add_questions"))
    from app.domains.project.assessment_freeze import freeze_assessment
    exam.project_assessment = await freeze_assessment(session, ws.id, questions, req.project_generation_id)
    from app.models import JobStandard, JobStandardTarget
    from app.domains.assessment.versions import digest, question_snapshot
    standard_role = 'AI Agent 应用开发工程师'
    standard=await session.scalar(select(JobStandard).where(
        JobStandard.role == standard_role, JobStandard.is_seed.is_(True))
        .order_by(JobStandard.id.desc()).limit(1))
    if standard:
        targets=(await session.scalars(select(JobStandardTarget).where(
            JobStandardTarget.standard_id == standard.id).order_by(JobStandardTarget.skill_id, JobStandardTarget.id))).all()
        standard_snapshot={
            'id':standard.id,'role':standard.role,'level':standard.level,'version':str(standard.version),
            'status':'CONFIGURED' if targets else 'INCOMPLETE',
            'is_seed':standard.is_seed,'calibration_status':'SEED_ASSUMPTION',
            'scope_note':'冻结的岗位目标是种子假设，尚未人工校准，不能据此证明达到招聘要求。',
            'targets':[{'skill_id':target.skill_id,'skill_key':target.skill.key,
                'skill_name':target.skill.name,'target_level':target.target_level,
                'weight_pct':target.weight_pct} for target in targets],
        }
    else:
        standard_snapshot={'id':None,'role':standard_role,'level':None,'version':None,
            'status':'NOT_CONFIGURED','calibration_status':'UNCALIBRATED','targets':[],
            'scope_note':'未配置岗位目标标准；本次评分仅记录作答表现，不能判断是否达到岗位要求。'}
    snapshots = [
        question_snapshot(q, standard_snapshot, private_library_practice=(
            is_private_library_question(q, ws.id) if config else private_practice
        ))
        for q in questions
    ]
    if bank_practice:
        reason = "来自默认题库，练习评分不更新能力画像。" if experienced_practice else "私有题库单题练习，评分不更新能力画像。"
        marker = 'experienced_bank_practice' if experienced_practice else 'bank_practice'
        for snapshot in snapshots:
            snapshot.update({marker: True, 'assessment_mode': 'PRACTICE'})
            snapshot['question_version'] = digest({k: v for k, v in snapshot.items() if k != 'question_version'})
    if interview_set:
        reason = f"来自「{interview_set['project_name']}」的独立套题；仅用于项目面试练习。"
        for snapshot, question in zip(snapshots, questions):
            snapshot['interview_set'] = question.generation_meta
            snapshot.pop('question_version', None)
            snapshot['question_version'] = digest(snapshot)
    if study_practice is not None:
        from app.domains.study.practice import card_event_through
        study_practice.retest_exam_id = exam.id
        snapshots[0].update(study_practice_id=study_practice.id, study_session_id=study_practice.session_id,
                            study_knowledge_point=study_topic,
                            study_card_event_through=await card_event_through(session, study_practice))
        reason += f" 核对「{study_topic}」相关的新情境，画像只使用独立作答的有效评价。"
    if task and retest_plan:
        covered = retest_plan.freeze(snapshots)
        scope = ("本次出卷已冻结原失分评分项的审核映射；结果仅验证这次作答。" if covered
                 else "本次可以练习同能力域新题，原失分评分项缺少审核映射，待验证。")
        task.content = {**(task.content or {}), "source_criterion_covered": covered, "assessment_scope": scope}
        reason += " " + scope
    if config:
        if config.source == "ai_live":
            reason = origin_detail + (
                localized("。练习评分仅用于回顾。", ". Practice scores are for review.")
                if bank_practice else localized("。独立作答结果用于评估能力。", ". Independent answers inform skill estimates.")
            )
        else:
            reason = (localized("练习评分仅用于回顾。", "Practice scores are for review.")
                      if bank_practice else localized("按所选条件从未曝光题目中组卷。",
                                                      "The paper uses unseen questions that match your settings."))
        for question, snapshot in zip(questions, snapshots, strict=True):
            snapshot["answer_format"] = answer_format(question)
            snapshot["ai_live"] = config.source == "ai_live" and question.id not in bank_ids
            if config.interview_set_id:
                snapshot["interview_reference"] = {
                    "set_id": config.interview_set_id,
                    "project_name": source_project,
                    "source_item_id": (question.generation_meta or {}).get("source_item_id"),
                }
            snapshot["question_version"] = digest({key: value for key, value in snapshot.items()
                                                   if key != "question_version"})
        if any(q.skill_id is None for q in questions) and not bank_practice:
            reason += localized("未归属能力域的题目保留得分，不计入单项能力。",
                                "Unassigned questions count toward the paper but not a specific skill.")
    add_span(session, trace, "select_questions", int((time.perf_counter() - t0) * 1000), detail={"count": len(questions), "reason": reason})
    await finish_trace(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
    exam.selection_reason = reason
    for i, (q, snapshot) in enumerate(zip(questions, snapshots), start=1):
        session.add(ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=i,
            creation_snapshot=snapshot))
    await emit_event(session, ws.id, "exam.created", {"exam_id": exam.id, "kind": exam.kind}, "exam", exam.id)
    if config:
        exam.started_at = dt.datetime.now(dt.timezone.utc)
    await session.commit()

    return await _exam_detail(session, ws, exam.id)


@router.get("/exams/{exam_id}")
async def get_exam(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await _exam_detail(session, ws, exam_id)


@router.post("/exams/{exam_id}/answers")
async def save_answer(
    exam_id: int,
    req: SaveAnswerReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    exam = await _get_own_exam(session, ws, exam_id, lock=True)
    if exam.status != Exam.STATUS_ACTIVE:
        raise HTTPException(status_code=409, detail=f"exam status is {exam.status}, cannot save answers")
    eq = next((q for q in exam.questions if q.order_no == req.order_no), None)
    if eq is None:
        raise HTTPException(status_code=404, detail="question not found in exam")

    if _maybe_expire(exam):
        await session.commit()
        raise HTTPException(409,localized_message("errors.the_exam_has_timed_out_your_saved_answers_are"))
    from app.domains.assessment.versions import save_revision
    answer=await save_revision(session,eq,req)
    await session.commit()
    return {"ok": True,"revision":answer.revision,"saved_at":dt.datetime.now(dt.timezone.utc).isoformat()}



def _exam_deadline(exam: Exam) -> dt.datetime | None:
    if exam.started_at is None or not exam.duration_minutes:
        return None
    return exam.started_at + dt.timedelta(minutes=exam.duration_minutes + (0 if exam.interview_config else 2))


def _maybe_expire(exam: Exam) -> bool:
    """Expire an active paper using its persisted deadline."""
    deadline = _exam_deadline(exam)
    if exam.status == Exam.STATUS_ACTIVE and deadline and dt.datetime.now(dt.timezone.utc) >= deadline:
        exam.status = Exam.STATUS_EXPIRED
        return True
    return False


def _assessment_question(eq: ExamQuestion):
    """Frozen assessment material, with a legacy fallback for old records."""
    q, snap = eq.question, eq.frozen_snapshot or getattr(eq, 'creation_snapshot', None) or {}
    skill = q.skill
    rubric = deepcopy(snap.get("rubric", q.rubric) or {})
    gen_meta = q.generation_meta or {}
    return SimpleNamespace(
        id=snap.get("question_id", q.id),
        short_code=snap.get("short_code", q.short_code),
        canonical_question_id=snap.get("canonical_question_id", q.canonical_question_id or q.id),
        title=snap.get("title", q.title),
        qtype=snap.get("qtype", q.qtype),
        options=snap.get("options", q.options),
        rubric=rubric,
        answer_format=snap.get("answer_format"),
        code_snippet=snap.get("code_snippet") or gen_meta.get("code_snippet"),
        code_language=snap.get("code_language") or gen_meta.get("code_language"),
        starter_code=snap.get("starter_code") or gen_meta.get("starter_code"),
        blanks_count=len(rubric.get("blanks") or []) if snap.get("qtype", q.qtype) == "fill_blank" else 0,
        ai_live=bool(snap.get("ai_live", gen_meta.get("source") == "ai_live")),
        answer_html=snap.get("answer_html", q.answer_html),
        skill_id=snap.get("skill_id", q.skill_id),
        skill=SimpleNamespace(
            key=snap.get("skill_key", skill.key if skill else None) or "",
            name=snap.get("skill_name", skill.name if skill else None) or localized("未归属能力域", "No skill assigned"),
        ),
        difficulty=snap.get("difficulty", q.difficulty),
    )


def _submitted_answer(eq: ExamQuestion) -> dict:
    a = eq.answer
    return (eq.frozen_snapshot or {}).get("submitted_answer") or {
        "choice_index": a.choice_index if a else None,
        "text_answer": a.text_answer if a else None,
        "structured_answer": a.structured_answer if a else None,
        "transcript": a.transcript if a else None,
    }


def _answer_excerpt(submitted: dict) -> str:
    sa = submitted.get("structured_answer")
    if isinstance(sa, dict):
        if "choice_indices" in sa:
            picks = sa.get("choice_indices") or []
            return f"多选选项 {picks}" if picks else "未作答"
        if "blanks" in sa:
            vals = [str(v).strip() for v in (sa.get("blanks") or [])]
            return " | ".join(vals) if any(vals) else "未作答"
        if "choice_index" in sa or "reason" in sa:
            parts = []
            if sa.get("choice_index") is not None:
                parts.append(f"选项 {sa['choice_index']}")
            if (sa.get("reason") or "").strip():
                parts.append(str(sa["reason"]).strip())
            return " — ".join(parts) if parts else "未作答"
    if (submitted.get("text_answer") or "").strip():
        return str(submitted["text_answer"])
    if submitted.get("choice_index") is not None:
        return f"选项 {submitted['choice_index']}"
    return "未作答"


async def _finalize_exam(session: AsyncSession, ws: Workspace, exam: Exam, trace, t0: float) -> None:
    """全部题评分成功后的收尾: COMPLETED + 报告小结 + 证据 + 重算能力 + 学习任务。"""
    if exam.kind == Exam.KIND_VOICE_MOCK:
        raise ValueError('语音练习不能发布正式评分证据')
    exam.status = Exam.STATUS_COMPLETED
    exam.completed_at = dt.datetime.now(dt.timezone.utc)
    exam.summary = {
        "verdicts": [
            {"order_no": eq.order_no, "title": _assessment_question(eq).title[:40], "verdict": eq.answer.verdict if eq.answer else "WRONG"}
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

    if exam.questions and all((eq.frozen_snapshot or {}).get('interview_set') for eq in exam.questions):
        exam.summary = {**exam.summary, "observations": [], "learning_tasks": []}
        from app.domains.learning.task_memory import sync_exam_completion_memory
        await sync_exam_completion_memory(session, ws.id)
        await finish_trace(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
        await emit_event(session, ws.id, "exam.completed", {"exam_id": exam.id, "score": exam.score}, "exam", exam.id)
        return

    from app.domains.learning.task_memory import sync_exam_completion_memory
    await sync_exam_completion_memory(session, ws.id)

    # 6) 写证据(完成后才有资格作为能力证据)
    evidence_t0 = time.perf_counter()
    observations = []
    for eq in exam.questions:
        q = _assessment_question(eq)
        answer = eq.answer
        submitted = _submitted_answer(eq)
        fb = (answer.feedback if answer else None) or {}
        def normalize(values):
            return [str(p.get("title", "") if isinstance(p, dict) else p) for p in values]
        missed = normalize(fb.get("missed_points") or [])
        hits = normalize(fb.get("hit_points") or [])
        criteria = [{"criterion_id": str(i), "title": title,
                     "status": "missing" if title in missed else ("hit" if title in hits else "unassessed")}
                    for i, title in enumerate(normalize((q.rubric or {}).get("points") or []), 1)]
        if fb.get('criterion_scores'):
            names={c['criterion_id']:c['title'] for c in (q.rubric or {}).get('criteria',[])}
            criteria=[{**row,'title':names.get(row['criterion_id'],row.get('title',row['criterion_id'])),
                'status':'hit' if row['score']>=3 else 'missing'} for row in fb['criterion_scores']]
        meta = {
            "assessed": True, "exam_id": exam.id, "exam_question_id": eq.id,
            "question_id": q.id, "canonical_question_id": ((eq.frozen_snapshot or {}).get('independence') or {}).get(
                'canonical_question_id', q.canonical_question_id),
            "score": answer.points, "max_points": answer.max_points, "judge_version": answer.judge_version,
            "qtype": q.qtype,
            "ai_live": q.ai_live,
            "blank_answer": _answer_excerpt(submitted) == "未作答",
            "criteria": criteria,
            "missed_criteria": missed,
            "answer_excerpt": _answer_excerpt(submitted)[:1000],
            "reasoning": fb.get("judge_reasoning") or fb.get("advice"),
            "answer_revision_id":(eq.frozen_snapshot or {}).get('answer_revision_id'),
            "question_version":(eq.frozen_snapshot or {}).get('question_version'),
            "rubric_version":(q.rubric or {}).get('rubric_version','legacy-unversioned'),
            "scoring_run_id":getattr(exam,'active_scoring_run_id',None),
            "calibration_status":fb.get('calibration_status','LEGACY_UNCALIBRATED'),
            "validation_status":fb.get('validation_status','LEGACY_NOT_REVALIDATED'),
            "critical_errors":fb.get('critical_errors',[]),
            "assessment_mode":(eq.frozen_snapshot or {}).get('assessment_mode','OFFICIAL'),
            "independent":((eq.frozen_snapshot or {}).get('independence') or {}).get('eligible_for_independent_verification'),
            "assistance":(eq.frozen_snapshot or {}).get('assistance') or {},
        }
        verdict = answer.verdict if answer else "WRONG"
        support = {"CORRECT": 0.6, "PARTIAL": 0.15, "WRONG": -0.4}.get(verdict, 0.0)
        grade = "VERIFIED" if verdict == "CORRECT" else ("MEDIUM" if verdict == "PARTIAL" else "LOW")
        if answer.judge_version in ('judge-v2', 'rule-v2', 'rule-semantic-v2') and fb.get('validation_status') == 'VALID' \
                and fb.get('calibration_status') not in ('CALIBRATED', 'HUMAN_CALIBRATED'):
            # Structural validation and a high answer score do not establish
            # calibrated reliability. Retain the scored observation for the
            # independent-question coverage heuristic without a trust label.
            grade, support = 'OBSERVED_UNCALIBRATED', 0.0
            meta['evidence_interpretation'] = '本次作答观察；评分尚未校准，不表示能力已验证或招聘判断可靠。'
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
    add_span(session, trace, "write_evidence", int((time.perf_counter() - evidence_t0) * 1000), detail={"evidence": len(exam.questions)})

    # 7) 重算能力 + 生成学习任务
    plan_t0 = time.perf_counter()
    await recompute_skill_states(session, ws.id)
    tasks = await plan_tasks_for_exam(session, ws.id, exam)
    await complete_retest_for_exam(session, exam)
    exam.summary = {**exam.summary, "observations": observations,
                    "learning_tasks": [{"id": task.id, "title": task.title, "source_criterion": task.source_criterion,
                                        "source_exam_question_id":task.source_exam_question_id,
                                        "criterion_id":(task.content or {}).get('observation',{}).get('criterion_id')}
                                       for task in tasks]}
    add_span(session, trace, "recompute_and_plan", int((time.perf_counter() - plan_t0) * 1000), detail={"tasks": len(tasks)})

    await finish_trace(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
    await emit_event(session, ws.id, "exam.completed", {"exam_id": exam.id, "score": exam.score}, "exam", exam.id)


@router.post("/exams/{exam_id}/submit", status_code=202)
async def submit_exam(
    exam_id: int, ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session), req: SubmitExamReq | None = None,
):
    """Atomically save the last edits and freeze; independent Worker grades later."""
    from app.domains.assessment import jobs
    from app.domains.assessment.versions import save_revision
    exam=await _get_own_exam(session,ws,exam_id,lock=True)
    if exam.kind == Exam.KIND_VOICE_MOCK:
        raise HTTPException(409, '语音练习不能通过正式考试入口评分，请核对并保存练习记录。')
    if exam.status=='COMPLETED':
        await session.commit()
        return await _exam_report(session,ws,exam.id)
    if exam.active_scoring_run_id:
        from app.models import ScoringRun
        run=await session.get(ScoringRun,exam.active_scoring_run_id)
        await session.commit()
        return jobs.ack(run)
    if _maybe_expire(exam):
        await session.commit()
        raise HTTPException(409,localized_message("errors.the_exam_time_limit_was_reached_saved_answers_have"))
    if exam.status not in ('ACTIVE','SUBMITTED','SCORING_FAILED'):
        raise HTTPException(409,localized_message("errors.the_exam_is_locked_answers_cannot_be_resubmitted"))
    if req and req.answers:
        if exam.status!='ACTIVE':raise HTTPException(409,localized_message("errors.this_answer_is_locked_and_cannot_be_edited"))
        by_order={eq.order_no:eq for eq in exam.questions}
        if len({a.order_no for a in req.answers})!=len(req.answers):
            raise HTTPException(422,localized_message("errors.the_submitted_batch_contains_duplicate_question_numbers"))
        for item in req.answers:
            if item.order_no not in by_order:raise HTTPException(404,localized_message("errors.the_question_number_does_not_belong_to_this_exam"))
            await save_revision(session,by_order[item.order_no],item)
    run=await jobs.enqueue(session,ws,exam,mode='PRACTICE' if _is_bank_practice(exam) else 'OFFICIAL')
    await session.commit()
    from app.domains.assessment.local_runner import schedule_ephemeral_local_grading

    schedule_ephemeral_local_grading(run.id, run.meta)
    return jobs.ack(run)


@router.post("/exams/{exam_id}/abort")
async def abort_exam(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """放弃考试: CREATED/ACTIVE/SUBMITTED → ABORTED(不可恢复)。"""
    exam = await _get_own_exam(session, ws, exam_id, lock=True)
    if exam.active_scoring_run_id and exam.status in ('SCORING','SCORING_RETRY_WAIT','SCORING_FAILED','NEEDS_REVIEW'):
        from app.domains.assessment.jobs import cancel
        await cancel(session,ws,exam)
        await session.commit()
        return {'id':exam.id,'status':exam.status}
    if exam.status not in (Exam.STATUS_CREATED, Exam.STATUS_ACTIVE, Exam.STATUS_SUBMITTED):
        raise HTTPException(status_code=409, detail=f"exam status is {exam.status}, cannot abort")
    exam.status = Exam.STATUS_ABORTED
    t0 = time.perf_counter()
    trace = await start_trace(session, ws.id, "exam_abort", f"放弃考试: {exam.title}", trigger="user", trigger_ref=f"exam:{exam.id}")
    add_span(session, trace, "abort", 5, detail={"status": "ABORTED"})
    await finish_trace(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
    await emit_event(session, ws.id, "exam.aborted", {"exam_id": exam.id}, "exam", exam.id)
    await session.commit()
    return {"id": exam.id, "status": Exam.STATUS_ABORTED}


@router.post("/exams/{exam_id}/rescore", status_code=202)
async def rescore_exam(
    exam_id: int, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session),
):
    """Retry only failed frozen inputs; completed historical grades are immutable."""
    from app.domains.assessment import jobs
    exam=await _get_own_exam(session,ws,exam_id,lock=True)
    if exam.status=='COMPLETED':
        await session.commit()
        return await _exam_report(session,ws,exam.id)
    if exam.status not in ('SCORING_FAILED','NEEDS_REVIEW','SCORING','SCORING_RETRY_WAIT'):
        raise HTTPException(409,localized_message("errors.there_is_no_scoring_job_to_resume_in_this"))
    try:run=await jobs.resume(session,ws,exam)
    except ValueError as exc:raise HTTPException(409,str(exc)) from None
    await session.commit()
    from app.domains.assessment.local_runner import schedule_ephemeral_local_grading

    schedule_ephemeral_local_grading(run.id, run.meta)
    return jobs.ack(run)


@router.get("/exams/{exam_id}/report")
async def exam_report(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await _exam_report(session, ws, exam_id)


@router.post("/exams/{exam_id}/shadow-review")
async def create_shadow_review(
    exam_id: int,
    body: ShadowReviewReq | None = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Run a read-only shadow evaluation without altering official exam scores or competency evidence."""
    from app.ai.eval.rubric_contract import AssessmentJudgeError
    from app.domains.assessment.grading.shadow_service import run_shadow_exam_review

    req = body or ShadowReviewReq()
    lang = request_language()
    try:
        result = await run_shadow_exam_review(
            session,
            ws,
            exam_id,
            route=req.route,
            language=lang,
            use_cache=req.use_cache,
        )
        await session.commit()
        return result
    except LookupError:
        raise HTTPException(status_code=404, detail="exam not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except AssessmentJudgeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/exams/{exam_id}/shadow-reviews")
async def get_shadow_reviews(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Return read-only shadow review history persisted for an exam."""
    from app.domains.assessment.grading.shadow_service import list_shadow_reviews

    try:
        return await list_shadow_reviews(session, ws, exam_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="exam not found") from None


async def _get_own_exam(session: AsyncSession, ws: Workspace, exam_id: int, *, lock: bool = False) -> Exam:
    if lock:
        await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    query = select(Exam).where(Exam.id == exam_id, Exam.workspace_id == ws.id)
    if lock:
        query = query.with_for_update(of=Exam).execution_options(populate_existing=True)
    exam = (
        await session.execute(query)
    ).scalar_one_or_none()
    if exam is None:
        raise HTTPException(status_code=404, detail="exam not found")
    return exam


def _delivered_source(exam: Exam, items=None) -> str | None:
    source = (exam.interview_config or {}).get("source")
    questions = exam.questions if items is None else items
    if source == "ai_live" and questions and all(
        (eq.frozen_snapshot or eq.creation_snapshot or {}).get("ai_live") is False for eq in questions
    ):
        return "bank"
    return source


async def _exam_detail(session: AsyncSession, ws: Workspace, exam_id: int) -> dict:
    # Expiration mutates state: serialize with submit, then refresh any stale
    # ACTIVE identity-map value before deciding whether the exam is overdue.
    exam = await _get_own_exam(session, ws, exam_id, lock=True)
    if _maybe_expire(exam):
        await session.commit()  # 懒惰置为 EXPIRED, 让考试中心如实显示
    deadline = _exam_deadline(exam)
    return {
        "id": exam.id,
        "title": exam.title,
        "kind": exam.kind,
        "experienced_bank_practice": _is_experienced_practice(exam),
        "status": exam.status,
        "duration_minutes": exam.duration_minutes,
        "selection_reason": exam.selection_reason,
        "interview_set_id": next(((eq.creation_snapshot or {}).get('interview_set', {}).get('interview_set_id')
                                  for eq in exam.questions if (eq.creation_snapshot or {}).get('interview_set')), None),
        "started_at": exam.started_at.isoformat() if exam.started_at else None,
        "deadline_at": deadline.isoformat() if deadline else None,
        "server_now": dt.datetime.now(dt.timezone.utc).isoformat(),
        "origin_session_id": (exam.interview_config or {}).get("origin_session_id"),
        "interview_agent": bool(exam.interview_config),
        "source": _delivered_source(exam),
        "questions": [
            {
                "order_no": eq.order_no,
                "short_code": q.short_code,
                "title": q.title,
                "qtype": q.qtype,
                "answer_format": q.answer_format,
                "options": q.options,
                "code_snippet": q.code_snippet,
                "code_language": q.code_language,
                "starter_code": q.starter_code,
                "blanks_count": q.blanks_count,
                "ai_live": q.ai_live,
                "difficulty": q.difficulty,
                "skill": q.skill.name if q.skill else None,
                "rubric_visible": False,  # 答题中不暴露 rubric
                "answer": (
                    {
                        "choice_index": eq.answer.choice_index,
                        "text_answer": eq.answer.text_answer,
                        "structured_answer": eq.answer.structured_answer,
                        "transcript": eq.answer.transcript,
                        "revision": eq.answer.revision,
                    }
                    if eq.answer
                    else None
                ),
            }
            for eq in exam.questions
            for q in [_assessment_question(eq)]
        ],
    }


def _strip_html(text: str | None, limit: int = 800) -> str:
    if not text:
        return ""
    plain = _html.unescape(_re.sub(r"<[^>]+>", " ", text))
    plain = _re.sub(r"\s+", " ", plain).strip()
    return plain[:limit] + ("…" if len(plain) > limit else "")


def _skill_breakdown(eqs: list[ExamQuestion]) -> list[dict]:
    """按能力域聚合本次考试各题得分, 薄弱的排前面。"""
    groups: dict[str, dict] = {}
    for eq in eqs:
        q = _assessment_question(eq)
        key = q.skill.key if q.skill else "general"
        name = q.skill.name if q.skill else "综合"
        a = eq.answer
        pts = a.points if a is not None and a.points is not None else 0.0
        mp = (q.rubric or {}).get("max_points", 5.0)
        g = groups.setdefault(key, {
            "skill_key": key, "skill_name": name, "q_count": 0,
            "earned": 0.0, "max": 0.0, "scoring_complete": True,
            "verdicts": {"CORRECT": 0, "PARTIAL": 0, "WRONG": 0},
            "order_nos": [],
        })
        g["q_count"] += 1
        g["earned"] += pts
        if a is None or a.points is None:
            g["scoring_complete"] = False
        g["max"] += mp
        if a is not None and a.verdict in g["verdicts"]:
            g["verdicts"][a.verdict] += 1
        g["order_nos"].append(eq.order_no)
    out = []
    for g in groups.values():
        g["earned"] = round(g["earned"], 1) if g["scoring_complete"] else None
        g["max"] = round(g["max"], 1)
        g["ratio"] = (round(g["earned"] / g["max"], 2) if g["max"] else 0.0) if g["scoring_complete"] else None
        out.append(g)
    out.sort(key=lambda x: x["ratio"] if x["ratio"] is not None else -1)
    return out


def _overall_diagnosis(breakdown: list[dict], exam: Exam, states_map: dict[str, SkillState]) -> dict:
    """确定性诊断结论(无 LLM 也成立): 覆盖域/强项/薄弱/优先行动。"""
    assessed = [g for g in breakdown if g["ratio"] is not None and g.get("skill_key")]
    strong = [g for g in assessed if g["ratio"] >= 0.8]
    mid = [g for g in assessed if 0.6 <= g["ratio"] < 0.8]
    weak = [g for g in assessed if g["ratio"] < 0.6]
    weakest = weak[0] if weak else (mid[0] if mid else (assessed[0] if assessed else None))

    parts: list[str] = []
    if assessed:
        parts.append(f"本次诊断覆盖了 {len(assessed)} 个能力域：{'、'.join(g['skill_name'] for g in assessed)}。")
    if any(not g.get("skill_key") for g in breakdown):
        parts.append("未归属能力域的题目只保留得分，不据此判断单项能力。")
    if strong:
        parts.append(f"本次题目中，{'、'.join(g['skill_name'] for g in strong)} 得分率较高。")
    if mid:
        parts.append(f"本次题目中，{'、'.join(g['skill_name'] for g in mid)} 仍有缺失评分项。")
    if weak:
        parts.append(f"本次题目中，{'、'.join(g['skill_name'] for g in weak)} 得分率较低，需针对缺失评分项练习。")
    else:
        parts.append("这些结果仅描述本次作答；整体能力需要多道独立题目的有效证据。")
    if any(not states_map.get(g["skill_key"]) or states_map[g["skill_key"]].estimated_level is None for g in assessed):
        parts.append("独立证据不足，暂不能判断整体能力水平。")

    priority: dict | None = None
    if weakest is not None:
        st = states_map.get(weakest["skill_key"])
        cur = st.estimated_level if st else None
        status = st.status if st else "UNKNOWN"
        priority = {
            "skill_key": weakest["skill_key"],
            "skill_name": weakest["skill_name"],
            "ratio": weakest["ratio"],
            "current_level": cur,
            "status": status,
            "advice": (
                (f"优先补「{weakest['skill_name']}」：" if weakest['ratio'] < 1 else
                 f"继续验证「{weakest['skill_name']}」：本次没有记录缺失评分项。")
                + f"本次得分率 {int(weakest['ratio'] * 100)}%，"
                + (f"当前能力估计为 {cur:.1f}/5。" if cur is not None else "整体能力仍未知；当前观察已记录，需更多独立题目验证。")
                + (" 已关联本次缺失评分项的学习任务。" if (exam.summary or {}).get("learning_tasks") else "")
            ),
        }

    return {
        "conclusion": "".join(parts),
        "strong": [g["skill_name"] for g in strong],
        "mid": [g["skill_name"] for g in mid],
        "weak": [g["skill_name"] for g in weak],
        "priority": priority,
    }


async def _states_map(session: AsyncSession, ws: Workspace, breakdown: list[dict]) -> dict[str, SkillState]:
    keys = [g["skill_key"] for g in breakdown]
    if not keys:
        return {}
    rows = (
        await session.execute(
            select(SkillState).where(SkillState.workspace_id == ws.id)
        )
    ).scalars().all()
    return {r.skill.key: r for r in rows if r.skill and r.skill.key in keys}


DEEP_DIAG_SYSTEM = """你是资深的 AI 工程师面试官兼职业教练。基于一场考试的全部题目、考生作答、评分结果与能力域统计，输出一份详细的诊断报告。
要求：
1. conclusion：2-4 句通俗、直接的总体诊断——先说整体表现，再点出最重要的差距，最后给一句方向性建议。不要空话。
2. strengths/weaknesses：按能力域归纳，每条给出具体理由（引用题目行为/作答内容），不笼统。weaknesses 里给出 gap（离能稳定回答还差什么）。
3. actions：3-5 条可执行的行动建议（学什么、练什么、怎么验证），按优先级排序，具体到可操作。
4. per_question：必须为每一道题各生成一个条目（键=题号数字字符串，如 "1"、"2"），不得省略任何一题，不得出现占位键/注释键。每条给出 why（为什么得这个分——结合作答内容说清楚差在哪）与 how（回答或改进的正确姿势，教学式展开，120-200 字）。
5. 只依据给出的材料，不编造未给出的信息。
输出 JSON，结构：
{"conclusion": str, "strengths": [{"skill": str, "why": str}], "weaknesses": [{"skill": str, "why": str, "gap": str}], "actions": [{"title": str, "detail": str}], "per_question": {"<order_no>": {"why": str, "how": str}}}"""

DEEP_DIAG_FIX = """你是资深的 AI 工程师面试官。基于材料为指定题目逐题输出剖析。
只输出一个 JSON 对象，结构：
{"per_question": {"<order_no>": {"why": str, "how": str}}}
要求：键必须是题号数字字符串（如 "2"）；每道指定题目都必须有条目，不得省略；why=为什么得这个分（结合作答内容，120-200 字），how=正确姿势/如何改进（教学式，120-200 字）；禁止占位键、注释键或任何额外键。"""


def _norm_pq_key(k) -> str | None:
    s = str(k).strip().upper()
    if s.startswith("Q"):
        s = s[1:].strip()
    return s if s.isdigit() else None


def _sanitize_pq(pq, expect: set[str]) -> dict[str, dict[str, str]]:
    """只保留指定题号及包含非空 why 和 how 的讲解。"""
    if not isinstance(pq, dict):
        return {}
    out = {}
    for k, v in pq.items():
        nk = _norm_pq_key(k)
        if nk not in expect or not isinstance(v, dict):
            continue
        why, how = v.get("why"), v.get("how")
        if isinstance(why, str) and why.strip() and isinstance(how, str) and how.strip():
            out[nk] = {"why": why, "how": how}
    return out


def _deep_coverage(expect: set[str], per_question: dict[str, dict[str, str]]) -> dict:
    missing = sorted(int(no) for no in expect.difference(per_question))
    return {"total": len(expect), "explained": len(expect) - len(missing), "missing_order_nos": missing}


@router.post("/exams/{exam_id}/report/deep")
async def exam_report_deep(
    exam_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """生成(并缓存) LLM 深度诊断。失败时诚实报错, 不造假数据。"""
    exam = await _get_own_exam(session, ws, exam_id)
    if _is_bank_practice(exam):
        raise HTTPException(409, localized_message("errors.question_bank_practice_reports_do_not_include_a_competency"))
    if exam.status != Exam.STATUS_COMPLETED:
        raise HTTPException(status_code=409, detail="exam not completed yet")

    t0 = time.perf_counter()
    trace = await start_trace(session, ws.id, "diagnosis_deep", f"深度诊断: {exam.title}", trigger="manual", trigger_ref=f"exam:{exam.id}")

    breakdown = _skill_breakdown(exam.questions)
    states_map = await _states_map(session, ws, breakdown)
    deterministic = _overall_diagnosis(breakdown, exam, states_map)

    await llm_adapter._effective()
    if not llm_adapter.active:
        await finish_trace(session, trace, "FAILED", int((time.perf_counter() - t0) * 1000), fail_reason="llm not configured")
        await session.commit()
        raise HTTPException(status_code=409, detail=localized_message("errors.configure_a_model_under_settings_models_and_try_again"))

    lines = [f"考试：{exam.title}（{EXAM_KINDS.get(exam.kind, {}).get('title', exam.kind)}）", f"总分：{exam.score}/100（{exam.gained_points}/{exam.total_points} 分）", ""]
    lines.append("能力域统计（得分率升序）：")
    for g in breakdown:
        st = states_map.get(g["skill_key"])
        cur = f"当前估计 {st.estimated_level:.1f}/5" if st and st.estimated_level is not None else "当前证据不足"
        v = g["verdicts"]
        lines.append(f"- {g['skill_name']}：{g['earned']}/{g['max']}（{int(g['ratio'] * 100)}%），题号 {g['order_nos']}，判定 ✓{v['CORRECT']} △{v['PARTIAL']} ✗{v['WRONG']}，{cur}")
    lines.append("")
    q_material: dict[int, str] = {}
    for eq in exam.questions:
        q = _assessment_question(eq)
        a = eq.answer
        fb = (a.feedback if a else None) or {}
        hits = "、".join((p.get("title", p) if isinstance(p, dict) else str(p)) for p in (fb.get("hit_points") or [])) or "无"
        misses = "、".join((p.get("title", p) if isinstance(p, dict) else str(p)) for p in (fb.get("missed_points") or [])) or "无"
        submitted = _submitted_answer(eq)
        yours = _answer_excerpt(submitted)
        block = "\n".join([
            f"【Q{eq.order_no}】（{q.skill.name if q.skill else '综合'} · {q.qtype} · {a.points if a else 0}/{(q.rubric or {}).get('max_points', 5)} 分 · {a.verdict if a else 'WRONG'}）",
            f"题目：{q.title}",
            f"考生作答：{_strip_html(yours, 500)}",
            f"命中要点：{hits}；缺失要点：{misses}",
            f"参考答案（摘要）：{_strip_html(q.answer_html, 800)}",
        ])
        q_material[eq.order_no] = block
        lines.append(block)
        lines.append("")
    lines.append(f"确定性结论（供参考）：{deterministic['conclusion']}")

    resp = await llm_adapter.complete(
        prompt_messages(with_output_language(DEEP_DIAG_SYSTEM), "\n".join(lines)),
        json_mode=True,
        timeout=120,
        trace=trace,
        session=session,
        span_name="llm:deep_diagnosis",
    )
    if not resp.ok or not resp.content:
        await finish_trace(session, trace, "FAILED", int((time.perf_counter() - t0) * 1000), fail_reason="llm call failed")
        await session.commit()
        raise HTTPException(status_code=502, detail=localized_message("errors.the_model_request_failed_try_again_later_the_rule"))

    try:
        deep_raw = _json.loads(resp.content)
        if not isinstance(deep_raw, dict):
            raise ValueError("deep diagnosis must be a JSON object")
    except Exception:
        await finish_trace(session, trace, "FAILED", int((time.perf_counter() - t0) * 1000), fail_reason="llm bad json")
        await session.commit()
        raise HTTPException(status_code=502, detail=localized_message("errors.the_model_returned_an_unexpected_format_try_again"))

    # 确定性校验: 只收合法条目; 缺题时用最小化材料补齐一次(修复 deepseek 偶发漏题/占位键问题)。
    expect = {str(eq.order_no) for eq in exam.questions}
    per_q = _sanitize_pq(deep_raw.get("per_question"), expect)
    retried = False
    missing = expect.difference(per_q)
    if missing:
        missing_in_order = sorted(missing, key=int)
        fix = [f"第一次输出缺少题目 {'、'.join(missing_in_order)} 的 per_question 条目。请为这些题目补齐讲解。", ""]
        fix.extend(q_material[int(no)] for no in missing_in_order)
        resp2 = await llm_adapter.complete(
            prompt_messages(with_output_language(DEEP_DIAG_FIX), "\n".join(fix)),
            json_mode=True,
            timeout=120,
            trace=trace,
            session=session,
            span_name="llm:deep_diagnosis_fix",
        )
        if resp2.ok and resp2.content:
            try:
                per_q.update(_sanitize_pq(_json.loads(resp2.content).get("per_question"), missing))
                retried = True
            except Exception:
                pass

    deep = {
        "conclusion": str(deep_raw.get("conclusion", "")),
        "strengths": [s for s in (deep_raw.get("strengths") or []) if isinstance(s, dict)],
        "weaknesses": [s for s in (deep_raw.get("weaknesses") or []) if isinstance(s, dict)],
        "actions": [s for s in (deep_raw.get("actions") or []) if isinstance(s, dict)],
        "per_question": per_q,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "model": (await llm_adapter._effective()).get("model"),
        "retried": retried,
    }
    exam.summary = {**(exam.summary or {}), "diagnosis_deep": deep}
    coverage = _deep_coverage(expect, per_q)
    missing_order_nos = coverage["missing_order_nos"]
    await finish_trace(
        session, trace, "PARTIAL" if missing_order_nos else "SUCCESS",
        int((time.perf_counter() - t0) * 1000), 0.02,
        fail_reason="缺少逐题讲解：" + "、".join(f"Q{no}" for no in missing_order_nos) if missing_order_nos else None,
    )
    await emit_event(session, ws.id, "exam.deep_diagnosis", {"exam_id": exam.id}, "exam", exam.id)
    await session.commit()
    return {**deep, "coverage": coverage}


def _frozen_rubric_summary(snapshot: dict | None) -> dict | None:
    """Expose only frozen labels after submission, never objective answer keys or scoring anchors."""
    if not isinstance(snapshot, dict):
        return None
    rubric = snapshot.get("rubric")
    if not isinstance(rubric, dict):
        return None
    version, maximum = rubric.get("rubric_version"), rubric.get("max_points")
    if not isinstance(version, str) or not version.strip():
        return None
    if type(maximum) not in (float, int) or not 0 < maximum <= 1000:
        return None
    summary = {"rubric_version": version, "max_points": maximum, "criteria": []}
    if snapshot.get("qtype") not in ("open", "code", "case_proposal") or rubric.get("schema_version") != 2:
        return summary

    # A free-text criterion title must not echo a saved reference answer.
    standard = rubric.get("reference_standard") or {}
    if not isinstance(standard, dict) or not isinstance(rubric.get("criteria"), list):
        return summary
    references = [snapshot.get("answer_html"), standard.get("legacy_reference")]
    sections = standard.get("sections")
    if isinstance(sections, list):
        references.extend(s.get("text") for s in sections if isinstance(s, dict))
    answers = {_strip_html(ref).casefold() for ref in references if isinstance(ref, str)} - {""}
    for criterion in rubric["criteria"]:
        if not isinstance(criterion, dict):
            continue
        cid, title = criterion.get("criterion_id"), criterion.get("title")
        if not isinstance(cid, str) or not cid.strip() or not isinstance(title, str) or not title.strip():
            continue
        label = _strip_html(title).casefold()
        if label and not any(answer in label for answer in answers):
            summary["criteria"].append({"criterion_id": cid, "title": title})
    return summary


def _interim_feedback(eq: ExamQuestion, succeeded: set[int]) -> dict:
    answer = eq.answer
    if (eq.order_no not in succeeded or answer.verdict not in ("CORRECT", "PARTIAL", "WRONG")
            or answer.points is None or not answer.max_points or not 0 <= answer.points <= answer.max_points
            or not answer.feedback or answer.feedback.get("error")):
        return {}
    if (eq.frozen_snapshot or {}).get("qtype") in ("open", "code", "case_proposal"):
        return answer.feedback
    # Objective hits and misses can contain the answer key or accepted keywords.
    return {k: answer.feedback[k] for k in ("judge_reasoning", "advice") if k in answer.feedback}


async def _exam_report(session: AsyncSession, ws: Workspace, exam_id: int) -> dict:
    exam = await _get_own_exam(session, ws, exam_id)
    summary = exam.summary or {}
    deep = summary.get("diagnosis_deep") if exam.status == Exam.STATUS_COMPLETED else None
    if deep:
        expect = {str(eq.order_no) for eq in exam.questions}
        per_q = _sanitize_pq(deep.get("per_question"), expect)
        deep = {**deep, "per_question": per_q, "coverage": _deep_coverage(expect, per_q)}
    if exam.status=='COMPLETED' and getattr(exam,'active_scoring_run_id',None):
        from app.models import ScoringRun
        stored=await session.get(ScoringRun,exam.active_scoring_run_id)
        if stored and stored.workspace_id==ws.id and stored.status=='COMPLETED' and stored.report:
            result=deepcopy(stored.report)
            if deep:result.update(diagnosis_deep=deep,has_deep=True)
            return result
    if exam.status not in (Exam.STATUS_COMPLETED, Exam.STATUS_SCORING_FAILED,'SCORING','SCORING_RETRY_WAIT','NEEDS_REVIEW','FROZEN'):
        raise HTTPException(status_code=409, detail="exam not completed yet")
    degraded = exam.status != Exam.STATUS_COMPLETED
    from app.domains.assessment.jobs import view as scoring_view
    scoring_task=await scoring_view(session,exam.active_scoring_run_id)
    succeeded = {step["order_no"] for step in (scoring_task or {}).get("questions", [])
                 if step["status"] == "SUCCEEDED"}
    breakdown = _skill_breakdown(exam.questions)
    states_map = await _states_map(session, ws, breakdown)
    experienced_practice = _is_experienced_practice(exam)
    return {
        "id": exam.id,
        "title": exam.title,
        "kind": exam.kind,
        "experienced_bank_practice": experienced_practice,
        "status": exam.status,
        "scoring_failed": ([q['order_no'] for q in scoring_task['questions'] if q['status'] in ('FAILED','RETRY_WAIT')] if scoring_task else summary.get("scoring_failed")) if degraded else None,
        "scoring_task":scoring_task,
        "score": None if degraded else exam.score,
        "origin_session_id": (exam.interview_config or {}).get("origin_session_id"),
        "started_at": exam.started_at.isoformat() if exam.started_at else None,
        "submitted_at": exam.submitted_at.isoformat() if exam.submitted_at else None,
        "total_points": exam.total_points,
        "gained_points": None if degraded else exam.gained_points,
        "selection_reason": exam.selection_reason,
        "summary": summary,
        "learning_tasks": summary.get("learning_tasks", []),
        "observations": summary.get("observations", []),
        "skill_breakdown": breakdown,
        "overall": None if degraded or _is_bank_practice(exam) else _overall_diagnosis(breakdown, exam, states_map),
        "diagnosis_deep": deep,
        "has_deep": bool(deep),
        "completed_at": exam.completed_at.isoformat() if exam.completed_at else None,
        "questions": [
            {
                "order_no": eq.order_no,
                "exam_question_id":eq.id,
                "short_code": q.short_code,
                "title": q.title,
                "qtype": q.qtype,
                "options": q.options,
                "code_snippet": q.code_snippet,
                "code_language": q.code_language,
                "starter_code": q.starter_code,
                "blanks_count": q.blanks_count,
                "ai_live": q.ai_live,
                "skill": q.skill.name if q.skill else None,
                "skill_key": q.skill.key if q.skill else None,
                "reference_answer": None if degraded else q.answer_html,
                "frozen_rubric_summary": (
                    _frozen_rubric_summary(eq.frozen_snapshot)
                    if degraded and exam.submitted_at is not None else None
                ),
                "answer_format": q.answer_format,
                "correct_choice_index": q.rubric.get("answer_index") if q.qtype in ("mcq", "single_choice", "spot_bug") and not degraded else None,
                "correct_choice_indices": q.rubric.get("answer_indices") if q.qtype == "multi_choice" and not degraded else None,
                "correct_blanks": [
                    {"label": b.get("label"), "accepted_keywords": b.get("accepted_keywords", [])}
                    for b in (q.rubric.get("blanks") or [])
                ] if q.qtype == "fill_blank" and not degraded else None,
                "provenance": {
                    "source": _delivered_source(exam, [eq]),
                    "ai_live": q.ai_live,
                    "question_version": (eq.frozen_snapshot or {}).get("question_version"),
                    "answer_revision": (eq.frozen_snapshot or {}).get("answer_revision"),
                    "rubric_version": q.rubric.get("rubric_version"),
                    "interview_reference": (eq.frozen_snapshot or {}).get("interview_reference"),
                },
                "frozen": (
                    {
                        k: v
                        for k, v in (eq.frozen_snapshot or {}).items()
                        if k not in ("rubric", "answer_html")
                    }
                    if degraded and isinstance(eq.frozen_snapshot, dict)
                    else eq.frozen_snapshot
                ),
                "answer": (
                    {
                        "choice_index": _submitted_answer(eq).get("choice_index"),
                        "text_answer": _submitted_answer(eq).get("text_answer"),
                        "structured_answer": _submitted_answer(eq).get("structured_answer"),
                        "points": eq.answer.points,
                        "max_points": eq.answer.max_points,
                        "verdict": eq.answer.verdict,
                        "judge_version": eq.answer.judge_version,
                        "feedback": _interim_feedback(eq, succeeded) if degraded else eq.answer.feedback,
                        "evidence_refs": None if degraded else eq.answer.evidence_refs,
                    }
                    if eq.answer
                    else None
                ),
            }
            for eq in exam.questions
            for q in [_assessment_question(eq)]
        ],
    }
