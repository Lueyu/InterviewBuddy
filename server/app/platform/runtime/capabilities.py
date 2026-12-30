"""Runtime capability resolver combining profile defaults, PG spend fuse, storage quota, and device hook."""
from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.device import Device
from app.platform.runtime.profile import DeploymentProfile, ObjectStoreBackend, SecurityTier, get_profile_defaults
from app.platform.runtime.spend_fuse import SpendFuseStatus, get_spend_fuse_status
from app.platform.runtime.storage_quota import get_workspace_storage_quota

DEVICE_ONLINE_WINDOW_SECONDS = 60

WriteMode = Literal["normal", "readonly"]
DeviceLookupResult = (
    Mapping[str, Any]
    | tuple[tuple[str, ...], tuple[str, ...] | None, frozenset[str]]
)
DeviceLookupHook = Callable[
    [AsyncSession | None, int | None, int | None],
    Awaitable[DeviceLookupResult],
]

async def default_device_lookup_hook(
    session: AsyncSession | None,
    workspace_id: int | None,
    account_id: int | None,
) -> dict[str, Any]:
    """Query active Device rows (`revoked_at IS NULL`) without crossing into domains layer."""
    if session is None or not hasattr(session, "scalars") or (workspace_id is None and account_id is None):
        return {"paired_devices": (), "online_devices": (), "device_capabilities": frozenset(), "devices": []}

    stmt = select(Device).where(Device.revoked_at.is_(None))
    if workspace_id is not None:
        stmt = stmt.where(Device.workspace_id == workspace_id)
    elif account_id is not None:
        stmt = stmt.where(Device.account_id == account_id)

    rows = (await session.scalars(stmt.order_by(Device.id.asc()))).all()
    # Without the domain hook there is no live transport signal. Keep pairing and
    # capability metadata available for the offline mailbox only.
    paired = tuple(str(d.id) for d in rows)
    dev_views: list[dict[str, Any]] = []
    all_caps: set[str] = set()
    for d in rows:
        caps_list = [str(c) for c in (d.capabilities_json or ()) if c]
        all_caps.update(caps_list)
        dev_views.append(
            {
                "id": d.id,
                "name": d.name,
                "online": False,
                "last_seen_at": d.last_seen_at.isoformat() if d.last_seen_at else None,
                "capabilities": caps_list,
                "repos": list(d.repos_json or ()),
            }
        )
    return {
        "paired_devices": paired,
        "online_devices": (),
        "device_capabilities": frozenset(all_caps),
        "devices": dev_views,
    }


_DEVICE_LOOKUP_HOOK: DeviceLookupHook | None = default_device_lookup_hook


def set_device_lookup_hook(hook: DeviceLookupHook | None) -> None:
    """Register (or clear) the device-lookup callback wired by Track W3-C after merge."""
    global _DEVICE_LOOKUP_HOOK
    _DEVICE_LOOKUP_HOOK = hook


def get_device_lookup_hook() -> DeviceLookupHook | None:
    return _DEVICE_LOOKUP_HOOK


