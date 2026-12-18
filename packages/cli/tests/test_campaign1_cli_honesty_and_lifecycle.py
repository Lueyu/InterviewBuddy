"""Campaign 1B-1 TDD tests for CLI & Codekit tool honesty, WSS lifecycle, and cross-platform git hygiene."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import websockets

from codekit.card_builder import validate_project_card_v1
from codekit.fast_repo import _is_git_repo, _subproc_kwargs, fast_grep_repo, list_repo_safe_files
from interviewbuddy_cli import auth_ladder, daemon_ws, device_agent
from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient
from interviewbuddy_cli.device_agent import (
    DeviceAgentWorker,
    _handle_project_deep_dive,
    _handle_project_refresh_card,
)
from interviewbuddy_cli.edge_evidence_agent import run_edge_evidence_query
from interviewbuddy_cli.local_agent import (
    AgentBudgetFuse,
    LocalLlmResponse,
    LocalLlmToolCall,
    run_local_react_loop,
    run_local_troubleshoot_agent,
)
from interviewbuddy_cli.local_agent_tools import LocalAgentContext
from interviewbuddy_cli.local_policy import LocalPolicyDecision, add_policy_root
from interviewbuddy_cli.state_db import ensure_ib_layout, load_device_policy, save_config, save_device_policy


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_sample_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "service.py").write_text(
        '"""Sample service."""\n\n\ndef compute_score(x: int) -> int:\n    return x * 2\n',
        encoding="utf-8",
    )
    (root / "README.md").write_text("# Sample Repo\nFor campaign 1B-1 tests.\n", encoding="utf-8")
    return root


# ── T2-01 / T3-01 & T3-06: daemon_ws.py epoch echo, stale-send guard, task & recv_task cleanup ──


@pytest.mark.asyncio
async def test_daemon_ws_rpc_echoes_connection_epoch_on_stream_result_and_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    save_config(ib_home, {"server_url": "http://127.0.0.1:9999", "device_id": 7})
    client = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url="http://127.0.0.1:9999",
        device_token="ib_dev_test_token",
        enable_offline_drain=False,
    )

    sent_frames: list[dict[str, Any]] = []

    class _FakeWs:
        async def send(self, raw: str) -> None:
            sent_frames.append(json.loads(raw))

        async def close(self) -> None:
            return None

    client._ws = _FakeWs()
    client._connection_epoch = 4
    client._local_connect_seq = 2

    async def _fake_llm_ok(_kc, *, params, send_stream_delta, timeout):
        await send_stream_delta({"content": "chunk-1"})
        await send_stream_delta({"content": "chunk-2"})
        return {"content": "chunk-1chunk-2", "usage": {"total_tokens": 5}}

    monkeypatch.setattr(daemon_ws, "execute_local_llm_rpc", _fake_llm_ok)
    await client._handle_rpc_request(
        {
            "type": "rpc_request",
            "request_id": "req_llm_ok",
            "method": "llm_complete",
            "connection_epoch": 4,
            "params": {"model": "test"},
        }
    )

    llm_frames = [f for f in sent_frames if f.get("request_id") == "req_llm_ok"]
    assert [f["type"] for f in llm_frames] == ["rpc_stream", "rpc_stream", "rpc_result"]
    assert all(f.get("connection_epoch") == 4 for f in llm_frames)

    # llm_complete error path also echoes connection_epoch
    async def _fake_llm_err(_kc, *, params, send_stream_delta, timeout):
        return {"_rpc_error": True, "error_code": "LOCAL_LLM_UNAVAILABLE", "message": "down"}

    monkeypatch.setattr(daemon_ws, "execute_local_llm_rpc", _fake_llm_err)
    await client._handle_rpc_request(
        {
            "type": "rpc_request",
            "request_id": "req_llm_err",
            "method": "llm_complete",
            "connection_epoch": 4,
            "params": {"model": "test"},
        }
    )
    err_frame = next(f for f in sent_frames if f.get("request_id") == "req_llm_err")
    assert err_frame["type"] == "rpc_error"
    assert err_frame.get("connection_epoch") == 4

    # Unsupported method & local-only method & exception errors echo connection_epoch
    await client._handle_rpc_request(
        {"type": "rpc_request", "request_id": "req_bad_method", "method": "no_such_rpc", "connection_epoch": 4, "params": {}}
    )
    await client._handle_rpc_request(
        {"type": "rpc_request", "request_id": "req_local_only", "method": "self_upgrade", "connection_epoch": 4, "params": {}}
    )

    async def _boom(_req_id: str, _params: Any) -> dict[str, Any]:
        raise ValueError("boom-value")

    monkeypatch.setattr(client, "_rpc_local_diagnose", _boom)
    await client._handle_rpc_request(
        {"type": "rpc_request", "request_id": "req_exc", "method": "local_diagnose", "connection_epoch": 4, "params": {}}
    )

    for rid in ("req_bad_method", "req_local_only", "req_exc"):
        frame = next(f for f in sent_frames if f.get("request_id") == rid)
        assert frame["type"] == "rpc_error"
        assert frame.get("connection_epoch") == 4


@pytest.mark.asyncio
async def test_daemon_ws_aborts_stale_epoch_and_disconnected_outbound_rpc_sends(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    save_config(ib_home, {"server_url": "http://127.0.0.1:9999", "device_id": 7})
    client = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url="http://127.0.0.1:9999",
        device_token="ib_dev_test_token",
        enable_offline_drain=False,
    )

    new_ws_frames: list[dict[str, Any]] = []

    class _RecordingWs:
        def __init__(self, sink: list[dict[str, Any]]) -> None:
            self._sink = sink

        async def send(self, raw: str) -> None:
            self._sink.append(json.loads(raw))

        async def close(self) -> None:
            return None

    # Case A: Reconnect happens mid-RPC -> stale RPC must NOT send anything on the new connection!
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow_rpc(_req_id: str, _params: Any) -> dict[str, Any]:
        started.set()
        await release.wait()
        return {"ok": True, "value": "stale"}

    monkeypatch.setattr(client, "_rpc_local_diagnose", _slow_rpc)
    old_ws_frames: list[dict[str, Any]] = []
    client._ws = _RecordingWs(old_ws_frames)
    client._connection_epoch = 1
    client._local_connect_seq = 1

    rpc_task = asyncio.create_task(
        client._handle_rpc_request(
            {"type": "rpc_request", "request_id": "req_stale", "method": "local_diagnose", "connection_epoch": 1, "params": {}}
        )
    )
    await asyncio.wait_for(started.wait(), timeout=2.0)

    # Simulate reconnect to epoch 2, seq 2
    client._ws = _RecordingWs(new_ws_frames)
    client._connection_epoch = 2
    client._local_connect_seq = 2
    release.set()
    await asyncio.wait_for(rpc_task, timeout=2.0)

    assert old_ws_frames == []
    assert new_ws_frames == []

    # Case B: Disconnect (_ws = None) mid-RPC followed by exception -> must NOT crash with RuntimeError!
    started2 = asyncio.Event()
    release2 = asyncio.Event()

    async def _slow_failing_rpc(_req_id: str, _params: Any) -> dict[str, Any]:
        started2.set()
        await release2.wait()
        raise ValueError("downstream exploded after disconnect")

    monkeypatch.setattr(client, "_rpc_local_diagnose", _slow_failing_rpc)
    client._ws = _RecordingWs(new_ws_frames)
    client._connection_epoch = 3
    client._local_connect_seq = 3

    rpc_task2 = asyncio.create_task(
        client._handle_rpc_request(
            {"type": "rpc_request", "request_id": "req_disc_exc", "method": "local_diagnose", "connection_epoch": 3, "params": {}}
        )
    )
    await asyncio.wait_for(started2.wait(), timeout=2.0)
    client._ws = None
    client._connection_epoch = None
    client._local_connect_seq = 4
    release2.set()
    # Must complete cleanly without raising RuntimeError("WebSocket is not connected")
    await asyncio.wait_for(rpc_task2, timeout=2.0)
    assert new_ws_frames == []


@pytest.mark.asyncio
async def test_daemon_ws_disconnect_and_close_cancel_inflight_rpc_tasks_and_recv_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    port = _find_free_port()
    save_config(ib_home, {"server_url": f"http://127.0.0.1:{port}", "device_id": 9})

    rpc_started = asyncio.Event()
    rpc_cancelled = asyncio.Event()
    drop_conn = asyncio.Event()

    async def _ws_handler(ws: Any) -> None:
        await ws.send(json.dumps({"type": "welcome", "connection_epoch": 1}))
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("type") == "hello":
                await ws.send(json.dumps({"type": "hello_ack", "connection_epoch": 1}))
                await ws.send(
                    json.dumps(
                        {
                            "type": "rpc_request",
                            "request_id": "req_hang",
                            "method": "local_diagnose",
                            "connection_epoch": 1,
                            "params": {},
                        }
                    )
                )
                await asyncio.wait_for(rpc_started.wait(), timeout=5.0)
                await drop_conn.wait()
                await ws.close()
                return

    async with websockets.serve(_ws_handler, "127.0.0.1", port):
        client = EdgeDaemonWsClient(
            ib_home=ib_home,
            server_url=f"http://127.0.0.1:{port}",
            device_token="ib_dev_test_token",
            enable_offline_drain=False,
            reconnect_base_seconds=5.0,
        )

        async def _hanging_rpc(_req_id: str, _params: Any) -> dict[str, Any]:
            rpc_started.set()
            try:
                await asyncio.sleep(60.0)
                return {"ok": True}
            except asyncio.CancelledError:
                rpc_cancelled.set()
                raise

        monkeypatch.setattr(client, "_rpc_local_diagnose", _hanging_rpc)

        run_task = asyncio.create_task(client.run_forever())
        try:
            await asyncio.wait_for(rpc_started.wait(), timeout=5.0)
            assert "req_hang" in client._rpc_tasks
            # Drop server connection -> run_forever finally MUST cancel & await in-flight _rpc_tasks!
            drop_conn.set()
            await asyncio.wait_for(rpc_cancelled.wait(), timeout=5.0)
            # Wait briefly for finally block to finish clearing _rpc_tasks
            for _ in range(30):
                if not client._rpc_tasks:
                    break
                await asyncio.sleep(0.02)
            assert client._rpc_tasks == {}
        finally:
            await client.close()
            run_task.cancel()
            with suppress(asyncio.CancelledError):
                await run_task

    # Verify close() also cancels & awaits both _rpc_tasks and _active_tasks
    client2 = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url=f"http://127.0.0.1:{port}",
        device_token="ib_dev_test_token",
        enable_offline_drain=False,
    )
    t_rpc = asyncio.create_task(asyncio.sleep(60.0))
    t_active = asyncio.create_task(asyncio.sleep(60.0))
    client2._rpc_tasks["r1"] = t_rpc
    client2._active_tasks.add(t_active)
    await client2.close()
    assert t_rpc.cancelled()
    assert t_active.cancelled()
    assert client2._rpc_tasks == {}
    assert len(client2._active_tasks) == 0

    # Verify _connect_and_serve cancels & awaits recv_task when cancelled mid-recv!
    recv_started = asyncio.Event()
    recv_cancelled = asyncio.Event()

    class _FakeConnectWs:
        async def send(self, _data: str) -> None:
            return None

        async def recv(self) -> str:
            recv_started.set()
            try:
                await asyncio.sleep(60.0)
                return "{}"
            except asyncio.CancelledError:
                recv_cancelled.set()
                raise

        async def close(self) -> None:
            return None

    class _FakeConnectCM:
        async def __aenter__(self) -> _FakeConnectWs:
            return _FakeConnectWs()

        async def __aexit__(self, *_args: Any) -> None:
            return None

    monkeypatch.setattr(daemon_ws.websockets, "connect", lambda *a, **kw: _FakeConnectCM())
    client3 = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url=f"http://127.0.0.1:{port}",
        device_token="ib_dev_test_token",
        enable_offline_drain=False,
    )
    serve_task = asyncio.create_task(client3._connect_and_serve())
    await asyncio.wait_for(recv_started.wait(), timeout=2.0)
    serve_task.cancel()
    with suppress(asyncio.CancelledError):
        await serve_task
    assert recv_cancelled.is_set()


# ── T2-02: local_agent.py & edge_evidence_agent.py finalize failure honesty & schema hint ──


@pytest.mark.asyncio
async def test_local_react_loop_finalize_failure_returns_ok_false_and_propagates_to_troubleshoot(
    tmp_path: Path,
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    ctx = LocalAgentContext(ib_home=ib_home, mode="local_cli", allow_repair=False, allow_shell=False)

    # Case A: require_json_final=True and finalize returns empty string -> ok=False, FINALIZE_EMPTY_OUTPUT
    async def _empty_llm(_messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LocalLlmResponse:
        return LocalLlmResponse(ok=True, content="   ", tokens_used=15, model="empty-model")

    res_empty = await run_local_react_loop(
        ctx,
        system_prompt="Return JSON.",
        user_prompt="Analyze.",
        tool_names=(),
        max_steps=1,
        llm_caller=_empty_llm,
        require_json_final=True,
    )
    assert res_empty["ok"] is False
    assert res_empty.get("error") == "FINALIZE_EMPTY_OUTPUT"

    # Case B: require_json_final=True, finalize fails with LLM error -> ok=False, preserves finalize_error
    step_b = 0

    async def _err_on_finalize_llm(_messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal step_b
        step_b += 1
        if step_b == 1:
            return LocalLlmResponse(ok=True, content="not json yet", tokens_used=20, model="m")
        return LocalLlmResponse(ok=False, error="upstream 503", model="m")

    res_err = await run_local_react_loop(
        ctx,
        system_prompt="Return JSON.",
        user_prompt="Analyze.",
        tool_names=(),
        max_steps=1,
        llm_caller=_err_on_finalize_llm,
        require_json_final=True,
    )
    assert res_err["ok"] is False
    assert "FINALIZE_LLM_ERROR" in str(res_err.get("error") or "")
    assert "upstream 503" in str(res_err.get("finalize_error") or "")

    # Case C: run_local_troubleshoot_agent propagates ok=False when finalize fails
    ts_calls = 0

    async def _ts_fail_finalize_llm(_messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal ts_calls
        ts_calls += 1
        if ts_calls == 1:
            # First step triggers tool call, hitting max_steps=1 -> triggers graceful finalize
            return LocalLlmResponse(
                ok=True,
                tool_calls=(LocalLlmToolCall(id="t1", name="inspect_daemon_runtime", arguments={}),),
                tokens_used=30,
                model="ts-model",
            )
        return LocalLlmResponse(ok=False, error="finalize gateway timeout", model="ts-model")

    ts_res = await run_local_troubleshoot_agent(
        ib_home,
        "diagnose issue",
        allow_repair=False,
        max_steps=1,
        llm_caller=_ts_fail_finalize_llm,
    )
    assert ts_res["ok"] is False
    assert ts_res["verified"] is False
    assert "finalize gateway timeout" in str(ts_res.get("error") or "")


@pytest.mark.asyncio
async def test_edge_evidence_query_fails_closed_on_finalize_failure_empty_and_uses_evidence_schema_hint(
    tmp_path: Path,
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo = _make_sample_repo(tmp_path / "ev_repo")
    add_policy_root(ib_home, str(repo))

    # Case A: Finalize fails with LLM error -> ok=False, error_code="EVIDENCE_FINALIZE_FAILED"
    turn_a = 0

    async def _fail_finalize(_messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal turn_a
        turn_a += 1
        if turn_a == 1:
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(
                        id="r1",
                        name="code_read_slices",
                        arguments={"slices": [{"path": "src/service.py", "start_line": 1, "end_line": 5}]},
                    ),
                ),
                tokens_used=40,
                model="ev-model",
            )
        if turn_a == 2:
            return LocalLlmResponse(ok=True, content="plain prose without json", tokens_used=20, model="ev-model")
        return LocalLlmResponse(ok=False, error="rate_limited_429", model="ev-model")

    res_fail = await run_edge_evidence_query(
        ib_home=ib_home,
        repo_root=repo,
        question="How does compute_score work?",
        llm_caller=_fail_finalize,
    )
    assert res_fail["ok"] is False
    assert res_fail["error_code"] == "EVIDENCE_FINALIZE_FAILED"
    assert "rate_limited_429" in (str(res_fail.get("finalize_error") or "") + str(res_fail.get("message") or ""))

    # Case B: Valid JSON with empty answer & only hallucinated (dropped) findings -> fail closed!
    turn_b = 0

    async def _empty_grounded(_messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal turn_b
        turn_b += 1
        return LocalLlmResponse(
            ok=True,
            content=json.dumps(
                {
                    "answer": "   ",
                    "findings": [
                        {"claim": "hallucinated", "path": "src/service.py", "line_start": 1, "line_end": 5},
                    ],
                }
            ),
            tokens_used=30,
            model="ev-model",
        )

    res_empty = await run_edge_evidence_query(
        ib_home=ib_home,
        repo_root=repo,
        question="How does compute_score work?",
        llm_caller=_empty_grounded,
    )
    assert res_empty["ok"] is False
    assert res_empty["error_code"] == "EVIDENCE_FINALIZE_FAILED"

    # Case C: Repair retry prompt uses evidence schema hint `(answer, findings)` instead of deep-scan hint
    seen_repair_prompts: list[str] = []
    turn_c = 0

    async def _repair_probe(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal turn_c
        turn_c += 1
        if turn_c == 1:
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(
                        id="s1",
                        name="code_read_slices",
                        arguments={"slices": [{"path": "src/service.py", "start_line": 1, "end_line": 5}]},
                    ),
                ),
                tokens_used=40,
                model="ev-model",
            )
        if turn_c == 2:
            # Non-JSON prose triggers graceful finalize
            return LocalLlmResponse(ok=True, content="prose answer round 2", tokens_used=20, model="ev-model")
        if turn_c == 3:
            # Still prose on finalize -> triggers targeted JSON repair retry
            return LocalLlmResponse(ok=True, content="still prose round 3", tokens_used=20, model="ev-model")
        seen_repair_prompts.append(str(messages[-1].get("content") or ""))
        return LocalLlmResponse(
            ok=True,
            content=json.dumps(
                {
                    "answer": "compute_score 返回 x * 2。",
                    "findings": [
                        {
                            "claim": "compute_score doubles x",
                            "symbol": "compute_score",
                            "path": "src/service.py",
                            "line_start": 4,
                            "line_end": 5,
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            tokens_used=30,
            model="ev-model",
        )

    res_repair = await run_edge_evidence_query(
        ib_home=ib_home,
        repo_root=repo,
        question="How does compute_score work?",
        max_wall_seconds=300.0,  # ensures finalize_timeout >= 30s so JSON repair runs
        llm_caller=_repair_probe,
    )
    assert res_repair["ok"] is True
    assert len(seen_repair_prompts) == 1
    assert "(answer, findings)" in seen_repair_prompts[0]
    assert "(summary, modules, decisions, issues)" not in seen_repair_prompts[0]


# ── T2-06: device_agent.py explicit degraded_no_llm disclosure ────────────────


def test_device_agent_deterministic_fallbacks_disclose_degraded_no_llm_without_breaking_card_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo = _make_sample_repo(tmp_path / "repo")
    decision = LocalPolicyDecision(
        allowed=True,
        action="execute",
        reason_code="OK",
        message="ok",
        scope_key="repo:demo",
        resolved_repo_path=repo,
        allow_excerpts=False,
    )
    dummy_ctx = SimpleNamespace(ib_home=ib_home)

    # 1. _handle_project_deep_dive explicitly marks degraded_no_llm
    dd_res = _handle_project_deep_dive(
        {"id": "t_dd", "kind": "project.deep_dive", "params": {"repo": "demo", "question": "compute_score"}},
        decision,
        dummy_ctx,  # type: ignore[arg-type]
    )
    assert dd_res["generation_mode"] == "degraded_no_llm"
    assert dd_res["degraded"] is True

    # 2. _handle_project_refresh_card(phase="deep") marks degraded_no_llm & keeps project_card strictly valid
    deep_res = _handle_project_refresh_card(
        {"id": "t_ref_deep", "kind": "project.refresh_card", "params": {"repo": "demo", "phase": "deep"}},
        decision,
        dummy_ctx,  # type: ignore[arg-type]
    )
    assert deep_res["generation_mode"] == "degraded_no_llm"
    assert deep_res["degraded"] is True
    validate_project_card_v1(deep_res["project_card"])
    assert "generation_mode" not in deep_res["project_card"]
    assert "degraded" not in deep_res["project_card"]

    # 3. _handle_project_refresh_card(phase="fast") stays Phase-1 fast without fake degraded flag
    fast_res = _handle_project_refresh_card(
        {"id": "t_ref_fast", "kind": "project.refresh_card", "params": {"repo": "demo", "phase": "fast"}},
        decision,
        dummy_ctx,  # type: ignore[arg-type]
    )
    assert fast_res.get("degraded") is not True
    validate_project_card_v1(fast_res["project_card"])

    # 4. _handle_source_import_url deterministic deep card marks degraded_no_llm in returned payload
    from codekit.git_fetch import GitFetchResult

    pol = load_device_policy(ib_home)
    pol["repository_import_grants"] = [
        {
            "url": "https://github.com/org/demo.git",
            "transfer_scope": "source",
            "purpose": "source_analysis",
            "server_url": "https://api.example.com",
        }
    ]
    save_device_policy(ib_home, pol)

    uploaded_cards: list[dict[str, Any]] = []

    def _transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/project-cards/import":
            uploaded_cards.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "id": 1})

    monkeypatch.setattr(
        device_agent,
        "evaluate_host_policy",
        lambda url, **_kw: SimpleNamespace(allowed=True, host="github.com", reason_code="OK", message="ok"),
    )
    monkeypatch.setattr(
        device_agent,
        "hardened_git_clone",
        lambda url, dest_dir, **_kw: GitFetchResult(
            url=url,
            local_path=repo,
            commit_sha="deadbeef" * 5,
            branch="main",
            file_count=2,
            total_bytes=128,
            resolved_ips=("93.184.216.34",),
        ),
    )
    http_client = httpx.Client(transport=httpx.MockTransport(_transport), base_url="https://api.example.com")
    try:
        imp_ctx = device_agent.DeviceTaskContext(
            ib_home=ib_home,
            state_db=SimpleNamespace(),  # type: ignore[arg-type]
            keychain=SimpleNamespace(),  # type: ignore[arg-type]
            policy=pol,
            server_url="https://api.example.com",
            device_token="ib_dev_tok",
            client=http_client,
            task={
                "id": "dt_imp_deg",
                "kind": "source.import_url",
                "params": {"url": "https://github.com/org/demo.git"},
                "lease_token": "lt_12345678",
                "fencing_token": 1,
            },
        )
        imp_res = device_agent._handle_source_import_url(
            imp_ctx.task,
            SimpleNamespace(allowed=True, allow_excerpts=False, scope_key="host:github.com"),  # type: ignore[arg-type]
            imp_ctx,
        )
    finally:
        http_client.close()

    assert imp_res["generation_mode"] == "degraded_no_llm"
    assert imp_res["degraded"] is True
    validate_project_card_v1(imp_res["project_card"])
    assert len(uploaded_cards) == 1
    assert "generation_mode" not in uploaded_cards[0]


# ── T2-11: Headless mailbox drain fails fast on prompt_confirm tasks ─────────


@pytest.mark.asyncio
async def test_headless_mailbox_drain_rejects_prompt_confirm_immediately_with_local_approval_required(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo = _make_sample_repo(tmp_path / "repo")
    pol = load_device_policy(ib_home)
    pol["repos"]["demo"] = {"path": str(repo), "allow_excerpts": False, "test_commands": {}}
    save_device_policy(ib_home, pol)

    # Case A: fail_fast_on_uninteractive_confirm=True -> immediate /reject with LOCAL_APPROVAL_REQUIRED
    events_fast: list[tuple[str, str, dict[str, Any] | None]] = []
    q_fast = [
        {
            "id": "dt_ask_1",
            "kind": "project.scan",
            "params": {"repo": "demo"},
            "lease_token": "lt_headless_1",
            "fencing_token": 1,
        }
    ]

    def _handler_fast(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else None
        events_fast.append((req.method, req.url.path, body))
        if req.url.path == "/api/v1/devices/tasks/next":
            return httpx.Response(200, json={"task": q_fast.pop(0) if q_fast else None})
        return httpx.Response(200, json={"ok": True})

    client_fast = httpx.Client(transport=httpx.MockTransport(_handler_fast), base_url="https://api.example.com")
    worker_fast = DeviceAgentWorker(
        ib_home=ib_home,
        server_url="https://api.example.com",
        device_token="ib_dev_1",
        client=client_fast,
        on_confirm=None,
        fail_fast_on_uninteractive_confirm=True,
    )
    assert worker_fast.poll_once(wait=0) is True
    reject_calls = [(p, b) for _, p, b in events_fast if p == "/api/v1/devices/tasks/dt_ask_1/reject"]
    progress_calls = [(p, b) for _, p, b in events_fast if p.endswith("/progress")]
    assert len(reject_calls) == 1
    assert progress_calls == []
    reject_body = reject_calls[0][1]
    assert set(reject_body.keys()) == {"lease_token", "fencing_token", "reason"}
    assert "LOCAL_APPROVAL_REQUIRED" in str(reject_body["reason"])

    # Case B: default fail_fast_on_uninteractive_confirm=False preserves awaiting_local_approval
    events_default: list[tuple[str, str, dict[str, Any] | None]] = []
    q_default = [
        {
            "id": "dt_ask_2",
            "kind": "project.scan",
            "params": {"repo": "demo"},
            "lease_token": "lt_interactive_2",
            "fencing_token": 1,
        }
    ]

    def _handler_default(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else None
        events_default.append((req.method, req.url.path, body))
        if req.url.path == "/api/v1/devices/tasks/next":
            return httpx.Response(200, json={"task": q_default.pop(0) if q_default else None})
        return httpx.Response(200, json={"ok": True})

    client_default = httpx.Client(transport=httpx.MockTransport(_handler_default), base_url="https://api.example.com")
    worker_default = DeviceAgentWorker(
        ib_home=ib_home,
        server_url="https://api.example.com",
        device_token="ib_dev_1",
        client=client_default,
        on_confirm=None,
    )
    assert worker_default.poll_once(wait=0) is True
    assert any(
        p == "/api/v1/devices/tasks/dt_ask_2/progress" and (b or {}).get("status") == "awaiting_local_approval"
        for _, p, b in events_default
    )

    # Case C: EdgeDaemonWsClient._drain_offline_mailbox_tasks wires fail_fast_on_uninteractive_confirm=True
    seen_worker_kwargs: list[dict[str, Any]] = []

    class _SpyWorker:
        def __init__(self, **kwargs: Any) -> None:
            seen_worker_kwargs.append(dict(kwargs))

        def poll_once(self, *, wait: int = 0) -> bool:
            return False

        def close(self) -> None:
            return None

    monkeypatch.setattr(daemon_ws, "DeviceAgentWorker", _SpyWorker)
    stub = SimpleNamespace(
        enable_offline_drain=True,
        _stop_event=asyncio.Event(),
        _drain_lock=asyncio.Lock(),
        ib_home=ib_home,
        device_token="ib_dev_1",
        server_url="http://127.0.0.1:9",
    )
    await EdgeDaemonWsClient._drain_offline_mailbox_tasks(stub)  # type: ignore[arg-type]
    assert len(seen_worker_kwargs) == 1
    assert seen_worker_kwargs[0].get("fail_fast_on_uninteractive_confirm") is True


# ── T2-12: auth_ladder._default_runner preserves scrubbed exception detail ───


def test_auth_ladder_default_runner_preserves_scrubbed_error_reason_without_secret_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_tok = "ghp_1234567890abcdefghijklmnop"
    secret_url = "https://alice:SuperSecretPass99@github.com/org/private.git"

    def _raise_os_error(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(f"spawn failed for {secret_url} token={secret_tok} " + ("x" * 300))

    monkeypatch.setattr(auth_ladder.subprocess, "run", _raise_os_error)
    rc, stdout, stderr = auth_ladder._default_runner(["git", "credential", "fill"])
    assert rc == 1
    assert stdout == ""
    assert stderr.startswith("OSError: ")
    assert "spawn failed" in stderr
    assert secret_tok not in stderr
    assert "SuperSecretPass99" not in stderr
    assert len(stderr) <= len("OSError: ") + 240


# ── T5-03: fast_repo.py bogus .git dir & GIT_CEILING_DIRECTORIES isolation ───


def test_fast_repo_bogus_dot_git_and_git_ceiling_prevents_parent_repo_climb(tmp_path: Path) -> None:
    outer = tmp_path / "outer_repo"
    outer.mkdir()
    (outer / ".gitignore").write_text("nested_non_git/\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=str(outer), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=str(outer), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=str(outer), check=True, capture_output=True)
    subprocess.run(["git", "add", ".gitignore"], cwd=str(outer), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init outer"], cwd=str(outer), check=True, capture_output=True)

    # Nested non-git directory with a bogus `.git/` directory containing only `.git/config` (no HEAD)
    nested = outer / "nested_non_git"
    (nested / ".git").mkdir(parents=True)
    (nested / ".git" / "config").write_text("secret=1\n", encoding="utf-8")
    (nested / "src").mkdir()
    (nested / "src" / "main.py").write_text("SENTINEL_CAMPAIGN_1B1 = 42\n", encoding="utf-8")

    assert _is_git_repo(outer) is True
    assert _is_git_repo(nested) is False

    # Worktree-style `.git` file MUST still count as a git repo
    wt_like = tmp_path / "wt_like"
    wt_like.mkdir()
    (wt_like / ".git").write_text("gitdir: ../outer_repo/.git\n", encoding="utf-8")
    assert _is_git_repo(wt_like) is True

    # GIT_CEILING_DIRECTORIES must include resolved_root.parent
    kw = _subproc_kwargs(repo_root=nested)
    ceiling_val = kw["env"].get("GIT_CEILING_DIRECTORIES", "")
    assert str(nested.resolve().parent) in ceiling_val.split(os.pathsep)

    # Listing & grepping nested dir MUST find src/main.py and NEVER climb into outer_repo
    entries, _ = list_repo_safe_files(nested)
    rel_paths = [rel for rel, _, _ in entries]
    assert "src/main.py" in rel_paths
    assert ".git/config" not in rel_paths

    grep_res = fast_grep_repo(nested, "SENTINEL_CAMPAIGN_1B1")
    assert grep_res["ok"] is True
    assert any(m["path"] == "src/main.py" for m in grep_res["matches"])
