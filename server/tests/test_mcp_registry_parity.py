"""TDD suite (W5-A): MCP tool parity with ToolsetComposer, ToolAnnotations, Resources & Prompts."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import mcp.types as mcp_types
from mcp.shared.memory import create_connected_server_and_client_session
import pytest

from app.ai.harness.contracts import OpSpec, PackContract, RuntimeCapabilities
from app.ai.harness.mcp import (
    ALL_MCP_SCOPES,
    annotations_for_op,
    annotations_for_tool_spec,
    create_harness_mcp_server,
)
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.registry import AgentToolContext, StrictToolArgs
from app.ai.harness.tools.toolset import ToolsetComposer
from app.ai.harness.mcp.gateway import MCP_READ_TOOL_NAMES
from app.domains.study.mcp_coach import ensure_mcp_coach_registered
from app.models import MemoryItem, Project, ProjectCard, User, Workspace
from app.platform.workspace.authored_store import get_authored_store


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


class _IdempotentOpArgs(StrictToolArgs):
    note: str = "ok"


async def _noop_handler(_session, _ctx, _args):
    return {"ok": True}


@pytest.mark.asyncio
async def test_mcp_tool_list_matches_toolset_composer_and_annotations(db_session) -> None:
    ensure_mcp_coach_registered()
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.ids():
        reg.packs.load_default_packs()

    ws = Workspace(slug=_uid("w5a-parity"), name="Parity WS", pack_id="ai-engineering")
    db_session.add(ws)
    await db_session.flush()

    proj = Project(
        workspace_id=ws.id,
        name="Parity Repo",
        repo_url="https://github.com/org/parity",
        owner="org",
        repo="parity",
        branch="main",
        status="ready",
        generation=1,
    )
    db_session.add(proj)
    await db_session.flush()

    runtime = RuntimeCapabilities(
        paired_devices=("dev-1",),
        device_capabilities=frozenset({"docker"}),
        bound_project_id=proj.id,
        web_search_enabled=True,
    )
    pack = reg.packs.get("ai-engineering")
    assert pack is not None

    expected_specs = ToolsetComposer().compose_specs(runtime, registry=reg, pack=pack)
    expected_map = {spec.name: spec for spec in expected_specs if spec.name in MCP_READ_TOOL_NAMES}

    ctx = AgentToolContext(
        workspace_id=ws.id,
        project_id=proj.id,
        is_owner=True,
        channel="mcp",
        auth_method="mcp",
        client_name="parity-test",
        pack_id="ai-engineering",
        pack_contract=pack,
        paired_devices=runtime.paired_devices,
        device_capabilities=runtime.device_capabilities,
        web_search_enabled=True,
        mcp_scopes=ALL_MCP_SCOPES,
    )
    server = create_harness_mcp_server(context=ctx, session=db_session)

    async with create_connected_server_and_client_session(server) as client:
        listed = await client.list_tools()

    mcp_tools = {t.name: t for t in listed.tools}
    assert set(mcp_tools.keys()) == set(expected_map.keys())

    for name, spec in expected_map.items():
        expected_fn = spec.to_openai_schema()["function"]
        tool = mcp_tools[name]
        assert tool.description == expected_fn["description"]
        assert tool.inputSchema == expected_fn["parameters"]
        assert tool.annotations is not None
        expected_ann = annotations_for_tool_spec(spec)
        assert tool.annotations.readOnlyHint == expected_ann.readOnlyHint
        assert tool.annotations.destructiveHint == expected_ann.destructiveHint
        assert tool.annotations.idempotentHint == expected_ann.idempotentHint

    assert mcp_tools["get_settings"].annotations.readOnlyHint is True
    assert mcp_tools["get_settings"].annotations.idempotentHint is True
    assert mcp_tools["query_resources"].annotations.readOnlyHint is True
    assert not {"propose_resource_change", "sandbox_run", "propose_settings_patch", "ask_coach"} & mcp_tools.keys()

    op_idem = OpSpec(
        name="upsert",
        args_model=_IdempotentOpArgs,
        risk="T2",
        handler=_noop_handler,
        idempotent=True,
    )
    op_non_idem = OpSpec(
        name="append",
        args_model=_IdempotentOpArgs,
        risk="T2",
        handler=_noop_handler,
        idempotent=False,
    )
    assert annotations_for_op(op_idem).idempotentHint is True
    assert annotations_for_op(op_non_idem).idempotentHint is False


@pytest.mark.asyncio
async def test_mcp_toolset_tracks_pack_filtering(db_session) -> None:
    ensure_mcp_coach_registered()
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.ids():
        reg.packs.load_default_packs()
    ws = Workspace(slug=_uid("w5a-pack"), name="Consulting WS", pack_id="management-consulting")
    db_session.add(ws)
    await db_session.flush()

    pack = reg.packs.get("management-consulting")
    assert pack is not None
    ctx = AgentToolContext(
        workspace_id=ws.id,
        channel="mcp",
        auth_method="mcp",
        pack_id="management-consulting",
        pack_contract=pack,
        paired_devices=("dev-1",),
        device_capabilities=frozenset({"docker"}),
        has_ephemeral_code_upload=True,
        mcp_scopes=ALL_MCP_SCOPES,
    )
    server = create_harness_mcp_server(context=ctx, session=db_session)
    async with create_connected_server_and_client_session(server) as client:
        listed = await client.list_tools()

    names = {t.name for t in listed.tools}
    assert "ask_coach" not in names
    assert "run_workflow" not in names
    assert "code_list_tree" not in names
    assert "sandbox_run" not in names


@pytest.mark.asyncio
async def test_mcp_resources_templates_and_redacted_reads(db_session) -> None:
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.ids():
        reg.packs.load_default_packs()
    ws = Workspace(slug=_uid("w5a-res"), name="Resource WS", pack_id="ai-engineering")
    db_session.add(ws)
    await db_session.flush()

    mem = MemoryItem(
        workspace_id=ws.id,
        mtype="fact",
        content="Use Redis TTL with gh_token=ghp_1234567890abcdefghijklmnopqrstuvwx",
        tier="long",
        importance=0.9,
        source="user",
        status="active",
    )
    card = ProjectCard(
        workspace_id=ws.id,
        card_id="card-rag-1",
        commit_sha="abc1234",
        repo_name="demo/rag-svc",
        summary="Hybrid RAG indexing service with sk-abcdef1234567890abcdef",
        card_json={"architecture": "BM25 + HNSW", "api_key": "sk-secret9876543210fedcba"},
        coverage_json={"files_read": 12},
        answerability_score=0.88,
        authorship_json={"primary_author": True},
        risks_json=[],
        redaction_report={"masked": 0},
    )
    db_session.add_all([mem, card])
    await db_session.flush()

    store = get_authored_store(db_session)
    await store.put(ws.id, "agent.md", "# Twin Profile\nFocus: Agent architecture & evals.")

    pack = reg.packs.get("ai-engineering")
    ctx = AgentToolContext(
        workspace_id=ws.id,
        is_owner=True,
        channel="mcp",
        auth_method="mcp",
        pack_id="ai-engineering",
        pack_contract=pack,
        mcp_scopes=frozenset({"mcp:read"}),
    )
    server = create_harness_mcp_server(context=ctx, session=db_session)

    async with create_connected_server_and_client_session(server) as client:
        res_list = await client.list_resources()
        tpl_list = await client.list_resource_templates()

        uris = {str(r.uri) for r in res_list.resources}
        assert "interviewbuddy://capabilities" in uris
        assert "interviewbuddy://settings" in uris
        assert "interviewbuddy://profile/agent.md" in uris
        assert f"interviewbuddy://project-cards/{card.id}" in uris

        tpl_uris = {t.uriTemplate for t in tpl_list.resourceTemplates}
        assert "interviewbuddy://resources/{kind}/{id}" in tpl_uris
        assert "interviewbuddy://profile/{path}" in tpl_uris
        assert "interviewbuddy://project-cards/{id}" in tpl_uris

        caps = await client.read_resource("interviewbuddy://capabilities")
        caps_data = json.loads(caps.contents[0].text)
        assert caps_data["pack"]["id"] == "ai-engineering"
        assert "run_workflow" in caps_data["tool_names"]

        settings_res = await client.read_resource("interviewbuddy://settings")
        settings_data = json.loads(settings_res.contents[0].text)
        for item in settings_data["settings"]:
            if item.get("secret"):
                assert item["value"] == "***REDACTED***"

        prof = await client.read_resource("interviewbuddy://profile/agent.md")
        assert "Twin Profile" in prof.contents[0].text

        res_mem = await client.read_resource(f"interviewbuddy://resources/memory/{mem.id}")
        mem_payload = json.loads(res_mem.contents[0].text)
        assert "ghp_1234567890" not in json.dumps(mem_payload)

        card_res = await client.read_resource(f"interviewbuddy://project-cards/{card.id}")
        card_payload = json.loads(card_res.contents[0].text)
        assert card_payload["card_id"] == "card-rag-1"
        assert "sk-abcdef" not in json.dumps(card_payload)
        assert "sk-secret" not in json.dumps(card_payload)


@pytest.mark.asyncio
async def test_mcp_prompts_expose_core_and_active_pack_skills(db_session) -> None:
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.ids():
        reg.packs.load_default_packs()
    ws = Workspace(slug=_uid("w5a-prm"), name="Prompt WS", pack_id="management-consulting")
    db_session.add(ws)
    await db_session.flush()

    pack = reg.packs.get("management-consulting")
    assert pack is not None
    ctx = AgentToolContext(
        workspace_id=ws.id,
        is_owner=True,
        channel="mcp",
        auth_method="mcp",
        pack_id="management-consulting",
        pack_contract=pack,
        mcp_scopes=frozenset({"mcp:read"}),
    )
    server = create_harness_mcp_server(context=ctx, session=db_session)

    async with create_connected_server_and_client_session(server) as client:
        prompts = await client.list_prompts()
        prompt_names = {p.name for p in prompts.prompts}
        # Core skills + consulting pack skills should be exposed; AI-only pack skills shouldn't
        assert {"grill", "plan", "case"}.issubset(prompt_names)
        assert "sysdesign" not in prompt_names

        got = await client.get_prompt("case", arguments={"topic": "Airline profitability"})
        assert len(got.messages) >= 1
        assert "Airline profitability" in got.messages[0].content.text