@dataclass(frozen=True)
class RuntimeCapabilities:
    """Unified platform capability snapshot consumed by Harness PolicyEngine, API routes, and UI."""

    topology: DeploymentProfile = "cloud"
    paired_devices: tuple[str, ...] = ()
    online_devices: tuple[str, ...] | None = ()
    device_capabilities: frozenset[str] = frozenset()
    devices: tuple[dict[str, Any], ...] = ()
    spend_fuse_tripped: bool = False
    spend_fuse: SpendFuseStatus | None = None
    session_write_mode: WriteMode = "normal"
    web_search_enabled: bool = False
    has_ephemeral_code_upload: bool = False
    bound_project_id: int | None = None
    settings_values: Mapping[str, Any] = field(default_factory=dict)
    server_exec_enabled: bool = False
    require_account: bool = True
    demo_readonly: bool = False
    demo_mode: bool = False
    object_store_backend: ObjectStoreBackend = "oss"
    security_tier: SecurityTier = "hardened"
    dreaming_default_enabled: bool = False
    device_relay_repo_daily_limit: int | None = 1
    storage_quota_bytes: int | None = None
    storage_used_bytes: int = 0
    storage_quota_exceeded: bool = False
    cloud_source_transfer_enabled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "topology": self.topology,
            "paired_devices": list(self.paired_devices),
            "online_devices": list(self.online_devices) if self.online_devices is not None else None,
            "device_capabilities": sorted(self.device_capabilities),
            "devices": [dict(d) for d in self.devices],
            "spend_fuse_tripped": self.spend_fuse_tripped,
            "spend_fuse": self.spend_fuse.to_dict() if self.spend_fuse is not None else None,
            "session_write_mode": self.session_write_mode,
            "web_search_enabled": self.web_search_enabled,
            "has_ephemeral_code_upload": self.has_ephemeral_code_upload,
            "bound_project_id": self.bound_project_id,
            "server_exec_enabled": self.server_exec_enabled,
            "require_account": self.require_account,
            "demo_readonly": self.demo_readonly,
            "demo_mode": self.demo_mode,
            "object_store_backend": self.object_store_backend,
            "security_tier": self.security_tier,
            "dreaming_default_enabled": self.dreaming_default_enabled,
            "device_relay_repo_daily_limit": self.device_relay_repo_daily_limit,
            "storage_quota_bytes": self.storage_quota_bytes,
            "storage_used_bytes": self.storage_used_bytes,
            "storage_quota_exceeded": self.storage_quota_exceeded,
        }


WEB_SEARCH_MAX_SNIPPET_CHARS = 650


def detect_active_web_search_provider() -> str | None:
    """Return the highest-priority configured external web search provider name (never returns keys)."""
    s = get_settings()
    if (getattr(s, "bocha_api_key", "") or "").strip() or (os.environ.get("BOCHA_API_KEY") or "").strip():
        return "bocha"
    if (getattr(s, "tavily_api_key", "") or "").strip() or (os.environ.get("TAVILY_API_KEY") or "").strip():
        return "tavily"
    if (getattr(s, "brave_search_api_key", "") or "").strip() or (os.environ.get("BRAVE_SEARCH_API_KEY") or "").strip():
        return "brave"
    searx = ((getattr(s, "searxng_base_url", "") or "").strip() or (os.environ.get("SEARXNG_BASE_URL") or "").strip()).rstrip("/")
    if searx:
        return "searxng"
    return None


def get_workspace_web_search_enabled(ws: Any | None) -> bool:
    """Return workspace user preference for external web search (False on Demo; default True otherwise)."""
    if ws is None:
        return True
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        return False
    raw_prefs = getattr(ws, "preferences", None)
    prefs = raw_prefs if isinstance(raw_prefs, Mapping) else {}
    web_prefs = prefs.get("web_search") if isinstance(prefs.get("web_search"), Mapping) else {}
    if "enabled" in web_prefs and isinstance(web_prefs["enabled"], bool):
        return bool(web_prefs["enabled"])
    return True


def _has_configured_web_search_keys() -> bool:
    return detect_active_web_search_provider() is not None


