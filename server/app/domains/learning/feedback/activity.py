"""失分证据学习目标（LearningGoal）与练习活动（LearningActivity）资格核验及生成。"""
from __future__ import annotations

import importlib
import sys
from collections.abc import Iterable, Mapping
from copy import deepcopy
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from app.ai.eval.rubric_contract import rubric_version, validate_rubric
from app.domains.assessment.versions import digest, question_snapshot
from app.models import (
    Event,
    Evidence,
    Exam,
    ExamQuestion,
    LearningTask,
    MemoryItem,
    Question,
    Skill,
    Workspace,
)
from app.models.learning_feedback import LearningActivity, LearningGoal
from app.platform.i18n.core import message as localized_message

POLICY_VERSION = 'learning-feedback-v1'
VERIFICATION = {'understanding':'UNVERIFIED', 'practice':'NOT_SUBMITTED',
                'transfer':'UNVERIFIED', 'retention':'NOT_DUE'}
BAD_SOURCE = {'DISPUTED', 'STALE', 'WITHDRAWN', 'NEEDS_REVIEW'}


def _pkg():
    return sys.modules[__package__]


async def _assert_no_dispute(session, workspace_id, exam_question_id):
    pending = await session.scalar(select(Event.id).where(Event.workspace_id == workspace_id,
        Event.kind == 'assessment.question_feedback',
        Event.payload['exam_question_id'].as_integer() == exam_question_id).limit(1))
    if pending is not None:
        raise HTTPException(409, localized_message("errors.the_source_question_or_rubric_is_under_review_new"))


async def _lock_workspace(session, ws):
    if await session.scalar(select(Workspace.id).where(Workspace.id == ws.id).with_for_update()) is None:
        raise HTTPException(404, localized_message("errors.this_workspace_is_unavailable"))


async def _task(session, ws, task_id):
    task = await session.scalar(select(LearningTask).where(LearningTask.id == task_id, LearningTask.workspace_id == ws.id))
    if task is None: raise HTTPException(404, localized_message("errors.learning_task_not_found"))
    return task


async def assert_assessed_origin(session, workspace_id, refs):
    await _assert_no_dispute(session, workspace_id, refs.get('exam_question_id'))
    evidence = await session.scalar(select(Evidence).where(Evidence.id == refs.get('evidence_id'),
        Evidence.workspace_id == workspace_id).execution_options(populate_existing=True))
    from app.domains.assessment.competency import assessed_observations
    if not evidence or not assessed_observations([evidence], include_assisted=True):
        raise HTTPException(409, localized_message("errors.the_source_observation_was_withdrawn_or_is_no_longer"))
    meta = evidence.meta or {}
    if any(meta.get(key) != refs.get(key) for key in ('exam_id','exam_question_id','question_id')):
        raise HTTPException(409, localized_message("errors.the_goal_and_its_current_evidence_disagree_review_the"))
    if meta.get('judge_version') in ('judge-v2','rule-v2','rule-semantic-v2') and any(
            meta.get(key) != refs.get(key) for key in ('answer_revision_id','rubric_version')):
        raise HTTPException(409, localized_message("errors.the_source_grading_version_changed_the_previous_plan_can"))
    source = (await session.execute(select(ExamQuestion, Exam).join(Exam).where(
        ExamQuestion.id == refs.get('exam_question_id'), Exam.id == refs.get('exam_id'),
        Exam.workspace_id == workspace_id))).first()
    if source is None or source[1].status != 'COMPLETED':
        raise HTTPException(409, localized_message("errors.the_source_submission_was_withdrawn_or_is_no_longer"))
    frozen = source[0].frozen_snapshot or {}
    if meta.get('judge_version') in ('judge-v2','rule-v2','rule-semantic-v2') and (
            frozen.get('answer_revision_id') != refs.get('answer_revision_id')
            or (frozen.get('rubric') or {}).get('rubric_version') != refs.get('rubric_version')):
        raise HTTPException(409, localized_message("errors.the_frozen_submission_version_differs_from_the_goal_review"))


