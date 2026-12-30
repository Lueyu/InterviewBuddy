"""Workspace-level external web search preference policy (`Workspace.preferences['web_search']`)."""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Workspace
from app.platform.runtime.capabilities import (
    WEB_SEARCH_MAX_SNIPPET_CHARS,
    detect_active_web_search_provider,
    get_workspace_web_search_enabled,
)


def _is_demo_workspace(ws: Workspace | None) -> bool:
    if ws is None:
        return False
    return bool(getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo")


def get_web_search_enabled_setting(ws: Workspace | None) -> bool:
    """Return workspace web search toggle preference (False on Demo; default True otherwise)."""
    return get_workspace_web_search_enabled(ws)


def serialize_web_search_policy(
    ws: Workspace | None,
    *,
    spend_fuse_tripped: bool = False,
) -> dict[str, Any]:
    """Serialize deployment readiness, workspace preference, and effective status for Settings UI."""
    s = get_settings()
    demo = _is_demo_workspace(ws)
    active_provider = detect_active_web_search_provider()
    provider_configured = active_provider is not None
    user_enabled = get_web_search_enabled_setting(ws)
    fuse = bool(spend_fuse_tripped)
    effective_enabled = (not demo) and provider_configured and user_enabled and (not fuse)
    return {
        "enabled": user_enabled,
        "provider_configured": provider_configured,
        "active_provider": active_provider,
        "spend_fuse_tripped": fuse,
        "effective_enabled": effective_enabled,
        "is_demo": demo,
        "limits": {
            "max_calls_per_turn": int(getattr(s, "web_search_max_calls_per_turn", 2) or 2),
            "per_minute": int(getattr(s, "web_search_per_minute_limit", 5) or 5),
            "daily": int(getattr(s, "web_search_daily_limit", 30) or 30),
            "max_snippet_chars": WEB_SEARCH_MAX_SNIPPET_CHARS,
        },
    }


def apply_web_search_enabled_setting(
    ws: Workspace,
    enabled: bool,
    *,
    spend_fuse_tripped: bool = False,
) -> dict[str, Any]:
    """Mutate workspace.preferences['web_search']['enabled'] safely (caller commits)."""
    if _is_demo_workspace(ws):
        raise PermissionError("演示工作区为只读模式，不允许修改联网搜索设置。")
    prefs = dict(ws.preferences) if isinstance(ws.preferences, dict) else {}
    web_prefs = dict(prefs.get("web_search")) if isinstance(prefs.get("web_search"), dict) else {}
    web_prefs["enabled"] = bool(enabled)
    prefs["web_search"] = web_prefs
    ws.preferences = prefs
    return serialize_web_search_policy(ws, spend_fuse_tripped=spend_fuse_tripped)


async def get_web_search_enabled_setting_op(session: AsyncSession, ctx: Any) -> bool:
    ws = await session.get(Workspace, int(ctx.workspace_id))
    return get_web_search_enabled_setting(ws)


async def set_web_search_enabled_setting_op(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await session.get(Workspace, int(ctx.workspace_id))
    if ws is None:
        raise ValueError("工作区不存在。")
    before = get_web_search_enabled_setting(ws)
    after_state = apply_web_search_enabled_setting(ws, bool(value))
    after = bool(after_state["enabled"])
    provider_ready = bool(after_state["provider_configured"])
    if after and provider_ready:
        summary = "已开启联网搜索（立即对当前与新对话生效）。"
    elif after:
        summary = "已记录联网搜索偏好为开启（当前部署环境尚未接入全网搜索服务，接入后自动生效）。"
    else:
        summary = "已关闭联网搜索（当前与新对话将仅使用模型知识、个人资料库与已授权源码）。"
    return {
        "ok": True,
        "before": before,
        "after": after,
        "value": after,
        "summary": summary,
        "client_effects": [{"type": "refresh_context"}],
    }


__all__ = [
    "apply_web_search_enabled_setting",
    "get_web_search_enabled_setting",
    "get_web_search_enabled_setting_op",
    "serialize_web_search_policy",
    "set_web_search_enabled_setting_op",
]
