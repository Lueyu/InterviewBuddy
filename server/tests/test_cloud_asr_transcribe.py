"""Tests for Cloud ASR settings (encrypted SiliconFlow Qwen3-ASR) and /audio/transcribe."""
from __future__ import annotations

import httpx
import pytest
pytestmark = pytest.mark.usefixtures("self_hosted_source_runtime")
from httpx import ASGITransport, AsyncClient

from app.db import get_session
from app.main import app
from app.platform import asr as asr_mod


class _DummyClient:
    def __init__(self, responder):
        self._responder = responder

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        return self._responder("POST", url, kwargs)

    async def get(self, url, **kwargs):
        return self._responder("GET", url, kwargs)


@pytest.mark.asyncio

async def test_cloud_asr_settings_and_transcription(
    db_session, test_workspace, enrolled_default_owner, secrets_key, monkeypatch
):
    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    headers = {
        "Authorization": f"Bearer {enrolled_default_owner}",
        "X-Workspace": test_workspace.slug,
    }

    async def _allow_public_url(url: str):
        if "127.0.0.1" in url or "169.254." in url:
            from app.platform.security.outbound import OutboundPolicyError
            raise OutboundPolicyError("PRIVATE_HOST_BLOCKED")

    monkeypatch.setattr(asr_mod, "validate_model_url", _allow_public_url)

    captured: dict = {}

    def _mock_responder(method, url, kwargs):
        captured["method"] = method
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["data"] = kwargs.get("data")
        captured["files"] = kwargs.get("files")
        return httpx.Response(200, json={"text": "使用 asyncio.Lock 和 time.monotonic 实现限流器"})

    monkeypatch.setattr(asr_mod, "model_client", lambda url, **kw: _DummyClient(_mock_responder))

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Default unconfigured state advertises SiliconFlow Qwen3-ASR preset (and retains SenseVoiceSmall fallback)
            r0 = await client.get("/api/v1/settings/asr", headers=headers)
            assert r0.status_code == 200
            d0 = r0.json()
            assert d0["configured"] is False
            assert d0["model"] == "Qwen/Qwen3-ASR-1.7B"
            sf_preset = next(p for p in d0["presets"] if p["id"] == "siliconflow")
            assert sf_preset["model"] == "Qwen/Qwen3-ASR-1.7B"
            assert "FunAudioLLM/SenseVoiceSmall" in sf_preset["models"]

            # Transcribing without config fails closed with 503 ASR_UNCONFIGURED
            r_unconf = await client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("voice.webm", b"OggS-fake-audio", "audio/webm")},
                headers=headers,
            )
            assert r_unconf.status_code == 503

            # 2. Private IP SSRF URL is blocked on save
            r_ssrf = await client.put(
                "/api/v1/settings/asr",
                json={
                    "provider": "custom",
                    "base_url": "http://127.0.0.1:9999/v1/audio/transcriptions",
                    "model": "Qwen/Qwen3-ASR-1.7B",
                    "api_key": "sk-secret-key-12345678",
                },
                headers=headers,
            )
            assert r_ssrf.status_code in (400, 403, 422)

            # 3. Save SiliconFlow key (never echoed in plaintext)
            r_save = await client.put(
                "/api/v1/settings/asr",
                json={
                    "provider": "siliconflow",
                    "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
                    "model": "Qwen/Qwen3-ASR-1.7B",
                    "api_key": "sk-sf-secret-99887766",
                },
                headers=headers,
            )
            assert r_save.status_code == 200
            assert r_save.json()["configured"] is True
            assert "sk-sf-secret-99887766" not in r_save.text
            assert r_save.json()["key_masked"].startswith("sk-s")

            # 4. Reject invalid format & oversized payload
            r_bad = await client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("evil.exe", b"MZ...", "application/x-msdownload")},
                headers=headers,
            )
            assert r_bad.status_code == 422

            # 5. Successful Cloud ASR transcription (+ lazy structured logger captures fields after configure_logging)
            from app.api.v1 import audio as audio_mod

            logged_events: list[tuple[str, dict]] = []

            class _CaptureLogger:
                def info(self, event: str, **kw):
                    logged_events.append((event, kw))

            monkeypatch.setattr(audio_mod, "get_logger", lambda name: _CaptureLogger())
            r_ok = await client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("hold.webm", b"\x1a\x45\xdf\xa3mockwebm", "audio/webm")},
                data={"language": "zh"},
                headers=headers,
            )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert "asyncio.Lock" in body["text"]
            assert body["model"] == "Qwen/Qwen3-ASR-1.7B"
            assert body["provider"] == "siliconflow"
            assert captured["url"] == "https://api.siliconflow.cn/v1/audio/transcriptions"
            assert captured["headers"]["Authorization"] == "Bearer sk-sf-secret-99887766"
            assert captured["data"]["model"] == "Qwen/Qwen3-ASR-1.7B"
            assert len(logged_events) == 1
            ev_name, ev_fields = logged_events[0]
            assert ev_name == "asr.transcribe.completed"
            assert ev_fields["model"] == "Qwen/Qwen3-ASR-1.7B"
            assert ev_fields["provider"] == "siliconflow"
            assert ev_fields["audio_bytes"] == len(b"\x1a\x45\xdf\xa3mockwebm")
            assert "upstream_ms" in ev_fields and "total_ms" in ev_fields and "read_body_ms" in ev_fields
            assert "text" not in ev_fields and "api_key" not in ev_fields

            # 5b. Upstream HTTP 402 maps to explicit ASR_INSUFFICIENT_BALANCE (no silent fallback)
            monkeypatch.setattr(
                asr_mod,
                "model_client",
                lambda url, **kw: _DummyClient(lambda m, u, kw: httpx.Response(402, json={"message": "insufficient balance"})),
            )
            r_402 = await client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("hold.webm", b"\x1a\x45\xdf\xa3mockwebm", "audio/webm")},
                headers=headers,
            )
            assert r_402.status_code == 402
            assert r_402.json()["detail"]["code"] == "ASR_INSUFFICIENT_BALANCE"

            # 6. Reset deletes workspace ASR config cleanly
            r_del = await client.delete("/api/v1/settings/asr", headers=headers)
            assert r_del.status_code == 200
            assert r_del.json()["configured"] is False
    finally:
        app.dependency_overrides.pop(get_session, None)
