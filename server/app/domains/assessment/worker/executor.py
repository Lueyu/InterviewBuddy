"""测评打分租约单步执行、有限重试原子发布状态机与全局对账（reconcile）。"""
from __future__ import annotations

from app.domains.assessment.worker.outbox import _DEFAULT_OUTBOX_ROOT, log, outbox_identity, recoverable_pg_outbox_in_session, remove_acknowledged_outbox
import sys
import asyncio
from contextvars import ContextVar
import json
import logging
import os
import time
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.platform.i18n.generation import generation_message, saved_language
from app.platform.i18n.core import message as localized_message
from app.models import AssessmentStepOutbox, CompetencySnapshot, Exam, ScoringRun, ScoringStep, SkillState, Trace, Workspace
from app.ai.telemetry.http_middleware import bind_correlation_context, current_correlation_id, current_trace_id, get_logger
from app.domains.assessment import jobs
from app.ai.eval.rubric_contract import JUDGE_VERSION, AssessmentJudgeError, Judgement, validate_judgement
from app.domains.assessment.versions import digest
from app.domains.bank.practice import is_bank_practice_snapshot
from app.platform.runtime.failure_signals import FailureCode, record_failure
from app.platform.runtime.lease_execution import ConfirmedLease, LostLease, run_with_lease
from app.ai.llm.adapter import AgentAdapter
from app.ai.eval.rubric_judge import judge_frozen_answer
from app.ai.llm.billing import BillingScope
from app.domains.project.runtime_cfg import model_fingerprint

from app.domains.assessment.worker.evaluator import cached_result
from app.domains.assessment.worker.outbox import (
    outbox_path,
    recoverable_outbox,
    recoverable_pg_outbox,
    save_outbox,
    save_pg_outbox,
)

def _pkg():
    return sys.modules[__package__]

_CURRENT_STOP_EVENT: ContextVar[asyncio.Event | None] = ContextVar("_assessment_stop_event", default=None)


def _repair_diagnostic(step):
    """Reuse only a controlled diagnostic from the same frozen input."""
    attempts = step.attempts or []
    prior = attempts[-1] if attempts else {}
    repair = step.error_category if step.repair_count or step.error_category == 'OUTPUT_TRUNCATED' else None
    if not repair and prior.get('outcome') == 'RETRY_AUTHORIZED' and 'prior_input_hash' not in prior:
        prior = attempts[-2] if len(attempts) > 1 else {}
        if prior.get('outcome') in ('INVALID_QUOTE', 'OUTPUT_TRUNCATED'):
            repair = prior['outcome']
    if repair == 'OUTPUT_TRUNCATED' and prior.get('outcome') == repair:
        count = (prior.get('usage') or {}).get('completion_tokens')
        chars = (prior.get('request_meta') or {}).get('output_chars')
        if type(count) is int and count > 0 and type(chars) is int and chars == 0:
            return 'EMPTY_TRUNCATED_OUTPUT'
    return repair