async def assert_goal_sources(session, ws, goal):
    """Check current eligibility without substituting new facts into a frozen plan."""
    if goal.workspace_id != ws.id: raise HTTPException(404, localized_message("errors.learning_goal_not_found"))
    if goal.status != 'ACTIVE' or goal.evidence_status in BAD_SOURCE:
        raise HTTPException(409, localized_message("errors.the_goal_is_paused_or_its_source_needs_review"))
    if goal.gap_type == 'StudyTopic' and goal.source_task_id is None:
        from app.domains.study.practice import owned_session
        await owned_session(session, ws.id, (goal.origin_refs or {}).get('study_session_id'))
    else:
        await assert_assessed_origin(session, ws.id, goal.origin_refs or {})
    source_refs = (goal.meta or {}).get('source_memories', [])
    if not source_refs:
        return
    ref_ids = [r.get('id') for r in source_refs if r.get('id') is not None]
    memories_by_id: dict[int, MemoryItem] = {}
    if ref_ids:
        memories_by_id = {
            row.id: row
            for row in (
                await session.scalars(
                    select(MemoryItem)
                    .where(MemoryItem.id.in_(ref_ids), MemoryItem.workspace_id == ws.id)
                    .execution_options(populate_existing=True)
                )
            ).all()
        }
    for reference in source_refs:
        memory = memories_by_id.get(reference.get('id'))
        if (not memory or memory.revision != reference.get('revision') or memory.status != 'ACTIVE'
                or memory.freshness != 'CURRENT' or memory.confirmed_at is None):
            raise HTTPException(409, localized_message("errors.a_referenced_memory_changed_or_was_withdrawn_review_it"))


def _origin(task):
    observation = (task.content or {}).get('observation') or {}
    return {'exam_id':task.source_exam_id, 'exam_question_id':task.source_exam_question_id,
        'evidence_id':task.source_evidence_id, 'criterion_id':observation.get('criterion_id'),
        'criterion_title':task.source_criterion, 'answer_revision_id':observation.get('answer_revision_id'),
        'rubric_version':observation.get('rubric_version'), 'judge_version':observation.get('judge_version')}


def _build_validated_goal(ws, task, refs, key, evidence, eq, exam) -> LearningGoal:
    if not evidence or evidence.kind != 'EXAM_ANSWER' or not (evidence.meta or {}).get('assessed'):
        raise HTTPException(409, localized_message("errors.complete_a_diagnostic_before_requesting_feedback_a_system_failure"))
    from app.domains.assessment.competency import assessed_observations
    if not assessed_observations([evidence], include_assisted=True):
        raise HTTPException(409, localized_message("errors.the_observation_has_no_valid_score_to_establish_a"))
    if eq is None or exam is None or exam.status != 'COMPLETED':
        raise HTTPException(409, localized_message("errors.the_source_exam_has_no_valid_completion_to_support"))
    ev_meta = evidence.meta or {}
    if (ev_meta.get('exam_id') != exam.id or ev_meta.get('exam_question_id') != eq.id
            or task.source_exam_id != exam.id or ev_meta.get('question_id') != eq.question_id):
        raise HTTPException(409, localized_message("errors.review_the_links_between_the_task_submission_and_evidence"))
    snapshot = eq.frozen_snapshot or {}
    rubric = snapshot.get('rubric') or {}
    if ev_meta.get('judge_version') in ('judge-v2', 'rule-v2', 'rule-semantic-v2') and (
            ev_meta.get('answer_revision_id') != snapshot.get('answer_revision_id')
            or not snapshot.get('answer_revision_id') or ev_meta.get('rubric_version') != rubric.get('rubric_version')):
        raise HTTPException(409, localized_message("errors.the_observed_submission_or_rubric_version_differs_from_the"))
    observation = (task.content or {}).get('observation') or {}
    criteria = rubric.get('criteria') or rubric.get('points') or []
    criterion = next((c for c in criteria if isinstance(c, dict) and
        (c.get('criterion_id') == refs['criterion_id'] if refs['criterion_id'] else c.get('title') == task.source_criterion)), None)
    if criterion is None and snapshot.get('qtype') in ('mcq', 'single_choice', 'multi_choice', 'fill_blank', 'spot_bug'):
        criterion = {'title':task.source_criterion, 'detail':task.acceptance or '解释判断依据和可验证的例子'}
    if criterion is None: raise HTTPException(409, localized_message("errors.the_original_grading_item_could_not_be_linked_to"))
    refs.update(question_id=snapshot.get('question_id', eq.question_id),
        question_version=snapshot.get('question_version'), scoring_run_id=exam.active_scoring_run_id,
        answer_revision_id=snapshot.get('answer_revision_id'),
        rubric_version=rubric.get('rubric_version', 'legacy-unversioned'),
        evidence_ref=evidence.short_code, assistance=deepcopy(ev_meta.get('assistance') or {}),
        independent=ev_meta.get('independent'))
    success = deepcopy(criterion)
    status = 'VALID' if (evidence.meta or {}).get('validation_status') == 'VALID' else 'LEGACY_UNCALIBRATED'
    if not assessed_observations([evidence]): status = 'ASSISTED_OBSERVATION'
    return LearningGoal(workspace_id=ws.id, source_task_id=task.id, origin_key=key,
        origin_refs=refs, skill_ids=[task.skill_id] if task.skill_id else [],
        gap_type=task.gap_type or 'ObservedCriterionGap',
        target_behavior=task.acceptance or f'能够独立解释并验证「{task.source_criterion}」',
        benchmark_version=deepcopy(snapshot.get('job_standard') or {}),
        success_criteria=success, success_criteria_version=digest(success),
        evidence_status=status, status='ACTIVE', plan_revision=1, policy_version=POLICY_VERSION,
        verification=deepcopy(VERIFICATION), meta={'calibration_status':(evidence.meta or {}).get('calibration_status', 'LEGACY_UNCALIBRATED'),
            'source_task_ids':[task.id], 'source_observation':deepcopy(observation), 'source_memories':[]})


