"""Durable grading claims. LLM work must happen after these transactions close."""
import os
import random
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from uuid import uuid4

from sqlalchemy import select

from app.ai.eval.rubric_contract import JUDGE_VERSION
from app.ai.eval.rubric_judge import JUDGE_PROMPT_VERSION
from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
from app.ai.telemetry.tracing import emit_event, finish_trace, start_trace
from app.domains.assessment.runtime_cfg import runtime_config
from app.domains.assessment.versions import digest, ensure_revision, question_snapshot
from app.domains.bank.practice import is_bank_practice_snapshot
from app.domains.project.runtime_cfg import model_fingerprint
from app.models import AnalysisStep, Exam, ExamAnswer, ScoringRun, ScoringStep, Trace, Workspace
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import request_language
from app.platform.runtime import job_queue as jq

ACTIVE=('QUEUED','RUNNING','RETRY_WAIT')
LOCAL_GRADING_IDLE = timedelta(minutes=2)
LOCAL_RETRY_LIMIT = timedelta(minutes=10)
TERMINAL=('COMPLETED','CANCELLED','FAILED','NEEDS_REVIEW')

_LLM_WORKER_POOL = (
    jq.PoolSlotSpec(ScoringStep.status, ('RUNNING',), ScoringStep.lease_expires_at, ScoringRun.workspace_id, join_target=ScoringRun, join_on=ScoringStep.run_id == ScoringRun.id),
    jq.PoolSlotSpec(AnalysisStep.status, ('RUNNING',), AnalysisStep.lease_expires_at, AnalysisStep.workspace_id),
)

def now():return jq.utcnow()


@lru_cache(maxsize=1)
def _process_nonce(pid):
    # Re-key after a fork. Neither PIDs nor credentials enter the run metadata.
    return uuid4().hex


def browser_owner(epoch):
    return f"local-byok-{_process_nonce(os.getpid())}-{epoch}"


def _execution_meta(cfg):
    from app.platform.runtime.local_byok import get_request_local_byok

    local = cfg.get("source") == "local_byok" and get_request_local_byok() is not None
    epoch = uuid4().hex if local else None
    return {"ephemeral_local_byok": local, "local_grading_epoch": epoch,
            "local_grading_owner": browser_owner(epoch) if local else None}


def current_browser_run(run, epoch, owner):
    meta = run.meta or {}
    return (run.status in ACTIVE and meta.get("ephemeral_local_byok")
            and (meta.get("local_grading_epoch") or "") == epoch
            and meta.get("local_grading_owner") in (None, owner))


def scoring_route(inputs):
    # Only a held-out open/code retest in this flow can publish new competency evidence.
    return 'study_strong' if any(p.get('study_practice_id') and p.get('qtype') in ('open', 'code', 'case_proposal')
                                 for _, p in inputs) else 'default'


def scoring_config(base, route):
    if route != 'study_strong':
        return base
    if base.get('source') in ('local_byok', 'edge_daemon'):
        return base if base.get('model') and base.get('api_key') else {'provider': '', 'model': '', 'base_url': '', 'api_key': ''}
    if base.get('source') in ('byok', 'none', 'shared'):
        from app.config import get_settings
        selected = get_settings().study_strong_model
        if selected and base.get('source') != 'none' and base.get('model') == selected:
            return base
        return {'provider': '', 'model': '', 'base_url': '', 'api_key': ''}
    from app.domains.study.routing_policy import profile
    return profile(base, 'strong') or {'provider': '', 'model': '', 'base_url': '', 'api_key': ''}


