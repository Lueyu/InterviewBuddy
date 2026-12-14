"""学习练习提示记录、提交入测评队列、视图组装与练习结果回写。"""
from __future__ import annotations

from sqlalchemy import func
from app.domains.learning.feedback.activity import BAD_SOURCE, _origin
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from app.ai.eval.rubric_contract import validate_rubric
from app.ai.telemetry.tracing import emit_event
from app.domains.learning.feedback.activity import (
    POLICY_VERSION,
    VERIFICATION,
    _lock_workspace,
    _task,
    assert_goal_sources,
)
from app.models import Event, Exam, ExamAnswer, ExamQuestion, Question, ScoringRun, ScoringStep
from app.models.learning_feedback import LearningActivity, LearningGoal, LearningSubmission
from app.platform.i18n.core import message as localized_message
from app.domains.assessment.versions import digest

def _assistance(activity, ai_declared=False):
    meta = activity.meta or {}
    return {'hint_used':bool(meta.get('hint_used')), 'reference_viewed':bool(meta.get('reference_viewed')),
        'feedback_seen':bool(meta.get('feedback_seen')), 'ai_declared':ai_declared,
        'events':deepcopy(meta.get('assistance_events') or [])}


async def record_assistance(session, ws, activity_id, kind, request_key, expected_activity_revision):
    if kind not in ('HINT', 'REFERENCE'): raise HTTPException(422, localized_message("errors.unknown_assistance_type"))
    await _lock_workspace(session, ws)
    activity = await session.scalar(select(LearningActivity).where(LearningActivity.id == activity_id,
        LearningActivity.workspace_id == ws.id).with_for_update().execution_options(populate_existing=True))
    if activity is None: raise HTTPException(404, localized_message("errors.study_activity_not_found"))
    if activity.version != expected_activity_revision: raise HTTPException(409, localized_message("errors.the_activity_changed_refresh_to_load_its_latest_version"))
    if activity.status in ('DEFERRED','SKIPPED','PAUSED'):
        raise HTTPException(409, localized_message("errors.resume_the_deferred_or_skipped_activity_to_continue"))
    meta = deepcopy(activity.meta or {})
    events = meta.get('assistance_events') or []
    previous = next((event for event in events if event['request_key'] == request_key), None)
    if previous and previous['kind'] != kind: raise HTTPException(409, localized_message("errors.this_assistance_request_id_has_already_been_used_for"))
    if not previous:
        events.append({'kind':kind, 'request_key':request_key, 'at':datetime.now(timezone.utc).isoformat()})
    meta.update(assistance_events=events, **{'hint_used' if kind == 'HINT' else 'reference_viewed':True})
    activity.meta = meta
    goal = await session.get(LearningGoal, activity.goal_id)
    await assert_goal_sources(session, ws, goal)
    if goal.gap_type == 'StudyTopic' and goal.source_task_id is None:
        from app.domains.study.practice import mark_active_retest_help, owned_practice
        study = await owned_practice(session, ws.id, activity.id)
        if study.retest_exam_id:
            await mark_active_retest_help(session, ws, study.retest_exam_id)
        if kind == 'HINT':
            content = activity.snapshot['study_hint']
        else:
            content = activity.snapshot['assessment_question']['answer_html']
            from app.domains.learning.exposure import record_reference_exposure
            question = await session.get(Question, activity.question_id)
            await record_reference_exposure(session, ws, question, source='study_practice_reference')
    elif kind == 'HINT':
        content = '先对照以下已确定要求，补一个具体机制或例子：' + '；'.join(
            goal.success_criteria.get('required_evidence') or [goal.success_criteria.get('detail') or goal.target_behavior])
    else:
        task = await _task(session, ws, goal.source_task_id)
        source = await session.scalar(select(ExamQuestion.frozen_snapshot).join(Exam).where(
            ExamQuestion.id == task.source_exam_question_id, Exam.workspace_id == ws.id))
        from app.domains.study.seven_step_teaching import _strip_html
        content = _strip_html((source or {}).get('answer_html') or '', 20000) or '该来源没有完整参考答案，请以冻结评分要求为准：' + goal.target_behavior
    await session.commit()  # Record exposure before releasing any answer text.
    return {'assistance':_assistance(activity), 'content':content}