async def ensure_goal(session, ws, task):
    if task.workspace_id != ws.id: raise HTTPException(404, localized_message("errors.learning_task_not_found"))
    await _lock_workspace(session, ws)
    refs = _origin(task)
    await _assert_no_dispute(session, ws.id, refs.get('exam_question_id'))
    key = digest(refs if task.source_evidence_id else {'manual_task_id':task.id})
    existing = await session.scalar(select(LearningGoal).where(LearningGoal.workspace_id == ws.id,
        LearningGoal.origin_key == key))
    if existing: return existing
    evidence = await session.scalar(select(Evidence).where(Evidence.id == task.source_evidence_id,
        Evidence.workspace_id == ws.id)) if task.source_evidence_id else None
    source = (await session.execute(select(ExamQuestion, Exam).join(Exam).where(
        ExamQuestion.id == task.source_exam_question_id, Exam.workspace_id == ws.id))).first()
    eq, exam = source if source is not None else (None, None)
    goal = _build_validated_goal(ws, task, refs, key, evidence, eq, exam)
    session.add(goal)
    await session.flush()
    if importlib.util.find_spec('app.domains.learning.memory'):
        from app.domains.learning import memory as learning_memory
        if hasattr(learning_memory, 'attach_learning_context'):
            await learning_memory.attach_learning_context(session, goal)
    return goal


