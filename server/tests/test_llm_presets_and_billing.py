"""Tests for 7 provider presets, 4-layer billing resolution, token_only ledger, and atomic test-and-connect."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.api.v1 import settings as settings_api
from app.config import Settings
from app.models.app_setting import AppSetting
from app.models.metric import AgentMetric
from app.models.private_model import PrivateModelCall
from app.ai.llm import adapter as llm
from app.ai.llm import billing
from app.ai.llm.presets import detect_preset_id, find_preset_price, serialize_presets
from app.ai.llm.billing import BILLING_SETTING_KEY, BillingOverride, BillingScope, BudgetPolicyError, resolve_model_billing
from app.platform.auth.secret_storage import open_setting


def test_provider_presets_include_all_seven_with_anthropic():
    presets = serialize_presets()
    ids = [p["id"] for p in presets]
    assert ids == ["deepseek", "openai", "anthropic", "qwen", "zhipu", "gemini", "custom"]

    anthropic = next(p for p in presets if p["id"] == "anthropic")
    assert anthropic["base_url"] == "https://api.anthropic.com/v1"
    assert anthropic["default_model"] == "claude-sonnet-4-6"
    assert find_preset_price("anthropic", "https://api.anthropic.com/v1", "claude-sonnet-4-6") is not None
    # DeepSeek matches with or without /v1 suffix
    assert find_preset_price("deepseek", "https://api.deepseek.com", "deepseek-chat") is not None
    assert find_preset_price("deepseek", "https://api.deepseek.com/v1", "deepseek-chat") is not None
    # Unknown/synthetic endpoints never match built-in catalog
    assert find_preset_price("deepseek", "https://api.deepseek.com", "deepseek-v4.1-flash") is None
    assert find_preset_price("synthetic", "https://billing.invalid/v1", "model-a") is None
    assert detect_preset_id("anthropic", "https://api.anthropic.com/v1") == "anthropic"
    assert detect_preset_id("custom", "https://relay.example.com/v1") == "custom"


def test_four_layer_billing_precedence():
    cfg = {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"}
    env = Settings(_env_file=None, private_llm_daily_budget_cny="10", private_llm_prices=[])

    # Layer 4: built-in preset
    r4 = resolve_model_billing(cfg, env)
    assert r4.price_source == "preset" and r4.billing_mode == "metered" and r4.input_cny_per_million == "2"

    # Layer 3: .env overrides preset
    env_with_price = Settings(
        _env_file=None,
        private_llm_daily_budget_cny="25",
        private_llm_prices=[{
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "input_cny_per_million": "1.5",
            "output_cny_per_million": "6",
        }],
    )
    r3 = resolve_model_billing(cfg, env_with_price)
    assert r3.price_source == "env" and r3.input_cny_per_million == "1.5" and r3.daily_budget_cny == "25"

    # Layer 2: UI AppSetting overrides .env
    ui = {
        "daily_budget_cny": "50",
        "models": [{
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "billing_mode": "metered",
            "input_cny_per_million": "3",
            "output_cny_per_million": "9",
        }],
    }
    r2 = resolve_model_billing(cfg, env_with_price, ui_billing=ui)
    assert r2.price_source == "ui" and r2.input_cny_per_million == "3" and r2.daily_budget_cny == "50"

    # Layer 1: Draft override beats UI
    r1 = resolve_model_billing(cfg, env_with_price, ui_billing=ui, override=BillingOverride(billing_mode="token_only"))
    assert r1.price_source == "draft" and r1.billing_mode == "token_only"

    # Layer 5: Unknown model smoothly falls back to auto_token_only (never blocks)
    unknown = resolve_model_billing({**cfg, "model": "deepseek-v4.1-flash"}, env)
    assert unknown.price_source == "auto_token_only" and unknown.billing_mode == "token_only"


@pytest.mark.asyncio
async def test_official_preset_and_token_only_end_to_end(db_session, test_workspace, monkeypatch, synthetic_model_dns):
    from app.db import SessionLocal

    env = Settings(_env_file=None, private_llm_daily_budget_cny="10", private_llm_prices=[])
    monkeypatch.setattr(billing, "get_settings", lambda: env)
    monkeypatch.setattr(llm, "get_settings", lambda: env)
    monkeypatch.setattr(settings_api, "get_settings", lambda: env)

    requests = []

    def ok_client(base_url, **kwargs):
        def handler(request):
            requests.append(request.url.path)
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-1",
                    "model": "deepseek-chat",
                    "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                },
            )
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), event_hooks=kwargs.get("event_hooks"))

    monkeypatch.setattr(llm, "model_client", ok_client)

    # 1. Official preset (DeepSeek deepseek-chat) works with empty PRIVATE_LLM_PRICES
    deepseek_cfg = {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
        "api_key": "sk-synthetic-test",
    }
    res = await llm.AgentAdapter().complete(
        llm.prompt_messages("s", "u"),
        cfg=deepseek_cfg,
        billing_scope=BillingScope(test_workspace.id, "test:preset"),
    )
    assert res.ok and res.meta["cost_basis"] == "configured_price"
    assert res.meta["cost_cny"] is not None and res.meta["cost_cny"] > 0

    # A missing platform price must fail before transport, even with a token-only override.
    unknown_cfg = {**deepseek_cfg, "model": "deepseek-v4.1-flash"}
    assert len(requests) == 1
    for override in (None, BillingOverride(billing_mode="token_only")):
        with pytest.raises(BudgetPolicyError) as exc:
            await llm.AgentAdapter().complete(
                llm.prompt_messages("s", "u"),
                cfg=unknown_cfg,
                billing_scope=BillingScope(test_workspace.id, "test:unknown"),
                billing_override=override,
            )
        assert exc.value.code == "MODEL_PRICE_REQUIRED"
        assert len(requests) == 1

    # Token-only accounting is reserved for the workspace's own credentials.
    token_res = await llm.AgentAdapter().complete(
        llm.prompt_messages("s", "u"),
        cfg={**unknown_cfg, "source": "byok"},
        billing_scope=BillingScope(test_workspace.id, "test:token_only"),
    )
    assert len(requests) == 2
    assert token_res.ok
    assert token_res.meta["cost_basis"] == "token_only"
    assert token_res.meta["cost_cny"] is None
    call_id = token_res.meta["billing_call_id"]
    async with SessionLocal() as check_db:
        ledger = await check_db.get(PrivateModelCall, call_id)
        assert ledger is not None
        assert ledger.billing_mode == "token_only"
        assert ledger.state == "SETTLED"
        assert ledger.prompt_tokens == 100 and ledger.completion_tokens == 20
        assert ledger.actual_nano_cny is None and ledger.charged_nano_cny == 0
        metric = await check_db.scalar(select(AgentMetric).where(AgentMetric.billing_call_id == call_id))
        assert metric is not None and metric.cost_basis == "token_only" and metric.cost_cny is None


@pytest.mark.asyncio
async def test_settings_test_and_connect_atomic_save_and_reset(
    db_session, test_workspace, monkeypatch, secrets_key
):
    from app.db import SessionLocal
    from app.platform.security import outbound as model_outbound

    monkeypatch.setattr(model_outbound, "_resolve", AsyncMock(return_value=("93.184.216.34",)))

    env = Settings(_env_file=None, private_llm_daily_budget_cny="10", private_llm_prices=[])
    monkeypatch.setattr(billing, "get_settings", lambda: env)
    monkeypatch.setattr(llm, "get_settings", lambda: env)
    monkeypatch.setattr(settings_api, "get_settings", lambda: env)
    llm.set_llm_config_cache(None)

    def ok_client(base_url, **kwargs):
        def handler(request):
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-anth",
                    "model": "claude-sonnet-4-6",
                    "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
                },
            )
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), event_hooks=kwargs.get("event_hooks"))

    monkeypatch.setattr(llm, "model_client", ok_client)

    # Test & Connect with Anthropic preset (only needs key + preset fields, zero .env price setup)
    probe = await settings_api.test_llm(
        settings_api.LlmTest(
            provider="anthropic",
            base_url="https://api.anthropic.com/v1",
            model="claude-sonnet-4-6",
            api_key="sk-ant-synthetic-key",
            save_on_success=True,
            billing=settings_api.LlmBillingInput(daily_budget_cny="20"),
        ),
        ws=test_workspace,
        session=db_session,
    )
    assert probe["ok"] is True and probe["saved"] is True
    assert probe["config"]["active"] is True
    assert probe["config"]["preset_id"] == "anthropic"
    assert probe["config"]["billing"]["daily_budget_cny"] == "20"
    assert probe["config"]["billing"]["price_source"] == "preset"

    async with SessionLocal() as check_db:
        llm_row = await check_db.get(AppSetting, "llm")
        billing_row = await check_db.get(AppSetting, BILLING_SETTING_KEY)
        assert llm_row is not None and open_setting("llm", llm_row.value)["api_key"] == "sk-ant-synthetic-key"
        assert billing_row is not None and billing_row.value["daily_budget_cny"] == "20"

    # Upstream auth error does NOT overwrite saved config and returns structured error_detail
    def auth_fail_client(base_url, **kwargs):
        def handler(request):
            return httpx.Response(401, json={"error": {"code": "invalid_api_key", "message": "Invalid API Key"}})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), event_hooks=kwargs.get("event_hooks"))

    monkeypatch.setattr(llm, "model_client", auth_fail_client)
    failed = await settings_api.test_llm(
        settings_api.LlmTest(
            provider="openai",
            base_url="https://api.openai.com/v1",
            model="gpt-4.1-mini",
            api_key="sk-bad-key",
            save_on_success=True,
        ),
        ws=test_workspace,
        session=db_session,
    )
    assert failed["ok"] is False and failed["saved"] is False
    assert failed["error_detail"]["code"] == "LLM_AUTH_INVALID"
    assert failed["error_detail"]["details"]["upstream_status"] == 401
    # Previously saved anthropic config remains intact
    current = await settings_api.get_llm()
    assert current["provider"] == "anthropic"

    # Reset clears both llm and llm_billing
    await settings_api.reset_llm(session=db_session)
    async with SessionLocal() as check_db:
        assert await check_db.get(AppSetting, "llm") is None
        assert await check_db.get(AppSetting, BILLING_SETTING_KEY) is None
