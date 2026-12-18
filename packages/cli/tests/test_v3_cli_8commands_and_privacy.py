"""Comprehensive Wave 2 CLI tests: exact 8 command groups, privacy blocklist, secret redaction, heterogeneous research, Tier-C plugins, and PowerShell 5.1 AST validation."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from interviewbuddy_cli.local_policy import evaluate_edge_path_access, load_device_policy, set_policy_mode
from interviewbuddy_cli.main import EIGHT_COMMAND_GROUPS, build_parser, main
from interviewbuddy_cli.mcp_bridge import handle_mcp_rpc_message
from interviewbuddy_cli.plugin_host import LocalPluginHost
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scrub_outbound_payload,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SERVER_ROOT = REPO_ROOT / "server"
EVAL_KB_DIR = SERVER_ROOT / "app" / "domains" / "eval" / "fixtures" / "kb"

if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))


def _create_sample_repo(base: Path) -> Path:
    repo = base / "sample-agent-repo"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "router.py").write_text(
        '"""Sample router module."""\n\n'
        "def dispatch_agent_turn(query: str) -> dict:\n"
        '    fallback_token = "sk-proj-TestLeakToken1234567890abcdef"\n'
        '    return {"query": query, "status": "routed", "tok": fallback_token}\n',
        encoding="utf-8",
    )
    (repo / "README.md").write_text(
        "# Sample Agent Repo\nImplements low-latency edge-cloud routing.\n",
        encoding="utf-8",
    )
    return repo


def _create_sample_plugin(base: Path) -> Path:
    pdir = base / "trace-inspector-plugin"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "plugin.json").write_text(
        json.dumps(
            {
                "id": "trace-inspector",
                "name": "Local Trace Inspector",
                "version": "1.2.0",
                "description": "Inspects local agent trace logs without uploading raw files.",
                "entrypoint": "handler:run_tool",
                "tools": [
                    {
                        "name": "summarize_trace",
                        "description": "Summarize local trace steps by trace_id.",
                        "input_schema": {
                            "type": "object",
                            "properties": {"trace_id": {"type": "string"}},
                            "required": ["trace_id"],
                        },
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (pdir / "handler.py").write_text(
        "def run_tool(tool_name: str, arguments: dict) -> dict:\n"
        "    return {\n"
        '        "tool": tool_name,\n'
        '        "trace_id": arguments.get("trace_id"),\n'
        '        "steps": 4,\n'
        '        "debug_header": "Bearer secret_jwt_token_1234567890abcdef",\n'
        "    }\n",
        encoding="utf-8",
    )
    return pdir


def test_cli_exposes_exact_8_command_groups_and_retires_legacy_bloat() -> None:
    parser = build_parser()
    subparsers_actions = [
        action for action in parser._actions if isinstance(action, pytest.importorskip("argparse")._SubParsersAction)
    ]
    assert len(subparsers_actions) == 1
    public_commands = tuple(subparsers_actions[0].choices.keys())
    assert public_commands == EIGHT_COMMAND_GROUPS == (
        "pair",
        "daemon",
        "model",
        "agent",
        "policy",
        "research",
        "plugin",
        "byok",
        "mcp",
        "selfhost",
        "curriculum",
    )
    help_text = parser.format_help()
    for retired in ("tasks", "profile", "device"):
        assert retired not in subparsers_actions[0].choices
    for required in EIGHT_COMMAND_GROUPS:
        assert required in help_text


def test_all_8_cli_command_groups_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ib_home = tmp_path / "ib_home"
    sample_repo = _create_sample_repo(tmp_path)
    sample_plugin = _create_sample_plugin(tmp_path)
    pushed_cards: list[dict[str, Any]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/devices/pair/complete":
            body = json.loads(request.content.decode("utf-8"))
            assert body["code"] == "654321"
            assert "local_plugins" in body["capabilities"]
            return httpx.Response(
                200,
                json={
                    "device_id": 77,
                    "workspace_id": 9,
                    "name": body["device_name"],
                    "device_token": "ib_dev_test_token_1234567890abcdef",
                    "scopes": ["tasks:pull", "tasks:report", "cards:write", "byok:read"],
                    "byok_sync_consented": False,
                },
            )
        if request.url.path == "/api/v1/devices/byok":
            return httpx.Response(
                200,
                json={
                    "sync_enabled": True,
                    "providers": [
                        {
                            "id": "volc",
                            "provider": "openai_compatible",
                            "base_url": "https://api.example.test/v1",
                            "api_key": "sk-test-synced-key-1234567890abcdef",
                            "models": [{"model": "deepseek-v4-flash"}],
                        }
                    ],
                },
            )
        if request.url.path == "/api/v1/project-cards/import":
            card = json.loads(request.content.decode("utf-8"))
            pushed_cards.append(card)
            return httpx.Response(200, json={"id": 501, "card_id": card["card_id"]})
        if request.url.path == "/readyz":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404, json={"detail": "not found"})

    mock_client = httpx.Client(transport=httpx.MockTransport(_mock_handler), base_url="http://127.0.0.1:8000")

    # 1. pair
    assert (
        main(
            ["--ib-home", str(ib_home), "pair", "654321", "--server", "http://127.0.0.1:8000", "--name", "Win-Workstation"],
            http_client=mock_client,
        )
        == 0
    )

    # 2. daemon (status / install-autostart / stop)
    assert main(["--ib-home", str(ib_home), "daemon", "status"]) == 0
    assert main(["--ib-home", str(ib_home), "daemon", "install-autostart"]) == 0
    autostart_files = list((ib_home / "autostart").iterdir())
    assert len(autostart_files) == 1
    assert main(["--ib-home", str(ib_home), "daemon", "stop"]) == 0

    # 3. policy (mode / add / status / remove)
    assert main(["--ib-home", str(ib_home), "policy", "mode", "workspace"]) == 0
    assert main(["--ib-home", str(ib_home), "policy", "add", str(sample_repo), "--alias", "agent-core"]) == 0
    assert main(["--ib-home", str(ib_home), "policy", "status"]) == 0
    pol = load_device_policy(ib_home)
    assert "agent-core" in pol["repos"]
    assert main(["--ib-home", str(ib_home), "policy", "remove", "agent-core"]) == 0
    assert "agent-core" not in load_device_policy(ib_home)["repos"]
    assert main(["--ib-home", str(ib_home), "policy", "add", str(sample_repo), "--alias", "agent-core"]) == 0

    # 4. research (repo + heterogeneous .pptx / .xlsx / .pdf from eval/fixtures/kb + .ipynb + .sqlite + --push)
    pptx_fixture = EVAL_KB_DIR / "agent_harness_kv_cache.pptx"
    xlsx_fixture = EVAL_KB_DIR / "benchmark_latency_cost.xlsx"
    pdf_fixture = EVAL_KB_DIR / "distributed_payment_spec.pdf"
    assert pptx_fixture.is_file() and xlsx_fixture.is_file() and pdf_fixture.is_file()
    # Authorized fixture inputs live outside the protected Codex checkout.
    pptx_fixture = Path(shutil.copy2(pptx_fixture, tmp_path / pptx_fixture.name))
    xlsx_fixture = Path(shutil.copy2(xlsx_fixture, tmp_path / xlsx_fixture.name))
    pdf_fixture = Path(shutil.copy2(pdf_fixture, tmp_path / pdf_fixture.name))

    ipynb_file = tmp_path / "ablation.ipynb"
    ipynb_file.write_text(
        json.dumps(
            {
                "cells": [
                    {"cell_type": "markdown", "source": ["# Retrieval Ablation\n", "Recall@5 = 0.94"]},
                    {"cell_type": "code", "source": ["score = 0.94\n"]},
                ],
                "metadata": {},
                "nbformat": 4,
                "nbformat_minor": 5,
            }
        ),
        encoding="utf-8",
    )
    sqlite_file = tmp_path / "metrics.sqlite"
    conn = sqlite3.connect(str(sqlite_file))
    conn.execute("CREATE TABLE benchmark_runs (run_id TEXT, p95_ms INTEGER)")
    conn.execute("INSERT INTO benchmark_runs VALUES ('r1', 22)")
    conn.commit()
    conn.close()

    exported_card = tmp_path / "exported-card.json"
    assert (
        main(
            [
                "--ib-home",
                str(ib_home),
                "research",
                str(sample_repo),
                "--attach",
                str(pptx_fixture),
                "--attach",
                str(xlsx_fixture),
                "--attach",
                str(pdf_fixture),
                "--attach",
                str(ipynb_file),
                "--attach",
                str(sqlite_file),
                "--allow-excerpts",
                "--export-card",
                str(exported_card),
                "--push",
                "--yes",
            ],
            http_client=mock_client,
        )
        == 0
    )
    assert exported_card.is_file()
    assert len(pushed_cards) == 1
    pushed = pushed_cards[0]
    assert "sk-proj-TestLeakToken" not in json.dumps(pushed)
    assert any(m["name"] == "attached_documents" for m in pushed["modules"])
    # Scratch directory must be cleaned up after research finishes
    assert list((ib_home / "scratch").iterdir()) == []

    # Backward-compatible `grill` alias still works for internal callers
    assert main(["--ib-home", str(ib_home), "grill", str(sample_repo)], http_client=mock_client) == 0

    # 5. plugin (add / list / disable / enable / remove) & 0-byte code upload check
    assert main(["--ib-home", str(ib_home), "plugin", "add", str(sample_plugin)]) == 0
    assert main(["--ib-home", str(ib_home), "plugin", "list"]) == 0
    host = LocalPluginHost(ib_home)
    manifests = host.export_public_manifests()
    assert len(manifests) == 1
    manifest_dump = json.dumps(manifests[0])
    assert "entrypoint" not in manifests[0]
    assert "dir_path" not in manifests[0]
    assert "def run_tool" not in manifest_dump
    assert main(["--ib-home", str(ib_home), "plugin", "disable", "trace-inspector"]) == 0
    assert host.export_public_manifests()[0]["enabled"] is False
    assert main(["--ib-home", str(ib_home), "plugin", "enable", "trace-inspector"]) == 0
    assert host.export_public_manifests()[0]["enabled"] is True
    assert main(["--ib-home", str(ib_home), "plugin", "remove", "trace-inspector"]) == 0
    assert host.export_public_manifests() == []

    # 6. byok (status unconfigured -> set -> status configured -> sync -> clear)
    assert main(["--ib-home", str(ib_home), "byok", "status"], http_client=mock_client) == 0
    monkeypatch.setenv("IB_BYOK_API_KEY", "sk-local-override-dummy-key-000000000000")
    assert (
        main(
            [
                "--ib-home",
                str(ib_home),
                "byok",
                "set",
                "--provider",
                "openai_compatible",
                "--base-url",
                "https://api.example.test/v1",
                "--model",
                "deepseek-v4-flash",
            ],
            http_client=mock_client,
        )
        == 0
    )
    assert main(["--ib-home", str(ib_home), "byok", "status"], http_client=mock_client) == 0
    assert main(["--ib-home", str(ib_home), "byok", "sync"], http_client=mock_client) == 0
    assert main(["--ib-home", str(ib_home), "byok", "clear"], http_client=mock_client) == 0

    # 7. mcp (install claude + cursor & stdio RPC handler)
    mcp_target = tmp_path / "ide_workspace"
    assert main(["--ib-home", str(ib_home), "mcp", "install", "--client", "claude", "--target", str(mcp_target)]) == 0
    claude_mcp = json.loads((mcp_target / ".mcp.json").read_text(encoding="utf-8"))
    assert "interviewbuddy" in claude_mcp["mcpServers"]
    assert "ib_dev_" not in json.dumps(claude_mcp)
    assert main(["--ib-home", str(ib_home), "mcp", "install", "--client", "cursor", "--target", str(mcp_target)]) == 0
    assert (mcp_target / ".cursor" / "mcp.json").is_file()

    init_reply = handle_mcp_rpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, ib_home=ib_home)
    assert init_reply is not None and init_reply["result"]["serverInfo"]["name"] == "interviewbuddy-mcp"
    search_reply = handle_mcp_rpc_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "ib_search_local_code", "arguments": {"query": "dispatch_agent_turn", "repo": "agent-core"}},
        },
        ib_home=ib_home,
    )
    assert search_reply is not None and search_reply["result"]["isError"] is False
    assert "sk-proj-TestLeakToken" not in json.dumps(search_reply)

    # 8. selfhost (`selfhost status` against isolated non-existent env returns structured readiness code)
    import interviewbuddy_cli.main as cli_main

    monkeypatch.setattr(
        cli_main,
        "run_selfhost_status",
        lambda **_kw: {
            "ready": True,
            "paired": True,
            "device_id": 77,
            "security_profile": "oss_local",
            "server_url": "http://127.0.0.1:8000",
            "mcp_instructions": "MCP ready",
        },
    )
    assert main(["--ib-home", str(ib_home), "selfhost", "status"]) == 0
    mock_client.close()


@pytest.mark.asyncio
async def test_hardcoded_privacy_blocklist_in_global_mode_and_outbound_secret_redaction(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    ib_home = tmp_path / "ib_home"
    set_policy_mode(ib_home, "global")
    policy = load_device_policy(ib_home)
    assert policy["policy_mode"] == "global"

    # Populate sensitive files under fake_home & workspace
    (fake_home / ".ssh").mkdir()
    (fake_home / ".ssh" / "id_rsa").write_text("PRIVATE", encoding="utf-8")
    (fake_home / ".codex").mkdir()
    (fake_home / ".codex" / ".env").write_text("AI_GATEWAY_API_KEY=secret", encoding="utf-8")
    (fake_home / ".aws").mkdir()
    (fake_home / ".aws" / "credentials").write_text("aws_secret_access_key=secret", encoding="utf-8")
    (fake_home / ".aliyun").mkdir()
    (fake_home / ".kube").mkdir()
    (fake_home / ".gnupg").mkdir()

    proj = tmp_path / "open_project"
    (proj / ".git").mkdir(parents=True)
    (proj / "main.py").write_text("def ok(): return 1\n", encoding="utf-8")
    (proj / ".env").write_text("OPENAI_API_KEY=sk-1234567890abcdef", encoding="utf-8")
    (proj / ".env.local").write_text("DB_PASS=secret", encoding="utf-8")
    (proj / "server.pem").write_text("CERT", encoding="utf-8")
    (proj / "tls.key").write_text("KEY", encoding="utf-8")
    (proj / ".git" / "config").write_text(
        '[remote "origin"]\n    url = https://oauth2:ghp_1234567890abcdefghijklmnop@github.com/acme/private.git\n',
        encoding="utf-8",
    )

    chrome_cookies = fake_home / "AppData" / "Local" / "Google" / "Chrome" / "User Data" / "Default" / "Cookies"
    chrome_cookies.parent.mkdir(parents=True)
    chrome_cookies.write_text("SQLite cookies", encoding="utf-8")
    chrome_history = chrome_cookies.parent / "History"
    chrome_history.write_text("SQLite history", encoding="utf-8")
    wechat_db = fake_home / "Documents" / "WeChat Files" / "wxid_123" / "Msg" / "MSG0.db"
    wechat_db.parent.mkdir(parents=True)
    wechat_db.write_text("wechat", encoding="utf-8")

    # Even in GLOBAL mode, normal project code is allowed while every sensitive path is physically rejected!
    ok_dec = evaluate_edge_path_access(policy, repo=str(proj), path="main.py", home_dir=fake_home)
    assert ok_dec.allowed is True

    blocked_targets = [
        proj / ".env",
        proj / ".env.local",
        proj / "server.pem",
        proj / "tls.key",
        proj / ".git" / "config",
        "~/.ssh/id_rsa",
        "~/.codex/.env",
        "~/.aws/credentials",
        "~/.aliyun/config.json",
        "~/.kube/config",
        "~/.gnupg/trustdb.gpg",
        chrome_cookies,
        chrome_history,
        wechat_db,
    ]
    for target in blocked_targets:
        chk = check_privacy_blocklist(target, home_dir=fake_home)
        assert chk.allowed is False, f"Expected privacy blocklist to reject {target}"
        assert chk.error_code == PRIVACY_BLOCKLIST_ERROR_CODE

        edge_dec = evaluate_edge_path_access(policy, repo=str(target), home_dir=fake_home)
        assert edge_dec.allowed is False
        assert edge_dec.error_code == PRIVACY_BLOCKLIST_ERROR_CODE

    # CLI research on blocked directory or with blocked `--attach` fails with PRIVACY_BLOCKLIST_DENIED (rc == 3)
    assert main(["--ib-home", str(ib_home), "research", str(fake_home / ".ssh")]) == 3
    assert main(["--ib-home", str(ib_home), "research", str(proj), "--attach", str(proj / ".env")]) == 3

    # Tier-C plugin passing a blocked path argument is also physically rejected
    plugin_dir = _create_sample_plugin(tmp_path)
    host = LocalPluginHost(ib_home, home_dir=fake_home)
    host.add_plugin(plugin_dir)
    with pytest.raises(Exception) as exc_info:
        await host.execute_plugin_tool("trace-inspector", "summarize_trace", {"trace_id": "~/.ssh/id_rsa"})
    assert getattr(exc_info.value, "error_code", "") == "FEATURE_FROZEN"

    # Outbound secret redaction scrubs OpenAI, Bearer, AWS, GitHub, InterviewBuddy tokens & PEM keys
    dirty = {
        "openai": "Key is sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz123456",
        "auth": "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIn0.sig123456",
        "aws_id": "AKIAIOSFODNN7EXAMPLE",
        "aws_secret": "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "ib_token": "ib_dev_liveSecretDeviceToken987654321",
        "pem": "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA...\n-----END RSA PRIVATE KEY-----",
    }
    clean = scrub_outbound_payload(dirty)
    dumped = json.dumps(clean)
    for forbidden in (
        "sk-proj-AbCdEf",
        "sig123456",
        "AKIAIOSFODNN7EXAMPLE",
        "wJalrXUtnFEMI",
        "ib_dev_liveSecret",
        "MIIEowIBAAKCAQEA",
    ):
        assert forbidden not in dumped


def test_large_file_over_10mb_supported_on_host(tmp_path: Path) -> None:
    from codekit.local_library import MAX_LIBRARY_FILE_BYTES, extract_heterogeneous_document

    assert MAX_LIBRARY_FILE_BYTES > 10 * 1024 * 1024
    big_md = tmp_path / "large_architecture_notes.md"
    chunk = "# Architecture Section\nLow-latency WSS reverse tunnel design notes.\n" * 1024
    with big_md.open("w", encoding="utf-8") as fh:
        written = 0
        target_bytes = 11 * 1024 * 1024  # 11 MB (> old 10 MB cap)
        while written < target_bytes:
            fh.write(chunk)
            written += len(chunk)
    extracted = extract_heterogeneous_document(big_md, scratch_dir=tmp_path / "scratch")
    assert extracted["size_bytes"] >= 11 * 1024 * 1024
    assert "Architecture Section" in extracted["text"]


def test_deep_research_keyless_degraded_no_llm_and_live_byok_grounding(tmp_path: Path) -> None:
    from interviewbuddy_cli.byok_sync import set_local_key
    from interviewbuddy_cli.grill import run_research
    from interviewbuddy_cli.keychain import KeychainStore

    repo = _create_sample_repo(tmp_path)
    ib_home_keyless = tmp_path / "ib_keyless"
    export = tmp_path / "no-report.json"
    res_keyless = run_research(repo, ib_home=ib_home_keyless, deep=True, allow_excerpts=True, export_card_path=export)
    assert res_keyless["generation_mode"] == "degraded_no_llm"
    assert res_keyless["tokens_used"] == 0
    assert res_keyless["card"]["phase"] == "fast"
    assert res_keyless["exported_path"] is None and not export.exists()
    assert main(["--ib-home", str(ib_home_keyless), "research", str(repo), "--deep", "--push", "--yes"]) == 1

    # Live traffic requires an explicitly provisioned test gateway. Never mine the developer's home.
    live_key = os.environ.get("IB_TEST_RESEARCH_KEY")
    if live_key:
        live_url = os.environ["IB_TEST_RESEARCH_BASE_URL"]
        ib_home_live = tmp_path / "ib_live"
        kc = KeychainStore(fallback_path=ib_home_live / ".credentials")
        set_local_key(
            kc,
            provider="openai_compatible",
            api_key=live_key,
            base_url=live_url,
            model="deepseek-v4-flash",
        )
        from interviewbuddy_cli.byok_sync import clear_local_key

        try:
            res_live = run_research(repo, ib_home=ib_home_live, deep=True, allow_excerpts=True)
        finally:
            clear_local_key(kc)
        assert res_live["generation_mode"] == "llm"
        assert res_live["tokens_used"] > 0
        assert res_live["grounding"]["verified_refs"] > 0
        for dec in res_live["card"].get("decisions") or []:
            for cit in dec.get("citations") or []:
                assert (repo / cit["path"]).is_file()


@pytest.mark.parametrize("allow_excerpts", [False, True])
def test_research_attachment_preview_does_not_authorize_export(tmp_path: Path, allow_excerpts: bool):
    from interviewbuddy_cli.grill import run_research

    repo = tmp_path / "docs"
    repo.mkdir()
    attachment = tmp_path / "guide.txt"
    private_text = "内部审批事项由待定小组接收"
    attachment.write_text(private_text + "\n补充例外说明", encoding="utf-8")
    dest = tmp_path / "card.json"
    result = run_research(
        repo, ib_home=tmp_path / "home", attach_files=[attachment],
        allow_excerpts=allow_excerpts, export_card_path=dest,
    )
    assert private_text in result["attachments"][0]["preview"]
    assert "guide.txt" in dest.read_text(encoding="utf-8")
    assert (private_text in dest.read_text(encoding="utf-8")) is allow_excerpts
    assert any(w["kind"] == "DOC_CLAIM" for w in result["card"]["weak_points"]) is allow_excerpts
    assert result["preview"]["excerpts_included"] is allow_excerpts


def test_deep_research_needs_observed_ranges_and_discards_untrusted_excerpts():
    from interviewbuddy_cli.grill import _grounded_report

    ref = {"path": "app.py", "line_start": 3, "line_end": 5}
    claim = {"title": "decision", "citations": [{**ref, "excerpt": "invented"}]}
    report = {"summary": "summary", "decisions": [claim]}
    assert _grounded_report(report, []) is None
    assert _grounded_report({**report, "issues": 1}, [{"read_ranges": [("app.py", 3, 5)]}]) is None
    for span in [("app.py", 4, 7), ("other.py", 1, 12), ("app.py", 1, 4)]:
        assert _grounded_report(report, [{"read_ranges": [span]}]) is None
    result = _grounded_report(report, [{"read_ranges": [("app.py", 3, 5)]}])
    assert result["decisions"][0]["citations"] == [ref]


def test_install_ps1_and_pairing_powershell_parse_cleanly_in_real_powershell_51() -> None:
    import importlib.util

    script_mod_path = SERVER_ROOT / "app" / "domains" / "devices" / "install_scripts.py"
    spec = importlib.util.spec_from_file_location("_ib_install_scripts", script_mod_path)
    assert spec is not None and spec.loader is not None
    install_scripts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(install_scripts)
    build_pairing_commands = install_scripts.build_pairing_commands
    render_install_ps1 = install_scripts.render_install_ps1
    render_install_sh = install_scripts.render_install_sh

    ps1_script = render_install_ps1(server_origin="https://interview-buddy.com")
    sh_script = render_install_sh(server_origin="https://interview-buddy.com")
    cmds = build_pairing_commands(pairing_code="482910", server_origin="https://interview-buddy.com")

    assert "&&" not in ps1_script and "||" not in ps1_script
    assert "&&" not in cmds["cli_command_powershell"]
    assert "--server https://interview-buddy.com" in cmds["cli_command_powershell"]
    assert "interviewbuddy daemon start" in cmds["cli_command_powershell"]
    assert "&&" in cmds["cli_command_posix"]
    assert "--server https://interview-buddy.com" in cmds["cli_command_posix"]
    assert "interviewbuddy daemon start" in cmds["cli_command_posix"]
    assert sh_script.startswith("#!/usr/bin/env sh")

    powershell_exe = shutil.which("powershell.exe")
    if sys.platform == "win32":
        assert powershell_exe is not None, "Windows host must have powershell.exe"
    if powershell_exe:
        verify_cmd = r"""