async def ensure_goals_batch(session, ws, tasks, *, evidence_by_id=None, exam=None, eq_by_id=None):
    """Batch version of ensure_goal for multi-task exam planning (eliminates per-task N+1 queries)."""
    if not tasks:
        return []
    await _lock_workspace(session, ws)
    refs_list = [_origin(t) for t in tasks]
    keys = [digest(r if t.source_evidence_id else {'manual_task_id': t.id}) for t, r in zip(tasks, refs_list)]
    eq_ids = {r.get('exam_question_id') for r in refs_list if r.get('exam_question_id') is not None}
    disputed_eq_ids: set[int] = set()
    if eq_ids:
        disputed_rows = (
            await session.scalars(
                select(Event.payload['exam_question_id'].as_integer()).where(
                    Event.workspace_id == ws.id,
                    Event.kind == 'assessment.question_feedback',
                    Event.payload['exam_question_id'].as_integer().in_(eq_ids),
                )
            )
        ).all()
        disputed_eq_ids = {int(x) for x in disputed_rows if x is not None}
    existing_by_key = {
        g.origin_key: g
        for g in (
            await session.scalars(
                select(LearningGoal).where(LearningGoal.workspace_id == ws.id, LearningGoal.origin_key.in_(keys))
            )
        ).all()
    }
    ev_map = {
        ev_id: ev
        for ev_id, ev in (evidence_by_id or {}).items()
        if ev is not None and ev.workspace_id == ws.id
    }
    missing_ev_ids = {t.source_evidence_id for t in tasks if t.source_evidence_id and t.source_evidence_id not in ev_map}
    if missing_ev_ids:
        for ev in (await session.scalars(select(Evidence).where(Evidence.id.in_(missing_ev_ids), Evidence.workspace_id == ws.id))).all():
            ev_map[ev.id] = ev
    scoped_exam = exam if (exam is not None and exam.workspace_id == ws.id) else None
    eq_map = (
        {eq_id: eq for eq_id, eq in (eq_by_id or {}).items() if eq is not None and eq.exam_id == scoped_exam.id}
        if scoped_exam is not None
        else {}
    )
    missing_eq_ids = {t.source_exam_question_id for t in tasks if t.source_exam_question_id and t.source_exam_question_id not in eq_map}
    exams_by_eq_id = {eq_id: scoped_exam for eq_id in eq_map} if scoped_exam is not None else {}
    if missing_eq_ids:
        for row_eq, row_exam in (await session.execute(select(ExamQuestion, Exam).join(Exam).where(
            ExamQuestion.id.in_(missing_eq_ids), Exam.workspace_id == ws.id))).all():
            eq_map[row_eq.id] = row_eq
            exams_by_eq_id[row_eq.id] = row_exam
    created: list[LearningGoal] = []
    results: list[tuple[Any, LearningGoal | None, HTTPException | None]] = []
    for task, refs, key in zip(tasks, refs_list, keys):
        if task.workspace_id != ws.id:
            results.append((task, None, HTTPException(404, localized_message("errors.learning_task_not_found"))))
            continue
        if refs.get('exam_question_id') in disputed_eq_ids:
            results.append((task, None, HTTPException(409, localized_message("errors.the_source_question_or_rubric_is_under_review_new"))))
            continue
        if key in existing_by_key:
            results.append((task, existing_by_key[key], None))
            continue
        try:
            goal = _build_validated_goal(
                ws, task, refs, key, ev_map.get(task.source_evidence_id),
                eq_map.get(task.source_exam_question_id), exams_by_eq_id.get(task.source_exam_question_id),
            )
        except HTTPException as exc:
            results.append((task, None, exc))
            continue
        session.add(goal)
        existing_by_key[key] = goal
        created.append(goal)
        results.append((task, goal, None))
    if created:
        await session.flush()
        if importlib.util.find_spec('app.domains.learning.memory'):
            from app.domains.learning import memory as learning_memory
            if hasattr(learning_memory, 'attach_learning_context'):
                preloaded = (await session.scalars(select(MemoryItem).where(
                    MemoryItem.workspace_id == ws.id, MemoryItem.mtype.in_(learning_memory.LEARNING_TYPES),
                    MemoryItem.status == 'ACTIVE', MemoryItem.freshness == 'CURRENT',
                    MemoryItem.confirmed_at.is_not(None)).order_by(MemoryItem.id.desc()).limit(100))).all()
                for goal in created:
                    await learning_memory.attach_learning_context(session, goal, preloaded_rows=preloaded)
    return results


async def create_activity(session, ws, goal, kind, title, snapshot, question=None, position=0):
    if goal.workspace_id != ws.id: raise HTTPException(404, localized_message("errors.learning_goal_not_found"))
    if kind not in ('CONCEPT', 'PROJECT'): raise HTTPException(422, localized_message("errors.unsupported_activity_type"))
    if goal.evidence_status in BAD_SOURCE: raise HTTPException(409, localized_message("errors.review_the_source_of_this_goal_before_generating_activities"))
    await assert_goal_sources(session, ws, goal)
    content_version = digest({'kind':kind, 'title':title, 'snapshot':snapshot})
    existing = await session.scalar(select(LearningActivity).where(LearningActivity.goal_id == goal.id,
        LearningActivity.workspace_id == ws.id, LearningActivity.content_version == content_version))
    if existing: return existing
    frozen = deepcopy(snapshot)
    spec = frozen.get('assessment_question') or {}
    if question is None:
        if not spec.get('title') or not spec.get('rubric'):
            raise HTTPException(422, localized_message("errors.set_the_activity_question_and_rubric_before_submitting"))
        skill_id = spec.get('skill_id') or (goal.skill_ids[0] if goal.skill_ids else None)
        skill = await session.get(Skill, skill_id) if skill_id else None
        question = Question(workspace_id=ws.id, short_code='LP-' + uuid4().hex[:16], title=spec['title'],
            qtype='open', topic=skill.key if skill else 'general', skill_id=skill_id, skill=skill,
            difficulty=spec.get('difficulty', 3), rubric=deepcopy(spec['rubric']),
            answer_html=spec.get('answer_html'), source_type='LEARNING_PRACTICE',
            canonical_question_id=goal.origin_refs.get('question_id'),
            generation_meta={'assessment_use':'PRACTICE_ONLY','learning_goal_id':goal.id})
        session.add(question)
        await session.flush()
        if question.rubric.get('schema_version') == 2:
            bound = {**question.rubric, 'question_id':question.id,
                'question_version':'learning-question:' + digest({'title':question.title, 'goal':goal.id, 'content':content_version})}
            bound['rubric_version'] = rubric_version(bound)
            question.rubric = validate_rubric(bound)
    if question.workspace_id != ws.id or (question.generation_meta or {}).get('assessment_use') != 'PRACTICE_ONLY':
        raise HTTPException(409, localized_message("errors.use_a_practice_question_from_this_workspace_sealed_exam"))
    frozen['assessment_question'] = question_snapshot(question, goal.benchmark_version)
    frozen.setdefault('prompt', question.title)
    frozen.setdefault('required_output', '提交自己的文字回答；辅助条件与答案一起记录')
    activity = LearningActivity(workspace_id=ws.id, goal_id=goal.id, kind=kind, title=title,
        status='READY', position=position, version=1, content_version=content_version,
        snapshot=frozen, question_id=question.id, meta={})
    session.add(activity)
    await session.flush()
    return activity


