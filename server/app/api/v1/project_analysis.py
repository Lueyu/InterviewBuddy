"""Persistent explicit AI analysis; no execution of repository code."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace
from app.db import SessionLocal, get_session
from app.platform.i18n.core import message as localized_message
from app.models import Exam, ExamQuestion, ImportItem, Project, ProjectAnalysis, QuestionGeneration, Workspace
from app.domains.project.context import project_kind
from app.domains.project.memory import active_project_memories, report_binding, source_excerpts

router = APIRouter(tags=['project-analysis'])


class AnalysisIn(BaseModel):
    focus: str = Field(default='', max_length=3000)
    request_key: str | None = Field(default=None, min_length=1, max_length=120)


async def owned_project(session, ws_id, project_id):
    row = await session.scalar(select(Project).where(Project.id == project_id, Project.workspace_id == ws_id))
    if row is None:
        raise HTTPException(404, localized_message("errors.project_not_found"))
    return row


async def owned_run(session, ws_id, project_id, analysis_id, lock=False):
    query = select(ProjectAnalysis).where(ProjectAnalysis.id == analysis_id, ProjectAnalysis.project_id == project_id,
                                          ProjectAnalysis.workspace_id == ws_id)
    if lock:
        query = query.with_for_update()
    row = await session.scalar(query.execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, localized_message("errors.project_analysis_not_found"))
    return row


def run_view(row):
    return {**{key: getattr(row, key) for key in ('id', 'project_id', 'focus', 'status', 'source_revision', 'report', 'error', 'result_meta')},
            'report_status': row.report_status, 'coverage_status': row.coverage_status,
            'coverage': (row.snapshot or {}).get('coverage', {}),
            'created_at': row.created_at.isoformat() if row.created_at else None,
            'finished_at': row.finished_at.isoformat() if row.finished_at else None}


@router.get('/projects/{project_id}/analyses')
async def list_analyses(project_id: int, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    await owned_project(session, ws.id, project_id)
    rows = (await session.scalars(select(ProjectAnalysis).where(ProjectAnalysis.project_id == project_id,
            ProjectAnalysis.workspace_id == ws.id).order_by(ProjectAnalysis.id.desc()).limit(30))).all()
    return {'items': [run_view(row) for row in rows]}


@router.post('/projects/{project_id}/analyses')
async def create_analysis(project_id: int, req: AnalysisIn, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    require_pack_capability(ws, "repo_scan")
    from app.api.v1.project_autopilot import local_research_required
    from app.domains.project.runtime_cfg import DEVICE_REQUIRED_DETAIL, has_paired_device

    project = await owned_project(session, ws.id, project_id)
    if project_kind(project) not in ('github', 'gitcode') or project.archived_at:
        raise HTTPException(409, localized_message("errors.select_a_repository_project_that_has_not_been_removed"))
    if not await has_paired_device(session, ws.id):
        raise HTTPException(status_code=403, detail=DEVICE_REQUIRED_DETAIL)
    local_research_required()


@router.get('/projects/{project_id}/analyses/{analysis_id}')
async def get_analysis(project_id: int, analysis_id: int, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    row = await owned_run(session, ws.id, project_id, analysis_id)
    view = run_view(row)
    latest_success = await session.scalar(select(ProjectAnalysis.id).where(ProjectAnalysis.project_id == project_id,
        ProjectAnalysis.workspace_id == ws.id, ProjectAnalysis.status == 'SUCCESS').order_by(ProjectAnalysis.id.desc()).limit(1))
    project = await owned_project(session,ws.id,project_id)
    latest_success = project.latest_valid_analysis_id or latest_success
    view['is_latest_success'] = (row.report_status=='VALID' or row.status=='SUCCESS') and row.id==latest_success and project.archived_at is None
    citations = [c for section in (row.report or {}).get('architecture', []) + (row.report or {}).get('issues', []) for c in section.get('citations', [])]
    view['source_excerpts'] = source_excerpts(row, citations)
    memories = await active_project_memories(session, ws.id, project_id)
    view['memory_ids'] = [m.id for m in memories if report_binding(m,analysis_id)]
    view['active_issue_ids'] = [report_binding(m,analysis_id)['issue_id'] for m in memories if report_binding(m,analysis_id) and m.mtype == 'ProjectIssue']
    view['issue_memories'] = [{'issue_id': report_binding(m,analysis_id)['issue_id'], 'memory_id': m.id, 'content': m.content,
                              'user_corrected': m.source == 'USER', 'source_revision': m.meta.get('source_revision')}
                             for m in memories if report_binding(m,analysis_id) and m.mtype == 'ProjectIssue']
    generations = (await session.scalars(select(QuestionGeneration).where(
        QuestionGeneration.workspace_id == ws.id,
        QuestionGeneration.input_snapshot['source_analysis_id'].as_integer() == analysis_id,
    ).order_by(QuestionGeneration.id.desc()).limit(20))).all()
    view['generations'] = []
    for task in generations:
        drafts = (await session.scalars(select(ImportItem).where(ImportItem.session_id == task.import_session_id,
                   ImportItem.status.in_(('APPROVED', 'MERGED'))))).all() if task.import_session_id else []
        ids = sorted({d.question_id or d.merged_into for d in drafts if d.question_id or d.merged_into})
        exams = (await session.scalars(select(Exam).join(ExamQuestion, ExamQuestion.exam_id == Exam.id).where(
            Exam.workspace_id == ws.id, ExamQuestion.question_id.in_(ids)).distinct().order_by(Exam.id.desc()))).unique().all() if ids else []
        exams = [e for e in exams if any(s.get('analysis_id') == analysis_id and s.get('generation_id') == task.id
                 for s in (e.project_assessment or {}).get('sources', []))]
        view['generations'].append({'id': task.id, 'status': task.status,
            'issue_ids': task.input_snapshot.get('source_issue_ids', []), 'question_ids': ids,
            'assessments': [{'id': e.id, 'status': e.status, 'score': e.score} for e in exams]})
    return view


@router.post('/projects/{project_id}/analyses/{analysis_id}/run')
async def run_analysis(project_id: int, analysis_id: int, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    require_pack_capability(ws, "repo_scan")
    run = await owned_run(session, ws.id, project_id, analysis_id)
    if run.pipeline_version == 'legacy':
        raise HTTPException(409, localized_message("errors.start_a_full_analysis_to_replace_this_historical_run"))
    from app.api.v1.project_autopilot import local_research_required

    local_research_required()


async def recover_interrupted():
    async with SessionLocal() as session:
        await session.execute(update(ProjectAnalysis).where(ProjectAnalysis.status == 'RUNNING', ProjectAnalysis.pipeline_version == 'legacy').values(
            status='FAILED', finished_at=datetime.now(timezone.utc), error='应用重启中断本次分析，请新建分析；项目记忆未被替换。'))
        await session.commit()
