"""Wave 2 backend tests: MiniMax Speech + OpenAI-compatible TTS, /settings/tts CRUD/test, and dual-host podcast voice."""
from __future__ import annotations

import base64
import json
from uuid import uuid4

import httpx
import pytest
pytestmark = pytest.mark.usefixtures("self_hosted_source_runtime")
from httpx import ASGITransport, AsyncClient

from app.db import get_session
from app.domains.podcast import voice
from app.main import app
from app.models import Workspace
from app.platform import tts



def _fake_mp3_bytes(payload_size: int = 8_000, *, with_id3: bool = False) -> bytes:
    frame = b"\xff\xfb\x90\x00" + b"\x55" * max(256, payload_size - 4)
    if not with_id3:
        return frame
    return b"ID3\x03\x00\x00\x00\x00\x00\x0a" + (b"\x00" * 10) + frame


def _install_mock_tts(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    async def _allow_url(url: str):
        return None

    monkeypatch.setattr(tts, "validate_model_url", _allow_url)
    monkeypatch.setattr(
        tts,
        "model_client",
        lambda url, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw),
    )


@pytest.mark.asyncio
async def test_minimax_speech_adapter_posts_t2a_v2_and_decodes_hex_mp3(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict] = []
    mp3_raw = _fake_mp3_bytes(4096)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append({"url": str(request.url), "auth": request.headers.get("Authorization"), "body": body})
        return httpx.Response(
            200,
            json={
                "data": {"audio": mp3_raw.hex(), "status": 2},
                "base_resp": {"status_code": 0, "status_msg": "success"},
            },
        )

    _install_mock_tts(monkeypatch, handler)

    audio = await tts.synthesize_speech(
        "欢迎收听通勤技术播客。",
        cfg={
            "provider": "minimax",
            "base_url": "https://api.minimaxi.com/v1/t2a_v2",
            "model": "speech-2.6-hd",
            "voice": "male-qn-jingying",
            "api_key": "mm-test-secret-key",
        },
        speed=1.1,
    )
    assert audio == mp3_raw
    assert len(captured) == 1
    assert captured[0]["url"] == "https://api.minimaxi.com/v1/t2a_v2"
    assert captured[0]["auth"] == "Bearer mm-test-secret-key"
    assert captured[0]["body"]["model"] == "speech-2.6-hd"
    assert captured[0]["body"]["voice_setting"]["voice_id"] == "male-qn-jingying"
    assert captured[0]["body"]["audio_setting"]["format"] == "mp3"


@pytest.mark.asyncio
async def test_openai_gpt4o_mini_tts_sends_natural_instructions(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict] = []
    mp3_raw = _fake_mp3_bytes(2048)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append({"url": str(request.url), "body": body})
        return httpx.Response(200, content=mp3_raw, headers={"content-type": "audio/mpeg"})

    _install_mock_tts(monkeypatch, handler)

    audio = await tts.synthesize_speech(
        "今天我们来聊聊 RAG 检索延迟优化。",
        cfg={
            "provider": "openai",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini-tts",
            "voice": "coral",
            "api_key": "sk-openai-test-key",
        },
    )
    assert audio == mp3_raw
    assert captured[0]["url"] == "https://api.openai.com/v1/audio/speech"
    assert captured[0]["body"]["model"] == "gpt-4o-mini-tts"
    assert captured[0]["body"]["voice"] == "coral"
    assert "podcast host" in captured[0]["body"]["instructions"]


