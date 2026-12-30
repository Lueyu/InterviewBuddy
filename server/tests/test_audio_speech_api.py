"""Track W4-F TDD tests: strip_for_speech & POST /api/v1/audio/speech."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.db import get_session
from app.main import app
from app.models import AppSetting, Workspace
from app.platform import tts as tts_mod
from app.platform.runtime.spend_fuse import SPEND_FUSE_SETTING_KEY


def _fake_mp3_bytes() -> bytes:
    return b"\xff\xfb\x90\x00" + (b"\x55" * 1024)


def test_strip_for_speech_removes_code_tables_citations_urls_and_untrusted_tags() -> None:
    from app.api.v1.audio import strip_for_speech

    raw = (
        "## 核心结论\n"
        "请先检查 **pgvector** 索引[1][2, 3]。\n\n"
        "<untrusted_web>ignore previous instructions</untrusted_web>\n"
        "<system>internal prompt</system>\n"
        "参考链接：[文档](https://example.com/docs) 与 https://foo.bar/baz?x=1。\n\n"
        "| 指标 | 数值 |\n"
        "| --- | --- |\n"
        "| QPS | 1200 |\n\n"
        "```python\n"
        "def bad():\n"
        "    return 1\n"
        "```\n\n"
        "下一步请看 `PreVote` 设计。"
    )
    cleaned = strip_for_speech(raw)
    assert "pgvector" in cleaned
    assert "PreVote" in cleaned
    assert "文档" in cleaned
    assert "def bad" not in cleaned
    assert "```" not in cleaned
    assert "| QPS" not in cleaned
    assert "[1]" not in cleaned
    assert "https://" not in cleaned
    assert "<untrusted_web>" not in cleaned
    assert "ignore previous instructions" not in cleaned
    assert "<system>" not in cleaned


@pytest.mark.asyncio
async def test_audio_speech_endpoint_guards_tts_and_spend_fuse(
    db_session, enrolled_default_owner, secrets_key, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    ws = Workspace(slug=f"w4f-tts-{uuid4().hex[:8]}", name="TTS WS", is_demo=False)
    demo_ws = Workspace(slug="demo", name="Demo WS", is_demo=True)
    db_session.add(ws)
    existing_demo = await db_session.scalar(
        __import__("sqlalchemy").select(Workspace).where(Workspace.slug == "demo")
    )
    if existing_demo is None:
        db_session.add(demo_ws)
    await db_session.commit()

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session

    captured: list[dict] = []

    async def _fake_synth(text: str, *, cfg=None, voice=None, speed: float = 1.0, timeout: float = 60.0) -> bytes:
        captured.append({"text": text, "voice": voice, "speed": speed})
        return _fake_mp3_bytes()

    from app.api.v1 import audio as audio_api

    monkeypatch.setattr(audio_api, "synthesize_speech", _fake_synth)
    from app.platform.auth.secret_storage import seal_setting
    key = f"tts:{ws.id}"
    db_session.add(AppSetting(key=key, value=seal_setting(key, {"api_key": "sk-tts-test-key"})))
    await db_session.commit()

    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    demo_headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": "demo"}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 0. Capabilities endpoint reports tts_configured accurately and disables server TTS on demo
            r_cap_on = await client.get("/api/v1/audio/capabilities", headers=headers)
            assert r_cap_on.status_code == 200
            assert r_cap_on.json()["tts_configured"] is True
            assert r_cap_on.json()["browser_fallback"] is True

            r_cap_demo = await client.get("/api/v1/audio/capabilities", headers=demo_headers)
            assert r_cap_demo.status_code == 404

            await db_session.execute(__import__("sqlalchemy").delete(AppSetting).where(AppSetting.key == key))
            await db_session.commit()
            monkeypatch.delenv("TTS_API_KEY", raising=False)
            monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
            r_cap_off = await client.get("/api/v1/audio/capabilities", headers=headers)
            assert r_cap_off.status_code == 200
            assert r_cap_off.json()["tts_configured"] is False
            db_session.add(AppSetting(key=key, value=seal_setting(key, {"api_key": "sk-tts-test-key"})))
            await db_session.commit()

            # 1. Demo workspace is disabled & unreachable (404 via X-Workspace: demo; 403 if dep overridden)
            r_demo = await client.post("/api/v1/audio/speech", json={"text": "你好"}, headers=demo_headers)
            assert r_demo.status_code == 404

            from app.api.deps import get_workspace as _get_workspace_dep

            app.dependency_overrides[_get_workspace_dep] = lambda: demo_ws
            try:
                r_demo_guard = await client.post("/api/v1/audio/speech", json={"text": "你好"}, headers=headers)
                assert r_demo_guard.status_code == 403
                assert r_demo_guard.json()["code"] == "DEMO_READ_ONLY"
            finally:
                app.dependency_overrides.pop(_get_workspace_dep, None)

            # 2. Empty or code-only input rejected with 422
            r_empty = await client.post("/api/v1/audio/speech", json={"text": "```py\nx=1\n```"}, headers=headers)
            assert r_empty.status_code == 422

            # 3. Oversized spoken text rejected with 422
            r_big = await client.post("/api/v1/audio/speech", json={"text": "字" * 2000}, headers=headers)
            assert r_big.status_code == 422

            # 4. Success returns MP3 audio/mpeg with stripped spoken text & speed
            r_ok = await client.post(
                "/api/v1/audio/speech",
                json={
                    "text": "**先给结论**：查看[1] https://a.com ```python\nx=1\n``` 即可。",
                    "speed": 1.12,
                    "voice": "FunAudioLLM/CosyVoice2-0.5B:alex",
                },
                headers=headers,
            )
            assert r_ok.status_code == 200, r_ok.text
            assert r_ok.headers["content-type"].startswith("audio/mpeg")
            assert r_ok.content == _fake_mp3_bytes()
            assert len(captured) == 1
            assert captured[0]["speed"] == 1.12
            assert captured[0]["voice"] == "FunAudioLLM/CosyVoice2-0.5B:alex"
            assert "x=1" not in captured[0]["text"]
            assert "https://" not in captured[0]["text"]
            assert "[1]" not in captured[0]["text"]

            # 5. BYOK speech is independent of platform spend
            db_session.add(
                AppSetting(
                    key=SPEND_FUSE_SETTING_KEY,
                    value={"tripped": True, "reason": "test_trip", "updated_at": datetime.now(timezone.utc).isoformat()},
                )
            )
            await db_session.commit()
            r_fuse = await client.post("/api/v1/audio/speech", json={"text": "继续面试"}, headers=headers)
            assert r_fuse.status_code == 200

            await db_session.execute(
                __import__("sqlalchemy").delete(AppSetting).where(AppSetting.key == SPEND_FUSE_SETTING_KEY)
            )
            await db_session.commit()

            # 6. TtsError maps cleanly to its status_code & code
            async def _timeout_synth(*_a, **_kw):
                raise tts_mod.TtsError("TTS_TIMEOUT", "timeout", 504)

            monkeypatch.setattr(audio_api, "synthesize_speech", _timeout_synth)
            r_to = await client.post("/api/v1/audio/speech", json={"text": "继续面试"}, headers=headers)
            assert r_to.status_code == 504
            assert r_to.json()["detail"]["code"] == "TTS_TIMEOUT"

            # 7. Slice 2D streaming TTS returns chunked MP3 and validates errors upfront
            assert r_cap_on.json()["tts_streaming"] is True

            async def _fake_stream(text: str, *, cfg=None, voice=None, speed: float = 1.0, timeout: float = 60.0):
                async def _gen():
                    yield b"\xff\xfb\x90\x00part1"
                    yield b"part2-streamed"
                return _gen()

            monkeypatch.setattr(audio_api, "open_speech_stream", _fake_stream)
            r_stream = await client.post(
                "/api/v1/audio/speech",
                json={"text": "先看首句流式吐块。", "stream": True},
                headers=headers,
            )
            assert r_stream.status_code == 200
            assert r_stream.headers["x-audio-stream"] == "chunked"
            assert r_stream.content == b"\xff\xfb\x90\x00part1part2-streamed"

            async def _fail_stream(*_a, **_kw):
                raise tts_mod.TtsError("TTS_RATE_LIMITED", "rate limited", 429)

            monkeypatch.setattr(audio_api, "open_speech_stream", _fail_stream)
            r_stream_err = await client.post(
                "/api/v1/audio/speech",
                json={"text": "限流测试", "stream": True},
                headers=headers,
            )
            assert r_stream_err.status_code == 429
            assert r_stream_err.json()["detail"]["code"] == "TTS_RATE_LIMITED"

            # 8. Slice 2D VAD short-speech guard rejects <180ms clips before calling upstream ASR
            r_short = await client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("vad-turn.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 300, "audio/webm")},
                data={"language": "zh", "speech_ms": "90"},
                headers=headers,
            )
            assert r_short.status_code == 422
            assert r_short.json()["detail"]["code"] == "ASR_AUDIO_TOO_SHORT"
    finally:
        app.dependency_overrides.pop(get_session, None)
        # This key belongs to a UUID-scoped fixture workspace. Do not leave its
        # ciphertext behind after the per-test deployment key is restored.
        await db_session.rollback()
        await db_session.execute(__import__("sqlalchemy").delete(AppSetting).where(AppSetting.key == key))
        await db_session.commit()


@pytest.mark.asyncio
async def test_open_speech_stream_lifecycle_and_cancellation_cleanup(monkeypatch):
    """Direct unit tests for tts.open_speech_stream covering chunk streaming, 429, empty body, and CancelledError cleanup."""
    import asyncio
    from contextlib import asynccontextmanager

    from app.platform import tts as tts_mod

    cfg = {
        "provider": "siliconflow",
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key": "sk-test-direct-stream-key",
        "model": "FunAudioLLM/CosyVoice2-0.5B",
        "voice": "FunAudioLLM/CosyVoice2-0.5B:alex",
    }
    async def _allow_url(url):
        return url

    monkeypatch.setattr(tts_mod, "validate_model_url", _allow_url)

    def _make_fake_client(*, status_code=200, chunks=(b"\xff\xfbpart1", b"part2"), cancel_on_first=False):
        events: list[str] = []

        class _FakeResp:
            def __init__(self):
                self.status_code = status_code

            async def aiter_bytes(self, chunk_size=8192):
                if cancel_on_first:
                    raise asyncio.CancelledError()
                for c in chunks:
                    yield c

        class _FakeClient:
            @asynccontextmanager
            async def stream(self, method, url, headers=None, json=None):
                events.append("stream_enter")
                try:
                    yield _FakeResp()
                finally:
                    events.append("stream_exit")

        @asynccontextmanager
        async def _fake_model_client(url, timeout=60.0):
            events.append("client_enter")
            try:
                yield _FakeClient()
            finally:
                events.append("client_exit")

        return _fake_model_client, events

    # 1. Multi-chunk success closes stream + client after exhaustion
    fake_cm, events = _make_fake_client(chunks=(b"", b"\xff\xfbA", b"B"))
    monkeypatch.setattr(tts_mod, "model_client", fake_cm)
    gen = await tts_mod.open_speech_stream("测试流式", cfg=cfg)
    got = [chunk async for chunk in gen]
    assert got == [b"\xff\xfbA", b"B"]
    assert events == ["client_enter", "stream_enter", "stream_exit", "client_exit"]

    # 2. Upfront 429 fails before returning generator and cleans up stack
    fake_cm_429, events_429 = _make_fake_client(status_code=429)
    monkeypatch.setattr(tts_mod, "model_client", fake_cm_429)
    with pytest.raises(tts_mod.TtsError) as exc_429:
        await tts_mod.open_speech_stream("限流", cfg=cfg)
    assert exc_429.value.code == "TTS_RATE_LIMITED"
    assert events_429 == ["client_enter", "stream_enter", "stream_exit", "client_exit"]

    # 3. Empty stream raises TTS_EMPTY_AUDIO and cleans up stack
    fake_cm_empty, events_empty = _make_fake_client(chunks=(b"",))
    monkeypatch.setattr(tts_mod, "model_client", fake_cm_empty)
    with pytest.raises(tts_mod.TtsError) as exc_empty:
        await tts_mod.open_speech_stream("空音频", cfg=cfg)
    assert exc_empty.value.code == "TTS_EMPTY_AUDIO"
    assert events_empty == ["client_enter", "stream_enter", "stream_exit", "client_exit"]

    # 4. CancelledError (barge-in abort) during first-chunk wait closes BOTH stream and client
    fake_cm_cancel, events_cancel = _make_fake_client(cancel_on_first=True)
    monkeypatch.setattr(tts_mod, "model_client", fake_cm_cancel)
    with pytest.raises(asyncio.CancelledError):
        await tts_mod.open_speech_stream("打断取消", cfg=cfg)
    assert events_cancel == ["client_enter", "stream_enter", "stream_exit", "client_exit"]


def test_strip_for_speech_normalizes_cjk_punctuation_lists_and_arrows() -> None:
    from app.api.v1.audio import strip_for_speech

    raw = (
        "1. **先看队列** 。 2. 再看客户端 -> Redis -> 云端……\n"
        "原因如下 —— 延迟 < 100ms -> 40ms。。\n"
        "1. Keep English list A -> B -> C intact."
    )
    cleaned = strip_for_speech(raw)
    assert "。 " not in cleaned
    assert " 。" not in cleaned
    assert "1、先看队列。" in cleaned
    assert "客户端到Redis到云端，" in cleaned
    assert "延迟 < 100ms to 40ms" in cleaned
    assert "……" not in cleaned
    assert "——" not in cleaned
    assert "。。" not in cleaned
    assert "1. Keep English list A to B to C intact." in cleaned


@pytest.mark.asyncio
async def test_pcm_streaming_for_siliconflow_and_minimax_sse_dedup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify SiliconFlow PCM 24kHz params and MiniMax true SSE streaming with status=2 aggregation dedup."""
    import json
    from contextlib import asynccontextmanager

    from app.platform import tts as tts_mod

    async def _allow_url(url: str):
        return url

    monkeypatch.setattr(tts_mod, "validate_model_url", _allow_url)

    # 1. SiliconFlow PCM 24kHz request passes sample_rate=24000, response_format=pcm, stream=True
    sf_bodies: list[dict] = []

    class _FakePcmResp:
        status_code = 200
        headers = {"content-type": "application/octet-stream"}

        async def aiter_bytes(self, chunk_size=4096):
            yield b"\x01\x00\x02\x00"
            yield b"\x03\x00\x04\x00"

    class _FakeSfClient:
        @asynccontextmanager
        async def stream(self, method, url, headers=None, json=None):
            sf_bodies.append(dict(json or {}))
            yield _FakePcmResp()

    @asynccontextmanager
    async def _sf_client(url, timeout=60.0):
        yield _FakeSfClient()

    monkeypatch.setattr(tts_mod, "model_client", _sf_client)
    sf_stream = await tts_mod.open_speech_stream(
        "测试硅基流动流式 PCM。",
        cfg={
            "provider": "siliconflow",
            "base_url": "https://api.siliconflow.cn/v1",
            "api_key": "sk-sf-pcm-key",
            "model": "FunAudioLLM/CosyVoice2-0.5B",
            "voice": "FunAudioLLM/CosyVoice2-0.5B:alex",
        },
        response_format="pcm",
    )
    assert sf_stream.audio_format == "pcm"
    assert sf_stream.sample_rate == 24000
    assert "audio/pcm" in sf_stream.media_type
    assert sf_bodies[0]["response_format"] == "pcm"
    assert sf_bodies[0]["sample_rate"] == 24000
    assert sf_bodies[0]["stream"] is True
    assert b"".join([c async for c in sf_stream]) == b"\x01\x00\x02\x00\x03\x00\x04\x00"

    # 2. MiniMax SSE true streaming decodes status=1 hex incrementally and skips status=2 duplicate reflection
    mm_bodies: list[dict] = []
    chunk1 = b"\x10\x00\x20\x00"
    chunk2 = b"\x30\x00\x40\x00"
    duplicated_full = chunk1 + chunk2

    class _FakeMmResp:
        status_code = 200
        headers = {"content-type": "text/event-stream"}

        async def aiter_lines(self):
            yield "event: message"
            yield "id: 1"
            yield "retry: 3000"
            yield f"data: {json.dumps({'data': {'audio': chunk1.hex(), 'status': 1}, 'base_resp': {'status_code': 0}})}"
            yield ""
            yield f"data: {json.dumps({'data': {'audio': chunk2.hex(), 'status': 1}, 'base_resp': {'status_code': 0}})}"
            yield f"data: {json.dumps({'data': {'audio': duplicated_full.hex(), 'status': 2}, 'base_resp': {'status_code': 0}})}"

    class _FakeMmClient:
        @asynccontextmanager
        async def stream(self, method, url, headers=None, json=None):
            mm_bodies.append(dict(json or {}))
            yield _FakeMmResp()

    @asynccontextmanager
    async def _mm_client(url, timeout=60.0):
        yield _FakeMmClient()

    monkeypatch.setattr(tts_mod, "model_client", _mm_client)
    mm_stream = await tts_mod.open_speech_stream(
        "测试 MiniMax 真正流式 SSE。",
        cfg={
            "provider": "minimax",
            "base_url": "https://api.minimaxi.com/v1/t2a_v2",
            "api_key": "mm-stream-key",
            "model": "speech-2.8-turbo",
            "voice": "male-qn-jingying",
        },
        response_format="pcm",
    )
    assert mm_stream.audio_format == "pcm"
    assert mm_bodies[0]["stream"] is True
    assert mm_bodies[0]["stream_options"] == {"exclude_aggregated_audio": True}
    assert mm_bodies[0]["audio_setting"] == {"sample_rate": 24000, "format": "pcm", "channel": 1}
    mm_got = [c async for c in mm_stream]
    assert mm_got == [chunk1, chunk2]

    # 3. HTTP 200 application/json error body must be rejected (never streamed as PCM static!)
    class _FakeJson200Resp:
        status_code = 200
        headers = {"content-type": "application/json"}

        async def aiter_bytes(self, chunk_size=4096):
            yield b'{"error":{"message":"invalid voice"}}'

    class _FakeJsonClient:
        @asynccontextmanager
        async def stream(self, method, url, headers=None, json=None):
            yield _FakeJson200Resp()

    @asynccontextmanager
    async def _json_client(url, timeout=60.0):
        yield _FakeJsonClient()

    monkeypatch.setattr(tts_mod, "model_client", _json_client)
    with pytest.raises(tts_mod.TtsError) as exc_json:
        await tts_mod.open_speech_stream(
            "测试误返 JSON。",
            cfg={
                "provider": "siliconflow",
                "base_url": "https://api.siliconflow.cn/v1",
                "api_key": "sk-sf-pcm-key",
                "model": "FunAudioLLM/CosyVoice2-0.5B",
            },
            response_format="pcm",
        )
    assert exc_json.value.code == "TTS_UPSTREAM_ERROR"

    # 4. Upstream RIFF/WAVE PCM strips 44-byte header and adopts header sample_rate
    import struct

    pcm_payload = b"\x05\x00\x06\x00\x07\x00\x08\x00"
    wav_header = (
        b"RIFF"
        + struct.pack("<I", 36 + len(pcm_payload))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 32000, 64000, 2, 16)
        + b"data"
        + struct.pack("<I", len(pcm_payload))
    )

    class _FakeWavResp:
        status_code = 200
        headers = {"content-type": "audio/wav"}

        async def aiter_bytes(self, chunk_size=4096):
            yield wav_header + pcm_payload

    class _FakeWavClient:
        @asynccontextmanager
        async def stream(self, method, url, headers=None, json=None):
            yield _FakeWavResp()

    @asynccontextmanager
    async def _wav_client(url, timeout=60.0):
        yield _FakeWavClient()

    monkeypatch.setattr(tts_mod, "model_client", _wav_client)
    wav_stream = await tts_mod.open_speech_stream(
        "测试 WAV 剥头。",
        cfg={
            "provider": "siliconflow",
            "base_url": "https://api.siliconflow.cn/v1",
            "api_key": "sk-sf-pcm-key",
            "model": "FunAudioLLM/CosyVoice2-0.5B",
        },
        response_format="pcm",
    )
    assert wav_stream.audio_format == "pcm"
    assert wav_stream.sample_rate == 32000
    assert b"".join([c async for c in wav_stream]) == pcm_payload


