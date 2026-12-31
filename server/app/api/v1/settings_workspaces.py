"""Workspace listing and management endpoints for Settings API."""
from __future__ import annotations

import re
import sys
import uuid
from datetime import datetime

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.registry import get_harness_registry
from app.ai.packs import (
    industry_key_for_pack,
    pack_id_for_industry,
    require_pack_switch_allowed,
    resolve_pack_id_for_workspace,
)
from app.api.deps import (
    _non_owner_account_workspace_ids,
    non_owner_owned_workspace_ids,
    require_auth,
    require_local_owner,
)
from app.config import get_settings
from app.db import get_session
from app.domains.bank.taxonomy import normalize_industry_key
from app.models import Exam, StudySession, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal, tenant_workspace_ids
from app.platform.i18n.core import message as localized_message
from app.platform.runtime.product_boundary import require_new_pack
from app.platform.workspace.setup import ensure_personal_workspace

router = APIRouter()


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.settings")
    return getattr(parent, name, default) if parent is not None else default


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


async def _workspace_activity_counts(session: AsyncSession, workspace_id: int) -> tuple[int, int]:
    session_count = int(
        await session.scalar(select(func.count(StudySession.id)).where(StudySession.workspace_id == workspace_id)) or 0
    )
    exam_count = int(
        await session.scalar(select(func.count(Exam.id)).where(Exam.workspace_id == workspace_id)) or 0
    )
    return session_count, exam_count


def _workspace_view(ws: Workspace) -> dict:
    packs_reg = _parent_attr("get_harness_registry", get_harness_registry)().packs
    if not packs_reg.all():
        try:
            packs_reg.load_default_packs()
        except Exception:
            pass
    from app.ai.packs.overlay import resolve_effective_loaded_pack

    pack_id = resolve_pack_id_for_workspace(ws, registry=packs_reg)
    loaded = resolve_effective_loaded_pack(pack_id, workspace_id=ws.id, registry=packs_reg) or packs_reg.get_loaded(pack_id)
    ui_caps = loaded.manifest.ui_capabilities.model_dump() if loaded is not None else None
    out = {
        "id": ws.id,
        "name": ws.name,
        "slug": ws.slug,
        "target_role": ws.target_role,
        "target_level": ws.target_level,
        "industry_key": getattr(ws, "industry_key", None) or "general",
        "pack_id": pack_id,
        "is_demo": False,
        "read_only": False,
        "created_at": _iso(ws.created_at),
    }
    if ui_caps is not None:
        out["ui_capabilities"] = ui_caps
    return out


class WorkspaceCreate(BaseModel):
    name: str
    target_role: str | None = None
    target_level: str | None = None
    industry_key: str | None = None
    pack_id: str | None = None


class WorkspaceUpdate(BaseModel):
    name: str | None = None
    target_role: str | None = None
    target_level: str | None = None
    industry_key: str | None = None
    pack_id: str | None = None


class WorkspaceDelete(BaseModel):
    confirm_slug: str


class WorkspaceDeleteOptional(BaseModel):
    confirm_slug: str | None = None


def _sync_workspace_pack_and_industry(
    *,
    pack_id: str | None,
    industry_key: str | None,
    fallback_industry: str = "general",
) -> tuple[str, str]:
    packs_reg = _parent_attr("get_harness_registry", get_harness_registry)().packs
    if not packs_reg.all():
        try:
            packs_reg.load_default_packs()
        except Exception:
            pass
    if pack_id and pack_id.strip():
        clean_pack = pack_id.strip()
        if packs_reg.all() and packs_reg.get_loaded(clean_pack) is None:
            raise HTTPException(
                status_code=422,
                detail={"code": "UNKNOWN_PACK_ID", "message": f"Unknown pack_id: {clean_pack}"},
            )
        _parent_attr("require_new_pack", require_new_pack)(clean_pack)
        if industry_key and industry_key.strip():
            resolved_industry = normalize_industry_key(industry_key)
            ind_pack = pack_id_for_industry(resolved_industry, registry=packs_reg)
            if ind_pack != clean_pack:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "PACK_INDUSTRY_MISMATCH",
                        "pack_id": clean_pack,
                        "industry_key": resolved_industry,
                        "resolved_industry_pack_id": ind_pack,
                        "message": f"pack_id ({clean_pack}) 与 industry_key ({resolved_industry}) 所属职业方向不一致。",
                    },
                )
        else:
            resolved_industry = industry_key_for_pack(clean_pack, registry=packs_reg)
        return clean_pack, resolved_industry
    raw_ind = (industry_key or "").strip() or fallback_industry
    norm_ind = normalize_industry_key(raw_ind)
    resolved_pack = pack_id_for_industry(norm_ind, registry=packs_reg)
    _parent_attr("require_new_pack", require_new_pack)(resolved_pack)
    return resolved_pack, norm_ind


async def _allocate_account_workspace_slug(session: AsyncSession, username: str, name: str) -> str:
    clean_user = re.sub(r"[^a-z0-9-]+", "-", username.lower()).strip("-")[:24] or "user"
    clean_name = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:20]
    suffix = clean_name if clean_name and clean_name not in {"personal", "demo"} else uuid.uuid4().hex[:6]
    base = f"u-{clean_user}-{suffix}"[:50]
    candidate = base
    for _ in range(8):
        if candidate not in {"personal", "demo"}:
            exists = await session.scalar(select(Workspace.id).where(Workspace.slug == candidate))
            if exists is None:
                return candidate
        candidate = f"{base[:46]}-{uuid.uuid4().hex[:6]}"
    return f"u-{clean_user[:20]}-{uuid.uuid4().hex[:10]}"


