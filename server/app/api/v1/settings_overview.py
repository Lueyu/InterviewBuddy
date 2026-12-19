"""Workspace overview, export, update, delete, and account endpoints for Settings API."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace, require_auth
from app.api.v1.settings_workspaces import (
    WorkspaceDelete,
    WorkspaceUpdate,
    _delete_account_or_owner_workspace,
    _sync_workspace_pack_and_industry,
    _workspace_view,
)
from app.config import get_settings
from app.db import get_session
from app.models import (
    ContentPublication,
    ContentPublicationRule,
    ContentReleaseAudit,
    DecisionRecord,
    Event,
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    ImportItem,
    ImportSession,
    LearningTask,
    MemoryItem,
    Project,
    ProjectAnalysis,
    ProjectCard,
    PublicContentDraft,
    PublicContentSource,
    Question,
    Skill,
    SkillState,
    StudyMessage,
    StudySession,
    Trace,
    TraceSpan,
    User,
    Workspace,
    WorkspaceMember,
)
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message

router = APIRouter()


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.settings")
    return getattr(parent, name, default) if parent is not None else default


# --------------------------------------------------------------------------
# 概览: 账号 / 工作空间 / 成员 / 统计 / 连接状态
# --------------------------------------------------------------------------
@router.get("/settings/overview")
async def settings_overview(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import get_workspace_llm_config

    cfg = _parent_attr("get_settings", get_settings)()

    # 账号与成员(通过 WorkspaceMember 关联 User)
    member_rows = (
        await session.execute(
            select(WorkspaceMember, User)
            .join(User, User.id == WorkspaceMember.user_id)
            .where(WorkspaceMember.workspace_id == ws.id)
            .order_by(WorkspaceMember.role)
        )
    ).all()
    members = [
        {"display_name": u.display_name, "email": u.email, "role": m.role}
        for m, u in member_rows
    ]
    owner = next((m for m in members if m["role"] == "owner"), members[0] if members else None)

    # 统计
    async def count(stmt) -> int:
        return (await session.execute(stmt)).scalar() or 0

    counts = {
        "evidence": await count(select(func.count(Evidence.id)).where(Evidence.workspace_id == ws.id)),
        "memory": await count(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == ws.id)),
        "tasks": await count(select(func.count(LearningTask.id)).where(LearningTask.workspace_id == ws.id)),
        "questions": await count(select(func.count(Question.id)).where(Question.workspace_id == ws.id)),
        "imports_review": await count(
            select(func.count(ImportSession.id)).where(
                ImportSession.workspace_id == ws.id, ImportSession.status == ImportSession.STATUS_REVIEW
            )
        ),
        "exams": await count(select(func.count(Exam.id)).where(Exam.workspace_id == ws.id)),
        "drafts": await count(select(func.count(PublicContentDraft.id)).where(PublicContentDraft.workspace_id == ws.id)),
        "publications": await count(select(func.count(ContentPublication.id)).where(ContentPublication.workspace_id == ws.id)),
    }

    try:
        eff = await get_workspace_llm_config(ws.id, is_owner=scope.is_owner)
    except Exception:
        eff = {"source": "none", "provider": "", "model": ""}
    has_eff = eff.get("source", "none") != "none" and bool(eff.get("provider") and eff.get("api_key"))
    connections = {
        "llm": {
            "active": bool(has_eff),
            "provider": (eff.get("provider") or None) if has_eff else None,
            "model": (eff.get("model") or None) if has_eff else None,
            "source": eff.get("source", "none"),
            "storage": eff.get("storage") or eff.get("source", "none"),
        },
        "github_publish": {
            "active": False,
            "writes_enabled": cfg.public_writes_enabled if scope.is_owner else False,
            "target_repo": cfg.portal_target_repo if scope.is_owner else None,
            "base_branch": cfg.portal_base_branch,
            "content_dir": cfg.portal_content_dir,
            "auto_merge_default": False,
        },
    }

    return {
        "account": {
            "display_name": owner["display_name"] if owner else None,
            "email": owner["email"] if owner else None,
        },
        "workspace": _parent_attr("_workspace_view", _workspace_view)(ws),
        "members": members,
        "counts": counts,
        "connections": connections,
    }


# --------------------------------------------------------------------------
# 工作空间信息编辑
# --------------------------------------------------------------------------
@router.patch("/settings/workspace")
async def update_workspace(
    body: WorkspaceUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    data = body.model_dump(exclude_none=True)
    if not data:
        raise HTTPException(status_code=422, detail=localized_message("errors.there_are_no_fields_to_update"))
    if "pack_id" in data or "industry_key" in data:
        new_pack, new_ind = _parent_attr("_sync_workspace_pack_and_industry", _sync_workspace_pack_and_industry)(
            pack_id=data.get("pack_id"),
            industry_key=data.get("industry_key"),
            fallback_industry=getattr(ws, "industry_key", None) or "general",
        )
        data["pack_id"] = new_pack
        data["industry_key"] = new_ind
    for k, v in data.items():
        setattr(ws, k, v)
    await session.commit()
    return {"workspace": _parent_attr("_workspace_view", _workspace_view)(ws)}


# --------------------------------------------------------------------------
# 数据导出: 当前工作空间全部业务数据 JSON
# --------------------------------------------------------------------------
EXPORT_MAX_STUDY_SESSIONS = 200
EXPORT_MAX_STUDY_MESSAGES = 2000
EXPORT_MAX_PROJECTS = 200
EXPORT_MAX_EVENTS = 1000


def _row(obj, fields: list[str]) -> dict:
    out = {}
    for f in fields:
        v = getattr(obj, f, None)
        if isinstance(v, datetime):
            v = v.isoformat()
        out[f] = v
    return out


@router.get("/settings/export")
async def export_workspace(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    wid = ws.id
    effective_scope = scope if isinstance(scope, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    can_view_dev = bool(effective_scope and effective_scope.can_view_developer_diagnostics(wid))

    async def rows(model, fields: list[str], *conds) -> list[dict]:
        stmt = select(model).where(*conds) if conds else select(model)
        res = (await session.execute(stmt)).scalars().all()
        return [_row(r, fields) for r in res]

    W = lambda model: model.workspace_id == wid  # noqa: E731

    skills = (await session.execute(select(Skill))).scalars().all()
    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "workspace": _row(ws, ["id", "slug", "name", "target_role", "target_level", "is_demo", "created_at"]),
        "members": [
            {"display_name": u.display_name, "email": u.email, "role": m.role}
            for m, u in (
                await session.execute(
                    select(WorkspaceMember, User)
                    .join(User, User.id == WorkspaceMember.user_id)
                    .where(WorkspaceMember.workspace_id == wid)
                )
            ).all()
        ],
        "skills": [_row(s, ["id", "key", "name", "description", "dimensions"]) for s in skills],
        "skill_states": await rows(
            SkillState,
            ["skill_id", "estimated_level", "confidence", "evidence_coverage", "status", "dimension_scores", "last_assessed_at"],
            W(SkillState),
        ),
        "evidence": await rows(
            Evidence,
            ["short_code", "kind", "title", "detail", "grade", "support", "source_ref", "meta", "occurred_at", "created_at"],
            W(Evidence),
        ),
        "memory": await rows(
            MemoryItem,
            ["mtype", "content", "source", "source_ref", "status", "meta", "created_at", "confirmed_at"],
            W(MemoryItem),
        ),
        "learning_tasks": await rows(
            LearningTask,
            ["title", "kind", "status", "acceptance", "est_minutes", "content", "created_at", "completed_at"],
            W(LearningTask),
        ),
        "exams": await rows(
            Exam,
            ["title", "kind", "status", "score", "gained_points", "total_points", "summary", "created_at", "completed_at"],
            W(Exam),
        ),
    }

    # 考试题/答卷: 经 Exam 关联到工作空间(ExamQuestion/ExamAnswer 无 workspace_id)
    eq_rows = (
        await session.execute(
            select(ExamQuestion).join(Exam, Exam.id == ExamQuestion.exam_id).where(Exam.workspace_id == wid)
        )
    ).scalars().all()
    payload["exam_questions"] = [_row(q, ["id", "exam_id", "order_no", "question_id", "frozen_snapshot"]) for q in eq_rows]
    eq_ids = [q.id for q in eq_rows]
    if eq_ids:
        ea_rows = (await session.execute(select(ExamAnswer).where(ExamAnswer.exam_question_id.in_(eq_ids)))).scalars().all()
        payload["exam_answers"] = [
            _row(a, ["id", "exam_question_id", "choice_index", "text_answer", "transcript", "points", "max_points", "verdict", "feedback", "evidence_refs"])
            for a in ea_rows
        ]
    else:
        payload["exam_answers"] = []
    # 导入明细: 经 ImportSession 关联到工作空间(ImportItem 无 workspace_id)
    is_rows = (
        await session.execute(select(ImportSession).where(ImportSession.workspace_id == wid))
    ).scalars().all()
    is_ids = [s.id for s in is_rows]
    ii_rows = (
        (await session.execute(select(ImportItem).where(ImportItem.session_id.in_(is_ids)))).scalars().all()
        if is_ids else []
    )
    payload["import_items"] = [
        _row(i, ["id", "session_id", "title", "status", "extract_confidence", "is_duplicate_of"]) for i in ii_rows
    ]
    payload.update({
        "questions": await rows(
            Question,
            ["short_code", "title", "qtype", "topic", "difficulty", "company", "role", "level", "occurred_on", "source_type", "tags", "keywords", "created_at"],
            W(Question),
        ),
        "import_sessions": await rows(ImportSession, ["short_code", "filename", "status", "meta", "created_at"], W(ImportSession)),
        "public_content": {
            "sources": await rows(
                PublicContentSource,
                ["kind", "title", "url", "license_status", "license_note", "privacy_scan", "fact_check", "meta", "created_at"],
                W(PublicContentSource),
            ),
            "drafts": await rows(
                PublicContentDraft,
                ["short_code", "title", "slug", "status", "target_repo", "target_path", "privacy_scan_status", "fact_check_status", "license_status", "created_at", "updated_at"],
                W(PublicContentDraft),
            ),
            "publications": await rows(
                ContentPublication,
                ["short_code", "draft_id", "status", "dry_run", "target_repo", "branch", "pr_number", "pr_url", "commit_sha", "build_status", "created_at", "published_at"],
                W(ContentPublication),
            ),
            "rules": await rows(ContentPublicationRule, ["key", "value", "is_enabled"], W(ContentPublicationRule)),
            "audit": await rows(ContentReleaseAudit, ["action", "draft_id", "publication_id", "detail", "created_at"], W(ContentReleaseAudit)),
        },
    })

    if can_view_dev:
        payload["traces"] = await rows(
            Trace,
            ["short_code", "otel_trace_id", "kind", "title", "status", "duration_ms", "cost_cny", "fail_reason", "started_at", "finished_at"],
            W(Trace),
        )
        payload["decisions"] = await rows(
            DecisionRecord,
            ["short_code", "trace_id", "question", "chosen", "alternatives", "evidence_refs", "rationale", "created_at"],
            W(DecisionRecord),
        )
        # span: 经 Trace 关联到工作空间(TraceSpan 无 workspace_id)
        tr_rows = (
            await session.execute(select(Trace).where(Trace.workspace_id == wid))
        ).scalars().all()
        tr_ids = [t.id for t in tr_rows]
        ts_rows = (
            (await session.execute(select(TraceSpan).where(TraceSpan.trace_id.in_(tr_ids)))).scalars().all()
            if tr_ids else []
        )
        payload["trace_spans"] = [
            _row(s, ["id", "trace_id", "otel_trace_id", "otel_span_id", "parent_span_id", "span_kind", "name", "status", "duration_ms", "cost_cny", "started_at", "ended_at", "attributes", "detail"])
            for s in ts_rows
        ]

    # 聊天会话与消息(受限导出; 仅导出用户可见内容, 不暴露内部 coach 诊断/trace)
    ss_rows = list(
        (
            await session.execute(
                select(StudySession)
                .where(StudySession.workspace_id == wid)
                .order_by(StudySession.updated_at.desc(), StudySession.id.desc())
                .limit(EXPORT_MAX_STUDY_SESSIONS + 1)
            )
        ).scalars().all()
    )
    sessions_truncated = len(ss_rows) > EXPORT_MAX_STUDY_SESSIONS
    ss_rows = ss_rows[:EXPORT_MAX_STUDY_SESSIONS]
    ss_ids = [s.id for s in ss_rows]
    payload["study_sessions"] = [
        _row(s, ["id", "title", "status", "active_mode", "hidden_at", "created_at", "updated_at"])
        for s in reversed(ss_rows)
    ]

    messages_truncated = False
    if ss_ids:
        sm_rows = list(
            (
                await session.execute(
                    select(StudyMessage)
                    .where(StudyMessage.session_id.in_(ss_ids))
                    .order_by(StudyMessage.id.desc())
                    .limit(EXPORT_MAX_STUDY_MESSAGES + 1)
                )
            ).scalars().all()
        )
        messages_truncated = len(sm_rows) > EXPORT_MAX_STUDY_MESSAGES
        sm_rows = sm_rows[:EXPORT_MAX_STUDY_MESSAGES]
        payload["study_messages"] = [
            _row(m, ["id", "session_id", "role", "project_id", "content", "status", "action", "model", "created_at"])
            for m in reversed(sm_rows)
        ]
    else:
        payload["study_messages"] = []

    # 项目摘要(受限导出; 附带最新脱敏 ProjectCard 或有效分析摘要, 不含源码与内部 trace)
    proj_rows = list(
        (
            await session.execute(
                select(Project)
                .where(Project.workspace_id == wid)
                .order_by(Project.id.asc())
                .limit(EXPORT_MAX_PROJECTS + 1)
            )
        ).scalars().all()
    )
    projects_truncated = len(proj_rows) > EXPORT_MAX_PROJECTS
    proj_rows = proj_rows[:EXPORT_MAX_PROJECTS]
    proj_ids = [p.id for p in proj_rows]
    latest_cards: dict[int, ProjectCard] = {}
    if proj_ids:
        card_rows = (
            await session.execute(
                select(ProjectCard)
                .where(ProjectCard.workspace_id == wid, ProjectCard.project_id.in_(proj_ids))
                .order_by(ProjectCard.updated_at.desc(), ProjectCard.id.desc())
            )
        ).scalars().all()
        for card in card_rows:
            if card.project_id is not None and card.project_id not in latest_cards:
                latest_cards[card.project_id] = card
    valid_analysis_ids = [p.latest_valid_analysis_id for p in proj_rows if p.latest_valid_analysis_id]
    analyses_by_id: dict[int, ProjectAnalysis] = {}
    if valid_analysis_ids:
        an_rows = (
            await session.execute(
                select(ProjectAnalysis).where(
                    ProjectAnalysis.workspace_id == wid,
                    ProjectAnalysis.id.in_(valid_analysis_ids),
                )
            )
        ).scalars().all()
        analyses_by_id = {a.id: a for a in an_rows}
    project_exports: list[dict] = []
    for proj in proj_rows:
        item = _row(
            proj,
            ["id", "name", "repo_url", "owner", "repo", "branch", "status", "last_commit_sha", "last_scanned_at", "archived_at", "created_at"],
        )
        card = latest_cards.get(proj.id)
        analysis = analyses_by_id.get(proj.latest_valid_analysis_id) if proj.latest_valid_analysis_id else None
        if card is not None:
            item["summary"] = card.summary or ""
            item["summary_source"] = "project_card"
            item["summary_phase"] = card.phase
            item["answerability_score"] = card.answerability_score
        elif analysis is not None and isinstance(analysis.report, dict):
            item["summary"] = str(analysis.report.get("summary") or "")
            item["summary_source"] = "project_analysis"
            item["summary_phase"] = analysis.coverage_status
        else:
            item["summary"] = ""
            item["summary_source"] = None
        project_exports.append(item)
    payload["projects"] = project_exports

    # 事件(append-only, 最近 1000 条)
    ev_rows = list(
        (
            await session.execute(
                select(Event).where(Event.workspace_id == wid).order_by(Event.id.desc()).limit(EXPORT_MAX_EVENTS + 1)
            )
        ).scalars().all()
    )
    events_truncated = len(ev_rows) > EXPORT_MAX_EVENTS
    ev_rows = ev_rows[:EXPORT_MAX_EVENTS]
    payload["events"] = [_row(e, ["kind", "payload", "ref_type", "ref_id", "created_at"]) for e in reversed(ev_rows)]
    payload["export_bounds"] = {
        "study_sessions": {"limit": EXPORT_MAX_STUDY_SESSIONS, "truncated": sessions_truncated},
        "study_messages": {"limit": EXPORT_MAX_STUDY_MESSAGES, "truncated": messages_truncated},
        "projects": {"limit": EXPORT_MAX_PROJECTS, "truncated": projects_truncated},
        "events": {"limit": EXPORT_MAX_EVENTS, "truncated": events_truncated},
    }

    content = json.dumps(payload, ensure_ascii=False, default=str)
    filename = f"interviewbuddy-export-{ws.slug}-{datetime.now(timezone.utc).strftime('%Y%m%d')}.json"
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# --------------------------------------------------------------------------
# 删除工作空间(危险操作, 需要 confirm_slug 显式确认)
# --------------------------------------------------------------------------
@router.delete("/settings/workspace")
async def delete_workspace(
    body: WorkspaceDelete,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    if body.confirm_slug != ws.slug:
        raise HTTPException(status_code=422, detail=f"确认标识不匹配: 需要输入工作空间标识 '{ws.slug}'")
    await _parent_attr("_delete_account_or_owner_workspace", _delete_account_or_owner_workspace)(session, ws, scope)
    await session.commit()
    return {"deleted": ws.slug}


# --------------------------------------------------------------------------
# 账号编辑(本地单用户: 直接更新 owner 用户行)
# --------------------------------------------------------------------------
class AccountUpdate(BaseModel):
    display_name: str | None = None
    email: str | None = None


async def _owner_user(session: AsyncSession, ws: Workspace) -> User | None:
    row = (
        await session.execute(
            select(User)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(WorkspaceMember.workspace_id == ws.id, WorkspaceMember.role == "owner")
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        row = (
            await session.execute(
                select(User)
                .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
                .where(WorkspaceMember.workspace_id == ws.id)
                .limit(1)
            )
        ).scalar_one_or_none()
    return row


@router.patch("/settings/account")
async def update_account(
    body: AccountUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    user = await _parent_attr("_owner_user", _owner_user)(session, ws)
    if user is None:
        raise HTTPException(status_code=404, detail=localized_message("errors.no_account_record_was_found_for_this_workspace"))
    data = body.model_dump(exclude_none=True)
    if not data:
        raise HTTPException(status_code=422, detail=localized_message("errors.there_are_no_fields_to_update"))
    if "email" in data and ("@" not in data["email"]):
        raise HTTPException(status_code=422, detail=localized_message("errors.enter_a_valid_email_address"))
    for k, v in data.items():
        setattr(user, k, v)
    await session.commit()
    return {"account": {"display_name": user.display_name, "email": user.email}}
