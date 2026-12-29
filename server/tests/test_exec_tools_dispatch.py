"""Tests for generic local exec tools (`run_readonly_command`, `sandbox_run`), PolicyEngine gating, and ToolsetComposer."""
from __future__ import annotations

import subprocess
from typing import Any

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.ai.harness.contracts import (
    PackContract,
    RuntimeCapabilities,
)
from app.ai.harness.tools import AgentToolContext, approve_tool_invocation
from app.ai.harness.tools.toolset import EXEC_TOOL_ORDER, MAX_TOOLS_PER_SESSION, ToolsetComposer
from app.models import StudySession


def test_toolset_composer_gates_exec_tools_by_paired_docker_and_pack(self_hosted_source_runtime) -> None:
    composer = ToolsetComposer()
    assert EXEC_TOOL_ORDER == ("run_readonly_command", "sandbox_run")
    assert MAX_TOOLS_PER_SESSION == 19

    # Unpaired code-capable session -> run_readonly_command included (Decision #3 constant toolset), sandbox_run excluded
    rt_unpaired = RuntimeCapabilities(
        web_search_enabled=True,
        paired_devices=(),
        device_capabilities=frozenset({"docker"}),
    )
    unpaired_names = [t["function"]["name"] for t in composer.compose(rt_unpaired)]
    assert "run_readonly_command" in unpaired_names
    assert "sandbox_run" not in unpaired_names

    # Paired without docker -> run_readonly_command only
    rt_paired = RuntimeCapabilities(
        web_search_enabled=False,
        paired_devices=("mbp-1",),
        device_capabilities=frozenset(),
    )
    paired_names = [t["function"]["name"] for t in composer.compose(rt_paired)]
    assert "run_readonly_command" in paired_names
    assert "sandbox_run" not in paired_names
    assert len(paired_names) == 17

    # Paired + docker + web_search -> exact 19 tools (== MAX_TOOLS_PER_SESSION)
    rt_full = RuntimeCapabilities(
        web_search_enabled=True,
        paired_devices=("mbp-1",),
        device_capabilities=frozenset({"docker"}),
    )
    full_tools = composer.compose(rt_full)
    full_names = [t["function"]["name"] for t in full_tools]
    assert len(full_tools) == 19
    assert "run_readonly_command" in full_names
    assert "sandbox_run" in full_names

    # Pack gating: missing repo_scan excludes exec tools; ui_capabilities={'sandbox': False} excludes sandbox_run
    consulting_pack = PackContract(id="consulting", capabilities=frozenset())
    consulting_names = [t["function"]["name"] for t in composer.compose(rt_full, pack=consulting_pack)]
    assert "run_readonly_command" not in consulting_names
    assert "sandbox_run" not in consulting_names

    no_sandbox_pack = PackContract(
        id="ai-lite",
        capabilities=frozenset({"repo_scan"}),
        ui_capabilities={"sandbox": False},
    )
    no_sbx_names = [t["function"]["name"] for t in composer.compose(rt_full, pack=no_sandbox_pack)]
    assert "run_readonly_command" in no_sbx_names
    assert "sandbox_run" not in no_sbx_names


