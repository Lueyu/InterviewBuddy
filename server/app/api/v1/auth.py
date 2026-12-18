"""Unified authentication & OAuth 2.0 PKCE API for InterviewBuddy main app (/api/v1/auth/*)."""
from __future__ import annotations

from datetime import datetime, timezone
import hmac
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_auth, require_local_owner, resolve_principal_workspace_stmt
from app.config import get_settings
from app.db import get_session
from app.models import AppSetting, Workspace
from app.models.auth import AuthAccount, AuthSession
from app.platform.runtime.profile import get_profile_defaults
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


class IssueDeveloperTokenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=200)
    days: int = Field(default=90, ge=1, le=365)
    for_username: str | None = Field(default=None, max_length=64)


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


_OAUTH_STATE_COOKIE_SECURE = "__Host-cp_oauth_state"
_OAUTH_STATE_COOKIE_PLAIN = "cp_oauth_state"


def _set_oauth_state_cookie(request: Request, response: Response, raw_state: str, *, max_age: int) -> None:
    secure = is_secure_request(request)
    name = _OAUTH_STATE_COOKIE_SECURE if secure else _OAUTH_STATE_COOKIE_PLAIN
    response.set_cookie(
        key=name,
        value=auth_digest("oauth-cookie", raw_state),
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )


def _clear_oauth_state_cookie(request: Request, response: Response) -> None:
    secure = is_secure_request(request)
    for name, sec in ((_OAUTH_STATE_COOKIE_SECURE, True), (_OAUTH_STATE_COOKIE_PLAIN, False)):
        if name in request.cookies or sec == secure:
            response.delete_cookie(key=name, path="/", httponly=True, secure=sec, samesite="lax")


@router.get("/oauth/{provider}/start")
async def oauth_start(
    provider: str,
    request: Request,
    intent: str = Query(default="login"),
    redirect_to: str = Query(default="/chat"),
    format: str = Query(default="redirect"),
    session: AsyncSession = Depends(get_session),
) -> Response:
    account_id: int | None = None
    if intent in {"link", "github_repo"}:
        principal = await require_auth(
            request=request,
            authorization=request.headers.get("authorization"),
            x_api_token=request.headers.get("x-api-token"),
        )
        if principal.account_id is None:
            raise HTTPException(status_code=400, detail="仅账号会话支持绑定第三方平台。")
        account_id = principal.account_id

    public_origin = resolve_public_origin(request)
    payload = await begin_oauth_flow(
        session,
        provider,
        public_origin=public_origin,
        intent=intent,
        account_id=account_id,
        redirect_to=redirect_to,
    )
    resp: Response = (
        JSONResponse(payload, headers={"Cache-Control": "no-store"})
        if format == "json"
        else RedirectResponse(payload["authorize_url"], status_code=302, headers={"Cache-Control": "no-store"})
    )
    _set_oauth_state_cookie(request, resp, payload["state"], max_age=int(payload.get("expires_in") or 600))
    return resp


@router.get("/oauth/{provider}/callback")
async def oauth_callback(
    provider: str,
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> Response:
    if error or not code or not state:
        reason = error or "missing_code"
        return RedirectResponse(f"/login?{urlencode({'oauth_error': reason, 'provider': provider})}", status_code=302)

    raw_oauth_cookie = (
        request.cookies.get(_OAUTH_STATE_COOKIE_SECURE)
        if is_secure_request(request)
        else (request.cookies.get(_OAUTH_STATE_COOKIE_SECURE) or request.cookies.get(_OAUTH_STATE_COOKIE_PLAIN))
    )
    expected_oauth_cookie = auth_digest("oauth-cookie", state.strip())
    if not raw_oauth_cookie or not hmac.compare_digest(raw_oauth_cookie, expected_oauth_cookie):
        target = "/settings" if intent_hint(request) == "link" else "/login"
        mismatch_resp = RedirectResponse(
            f"{target}?{urlencode({'oauth_error': 'oauth_state_mismatch', 'provider': provider})}",
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )
        _clear_oauth_state_cookie(request, mismatch_resp)
        return mismatch_resp

    cur_sess: AuthSession | None = None
    raw_sess = read_session_cookie(request)
    if raw_sess:
        cand_sess = await session.get(AuthSession, auth_digest("session", raw_sess))
        now_utc = datetime.now(timezone.utc)
        if cand_sess is not None and cand_sess.expires_at > now_utc:
            cur_sess = cand_sess

    public_origin = resolve_public_origin(request)
    try:
        account, workspace, is_new, intent, redirect_to = await complete_oauth_callback(
            session,
            provider,
            code=code,
            state=state,
            public_origin=public_origin,
            current_account_id=cur_sess.account_id if cur_sess is not None else None,
            enforce_link_session=True,
        )
    except HTTPException as exc:
        if exc.status_code == 403 and isinstance(exc.detail, dict) and exc.detail.get("code") == "OAUTH_LINK_SESSION_MISMATCH":
            await session.rollback()
            raise
        msg = exc.detail if isinstance(exc.detail, str) else "oauth_failed"
        target = "/settings" if intent_hint(request) == "link" else "/login"
        err_resp = RedirectResponse(f"{target}?{urlencode({'oauth_error': msg, 'provider': provider})}", status_code=302)
        _clear_oauth_state_cookie(request, err_resp)
        return err_resp

    existing_dev_token_id: int | None = None
    if intent in {"link", "github_repo"}:
        if cur_sess is None or cur_sess.account_id != account.id:
            await session.rollback()
            raise HTTPException(
                status_code=403,
                detail={"code": "OAUTH_LINK_SESSION_MISMATCH", "message": "当前登录会话与绑定发起账号不一致，已拒绝本次操作。"},
            )
        existing_dev_token_id = cur_sess.developer_token_id

    if intent == "github_repo":
        sep = "&" if "?" in redirect_to else "?"
        dest = f"{redirect_to}{sep}github_connected=1"
    elif intent == "link":
        dest = "/settings?linked=" + provider
    else:
        dest = "/onboarding" if is_new else redirect_to
    redirect_resp = RedirectResponse(dest, status_code=302, headers={"Cache-Control": "no-store"})
    _clear_oauth_state_cookie(request, redirect_resp)
    await issue_browser_session(
        session,
        request,
        redirect_resp,
        account=account,
        workspace=workspace,
        is_owner=account.is_owner,
        auth_method="oauth",
        remember_me=True,
        developer_token_id=existing_dev_token_id,
    )
    await session.commit()
    return redirect_resp


def intent_hint(request: Request) -> str:
    return request.query_params.get("intent", "login")


@router.post("/developer-tokens", status_code=201)
async def create_developer_token(
    body: IssueDeveloperTokenBody,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_auth),
    _owner: None = Depends(require_local_owner),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    row, raw_token = await issue_developer_token(
        session,
        note=body.note,
        days=body.days,
        issued_by_account_id=principal.account_id,
        for_username=body.for_username,
    )
    await session.commit()
    return {
        "id": row.id,
        "token": raw_token,
        "token_prefix": row.token_prefix,
        "bound_account_id": row.bound_account_id,
        "note": row.note,
        "status": "ACTIVE",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
    }


@router.get("/developer-tokens")
async def get_developer_tokens(
    response: Response,
    _owner: None = Depends(require_local_owner),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    return {"items": await list_developer_tokens(session)}


@router.post("/developer-tokens/{token_id}/revoke")
async def post_revoke_developer_token(
    token_id: int,
    response: Response,
    _owner: None = Depends(require_local_owner),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _no_store(response)
    result = await revoke_developer_token(session, token_id)
    await session.commit()
    return result
