"""OAuth 2.0 PKCE flows and owner-managed developer token routes (/api/v1/auth/*)."""
from __future__ import annotations

import hmac
import sys
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import require_auth, require_local_owner
from app.db import get_session
from app.models.auth import AuthAccount, AuthSession
from app.models.workspace import Workspace
from app.platform.auth.developer_tokens import (
    issue_developer_token,
    list_developer_tokens,
    revoke_developer_token,
)
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.auth.oauth import begin_oauth_flow, complete_oauth_callback
from app.platform.auth.security import (
    auth_digest,
    is_secure_request,
    read_session_cookie,
    resolve_public_origin,
)
from app.platform.auth.sessions import issue_browser_session

router = APIRouter()

_OAUTH_STATE_COOKIE_SECURE = "__Host-cp_oauth_state"
_OAUTH_STATE_COOKIE_PLAIN = "cp_oauth_state"


def _parent_attr(name: str, default: Any) -> Any:
    """Resolve an attribute on ``app.api.v1.auth`` at call time so monkeypatches propagate."""
    mod = sys.modules.get("app.api.v1.auth")
    return getattr(mod, name, default) if mod is not None else default


def _default_no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


class IssueDeveloperTokenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=200)
    days: int = Field(default=90, ge=1, le=365)
    for_username: str | None = Field(default=None, max_length=64)


def _set_oauth_state_cookie(request: Request, response: Response, raw_state: str, *, max_age: int) -> None:
    is_secure = _parent_attr("is_secure_request", is_secure_request)
    digest = _parent_attr("auth_digest", auth_digest)
    secure = is_secure(request)
    name = _OAUTH_STATE_COOKIE_SECURE if secure else _OAUTH_STATE_COOKIE_PLAIN
    response.set_cookie(
        key=name,
        value=digest("oauth-cookie", raw_state),
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )


def _clear_oauth_state_cookie(request: Request, response: Response) -> None:
    is_secure = _parent_attr("is_secure_request", is_secure_request)
    secure = is_secure(request)
    for name, sec in ((_OAUTH_STATE_COOKIE_SECURE, True), (_OAUTH_STATE_COOKIE_PLAIN, False)):
        if name in request.cookies or sec == secure:
            response.delete_cookie(key=name, path="/", httponly=True, secure=sec, samesite="lax")


def intent_hint(request: Request) -> str:
    return request.query_params.get("intent", "login")


@router.get("/oauth/{provider}/start")
async def oauth_start(
    provider: str,
    request: Request,
    intent: str = Query(default="login"),
    redirect_to: str = Query(default="/chat"),
    format: str = Query(default="redirect"),
    session: AsyncSession = Depends(get_session),
) -> Response:
    req_auth = _parent_attr("require_auth", require_auth)
    resolve_origin = _parent_attr("resolve_public_origin", resolve_public_origin)
    begin_flow = _parent_attr("begin_oauth_flow", begin_oauth_flow)
    set_cookie = _parent_attr("_set_oauth_state_cookie", _set_oauth_state_cookie)

    account_id: int | None = None
    if intent in {"link", "github_repo"}:
        principal = await req_auth(
            request=request,
            authorization=request.headers.get("authorization"),
            x_api_token=request.headers.get("x-api-token"),
        )
        if principal.account_id is None:
            raise HTTPException(status_code=400, detail="仅账号会话支持绑定第三方平台。")
        account_id = principal.account_id
        if provider.strip().lower() == "github" and intent == "github_repo":
            ws_id = principal.workspace_id
            if ws_id is None:
                acct_row = await session.get(AuthAccount, account_id)
                ws_id = getattr(acct_row, "workspace_id", None) if acct_row is not None else None
            ws_row = await session.get(Workspace, int(ws_id)) if ws_id is not None else None
            if ws_row is not None:
                require_pack_capability(ws_row, "repo_scan")

    public_origin = resolve_origin(request)
    payload = await begin_flow(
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
    set_cookie(request, resp, payload["state"], max_age=int(payload.get("expires_in") or 600))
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
    is_secure = _parent_attr("is_secure_request", is_secure_request)
    digest = _parent_attr("auth_digest", auth_digest)
    get_intent_hint = _parent_attr("intent_hint", intent_hint)
    clear_cookie = _parent_attr("_clear_oauth_state_cookie", _clear_oauth_state_cookie)
    read_sess_cookie = _parent_attr("read_session_cookie", read_session_cookie)
    resolve_origin = _parent_attr("resolve_public_origin", resolve_public_origin)
    complete_cb = _parent_attr("complete_oauth_callback", complete_oauth_callback)
    issue_sess = _parent_attr("issue_browser_session", issue_browser_session)

    if error or not code or not state:
        reason = error or "missing_code"
        return RedirectResponse(f"/login?{urlencode({'oauth_error': reason, 'provider': provider})}", status_code=302)

    raw_oauth_cookie = (
        request.cookies.get(_OAUTH_STATE_COOKIE_SECURE)
        if is_secure(request)
        else (request.cookies.get(_OAUTH_STATE_COOKIE_SECURE) or request.cookies.get(_OAUTH_STATE_COOKIE_PLAIN))
    )
    expected_oauth_cookie = digest("oauth-cookie", state.strip())
    if not raw_oauth_cookie or not hmac.compare_digest(raw_oauth_cookie, expected_oauth_cookie):
        target = "/settings" if get_intent_hint(request) == "link" else "/login"
        mismatch_resp = RedirectResponse(
            f"{target}?{urlencode({'oauth_error': 'oauth_state_mismatch', 'provider': provider})}",
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )
        clear_cookie(request, mismatch_resp)
        return mismatch_resp

    cur_sess: AuthSession | None = None
    raw_sess = read_sess_cookie(request)
    if raw_sess:
        cand_sess = await session.get(AuthSession, digest("session", raw_sess))
        now_utc = datetime.now(timezone.utc)
        if cand_sess is not None and cand_sess.expires_at > now_utc:
            cur_sess = cand_sess

    public_origin = resolve_origin(request)
    try:
        account, workspace, is_new, intent, redirect_to = await complete_cb(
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
        target = "/settings" if get_intent_hint(request) == "link" else "/login"
        err_resp = RedirectResponse(f"{target}?{urlencode({'oauth_error': msg, 'provider': provider})}", status_code=302)
        clear_cookie(request, err_resp)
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
    clear_cookie(request, redirect_resp)
    await issue_sess(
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


@router.post("/developer-tokens", status_code=201)
async def create_developer_token(
    body: IssueDeveloperTokenBody,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_auth),
    _owner: None = Depends(require_local_owner),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _parent_attr("_no_store", _default_no_store)(response)
    issue_tok = _parent_attr("issue_developer_token", issue_developer_token)
    row, raw_token = await issue_tok(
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
    _parent_attr("_no_store", _default_no_store)(response)
    list_toks = _parent_attr("list_developer_tokens", list_developer_tokens)
    return {"items": await list_toks(session)}


@router.post("/developer-tokens/{token_id}/revoke")
async def post_revoke_developer_token(
    token_id: int,
    response: Response,
    _owner: None = Depends(require_local_owner),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _parent_attr("_no_store", _default_no_store)(response)
    revoke_tok = _parent_attr("revoke_developer_token", revoke_developer_token)
    result = await revoke_tok(session, token_id)
    await session.commit()
    return result
