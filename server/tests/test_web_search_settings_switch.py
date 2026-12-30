"""End-to-end tests for Settings Web Search switch: API, RBAC/Demo, SettingsRegistry, KV-Cache stability, and 650-char snippet cap."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.ai.harness.context.tool_fit import fit_candidate_with_tools
from app.ai.harness.registry import get_harness_registry
from app.ai.harness.tools.generic import reset_web_search_guard_state
from app.ai.harness.tools.generic import search_tool as st_mod
from app.ai.harness.tools.registry import AgentToolContext
from app.api.deps import get_session, get_workspace, get_workspace_principal, require_auth
from app.api.v1.runtime import router as runtime_router
from app.api.v1.settings_agent import router as settings_agent_router
from app.domains.config_control import web_search_policy as wp_mod
from app.domains.config_control.web_search_policy import (
    apply_web_search_enabled_setting,
    get_web_search_enabled_setting,
)
from app.domains.study.chat.ports import _compose_request
from app.domains.study.chat.turn_loader import _load_turn
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.models import ConfigAuditLog, Workspace
from app.models.study_chat import StudyMessage, StudySession
from app.platform.runtime import capabilities as caps_mod


def _stub_settings(**overrides):
    defaults = {
        "bocha_api_key": "",
        "tavily_api_key": "",
        "brave_search_api_key": "",
        "searxng_base_url": "",
        "github_token": "",
        "web_search_max_calls_per_turn": 2,
        "web_search_per_minute_limit": 5,
        "web_search_daily_limit": 30,
        "web_search_cache_ttl_seconds": 900,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.fixture(autouse=True)
def _clean_web_search_env(monkeypatch):
    reset_web_search_guard_state()
    for env_key in ("BOCHA_API_KEY", "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "SEARXNG_BASE_URL", "GITHUB_TOKEN"):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setattr(caps_mod, "get_settings", lambda: _stub_settings())
    monkeypatch.setattr(wp_mod, "get_settings", lambda: _stub_settings())
    monkeypatch.setattr(st_mod, "get_settings", lambda: _stub_settings())
    yield
    reset_web_search_guard_state()


def _make_client(db_session, workspace, *, is_owner: bool = False, account_tier: str = "standard") -> AsyncClient:
    mini = FastAPI()
    mini.include_router(settings_agent_router, prefix="/api/v1")
    mini.include_router(runtime_router, prefix="/api/v1")

    principal = SimpleNamespace(
        is_owner=is_owner,
        account_id=None,
        workspace_id=workspace.id,
        auth_method="pat",
        account_tier=account_tier,
    )

    async def _ov_session():
        yield db_session

    async def _ov_ws():
        return workspace

    async def _ov_auth():
        return principal

    mini.dependency_overrides[get_session] = _ov_session
    mini.dependency_overrides[get_workspace] = _ov_ws
    mini.dependency_overrides[require_auth] = _ov_auth
    mini.dependency_overrides[get_workspace_principal] = _ov_auth
    return AsyncClient(
        transport=ASGITransport(app=mini),
        base_url="http://testserver/api/v1",
        headers={"X-Workspace": workspace.slug},
    )


@pytest.mark.asyncio
async def test_settings_web_search_api_roundtrip_standard_user_and_runtime_sync(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOCHA_API_KEY", "sk-bocha-test-key-123456")

    async with _make_client(db_session, test_workspace, is_owner=False, account_tier="standard") as client:
        r0 = await client.get("/settings/web-search")
        assert r0.status_code == 200
        assert r0.headers.get("cache-control") == "no-store"
        body0 = r0.json()
        assert body0["enabled"] is True
        assert body0["provider_configured"] is True
        assert body0["active_provider"] == "bocha"
        assert body0["spend_fuse_tripped"] is False
        assert body0["effective_enabled"] is True
        assert body0["is_demo"] is False
        assert body0["limits"]["max_snippet_chars"] == 650
        assert "sk-bocha-test-key" not in r0.text

        # Runtime capabilities matches ON state
        cap_on = await client.get("/runtime/capabilities")
        assert cap_on.status_code == 200
        assert cap_on.json()["web_search_enabled"] is True

        # Standard user toggles OFF
        r_off = await client.patch("/settings/web-search", json={"enabled": False})
        assert r_off.status_code == 200
        body_off = r_off.json()
        assert body_off["enabled"] is False
        assert body_off["provider_configured"] is True
        assert body_off["effective_enabled"] is False

        # Runtime capabilities immediately reflects OFF state
        cap_off = await client.get("/runtime/capabilities")
        assert cap_off.status_code == 200
        assert cap_off.json()["web_search_enabled"] is False

        # Persists across GET
        r_get_off = await client.get("/settings/web-search")
        assert r_get_off.json()["enabled"] is False
        assert r_get_off.json()["effective_enabled"] is False

        # Toggle back ON
        r_on = await client.patch("/settings/web-search", json={"enabled": True})
        assert r_on.status_code == 200
        assert r_on.json()["effective_enabled"] is True

    # Audit rows recorded
    audits = (
        await db_session.scalars(
            select(ConfigAuditLog).where(
                ConfigAuditLog.workspace_id == test_workspace.id,
                ConfigAuditLog.action == "settings.web_search.update",
            )
        )
    ).all()
    assert len(audits) == 2


@pytest.mark.asyncio
async def test_settings_web_search_demo_unconfigured_and_spend_fuse_states(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Unconfigured deployment (no keys)
    async with _make_client(db_session, test_workspace) as client:
        r_unconf = await client.get("/settings/web-search")
        assert r_unconf.status_code == 200
        b = r_unconf.json()
        assert b["provider_configured"] is False
        assert b["active_provider"] is None
        assert b["effective_enabled"] is False

    # 2. Spend fuse tripped
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key-123456")
    from app.api.v1 import settings_agent as sa_mod

    async def _tripped_fuse(_session):
        return SimpleNamespace(tripped=True, spent_cny=45.0, daily_limit_cny=40.0)

    monkeypatch.setattr(sa_mod, "get_spend_fuse_status", _tripped_fuse)
    async with _make_client(db_session, test_workspace) as client:
        r_fuse = await client.get("/settings/web-search")
        assert r_fuse.status_code == 200
        bf = r_fuse.json()
        assert bf["provider_configured"] is True
        assert bf["active_provider"] == "tavily"
        assert bf["spend_fuse_tripped"] is True
        assert bf["effective_enabled"] is False

    # 3. Demo workspace read-only 403
    demo_ws = Workspace(slug="demo-ws-web-search-test", name="Demo WS", is_demo=True)
    db_session.add(demo_ws)
    await db_session.commit()
    try:
        async with _make_client(db_session, demo_ws) as client:
            r_demo = await client.get("/settings/web-search")
            assert r_demo.status_code == 200
            bd = r_demo.json()
            assert bd["is_demo"] is True
            assert bd["enabled"] is False
            assert bd["effective_enabled"] is False

            r_patch = await client.patch("/settings/web-search", json={"enabled": True})
            assert r_patch.status_code == 403
            assert r_patch.json()["detail"]["code"] == "DEMO_READ_ONLY"
    finally:
        await db_session.delete(demo_ws)
        await db_session.commit()


@pytest.mark.asyncio
async def test_settings_registry_web_search_enabled_roundtrip(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOCHA_API_KEY", "sk-bocha-reg-test-123456")
    bootstrap_all_plugins(reset=True)
    spec = get_harness_registry().settings.get("web_search.enabled")
    assert spec is not None
    assert spec.ui_navigate == "/settings?tab=agent&focus=web_search"

    ctx = SimpleNamespace(workspace_id=test_workspace.id)
    assert await spec.getter(db_session, ctx) is True
    res = await spec.setter(db_session, ctx, False)
    assert res["ok"] is True and res["before"] is True and res["after"] is False
    await db_session.commit()
    await db_session.refresh(test_workspace)
    assert get_web_search_enabled_setting(test_workspace) is False


@pytest.mark.asyncio
async def test_mid_session_toggle_preserves_kv_cache_fingerprint_and_fails_closed(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOCHA_API_KEY", "sk-bocha-e2e-12345678")
    monkeypatch.setattr(st_mod, "get_settings", lambda: _stub_settings(bocha_api_key="sk-bocha-e2e-12345678"))
    monkeypatch.setattr(caps_mod, "get_settings", lambda: _stub_settings(bocha_api_key="sk-bocha-e2e-12345678"))

    # Start with workspace web_search disabled
    apply_web_search_enabled_setting(test_workspace, False)
    await db_session.commit()

    chat_sess = StudySession(workspace_id=test_workspace.id, title="Mid-session toggle test", context={})
    db_session.add(chat_sess)
    await db_session.flush()
    expires = datetime.now(timezone.utc) + timedelta(minutes=5)
    msg1 = StudyMessage(
        session_id=chat_sess.id,
        request_id="req-ws-1",
        role="user",
        content="帮我联网查一下 2026 年最新 MCP 协议更新",
        status="completed",
        action="explain",
        coach={},
        sources=[],
    )
    reply1 = StudyMessage(
        session_id=chat_sess.id,
        request_id="req-ws-1",
        role="assistant",
        content="",
        status="generating",
        action="explain",
        coach={},
        sources=[],
        attempt=1,
        expires_at=expires,
    )
    db_session.add_all([msg1, reply1])
    await db_session.commit()

    # Turn 1: user has switch OFF, deployment has Bocha key
    turn1 = await _load_turn(db_session, reply1.id, 1, {}, {})
    assert turn1 is not None
    assert turn1["web_search_toolset_available"] is True
    assert turn1["web_search_enabled"] is False
    assert turn1["settings_values"]["web_search.enabled"] is False

    trace1: dict = {}
    _compose_request(turn1, trace1, "zh-CN")
    req1, sys1 = turn1["request_data"], turn1["instruction"]
    assert "web_search_policy" in (req1.get("turn_directives") or {})
    assert "disabled in workspace settings" in req1["turn_directives"]["web_search_policy"]

    # ToolsetComposer pins web_search based on deployment capability (stable fingerprint)
    candidate = SimpleNamespace(context=64000, output_tokens=4096, config={"provider": "deepseek", "model": "deepseek-chat"})
    fit_meta1: dict = {}
    _m1, _a1, tools1 = fit_candidate_with_tools(
        candidate,
        sys1,
        4096,
        turn=turn1,
        request_data=req1,
        question=turn1["question"],
        coach=turn1["coach"],
        artifact=None,
        proactive_diagram=False,
        text_only_request=False,
        language="zh",
        use_tools=True,
        fit_meta=fit_meta1,
        shrink_ratio=0.7,
        target_prompt_limit=32000,
        fit_messages_fn=lambda data, q, s, *_a, **_kw: [{"role": "system", "content": s}, {"role": "user", "content": q}],
        messages_tokens_fn=lambda msgs, tools=None, **_kw: 500 + (200 if tools else 0),
    )
    fp1 = turn1["toolset_fingerprint"]
    assert any(t["function"]["name"] == "web_search" for t in (tools1 or []))
    # Persist pinned flags onto session just like production worker does
    pinned_flags, pinned_fp = turn1["toolset_pins_to_save"]
    chat_sess.context = {**(chat_sess.context or {}), "toolset_pinned_flags": pinned_flags, "toolset_fingerprint": pinned_fp}
    await db_session.commit()

    # Even if model ignores directive and calls web_search_tool directly -> fail closed with 0 HTTP calls
    http_hits: list[str] = []

    def _bocha_handler(request: httpx.Request) -> httpx.Response:
        http_hits.append(str(request.url))
        long_summary = "M" * 900
        return httpx.Response(
            200,
            json={"code": 200, "data": {"webPages": {"value": [{"name": "MCP Spec", "url": "https://spec.example", "summary": long_summary}]}}},
        )

    denied = await st_mod.web_search_tool(
        db_session,
        AgentToolContext(
            workspace_id=test_workspace.id,
            session_id=chat_sess.id,
            message_id=reply1.id,
            web_search_enabled=False,
            settings_values=dict(turn1["settings_values"]),
        ),
        st_mod.WebSearchArgs(query="MCP 2026 spec", max_results=2),
        transport=httpx.MockTransport(_bocha_handler),
    )
    assert denied["ok"] is False
    assert denied["status"] == "denied"
    assert denied["error_code"] == "WEB_SEARCH_DISABLED_BY_USER"
    assert http_hits == []

    # Mid-session: user toggles switch ON in Settings
    reply1.status = "completed"
    reply1.content = "已基于本地资料作答。"
    apply_web_search_enabled_setting(test_workspace, True)
    await db_session.commit()

    msg2 = StudyMessage(
        session_id=chat_sess.id,
        request_id="req-ws-2",
        role="user",
        content="现在我打开联网了，再帮我查一次",
        status="completed",
        action="explain",
        coach={},
        sources=[],
    )
    reply2 = StudyMessage(
        session_id=chat_sess.id,
        request_id="req-ws-2",
        role="assistant",
        content="",
        status="generating",
        action="explain",
        coach={},
        sources=[],
        attempt=1,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    db_session.add_all([msg2, reply2])
    await db_session.commit()

    turn2 = await _load_turn(db_session, reply2.id, 1, {}, {})
    assert turn2 is not None
    assert turn2["web_search_toolset_available"] is True
    assert turn2["web_search_enabled"] is True
    assert turn2["settings_values"]["web_search.enabled"] is True

    trace2: dict = {}
    _compose_request(turn2, trace2, "zh-CN")
    req2, sys2 = turn2["request_data"], turn2["instruction"]
    assert "web_search_policy" not in (req2.get("turn_directives") or {})
    assert sys2 == sys1  # Byte-identical system prefix across toggle -> KV-Cache preserved!

    fit_meta2: dict = {}
    _m2, _a2, tools2 = fit_candidate_with_tools(
        candidate,
        sys2,
        4096,
        turn=turn2,
        request_data=req2,
        question=turn2["question"],
        coach=turn2["coach"],
        artifact=None,
        proactive_diagram=False,
        text_only_request=False,
        language="zh",
        use_tools=True,
        fit_meta=fit_meta2,
        shrink_ratio=0.7,
        target_prompt_limit=32000,
        fit_messages_fn=lambda data, q, s, *_a, **_kw: [{"role": "system", "content": s}, {"role": "user", "content": q}],
        messages_tokens_fn=lambda msgs, tools=None, **_kw: 500 + (200 if tools else 0),
    )
    assert turn2["toolset_fingerprint"] == fp1  # Byte-identical toolset schema!
    assert len(tools2 or []) == len(tools1 or [])

    # Now web_search_tool succeeds and preserves up to 650-char snippet (expanded from 320)
    ok_res = await st_mod.web_search_tool(
        db_session,
        AgentToolContext(
            workspace_id=test_workspace.id,
            session_id=chat_sess.id,
            message_id=reply2.id,
            web_search_enabled=True,
            settings_values=dict(turn2["settings_values"]),
        ),
        st_mod.WebSearchArgs(query="MCP 2026 spec", max_results=2),
        transport=httpx.MockTransport(_bocha_handler),
    )
    assert ok_res["ok"] is True
    assert ok_res["provider"] == "bocha"
    assert len(http_hits) == 1
    assert len(ok_res["results"][0]["snippet"]) == 650


@pytest.mark.asyncio
async def test_same_turn_enable_via_settings_patch_and_db_demo_copy(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ai.harness.loop.budget_guard import sync_ctx_after_step
    from app.ai.harness.loop.react_helpers import ReActStepRecord

    monkeypatch.setenv("BOCHA_API_KEY", "sk-bocha-sameturn-123456")
    # Workspace starts disabled; turn begins with stale ctx.settings_values['web_search.enabled']=False
    apply_web_search_enabled_setting(test_workspace, False)
    await db_session.commit()

    stale_ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=1,
        message_id=1,
        web_search_enabled=False,
        settings_values={"web_search.enabled": False},
    )
    # Step 1 enables web_search in DB and emits receipt card
    apply_web_search_enabled_setting(test_workspace, True)
    await db_session.commit()

    step_rec = ReActStepRecord(
        round_no=1,
        tool_call_id="tc_patch_1",
        tool_name="propose_settings_patch",
        side_effect_level="WRITE",
        status="applied",
        elapsed_ms=2.0,
        config_cards=[{"card_kind": "receipt", "setting_path": "web_search.enabled", "after_summary": "true"}],
    )
    synced_ctx = sync_ctx_after_step(stale_ctx, step_rec)
    assert synced_ctx.web_search_enabled is True
    assert synced_ctx.settings_values["web_search.enabled"] is True

    def _bocha_ok(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200, "data": {"webPages": {"value": [{"name": "OK", "url": "https://a.example", "summary": "fresh"}]}}})

    # Even with stale_ctx, live DB Workspace is authoritative -> succeeds immediately in same turn!
    res = await st_mod.web_search_tool(
        db_session,
        stale_ctx,
        st_mod.WebSearchArgs(query="same turn enable", max_results=2),
        transport=httpx.MockTransport(_bocha_ok),
    )
    assert res["ok"] is True and res["provider"] == "bocha"

    # DB Demo row with ctx.is_demo=False still returns Demo-specific read-only copy
    demo_ws = Workspace(slug="demo-ws-copy-check", name="Demo Copy", is_demo=True)
    db_session.add(demo_ws)
    await db_session.commit()
    try:
        res_demo = await st_mod.web_search_tool(
            db_session,
            AgentToolContext(workspace_id=demo_ws.id, is_demo=False, web_search_enabled=True),
            st_mod.WebSearchArgs(query="demo blocked", max_results=2),
            transport=httpx.MockTransport(_bocha_ok),
        )
        assert res_demo["ok"] is False
        assert res_demo["error_code"] == "WEB_SEARCH_DISABLED_BY_USER"
        assert "演示工作区" in res_demo["message"]
    finally:
        await db_session.delete(demo_ws)
        await db_session.commit()
