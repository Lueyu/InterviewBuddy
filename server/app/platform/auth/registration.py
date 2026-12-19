"""账号注册、唯一工作空间分配与首任管理员原子认领。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import re
import secrets

from fastapi import HTTPException, Request, Response
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import User, Workspace, WorkspaceMember
from app.models.auth import AuthAccount, AuthSession
from app.platform.auth.developer_tokens import verify_and_bind_developer_token
from app.platform.auth.local_credentials import authenticate as authenticate_pat
from app.platform.auth.security import (
    AuthRateLimit,
    client_ip,
    generate_recovery_code,
    hash_password,
    normalize_username,
    record_auth_attempt,
    recovery_code_digest,
    validate_password,
)
from app.platform.workspace.setup import ensure_personal_workspace

_OWNER_CLAIM_LOCK_KEY = 2026120201
_ATTEMPT_WINDOW = timedelta(minutes=15)


@dataclass(frozen=True)
class AccountPayload:
    id: int
    username: str
    display_name: str
    is_owner: bool
    has_password: bool
    workspace_id: int
    workspace_slug: str
    workspace_name: str
    account_tier: str = "standard"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "is_owner": self.is_owner,
            "account_tier": self.account_tier,
            "has_password": self.has_password,
            "workspace_id": self.workspace_id,
            "workspace_slug": self.workspace_slug,
            "workspace_name": self.workspace_name,
        }


def _default_onboarding_prefs(*, force_wizard: bool = True) -> dict:
    return {
        "version": 1,
        "wizard_completed_at": None,
        "wizard_skipped_at": None,
        "tour_completed_at": None,
        "tour_skipped_at": None,
        "checklist_dismissed": False,
        "focus_domains": [],
        "force_wizard": force_wizard,
    }


def _ensure_onboarding_marked_pending(workspace: Workspace) -> None:
    prefs = dict(workspace.preferences or {})
    existing = prefs.get("onboarding")
    focus = list(existing.get("focus_domains") or []) if isinstance(existing, dict) else []
    prefs["onboarding"] = {
        **_default_onboarding_prefs(force_wizard=True),
        "focus_domains": focus,
    }
    workspace.preferences = prefs


async def _allocate_unique_slug(session: AsyncSession, base_username: str) -> str:
    clean = re.sub(r"[^a-z0-9-]", "-", base_username.lower()).strip("-") or "user"
    candidate = f"u-{clean}"[:54]
    existing = await session.scalar(select(Workspace.id).where(Workspace.slug == candidate))
    if existing is None:
        return candidate
    for _ in range(8):
        alt = f"{candidate[:46]}-{secrets.token_hex(3)}"
        if await session.scalar(select(Workspace.id).where(Workspace.slug == alt)) is None:
            return alt
    return f"u-{secrets.token_hex(8)}"


async def _create_account_record(
    session: AsyncSession,
    *,
    username: str,
    display_name: str,
    password_hash: str | None,
    recovery_hash: str | None,
    email: str | None = None,
    pack_id: str | None = None,
    industry_key: str | None = None,
    target_role: str | None = None,
    target_level: str | None = None,
) -> tuple[AuthAccount, Workspace]:
    """Always isolate new public/OAuth registrations into a fresh `u-<username>` workspace."""
    await session.execute(text(f"SELECT pg_advisory_xact_lock({_OWNER_CLAIM_LOCK_KEY})"))

    taken = await session.scalar(select(AuthAccount.id).where(AuthAccount.username == username))
    if taken is not None:
        raise HTTPException(status_code=409, detail="该用户名已被使用，请换一个用户名。")

    slug = await _allocate_unique_slug(session, username)
    workspace_kwargs: dict = {
        "slug": slug,
        "name": f"{display_name} 的工作区",
        "target_role": (target_role or "AI Agent 应用开发工程师").strip()[:160],
        "target_level": (target_level or "P6").strip()[:16],
        "industry_key": (industry_key or "general").strip()[:48],
        "is_demo": False,
        "preferences": {"onboarding": _default_onboarding_prefs(force_wizard=True)},
    }
    if pack_id:
        workspace_kwargs["pack_id"] = pack_id.strip()[:64]
    workspace = Workspace(**workspace_kwargs)
    session.add(workspace)
    await session.flush()

    user_email = (email or "").strip().lower()
    if not user_email or await session.scalar(select(User.id).where(User.email == user_email)) is not None:
        user_email = f"acct-{secrets.token_hex(8)}@accounts.local.invalid"
    user = User(email=user_email, display_name=display_name)
    session.add(user)
    await session.flush()
    session.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner"))

    account = AuthAccount(
        username=username,
        display_name=display_name,
        user_id=user.id,
        workspace_id=workspace.id,
        is_owner=False,
        account_tier="standard",
        password_hash=password_hash,
        recovery_hash=recovery_hash,
    )
    session.add(account)
    await session.flush()
    workspace.owner_account_id = account.id
    await session.flush()
    return account, workspace


async def register_account(
    session: AsyncSession,
    request: Request,
    response: Response,
    *,
    username_raw: str,
    password: str,
    display_name: str | None = None,
    remember_me: bool = False,
    account_tier: str = "standard",
    developer_token: str | None = None,
    pack_id: str | None = None,
    industry_key: str | None = None,
    target_role: str | None = None,
    target_level: str | None = None,
) -> tuple[AccountPayload, str]:
    if not get_settings().auth_allow_registration:
        raise HTTPException(status_code=403, detail="当前实例已关闭公开注册，请联系管理员。")

    tier = (account_tier or "standard").strip().lower()
    if tier not in {"standard", "developer"}:
        raise HTTPException(status_code=422, detail="账号类型必须为 standard 或 developer。")

    await record_auth_attempt(session, AuthRateLimit("register-ip", client_ip(request), 8, timedelta(hours=1)))
    username = normalize_username(username_raw)
    validate_password(password, username=username)

    pw_hash = await hash_password(password)
    recovery_code = generate_recovery_code()
    rec_hash = recovery_code_digest(recovery_code)
    shown_name = (display_name or "").strip()[:120] or username

    account, workspace = await _create_account_record(
        session,
        username=username,
        display_name=shown_name,
        password_hash=pw_hash,
        recovery_hash=rec_hash,
        pack_id=pack_id,
        industry_key=industry_key,
        target_role=target_role,
        target_level=target_level,
    )
    dev_token_id: int | None = None
    if tier == "developer":
        tok_row = await verify_and_bind_developer_token(
            session, developer_token, account_id=account.id
        )
        account.account_tier = "developer"
        dev_token_id = tok_row.id

    from app.platform.auth.sessions import issue_browser_session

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
    return (
        AccountPayload(
            id=account.id,
            username=account.username,
            display_name=account.display_name,
            is_owner=account.is_owner,
            account_tier=account.account_tier,
            has_password=True,
            workspace_id=workspace.id,
            workspace_slug=workspace.slug,
            workspace_name=workspace.name,
        ),
        recovery_code,
    )


async def claim_owner_with_api_token(
    session: AsyncSession,
    request: Request,
    *,
    account_id: int,
    api_token_raw: str,
    auth_method: str = "password",
) -> dict:
    await record_auth_attempt(
        session,
        AuthRateLimit("claim-owner-ip", client_ip(request), 10, _ATTEMPT_WINDOW),
        AuthRateLimit("claim-owner-acct", str(account_id), 6, _ATTEMPT_WINDOW),
    )

    candidate = (api_token_raw or "").strip()
    if not candidate:
        raise HTTPException(status_code=403, detail="服务端 API_TOKEN 校验未通过。")

    expected_env_token = (get_settings().api_token or "").strip()
    token_ok = bool(expected_env_token and secrets.compare_digest(candidate, expected_env_token))
    if not token_ok:
        try:
            pat_principal = await authenticate_pat(candidate)
            token_ok = bool(pat_principal.is_owner)
        except HTTPException:
            token_ok = False
    if not token_ok:
        raise HTTPException(status_code=403, detail="服务端 API_TOKEN 校验未通过。")

    await session.execute(text(f"SELECT pg_advisory_xact_lock({_OWNER_CLAIM_LOCK_KEY})"))
    account = await session.get(AuthAccount, account_id, with_for_update=True)
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在。")

    other_owner_id = await session.scalar(
        select(AuthAccount.id).where(AuthAccount.is_owner.is_(True), AuthAccount.id != account.id).limit(1)
    )
    if other_owner_id is not None:
        raise HTTPException(status_code=409, detail="当前实例已存在管理员账号，无法重复认领。")

    try:
        personal = await ensure_personal_workspace(session)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    prev_ws_id = account.workspace_id
    if prev_ws_id and prev_ws_id != personal.id:
        prev_ws = await session.get(Workspace, prev_ws_id)
        if prev_ws is not None and prev_ws.owner_account_id == account.id:
            prev_ws.owner_account_id = None

    personal.owner_account_id = account.id
    member = await session.get(WorkspaceMember, (personal.id, account.user_id))
    if member is None:
        session.add(WorkspaceMember(workspace_id=personal.id, user_id=account.user_id, role="owner"))
    else:
        member.role = "owner"

    account.is_owner = True
    account.workspace_id = personal.id

    await session.execute(
        update(AuthSession)
        .where(AuthSession.account_id == account.id)
        .values(is_owner=True, workspace_id=personal.id, workspace_slug=personal.slug)
    )
    await session.commit()

    from app.platform.auth.sessions import list_account_identities

    identities = await list_account_identities(session, account.id)
    return {
        "authenticated": True,
        "auth_method": auth_method,
        "is_owner": True,
        "account": {
            "id": account.id,
            "username": account.username,
            "display_name": account.display_name,
            "is_owner": True,
            "account_tier": account.account_tier,
            "has_password": bool(account.password_hash),
            "workspace_id": personal.id,
            "workspace_slug": personal.slug,
            "workspace_name": personal.name,
        },
        "workspace": {
            "id": personal.id,
            "slug": personal.slug,
            "name": personal.name,
            "is_demo": personal.is_demo,
        },
        "identities": identities,
    }


async def has_any_registered_account(session: AsyncSession) -> bool:
    return (await session.scalar(select(func.count(AuthAccount.id)))) > 0
