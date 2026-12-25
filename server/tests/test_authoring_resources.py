"""Track W4-D TDD tests: Declarative Creation Mode (AUTHORING_PLUGIN, validators, PolicyEngine T2/T1, live hot-reload & tenant isolation)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from app.ai.harness.contracts import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine
from app.ai.harness.registry import get_harness_registry
from app.ai.harness.tools import AgentToolContext, approve_tool_invocation
from app.ai.harness.tools.generic import (
    GetResourceArgs,
    LoadSkillArgs,
    ProposeResourceChangeArgs,
    QueryResourcesArgs,
    get_resource_tool,
    load_skill_tool,
    propose_resource_change_tool,
    query_resources_tool,
)
from app.domains.config_control.audit import undo_config_audit
from app.domains.study.chat.ports import _compact_skill_index_prompt
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.models import Workspace
from app.platform.workspace.authored_store import DbDocumentStore, LocalFileStore
from fastapi import HTTPException

_VALID_SKILL_MD = """---
name: bytedance-agent
title: 字节跳动 Agent 岗拷打
description: 针对字节跳动 AI Agent 工程岗的三层拷打与评测指令
command: /bytedance-agent
tags: [agent, bytedance]
---

# /bytedance-agent
聚焦 ReAct 工具预算、RAG 幻觉兜底与并发幂等性逐层深挖。
"""

_VALID_SKILL_MD_V2 = """---
name: bytedance-agent
title: 字节跳动 Agent 岗拷打 v2
description: 升级版：加入 MCP 边界与可观测性 Span 追问
command: /bytedance-agent
tags: [agent, bytedance, mcp]
---

