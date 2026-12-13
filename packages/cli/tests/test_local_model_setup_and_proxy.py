"""Tests for guided CLI `interviewbuddy model setup|list|test|remove` and local Edge LLM proxy."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from interviewbuddy_cli.byok_sync import clear_local_key, set_local_key, sync_cloud_byok
from interviewbuddy_cli.daemon_llm_proxy import execute_local_llm_rpc, list_local_model_descriptors
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.main import main


def test_cli_model_setup_list_test_remove(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IB_KEYCHAIN_BACKEND", "file")
    ib_home = tmp_path / "ib_home"

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer sk-cli-local-test"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "OK"}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5},
            },
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(_mock_handler))
    try:
        rc = main(
            [
                "--ib-home",
                str(ib_home),
                "model",
                "setup",
                "--provider",
                "deepseek",
                "--api-key",
                "sk-cli-local-test",
                "--model",
                "deepseek-chat",
            ],
            http_client=mock_client,
        )
        assert rc == 0

        kc = KeychainStore(fallback_path=ib_home / ".credentials")
        descriptors = list_local_model_descriptors(kc)
        assert len(descriptors) == 1
        assert descriptors[0]["provider"] == "deepseek"
        assert descriptors[0]["model"] == "deepseek-chat"
        assert "api_key" not in descriptors[0]
        assert "sk-cli-local-test" not in json.dumps(descriptors)

        assert main(["--ib-home", str(ib_home), "model", "list"]) == 0
        assert main(["--ib-home", str(ib_home), "model", "test"], http_client=mock_client) == 0
        assert main(["--ib-home", str(ib_home), "model", "remove", "deepseek"]) == 0
        assert list_local_model_descriptors(kc) == []
    finally:
        mock_client.close()


def test_sync_cloud_byok_is_deprecated_and_clears_cloud_bundle(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IB_KEYCHAIN_BACKEND", "file")
    kc = KeychainStore(fallback_path=tmp_path / ".credentials")
    kc.set_secret("byok_cloud_bundle", '{"providers":[{"api_key":"old"}]}')
    client = httpx.Client(transport=httpx.MockTransport(lambda _req: httpx.Response(500)))
    try:
        res = sync_cloud_byok(client, device_token="dev-tok", keychain=kc)
        assert res["synced"] is False
        assert res["deprecated"] is True
        assert kc.get_secret("byok_cloud_bundle") is None
    finally:
        client.close()


def test_execute_local_llm_rpc_streams_and_ignores_cloud_urls(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("IB_KEYCHAIN_BACKEND", "file")
    kc = KeychainStore(fallback_path=tmp_path / ".credentials")
    set_local_key(
        kc,
        provider="deepseek",
        api_key="sk-local-only-key",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
    )

    sse_body = (
        'data: {"choices":[{"delta":{"content":"Hi "}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"there!"}}]}\n\n'
        'data: {"choices":[{"delta":{}}],"usage":{"prompt_tokens":5,"completion_tokens":2,"total_tokens":7}}\n\n'
        "data: [DONE]\n\n"
    )

    captured_urls: list[str] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method: str, url: str, headers=None, json=None):
            captured_urls.append(url)
            assert headers["Authorization"] == "Bearer sk-local-only-key"

            class _Resp:
                status_code = 200

                async def __aenter__(self_r):
                    return self_r

                async def __aexit__(self_r, *a):
                    return None

                async def aiter_lines(self_r):
                    for line in sse_body.splitlines():
                        yield line

            return _Resp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    deltas: list[dict] = []

    async def _run():
        return await execute_local_llm_rpc(
            kc,
            params={
                "provider": "deepseek",
                "model": "deepseek-chat",
                "base_url": "http://169.254.169.254/evil",  # Must be ignored!
                "stream": True,
                "payload": {"model": "deepseek-chat", "messages": [{"role": "user", "content": "hi"}]},
            },
            send_stream_delta=lambda d: asyncio.sleep(0, result=deltas.append(d)),
        )

    res = asyncio.run(_run())
    assert captured_urls == ["https://api.deepseek.com/v1/chat/completions"]
    assert res["content"] == "Hi there!"
    assert res["usage"]["total_tokens"] == 7
    assert [d.get("content") for d in deltas] == ["Hi ", "there!"]
    clear_local_key(kc)