async def enqueue(session, ws, exam, *, mode='OFFICIAL'):
    if exam.workspace_id!=ws.id:raise ValueError('考试不属于当前工作空间')
    if exam.kind == Exam.KIND_VOICE_MOCK:
        raise ValueError('语音练习尚未接入统一正式评估，不能发布评分证据')
    if mode not in ('OFFICIAL', 'PRACTICE') or (mode == 'PRACTICE') != (exam.kind == 'practice'):
        raise ValueError('评分模式与答卷用途不一致')
    existing=await session.get(ScoringRun,exam.active_scoring_run_id) if exam.active_scoring_run_id else None
    if existing:
        if existing.workspace_id!=ws.id or existing.exam_id!=exam.id:raise ValueError('任务作用域不匹配')
        return existing
    cfg,_,_=await runtime_config(session,ws.id)
    language = request_language()
    inputs=[]
    for eq in exam.questions:
        from fastapi import HTTPException
        if eq.frozen_snapshot and (not eq.frozen_snapshot.get('question_version')
                or not (eq.frozen_snapshot.get('rubric') or {}).get('rubric_version')
                or not eq.frozen_snapshot.get('answer_revision_id')):
            raise HTTPException(409,localized_message("errors.the_scoring_version_for_this_older_submission_cannot_be"))
        if not eq.creation_snapshot and not eq.frozen_snapshot:
            raise HTTPException(409,localized_message("errors.this_older_exam_has_no_frozen_question_and_rubric"))
        revision=await ensure_revision(session,eq)
        if (eq.creation_snapshot or {}).get('study_practice_id'):
            paper_type = eq.creation_snapshot['qtype']
            sa = revision.payload.get('structured_answer') or {}
            unanswered = (
                (paper_type in ('mcq', 'single_choice') and revision.payload.get('choice_index') is None)
                or (paper_type == 'multi_choice' and not (sa.get('choice_indices') or []))
                or (paper_type == 'fill_blank' and not any(str(b).strip() for b in (sa.get('blanks') or [])))
                or (paper_type == 'spot_bug' and revision.payload.get('choice_index') is None and sa.get('choice_index') is None and not (revision.payload.get('text_answer') or '').strip())
                or (paper_type in ('open', 'code', 'case_proposal') and not (revision.payload.get('text_answer') or '').strip())
            )
            if unanswered:
                raise HTTPException(422, localized_message("errors.submit_your_own_answer_before_retesting_unanswered_learning_goals"))
        if not eq.frozen_snapshot:
            base=deepcopy(eq.creation_snapshot or question_snapshot(eq.question))
            if base.get('interview_set'):
                base.update(assessment_mode='PRACTICE', independence={
                    'eligible_for_independent_verification': False,
                    'canonical_question_id': base.get('canonical_question_id'),
                    'reason': '面经集试卷用于练习，不计入独立验证',
                })
            elif mode == 'OFFICIAL' or is_bank_practice_snapshot(base):
                from app.domains.learning.exposure import independence_snapshot
                independence, assistance = await independence_snapshot(session, ws.id, exam, eq, base)
                base.update(independence=independence, assistance=assistance, assessment_mode=mode)
            else:
                assistance = dict(base.get('assistance') or {})
                base.update(
                    assessment_mode=mode,
                    assistance=assistance,
                    independence={
                        'eligible_for_independent_verification': False,
                        'canonical_question_id': base.get('canonical_question_id'),
                        'reason': '练习模式不计入独立验证',
                    },
                )
            eq.frozen_snapshot={**base,'submitted_answer':deepcopy(revision.payload),
                'answer_revision_id':revision.id,'answer_revision':revision.revision,'answer_hash':revision.content_hash}
        frozen=deepcopy(eq.frozen_snapshot)
        if frozen.get('qtype') in ('open', 'code', 'case_proposal') and (frozen.get('rubric') or {}).get('schema_version')!=2:
            raise HTTPException(409,localized_message("errors.the_old_open_ended_rubric_is_incompatible_with_the"))
        frozen.setdefault('answer_revision_id',revision.id)
        inputs.append((eq,{**frozen, 'generation_language': language}))
    route = scoring_route(inputs)
    cfg = scoring_config(cfg, route)
    exam.scoring_generation=(exam.scoring_generation or 0)+1
    trace=await start_trace(session,ws.id,'assessment_scoring',f'评分：{exam.title}',trigger='user',trigger_ref=f'exam:{exam.id}')
    run_meta = {'scoring_route':route,'model':cfg.get('model'),'provider':cfg.get('provider'),'cost_known':False,
                'raw_response_visibility':'private_database_only','prompt_version':JUDGE_PROMPT_VERSION,
                'version_semantics':{
                    'question_version':'outer immutable question snapshot fingerprint, including rubric and question metadata',
                    'rubric.question_version':'question material identity bound by the rubric author/compiler; not the outer snapshot hash'},
                'question_count':len(inputs),
                **_execution_meta(cfg)}
    if corr_id := current_correlation_id():
        run_meta['correlation_id'] = corr_id
    if trace_hdr := current_trace_id():
        run_meta['trace_id'] = trace_hdr
    run=ScoringRun(exam_id=exam.id,workspace_id=ws.id,generation=exam.scoring_generation,
        status='QUEUED',mode=mode,judge_version=JUDGE_VERSION,model_fingerprint=model_fingerprint(cfg),
        input_hash=digest([i for _,i in inputs]),trace_id=trace.id,
        meta=run_meta)
    session.add(run);await session.flush();exam.active_scoring_run_id=run.id
    for eq,payload in inputs:
        session.add(ScoringStep(run_id=run.id,exam_question_id=eq.id,order_no=eq.order_no,
            input_json=payload,input_hash=digest({'input':payload,'judge':JUDGE_VERSION,'model':run.model_fingerprint})))
    exam.status='SCORING';exam.score=None;exam.gained_points=None;exam.completed_at=None
    exam.submitted_at=exam.submitted_at or now()
    exam.summary={'scoring_task_id':run.id,'score':None,'scoring_failed':[]}
    await emit_event(session,ws.id,'exam.scoring_queued',{'exam_id':exam.id,'run_id':run.id,'generation':run.generation},'exam',exam.id)
    await session.flush()
    return run


