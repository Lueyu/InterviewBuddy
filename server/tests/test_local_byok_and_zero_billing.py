"""Tests for Local-Only BYOK, Zero-Billing enforcement, Legacy Cleanup, Secret Sealing & Edge WSS LLM Streaming."""
from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope, reserve, settle
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.devices.ws_llm_dispatch import register_hub_with_llm_bridge
from app.main import app
from app.models import AppSetting, PrivateModelCall, Workspace
from app.platform.auth.secret_storage import credential_setting, open_setting, seal_setting
from app.platform.runtime.local_byok import (
    LOCAL_BYOK_HEADER,
    bind_local_byok,
    get_request_local_byok,
    parse_local_byok_header,
)
from app.platform.runtime.spend_fuse import get_spend_fuse_status


def _encode_local_header(payload: dict[str, Any]) -> str:
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


def test_secret_storage_recognizes_ws_llm_keys(monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("INTERVIEWBUDDY_SECRETS_KEY", Fernet.generate_key().decode("ascii"))
    assert credential_setting("ws:42:llm") is True
    assert credential_setting("ws:42:llm_registry") is True
    assert credential_setting("llm_registry") is True

    sealed = seal_setting("ws:42:llm", {"provider": "deepseek", "api_key": "sk-top-secret-42"})
    assert isinstance(sealed["api_key"], dict)
    assert sealed["api_key"]["$secret"] == "fernet-v1"
    assert "sk-top-secret-42" not in json.dumps(sealed)
    opened = open_setting("ws:42:llm", sealed)
    assert opened["api_key"] == "sk-top-secret-42"


@pytest.mark.asyncio
async def test_zero_billing_allows_unpriced_models_and_spend_fuse_never_trips(db_session, test_workspace):
    ws: Workspace = test_workspace
    fuse = await get_spend_fuse_status(db_session)
    assert fuse.tripped is False
    assert fuse.daily_limit_cny is None

    # Arbitrary custom model NOT in PRIVATE_LLM_PRICES or presets must NEVER hit MODEL_PRICE_REQUIRED
    cfg = {
        "provider": "custom",
        "base_url": "https://unlisted-vendor.example.com/v1",
        "model": "brand-new-unpriced-model-2026",
        "api_key": "sk-ephemeral",
        "source": "owner_default",
    }
    call_id = await reserve(
        BillingScope(ws.id, "test:zero_billing"),
        cfg,
        [{"role": "user", "content": "hello"}],
        128,
    )
    charge = await settle(call_id, {"prompt_tokens": 11, "completion_tokens": 7})
    assert charge.state == "SETTLED"
    assert charge.billing_mode == "token_only"
    assert charge.charged_nano_cny == 0

    row = await db_session.get(PrivateModelCall, call_id)
    assert row is not None
    assert row.prompt_tokens == 11
    assert row.completion_tokens == 7
    assert row.charged_nano_cny == 0
    assert row.billing_mode == "token_only"


@pytest.mark.asyncio
async def test_cloud_mode_blocks_db_byok_persistence_and_supports_ephemeral_header(
    monkeypatch, db_session, test_workspace, enrolled_default_owner
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    ws: Workspace = test_workspace
    owner_headers = {"X-Api-Token": enrolled_default_owner, "X-Workspace": ws.slug}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. All cloud DB BYOK write endpoints must fail-closed with 400 CLOUD_BYOK_STORAGE_DISABLED
        for method, path, body in (
            ("PUT", "/api/v1/settings/models/providers/deepseek", {"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-nope", "models": [{"model": "deepseek-chat"}]}),
            ("PUT", "/api/v1/settings/workspace-llm", {"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "api_key": "sk-nope"}),
            ("PUT", "/api/v1/settings/llm", {"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "api_key": "sk-nope"}),
            ("PUT", "/api/v1/settings/asr", {"provider": "siliconflow", "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions", "model": "FunAudioLLM/SenseVoiceSmall", "api_key": "sk-nope"}),
            ("PUT", "/api/v1/settings/tts", {"provider": "minimax", "base_url": "https://api.minimaxi.com/v1/t2a_v2", "model": "speech-2.6-hd", "api_key": "sk-nope"}),
        ):
            resp = await client.request(method, path, headers=owner_headers, json=body)
            assert resp.status_code == 400, f"{path} returned {resp.status_code}: {resp.text}"
            assert "CLOUD_BYOK_STORAGE_DISABLED" in resp.text

        # Confirm zero BYOK keys persisted to AppSetting
        rows = (await db_session.scalars(select(AppSetting.key))).all()
        assert f"ws:{ws.id}:llm" not in rows
        assert f"ws:{ws.id}:llm_registry" not in rows
        assert f"asr:{ws.id}" not in rows
        assert f"tts:{ws.id}" not in rows

        # 2. Ephemeral browser-local BYOK header resolves models without persisting or echoing api_key
        local_hdr = _encode_local_header(
            {
                "llm": {
                    "provider": "deepseek",
                    "provider_id": "deepseek",
                    "label": "DeepSeek Chat",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-browser-only-secret-999",
                    "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
                }
            }
        )
        headers_with_local = {**owner_headers, LOCAL_BYOK_HEADER.decode("ascii"): local_hdr}
        r_models = await client.get("/api/v1/settings/models", headers=headers_with_local)
        assert r_models.status_code == 200
        data = r_models.json()
        assert data["local_byok_only"] is True
        assert any(m["model"] == "deepseek-chat" and m["storage"] == "browser_local" for m in data["models"])
        assert "sk-browser-only-secret-999" not in r_models.text

        def local_entry(model: str):
            return {
                "provider": "custom", "base_url": "https://models.example.test/v1",
                "model": model, "api_key": "fixture-" + model,
            }

        slots = {
            "llm": local_entry("main"),
            "fast_llm": local_entry("fast"),
            "models": [local_entry("other"), local_entry("main")],
        }
        parsed = parse_local_byok_header(_encode_local_header(slots))
        assert parsed is not None
        assert [item["model"] for item in parsed.models] == ["main", "fast", "other"]
        headers_with_local[LOCAL_BYOK_HEADER.decode("ascii")] = _encode_local_header(slots)
        two = await client.get("/api/v1/settings/models", headers=headers_with_local)
        assert two.status_code == 200
        assert two.json()["default_model_id"] == "local::custom::main"
        assert two.json()["fast_model_id"] == "local::custom::fast"
        assert "fixture-" not in two.text

        slots["fast_llm"] = {**slots["llm"], "api_key": "old-fixture"}
        rotated = parse_local_byok_header(_encode_local_header(slots))
        assert rotated and rotated.llm == rotated.fast_llm == rotated.models[0]
        assert rotated.llm["api_key"] == "fixture-main"

        # ContextVar must be cleared after request completes
        assert get_request_local_byok() is None

        # 3. Legacy cloud key cleanup deletes old rows cleanly
        db_session.add(AppSetting(key=f"ws:{ws.id}:llm", value={"provider": "deepseek"}))
        await db_session.commit()
        r_check = await client.get("/api/v1/settings/models", headers=owner_headers)
        assert r_check.json()["has_legacy_cloud_keys"] is True

        r_clean = await client.delete("/api/v1/settings/cloud-byok-cleanup", headers=owner_headers)
        assert r_clean.status_code == 200
        assert r_clean.json()["cleaned_count"] >= 1

        r_after = await client.get("/api/v1/settings/models", headers=owner_headers)
        assert r_after.json()["has_legacy_cloud_keys"] is False


@pytest.mark.asyncio
async def test_edge_ws_llm_complete_streaming_proxy(db_session, test_workspace):
    ws: Workspace = test_workspace
    hub = get_edge_ws_hub()
    hub.clear()
    register_hub_with_llm_bridge(hub)

    sent_frames: list[dict[str, Any]] = []

    async def _fake_send(frame: dict[str, Any]) -> None:
        sent_frames.append(frame)
        if frame.get("type") == "rpc_request" and frame.get("method") == "llm_complete":
            req_id = frame["request_id"]
            # Simulate daemon streaming two deltas + final usage back over WSS
            hub.handle_rpc_frame(701, {"type": "rpc_stream", "request_id": req_id, "delta": {"content": "Hello "}})
            hub.handle_rpc_frame(701, {"type": "rpc_stream", "request_id": req_id, "delta": {"content": "World"}})
            hub.handle_rpc_frame(
                701,
                {
                    "type": "rpc_result",
                    "request_id": req_id,
                    "result": {
                        "content": "Hello World",
                        "tool_calls": [],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
                    },
                },
            )

    async def _fake_close(_code: int, _reason: str) -> None:
        return None

    await hub.register_connection(
        device_id=701,
        workspace_id=ws.id,
        account_id=None,
        device_name="Lueyu-Laptop",
        capabilities=["wss", "local_llm_proxy"],
        send_json=_fake_send,
        close_ws=_fake_close,
    )
    await hub.handle_hello(
        701,
        {
            "type": "hello",
            "protocol_version": 2,
            "rpc_methods": ["llm_complete"],
            "local_models": [
                {
                    "provider": "openai",
                    "provider_name": "OpenAI",
                    "model": "gpt-4.1-mini",
                    "base_url_host": "api.openai.com",
                    "api_key": "SHOULD_BE_STRIPPED",
                    "is_default": True,
                }
            ],
        },
    )

    # Confirm secret key was stripped when sanitizing local_models
    conn = hub._connections[701]
    assert len(conn.local_models) == 1
    assert "api_key" not in conn.local_models[0]

    streamed: list[str] = []
    adapter = AgentAdapter()
    res = await adapter.complete(
        [{"role": "user", "content": "Say hello"}],
        stream=True,
        on_content=lambda chunk: streamed.append(chunk),
        billing_scope=BillingScope(ws.id, "test:edge_llm_stream"),
    )
    assert res.ok is True
    assert res.content == "Hello World"
    assert "".join(streamed) == "Hello World"
    assert any(f.get("method") == "llm_complete" for f in sent_frames)
    hub.clear()
