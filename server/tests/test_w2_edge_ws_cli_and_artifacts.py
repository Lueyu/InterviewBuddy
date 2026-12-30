"""Regression suite for W2 Track C: IB-09, IB-10, IB-11, IB-12, IB-29, and CLI-side IB-26."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_ROOT = REPO_ROOT / "server"
for pkg_rel in ("packages/codekit", "packages/cli"):
    pkg_dir = REPO_ROOT / pkg_rel
    if str(pkg_dir) not in sys.path:
        sys.path.insert(0, str(pkg_dir))


# ---------------------------------------------------------------------------
# IB-09: WSS Connection Epoch Fencing & Delivery/Execution State Separation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib09_connection_epoch_monotonic_and_reconnect_blocks_old_approval() -> None:
    from app.domains.devices.ws_hub import EdgeWsHub

    hub = EdgeWsHub()
    sent_epoch1: list[dict[str, Any]] = []
    sent_epoch2: list[dict[str, Any]] = []

    async def _send1(frame: dict[str, Any]) -> None:
        sent_epoch1.append(frame)

    async def _send2(frame: dict[str, Any]) -> None:
        sent_epoch2.append(frame)

    async def _noop_close(_code: int, _reason: str) -> None:
        pass

    conn1 = await hub.register_connection(
        device_id=41,
        workspace_id=7,
        account_id=1,
        device_name="Workstation",
        send_json=_send1,
        close_ws=_noop_close,
    )
    assert conn1.connection_epoch == 1
    await hub.handle_hello(41, {"protocol_version": 2, "rpc_methods": ["read_slices"]})
    ack1 = next(m for m in sent_epoch1 if m.get("type") == "hello_ack")
    assert ack1["connection_epoch"] == 1

    rec1 = hub.register_ask_approval(
        41,
        {
            "approval_id": "appr_epoch1_a",
            "request_id": "rpc_old_1",
            "connection_epoch": 1,
            "action_kind": "read_slices",
            "target_summary": "app/main.py:1-20",
        },
    )
    assert rec1 is not None
    assert rec1.connection_epoch == 1
    assert rec1.status == "pending"
    assert len(hub.list_pending_approvals(7)) == 1

    # Reconnect supersedes conn1 BEFORE conn1's unregister_connection runs
    conn2 = await hub.register_connection(
        device_id=41,
        workspace_id=7,
        account_id=1,
        device_name="Workstation",
        send_json=_send2,
        close_ws=_noop_close,
    )
    assert conn2.connection_epoch == 2
    assert hub.list_pending_approvals(7) == []
    snap1 = hub.get_approval(workspace_id=7, approval_id="appr_epoch1_a")
    assert snap1 is not None
    assert snap1["status"] == "expired_on_disconnect"
    assert snap1["executed"] is False

    # Deciding old approval must fail closed and NEVER send a frame to conn2
    with pytest.raises(HTTPException) as exc_info:
        await hub.decide_approval(workspace_id=7, approval_id="appr_epoch1_a", decision="allow_once")
    assert exc_info.value.status_code == 409
    assert not any(f.get("type") == "ask_approval_decision" for f in sent_epoch2)

    # Even if an old-epoch record were forced back to pending, epoch fencing rejects it before send
    rec1.status = "pending"
    with pytest.raises(HTTPException) as exc_epoch:
        await hub.decide_approval(workspace_id=7, approval_id="appr_epoch1_a", decision="allow_once")
    assert exc_epoch.value.status_code == 409
    assert exc_epoch.value.detail["code"] == "APPROVAL_EPOCH_MISMATCH"
    assert rec1.status == "expired_on_disconnect"
    assert not any(f.get("type") == "ask_approval_decision" for f in sent_epoch2)

    # Stale epoch ask_approval_request on conn2 is rejected immediately
    rejected_req = hub.register_ask_approval(
        41,
        {"approval_id": "appr_stale_epoch", "request_id": "rpc_stale", "connection_epoch": 1},
    )
    assert rejected_req is None


@pytest.mark.asyncio
async def test_ib09_approval_full_lifecycle_pending_delivered_acked_executed() -> None:
    from app.domains.devices.ws_hub import EdgeWsHub

    hub = EdgeWsHub()
    sent: list[dict[str, Any]] = []

    async def _send(frame: dict[str, Any]) -> None:
        sent.append(frame)

    async def _noop_close(_code: int, _reason: str) -> None:
        pass

    conn = await hub.register_connection(
        device_id=42,
        workspace_id=8,
        account_id=1,
        device_name="Dev-Laptop",
        send_json=_send,
        close_ws=_noop_close,
    )
    await hub.handle_hello(
        42,
        {
            "protocol_version": 2,
            "rpc_methods": ["sandbox_run"],
            "capabilities": ["docker", "source_disclosure_v1"],
        },
    )

    rpc_task = asyncio.create_task(
        hub.dispatch_rpc(
            workspace_id=8,
            device_id=42,
            method="sandbox_run",
            params={"task_kind": "sandbox.verify_code", "code": "print(1)", "purpose": "snippet_verify"},
        )
    )
    await asyncio.sleep(0.02)
    req_frame = next(f for f in sent if f.get("type") == "rpc_request")
    assert req_frame["connection_epoch"] == conn.connection_epoch
    request_id = req_frame["request_id"]

    rec = hub.register_ask_approval(
        42,
        {
            "approval_id": "appr_life_1",
            "request_id": request_id,
            "connection_epoch": conn.connection_epoch,
            "action_kind": "sandbox.verify_code",
            "target_summary": "snippet_verify",
        },
    )
    assert rec is not None and rec.status == "pending"

    # Step 1: User approves -> frame delivered -> status is "delivered" (NOT "executed"!)
    decided = await hub.decide_approval(workspace_id=8, approval_id="appr_life_1", decision="allow_once")
    assert decided["ok"] is True
    assert decided["status"] == "delivered"
    assert decided["executed"] is False
    assert decided["connection_epoch"] == conn.connection_epoch
    assert decided["delivered_at"] is not None
    assert decided["acked_at"] is None
    assert decided["executed_at"] is None

    decision_frame = next(f for f in sent if f.get("type") == "ask_approval_decision")
    assert decision_frame["approval_id"] == "appr_life_1"
    assert decision_frame["request_id"] == request_id
    assert decision_frame["connection_epoch"] == conn.connection_epoch

    # Replay of one-time approval must be rejected
    with pytest.raises(HTTPException) as replay_exc:
        await hub.decide_approval(workspace_id=8, approval_id="appr_life_1", decision="allow_once")
    assert replay_exc.value.status_code == 409
    assert replay_exc.value.detail["replay_allowed"] is False

    # Step 2: Stale-epoch ack is ignored; valid-epoch ack transitions delivered -> acked
    hub.handle_approval_ack(
        42,
        {"approval_id": "appr_life_1", "request_id": request_id, "connection_epoch": 999, "accepted": True},
    )
    assert rec.status == "delivered"
    hub.handle_approval_ack(
        42,
        {"approval_id": "appr_life_1", "request_id": request_id, "connection_epoch": conn.connection_epoch, "accepted": True},
    )
    assert rec.status == "acked"
    assert rec.acked_at is not None
    assert rec.executed_at is None

    # Step 3: Valid-epoch rpc_result transitions acked -> executed
    hub.handle_rpc_frame(
        42,
        {
            "type": "rpc_result",
            "request_id": request_id,
            "connection_epoch": conn.connection_epoch,
            "result": {"ok": True, "stdout": "1"},
        },
    )
    rpc_out = await asyncio.wait_for(rpc_task, timeout=2.0)
    assert rpc_out["ok"] is True
    assert rec.status == "executed"
    assert rec.executed_at is not None
    assert rec.serialize()["executed"] is True


@pytest.mark.asyncio
async def test_ib09_send_failure_marks_delivery_failed_and_never_replays() -> None:
    from app.domains.devices.ws_hub import EdgeWsHub

    hub = EdgeWsHub()
    sent_after_reconnect: list[dict[str, Any]] = []

    async def _broken_send(frame: dict[str, Any]) -> None:
        if frame.get("type") == "ask_approval_decision":
            raise ConnectionResetError("ws write failed mid-frame")

    async def _send_new(frame: dict[str, Any]) -> None:
        sent_after_reconnect.append(frame)

    async def _noop_close(_code: int, _reason: str) -> None:
        pass

    await hub.register_connection(
        device_id=43,
        workspace_id=9,
        account_id=1,
        device_name="Flaky-Box",
        send_json=_broken_send,
        close_ws=_noop_close,
    )
    rec = hub.register_ask_approval(
        43,
        {"approval_id": "appr_fail_1", "request_id": "rpc_f1", "connection_epoch": 1, "action_kind": "read_slices"},
    )
    assert rec is not None

    with pytest.raises(HTTPException) as exc_info:
        await hub.decide_approval(workspace_id=9, approval_id="appr_fail_1", decision="allow_once")
    assert exc_info.value.status_code == 502
    assert exc_info.value.detail["code"] == "APPROVAL_DELIVERY_FAILED"
    assert exc_info.value.detail["status"] == "delivery_failed"
    assert exc_info.value.detail["replay_allowed"] is False

    # Must NEVER stay "approved" or "executed", and must record real error cause
    assert rec.status == "delivery_failed"
    assert rec.status != "approved"
    assert rec.delivery_error and "ConnectionResetError" in rec.delivery_error
    assert hub.list_pending_approvals(9) == []

    # Reconnect (epoch 2) and retry deciding -> rejected 409, zero replay frames sent to epoch 2
    conn2 = await hub.register_connection(
        device_id=43,
        workspace_id=9,
        account_id=1,
        device_name="Flaky-Box",
        send_json=_send_new,
        close_ws=_noop_close,
    )
    assert conn2.connection_epoch == 2
    with pytest.raises(HTTPException) as retry_exc:
        await hub.decide_approval(workspace_id=9, approval_id="appr_fail_1", decision="allow_once")
    assert retry_exc.value.status_code == 409
    assert retry_exc.value.detail["status"] == "delivery_failed"
    assert sent_after_reconnect == []


@pytest.mark.asyncio
async def test_ib09_disconnect_after_delivered_marks_outcome_unknown() -> None:
    from app.domains.devices.ws_hub import EdgeWsHub

    hub = EdgeWsHub()

    async def _send(_frame: dict[str, Any]) -> None:
        pass

    async def _noop_close(_code: int, _reason: str) -> None:
        pass

    conn = await hub.register_connection(
        device_id=44,
        workspace_id=10,
        account_id=1,
        device_name="Drop-Midflight",
        send_json=_send,
        close_ws=_noop_close,
    )
    rec = hub.register_ask_approval(
        44,
        {"approval_id": "appr_drop_1", "request_id": "rpc_d1", "connection_epoch": 1},
    )
    assert rec is not None
    dec = await hub.decide_approval(workspace_id=10, approval_id="appr_drop_1", decision="allow_once")
    assert dec["status"] == "delivered"

    # Disconnect before execution completes -> outcome_unknown
    assert hub.unregister_connection(44, conn.conn_token) is True
    assert rec.status == "outcome_unknown"
    assert rec.serialize()["executed"] is False


@pytest.mark.asyncio
async def test_ib09_cli_daemon_rejects_mismatched_epoch_and_acks_valid_epoch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient
    from interviewbuddy_cli.state_db import ensure_ib_layout

    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    client = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url="http://127.0.0.1:8000",
        device_token="ib_dev_epoch_test_token",
        ask_timeout_seconds=5.0,
        enable_offline_drain=False,
        docker_probe=lambda: False,
    )
    sent: list[dict[str, Any]] = []

    async def _fake_send(payload: dict[str, Any]) -> None:
        sent.append(dict(payload))

    client._ws = object()
    monkeypatch.setattr(client, "_send_json", _fake_send)
    monkeypatch.setattr(client, "_schedule_offline_drain", lambda: None)

    await client._dispatch_incoming_frame({"type": "welcome", "device_id": 55, "connection_epoch": 3})
    assert client._connection_epoch == 3

    wait_task = asyncio.create_task(
        client._await_cross_device_ask_approval(
            request_id="rpc_abc",
            action_kind="read_slices",
            target_summary="demo.py:1-10",
            scope_key="repo:demo",
        )
    )
    await asyncio.sleep(0.02)
    ask_frame = next(f for f in sent if f.get("type") == "ask_approval_request")
    assert ask_frame["connection_epoch"] == 3
    appr_id = ask_frame["approval_id"]

    # Wrong connection_epoch (2 != 3) must be rejected and NOT resolve wait_task
    await client._dispatch_incoming_frame(
        {
            "type": "ask_approval_decision",
            "approval_id": appr_id,
            "request_id": "rpc_abc",
            "connection_epoch": 2,
            "decision": "allow_once",
        }
    )
    await asyncio.sleep(0.02)
    assert not wait_task.done()
    nack = next(f for f in sent if f.get("type") == "ask_approval_ack" and f.get("accepted") is False)
    assert nack["reason"] == "APPROVAL_EPOCH_MISMATCH"

    # Wrong request_id must also be rejected
    await client._dispatch_incoming_frame(
        {
            "type": "ask_approval_decision",
            "approval_id": appr_id,
            "request_id": "rpc_wrong",
            "connection_epoch": 3,
            "decision": "allow_once",
        }
    )
    await asyncio.sleep(0.02)
    assert not wait_task.done()

    # Matching epoch & request_id succeeds and sends accepted=True ack
    await client._dispatch_incoming_frame(
        {
            "type": "ask_approval_decision",
            "approval_id": appr_id,
            "request_id": "rpc_abc",
            "connection_epoch": 3,
            "decision": "allow_once",
        }
    )
    ok, err = await asyncio.wait_for(wait_task, timeout=2.0)
    assert ok is True and err is None
    ack = next(f for f in sent if f.get("type") == "ask_approval_ack" and f.get("accepted") is True)
    assert ack["connection_epoch"] == 3
    assert ack["request_id"] == "rpc_abc"


# ---------------------------------------------------------------------------
# IB-10: Remote deep_research rejected at API schema & Hub boundary
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib10_remote_deep_research_rejected_at_api_schema_and_hub_boundary() -> None:
    from app.api.v1.devices import DispatchEdgeRpcBody
    from app.domains.devices.ws_hub import EdgeWsHub
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DispatchEdgeRpcBody.model_validate({"method": "deep_research", "params": {"mode": "refresh_summary"}})

    hub = EdgeWsHub()
    res = await hub.dispatch_rpc(workspace_id=1, method="deep_research", params={"mode": "refresh_summary"})  # type: ignore[arg-type]
    assert res["ok"] is False
    assert res["error_code"] == "LOCAL_ACTION_REQUIRED"


# ---------------------------------------------------------------------------
# IB-11: Same-Origin CLI Artifacts & Checksum Manifest Without Repo Bind-Mount
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib11_prebuilt_readonly_artifacts_served_with_verified_sha256_without_repo_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.domains.devices import cli_artifacts
    from app.main import app

    artifacts_dir = tmp_path / "cli-artifacts"
    built_manifest = cli_artifacts.build_cli_artifacts_dir(artifacts_dir, repo_root=REPO_ROOT)
    assert (artifacts_dir / "manifest.json").is_file()
    assert (artifacts_dir / "interviewbuddy-codekit.tar.gz").is_file()
    assert (artifacts_dir / "interviewbuddy-cli.tar.gz").is_file()

    # Simulate a bare container image with ZERO `packages/` repo tree mounted!
    monkeypatch.setenv("CLI_ARTIFACTS_DIR", str(artifacts_dir))
    cli_artifacts.clear_artifact_caches()
    monkeypatch.setattr(
        cli_artifacts,
        "_resolve_selfhost_package_root",
        lambda *_a, **_kw: (_ for _ in ()).throw(FileNotFoundError("no repo bind-mount in container")),
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        r_manifest = await client.get("/downloads/edge-bundle-manifest.json")
        r_codekit = await client.get("/downloads/interviewbuddy-codekit.tar.gz")
        r_cli = await client.get("/downloads/interviewbuddy-cli.tar.gz")

    assert r_manifest.status_code == 200
    assert r_codekit.status_code == 200
    assert r_cli.status_code == 200
    manifest_body = r_manifest.json()
    assert manifest_body["combined_fingerprint"] == built_manifest["combined_fingerprint"]
    assert hashlib.sha256(r_codekit.content).hexdigest() == manifest_body["codekit_tarball_sha256"]
    assert hashlib.sha256(r_cli.content).hexdigest() == manifest_body["cli_tarball_sha256"]
    assert len(r_codekit.content) == manifest_body["codekit_tarball_bytes"]
    assert len(r_cli.content) == manifest_body["cli_tarball_bytes"]

    # Tampered artifact must fail closed on checksum verification
    tampered_path = artifacts_dir / "interviewbuddy-cli.tar.gz"
    tampered_path.write_bytes(tampered_path.read_bytes() + b"\x00")
    cli_artifacts.clear_artifact_caches()
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        cli_artifacts.load_verified_artifacts_from_dir(artifacts_dir)

    # Verify Dockerfile and docker-compose.yml wire explicit read-only artifacts directory
    dockerfile = (REPO_ROOT / "server" / "Dockerfile").read_text(encoding="utf-8")
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "CLI_ARTIFACTS_DIR=/app/dist/cli-artifacts" in dockerfile
    assert "COPY packages/cli ./packages/cli" in dockerfile
    assert "python -m app.domains.devices.cli_artifacts" in dockerfile
    assert "chmod -R a-w /app/dist/cli-artifacts" in dockerfile
    assert "CLI_ARTIFACTS_DIR:" in compose


# ---------------------------------------------------------------------------
# IB-12: Clean-Shell Installer Explicit Executable Path & CLI Docs Alignment
# ---------------------------------------------------------------------------


def test_ib12_clean_shell_installer_explicit_path_and_cli_docs_alignment(tmp_path: Path) -> None:
    from app.domains.devices.install_scripts import build_pairing_commands, render_install_ps1, render_install_sh
    from interviewbuddy_cli.main import _normalize_legacy_argv, build_parser

    origin = "https://interview-buddy.example"
    cmds = build_pairing_commands(pairing_code="654321", server_origin=origin)
    posix_cmd = cmds["cli_command_posix"]
    ps_cmd = cmds["cli_command_powershell"]

    # POSIX one-liner must invoke explicit path (never bare `interviewbuddy` after `| sh`)
    assert '"${IB_BIN_DIR:-$HOME/.local/bin}"/interviewbuddy pair 654321' in posix_cmd
    assert '"${IB_BIN_DIR:-$HOME/.local/bin}"/interviewbuddy daemon start' in posix_cmd
    assert "| sh && interviewbuddy " not in posix_cmd

    # PowerShell one-liner must bind explicit shim path with Set-Alias and zero && / ||
    assert "&&" not in ps_cmd and "||" not in ps_cmd
    assert "Set-Alias -Name interviewbuddy -Value $IbExe" in ps_cmd
    assert "interviewbuddy.cmd" in ps_cmd
    assert "interviewbuddy daemon start" in ps_cmd

    # Both scripts verify manifest SHA-256 and invoke explicit installed binary
    ps1 = render_install_ps1(server_origin=origin)
    sh = render_install_sh(server_origin=origin)
    assert "edge-bundle-manifest.json" in ps1 and "SHA-256 mismatch" in ps1
    assert "edge-bundle-manifest.json" in sh and "SHA-256 mismatch" in sh
    assert 'INSTALLED_BIN="$BIN_DIR/interviewbuddy"' in sh
    assert '"$INSTALLED_BIN" pair' in sh
    assert 'BIN_DIR="${IB_BIN_DIR:-$HOME/.local/bin}"' in sh

    # On Windows, verify explicit alias precedence over a stale binary earlier on PATH
    ps_exe = shutil.which("powershell.exe")
    if sys.platform == "win32" and ps_exe:
        old_dir = tmp_path / "stale_bin"
        new_dir = tmp_path / "fresh bin dir"
        old_dir.mkdir()
        new_dir.mkdir()
        (old_dir / "interviewbuddy.cmd").write_text("@echo off\r\necho STALE_BIN %*\r\n", encoding="ascii")
        (new_dir / "interviewbuddy.cmd").write_text("@echo off\r\necho FRESH_BIN %*\r\n", encoding="ascii")
        probe_script = (
            f"$env:PATH = '{old_dir};' + $env:PATH; "
            f"$env:IB_BIN_DIR = '{new_dir}'; "
            "$IbBin = if ($env:IB_BIN_DIR) { $env:IB_BIN_DIR } else { Join-Path $HOME '.local\\bin' }; "
            "$IbExe = Join-Path $IbBin 'interviewbuddy.cmd'; "
            "Set-Alias -Name interviewbuddy -Value $IbExe; "
            "interviewbuddy pair 654321 --server https://interview-buddy.example; "
            "if ($LASTEXITCODE -eq 0) { interviewbuddy daemon start }"
        )
        run = subprocess.run(
            [ps_exe, "-NoProfile", "-NonInteractive", "-Command", probe_script],
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert run.returncode == 0, run.stderr
        assert "FRESH_BIN pair 654321" in run.stdout
        assert "FRESH_BIN daemon start" in run.stdout
        assert "STALE_BIN" not in run.stdout

    # CLI docs alignment: verify README.md, README.en.md, docs/getting-started.md match real parser
    parser = build_parser()
    for rel_doc in ("README.md", "README.en.md", "docs/getting-started.md"):
        doc_text = (REPO_ROOT / rel_doc).read_text(encoding="utf-8")
        assert "interviewbuddy daemon start" in doc_text, f"{rel_doc} must document `interviewbuddy daemon start`"
        assert "interviewbuddy tasks " not in doc_text, f"{rel_doc} still contains retired `tasks` command"
        assert "interviewbuddy profile " not in doc_text, f"{rel_doc} still contains retired `profile` command"
        assert "interviewbuddy grill " not in doc_text, f"{rel_doc} still contains legacy `grill` command"
        # Every `interviewbuddy ...` command line inside shell code blocks must parse with build_parser()
        for block in re.findall(r"```shell\s*(.*?)```", doc_text, flags=re.S):
            for raw_line in block.splitlines():
                line = raw_line.strip()
                if not line.startswith("interviewbuddy "):
                    continue
                argv, legacy_mode = _normalize_legacy_argv(shlex.split(line)[1:])
                assert legacy_mode is None, f"Unexpected legacy CLI command in {rel_doc}: {line}"
                parsed = parser.parse_args(argv)
                assert parsed.command in {
                    "pair",
                    "daemon",
                    "model",
                    "agent",
                    "policy",
                    "research",
                    "curriculum",
                    "plugin",
                    "byok",
                    "mcp",
                    "selfhost",
                }
                # Never teach bare `interviewbuddy agent` without `doctor` as daemon startup
                if parsed.command == "agent":
                    assert parsed.query == ["doctor"], f"Unexpected bare `interviewbuddy agent` in {rel_doc}: {line}"


# ---------------------------------------------------------------------------
# IB-29: Offline CLI Artifact Helpers Decoupled from Server DB Initialization
# ---------------------------------------------------------------------------


def test_ib29_cli_artifacts_and_install_scripts_import_cleanly_without_db_env(tmp_path: Path) -> None:
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"DATABASE_URL", "API_TOKEN", "INTERVIEWBUDDY_SECRETS_KEY", "CAREERPILOT_SECRETS_KEY"}
    }
    clean_env["PYTHONPATH"] = str(SERVER_ROOT)
    out_dir = tmp_path / "offline-artifacts"

    script = (
        "import sys; "
        "from pathlib import Path; "
        "from app.domains.devices.install_scripts import build_pairing_commands, get_edge_bundle_manifest, render_install_ps1, render_install_sh; "
        "from app.domains.devices.cli_artifacts import build_cli_artifacts_dir; "
        "assert 'app.db' not in sys.modules, 'app.db eagerly imported!'; "
        "assert 'app.config' not in sys.modules, 'app.config eagerly imported!'; "
        "m = get_edge_bundle_manifest(); "
        "assert len(m['combined_fingerprint']) == 64; "
        "assert 'daemon start' in build_pairing_commands(pairing_code='112233')['cli_command_posix']; "
        "assert 'edge-bundle-manifest.json' in render_install_sh(); "
        "assert 'edge-bundle-manifest.json' in render_install_ps1(); "
        f"built = build_cli_artifacts_dir(Path({str(out_dir)!r}), repo_root=Path({str(REPO_ROOT)!r})); "
        "assert built['combined_fingerprint'] == m['combined_fingerprint']; "
        "print('OFFLINE_IB29_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    assert proc.returncode == 0, f"Offline import failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "OFFLINE_IB29_OK" in proc.stdout


# ---------------------------------------------------------------------------
# CLI-side IB-26: Honest Local Capability Probing (Docker & Git)
# ---------------------------------------------------------------------------


def test_ib26_cli_honest_docker_and_git_capability_probing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from interviewbuddy_cli import daemon_ws
    from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient, probe_docker_available
    from interviewbuddy_cli.state_db import ensure_ib_layout

    ib_home = ensure_ib_layout(tmp_path / "ib_home")

    # 1. When docker binary is missing -> probe returns False
    monkeypatch.setattr(daemon_ws.shutil, "which", lambda name: None if name == "docker" else "/usr/bin/git")
    assert probe_docker_available() is False

    # 2. When docker binary exists but daemon is stopped (non-zero exit) -> probe returns False
    monkeypatch.setattr(daemon_ws.shutil, "which", lambda _name: "/usr/bin/docker")
    monkeypatch.setattr(
        daemon_ws.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(args=["docker", "info"], returncode=1, stdout="", stderr="daemon stopped"),
    )
    assert probe_docker_available() is False

    # 3. When docker daemon responds with version -> probe returns True
    monkeypatch.setattr(
        daemon_ws.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(args=["docker", "info"], returncode=0, stdout="27.3.1\n", stderr=""),
    )
    assert probe_docker_available() is True

    # 4. hello frame omits sandbox_run and docker when unavailable
    client_no_docker = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url="http://127.0.0.1:8000",
        device_token="ib_dev_probe_token",
        docker_probe=lambda: False,
        git_probe=lambda: False,
    )
    hello_no_docker = client_no_docker._build_hello_frame()
    assert "sandbox_run" not in hello_no_docker["rpc_methods"]
    assert "docker" not in hello_no_docker["capabilities"]
    assert "git" not in hello_no_docker["capabilities"]

    # 5. hello frame advertises sandbox_run and docker only after positive probe
    client_with_docker = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url="http://127.0.0.1:8000",
        device_token="ib_dev_probe_token",
        docker_probe=lambda: True,
        git_probe=lambda: True,
    )
    hello_with_docker = client_with_docker._build_hello_frame()
    assert "sandbox_run" in hello_with_docker["rpc_methods"]
    assert "docker" in hello_with_docker["capabilities"]
    assert "git" in hello_with_docker["capabilities"]


def test_build_pairing_commands_granular_pypi_and_npm_flags(monkeypatch) -> None:
    from app.domains.devices.install_scripts import build_pairing_commands

    for var in ("IB_CLI_REGISTRY_PUBLISHED", "IB_CLI_PYPI_PUBLISHED", "IB_CLI_NPM_PUBLISHED"):
        monkeypatch.delenv(var, raising=False)

    # Default: no unpublished registry tabs advertised
    default_cmds = build_pairing_commands(pairing_code="112233", server_origin="https://interview-buddy.com")
    assert default_cmds["registry_published"] is False
    assert "cli_command_uvx" not in default_cmds
    assert "cli_command_npx" not in default_cmds

    # PyPI only: advertises uv (Python) with shell-portable newlines (no PowerShell 5.1-breaking &&), omits npx
    monkeypatch.setenv("IB_CLI_PYPI_PUBLISHED", "1")
    pypi_only = build_pairing_commands(pairing_code="112233", server_origin="https://interview-buddy.com")
    assert pypi_only["registry_published"] is True
    assert "cli_command_uvx" in pypi_only
    assert "cli_command_npx" not in pypi_only
    assert "uv tool install --upgrade interviewbuddy-cli" in pypi_only["cli_command_uvx"]
    assert "&&" not in pypi_only["cli_command_uvx"] and "||" not in pypi_only["cli_command_uvx"]

    # npm only: advertises npx, omits uv
    monkeypatch.delenv("IB_CLI_PYPI_PUBLISHED", raising=False)
    monkeypatch.setenv("IB_CLI_NPM_PUBLISHED", "1")
    npm_only = build_pairing_commands(pairing_code="112233", server_origin="https://interview-buddy.com")
    assert npm_only["registry_published"] is True
    assert "cli_command_npx" in npm_only
    assert "cli_command_uvx" not in npm_only
    assert "&&" not in npm_only["cli_command_npx"] and "||" not in npm_only["cli_command_npx"]

    # Legacy combined switch enables both
    monkeypatch.delenv("IB_CLI_NPM_PUBLISHED", raising=False)
    monkeypatch.setenv("IB_CLI_REGISTRY_PUBLISHED", "1")
    both = build_pairing_commands(pairing_code="112233", server_origin="https://interview-buddy.com")
    assert both["registry_published"] is True
    assert "cli_command_uvx" in both and "cli_command_npx" in both
