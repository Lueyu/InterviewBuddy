"""Authenticated principals (HttpOnly Cookie session + PAT) and workspace isolation."""
from datetime import datetime, timezone

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.models import Workspace
from app.models.auth import AuthAccount, DeveloperAccessToken
from app.platform.auth.local_credentials import AuthenticatedPrincipal, authenticate, tenant_workspace_ids
from app.platform.runtime.recovery_control import require_normal

try:
    from app.platform.auth.developer_tokens import TOKEN_PREFIX_HEADER, developer_token_digest
    from app.platform.auth.sessions import authenticate_cookie_session
    from app.platform.auth.security import UNSAFE_METHODS, read_session_cookie, verify_csrf_origin
except ModuleNotFoundError:  # minimal public-only image omits personal cookie auth
    TOKEN_PREFIX_HEADER = None  # type: ignore[assignment]
    developer_token_digest = None  # type: ignore[assignment]
    authenticate_cookie_session = None  # type: ignore[assignment]
    UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
    read_session_cookie = None  # type: ignore[assignment]
    verify_csrf_origin = None  # type: ignore[assignment]


async def _authenticate_developer_token(raw: str) -> AuthenticatedPrincipal:
    """Authenticate an Owner-issued developer access token (`cp_dev_live_...`) for programmatic scraping."""
    from app import db

    if developer_token_digest is None or len(raw) > 512 or not raw.isascii():
        raise HTTPException(status_code=401, detail="invalid token")
    digest = developer_token_digest(raw)
    now = datetime.now(timezone.utc)
    try:
        async with db.SessionLocal() as session, session.begin():
            generation = await require_normal(session)
            row = await session.scalar(
                select(DeveloperAccessToken).where(DeveloperAccessToken.token_hmac_sha256 == digest)
            )
            if row is None:
                raise HTTPException(status_code=401, detail="invalid token")
            if row.revoked_at is not None:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "DEV_TOKEN_REVOKED",
                        "message": "该开发者授权令牌已被管理员吊销 (DEV_TOKEN_REVOKED)。",
                    },
                )
            if row.expires_at <= now:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "DEV_TOKEN_EXPIRED",
                        "message": "该开发者授权令牌已过期，请向管理员重新申请签发。",
                    },
                )
            if row.bound_account_id is None:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "DEV_TOKEN_UNBOUND",
                        "message": "该开发者授权令牌尚未绑定开发者账号。",
                    },
                )
            account = await session.get(AuthAccount, row.bound_account_id)
            if account is None or account.account_tier != "developer":
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "DEVELOPER_TIER_REQUIRED",
                        "message": "该工程诊断能力仅对已通过签发令牌认证的开发者账号开放。",
                    },
                )
            row.last_used_at = now
            return AuthenticatedPrincipal(
                credential_id=f"devtok:{row.id}",
                generation=generation,
                kind="OWNER" if account.is_owner else "WORKSPACE",
                workspace_id=None if account.is_owner else account.workspace_id,
                account_id=account.id,
                username=account.username,
                auth_method="pat",
                account_tier="developer",
            )
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise HTTPException(503, {"code": "AUTH_REGISTRY_UNAVAILABLE"}) from None


async def require_auth(
    request: Request = None,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
) -> AuthenticatedPrincipal:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    elif x_api_token and x_api_token.strip():
        token = x_api_token.strip()

    if token:
        if TOKEN_PREFIX_HEADER and token.lower().startswith(TOKEN_PREFIX_HEADER):
            return await _authenticate_developer_token(token)
        return await authenticate(token)

    if (
        read_session_cookie is not None
        and verify_csrf_origin is not None
        and authenticate_cookie_session is not None
        and request is not None
        and isinstance(request, Request)
        and read_session_cookie(request)
    ):
        verify_csrf_origin(request)
        principal = await authenticate_cookie_session(request)
        if principal is not None:
            return principal
        raise HTTPException(status_code=401, detail="登录会话已失效，请重新登录。")

    return await authenticate(None)


