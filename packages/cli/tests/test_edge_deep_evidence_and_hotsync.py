"""TDD suite for Edge Daemon hot-sync, direct-first WSS, incremental deep scan, and live evidence subagent."""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import websockets

from interviewbuddy_cli.daemon_ws import (
    EdgeDaemonWsClient,
    _ws_connect_attempts,
    start_daemon_background,
)
from interviewbuddy_cli.edge_evidence_agent import (
    MAX_EVIDENCE_EXCERPT_LINES,
    MAX_EVIDENCE_TOTAL_EXCERPT_LINES,
    compute_incremental_scope,
    run_edge_deep_scan,
    run_edge_evidence_query,
)
from interviewbuddy_cli.local_agent import LocalLlmResponse, LocalLlmToolCall
from interviewbuddy_cli.local_policy import add_policy_root
from interviewbuddy_cli.state_db import ensure_ib_layout, save_config


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )
    return proc.stdout.strip()


def _init_demo_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app").mkdir(exist_ok=True)
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "app" / "policy.py").write_text(
        "def evaluate_gate(mode: str) -> bool:\n"
        "    if mode == 'strict':\n"
        "        return True\n"
        "    return False\n",
        encoding="utf-8",
    )
    (repo / "app" / "dispatcher.py").write_text(
        "from app.policy import evaluate_gate\n\n"
        "def dispatch_request(mode: str) -> str:\n"
        "    if evaluate_gate(mode):\n"
        "        return 'allowed'\n"
        "    return 'denied'\n",
        encoding="utf-8",
    )
    (repo / "app" / "unrelated.py").write_text(
        "def format_banner() -> str:\n"
        "    return 'hello'\n",
        encoding="utf-8",
    )
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def test_ws_connect_attempts_prefers_direct_before_proxy():
    attempts = _ws_connect_attempts("wss://www.interview-buddy.com/api/v1/devices/ws")
    assert len(attempts) == 2
    assert attempts[0].get("proxy") is None
    assert "proxy" not in attempts[1]

    loopback = _ws_connect_attempts("ws://127.0.0.1:8000/api/v1/devices/ws")
    assert len(loopback) == 1
    assert loopback[0].get("proxy") is None


def test_start_daemon_background_reports_already_running_hint(tmp_path: Path, monkeypatch):
    ib_home = ensure_ib_layout(tmp_path / "ib")
    import interviewbuddy_cli.daemon_ws as dws

    monkeypatch.setattr(
        dws,
        "read_daemon_state",
        lambda _p: {
            "running": True,
            "pid": 99999,
            "status": "running",
            "protocol_version": dws.PROTOCOL_VERSION,
            "code_fingerprint": "fp-same",
            "connected_at": "2026-12-17T08:14:44Z",
        },
    )
    monkeypatch.setattr(
        dws,
        "compute_installed_bundle_fingerprints",
        lambda: {"combined_fingerprint": "fp-same"},
    )
    out = start_daemon_background(ib_home)
    assert out["already_running"] is True
    assert "daemon restart" in out["hint"]