async def execute_claim(claim,worker_id,factory,lease_seconds=45,heartbeat_seconds=10,*,stop_event:asyncio.Event|None=None):
    active_stop = stop_event or _CURRENT_STOP_EVENT.get()
    try:
        async with factory() as session:
            from app.platform.runtime.recovery_control import require_normal
            await require_normal(session)
            if not await jobs.heartbeat(session,claim,lease_seconds):return
            run=await session.get(ScoringRun,claim.run_id)
            run_meta = run.meta or {}
            corr_id = getattr(claim, 'correlation_id', '') or run_meta.get('correlation_id') or current_correlation_id()
            trace_hdr = getattr(claim, 'trace_id', '') or run_meta.get('trace_id') or current_trace_id()
            with bind_correlation_context(corr_id, trace_hdr):
                cfg,_,_=await _pkg().runtime_config(session,claim.workspace_id)
                cfg = jobs.scoring_config(cfg, run_meta.get('scoring_route', 'default'))
                if run.model_fingerprint!=model_fingerprint(cfg) or run.judge_version!=JUDGE_VERSION:
                    await jobs.fail_step(session,claim,AssessmentJudgeError('CONFIG_CHANGED',localized_message('errors.scoring_config_changed_shadow_review')))
                    return
                if run.mode == 'PRACTICE' and not is_bank_practice_snapshot(claim.payload):
                    from fastapi import HTTPException

                    from app.models.learning_feedback import LearningGoal, LearningSubmission
                    from app.domains.learning.feedback import assert_goal_sources
                    submission = await session.scalar(select(LearningSubmission).where(
                        LearningSubmission.scoring_run_id == run.id, LearningSubmission.workspace_id == run.workspace_id))
                    goal = await session.get(LearningGoal, submission.goal_id) if submission else None
                    try:
                        if goal is None:
                            raise HTTPException(409, localized_message("errors.the_practice_source_link_is_missing_and_needs_review"))
                        await assert_goal_sources(session, await session.get(Workspace, run.workspace_id), goal)
                    except HTTPException as error:
                        await jobs.fail_step(session, claim, AssessmentJudgeError('SOURCE_CHANGED', str(error.detail)))
                        return
                step=await session.get(ScoringStep,claim.step_id)
                repair = _repair_diagnostic(step)
                unknown=bool(step.attempts and step.attempts[-1].get('outcome')=='OUTCOME_UNKNOWN')
                local_mirror=_pkg().OUTBOX_ROOT!=_DEFAULT_OUTBOX_ROOT
                path=outbox_path(str(session.get_bind().url),claim) if local_mirror else None
                prefetched_pg=await recoverable_pg_outbox_in_session(session,claim)
                lease=ConfirmedLease.before_rpc(lease_seconds)
                if not await jobs.heartbeat(session,claim,lease_seconds):return
    except asyncio.CancelledError as cancel_exc:
        cancel_msg = str(cancel_exc.args[0]) if cancel_exc.args else ''
        cancel_source = 'USER_CANCELLED' if cancel_msg.upper() == 'USER_CANCELLED' else 'SHUTDOWN_CANCELLED'
        try:
            async with asyncio.timeout(2):
                async with factory() as rel_session:
                    await jobs.release_step(rel_session, claim)
        except Exception as cleanup_exc:
            get_logger('interviewbuddy.assessment_worker').warning(
                'assessment.degraded',
                stage='pre_dispatch_cancel_cleanup',
                reason_code=type(cleanup_exc).__name__,
                run_id=claim.run_id,
                step_id=claim.step_id,
            )
        get_logger('interviewbuddy.assessment_worker').warning(
            'assessment.step.cancelled',
            stage='before_dispatch',
            reason_code=cancel_source,
            outcome='RELEASED_TO_QUEUED',
            run_id=claim.run_id,
            step_id=claim.step_id,
            exam_id=claim.exam_id,
        )
        raise
    active_stop = stop_event or _CURRENT_STOP_EVENT.get()
    if active_stop is not None and active_stop.is_set():
        async with factory() as rel_session:
            await jobs.release_step(rel_session, claim)
        get_logger('interviewbuddy.assessment_worker').info(
            'assessment.step.released_on_shutdown',
            stage='before_dispatch',
            reason_code='SHUTDOWN_CANCELLED',
            run_id=claim.run_id,
            step_id=claim.step_id,
            exam_id=claim.exam_id,
        )
        return
    record_path=None
    identity=None
    dispatch_started=False
    outbox_persisted=False
    published=False
    async def evaluate_and_publish():
        nonlocal record_path,identity,dispatch_started,outbox_persisted,published
        recovered=None
        if local_mirror and path is not None:
            record_path,recovered=recoverable_outbox(path,claim)
            if recovered is not None:
                identity=outbox_identity(record_path)
        if recovered is None:
            pg_identity,pg_recovered=prefetched_pg
            if pg_recovered is not None:
                recovered=pg_recovered
                identity=pg_identity
        if recovered is not None:
            result=recovered
            outbox_persisted=True
        else:
            if unknown:
                raise AssessmentJudgeError('OUTCOME_UNKNOWN','调用结果与费用未知，未自动重复调用；请检查后显式重试')
            dispatch_started=True
            result=await _pkg().evaluate(claim,cfg,repair)
            if lease.remaining()<=0:raise LostLease
            identity=await save_pg_outbox(factory,claim,result)
            outbox_persisted=True
            if local_mirror and path is not None:
                record_path=save_outbox(path,claim,result)
                identity=outbox_identity(record_path)
        lease.publishing=True
        async with factory() as session:
            applied=await jobs.complete_step(session,claim,result,outbox_identity=identity)
        lease.applied=applied
        if applied:
            published=True
        return applied
    async def renew():
        async with factory() as session:return await jobs.heartbeat(session,claim,lease_seconds)
    with bind_correlation_context(corr_id, trace_hdr):
        try:
            applied=await run_with_lease(evaluate_and_publish(),renew,lease,heartbeat_seconds)
            if applied:
                if record_path is not None:
                    await remove_acknowledged_outbox(factory,record_path,identity)
                get_logger('interviewbuddy.assessment_worker').info(
                    'assessment.step.completed',
                    run_id=claim.run_id,
                    step_id=claim.step_id,
                    exam_id=claim.exam_id,
                )
        except LostLease:
            pass
        except asyncio.CancelledError as cancel_exc:
            cancel_msg = str(cancel_exc.args[0]) if cancel_exc.args else ''
            explicit_user_cancel = cancel_msg.upper() == 'USER_CANCELLED'
            shutdown_signaled = active_stop is not None and active_stop.is_set()
            cancel_source = 'USER_CANCELLED' if explicit_user_cancel else 'SHUTDOWN_CANCELLED'
            stage = (
                'post_commit' if (published or lease.applied)
                else 'post_outbox' if outbox_persisted
                else 'in_flight' if dispatch_started
                else 'before_dispatch'
            )
            outcome_label = 'SUCCEEDED' if stage == 'post_commit' else 'RELEASED'
            try:
                async with asyncio.timeout(2):
                    async with factory() as session:
                        step_row = await session.get(ScoringStep, claim.step_id)
                        run_row = await session.get(ScoringRun, claim.run_id)
                        exam_row = await session.get(Exam, claim.exam_id)
                        db_user_cancelled = (
                            (run_row is not None and run_row.status == 'CANCELLED')
                            or (step_row is not None and step_row.status == 'CANCELLED')
                            or (exam_row is not None and exam_row.status == 'ABORTED')
                        )
                        if db_user_cancelled:
                            cancel_source = 'USER_CANCELLED'
                            outcome_label = 'CANCELLED'
                        elif stage == 'post_commit' or (step_row is not None and step_row.status == 'SUCCEEDED'):
                            stage = 'post_commit'
                            outcome_label = 'SUCCEEDED'
                        elif stage in ('before_dispatch', 'post_outbox'):
                            if not explicit_user_cancel or shutdown_signaled:
                                await jobs.release_step(session, claim)
                                outcome_label = 'OUTBOX_RETAINED' if stage == 'post_outbox' else 'RELEASED_TO_QUEUED'
                            else:
                                await jobs.fail_step(
                                    session,
                                    claim,
                                    AssessmentJudgeError(
                                        'USER_CANCELLED',
                                        '任务已被用户撤销',
                                        request_meta={'cancel_source': 'USER_CANCELLED', 'stage': stage},
                                    ),
                                )
                                outcome_label = 'USER_CANCELLED'
                        else:
                            err_msg = (
                                '评分任务已被用户撤销，在途调用结果与费用未知；请检查后决定是否重试'
                                if cancel_source == 'USER_CANCELLED'
                                else '后台任务已中断，调用结果与费用未知；请检查后显式重试'
                            )
                            await jobs.fail_step(
                                session,
                                claim,
                                AssessmentJudgeError(
                                    'OUTCOME_UNKNOWN',
                                    err_msg,
                                    request_meta={'cancel_source': cancel_source, 'stage': stage},
                                ),
                            )
                            outcome_label = 'OUTCOME_UNKNOWN'
            except Exception as cleanup_exc:
                record_failure(FailureCode.OUTBOX_RETAINED)
                get_logger('interviewbuddy.assessment_worker').warning(
                    'assessment.degraded',
                    stage='cancel_cleanup',
                    reason_code=type(cleanup_exc).__name__,
                    run_id=claim.run_id,
                    step_id=claim.step_id,
                )
            get_logger('interviewbuddy.assessment_worker').warning(
                'assessment.step.cancelled',
                stage=stage,
                reason_code=cancel_source,
                outcome=outcome_label,
                run_id=claim.run_id,
                step_id=claim.step_id,
                exam_id=claim.exam_id,
            )
            raise
        except Exception as exc:
            has_pg_outbox=isinstance(identity,dict) and identity.get('storage')=='postgresql'
            has_local_outbox=record_path is not None or (path is not None and path.exists())
            if (has_local_outbox or has_pg_outbox) and not isinstance(exc,AssessmentJudgeError):
                record_failure(FailureCode.OUTBOX_RETAINED)
            else:
                async with factory() as session:await jobs.fail_step(session,claim,exc)


