"""浏览器 Cookie 会话签发、密码/PAT 登录、Cookie 鉴权与身份绑定查询。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import secrets

from fastapi import HTTPException, Request, Response
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Workspace
from app.models.auth import AuthAccount, AuthSession, DeveloperAccessToken, UserIdentity
from app.models.local_credential import LocalCredential
from app.platform.auth.developer_tokens import verify_and_bind_developer_token
from app.platform.auth.local_credentials import AuthenticatedPrincipal, tenant_workspace_ids
from app.platform.auth.local_credentials import authenticate as authenticate_pat
from app.platform.auth.registration import _ATTEMPT_WINDOW, AccountPayload
from app.platform.auth.security import (
    PAT_SESSION_HOURS,
    SESSION_DAYS_DEFAULT,
    SESSION_DAYS_REMEMBER,
    AuthRateLimit,
    auth_digest,
    client_ip,
    read_session_cookie,
    record_auth_attempt,
    set_session_cookie,
    verify_password,
)
from app.platform.runtime.recovery_control import require_normal

async def issue_browser_session(
    session: AsyncSession,
    request: Request,
    response: Response,
    *,
    account: AuthAccount | None,
    workspace: Workspace,
    is_owner: bool,
    auth_method: str,
    remember_me: bool = False,
    credential_id: str | None = None,
    developer_token_id: int | None = None,
) -> AuthSession:
    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    if auth_method == "pat":
        ttl = timedelta(hours=PAT_SESSION_HOURS)
    else:
        ttl = timedelta(days=SESSION_DAYS_REMEMBER if remember_me else SESSION_DAYS_DEFAULT)
    expires_at = now + ttl
    ua = (request.headers.get("user-agent") or "")[:256] or None

    row = AuthSession(
        token_hash=auth_digest("session", raw_token),
        account_id=account.id if account else None,
        credential_id=credential_id,
        developer_token_id=developer_token_id,
        workspace_slug=workspace.slug,
        workspace_id=workspace.id,
        is_owner=is_owner,
        auth_method=auth_method,
        remember_me=remember_me,
        user_agent=ua,
        created_at=now,
        expires_at=expires_at,
        last_seen_at=now,
    )
    session.add(row)
    await session.flush()
    set_session_cookie(request, response, raw_token, max_age=int(ttl.total_seconds()))
    return row



async def login_with_password(
    session: AsyncSession,
    request: Request,
    response: Response,
    *,
    username_raw: str,
    password: str,
    remember_me: bool = False,
    developer_token: str | None = None,
) -> AccountPayload:
    username = (username_raw or "").strip().lower()
    await record_auth_attempt(
        session,
        AuthRateLimit("login-ip", client_ip(request), 30, _ATTEMPT_WINDOW),
        AuthRateLimit("login-user", username or "blank", 10, _ATTEMPT_WINDOW),
    )

    account = await session.scalar(select(AuthAccount).where(AuthAccount.username == username))
    if account is None or not account.password_hash:
        await verify_password(password, None)
        raise HTTPException(status_code=401, detail="用户名或密码不正确。")

    if not await verify_password(password, account.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码不正确。")

    dev_token_id: int | None = None
    if account.account_tier == "developer":
        tok_row = await verify_and_bind_developer_token(
            session, developer_token, account_id=account.id
        )
        dev_token_id = tok_row.id

    workspace = await session.get(Workspace, account.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="关联工作区不存在。")

    await issue_browser_session(
        session,
        request,
        response,
        account=account,
        workspace=workspace,
        is_owner=account.is_owner,
        auth_method="password",
        remember_me=remember_me,
        developer_token_id=dev_token_id,
    )
    await session.commit()
    return AccountPayload(
        id=account.id,
        username=account.username,
        display_name=account.display_name,
        is_owner=account.is_owner,
        account_tier=account.account_tier,
        has_password=True,
        workspace_id=workspace.id,
        workspace_slug=workspace.slug,
        workspace_name=workspace.name,
    )


async def login_with_pat(
    session: AsyncSession,
    request: Request,
    response: Response,
    *,
    workspace_slug: str,
    token: str,
) -> dict:
    principal = await authenticate_pat((token or "").strip())
    default_slug = get_settings().default_workspace_slug
    requested_slug = (workspace_slug or "").strip()
    if requested_slug == "demo":
        raise HTTPException(status_code=404, detail="只读演示模式已下线。")

    stmt = select(Workspace).where(Workspace.is_demo.is_(False), Workspace.slug != "demo")
    if principal.is_owner:
        target_slug = default_slug
        if requested_slug and requested_slug != default_slug:
            raise HTTPException(status_code=404, detail="管理员令牌仅绑定主空间，不支持切换其他空间。")
        non_owner_ws = select(AuthAccount.workspace_id).where(AuthAccount.is_owner.is_(False))
        non_owner_owned = select(Workspace.id).where(
            Workspace.owner_account_id.is_not(None),
            Workspace.owner_account_id.not_in(select(AuthAccount.id).where(AuthAccount.is_owner.is_(True))),
        )
        stmt = stmt.where(
            Workspace.slug == target_slug,
            Workspace.id.not_in(tenant_workspace_ids()),
            Workspace.id.not_in(non_owner_ws),
            Workspace.id.not_in(non_owner_owned),
        )
    else:
        stmt = stmt.where(Workspace.id == principal.workspace_id)
        if requested_slug:
            stmt = stmt.where(Workspace.slug == requested_slug)
    workspace = (await session.execute(stmt)).scalar_one_or_none()
    if workspace is None:
        raise HTTPException(status_code=404, detail="当前令牌无权访问目标空间。")

    await issue_browser_session(
        session,
        request,
        response,
        account=None,
        workspace=workspace,
        is_owner=principal.is_owner,
        auth_method="pat",
        remember_me=False,
        credential_id=principal.credential_id,
    )
    await session.commit()
    return {
        "authenticated": True,
        "auth_method": "pat",
        "is_owner": principal.is_owner,
        "account": None,
        "workspace": {
            "id": workspace.id,
            "slug": workspace.slug,
            "name": workspace.name,
            "is_demo": workspace.is_demo,
        },
    }


async def has_browser_session(session: AsyncSession, request: Request) -> bool:
    """Cold-start hint only. Never refresh a session or authorize a request here."""
    raw = read_session_cookie(request)
    if not raw or len(raw) > 512:
        return False
    now = datetime.now(timezone.utc)
    # Revocation deletes the session. A developer grant may also expire first.
    grant_valid = select(DeveloperAccessToken.id).where(
        DeveloperAccessToken.id == AuthSession.developer_token_id,
        DeveloperAccessToken.revoked_at.is_(None),
        DeveloperAccessToken.expires_at > now,
    ).exists()
    exists = select(AuthSession.token_hash).where(
        AuthSession.token_hash == auth_digest("session", raw),
        AuthSession.expires_at > now,
        AuthSession.developer_token_id.is_(None) | grant_valid,
    ).exists()
    return bool(await session.scalar(select(exists)))


async def authenticate_cookie_session(request: Request) -> AuthenticatedPrincipal | None:
    raw = read_session_cookie(request)
    if not raw or len(raw) > 512:
        return None
    from app import db

    token_hash = auth_digest("session", raw)
    async with db.SessionLocal() as session, session.begin():
        generation = await require_normal(session)
        # Read and touch the same live row. If logout wins, RETURNING yields
        # nothing instead of flushing a stale ORM update after authorization.
        row = await session.scalar(
            update(AuthSession)
            .where(AuthSession.token_hash == token_hash)
            .values(last_seen_at=func.greatest(AuthSession.last_seen_at, datetime.now(timezone.utc)))
            .returning(AuthSession)
        )
        now = datetime.now(timezone.utc)  # A competing transaction may have held the row.
        if row is None or row.expires_at <= now:
            if row is not None:
                await session.delete(row)
            return None

        if row.auth_method == "pat":
            if not row.credential_id:
                await session.delete(row)
                return None
            cred = await session.get(LocalCredential, row.credential_id)
            if cred is None or cred.revoked_at is not None or cred.expires_at <= now or cred.generation != generation:
                await session.delete(row)
                return None
            return AuthenticatedPrincipal(
                credential_id=cred.id,
                generation=generation,
                kind="OWNER" if row.is_owner else "WORKSPACE",
                workspace_id=None if row.is_owner else row.workspace_id,
                account_id=None,
                username=None,
                auth_method="pat",
            )

        account = await session.get(AuthAccount, row.account_id) if row.account_id else None
        if account is None:
            await session.delete(row)
            return None

        acct_tier = "developer" if account.account_tier == "developer" else "standard"
        if acct_tier == "developer":
            dev_tok = (
                await session.get(DeveloperAccessToken, row.developer_token_id)
                if row.developer_token_id
                else None
            )
            if (
                dev_tok is None
                or dev_tok.revoked_at is not None
                or dev_tok.expires_at <= now
                or dev_tok.bound_account_id != account.id
            ):
                await session.delete(row)
                return None

        return AuthenticatedPrincipal(
            credential_id=f"acct:{account.id}",
            generation=generation,
            kind="OWNER" if account.is_owner else "WORKSPACE",
            workspace_id=None if account.is_owner else account.workspace_id,
            account_id=account.id,
            username=account.username,
            auth_method=row.auth_method if row.auth_method in {"password", "oauth"} else "password",
            account_tier=acct_tier,
        )


async def list_account_identities(session: AsyncSession, account_id: int) -> list[dict]:
    rows = (
        await session.execute(
            select(UserIdentity).where(UserIdentity.account_id == account_id).order_by(UserIdentity.id)
        )
    ).scalars().all()
    return [
        {
            "provider": r.provider,
            "provider_name": r.provider_name,
            "provider_email": r.provider_email,
            "avatar_url": r.avatar_url,
            "linked_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]