async def submit_activity(session, ws, activity, payload, request_key, expected_activity_revision, parent_submission_id=None):
    await _lock_workspace(session, ws)
    activity = await session.scalar(select(LearningActivity).where(LearningActivity.id == activity.id,
        LearningActivity.workspace_id == ws.id).with_for_update().execution_options(populate_existing=True))
    if activity is None: raise HTTPException(404, localized_message("errors.study_activity_not_found"))
    if not isinstance(payload, dict): raise HTTPException(422, localized_message("errors.the_submission_must_be_an_object"))
    request_hash = digest({'payload':payload, 'activity_version':expected_activity_revision, 'parent_submission_id':parent_submission_id})
    previous = await session.scalar(select(LearningSubmission).where(LearningSubmission.workspace_id == ws.id,
        LearningSubmission.activity_id == activity.id, LearningSubmission.request_key == request_key))
    if previous:
        if (previous.meta or {}).get('request_hash', previous.input_hash) != request_hash:
            raise HTTPException(409, localized_message("errors.this_request_already_saved_a_different_submission_use_a"))
        return previous
    if activity.version != expected_activity_revision: raise HTTPException(409, localized_message("errors.the_activity_changed_refresh_to_load_its_latest_version"))
    goal = await session.get(LearningGoal, activity.goal_id)
    if goal.status != 'ACTIVE' or goal.evidence_status in BAD_SOURCE:
        raise HTTPException(409, localized_message("errors.the_goal_is_paused_or_its_source_needs_review_new_feedback_is_on_hold"))
    if activity.status in ('DEFERRED','SKIPPED','PAUSED'):
        raise HTTPException(409, localized_message("errors.resume_the_deferred_or_skipped_activity_to_continue"))
    await assert_goal_sources(session, ws, goal)
    if activity.kind == 'PROJECT':
        from app.domains.project.practice import validate_project_submission
        payload = await validate_project_submission(session, ws, activity, payload)
    input_hash = digest({'payload':payload, 'activity_version':expected_activity_revision, 'parent_submission_id':parent_submission_id})
    text = payload.get('answer_text') if activity.kind == 'PROJECT' else payload.get('text_answer', payload.get('answer_text'))
    if not isinstance(text, str) or not text.strip() or len(text) > 60000:
        raise HTTPException(422, localized_message("errors.enter_1_to_60_000_characters_of_practice_work"))
    if type(payload.get('ai_declared', False)) is not bool: raise HTTPException(422, localized_message("errors.the_ai_assistance_declaration_must_be_a_boolean"))
    parent = None
    if parent_submission_id is not None:
        parent = await session.scalar(select(LearningSubmission).where(LearningSubmission.id == parent_submission_id,
            LearningSubmission.activity_id == activity.id, LearningSubmission.workspace_id == ws.id))
        if parent is None: raise HTTPException(404, localized_message("errors.the_original_submission_does_not_belong_to_this_activity"))
        if activity.latest_submission_id != parent.id: raise HTTPException(409, localized_message("errors.a_newer_submission_is_available_keep_your_edits_and"))
    elif activity.latest_submission_id is not None:
        raise HTTPException(409, localized_message("errors.link_your_revision_to_the_previous_submission"))
    revision = (await session.scalar(select(func.max(LearningSubmission.revision)).where(
        LearningSubmission.activity_id == activity.id)) or 0) + 1
    if goal.gap_type == 'StudyTopic' and goal.source_task_id is None:
        from app.domains.study.practice import sync_card_help
        await sync_card_help(session, ws.id, activity)
    assistance = _assistance(activity, payload.get('ai_declared', False))
    declared = payload.get('assistance') or {}
    if not isinstance(declared, dict): raise HTTPException(422, localized_message("errors.the_assistance_declaration_must_be_an_object"))
    for key, aliases in {'hint_used':('hint_used','used_hint'),
                         'reference_viewed':('reference_viewed','viewed_answer'),
                         'ai_declared':('ai_declared','ai_assisted')}.items():
        for alias in aliases:
            if any(alias in source and type(source[alias]) is not bool for source in (declared, payload)):
                raise HTTPException(422, localized_message("errors.the_assistance_declaration_must_be_a_boolean"))
        assistance[key] = assistance[key] or any(source.get(alias) is True for source in (declared, payload) for alias in aliases)
    assistance['prior_attempt'] = parent is not None
    assistance['source_family_exposed'] = activity.kind == 'CONCEPT'
    submission = LearningSubmission(workspace_id=ws.id, goal_id=goal.id, activity_id=activity.id,
        revision=revision, parent_submission_id=parent_submission_id, request_key=request_key,
        payload=deepcopy(payload), assistance=assistance, input_hash=input_hash,
        activity_version=activity.version, status='QUEUED', meta={'request_hash':request_hash})
    session.add(submission)
    await session.flush()
    question = await session.get(Question, activity.question_id)
    if question is None or question.workspace_id != ws.id: raise HTTPException(409, localized_message("errors.the_frozen_question_for_this_activity_is_unavailable"))
    frozen = deepcopy(activity.snapshot['assessment_question'])
    frozen.update(
        learning_activity_kind=activity.kind,
        learning_submission_id=submission.id,
        learning_activity_id=activity.id,
        assistance=assistance,
        assessment_mode='PRACTICE',
        independence={
            'eligible_for_independent_verification': False,
            'canonical_question_id': frozen.get('canonical_question_id') or question.canonical_question_id or question.id,
            'reason': '学习练习提交不计入独立验证',
        },
    )
    if activity.kind == 'PROJECT':
        frozen.update(project_contract=deepcopy(activity.snapshot.get('project_contract') or payload.get('project_contract') or {}),
            test_evidence=deepcopy(payload.get('test_evidence') or {}),
            project_source_text=payload.get('project_source_text'),
            project_snapshot_id=payload.get('project_snapshot_id'), project_snapshot_hash=payload.get('project_snapshot_hash'))
    exam = Exam(workspace_id=ws.id, title=f'练习反馈：{activity.title}', kind='practice', status='ACTIVE',
        duration_minutes=240, questions=[])
    session.add(exam)
    await session.flush()
    eq = ExamQuestion(exam_id=exam.id, question_id=question.id, question=question, order_no=1,
        creation_snapshot=frozen, answer=ExamAnswer(text_answer=text, revision=1, max_points=frozen['rubric']['max_points']))
    exam.questions.append(eq)
    await session.flush()
    from app.domains.assessment import jobs as assessment_jobs
    run = await assessment_jobs.enqueue(session, ws, exam, mode='PRACTICE')
    submission.exam_id, submission.scoring_run_id = exam.id, run.id
    submission.answer_revision_id = eq.frozen_snapshot['answer_revision_id']
    activity.latest_submission_id, activity.status = submission.id, 'IN_PROGRESS'
    await emit_event(session, ws.id, 'learning.submission_created', {'submission_id':submission.id,
        'goal_id':goal.id, 'activity_id':activity.id, 'revision':revision, 'scoring_run_id':run.id}, 'learning_submission', submission.id)
    await session.flush()
    return submission