@pytest.mark.asyncio
async def test_daemon_watches_device_yaml_and_pushes_roots_sync_without_restart(tmp_path: Path):
    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo = tmp_path / "my-proj"
    repo.mkdir()
    (repo / "main.py").write_text("print('hi')\n", encoding="utf-8")

    received: list[dict[str, Any]] = []
    roots_synced = asyncio.Event()

    async def _handler(ws):
        await ws.send(json.dumps({"type": "welcome", "connection_epoch": 1}))
        async for raw in ws:
            msg = json.loads(raw)
            received.append(msg)
            if msg.get("type") == "hello":
                await ws.send(json.dumps({"type": "hello_ack", "connection_epoch": 1}))
            elif msg.get("type") == "roots_sync":
                await ws.send(json.dumps({"type": "roots_sync_ack", **msg}))
                if any("my-proj" in r for r in (msg.get("authorized_roots") or ())):
                    roots_synced.set()

    async with websockets.serve(_handler, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        save_config(ib_home, {"server_url": f"http://127.0.0.1:{port}", "device_id": 1})
        client = EdgeDaemonWsClient(
            ib_home=ib_home,
            server_url=f"http://127.0.0.1:{port}",
            device_token="ib_dev_test_token",
            enable_offline_drain=False,
            policy_watch_interval_s=0.15,
        )
        run_task = asyncio.create_task(client.run_forever())
        try:
            await client.wait_until_ready(timeout=5.0)
            hello = next(m for m in received if m.get("type") == "hello")
            assert hello["authorized_roots"] == []

            # Mutate device.yaml via CLI helper WITHOUT restarting daemon!
            add_policy_root(ib_home, str(repo))
            await asyncio.wait_for(roots_synced.wait(), timeout=3.0)
            sync_frames = [m for m in received if m.get("type") == "roots_sync"]
            assert any("my-proj" in r for r in sync_frames[-1]["authorized_roots"])
        finally:
            await client.close()
            run_task.cancel()
            try:
                await run_task
            except asyncio.CancelledError:
                pass


@pytest.mark.asyncio
async def test_edge_deep_scan_full_and_incremental_diff_with_1hop_and_fail_closed_no_key(tmp_path: Path):
    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo = tmp_path / "demo-agent"
    sha1 = _init_demo_repo(repo)
    add_policy_root(ib_home, str(repo))

    # 1. Fail-closed when no BYOK credentials exist (NO static fallback!)
    no_key_res = await run_edge_deep_scan(
        ib_home=ib_home,
        repo_root=repo,
        mode="full",
        allow_excerpts=True,
    )
    assert no_key_res["ok"] is False
    assert no_key_res["error_code"] == "BYOK_KEY_REQUIRED"

    # 2. Full deep scan with real multi-turn tool calls (reads slices & grounds citations)
    calls = 0

    async def _fake_deep_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(
                        id="tc1",
                        name="code_read_slices",
                        arguments={"slices": [{"path": "app/policy.py", "start_line": 1, "end_line": 4}, {"path": "app/dispatcher.py", "start_line": 1, "end_line": 6}]},
                    ),
                ),
                tokens_used=120,
                model="deepseek-test",
            )
        payload = {
            "summary": "基于策略门控的分发引擎。",
            "decisions": [
                {
                    "title": "严格模式门控校验",
                    "rationale": "dispatcher 调用 evaluate_gate 判断放行策略",
                    "tradeoff": "非 strict 模式一律拒绝",
                    "citations": [{"path": "app/dispatcher.py", "line_start": 3, "line_end": 6}],
                }
            ],
            "issues": [
                {
                    "title": "缺少模式白名单异常提示",
                    "detail": "非法 mode 静默返回 False，排错困难",
                    "status": "observed",
                    "followups": ["如何区分未知 mode 与明确拒绝？"],
                    "evidence": [{"path": "app/policy.py", "line_start": 1, "line_end": 4}],
                }
            ],
        }
        return LocalLlmResponse(ok=True, content=json.dumps(payload, ensure_ascii=False), tokens_used=180, model="deepseek-test")

    progress_events: list[dict[str, Any]] = []

    async def _on_prog(ev: dict[str, Any]) -> None:
        progress_events.append(ev)

    full_res = await run_edge_deep_scan(
        ib_home=ib_home,
        repo_root=repo,
        mode="full",
        allow_excerpts=True,
        llm_caller=_fake_deep_llm,
        progress_callback=_on_prog,
    )
    assert full_res["ok"] is True
    assert full_res["mode_used"] == "full"
    assert full_res["commit_sha"] == sha1
    assert full_res["card"]["phase"] == "deep"
    assert full_res["card"]["decisions"][0]["citations"][0]["excerpt"]
    assert any(ev.get("stage") == "mapping" for ev in progress_events)
    assert not any(ev.get("stage") == "indexing" for ev in progress_events)

    # 3a. A prior static `phase="fast"` card MUST NEVER short-circuit mode="auto" (anti-fake-AI gate!)
    fast_card = {**full_res["card"], "phase": "fast", "decisions": [], "weak_points": []}
    calls = 0
    auto_over_fast = await run_edge_deep_scan(
        ib_home=ib_home,
        repo_root=repo,
        mode="auto",
        base_commit_sha=sha1,
        previous_card=fast_card,
        allow_excerpts=True,
        llm_caller=_fake_deep_llm,
    )
    assert auto_over_fast["ok"] is True
    assert auto_over_fast["mode_used"] == "full"
    assert auto_over_fast["unchanged"] is False
    assert auto_over_fast["llm_calls"] > 0
    assert auto_over_fast["card"]["phase"] == "deep"

    # 3b. Incremental scan when NOTHING changed against a real `phase="deep"` card -> cache hit, 0 LLM calls!
    inc_noop = await run_edge_deep_scan(
        ib_home=ib_home,
        repo_root=repo,
        mode="incremental",
        base_commit_sha=sha1,
        previous_card=full_res["card"],
        allow_excerpts=False,
        llm_caller=_fake_deep_llm,
    )
    assert inc_noop["ok"] is True
    assert inc_noop["unchanged"] is True
    assert inc_noop["llm_calls"] == 0
    # Stripped cached excerpts when allow_excerpts=False
    assert not any(
        "excerpt" in c
        for d in inc_noop["card"].get("decisions") or ()
        for c in d.get("citations") or ()
    )

    # 4. Modify policy.py -> incremental scope must include policy.py + 1-hop dispatcher.py (NOT unrelated.py)
    (repo / "app" / "policy.py").write_text(
        "def evaluate_gate(mode: str) -> bool:\n"
        "    if mode in ('strict', 'audit'):\n"
        "        return True\n"
        "    return False\n",
        encoding="utf-8",
    )
    _git(repo, "add", "app/policy.py")
    _git(repo, "commit", "-m", "add audit mode")
    sha2 = _git(repo, "rev-parse", "HEAD")

    calls = 0
    inc_res = await run_edge_deep_scan(
        ib_home=ib_home,
        repo_root=repo,
        mode="incremental",
        base_commit_sha=sha1,
        previous_card=full_res["card"],
        allow_excerpts=True,
        llm_caller=_fake_deep_llm,
    )
    assert inc_res["ok"] is True
    assert inc_res["unchanged"] is False
    assert inc_res["mode_used"] == "incremental"
    assert inc_res["commit_sha"] == sha2
    assert "app/policy.py" in inc_res["impacted_files"]
    assert "app/dispatcher.py" in inc_res["impacted_files"]
    assert "app/unrelated.py" not in inc_res["impacted_files"]


