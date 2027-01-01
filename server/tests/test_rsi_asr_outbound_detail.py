"""Red->Green tests ensuring ASR OutboundPolicyError never leaks raw dict repr."""
from __future__ import annotations

import pytest

from app.platform import asr as asr_mod
from app.platform.security.outbound import SAFE_MESSAGE, OutboundPolicyError

_BASE_CFG = {
    "provider": "siliconflow",
    "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
    "model": "Qwen/Qwen3-ASR-1.7B",
    "api_key": "sk-test-placeholder-key",
}


class _RaisingClient:
    def __init__(self, exc: Exception):
        self._exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        raise self._exc

    async def get(self, url, **kwargs):
        raise self._exc


def _assert_clean_outbound_error(err: asr_mod.AsrError, expected_message: str) -> None:
    assert err.code == "ASR_OUTBOUND_BLOCKED"
    assert err.status_code == 422
    assert err.message == expected_message
    assert str(err) == expected_message
    assert "{" not in err.message
    assert "}" not in err.message
    assert "'code':" not in err.message
    assert '"code":' not in err.message


@pytest.mark.asyncio
async def test_transcribe_pre_validate_outbound_error_uses_clean_message(monkeypatch):
    async def _block(url: str):
        raise OutboundPolicyError("OUTBOUND_PRIVATE_IP_BLOCKED")

    monkeypatch.setattr(asr_mod, "validate_model_url", _block)

    with pytest.raises(asr_mod.AsrError) as exc_info:
        await asr_mod.transcribe_audio_bytes(
            _BASE_CFG,
            filename="hold.webm",
            content_type="audio/webm",
            data=b"audio-bytes",
        )

    _assert_clean_outbound_error(exc_info.value, SAFE_MESSAGE)


@pytest.mark.asyncio
async def test_transcribe_model_client_outbound_error_uses_clean_message(monkeypatch):
    validate_calls = 0

    async def _allow(url: str):
        nonlocal validate_calls
        validate_calls += 1

    monkeypatch.setattr(asr_mod, "validate_model_url", _allow)
    monkeypatch.setattr(
        asr_mod,
        "model_client",
        lambda url, **kw: _RaisingClient(OutboundPolicyError("OUTBOUND_DNS_FAILED")),
    )

    with pytest.raises(asr_mod.AsrError) as exc_info:
        await asr_mod.transcribe_audio_bytes(
            _BASE_CFG,
            filename="hold.webm",
            content_type="audio/webm",
            data=b"audio-bytes",
        )

    assert validate_calls == 1
    _assert_clean_outbound_error(exc_info.value, SAFE_MESSAGE)


@pytest.mark.asyncio
async def test_asr_connection_pre_validate_outbound_error_uses_clean_message(monkeypatch):
    async def _block(url: str):
        raise OutboundPolicyError("OUTBOUND_HTTP_NOT_ALLOWED")

    monkeypatch.setattr(asr_mod, "validate_model_url", _block)

    with pytest.raises(asr_mod.AsrError) as exc_info:
        await asr_mod.test_asr_connection(_BASE_CFG)

    _assert_clean_outbound_error(exc_info.value, SAFE_MESSAGE)


@pytest.mark.asyncio
async def test_asr_connection_model_client_outbound_error_uses_clean_message(monkeypatch):
    validate_calls = 0

    async def _allow(url: str):
        nonlocal validate_calls
        validate_calls += 1

    monkeypatch.setattr(asr_mod, "validate_model_url", _allow)
    monkeypatch.setattr(
        asr_mod,
        "model_client",
        lambda url, **kw: _RaisingClient(OutboundPolicyError("OUTBOUND_DNS_TIMEOUT")),
    )

    with pytest.raises(asr_mod.AsrError) as exc_info:
        await asr_mod.test_asr_connection(_BASE_CFG)

    assert validate_calls == 1
    _assert_clean_outbound_error(exc_info.value, SAFE_MESSAGE)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_detail", "expected"),
    [
        ({"code": "MODEL_OUTBOUND_POLICY"}, "ASR 地址被出站安全策略拒绝。"),
        ({"code": "MODEL_OUTBOUND_POLICY", "message": "  custom safe msg  "}, "custom safe msg"),
        ("plain text blocked", "plain text blocked"),
        ("", "ASR 地址被出站安全策略拒绝。"),
        (None, "ASR 地址被出站安全策略拒绝。"),
    ],
)
async def test_transcribe_outbound_error_detail_edge_cases(monkeypatch, raw_detail, expected):
    async def _block(url: str):
        err = OutboundPolicyError("MODEL_OUTBOUND_POLICY")
        err.detail = raw_detail
        raise err

    monkeypatch.setattr(asr_mod, "validate_model_url", _block)

    with pytest.raises(asr_mod.AsrError) as exc_info:
        await asr_mod.transcribe_audio_bytes(
            _BASE_CFG,
            filename="hold.webm",
            content_type="audio/webm",
            data=b"audio-bytes",
        )

    _assert_clean_outbound_error(exc_info.value, expected)