async def require_local_owner(scope: AuthenticatedPrincipal = Depends(require_auth)) -> None:
    if not scope.is_owner:
        raise HTTPException(status_code=403, detail="local owner required")


async def require_developer_or_owner(
    scope: AuthenticatedPrincipal = Depends(require_auth),
) -> AuthenticatedPrincipal:
    if scope.is_owner or scope.account_tier == "developer":
        return scope
    raise HTTPException(
        status_code=403,
        detail={
            "code": "DEVELOPER_TIER_REQUIRED",
            "message": "该工程指标能力仅对管理员或已通过签发令牌认证的开发者账号开放。",
        },
    )


def _non_owner_account_workspace_ids():
    return select(AuthAccount.workspace_id).where(AuthAccount.is_owner.is_(False))


def non_owner_owned_workspace_ids():
    return select(Workspace.id).where(
        Workspace.owner_account_id.is_not(None),
        Workspace.owner_account_id.not_in(select(AuthAccount.id).where(AuthAccount.is_owner.is_(True))),
    )


def resolve_principal_workspace_stmt(_auth: AuthenticatedPrincipal, x_workspace: str | None = None):
    req_slug = (x_workspace or "").strip() or None
    if req_slug == "demo":
        return select(Workspace).where(Workspace.id == -1)

    if _auth.account_id is not None:
        acct_ws_subq = (
            select(AuthAccount.workspace_id)
            .where(AuthAccount.id == _auth.account_id)
            .scalar_subquery()
        )
        stmt = select(Workspace).where(
            Workspace.id == acct_ws_subq,
            Workspace.is_demo.is_(False),
            Workspace.slug != "demo",
        )
        if req_slug is not None:
            stmt = stmt.where(Workspace.slug == req_slug)
        return stmt

    if _auth.is_owner:
        slug = req_slug or get_settings().default_workspace_slug
        return select(Workspace).where(
            Workspace.slug == slug,
            Workspace.is_demo.is_(False),
            Workspace.slug != "demo",
            Workspace.id.not_in(tenant_workspace_ids()),
            Workspace.id.not_in(_non_owner_account_workspace_ids()),
            Workspace.id.not_in(non_owner_owned_workspace_ids()),
        )

    stmt = select(Workspace).where(
        Workspace.id == _auth.workspace_id,
        Workspace.is_demo.is_(False),
        Workspace.slug != "demo",
    )
    if req_slug is not None:
        stmt = stmt.where(Workspace.slug == req_slug)
    return stmt


async def get_workspace(
    request: Request = None,
    session: AsyncSession = Depends(get_session),
    _auth: AuthenticatedPrincipal = Depends(require_auth),
    x_workspace: str | None = Header(default=None),
) -> Workspace:
    req_slug = (x_workspace or "").strip() or None
    statement = resolve_principal_workspace_stmt(_auth, req_slug)
    ws = (await session.execute(statement)).scalar_one_or_none()
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    ws._auth_principal = _auth
    if isinstance(request, Request):
        request.state.workspace_id = ws.id
    return ws


def get_workspace_principal(
    ws: Workspace = Depends(get_workspace),
) -> AuthenticatedPrincipal | None:
    return getattr(ws, "_auth_principal", None)


async def require_developer_workspace(
    ws: Workspace = Depends(get_workspace),
    _auth: AuthenticatedPrincipal = Depends(require_auth),
) -> Workspace:
    allowed = (not ws.is_demo) and (
        bool(_auth.is_owner)
        or (
            _auth.account_tier == "developer"
            and (
                ws.id == _auth.workspace_id
                or getattr(ws, "owner_account_id", None) == _auth.account_id
            )
        )
    )
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "DEVELOPER_TIER_REQUIRED",
                "message": "该工程诊断能力仅对已通过签发令牌认证的开发者账号开放。",
            },
        )
    return ws