def _feedback(result):
    rows = result.get('criterion_scores') or []
    correct, gaps = [], []
    for row in rows:
        if row['score'] > 0:
            correct.append({'criterion_id':row['criterion_id'], 'quotes':row.get('answer_quotes', []),
                'why':row.get('reasoning_summary', ''), 'score':row['score']})
        if row['score'] < 3:
            gaps.append({'criterion_id':row['criterion_id'], 'kind':'MISSING_OR_UNCLEAR',
                'quotes':row.get('answer_quotes', []), 'why':row.get('why_not_higher', ''),
                'minimal_hint':'；'.join(row.get('missing_points') or [])})
    return {'correct':correct, 'gaps':gaps, 'criterion_scores':rows,
        'next_action':'REVISE' if gaps else 'NEW_CONTEXT_RETEST',
        'scope_note':'这是本次练习反馈，辅助情况已记录；没有增加个人能力等级或独立题目覆盖。',
        'versions':{key:result.get(key) for key in ('question_version','rubric_version','judge_version')},
        'project_feedback':result.get('project_feedback'), 'reasoning':result.get('reasoning')}


async def submission_view(session, ws, submission_id, *, include_feedback=True, mark_seen=False):
    submission = await session.scalar(select(LearningSubmission).where(LearningSubmission.id == submission_id,
        LearningSubmission.workspace_id == ws.id).execution_options(populate_existing=True))
    if submission is None: raise HTTPException(404, localized_message("errors.practice_submission_not_found"))
    run = await session.scalar(select(ScoringRun).where(ScoringRun.id == submission.scoring_run_id,
        ScoringRun.workspace_id == ws.id).execution_options(populate_existing=True)) if submission.scoring_run_id else None
    from app.domains.assessment.jobs import view
    task = await view(session, run.id) if run else None
    status = run.status if run else submission.status
    step = await session.scalar(select(ScoringStep).where(ScoringStep.run_id == run.id)) if run else None
    has_feedback = bool(status == 'COMPLETED' and step and step.result_json)
    result = {'id':submission.id, 'submission_id':submission.id, 'activity_id':submission.activity_id,
        'revision':submission.revision, 'parent_submission_id':submission.parent_submission_id,
        'status':status, 'exam_id':submission.exam_id, 'scoring_run_id':submission.scoring_run_id,
        'assistance':submission.assistance, 'has_feedback':has_feedback,
        'can_retry':bool(task and task['can_retry']), 'error':task['error'] if task else None,
        'next_retry_at':task.get('next_retry_at') if task else None,
        'created_at':submission.created_at.isoformat(), 'is_latest':False}
    activity = await session.get(LearningActivity, submission.activity_id)
    result['is_latest'] = activity.latest_submission_id == submission.id
    if include_feedback:
        result['payload'] = submission.payload
        result['feedback'] = _feedback(step.result_json) if has_feedback else None
        if run and step:
            result['assessment'] = {'answer_revision_id': submission.answer_revision_id,
                'question_version': step.input_json.get('question_version'),
                'rubric_version': (step.input_json.get('rubric') or {}).get('rubric_version'),
                'judge_version': step.result_json.get('judge_version') if has_feedback else None,
                'configured_model': (run.meta or {}).get('model'), 'model_fingerprint': run.model_fingerprint,
                'points': step.result_json.get('points') if has_feedback else None}
    if has_feedback and include_feedback and mark_seen:
        await _lock_workspace(session, ws)
        await session.refresh(activity)
        activity.meta = {**(activity.meta or {}), 'feedback_seen':True}
        await session.commit()
    return result


