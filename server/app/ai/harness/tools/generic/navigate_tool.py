"""Generic in-app navigation tool (`ui_navigate`) with canonical route manifest & role-guarded access."""
from __future__ import annotations

from typing import Any

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.errors import teaching_error
from app.ai.harness.tools.generic.route_manifest import (
    ALLOWED_SETTINGS_FOCUS,
    ALLOWED_SETTINGS_TABS,
    has_safe_internal_route_syntax,
    is_allowed_route_prefix,
    is_guarded_route,
    normalize_legacy_route,
    validate_settings_query,
)
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs

_PRIVILEGED_TIERS = frozenset({"developer", "owner", "admin"})
_STANDARD_NAV_SUGGESTIONS = [
    "/settings",
    "/settings?tab=models",
    "/settings?tab=models&voice=1",
    "/settings?tab=devices",
    "/settings?tab=account",
    "/twin",
    "/exam",
    "/plugins",
    "/library/projects",
]


def _is_privileged_caller(ctx: AgentToolContext) -> bool:
    """Return True when caller holds owner or developer privilege."""
    if bool(getattr(ctx, "is_owner", False)):
        return True
    if bool(getattr(ctx, "is_developer", False)):
        return True
    tier = str(getattr(ctx, "account_tier", "standard") or "standard").strip().lower()
    return tier in _PRIVILEGED_TIERS


class UiNavigateArgs(StrictToolArgs):
    target: str = Field(
        min_length=1,
        max_length=240,
        description=(
            "Safe internal app route (e.g. /chat?study_note=<id>&section=<sec>&tab=read, "
            "/settings?tab=models, /settings?tab=devices, /settings?tab=models&voice=1, "
            "/twin, /exam, /library/projects, /plugins, /dev/telemetry)."
        ),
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
    raw_target = args.target.strip()
    if not has_safe_internal_route_syntax(raw_target):
        return teaching_error(
            "INVALID_NAVIGATE_TARGET",
            f"不允许的站内跳转路径：{args.target!r}",
            expected_schema={
                "target": "internal path starting with / from allowlist",
                "highlight": "optional section id",
            },
            suggestions=[*_STANDARD_NAV_SUGGESTIONS],
        )

    target = normalize_legacy_route(raw_target)
    if not is_allowed_route_prefix(target):
        return teaching_error(
            "INVALID_NAVIGATE_TARGET",
            f"不允许的站内跳转路径：{args.target!r}",
            expected_schema={
                "target": "internal path starting with / from allowlist",
                "highlight": "optional section id",
            },
            suggestions=[*_STANDARD_NAV_SUGGESTIONS],
        )

    query_ok, query_err = validate_settings_query(target)
    if not query_ok:
        return teaching_error(
            "INVALID_NAVIGATE_TARGET",
            query_err or f"不允许的设置参数：{args.target!r}",
            expected_schema={
                "target": "/settings?tab=<tab>&focus=<focus>&voice=1&testLlm=1",
                "allowed_tabs": list(ALLOWED_SETTINGS_TABS),
                "allowed_focus": list(ALLOWED_SETTINGS_FOCUS),
            },
            suggestions=[
                "/settings?tab=models",
                "/settings?tab=models&voice=1",
                "/settings?tab=models&focus=asr",
                "/settings?tab=devices",
                "/settings?tab=appearance",
                "/settings?tab=account",
            ],
        )

    is_guarded = is_guarded_route(target)
    if is_guarded and not _is_privileged_caller(_ctx):
        return teaching_error(
            "UNAUTHORIZED_NAVIGATE_TARGET",
            f"受保护的诊断或管理页面 {target} 仅限本地所有者或开发者账号访问。",
            expected_schema={
                "target": "non-privileged internal route for standard accounts",
                "required_role": "owner or developer",
            },
            suggestions=[
                "/settings",
                "/settings?tab=models",
                "/settings?tab=devices",
                "/settings?tab=account",
            ],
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
    description=(
        "Open an in-app page/tab only when explicitly requested "
        "(e.g. /settings?tab=models, /settings?tab=devices, /twin, /plugins, /exam). "
        "For recovery after an error the user gets a link and stays in the conversation."
    ),
    args_model=UiNavigateArgs,
    side_effect_level="READ_ONLY",
    handler=ui_navigate_tool,
)
