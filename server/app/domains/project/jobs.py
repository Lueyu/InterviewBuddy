"""PostgreSQL durable stage queue. No provider calls or open HTTP transactions here."""
import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, text

from app.ai.telemetry.error_fingerprint import record_project_failure_diagnostic as _emit_project_failure_diagnostic
from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
from app.models import AnalysisStep, AppSetting, Project, ProjectAnalysis, ScoringRun, ScoringStep
from app.platform.i18n.core import Locale, request_language
from app.platform.runtime.job_queue import (
    POOL_KEY_LLM_WORKERS,
    PoolSlotSpec,
    acquire_claim_admission,
    claimable_step_predicate,
    clear_fenced_lease,
    grant_fenced_lease,
    is_fenced_lease_owned,
    is_lease_expired,
    release_fenced_lease,
    renew_fenced_lease,
    resolve_concurrency_policy,
    revoke_fenced_lease,
    skip_locked_candidates,
)
from app.platform.runtime.job_queue import utcnow as _queue_utcnow

ACTIVE = ('QUEUED', 'RUNNING', 'RETRY_WAIT')
OPEN = ACTIVE + ('PAUSED_USER', 'PAUSED_BUDGET', 'BLOCKED', 'WAITING_WORKER')
HANDOFF_KEY = 'project_worker_handoff'
MODEL_STAGES = {'plan_modules', 'analyze_module', 'cross_module', 'explain_section', 'extract_candidates','analyze_change_impact'}

_LLM_WORKER_POOL = (
    PoolSlotSpec(
        status_col=ScoringStep.status,
        active_statuses=('RUNNING',),
        lease_expires_col=ScoringStep.lease_expires_at,
        workspace_col=ScoringRun.workspace_id,
        join_target=ScoringRun,
        join_on=ScoringStep.run_id == ScoringRun.id,
    ),
    PoolSlotSpec(
        status_col=AnalysisStep.status,
        active_statuses=('RUNNING',),
        lease_expires_col=AnalysisStep.lease_expires_at,
        workspace_col=AnalysisStep.workspace_id,
    ),
)

def utcnow():
    return _queue_utcnow()

def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()

@dataclass(frozen=True)
class Claim:
    step_id: int
    step_key: str
    run_id: int
    workspace_id: int
    project_id: int
    stage: str
    payload: dict
    owner: str
    fencing_token: int
    correlation_id: str = ''
    http_trace_id: str = ''