async def resolve_runtime_capabilities(
    session: AsyncSession | None = None,
    *,
    workspace_id: int | None = None,
    account_id: int | None = None,
    is_demo: bool = False,
    session_write_mode: WriteMode = "normal",
    bound_project_id: int | None = None,
    has_ephemeral_code_upload: bool = False,
    settings_values: Mapping[str, Any] | None = None,
    web_search_configured: bool | None = None,
    include_storage_quota: bool = False,
) -> RuntimeCapabilities:
    """Resolve authoritative runtime capabilities from profile defaults, PG state, and device hook."""
    defaults = get_profile_defaults()

    paired_devices: tuple[str, ...] = ()
    online_devices: tuple[str, ...] | None = ()
    device_capabilities: frozenset[str] = frozenset()
    devices: tuple[dict[str, Any], ...] = ()

    hook = _DEVICE_LOOKUP_HOOK
    if hook is not None:
        raw = await hook(session, workspace_id, account_id)
        if isinstance(raw, Mapping):
            paired_devices = tuple(str(d) for d in (raw.get("paired_devices") or ()) if d)
            raw_online = raw.get("online_devices")
            online_devices = tuple(str(d) for d in raw_online if d) if raw_online is not None else None
            device_capabilities = frozenset(str(c) for c in (raw.get("device_capabilities") or ()) if c)
            devices = tuple(dict(item) for item in (raw.get("devices") or ()) if isinstance(item, Mapping))
        elif isinstance(raw, tuple) and len(raw) == 3:
            p, o, c = raw
            paired_devices = tuple(str(d) for d in (p or ()) if d)
            online_devices = tuple(str(d) for d in o if d) if o is not None else None
            device_capabilities = frozenset(str(x) for x in (c or ()) if x)

    fuse_status = await get_spend_fuse_status(session)
    has_search = _has_configured_web_search_keys() if web_search_configured is None else bool(web_search_configured)

    storage_used = 0
    storage_exceeded = False
    if include_storage_quota and session is not None and workspace_id is not None:
        q_report = await get_workspace_storage_quota(session, workspace_id)
        storage_used = q_report.used_bytes
        storage_exceeded = q_report.exceeded

    cloud_source_opt_in = (not is_demo) and defaults.can_transfer_source
    ws_web_enabled = not is_demo
    if session is not None and workspace_id is not None and hasattr(session, "get"):
        from app.models.workspace import Workspace

        ws_row = await session.get(Workspace, int(workspace_id))
        if ws_row is not None:
            ws_web_enabled = get_workspace_web_search_enabled(ws_row)
            if getattr(ws_row, "is_demo", False) or getattr(ws_row, "slug", "") == "demo":
                cloud_source_opt_in = False
            else:
                prefs = ws_row.preferences if isinstance(ws_row.preferences, dict) else {}
                edge_prefs = prefs.get("edge") if isinstance(prefs.get("edge"), dict) else {}
                if "allow_cloud_source_transfer" in edge_prefs:
                    cloud_source_opt_in = bool(edge_prefs["allow_cloud_source_transfer"])

    web_search_enabled = bool(has_search and (not is_demo) and ws_web_enabled and (not fuse_status.tripped))

    return RuntimeCapabilities(
        topology=defaults.topology,
        paired_devices=paired_devices,
        online_devices=online_devices,
        device_capabilities=device_capabilities,
        devices=devices,
        spend_fuse_tripped=fuse_status.tripped,
        spend_fuse=fuse_status,
        session_write_mode=session_write_mode if session_write_mode in ("normal", "readonly") else "normal",
        web_search_enabled=web_search_enabled,
        has_ephemeral_code_upload=bool(has_ephemeral_code_upload),
        bound_project_id=bound_project_id,
        settings_values=dict(settings_values or {}),
        server_exec_enabled=False,
        require_account=defaults.require_account,
        demo_readonly=False,
        demo_mode=False,
        object_store_backend=defaults.object_store_backend,
        security_tier=defaults.security_tier,
        dreaming_default_enabled=defaults.dreaming_default_enabled,
        device_relay_repo_daily_limit=defaults.device_relay_repo_daily_limit,
        storage_quota_bytes=defaults.storage_quota_bytes,
        storage_used_bytes=storage_used,
        storage_quota_exceeded=storage_exceeded,
        cloud_source_transfer_enabled=cloud_source_opt_in,
    )


__all__ = [
    "DEVICE_ONLINE_WINDOW_SECONDS",
    "DeviceLookupHook",
    "DeviceLookupResult",
    "RuntimeCapabilities",
    "WEB_SEARCH_MAX_SNIPPET_CHARS",
    "WriteMode",
    "default_device_lookup_hook",
    "detect_active_web_search_provider",
    "get_device_lookup_hook",
    "get_workspace_web_search_enabled",
    "resolve_runtime_capabilities",
    "set_device_lookup_hook",
]
