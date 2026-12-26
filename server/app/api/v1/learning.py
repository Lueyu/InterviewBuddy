"""学习中心 API: 今日任务 / 任务详情 / 完成 / 复测链 / 教学内容 / 求助。"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.i18n.core import message as localized_message
from app.api.deps import get_workspace
from app.api.v1.daily_learning_plan import router as daily_plan_router
from app.db import get_session
from app.platform.i18n.generation import generation_message
from app.models import LearningTask, Workspace
from app.ai.llm.adapter import AgentAdapter
from app.domains.learning.planner import plan_tasks_for_workspace
from app.domains.study.seven_step_teaching import HELP_MODES, build_teaching_content, help_answer
from app.ai.telemetry.tracing import emit_event

router = APIRouter()
router.include_router(daily_plan_router)
_llm = AgentAdapter()


async def _own_task(session: AsyncSession, ws: Workspace, task_id: int, *, for_update: bool = False) -> LearningTask:
    query = select(LearningTask).where(LearningTask.id == task_id, LearningTask.workspace_id == ws.id)
    if for_update:
        query = query.with_for_update(of=LearningTask)
    task = (await session.execute(query)).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return task


def _today():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()


@router.get("/learning")
async def learning_center(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    today = _today()
    tasks = (
        await session.execute(
            select(LearningTask)
            .where(LearningTask.workspace_id == ws.id, LearningTask.status != "DONE")
            .order_by(LearningTask.retest_round, LearningTask.id)
        )
    ).scalars().all()
    if not tasks:
        tasks = await plan_tasks_for_workspace(session, ws.id)
        await session.commit()

    main_tasks = [t for t in tasks if t.kind != "RETEST"]
    retests = [t for t in tasks if t.kind == "RETEST"]
    done_total = (
        await session.execute(
            select(LearningTask).where(LearningTask.workspace_id == ws.id, LearningTask.status == "DONE")
        )
    ).scalars().all()

    return {
        "today": [_task_out(t, with_content=False) for t in main_tasks[:3]],
        "retest_plan": [
            {
                "id": t.id,
                "title": t.title,
                "round": t.retest_round,
                "due_date": t.due_date.isoformat() if t.due_date else None,
                "due_in_days": (t.due_date - today).days if t.due_date else None,
                "parent_id": t.retest_of,
                "status": t.status,
            }
            for t in retests
        ],
        "stats": {"done_total": len(done_total), "pending": len(tasks)},
        "completed": [_task_out(t, with_content=False) for t in done_total],
    }


def _task_out(t: LearningTask, with_content: bool = True) -> dict:
    out = {
        "id": t.id,
        "title": t.title,
        "kind": t.kind,
        "skill": t.skill.name if t.skill else None,
        "skill_key": t.skill.key if t.skill else None,
        "why": t.why,
        "est_minutes": t.est_minutes,
        "acceptance": t.acceptance,
        "due_date": t.due_date.isoformat() if t.due_date else None,
        "status": t.status,
        "retest_round": t.retest_round,
        "retest_of": t.retest_of,
        "source_exam_id": t.source_exam_id,
        "source_exam_question_id": t.source_exam_question_id,
        "source_evidence_id": t.source_evidence_id,
        "source_criterion": t.source_criterion,
        "gap_type": t.gap_type,
    }
    if with_content:
        out["content"] = t.content
    return out


@router.get("/learning/tasks/{task_id}")
async def task_detail(
    task_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    task = (
        await session.execute(
            select(LearningTask).where(LearningTask.id == task_id, LearningTask.workspace_id == ws.id)
        )
    ).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return _task_out(task)


@router.post("/learning/tasks/{task_id}/start")
async def start_task(
    task_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from sqlalchemy import update

    # PostgreSQL rechecks this predicate after waiting for a concurrent completion.
    await session.execute(update(LearningTask).where(
        LearningTask.id == task_id, LearningTask.workspace_id == ws.id,
        LearningTask.status == "PENDING",
    ).values(status="IN_PROGRESS").execution_options(synchronize_session=False))
    status = await session.scalar(select(LearningTask.status).where(
        LearningTask.id == task_id, LearningTask.workspace_id == ws.id))
    if status is None:
        raise HTTPException(status_code=404, detail="task not found")
    await session.commit()
    return {"id": task_id, "status": status}


@router.get("/learning/tasks/{task_id}/content")
async def task_content(
    task_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """教学任务内容(7 步通俗教学): 生成一次, 缓存进 task.content; LLM 未配置走规则路径。"""
    task = await _own_task(session, ws, task_id, for_update=True)
    skill_name = task.skill.name if task.skill else generation_message("teaching.target_skill")
    skill_key = task.skill.key if task.skill else None
    content = await build_teaching_content(
        session, _llm, task=task, skill_name=skill_name, skill_key=skill_key
    )
    await session.commit()
    return {"id": task.id, "content": content, "llm_active": _llm.active}


class HelpIn(BaseModel):
    mode: str


@router.post("/learning/tasks/{task_id}/help")
async def task_help(
    task_id: int,
    body: HelpIn,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """学习求助(modes: simpler/analogy/example/project/code/diagram/unclear); 结果缓存进 content.help_cache。"""
    if body.mode not in HELP_MODES:
        raise HTTPException(status_code=422, detail=generation_message("teaching.help_unknown_mode").format(mode=body.mode))
    task = await _own_task(session, ws, task_id, for_update=True)
    skill_name = task.skill.name if task.skill else generation_message("teaching.target_skill")
    skill_key = task.skill.key if task.skill else None
    out = await help_answer(session, _llm, task=task, skill_name=skill_name, skill_key=skill_key, mode=body.mode)
    await session.commit()
    return out


class CompleteTaskIn(BaseModel):
    artifact_text: str | None = None


@router.post("/learning/tasks/{task_id}/complete")
async def complete_task(
    task_id: int,
    body: CompleteTaskIn | None = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Learning progress only. Only a scored exam may complete a retest."""
    await session.execute(select(LearningTask.id).where(
        LearningTask.id == task_id, LearningTask.workspace_id == ws.id).with_for_update())
    task = await _own_task(session, ws, task_id)
    if task.kind == "RETEST":
        raise HTTPException(status_code=409, detail=localized_message("errors.submit_a_fresh_answer_and_have_it_scored_to"))
    if task.status != "DONE":
        task.status = "DONE"
        task.completed_at = dt.datetime.now(dt.timezone.utc)
        if body and body.artifact_text is not None:
            task.content = {**(task.content or {}), "artifact_text": body.artifact_text[:20000], "artifact_verified": False}
        from app.domains.learning.loop import schedule_retests
        from app.domains.learning.task_memory import record_task_completion
        await schedule_retests(session, task)
        await record_task_completion(session, task)
        await emit_event(session, ws.id, "learning.task_done", {"task_id": task.id, "kind": task.kind, "mastery_updated": False}, "learning_task", task.id)
    retests = (await session.execute(select(LearningTask).where(LearningTask.retest_of == task.id).order_by(LearningTask.due_date))).scalars().all()
    await session.commit()
    return {"id": task.id, "status": task.status, "mastery_updated": False,
            "retests": [_task_out(t, with_content=False) for t in retests]}


