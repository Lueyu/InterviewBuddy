"""Tests for unified error catalog, upstream LLM parsing, outbound sub-codes, and F7 redaction."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.ai.llm import adapter as llm
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.api.error_catalog import (
    ERROR_CATALOG,
    build_error_object,
    classify_llm_error,
    parse_upstream_error_body,
    sanitize_upstream_text,
)
from app.api.errors import error_payload
from app.platform.security import outbound as model_outbound


def test_all_billing_codes_have_distinct_bilingual_messages_and_redaction():
    codes = [
        "MODEL_PRICE_REQUIRED",
        "DAILY_BUDGET_EXHAUSTED",
        "DAILY_BUDGET_REQUIRED",
        "RESERVATION_EXCEEDED",
        "OUTPUT_LIMIT_REQUIRED",
        "BILLING_UNAVAILABLE",
        "BILLING_CALL_MISSING",
        "BILLING_SCOPE_REQUIRED",
        "BILLING_CONFIGURATION",
        "RECOVERY_QUARANTINED",
    ]
    zh_messages = set()
    en_messages = set()
    for code in codes:
        zh = build_error_object(
            code,
            lang="zh-CN",
            context={"provider": "deepseek", "model": "deepseek-v4.1-flash", "base_url": "https://api.deepseek.com"},
            request_id="a" * 32,
        )
        en = build_error_object(
            code,
            lang="en",
            context={"provider": "deepseek", "model": "deepseek-v4.1-flash", "base_url": "https://api.deepseek.com"},
            request_id="a" * 32,
        )
        assert zh["code"] == code
        assert zh["title"] and zh["message"] and zh["hint"]
        assert en["title"] and en["message"] and en["hint"]
        assert "私有模型计费未完成" not in zh["message"]
        zh_messages.add(zh["message"])
        en_messages.add(en["message"])
    assert len(zh_messages) == len(codes)
    assert len(en_messages) == len(codes)

    local_price = build_error_object(
        "MODEL_PRICE_REQUIRED",
        lang="zh-CN",
        context={"provider": "deepseek", "model": "deepseek-v4.1-flash", "base_url": "https://api.deepseek.com"},
        public=False,
    )
    assert "deepseek-v4.1-flash" in local_price["message"]
    assert local_price["action"] == {"type": "open_billing_config", "label": "配置单价 / 开启仅统计 Token"}
    assert local_price["details"]["base_url"] == "https://api.deepseek.com"

    public_price = build_error_object(
        "MODEL_PRICE_REQUIRED",
        lang="zh-CN",
        context={"provider": "deepseek", "model": "deepseek-v4.1-flash", "base_url": "https://api.deepseek.com"},
        public=True,
    )
    assert "base_url" not in public_price["details"]
    assert public_price["action"] is None
    assert "高级设置" not in public_price["hint"]


def test_sanitize_and_parse_upstream_error_body_strips_secrets_and_html():
    raw = json.dumps({
        "error": {
            "code": "invalid_api_key",
            "type": "authentication_error",
            "message": "Incorrect API key provided: sk-proj-supersecret1234567890 with Bearer mytoken987654321",
        }
    }).encode("utf-8")
    parsed = parse_upstream_error_body(raw)
    assert parsed["upstream_code"] == "invalid_api_key"
    assert parsed["upstream_type"] == "authentication_error"
    assert "supersecret" not in parsed["upstream_message"]
    assert "mytoken987654321" not in parsed["upstream_message"]
    assert "sk-[REDACTED]" in parsed["upstream_message"]
    assert "Bearer [REDACTED]" in parsed["upstream_message"]

    assert sanitize_upstream_text("<!DOCTYPE html><html><body>502 Bad Gateway</body></html>") is None
    assert "AIza[REDACTED]" in (sanitize_upstream_text("API key AIzaSySecretKey123456789 invalid") or "")


@pytest.mark.parametrize(
    "error_info,expected_code",
    [
        ({"kind": "configuration"}, "LLM_NOT_CONFIGURED"),
        ({"kind": "timeout"}, "LLM_TIMEOUT"),
        ({"kind": "network"}, "LLM_NETWORK_ERROR"),
        ({"kind": "http", "status": 401, "upstream_code": "invalid_api_key"}, "LLM_AUTH_INVALID"),
        ({"kind": "http", "status": 402, "upstream_message": "Insufficient Balance"}, "LLM_INSUFFICIENT_BALANCE"),
        ({"kind": "http", "status": 429, "upstream_code": "insufficient_quota"}, "LLM_INSUFFICIENT_BALANCE"),
        ({"kind": "http", "status": 404, "upstream_code": "model_not_found"}, "LLM_MODEL_NOT_FOUND"),
        ({"kind": "http", "status": 400, "upstream_message": "Model Not Exist"}, "LLM_MODEL_NOT_FOUND"),
        ({"kind": "http", "status": 429, "retry_after": 12}, "LLM_RATE_LIMITED"),
        ({"kind": "http", "status": 400, "upstream_code": "context_length_exceeded"}, "LLM_CONTEXT_TOO_LONG"),
        ({"kind": "http", "status": 400, "upstream_message": "bad param"}, "LLM_BAD_REQUEST"),
        ({"kind": "http", "status": 503}, "LLM_UPSTREAM_ERROR"),
        ({"kind": "invalid_response"}, "LLM_INVALID_RESPONSE"),
    ],
)
def test_classify_llm_error_mapping(error_info, expected_code):
    code, ctx, _ = classify_llm_error(
        error_info,
        cfg={"provider": "deepseek", "model": "deepseek-chat", "base_url": "https://api.deepseek.com"},
    )
    assert code == expected_code
    assert ctx["provider"] == "deepseek"
    assert ctx["model"] == "deepseek-chat"


@pytest.mark.parametrize("lang", ["zh-CN", "en"])
def test_unverified_llm_reply_does_not_claim_the_endpoint_was_reached(lang):
    # The adapter may fail before any response headers are available.
    code, context, _ = classify_llm_error({"kind": "invalid_response"})
    failure = build_error_object(code, lang=lang, context=context)
    text = (failure["title"] + " " + failure["message"]).lower()
    assert "已连通" not in text and "endpoint responded" not in text
    assert ("未收到" if lang == "zh-CN" else "no usable") in text


def test_outbound_subcodes_preserved_locally_and_collapsed_publicly():
    policy = model_outbound.ModelOutboundPolicy(frozenset())
    with pytest.raises(model_outbound.OutboundPolicyError) as bad_url:
        policy.endpoint("ftp://api.deepseek.com")
    assert bad_url.value.reason_code == "OUTBOUND_INVALID_URL"
    assert bad_url.value.detail == {"code": "MODEL_OUTBOUND_POLICY", "message": model_outbound.SAFE_MESSAGE}

    with pytest.raises(model_outbound.OutboundPolicyError) as http_err:
        policy.endpoint("http://api.deepseek.com")
    assert http_err.value.reason_code == "OUTBOUND_HTTP_NOT_ALLOWED"

    with pytest.raises(model_outbound.OutboundPolicyError) as priv_err:
        policy.endpoint("https://127.0.0.1:8080")
    assert priv_err.value.reason_code == "OUTBOUND_PRIVATE_IP_BLOCKED"

    local_scope = {"headers": [], "app": SimpleNamespace(state=SimpleNamespace(error_exposure_public=False))}
    public_scope = {"headers": [], "app": SimpleNamespace(state=SimpleNamespace(error_exposure_public=True))}
    local_body = error_payload(local_scope, 422, http_err.value.detail, error_code=http_err.value.reason_code)
    public_body = error_payload(public_scope, 422, http_err.value.detail, error_code=http_err.value.reason_code)

    assert local_body["detail"] == {"code": "MODEL_OUTBOUND_POLICY", "message": model_outbound.SAFE_MESSAGE}
    assert local_body["error"]["code"] == "OUTBOUND_HTTP_NOT_ALLOWED"
    assert "HTTPS" in local_body["error"]["message"]
    assert public_body["error"]["code"] == "MODEL_OUTBOUND_POLICY"
    assert "MODEL_LOCAL_ORIGINS" not in public_body["error"]["hint"]


@pytest.mark.asyncio
async def test_adapter_parses_upstream_http_error_body_for_nonstream_and_stream(monkeypatch):
    def fake_client(base_url, **kwargs):
        def handler(request):
            return httpx.Response(
                402,
                json={"error": {"code": "insufficient_balance", "message": "Insufficient Balance for sk-secret12345678"}},
                headers={"x-request-id": "req-upstream-42"},
            )
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), event_hooks=kwargs.get("event_hooks"))

    monkeypatch.setattr(llm, "model_client", fake_client)
    monkeypatch.setattr(llm, "reserve", AsyncMock(return_value="call-1"))
    monkeypatch.setattr(
        llm,
        "settle",
        AsyncMock(return_value=SimpleNamespace(id="call-1", state="SETTLED", actual_nano_cny=0, charged_nano_cny=0, billing_mode="metered")),
    )
    monkeypatch.setattr(llm.AgentAdapter, "_record_metric", AsyncMock())
    cfg = {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "api_key": "sk-test"}

    for stream_mode in (False, True):
        res = await llm.AgentAdapter().complete(
            llm.prompt_messages("s", "u"),
            cfg=cfg,
            stream=stream_mode,
            billing_scope=BillingScope(1, "test:upstream"),
        )
        assert not res.ok
        assert res.error is not None
        assert res.meta["error_code"] == "LLM_INSUFFICIENT_BALANCE"
        assert res.error == {"kind": "http", "status": 402, "request_id": "req-upstream-42"}
        assert res.upstream_error is not None
        assert res.upstream_error["upstream_code"] == "insufficient_balance"
        assert "sk-secret12345678" not in res.upstream_error["upstream_message"]
        assert "sk-secret12345678" not in json.dumps(res.meta)
        assert "upstream_message" not in json.dumps(res.meta)


def test_budget_policy_error_has_specific_message_and_context():
    exc = BudgetPolicyError(
        "MODEL_PRICE_REQUIRED",
        status=503,
        context={"provider": "deepseek", "model": "deepseek-v4.1-flash", "base_url": "https://api.deepseek.com"},
    )
    assert "deepseek-v4.1-flash" in exc.detail["message"]
    assert "MODEL_PRICE_REQUIRED" in str(exc)
    assert exc.error_context["model"] == "deepseek-v4.1-flash"
    assert "MODEL_PRICE_REQUIRED" in ERROR_CATALOG