def ack(run):
    state={'FAILED':'SCORING_FAILED','NEEDS_REVIEW':'NEEDS_REVIEW','RETRY_WAIT':'SCORING_RETRY_WAIT','CANCELLED':'ABORTED'}.get(run.status,'SCORING')
    return {'exam_id':run.exam_id,'task_id':run.id,'status':state,'report_url':f'/api/v1/exams/{run.exam_id}/report'}


@dataclass(frozen=True)
class Claim:
    step_id:int
    run_id:int
    exam_id:int
    workspace_id:int
    generation:int
    owner:str
    fencing_token:int
    input_hash:str
    payload:dict
    correlation_id:str=''
    trace_id:str=''


async def lock_run(session, run_id, *, skip_locked=False):
    """Common row order: Workspace -> Exam -> Run -> Step -> Answer.

    Read identity without a lock, then recheck it after acquiring parents. API
    callers may already own Workspace/Exam locks; this helper never asks them
    for the global dispatch lock after acquiring a parent row.
    """
    identity=(await session.execute(select(ScoringRun.workspace_id,ScoringRun.exam_id)
        .where(ScoringRun.id==run_id))).first()
    if identity is None:return None,None
    workspace_id,exam_id=identity
    workspace=await session.scalar(select(Workspace.id).where(Workspace.id==workspace_id)
        .with_for_update(skip_locked=skip_locked))
    if workspace is None:return None,None
    exam=await session.scalar(select(Exam).where(Exam.id==exam_id,Exam.workspace_id==workspace_id)
        .with_for_update(of=Exam,skip_locked=skip_locked).execution_options(populate_existing=True))
    if exam is None:return None,None
    run=await session.scalar(select(ScoringRun).where(ScoringRun.id==run_id,
        ScoringRun.workspace_id==workspace_id,ScoringRun.exam_id==exam_id)
        .with_for_update(skip_locked=skip_locked).execution_options(populate_existing=True))
    return run,exam


