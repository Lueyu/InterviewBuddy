"""考试组卷、发卷与题面快照冻结接口。"""
from __future__ import annotations

import datetime as dt
import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import (
    pack_allows_capability,
    require_pack_capability,
    resolve_pack_default_practical_format,
    resolve_pack_id_for_workspace,
)
from app.ai.telemetry.tracing import add_span, emit_event, finish_trace, start_trace
from app.api.deps import get_workspace
from app.api.v1.exams_lifecycle import _exam_detail
from app.api.v1.exams_shared import (
    EXAM_KINDS,
    CreateExamReq,
    _expire_or_auto_submit,
    _get_own_exam,
    _is_experienced_practice,
    _parent_attr,
)
from app.db import get_session
from app.domains.assessment.exams import (
    CANONICAL_FORMATS,
    CODE_IDE_ONLY_FORMATS,
    InterviewExamConfig,
    answer_format,
    live_paper_origin,
    localized,
    require_exam_pack_capabilities,
    select_interview_paper,
)
from app.domains.assessment.retest_auto_mapper import (
    apply_auto_retest_mappings,
    propose_auto_retest_mappings_for_task_id,
)
from app.domains.assessment.retest_targets import load_retest_plan
from app.domains.bank.experienced_pack import catalog_questions, is_owned_question, load_catalog
from app.domains.bank.practice import (
    bank_list_question_clause,
    is_private_library_question,
    is_shared_public_bank_allowed,
    visible_question_workspace_clause,
)
from app.domains.bank.selection import select_questions_for_exam
from app.models import Exam, ExamQuestion, LearningTask, Question, Skill, Workspace
from app.platform.i18n.core import message as localized_message
from app.platform.runtime.product_boundary import require_new_pack

router = APIRouter()


