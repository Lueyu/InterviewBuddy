"""Workspace-level dual-side opt-in policy for ephemeral T1 cloud source slices (ADR 0013 Amendment)."""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Workspace
from app.platform.runtime.profile import get_profile_defaults


def _is_demo_workspace(ws: Workspace | None) -> bool:
    if ws is None:
        return False
    return bool(getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo")


def get_cloud_source_transfer_setting(ws: Workspace | None) -> bool:
    """Return effective workspace opt-in flag (always False on Demo; defaults to topology capability)."""
    if _is_demo_workspace(ws):
        return False
    default_allowed = get_profile_defaults().can_transfer_source
    raw_prefs = getattr(ws, "preferences", None) if ws is not None else None
    prefs = raw_prefs if isinstance(raw_prefs, dict) else {}
    edge_prefs = prefs.get("edge") if isinstance(prefs.get("edge"), dict) else {}
    if "allow_cloud_source_transfer" in edge_prefs:
        return bool(edge_prefs["allow_cloud_source_transfer"])
    return default_allowed


def serialize_cloud_source_policy(ws: Workspace | None) -> dict[str, Any]:
    """Serialize workspace cloud-source opt-in state for Settings & Devices UI."""
    demo = _is_demo_workspace(ws)
    topo_default = get_profile_defaults().can_transfer_source
    enabled = get_cloud_source_transfer_setting(ws)
    return {
        "allow_cloud_source_transfer": enabled,
        "topology_default": topo_default,
        "effective_allowed": (not demo) and enabled,
        "is_demo": demo,
        "requires_local_cli_scope_grant": False,
        "max_slice_lines": 150,
    }


def apply_cloud_source_transfer_setting(ws: Workspace, enabled: bool) -> dict[str, Any]:
    """Mutate workspace.preferences['edge']['allow_cloud_source_transfer'] safely (caller commits)."""
    if _is_demo_workspace(ws):
        raise PermissionError("演示工作区为只读模式，不允许开启本机源码联动。")
    prefs = dict(ws.preferences) if isinstance(ws.preferences, dict) else {}
    edge = dict(prefs.get("edge")) if isinstance(prefs.get("edge"), dict) else {}
    edge["allow_cloud_source_transfer"] = bool(enabled)
    prefs["edge"] = edge
    ws.preferences = prefs
    return serialize_cloud_source_policy(ws)


async def workspace_allows_source_transfer(session: AsyncSession | None, workspace_id: int | None) -> bool:
    """Return True when non-demo workspace permits paired-device read-only source access (default True)."""
    if session is None or workspace_id is None:
        return get_profile_defaults().can_transfer_source
    ws = await session.get(Workspace, int(workspace_id))
    if _is_demo_workspace(ws):
        return False
    return get_cloud_source_transfer_setting(ws)


async def get_cloud_source_transfer_setting_op(session: AsyncSession, ctx: Any) -> bool:
    ws = await session.get(Workspace, int(ctx.workspace_id))
    return get_cloud_source_transfer_setting(ws)


async def set_cloud_source_transfer_setting_op(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await session.get(Workspace, int(ctx.workspace_id))
    if ws is None:
        raise ValueError("工作区不存在。")
    before = get_cloud_source_transfer_setting(ws)
    after_state = apply_cloud_source_transfer_setting(ws, bool(value))
    after = bool(after_state["allow_cloud_source_transfer"])
    return {
        "ok": True,
        "before": before,
        "after": after,
        "value": after,
        "summary": "已开启云端本机源码切片联动（仍受本机 CLI 目录白名单与密钥黑名单保护）。" if after else "已关闭云端本机源码切片联动。",
        "client_effects": [{"type": "refresh_context"}],
    }