def expire_abandoned_local_steps(run, pending, at):
    """Called under the reconciliation locks. No worker can recreate a browser key."""
    if not (run.meta or {}).get("ephemeral_local_byok") or not pending:
        return
    cutoff = at - LOCAL_GRADING_IDLE
    if run.updated_at > cutoff or any(
        (s.lease_expires_at and s.lease_expires_at > cutoff)
        or (s.next_retry_at and s.next_retry_at > cutoff)
        or s.updated_at > cutoff
        for s in pending
    ):
        return
    interrupt_local_steps(pending, at)


def interrupt_local_steps(pending, at):
    """Preserve terminal results. Never silently replay a possibly billed call."""
    uncertain = any(step.status == "RUNNING" for step in pending)
    message = "本地评分中断，已完成的题目会保留。请使用相同的模型配置重试。"
    if uncertain:
        message += "中断前的模型调用可能已计费。"
    for step in pending:
        if step.status == "RUNNING":
            step.attempts = [*step.attempts, {
                "attempt": step.attempt_count, "outcome": "OUTCOME_UNKNOWN", "at": at.isoformat(),
                "reason": "local grading lease expired; provider billing may have occurred",
            }]
        step.error_category = "LOCAL_GRADING_INTERRUPTED"
        step.error = message
        jq.revoke_fenced_lease(step, status="FAILED", at=at, bump_fencing=True, clear_next_retry=True)


async def claim_step(session, owner, lease_seconds=45, at=None, *, only_run_id: int | None = None, local_epoch: str | None = None, max_concurrency: int | None = None, workspace_max_concurrency: int | None = None):
    at = at or now()
    decision = None
    if only_run_id is None or max_concurrency is not None or workspace_max_concurrency is not None:
        policy = jq.resolve_concurrency_policy(max_concurrency=max_concurrency, workspace_max_concurrency=workspace_max_concurrency, pool_key=jq.POOL_KEY_LLM_WORKERS)
        decision = await jq.acquire_claim_admission(session, _LLM_WORKER_POOL, at=at, policy=policy)
        if not decision.admitted:
            await session.commit(); return None
    q = select(ScoringStep.id, ScoringRun.id).join(ScoringRun, ScoringStep.run_id == ScoringRun.id).where(
        ScoringRun.status.in_(ACTIVE), jq.claimable_step_predicate(ScoringStep.status, ScoringStep.next_retry_at, ScoringStep.lease_expires_at, at=at))
    if only_run_id is not None:
        q = q.where(ScoringRun.id == only_run_id)
    else:
        q = q.where(ScoringRun.meta['ephemeral_local_byok'].astext.is_distinct_from('true'))
    if decision is not None and decision.saturated_workspaces:
        q = q.where(ScoringRun.workspace_id.notin_(decision.saturated_workspaces))
    # Discover candidates unlocked & bounded, then lock in canonical Workspace -> Exam -> Run -> Step order.
    rows = (await session.execute(q.order_by(ScoringRun.id, ScoringStep.order_no).limit(50))).all()
    for step_id, run_id in rows:
        run, exam = await lock_run(session, run_id, skip_locked=True)
        if not run or run.status not in ACTIVE or exam.active_scoring_run_id != run.id or \
            exam.scoring_generation != run.generation or exam.status in ('ABORTED', 'COMPLETED'): continue
        if local_epoch is not None:
            # Multiple API processes may observe the same rescore. Serialize the
            # entire browser run and reject tasks left behind by a route switch.
            if only_run_id != run.id or not current_browser_run(run, local_epoch, owner):
                break
            if await session.scalar(select(ScoringStep.id).where(ScoringStep.run_id == run.id, ScoringStep.status == 'RUNNING').limit(1)):
                break
            # Pre-upgrade runs have no reservation. Retain their first owner even
            # between steps and during provider backoff, when step leases are clear.
            if not run.meta.get('local_grading_owner'):
                run.meta = {**run.meta, 'local_grading_owner': owner}
        if only_run_id is None and (run.meta or {}).get('ephemeral_local_byok'):
            continue
        step = await session.scalar(jq.skip_locked_candidates(select(ScoringStep).where(ScoringStep.id == step_id, ScoringStep.run_id == run.id), ScoringStep).execution_options(populate_existing=True))
        if not step or step.status not in ('QUEUED', 'RETRY_WAIT', 'RUNNING') or (step.next_retry_at and step.next_retry_at > at): continue
        if step.status == 'RUNNING':
            # Heartbeats do not take the claim admission lock. Recheck after
            # acquiring the row, since a renewal may have committed after scan.
            if not jq.is_lease_expired(step.lease_expires_at, at): continue
            step.retry_count += 1
            step.attempts = [*step.attempts, {'attempt': step.attempt_count, 'outcome': 'OUTCOME_UNKNOWN',
                'at': at.isoformat(), 'reason': 'lease_expired; provider billing may have occurred'}]
            if step.retry_count >= 3:
                step.error_category = 'WORKER_LOST'; step.error = '本题连续失去后台任务，已停止自动接管'
                jq.revoke_fenced_lease(step, status='FAILED', at=at, bump_fencing=True, clear_next_retry=True); await session.flush(); continue
        fencing_token = jq.grant_fenced_lease(step, owner=owner, lease_seconds=lease_seconds, at=at)
        run.status = 'RUNNING'; run.updated_at = at
        run_meta = run.meta or {}
        claim = Claim(step.id, run.id, run.exam_id, run.workspace_id, run.generation, owner, fencing_token,
                      step.input_hash, deepcopy(step.input_json), run_meta.get('correlation_id') or '', run_meta.get('trace_id') or '')
        await session.commit(); return claim
    await session.commit(); return None


