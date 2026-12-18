"""Pluggable OAuth 2.0 + PKCE providers (Google OIDC, WeChat Web QR Connect, GitHub)."""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import AppSetting, Workspace
from app.models.auth import AuthAccount, OAuthState, UserIdentity
from app.platform.auth.registration import _create_account_record
from app.platform.auth.secret_storage import seal_setting
from app.platform.auth.security import auth_digest

_STATE_TTL = timedelta(minutes=10)


@dataclass(frozen=True)
class OAuthProviderMeta:
    id: str
    name: str
    flow: str  # "redirect" | "qr"
    enabled: bool

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "flow": self.flow, "enabled": self.enabled}


@dataclass(frozen=True)
class OAuthUserProfile:
    provider: str
    subject: str
    name: str
    email: str | None = None
    avatar_url: str | None = None
    access_token: str | None = None
    login: str | None = None


def list_oauth_providers(*, include_disabled: bool = False) -> list[dict]:
    cfg = get_settings()
    catalog = [
        OAuthProviderMeta(
            id="google",
            name="Google",
            flow="redirect",
            enabled=bool((cfg.google_client_id or "").strip() and (cfg.google_client_secret or "").strip()),
        ),
        OAuthProviderMeta(
            id="wechat",
            name="WeChat",
            flow="qr",
            enabled=bool((cfg.wechat_app_id or "").strip() and (cfg.wechat_app_secret or "").strip()),
        ),
        OAuthProviderMeta(
            id="github",
            name="GitHub",
            flow="redirect",
            enabled=bool((cfg.github_client_id or "").strip() and (cfg.github_client_secret or "").strip()),
        ),
    ]
    return [item.to_dict() for item in catalog if include_disabled or item.enabled]


def _require_enabled_provider(provider: str) -> str:
    pid = (provider or "").strip().lower()
    if pid not in {"google", "wechat", "github"}:
        raise HTTPException(status_code=404, detail="不支持的第三方登录平台。")
    cfg = get_settings()
    enabled = {
        "google": bool((cfg.google_client_id or "").strip() and (cfg.google_client_secret or "").strip()),
        "wechat": bool((cfg.wechat_app_id or "").strip() and (cfg.wechat_app_secret or "").strip()),
        "github": bool((cfg.github_client_id or "").strip() and (cfg.github_client_secret or "").strip()),
    }[pid]
    if not enabled:
        raise HTTPException(status_code=503, detail=f"{pid} 登录尚未配置密钥。")
    return pid


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _safe_redirect_path(value: str | None) -> str:
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/chat"
    return value[:256]


def callback_url_for(provider: str, public_origin: str) -> str:
    return f"{public_origin.rstrip('/')}/api/v1/auth/oauth/{provider}/callback"