PUBLICATION_MAX_ATTEMPTS=3
PUBLICATION_LEASE_SECONDS=60


def _publication_state(run):
    return deepcopy((run.meta or {}).get('publication') or {'attempt_count':0,'attempts':[]})


async def _finalize_non_success_trace(session, run, *, fail_reason: str | None = None):
    if not getattr(run, 'trace_id', None):
        return
    trace = await session.get(Trace, run.trace_id)
    if trace is None or trace.status != 'RUNNING':
        return
    from app.ai.telemetry.tracing import finish_trace
    await finish_trace(session, trace, 'FAILED', fail_reason=fail_reason)


def _stop_publication(run,exam,state):
    state.update(status='FAILED',next_retry_at=None,lease_expires_at=None,token=None)
    run.meta={**(run.meta or {}),'publication':state}
    run.status='FAILED';run.error_category='PUBLICATION_FAILED'
    run.error='本次报告发布连续失败，成功评分已保存；可手动重试发布，无需重评成功题目'
    exam.status='SCORING_FAILED';exam.score=None;exam.gained_points=None
    exam.summary={'score':None,'scoring_task_id':run.id,'publication_failed':True,'scoring_failed':[]}


def _begin_publication(run,exam):
    """Reserve a finite durable publication attempt before its transaction.

    This is independent of model attempts. A crashed publisher leaves a lease;
    the next publisher records the unknown outcome and obeys the same bound.
    """
    at=jobs.now();state=_publication_state(run)
    if state.get('status')=='RUNNING':
        expiry=state.get('lease_expires_at')
        if expiry and datetime.fromisoformat(expiry)>at:return None
        state['attempts']=[{**a,'outcome':'OUTCOME_UNKNOWN','ended_at':at.isoformat()}
            if a.get('token')==state.get('token') else a for a in state.get('attempts',[])]
    retry=state.get('next_retry_at')
    if retry and datetime.fromisoformat(retry)>at:return None
    if state.get('attempt_count',0)>=PUBLICATION_MAX_ATTEMPTS:
        _stop_publication(run,exam,state);return None
    token=uuid4().hex;count=state.get('attempt_count',0)+1
    state.update(status='RUNNING',attempt_count=count,token=token,next_retry_at=None,
                 lease_expires_at=(at+timedelta(seconds=PUBLICATION_LEASE_SECONDS)).isoformat())
    state['attempts']=[*state.get('attempts',[]),{'attempt':count,'token':token,'outcome':'RUNNING','at':at.isoformat()}]
    run.meta={**(run.meta or {}),'publication':state};run.status='RUNNING';run.updated_at=at
    return token