async def path_view(session, ws, task_id):
    task = await _task(session, ws, task_id)
    key = digest(_origin(task) if task.source_evidence_id else {'manual_task_id':task.id})
    goal = await session.scalar(select(LearningGoal).where(LearningGoal.workspace_id == ws.id,
        LearningGoal.origin_key == key))
    output = {'task_id':task.id, 'task_status':task.status, 'goal':None, 'activities':[], 'submissions':[],
        'learning_content':{key:value for key,value in (task.content or {}).items()
            if key in ('analogy','example','principles','steps','verify','source')}}
    if goal is None: return output
    output['goal'] = {key:getattr(goal, key) for key in ('id','target_behavior','status','evidence_status',
        'plan_revision','success_criteria_version','origin_refs','verification','policy_version','benchmark_version')}
    output['goal']['allowed_actions'] = (['prepare'] + (['retest'] if task.status == 'DONE' else ['complete_reading'])
        if goal.status == 'ACTIVE' and goal.evidence_status not in BAD_SOURCE else [])
    activities = (await session.scalars(select(LearningActivity).where(LearningActivity.goal_id == goal.id,
        LearningActivity.workspace_id == ws.id).order_by(LearningActivity.position, LearningActivity.id))).all()
    submissions = (await session.scalars(select(LearningSubmission).where(LearningSubmission.goal_id == goal.id,
        LearningSubmission.workspace_id == ws.id).order_by(LearningSubmission.id.desc()))).all()
    views = {row.id:await submission_view(session, ws, row.id, include_feedback=False) for row in submissions}
    output['submissions'] = list(views.values())
    for activity in activities:
        rb = (activity.snapshot.get('assessment_question') or {}).get('rubric') or {}
        output['activities'].append({'id':activity.id, 'kind':activity.kind, 'title':activity.title,
            'status':activity.status, 'position':activity.position, 'revision':activity.version,
            'content_version':activity.content_version, 'prompt':activity.snapshot.get('prompt', ''),
            'authoring_source':activity.snapshot.get('authoring_source'),
            'required_output':activity.snapshot.get('required_output'),
            'success_criteria':rb.get('criteria') or rb.get('points'),
            'allowed_actions':['submit','hint','reference'] if goal.status == 'ACTIVE' and goal.evidence_status not in BAD_SOURCE
                and activity.status not in ('DEFERRED','SKIPPED','PAUSED') else [],
            'assistance':_assistance(activity), 'latest_submission':views.get(activity.latest_submission_id),
            'content':activity.snapshot.get('learning_content'), 'project_contract':activity.snapshot.get('project_contract')})
    if importlib.util.find_spec('app.domains.learning.memory'):
        from app.domains.learning import memory as learning_memory
        if hasattr(learning_memory, 'extra_path'): output.update(await learning_memory.extra_path(session, goal))
    return output