def test_exec_tool_schemas_are_strict_and_network_false() -> None:
    from app.ai.harness.tools.generic.exec_tools import (
        RUN_READONLY_COMMAND_SPEC,
        SANDBOX_RUN_SPEC,
        RunReadonlyCommandArgs,
        SandboxRunArgs,
    )

    ro_schema = RUN_READONLY_COMMAND_SPEC.to_openai_schema()
    sbx_schema = SANDBOX_RUN_SPEC.to_openai_schema()
    assert ro_schema["function"]["parameters"]["additionalProperties"] is False
    assert sbx_schema["function"]["parameters"]["additionalProperties"] is False
    assert RUN_READONLY_COMMAND_SPEC.side_effect_level == "READ_ONLY"
    assert SANDBOX_RUN_SPEC.side_effect_level == "PROPOSAL_WRITE"

    with pytest.raises(ValidationError):
        RunReadonlyCommandArgs(repo="myrepo", argv=[])
    with pytest.raises(ValidationError):
        SandboxRunArgs(code="print(1)", network=True)  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_run_readonly_command_dispatch_device_checks_and_defensive_argv(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ai.harness.tools.generic.exec_tools import (
        RunReadonlyCommandArgs,
        run_readonly_command_tool,
    )
    from app.domains.devices.ws_hub import get_edge_ws_hub

    def _forbid_subproc(*_a, **_kw):
        raise AssertionError("Server MUST NEVER execute local commands")

    monkeypatch.setattr(subprocess, "run", _forbid_subproc)
    hub = get_edge_ws_hub()
    hub.clear()

    # 1. Unpaired device -> DEVICE_REQUIRED
    ctx_unpaired = AgentToolContext(workspace_id=test_workspace.id, paired_devices=())
    res_unpaired = await run_readonly_command_tool(
        db_session,
        ctx_unpaired,
        RunReadonlyCommandArgs(repo="agent-interview", argv=["git", "log", "-n", "3"]),
    )
    assert res_unpaired["ok"] is False
    assert res_unpaired["error_code"] == "DEVICE_REQUIRED"
    assert res_unpaired["ui_navigate"] == "/settings?tab=devices"

    # 2. Paired but no live WSS -> fail-closed DEVICE_OFFLINE (no fake queued ok=True!)
    ctx_offline = AgentToolContext(
        workspace_id=test_workspace.id,
        paired_devices=("mbp-1",),
        online_devices=(),
    )
    res_offline = await run_readonly_command_tool(
        db_session,
        ctx_offline,
        RunReadonlyCommandArgs(repo="agent-interview", argv=["git", "log", "-n", "3"]),
    )
    assert res_offline["ok"] is False
    assert res_offline["error_code"] == "DEVICE_OFFLINE"
    assert res_offline["ui_navigate"] == "/settings?tab=devices"

    # 3. Online live WSS paired device -> dangerous argv rejected defensively on server
    ctx_online = AgentToolContext(
        workspace_id=test_workspace.id,
        paired_devices=("42",),
        online_devices=("42",),
        device_capabilities=frozenset({"readonly_exec"}),
    )
    for bad_argv in (
        ["git", "-c", "core.fsmonitor=id", "log"],
        ["git", "diff", "--output=/tmp/x"],
        ["git", "push", "origin", "main"],
        ["rg", "foo;id"],
        ["rg", "secret", "../outside.py"],
        ["rg", "root", "/etc/passwd"],
    ):
        bad_res = await run_readonly_command_tool(
            db_session,
            ctx_online,
            RunReadonlyCommandArgs(repo="agent-interview", argv=bad_argv),
        )
        assert bad_res["ok"] is False
        assert bad_res["error_code"] == "DISALLOWED_READONLY_COMMAND"

    # 4. Online live WSS device + valid argv -> synchronous WSS execution returns real stdout (zero server exec)
    rpc_frames: list[dict[str, Any]] = []

    async def _send_json(frame: dict[str, Any]) -> None:
        rpc_frames.append(frame)
        if frame.get("type") == "rpc_request":
            hub.handle_rpc_frame(
                42,
                {
                    "type": "rpc_result",
                    "request_id": frame["request_id"],
                    "result": {
                        "ok": True,
                        "repo": frame["params"]["repo"],
                        "exit_code": 0,
                        "stdout": "abc1234 feat: edge wss sync exec\n",
                        "stderr": "",
                    },
                },
            )

    async def _close_ws(_code: int, _reason: str) -> None:
        return None

    try:
        conn = await hub.register_connection(
            device_id=42,
            workspace_id=test_workspace.id,
            account_id=None,
            device_name="mbp-42",
            send_json=_send_json,
            close_ws=_close_ws,
        )
        await hub.handle_hello(
            42,
            {
                "protocol_version": 2,
                "policy_mode": "workspace",
                "authorized_roots": ["/tmp/agent-interview"],
                "rpc_methods": ["run_readonly_command", "sandbox_run", "list_tree"],
                "capabilities": ["source_disclosure_v1"],
            },
        )
        ok_res = await run_readonly_command_tool(
            db_session,
            ctx_online,
            RunReadonlyCommandArgs(repo="agent-interview", argv=["git", "log", "-n", "5", "--oneline"]),
        )
        assert ok_res["ok"] is True
        assert ok_res["transport"] == "wss"
        assert ok_res["server_exec"] is False
        assert ok_res["device_id"] == 42
        assert ok_res["exit_code"] == 0
        assert "edge wss sync exec" in ok_res["stdout"]
        assert any(f.get("method") == "run_readonly_command" for f in rpc_frames)
        hub.unregister_connection(42, conn.conn_token)
    finally:
        hub.clear()


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_sandbox_run_t2_hitl_policy_and_web_approval_dispatch(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ai.harness.tools.generic.exec_tools import SandboxRunArgs, sandbox_run_tool

    def _forbid_subproc(*_a, **_kw):
        raise AssertionError("Server MUST NEVER spawn Docker or run user code")

    monkeypatch.setattr(subprocess, "run", _forbid_subproc)

    sess = StudySession(workspace_id=test_workspace.id, title="W3D Sandbox HITL", context={})
    db_session.add(sess)
    await db_session.flush()

    # 1. Missing docker capability -> DEVICE_CAPABILITY_REQUIRED
    ctx_no_docker = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=sess.id,
        paired_devices=("mbp-1",),
        online_devices=("mbp-1",),
        device_capabilities=frozenset(),
    )
    no_doc = await sandbox_run_tool(
        db_session,
        ctx_no_docker,
        SandboxRunArgs(code="print(1)"),
    )
    assert no_doc["ok"] is False
    assert no_doc["error_code"] == "DEVICE_CAPABILITY_REQUIRED"

    # 2. Docker device offline -> DEVICE_OFFLINE
    ctx_offline = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=sess.id,
        paired_devices=("mbp-1",),
        online_devices=(),
        device_capabilities=frozenset({"docker"}),
    )
    off = await sandbox_run_tool(db_session, ctx_offline, SandboxRunArgs(code="print(1)"))
    assert off["ok"] is False
    assert off["error_code"] == "DEVICE_OFFLINE"

    # 3. Demo workspace -> DEMO_READ_ONLY
    ctx_demo = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=sess.id,
        is_demo=True,
        paired_devices=("mbp-1",),
        online_devices=("mbp-1",),
        device_capabilities=frozenset({"docker"}),
    )
    demo_res = await sandbox_run_tool(db_session, ctx_demo, SandboxRunArgs(code="print(1)"))
    assert demo_res["ok"] is False
    assert demo_res["error_code"] == "DEMO_READ_ONLY"

    # 3b. Repo + raw command without pre-registered command_key -> rejected upfront (P1-2)
    ctx_ok = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=sess.id,
        channel="web",
        paired_devices=("mbp-1",),
        online_devices=("mbp-1",),
        device_capabilities=frozenset({"docker"}),
    )
    bad_repo_cmd = await sandbox_run_tool(
        db_session,
        ctx_ok,
        SandboxRunArgs(
            repo="agent-interview",
            command=["python", "-m", "pytest", "-q"],
        ),
    )
    assert bad_repo_cmd["ok"] is False
    assert bad_repo_cmd["error_code"] == "INVALID_SANDBOX_SPEC"

    # 4. Valid online docker device with pre-registered command_key -> T2 HITL proposal card (never executes on server!)
    prop = await sandbox_run_tool(
        db_session,
        ctx_ok,
        SandboxRunArgs(
            repo="agent-interview",
            command_key="pytest",
            files={"tests/helper.py": "VAL = 1\n"},
        ),
    )
    assert prop["ok"] is True
    assert prop["status"] == "pending_approval"
    block = prop["_ui_proposal_block"]
    assert block["risk_tier"] == "T2"
    assert block["card_kind"] == "diff_approve"
    assert block["approval_channel"] == "web"
    assert block["can_approve"] is True
    inv_id = block["invocation_id"]
    await db_session.commit()

    # Non-web channels CANNOT approve T2 sandbox proposal
    with pytest.raises(HTTPException) as bad_ch:
        await approve_tool_invocation(db_session, test_workspace.id, inv_id, channel="mcp")
    assert bad_ch.value.status_code == 403
    assert bad_ch.value.detail["code"] == "APPROVAL_CHANNEL_FORBIDDEN"

    # Web approval dispatches synchronously over live WSS (zero server execution)
    from datetime import datetime, timezone
    from uuid import uuid4

    from app.domains.devices.ws_hub import get_edge_ws_hub
    from app.models.device import Device

    dev_row = Device(
        workspace_id=test_workspace.id,
        name="mbp-1",
        token_prefix=f"ib_dev_{uuid4().hex[:8]}",
        token_hash=uuid4().hex * 2,
        scopes_json=["tasks:poll", "cards:write"],
        capabilities_json=["docker", "readonly_exec", "source_disclosure_v1"],
        repos_json=[{"alias": "agent-interview", "path": "/tmp/agent-interview"}],
        last_seen_at=datetime.now(timezone.utc),
    )
    db_session.add(dev_row)
    await db_session.commit()
    dev_id = dev_row.id

    hub = get_edge_ws_hub()
    hub.clear()

    async def _sbx_send_json(frame: dict[str, Any]) -> None:
        if frame.get("type") == "rpc_request" and frame.get("method") == "sandbox_run":
            hub.handle_rpc_frame(
                dev_id,
                {
                    "type": "rpc_result",
                    "request_id": frame["request_id"],
                    "result": {"ok": True, "status": "passed", "exit_code": 0, "stdout": "1 passed in 0.12s\n", "stderr": ""},
                },
            )

    async def _noop_close(_code: int, _reason: str) -> None:
        return None

    try:
        conn = await hub.register_connection(
            device_id=dev_id,
            workspace_id=test_workspace.id,
            account_id=None,
            device_name="mbp-1",
            send_json=_sbx_send_json,
            close_ws=_noop_close,
        )
        await hub.handle_hello(dev_id, {"protocol_version": 2, "rpc_methods": ["sandbox_run"], "capabilities": ["source_disclosure_v1"]})
        approved = await approve_tool_invocation(db_session, test_workspace.id, inv_id, channel="web")
        assert approved["status"] == "EXECUTED"
        result_payload = approved["result"]
        assert result_payload["ok"] is True
        assert result_payload["server_exec"] is False
        assert result_payload["transport"] == "wss"
        assert result_payload["network"] is False
        assert result_payload["task_kind"] == "sandbox.run_repo_tests"
        assert "1 passed" in result_payload["stdout"]
        hub.unregister_connection(dev_id, conn.conn_token)
    finally:
        hub.clear()
