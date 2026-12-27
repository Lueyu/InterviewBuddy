"""Workspace-scoped project reports, history and compatibility responses for retired worker actions."""
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace
from app.db import get_session
from app.platform.runtime.profile import get_profile_defaults
from app.platform.i18n.generation import saved_language
from app.platform.i18n.core import message as localized_message
from app.models import AnalysisStep, AppSetting, MemoryItem, Project, ProjectAnalysis, Workspace
from app.domains.project import candidates as project_candidates
from app.domains.project import jobs as project_jobs
from app.domains.project.runtime_cfg import (
    DEVICE_REQUIRED_DETAIL,
    SOURCE_NOTICE,
    has_paired_device,
    settings_for,
)
from app.domains.project.context import project_kind
from app.domains.project.memory import PROJECT_TYPES, source_excerpts
from app.domains.project.report_i18n import report_message

router = APIRouter(tags=['project-autopilot'])


class BudgetIn(BaseModel):
    max_model_calls: int | None = Field(default=None, ge=1, le=10000)
    max_source_bytes: int | None = Field(default=None, ge=1, le=1073741824)


class SettingsIn(BaseModel):
    enabled: bool
    acknowledge_source_transfer: bool = False
    budget: BudgetIn | None = None
    check_interval_hours: float | None = Field(default=None, ge=1, le=720)


class ReanalyzeIn(BaseModel):
    acknowledge_source_transfer: bool = False
    mode: Literal['full'] = 'full'
    request_key: str = Field(default_factory=lambda: uuid4().hex, min_length=1, max_length=120)


class ReviewItem(BaseModel):
    candidate_id: int = Field(gt=0)
    expected_revision: int = Field(ge=1)
    action: Literal['confirm', 'ignore']
    edited_content: str | None = Field(default=None, min_length=1, max_length=20000)


class ReviewIn(BaseModel):
    items: list[ReviewItem] = Field(min_length=1, max_length=200)


async def owned_project(session, workspace_id, project_id, allow_archived=False):
    row = await session.scalar(select(Project).where(Project.id == project_id, Project.workspace_id == workspace_id))
    if row is None or (row.archived_at and not allow_archived):
        raise HTTPException(404, localized_message("errors.the_project_does_not_exist_or_has_been_removed"))
    return row


