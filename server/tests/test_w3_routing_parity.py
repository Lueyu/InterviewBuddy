"""W3 routing parity, legacy redirect normalization, settings query validation, and role-guarded navigation tests."""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest

from app.ai.harness.tools.generic.navigate_tool import UiNavigateArgs, ui_navigate_tool
from app.ai.harness.tools.generic.route_manifest import (
    ALLOWED_CHAT_SRS_FILTERS,
    ALLOWED_ROUTE_PREFIXES,
    ALLOWED_SETTINGS_FOCUS,
    ALLOWED_SETTINGS_TABS,
    GUARDED_ROUTES,
    LEGACY_REDIRECTS,
)
from app.ai.harness.tools.registry import AgentToolContext

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_ROUTES_TS = REPO_ROOT / "web" / "src" / "interview" / "routes.ts"
FIGMA_BASELINE_MD = REPO_ROOT / "docs" / "design" / "figma-baseline.md"


def _extract_ts_const_literal(source: str, const_name: str) -> Any:
    """Extract a simple array/object `export const NAME = ... as const;` literal from routes.ts."""
    pattern = re.compile(
        rf"export\s+const\s+{re.escape(const_name)}\s*=\s*(\[[\s\S]*?\]|\{{[\s\S]*?\}})\s*as\s+const;",
        re.MULTILINE,
    )
    match = pattern.search(source)
    assert match, f"Could not find `export const {const_name}` in {WEB_ROUTES_TS}"
    raw = match.group(1)
    # Strip trailing commas before ] or } so Python ast.literal_eval parses cleanly.
    cleaned = re.sub(r",(\s*[}\]])", r"\1", raw)
    return ast.literal_eval(cleaned)


def test_route_manifest_matches_frontend_routes_ts() -> None:
    """Backend route_manifest.py and frontend routes.ts must stay in 1:1 parity (IB-31)."""
    ts_src = WEB_ROUTES_TS.read_text(encoding="utf-8")

    ts_prefixes = tuple(_extract_ts_const_literal(ts_src, "ALLOWED_ROUTE_PREFIXES"))
    ts_redirects = dict(_extract_ts_const_literal(ts_src, "LEGACY_REDIRECTS"))
    ts_tabs = tuple(_extract_ts_const_literal(ts_src, "ALLOWED_SETTINGS_TABS"))
    ts_focus = tuple(_extract_ts_const_literal(ts_src, "ALLOWED_SETTINGS_FOCUS"))
    ts_srs_filters = tuple(_extract_ts_const_literal(ts_src, "ALLOWED_CHAT_SRS_FILTERS"))
    ts_guarded = tuple(_extract_ts_const_literal(ts_src, "GUARDED_ROUTES"))

    assert ts_prefixes == ALLOWED_ROUTE_PREFIXES
    assert ts_redirects == LEGACY_REDIRECTS
    assert ts_tabs == ALLOWED_SETTINGS_TABS
    assert ts_focus == ALLOWED_SETTINGS_FOCUS
    assert ts_srs_filters == ALLOWED_CHAT_SRS_FILTERS
    assert ts_guarded == GUARDED_ROUTES


@pytest.mark.asyncio
async def test_ui_navigate_allows_canonical_routes_and_normalizes_legacy_redirects() -> None:
    standard_ctx = AgentToolContext(workspace_id=1, is_owner=False, account_tier="standard")

    for target in (
        "/chat",
        "/exam",
        "/twin",
        "/plugins",
        "/library/projects",
        "/settings",
        "/settings?tab=devices",
        "/settings?tab=models&voice=1",
        "/settings?voice=1",
        "/settings?tab=models&focus=voice",
        "/settings?tab=models&focus=asr",
        "/settings?tab=models&focus=tts",
        "/settings?tab=models&focus=llm",
        "/settings?tab=agent&focus=web_search",
        "/settings?testLlm=1",
        "/settings?tab=appearance",
        "/settings?tab=account",
    ):
        res = await ui_navigate_tool(None, standard_ctx, UiNavigateArgs(target=target))  # type: ignore[arg-type]
        assert res["ok"] is True, f"Expected allowed route {target}, got {res}"
        assert res["target"] == target
        assert res["guarded"] is False
        assert res["_ui_config_card"]["card_kind"] == "status_card"
        assert res["_client_effects"] == [{"type": "navigate", "target": target, "highlight": None}]

    # Legacy compatibility paths are rewritten to canonical targets
    for legacy, expected in (
        ("/settings/twin", "/twin"),
        ("/settings/twin/", "/twin"),
        ("/settings/twin#jd", "/twin#jd"),
        ("/settings/devices", "/settings?tab=devices"),
        ("/competency", "/twin"),
    ):
        res = await ui_navigate_tool(None, standard_ctx, UiNavigateArgs(target=legacy))  # type: ignore[arg-type]
        assert res["ok"] is True, f"Expected legacy route {legacy} to normalize, got {res}"
        assert res["target"] == expected
        assert res["_client_effects"] == [{"type": "navigate", "target": expected, "highlight": None}]