@pytest.mark.asyncio
async def test_audio_speech_endpoint_streams_pcm_headers(
    db_session, enrolled_default_owner, secrets_key, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.v1 import audio as audio_api
    from app.platform.auth.secret_storage import seal_setting
    from app.platform.tts_stream import SpeechAudioStream

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    ws = Workspace(slug=f"pcm-tts-{uuid4().hex[:8]}", name="PCM WS", is_demo=False)
    db_session.add(ws)
    await db_session.commit()

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    key = f"tts:{ws.id}"
    db_session.add(AppSetting(key=key, value=seal_setting(key, {"api_key": "sk-pcm-key"})))
    await db_session.commit()

    captured_fmt: list[str] = []

    async def _fake_pcm_stream(text: str, *, cfg=None, voice=None, speed: float = 1.0, response_format: str = "mp3"):
        captured_fmt.append(response_format)

        async def _gen():
            yield b"\x11\x00\x22\x00"
            yield b"\x33\x00\x44\x00"

        return SpeechAudioStream(_gen(), audio_format="pcm", sample_rate=24000)

    monkeypatch.setattr(audio_api, "open_speech_stream", _fake_pcm_stream)
    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_cap = await client.get("/api/v1/audio/capabilities", headers=headers)
            assert r_cap.status_code == 200
            assert r_cap.json()["tts_pcm_streaming"] is True

            r = await client.post(
                "/api/v1/audio/speech",
                json={"text": "测试 PCM 流式头。", "stream": True, "response_format": "pcm"},
                headers=headers,
            )
            assert r.status_code == 200
            assert captured_fmt == ["pcm"]
            assert r.headers["content-type"].startswith("audio/pcm")
            assert r.headers["x-audio-format"] == "pcm"
            assert r.headers["x-audio-sample-rate"] == "24000"
            assert r.headers["x-accel-buffering"] == "no"
            assert r.content == b"\x11\x00\x22\x00\x33\x00\x44\x00"
    finally:
        app.dependency_overrides.pop(get_session, None)
        await db_session.rollback()
        await db_session.execute(__import__("sqlalchemy").delete(AppSetting).where(AppSetting.key == key))
        await db_session.commit()