@pytest.mark.asyncio
async def test_edge_evidence_query_grounds_citations_enforces_50_lines_and_blocks_hallucination(tmp_path: Path):
    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo = tmp_path / "ev-repo"
    _init_demo_repo(repo)
    add_policy_root(ib_home, str(repo))

    assert MAX_EVIDENCE_EXCERPT_LINES == 50
    assert MAX_EVIDENCE_TOTAL_EXCERPT_LINES == 150

    seen_prompts: list[str] = []
    step = 0

    async def _fake_ev_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal step
        step += 1
        if step == 1:
            seen_prompts.append(str(messages))
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(
                        id="ev1",
                        name="code_read_slices",
                        arguments={"slices": [{"path": "app/dispatcher.py", "start_line": 1, "end_line": 6}]},
                    ),
                ),
                tokens_used=90,
                model="deepseek-test",
            )
        # Include 1 real grounded citation AND 1 hallucinated unread citation -> hallucinated MUST be dropped!
        out = {
            "answer": "dispatch_request 通过调用 evaluate_gate(mode) 决定返回 allowed 或 denied。",
            "findings": [
                {
                    "claim": "dispatch_request 依赖 evaluate_gate 做放行校验",
                    "symbol": "dispatch_request",
                    "path": "app/dispatcher.py",
                    "line_start": 3,
                    "line_end": 6,
                },
                {
                    "claim": "伪造的未读文件结论",
                    "symbol": "fake_fn",
                    "path": "app/unrelated.py",
                    "line_start": 1,
                    "line_end": 2,
                },
            ],
        }
        return LocalLlmResponse(ok=True, content=json.dumps(out, ensure_ascii=False), tokens_used=110, model="deepseek-test")

    progs: list[dict[str, Any]] = []

    async def _on_prog(ev: dict[str, Any]) -> None:
        progs.append(ev)

    res = await run_edge_evidence_query(
        ib_home=ib_home,
        repo_root=repo,
        question="请求分发是怎么做权限门控的？",
        allow_excerpts=True,
        llm_caller=_fake_ev_llm,
        progress_callback=_on_prog,
    )
    assert res["ok"] is True
    assert res["llm_calls"] == 2
    # Compact RepoMap must be injected in prompt to bridge natural-language -> symbol gap!
    assert "app/dispatcher.py" in seen_prompts[0] and "evaluate_gate" in seen_prompts[0]
    # Only the actually-read citation survives grounding!
    assert len(res["citations"]) == 1
    assert res["citations"][0]["path"] == "app/dispatcher.py"
    assert res["citations"][0]["line_start"] == 3
    assert "evaluate_gate" in (res["citations"][0].get("excerpt") or "")
    assert res["dropped_ungrounded_count"] == 1
    assert any(p.get("stage") for p in progs)
