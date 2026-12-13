"""设置与工作空间 API。

给前端"设置与工作空间"页提供真实数据:
- GET    /settings/overview   账号 + 工作空间 + 成员 + 统计 + 连接状态(只读, 不回显密钥)
- PATCH  /settings/workspace  更新工作空间名称 / 目标岗位 / 目标职级
- GET    /settings/export     导出当前工作空间全部数据(JSON 下载)
- DELETE /settings/workspace  删除工作空间(需要 confirm_slug 确认, 级联删除)

设计原则: 密钥只报告"是否已配置", 绝不回显值; 危险操作要求显式确认字段。
"""
from __future__ import annotations

from app.platform.runtime.product_boundary import require_new_pack

import json
import re
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    _non_owner_account_workspace_ids,
    get_workspace,
    non_owner_owned_workspace_ids,
    require_auth,
    require_local_owner,
)
from app.api.error_catalog import StructuredHttpError, build_error_object, classify_llm_error
from app.config import get_settings
from app.db import get_session
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import negotiated_language
from app.models import (
    AppSetting,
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
    PublicContentDraft,
    PublicContentSource,
    Question,
    Skill,
    SkillState,
    Trace,
    TraceSpan,
    User,
    Workspace,
    WorkspaceMember,
)
from app.ai.telemetry.http_middleware import current_correlation_id
from app.platform.repos.github_write import get_github_token, set_github_token_cache
from app.ai.llm.adapter import adapter, get_llm_config, set_llm_config_cache
from app.ai.llm.endpoint_config import endpoint, resolve_llm_config
from app.ai.llm.presets import detect_preset_id, normalize_base_url, serialize_presets
from app.platform.auth.local_credentials import AuthenticatedPrincipal, tenant_workspace_ids
from app.platform.security.outbound import validate_model_url
from app.ai.llm.billing import BILLING_SETTING_KEY, CHINA, NANO_CNY, BillingOverride, BillingScope, billing_today_spent_cny, money, resolve_model_billing
from app.platform.auth.secret_storage import open_setting, seal_setting
from app.ai.harness.registry import get_harness_registry
from app.ai.packs import industry_key_for_pack, pack_id_for_industry, resolve_pack_id_for_workspace
from app.domains.bank.taxonomy import normalize_industry_key
from app.platform.workspace.setup import ensure_personal_workspace

router = APIRouter()


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _workspace_view(ws: Workspace) -> dict:
    packs_reg = get_harness_registry().packs
    if not packs_reg.all():
        try:
            packs_reg.load_default_packs()
        except Exception:
            pass
    pack_id = resolve_pack_id_for_workspace(ws, registry=packs_reg)
    loaded = packs_reg.get_loaded(pack_id)
    ui_caps = loaded.manifest.ui_capabilities.model_dump() if loaded is not None else None
    out = {
        "id": ws.id,
        "name": ws.name,
        "slug": ws.slug,
        "target_role": ws.target_role,
        "target_level": ws.target_level,
        "industry_key": getattr(ws, "industry_key", None) or "general",
        "pack_id": pack_id,
        "is_demo": ws.is_demo,
        "read_only": bool(ws.is_demo or ws.slug == "demo"),
        "created_at": _iso(ws.created_at),
    }
    if ui_caps is not None:
        out["ui_capabilities"] = ui_caps
    return out