async def _record_publication_failure(factory,run_id,token):
    async with factory() as session:
        run,exam=await jobs.lock_run(session,run_id)
        if not run or run.status not in jobs.ACTIVE:return
        state=_publication_state(run)
        if state.get('token')!=token:return
        at=jobs.now()
        state['attempts']=[{**a,'outcome':'PUBLICATION_FAILED','ended_at':at.isoformat()}
            if a.get('token')==token else a for a in state.get('attempts',[])]
        if state['attempt_count']>=PUBLICATION_MAX_ATTEMPTS:
            _stop_publication(run,exam,state)
            await _finalize_non_success_trace(session, run, fail_reason=run.error)
        else:
            retry=at+timedelta(seconds=min(120,5*2**state['attempt_count']))
            state.update(status='RETRY_WAIT',next_retry_at=retry.isoformat(),token=None,lease_expires_at=None)
            run.meta={**(run.meta or {}),'publication':state};run.status='RETRY_WAIT'
            run.error_category='PUBLICATION_FAILED';run.error='报告发布暂时失败，成功评分已保存；稍后仅重试发布'
            exam.status='SCORING_RETRY_WAIT';exam.score=None;exam.gained_points=None
            exam.summary={'score':None,'scoring_task_id':run.id,'publication_failed':True,'scoring_failed':[]}
        run.updated_at=at
        await session.commit()