@router.post("/exams")
async def create_exam(
    req: CreateExamReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await _parent_attr("issue_exam", issue_exam)(req, ws, session)


async def issue_exam(
    req,
    ws,
    session,
    *,
    study_practice=None,
    interview_set=None,
    preselected_live_questions: list[Question] | None = None,
):
    require_new_pack_fn = _parent_attr("require_new_pack", require_new_pack)
    resolve_pack_fn = _parent_attr("resolve_pack_id_for_workspace", resolve_pack_id_for_workspace)
    exam_kinds = _parent_attr("EXAM_KINDS", EXAM_KINDS)
    exam_detail_fn = _parent_attr("_exam_detail", _exam_detail)
    get_own_exam_fn = _parent_attr("_get_own_exam", _get_own_exam)
    expire_or_submit_fn = _parent_attr("_expire_or_auto_submit", _expire_or_auto_submit)
    is_exp_fn = _parent_attr("_is_experienced_practice", _is_experienced_practice)
    select_interview_fn = _parent_attr("select_interview_paper", select_interview_paper)
    select_questions_fn = _parent_attr("select_questions_for_exam", select_questions_for_exam)
    load_retest_fn = _parent_attr("load_retest_plan", load_retest_plan)
    start_trace_fn = _parent_attr("start_trace", start_trace)
    add_span_fn = _parent_attr("add_span", add_span)
    finish_trace_fn = _parent_attr("finish_trace", finish_trace)
    emit_event_fn = _parent_attr("emit_event", emit_event)
    _dt = _parent_attr("dt", dt)

    require_new_pack_fn(resolve_pack_fn(ws))
    config = req.interview_agent
    require_exam_pack_capabilities(
        ws,
        practical_format=getattr(req, "practical_format", None),
        config=config,
    )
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
        allowed_focus_formats = [
            fmt
            for fmt in CANONICAL_FORMATS
            if fmt not in CODE_IDE_ONLY_FORMATS or pack_allows_capability(ws, "code_ide")
        ]
        default_practical = resolve_pack_default_practical_format(ws)
        if default_practical not in allowed_focus_formats:
            allowed_focus_formats.append(default_practical)
        config = InterviewExamConfig(mode="test", source="bank", question_types=allowed_focus_formats)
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
    if config is not None:
        from app.domains.assessment.exams.note_mastery import prepare_note_bound_exam_config

        config, _, guarded_duration = await prepare_note_bound_exam_config(
            session, ws.id, config, fallback_count=effective_count, requested_duration=effective_duration,
        )
        if guarded_duration is not None:
            effective_duration = guarded_duration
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
    if req.kind not in exam_kinds:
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
                return await exam_detail_fn(session, ws, existing_pre.id)
        if config.origin_session_id is not None:
            from app.domains.study.practice import owned_session
            await owned_session(session, ws.id, config.origin_session_id)
        preselected_live_questions, _ = await select_interview_fn(
            session, ws.id, config, effective_count, persist=False
        )

    precomputed_retest_proposal = None
    auto_map_done_ids = session.info.get("_retest_auto_map_done_task_ids") or set()
    if req.retest_task_id and req.retest_task_id not in auto_map_done_ids:
        precomputed_retest_proposal = await propose_auto_retest_mappings_for_task_id(
            session,
            ws,
            req.retest_task_id,
            today=_dt.date.today(),
            require_retest_kind=True,
            idempotency_key=req.idempotency_key,
            skill_key=req.skill_key,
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
                not is_exp_fn(existing)
                or {question.question_id for question in existing.questions} != catalog_ids
            ):
                raise HTTPException(409, localized_message("errors.the_repeated_request_does_not_match_the_existing_practice"))
            finalize_cb = session.info.get("_atomic_live_task_finalize")
            if callable(finalize_cb):
                finalize_cb(int(existing.id))
            await session.commit()
            return await exam_detail_fn(session, ws, existing.id)
    if config and config.origin_session_id is not None:
        from app.domains.study.practice import owned_session
        await owned_session(session, ws.id, config.origin_session_id)
    skill_key = req.skill_key
    excluded = list(req.exclude_question_ids)
    task = None
    retest_plan = None
    study_topic = None
    if study_practice is not None:
        from app.domains.study.practice import (
            assert_retest_ready,
            resolve_retest_skill,
            skill_snapshot,
            taught_question_ids,
        )
        if study_practice.retest_exam_id:
            previous = await get_own_exam_fn(session, ws, study_practice.retest_exam_id, lock=True)
            prev_run = await expire_or_submit_fn(session, ws, previous)
            if prev_run is not None:
                await session.commit()
                from app.domains.assessment.local_runner import schedule_ephemeral_local_grading

                schedule_ephemeral_local_grading(prev_run.id, prev_run.meta)
                return await exam_detail_fn(session, ws, previous.id)
            if previous.status not in ("ABORTED", "EXPIRED"):
                return await exam_detail_fn(session, ws, previous.id)
            prior = (study_practice.source or {}).get("closed_retests", [])
            study_practice.source = {**study_practice.source, "closed_retests":
                [*prior, {"exam_id": previous.id, "status": previous.status}]}
        skill = await resolve_retest_skill(session, study_practice)
        if skill is None:
            raise HTTPException(409, localized_message("errors.link_the_exercise_to_a_skill_domain_before_scheduling"))
        await assert_retest_ready(session, study_practice, skill)
        skill_key = skill.key
        study_topic = study_practice.knowledge_point
        if study_practice.source.get("question_id"):
            excluded.append(study_practice.source["question_id"])
        excluded.extend(await taught_question_ids(session, study_practice))
        attempted = await session.scalars(select(ExamQuestion.question_id).join(Exam).where(Exam.workspace_id == ws.id))
        excluded.extend(attempted)
        study_practice.source = {**study_practice.source,
            "skill_state_before": await skill_snapshot(session, ws.id, skill.id)}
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
        if task.kind == "RETEST" and task.due_date and task.due_date > _dt.date.today():
            raise HTTPException(status_code=409, detail="scheduled retest is not due")
        skill = await session.get(Skill, task.skill_id)
        if skill_key and skill_key != skill.key:
            raise HTTPException(status_code=400, detail="retest must assess the source skill")
        skill_key = skill.key
        attempted = (await session.execute(select(ExamQuestion.question_id).join(Exam).where(Exam.workspace_id == ws.id))).scalars().all()
        excluded.extend(attempted)
        if precomputed_retest_proposal is not None and precomputed_retest_proposal.mappings:
            await apply_auto_retest_mappings(session, ws.id, precomputed_retest_proposal)
        retest_plan = await load_retest_fn(session, ws, task)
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
            if (q.generation_meta or {}).get("assessment_use") == "PRACTICE_ONLY" and (
                not (experienced_practice or private_practice)
                and (not interview_set or q.generation_meta.get("interview_set_id") != interview_set["id"])
            ):
                raise HTTPException(409, localized_message("errors.this_practice_question_has_already_been_seen_and_cannot"))
            if q.qtype not in ("open", "mcq", "single_choice", "multi_choice", "fill_blank", "spot_bug", "code", "case_proposal") or (skill_key and (not q.skill or q.skill.key != skill_key)):
                raise HTTPException(422, localized_message("errors.the_selected_question_does_not_match_the_skill_or"))
            if q.qtype in CODE_IDE_ONLY_FORMATS or answer_format(q) in CODE_IDE_ONLY_FORMATS:
                require_pack_capability(ws, "code_ide")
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
        selected, source_project = await select_interview_fn(
            session, ws.id, config, effective_count, focus_skill_key=focus_skill,
        )
    bank_practice = experienced_practice or private_practice or bool(config and config.mode == "practice")
    meta = exam_kinds[req.kind]

    exam = Exam(
        workspace_id=ws.id,
        title=("题库练习" if bank_practice
               else interview_set["title"] if interview_set else meta["title"]),
        kind="practice" if bank_practice else req.kind,
        status=Exam.STATUS_ACTIVE,
        duration_minutes=effective_duration or meta["default_minutes"],
        started_at=_dt.datetime.now(_dt.timezone.utc),
        retest_task_id=req.retest_task_id,
        source_note_id=config.source_note_id if config else None,
        exam_phase=config.exam_phase if config else None,
        idempotency_key=req.idempotency_key,
        interview_config=config_snapshot,
    )
    if config:
        topic_suffix = f" · {config.topic.strip()}" if config.topic.strip() else ""
        live_suffix = ""
        if config.source == "ai_live":
            name, origin_detail = live_paper_origin(len(selected) - len(bank_ids), len(bank_ids))
            live_suffix = f" ({name})"
        if config.exam_phase == "pre":
            base_title = localized("学前测", "Pre-test")
        elif config.exam_phase == "post":
            base_title = localized("迁移后测", "Transfer post-test")
        else:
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
    trace = await start_trace_fn(session, ws.id, "exam_creation", trace_title, short_code=f"TR-E{exam.id}")
    if selected is not None:
        questions, reason = selected, "用户选择已入库题目进行真实作答练习；同源变体只计一道独立题，阅读答案不构成能力证明。"
    else:
        questions, reason = await select_questions_fn(
            session, ws.id, exam, req.question_count,
            skill_key=skill_key, exclude_question_ids=excluded,
            retest_plan=retest_plan,
            exclude_exposed=bool(task or study_practice),
            study_topic=(study_practice.source.get("retest_topic") or study_topic)
            if study_practice else study_topic,
        )
    if not questions:
        await session.rollback()
        raise HTTPException(status_code=409, detail=localized_message("errors.this_skill_domain_has_no_unused_question_add_questions"))
    from app.domains.project.assessment_freeze import freeze_assessment
    exam.project_assessment = await freeze_assessment(session, ws.id, questions, req.project_generation_id)
    from app.domains.assessment.versions import digest, question_snapshot
    from app.models import JobStandard, JobStandardTarget
    standard_role = "AI Agent 应用开发工程师"
    standard = await session.scalar(select(JobStandard).where(
        JobStandard.role == standard_role, JobStandard.is_seed.is_(True))
        .order_by(JobStandard.id.desc()).limit(1))
    if standard:
        targets = (await session.scalars(select(JobStandardTarget).where(
            JobStandardTarget.standard_id == standard.id).order_by(JobStandardTarget.skill_id, JobStandardTarget.id))).all()
        standard_snapshot = {
            "id": standard.id, "role": standard.role, "level": standard.level, "version": str(standard.version),
            "status": "CONFIGURED" if targets else "INCOMPLETE",
            "is_seed": standard.is_seed, "calibration_status": "SEED_ASSUMPTION",
            "scope_note": "冻结的岗位目标是种子假设，尚未人工校准，不能据此证明达到招聘要求。",
            "targets": [{"skill_id": target.skill_id, "skill_key": target.skill.key,
                "skill_name": target.skill.name, "target_level": target.target_level,
                "weight_pct": target.weight_pct} for target in targets],
        }
    else:
        standard_snapshot = {"id": None, "role": standard_role, "level": None, "version": None,
            "status": "NOT_CONFIGURED", "calibration_status": "UNCALIBRATED", "targets": [],
            "scope_note": "未配置岗位目标标准；本次评分仅记录作答表现，不能判断是否达到岗位要求。"}
    snapshots = [
        question_snapshot(q, standard_snapshot, private_library_practice=(
            is_private_library_question(q, ws.id) if config else private_practice
        ))
        for q in questions
    ]
    if bank_practice:
        reason = "来自默认题库，练习评分不更新能力画像。" if experienced_practice else "私有题库单题练习，评分不更新能力画像。"
        marker = "experienced_bank_practice" if experienced_practice else "bank_practice"
        for snapshot in snapshots:
            snapshot.update({marker: True, "assessment_mode": "PRACTICE"})
            snapshot["question_version"] = digest({k: v for k, v in snapshot.items() if k != "question_version"})
    if interview_set:
        reason = f"来自「{interview_set['project_name']}」的独立套题；仅用于项目面试练习。"
        for snapshot, question in zip(snapshots, questions):
            snapshot["interview_set"] = question.generation_meta
            snapshot.pop("question_version", None)
            snapshot["question_version"] = digest(snapshot)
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
    add_span_fn(session, trace, "select_questions", int((time.perf_counter() - t0) * 1000), detail={"count": len(questions), "reason": reason})
    await finish_trace_fn(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
    exam.selection_reason = reason
    for i, (q, snapshot) in enumerate(zip(questions, snapshots), start=1):
        session.add(ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=i,
            creation_snapshot=snapshot))
    await emit_event_fn(session, ws.id, "exam.created", {"exam_id": exam.id, "kind": exam.kind}, "exam", exam.id)
    if config:
        exam.started_at = _dt.datetime.now(_dt.timezone.utc)
    finalize_cb = session.info.get("_atomic_live_task_finalize")
    if callable(finalize_cb):
        finalize_cb(int(exam.id))
    await session.commit()

    return await exam_detail_fn(session, ws, exam.id)
