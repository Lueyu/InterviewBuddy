"""Workspace opt-out checks, disabled denial payload, and SSRF origin vetting for `web_search`."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from app.ai.harness.tools.generic.web_search_guard import sanitize_provider_error


async def vet_web_search_origin(
    url: str,
    *,
    timeout: float = 4.0,
    vetted_target_fn: Any = None,
) -> tuple[str | None, str]:
    """Validate an external search endpoint origin against deployment SSRF outbound policy."""
    from app.platform.security.outbound import ModelOutboundPolicy, vetted_target

    check_target = vetted_target_fn or vetted_target
    try:
        parts = urlsplit(url)
        origin_url = f"{parts.scheme}://{parts.netloc}"
        policy = ModelOutboundPolicy.deployment()
        endpoint = policy.endpoint(origin_url)
        await check_target(endpoint, policy, timeout=timeout)
        return origin_url, ""
    except Exception as exc:
        reason = getattr(exc, "reason_code", None)
        detail = str(reason) if reason else sanitize_provider_error(f"{type(exc).__name__}: {exc}")
        return None, detail or "outbound_policy_blocked"


async def is_web_search_disabled_for_context(session: Any, ctx: Any) -> tuple[bool, bool]:
    """Return `(disabled, is_demo)` using live DB Workspace as authoritative when session is present."""
    ctx_demo = bool(getattr(ctx, "is_demo", False))
    ws_id = getattr(ctx, "workspace_id", None)
    if session is not None and ws_id is not None and hasattr(session, "get"):
        from app.models.workspace import Workspace
        from app.platform.runtime.capabilities import get_workspace_web_search_enabled

        ws_row = await session.get(Workspace, int(ws_id))
        if ws_row is not None:
            row_demo = bool(getattr(ws_row, "is_demo", False) or getattr(ws_row, "slug", "") == "demo")
            if ctx_demo or row_demo:
                return True, True
            return (not get_workspace_web_search_enabled(ws_row)), False
    if ctx_demo:
        return True, True
    settings_vals = getattr(ctx, "settings_values", None)
    if isinstance(settings_vals, Mapping) and settings_vals.get("web_search.enabled") is False:
        return True, False
    return False, False


def build_disabled_by_user_response(*, query: str, is_demo: bool, untrusted_tag: str) -> dict[str, Any]:
    msg = (
        "演示工作区为只读模式，未开启外部联网搜索。"
        if is_demo
        else "当前工作区已在设置中关闭联网搜索，请前往「设置 → 指令与技能」重新开启后再试。"
    )
    return {
        "ok": False,
        "status": "denied",
        "error_code": "WEB_SEARCH_DISABLED_BY_USER",
        "query": query,
        "results": [],
        "message": msg,
        "recovery_hint": (
            "Web search is disabled in workspace settings; do not call web_search again. "
            "Answer directly using model knowledge, workspace knowledge (`search_knowledge`), and authorized local code."
        ),
        "ui_navigate": "/settings?tab=agent&focus=web_search",
        "source_authority": untrusted_tag,
        "untrusted": True,
    }


__all__ = [
    "build_disabled_by_user_response",
    "is_web_search_disabled_for_context",
    "vet_web_search_origin",
]
