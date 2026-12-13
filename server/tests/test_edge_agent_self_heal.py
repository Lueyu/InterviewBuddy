"""Server-side tests for Layer 1 transparent WSS self-upgrade & Layer 2 `edge_agent` workflow."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

REPO_ROOT = Path(__file__).resolve().parents[2]
for pkg_rel in ("packages/cli", "packages/codekit"):
    pkg_dir = REPO_ROOT / pkg_rel
    if str(pkg_dir) not in sys.path:
        sys.path.insert(0, str(pkg_dir))


@pytest.mark.asyncio
async def test_edge_bundle_manifest_endpoint_and_hello_ack_advertisement() -> None:
    from app.domains.devices.install_scripts import get_edge_bundle_manifest
    from app.domains.devices.ws_hub import EdgeWsHub
    # Manual local installs may still fetch the published manifest.
    body = get_edge_bundle_manifest()
    assert len(body["combined_fingerprint"]) == 64
    assert len(body["cli_tarball_sha256"]) == 64

    hub = EdgeWsHub()
    sent: list[dict[str, Any]] = []

    async def _send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    async def _close(_code: int, _reason: str) -> None:
        pass

    await hub.register_connection(
        device_id=101,
        workspace_id=1,
        account_id=1,
        device_name="Dev-Box",
        send_json=_send,
        close_ws=_close,
    )
    await hub.handle_hello(
        101,
        {
            "protocol_version": 2,
            "rpc_methods": ["list_tree", "local_diagnose"],
            "cli_fingerprint": "abc",
            "combined_fingerprint": "def",
            "auto_upgrade": True,
        },
    )
    ack = next(m for m in sent if m.get("type") == "hello_ack")
    assert ack["server_protocol_version"] == 2
    assert "server_bundle" not in ack


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_missing_method_requires_manual_upgrade_without_rpc() -> None:
    from app.domains.devices.ws_hub import EdgeWsHub
    hub = EdgeWsHub()
    sent = []
    async def send(frame):
        sent.append(frame)
    async def close(*args):
        pass
    await hub.register_connection(device_id=201, workspace_id=1, account_id=1,
        device_name="Legacy", send_json=send, close_ws=close)
    await hub.handle_hello(201, {"protocol_version": 2, "rpc_methods": ["fast_search"]})
    res = await hub.dispatch_rpc(workspace_id=1, method="list_tree", params={"repo": "demo"})
    assert res["error_code"] == "DAEMON_UPGRADE_REQUIRED"
    assert not any(m.get("type") == "rpc_request" for m in sent)


@pytest.mark.asyncio
async def test_legacy_v1_without_self_upgrade_still_returns_honest_upgrade_required() -> None:
    from app.domains.devices.ws_hub import EdgeWsHub

    hub = EdgeWsHub()

    async def _noop_send(_frame: dict[str, Any]) -> None:
        pass

    async def _noop_close(_code: int, _reason: str) -> None:
        pass

    await hub.register_connection(
        device_id=202,
        workspace_id=1,
        account_id=1,
        device_name="Legacy-V1",
        send_json=_noop_send,
        close_ws=_noop_close,
    )
    await hub.handle_hello(202, {"policy_mode": "workspace"})
    res = await hub.dispatch_rpc(workspace_id=1, method="repo_resolve_or_fetch", params={"url": "https://github.com/a/b"})
    assert res["ok"] is False
    assert res["error_code"] == "DAEMON_UPGRADE_REQUIRED"
    assert "daemon restart" in " ".join(res.get("suggestions") or ())


@pytest.mark.asyncio
async def test_edge_agent_workflow_registered_in_harness_and_packs(db_session, test_workspace) -> None:
    from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
    from app.ai.harness.tools.registry import AgentToolContext
    from app.ai.packs import PackRegistry, resolve_packs_root
    from app.domains.devices.ws_hub import get_edge_ws_hub
    from app.entrypoints.capability_plugins import bootstrap_all_plugins

    reg = bootstrap_all_plugins(reset=True)
    wf = reg.workflows.get("edge_agent")
    assert wf is not None
    assert set(wf.actions) == {"diagnose"}

    # Pack allowlist includes edge_agent
    pack_reg = PackRegistry()
    pack_reg.load_from_dir(resolve_packs_root())
    ai_pack = pack_reg.get("ai-engineering")
    assert ai_pack is not None
    assert ai_pack.allowed_workflows is not None and "edge_agent" in ai_pack.allowed_workflows

    # Live WSS roundtrip through run_workflow(workflow="edge_agent", action="self_heal")
    hub = get_edge_ws_hub()
    hub.clear()
    seen_methods: list[str] = []

    async def _mock_send(frame: dict[str, Any]) -> None:
        if frame.get("type") == "rpc_request":
            m = str(frame.get("method"))
            seen_methods.append(m)
            if m == "local_agent_run":
                hub.handle_rpc_frame(
                    301,
                    {
                        "type": "rpc_result",
                        "request_id": frame["request_id"],
                        "result": {
                            "ok": True,
                            "generation_mode": "llm_react",
                            "llm_calls": 2,
                            "tokens_used": 320,
                            "verified": True,
                            "summary": "Cleaned stale git lock and verified repo readability.",
                        },
                    },
                )
            elif m == "local_diagnose":
                hub.handle_rpc_frame(
                    301,
                    {
                        "type": "rpc_result",
                        "request_id": frame["request_id"],
                        "result": {"ok": True, "runtime": {"protocol_version": 2}},
                    },
                )

    async def _noop_close(_code: int, _reason: str) -> None:
        pass

    try:
        await hub.register_connection(
            device_id=301,
            workspace_id=test_workspace.id,
            account_id=1,
            device_name="Edge-Agent-Box",
            send_json=_mock_send,
            close_ws=_noop_close,
        )
        await hub.handle_hello(
            301,
            {
                "protocol_version": 2,
                "rpc_methods": ["local_diagnose"],
            },
        )
        ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=True, channel="web", pack_id="ai-engineering")
        diag = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(workflow="edge_agent", action="diagnose", params={"repo": "squabble"}),
        )
        assert diag["ok"] is True, f"diag failed: {diag}"
        assert diag["diagnostics"]["runtime"]["protocol_version"] == 2

        heal = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(workflow="edge_agent", action="self_heal", params={"problem": "git clone failed with index.lock"}),
        )
        assert heal["ok"] is False
        assert seen_methods == ["local_diagnose"]
    finally:
        hub.clear()


def test_edge_rpc_and_tool_timeouts_exceed_local_clone_budget():
    from app.ai.harness.tools.generic.resource_tools import PROPOSE_RESOURCE_CHANGE_SPEC
    from app.ai.harness.tools.generic.workflow_tool import RUN_WORKFLOW_SPEC
    from app.domains.devices.ws_protocol import default_rpc_timeout_ms
    from codekit.git_fetch import DEFAULT_CLONE_TIMEOUT_S

    for method in ("repo_resolve_or_fetch",):
        rpc_s = default_rpc_timeout_ms(method) / 1000.0
        assert rpc_s > DEFAULT_CLONE_TIMEOUT_S, f"{method} rpc timeout {rpc_s}s <= clone timeout {DEFAULT_CLONE_TIMEOUT_S}s"
        assert float(PROPOSE_RESOURCE_CHANGE_SPEC.timeout_seconds or 0.0) > rpc_s
        assert float(RUN_WORKFLOW_SPEC.timeout_seconds or 0.0) > rpc_s