async def _manageable_workspace(session: AsyncSession, workspace_id: int, scope: AuthenticatedPrincipal) -> Workspace:
    """Single-workspace-per-account boundary: only the principal's sole canonical space is manageable."""
    from app.models.auth import AuthAccount

    if scope.account_id is None and not scope.is_owner:
        raise HTTPException(status_code=403, detail="local owner required")

    ws = await session.get(Workspace, workspace_id)
    if ws is None or getattr(ws, "is_eval", False) or ws.is_demo or ws.slug == "demo":
        raise HTTPException(status_code=404, detail=localized_message("errors.this_workspace_does_not_exist"))

    if scope.account_id is not None:
        account = await session.get(AuthAccount, scope.account_id)
        if account is None:
            raise HTTPException(status_code=401, detail="账号不存在或已失效。")
        if ws.id != account.workspace_id:
            raise HTTPException(status_code=404, detail=localized_message("errors.this_workspace_does_not_exist"))
        return ws

    allowed = await session.scalar(
        select(Workspace.id).where(
            Workspace.id == workspace_id,
            Workspace.is_eval.is_(False),
            Workspace.is_demo.is_(False),
            Workspace.slug != "demo",
            Workspace.id.not_in(tenant_workspace_ids()),
            Workspace.id.not_in(_non_owner_account_workspace_ids()),
            Workspace.id.not_in(non_owner_owned_workspace_ids()),
        )
    )
    if allowed is None:
        raise HTTPException(status_code=404, detail=localized_message("errors.this_workspace_does_not_exist"))
    return ws


async def _delete_account_or_owner_workspace(
    session: AsyncSession,
    ws: Workspace,
    scope: AuthenticatedPrincipal,
) -> None:
    del session, ws, scope
    raise HTTPException(
        status_code=409,
        detail={
            "code": "SINGLE_WORKSPACE_ONLY",
            "message": "每个账号仅保留单一专属数据空间，不支持删除空间。",
        },
    )


@router.get("/settings/workspaces")
async def list_workspaces(
    session: AsyncSession = Depends(get_session),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    from app.ai.llm.adapter import get_llm_sharing_config
    from app.models.auth import AuthAccount

    cfg = _parent_attr("get_settings", get_settings)()
    statement = (
        select(Workspace)
        .where(
            Workspace.is_eval.is_(False),
            Workspace.is_demo.is_(False),
            Workspace.slug != "demo",
        )
        .order_by(Workspace.id)
    )
    account: AuthAccount | None = None
    if scope.account_id is not None:
        account = await session.get(AuthAccount, scope.account_id)
        acct_ws_id = account.workspace_id if account is not None else scope.workspace_id
        statement = statement.where(Workspace.id == acct_ws_id)
    elif not scope.is_owner:
        statement = statement.where(Workspace.id == scope.workspace_id)
    else:
        statement = statement.where(
            Workspace.slug == cfg.default_workspace_slug,
            Workspace.id.not_in(tenant_workspace_ids()),
            Workspace.id.not_in(_non_owner_account_workspace_ids()),
            Workspace.id.not_in(non_owner_owned_workspace_ids()),
        )

    rows = (await session.scalars(statement.limit(1))).all()
    from app.domains.authoring.plugin import _hydrate_workspace_overlays
    for ws in rows:
        await _hydrate_workspace_overlays(session, ws.id)
    default_slug = rows[0].slug if rows else cfg.default_workspace_slug
    sharing = await get_llm_sharing_config()

    return {
        "workspaces": [_parent_attr("_workspace_view", _workspace_view)(ws) for ws in rows],
        "default_slug": default_slug,
        "quota": {
            "max_workspaces": 1,
            "used_workspaces": len(rows),
            "shared_llm": {
                "enabled": bool(sharing["enabled"]),
            },
        },
    }


@router.post("/settings/workspaces/personal", dependencies=[Depends(require_local_owner)])
async def create_personal_workspace(session: AsyncSession = Depends(get_session)):
    try:
        ws = await _parent_attr("ensure_personal_workspace", ensure_personal_workspace)(session)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.commit()
    from app.domains.authoring.plugin import _hydrate_workspace_overlays
    await _hydrate_workspace_overlays(session, ws.id)
    return {"workspace": _parent_attr("_workspace_view", _workspace_view)(ws)}


@router.post("/settings/workspaces")
async def create_workspace(
    body: WorkspaceCreate,
    session: AsyncSession = Depends(get_session),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    del body, session
    if scope.account_id is None and not scope.is_owner:
        raise HTTPException(status_code=403, detail="local owner required")
    raise HTTPException(
        status_code=409,
        detail={
            "code": "SINGLE_WORKSPACE_ONLY",
            "message": "已取消多工作空间功能：每个账号默认独享单一数据空间，不支持新建或切换额外工作空间。",
        },
    )


@router.patch("/settings/workspaces/{workspace_id}")
async def update_workspace_by_id(
    workspace_id: int,
    body: WorkspaceUpdate,
    session: AsyncSession = Depends(get_session),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    ws = await _parent_attr("_manageable_workspace", _manageable_workspace)(session, workspace_id, scope)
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


@router.delete("/settings/workspaces/{workspace_id}")
async def delete_workspace_by_id(
    workspace_id: int,
    body: WorkspaceDeleteOptional | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    ws = await _parent_attr("_manageable_workspace", _manageable_workspace)(session, workspace_id, scope)
    if body is not None and body.confirm_slug is not None and body.confirm_slug != ws.slug:
        raise HTTPException(status_code=422, detail=f"确认标识不匹配: 需要输入工作空间标识 '{ws.slug}'")
    await _parent_attr("_delete_account_or_owner_workspace", _delete_account_or_owner_workspace)(session, ws, scope)
    await session.commit()
    return {"deleted": ws.slug}
