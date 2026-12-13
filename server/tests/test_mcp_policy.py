"""TDD suite (W5-A): Scoped MCP Tokens, Scope Filtering, T2 Elicitation, T3 Non-Web Boundary, HTTP & Stdio."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
import httpx
import mcp.types as mcp_types
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.memory import create_connected_server_and_client_session
import pytest
from sqlalchemy import select

from app.ai.harness.mcp import (
    ALL_MCP_SCOPES,
    authenticate_mcp_bearer,
    create_harness_mcp_server,
    issue_mcp_token,
    revoke_mcp_token,
)
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools import approve_tool_invocation
from app.ai.harness.tools.registry import AgentToolContext
from app.api.v1 import mcp_http
from app.domains.study.mcp_coach import ensure_mcp_coach_registered
from app.entrypoints.mcp_stdio import create_stdio_harness_server
from app.models import AuthAccount, LocalCredential, StudyMessage, StudySession, ToolInvocation, User, Workspace
from app.platform.auth.local_credentials import authenticate as rest_authenticate
from credential_fixtures import enroll_token


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


@pytest.mark.asyncio
async def test_h1_scoped_mcp_token_lifecycle_and_pat_compatibility(db_session) -> None:
    user = User(email=f"{_uid('owner')}@example.com", display_name="Owner User")
    db_session.add(user)
    await db_session.flush()

    ws = Workspace(slug=_uid("w5a-auth"), name="Auth WS", pack_id="ai-engineering")
    db_session.add(ws)
    await db_session.flush()

    acct = AuthAccount(
        username=_uid("owner"),
        display_name="Owner Account",
        user_id=user.id,
        workspace_id=ws.id,
        is_owner=True,
    )
    db_session.add(acct)
    await db_session.flush()
    ws.owner_account_id = acct.id
    await db_session.flush()

    raw_mcp, cred = await issue_mcp_token(
        db_session,
        workspace_id=ws.id,
        account_id=acct.id,
        scopes=["mcp:read", "mcp:coach"],
        label="Claude Code Local",
    )
    assert raw_mcp.startswith("ib_mcp_")
    assert cred.generation == "mcp"
    assert cred.token_hash == hashlib.sha256(raw_mcp.encode("utf-8")).hexdigest()
    assert cred.scopes_json == ["mcp:read", "mcp:coach"]
    assert cred.label == "Claude Code Local"

    # Invalid scope must fail closed
    with pytest.raises(ValueError):
        await issue_mcp_token(
            db_session,
            workspace_id=ws.id,
            account_id=acct.id,
            scopes=["mcp:admin"],
        )

    await db_session.commit()

    # Valid MCP bearer authenticates on MCP gateway
    principal = await authenticate_mcp_bearer(raw_mcp, session=db_session)
    assert principal.workspace_id == ws.id
    assert principal.account_id == acct.id
    assert principal.is_owner is True
    assert principal.auth_method == "mcp"
    assert principal.scopes == frozenset({"mcp:read", "mcp:coach"})
    await db_session.commit()

    # Regular REST authenticate() MUST reject generation='mcp' tokens
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_rest:
        await rest_authenticate(raw_mcp)
    assert exc_rest.value.status_code == 401

    # Standard PAT fallback still works on MCP bearer auth with full scopes
    raw_pat = f"pat_{uuid4().hex}"
    await enroll_token(db_session, raw_pat, workspace=ws.slug)
    pat_principal = await authenticate_mcp_bearer(raw_pat, session=db_session)
    assert pat_principal.workspace_id == ws.id
    assert pat_principal.auth_method == "pat"
    assert pat_principal.scopes == ALL_MCP_SCOPES

    # Revoke blocks MCP bearer with 401
    await revoke_mcp_token(
        db_session,
        token_id=cred.id,
        workspace_id=ws.id,
        account_id=acct.id,
        is_owner=True,
    )
    await db_session.commit()
    with pytest.raises(HTTPException) as exc_rev:
        await authenticate_mcp_bearer(raw_mcp, session=db_session)
    assert exc_rev.value.status_code == 401

    # Repeated bad attempts hit 429 rate limit
    for _ in range(15):
        with pytest.raises(HTTPException) as exc_bad:
            await authenticate_mcp_bearer("ib_mcp_invalid_token_material", session=db_session)
        if exc_bad.value.status_code == 429:
            break
    else:
        pytest.fail("Expected HTTP 429 throttling after repeated bad MCP bearer attempts")


@pytest.mark.asyncio
async def test_mcp_scope_filtering_and_demo_guard(db_session) -> None:
    ensure_mcp_coach_registered()
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.ids():
        reg.packs.load_default_packs()
    ws = Workspace(slug=_uid("w5a-scope"), name="Scope WS", pack_id="ai-engineering")
    db_session.add(ws)
    await db_session.flush()
    pack = reg.packs.get("ai-engineering")

    # mcp:read-only session omits write/propose tools and ask_coach
    read_ctx = AgentToolContext(
        workspace_id=ws.id,
        is_owner=True,
        channel="mcp",
        auth_method="mcp",
        pack_id="ai-engineering",
        pack_contract=pack,
        mcp_scopes=frozenset({"mcp:read"}),
    )
    server = create_harness_mcp_server(context=read_ctx, session=db_session)
    async with create_connected_server_and_client_session(server) as client:
        listed = await client.list_tools()
        names = {t.name for t in listed.tools}
        assert "get_settings" in names
        assert "propose_settings_patch" not in names
        assert "propose_resource_change" not in names
        assert "run_workflow" not in names
        assert "ask_coach" not in names

        # Calling out-of-scope tool directly is also blocked fail-closed
        blocked = await client.call_tool("propose_settings_patch", {"path": "llm_runtime.thinking_mode", "value": "fast"})
        assert blocked.isError is True or blocked.structuredContent.get("error_code") == "MCP_SCOPE_DENIED"

    # Demo workspace denies propose and ask_coach
    demo_ws = Workspace(slug=_uid("w5a-demo"), name="Demo WS", is_demo=True, pack_id="ai-engineering")
    db_session.add(demo_ws)
    await db_session.flush()
    demo_ctx = AgentToolContext(
        workspace_id=demo_ws.id,
        is_demo=True,
        channel="mcp",
        auth_method="mcp",
        pack_id="ai-engineering",
        pack_contract=pack,
        mcp_scopes=ALL_MCP_SCOPES,
    )
    demo_server = create_harness_mcp_server(context=demo_ctx, session=db_session)
    async with create_connected_server_and_client_session(demo_server) as demo_client:
        res_prop = await demo_client.call_tool(
            "propose_settings_patch",
            {"path": "llm_runtime.thinking_mode", "value": "fast"},
        )
        sc = res_prop.structuredContent or json.loads(res_prop.content[0].text)
        assert sc["ok"] is False

        res_coach = await demo_client.call_tool("ask_coach", {"message": "hello"})
        sc_coach = res_coach.structuredContent or json.loads(res_coach.content[0].text)
        assert sc_coach["ok"] is False
        assert sc_coach["error_code"] == "MCP_SCOPE_DENIED"


@pytest.mark.asyncio
async def test_mcp_legacy_write_grants_cannot_elicit_or_create_proposals(db_session) -> None:
    ws = Workspace(slug=_uid("readonly"), name="Read-only MCP", pack_id="ai-engineering")
    db_session.add(ws)
    await db_session.flush()
    ctx = AgentToolContext(workspace_id=ws.id, channel="mcp", mcp_scopes=ALL_MCP_SCOPES)
    server = create_harness_mcp_server(context=ctx, session=db_session)
    elicit_calls = []

    async def elicit(_context, params):
        elicit_calls.append(params)
        return mcp_types.ElicitResult(action="accept", content={"acknowledged": True})

    async with create_connected_server_and_client_session(server, elicitation_callback=elicit) as client:
        for tool, args in (
            ("propose_settings_patch", {"path": "llm_runtime.thinking_mode", "value": "fast"}),
            ("propose_resource_change", {"kind": "workspace", "op": "delete", "params": {"workspace_id": ws.id}}),
        ):
            response = await client.call_tool(tool, args)
            payload = response.structuredContent or json.loads(response.content[0].text)
            assert payload["error_code"] == "MCP_SCOPE_DENIED"
    assert elicit_calls == []
    assert not (await db_session.scalars(select(ToolInvocation).where(ToolInvocation.workspace_id == ws.id))).all()


@pytest.mark.asyncio
async def test_mcp_coach_and_workflow_frozen_before_sessions_or_progress(db_session) -> None:
    ws = Workspace(slug=_uid("readonly-coach"), name="Read-only MCP", pack_id="ai-engineering")
    db_session.add(ws)
    await db_session.flush()
    ctx = AgentToolContext(workspace_id=ws.id, channel="mcp", mcp_scopes=ALL_MCP_SCOPES)
    server = create_harness_mcp_server(context=ctx, session=db_session)
    progress = []

    async def on_progress(*args):
        progress.append(args)

    async with create_connected_server_and_client_session(server) as client:
        for tool in ("ask_coach", "run_workflow"):
            response = await client.call_tool(tool, {"message": "help"}, progress_callback=on_progress)
            payload = response.structuredContent or json.loads(response.content[0].text)
            assert payload["error_code"] == "MCP_SCOPE_DENIED"
    assert progress == []
    assert not (await db_session.scalars(select(StudySession).where(StudySession.workspace_id == ws.id))).all()
    stdio = await create_stdio_harness_server(workspace_id=ws.id, session=db_session)
    async with create_connected_server_and_client_session(stdio) as client:
        tools = await client.list_tools()
        assert not {"ask_coach", "run_workflow"} & {tool.name for tool in tools.tools}


@pytest.mark.asyncio
async def test_mcp_http_tokens_crud_and_streamable_http_endpoint(db_session) -> None:
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.ids():
        reg.packs.load_default_packs()
    ensure_mcp_coach_registered()

    ws = Workspace(slug=_uid("w5a-http"), name="HTTP MCP WS", pack_id="ai-engineering")
    demo_ws = Workspace(slug=_uid("w5a-http-demo"), name="Demo HTTP WS", is_demo=True, pack_id="ai-engineering")
    db_session.add_all([ws, demo_ws])
    await db_session.flush()

    pat = f"pat_{uuid4().hex}"
    await enroll_token(db_session, pat, workspace=ws.slug)
    demo_pat = f"pat_{uuid4().hex}"
    await enroll_token(db_session, demo_pat, workspace=demo_ws.slug)
    await db_session.commit()

    app = FastAPI()
    app.include_router(mcp_http.router)

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            # Demo workspace rejected with 403 DEMO_READ_ONLY
            r_demo = await http.post(
                "/api/v1/mcp/tokens",
                headers={"Authorization": f"Bearer {demo_pat}", "X-Workspace": demo_ws.slug},
                json={"scopes": ["mcp:read"], "label": "Demo attempt"},
            )
            assert r_demo.status_code == 403
            assert r_demo.json()["detail"]["code"] == "DEMO_READ_ONLY"

            # Issue MCP token via REST API
            r_post = await http.post(
                "/api/v1/mcp/tokens",
                headers={"Authorization": f"Bearer {pat}", "X-Workspace": ws.slug},
                json={"scopes": ["mcp:read"], "label": "Remote Claude"},
            )
            assert r_post.status_code == 201
            tok_data = r_post.json()
            raw_mcp = tok_data["token"]
            tok_id = tok_data["id"]
            assert raw_mcp.startswith("ib_mcp_")

            # List MCP tokens (never leaks plaintext)
            r_list = await http.get(
                "/api/v1/mcp/tokens",
                headers={"Authorization": f"Bearer {pat}", "X-Workspace": ws.slug},
            )
            assert r_list.status_code == 200
            assert any(item["id"] == tok_id and "token" not in item for item in r_list.json()["items"])

            # Unauthenticated /mcp rejected with 401
            r_unauth = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert r_unauth.status_code == 401

            # Authenticated Streamable HTTP MCP round-trip
            import asyncio

            authed_http = httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
                headers={"Authorization": f"Bearer {raw_mcp}"},
                timeout=httpx.Timeout(10.0),
            )
            async def _roundtrip() -> None:
                async with authed_http:
                    async with streamable_http_client("http://testserver/mcp", http_client=authed_http) as (read_s, write_s, _):
                        async with ClientSession(read_s, write_s) as mcp_client:
                            await mcp_client.initialize()
                            listed = await mcp_client.list_tools()
                            tool_names = {t.name for t in listed.tools}
                            assert "get_settings" in tool_names
                            assert "ask_coach" not in tool_names
                            assert "propose_settings_patch" not in tool_names  # scope didn't grant mcp:propose

                            res = await mcp_client.call_tool("get_settings", {"paths": ["llm_runtime.thinking_mode"]})
                            sc = res.structuredContent or json.loads(res.content[0].text)
                            assert sc["ok"] is True

            await asyncio.wait_for(_roundtrip(), timeout=20.0)

            # Revoke token and verify HTTP 401 afterwards
            r_rev = await http.post(
                f"/api/v1/mcp/tokens/{tok_id}/revoke",
                headers={"Authorization": f"Bearer {pat}", "X-Workspace": ws.slug},
            )
            assert r_rev.status_code == 200
            r_after = await http.post(
                "/mcp",
                headers={"Authorization": f"Bearer {raw_mcp}"},
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            )
            assert r_after.status_code == 401
    finally:
        await mcp_http.shutdown_mcp_http_managers()


@pytest.mark.asyncio
async def test_mcp_coach_extracts_ui_visual_block_and_respects_denied_llm(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.harness.tools.generic.errors import resolve_harness_registry
    from app.ai.llm.adapter import LLMCallResult
    from app.domains.study import mcp_coach
    from app.api.v1 import mcp_http

    resolve_harness_registry()

    # Denied workspace config MUST NOT silently fall back to env LLM_API_KEY
    monkeypatch.setenv("LLM_API_KEY", "sk-env-must-not-bypass-denied")

    async def _denied_cfg(*_args, **_kwargs):
        return {"source": "denied", "api_key": "", "provider": "openai", "model": "gpt-4o-mini"}

    monkeypatch.setattr(mcp_coach, "resolve_effective_llm_config", _denied_cfg)

    class _FailIfCalledAdapter:
        async def complete(self, *_args, **_kwargs):
            raise AssertionError("LLM must not be called when source=='denied'")

    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: _FailIfCalledAdapter())

    ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        is_owner=False,
        auth_method="mcp_token",
        channel="mcp",
        pack_id="ai-engineering",
        mcp_scopes=frozenset({"mcp:coach", "mcp:read"}),
    )
    res_denied = await mcp_coach.run_mcp_coach(db_session, ctx, message="讲讲 Tool Use 幂等性")
    assert res_denied["ok"] is True

    # _ui_visual_block emitted by render_visual MUST be extracted into coach blocks
    class _ToolThenAnswerAdapter:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=(
                        {
                            "id": "call_vis_1",
                            "type": "function",
                            "function": {
                                "name": "render_visual",
                                "arguments": json.dumps(
                                    {
                                        "kind": "analogy_card",
                                        "spec": {
                                            "title": "幂等类比",
                                            "summary": "快递单号去重",
                                            "core_intuition": "同一 request_id 只执行一次写入",
                                            "analogy": "快递单号去重",
                                            "takeaway": "重试不重复扣款",
                                        },
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        },
                    ),
                )
            return LLMCallResult(ok=True, content="已生成幂等性类比卡片。")

    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: _ToolThenAnswerAdapter())
    reply, blocks, _props = await mcp_coach._run_llm_coach_loop(
        db_session,
        ctx,
        system_prompt="You are coach",
        user_message="讲讲幂等性",
        ws=test_workspace,
        cfg={"source": "owner", "api_key": "sk-test", "provider": "openai", "model": "gpt-4o-mini"},
    )
    assert reply == "已生成幂等性类比卡片。"
    assert len(blocks) == 1 and blocks[0]["type"] == "analogy_card"
    assert mcp_http  # ensure module imported cleanly with fail-closed scope assignment
