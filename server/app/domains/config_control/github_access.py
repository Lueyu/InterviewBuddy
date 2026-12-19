"""Scoped GitHub OAuth + Workspace PAT resolution & repository listing for NL config."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import AppSetting, Workspace
from app.platform.auth.oauth import list_oauth_providers
from app.platform.auth.secret_storage import open_setting, seal_setting
from app.platform.repos.github_write import get_github_token


def github_oauth_setting_key(account_id: int) -> str:
    return f"github:oauth:{account_id}"


def github_workspace_setting_key(workspace_id: int) -> str:
    return f"github:ws:{workspace_id}"


def _mask_token_hint(raw: str) -> str:
    clean = (raw or "").strip()
    if len(clean) <= 6:
        return "****" if clean else ""
    return f"{clean[:4]}…{clean[-4:]}"


async def resolve_scoped_github_token(
    session: AsyncSession | None = None,
    *,
    workspace_id: int | None = None,
    account_id: int | None = None,
    is_owner: bool = False,
) -> tuple[str, str, dict[str, Any]]:
    """Resolve GitHub access token by priority: user OAuth repo token -> workspace PAT -> owner global PAT."""
    if session is None:
        from app.db import SessionLocal

        async with SessionLocal() as own_session:
            return await resolve_scoped_github_token(
                own_session,
                workspace_id=workspace_id,
                account_id=account_id,
                is_owner=is_owner,
            )

    if account_id is None and workspace_id is not None:
        ws = await session.get(Workspace, workspace_id)
        if ws is not None and ws.owner_account_id is not None:
            account_id = ws.owner_account_id

    if account_id is not None:
        oauth_key = github_oauth_setting_key(account_id)
        row = await session.get(AppSetting, oauth_key)
        if row is not None and isinstance(row.value, dict):
            try:
                opened = open_setting(oauth_key, row.value)
                tok = str(opened.get("token") or "").strip()
                if tok:
                    return tok, "oauth", {
                        "github_login": opened.get("github_login"),
                        "scope": opened.get("scope"),
                        "connected_at": opened.get("connected_at"),
                        "token_hint": _mask_token_hint(tok),
                    }
            except Exception:
                pass

    if workspace_id is not None:
        ws_key = github_workspace_setting_key(workspace_id)
        row = await session.get(AppSetting, ws_key)
        if row is not None and isinstance(row.value, dict):
            try:
                opened = open_setting(ws_key, row.value)
                tok = str(opened.get("token") or "").strip()
                if tok:
                    return tok, "workspace_pat", {
                        "connected_at": opened.get("connected_at"),
                        "token_hint": _mask_token_hint(tok),
                    }
            except Exception:
                pass

    if is_owner or workspace_id is None:
        try:
            global_tok = (await get_github_token() or "").strip()
            if global_tok:
                return global_tok, "owner_global_pat", {"token_hint": _mask_token_hint(global_tok)}
        except Exception:
            pass
        env_tok = (getattr(get_settings(), "github_token", "") or os.environ.get("GITHUB_TOKEN") or "").strip()
        if env_tok:
            return env_tok, "env_token", {"token_hint": _mask_token_hint(env_tok)}

    return "", "none", {}


async def get_github_connection_status(
    session: AsyncSession,
    *,
    workspace_id: int,
    account_id: int | None = None,
    is_owner: bool = False,
) -> dict[str, Any]:
    tok, source, meta = await resolve_scoped_github_token(
        session,
        workspace_id=workspace_id,
        account_id=account_id,
        is_owner=is_owner,
    )
    providers = list_oauth_providers(include_disabled=True)
    gh_oauth = next((p for p in providers if p.get("id") == "github"), None)
    return {
        "connected": bool(tok),
        "source": source,
        "oauth_available": bool(gh_oauth and gh_oauth.get("enabled")),
        "github_login": meta.get("github_login"),
        "scope": meta.get("scope"),
        "token_hint": meta.get("token_hint") or "",
        "connected_at": meta.get("connected_at"),
        "can_use_oauth": bool(gh_oauth and gh_oauth.get("enabled") and account_id is not None),
    }


async def save_workspace_github_pat(
    session: AsyncSession,
    workspace_id: int,
    raw_token: str,
) -> dict[str, Any]:
    clean = (raw_token or "").strip()
    if len(clean) < 10:
        raise ValueError("GitHub Token 长度无效，请粘贴完整的 Personal Access Token。")
    key = github_workspace_setting_key(workspace_id)
    now = datetime.now(timezone.utc).isoformat()
    sealed = seal_setting(key, {"token": clean, "connected_at": now})
    row = await session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=sealed))
    else:
        row.value = sealed
    await session.flush()
    return {
        "connected": True,
        "source": "workspace_pat",
        "token_hint": _mask_token_hint(clean),
        "connected_at": now,
    }


async def delete_workspace_github_pat(
    session: AsyncSession,
    workspace_id: int,
    *,
    account_id: int | None = None,
    include_oauth: bool = False,
) -> dict[str, Any]:
    removed: list[str] = []
    ws_row = await session.get(AppSetting, github_workspace_setting_key(workspace_id))
    if ws_row is not None:
        await session.delete(ws_row)
        removed.append("workspace_pat")
    if include_oauth and account_id is not None:
        oauth_row = await session.get(AppSetting, github_oauth_setting_key(account_id))
        if oauth_row is not None:
            await session.delete(oauth_row)
            removed.append("oauth")
    await session.flush()
    return {"removed": removed, "connected": False}


async def list_github_repos_for_user(
    session: AsyncSession,
    *,
    workspace_id: int,
    account_id: int | None = None,
    is_owner: bool = False,
    query: str = "",
    limit: int = 25,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    status = await get_github_connection_status(
        session,
        workspace_id=workspace_id,
        account_id=account_id,
        is_owner=is_owner,
    )
    tok, source, _meta = await resolve_scoped_github_token(
        session,
        workspace_id=workspace_id,
        account_id=account_id,
        is_owner=is_owner,
    )
    if not tok:
        return {**status, "repos": [], "error": None}

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {tok}",
        "User-Agent": "InterviewBuddy-RepoConnector/1.0",
    }
    cap = max(1, min(limit, 50))
    url = f"https://api.github.com/user/repos?sort=updated&per_page={cap}&affiliation=owner,collaborator,organization_member"
    try:
        async with httpx.AsyncClient(timeout=12.0, transport=transport) as client:
            resp = await client.get(url, headers=headers)
        if resp.status_code in (401, 403):
            return {
                **status,
                "connected": False,
                "source": source,
                "repos": [],
                "error": f"GitHub 令牌已失效或权限不足（HTTP {resp.status_code}），请重新授权或更换 PAT。",
            }
        if resp.status_code >= 400:
            return {
                **status,
                "repos": [],
                "error": f"GitHub API 返回 HTTP {resp.status_code}，请稍后重试。",
            }
        raw_list = json.loads(resp.text or "[]")
    except Exception as exc:
        return {
            **status,
            "repos": [],
            "error": f"无法连接 GitHub API（{type(exc).__name__}）。",
        }

    q_low = (query or "").strip().lower()
    repos: list[dict[str, Any]] = []
    for item in raw_list if isinstance(raw_list, list) else []:
        if not isinstance(item, dict):
            continue
        full_name = str(item.get("full_name") or "").strip()
        desc = str(item.get("description") or "").strip()
        lang = str(item.get("language") or "").strip()
        if q_low and q_low not in full_name.lower() and q_low not in desc.lower() and q_low not in lang.lower():
            continue
        repos.append(
            {
                "full_name": full_name,
                "name": str(item.get("name") or full_name.split("/")[-1]),
                "html_url": str(item.get("html_url") or f"https://github.com/{full_name}"),
                "private": bool(item.get("private")),
                "language": lang,
                "description": desc[:200],
                "default_branch": str(item.get("default_branch") or "main"),
                "stars": int(item.get("stargazers_count") or 0),
                "updated_at": item.get("updated_at"),
            }
        )
        if len(repos) >= cap:
            break
    return {**status, "repos": repos, "error": None}