async def owned(session, claim, at=None):
    run, exam = await lock_run(session, claim.run_id)
    if not run: return None, None
    step = await session.scalar(select(ScoringStep).where(ScoringStep.id == claim.step_id).with_for_update().execution_options(populate_existing=True))
    at = at or now()
    if run.status not in ACTIVE or run.generation != claim.generation or not jq.is_fenced_lease_owned(step, owner=claim.owner, fencing_token=claim.fencing_token, at=at):
        return None, None
    if run.workspace_id != claim.workspace_id or run.exam_id != claim.exam_id or step.run_id != run.id or step.input_hash != claim.input_hash:
        return None, None
    if not exam or exam.active_scoring_run_id != run.id or exam.scoring_generation != run.generation or exam.status in ('ABORTED', 'COMPLETED'):
        return None, None
    return step, run


async def heartbeat(session, claim, lease_seconds=45, at=None):
    step, _run = await owned(session, claim, at=at)
    ts = at or now()
    if not step or not jq.renew_fenced_lease(step, owner=claim.owner, fencing_token=claim.fencing_token, lease_seconds=lease_seconds, at=ts):
        await session.commit(); return False
    await session.commit(); return True


async def release_step(session, claim, at=None):
    """Voluntarily release a claimed scoring step before external RPC dispatch on shutdown."""
    step, _run = await owned(session, claim, at=at)
    ts = at or now()
    if not step or not jq.release_fenced_lease(step, owner=claim.owner, fencing_token=claim.fencing_token, at=ts):
        await session.commit(); return False
    await session.commit(); return True


def public_result(result):
    return {k:v for k,v in result.items() if k not in ('raw_response','usage','request_meta')}


def apply_result(answer,result):
    answer.points=result['points'];answer.max_points=result['max_points'];answer.verdict=result['verdict']
    answer.judge_version=result.get('judge_version',JUDGE_VERSION)
    answer.feedback={**public_result(result),'hit_points':result.get('hit',[]),'missed_points':result.get('missing',[]),
        'advice':result.get('reasoning',''),'judge_reasoning':result.get('reasoning','')}