# /bytedance-agent (v2)
聚焦 ReAct 工具预算、MCP Elicitation 边界与 OTel Span 链路排障。
"""


def _valid_pack_manifest(pack_id: str = "bytedance-ai", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": pack_id,
        "version": "1.0.0",
        "name_zh": "字节 AI Agent 专项包",
        "name_en": "ByteDance AI Agent Pack",
        "description_zh": "面向大厂 Agent 工程面试的自定义 Pack",
        "description_en": "Custom declarative pack for AI Agent engineering interviews",
        "industry_key": "tech_ai",
        "default_practical_format": "code",
        "is_default": False,
        "tracks": [
            {
                "id": "agent_core",
                "name_zh": "Agent 编排",
                "name_en": "Agent Orchestration",
                "default_level": "senior_3_5",
            }
        ],
        "allowed_tools": [
            "describe_capabilities",
            "get_settings",
            "propose_settings_patch",
            "query_resources",
            "get_resource",
            "propose_resource_change",
            "run_workflow",
            "load_skill",
            "render_visual",
            "ui_navigate",
            "search_knowledge",
        ],
        "workflows": ["exam", "grill", "mock"],
        "pack_skills": ["agent-loop"],
        "ui_capabilities": {
            "code_ide": True,
            "repo_scan": True,
            "docker_sandbox": False,
            "sandbox": False,
            "case_exhibit": False,
            "pptx_redaction": False,
            "voice_asr": True,
            "online_podcast": True,
        },
        "project_dimensions": ["架构", "可靠性"],
        "system_prompt_zh": "围绕字节跳动 Agent 生产事故与编排机制进行追问。",
        "system_prompt_en": "Probe ByteDance AI Agent orchestration and production reliability.",
    }
    data.update(overrides)
    return data


def test_authoring_plugin_registration_and_policy_tiers() -> None:
    from app.domains.authoring import AUTHORING_PLUGIN

    reg = bootstrap_all_plugins(reset=True)
    plugin_ids = {p.id for p in reg.list_plugins()}
    assert "authoring" in plugin_ids
    assert len(plugin_ids) == 10
    assert AUTHORING_PLUGIN.id == "authoring"

    engine = PolicyEngine()
    rt_normal = RuntimeCapabilities(session_write_mode="normal")
    rt_readonly = RuntimeCapabilities(session_write_mode="readonly")
    p_web = PolicyPrincipal(channel="web", is_demo=False)
    p_demo = PolicyPrincipal(channel="web", is_demo=True)
    p_mcp = PolicyPrincipal(channel="mcp", is_demo=False)

    for kind in ("skill", "pack", "profile_doc"):
        res_kind = reg.resources.get(kind)
        assert res_kind is not None, f"Missing resource kind: {kind}"
        assert set(res_kind.ops.keys()) >= {"create", "update"}
        for op_name in ("create", "update"):
            op_spec = res_kind.ops[op_name]
            assert op_spec.undo is not None

            dec_web = engine.decide(p_web, rt_normal, None, (res_kind, op_spec))
            assert dec_web.kind == "hitl"
            assert dec_web.risk_tier == "T2"
            assert dec_web.can_approve is True
            assert dec_web.approval_channel == "web"
            assert dec_web.undo_supported is True

            dec_demo = engine.decide(p_demo, rt_normal, None, (res_kind, op_spec))
            assert dec_demo.kind == "deny"
            assert dec_demo.reason_code == "DEMO_READ_ONLY"

            dec_ro = engine.decide(p_web, rt_readonly, None, (res_kind, op_spec))
            assert dec_ro.kind == "deny"
            assert dec_ro.reason_code == "SESSION_READONLY"

            dec_mcp = engine.decide(p_mcp, rt_normal, None, (res_kind, op_spec))
            assert dec_mcp.kind == "hitl"
            assert dec_mcp.can_approve is False
            assert dec_mcp.approval_channel == "web"

            dec_undo = engine.decide(p_web, rt_normal, None, (res_kind, op_spec), op_risk="T1")
            assert dec_undo.kind == "allow"
            assert dec_undo.risk_tier == "T1"
            assert dec_undo.undo_supported is True


@pytest.mark.asyncio
async def test_authoring_validators_reject_executables_traversal_secrets_and_bad_schemas(
    db_session, test_workspace
) -> None:
    from app.domains.authoring import AuthoringValidationError
    from app.domains.authoring.validators import (
        validate_declarative_path,
        validate_pack_payload,
        validate_profile_doc_payload,
        validate_skill_markdown,
    )

    bootstrap_all_plugins(reset=True)
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web", is_owner=False)

    # 1. Direct validator checks: executable extensions, traversal, secrets, YAML frontmatter, PackManifest
    for bad_path in ("skills/evil.py", "run.sh", "hook.js", "helper.ts", "bin/app.exe", "run.ps1"):
        with pytest.raises(AuthoringValidationError) as exc_ext:
            validate_declarative_path(bad_path)
        err = exc_ext.value.to_error_dict()
        assert err["ok"] is False
        assert err["error_code"] == "EXECUTABLE_EXTENSION_REJECTED"
        assert err["expected_schema"] is not None
        assert len(err["suggestions"]) >= 1

    for bad_trav in ("../secret.md", "skills/../../etc.md", "/etc/passwd", "C:\\evil.md", "a\\b.md", ".env", "bad\x00.md"):
        with pytest.raises(AuthoringValidationError) as exc_path:
            validate_declarative_path(bad_trav)
        assert exc_path.value.error_code in ("INVALID_AUTHORED_PATH", "UNSUPPORTED_FILE_EXTENSION")

    with pytest.raises(AuthoringValidationError) as exc_sec:
        validate_profile_doc_payload(
            file_path="agent.md",
            content="OPENAI_KEY=sk-proj-TestSecretKey1234567890abcdef",
        )
    assert exc_sec.value.error_code == "RAW_SECRET_REJECTED"
    assert "sk-proj-" not in json.dumps(exc_sec.value.to_error_dict())

    for bad_md in (
        "# No frontmatter at all\nBody text",
        "---\nname: [broken yaml\n---\n\nBody",
        "---\ndescription: missing name\n---\n\nBody",
        "---\nname: valid-name\n---\n\nBody missing description",
        "---\nname: bad name!\ndescription: ok\n---\n\nBody",
        "---\nname: valid-name\ndescription: ok\n---\n\n   ",
    ):
        with pytest.raises(AuthoringValidationError) as exc_fm:
            validate_skill_markdown(bad_md)
        fm_err = exc_fm.value.to_error_dict()
        assert fm_err["ok"] is False
        assert fm_err["error_code"] == "INVALID_SKILL_FRONTMATTER"
        assert fm_err["expected_schema"] is not None
        assert len(fm_err["suggestions"]) >= 1

    with pytest.raises(AuthoringValidationError) as exc_pack:
        validate_pack_payload(pack_id="bad-pack", content="{not-json")
    assert exc_pack.value.error_code == "INVALID_PACK_MANIFEST"

    with pytest.raises(AuthoringValidationError) as exc_pack_tool:
        validate_pack_payload(
            pack_id="bad-pack",
            manifest=_valid_pack_manifest("bad-pack", allowed_tools=["exec_shell"]),
        )
    assert exc_pack_tool.value.error_code == "INVALID_PACK_MANIFEST"

    # 2. End-to-end tool calls via propose_resource_change_tool return structured self-correction payload
    bad_tool_calls = [
        ProposeResourceChangeArgs(
            kind="skill",
            op="create",
            params={"name": "hack", "file_path": "skills/hack.py", "content": _VALID_SKILL_MD},
        ),
        ProposeResourceChangeArgs(
            kind="skill",
            op="create",
            params={"name": "bytedance-agent", "file_path": "../bytedance-agent.md", "content": _VALID_SKILL_MD},
        ),
        ProposeResourceChangeArgs(
            kind="skill",
            op="create",
            params={"name": "bytedance-agent", "content": "# Missing frontmatter\nJust body"},
        ),
        ProposeResourceChangeArgs(
            kind="skill",
            op="create",
            params={
                "name": "bytedance-agent",
                "content": "---\nname: bytedance-agent\ndescription: leak\n---\n\nkey=sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz1234",
            },
        ),
        ProposeResourceChangeArgs(
            kind="pack",
            op="create",
            params={
                "pack_id": "bad-pack",
                "manifest": _valid_pack_manifest("bad-pack", allowed_tools=["exec_shell"], pack_skills=[]),
            },
        ),
        ProposeResourceChangeArgs(
            kind="pack",
            op="create",
            params={
                "pack_id": "exec-pack",
                "manifest": _valid_pack_manifest("exec-pack", pack_skills=[]),
                "files": {"evil.sh": "rm -rf /"},
            },
        ),
        ProposeResourceChangeArgs(
            kind="profile_doc",
            op="create",
            params={"file_path": "scripts/run.ts", "content": "console.log(1)"},
        ),
        ProposeResourceChangeArgs(
            kind="profile_doc",
            op="create",
            params={"file_path": "../../etc/passwd", "content": "x"},
        ),
        ProposeResourceChangeArgs(
            kind="profile_doc",
            op="create",
            params={"file_path": "agent.md", "content": "-----BEGIN RSA PRIVATE KEY-----\nabc"},
        ),
    ]
    for call_args in bad_tool_calls:
        res = await propose_resource_change_tool(db_session, ctx, call_args)
        assert res["ok"] is False, f"Expected failure for {call_args}"
        assert res["status"] == "error"
        assert isinstance(res["error_code"], str) and res["error_code"]
        assert isinstance(res["message"], str) and res["message"]
        assert "expected_schema" in res
        assert isinstance(res["suggestions"], list) and len(res["suggestions"]) >= 1
        assert "sk-proj-" not in json.dumps(res)


@pytest.mark.asyncio
async def test_skill_hitl_approve_cloud_db_hot_reload_isolation_and_undo(
    db_session, test_workspace, monkeypatch
) -> None:
    from app.domains.authoring import get_workspace_skill_registry

    monkeypatch.delenv("DEPLOYMENT_PROFILE", raising=False)
    bootstrap_all_plugins(reset=True)

    ws1 = test_workspace
    ws2 = Workspace(
        slug=f"tenant-b-{uuid4().hex[:8]}",
        name="Tenant B Workspace",
        target_role="Backend Engineer",
        target_level="senior_3_5",
        industry_key="tech_ai",
        pack_id="ai-engineering",
    )
    db_session.add(ws2)
    await db_session.flush()

    ctx_ws1 = AgentToolContext(workspace_id=ws1.id, channel="web", pack_id="ai-engineering")
    ctx_ws2 = AgentToolContext(workspace_id=ws2.id, channel="web", pack_id="ai-engineering")

    # 1. Propose creating a new skill (T2 pending_approval; not yet live!)
    prop = await propose_resource_change_tool(
        db_session,
        ctx_ws1,
        ProposeResourceChangeArgs(
            kind="skill",
            op="create",
            params={"name": "bytedance-agent", "content": _VALID_SKILL_MD},
        ),
    )
    assert prop["ok"] is True
    assert prop["status"] == "pending_approval"
    block = prop["_ui_proposal_block"]
    assert block["risk_tier"] == "T2"
    assert block["file_path"] == "skills/bytedance-agent.md"
    assert block["file_diff"]["file_path"] == "skills/bytedance-agent.md"
    assert block["file_diff"]["before"] is None
    assert "ReAct 工具预算" in block["file_diff"]["after"]
    inv_id = prop["invocation_id"]
    await db_session.commit()

    # Before approval, skill is NOT persisted or discoverable
    assert await DbDocumentStore(db_session).get(ws1.id, "skills/bytedance-agent.md") is None
    pre_load = await load_skill_tool(db_session, ctx_ws1, LoadSkillArgs(name="bytedance-agent"))
    assert pre_load["ok"] is False and pre_load["error_code"] == "UNKNOWN_SKILL"

    # Non-web channel cannot approve
    with pytest.raises(HTTPException) as exc_mcp:
        await approve_tool_invocation(db_session, ws1.id, inv_id, channel="mcp")
    assert exc_mcp.value.status_code == 403

    # 2. Approve on web -> persists in DbDocumentStore, returns diff metadata, hot-reloads ws1 ONLY
    approved = await approve_tool_invocation(db_session, ws1.id, inv_id, channel="web")
    assert approved["status"] == "EXECUTED"
    assert approved["file_path"] == "skills/bytedance-agent.md"
    assert approved["file_diff"]["before"] is None
    assert "ReAct 工具预算" in approved["file_diff"]["after"]
    assert approved["result"]["audit_id"] is not None
    create_audit_id = int(approved["result"]["audit_id"])

    stored = await DbDocumentStore(db_session).get(ws1.id, "skills/bytedance-agent.md")
    assert stored is not None and stored.version == 1
    assert await DbDocumentStore(db_session).get(ws2.id, "skills/bytedance-agent.md") is None

    # Live hot-reload for ws1 ONLY
    loaded_ws1 = await load_skill_tool(db_session, ctx_ws1, LoadSkillArgs(name="/bytedance-agent"))
    assert loaded_ws1["ok"] is True
    assert loaded_ws1["name"] == "bytedance-agent"
    assert "ReAct 工具预算" in loaded_ws1["content"]
    assert get_workspace_skill_registry(ws1.id).get("bytedance-agent") is not None
    assert "/bytedance-agent" in _compact_skill_index_prompt("zh-CN", pack_id="ai-engineering", workspace_id=ws1.id)

    # Zero cross-tenant leakage into ws2 or global SkillIndexRegistry
    assert get_harness_registry().skills.get("bytedance-agent") is None
    assert get_workspace_skill_registry(ws2.id).get("bytedance-agent") is None
    loaded_ws2 = await load_skill_tool(db_session, ctx_ws2, LoadSkillArgs(name="bytedance-agent"))
    assert loaded_ws2["ok"] is False and loaded_ws2["error_code"] == "UNKNOWN_SKILL"
    assert "/bytedance-agent" not in _compact_skill_index_prompt("zh-CN", pack_id="ai-engineering", workspace_id=ws2.id)

    # Query/get resource scoped to ws1 only
    q_ws1 = await query_resources_tool(db_session, ctx_ws1, QueryResourcesArgs(kind="skill"))
    q_ws2 = await query_resources_tool(db_session, ctx_ws2, QueryResourcesArgs(kind="skill"))
    assert any(it["name"] == "bytedance-agent" for it in q_ws1["items"])
    assert not any(it["name"] == "bytedance-agent" for it in q_ws2["items"])
    g_ws1 = await get_resource_tool(db_session, ctx_ws1, GetResourceArgs(kind="skill", id="bytedance-agent"))
    assert g_ws1["ok"] is True and g_ws1["item"]["version"] == 1

    # Duplicate create returns structured error suggesting update
    dup = await propose_resource_change_tool(
        db_session,
        ctx_ws1,
        ProposeResourceChangeArgs(kind="skill", op="create", params={"name": "bytedance-agent", "content": _VALID_SKILL_MD_V2}),
    )
    assert dup["ok"] is False and dup["error_code"] == "AUTHORED_DOC_ALREADY_EXISTS"

    # 3. Update skill -> before/after diff preview -> approve -> undo reverts to v1 -> undo create deletes
    upd_prop = await propose_resource_change_tool(
        db_session,
        ctx_ws1,
        ProposeResourceChangeArgs(
            kind="skill",
            op="update",
            params={"name": "bytedance-agent", "content": _VALID_SKILL_MD_V2},
        ),
    )
    assert upd_prop["ok"] is True
    upd_block = upd_prop["_ui_proposal_block"]
    assert "ReAct 工具预算" in upd_block["file_diff"]["before"]
    assert "MCP Elicitation" in upd_block["file_diff"]["after"]
    await db_session.commit()

    upd_approved = await approve_tool_invocation(db_session, ws1.id, upd_prop["invocation_id"], channel="web")
    assert upd_approved["status"] == "EXECUTED"
    assert "ReAct 工具预算" in upd_approved["result"]["file_diff"]["before"]
    assert "MCP Elicitation" in upd_approved["result"]["file_diff"]["after"]
    update_audit_id = int(upd_approved["result"]["audit_id"])

    loaded_v2 = await load_skill_tool(db_session, ctx_ws1, LoadSkillArgs(name="bytedance-agent"))
    assert "MCP Elicitation" in loaded_v2["content"]

    # Undo update -> reverts AuthoredStore & live overlay back to v1
    undo_upd = await undo_config_audit(db_session, ws1, update_audit_id)
    assert undo_upd["ok"] is True
    loaded_reverted = await load_skill_tool(db_session, ctx_ws1, LoadSkillArgs(name="bytedance-agent"))
    assert "ReAct 工具预算" in loaded_reverted["content"]
    assert "MCP Elicitation" not in loaded_reverted["content"]

    # Undo create -> deletes AuthoredStore doc & removes from live overlay
    undo_cre = await undo_config_audit(db_session, ws1, create_audit_id)
    assert undo_cre["ok"] is True
    assert await DbDocumentStore(db_session).get(ws1.id, "skills/bytedance-agent.md") is None
    assert get_workspace_skill_registry(ws1.id).get("bytedance-agent") is None
    after_undo_load = await load_skill_tool(db_session, ctx_ws1, LoadSkillArgs(name="bytedance-agent"))
    assert after_undo_load["ok"] is False and after_undo_load["error_code"] == "UNKNOWN_SKILL"


@pytest.mark.asyncio
async def test_pack_and_profile_doc_hitl_hot_reload_isolation_and_undo(
    db_session, test_workspace, monkeypatch
) -> None:
    from app.domains.authoring import get_workspace_pack_registry

    monkeypatch.delenv("DEPLOYMENT_PROFILE", raising=False)
    bootstrap_all_plugins(reset=True)

    ws1 = test_workspace
    ws2 = Workspace(
        slug=f"tenant-c-{uuid4().hex[:8]}",
        name="Tenant C Workspace",
        target_role="Product Consultant",
        target_level="senior_3_5",
        industry_key="tech_ai",
        pack_id="ai-engineering",
    )
    db_session.add(ws2)
    await db_session.flush()

    ctx_ws1 = AgentToolContext(workspace_id=ws1.id, channel="web", pack_id="bytedance-ai")
    ctx_ws2 = AgentToolContext(workspace_id=ws2.id, channel="web", pack_id="bytedance-ai")

    pack_skill_md = "---\nname: agent-loop\ntitle: /agent-loop\ndescription: Agent Loop 深度追问\ncommand: /agent-loop\n---\n\n# /agent-loop\nProbe step budgets & tool schemas.\n"
    pack_prop = await propose_resource_change_tool(
        db_session,
        ctx_ws1,
        ProposeResourceChangeArgs(
            kind="pack",
            op="create",
            params={
                "pack_id": "bytedance-ai",
                "manifest": _valid_pack_manifest("bytedance-ai"),
                "files": {"skills/agent-loop.md": pack_skill_md},
            },
        ),
    )
    assert pack_prop["ok"] is True and pack_prop["status"] == "pending_approval"
    assert pack_prop["_ui_proposal_block"]["file_path"] == "packs/bytedance-ai/pack.json"
    await db_session.commit()

    with pytest.raises(HTTPException) as frozen_pack:
        await approve_tool_invocation(db_session, ws1.id, pack_prop["invocation_id"], channel="web")
    assert frozen_pack.value.detail["code"] == "FEATURE_FROZEN"
    assert await DbDocumentStore(db_session).get(ws1.id, "packs/bytedance-ai/pack.json") is None
    # Seed a pre-D1A authored bundle to keep real historical loader/isolation/undo coverage.
    from app.domains.authoring.plugin import _write_pack_op, undo_pack_op
    legacy_pack = await _write_pack_op(db_session, ctx_ws1, {"pack_id": "bytedance-ai", "manifest": _valid_pack_manifest("bytedance-ai"), "files": {"skills/agent-loop.md": pack_skill_md}}, op_name="create")

    # Live PackRegistry overlay for ws1 ONLY
    ws1_pack = get_workspace_pack_registry(ws1.id).get("bytedance-ai")
    assert ws1_pack is not None and ws1_pack.id == "bytedance-ai"
    assert get_workspace_pack_registry(ws2.id).get("bytedance-ai") is None
    assert get_harness_registry().packs.get("bytedance-ai") is None

    # Pack skill immediately discoverable in load_skill & prompt_composer for ws1 ONLY
    sk1 = await load_skill_tool(db_session, ctx_ws1, LoadSkillArgs(name="agent-loop"))
    assert sk1["ok"] is True and "Probe step budgets" in sk1["content"]
    sk2 = await load_skill_tool(db_session, ctx_ws2, LoadSkillArgs(name="agent-loop"))
    assert sk2["ok"] is False and sk2["error_code"] == "UNKNOWN_SKILL"
    assert "/agent-loop" in _compact_skill_index_prompt("zh-CN", pack_id="bytedance-ai", workspace_id=ws1.id)
    assert "/agent-loop" not in _compact_skill_index_prompt("zh-CN", pack_id="bytedance-ai", workspace_id=ws2.id)

    # Undo pack creation cleans both AuthoredStore & PackRegistry overlay
    await undo_pack_op(db_session, ctx_ws1, legacy_pack["before"])
    assert await DbDocumentStore(db_session).get(ws1.id, "packs/bytedance-ai/pack.json") is None
    assert get_workspace_pack_registry(ws1.id).get("bytedance-ai") is None
    assert (await load_skill_tool(db_session, ctx_ws1, LoadSkillArgs(name="agent-loop")))["ok"] is False

    # Profile doc (`agent.md`) create -> update -> undo
    doc_prop = await propose_resource_change_tool(
        db_session,
        ctx_ws1,
        ProposeResourceChangeArgs(
            kind="profile_doc",
            op="create",
            params={"file_path": "agent.md", "content": "Always ask for p99 latency and rollback SLA."},
        ),
    )
    assert doc_prop["ok"] is True
    await db_session.commit()
    doc_approved = await approve_tool_invocation(db_session, ws1.id, doc_prop["invocation_id"], channel="web")
    doc_create_audit = int(doc_approved["result"]["audit_id"])
    assert (await DbDocumentStore(db_session).get(ws1.id, "agent.md")).content == "Always ask for p99 latency and rollback SLA."
    assert await DbDocumentStore(db_session).get(ws2.id, "agent.md") is None

    doc_upd = await propose_resource_change_tool(
        db_session,
        ctx_ws1,
        ProposeResourceChangeArgs(
            kind="profile_doc",
            op="update",
            params={"file_path": "agent.md", "content": "Ask for p99 latency, rollback SLA, and cost per 1k tokens."},
        ),
    )
    assert doc_upd["ok"] is True
    assert doc_upd["_ui_proposal_block"]["file_diff"]["before"] == "Always ask for p99 latency and rollback SLA."
    await db_session.commit()
    doc_upd_approved = await approve_tool_invocation(db_session, ws1.id, doc_upd["invocation_id"], channel="web")
    doc_upd_audit = int(doc_upd_approved["result"]["audit_id"])

    await undo_config_audit(db_session, ws1, doc_upd_audit)
    assert (await DbDocumentStore(db_session).get(ws1.id, "agent.md")).content == "Always ask for p99 latency and rollback SLA."
    await undo_config_audit(db_session, ws1, doc_create_audit)
    assert await DbDocumentStore(db_session).get(ws1.id, "agent.md") is None


@pytest.mark.asyncio
async def test_authoring_self_hosted_local_file_store_and_cold_reload(
    db_session, test_workspace, tmp_path: Path, monkeypatch
) -> None:
    from app.domains.authoring.plugin import clear_authoring_overlays

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    monkeypatch.chdir(tmp_path)
    bootstrap_all_plugins(reset=True)

    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")
    prop = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="skill",
            op="create",
            params={"name": "bytedance-agent", "content": _VALID_SKILL_MD},
        ),
    )
    assert prop["ok"] is True
    await db_session.commit()

    approved = await approve_tool_invocation(db_session, test_workspace.id, prop["invocation_id"], channel="web")
    assert approved["status"] == "EXECUTED"
    audit_id = int(approved["result"]["audit_id"])

    local_file = tmp_path / "data" / "authored" / f"ws-{test_workspace.id}" / "profile" / "skills" / "bytedance-agent.md"
    assert local_file.is_file()
    assert "ReAct 工具预算" in local_file.read_text(encoding="utf-8")

    # Simulate cold worker process: clear in-memory overlay and verify load_skill hydrates from LocalFileStore
    clear_authoring_overlays()
    cold_loaded = await load_skill_tool(db_session, ctx, LoadSkillArgs(name="bytedance-agent"))
    assert cold_loaded["ok"] is True
    assert "ReAct 工具预算" in cold_loaded["content"]

    # Undo deletes the physical file from LocalFileStore
    local_store = LocalFileStore(tmp_path / "data" / "authored")
    assert await local_store.get(test_workspace.id, "skills/bytedance-agent.md") is not None
    await undo_config_audit(db_session, test_workspace, audit_id)
    assert not local_file.exists()
    assert await local_store.get(test_workspace.id, "skills/bytedance-agent.md") is None


@pytest.mark.asyncio
async def test_custom_authored_pack_hydrates_on_turn_load_and_http_gates_enforce_cookie_web_hitl(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    import json as _json
    from datetime import datetime, timedelta, timezone

    from app.ai.harness.context import fit_candidate_with_tools, new_fit_meta
    from app.domains.authoring.plugin import clear_authoring_overlays, resolve_workspace_authored_pack_contract
    from app.domains.study.chat import ports as chat_ports
    from app.domains.study.chat import turn_loader
    from app.main import app
    from app.models import LocalCredential, StudyMessage, StudySession
    from app.models.auth import AuthSession
    from app.platform.auth.security import SESSION_COOKIE_PLAIN, auth_digest
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    bootstrap_all_plugins(reset=True)
    ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=True, channel="web")
    pack_manifest = _valid_pack_manifest(
        "custom-consulting-lab",
        industry_key="general",
        allowed_tools=["describe_capabilities", "load_skill", "query_resources", "get_resource"],
        pack_skills=[],
        system_prompt_zh="CUSTOM_LAB_SYS_PROMPT_MARKER",
        system_prompt_en="CUSTOM_LAB_SYS_PROMPT_MARKER_EN",
        ui_capabilities={
            "code_ide": False,
            "repo_scan": False,
            "docker_sandbox": False,
            "sandbox": False,
            "case_exhibit": True,
            "pptx_redaction": False,
            "voice_asr": True,
            "online_podcast": True,
        },
    )
    pack_json = _json.dumps(pack_manifest, ensure_ascii=False)
    prop = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(kind="pack", op="create", params={"pack_id": "custom-consulting-lab", "manifest": pack_manifest}),
    )
    assert prop["ok"] is True, prop
    inv_id = int(prop["invocation_id"])
    await db_session.commit()

    # Create a second pending proposal to test HTTP channel spoofing vs cookie Web session
    prop_http = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="skill",
            op="create",
            params={"name": "http-gated-skill", "content": _VALID_SKILL_MD.replace("bytedance-agent", "http-gated-skill")},
        ),
    )
    assert prop_http["ok"] is True
    http_inv_id = int(prop_http["invocation_id"])
    await db_session.commit()

    # Non-cookie API token with spoofed channel="web" MUST fail with 403!
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Api-Token": enrolled_default_owner, "X-Workspace": test_workspace.slug},
    ) as api_client:
        for spoof_hdr, spoof_body in (
            ({"X-InterviewBuddy-Channel": "web"}, {"channel": "web"}),
            ({"X-InterviewBuddy-Channel": "WEB"}, {}),
            ({}, {"channel": "Web"}),
        ):
            spoof_resp = await api_client.post(
                f"/api/v1/tool-invocations/{inv_id}/approve",
                headers=spoof_hdr,
                json=spoof_body,
            )
            assert spoof_resp.status_code == 403, spoof_resp.text

        # Direct PUT to governed skills/* / packs/* MUST return 403 and agent.md/docs/* MUST NOT commit before Web approval!
        for forbidden_path, body_text in (
            ("skills/hijack.md", _VALID_SKILL_MD),
            ("packs/custom-consulting-lab/pack.json", pack_json),
        ):
            r_put = await api_client.put(f"/api/v1/authored/{forbidden_path}", json={"content": body_text, "base_version": 0})
            assert r_put.status_code == 403, f"expected 403 for {forbidden_path}, got {r_put.status_code}"
        r_doc_put = await api_client.put("/api/v1/authored/agent.md", json={"content": "# Pending Only", "base_version": 0})
        assert r_doc_put.status_code == 202 and r_doc_put.json()["status"] == "pending_approval"
        assert (await api_client.get("/api/v1/authored/agent.md")).status_code == 404

    # Real Web cookie session approves pack creation cleanly
    import hashlib

    raw_sess_tok = "web_cookie_e2e_test_token_wave4_safe_12345"
    owner_hash = hashlib.sha256(enrolled_default_owner.encode()).hexdigest()
    cred = await db_session.scalar(
        select(LocalCredential).where(LocalCredential.token_hash == owner_hash).limit(1)
    )
    assert cred is not None
    sess_row = AuthSession(
        token_hash=auth_digest("session", raw_sess_tok),
        account_id=None,
        workspace_slug=test_workspace.slug,
        workspace_id=test_workspace.id,
        is_owner=True,
        auth_method="pat",
        credential_id=cred.id,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db_session.add(sess_row)
    await db_session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Origin": "http://test", "X-Workspace": test_workspace.slug},
        cookies={SESSION_COOKIE_PLAIN: raw_sess_tok},
    ) as web_client:
        r_ok = await web_client.post(f"/api/v1/tool-invocations/{inv_id}/approve", json={})
        assert r_ok.status_code == 409, r_ok.text
        assert r_ok.json()["detail"]["code"] == "FEATURE_FROZEN"
        assert await DbDocumentStore(db_session).get(test_workspace.id, "packs/custom-consulting-lab/pack.json") is None
        r_http_ok = await web_client.post(f"/api/v1/tool-invocations/{http_inv_id}/approve", json={})
        assert r_http_ok.status_code == 200, r_http_ok.text

    # Pre-D1A fixture only: preserve cold historical bundle hydration and prompt filtering.
    from app.domains.authoring.plugin import _write_pack_op
    await _write_pack_op(db_session, ctx, {"pack_id": "custom-consulting-lab", "manifest": pack_manifest}, op_name="create")

    # Activate custom pack on workspace whose legacy industry_key is "general" (ai-engineering alias)
    test_workspace.pack_id = "custom-consulting-lab"
    test_workspace.industry_key = "general"
    study_sess = StudySession(workspace_id=test_workspace.id, title="Custom Pack Turn", context={"topic": "Custom Pack Turn"})
    db_session.add(study_sess)
    await db_session.flush()
    msg_u = StudyMessage(session_id=study_sess.id, request_id="r-custom-pack", role="user", action="explain", content="Hi", status="completed")
    msg_a = StudyMessage(
        session_id=study_sess.id,
        request_id="r-custom-pack",
        role="assistant",
        action="explain",
        content="",
        status="generating",
        attempt=1,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    db_session.add_all([msg_u, msg_a])
    await db_session.commit()

    # Clear overlays to simulate cold process start -> turn_loader MUST hydrate and prefer custom pack over industry fallback
    clear_authoring_overlays()
    loaded_turn = await turn_loader._load_turn(db_session, msg_a.id, 1, {}, {})
    assert loaded_turn is not None
    assert loaded_turn["pack_id"] == "custom-consulting-lab"
    assert loaded_turn["pack_contract"] is not None
    assert loaded_turn["pack_contract"].id == "custom-consulting-lab"
    assert resolve_workspace_authored_pack_contract(test_workspace.id, "custom-consulting-lab") is not None

    # Also verify standalone prompt_composer & tool_fit resolve custom pack cleanly when pack_contract isn't pre-populated
    from types import SimpleNamespace
    turn_copy = dict(loaded_turn)
    turn_copy.pop("pack_contract", None)
    turn_copy["workspace_id"] = test_workspace.id
    trace_out: dict[str, Any] = {}
    chat_ports._compose_request(turn_copy, trace_out, "zh-CN")
    assert "CUSTOM_LAB_SYS_PROMPT_MARKER" in str(turn_copy["instruction"])
    _, _, fitted_tools = fit_candidate_with_tools(
        SimpleNamespace(config={"provider": "deepseek", "model": "deepseek-chat"}, context=32000, output_tokens=2048),
        turn_copy["instruction"],
        2048,
        turn=turn_copy,
        request_data=turn_copy["request_data"],
        question=turn_copy["question"],
        coach=turn_copy["coach"],
        artifact=turn_copy["artifact"],
        proactive_diagram=bool(turn_copy.get("proactive_diagram")),
        text_only_request=False,
        language="zh-CN",
        use_tools=True,
        fit_meta=new_fit_meta(),
        resolve_authored_pack_fn=resolve_workspace_authored_pack_contract,
    )
    fitted_names = {t["function"]["name"] for t in (fitted_tools or [])}
    assert "describe_capabilities" in fitted_names and "run_readonly_command" not in fitted_names
