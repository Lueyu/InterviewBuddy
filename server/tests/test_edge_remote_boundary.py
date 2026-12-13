"""Remote host maintenance is denied on both sides, independent of policy or force."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.domains.devices.ws_hub import EdgeWsHub
from app.domains.devices.ws_protocol import REMOTE_LOCAL_ONLY_METHODS

BLOCKED = tuple(sorted(REMOTE_LOCAL_ONLY_METHODS))

@pytest.mark.asyncio
@pytest.mark.parametrize("method", BLOCKED)
async def test_remote_maintenance_rejected_before_device_selection(method):
    result = await EdgeWsHub().dispatch_rpc(workspace_id=1, method=method, params={"force": True})
    assert result["error_code"] == "LOCAL_ACTION_REQUIRED"

@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ask", "workspace", "global"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_old_and_new_devices_never_receive_maintenance(mode, legacy):
    hub = EdgeWsHub()
    sent = []
    async def send(frame):
        sent.append(frame)
    async def close(*args):
        pass
    await hub.register_connection(device_id=1, workspace_id=1, account_id=1,
        device_name="isolated", send_json=send, close_ws=close)
    hello = {"policy_mode": mode, "auto_upgrade": True}
    if not legacy:
        hello.update(protocol_version=2, rpc_methods=[*BLOCKED, "list_tree"])
    await hub.handle_hello(1, hello)
    assert "server_bundle" not in sent[0]
    if not legacy:
        assert sent[0]["error_code"] == "LOCAL_ACTION_REQUIRED"
        assert not any(frame.get("type") == "hello_ack" for frame in sent)
        assert not hub.is_connected(1)
    for method in BLOCKED:
        result = await hub.dispatch_rpc(workspace_id=1, device_id=1, method=method,
            params={"force": True, "allow_repair": True, "approval_tier": "workspace"})
        assert result["error_code"] == "LOCAL_ACTION_REQUIRED"
    assert not any(frame.get("type") == "rpc_request" for frame in sent)
    assert (await hub.auto_upgrade_device_and_wait(workspace_id=1, device_id=1, force=True))["error_code"] == "LOCAL_ACTION_REQUIRED"

@pytest.mark.asyncio
async def test_safe_read_still_uses_wss(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    hub = EdgeWsHub()
    async def send(frame):
        if frame.get("type") == "rpc_request":
            hub.handle_rpc_frame(1, {"type": "rpc_result", "request_id": frame["request_id"],
                "result": {"entries": [{"path": "demo.py"}]}})
    async def close(*args):
        pass
    await hub.register_connection(device_id=1, workspace_id=1, account_id=1,
        device_name="read", send_json=send, close_ws=close)
    await hub.handle_hello(1, {"protocol_version": 2, "rpc_methods": ["list_tree"], "capabilities": ["source_disclosure_v1"]})
    result = await hub.dispatch_rpc(workspace_id=1, method="list_tree", params={"repo": "demo"})
    assert result["result"]["entries"] == [{"path": "demo.py"}]

@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ask", "workspace", "global"])
@pytest.mark.parametrize("enabled", [True, False])
async def test_daemon_rejects_legacy_cloud_requests_and_handshake(tmp_path, monkeypatch, mode, enabled):
    from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient, SUPPORTED_RPC_METHODS
    from interviewbuddy_cli.local_policy import set_policy_mode
    from interviewbuddy_cli.state_db import ensure_ib_layout
    import interviewbuddy_cli.daemon_ws as module
    ib_home = ensure_ib_layout(tmp_path / "home")
    set_policy_mode(ib_home, mode)
    client = EdgeDaemonWsClient(ib_home=ib_home, server_url="http://127.0.0.1:9", device_token="test", enable_auto_upgrade=enabled)
    assert client.is_connected is False
    sent = []
    async def send(frame):
        sent.append(frame)
    def fail(*args, **kwargs):
        pytest.fail("remote request reached a side effect")
    monkeypatch.setattr(client, "_send_json", send)
    monkeypatch.setattr(client, "_schedule_offline_drain", lambda: None)
    monkeypatch.setattr(client, "_schedule_clean_respawn", fail)
    monkeypatch.setattr(module, "perform_same_origin_self_upgrade", fail)
    monkeypatch.setattr(module, "run_local_troubleshoot_agent", fail)
    assert not set(BLOCKED) & SUPPORTED_RPC_METHODS
    assert client._build_hello_frame()["auto_upgrade"] is False
    await client._dispatch_incoming_frame({"type": "hello_ack", "server_bundle": {"combined_fingerprint": "changed"}})
    await client._maybe_handshake_self_heal({"server_bundle": {"combined_fingerprint": "changed"}})
    for method in BLOCKED:
        await client._handle_rpc_request({"request_id": method, "method": method,
            "params": {"force": True, "allow_repair": True, "allow_shell": True}})
    assert len(sent) == len(BLOCKED)
    assert all(frame["error_code"] == "LOCAL_ACTION_REQUIRED" for frame in sent)

@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["self_upgrade_cli", "restart_daemon", "repair_local_state", "register_local_repo", "run_local_command"])
async def test_remote_tool_cannot_bypass_daemon_with_approval(tmp_path, tool):
    from interviewbuddy_cli.local_agent_tools import LocalAgentContext, execute_local_tool
    async def approved(*args):
        pytest.fail("remote approval cannot enable maintenance")
    ctx = LocalAgentContext(ib_home=tmp_path, mode="remote_wss", allow_repair=True,
        allow_shell=True, approval_callback=approved)
    result = await execute_local_tool(ctx, tool, {"force": True})
    assert result["error_code"] == "LOCAL_ACTION_REQUIRED"

@pytest.mark.asyncio
async def test_stale_workflow_handlers_reject_without_context():
    from app.domains.devices import plugin
    for action in ["self_heal", "upgrade", "repair", "run_command", "deep_research"]:
        handler = getattr(plugin, f"edge_agent_{action}_wf")
        result = await handler(None, None, {"force": True})
        assert result["error_code"] == "LOCAL_ACTION_REQUIRED"
