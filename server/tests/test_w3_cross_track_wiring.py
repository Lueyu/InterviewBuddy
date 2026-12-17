"""Cross-track Wave 3/4 wiring tests: 9 Tier-A plugins, ToolsetComposer caps propagation, real DB DeviceTask dispatch."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.ai.harness.tools import AgentToolContext, approve_tool_invocation
from app.domains.study.chat.tool_fit import fit_candidate_with_tools, new_fit_meta
from app.models import Device, DeviceTask, StudySession


def test_all_eight_plugins_register_including_ingest() -> None:
    reg = bootstrap_all_plugins(reset=True)
    ids = {p.id for p in reg.list_plugins()}
    assert ids == {"study", "learning", "bank", "assessment", "project", "config_control", "devices", "ingest", "authoring", "podcast"}


def test_fit_candidate_with_tools_propagates_device_capabilities_and_pins_sandbox_run(self_hosted_source_runtime) -> None:
    bootstrap_all_plugins(reset=True)
    sess = SimpleNamespace(context={})
    turn = {
        "row": sess,
        "action": "ask",
        "web_search_enabled": False,
        "has_ephemeral_code_upload": False,
        "project_id": None,
        "paired_devices": ("1",),
        "online_devices": ("1",),
        "device_capabilities": frozenset({"docker"}),
        "session_write_mode": "normal",
        "spend_fuse_tripped": False,
        "settings_values": {},
    }
    candidate = SimpleNamespace(config={"provider": "deepseek", "model": "deepseek-chat"}, context=64_000, output_tokens=4096)
    fit_meta = new_fit_meta()
    _msgs, _allow, tools = fit_candidate_with_tools(
        candidate,
        "system",
        4096,
        turn=turn,
        request_data={"messages": [{"role": "user", "content": "Verify this script"}]},
        question="Verify this script",
        coach={},
        artifact=None,
        proactive_diagram=False,
        text_only_request=False,
        language="zh-CN",
        use_tools=True,
        fit_meta=fit_meta,
    )
    names = [t["function"]["name"] for t in (tools or ())]
    assert "run_readonly_command" in names
    assert "sandbox_run" in names
    assert turn["toolset_pins_to_save"][0]["docker"] is True


@pytest.mark.asyncio
async def test_exec_tools_enqueue_real_device_tasks_with_valid_params(db_session, test_workspace, monkeypatch) -> None:
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    from app.ai.harness.tools.generic.exec_tools import (
        RunReadonlyCommandArgs,
        SandboxRunArgs,
        run_readonly_command_tool,
        sandbox_run_tool,
    )

    bootstrap_all_plugins(reset=True)
    dev = Device(
        workspace_id=test_workspace.id,
        name="dev-mac",
        token_prefix=f"ib_dev_{uuid4().hex[:8]}",
        token_hash=uuid4().hex * 2,
        scopes_json=["tasks:poll", "cards:write"],
        capabilities_json=["docker", "readonly_exec", "source_disclosure_v1"],
        repos_json=[{"alias": "agent-interview", "path": "/Users/dev/agent-interview"}],
        last_seen_at=datetime.now(timezone.utc),
    )
    db_session.add(dev)
    sess = StudySession(workspace_id=test_workspace.id, title="W3 Wiring Test", context={})
    db_session.add(sess)
    await db_session.flush()

    ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=sess.id,
        channel="web",
        paired_devices=(str(dev.id),),
        online_devices=(str(dev.id),),
        device_capabilities=frozenset({"docker", "readonly_exec"}),
    )

    from app.domains.devices.ws_hub import get_edge_ws_hub

    hub = get_edge_ws_hub()
    hub.clear()

    async def _send_json(frame: dict) -> None:
        if frame.get("type") == "rpc_request" and frame.get("method") == "run_readonly_command":
            hub.handle_rpc_frame(
                dev.id,
                {
                    "type": "rpc_result",
                    "request_id": frame["request_id"],
                    "result": {"ok": True, "repo": frame["params"]["repo"], "exit_code": 0, "stdout": "abc1234 init\n", "stderr": ""},
                },
            )

    async def _noop_close(_code: int, _reason: str) -> None:
        return None

    try:
        conn = await hub.register_connection(
            device_id=dev.id,
            workspace_id=test_workspace.id,
            account_id=None,
            device_name=dev.name,
            send_json=_send_json,
            close_ws=_noop_close,
        )
        await hub.handle_hello(dev.id, {"protocol_version": 2, "rpc_methods": ["run_readonly_command", "sandbox_run"], "capabilities": ["source_disclosure_v1"]})
        ro_res = await run_readonly_command_tool(
            db_session,
            ctx,
            RunReadonlyCommandArgs(repo="agent-interview", argv=["git", "log", "-n", "3", "--oneline"]),
        )
        assert ro_res["ok"] is True
        assert ro_res["transport"] == "wss"
        assert ro_res["exit_code"] == 0
        assert "abc1234" in ro_res["stdout"]
        hub.unregister_connection(dev.id, conn.conn_token)
    finally:
        hub.clear()

    # Ordinary approval cannot grant delayed execution after a disconnect.
    immediate = await sandbox_run_tool(db_session, ctx, SandboxRunArgs(code="print(456)"))
    immediate_id = immediate["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()
    refused = await approve_tool_invocation(db_session, test_workspace.id, immediate_id, channel="web")
    assert refused["result"]["error_code"] == "DEVICE_OFFLINE"
    # An explicitly deferred proposal can enqueue a durable task.
    prop = await sandbox_run_tool(
        db_session,
        ctx,
        SandboxRunArgs(code="print(123)", queue_if_offline=True, files={"helper.py": "X = 2\n"}),
    )
    assert prop["ok"] is True
    inv_id = prop["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()

    approved = await approve_tool_invocation(db_session, test_workspace.id, inv_id, channel="web")
    assert approved["status"] == "EXECUTED"
    res = approved["result"]
    assert res["status"] == "queued"
    assert res["pending_execution"] is True
    assert res["ok"] is False and res["dispatched_to_device"] is False
    assert res["transport"] == "device_mailbox_offline"
    assert isinstance(res.get("task_id"), str) and res["task_id"].startswith("dt_")

    sbx_row = await db_session.get(DeviceTask, res["task_id"])
    assert sbx_row is not None
    assert sbx_row.kind == "sandbox.verify_code"
    assert sbx_row.params_json["read_only_files"]["helper.py"].strip() == "X = 2"

    # Also verify pre-registered command_key without raw command works cleanly end-to-end
    prop_repo = await sandbox_run_tool(
        db_session,
        ctx,
        SandboxRunArgs(repo="agent-interview", command_key="unit", queue_if_offline=True),
    )
    assert prop_repo["ok"] is True
    repo_inv_id = prop_repo["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()
    approved_repo = await approve_tool_invocation(db_session, test_workspace.id, repo_inv_id, channel="web")
    assert approved_repo["status"] == "EXECUTED"
    repo_task_id = approved_repo["result"]["task_id"]
    assert isinstance(repo_task_id, str) and repo_task_id.startswith("dt_")
    repo_row = await db_session.get(DeviceTask, repo_task_id)
    assert repo_row is not None
    assert repo_row.kind == "sandbox.run_repo_tests"
    assert repo_row.params_json["repo"] == "agent-interview"
    assert repo_row.params_json["command_key"] == "unit"

    all_tasks = (await db_session.scalars(select(DeviceTask).where(DeviceTask.workspace_id == test_workspace.id))).all()
    assert len(all_tasks) == 2
