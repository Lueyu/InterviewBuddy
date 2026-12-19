"""B7 regression suite:
1. Streaming `tool_calls` delta assembly across chunked SSE frames + dual reasoning fields (`reasoning_content` & `reasoning`) + byte-limit protection.
2. Provider Dialect isolation (`OpenAI` rejects `thinking`, `DeepSeek` emits `thinking`, `Qwen` emits `enable_thinking`, `Gemini` maps `reasoning_effort`).
3. Vetted connection pool reuse across sequential calls (single TCP dial for keep-alive origin) + DNS rebinding eviction on idle pooled sockets + `close_model_clients()`.
4. Async coalesced draft DB flush in `study_chat` (slow DB `save` does not stall upstream SSE chunk consumption).
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace

import pytest
from app.ai.llm import stream as llm_stream
from app.ai.llm.adapter import AgentAdapter, ToolCallItem, prompt_messages
from app.ai.llm.dialect import resolve_dialect
from app.config import get_settings
from app.platform.security import outbound as model_outbound
from test_llm_stream_transport import CONFIG, DONE, Body, event, install

SAMPLE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_bank",
            "description": "Search question bank",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_claim",
            "description": "Read project claim",
            "parameters": {"type": "object", "properties": {"claim_id": {"type": "string"}}},
        },
    },
]


@pytest.mark.asyncio
async def test_streaming_tool_calls_delta_assembly_and_dual_reasoning_field(monkeypatch, mock_private_billing):
    """Multi-index fragmented tool_calls deltas reassemble accurately when tools are requested."""
    raw = (
        event({"id": "req-b7-1", "model": "deepseek-v4-chat", "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning": "先检索题库再核对项目证据。"}, "finish_reason": None}]})
        + event({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_q1", "type": "function", "function": {"name": "search_", "arguments": '{"que'}}]}, "finish_reason": None}]})
        + event({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"name": "bank", "arguments": 'ry":"RAG"}'}}]}, "finish_reason": None}]})
        + event({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 1, "id": "call_c2", "type": "function", "function": {"name": "read_claim", "arguments": '{"claim_'}}]}, "finish_reason": None}]})
        + event({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 1, "id": "call_c2", "function": {"arguments": 'id":"C-09"}'}}]}, "finish_reason": None}]})
        + event({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
        + event({"choices": [], "usage": {"prompt_tokens": 30, "completion_tokens": 18, "total_tokens": 48}})
        + DONE
    )
    # Stream 3 bytes at a time to exercise arbitrary TCP/UTF-8 frame splits.
    body = Body([raw[i : i + 3] for i in range(0, len(raw), 3)])
    install(monkeypatch, body)
    reasoning_chunks: list[str] = []

    async def on_reasoning(part: str) -> None:
        reasoning_chunks.append(part)

    adapter = AgentAdapter()
    res = await adapter.complete(
        prompt_messages("sys", "find RAG and C-09"),
        cfg=CONFIG,
        tools=SAMPLE_TOOLS,
        stream=True,
        on_reasoning=on_reasoning,
    )
    assert res.ok is True
    assert res.content is None
    assert res.finish_reason == "tool_calls"
    assert res.tool_calls == (
        ToolCallItem(id="call_q1", name="search_bank", arguments='{"query":"RAG"}'),
        ToolCallItem(id="call_c2", name="read_claim", arguments='{"claim_id":"C-09"}'),
    )
    assert reasoning_chunks == ["先检索题库再核对项目证据。"]
    assert res.usage == {"prompt_tokens": 30, "completion_tokens": 18, "total_tokens": 48}
    assert res.meta["tool_call_count"] == 2
    assert res.meta["first_tool_call_ms"] >= 0


@pytest.mark.asyncio
async def test_streaming_tool_calls_enforces_byte_cap_and_index_contiguity(monkeypatch, mock_private_billing):
    orig_limits = llm_stream.DEFAULT_LIMITS
    monkeypatch.setattr(llm_stream, "DEFAULT_LIMITS", replace(orig_limits, content_bytes=24))
    oversized = (
        event({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_big", "type": "function", "function": {"name": "search_bank", "arguments": "x" * 30}}]}, "finish_reason": None}]})
        + event({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
        + DONE
    )
    install(monkeypatch, Body([oversized]))
    res = await AgentAdapter().complete(prompt_messages("s", "u"), cfg=CONFIG, tools=SAMPLE_TOOLS, stream=True)
    assert not res.ok
    assert res.meta["stream_error"] == "content_limit"

    # Non-contiguous index (gap at 0 -> jumps to 1) fails closed.
    monkeypatch.setattr(llm_stream, "DEFAULT_LIMITS", orig_limits)
    gapped = (
        event({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 1, "id": "call_gap", "type": "function", "function": {"name": "search_bank", "arguments": "{}"}}]}, "finish_reason": None}]})
        + event({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
        + DONE
    )
    install(monkeypatch, Body([gapped]))
    res_gap = await AgentAdapter().complete(prompt_messages("s", "u"), cfg=CONFIG, tools=SAMPLE_TOOLS, stream=True)
    assert not res_gap.ok
    assert res_gap.meta["stream_error"] == "invalid_delta"


def test_provider_dialects_isolate_vendor_thinking_and_schema_capabilities():
    # 1. OpenAI never receives DeepSeek/Anthropic `thinking` dict (prevents HTTP 400).
    openai_d = resolve_dialect("openai", "gpt-4.1")
    p_openai: dict = {"model": "gpt-4.1"}
    openai_d.apply_request_options(
        p_openai, cfg={"model": "gpt-4.1", "thinking": "enabled"}, stream=False,
        json_mode=False, response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
    )
    assert "thinking" not in p_openai
    assert "enable_thinking" not in p_openai
    assert openai_d.supports_json_schema is True

    # OpenAI o3 reasoning model maps thinking="enabled" -> reasoning_effort="medium".
    p_o3: dict = {"model": "o3-mini"}
    resolve_dialect("openai", "o3-mini").apply_request_options(
        p_o3, cfg={"model": "o3-mini", "thinking": "enabled"}, stream=False,
        json_mode=False, response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
    )
    assert "thinking" not in p_o3 and p_o3["reasoning_effort"] == "medium"

    # 2. DeepSeek emits `thinking: {"type": "enabled"}` and strips unsupported `reasoning_effort`.
    p_ds: dict = {"model": "deepseek-reasoner"}
    ds_d = resolve_dialect("deepseek", "deepseek-reasoner")
    ds_d.apply_request_options(
        p_ds, cfg={"model": "deepseek-reasoner", "thinking": "enabled"}, stream=True,
        json_mode=True, response_format=None, tools=None, tool_choice=None, reasoning_effort="low",
    )
    assert p_ds["thinking"] == {"type": "enabled"}
    assert "reasoning_effort" not in p_ds
    assert p_ds["stream_options"] == {"include_usage": True}

    # 3. Qwen / DashScope emits boolean `enable_thinking`.
    p_qwen: dict = {"model": "qwen3-235b-a22b"}
    qwen_d = resolve_dialect("qwen", "qwen3-235b-a22b")
    qwen_d.apply_request_options(
        p_qwen, cfg={"model": "qwen3-235b-a22b", "thinking": "disabled"}, stream=False,
        json_mode=False, response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
    )
    assert p_qwen["enable_thinking"] is False
    assert "thinking" not in p_qwen
    assert qwen_d.supports_json_schema is True

    # 4. Gemini maps thinking -> reasoning_effort without sending `thinking` dict.
    p_gem: dict = {"model": "gemini-2.5-pro"}
    resolve_dialect("gemini", "gemini-2.5-pro").apply_request_options(
        p_gem, cfg={"model": "gemini-2.5-pro", "thinking": "enabled"}, stream=False,
        json_mode=False, response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
    )
    assert "thinking" not in p_gem and p_gem["reasoning_effort"] == "medium"


@pytest.mark.asyncio
async def test_vetted_connection_pool_reuses_keepalive_socket_and_blocks_dns_rebinding(monkeypatch, mock_private_billing):
    """5 sequential AgentAdapter.complete calls reuse 1 TCP connection; DNS flip to loopback is blocked."""
    await model_outbound.close_model_clients()
    dial_ips: list[str] = []
    real_connect = model_outbound.AnyIOBackend.connect_tcp

    async def counting_connect(self, host, port, **kwargs):
        dial_ips.append(host)
        return await real_connect(self, host, port, **kwargs)

    monkeypatch.setattr(model_outbound.AnyIOBackend, "connect_tcp", counting_connect)

    served_requests = 0

    async def keepalive_http11(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal served_requests
        try:
            while True:
                try:
                    headers = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionResetError):
                    break
                length = next(
                    (
                        int(line.split(b":", 1)[1].strip())
                        for line in headers.split(b"\r\n")
                        if line.lower().startswith(b"content-length:")
                    ),
                    0,
                )
                if length:
                    await reader.readexactly(length)
                served_requests += 1
                body = json.dumps(
                    {
                        "id": f"ka-{served_requests}",
                        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": f"pong-{served_requests}"}}],
                        "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
                    }
                ).encode("utf-8")
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\n".encode("ascii")
                    + b"Connection: keep-alive\r\n\r\n"
                    + body
                )
                writer.write(resp)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(keepalive_http11, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    origin = f"http://keepalive.local.test:{port}"
    monkeypatch.setattr(get_settings(), "model_local_origins", [origin])
    current_dns = ["127.0.0.1"]

    async def fake_resolve(host, p, timeout):
        return tuple(current_dns)

    monkeypatch.setattr(model_outbound, "_resolve", fake_resolve)
    cfg = {"provider": "openai", "model": "gpt-4.1-mini", "base_url": f"{origin}/v1", "api_key": "sk-synthetic"}
    try:
        adapter = AgentAdapter()
        for idx in range(1, 5):
            r = await adapter.complete(prompt_messages("s", f"ping-{idx}"), cfg=cfg)
            assert r.ok and r.content == f"pong-{idx}"
        # All 4 HTTP requests reused a SINGLE underlying TCP socket!
        assert served_requests == 4
        assert dial_ips == ["127.0.0.1"]
        assert model_outbound.pooled_origin_count() == 1

        # Simulate DNS rebinding to link-local metadata IP while socket is warm in pool!
        current_dns[:] = ["169.254.169.254"]
        with pytest.raises(model_outbound.OutboundPolicyError):
            await adapter.complete(prompt_messages("s", "rebind"), cfg=cfg)
        assert served_requests == 4  # Rebound request never touched the warm socket!
    finally:
        await model_outbound.close_model_clients()
        assert model_outbound.pooled_origin_count() == 0
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_concurrent_active_sse_stream_survives_round_robin_dns_and_reuses_pool(monkeypatch, mock_private_billing):
    """Round-robin DNS reordering across multi-IP records must NOT kill an active SSE stream or evict warm sockets."""
    await model_outbound.close_model_clients()
    first_chunk_arrived = asyncio.Event()
    release_first_stream = asyncio.Event()
    dial_count = 0

    real_connect = model_outbound.AnyIOBackend.connect_tcp

    async def counting_connect(self, host, port, **kwargs):
        nonlocal dial_count
        dial_count += 1
        return await real_connect(self, "127.0.0.1", port, **kwargs)

    monkeypatch.setattr(model_outbound.AnyIOBackend, "connect_tcp", counting_connect)

    async def dual_sse_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    headers = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionResetError):
                    break
                length = next(
                    (
                        int(line.split(b":", 1)[1].strip())
                        for line in headers.split(b"\r\n")
                        if line.lower().startswith(b"content-length:")
                    ),
                    0,
                )
                raw_body = await reader.readexactly(length) if length else b"{}"
                req = json.loads(raw_body.decode("utf-8"))
                tag = req["messages"][-1]["content"]
                if tag == "stream-a":
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
                    c1 = event({"choices": [{"index": 0, "delta": {"content": "hello-"}, "finish_reason": None}]})
                    writer.write(f"{len(c1):x}\r\n".encode() + c1 + b"\r\n")
                    await writer.drain()
                    first_chunk_arrived.set()
                    await release_first_stream.wait()
                    c2 = event({"choices": [{"index": 0, "delta": {"content": "world"}, "finish_reason": None}]}) + event({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + DONE
                    writer.write(f"{len(c2):x}\r\n".encode() + c2 + b"\r\n0\r\n\r\n")
                    await writer.drain()
                else:
                    body = json.dumps(
                        {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": f"ok:{tag}"}}]}
                    ).encode("utf-8")
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                        + f"Content-Length: {len(body)}\r\n".encode("ascii")
                        + b"Connection: keep-alive\r\n\r\n"
                        + body
                    )
                    await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(dual_sse_server, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    origin = f"https://rr-cloud.example:{port}"
    # Use http local origin so TLS cert isn't needed on local_sse_server
    origin = f"http://rr-cloud.example:{port}"
    monkeypatch.setattr(get_settings(), "model_local_origins", [origin])

    dns_order = ["93.184.216.34", "93.184.216.35"]
    monkeypatch.setattr(get_settings(), "model_local_origins", [origin])
    # Allow both public IPs via standard check_address (is_global=True!) + http local origin
    async def round_robin_resolve(host, p, timeout):
        ans = tuple(dns_order)
        dns_order.reverse()  # Flip order on every DNS lookup!
        return ans

    monkeypatch.setattr(model_outbound, "_resolve", round_robin_resolve)
    cfg = {"provider": "openai", "model": "gpt-4.1-mini", "base_url": f"{origin}/v1", "api_key": "sk-synthetic"}
    try:
        adapter = AgentAdapter()
        stream_task = asyncio.create_task(adapter.complete(prompt_messages("s", "stream-a"), cfg=cfg, stream=True))
        await asyncio.wait_for(first_chunk_arrived.wait(), 3.0)

        # While stream-a is mid-flight, fire concurrent request b AND sequential request c under round-robin DNS!
        res_b = await adapter.complete(prompt_messages("s", "req-b"), cfg=cfg)
        assert res_b.ok and res_b.content == "ok:req-b"
        res_c = await adapter.complete(prompt_messages("s", "req-c"), cfg=cfg)
        assert res_c.ok and res_c.content == "ok:req-c"
        # req-c reused req-b's idle keepalive connection despite DNS flipping [34, 35] <-> [35, 34]!
        assert dial_count == 2

        release_first_stream.set()
        res_a = await asyncio.wait_for(stream_task, 3.0)
        assert res_a.ok and res_a.content == "hello-world"
    finally:
        release_first_stream.set()
        await model_outbound.close_model_clients()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_study_chat_async_draft_flusher_decouples_slow_db_writes_from_sse_stream(
    monkeypatch, db_session, test_workspace, mock_private_billing
):
    """20 rapid SSE chunks complete well before 20 * slow_db_delay because mid-stream saves coalesce."""
    from app.api.v1 import study_chat as api
    from app.domains.study import chat as worker
    from fastapi import BackgroundTasks
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    monkeypatch.setattr(worker, "STREAM_POLL_SECONDS", 0.02)

    async def fake_cfg():
        return CONFIG

    monkeypatch.setattr(worker, "get_llm_config", fake_cfg)
    real_publish = worker.publish
    generating_writes = 0

    async def slow_generating_publish(message_id, attempt, **values):
        nonlocal generating_writes
        stage = (values.get("coach") or {}).get("trace", {}).get("stage")
        if stage == "generating" and values.get("content"):
            generating_writes += 1
            await asyncio.sleep(0.08)
        return await real_publish(message_id, attempt, **values)

    monkeypatch.setattr(worker, "publish", slow_generating_publish)

    class BurstBody(Body):
        async def __aiter__(self):
            for i in range(20):
                yield event({"choices": [{"index": 0, "delta": {"content": f"段{i} "}, "finish_reason": None}]})
                await asyncio.sleep(0.002)
            yield event({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + DONE

    install(monkeypatch, BurstBody([]))
    sid = (await api.create(api.StartSession(mode="flash"), db_session, test_workspace))["id"]
    tasks = BackgroundTasks()
    await api.send(sid, api.NewMessage(request_id="coalesce-b7", content="解释异步刷盘"), tasks, db_session, test_workspace)
    t0 = time.monotonic()
    await tasks()
    elapsed = time.monotonic() - t0
    detail = await api.detail(sid, db_session, test_workspace)
    reply = detail["messages"][-1]
    assert reply["status"] == "completed"
    assert reply["content"] == "".join(f"段{i} " for i in range(20)).strip() or "段19" in reply["content"]
    # Synchronous per-chunk DB writes would add 20 * 0.08s = 1.6s+ on top of turn setup; coalescing keeps writes <= 4.
    assert generating_writes <= 4
    assert elapsed < 2.2


@pytest.mark.asyncio
async def test_draft_flush_recovers_after_a_transient_write_error(monkeypatch, caplog):
    from types import SimpleNamespace

    from app.ai.harness.loop import run_stream_attempt
    from app.ai.llm.adapter import LLMCallResult
    from app.domains.study import chat as study_chat_pkg
    from app.domains.study.chat.channels import STREAM_LIVE_PUSH_SECONDS
    from app.domains.study.chat.ports import StudyTurnRuntimePorts

    monkeypatch.setattr(study_chat_pkg, "STREAM_POLL_SECONDS", 0)
    monkeypatch.setattr(study_chat_pkg, "_publish_live", lambda *_: None)
    writes = []

    async def save(stage, *, content):
        writes.append(content)
        if len(writes) == 2:
            raise OSError("private database error")

    async def emit(messages, *, on_content, **kwargs):
        await on_content("A")
        await on_content("B")
        await asyncio.sleep(0)  # Yield once to the signalled draft flusher.
        await on_content("C")
        await asyncio.sleep(0)
        return LLMCallResult(ok=True, content="ABC", finish_reason="stop")

    result, _ = await run_stream_attempt(
        SimpleNamespace(complete=emit), {}, "test", [], 64, {}, 3, 3,
        turn={"row": SimpleNamespace(id=1, workspace_id=1), "submitted_at": time.monotonic()},
        artifact=None, message_id=42, attempt=1, trace={"latency": {}}, save=save,
        ports=StudyTurnRuntimePorts(study_chat_pkg),
        live_push_interval_seconds=STREAM_LIVE_PUSH_SECONDS,
    )
    assert writes == ["A", "AB", "ABC"]
    assert result.ok
    assert "draft flush skipped" in caplog.text
    assert "private database error" not in caplog.text