async def begin_oauth_flow(
    session: AsyncSession,
    provider: str,
    *,
    public_origin: str,
    intent: str = "login",
    account_id: int | None = None,
    redirect_to: str | None = None,
) -> dict:
    pid = _require_enabled_provider(provider)
    if intent not in {"login", "link", "github_repo"}:
        raise HTTPException(status_code=422, detail="非法的 OAuth 意图参数。")
    if intent == "github_repo" and pid != "github":
        raise HTTPException(status_code=422, detail="仅 GitHub 支持仓库授权模式。")
    if intent in {"link", "github_repo"} and account_id is None:
        raise HTTPException(status_code=401, detail="请先登录后再绑定第三方账号。")

    now = datetime.now(timezone.utc)
    await session.execute(delete(OAuthState).where(OAuthState.expires_at <= now))

    raw_state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = _pkce_challenge(verifier)
    redirect_uri = callback_url_for(pid, public_origin)

    session.add(
        OAuthState(
            state_hash=auth_digest("oauth-state", raw_state),
            provider=pid,
            code_verifier=verifier,
            intent=intent,
            account_id=account_id,
            redirect_to=_safe_redirect_path(redirect_to),
            expires_at=now + _STATE_TTL,
        )
    )
    await session.commit()

    cfg = get_settings()
    if pid == "google":
        params = urlencode({
            "client_id": cfg.google_client_id.strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": raw_state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        })
        auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{params}"
    elif pid == "wechat":
        params = urlencode({
            "appid": cfg.wechat_app_id.strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "snsapi_login",
            "state": raw_state,
        })
        auth_url = f"https://open.weixin.qq.com/connect/qrconnect?{params}#wechat_redirect"
    else:  # github
        gh_scope = "read:user user:email repo" if intent == "github_repo" else "read:user user:email"
        params = urlencode({
            "client_id": cfg.github_client_id.strip(),
            "redirect_uri": redirect_uri,
            "scope": gh_scope,
            "state": raw_state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        auth_url = f"https://github.com/login/oauth/authorize?{params}"

    return {
        "provider": pid,
        "authorize_url": auth_url,
        "state": raw_state,
        "expires_in": int(_STATE_TTL.total_seconds()),
        "flow": "qr" if pid == "wechat" else "redirect",
    }


async def _fetch_provider_profile(
    provider: str,
    *,
    code: str,
    verifier: str,
    redirect_uri: str,
    http_client: httpx.AsyncClient | None = None,
) -> OAuthUserProfile:
    cfg = get_settings()
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=15.0)
    try:
        if provider == "google":
            tok = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": cfg.google_client_id.strip(),
                    "client_secret": cfg.google_client_secret.strip(),
                    "code": code,
                    "code_verifier": verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
            )
            if tok.status_code >= 400:
                raise HTTPException(status_code=401, detail="Google 授权令牌交换失败，请重试。")
            access_token = (tok.json() or {}).get("access_token")
            if not access_token:
                raise HTTPException(status_code=401, detail="Google 未返回有效访问令牌。")
            info = await client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if info.status_code >= 400:
                raise HTTPException(status_code=401, detail="无法获取 Google 账号信息。")
            data = info.json() or {}
            sub = str(data.get("sub") or "").strip()
            if not sub:
                raise HTTPException(status_code=401, detail="Google 账号缺少唯一标识。")
            return OAuthUserProfile(
                provider="google",
                subject=sub,
                name=(data.get("name") or data.get("email") or "Google User")[:120],
                email=data.get("email"),
                avatar_url=data.get("picture"),
            )

        if provider == "wechat":
            tok = await client.get(
                "https://api.weixin.qq.com/sns/oauth2/access_token",
                params={
                    "appid": cfg.wechat_app_id.strip(),
                    "secret": cfg.wechat_app_secret.strip(),
                    "code": code,
                    "grant_type": "authorization_code",
                },
            )
            if tok.status_code >= 400:
                raise HTTPException(status_code=401, detail="微信授权交换失败，请重新扫码。")
            tdata = tok.json() or {}
            if tdata.get("errcode"):
                raise HTTPException(status_code=401, detail=f"微信授权失败（{tdata.get('errcode')}），请重新扫码。")
            access_token = tdata.get("access_token")
            openid = str(tdata.get("openid") or "").strip()
            if not access_token or not openid:
                raise HTTPException(status_code=401, detail="微信未返回有效的身份凭据。")
            info = await client.get(
                "https://api.weixin.qq.com/sns/userinfo",
                params={"access_token": access_token, "openid": openid, "lang": "zh_CN"},
            )
            udata = info.json() if info.status_code < 400 else {}
            subject = str(udata.get("unionid") or tdata.get("unionid") or openid).strip()
            return OAuthUserProfile(
                provider="wechat",
                subject=subject,
                name=(udata.get("nickname") or f"wx_{openid[-6:]}")[:120],
                email=None,
                avatar_url=udata.get("headimgurl"),
            )

        # github
        tok = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": cfg.github_client_id.strip(),
                "client_secret": cfg.github_client_secret.strip(),
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
            },
        )
        if tok.status_code >= 400:
            raise HTTPException(status_code=401, detail="GitHub 授权交换失败，请重试。")
        access_token = (tok.json() or {}).get("access_token")
        if not access_token:
            raise HTTPException(status_code=401, detail="GitHub 未返回有效访问令牌。")
        info = await client.get(
            "https://api.github.com/user",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/vnd.github+json"},
        )
        if info.status_code >= 400:
            raise HTTPException(status_code=401, detail="无法读取 GitHub 用户资料。")
        data = info.json() or {}
        sub = str(data.get("id") or "").strip()
        if not sub:
            raise HTTPException(status_code=401, detail="GitHub 账号缺少唯一标识。")
        return OAuthUserProfile(
            provider="github",
            subject=sub,
            name=(data.get("name") or data.get("login") or "GitHub User")[:120],
            email=data.get("email"),
            avatar_url=data.get("avatar_url"),
            access_token=str(access_token),
            login=(str(data.get("login") or "").strip()[:120] or None),
        )
    finally:
        if owns_client:
            await client.aclose()