@router.post("/learning/tasks/{task_id}/retest")
async def start_retest(task_id: int, ws: Workspace = Depends(get_workspace),
                       session: AsyncSession = Depends(get_session)):
    """Open a new-question exam; completion never supplies its result."""
    from app.api.v1.exams import CreateExamReq, create_exam
    from app.domains.assessment.retest_auto_mapper import (
        apply_auto_retest_mappings,
        propose_auto_retest_mappings_for_task_id,
    )
    from app.domains.learning.loop import retest_fields
    from app.models import Exam

    retest_proposal = await propose_auto_retest_mappings_for_task_id(session, ws, task_id, today=_today())

    await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    await session.execute(select(LearningTask.id).where(
        LearningTask.id == task_id, LearningTask.workspace_id == ws.id).with_for_update())
    task = await _own_task(session, ws, task_id)
    if task.kind == "RETEST":
        check = task
        if task.status == "DONE":
            raise HTTPException(status_code=409, detail="该复测已完成评分，请直接查看已有报告。")
        if task.due_date and task.due_date > _today():
            raise HTTPException(
                status_code=409,
                detail=f"{localized_message('errors.the_delayed_retest_is_not_due_yet_you_can')} (due_at={task.due_date.isoformat()})",
            )
        if task.retest_of is not None:
            parent = await _own_task(session, ws, task.retest_of)
            if parent.status != "DONE":
                raise HTTPException(status_code=409, detail=localized_message("errors.complete_the_associated_study_task_first"))
    else:
        if task.status != "DONE":
            raise HTTPException(status_code=409, detail=localized_message("errors.record_completion_of_the_study_task_before_submitting_a"))
        check = (await session.execute(select(LearningTask).where(
            LearningTask.workspace_id == ws.id, LearningTask.retest_of == task.id,
            LearningTask.kind == "RETEST", LearningTask.retest_round == 0,
        ))).scalar_one_or_none()
        if check is None:
            check = LearningTask(**retest_fields(task), title=f"即时检查：{task.title}",
                retest_round=0, due_date=_today(),
                content={"observation": (task.content or {}).get("observation", {}),
                         "verification_mode": "immediate"})
            session.add(check)
            await session.flush()
    if not check.skill_id:
        raise HTTPException(status_code=409, detail=localized_message("errors.link_this_task_to_a_skill_domain_before_starting"))
    if check.status == "PENDING":
        check.status = "IN_PROGRESS"
    await session.flush()
    attempts = (await session.execute(select(Exam).where(
        Exam.workspace_id == ws.id, Exam.retest_task_id == check.id).order_by(Exam.id.desc()))).scalars().all()
    reusable = next((item for item in attempts if item.status not in ("ABORTED", "EXPIRED")), None)
    if reusable is None and retest_proposal is not None and retest_proposal.mappings:
        await apply_auto_retest_mappings(session, ws.id, retest_proposal)
    key = reusable.idempotency_key if reusable else f"retest-{check.id}-{len(attempts) + 1}"
    done_ids = session.info.setdefault("_retest_auto_map_done_task_ids", set())
    done_ids.add(check.id)
    try:
        exam = await create_exam(CreateExamReq(kind="focused", question_count=1,
            retest_task_id=check.id, idempotency_key=key), ws=ws, session=session)
    finally:
        done_ids.discard(check.id)
    return {
        "exam_id": exam["id"],
        "task_id": check.id,
        "mode": (check.content or {}).get("verification_mode", "delayed"),
        "reused": reusable is not None,
    }