@pytest.mark.asyncio
async def test_ui_navigate_rejects_invalid_settings_tabs_and_unsafe_targets() -> None:
    standard_ctx = AgentToolContext(workspace_id=1, is_owner=False, account_tier="standard")

    for bad_target in (
        "/settings?tab=bogus",
        "/settings?tab=",
        "/settings?focus=invalid",
        "/settings?voice=maybe",
        "/settings?testLlm=yes",
        "/settings?unknownParam=1",
        "/unknown-route",
        "https://evil.example/phish",
        "//evil.example/phish",
        "/settings/../etc/passwd",
    ):
        res = await ui_navigate_tool(None, standard_ctx, UiNavigateArgs(target=bad_target))  # type: ignore[arg-type]
        assert res["ok"] is False, f"Expected {bad_target} to be rejected"
        assert res["status"] == "error"
        assert res["error_code"] == "INVALID_NAVIGATE_TARGET"
        assert isinstance(res["suggestions"], list) and len(res["suggestions"]) > 0
        assert "_client_effects" not in res


@pytest.mark.asyncio
async def test_ui_navigate_enforces_role_guard_on_privileged_targets() -> None:
    """Standard non-privileged callers must be denied guarded routes (B-01)."""
    standard_ctx = AgentToolContext(workspace_id=1, is_owner=False, account_tier="standard")
    owner_ctx = AgentToolContext(workspace_id=1, is_owner=True, account_tier="standard")
    developer_ctx = AgentToolContext(workspace_id=1, is_owner=False, account_tier="developer")

    for guarded in ("/dev/telemetry", "/settings?tab=diagnostics", "/settings/admin"):
        denied = await ui_navigate_tool(None, standard_ctx, UiNavigateArgs(target=guarded))  # type: ignore[arg-type]
        assert denied["ok"] is False
        assert denied["status"] == "error"
        assert denied["error_code"] == "UNAUTHORIZED_NAVIGATE_TARGET"
        assert "_client_effects" not in denied

        for priv_ctx in (owner_ctx, developer_ctx):
            allowed = await ui_navigate_tool(None, priv_ctx, UiNavigateArgs(target=guarded))  # type: ignore[arg-type]
            assert allowed["ok"] is True
            assert allowed["guarded"] is True
            assert allowed["_ui_config_card"]["card_kind"] == "guarded_link"
            assert allowed["_client_effects"][0]["target"] == guarded


def test_figma_baseline_truth_table_present_and_complete() -> None:
    """Verify in-repo Figma visual baseline truth table exists with W1/W3 & CLI records (IB-35)."""
    doc = FIGMA_BASELINE_MD.read_text(encoding="utf-8")
    for required in (
        "tNtqyWj9mv9MeVCylv4Gas",
        "10:2",
        "14:2",
        "14:207",
        "14:322",
        "15:2",
        "15:101",
        "20:2",
        "22:2",
        "22:76",
        "23:2",
        "23:125",
        "24:2",
        "Ut32IePZNTwxDV80P2UdG0",
        "Hs6iSCHD6qytkFfjo9aKDJ",
        "未定位",
        "interviewbuddy pair",
        "interviewbuddy daemon start",
        "interviewbuddy agent doctor",
    ):
        assert required in doc, f"docs/design/figma-baseline.md missing required token: {required}"