@pytest.mark.asyncio
async def test_dual_host_podcast_alternates_voices_strips_labels_and_inserts_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        return httpx.Response(
            200,
            json={
                "data": {"audio": _fake_mp3_bytes(8000, with_id3=True).hex()},
                "base_resp": {"status_code": 0, "status_msg": "ok"},
            },
        )

    _install_mock_tts(monkeypatch, handler)

    script = (
        "主播 A：欢迎来到通勤技术播客，今天聊 MCP 和 Function Calling。\n\n"
        "嘉宾 B：核心差异在于解耦和工具生命周期管理。\n\n"
        "主播 A：那面试被追问边界时怎么收尾？"
    )
    audio, duration = await voice.render_mp3_in_worker(
        script,
        "zh",
        cfg={
            "provider": "minimax",
            "base_url": "https://api.minimaxi.com/v1/t2a_v2",
            "model": "speech-2.6-hd",
            "voice": "male-qn-jingying",
            "voice_secondary": "female-shaonv",
            "api_key": "mm-dual-key",
        },
    )
    assert len(calls) == 3
    assert [c["voice_setting"]["voice_id"] for c in calls] == [
        "male-qn-jingying",
        "female-shaonv",
        "male-qn-jingying",
    ]
    # Speaker prefixes stripped cleanly before speaking
    assert all("主播" not in c["text"] and "嘉宾" not in c["text"] for c in calls)
    assert voice._has_mp3_frame(audio)
    # 3 segments x 8000 bytes + 2 speaker-turn silence pauses (~10,008 bytes)
    assert len(audio) >= 24_000 + len(voice._TURN_PAUSE_MP3) * 2
    assert duration > 1.5


@pytest.mark.asyncio
async def test_settings_tts_crud_masking_test_and_demo_guard(
    db_session, enrolled_default_owner, secrets_key, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace(slug=f"w2-tts-{uuid4().hex[:8]}", name="Wave2 TTS WS", is_demo=False)
    db_session.add(ws)
    existing_demo = await db_session.scalar(
        __import__("sqlalchemy").select(Workspace).where(Workspace.slug == "demo")
    )
    if existing_demo is None:
        db_session.add(Workspace(slug="demo", name="Demo WS", is_demo=True))
    await db_session.commit()

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session

    mp3_sample = _fake_mp3_bytes(2048)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {"audio": mp3_sample.hex()},
                "base_resp": {"status_code": 0, "status_msg": "ok"},
            },
        )

    _install_mock_tts(monkeypatch, handler)

    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    demo_headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": "demo"}

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Default unconfigured state
            r_get0 = await client.get("/api/v1/settings/tts", headers=headers)
            assert r_get0.status_code == 200
            d0 = r_get0.json()
            assert d0["configured"] is False
            assert any(p["id"] == "minimax" for p in d0["presets"])

            # 2. Demo workspace is disabled & unreachable (404)
            r_demo = await client.put(
                "/api/v1/settings/tts",
                headers=demo_headers,
                json={"provider": "minimax", "base_url": "https://api.minimaxi.com/v1/t2a_v2", "model": "speech-2.6-hd", "api_key": "mm-secret-1234567890"},
            )
            assert r_demo.status_code == 404

            # 3. Save encrypted workspace TTS settings (never returns plaintext key)
            r_put = await client.put(
                "/api/v1/settings/tts",
                headers=headers,
                json={
                    "provider": "minimax",
                    "base_url": "https://api.minimaxi.com/v1/t2a_v2",
                    "model": "speech-2.6-hd",
                    "voice": "male-qn-jingying",
                    "voice_secondary": "female-shaonv",
                    "api_key": "mm-secret-1234567890",
                },
            )
            assert r_put.status_code == 200
            d_put = r_put.json()
            assert d_put["configured"] is True
            assert d_put["provider"] == "minimax"
            assert d_put["voice"] == "male-qn-jingying"
            assert d_put["voice_secondary"] == "female-shaonv"
            assert "mm-secret-1234567890" not in json.dumps(d_put)
            assert d_put["key_masked"].startswith("mm-s")

            # 4. Live test endpoint returns playable base64 MP3 sample
            r_test = await client.post("/api/v1/settings/tts/test", headers=headers, json={"sample_text": "你好试听"})
            assert r_test.status_code == 200
            d_test = r_test.json()
            assert d_test["ok"] is True
            assert d_test["content_type"] == "audio/mpeg"
            assert base64.b64decode(d_test["audio_base64"]) == mp3_sample

            # 5. Reset deletes workspace TTS setting cleanly
            r_del = await client.delete("/api/v1/settings/tts", headers=headers)
            assert r_del.status_code == 200
            assert r_del.json()["configured"] is False
    finally:
        app.dependency_overrides.clear()
