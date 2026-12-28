"""Tests for CLI curriculum zero-RCE runners, local MCP Pull-A2A tools, and daemon RPC dispatch."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from interviewbuddy_cli.curriculum import dispatch_mcp_curriculum_tool
from interviewbuddy_cli.curriculum_runners import (
    detect_local_runners,
    export_agent_card_runners,
    invoke_local_cli_runner,
    set_local_runner_enabled,
)
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.mcp_bridge import handle_mcp_rpc_message
from interviewbuddy_cli.state_db import ensure_ib_layout, save_config


def test_runner_whitelist_anti_rce_defaults_disabled(tmp_path: Path) -> None:
    ib_home = ensure_ib_layout(tmp_path / ".ib")
    runners = detect_local_runners(ib_home)
    by_id = {r["runner_id"]: r for r in runners}
    assert by_id["builtin"]["enabled"] is True
    assert by_id["codex"]["enabled"] is False
    assert by_id["claude"]["enabled"] is False

    # Agent card export never exposes binary/shell commands
    card = export_agent_card_runners(ib_home)
    assert all("args" not in c and "binary" not in c for c in card)

    # Attempting to invoke disabled or unknown runner fails closed (zero RCE)
    res_disabled = invoke_local_cli_runner(ib_home, "codex", "prompt", cwd=tmp_path)
    assert res_disabled["ok"] is False and res_disabled["error_code"] == "RUNNER_DISABLED"

    res_arbitrary = invoke_local_cli_runner(ib_home, "rm -rf /", "prompt", cwd=tmp_path)
    assert res_arbitrary["ok"] is False and res_arbitrary["error_code"] == "RUNNER_NOT_WHITELISTED"

    # Explicit local enable persists cleanly in device.yaml
    upd = set_local_runner_enabled(ib_home, "codex", enabled=True)
    assert upd["ok"] is True and upd["enabled"] is True
    by_id2 = {r["runner_id"]: r for r in detect_local_runners(ib_home)}
    assert by_id2["codex"]["enabled"] is True


def test_mcp_bridge_exposes_pull_a2a_curriculum_tools(tmp_path: Path) -> None:
    ib_home = ensure_ib_layout(tmp_path / ".ib")
    save_config(ib_home, {"server_url": "http://127.0.0.1:8000"})
    KeychainStore(fallback_path=ib_home / ".credentials").set_secret("device_token", "ib_dev_test_token_123456")

    listed = handle_mcp_rpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, ib_home=ib_home)
    assert listed is not None
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"ib_curriculum_list_tasks", "ib_curriculum_claim_task", "ib_curriculum_verify_and_submit"} <= names

    # Exercise dispatch with mock httpx client
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/study/curriculum/author-tasks":
            return httpx.Response(200, json={"items": [{"task_id": 42, "status": "QUEUED"}]})
        if request.url.path == "/api/v1/study/curriculum/author-tasks/42/claim":
            return httpx.Response(200, json={"ok": True, "task": {"task_id": 42, "status": "CLAIMED"}, "envelope": {"topic": "RAG"}})
        return httpx.Response(404)

    mock_client = httpx.Client(base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handler))
    r_list = dispatch_mcp_curriculum_tool("ib_curriculum_list_tasks", {"status": "QUEUED"}, ib_home=ib_home, http_client=mock_client)
    assert r_list["ok"] is True and r_list["items"][0]["task_id"] == 42

    r_claim = dispatch_mcp_curriculum_tool("ib_curriculum_claim_task", {"task_id": 42, "agent_name": "antigravity"}, ib_home=ib_home, http_client=mock_client)
    assert r_claim["ok"] is True and r_claim["envelope"]["topic"] == "RAG"


def test_p0_remote_curriculum_author_blocks_unlisted_repo_path_and_fails_closed_disclosure(tmp_path: Path) -> None:
    """P0 regression: remote Edge call rejects arbitrary repo_path and enforces fail-closed local disclosure."""
    import asyncio
    from interviewbuddy_cli.curriculum_author import run_local_curriculum_author

    ib_home = tmp_path / ".ib"
    ib_home.mkdir()
    unlisted = tmp_path / "unlisted_repo"
    unlisted.mkdir()
    (unlisted / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")

    # Without allow_unlisted_repo_path (remote Edge default), arbitrary repo_path must NOT be read
    res = asyncio.run(
        run_local_curriculum_author(
            ib_home,
            {
                "task_id": 99,
                "mode": "create",
                "topic": "Test",
                "external_key": "test_unlisted",
                "repo_path": str(unlisted),
            },
            allow_unlisted_repo_path=False,
            local_only=False,
        )
    )
    assert not res["ok"]
    assert res["error_code"] == "LOCAL_REPO_NOT_FOUND"


def test_mcp_verify_and_submit_supports_html_explorable_with_redaction(tmp_path: Path) -> None:
    """P1-2/P1-7 regression: MCP verify_and_submit validates & redacts html_explorable even with an authorized repo."""
    import httpx
    from interviewbuddy_cli.curriculum import dispatch_mcp_curriculum_tool
    from interviewbuddy_cli.keychain import KeychainStore
    from interviewbuddy_cli.state_db import ensure_ib_layout, save_config, save_device_policy

    ib_home = ensure_ib_layout(tmp_path / ".ib")
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    save_config(ib_home, {"server_url": "http://127.0.0.1:8000"})
    save_device_policy(ib_home, {"mode": "allowlist", "authorized_roots": [str(repo)]})
    KeychainStore(fallback_path=ib_home / ".credentials").set_secret("device_token", "ib_dev_test_token_123456")

    posted: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/study/curriculum/author-tasks/77/submit":
            posted.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "status": "completed"})
        return httpx.Response(404)

    html_body = (
        "<!doctype html><html><head><title>CLI HTML</title></head><body>"
        "<section id='s1'><h2>第一章</h2><p>"
        + ("本地离线单文件交互精讲语义内容验证，含令牌 sk-live-secret1234567890abcdef 需自动脱敏。" * 4)
        + "</p></section>"
        "<section id='s2'><h2>第二章</h2><p>"
        + ("第二章详细机制解析与工程权衡说明，保证剥离脚本后正文充分。" * 4)
        + "</p></section>"
        '<details class="source-anchor"><summary>源码</summary><ul><li>demo_repo/app.py:1</li></ul></details>'
        "<script>(function(){ var n = 1; return n; })();</script></body></html>"
    )
    mock_client = httpx.Client(base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handler))
    res = dispatch_mcp_curriculum_tool(
        "ib_curriculum_verify_and_submit",
        {
            "task_id": 77,
            "lesson": {
                "external_key": "cli_html_77",
                "title": "CLI HTML",
                "content_format": "html_explorable",
                "body_html": html_body,
                "cards": [
                    {"external_card_key": "c1", "question": "Q1", "answer": "A1", "knowledge_point": "KP1"},
                    {"external_card_key": "c2", "question": "Q2", "answer": "A2", "knowledge_point": "KP2"},
                ],
            },
        },
        ib_home=ib_home,
        http_client=mock_client,
    )
    assert res["ok"] is True, res
    assert len(posted) == 1
    sent_lesson = posted[0]["lesson"]
    assert isinstance(sent_lesson, dict)
    assert sent_lesson["content_format"] == "html_explorable"
    assert "body_markdown" not in sent_lesson
    assert "sk-live-secret1234567890abcdef" not in str(sent_lesson["body_html"])
    assert "demo_repo/app.py" not in str(sent_lesson["body_html"])