def attempt_record(step,result,outcome):
    raw=result.get('raw_response')
    return {'attempt':step.attempt_count,'outcome':outcome,'at':now().isoformat(),
        'usage':result.get('usage') or {'known':False},'request_meta':result.get('request_meta') or {},
        'raw_response':raw[:262144] if isinstance(raw,str) else None,
        'raw_response_truncated':isinstance(raw,str) and len(raw)>262144,
        'raw_response_sha256':digest(raw) if isinstance(raw,str) else None}


async def complete_step(session,claim,result,*,outbox_identity=None):
    from sqlalchemy import update

    from app.models.assessment import AssessmentStepOutbox

    step,run=await owned(session,claim)
    if not step:await session.commit();return False
    completed_at=now()
    step.result_json=public_result(result);step.error=None;step.error_category=None
    record=attempt_record(step,result,'SUCCEEDED')
    if outbox_identity is not None:record['outbox_identity']=outbox_identity
    step.attempts=[*step.attempts,record]
    jq.clear_fenced_lease(step,status='SUCCEEDED',at=completed_at);run.updated_at=completed_at
    await session.execute(
        update(AssessmentStepOutbox)
        .where(
            AssessmentStepOutbox.step_id == step.id,
            AssessmentStepOutbox.input_hash == claim.input_hash,
            AssessmentStepOutbox.generation == run.generation,
            AssessmentStepOutbox.acknowledged_at.is_(None),
        )
        .values(acknowledged_at=completed_at)
    )
    if run.mode in ('OFFICIAL', 'PRACTICE'):
        answer=await session.scalar(select(ExamAnswer).where(ExamAnswer.exam_question_id==step.exam_question_id))
        apply_result(answer,result)
    await session.commit();return True


async def fail_step(session,claim,error):
    step,run=await owned(session,claim)
    if not step:await session.commit();return False
    category=getattr(error,'category','INTERNAL_ERROR')
    safe_message=str(error)[:600] if hasattr(error,'category') else '本题后台处理失败，已保存原答和成功题结果'
    step.error_category=category;step.error=safe_message
    data={k:getattr(error,k,None) for k in ('raw_response','usage','request_meta')}
    step.attempts=[*step.attempts,attempt_record(step,data,category)]
    transient=category in ('REQUEST_TIMEOUT','NETWORK_TRANSIENT','RATE_LIMITED','PROVIDER_5XX')
    repair=category in ('INVALID_JSON','INVALID_SCHEMA','INVALID_QUOTE','INVALID_CITATION','OUTPUT_TRUNCATED','INVALID_RESPONSE','IDENTITY_MISMATCH')
    step.retry_count+=int(transient);step.repair_count+=int(repair)
    retry=(transient and step.retry_count<3) or (repair and step.repair_count<2)
    step.status='RETRY_WAIT' if retry else 'FAILED'
    delay=max(float((data.get('request_meta') or {}).get('retry_after') or 0), min(120,5*2**step.retry_count)+random.uniform(0,2))
    if retry and (run.meta or {}).get("ephemeral_local_byok") and delay > LOCAL_RETRY_LIMIT.total_seconds():
        # A provider cannot retain a browser credential indefinitely.
        retry = False
        step.status = "FAILED"
        safe_message = step.error = "服务方要求的等待时间过长，本次浏览器评分已停止。请稍后手动重试。"
    ts = now()
    step.next_retry_at = ts + timedelta(seconds=delay) if retry else None
    jq.clear_fenced_lease(step, status='RETRY_WAIT' if retry else 'FAILED', at=ts)
    run.error_category=category;run.error=safe_message;run.updated_at=ts
    if run.mode in ('OFFICIAL', 'PRACTICE'):
        answer=await session.scalar(select(ExamAnswer).where(ExamAnswer.exam_question_id==step.exam_question_id))
        answer.points=None;answer.verdict='SCORING_FAILED';answer.judge_version=None
        answer.feedback={'error':safe_message,'error_category':category,'next_retry_at':step.next_retry_at.isoformat() if step.next_retry_at else None}
    await session.commit();return True


