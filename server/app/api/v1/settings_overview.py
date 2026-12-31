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

from app.ai.packs import (
    build_pack_binding_state,
    require_pack_switch_allowed,
    resolve_workspace_ui_capabilities,
)
from app.api.deps import get_workspace, require_auth
from app.api.v1.settings_export import _row as _row, build_workspace_export_payload
from app.api.v1.settings_workspaces import (
    WorkspaceDelete,
    WorkspaceUpdate,
    _delete_account_or_owner_workspace,
    _sync_workspace_pack_and_industry,
    _workspace_activity_counts,
    _workspace_view,
)
from app.config import get_settings
from app.db import get_session
from app.models import (
    ContentPublication,
    Evidence,
    Exam,
    ImportSession,
    LearningTask,
    MemoryItem,
    PublicContentDraft,
    Question,
    StudySession,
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
    from app.domains.authoring.plugin import _hydrate_workspace_overlays

    await _hydrate_workspace_overlays(session, ws.id)
    session_count = await count(select(func.count(StudySession.id)).where(StudySession.workspace_id == ws.id))
    pack_binding = build_pack_binding_state(ws, session_count=session_count, exam_count=counts["exams"])
    ui_capabilities = resolve_workspace_ui_capabilities(ws)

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
        "pack_binding": pack_binding,
        "ui_capabilities": ui_capabilities,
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
        session_count, exam_count = await _workspace_activity_counts(session, ws.id)
        require_pack_switch_allowed(ws, new_pack, session_count=session_count, exam_count=exam_count)
        data["pack_id"] = new_pack
        data["industry_key"] = new_ind
    for k, v in data.items():
        setattr(ws, k, v)
    await session.commit()
    from app.domains.authoring.plugin import _hydrate_workspace_overlays

    await _hydrate_workspace_overlays(session, ws.id)
    return {"workspace": _parent_attr("_workspace_view", _workspace_view)(ws)}


# --------------------------------------------------------------------------
# 数据导出: 当前工作空间全部业务数据 JSON
# --------------------------------------------------------------------------
@router.get("/settings/export")
async def export_workspace(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    effective_scope = scope if isinstance(scope, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    can_view_dev = bool(effective_scope and effective_scope.can_view_developer_diagnostics(ws.id))
    payload = await build_workspace_export_payload(session, ws, can_view_dev=can_view_dev)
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