async def enqueue(session, project, request_key, mode='full', target_sha=None, budget=None,
                  model_config_fingerprint='', pipeline_version=None, prompt_bundle_version=None, reuse_open=False,
                  language: Locale | None = None):
    language = language or request_language()
    if pipeline_version is None or prompt_bundle_version is None:
        from app.domains.project.sources import _ensure_codekit

        _ensure_codekit()
        from codekit.autopilot import PIPELINE_VERSION, PROMPT_BUNDLE_VERSION

        pipeline_version = pipeline_version or PIPELINE_VERSION
        prompt_bundle_version = prompt_bundle_version or PROMPT_BUNDLE_VERSION
    handoff = await session.scalar(select(AppSetting.value).where(
        AppSetting.key == HANDOFF_KEY).with_for_update(read=True))
    staging = bool(handoff and handoff.get('target_prompt') == prompt_bundle_version)
    await session.execute(text('SELECT pg_advisory_xact_lock(20261117, :id)'), {'id':project.id})
    # Enforce canonical Project -> ProjectAnalysis -> AnalysisStep row-lock order with archive_project.
    locked_project = await session.scalar(
        select(Project)
        .where(Project.id == project.id, Project.workspace_id == project.workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_project is None:
        raise ValueError('项目已移除')
    project = locked_project
    previous = await session.scalar(select(ProjectAnalysis).where(
        ProjectAnalysis.workspace_id==project.workspace_id, ProjectAnalysis.request_key==request_key))
    if previous:
        if previous.project_id != project.id:
            raise ValueError('请求标识已用于其他项目')
        return previous
    if project.archived_at:
        raise ValueError('项目已移除')
    open_statuses = ('WAITING_WORKER',) if staging else OPEN
    running = await session.scalar(select(ProjectAnalysis).where(ProjectAnalysis.project_id==project.id,
        ProjectAnalysis.pipeline_version!='legacy', ProjectAnalysis.status.in_(open_statuses)).order_by(ProjectAnalysis.id.desc()))
    if running and reuse_open and (running.prompt_bundle_version != prompt_bundle_version or
            running.pipeline_version != pipeline_version or running.model_config_fingerprint != model_config_fingerprint):
        # A user-requested scan can replace an incompatible checkpoint without deleting its history.
        await control_run(session, running.id, project.workspace_id, 'cancel', commit=False)
        running = None
    if running:
        if staging:
            return running
        if mode=='full' and target_sha is None and not reuse_open:
            project.pending_update={'mode':'full','request_key':request_key,'generation_language':language}
        if target_sha and target_sha != running.target_sha:
            project.pending_update={'generation_language':language,**(project.pending_update or {}),'target_sha':target_sha,
                'mode':'full' if (project.pending_update or {}).get('mode')=='full' else mode}
        return running
    if not staging:
        project.generation += 1
        project.pending_update = None  # a newly accepted run consumes older coalesced intent
    run=ProjectAnalysis(project_id=project.id,workspace_id=project.workspace_id,request_key=request_key,
        status='WAITING_WORKER' if staging else 'QUEUED',mode=mode,target_sha=target_sha,
        base_sha=project.last_seen_sha,generation=project.generation,
        pipeline_version=pipeline_version,prompt_bundle_version=prompt_bundle_version,
        model_config_fingerprint=model_config_fingerprint,
        budget=dict(budget or {}),usage={'model_calls':0})
    session.add(run)
    await session.flush()
    from app.ai.telemetry.tracing import start_trace
    trace=await start_trace(session,project.workspace_id,'project_autopilot',f'理解项目：{project.name}',
        trigger='system',trigger_ref=str(run.id))
    run.result_meta={'trace_id':trace.id,'cost_known':False,'generation_language':language}
    if corr_id := current_correlation_id():
        run.result_meta['correlation_id'] = corr_id
    if trace_hdr := current_trace_id():
        run.result_meta['http_trace_id'] = trace_hdr
    from app.domains.project.prompts import PROMPT_BUNDLE_VERSION
    if prompt_bundle_version == PROMPT_BUNDLE_VERSION:
        from app.config import get_settings
        run.result_meta.update(transport_mode='sse-v1',
            stage_timeout_seconds=get_settings().project_scan_stage_timeout_seconds)
    await ensure_steps(session,run,[{'key':'resolve','stage':'resolve','requires':[],'payload':{}}])
    return run

async def ensure_steps(session, run, specs):
    await session.flush()
    known=set((await session.scalars(select(AnalysisStep.step_key).where(AnalysisStep.run_id==run.id))).all())
    for spec in specs:
        if spec['key'] in known:
            continue
        known.add(spec['key'])
        payload=spec.get('payload',{})
        session.add(AnalysisStep(run_id=run.id,workspace_id=run.workspace_id,project_id=run.project_id,
            step_key=spec['key'],stage=spec['stage'],module_key=spec.get('module_key'),
            requires=spec.get('requires',[]),input_json=payload,
            input_hash=fingerprint({'payload':payload,'model':run.model_config_fingerprint,
                'pipeline':run.pipeline_version,'prompt':run.prompt_bundle_version,'target':run.target_sha}),
            uses_model=spec.get('uses_model',spec['stage'] in MODEL_STAGES)))
    await session.flush()


async def claim_step(
    session,
    owner,
    lease_seconds=45,
    now=None,
    *,
    max_concurrency: int | None = None,
    workspace_max_concurrency: int | None = None,
):
    now = now or utcnow()
    policy = resolve_concurrency_policy(
        max_concurrency=max_concurrency,
        workspace_max_concurrency=workspace_max_concurrency,
        pool_key=POOL_KEY_LLM_WORKERS,
    )
    decision = await acquire_claim_admission(session, _LLM_WORKER_POOL, at=now, policy=policy)
    if not decision.admitted:
        await session.commit()
        return None
    q = (
        select(AnalysisStep.id, AnalysisStep.run_id, AnalysisStep.requires)
        .join(ProjectAnalysis, AnalysisStep.run_id == ProjectAnalysis.id)
        .join(Project, Project.id == AnalysisStep.project_id)
        .where(
            ProjectAnalysis.status.in_(ACTIVE),
            Project.archived_at.is_(None),
            claimable_step_predicate(AnalysisStep.status, AnalysisStep.next_retry_at, AnalysisStep.lease_expires_at, at=now),
        )
    )
    if decision.saturated_workspaces:
        q = q.where(AnalysisStep.workspace_id.notin_(decision.saturated_workspaces))
    # Bounded unlocked candidate discovery; acquire ProjectAnalysis -> AnalysisStep SKIP LOCKED only for ready rows.
    candidates = (await session.execute(q.order_by(AnalysisStep.id).limit(100))).all()
    blocked_events: list[tuple[int, int, int, str, str, str, str, str | None, int]] = []
    seen_config_blocked: set[int] = set()
    blocked_run_ids: set[int] = set()
    done_by_run: dict[int, set[str]] = {}
    for step_id, run_id, requires in candidates:
        if run_id in blocked_run_ids:
            continue
        done = done_by_run.get(run_id)
        if done is None:
            done = set((await session.scalars(select(AnalysisStep.step_key).where(
                AnalysisStep.run_id == run_id, AnalysisStep.status == 'SUCCEEDED'))).all())
            done_by_run[run_id] = done
        if not set(requires or ()).issubset(done):
            continue
        run = await session.scalar(
            skip_locked_candidates(
                select(ProjectAnalysis).where(ProjectAnalysis.id == run_id),
                ProjectAnalysis,
            ).execution_options(populate_existing=True)
        )
        if run is None:
            continue
        step = await session.scalar(
            skip_locked_candidates(
                select(AnalysisStep).where(AnalysisStep.id == step_id, AnalysisStep.run_id == run.id),
                AnalysisStep,
            ).execution_options(populate_existing=True)
        )
        if step is None:
            continue
        if run.status == 'BLOCKED' and (run.result_meta or {}).get('error_category') == 'CONFIG_CHANGED' and run.id not in seen_config_blocked:
            seen_config_blocked.add(run.id)
            blocked_events.append((run.workspace_id, run.project_id, run.id, step.stage, step.step_key, 'CONFIG_CHANGED', run.error or '', (run.result_meta or {}).get('correlation_id'), step.retry_count))
        if run.status not in ACTIVE:
            continue
        if step.status not in ('QUEUED', 'RETRY_WAIT', 'RUNNING'):
            continue
        if step.next_retry_at and step.next_retry_at > now:
            continue
        if step.status == 'RUNNING':
            if not is_lease_expired(step.lease_expires_at, now):
                continue
            step.retry_count += 1
            step.attempts = [*(step.attempts or []), {'attempt': step.attempt_count, 'outcome': 'OUTCOME_UNKNOWN',
                'at': now.isoformat(), 'reason': 'lease_expired; external billing cannot be guaranteed exactly once'}]
            if step.uses_model:
                step.error_category = 'OUTCOME_UNKNOWN'
                step.error = '后台租约已过期，模型调用结果与费用未知；请检查后显式恢复。'
                revoke_fenced_lease(step, status='BLOCKED', at=now, bump_fencing=True, clear_next_retry=True)
                run.status = 'BLOCKED'; run.error = step.error; run.updated_at = now
                blocked_run_ids.add(run.id)
                await _revoke_sibling_running_steps(session, run.id, exclude_step_id=step.id, at=now)
                await session.flush()
                blocked_events.append((run.workspace_id, run.project_id, run.id, step.stage, step.step_key, 'OUTCOME_UNKNOWN', step.error, (run.result_meta or {}).get('correlation_id'), step.retry_count))
                continue
            if step.retry_count >= 3:
                step.error_category = 'WORKER_LOST'
                step.error = '本阶段连续丢失 Worker 租约；已停止自动接管，请检查 Worker 后恢复。'
                revoke_fenced_lease(step, status='BLOCKED', at=now, bump_fencing=True, clear_next_retry=True)
                run.status = 'BLOCKED'; run.error = step.error; run.updated_at = now
                blocked_run_ids.add(run.id)
                await _revoke_sibling_running_steps(session, run.id, exclude_step_id=step.id, at=now)
                await session.flush()
                blocked_events.append((run.workspace_id, run.project_id, run.id, step.stage, step.step_key, 'WORKER_LOST', step.error, (run.result_meta or {}).get('correlation_id'), step.retry_count))
                continue
        used = dict(run.usage or {})
        call_limit = (run.budget or {}).get('max_model_calls')
        if step.uses_model and call_limit is not None and used.get('model_calls', 0) >= call_limit:
            run.status = 'PAUSED_BUDGET'; run.error = '已达到本次分析调用预算；已完成阶段保留。'
            run.updated_at = now
            blocked_run_ids.add(run.id)
            await _revoke_sibling_running_steps(session, run.id, exclude_step_id=step.id, at=now)
            await session.flush()
            blocked_events.append((run.workspace_id, run.project_id, run.id, step.stage, step.step_key, 'BUDGET_EXHAUSTED', run.error, (run.result_meta or {}).get('correlation_id'), step.retry_count))
            continue
        step.attempts = list(step.attempts or [])
        fencing_token = grant_fenced_lease(step, owner=owner, lease_seconds=lease_seconds, at=now)
        step.started_at = step.started_at or now
        run.status = 'RUNNING'; run.started_at = run.started_at or now; run.updated_at = now
        if step.uses_model:
            used['model_calls'] = used.get('model_calls', 0) + 1
            run.usage = used
        run_meta = run.result_meta or {}
        claim = Claim(
            step.id, step.step_key, run.id, run.workspace_id, run.project_id, step.stage,
            dict(step.input_json), owner, fencing_token,
            run_meta.get('correlation_id') or '', run_meta.get('http_trace_id') or '',
        )
        await session.commit()
        for ws_id, proj_id, r_id, stg, s_key, err_cat, msg, corr, r_cnt in blocked_events:
            await _emit_project_failure_diagnostic(workspace_id=ws_id, project_id=proj_id, run_id=r_id, stage=stg, step_key=s_key, error_category=err_cat, message=msg, correlation_id=corr, retry_count=r_cnt)
        return claim
    await session.commit()
    for ws_id, proj_id, r_id, stg, s_key, err_cat, msg, corr, r_cnt in blocked_events:
        await _emit_project_failure_diagnostic(workspace_id=ws_id, project_id=proj_id, run_id=r_id, stage=stg, step_key=s_key, error_category=err_cat, message=msg, correlation_id=corr, retry_count=r_cnt)
    return None

async def _revoke_sibling_running_steps(session, run_id: int, *, exclude_step_id: int, at) -> None:
    """Release sibling RUNNING leases when a run transitions to BLOCKED/PAUSED_BUDGET (caller holds run FOR UPDATE)."""
    siblings = (
        await session.scalars(
            select(AnalysisStep)
            .where(AnalysisStep.run_id == run_id, AnalysisStep.id != exclude_step_id, AnalysisStep.status == 'RUNNING')
            .order_by(AnalysisStep.id)
            .with_for_update()
        )
    ).all()
    for sib in siblings:
        revoke_fenced_lease(sib, status='QUEUED', at=at, bump_fencing=True, clear_next_retry=True)


async def _owned(session, claim, now):
    # Consistent run -> step row-level lock order (no global advisory lock on heartbeats/completions).
    run = await session.scalar(
        select(ProjectAnalysis)
        .where(ProjectAnalysis.id == claim.run_id, ProjectAnalysis.workspace_id == claim.workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    step = await session.scalar(
        select(AnalysisStep)
        .where(AnalysisStep.id == claim.step_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    checked_at = now or utcnow()
    if not run or run.status not in ACTIVE:
        if run is not None and is_fenced_lease_owned(step, owner=claim.owner, fencing_token=claim.fencing_token, at=checked_at):
            revoke_fenced_lease(step, status='QUEUED', at=checked_at, bump_fencing=True, clear_next_retry=True)
        return None, None
    if not is_fenced_lease_owned(step, owner=claim.owner, fencing_token=claim.fencing_token, at=checked_at):
        return None, None
    return step, run

async def heartbeat(session, claim, lease_seconds=45, now=None):
    step, _run = await _owned(session, claim, now)
    ts = now or utcnow()
    if not step or not renew_fenced_lease(step, owner=claim.owner, fencing_token=claim.fencing_token, lease_seconds=lease_seconds, at=ts):
        await session.commit()
        return False
    # Heartbeat is liveness, not meaningful progress; don't update progress time.
    await session.commit()
    return True


async def release_step(session, claim, now=None):
    """Voluntarily release a claimed analysis step before external RPC dispatch on shutdown."""
    step, run = await _owned(session, claim, now)
    ts = now or utcnow()
    if not step or not release_fenced_lease(step, owner=claim.owner, fencing_token=claim.fencing_token, at=ts):
        await session.commit()
        return False
    if step.uses_model and isinstance(run.usage, dict) and int(run.usage.get('model_calls') or 0) > 0:
        used = dict(run.usage)
        used['model_calls'] = int(used['model_calls']) - 1
        run.usage = used
    await session.commit()
    return True

async def complete_step(session, claim, artifact, usage=None, request_meta=None, now=None):
    step, run = await _owned(session, claim, now)
    ts = now or utcnow()
    if not step:
        await session.commit()
        return False
    step.output_json = artifact; step.usage = usage or {'known': False}
    step.request_meta = request_meta or {}; step.error = None; step.error_category = None
    step.attempts = [*(step.attempts or []), {'attempt': step.attempt_count, 'outcome': 'SUCCEEDED',
        'at': ts.isoformat(), 'usage': step.usage, 'request_meta': step.request_meta}]
    clear_fenced_lease(step, status='SUCCEEDED', at=ts)
    run.status = 'RUNNING'; run.error = None; run.updated_at = ts
    await record_span(session, run, step, 'OK')
    await session.commit()
    return True

def _retry_allowed(step, category):
    """Evaluate the already-recorded failure in this finite automatic window.

    Manual resume resets retry_count but retains attempts. Controls can also
    append uncounted UNKNOWN records, while expired leases consume the total
    failure limit. Do not confuse transport failures with content repair tries.
    """
    repairable = {'INVALID_SCHEMA', 'INVALID_CITATION', 'OUTPUT_TRUNCATED'}
    retryable = {'RATE_LIMITED', 'NETWORK_TRANSIENT', 'PROVIDER_5XX', 'REQUEST_TIMEOUT'}
    total = step.retry_count
    if category not in retryable | repairable or type(total) is not int or not 0 < total < 3:
        return False
    if not isinstance(step.attempts, list):
        return False
    remaining, content_failures = total, 0
    for record in reversed(step.attempts):
        if not isinstance(record, dict) or not isinstance(record.get('outcome'), str) or not record['outcome']:
            return False  # Incomplete history cannot grant an extra attempt.
        outcome = record['outcome']
        if outcome == 'SUCCEEDED':
            return remaining < total and content_failures < 2
        if outcome == 'OUTCOME_UNKNOWN':
            reason = record.get('reason')
            if reason in ('pause', 'resume', 'cancel'):
                continue  # These control records did not increment retry_count.
            if not isinstance(reason, str) or not (reason == 'lease_expired' or reason.startswith('lease_expired;')):
                return False
        remaining -= 1
        content_failures += outcome in repairable
        if content_failures >= 2:
            return False
        if remaining == 0:
            return True
    return False


async def fail_step(session,claim,category,message,retry_after=None,request_id=None,now=None,usage=None,request_meta=None):
    step,run=await _owned(session,claim,now)
    if not step:
        await session.commit();return False
    now=now or utcnow()
    # Messages originate in controlled adapters; never persist HTTP bodies/keys.
    step.error_category=category;step.error=str(message)[:600];step.retry_count+=1
    step.usage=usage or {'known':False};step.request_meta=request_meta or {}
    step.attempts=[*(step.attempts or []),{'attempt':step.attempt_count,'outcome':category,
        'at':now.isoformat(),'request_id':request_id,'usage':step.usage,'request_meta':step.request_meta}]
    terminal_blocked = not _retry_allowed(step, category)
    if not terminal_blocked:
        run.status = 'RETRY_WAIT'
        step.next_retry_at = now + timedelta(seconds=max(float(retry_after or 0), min(300, 5 * 2**step.retry_count)))
        clear_fenced_lease(step, status='RETRY_WAIT', at=now)
    else:
        run.status = 'PAUSED_BUDGET' if category in ('BUDGET_EXHAUSTED', 'DAILY_BUDGET_EXHAUSTED') else 'BLOCKED'
        clear_fenced_lease(step, status='BLOCKED', at=now)
        await _revoke_sibling_running_steps(session, run.id, exclude_step_id=step.id, at=now)
    run.error = step.error; run.updated_at = now
    retry_cnt = step.retry_count
    err_text = step.error
    req_meta_snap = dict(step.request_meta or {})
    await record_span(session,run,step,'ERROR')
    await session.commit()
    if terminal_blocked:
        await _emit_project_failure_diagnostic(
            workspace_id=claim.workspace_id,
            project_id=claim.project_id,
            run_id=claim.run_id,
            stage=claim.stage,
            step_key=claim.step_key,
            error_category=category,
            message=err_text,
            correlation_id=claim.correlation_id or request_id,
            retry_count=retry_cnt,
            request_meta=req_meta_snap,
        )
    return True

async def control_run(session, run_id, workspace_id, action, *, commit=True):
    # Consistent run -> step row-level lock order (no global advisory lock contention).
    run = await session.scalar(
        select(ProjectAnalysis)
        .where(ProjectAnalysis.id == run_id, ProjectAnalysis.workspace_id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not run:
        raise LookupError('分析任务不存在')
    if action not in {'pause', 'resume', 'cancel'}:
        raise ValueError('未知操作')
    if run.status == 'WAITING_WORKER' and action != 'cancel':
        raise ValueError('已排队等待后台升级，可以取消')
    if run.status in ('COMPLETED', 'CANCELLED', 'FAILED_FINAL'):
        raise ValueError('任务已结束；如需重新分析请创建新任务')
    ts = utcnow()
    rows = (await session.scalars(
        select(AnalysisStep)
        .where(AnalysisStep.run_id == run.id, AnalysisStep.status.notin_(('SUCCEEDED', 'SUPERSEDED')))
        .order_by(AnalysisStep.id)
        .with_for_update()
    )).all()
    for step in rows:
        if step.status == 'RUNNING':
            step.attempts = [*(step.attempts or []), {'attempt': step.attempt_count, 'outcome': 'OUTCOME_UNKNOWN',
                'reason': action, 'at': ts.isoformat()}]
        revoke_fenced_lease(
            step,
            status='CANCELLED' if action == 'cancel' else 'QUEUED',
            at=ts,
            bump_fencing=True,
            clear_next_retry=True,
        )
        if action == 'resume':
            step.retry_count = 0
    run.status = {'pause': 'PAUSED_USER', 'resume': 'QUEUED', 'cancel': 'CANCELLED'}[action]
    run.updated_at = ts
    if action=='resume':
        run.error=None
        if corr_id := current_correlation_id():
            meta = {**(run.result_meta or {}), 'correlation_id': corr_id}
            if trace_hdr := current_trace_id():
                meta['http_trace_id'] = trace_hdr
            run.result_meta = meta
    if action=='cancel':run.finished_at=utcnow()
    if commit:
        await session.commit()
    else:
        await session.flush()
    return run

async def record_span(session,run,step,status):
    from app.ai.telemetry.tracing import add_span
    from app.models import Trace
    trace_id=(run.result_meta or {}).get('trace_id')
    trace=await session.get(Trace,trace_id) if trace_id else None
    if trace:
        add_span(session,trace,f'{step.stage} · attempt {step.attempt_count}',
            int((step.request_meta or {}).get('elapsed_ms') or 0),status=status,
            detail={'run_id':run.id,'step_id':step.id,'step_key':step.step_key,'attempt':step.attempt_count,
                'input_hash':step.input_hash,'usage':step.usage,'request_meta':step.request_meta,
                'error_category':step.error_category,'cost_known':False})
        if run.status in ('BLOCKED','PAUSED_BUDGET'):
            from datetime import timezone
            now=utcnow()
            trace.status='FAILED';trace.fail_reason=run.error;trace.finished_at=now
            if trace.started_at is not None:
                started=trace.started_at if trace.started_at.tzinfo is not None else trace.started_at.replace(tzinfo=timezone.utc)
                trace.duration_ms=max(0,int((now-started).total_seconds()*1000))
