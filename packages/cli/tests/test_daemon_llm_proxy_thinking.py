"""TDD regressions for daemon_llm_proxy reasoning_content and finish_reason preservation."""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from interviewbuddy_cli.byok_sync import LOCAL_BYOK_KEY
from interviewbuddy_cli.daemon_llm_proxy import execute_local_llm_rpc


class _MemKeychain:
    def __init__(self, data: dict[str, Any]) -> None:
        self._store = {LOCAL_BYOK_KEY: json.dumps(data, ensure_ascii=False)}

    def get_secret(self, key: str) -> str | None:
        return self._store.get(key)

    def set_secret(self, key: str, value: str) -> None:
        self._store[key] = value


@pytest.mark.asyncio
async def test_execute_local_llm_rpc_streaming_preserves_reasoning_content_and_tool_calls_finish_reason(monkeypatch):
    """Bug 2 (CLI): Streaming tool-call turns must return accumulated reasoning_content and finish_reason='tool_calls'."""
    sse_events = [
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "reasoning_content": "先检查入口文件，"},
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {"reasoning_content": "再读取核心循环。"},
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "tc_cli_1",
                                "type": "function",
                                "function": {"name": "code_list_tree", "arguments": '{"path":"."}'},
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        },
    ]
    raw_sse = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in sse_events) + "data: [DONE]\n\n"

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=raw_sse.encode("utf-8"))

    transport = httpx.MockTransport(_handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_async_client(transport=transport, **kwargs))

    kc = _MemKeychain(
        {
            "deepseek": {
                "provider": "deepseek",
                "model": "deepseek-reasoner",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "sk-test-local-only",
            }
        }
    )
    deltas: list[dict[str, Any]] = []

    async def _send_delta(d: dict[str, Any]) -> None:
        deltas.append(d)

    res = await execute_local_llm_rpc(
        kc,  # type: ignore[arg-type]
        params={
            "provider": "deepseek",
            "model": "deepseek-reasoner",
            "stream": True,
            "payload": {"messages": [{"role": "user", "content": "hi"}]},
        },
        send_stream_delta=_send_delta,
    )
    assert not res.get("_rpc_error")
    assert res.get("finish_reason") == "tool_calls"
    assert res.get("reasoning_content") == "先检查入口文件，再读取核心循环。"
    assert len(res.get("tool_calls") or []) == 1
    assert "".join(d.get("reasoning", "") for d in deltas) == "先检查入口文件，再读取核心循环。"


@pytest.mark.asyncio
async def test_execute_local_llm_rpc_non_streaming_preserves_reasoning_content_and_finish_reason(monkeypatch):
    """Bug 2 (CLI non-stream): Non-streaming tool-call turns also return reasoning_content and finish_reason."""
    body = {
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "reasoning_content": "非流式思考内容",
                    "tool_calls": [
                        {
                            "id": "tc_ns_1",
                            "type": "function",
                            "function": {"name": "search_knowledge", "arguments": '{"query":"react"}'},
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
    }

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    transport = httpx.MockTransport(_handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_async_client(transport=transport, **kwargs))

    kc = _MemKeychain(
        {
            "deepseek": {
                "provider": "deepseek",
                "model": "deepseek-reasoner",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "sk-test-local-only",
            }
        }
    )

    async def _noop(_d: dict[str, Any]) -> None:
        return None

    res = await execute_local_llm_rpc(
        kc,  # type: ignore[arg-type]
        params={
            "provider": "deepseek",
            "model": "deepseek-reasoner",
            "stream": False,
            "payload": {"messages": [{"role": "user", "content": "hi"}]},
        },
        send_stream_delta=_noop,
    )
    assert not res.get("_rpc_error")
    assert res.get("finish_reason") == "tool_calls"
    assert res.get("reasoning_content") == "非流式思考内容"