def _format_context_notes(notes: str | Iterable[str] | None) -> str:
    if notes is None:
        return ''
    if isinstance(notes, str):
        raw_items: Iterable[object] = [notes]
    elif isinstance(notes, (Mapping, bytes, bytearray)) or not isinstance(notes, Iterable):
        return ''
    else:
        raw_items = notes
    items: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned)
    if not items:
        return ''
    return '\n相关已确认学习背景（不作为本次评分要求）：\n' + '\n'.join(f'- {item}' for item in items)


async def prepare_path(session, ws, task_id):
    await _lock_workspace(session, ws)
    task = await _task(session, ws, task_id)
    goal = await ensure_goal(session, ws, task)
    await assert_goal_sources(session, ws, goal)
    criterion = goal.success_criteria
    title = criterion.get('title') or task.source_criterion
    requirements = criterion.get('required_evidence') or [criterion.get('detail') or title]
    source_snapshot = (
        await session.scalar(select(ExamQuestion.frozen_snapshot).where(ExamQuestion.id == task.source_exam_question_id))
        if criterion.get('score_anchors')
        else None
    )
    for index, (label, instruction) in enumerate([
        ('解释机制', '用自己的话解释该机制的输入、处理与结果。'),
        ('结合情境', '给出一个你明确标为假设的具体情境，解释机制如何满足约束及何时会失效。'),
        ('设计验证', '说明怎样用一个最小例子或检查验证该机制，并说明检查结果能和不能证明什么。'),
    ]):
        prompt = f'围绕「{title}」练习：{instruction}\n请覆盖本次预先确定的要求：' + '；'.join(requirements)
        prompt += _format_context_notes((goal.meta or {}).get('context_notes'))
        # The same disclosed source criterion remains authoritative. These are
        # practice scaffolds, never unseen transfer questions or LLM-authored facts.
        raw = {'max_points':5, 'points':[{'title':f'{title}：{label}', 'detail':'；'.join([*requirements, instruction])}]}
        if criterion.get('score_anchors'):
            rb = deepcopy((source_snapshot or {}).get('rubric') or {})
            if rb.get('schema_version') == 2:
                single = {**deepcopy(criterion), 'title':f'{title}：{label}', 'weight':100,
                    'required_evidence':[*requirements, instruction]}
                single['score_anchors'] = [{**anchor, 'description':anchor['description'] +
                    (' 本练习还要求：' + instruction if anchor['score'] >= 3 else '')}
                    for anchor in single['score_anchors']]
                rb.update(criteria=[single], critical_errors=[e for e in rb.get('critical_errors', [])
                    if e.get('criterion_id') == single['criterion_id']], reference_standard={
                    'alignment_status':'SOURCE_CRITERION_PRACTICE_NOT_HUMAN_REVIEWED', 'sections':[]},
                    calibration_status='AI_DRAFT', coverage_gaps=[*rb.get('coverage_gaps', []),
                    '按原评分项确定性派生练习；尚未人工审核，不能当作新的独立迁移验证。'])
                rb['rubric_version'] = rubric_version(rb)
                raw = rb
        await create_activity(session, ws, goal, 'CONCEPT', f'{index + 1}. {label}：{title}',
            {'prompt':prompt, 'authoring_source':'deterministic_prompt_template',
             'learning_content':{k:task.content[k] for k in ('analogy','example','principles','steps') if k in (task.content or {})},
             'assessment_question':{'title':prompt, 'rubric':raw, 'skill_id':task.skill_id},
             'source_criterion_version':goal.success_criteria_version}, position=index)
    await session.commit()
    return await _pkg().path_view(session, ws, task_id)

