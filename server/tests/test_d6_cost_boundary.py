"""D6A negative boundaries; all credentials and transports are synthetic."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from sqlalchemy.exc import SQLAlchemyError
from app.platform.runtime.spend_fuse import get_spend_fuse_status
from app.platform.storage.object_store import get_object_store
from app.platform.tts import resolve_tts_config, resolve_workspace_tts_config
from app.platform.asr import resolve_asr_config

@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [Decimal("1234567000"), 1234567000, 1234567000.0])
async def test_spend_readers_agree_on_postgres_sum(raw):
    from app.ai.llm.billing.ledger import billing_today_spent_cny
    from app.platform.runtime.spend_fuse import spend_total_cny

    db = SimpleNamespace(get=AsyncMock(return_value=None), scalar=AsyncMock(return_value=raw))
    status = await get_spend_fuse_status(db, daily_limit_cny=10)
    assert not status.tripped
    assert spend_total_cny(raw) == await billing_today_spent_cny(db) == 1.234567


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [None, True, "0", -1, 0.5, Decimal("NaN"), float("inf")])
async def test_spend_readers_reject_invalid_totals(raw):
    from app.ai.llm.billing.ledger import billing_today_spent_cny
    from app.ai.llm.billing.pricing import BudgetPolicyError
    from app.platform.runtime.spend_fuse import spend_total_cny

    db = SimpleNamespace(get=AsyncMock(return_value=None), scalar=AsyncMock(return_value=raw))
    assert spend_total_cny(raw) is None
    with pytest.raises(BudgetPolicyError) as exc:
        await billing_today_spent_cny(db)
    assert exc.value.code == "BILLING_UNAVAILABLE"


@pytest.mark.asyncio
async def test_spend_fuse_disabled_under_zero_billing():
    db = SimpleNamespace(get=AsyncMock(side_effect=SQLAlchemyError()), scalar=AsyncMock())
    status = await get_spend_fuse_status(db)
    assert status.tripped is False and status.daily_limit_cny is None
    assert (await get_spend_fuse_status(None)).tripped is False

def test_oss_missing_configuration_never_falls_back(monkeypatch):
    monkeypatch.setenv("OBJECT_STORE_BACKEND", "oss")
    for key in ("OSS_ENDPOINT", "OSS_BUCKET", "OSS_ACCESS_KEY_ID", "OSS_ACCESS_KEY_SECRET"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError, match="required"):
        get_object_store()

def test_explicit_empty_tts_never_spends_operator_key(monkeypatch):
    monkeypatch.setenv("TTS_API_KEY", "operator-synthetic")
    assert resolve_tts_config({})["api_key"] == ""

@pytest.mark.asyncio
async def test_workspace_audio_does_not_fall_back_to_platform(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "operator-synthetic")
    db = SimpleNamespace(get=AsyncMock(return_value=None))
    assert (await resolve_asr_config(db, 17))["api_key"] == ""
    assert (await resolve_workspace_tts_config(db, 17))["api_key"] == ""


@pytest.mark.asyncio
async def test_workspace_config_read_failure_never_falls_back(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    from app.ai.llm.adapter import config_store
    from app.platform.auth.secret_storage import SecretStorageError
    fallback = AsyncMock()
    monkeypatch.setattr(config_store, "_read_setting_row", AsyncMock(side_effect=SQLAlchemyError()))
    monkeypatch.setattr(config_store._pkg(), "get_llm_config", fallback)
    with pytest.raises(SecretStorageError):
        await config_store.get_workspace_llm_config(17)
    fallback.assert_not_called()


@pytest.mark.asyncio
async def test_asr_workspace_key_supplies_same_provider_tts(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    from app.platform import asr
    monkeypatch.setattr(asr, "open_setting", lambda key, value: value)
    async def read(model, key):
        if key == "asr:17":
            return SimpleNamespace(value={"api_key": "workspace-synthetic", "provider": "siliconflow"})
        return None
    db = SimpleNamespace(get=read)
    cfg = await resolve_workspace_tts_config(db, 17)
    assert cfg["api_key"] == "workspace-synthetic" and cfg["source"] == "workspace"
    assert cfg["model"] == "FunAudioLLM/CosyVoice2-0.5B"


@pytest.mark.asyncio
async def test_unkeyed_workspace_registry_never_uses_platform(monkeypatch):
    from app.ai.llm import model_registry as registry
    loader = AsyncMock(return_value=({"providers": [{"api_key": "", "models": []}]}, "registry"))
    monkeypatch.setattr(registry, "_load_registry_from_session_with_origin", loader)
    cfg = await registry.resolve_effective_llm_config(17, session=object(), is_owner=True)
    assert cfg["api_key"] == "" and cfg["source"] == "none"
    assert loader.await_count == 1


@pytest.mark.parametrize("value", ["NaN", "Infinity", "garbage", -1])
def test_invalid_platform_limit_does_not_disable_fuse(value):
    from app.platform.runtime.spend_fuse import _parse_optional_limit
    assert _parse_optional_limit(value) == 0

@pytest.mark.asyncio
async def test_audio_config_failure_is_explicit_503(monkeypatch):
    from app.api.v1 import audio
    from fastapi import HTTPException
    monkeypatch.setattr(audio, "resolve_asr_config", AsyncMock(side_effect=SQLAlchemyError()))
    with pytest.raises(HTTPException) as exc:
        await audio._audio_config(object(), 17)
    assert exc.value.status_code == 503
    assert exc.value.detail["code"] == "AUDIO_CONFIG_UNAVAILABLE"


@pytest.mark.asyncio
async def test_podcast_worker_checks_storage_before_spending(monkeypatch):
    from app.domains.podcast import jobs
    def unavailable():
        raise RuntimeError("OSS required")
    monkeypatch.setattr(jobs, "get_object_store", unavailable)
    content = SimpleNamespace(synthesize_mp3=AsyncMock())
    with pytest.raises(RuntimeError, match="OSS required"):
        await jobs._generate_audio(object(), content)
    content.synthesize_mp3.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("override", ["gpt-4o-mini", "example::gpt-4o-mini"])
@pytest.mark.parametrize("owner", [True, False])
async def test_model_override_cannot_switch_billing_account(monkeypatch, override, owner):
    from app.ai.llm import model_registry as registry

    async def load(_, workspace_id):
        assert workspace_id == 17, "BYOK selection must not consult platform credentials"
        return ({"providers": [{
            "id": "example", "api_key": "", "models": [
                {"id": "example::gpt-4o-mini", "model": "gpt-4o-mini", "enabled": True}
            ],
        }]}, "registry")
    monkeypatch.setattr(registry, "_load_registry_from_session_with_origin", load)
    config = await registry.resolve_effective_llm_config(
        17, session=object(), is_owner=owner, override_model_id=override,
    )
    assert config["source"] == "none" and config["api_key"] == ""


def test_tts_key_encrypted_and_bound_to_workspace(monkeypatch):
    from cryptography.fernet import Fernet
    from app.platform.auth.secret_storage import SecretStorageError, open_setting, seal_setting

    monkeypatch.delenv("CAREERPILOT_SECRETS_KEY", raising=False)
    monkeypatch.setenv("INTERVIEWBUDDY_SECRETS_KEY", Fernet.generate_key().decode())
    original = {"api_key": "synthetic-tts-credential"}
    sealed = seal_setting("tts:17", original)
    assert "synthetic-tts-credential" not in str(sealed)
    assert open_setting("tts:17", sealed) == original
    with pytest.raises(SecretStorageError):
        open_setting("tts:18", sealed)
    with pytest.raises(SecretStorageError):
        open_setting("tts:17", original)