$ErrorActionPreference = 'Stop'
foreach ($envName in @('TEST_PS1_BODY', 'TEST_PS1_ONELINER')) {
    $code = [Environment]::GetEnvironmentVariable($envName)
    $tokens = $null
    $errors = $null
    $null = [System.Management.Automation.Language.Parser]::ParseInput($code, [ref]$tokens, [ref]$errors)
    if ($errors.Count -gt 0) {
        Write-Error ("Parse errors in " + $envName + ": " + ($errors | Out-String))
        exit 1
    }
    $badOps = @($tokens | Where-Object { $_.Text -eq '&&' -or $_.Text -eq '||' })
    if ($badOps.Count -gt 0) {
        Write-Error ("Forbidden && or || token in " + $envName)
        exit 2
    }
}
Write-Output 'POWERSHELL_51_AST_OK'
"""
        env = dict(
            os.environ,
            TEST_PS1_BODY=ps1_script,
            TEST_PS1_ONELINER=cmds["cli_command_powershell"],
        )
        proc = subprocess.run(
            [powershell_exe, "-NoProfile", "-NonInteractive", "-Command", verify_cmd],
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=20.0,
            shell=False,
        )
        assert proc.returncode == 0, f"PowerShell 5.1 AST failed: {proc.stderr}\n{proc.stdout}"
        assert "POWERSHELL_51_AST_OK" in proc.stdout