async def owned_run_with_steps(session, workspace_id, run_id):
    """Fetch `ProjectAnalysis` and its `AnalysisStep` rows in one atomic MVCC snapshot (G9)."""
    stmt = (
        select(ProjectAnalysis, AnalysisStep)
        .outerjoin(
            AnalysisStep,
            (AnalysisStep.run_id == ProjectAnalysis.id)
            & (AnalysisStep.workspace_id == ProjectAnalysis.workspace_id),
        )
        .where(ProjectAnalysis.id == run_id, ProjectAnalysis.workspace_id == workspace_id)
        .order_by(AnalysisStep.id)
        .execution_options(populate_existing=True)
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        raise HTTPException(404, localized_message("errors.analysis_job_not_found"))
    return rows[0][0], [step for _, step in rows if step is not None]


async def owned_run(session, workspace_id, run_id):
    row = await session.scalar(
        select(ProjectAnalysis).where(
            ProjectAnalysis.id == run_id,
            ProjectAnalysis.workspace_id == workspace_id,
        )
    )
    if row is None:
        raise HTTPException(404, localized_message("errors.analysis_job_not_found"))
    return row


async def worker_view(session):
    # The shared worker heartbeat covers exams and notes, never source scans.
    return {"online": False, "last_seen_at": None}


CLOUD_PROJECT_NOTICE = "云端仅使用已授权的项目摘要。请在配对电脑上分析，或使用本机自托管环境。"


def require_source_analysis():
    if not get_profile_defaults().can_accept_code_archives:
        raise HTTPException(403, detail={"code": "SOURCE_ANALYSIS_LOCAL_ONLY", "message": CLOUD_PROJECT_NOTICE})


def local_research_required():
    require_source_analysis()
    raise HTTPException(409, detail={"code": "LOCAL_ACTION_REQUIRED", "message": SOURCE_NOTICE})


def run_actions(status):
    if status in project_jobs.ACTIVE:
        return ["pause", "cancel"]
    return ["cancel"] if status in project_jobs.OPEN else []


async def run_view(session, row, include_steps=False, *, steps=None):
    if steps is None:
        steps = (await session.scalars(select(AnalysisStep).where(AnalysisStep.run_id == row.id,
            AnalysisStep.workspace_id == row.workspace_id).order_by(AnalysisStep.id))).all()
    current_steps = [s for s in steps if s.status != 'SUPERSEDED']
    failed = next((s for s in current_steps if s.error_category and s.status != 'SUCCEEDED'), None)
    current = next((s for s in current_steps if s.status == 'RUNNING'), None) or failed or next((s for s in current_steps if s.status != 'SUCCEEDED'), None)
    status = {'SUCCESS': 'COMPLETED', 'FAILED': 'FAILED_FINAL', 'READY': 'BLOCKED'}.get(row.status, row.status)
    code = failed.error_category if failed else (row.result_meta or {}).get('error_category') or status
    error = {'code': code, 'message': row.error[:600], 'recoverable': False} if row.error else None
    if row.status == 'READY' and row.pipeline_version == 'legacy':
        error = {'code':'LEGACY_TASK', 'message':'旧版任务已停止，请在配对电脑上重新分析。', 'recoverable':False}
    modules = [s for s in steps if s.stage in ('module', 'reuse_module')]
    completed_modules = sum(s.status == 'SUCCEEDED' for s in modules)
    coverage_status = 'PARTIAL' if completed_modules and row.coverage_status != 'COMPLETE' else row.coverage_status
    view = {'id': row.id, 'project_id': row.project_id, 'status': status,
        'stage': current.stage if current else None, 'coverage_status': coverage_status,
        'completed_modules': completed_modules, 'total_modules': len(modules),
        'error': error, 'allowed_actions': run_actions(status) if row.pipeline_version != 'legacy' else [],
        'created_at': row.created_at.isoformat() if row.created_at else None,
        'updated_at': row.updated_at.isoformat() if row.updated_at else None,
        'trace_id': (row.result_meta or {}).get('trace_id'),
        'report_id': row.id if row.report_status == 'VALID' else None}
    if include_steps:
        view['steps'] = [{'id':s.id, 'run_id':s.run_id, 'key': s.step_key, 'stage': s.stage, 'status': s.status,
            'input_hash':s.input_hash, 'usage':s.usage, 'request_meta':s.request_meta, 'attempts':s.attempts,
            'attempt_count': s.attempt_count, 'retry_count': s.retry_count,
            'next_retry_at': s.next_retry_at.isoformat() if s.next_retry_at else None,
            'error_category': s.error_category,
            'updated_at': s.updated_at.isoformat() if s.updated_at else None} for s in steps]
        view['usage'] = {'model_calls': (row.usage or {}).get('model_calls', 0)}
        view['budget'] = row.budget
    return view


async def latest_run_with_steps(session, project):
    """Fetch the latest `ProjectAnalysis` for `project` and its steps in a single atomic statement (G9)."""
    latest_id_sq = (
        select(ProjectAnalysis.id)
        .where(ProjectAnalysis.project_id == project.id, ProjectAnalysis.workspace_id == project.workspace_id)
        .order_by(ProjectAnalysis.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    stmt = (
        select(ProjectAnalysis, AnalysisStep)
        .outerjoin(
            AnalysisStep,
            (AnalysisStep.run_id == ProjectAnalysis.id)
            & (AnalysisStep.workspace_id == ProjectAnalysis.workspace_id),
        )
        .where(ProjectAnalysis.id == latest_id_sq, ProjectAnalysis.workspace_id == project.workspace_id)
        .order_by(AnalysisStep.id)
        .execution_options(populate_existing=True)
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        return None, []
    return rows[0][0], [step for _, step in rows if step is not None]


async def latest_run(session, project):
    row, _steps = await latest_run_with_steps(session, project)
    return row


async def valid_report(session, project):
    if not project.latest_valid_analysis_id:
        return None
    row = await session.scalar(select(ProjectAnalysis).where(ProjectAnalysis.id == project.latest_valid_analysis_id,
        ProjectAnalysis.project_id == project.id, ProjectAnalysis.workspace_id == project.workspace_id))
    return row if row and row.report_status == 'VALID' and row.coverage_status == 'COMPLETE' and row.report else None


def freshness(project, row):
    if not project.last_seen_sha or not row.source_revision:
        return 'UNKNOWN'
    return 'CURRENT' if project.last_seen_sha == row.source_revision else 'NEEDS_REVIEW'


def report_summary(project, row):
    if not row:
        return None
    return {'id': row.id, 'as_of': (row.report_published_at or row.finished_at or row.created_at).isoformat(),
        'summary': (row.report or {}).get('summary', ''), 'source_revision': row.source_revision,
        'coverage_status': row.coverage_status, 'freshness': freshness(project, row)}


async def autopilot_view(session, project, *, latest_pair=None):
    run, run_steps = latest_pair if latest_pair is not None else await latest_run_with_steps(session, project)
    task = await run_view(session, run, steps=run_steps) if run else None
    report = await valid_report(session, project)
    pending = await session.scalar(select(func.count()).select_from(MemoryItem).where(
        MemoryItem.workspace_id == project.workspace_id, MemoryItem.mtype.in_(PROJECT_TYPES),
        MemoryItem.status == 'PENDING_REVIEW', MemoryItem.meta['project_id'].as_integer() == project.id))
    actions = ['remove'] if not project.archived_at else []
    if project_kind(project) == "manual":
        label = "手工登记的项目经历"
    elif not get_profile_defaults().can_accept_code_archives:
        label = CLOUD_PROJECT_NOTICE
    else:
        label = "源码分析由你在配对电脑上启动，网页只读取已同步的结果。"
    return {"user_status": label, "enabled": False, "consent_required": False,
            "worker": await worker_view(session), "latest_run": task,
            "latest_valid_report": report_summary(project, report),
            "pending_candidate_count": pending or 0, "allowed_actions": actions}


async def settings_view(session, workspace_id):
    require_source_analysis()
    settings = await settings_for(session, workspace_id)
    return {**settings, "enabled": False, "source_notice": SOURCE_NOTICE,
            "provider_display_name": "配对电脑上的模型"}


@router.get('/project-autopilot/settings')
async def get_settings(ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    require_pack_capability(ws, "repo_scan")
    return await settings_view(session, ws.id)


@router.put('/project-autopilot/settings')
async def put_settings(req: SettingsIn, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    require_pack_capability(ws, "repo_scan")
    require_source_analysis()
    if req.enabled and not req.acknowledge_source_transfer:
        raise HTTPException(400, localized_message("errors.confirm_which_source_files_may_be_transferred_before_enabling"))
    if req.enabled:
        local_research_required()
    await session.execute(text('SELECT pg_advisory_xact_lock(20261119, :ws)'), {'ws': ws.id})
    row = await session.get(AppSetting, f'project-autopilot:{ws.id}')
    if row:
        row.value = {**row.value, "enabled": False, "consent_version": None, "consented_at": None}
        await session.commit()
    return await settings_view(session, ws.id)


@router.get('/analysis-runs/{run_id}')
async def get_run(run_id: int, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    run, steps = await owned_run_with_steps(session, ws.id, run_id)
    return await run_view(session, run, include_steps=True, steps=steps)


@router.post('/analysis-runs/{run_id}/{action}')
async def control_run(run_id: int, action: Literal['pause','resume','cancel'], ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    run = await owned_run(session, ws.id, run_id)
    await owned_project(session, ws.id, run.project_id)
    if run.pipeline_version == 'legacy':
        raise HTTPException(409, localized_message("errors.this_older_analysis_cannot_resume_on_the_new_worker"))
    if action == "resume":
        local_research_required()
    if action not in run_actions(run.status):
        raise HTTPException(409, localized_message("errors.this_action_is_unavailable_for_the_current_job_if"))
    try:
        run = await project_jobs.control_run(session, run_id, ws.id, action)
    except (LookupError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    snap_run, snap_steps = await owned_run_with_steps(session, ws.id, run.id)
    return await run_view(session, snap_run, steps=snap_steps)


@router.post('/projects/{project_id}/ai-scan')
@router.post('/projects/{project_id}/reanalyze')
@router.post('/projects/{project_id}/check-updates')
async def reanalyze(project_id: int, req: ReanalyzeIn | None = None, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    require_pack_capability(ws, "repo_scan")
    project = await owned_project(session, ws.id, project_id)
    if project_kind(project) == 'manual':
        raise HTTPException(409, localized_message("errors.this_manual_project_has_no_repository_to_analyze_you"))
    if not await has_paired_device(session, ws.id):
        raise HTTPException(status_code=403, detail=DEVICE_REQUIRED_DETAIL)
    local_research_required()


def normalized_report(report):
    result = dict(report)
    result['sections'] = [{**s, 'key':s.get('key') or s.get('id'),
        'body':s.get('body') or '\n\n'.join(p.get('text','') for p in s.get('paragraphs',[])),
        'claim_ids':s.get('claim_ids') or list(dict.fromkeys(c for p in s.get('paragraphs',[]) for c in p.get('claim_ids',[])))}
        for s in report.get('sections',[])]
    changes = report.get('changes')
    if isinstance(changes, dict):
        language = saved_language(report.get('generation_language'))
        result['changes'] = []
        for change in changes.get('changes', []):
            status = change.get('status')
            if status not in ('added', 'modified', 'deleted', 'renamed'):
                status = 'other'
            result['changes'].append(report_message(f'change_entry.{status}', language, path=change.get('path', '')))
    return result


@router.get('/projects/{project_id}/report')
async def get_report(project_id: int, analysis_id: int | None = None, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    project = await owned_project(session, ws.id, project_id, allow_archived=True)
    current, current_steps = await latest_run_with_steps(session, project)
    if analysis_id is not None:
        row = current if (current is not None and analysis_id == current.id) else await owned_run(session, ws.id, analysis_id)
    else:
        row = (
            current
            if (
                current is not None
                and project.latest_valid_analysis_id == current.id
                and current.report_status == 'VALID'
                and current.coverage_status == 'COMPLETE'
                and current.report
            )
            else await valid_report(session, project)
        )
    if row and row.project_id != project_id:
        raise HTTPException(404, localized_message("errors.this_analysis_belongs_to_a_different_project"))
    summary = await autopilot_view(session, project, latest_pair=(current, current_steps))
    report = None
    if row and row.report:
        from app.api.v1.project_analysis import get_analysis
        old = await get_analysis(project_id, row.id, ws, session)
        refs = [c for claim in row.report.get('claims',[]) for c in claim.get('citations',[])]
        excerpts = old.get('source_excerpts',[]) + source_excerpts(row, refs)
        unique = {(e.get('source_id') or e['path'], e.get('source_version'),
                   e['start_line'], e['end_line']): e for e in excerpts}
        fresh = freshness(project,row)
        eligible = row.id == project.latest_valid_analysis_id and row.coverage_status == 'COMPLETE' and fresh == 'CURRENT' and not project.archived_at
        report = {**report_summary(project,row), 'run_id':row.id, 'is_latest_valid':row.id == project.latest_valid_analysis_id,
            'report':normalized_report(row.report), 'source_excerpts':list(unique.values()),
            'active_issue_ids':old.get('active_issue_ids',[]) if eligible else [], 'issue_memories':old.get('issue_memories',[]),
            'generations':old.get('generations',[]), 'coverage':(row.snapshot or {}).get('coverage',{})}
    else:
        from app.models import ProjectCard

        card_row = await session.scalar(
            select(ProjectCard)
            .where(ProjectCard.workspace_id == ws.id, ProjectCard.project_id == project_id)
            .order_by(ProjectCard.updated_at.desc(), ProjectCard.id.desc())
            .limit(1)
        )
        if card_row is not None:
            card_json = card_row.card_json or {}
            report = {
                'id': card_row.id,
                'card_id': card_row.card_id,
                'as_of': (card_row.updated_at or card_row.created_at).isoformat(),
                'summary': card_row.summary,
                'source_revision': card_row.commit_sha,
                'coverage_status': 'COMPLETE' if card_row.phase == 'deep' else 'FAST',
                'freshness': 'CURRENT',
                'is_latest_valid': True,
                'report': {
                    'summary': card_row.summary,
                    'modules': card_json.get('modules') or [],
                    'decisions': card_json.get('decisions') or [],
                    'weak_points': card_json.get('weak_points') or [],
                    'risks': card_json.get('risks') or [],
                    'coverage': card_row.coverage_json,
                    'answerability': card_json.get('answerability') or {},
                    'authorship': card_row.authorship_json,
                },
                'coverage': card_row.coverage_json,
                'source': 'card_import',
            }
    partial = None
    if current and current.coverage_status != 'COMPLETE':
        modules = [
            s for s in current_steps
            if s.stage in ('module', 'reuse_module') and s.status == 'SUCCEEDED'
        ]
        if modules:
            language = saved_language((current.result_meta or {}).get('generation_language'))
            partial = {'summary': report_message('coverage.partial_preview', language),
                'modules':[{'name':s.module_key, 'summary':'\n'.join(c.get('text','') for c in (s.output_json or {}).get('claims',[]))} for s in modules]}
    identity = {'id':project.id, 'name':project.name, 'owner':project.owner, 'repo':project.repo,
        'kind':project_kind(project), 'archived_at':project.archived_at.isoformat() if project.archived_at else None}
    return {'project_id':project.id, 'project':identity, 'latest_run':summary['latest_run'],
        'report':report, 'partial_preview':partial, 'worker':summary['worker'], 'allowed_actions':summary['allowed_actions']}


async def candidate_list(session, workspace_id, project_id=None):
    query = select(MemoryItem).where(MemoryItem.workspace_id == workspace_id,
        MemoryItem.mtype.in_(PROJECT_TYPES), MemoryItem.status == 'PENDING_REVIEW')
    if project_id is not None:
        query = query.where(MemoryItem.meta['project_id'].as_integer() == project_id)
    rows = (await session.scalars(query.order_by(MemoryItem.id.desc()))).all()
    return {'items':[project_candidates.view(row) for row in rows]}


@router.get('/projects/{project_id}/memory-candidates')
async def project_memory_candidates(project_id: int, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    await owned_project(session, ws.id, project_id)
    return await candidate_list(session,ws.id,project_id)


@router.get('/memory-candidates')
async def memory_candidates(project_id: int | None = None, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    if project_id is not None:
        await owned_project(session,ws.id,project_id)
    return await candidate_list(session,ws.id,project_id)


@router.post('/memory-candidates/review')
async def review_candidates(req: ReviewIn, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    if len({x.candidate_id for x in req.items}) != len(req.items):
        raise HTTPException(422, localized_message("errors.a_candidate_can_only_be_submitted_once_per_batch"))
    return {'results':await project_candidates.review_candidates(session,ws.id,[x.model_dump(exclude_none=True) for x in req.items])}