@router.get("/settings/workspaces")
async def list_workspaces(
    session: AsyncSession = Depends(get_session),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    from app.models.auth import AuthAccount
    from app.models.private_model import PrivateModelCall
    from app.ai.llm.adapter import get_llm_sharing_config

    cfg = get_settings()
    statement = (
        select(Workspace)
        .where(Workspace.is_eval.is_(False))
        .order_by(Workspace.is_demo, Workspace.id)
    )
    account: AuthAccount | None = None
    if scope.account_id is not None:
        account = await session.get(AuthAccount, scope.account_id)
        acct_ws_id = account.workspace_id if account is not None else scope.workspace_id
        if not scope.is_owner:
            statement = statement.where(
                or_(
                    and_(
                        or_(Workspace.owner_account_id == scope.account_id, Workspace.id == acct_ws_id),
                        Workspace.is_demo.is_(False),
                    ),
                    (Workspace.slug == "demo") & Workspace.is_demo.is_(True),
                )
            )
        else:
            statement = statement.where(
                or_(
                    Workspace.owner_account_id == scope.account_id,
                    (Workspace.slug == "demo") & Workspace.is_demo.is_(True),
                    and_(
                        Workspace.owner_account_id.is_(None),
                        Workspace.id.not_in(tenant_workspace_ids()),
                        Workspace.id.not_in(_non_owner_account_workspace_ids()),
                    ),
                )
            )
    else:
        if not scope.is_owner:
            statement = statement.where(Workspace.id == scope.workspace_id)
        else:
            statement = statement.where(
                Workspace.id.not_in(tenant_workspace_ids()),
                Workspace.id.not_in(_non_owner_account_workspace_ids()),
                Workspace.id.not_in(non_owner_owned_workspace_ids()),
            )

    rows = (await session.scalars(statement)).all()
    default_slug = cfg.default_workspace_slug
    if scope.account_id is not None:
        primary = (
            next((ws for ws in rows if account is not None and ws.id == account.workspace_id), None)
            or next((ws for ws in rows if not ws.is_demo), None)
        )
        if primary is not None:
            default_slug = primary.slug
    elif not scope.is_owner:
        own = next((ws for ws in rows if ws.id == scope.workspace_id), None)
        if own is not None:
            default_slug = own.slug

    owned_ws_ids = [ws.id for ws in rows if not ws.is_demo and ws.slug != "demo"]
    owned_count = len(owned_ws_ids)
    sharing = await get_llm_sharing_config()

    return {
        "workspaces": [_workspace_view(ws) for ws in rows],
        "default_slug": default_slug,
        "quota": {
            "max_workspaces": None if scope.is_owner else 3,
            "used_workspaces": owned_count,
            "shared_llm": {
                "enabled": bool(sharing["enabled"]),
            },
        },
    }


@router.post("/settings/workspaces/personal", dependencies=[Depends(require_local_owner)])
async def create_personal_workspace(session: AsyncSession = Depends(get_session)):
    try:
        ws = await ensure_personal_workspace(session)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await session.commit()
    return {"workspace": _workspace_view(ws)}


# --------------------------------------------------------------------------
# 工作空间维护: 创建任意空间 / 按 id 编辑 / 按 id 删除(本地 owner)
# --------------------------------------------------------------------------
class WorkspaceCreate(BaseModel):
    name: str
    target_role: str | None = None
    target_level: str | None = None
    industry_key: str | None = None
    pack_id: str | None = None


def _sync_workspace_pack_and_industry(
    *,
    pack_id: str | None,
    industry_key: str | None,
    fallback_industry: str = "general",
) -> tuple[str, str]:
    packs_reg = get_harness_registry().packs
    if not packs_reg.all():
        try:
            packs_reg.load_default_packs()
        except Exception:
            pass
    if pack_id and pack_id.strip():
        clean_pack = pack_id.strip()
        if packs_reg.all() and packs_reg.get_loaded(clean_pack) is None:
            raise HTTPException(status_code=422, detail={"code": "UNKNOWN_PACK_ID", "message": f"Unknown pack_id: {clean_pack}"})
        resolved_industry = (
            normalize_industry_key(industry_key)
            if (industry_key and industry_key.strip())
            else industry_key_for_pack(clean_pack, registry=packs_reg)
        )
        require_new_pack(clean_pack)
        require_new_pack(pack_id_for_industry(resolved_industry, registry=packs_reg))
        return clean_pack, resolved_industry
    raw_ind = (industry_key or "").strip() or fallback_industry
    resolved_pack = pack_id_for_industry(raw_ind, registry=packs_reg)
    require_new_pack(resolved_pack)
    return resolved_pack, raw_ind


async def _allocate_slug(session: AsyncSession, name: str) -> str:
    """由名称生成唯一 slug: ASCII 化 -> 截 48 -> 冲突或全中文时追加短随机后缀。"""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48]
    if not base or base in {"personal", "demo"}:
        return f"ws-{uuid.uuid4().hex[:8]}"
    candidate = base
    for _ in range(8):
        exists = (
            await session.execute(select(Workspace.id).where(Workspace.slug == candidate))
        ).scalar_one_or_none()
        if exists is None:
            return candidate
        candidate = f"{base}-{uuid.uuid4().hex[:8]}"
    return f"ws-{uuid.uuid4().hex[:12]}"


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
    """Use the same durable workspace boundary as selection and listing."""
    from app.models.auth import AuthAccount

    if scope.account_id is None and not scope.is_owner:
        raise HTTPException(status_code=403, detail="local owner required")

    ws = await session.get(Workspace, workspace_id)
    if ws is None or getattr(ws, "is_eval", False):
        raise HTTPException(status_code=404, detail=localized_message("errors.this_workspace_does_not_exist"))
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览。")

    if scope.account_id is not None:
        account = await session.get(AuthAccount, scope.account_id)
        if account is None:
            raise HTTPException(status_code=401, detail="账号不存在或已失效。")
        if not scope.is_owner:
            if ws.slug == "personal" or (
                ws.owner_account_id != scope.account_id and ws.id != account.workspace_id
            ):
                raise HTTPException(status_code=404, detail=localized_message("errors.this_workspace_does_not_exist"))
            return ws

        allowed = await session.scalar(
            select(Workspace.id).where(
                Workspace.id == workspace_id,
                Workspace.is_eval.is_(False),
                or_(
                    Workspace.owner_account_id == scope.account_id,
                    and_(
                        Workspace.owner_account_id.is_(None),
                        Workspace.id.not_in(tenant_workspace_ids()),
                        Workspace.id.not_in(_non_owner_account_workspace_ids()),
                    ),
                ),
            )
        )
        if allowed is None:
            raise HTTPException(status_code=404, detail=localized_message("errors.this_workspace_does_not_exist"))
        return ws

    allowed = await session.scalar(
        select(Workspace.id).where(
            Workspace.id == workspace_id,
            Workspace.is_eval.is_(False),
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
    from app.models.auth import AuthAccount, AuthSession

    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览。")

    if scope.account_id is not None:
        if ws.slug == "personal":
            raise HTTPException(status_code=403, detail="主工作区 personal 不允许直接删除。")
        await session.execute(
            text("SELECT pg_advisory_xact_lock(2026120301, CAST(:aid AS INTEGER))"),
            {"aid": scope.account_id},
        )
        account = await session.get(AuthAccount, scope.account_id, with_for_update=True)
        if account is None:
            raise HTTPException(status_code=401, detail="账号不存在或已失效。")
        owned_rows = (
            await session.scalars(
                select(Workspace)
                .where(
                    or_(Workspace.owner_account_id == scope.account_id, Workspace.id == account.workspace_id),
                    Workspace.is_demo.is_(False),
                )
                .order_by(Workspace.id)
            )
        ).all()
        remaining = [row for row in owned_rows if row.id != ws.id]
        if len(owned_rows) <= 1 or not remaining:
            raise HTTPException(status_code=409, detail="至少需保留 1 个自有求职工作区。")
        fallback_ws = remaining[0]
        if account.workspace_id == ws.id:
            account.workspace_id = fallback_ws.id
        await session.execute(
            update(AuthSession)
            .where(
                AuthSession.account_id == account.id,
                or_(AuthSession.workspace_id == ws.id, AuthSession.workspace_slug == ws.slug),
            )
            .values(workspace_id=fallback_ws.id, workspace_slug=fallback_ws.slug)
        )
        await session.flush()

    await session.execute(delete(Workspace).where(Workspace.id == ws.id))


@router.post("/settings/workspaces")
async def create_workspace(
    body: WorkspaceCreate,
    session: AsyncSession = Depends(get_session),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    from app.models.auth import AuthAccount
    from app.platform.auth.registration import _default_onboarding_prefs

    if scope.account_id is None and not scope.is_owner:
        raise HTTPException(status_code=403, detail="local owner required")

    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail=localized_message("errors.enter_a_workspace_name"))

    pack_id, industry_key = _sync_workspace_pack_and_industry(
        pack_id=body.pack_id,
        industry_key=body.industry_key,
        fallback_industry="general",
    )

    if scope.account_id is not None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(2026120301, CAST(:aid AS INTEGER))"),
            {"aid": scope.account_id},
        )
        account = await session.get(AuthAccount, scope.account_id)
        if account is None:
            raise HTTPException(status_code=401, detail="账号不存在或已失效。")
        owned_count = (
            await session.scalar(
                select(func.count(Workspace.id)).where(
                    or_(Workspace.owner_account_id == scope.account_id, Workspace.id == account.workspace_id),
                    Workspace.is_demo.is_(False),
                )
            )
            or 0
        )
        if not scope.is_owner and owned_count >= 3:
            raise HTTPException(status_code=409, detail="每个账号最多可创建 3 个求职工作区。")

        if scope.is_owner:
            slug = await _allocate_slug(session, name)
        else:
            slug = await _allocate_account_workspace_slug(session, account.username, name)

        ws = Workspace(
            slug=slug,
            name=name,
            target_role=(body.target_role or "").strip() or "AI Agent 应用开发工程师",
            target_level=(body.target_level or "").strip() or "P6",
            industry_key=industry_key,
            pack_id=pack_id,
            owner_account_id=scope.account_id,
            is_demo=False,
            preferences={"onboarding": _default_onboarding_prefs(force_wizard=False)},
        )
        session.add(ws)
        await session.flush()
        session.add(WorkspaceMember(workspace_id=ws.id, user_id=account.user_id, role="owner"))
        await session.commit()
        return {"workspace": _workspace_view(ws)}

    slug = await _allocate_slug(session, name)
    # 本地 PAT owner 身份: 复用 personal 空间的 owner 用户
    try:
        personal = await ensure_personal_workspace(session)
    except ValueError:
        raise HTTPException(409, "personal workspace requires offline review") from None
    owner = await _owner_user(session, personal)
    ws = Workspace(
        slug=slug,
        name=name,
        target_role=body.target_role,
        target_level=body.target_level,
        industry_key=industry_key,
        pack_id=pack_id,
        is_demo=False,
    )
    session.add(ws)
    await session.flush()
    if owner is not None:
        session.add(WorkspaceMember(workspace_id=ws.id, user_id=owner.id, role="owner"))
    await session.commit()
    return {"workspace": _workspace_view(ws)}


@router.patch("/settings/workspaces/{workspace_id}")
async def update_workspace_by_id(
    workspace_id: int,
    body: WorkspaceUpdate,
    session: AsyncSession = Depends(get_session),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    ws = await _manageable_workspace(session, workspace_id, scope)
    data = body.model_dump(exclude_none=True)
    if not data:
        raise HTTPException(status_code=422, detail=localized_message("errors.there_are_no_fields_to_update"))
    if "pack_id" in data or "industry_key" in data:
        new_pack, new_ind = _sync_workspace_pack_and_industry(
            pack_id=data.get("pack_id"),
            industry_key=data.get("industry_key"),
            fallback_industry=getattr(ws, "industry_key", None) or "general",
        )
        data["pack_id"] = new_pack
        data["industry_key"] = new_ind
    for k, v in data.items():
        setattr(ws, k, v)
    await session.commit()
    return {"workspace": _workspace_view(ws)}


@router.delete("/settings/workspaces/{workspace_id}")
async def delete_workspace_by_id(
    workspace_id: int,
    body: WorkspaceDeleteOptional | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    ws = await _manageable_workspace(session, workspace_id, scope)
    if body is not None and body.confirm_slug is not None and body.confirm_slug != ws.slug:
        raise HTTPException(status_code=422, detail=f"确认标识不匹配: 需要输入工作空间标识 '{ws.slug}'")
    await _delete_account_or_owner_workspace(session, ws, scope)
    await session.commit()
    return {"deleted": ws.slug}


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

    cfg = get_settings()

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
        "workspace": _workspace_view(ws),
        "members": members,
        "counts": counts,
        "connections": connections,
    }


# --------------------------------------------------------------------------
# 工作空间信息编辑
# --------------------------------------------------------------------------
class WorkspaceUpdate(BaseModel):
    name: str | None = None
    target_role: str | None = None
    target_level: str | None = None
    industry_key: str | None = None
    pack_id: str | None = None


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
        new_pack, new_ind = _sync_workspace_pack_and_industry(
            pack_id=data.get("pack_id"),
            industry_key=data.get("industry_key"),
            fallback_industry=getattr(ws, "industry_key", None) or "general",
        )
        data["pack_id"] = new_pack
        data["industry_key"] = new_ind
    for k, v in data.items():
        setattr(ws, k, v)
    await session.commit()
    return {"workspace": _workspace_view(ws)}


# --------------------------------------------------------------------------
# 数据导出: 当前工作空间全部业务数据 JSON
# --------------------------------------------------------------------------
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
    session: AsyncSession = Depends(get_session),
):
    wid = ws.id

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
                    select(WorkspaceMember, User).join(User, User.id == WorkspaceMember.user_id)
                    .where(WorkspaceMember.workspace_id == wid)
                )
            ).all()
        ],
        "skills": [_row(s, ["id", "key", "name", "description", "dimensions"]) for s in skills],
        "skill_states": await rows(SkillState, ["skill_id", "estimated_level", "confidence", "evidence_coverage", "status", "dimension_scores", "last_assessed_at"], W(SkillState)),
        "evidence": await rows(Evidence, ["short_code", "kind", "title", "detail", "grade", "support", "source_ref", "meta", "occurred_at", "created_at"], W(Evidence)),
        "memory": await rows(MemoryItem, ["mtype", "content", "source", "source_ref", "status", "meta", "created_at", "confirmed_at"], W(MemoryItem)),
        "learning_tasks": await rows(LearningTask, ["title", "kind", "status", "acceptance", "est_minutes", "content", "created_at", "completed_at"], W(LearningTask)),
        "exams": await rows(Exam, ["title", "kind", "status", "score", "gained_points", "total_points", "summary", "created_at", "completed_at"], W(Exam)),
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
        payload["exam_answers"] = [_row(a, ["id", "exam_question_id", "choice_index", "text_answer", "transcript", "points", "max_points", "verdict", "feedback", "evidence_refs"]) for a in ea_rows]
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
    payload["import_items"] = [_row(i, ["id", "session_id", "title", "status", "extract_confidence", "is_duplicate_of"]) for i in ii_rows]
    payload.update({
        "questions": await rows(Question, ["short_code", "title", "qtype", "topic", "difficulty", "company", "role", "level", "occurred_on", "source_type", "tags", "keywords", "created_at"], W(Question)),
        "import_sessions": await rows(ImportSession, ["short_code", "filename", "status", "meta", "created_at"], W(ImportSession)),
        "public_content": {
            "sources": await rows(PublicContentSource, ["kind", "title", "url", "license_status", "license_note", "privacy_scan", "fact_check", "meta", "created_at"], W(PublicContentSource)),
            "drafts": await rows(PublicContentDraft, ["short_code", "title", "slug", "status", "target_repo", "target_path", "privacy_scan_status", "fact_check_status", "license_status", "created_at", "updated_at"], W(PublicContentDraft)),
            "publications": await rows(ContentPublication, ["short_code", "draft_id", "status", "dry_run", "target_repo", "branch", "pr_number", "pr_url", "commit_sha", "build_status", "created_at", "published_at"], W(ContentPublication)),
            "rules": await rows(ContentPublicationRule, ["key", "value", "is_enabled"], W(ContentPublicationRule)),
            "audit": await rows(ContentReleaseAudit, ["action", "draft_id", "publication_id", "detail", "created_at"], W(ContentReleaseAudit)),
        },
        "traces": await rows(Trace, ["short_code", "otel_trace_id", "kind", "title", "status", "duration_ms", "cost_cny", "fail_reason", "started_at", "finished_at"], W(Trace)),
        "decisions": await rows(DecisionRecord, ["short_code", "trace_id", "question", "chosen", "alternatives", "evidence_refs", "rationale", "created_at"], W(DecisionRecord)),
    })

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

    # 事件(append-only, 最近 1000 条)
    ev_rows = (
        await session.execute(select(Event).where(Event.workspace_id == wid).order_by(Event.id.desc()).limit(1000))
    ).scalars().all()
    payload["events"] = [_row(e, ["kind", "payload", "ref_type", "ref_id", "created_at"]) for e in reversed(ev_rows)]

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
class WorkspaceDelete(BaseModel):
    confirm_slug: str


