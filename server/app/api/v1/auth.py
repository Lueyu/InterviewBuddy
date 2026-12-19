"""Unified authentication & OAuth 2.0 PKCE API for InterviewBuddy main app (/api/v1/auth/*)."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.registry import get_harness_registry
from app.ai.packs import DEFAULT_PACK_ID, industry_key_for_pack
from app.api.deps import require_auth, require_local_owner, resolve_principal_workspace_stmt
from app.api.v1.auth_oauth import (
    _OAUTH_STATE_COOKIE_PLAIN,
    _OAUTH_STATE_COOKIE_SECURE,
    IssueDeveloperTokenBody,
    _clear_oauth_state_cookie,
    _set_oauth_state_cookie,
    create_developer_token,
    get_developer_tokens,
    intent_hint,
    oauth_callback,
    oauth_start,
    post_revoke_developer_token,
)
from app.api.v1.auth_oauth import router as _oauth_router
from app.config import get_settings
from app.db import get_session
from app.models import AppSetting, Workspace
from app.models.auth import AuthAccount, AuthSession
from app.platform.auth.developer_tokens import (
    issue_developer_token,
    list_developer_tokens,
    revoke_developer_token,
)
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.auth.oauth import begin_oauth_flow, complete_oauth_callback, list_oauth_providers, unlink_provider
from app.platform.auth.recovery import change_account_password, recover_account_password
from app.platform.auth.registration import claim_owner_with_api_token, has_any_registered_account, register_account
from app.platform.auth.security import (
    auth_digest,
    clear_session_cookie,
    is_secure_request,
    read_session_cookie,
    resolve_public_origin,
)
from app.platform.auth.sessions import (
    has_browser_session,
    issue_browser_session,
    list_account_identities,
    login_with_password,
    login_with_pat,
)
from app.platform.runtime.product_boundary import require_new_pack
from app.platform.runtime.profile import get_profile_defaults

router = APIRouter(prefix="/auth", tags=["auth"])


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


class RegisterBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=128)
    display_name: str | None = Field(default=None, max_length=120)
    remember_me: bool = False
    account_tier: Literal["standard", "developer"] = "standard"
    developer_token: str | None = Field(default=None, max_length=256)
    invite_code: str | None = Field(default=None, max_length=64)
    pack_id: str | None = Field(default=None, max_length=64)


async def _read_invite_policy(session: AsyncSession) -> dict:
    row = await session.get(AppSetting, "auth_invite")
    val = row.value if row is not None and isinstance(row.value, dict) else {}
    codes = [str(c).strip() for c in (val.get("codes") or []) if str(c).strip()]
    return {
        "enabled": bool(val.get("enabled", True)),
        "required": bool(val.get("required", False)),
        "codes": codes,
    }


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    remember_me: bool = False
    developer_token: str | None = Field(default=None, max_length=256)


class PatLoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace: str = Field(default="", max_length=64)
    token: str = Field(min_length=1, max_length=512)


class RecoverBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    recovery_code: str = Field(min_length=16, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)
    developer_token: str | None = Field(default=None, max_length=256)


class ChangePasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str | None = Field(default=None, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class ClaimOwnerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_token: str = Field(min_length=1, max_length=512)


@router.get("/providers")
async def get_auth_providers(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    defaults = get_profile_defaults()
    invite_policy = await _read_invite_policy(session)
    return {
        "session_cookie_present": await has_browser_session(session, request),
        "registration_enabled": bool(get_settings().auth_allow_registration),
        "has_any_account": await has_any_registered_account(session),
        "oauth": list_oauth_providers(include_disabled=False),
        "require_account": defaults.require_account,
        "demo_readonly": defaults.demo_readonly,
        "invite_code_enabled": invite_policy["enabled"] and defaults.invite_code_optional,
        "invite_code_required": invite_policy["required"],
        "password_rules": {
            "min_length": 8,
            "max_length": 128,
            "require_mixed_classes": False,
        },
    }


@router.post("/register", status_code=201)
async def register(
    body: RegisterBody,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    invite_policy = await _read_invite_policy(session)
    supplied_invite = (body.invite_code or "").strip()
    if invite_policy["required"]:
        if not supplied_invite or (invite_policy["codes"] and supplied_invite not in invite_policy["codes"]):
            raise HTTPException(
                status_code=403,
                detail={"code": "INVALID_INVITE_CODE", "message": "邀请码无效或已过期。"},
            )
    elif supplied_invite and invite_policy["codes"] and supplied_invite not in invite_policy["codes"]:
        raise HTTPException(
            status_code=403,
            detail={"code": "INVALID_INVITE_CODE", "message": "邀请码无效或已过期。"},
        )

    selected_pack_id: str | None = None
    selected_industry_key: str | None = None
    selected_target_role: str | None = None
    selected_target_level: str | None = None
    if body.pack_id is not None and body.pack_id.strip():
        clean_pack_id = body.pack_id.strip()
        require_new_pack(clean_pack_id)
        packs_reg = get_harness_registry().packs
        if not packs_reg.all() and not packs_reg.explicitly_cleared:
            packs_reg.load_default_packs()
        loaded_pack = packs_reg.get_loaded(clean_pack_id)
        if packs_reg.all() and loaded_pack is None:
            raise HTTPException(
                status_code=422,
                detail={"code": "UNKNOWN_PACK_ID", "message": f"Unknown pack_id: {clean_pack_id}"},
            )
        selected_pack_id = clean_pack_id
        selected_industry_key = industry_key_for_pack(clean_pack_id, registry=packs_reg)
        if clean_pack_id != DEFAULT_PACK_ID and loaded_pack is not None:
            if loaded_pack.manifest.role_suggestions:
                selected_target_role = str(loaded_pack.manifest.role_suggestions[0].get("zh") or "").strip() or None
            elif loaded_pack.manifest.tracks:
                selected_target_role = loaded_pack.manifest.tracks[0].name_zh
            if loaded_pack.manifest.tracks:
                selected_target_level = str(loaded_pack.manifest.tracks[0].default_level or "").strip() or None

    payload, recovery_code = await register_account(
        session,
        request,
        response,
        username_raw=body.username,
        password=body.password,
        display_name=body.display_name,
        remember_me=body.remember_me,
        account_tier=body.account_tier,
        developer_token=body.developer_token,
        pack_id=selected_pack_id,
        industry_key=selected_industry_key,
        target_role=selected_target_role,
        target_level=selected_target_level,
    )
    resolved_pack_id = selected_pack_id or DEFAULT_PACK_ID
    resolved_industry_key = selected_industry_key or "general"
    return {
        "authenticated": True,
        "auth_method": "password",
        "is_owner": payload.is_owner,
        "account": payload.to_dict(),
        "workspace": {
            "id": payload.workspace_id,
            "slug": payload.workspace_slug,
            "name": payload.workspace_name,
            "pack_id": resolved_pack_id,
            "industry_key": resolved_industry_key,
            "is_demo": False,
        },
        "recovery_code": recovery_code,
        "requires_onboarding": True,
    }


@router.post("/login")
async def login(
    body: LoginBody,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    payload = await login_with_password(
        session,
        request,
        response,
        username_raw=body.username,
        password=body.password,
        remember_me=body.remember_me,
        developer_token=body.developer_token,
    )
    identities = await list_account_identities(session, payload.id)
    return {
        "authenticated": True,
        "auth_method": "password",
        "is_owner": payload.is_owner,
        "account": payload.to_dict(),
        "workspace": {
            "id": payload.workspace_id,
            "slug": payload.workspace_slug,
            "name": payload.workspace_name,
            "is_demo": False,
        },
        "identities": identities,
    }


@router.post("/pat-login")
async def pat_login(
    body: PatLoginBody,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    return await login_with_pat(
        session,
        request,
        response,
        workspace_slug=body.workspace,
        token=body.token,
    )


@router.post("/recover")
async def recover_password(
    body: RecoverBody,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    payload, new_recovery = await recover_account_password(
        session,
        request,
        response,
        username_raw=body.username,
        recovery_code=body.recovery_code,
        new_password=body.new_password,
        developer_token=body.developer_token,
    )
    return {
        "authenticated": True,
        "auth_method": "password",
        "is_owner": payload.is_owner,
        "account": payload.to_dict(),
        "workspace": {
            "id": payload.workspace_id,
            "slug": payload.workspace_slug,
            "name": payload.workspace_name,
            "is_demo": False,
        },
        "recovery_code": new_recovery,
    }


@router.post("/claim-owner")
async def claim_owner(
    body: ClaimOwnerBody,
    request: Request,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    if principal.account_id is None:
        raise HTTPException(status_code=400, detail="请先使用注册账号登录后再认领管理员身份。")
    return await claim_owner_with_api_token(
        session,
        request,
        account_id=principal.account_id,
        api_token_raw=body.api_token,
        auth_method=principal.auth_method,
    )


@router.get("/me")
async def get_me(
    request: Request,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    explicit_x_ws = (request.headers.get("x-workspace") or "").strip() or None

    if principal.account_id is not None:
        account = await session.get(AuthAccount, principal.account_id)
        if account is None:
            raise HTTPException(status_code=401, detail="账号不存在或已失效。")
        default_ws = await session.get(Workspace, account.workspace_id)
        if default_ws is None:
            raise HTTPException(status_code=404, detail="关联数据空间不存在。")
        active_ws = default_ws
        identities = await list_account_identities(session, account.id)
        defaults = get_profile_defaults()
        return {
            "authenticated": True,
            "auth_method": principal.auth_method,
            "is_owner": account.is_owner,
            "require_account": defaults.require_account,
            "demo_readonly": False,
            "account": {
                "id": account.id,
                "username": account.username,
                "display_name": account.display_name,
                "is_owner": account.is_owner,
                "account_tier": account.account_tier,
                "has_password": bool(account.password_hash),
                "workspace_id": default_ws.id,
                "workspace_slug": default_ws.slug,
                "workspace_name": default_ws.name,
            },
            "workspace": {
                "id": active_ws.id,
                "slug": active_ws.slug,
                "name": active_ws.name,
                "is_demo": False,
            },
            "identities": identities,
        }

    # PAT-authenticated principal (header or PAT browser session)
    ws = (await session.execute(resolve_principal_workspace_stmt(principal, explicit_x_ws))).scalar_one_or_none()
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    defaults = get_profile_defaults()
    return {
        "authenticated": True,
        "auth_method": "pat",
        "is_owner": principal.is_owner,
        "require_account": defaults.require_account,
        "demo_readonly": False,
        "account": None,
        "workspace": {
            "id": ws.id,
            "slug": ws.slug,
            "name": ws.name,
            "is_demo": False,
        },
        "identities": [],
    }


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    raw = read_session_cookie(request)
    if raw:
        await session.execute(delete(AuthSession).where(AuthSession.token_hash == auth_digest("session", raw)))
        await session.commit()
    clear_session_cookie(request, response)
    return {"signed_out": True}


@router.post("/password")
async def update_password(
    body: ChangePasswordBody,
    request: Request,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    if principal.account_id is None:
        raise HTTPException(status_code=400, detail="当前为开发者令牌会话，请先使用账号登录后修改密码。")
    new_recovery = await change_account_password(
        session,
        request,
        account_id=principal.account_id,
        current_password=body.current_password,
        new_password=body.new_password,
    )
    return {"updated": True, "recovery_code": new_recovery}


@router.get("/identities")
async def get_identities(
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    linked = (
        await list_account_identities(session, principal.account_id)
        if principal.account_id is not None
        else []
    )
    return {
        "linked": linked,
        "providers": list_oauth_providers(include_disabled=True),
    }


@router.delete("/identities/{provider}")
async def delete_identity(
    provider: str,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    if principal.account_id is None:
        raise HTTPException(status_code=400, detail="仅账号会话支持解绑第三方平台。")
    await unlink_provider(session, principal.account_id, provider)
    return {"unlinked": True, "provider": provider.lower()}


router.include_router(_oauth_router)

__all__ = [
    "router",
    "_no_store",
    "_read_invite_policy",
    "_OAUTH_STATE_COOKIE_SECURE",
    "_OAUTH_STATE_COOKIE_PLAIN",
    "_set_oauth_state_cookie",
    "_clear_oauth_state_cookie",
    "intent_hint",
    "RegisterBody",
    "LoginBody",
    "PatLoginBody",
    "RecoverBody",
    "ChangePasswordBody",
    "IssueDeveloperTokenBody",
    "ClaimOwnerBody",
    "get_auth_providers",
    "register",
    "login",
    "pat_login",
    "recover_password",
    "claim_owner",
    "get_me",
    "logout",
    "update_password",
    "get_identities",
    "delete_identity",
    "oauth_start",
    "oauth_callback",
    "create_developer_token",
    "get_developer_tokens",
    "post_revoke_developer_token",
    "begin_oauth_flow",
    "complete_oauth_callback",
    "issue_developer_token",
    "list_developer_tokens",
    "revoke_developer_token",
    "issue_browser_session",
    "is_secure_request",
    "resolve_public_origin",
    "require_local_owner",
]