async def publish_practice(session, ws, exam, run, steps):
    submission = await session.scalar(select(LearningSubmission).where(LearningSubmission.scoring_run_id == run.id,
        LearningSubmission.workspace_id == ws.id).with_for_update())
    if submission is None: raise ValueError('Practice run has no submission binding')
    activity = await session.get(LearningActivity, submission.activity_id)
    goal = await session.get(LearningGoal, submission.goal_id)
    if activity.workspace_id != ws.id or goal.workspace_id != ws.id: raise ValueError('Practice scope mismatch')
    submission.status = 'COMPLETED'
    submission.completed_at = datetime.now(timezone.utc)
    exam.status = 'COMPLETED'
    exam.completed_at = submission.completed_at
    exam.summary = {'mode':'PRACTICE','submission_id':submission.id,'mastery_updated':False}
    from app.domains.learning.task_memory import sync_exam_completion_memory
    await sync_exam_completion_memory(session, ws.id)
    latest = activity.latest_submission_id == submission.id
    if latest and goal.status == 'ACTIVE' and goal.evidence_status not in BAD_SOURCE and activity.status != 'SKIPPED':
        passed = bool(steps) and all(s.result_json.get('criterion_scores') and
            all(c['score'] >= 3 for c in s.result_json['criterion_scores']) and not s.result_json.get('critical_errors') for s in steps)
        assisted = any(submission.assistance.get(key) for key in ('hint_used','reference_viewed','feedback_seen','ai_declared','prior_attempt'))
        activity.status = 'COMPLETED' if passed else 'NEEDS_REVISION'
        meta = deepcopy(activity.meta or {})
        meta['understanding'] = ('ASSISTED_CORRECT' if assisted else 'PRACTICE_CORRECT') if passed else 'UNVERIFIED'
        activity.meta = meta
        # A project artifact cannot establish the author's understanding.
        if activity.kind == 'CONCEPT':
            goal.verification = {**goal.verification, 'understanding':meta['understanding']}
        else:
            goal.verification = {**goal.verification, 'practice':'CODE_REVIEWED' if passed else 'NEEDS_REVISION'}
    await emit_event(session, ws.id, 'learning.feedback_completed', {'submission_id':submission.id,
        'activity_id':activity.id,'goal_id':goal.id,'scoring_run_id':run.id,'is_latest':latest,'mastery_updated':False},
        'learning_submission', submission.id)
    if importlib.util.find_spec('app.domains.learning.memory'):
        from app.domains.learning import memory as learning_memory
        if hasattr(learning_memory, 'on_submission_completed'):
            await learning_memory.on_submission_completed(session, goal, activity, submission, run, steps)