async def _publish(factory,run_id,token):
    async with factory() as session:
        run,exam=await jobs.lock_run(session,run_id)
        if not run or run.status not in jobs.ACTIVE:return
        publication=_publication_state(run)
        if (publication.get('token')!=token or publication.get('status')!='RUNNING'
                or datetime.fromisoformat(publication['lease_expires_at'])<=jobs.now()):return
        if run.mode not in ('OFFICIAL', 'PRACTICE') or exam.kind == Exam.KIND_VOICE_MOCK:
            run.status='NEEDS_REVIEW';run.error_category='NON_OFFICIAL_PUBLICATION'
            run.error=localized_message('errors.non_official_publication_no_auto_publish')
            await _finalize_non_success_trace(session, run, fail_reason=run.error);await session.commit();return
        if exam.active_scoring_run_id!=run.id or exam.scoring_generation!=run.generation or exam.status=='ABORTED':
            run.status='CANCELLED'
            await _finalize_non_success_trace(session, run, fail_reason='CANCELLED');await session.commit();return
        rows=(await session.scalars(select(ScoringStep).where(ScoringStep.run_id==run.id)
            .order_by(ScoringStep.order_no).with_for_update())).all()
        if not rows or any(s.status!='SUCCEEDED' for s in rows):return
        # The complete report and all derived side effects are one transaction.
        # Its finite attempt reservation above remains durable after rollback.
        from app.domains.assessment import exam_hooks
        by_id={eq.id:eq for eq in exam.questions}
        for step in rows:jobs.apply_result(by_id[step.exam_question_id].answer,step.result_json)
        exam.total_points=sum(s.result_json['max_points'] for s in rows)
        exam.gained_points=sum(s.result_json['points'] for s in rows)
        exam.score=round(100*exam.gained_points/exam.total_points,1) if exam.total_points else 0
        ws=await session.get(Workspace,run.workspace_id);trace=await session.get(Trace,run.trace_id)
        bank_practice = run.mode == 'PRACTICE' and all(is_bank_practice_snapshot(s.input_json) for s in rows)
        if run.mode == 'PRACTICE':
            if bank_practice:
                exam.status = 'COMPLETED'
                exam.completed_at = jobs.now()
                exam.summary = {'mode': 'PRACTICE', 'mastery_updated': False}
                from app.domains.learning.task_memory import sync_exam_completion_memory
                await sync_exam_completion_memory(session, ws.id)
            else:
                from app.domains.learning.feedback import publish_practice
                await publish_practice(session, ws, exam, run, rows)
            from app.ai.telemetry.tracing import finish_trace
            await finish_trace(session, trace, 'SUCCESS', 0)
        else:
            await exam_hooks.finalize_exam(session,ws,exam,trace,time.perf_counter())
            states=(await session.scalars(select(SkillState).where(SkillState.workspace_id==ws.id))).all()
            session.add(CompetencySnapshot(workspace_id=ws.id,trigger='exam_completed',trigger_ref=f'scoring:{run.id}',
                evidence_count=sum(s.evidence_coverage or 0 for s in states),model_version='observation-v2-heuristic',
                skills=[{k:getattr(s,k) for k in ('skill_id','estimated_level','confidence','status','evidence_coverage','model_version')} for s in states]))
        run.status='COMPLETED';run.completed_at=jobs.now();run.error=None;run.error_category=None
        publication['attempts']=[{**a,'outcome':'SUCCEEDED','ended_at':jobs.now().isoformat()}
            if a.get('token')==token else a for a in publication.get('attempts',[])]
        publication.update(status='COMPLETED',token=None,lease_expires_at=None,next_retry_at=None)
        run.meta={**(run.meta or {}),'publication':publication}
        await session.flush()
        run.report=({'mode':'PRACTICE','exam_id':exam.id,'mastery_updated':False,
            'submission_id':(exam.summary or {}).get('submission_id'),
            'questions':[s.result_json for s in rows]} if run.mode == 'PRACTICE' and not bank_practice
            else deepcopy(await exam_hooks.render_exam_report(session,ws,exam.id)))
        await session.commit()
        try:
            from app.ai.rsi.online_judge import enqueue_rsi_eval_job

            async with factory.begin() as eval_session:
                await enqueue_rsi_eval_job(
                    target_kind="exam_scoring",
                    target_id=f"scoring_run:{run.id}",
                    workspace_id=ws.id,
                    session=eval_session,
                    payload_snapshot={
                        "run_id": str(run.id),
                        "exam_id": exam.id,
                        "mode": run.mode,
                        "score": exam.score,
                        "gained_points": exam.gained_points,
                        "total_points": exam.total_points,
                        "step_results": [
                            {
                                "order_no": s.order_no,
                                "points": (s.result_json or {}).get("points"),
                                "max_points": (s.result_json or {}).get("max_points"),
                                "verdict": (s.result_json or {}).get("verdict"),
                            }
                            for s in rows[:12]
                        ],
                    },
                )
        except Exception as exc:
            get_logger('interviewbuddy.assessment_worker').warning(
                'assessment.degraded',
                stage='enqueue_online_eval',
                reason_code=type(exc).__name__,
                run_id=str(run.id),
            )


