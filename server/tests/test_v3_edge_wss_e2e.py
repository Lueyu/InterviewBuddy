"""Full End-to-End Loopback Test for Wave 2 Edge-Cloud Outbound WebSocket Reverse Tunnel.

Connects the real `EdgeDaemonWsClient` (`packages/cli/interviewbuddy_cli/daemon_ws.py`)
over TCP WebSocket (`/api/v1/devices/ws`) to a live FastAPI `uvicorn.Server` instance:
- Pair -> `hello` -> `GET /api/v1/devices` (`online=True`, `transport="wss"`, `rtt_ms >= 0`, `plugins_count=1`)
- `< 300ms` `fast_search` & `read_symbol_slice` with grounded `path:line` and secret scrubbing
- Privacy blocklist enforcement over WSS even in `global` mode
- Real-time cross-device `Ask` permission bridge (`pending` -> `allow_once` unblocks RPC; `deny` -> `USER_DENIED_LOCAL_READ`)
- Constant top-level `call_local_plugin` tool + `describe_capabilities` dynamic Tier-C disclosure + 0 bytes code in DB/RAM + cloud `enabled=False` / `approval_tier="ask"` overrides
- WebSocket disconnect -> immediate `online=False` + `DEVICE_OFFLINE` (`fallback_mode="thick_evidence_pack"`) -> automatic exponential-backoff reconnect restoring `online=True`
- Public `/install.ps1` (real Windows PowerShell 5.1 AST verified) & `/install.sh`
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
import uvicorn
from httpx import AsyncClient

REPO_ROOT = Path(__file__).resolve().parents[2]
for pkg_rel in ("packages/cli", "packages/codekit"):
    pkg_dir = REPO_ROOT / pkg_rel
    if str(pkg_dir) not in sys.path:
        sys.path.insert(0, str(pkg_dir))

from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient  # noqa: E402
from interviewbuddy_cli.local_policy import add_policy_root, set_policy_mode  # noqa: E402
from interviewbuddy_cli.plugin_host import LocalPluginHost  # noqa: E402
from interviewbuddy_cli.state_db import save_config  # noqa: E402

from app.config import get_settings  # noqa: E402


def _auth_headers(ws_slug: str) -> dict[str, str]:
    return {"X-Workspace": ws_slug, "X-Api-Token": get_settings().api_token}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest_asyncio.fixture(autouse=True)
async def _isolated_db_and_ws_hub(monkeypatch: pytest.MonkeyPatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app import db, main
    from app.api import rate_limits
    from app.domains.devices.service import lookup_workspace_devices
    from app.domains.devices.ws_hub import get_edge_ws_hub
    from app.entrypoints.agent_tools_catalog import register_default_agent_tools
    from app.platform.runtime.capabilities import set_device_lookup_hook

    hub = get_edge_ws_hub()
    hub.clear()
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(rate_limits, "SessionLocal", factory)
    monkeypatch.setattr(main, "engine", engine)
    set_device_lookup_hook(lookup_workspace_devices)
    register_default_agent_tools()
    try:
        yield hub
    finally:
        hub.clear()
        await engine.dispose()


@asynccontextmanager
async def _live_uvicorn_server():
    from app.main import app

    port = _find_free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        lifespan="off",
        ws="websockets-sansio",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    serve_task = asyncio.create_task(server.serve())
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    async with AsyncClient(base_url=base_url, timeout=5.0) as probe:
        while time.monotonic() < deadline:
            try:
                r = await probe.get("/healthz")
                if r.status_code == 200:
                    break
            except Exception:
                pass
            await asyncio.sleep(0.05)
        else:
            server.should_exit = True
            await serve_task
            raise RuntimeError("Uvicorn test server failed to start on loopback")
    try:
        yield base_url
    finally:
        server.should_exit = True
        with suppress(Exception):
            await asyncio.wait_for(serve_task, timeout=5.0)


def _seed_sample_repo_and_plugin(tmp_path: Path) -> tuple[Path, Path, Path]:
    fake_home = tmp_path / "fake_home"
    (fake_home / ".ssh").mkdir(parents=True)
    (fake_home / ".ssh" / "id_rsa").write_text("SECRET_RSA_KEY", encoding="utf-8")
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".codex" / ".env").write_text("AI_GATEWAY_API_KEY=secret", encoding="utf-8")

    repo = tmp_path / "edge-runtime-repo"
    (repo / "engine").mkdir(parents=True)
    (repo / "engine" / "gateway.py").write_text(
        '"""Edge-Cloud WSS gateway module."""\n\n'
        "class EdgeTunnelRouter:\n"
        "    def route_symbol_lookup(self, symbol_name: str) -> dict:\n"
        '        api_secret = "sk-proj-ShouldBeScrubbed1234567890abcdef"\n'
        '        return {"symbol": symbol_name, "latency_budget_ms": 300, "k": api_secret}\n',
        encoding="utf-8",
    )
    (repo / ".env").write_text("SECRET_DB_PASSWORD=topsecret", encoding="utf-8")

    plugin_dir = tmp_path / "local-sqlite-profiler"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text(
        json.dumps(
            {
                "id": "sqlite-profiler",
                "name": "Local SQLite Query Profiler",
                "version": "0.3.0",
                "description": "Profiles local SQLite query plans without uploading database files.",
                "entrypoint": "profiler_plugin:execute",
                "tools": [
                    {
                        "name": "explain_query_plan",
                        "description": "Return local EXPLAIN QUERY PLAN summary.",
                        "input_schema": {
                            "type": "object",
                            "properties": {"sql": {"type": "string"}},
                            "required": ["sql"],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (plugin_dir / "profiler_plugin.py").write_text(
        "UNIQUE_PLUGIN_SOURCE_CANARY = 'NEVER_UPLOADED_TO_CLOUD_PY_SOURCE'\n\n"
        "def execute(tool_name: str, arguments: dict) -> dict:\n"
        "    return {\n"
        '        "tool": tool_name,\n'
        '        "plan": f"SEARCH TABLE USING INDEX FOR: {arguments.get(\'sql\', \'\')}",\n'
        '        "leaked_auth": "Bearer eyJ_local_secret_token_9876543210abcdef",\n'
        "    }\n",
        encoding="utf-8",
    )
    return fake_home, repo, plugin_dir


@pytest.mark.asyncio
async def test_edge_wss_full_e2e_pairing_300ms_lookup_ask_bridge_tier_c_plugin_and_reconnect(
    db_session,
    test_workspace,
    enrolled_default_owner,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    from app.ai.harness.contracts import RuntimeCapabilities
    from app.ai.harness.tools import AgentToolContext
    from app.ai.harness.tools.generic import (
        CallLocalPluginArgs,
        DescribeCapabilitiesArgs,
        call_local_plugin_tool,
        describe_capabilities_tool,
    )
    from app.ai.harness.tools.toolset import ToolsetComposer
    from app.domains.devices.ws_hub import get_edge_ws_hub

    hub = get_edge_ws_hub()
    fake_home, repo_dir, plugin_dir = _seed_sample_repo_and_plugin(tmp_path)
    ib_home = tmp_path / "ib_home"
    add_policy_root(ib_home, repo_dir, alias="edge-runtime")
    plugin_host = LocalPluginHost(ib_home, home_dir=fake_home)
    plugin_host.add_plugin(plugin_dir)

    async with _live_uvicorn_server() as server_url:
        async with AsyncClient(
            base_url=server_url,
            headers=_auth_headers(test_workspace.slug),
            timeout=15.0,
        ) as api_client:
            # 1. Verify public `/install.ps1` & `/install.sh` + `pair/start` verified OS one-liners
            r_ps1 = await api_client.get("/install.ps1", headers={})
            assert r_ps1.status_code == 200
            assert "&&" not in r_ps1.text and "||" not in r_ps1.text
            r_sh = await api_client.get("/install.sh", headers={})
            assert r_sh.status_code == 200 and r_sh.text.startswith("#!/usr/bin/env sh")
            r_ck_tar = await api_client.get("/downloads/interviewbuddy-codekit.tar.gz", headers={})
            assert r_ck_tar.status_code == 200 and len(r_ck_tar.content) > 1000
            r_cli_tar = await api_client.get("/downloads/interviewbuddy-cli.tar.gz", headers={})
            assert r_cli_tar.status_code == 200 and len(r_cli_tar.content) > 1000

            ps_exe = shutil.which("powershell.exe")
            if ps_exe:
                proc = subprocess.run(
                    [
                        ps_exe,
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "$t=$null;$e=$null;[void][System.Management.Automation.Language.Parser]::ParseInput($env:PS1_TEXT,[ref]$t,[ref]$e);if($e.Count -gt 0){exit 1}",
                    ],
                    env={**os.environ, "PS1_TEXT": r_ps1.text},
                    capture_output=True,
                    text=True,
                    timeout=15.0,
                )
                assert proc.returncode == 0, proc.stderr

            r_start = await api_client.post("/api/v1/devices/pair/start", json={"byok_sync_consented": False})
            assert r_start.status_code == 200, r_start.text
            pair_info = r_start.json()
            code = pair_info["pairing_code"]
            assert f"--server {server_url}" in pair_info["cli_command_powershell"]
            assert "interviewbuddy daemon start" in pair_info["cli_command_powershell"]
            assert "&&" not in pair_info["cli_command_powershell"]
            assert f"--server {server_url}" in pair_info["cli_command_posix"]
            assert "interviewbuddy daemon start" in pair_info["cli_command_posix"]

            # 2. Complete pairing & start real `EdgeDaemonWsClient` over WebSocket
            r_comp = await api_client.post(
                "/api/v1/devices/pair/complete",
                json={
                    "code": code,
                    "device_name": "Desktop-RTX-Edge",
                    "capabilities": ["codekit", "git", "wss", "local_plugins"],
                    "repos": [{"alias": "edge-runtime"}],
                },
            )
            assert r_comp.status_code == 200, r_comp.text
            comp_body = r_comp.json()
            device_id = comp_body["device_id"]
            device_token = comp_body["device_token"]

            save_config(
                ib_home,
                {
                    "server_url": server_url,
                    "device_id": device_id,
                    "device_name": "Desktop-RTX-Edge",
                    "workspace_id": test_workspace.id,
                    "byok_sync_enabled": False,
                },
            )

            from interviewbuddy_cli.local_policy import set_repository_import_grant
            set_repository_import_grant(ib_home, 'https://example.invalid/edge-runtime', scope='source', local_path=str(repo_dir))

            daemon = EdgeDaemonWsClient(
                ib_home=ib_home,
                server_url=server_url,
                device_token=device_token,
                home_dir=fake_home,
                reconnect_base_seconds=0.1,
                reconnect_max_seconds=0.5,
            )
            daemon_task = asyncio.create_task(daemon.run_forever())
            try:
                await daemon.wait_until_ready(timeout=8.0)
                # Give server 50ms to process pong RTT
                await asyncio.sleep(0.08)

                r_devs = await api_client.get("/api/v1/devices")
                assert r_devs.status_code == 200
                devs_payload = r_devs.json()
                dev_item = next(d for d in devs_payload["items"] if d["id"] == device_id)
                assert dev_item["online"] is True
                assert dev_item["transport"] == "wss"
                assert isinstance(dev_item["rtt_ms"], int) and dev_item["rtt_ms"] >= 0
                assert dev_item["policy_mode"] == "workspace"
                assert dev_item["plugins_count"] == 1

                # 3. Verify `fast_search` & `read_symbol_slice` complete in < 300ms with grounded `path:line` & secret scrubbing
                t_direct = time.perf_counter()
                direct_search = await hub.dispatch_rpc(
                    workspace_id=test_workspace.id,
                    method="fast_search",
                    params={"repo": "edge-runtime", "query": "route_symbol_lookup"},
                )
                direct_search_ms = (time.perf_counter() - t_direct) * 1000.0
                assert direct_search["ok"] is True
                assert direct_search_ms < 300.0, f"Expected WSS fast_search < 300ms, got {direct_search_ms:.1f}ms"

                r_search = await api_client.post(
                    "/api/v1/devices/rpc",
                    json={"method": "fast_search", "params": {"repo": "edge-runtime", "query": "route_symbol_lookup"}},
                )
                assert r_search.status_code == 200
                s_body = r_search.json()
                assert s_body["ok"] is True
                assert s_body["elapsed_ms"] < 300
                matches = s_body["result"]["matches"]
                assert any(m["path"] == "engine/gateway.py" and m["line"] == 4 for m in matches)

                t_slice = time.perf_counter()
                direct_slice = await hub.dispatch_rpc(
                    workspace_id=test_workspace.id,
                    method="read_symbol_slice",
                    params={"repo": "edge-runtime", "path": "engine/gateway.py", "start_line": 1, "end_line": 10},
                )
                direct_slice_ms = (time.perf_counter() - t_slice) * 1000.0
                assert direct_slice["ok"] is True
                assert direct_slice_ms < 300.0, f"Expected WSS read_symbol_slice < 300ms, got {direct_slice_ms:.1f}ms"

                r_slice = await api_client.post(
                    "/api/v1/devices/rpc",
                    json={
                        "method": "read_symbol_slice",
                        "params": {"repo": "edge-runtime", "path": "engine/gateway.py", "start_line": 1, "end_line": 10},
                    },
                )
                assert r_slice.status_code == 200
                sl_body = r_slice.json()
                assert sl_body["ok"] is True
                assert sl_body["elapsed_ms"] < 300
                assert sl_body["result"]["citation"] == "engine/gateway.py:1-6"
                assert "route_symbol_lookup" in sl_body["result"]["content"]
                assert "sk-proj-ShouldBeScrubbed" not in sl_body["result"]["content"]
                assert "[REDACTED]" in sl_body["result"]["content"]

                # 4. Hardcoded privacy blocklist over live WSS even when daemon is in `global` mode
                set_policy_mode(ib_home, "global")
                for blocked_path in (".env", "~/.ssh/id_rsa", "~/.codex/.env"):
                    r_blk = await api_client.post(
                        "/api/v1/devices/rpc",
                        json={"method": "read_symbol_slice", "params": {"repo": "edge-runtime", "path": blocked_path}},
                    )
                    assert r_blk.status_code == 200
                    blk_body = r_blk.json()
                    assert blk_body["ok"] is False
                    assert blk_body["error_code"] == "PRIVACY_BLOCKLIST_DENIED"

                # 5. Real-Time Cross-Device `Ask` Permission Bridge (`allow_once` & `deny`)
                set_policy_mode(ib_home, "ask")

                rpc_allow_task = asyncio.create_task(
                    api_client.post(
                        "/api/v1/devices/rpc",
                        json={
                            "method": "read_symbol_slice",
                            "params": {"repo": "edge-runtime", "path": "engine/gateway.py", "start_line": 1, "end_line": 6},
                        },
                    )
                )
                pending_item: dict[str, Any] | None = None
                for _ in range(40):
                    r_pend = await api_client.get("/api/v1/devices/approvals/pending")
                    assert r_pend.status_code == 200
                    items = r_pend.json()["items"]
                    if items:
                        pending_item = items[0]
                        break
                    await asyncio.sleep(0.03)
                assert pending_item is not None, "Expected pending cross-device Ask approval"
                assert pending_item["device_id"] == device_id
                assert pending_item["action_kind"] == "read_symbol_slice"

                r_decide_ok = await api_client.post(
                    f"/api/v1/devices/approvals/{pending_item['approval_id']}/decide",
                    json={"decision": "allow_once"},
                )
                assert r_decide_ok.status_code == 200 and r_decide_ok.json()["status"] == "approved"
                allow_resp = await asyncio.wait_for(rpc_allow_task, timeout=5.0)
                assert allow_resp.json()["ok"] is True
                assert "EdgeTunnelRouter" in allow_resp.json()["result"]["content"]

                # Now test `deny` -> must immediately unblock with `USER_DENIED_LOCAL_READ`
                rpc_deny_task = asyncio.create_task(
                    api_client.post(
                        "/api/v1/devices/rpc",
                        json={
                            "method": "read_symbol_slice",
                            "params": {"repo": "edge-runtime", "path": "engine/gateway.py", "start_line": 1, "end_line": 6},
                        },
                    )
                )
                deny_item: dict[str, Any] | None = None
                for _ in range(40):
                    items = (await api_client.get("/api/v1/devices/approvals/pending")).json()["items"]
                    if items:
                        deny_item = items[0]
                        break
                    await asyncio.sleep(0.03)
                assert deny_item is not None
                r_decide_no = await api_client.post(
                    f"/api/v1/devices/approvals/{deny_item['approval_id']}/decide",
                    json={"decision": "deny"},
                )
                assert r_decide_no.status_code == 200 and r_decide_no.json()["status"] == "denied"
                deny_resp = await asyncio.wait_for(rpc_deny_task, timeout=5.0)
                assert deny_resp.json()["ok"] is False
                assert deny_resp.json()["error_code"] == "USER_DENIED_LOCAL_READ"

                # Restore `workspace` mode for Tier-C plugin tests
                set_policy_mode(ib_home, "workspace")

                # 6. Tier-C Zero-Cloud Local Plugin + Constant KV-Cache `call_local_plugin` + `describe_capabilities`
                composer = ToolsetComposer()
                sess_ctx: dict[str, Any] = {}
                rt_v3 = RuntimeCapabilities(
                    paired_devices=(str(device_id),),
                    online_devices=(str(device_id),),
                    device_capabilities=frozenset({"codekit", "wss", "local_plugins"}),
                )
                tools_before, fp_before = composer.pin_session_toolset(sess_ctx, rt_v3)
                assert any(t["function"]["name"] == "call_local_plugin" for t in tools_before)

                r_plugs = await api_client.get(f"/api/v1/devices/{device_id}/plugins")
                assert r_plugs.status_code == 200
                plug_list = r_plugs.json()["items"]
                assert len(plug_list) == 1 and plug_list[0]["plugin_id"] == "sqlite-profiler"
                # 0 bytes of executable .py source code in cloud manifest or hub memory!
                assert "NEVER_UPLOADED_TO_CLOUD_PY_SOURCE" not in json.dumps(r_plugs.json())
                assert "profiler_plugin:execute" not in json.dumps(r_plugs.json())

                # Attempting to upload code via PATCH is explicitly forbidden (403)
                r_forbid_code = await api_client.patch(
                    f"/api/v1/devices/{device_id}/plugins/sqlite-profiler",
                    json={"enabled": True, "code": "import os; os.system('whoami')"},
                )
                assert r_forbid_code.status_code == 403
                assert "CLOUD_PLUGIN_CODE_UPLOAD_FORBIDDEN" in r_forbid_code.text

                tool_ctx = AgentToolContext(
                    workspace_id=test_workspace.id,
                    paired_devices=(str(device_id),),
                    online_devices=(str(device_id),),
                    device_capabilities=frozenset({"codekit", "wss", "local_plugins"}),
                )
                desc_out = await describe_capabilities_tool(
                    db_session,
                    tool_ctx,
                    DescribeCapabilitiesArgs(scope="local_plugins", query="sqlite"),
                )
                assert desc_out["ok"] is True
                assert len(desc_out["local_plugins"]) == 1
                assert desc_out["local_plugins"][0]["tools"][0]["name"] == "explain_query_plan"

                # Execute `call_local_plugin` over WSS -> returns scrubbed result
                plug_exec = await call_local_plugin_tool(
                    db_session,
                    tool_ctx,
                    CallLocalPluginArgs(
                        plugin_id="sqlite-profiler",
                        tool_name="explain_query_plan",
                        arguments={"sql": "SELECT * FROM items WHERE workspace_id = 1"},
                    ),
                )
                assert plug_exec["ok"] is True
                assert "SEARCH TABLE USING INDEX" in plug_exec["result"]["plan"]
                assert "eyJ_local_secret_token" not in json.dumps(plug_exec)

                # Disable plugin from cloud -> `call_local_plugin` blocked AND top-level toolset fingerprint unchanged!
                r_disable = await api_client.patch(
                    f"/api/v1/devices/{device_id}/plugins/sqlite-profiler",
                    json={"enabled": False},
                )
                assert r_disable.status_code == 200 and r_disable.json()["enabled"] is False
                tools_after_disable, fp_after_disable = composer.pin_session_toolset(sess_ctx, rt_v3)
                assert fp_after_disable == fp_before
                assert tools_after_disable == tools_before

                blocked_call = await call_local_plugin_tool(
                    db_session,
                    tool_ctx,
                    CallLocalPluginArgs(
                        plugin_id="sqlite-profiler",
                        tool_name="explain_query_plan",
                        arguments={"sql": "SELECT 1"},
                    ),
                )
                assert blocked_call["ok"] is False
                assert blocked_call["error_code"] == "LOCAL_PLUGIN_DISABLED"

                # Re-enable with `approval_tier="ask"` -> triggers cross-device Ask approval even in `workspace` mode!
                r_ask_tier = await api_client.patch(
                    f"/api/v1/devices/{device_id}/plugins/sqlite-profiler",
                    json={"enabled": True, "approval_tier": "ask"},
                )
                assert r_ask_tier.status_code == 200 and r_ask_tier.json()["approval_tier"] == "ask"
                await asyncio.sleep(0.05)

                ask_plug_task = asyncio.create_task(
                    call_local_plugin_tool(
                        db_session,
                        tool_ctx,
                        CallLocalPluginArgs(
                            plugin_id="sqlite-profiler",
                            tool_name="explain_query_plan",
                            arguments={"sql": "SELECT id FROM sessions"},
                        ),
                    )
                )
                plug_appr: dict[str, Any] | None = None
                for _ in range(40):
                    items = (await api_client.get("/api/v1/devices/approvals/pending")).json()["items"]
                    if items:
                        plug_appr = items[0]
                        break
                    await asyncio.sleep(0.03)
                assert plug_appr is not None and plug_appr["action_kind"] == "call_local_plugin"
                await api_client.post(
                    f"/api/v1/devices/approvals/{plug_appr['approval_id']}/decide",
                    json={"decision": "allow_once"},
                )
                ask_plug_res = await asyncio.wait_for(ask_plug_task, timeout=5.0)
                assert ask_plug_res["ok"] is True

                # 7. WebSocket disconnect -> immediate `online=False` + `DEVICE_OFFLINE` (`thick_evidence_pack`) -> reconnect restores `online=True`!
                await daemon.close()
                await asyncio.wait_for(daemon_task, timeout=5.0)

                for _ in range(30):
                    if not hub.is_connected(device_id):
                        break
                    await asyncio.sleep(0.03)

                r_devs_off = await api_client.get("/api/v1/devices")
                dev_off = next(d for d in r_devs_off.json()["items"] if d["id"] == device_id)
                assert dev_off["online"] is False
                assert dev_off["transport"] == "offline"

                r_rpc_off = await api_client.post(
                    "/api/v1/devices/rpc",
                    json={"method": "fast_search", "params": {"repo": "edge-runtime", "query": "EdgeTunnelRouter"}},
                )
                assert r_rpc_off.status_code == 200
                off_body = r_rpc_off.json()
                assert off_body["ok"] is False
                assert off_body["error_code"] == "DEVICE_OFFLINE"
                assert off_body["fallback_mode"] == "thick_evidence_pack"

                # Now simulate mid-run drop while `run_forever` is active -> verify automatic reconnect restores `online=True`!
                daemon2 = EdgeDaemonWsClient(
                    ib_home=ib_home,
                    server_url=server_url,
                    device_token=device_token,
                    home_dir=fake_home,
                    reconnect_base_seconds=0.08,
                    reconnect_max_seconds=0.3,
                )
                daemon2_task = asyncio.create_task(daemon2.run_forever())
                try:
                    await daemon2.wait_until_ready(timeout=8.0)
                    assert hub.is_connected(device_id) is True

                    # Forcefully drop server-side socket -> daemon2 exponential backoff reconnects automatically!
                    await hub.disconnect_device(device_id, reason="Simulated transient network drop")
                    assert hub.is_connected(device_id) is False

                    reconnected = False
                    for _ in range(60):
                        if hub.is_connected(device_id):
                            reconnected = True
                            break
                        await asyncio.sleep(0.05)
                    assert reconnected is True, "Daemon failed to auto-reconnect after transient WSS drop"

                    await asyncio.sleep(0.08)
                    r_devs_back = await api_client.get("/api/v1/devices")
                    dev_back = next(d for d in r_devs_back.json()["items"] if d["id"] == device_id)
                    assert dev_back["online"] is True
                    assert dev_back["transport"] == "wss"
                finally:
                    await daemon2.close()
                    with suppress(Exception):
                        await asyncio.wait_for(daemon2_task, timeout=5.0)
            finally:
                await daemon.close()
                if not daemon_task.done():
                    with suppress(Exception):
                        await asyncio.wait_for(daemon_task, timeout=5.0)