class WorkspaceDeleteOptional(BaseModel):
    confirm_slug: str | None = None


@router.delete("/settings/workspace")
async def delete_workspace(
    body: WorkspaceDelete,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    if body.confirm_slug != ws.slug:
        raise HTTPException(status_code=422, detail=f"确认标识不匹配: 需要输入工作空间标识 '{ws.slug}'")
    await _delete_account_or_owner_workspace(session, ws, scope)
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
    user = await _owner_user(session, ws)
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


# --------------------------------------------------------------------------
# LLM 连接: 设置页在线配置(AppSetting 'llm' 优先, env 兜底), 保存即时生效
# --------------------------------------------------------------------------
class LlmBillingInput(BaseModel):
    daily_budget_cny: str | None = None
    billing_mode: Literal["metered", "token_only"] | None = None
    input_cny_per_million: str | None = None
    output_cny_per_million: str | None = None
    clear_model_override: bool = False


class LlmUpdate(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    billing: LlmBillingInput | None = None


class LlmTest(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    save_on_success: bool = False
    billing: LlmBillingInput | None = None


def _endpoint_key_error(previous: dict, proposed: dict, new_key: str) -> tuple[str, str] | None:
    if endpoint(previous) != endpoint(proposed) and not new_key:
        return ("LLM_ENDPOINT_KEY_REQUIRED", "更改模型服务商或接口地址时，请重新填写新端点对应的 API 密钥。")
    if new_key and not all(proposed[field].strip() for field in ("provider", "base_url")):
        return ("LLM_NOT_CONFIGURED", "请填写模型服务商和接口地址，再配置对应的 API 密钥。")
    return None


def _hint(key: str) -> str | None:
    return f"****{key[-4:]}" if key else None


def _llm_configured(config: dict) -> bool:
    return all((config.get(field) or "").strip() for field in ("provider", "api_key", "base_url", "model"))


def _validate_decimal_money(raw: str | None, *, positive: bool = False) -> str | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    amount = money(text)
    if positive and amount <= 0:
        raise StructuredHttpError("DAILY_BUDGET_REQUIRED", status_code=422)
    return text


def _build_billing_override(billing_in: LlmBillingInput | None) -> BillingOverride | None:
    if billing_in is None:
        return None
    daily = _validate_decimal_money(billing_in.daily_budget_cny, positive=True)
    if billing_in.billing_mode == "token_only":
        return BillingOverride(billing_mode="token_only", daily_budget_cny=daily)
    inp = _validate_decimal_money(billing_in.input_cny_per_million, positive=False)
    out = _validate_decimal_money(billing_in.output_cny_per_million, positive=False)
    if (inp is None) != (out is None):
        raise StructuredHttpError(
            "BILLING_CONFIGURATION",
            status_code=422,
            message="请同时填写输入单价与输出单价，或同时留空使用默认参考价。",
        )
    if daily is None and inp is None and out is None and billing_in.billing_mode is None:
        return None
    return BillingOverride(
        billing_mode=billing_in.billing_mode,
        input_cny_per_million=inp,
        output_cny_per_million=out,
        daily_budget_cny=daily,
    )


def _merge_billing_setting(
    existing: dict | None,
    billing_in: LlmBillingInput,
    *,
    provider: str,
    base_url: str,
    model: str,
) -> dict:
    updated = dict(existing) if isinstance(existing, dict) else {}
    models_raw = updated.get("models")
    models: list[dict] = [dict(m) for m in models_raw if isinstance(m, dict)] if isinstance(models_raw, list) else []

    if billing_in.daily_budget_cny is not None:
        daily = _validate_decimal_money(billing_in.daily_budget_cny, positive=True)
        if daily is not None:
            updated["daily_budget_cny"] = daily
        else:
            updated.pop("daily_budget_cny", None)

    norm_url = normalize_base_url(base_url)
    target_key = (provider.strip(), norm_url, model.strip())
    has_target = all(target_key)

    if billing_in.clear_model_override and has_target:
        models = [
            m
            for m in models
            if (
                str(m.get("provider") or "").strip(),
                normalize_base_url(m.get("base_url")),
                str(m.get("model") or "").strip(),
            )
            != target_key
        ]
    elif has_target and (
        billing_in.billing_mode is not None
        or billing_in.input_cny_per_million is not None
        or billing_in.output_cny_per_million is not None
    ):
        models = [
            m
            for m in models
            if (
                str(m.get("provider") or "").strip(),
                normalize_base_url(m.get("base_url")),
                str(m.get("model") or "").strip(),
            )
            != target_key
        ]
        if billing_in.billing_mode == "token_only":
            models.append(
                {
                    "provider": target_key[0],
                    "base_url": target_key[1],
                    "model": target_key[2],
                    "billing_mode": "token_only",
                }
            )
        else:
            inp = _validate_decimal_money(billing_in.input_cny_per_million, positive=False)
            out = _validate_decimal_money(billing_in.output_cny_per_million, positive=False)
            if (inp is None) != (out is None):
                raise StructuredHttpError(
                    "BILLING_CONFIGURATION",
                    status_code=422,
                    message="请同时填写输入单价与输出单价，或同时留空使用默认参考价。",
                )
            if inp is not None and out is not None:
                models.append(
                    {
                        "provider": target_key[0],
                        "base_url": target_key[1],
                        "model": target_key[2],
                        "billing_mode": "metered",
                        "input_cny_per_million": inp,
                        "output_cny_per_million": out,
                    }
                )

    updated["models"] = models
    return updated


class LlmReadiness(BaseModel):
    configured: bool
    source: str = "none"


@router.get("/settings/llm/readiness")
async def get_llm_readiness(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
) -> LlmReadiness | None:
    if ws.is_demo:
        return None
    from app.ai.llm.adapter import get_workspace_llm_config

    cfgv = await get_workspace_llm_config(ws.id, is_owner=scope.is_owner)
    return LlmReadiness(configured=_llm_configured(cfgv), source=str(cfgv.get("source", "none")))


async def _load_billing_snapshot(cfgv: dict) -> dict:
    env = get_settings()
    ui_billing: dict | None = None
    spent_today = 0.0
    try:
        from app.db import SessionLocal

        async with SessionLocal() as s:
            row = await s.get(AppSetting, BILLING_SETTING_KEY)
            if row and isinstance(row.value, dict):
                ui_billing = row.value
            spent_today = await billing_today_spent_cny(s)
    except Exception:
        ui_billing = None
        spent_today = 0.0
    resolved = resolve_model_billing(cfgv, env, ui_billing=ui_billing)
    return {
        "daily_budget_cny": resolved.daily_budget_cny,
        "spent_today_cny": spent_today,
        "billing_mode": resolved.billing_mode,
        "price_source": resolved.price_source,
        "input_cny_per_million": resolved.input_cny_per_million,
        "output_cny_per_million": resolved.output_cny_per_million,
    }


async def _llm_payload() -> dict:
    from app.platform.runtime.profile import get_profile_defaults

    cfgv = await get_llm_config()
    return {
        "active": _llm_configured(cfgv),
        "provider": cfgv.get("provider") or None,
        "base_url": cfgv.get("base_url") or None,
        "model": cfgv.get("model") or None,
        "api_key_set": bool(cfgv.get("api_key")),
        "source": cfgv.get("source", "none"),
        "storage": cfgv.get("storage") or cfgv.get("source", "none"),
        "local_byok_only": not get_profile_defaults().allows_cloud_byok_persistence,
        "preset_id": detect_preset_id(cfgv.get("provider"), cfgv.get("base_url")),
        "presets": serialize_presets(),
    }


async def _persist_llm_and_billing(
    session: AsyncSession,
    *,
    conn_data: dict,
    billing_in: LlmBillingInput | None,
) -> None:
    env = get_settings()
    statement = select(AppSetting).where(AppSetting.key == "llm").with_for_update()
    row = (await session.execute(statement)).scalar_one_or_none()
    existing = open_setting("llm", row.value) if row else {}
    new_key = conn_data.pop("api_key", "").strip()
    if conn_data or new_key:
        updated = {k: v for k, v in {**existing, **conn_data}.items() if v}
        proposed = resolve_llm_config(env, updated)
        err = _endpoint_key_error(resolve_llm_config(env, existing), proposed, new_key)
        if err:
            err_code, err_msg = err
            raise StructuredHttpError(
                err_code,
                status_code=422,
                context={"provider": proposed.get("provider"), "base_url": proposed.get("base_url")},
                message=err_msg,
            )
        if new_key:
            updated.update(api_key=new_key, provider=proposed["provider"], base_url=proposed["base_url"])
        if proposed["base_url"]:
            await validate_model_url(proposed["base_url"])
        if row:
            row.value = seal_setting("llm", updated)
        else:
            session.add(AppSetting(key="llm", value=seal_setting("llm", updated)))
    else:
        proposed = resolve_llm_config(env, existing)

    if billing_in is not None:
        billing_row = (
            await session.execute(select(AppSetting).where(AppSetting.key == BILLING_SETTING_KEY).with_for_update())
        ).scalar_one_or_none()
        existing_billing = billing_row.value if billing_row and isinstance(billing_row.value, dict) else {}
        merged_billing = _merge_billing_setting(
            existing_billing,
            billing_in,
            provider=proposed.get("provider") or "",
            base_url=proposed.get("base_url") or "",
            model=proposed.get("model") or "",
        )
        if billing_row:
            billing_row.value = merged_billing
        else:
            session.add(AppSetting(key=BILLING_SETTING_KEY, value=merged_billing))

    await session.commit()
    set_llm_config_cache(None)  # 立即重新解析(下次 get_llm_config 查库)


@router.get("/settings/llm", dependencies=[Depends(require_local_owner)])
async def get_llm():
    return await _llm_payload()


@router.put("/settings/llm", dependencies=[Depends(require_local_owner)])
async def update_llm(
    body: LlmUpdate,
    session: AsyncSession = Depends(get_session),
):
    from app.platform.runtime.profile import get_profile_defaults

    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人 API Key，请在本机浏览器或本机守护进程中配置模型。",
            },
        )
    raw = body.model_dump(exclude_none=True)
    raw.pop("billing", None)
    if not raw:
        raise HTTPException(status_code=422, detail=localized_message("errors.there_are_no_fields_to_update"))
    await _persist_llm_and_billing(session, conn_data=raw, billing_in=None)
    return await _llm_payload()


@router.delete("/settings/llm", dependencies=[Depends(require_local_owner)])
async def reset_llm(session: AsyncSession = Depends(get_session)):
    """清除 DB 覆盖（含计费自定义覆盖）, 回落到 env 默认配置。"""
    await session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", BILLING_SETTING_KEY])))
    await session.commit()
    set_llm_config_cache(None)
    return {"reset": True}


@router.post("/settings/llm/test", dependencies=[Depends(require_local_owner)])
async def test_llm(
    body: LlmTest,
    ws: Workspace = Depends(get_workspace),
    request: Request = None,
    session: AsyncSession = Depends(get_session),
):
    """用「生效配置 + 请求覆盖」真实调用一次 chat, 验证连通性；可选测通后原子保存。"""
    lang = negotiated_language(request.headers.get("accept-language", "")) if isinstance(request, Request) else "zh-CN"
    req_id = getattr(getattr(request, "state", None), "request_id", None) or current_correlation_id()

    current = await get_llm_config()
    raw_fields = {
        k: v
        for k, v in body.model_dump(exclude_none=True, exclude={"save_on_success", "billing"}).items()
        if isinstance(v, str) and v.strip()
    }
    save_fields = dict(raw_fields)
    new_key = raw_fields.pop("api_key", "").strip()
    cfgv = {**current, **raw_fields}
    err = _endpoint_key_error(current, cfgv, new_key)
    cfgv["api_key"] = new_key or current["api_key"]
    if not err and not cfgv["api_key"]:
        err = ("LLM_NOT_CONFIGURED", "请为当前模型服务商和接口地址填写对应的 API 密钥，再测试连接。")
    if not err and not (cfgv.get("provider") and cfgv.get("base_url") and cfgv.get("model")):
        err = ("LLM_NOT_CONFIGURED", "请完整填写服务商、接口地址与模型名称后再测试连接。")
    if err:
        err_code, err_msg = err
        err_obj = build_error_object(
            err_code,
            lang=lang,
            context={"provider": cfgv.get("provider"), "base_url": cfgv.get("base_url"), "model": cfgv.get("model")},
            request_id=req_id,
            message_override=err_msg if lang != "en" else None,
            status=422,
        )
        return {
            "ok": False,
            "saved": False,
            "latency_ms": 0,
            "model": cfgv.get("model"),
            "error": err_obj["message"],
            "error_detail": err_obj,
        }

    billing_override = _build_billing_override(body.billing)
    from app.ai.llm.adapter import prompt_messages

    t0 = time.monotonic()
    complete_kwargs: dict = {
        "cfg": cfgv,
        "timeout": 30.0,
        "billing_scope": BillingScope(ws.id, "settings:llm_test"),
    }
    if billing_override is not None:
        complete_kwargs["billing_override"] = billing_override
    result = await adapter.complete(
        prompt_messages("你是连接测试助手。", "请只回复两个字符: OK"),
        **complete_kwargs,
    )
    latency_ms = int((time.monotonic() - t0) * 1000)
    if not result.ok:
        err_code, err_ctx, err_retry = classify_llm_error(
            result.error,
            cfg=cfgv,
            upstream_error=result.upstream_error,
            stream_error=(result.meta or {}).get("stream_error"),
        )
        err_obj = build_error_object(
            err_code,
            lang=lang,
            context=err_ctx,
            retry_after=err_retry,
            request_id=req_id,
        )
        return {
            "ok": False,
            "saved": False,
            "latency_ms": latency_ms,
            "model": cfgv.get("model"),
            "error": err_obj["message"],
            "error_detail": err_obj,
        }

    saved = False
    config_payload = None
    from app.platform.runtime.profile import get_profile_defaults

    if body.save_on_success and get_profile_defaults().allows_cloud_byok_persistence:
        if isinstance(session, AsyncSession):
            await _persist_llm_and_billing(session, conn_data=save_fields, billing_in=None)
        else:
            from app.db import SessionLocal

            async with SessionLocal() as own_session:
                await _persist_llm_and_billing(own_session, conn_data=save_fields, billing_in=None)
        saved = True
        config_payload = await _llm_payload()

    response_data: dict = {
        "ok": True,
        "saved": saved,
        "latency_ms": latency_ms,
        "model": cfgv.get("model"),
    }
    if config_payload is not None:
        response_data["config"] = config_payload
    return response_data


# --------------------------------------------------------------------------
# 多用户双轨模型配置: 工作区专属 BYOK + Owner 共享默认模型开关 (v4.7)
# --------------------------------------------------------------------------
class LlmSharingUpdate(BaseModel):
    enabled: bool
    per_workspace_daily_limit_cny: str | None = None


class WorkspaceLlmUpdate(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class WorkspaceLlmTest(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    save_on_success: bool = False


async def _workspace_llm_payload(ws: Workspace, *, is_owner: bool) -> dict:
    from app.ai.llm.adapter import get_llm_sharing_config, get_workspace_llm_config, workspace_llm_setting_key
    from app.platform.runtime.profile import get_profile_defaults

    effective = await get_workspace_llm_config(ws.id, is_owner=is_owner)
    sharing = await get_llm_sharing_config()
    local_only = not get_profile_defaults().allows_cloud_byok_persistence
    has_byok = effective.get("source") in ("local_byok", "edge_daemon", "byok")
    if not has_byok and not local_only:
        key = workspace_llm_setting_key(ws.id)
        try:
            from app.db import SessionLocal

            async with SessionLocal() as s:
                row = (await s.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
            has_byok = bool(row and isinstance(row.value, dict) and open_setting(key, row.value).get("api_key"))
        except Exception:
            has_byok = False

    return {
        "active": _llm_configured(effective),
        "source": effective.get("source", "none"),
        "storage": effective.get("storage") or effective.get("source", "none"),
        "local_byok_only": local_only,
        "has_byok": has_byok,
        "provider": effective.get("provider") or None,
        "base_url": effective.get("base_url") or None,
        "model": effective.get("model") or None,
        "api_key_set": bool(effective.get("api_key")),
        "preset_id": detect_preset_id(effective.get("provider"), effective.get("base_url")),
        "presets": serialize_presets(),
        "sharing_enabled": bool(sharing["enabled"]),
    }


@router.get("/settings/llm-sharing", dependencies=[Depends(require_local_owner)])
async def get_llm_sharing():
    from app.ai.llm.adapter import get_llm_sharing_config

    return await get_llm_sharing_config()


@router.put("/settings/llm-sharing", dependencies=[Depends(require_local_owner)])
async def update_llm_sharing(
    body: LlmSharingUpdate,
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import LLM_SHARING_SETTING_KEY

    payload = {"enabled": bool(body.enabled)}
    row = (
        await session.execute(select(AppSetting).where(AppSetting.key == LLM_SHARING_SETTING_KEY).with_for_update())
    ).scalar_one_or_none()
    if row:
        row.value = payload
    else:
        session.add(AppSetting(key=LLM_SHARING_SETTING_KEY, value=payload))
    await session.commit()
    return payload


@router.get("/settings/workspace-llm")
async def get_workspace_llm(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    return await _workspace_llm_payload(ws, is_owner=scope.is_owner)


@router.put("/settings/workspace-llm")
async def update_workspace_llm(
    body: WorkspaceLlmUpdate,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import workspace_llm_setting_key
    from app.platform.runtime.profile import get_profile_defaults

    if ws.is_demo:
        raise HTTPException(status_code=403, detail="演示工作区不支持写入模型密钥。")
    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人 API Key，请在本机浏览器或本机守护进程中配置模型。",
            },
        )
    key = workspace_llm_setting_key(ws.id)
    row = (await session.execute(select(AppSetting).where(AppSetting.key == key).with_for_update())).scalar_one_or_none()
    existing = open_setting(key, row.value) if row and isinstance(row.value, dict) else {}

    raw = {k: v.strip() for k, v in body.model_dump(exclude_none=True).items() if isinstance(v, str) and v.strip()}
    if not raw:
        raise HTTPException(status_code=422, detail=localized_message("errors.there_are_no_fields_to_update"))

    merged = {**existing, **raw}
    if not (merged.get("provider") and merged.get("base_url") and merged.get("model") and merged.get("api_key")):
        raise HTTPException(status_code=422, detail="请完整填写服务商、接口地址、模型名称与 API Key。")

    await validate_model_url(merged["base_url"])
    sealed = seal_setting(key, merged)
    if row:
        row.value = sealed
    else:
        session.add(AppSetting(key=key, value=sealed))
    await session.commit()
    return await _workspace_llm_payload(ws, is_owner=scope.is_owner)


@router.delete("/settings/workspace-llm")
async def delete_workspace_llm(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import workspace_llm_setting_key

    key = workspace_llm_setting_key(ws.id)
    await session.execute(delete(AppSetting).where(AppSetting.key == key))
    await session.commit()
    return await _workspace_llm_payload(ws, is_owner=scope.is_owner)


@router.post("/settings/workspace-llm/test")
async def test_workspace_llm(
    body: WorkspaceLlmTest,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    request: Request = None,
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import get_workspace_llm_config, prompt_messages, workspace_llm_setting_key

    lang = negotiated_language(request.headers.get("accept-language", "")) if isinstance(request, Request) else "zh-CN"
    req_id = getattr(getattr(request, "state", None), "request_id", None) or current_correlation_id()

    current = await get_workspace_llm_config(ws.id, is_owner=scope.is_owner)
    raw = {
        k: v.strip()
        for k, v in body.model_dump(exclude_none=True, exclude={"save_on_success"}).items()
        if isinstance(v, str) and v.strip()
    }
    cfgv = {**current, **raw}
    if not (cfgv.get("provider") and cfgv.get("base_url") and cfgv.get("model") and cfgv.get("api_key")):
        err_obj = build_error_object(
            "LLM_NOT_CONFIGURED",
            lang=lang,
            context={"provider": cfgv.get("provider"), "base_url": cfgv.get("base_url"), "model": cfgv.get("model")},
            request_id=req_id,
            status=422,
        )
        return {
            "ok": False,
            "saved": False,
            "latency_ms": 0,
            "model": cfgv.get("model"),
            "error": err_obj["message"],
            "error_detail": err_obj,
        }

    await validate_model_url(cfgv["base_url"])
    t0 = time.monotonic()
    result = await adapter.complete(
        prompt_messages("你是连接测试助手。", "请只回复两个字符: OK"),
        cfg=cfgv,
        timeout=30.0,
        billing_scope=BillingScope(ws.id, "settings:workspace_llm_test"),
    )
    latency_ms = int((time.monotonic() - t0) * 1000)
    if not result.ok:
        err_code, err_ctx, err_retry = classify_llm_error(
            result.error,
            cfg=cfgv,
            upstream_error=result.upstream_error,
            stream_error=(result.meta or {}).get("stream_error"),
        )
        err_obj = build_error_object(err_code, lang=lang, context=err_ctx, retry_after=err_retry, request_id=req_id)
        return {
            "ok": False,
            "saved": False,
            "latency_ms": latency_ms,
            "model": cfgv.get("model"),
            "error": err_obj["message"],
            "error_detail": err_obj,
        }

    saved = False
    from app.platform.runtime.profile import get_profile_defaults

    if body.save_on_success and not ws.is_demo and get_profile_defaults().allows_cloud_byok_persistence:
        key = workspace_llm_setting_key(ws.id)
        to_save = {
            "provider": cfgv["provider"],
            "base_url": cfgv["base_url"],
            "model": cfgv["model"],
            "api_key": cfgv["api_key"],
        }
        row = (await session.execute(select(AppSetting).where(AppSetting.key == key).with_for_update())).scalar_one_or_none()
        sealed = seal_setting(key, to_save)
        if row:
            row.value = sealed
        else:
            session.add(AppSetting(key=key, value=sealed))
        await session.commit()
        saved = True

    return {
        "ok": True,
        "saved": saved,
        "latency_ms": latency_ms,
        "model": cfgv.get("model"),
        "config": await _workspace_llm_payload(ws, is_owner=scope.is_owner),
    }


# --------------------------------------------------------------------------
# GitHub token: 设置页在线配置(AppSetting 'github' 优先, env 兜底)
# --------------------------------------------------------------------------
class GithubUpdate(BaseModel):
    token: str


async def _github_payload() -> dict:
    token = await get_github_token()
    cfg = get_settings()
    if not token:
        return {"active": False, "token_hint": None, "source": "none", "writes_enabled": False}
    # 判断来源: DB 行存在 → db
    from app.db import SessionLocal

    async with SessionLocal() as s:
        row = (await s.execute(select(AppSetting).where(AppSetting.key == "github"))).scalar_one_or_none()
    return {
        "active": True,
        "writes_enabled": False,
        "token_hint": _hint(token),
        "source": "db" if row else "env",
        "target_repo": cfg.portal_target_repo,
        "base_branch": cfg.portal_base_branch,
        "content_dir": cfg.portal_content_dir,
    }


@router.get("/settings/github", dependencies=[Depends(require_local_owner)])
async def get_github():
    return await _github_payload()


@router.put("/settings/github", dependencies=[Depends(require_local_owner)])
async def update_github(body: GithubUpdate, session: AsyncSession = Depends(get_session)):
    token = body.token.strip()
    if not token:
        raise HTTPException(status_code=422, detail=localized_message("errors.enter_a_token"))
    row = (await session.execute(select(AppSetting).where(AppSetting.key == "github"))).scalar_one_or_none()
    if not row:
        row = AppSetting(key="github", value=seal_setting("github", {"token": token}))
        session.add(row)
    else:
        open_setting("github", row.value)
        row.value = seal_setting("github", {"token": token})
    await session.commit()
    set_github_token_cache(None)
    return await _github_payload()


@router.delete("/settings/github", dependencies=[Depends(require_local_owner)])
async def reset_github(session: AsyncSession = Depends(get_session)):
    await session.execute(delete(AppSetting).where(AppSetting.key == "github"))
    await session.commit()
    set_github_token_cache(None)
    return {"reset": True}

# GitCode project reads use the selected workspace's credential. The personal
# installation continues to support its existing GITCODE_TOKEN fallback.
@router.get("/settings/gitcode")
async def get_gitcode_read_settings(
    ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session),
):
    row = await session.get(AppSetting, f"gitcode:{ws.id}")
    value = open_setting(f"gitcode:{ws.id}", row.value) if row else {}
    return {"active": bool(value.get("token")), "writes_enabled": False}


@router.put("/settings/gitcode")
async def update_gitcode_read_settings(
    body: GithubUpdate, ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session),
):
    token = body.token.strip()
    if not token or len(token) > 2048 or any(not 33 <= ord(ch) <= 126 for ch in token):
        raise HTTPException(422, localized_message("errors.invalid_gitcode_token_format"))
    key = f"gitcode:{ws.id}"
    row = await session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=seal_setting(key, {"token": token})))
    else:
        open_setting(key, row.value)
        row.value = seal_setting(key, {"token": token})
    await session.commit()
    return {"active": True, "writes_enabled": False}


@router.delete("/settings/gitcode")
async def reset_gitcode_read_settings(
    ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session),
):
    await session.execute(delete(AppSetting).where(AppSetting.key == f"gitcode:{ws.id}"))
    await session.commit()
    return {"active": False, "writes_enabled": False}


class AsrUpdate(BaseModel):
    provider: str = "siliconflow"
    base_url: str = "https://api.siliconflow.cn/v1/audio/transcriptions"
    model: str = "FunAudioLLM/SenseVoiceSmall"
    api_key: str | None = None


@router.get("/settings/asr")
async def get_asr_settings(
    ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session),
):
    from app.platform.asr import serialize_asr_settings

    return await serialize_asr_settings(session, ws.id)


@router.put("/settings/asr")
async def update_asr_settings(
    body: AsrUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.platform.asr import AsrError, save_workspace_asr_settings
    from app.platform.runtime.profile import get_profile_defaults

    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人语音 API Key，请在本机浏览器中保存语音模型配置。",
            },
        )

    try:
        return await save_workspace_asr_settings(
            session,
            ws.id,
            provider=body.provider,
            base_url=body.base_url,
            model=body.model,
            api_key=body.api_key,
        )
    except AsrError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc


