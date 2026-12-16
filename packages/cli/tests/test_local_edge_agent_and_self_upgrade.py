"""Comprehensive tests for Layer 1 deterministic self-upgrade & Layer 2 Local ReAct Edge Agent."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SERVER_ROOT = REPO_ROOT / "server"
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from interviewbuddy_cli.daemon_ws import (
    PROTOCOL_VERSION,
    SUPPORTED_RPC_METHODS,
    EdgeDaemonWsClient,
    read_daemon_state,
    start_daemon_background,
    write_daemon_state,
)
from interviewbuddy_cli.grill import run_research
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_agent import (
    LocalLlmResponse,
    LocalLlmToolCall,
    run_local_deep_research_agent,
    run_local_troubleshoot_agent,
)
from interviewbuddy_cli.local_agent_tools import LocalAgentContext, execute_local_tool
from interviewbuddy_cli.local_policy import set_policy_mode
from interviewbuddy_cli.privacy_guard import PRIVACY_BLOCKLIST_ERROR_CODE
from interviewbuddy_cli.runtime_upgrade import (
    PROCESS_COMBINED_FINGERPRINT,
    UpgradeIntegrityError,
    UpgradeSecurityError,
    build_same_origin_download_url,
    compute_installed_bundle_fingerprints,
    is_upgrade_in_cooldown,
    perform_same_origin_self_upgrade,
    record_upgrade_attempt,
    verify_and_extract_tarball,
)
from interviewbuddy_cli.state_db import ensure_ib_layout, save_config


def _make_tar_gz(entries: dict[str, bytes]) -> bytes:
    import gzip

    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tf:
            for name, data in sorted(entries.items()):
                info = tarfile.TarInfo(name=name)
                info.size = len(data)
                info.mode = 0o644
                info.mtime = 0
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_canonical_fingerprint_parity_between_server_and_cli() -> None:
    from app.domains.devices.install_scripts import build_local_package_tarball, get_edge_bundle_manifest

    srv_manifest = get_edge_bundle_manifest()
    cli_fps = compute_installed_bundle_fingerprints()

    assert len(srv_manifest["cli_fingerprint"]) == 64
    assert len(srv_manifest["codekit_fingerprint"]) == 64
    assert srv_manifest["cli_fingerprint"] == cli_fps["cli_fingerprint"]
    assert srv_manifest["codekit_fingerprint"] == cli_fps["codekit_fingerprint"]
    assert srv_manifest["combined_fingerprint"] == cli_fps["combined_fingerprint"]
    assert srv_manifest["combined_fingerprint"] == PROCESS_COMBINED_FINGERPRINT

    # Tarball determinism check
    build_local_package_tarball.cache_clear()
    tar1 = build_local_package_tarball("cli")
    build_local_package_tarball.cache_clear()
    tar2 = build_local_package_tarball("cli")
    assert tar1 == tar2
    assert hashlib.sha256(tar1).hexdigest() == srv_manifest["cli_tarball_sha256"]


def test_same_origin_url_and_tarball_integrity_and_traversal_guards(tmp_path: Path) -> None:
    url = build_same_origin_download_url("https://interview-buddy.com", "/downloads/interviewbuddy-cli.tar.gz")
    assert url == "https://interview-buddy.com/downloads/interviewbuddy-cli.tar.gz"

    with pytest.raises(UpgradeSecurityError):
        build_same_origin_download_url("ftp://evil.example", "/downloads/cli.tar.gz")
    with pytest.raises(UpgradeSecurityError):
        build_same_origin_download_url("https://interview-buddy.com", "/../evil.tar.gz")
    with pytest.raises(UpgradeSecurityError):
        build_same_origin_download_url("https://interview-buddy.com", "https://evil.example/cli.tar.gz")

    valid_tar = _make_tar_gz({"cli/pyproject.toml": b"[project]\nname='x'\n", "cli/interviewbuddy_cli/__init__.py": b""})
    good_sha = hashlib.sha256(valid_tar).hexdigest()

    # Tampered SHA-256 must fail closed
    with pytest.raises(UpgradeIntegrityError):
        verify_and_extract_tarball(valid_tar, expected_sha256="0" * 64, dest_root=tmp_path / "pkgs", expected_subdir="cli")

    # Traversal inside archive must fail closed
    evil_tar = _make_tar_gz({"cli/../escape.py": b"pwn", "cli/pyproject.toml": b"[project]\n"})
    evil_sha = hashlib.sha256(evil_tar).hexdigest()
    with pytest.raises(UpgradeSecurityError):
        verify_and_extract_tarball(evil_tar, expected_sha256=evil_sha, dest_root=tmp_path / "pkgs", expected_subdir="cli")

    # Valid archive extracts cleanly
    extracted = verify_and_extract_tarball(valid_tar, expected_sha256=good_sha, dest_root=tmp_path / "pkgs", expected_subdir="cli")
    assert (extracted / "pyproject.toml").is_file()


def test_self_upgrade_end_to_end_with_cooldown_and_same_origin_pin(tmp_path: Path) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    save_config(ib_home, {"server_url": "https://interview-buddy.test", "device_id": 7})

    ck_tar = _make_tar_gz({"codekit/pyproject.toml": b"[project]\nname='interviewbuddy-codekit'\n"})
    cli_tar = _make_tar_gz({"cli/pyproject.toml": b"[project]\nname='interviewbuddy-cli'\n"})
    manifest = {
        "protocol_version": 2,
        "combined_fingerprint": "a" * 64,
        "codekit_tarball_sha256": hashlib.sha256(ck_tar).hexdigest(),
        "cli_tarball_sha256": hashlib.sha256(cli_tar).hexdigest(),
    }

    seen_urls: list[str] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        if req.url.path == "/downloads/edge-bundle-manifest.json":
            return httpx.Response(200, json=manifest)
        if req.url.path == "/downloads/interviewbuddy-codekit.tar.gz":
            return httpx.Response(200, content=ck_tar)
        if req.url.path == "/downloads/interviewbuddy-cli.tar.gz":
            return httpx.Response(200, content=cli_tar)
        return httpx.Response(404)

    installed_paths: list[tuple[Path, Path]] = []

    def _fake_pip(ck_dir: Path, cli_dir: Path) -> dict[str, Any]:
        installed_paths.append((ck_dir, cli_dir))
        return {"ok": True, "mode": "no_deps_force_reinstall"}

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        res = perform_same_origin_self_upgrade(
            ib_home,
            http_client=client,
            pip_installer=_fake_pip,
        )
    assert res["ok"] is True
    assert res["upgraded"] is True
    assert res["needs_restart"] is True
    assert len(installed_paths) == 1
    assert all(u.startswith("https://interview-buddy.test/downloads/") for u in seen_urls)

    # Cooldown prevents infinite failure loops
    fail_fp = "b" * 64
    record_upgrade_attempt(ib_home, fail_fp, ok=False, error="simulated pip error")
    assert is_upgrade_in_cooldown(ib_home, fail_fp, cooldown_seconds=600) is True
    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        res_cd = perform_same_origin_self_upgrade(
            ib_home,
            expected_manifest={**manifest, "combined_fingerprint": fail_fp},
            http_client=client,
            pip_installer=_fake_pip,
        )
    assert res_cd["ok"] is False
    assert res_cd["error_code"] == "UPGRADE_COOLDOWN_ACTIVE"


def test_start_daemon_background_replaces_stale_v1_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    save_config(ib_home, {"server_url": "https://interview-buddy.test", "device_id": 1})
    # Simulate legacy v1 daemon.json (no code_fingerprint / protocol_version=1)
    write_daemon_state(
        ib_home,
        {
            "pid": 424242,
            "status": "running",
            "transport": "wss",
            "server_url": "https://interview-buddy.test",
        },
    )

    stopped_pids: list[int] = []
    spawned_cmds: list[list[str]] = []

    monkeypatch.setattr("interviewbuddy_cli.daemon_ws._is_pid_running", lambda pid: pid == 424242)

    def _fake_stop(home: Path) -> dict[str, Any]:
        st = read_daemon_state(home)
        stopped_pids.append(int(st["pid"]))
        out = {**st, "running": False, "status": "stopped"}
        write_daemon_state(home, out)
        return out

    class _FakeProc:
        pid = 999888

    def _fake_popen(cmd: list[str], **_kw: Any) -> _FakeProc:
        spawned_cmds.append(list(cmd))
        return _FakeProc()

    monkeypatch.setattr("interviewbuddy_cli.daemon_ws.stop_daemon", _fake_stop)
    monkeypatch.setattr("interviewbuddy_cli.daemon_ws.subprocess.Popen", _fake_popen)

    new_state = start_daemon_background(ib_home)
    assert stopped_pids == [424242]
    assert len(spawned_cmds) == 1
    assert new_state["pid"] == 999888
    assert new_state["protocol_version"] == PROTOCOL_VERSION
    assert new_state["code_fingerprint"] == PROCESS_COMBINED_FINGERPRINT


def test_installer_ps1_strict_ps51_ast_and_auto_restart() -> None:
    from app.domains.devices.install_scripts import render_install_ps1, render_install_sh

    ps1 = render_install_ps1(server_origin="https://interview-buddy.com")
    assert "&&" not in ps1
    assert "||" not in ps1
    assert "--no-deps" in ps1 and "--force-reinstall" in ps1
    assert "daemon restart" in ps1

    sh = render_install_sh(server_origin="https://interview-buddy.com")
    assert "--no-deps --force-reinstall" in sh
    assert "daemon restart" in sh

    if sys.platform == "win32":
        check = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "$err = $null; [System.Management.Automation.Language.Parser]::ParseInput($input, [ref]$null, [ref]$err) | Out-Null; if ($err.Count -gt 0) { $err | ForEach-Object { Write-Error $_.Message }; exit 1 }",
            ],
            input=ps1,
            text=True,
            capture_output=True,
            timeout=15,
        )
        assert check.returncode == 0, f"PS 5.1 AST parse error: {check.stderr}"


@pytest.mark.asyncio
async def test_local_tools_and_remote_maintenance_rejection(tmp_path: Path) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    set_policy_mode(ib_home, "global")

    # Corrupt index detection + clean_index repair
    bad_idx = ib_home / "index" / "wss_broken.sqlite"
    bad_idx.write_bytes(b"NOT_A_VALID_SQLITE_HEADER_123456")

    ctx_diag = LocalAgentContext(ib_home=ib_home, mode="remote_wss", allow_repair=True, allow_shell=True)
    probe = await execute_local_tool(ctx_diag, "probe_environment", {"probe": "index_health"})
    assert probe["ok"] is False
    assert "wss_broken.sqlite" in probe["corrupt_files"]

    repaired = await execute_local_tool(ctx_diag, "repair_local_state", {"action": "clean_index", "target": "broken"})
    assert repaired["error_code"] == "LOCAL_ACTION_REQUIRED"
    assert bad_idx.exists()
    ctx_diag.mode = "local_cli"
    repaired = await execute_local_tool(ctx_diag, "repair_local_state", {"action": "clean_index", "target": "broken"})
    assert repaired["ok"] is True
    assert "wss_broken.sqlite" in repaired["removed"]

    probe2 = await execute_local_tool(ctx_diag, "probe_environment", {"probe": "index_health"})
    assert probe2["ok"] is True

    # Privacy blocklist physically blocks .ssh registration even in global mode
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    reg_blocked = await execute_local_tool(ctx_diag, "register_local_repo", {"path": str(ssh_dir)})
    assert reg_blocked["ok"] is False
    assert reg_blocked["error_code"] == PRIVACY_BLOCKLIST_ERROR_CODE

    ctx_diag.mode = "remote_wss"
    # Remote commands are disabled, including when global policy and approval are present.
    no_cb = await execute_local_tool(
        ctx_diag,
        "run_local_command",
        {"argv": [sys.executable, "--version"], "reason": "Check python version"},
    )
    assert no_cb["ok"] is False
    assert no_cb["error_code"] == "LOCAL_ACTION_REQUIRED"

    # The remote boundary denies commands before any approval.
    approval_calls: list[str] = []

    async def _approve(kind: str, summary: str, _scope: str) -> tuple[bool, str | None]:
        approval_calls.append(f"{kind}:{summary}")
        return True, None

    ctx_with_cb = LocalAgentContext(
        ib_home=ib_home,
        mode="remote_wss",
        allow_repair=True,
        allow_shell=True,
        approval_callback=_approve,
    )
    blocked_rm = await execute_local_tool(
        ctx_with_cb,
        "run_local_command",
        {"argv": ["rm", "-rf", "/"], "reason": "bad"},
    )
    assert blocked_rm["ok"] is False
    assert blocked_rm["error_code"] == "LOCAL_ACTION_REQUIRED"
    assert approval_calls == []

    # Even a harmless command cannot use the removed remote command channel.
    ok_cmd = await execute_local_tool(
        ctx_with_cb,
        "run_local_command",
        {"argv": [sys.executable, "-c", "print('hello-edge')"], "reason": "Verify python runtime"},
    )
    assert ok_cmd["error_code"] == "LOCAL_ACTION_REQUIRED"
    assert approval_calls == []


@pytest.mark.asyncio
async def test_local_troubleshoot_agent_keyless_degraded_and_multiturn_react(tmp_path: Path) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    bad_idx = ib_home / "index" / "wss_squabble.sqlite"
    bad_idx.write_bytes(b"corrupted-sqlite-bytes")

    # 1. Keyless mode explicitly returns degraded_no_llm + real Tier 0 diagnostics
    degraded = await run_local_troubleshoot_agent(ib_home, "squabble 索引坏了无法扫描", allow_repair=True)
    assert degraded["generation_mode"] == "degraded_no_llm"
    assert degraded["degraded"] is True
    assert degraded["llm_calls"] == 0
    assert degraded["tokens_used"] == 0
    assert "wss_squabble.sqlite" in degraded["diagnostics"]["index_health"]["corrupt_files"]

    # 2. Multi-turn ReAct loop: inspect -> probe index -> repair clean_index -> re-verify -> final JSON
    step_num = 0

    async def _scripted_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal step_num
        step_num += 1
        if step_num == 1:
            assert any(t["function"]["name"] == "repair_local_state" for t in tools)
            return LocalLlmResponse(
                ok=True,
                tokens_used=120,
                model="test-react-model",
                tool_calls=(
                    LocalLlmToolCall(id="c1", name="probe_environment", arguments={"probe": "index_health"}),
                ),
            )
        if step_num == 2:
            last_tool_msg = messages[-1]["content"]
            assert "wss_squabble.sqlite" in last_tool_msg
            return LocalLlmResponse(
                ok=True,
                tokens_used=140,
                model="test-react-model",
                tool_calls=(
                    LocalLlmToolCall(
                        id="c2",
                        name="repair_local_state",
                        arguments={"action": "clean_index", "target": "squabble"},
                    ),
                ),
            )
        if step_num == 3:
            return LocalLlmResponse(
                ok=True,
                tokens_used=110,
                model="test-react-model",
                tool_calls=(
                    LocalLlmToolCall(id="c3", name="probe_environment", arguments={"probe": "index_health"}),
                ),
            )
        return LocalLlmResponse(
            ok=True,
            tokens_used=130,
            model="test-react-model",
            content=json.dumps(
                {
                    "root_cause": "Corrupted SQLite index wss_squabble.sqlite",
                    "diagnosis_evidence": ["PRAGMA quick_check failed on wss_squabble.sqlite"],
                    "actions_taken": ["Cleaned corrupt wss_squabble.sqlite via repair_local_state"],
                    "verified": True,
                    "summary": "已自动定位并清理损坏的 squabble 索引文件，复检通过。",
                    "next_steps": [],
                },
                ensure_ascii=False,
            ),
        )

    res = await run_local_troubleshoot_agent(
        ib_home,
        "squabble 扫描报数据库索引错误",
        allow_repair=True,
        llm_caller=_scripted_llm,
    )
    assert res["ok"] is True
    assert res["generation_mode"] == "llm_react"
    assert res["llm_calls"] == 4
    assert res["tokens_used"] == 500
    assert res["verified"] is True
    assert not bad_idx.exists()
    assert len(res["actions_taken"]) == 1
    assert res["actions_taken"][0]["tool"] == "repair_local_state"


@pytest.mark.asyncio
async def test_local_research_reads_skeletons_from_the_selected_repository(tmp_path: Path) -> None:
    repo = tmp_path / "book"
    repo.mkdir()
    (repo / "book.py").write_text("class OrderBook:\n    pass\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("class Other:\n    pass\n", encoding="utf-8")
    ctx = LocalAgentContext(ib_home=ensure_ib_layout(tmp_path / "home"), mode="local_cli", repo_root_override=repo)
    result = await execute_local_tool(ctx, "code_read_skeletons", {"paths": ["book.py", "../other.py"]})
    assert result["ok"], result
    assert [item["path"] for item in result["skeletons"]] == ["book.py"]
    assert result["skeletons"][0]["symbols"][0]["name"] == "OrderBook"


def test_local_deep_research_agent_multiturn_code_reading_via_run_research(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    repo = tmp_path / "mini_exchange"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "order_engine.py").write_text(
        "class OrderBook:\n"
        "    def __init__(self) -> None:\n"
        "        self.bids = []\n"
        "        self.asks = []\n\n"
        "    def match_limit_order(self, side: str, price: float, qty: int) -> dict:\n"
        "        if qty <= 0:\n"
        "            raise ValueError('qty must be positive')\n"
        "        return {'side': side, 'price': price, 'qty': qty}\n",
        encoding="utf-8",
    )

    turn = 0

    async def _code_react_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal turn
        turn += 1
        if turn == 1:
            names = {t["function"]["name"] for t in tools}
            assert {"code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text"} <= names
            return LocalLlmResponse(
                ok=True,
                tokens_used=150,
                model="test-code-react",
                tool_calls=(LocalLlmToolCall(id="r1", name="code_list_tree", arguments={"max_depth": 3}),),
            )
        if turn == 2:
            assert "src/order_engine.py" in messages[-1]["content"]
            return LocalLlmResponse(
                ok=True,
                tokens_used=180,
                model="test-code-react",
                tool_calls=(
                    LocalLlmToolCall(
                        id="r2",
                        name="code_read_slices",
                        arguments={"slices": [{"path": "src/order_engine.py", "start_line": 1, "end_line": 12}]},
                    ),
                ),
            )
        assert "match_limit_order" in messages[-1]["content"]
        return LocalLlmResponse(
            ok=True,
            tokens_used=220,
            model="test-code-react",
            content=json.dumps(
                {
                    "summary": "mini_exchange implements an in-memory OrderBook matching engine in src/order_engine.py.",
                    "decisions": [
                        {
                            "title": "In-memory OrderBook with positive-quantity validation",
                            "rationale": "OrderBook stores bids and asks in Python lists and validates qty > 0 in match_limit_order.",
                            "tradeoff": "List-based book lacks O(log N) price-time priority heap/tree indexing.",
                            "citations": [{"path": "src/order_engine.py", "line_start": 1, "line_end": 9}],
                        }
                    ],
                    "issues": [
                        {
                            "title": "No concurrency lock or price-time priority matching",
                            "detail": "match_limit_order returns the order dict directly without locking or crossing bids/asks.",
                            "status": "observed",
                            "followups": ["高并发撮合场景下如何避免竞态并把 O(N) 扫描优化到 O(log N)？"],
                            "evidence": [{"path": "src/order_engine.py", "line_start": 6, "line_end": 9}],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        )

    res = run_research(repo, ib_home=ib_home, deep=True, allow_excerpts=True, llm_caller=_code_react_llm)
    assert res["generation_mode"] == "llm"
    assert res["llm_calls"] == 3
    assert res["tokens_used"] == 550
    assert res["agent_mode"] == "local_react"
    assert res["grounding"]["verified_refs"] >= 2
    assert res["grounding"]["dropped_hallucinated_refs"] == 0
    assert any("OrderBook" in d["title"] for d in res["card"]["decisions"])