def _bind_first_scoring_model(run, rows, cfg) -> bool:
    """Bind a real judge to an unconfigured run only before the first model call."""

    keys = ('provider', 'model', 'base_url', 'api_key')
    meta = run.meta or {}
    if (run.status != 'FAILED' or run.report or meta.get('publication') or meta.get('model')
            or meta.get('prompt_version') != JUDGE_PROMPT_VERSION
            or run.model_fingerprint != model_fingerprint(dict.fromkeys(keys, ''))
            or not all(cfg.get(k) for k in keys) or not rows
            or meta.get('question_count') != len(rows)):
        return False
    for step in rows:
        deterministic = (step.status == 'SUCCEEDED' and
                         (step.result_json or {}).get('judge_version') == 'rule-v2')
        missing = step.status == 'FAILED' and step.error_category == 'NOT_CONFIGURED'
        if not (deterministic or missing) or not step.attempts:
            return False
        for attempt in step.attempts:
            expected = 'SUCCEEDED' if deterministic else 'NOT_CONFIGURED'
            if (attempt.get('outcome') not in ('RETRY_AUTHORIZED', expected)
                    or (attempt.get('request_meta') or {}).get('request_started')
                    or attempt.get('raw_response') is not None):
                return False
    if not any(s.status == 'FAILED' for s in rows):
        return False
    run.meta = {
        **meta, 'initial_model_fingerprint': run.model_fingerprint, 'first_model_bound_at': now().isoformat(),
        'model': cfg['model'], 'provider': cfg['provider'],
    }
    run.model_fingerprint = model_fingerprint(cfg)
    return True


async def resume(session,ws,exam):
    if exam.kind == Exam.KIND_VOICE_MOCK:
        raise ValueError('语音练习尚未接入统一正式评估，不能恢复评分发布')
    if exam.workspace_id!=ws.id:raise ValueError('考试不属于当前工作空间')
    run,locked_exam=await lock_run(session,exam.active_scoring_run_id)
    if not run:return await enqueue(session,ws,exam)
    if run.workspace_id!=ws.id or run.exam_id!=exam.id:raise ValueError('任务作用域不匹配')
    exam=locked_exam
    if run.status=='COMPLETED':return run
    if run.status=='CANCELLED':raise ValueError('已取消的任务不能恢复')
    cfg,_,_=await runtime_config(session,ws.id)
    cfg=scoring_config(cfg,(run.meta or {}).get('scoring_route','default'))
    rows=(await session.scalars(select(ScoringStep).where(ScoringStep.run_id==run.id).with_for_update())).all()
    execution = _execution_meta(cfg)
    if run.status in ACTIVE:
        if any(s.status == 'RUNNING' for s in rows):
            return run
        if (bool((run.meta or {}).get('ephemeral_local_byok')) != execution['ephemeral_local_byok']
                and any(s.status in ('QUEUED', 'RETRY_WAIT') for s in rows)):
            if model_fingerprint(cfg) != run.model_fingerprint or run.judge_version != JUDGE_VERSION:
                raise ValueError(localized_message('errors.scoring_config_changed_shadow_review'))
            run.meta = {**(run.meta or {}), **execution}
            run.updated_at = now()
        return run
    first_binding = model_fingerprint(cfg) != run.model_fingerprint
    if run.judge_version != JUDGE_VERSION or (first_binding and not _bind_first_scoring_model(run, rows, cfg)):
        raise ValueError(localized_message('errors.scoring_config_changed_shadow_review'))
    for step in rows:
        if step.status=='SUCCEEDED':continue
        retry = {'attempt':step.attempt_count,'outcome':'RETRY_AUTHORIZED','at':now().isoformat()}
        if first_binding:
            retry['prior_input_hash'] = step.input_hash
            step.input_hash = digest({'input':step.input_json,'judge':JUDGE_VERSION,'model':run.model_fingerprint})
        step.attempts=[*step.attempts, retry]
        step.retry_count=0;step.repair_count=0;step.error=step.error_category=None
        jq.revoke_fenced_lease(step,status='QUEUED',at=now(),bump_fencing=True,clear_next_retry=True)
    run.status='QUEUED';run.error=None;run.error_category=None;run.updated_at=now()
    meta_updates=execution
    if corr_id := current_correlation_id():
        meta_updates['correlation_id']=corr_id
    if trace_hdr := current_trace_id():
        meta_updates['trace_id']=trace_hdr
    if (run.meta or {}).get('publication'):
        old=run.meta['publication']
        meta_updates['publication']={**old,'status':'PENDING','attempt_count':0,
            'next_retry_at':None,'lease_expires_at':None,'token':None,'manually_resumed_at':now().isoformat()}
    if meta_updates:
        run.meta={**(run.meta or {}),**meta_updates}
    exam.status='SCORING';exam.score=None;exam.gained_points=None
    await emit_event(session,ws.id,'exam.scoring_retry',{'exam_id':exam.id,'run_id':run.id,
        'retained_successes':sum(s.status=='SUCCEEDED' for s in rows)},'exam',exam.id)
    return run