@router.delete("/settings/asr")
async def reset_asr_settings(
    ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session),
):
    from app.platform.asr import reset_workspace_asr_settings

    return await reset_workspace_asr_settings(session, ws.id)


@router.post("/settings/asr/test")
async def test_asr_settings(
    body: AsrUpdate | None = Body(default=None),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.platform.asr import AsrError, resolve_asr_config, test_asr_connection

    cfg = await resolve_asr_config(session, ws.id)
    if body is not None:
        cfg = {
            **cfg,
            "provider": body.provider or cfg.get("provider"),
            "base_url": body.base_url or cfg.get("base_url"),
            "model": body.model or cfg.get("model"),
            "api_key": (body.api_key or "").strip() or cfg.get("api_key"),
        }
    try:
        return await test_asr_connection(cfg)
    except AsrError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc


class TtsUpdate(BaseModel):
    provider: str = "minimax"
    base_url: str = "https://api.minimaxi.com/v1/t2a_v2"
    model: str = "speech-2.6-hd"
    voice: str = "male-qn-jingying"
    voice_secondary: str = "female-shaonv"
    instructions: str = ""
    api_key: str | None = None
    sample_text: str | None = None


@router.get("/settings/tts")
async def get_tts_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.platform.tts import serialize_tts_settings

    return await serialize_tts_settings(session, ws.id)


@router.put("/settings/tts")
async def update_tts_settings(
    body: TtsUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.platform.runtime.profile import get_profile_defaults

    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人语音 API Key，请在本机浏览器中保存语音模型配置。",
            },
        )
    from app.platform.tts import TtsError, save_workspace_tts_settings

    try:
        return await save_workspace_tts_settings(
            session,
            ws.id,
            provider=body.provider,
            base_url=body.base_url,
            model=body.model,
            voice=body.voice,
            voice_secondary=body.voice_secondary,
            instructions=body.instructions,
            api_key=body.api_key,
        )
    except TtsError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc


@router.delete("/settings/tts")
async def reset_tts_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    from app.platform.tts import reset_workspace_tts_settings

    return await reset_workspace_tts_settings(session, ws.id)


@router.post("/settings/tts/test")
async def test_tts_settings(
    body: TtsUpdate | None = Body(default=None),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区不支持试听或外部调用。"})
    from app.platform.tts import TtsError, resolve_workspace_tts_config, test_tts_connection

    cfg = await resolve_workspace_tts_config(session, ws.id)
    sample_text = "你好，这是 InterviewBuddy 真人播客音色试听，祝你面试顺利。"
    voice_override: str | None = None
    if body is not None:
        cfg = {
            **cfg,
            "provider": body.provider or cfg.get("provider"),
            "base_url": body.base_url or cfg.get("base_url"),
            "model": body.model or cfg.get("model"),
            "voice": body.voice or cfg.get("voice"),
            "voice_secondary": body.voice_secondary or cfg.get("voice_secondary"),
            "instructions": body.instructions if body.instructions is not None else cfg.get("instructions", ""),
            "api_key": (body.api_key or "").strip() or cfg.get("api_key"),
        }
        if body.sample_text and body.sample_text.strip():
            sample_text = body.sample_text.strip()[:120]
        if body.voice and body.voice.strip():
            voice_override = body.voice.strip()
    try:
        return await test_tts_connection(cfg, sample_text=sample_text, voice=voice_override)
    except TtsError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from exc


class LocalByokTestBody(BaseModel):
    kind: Literal["llm", "tts", "asr"] = "llm"
    transport: Literal["browser_local", "edge_daemon"] = "browser_local"
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    model_id: str | None = None
    api_key: str | None = None
    voice: str | None = None
    voice_secondary: str | None = None
    instructions: str | None = None
    sample_text: str | None = None


_OVERSEAS_HOSTS = ("api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com", "openrouter.ai")


def _friendly_connectivity_hint(err_code: str, base_url: str, transport: str) -> str:
    low_url = (base_url or "").lower()
    is_overseas = any(h in low_url for h in _OVERSEAS_HOSTS)
    if err_code in ("LLM_AUTH_FAILED", "UNAUTHORIZED"):
        return "API Key 无效或已过期，请核对控制台复制的完整密钥（注意不要多复制空格）。"
    if err_code in ("LLM_MODEL_NOT_FOUND", "NOT_FOUND"):
        return "服务商提示找不到该模型名称，请检查模型 ID 拼写或切换预设列表中的模型。"
    if err_code in ("LLM_RATE_LIMITED", "LLM_INSUFFICIENT_BALANCE"):
        return "模型服务商账户余额不足或触发限流，请前往对应服务商控制台检查额度。"
    if transport == "edge_daemon":
        return "本机守护进程未在线或本地模型调用失败，请确认终端已运行 `interviewbuddy daemon start`。"
    if is_overseas:
        return "国内云端服务器直连海外模型接口容易超时。推荐换用国内直连模型（DeepSeek / 通义千问 / 智谱 / 硅基流动），或切换「本机守护进程」走你电脑的网络直连。"
    return "连接模型接口失败，请检查接口地址（Base URL）是否完整有效，或稍后重试。"


@router.post("/settings/local-byok/test")
async def test_local_byok_ephemeral(
    body: LocalByokTestBody,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    request: Request = None,
    session: AsyncSession = Depends(get_session),
):
    """Ephemeral live test for local BYOK (LLM / TTS / ASR). Never writes credentials to DB and skips all billing."""
    if ws.is_demo and not scope.is_owner:
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区不支持测试外部密钥。"})
    lang = negotiated_language(request.headers.get("accept-language", "")) if isinstance(request, Request) else "zh-CN"
    req_id = getattr(getattr(request, "state", None), "request_id", None) or current_correlation_id()

    if body.kind == "tts":
        from app.platform.tts import TtsError, resolve_workspace_tts_config, test_tts_connection

        base = await resolve_workspace_tts_config(session, ws.id)
        cfg = {
            **base,
            "provider": (body.provider or base.get("provider") or "minimax").strip(),
            "base_url": (body.base_url or base.get("base_url") or "").strip(),
            "model": (body.model or base.get("model") or "").strip(),
            "voice": (body.voice or base.get("voice") or "").strip(),
            "voice_secondary": (body.voice_secondary or base.get("voice_secondary") or "").strip(),
            "instructions": body.instructions if body.instructions is not None else base.get("instructions", ""),
            "api_key": (body.api_key or "").strip() or base.get("api_key", ""),
        }
        try:
            res = await test_tts_connection(
                cfg,
                sample_text=(body.sample_text or "你好，这是 InterviewBuddy 语音连接测试。").strip()[:120],
                voice=(body.voice or "").strip() or None,
            )
            return {**res, "saved_to_cloud": False, "storage": "browser_local"}
        except TtsError as exc:
            return {"ok": False, "saved_to_cloud": False, "error": exc.message, "code": exc.code}

    if body.kind == "asr":
        from app.platform.asr import AsrError, resolve_asr_config, test_asr_connection

        base = await resolve_asr_config(session, ws.id)
        cfg = {
            **base,
            "provider": (body.provider or base.get("provider") or "siliconflow").strip(),
            "base_url": (body.base_url or base.get("base_url") or "").strip(),
            "model": (body.model or base.get("model") or "").strip(),
            "api_key": (body.api_key or "").strip() or base.get("api_key", ""),
        }
        try:
            res = await test_asr_connection(cfg)
            return {**res, "saved_to_cloud": False, "storage": "browser_local"}
        except AsrError as exc:
            return {"ok": False, "saved_to_cloud": False, "error": exc.message, "code": exc.code}

    # kind == "llm"
    from app.ai.llm.adapter import prompt_messages
    from app.platform.runtime.edge_llm_bridge import resolve_edge_daemon_llm

    if body.transport == "edge_daemon":
        cfgv = resolve_edge_daemon_llm(ws.id, override_model_id=body.model_id or body.model)
        if cfgv is None:
            return {
                "ok": False,
                "saved_to_cloud": False,
                "latency_ms": 0,
                "model": body.model or body.model_id,
                "error": "未检测到在线的本机守护进程模型，请先运行 `interviewbuddy model setup` 与 `interviewbuddy daemon start`。",
                "hint": _friendly_connectivity_hint("DEVICE_OFFLINE", "", "edge_daemon"),
            }
    else:
        provider = (body.provider or "").strip().lower()
        base_url = (body.base_url or "").strip().rstrip("/")
        model = (body.model or "").strip()
        api_key = (body.api_key or "").strip()
        if not (provider and base_url and model and api_key):
            return {
                "ok": False,
                "saved_to_cloud": False,
                "latency_ms": 0,
                "model": model or None,
                "error": "请完整填写服务商、接口地址、模型名称与 API Key。",
                "hint": "选择预设服务商会自动填好接口地址和默认模型，只需粘贴 API Key 即可。",
            }
        await validate_model_url(base_url)
        cfgv = {
            "provider": provider,
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
            "source": "local_byok",
            "storage": "browser_local",
        }

    t0 = time.monotonic()
    result = await adapter.complete(
        prompt_messages("你是连接测试助手。", "请只回复两个字符: OK"),
        cfg=cfgv,
        timeout=25.0,
        max_tokens=32,
        billing_scope=BillingScope(ws.id, "settings:local_byok_test"),
    )
    latency_ms = int((time.monotonic() - t0) * 1000)
    if not result.ok:
        err_code, err_ctx, err_retry = classify_llm_error(
            result.error,
            cfg=cfgv,
            upstream_error=result.upstream_error,
            stream_error=(result.meta or {}).get("stream_error"),
        )
        err_obj = build_error_object(err_code, lang=lang, context=err_ctx, retry_after=err_retry, request_id=req_id)
        return {
            "ok": False,
            "saved_to_cloud": False,
            "latency_ms": latency_ms,
            "model": cfgv.get("model"),
            "error": err_obj["message"],
            "hint": _friendly_connectivity_hint(err_code, str(cfgv.get("base_url") or ""), body.transport),
            "error_detail": err_obj,
        }
    return {
        "ok": True,
        "saved_to_cloud": False,
        "storage": "local_keychain" if body.transport == "edge_daemon" else "browser_local",
        "latency_ms": latency_ms,
        "provider": cfgv.get("provider"),
        "model": cfgv.get("model"),
        "reply_preview": (result.content or "").strip()[:40],
    }


@router.delete("/settings/cloud-byok-cleanup")
async def cleanup_legacy_cloud_byok_keys(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    """Wipe any legacy cloud-persisted BYOK / billing rows for this workspace (and owner global DB overrides)."""
    if ws.is_demo and not scope.is_owner:
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区不支持此操作。"})
    keys = [f"ws:{ws.id}:llm", f"ws:{ws.id}:llm_registry", f"asr:{ws.id}", f"tts:{ws.id}"]
    if scope.is_owner:
        keys.extend(["llm", "llm_registry", BILLING_SETTING_KEY])
    res = await session.execute(delete(AppSetting).where(AppSetting.key.in_(keys)))
    await session.commit()
    set_llm_config_cache(None)
    return {"cleaned_count": int(res.rowcount or 0)}