# ---------------- 诚实、幂等间隔复测排程 (IB-01) ----------------

class ScheduleRetestsIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    source_type: str | None = Field(default=None, max_length=64)
    source_ref: str | None = Field(default=None, max_length=128)
    skill_id: int | None = None
    domain_key: str | None = Field(default=None, max_length=80)
    skill_key: str | None = Field(default=None, max_length=80)
    intervals_days: list[int] | None = None
    client_submission_key: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=4000)
    evidence_anchors: list[str] = Field(default_factory=list, max_length=12)


def _format_scheduled_retests_response(tasks: list[LearningTask], *, deduplicated: bool) -> dict:
    return {
        "ok": True,
        "task_id": tasks[0].id,
        "task_ids": [t.id for t in tasks],
        "scheduled_dates": [t.due_date.isoformat() if t.due_date else None for t in tasks],
        "question_added": False,
        "deduplicated": deduplicated,
        "tasks": [
            {
                "id": t.id,
                "title": t.title,
                "due_at": t.due_date.isoformat() if t.due_date else None,
                "status": t.status,
            }
            for t in tasks
        ],
    }


@router.post("/learning/retests/schedule")
async def schedule_spaced_retests(
    body: ScheduleRetestsIn,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Persist real spaced RETEST LearningTask rows with atomic client_submission_key idempotency."""
    from app.models import Skill
    from app.models.workspace_skill import WorkspaceSkill

    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail=localized_message("errors.enter_a_task_title"))

    raw_intervals = [1, 3, 7] if body.intervals_days is None else body.intervals_days
    if not raw_intervals or len(raw_intervals) > 6:
        raise HTTPException(status_code=422, detail="intervals_days must contain 1 to 6 day offsets")
    intervals: list[int] = []
    for raw_day in raw_intervals:
        if type(raw_day) is not int or not (0 <= raw_day <= 180):
            raise HTTPException(status_code=422, detail="intervals_days values must be integers between 0 and 180")
        if raw_day not in intervals:
            intervals.append(raw_day)
    intervals.sort()

    submission_key = (body.client_submission_key or "").strip() or None
    domain_lookup = (body.domain_key or body.skill_key or "").strip() or None

    # Serialize workspace-level replay checks so duplicate client_submission_key requests are atomic.
    await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())

    if submission_key:
        existing = list(
            (
                await session.scalars(
                    select(LearningTask)
                    .where(
                        LearningTask.workspace_id == ws.id,
                        LearningTask.kind == LearningTask.KIND_RETEST,
                        LearningTask.content["client_submission_key"].astext == submission_key,
                    )
                    .order_by(LearningTask.retest_round.asc(), LearningTask.id.asc())
                )
            ).all()
        )
        if existing:
            return _format_scheduled_retests_response(existing, deduplicated=True)

    resolved_skill_id: int | None = None
    resolved_domain_key: str | None = domain_lookup
    if body.skill_id is not None:
        sk = await session.get(Skill, body.skill_id)
        if sk is None:
            raise HTTPException(status_code=404, detail=f"能力域 ID '{body.skill_id}' 不存在")
        resolved_skill_id = sk.id
        resolved_domain_key = resolved_domain_key or sk.key
    elif domain_lookup:
        sk = await session.scalar(select(Skill).where(Skill.key == domain_lookup))
        if sk is None:
            ws_sk = await session.scalar(
                select(WorkspaceSkill).where(WorkspaceSkill.workspace_id == ws.id, WorkspaceSkill.key == domain_lookup)
            )
            if ws_sk is not None:
                sk = await session.get(Skill, ws_sk.skill_id)
        if sk is None:
            from app.domains.bank.taxonomy import _upsert_backing_skill
            from app.domains.learning.twin_dashboard import _resolve_active_loaded_pack

            loaded_pack = _resolve_active_loaded_pack(ws)
            pack_dom = (
                next(
                    (
                        d
                        for d in loaded_pack.competencies.domains
                        if str(d.key or d.id or "").strip().lower() == domain_lookup.lower()
                    ),
                    None,
                )
                if loaded_pack is not None
                else None
            )
            if pack_dom is not None:
                sk = await _upsert_backing_skill(
                    session,
                    str(pack_dom.key or pack_dom.id),
                    pack_dom.name_zh or pack_dom.name or domain_lookup,
                    pack_dom.description_zh or pack_dom.description or None,
                )
        if sk is None:
            raise HTTPException(status_code=404, detail=f"能力域 '{domain_lookup}' 不存在")
        resolved_skill_id = sk.id
        resolved_domain_key = sk.key

    today = _today()
    source_type = (body.source_type or "manual").strip()[:64]
    source_ref = (body.source_ref or "").strip()[:128] or None
    notes = (body.notes or "").strip()[:4000] or None
    anchors = [str(a).strip()[:200] for a in (body.evidence_anchors or []) if str(a).strip()][:12]

    created: list[LearningTask] = []
    for round_no, offset in enumerate(intervals, 1):
        due_dt = today + dt.timedelta(days=offset)
        task_title = f"{offset}天后复测：{title}" if offset > 0 else f"今日复测：{title}"
        task = LearningTask(
            workspace_id=ws.id,
            skill_id=resolved_skill_id,
            title=task_title[:240],
            kind=LearningTask.KIND_RETEST,
            why=notes or f"用户主动安排的间隔复测（来源：{source_type}），到期后需独立作答验证。",
            why_ref=source_ref[:64] if source_ref else None,
            est_minutes=15,
            acceptance="到期后独立提交一道不同题目的答案并重新评分；未自动写入题库。",
            due_date=due_dt,
            retest_of=None,
            retest_round=round_no,
            status=LearningTask.STATUS_PENDING,
            content={
                "scheduled_standalone": True,
                "verification_mode": "delayed" if offset > 0 else "immediate",
                "scheduled_delay_days": offset,
                "question_added": False,
                "source_type": source_type,
                "source_ref": source_ref,
                "domain_key": resolved_domain_key,
                "notes": notes,
                "evidence_anchors": anchors,
                "client_submission_key": submission_key,
            },
        )
        session.add(task)
        created.append(task)
    await session.flush()
    await emit_event(
        session,
        ws.id,
        "learning.retests_scheduled",
        {
            "task_ids": [t.id for t in created],
            "scheduled_dates": [t.due_date.isoformat() for t in created if t.due_date],
            "question_added": False,
            "source_type": source_type,
            "client_submission_key": submission_key,
        },
        "learning_task",
        created[0].id,
    )
    await session.commit()
    return _format_scheduled_retests_response(created, deduplicated=False)


# ---------------- 手动创建任务 / 安排复测 ----------------

class TaskCreate(BaseModel):
    title: str
    skill_key: str | None = None
    kind: str = "UNDERSTAND"  # UNDERSTAND | PRACTICE | RETEST
    est_minutes: int = 30
    due_in_days: int | None = None  # 安排复测: N 天后到期
    retest_of_task_id: int | None = None


@router.post("/learning/tasks")
async def create_task(
    body: TaskCreate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.models import Skill

    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail=localized_message("errors.enter_a_task_title"))
    if body.kind not in ("UNDERSTAND", "PRACTICE", "RETEST"):
        raise HTTPException(status_code=422, detail=localized_message("errors.the_task_kind_must_be_understand_practice_or_retest"))
    if body.kind == "RETEST" and body.retest_of_task_id is None:
        raise HTTPException(status_code=422, detail=localized_message("errors.specify_the_original_task_in_retest_of_task_id"))

    skill_id: int | None = None
    skill_name = ""
    if body.skill_key:
        sk = (await session.execute(select(Skill).where(Skill.key == body.skill_key))).scalar_one_or_none()
        if sk is None:
            raise HTTPException(status_code=404, detail=f"能力域 '{body.skill_key}' 不存在")
        skill_id = sk.id
        skill_name = sk.name

    retest_of = None
    retest_round = 0
    if body.retest_of_task_id is not None:
        base = await _own_task(session, ws, body.retest_of_task_id)
        retest_of = base.id
        retest_round = (base.retest_round or 0) + 1

    due_date = None
    if body.due_in_days is not None:
        due_date = dt.date.today() + dt.timedelta(days=max(0, body.due_in_days))  # date 对象(asyncpg Date 列不接受 str)

    task = LearningTask(
        workspace_id=ws.id,
        skill_id=skill_id,
        title=title,
        kind=body.kind,
        why="手动创建" if body.kind != "RETEST" else f"复测: {skill_name or '该能力域'} 第 {retest_round} 轮",
        est_minutes=max(5, min(240, body.est_minutes)),
        acceptance="按任务说明完成并提交结果",
        due_date=due_date,
        retest_of=retest_of,
        retest_round=retest_round,
        status=LearningTask.STATUS_PENDING,
    )
    session.add(task)
    await session.commit()
    await emit_event(session, ws.id, "learning.task_created", {"task_id": task.id, "kind": task.kind, "manual": True}, "learning_task", task.id)
    await session.commit()
    return {"id": task.id, "title": task.title, "kind": task.kind, "due_date": task.due_date, "retest_round": task.retest_round, "status": task.status}
