"""Generic in-app navigation tool (`ui_navigate`) with safe route allowlist & guarded link cards."""
from __future__ import annotations

import re
from typing import Any

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.errors import teaching_error
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs

_ALLOWED_ROUTE_PREFIXES: tuple[str, ...] = (
    "/chat",
    "/exam",
    "/twin",
    "/library",
    "/plugins",
    "/settings",
    "/dev/telemetry",
    "/onboarding",
    "/docs",
    "/welcome",
)
_GUARDED_PREFIXES: tuple[str, ...] = ("/dev/telemetry", "/settings/admin")
_UNSAFE_CHARS_RE = re.compile(r"[\s\x00-\x1f\\]")


def _is_safe_internal_route(target: str) -> bool:
    if not target or not target.startswith("/") or target.startswith("//"):
        return False
    if ".." in target or _UNSAFE_CHARS_RE.search(target):
        return False
    low = target.lower()
    if low.startswith(("/http:", "/https:", "/javascript:", "/data:")):
        return False
    path_only = target.split("?", 1)[0].split("#", 1)[0]
    if path_only == "/":
        return True
    return any(
        path_only == pfx or path_only.startswith(f"{pfx}/")
        for pfx in _ALLOWED_ROUTE_PREFIXES
    )


class UiNavigateArgs(StrictToolArgs):
    target: str = Field(
        min_length=1,
        max_length=240,
        description="Safe internal app route (e.g. /settings?tab=models, /twin, /exam, /library/projects, /plugins, /dev/telemetry).",
    )
    highlight: str | None = Field(
        default=None,
        max_length=120,
        description="Optional section or element anchor id to highlight after navigation.",
    )


async def ui_navigate_tool(
    _session: AsyncSession,
    _ctx: AgentToolContext,
    args: UiNavigateArgs,
) -> dict[str, Any]:
    target = args.target.strip()
    if not _is_safe_internal_route(target):
        return teaching_error(
            "INVALID_NAVIGATE_TARGET",
            f"不允许的站内跳转路径：{args.target!r}",
            expected_schema={
                "target": "internal path starting with / from allowlist",
                "highlight": "optional section id",
            },
            suggestions=[
                "/settings",
                "/settings?tab=models",
                "/settings?tab=account",
                "/twin",
                "/exam",
                "/plugins",
                "/library/projects",
                "/dev/telemetry",
            ],
        )

    path_only = target.split("?", 1)[0].split("#", 1)[0]
    is_guarded = any(
        path_only == pfx or path_only.startswith(f"{pfx}/")
        for pfx in _GUARDED_PREFIXES
    )
    card_kind = "guarded_link" if is_guarded else "status_card"
    effect: dict[str, Any] = {"type": "navigate", "target": target, "highlight": args.highlight}
    card: dict[str, Any] = {
        "card_kind": card_kind,
        "reason_code": "GUARDED_NAVIGATE" if is_guarded else "NAVIGATE_READY",
        "message": f"前往页面 {target}" if not is_guarded else f"受保护管理/诊断页面：{target}",
        "risk_tier": "T0",
        "ui_navigate": target,
        "highlight": args.highlight,
        "approval_channel": "web",
        "link_to": target,
    }
    return {
        "ok": True,
        "status": "ok",
        "target": target,
        "highlight": args.highlight,
        "guarded": is_guarded,
        "_client_effects": [effect],
        "_ui_config_card": card,
    }


UI_NAVIGATE_SPEC = AgentToolSpec(
    name="ui_navigate",
    description="Guide the user to an in-app page/tab with optional highlight anchor (e.g. /settings?tab=models, /twin, /plugins, /exam).",
    args_model=UiNavigateArgs,
    side_effect_level="READ_ONLY",
    handler=ui_navigate_tool,
)