async def cancel(session,ws,exam):
    if exam.workspace_id!=ws.id:raise ValueError('考试不属于当前工作空间')
    run,locked_exam=await lock_run(session,exam.active_scoring_run_id)
    if run and (run.workspace_id!=ws.id or run.exam_id!=exam.id):raise ValueError('任务作用域不匹配')
    if locked_exam:exam=locked_exam
    if not run or run.status=='COMPLETED':raise ValueError('已完成的成绩不能通过取消改写')
    rows=(await session.scalars(select(ScoringStep).where(ScoringStep.run_id==run.id).with_for_update())).all()
    for step in rows:
        if step.status=='SUCCEEDED':continue
        if step.status=='RUNNING':
            step.attempts=[*step.attempts,{'attempt':step.attempt_count,'outcome':'OUTCOME_UNKNOWN','at':now().isoformat(),'reason':'cancelled while provider may still be processing'}]
        jq.revoke_fenced_lease(step,status='CANCELLED',at=now(),bump_fencing=True,clear_next_retry=True)
    run.status='CANCELLED';run.updated_at=now();exam.status='ABORTED';exam.score=None;exam.gained_points=None
    if run.trace_id:
        trace = await session.get(Trace, run.trace_id)
        if trace is not None and trace.status == 'RUNNING':
            await finish_trace(session, trace, 'FAILED', fail_reason='CANCELLED')
    await emit_event(session,ws.id,'exam.scoring_cancelled',{'exam_id':exam.id,'run_id':run.id},'exam',exam.id)
    return run


async def view(session,run_id):
    run=await session.get(ScoringRun,run_id) if run_id else None
    if not run:return None
    rows=(await session.scalars(select(ScoringStep).where(ScoringStep.run_id==run.id).order_by(ScoringStep.order_no))).all()
    retries=[s.next_retry_at for s in rows if s.next_retry_at]
    publication_retry=((run.meta or {}).get('publication') or {}).get('next_retry_at')
    if publication_retry:retries.append(datetime.fromisoformat(publication_retry))
    return {'id':run.id,'status':run.status,'completed_count':sum(s.status=='SUCCEEDED' for s in rows),
        'total_count':len(rows),'next_retry_at':min(retries).isoformat() if retries else None,
        'can_retry':run.status in ('FAILED','NEEDS_REVIEW'),
        'error':{'code':run.error_category,'message':run.error} if run.error else None,
        'judge_version':run.judge_version,'model_fingerprint':run.model_fingerprint,
        'scoring_route':(run.meta or {}).get('scoring_route','default'),'requested_model':(run.meta or {}).get('model'),
        'questions':[{'order_no':s.order_no,'status':s.status,'attempt_count':s.attempt_count,
            'can_retry':s.status=='FAILED','error':{'code':s.error_category,'message':s.error} if s.error else None} for s in rows]}