async def _allocate_oauth_username(session: AsyncSession, profile: OAuthUserProfile) -> str:
    seed_source = (profile.email.split("@")[0] if profile.email else profile.name) or profile.provider
    cleaned = re.sub(r"[^a-z0-9_-]", "", seed_source.lower())
    if len(cleaned) < 3:
        cleaned = f"{profile.provider}_{secrets.token_hex(3)}"
    candidate = cleaned[:24]
    if await session.scalar(select(AuthAccount.id).where(AuthAccount.username == candidate)) is None:
        return candidate
    for _ in range(10):
        alt = f"{candidate[:20]}_{secrets.token_hex(2)}"
        if await session.scalar(select(AuthAccount.id).where(AuthAccount.username == alt)) is None:
            return alt
    return f"{profile.provider}_{secrets.token_hex(6)}"[:32]


async def complete_oauth_callback(
    session: AsyncSession,
    provider: str,
    *,
    code: str,
    state: str,
    public_origin: str,
    http_client: httpx.AsyncClient | None = None,
    current_account_id: int | None = None,
    enforce_link_session: bool = False,
) -> tuple[AuthAccount, Workspace, bool, str, str]:
    """Consume one-time OAuth state, resolve/create/link account.

    Returns (account, workspace, is_new_account, intent, redirect_to).
    """
    pid = _require_enabled_provider(provider)
    state_hash = auth_digest("oauth-state", (state or "").strip())
    now = datetime.now(timezone.utc)
    state_row = await session.scalar(select(OAuthState).where(OAuthState.state_hash == state_hash).with_for_update())
    if state_row is None or state_row.provider != pid or state_row.expires_at <= now:
        if state_row is not None:
            await session.delete(state_row)
            await session.commit()
        raise HTTPException(status_code=400, detail="登录授权已过期或无效，请重新发起。")

    if state_row.intent in {"link", "github_repo"} and enforce_link_session:
        if current_account_id is None or state_row.account_id is None or current_account_id != state_row.account_id:
            raise HTTPException(
                status_code=403,
                detail={"code": "OAUTH_LINK_SESSION_MISMATCH", "message": "当前登录会话与绑定发起账号不一致，已拒绝本次操作。"},
            )

    verifier = state_row.code_verifier
    intent = state_row.intent
    link_account_id = state_row.account_id
    redirect_to = state_row.redirect_to
    # Consume state immediately (single-use anti-replay).
    await session.delete(state_row)
    await session.flush()

    profile = await _fetch_provider_profile(
        pid,
        code=(code or "").strip(),
        verifier=verifier,
        redirect_uri=callback_url_for(pid, public_origin),
        http_client=http_client,
    )

    existing_identity = await session.scalar(
        select(UserIdentity).where(
            UserIdentity.provider == pid,
            UserIdentity.provider_subject == profile.subject,
        )
    )

    if intent in {"link", "github_repo"}:
        if link_account_id is None:
            raise HTTPException(status_code=401, detail="绑定会话已失效，请重新登录。")
        account = await session.get(AuthAccount, link_account_id)
        if account is None:
            raise HTTPException(status_code=404, detail="目标账号不存在。")
        if existing_identity is not None and existing_identity.account_id != account.id:
            raise HTTPException(status_code=409, detail="该第三方账号已绑定到其他 InterviewBuddy 账号。")
        if existing_identity is None:
            same_provider = await session.scalar(
                select(UserIdentity).where(
                    UserIdentity.account_id == account.id,
                    UserIdentity.provider == pid,
                )
            )
            if same_provider is not None:
                same_provider.provider_subject = profile.subject
                same_provider.provider_name = profile.name
                same_provider.provider_email = profile.email
                same_provider.avatar_url = profile.avatar_url
            else:
                session.add(
                    UserIdentity(
                        account_id=account.id,
                        provider=pid,
                        provider_subject=profile.subject,
                        provider_name=profile.name,
                        provider_email=profile.email,
                        avatar_url=profile.avatar_url,
                    )
                )
        if pid == "github" and intent == "github_repo" and profile.access_token:
            setting_key = f"github:oauth:{account.id}"
            sealed = seal_setting(
                setting_key,
                {
                    "token": profile.access_token,
                    "github_login": profile.login or profile.name,
                    "scope": "read:user user:email repo",
                    "connected_at": now.isoformat(),
                },
            )
            existing_setting = await session.get(AppSetting, setting_key)
            if existing_setting is None:
                session.add(AppSetting(key=setting_key, value=sealed))
            else:
                existing_setting.value = sealed
        workspace = await session.get(Workspace, account.workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="关联工作区不存在。")
        await session.flush()
        return account, workspace, False, intent, redirect_to

    # Login or auto-register
    if existing_identity is not None:
        account = await session.get(AuthAccount, existing_identity.account_id)
        if account is None:
            raise HTTPException(status_code=404, detail="关联账号不存在。")
        if account.account_tier == "developer":
            raise HTTPException(
                status_code=403,
                detail="开发者账号必须使用密码配合有效开发者授权令牌登录。",
            )
        existing_identity.provider_name = profile.name
        existing_identity.provider_email = profile.email
        existing_identity.avatar_url = profile.avatar_url
        workspace = await session.get(Workspace, account.workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="关联工作区不存在。")
        await session.flush()
        return account, workspace, False, "login", redirect_to

    if not get_settings().auth_allow_registration:
        raise HTTPException(status_code=403, detail="当前实例已关闭新账号注册，请使用已有账号登录后再绑定。")

    username = await _allocate_oauth_username(session, profile)
    account, workspace = await _create_account_record(
        session,
        username=username,
        display_name=profile.name,
        password_hash=None,
        recovery_hash=None,
        email=profile.email,
    )
    session.add(
        UserIdentity(
            account_id=account.id,
            provider=pid,
            provider_subject=profile.subject,
            provider_name=profile.name,
            provider_email=profile.email,
            avatar_url=profile.avatar_url,
        )
    )
    await session.flush()
    return account, workspace, True, "login", "/onboarding"


async def unlink_provider(session: AsyncSession, account_id: int, provider: str) -> None:
    pid = (provider or "").strip().lower()
    account = await session.get(AuthAccount, account_id, with_for_update=True)
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在。")
    identities = (
        await session.execute(select(UserIdentity).where(UserIdentity.account_id == account_id))
    ).scalars().all()
    target = next((item for item in identities if item.provider == pid), None)
    if target is None:
        raise HTTPException(status_code=404, detail="尚未绑定该第三方平台。")
    # Anti-lockout protection: disallow removing the last login method when no password is set.
    if not account.password_hash and len(identities) <= 1:
        raise HTTPException(
            status_code=400,
            detail="请先设置登录密码或绑定其他第三方账号，再解绑当前唯一登录方式，避免账号锁死。",
        )
    await session.delete(target)
    await session.commit()