async def reconcile(factory):
    async with factory() as session:
        from app.platform.runtime.recovery_control import require_normal
        await require_normal(session)
        ids=(await session.scalars(select(ScoringRun.id).where(ScoringRun.status.in_(jobs.ACTIVE)))).all()
    for run_id in ids:
        publication_token=None
        async with factory() as session:
            run,exam=await jobs.lock_run(session,run_id)
            if not run or run.status not in jobs.ACTIVE:continue
            if run.mode not in ('OFFICIAL', 'PRACTICE'):
                run.status='NEEDS_REVIEW';run.error_category='NON_OFFICIAL_PUBLICATION'
                run.error=localized_message('errors.non_official_publication_no_auto_publish')
                await _finalize_non_success_trace(session, run, fail_reason=run.error);await session.commit();continue
            if exam.active_scoring_run_id!=run.id or exam.scoring_generation!=run.generation or exam.status=='ABORTED':
                run.status='CANCELLED'
                await _finalize_non_success_trace(session, run, fail_reason='CANCELLED');await session.commit();continue
            rows=(await session.scalars(select(ScoringStep).where(ScoringStep.run_id==run.id)
                .order_by(ScoringStep.order_no).with_for_update())).all()
            if not rows:continue
            jobs.expire_abandoned_local_steps(run, [s for s in rows if s.status in jobs.ACTIVE], jobs.now())
            pending=[s for s in rows if s.status in jobs.ACTIVE]
            if pending:
                waiting=all(s.status=='RETRY_WAIT' for s in pending)
                run.status='RETRY_WAIT' if waiting else 'RUNNING'
                exam.status='SCORING_RETRY_WAIT' if waiting else 'SCORING'
                await session.commit();continue
            failed=[s for s in rows if s.status!='SUCCEEDED']
            if failed:
                review=any(s.error_category in ('INVALID_JSON','INVALID_SCHEMA','INVALID_QUOTE','INVALID_CITATION','INVALID_RESPONSE','OUTPUT_TRUNCATED') for s in failed)
                run.status='NEEDS_REVIEW' if review else 'FAILED';exam.status='NEEDS_REVIEW' if review else 'SCORING_FAILED'
                run.error_category=failed[0].error_category;run.error=failed[0].error
                exam.score=None;exam.gained_points=None
                exam.summary={'score':None,'scoring_failed':[s.order_no for s in failed],'scoring_task_id':run.id}
                failed_snapshot=[(s.order_no, s.error_category, s.error) for s in failed[:8]]
                ws_id=run.workspace_id
                run_code=str(run.id)
                err_cat=str(failed[0].error_category or 'SCORING_FAILED')
                await _finalize_non_success_trace(session, run, fail_reason=run.error or err_cat)
                await session.commit()
                try:
                    from app.ai.telemetry.diagnostics import record_diagnostic
                    from app.models.system_diagnostic import SystemDiagnostic

                    await record_diagnostic(
                        category=SystemDiagnostic.CATEGORY_EXAM_SCORING,
                        outcome=SystemDiagnostic.OUTCOME_FAILED,
                        severity='warning' if review else 'critical',
                        workspace_id=ws_id,
                        source_task_id=f'scoring_run:{run_code}',
                        error_code=err_cat[:64],
                        session_factory=factory,
                        summary={
                            'run_id': run_code,
                            'exam_id': exam.id,
                            'run_status': run.status,
                            'failed_step_count': len(failed),
                            'failed_orders': [o for o, _, _ in failed_snapshot],
                        },
                        repro_payload={
                            'input': {'exam_id': exam.id, 'run_id': run_code, 'mode': run.mode},
                            'validation': [
                                {'passed': False, 'order_no': o, 'error_category': ec, 'error': str(e or '')[:300]}
                                for o, ec, e in failed_snapshot
                            ],
                        },
                    )
                except Exception as exc:
                    get_logger('interviewbuddy.assessment_worker').warning(
                        'assessment.degraded',
                        stage='record_scoring_diagnostic',
                        reason_code=type(exc).__name__,
                        run_id=run_code,
                    )
                continue
            publication_token=_begin_publication(run,exam)
            if publication_token is None and run.status == 'FAILED':
                await _finalize_non_success_trace(session, run, fail_reason=run.error)
            await session.commit()
        if publication_token:
            try:
                await _pkg()._publish(factory,run_id,publication_token)
            except Exception:
                # Never expose SQL parameters, private responses or exception text.
                try:await _record_publication_failure(factory,run_id,publication_token)
                except Exception:log.warning('grading publication recovery pending run=%s; durable lease retained',run_id)
