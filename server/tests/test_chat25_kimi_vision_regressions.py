"""Regression tests for /chat/25 root causes:
1. Fixed-temperature Kimi models (`kimi-k3*`, `kimi-k2.5*`) must omit `temperature` to avoid HTTP 400.
2. `messages_input_ceiling` must accept valid multimodal `content` lists so Vision LLM imports pass real billing `reserve()`.
3. OCR rules fallback must not misparse mobile screenshot timestamps (`22:53`) as bogus numeric question `"53"`.
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest
from model_transport_fixtures import install_model_transport
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db as db_mod
from app.ai.harness.context.token_counter import IMAGE_PART_FIXED_TOKENS
from app.ai.llm import adapter as llm_mod
from app.ai.llm import billing as billing_mod
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError, messages_input_ceiling
from app.ai.llm.dialect import resolve_dialect
from app.config import Settings
from app.domains.bank.import_text import extract_structured_questions, split_interview_noise
from app.domains.study.import_extract import extract_questions_via_vision
from app.models.private_model import PrivateModelCall
from test_llm_stream_transport import Body, DONE, frame

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def test_dialect_strips_temperature_for_kimi_fixed_temp_models():
    """`kimi-k3*` and `kimi-k2.5*` (including org-prefixed IDs) omit `temperature`; other models keep it."""
    for provider in ("gateway", "openai", "custom", "moonshot"):
        for model in ("kimi-k3.1-pro", "kimi-k3", "moonshotai/kimi-k3.1-pro", "kimi-k2.5", "moonshot/kimi-k2.5"):
            payload = {"model": model, "messages": [{"role": "user", "content": "hi"}], "temperature": 0.2}
            resolve_dialect(provider, model).apply_request_options(
                payload,
                cfg={"model": model},
                stream=True,
                json_mode=False,
                response_format=None,
                tools=None,
                tool_choice=None,
                reasoning_effort=None,
            )
            assert "temperature" not in payload, f"Expected temperature stripped for {provider}/{model}"

    for provider, model in (
        ("gateway", "deepseek-v4-flash"),
        ("deepseek", "deepseek-chat"),
        ("openai", "gpt-4.1-mini"),
        ("gateway", "qwen4-max"),
    ):
        payload = {"model": model, "messages": [{"role": "user", "content": "hi"}], "temperature": 0.2}
        resolve_dialect(provider, model).apply_request_options(
            payload,
            cfg={"model": model},
            stream=False,
            json_mode=False,
            response_format=None,
            tools=None,
            tool_choice=None,
            reasoning_effort=None,
        )
        assert payload["temperature"] == 0.2, f"Expected temperature preserved for {provider}/{model}"


@pytest.mark.asyncio
async def test_adapter_complete_kimi_k3_omits_temperature_for_stream_tools_and_json_mode(
    monkeypatch, mock_private_billing
):
    sent_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent_payloads.append(body)
        if body.get("stream"):
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=Body([frame("OK"), frame(finish="stop"), DONE]),
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-kimi-1",
                "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(handler))
    adapter = AgentAdapter()
    kimi_cfg = {
        "provider": "gateway",
        "base_url": "https://gateway.invalid/v1",
        "model": "kimi-k3.1-pro",
        "api_key": "sk-synthetic",
    }
    sample_tools = [
        {
            "type": "function",
            "function": {
                "name": "get_ping",
                "description": "Return pong",
                "parameters": {"type": "object", "properties": {"x": {"type": "string"}}},
            },
        }
    ]

    r_stream = await adapter.complete(
        prompt_messages("You are a tutor.", "讲一下 RAG"),
        cfg=kimi_cfg,
        tools=sample_tools,
        tool_choice="auto",
        stream=True,
    )
    assert r_stream.ok is True
    assert "temperature" not in sent_payloads[-1]

    r_json = await adapter.complete(
        prompt_messages("Return JSON.", "Extract"),
        cfg={**kimi_cfg, "thinking": "disabled"},
        json_mode=True,
        stream=False,
    )
    assert r_json.ok is True
    assert "temperature" not in sent_payloads[-1]
    assert sent_payloads[-1]["thinking"] == {"type": "disabled"}

    ds_cfg = {**kimi_cfg, "model": "deepseek-v4-flash"}
    r_ds = await adapter.complete(prompt_messages("sys", "hi"), cfg=ds_cfg, stream=False)
    assert r_ds.ok is True
    assert sent_payloads[-1]["temperature"] == 0.2


def test_messages_input_ceiling_accepts_multimodal_image_url_and_rejects_malformed():
    fake_b64 = base64.b64encode(TINY_PNG).decode("ascii")
    multimodal = [
        {"role": "system", "content": "Extract questions."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "请解析面经截图"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{fake_b64}", "detail": "auto"}},
            ],
        },
    ]
    ceiling = messages_input_ceiling(multimodal, provider="gateway", model="kimi-k3.1-pro")
    assert ceiling >= IMAGE_PART_FIXED_TOKENS

    anthropic_blocks = [
        {"role": "system", "content": [{"type": "text", "text": "Cached system prompt", "cache_control": {"type": "ephemeral"}}]},
        {"role": "user", "content": "hi"},
    ]
    assert messages_input_ceiling(anthropic_blocks, provider="anthropic", model="claude-sonnet-4-6") > 0

    bad_cases = [
        [{"role": "user", "content": 123}],
        [{"role": "user", "content": []}],
        [{"role": "user", "content": [{"type": "audio", "data": "abc"}]}],
        [{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}],
        [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "   "}}]}],
        [{"role": "user", "content": [{"type": "text", "text": 42}]}],
        [{"role": "user", "content": [{"type": "text", "text": "x"}] * 13}],
    ]
    for bad_msgs in bad_cases:
        with pytest.raises(BudgetPolicyError) as exc_info:
            messages_input_ceiling(bad_msgs, provider="gateway", model="kimi-k3.1-pro")
        assert exc_info.value.code == "BILLING_CONFIGURATION"
        assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_vision_extraction_passes_real_billing_reserve_with_kimi_k3(monkeypatch, db_session, test_workspace):
    """End-to-end Vision import with REAL PostgreSQL billing reserve/settle (no mock_private_billing)."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    async with factory.begin() as db:
        await db.execute(delete(PrivateModelCall))
    monkeypatch.setattr(billing_mod, "SessionLocal", factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)

    settings = Settings(_env_file=None, private_llm_prices=[{
        "provider": "gateway", "base_url": "https://gateway.invalid/v1", "model": "kimi-k3.1-pro",
        "input_cny_per_million": "2", "output_cny_per_million": "12",
    }])
    monkeypatch.setattr(billing_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(llm_mod, "get_settings", lambda: settings)

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-vis-1",
                "model": "kimi-k3.1-pro",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "questions": [
                                        {"title": "如何让大模型不使用先验知识？", "skill_key": "agent", "confidence": 0.94}
                                    ],
                                    "interview_notes": ["反问2min"],
                                },
                                ensure_ascii=False,
                            ),
                        },
                    }
                ],
                "usage": {"prompt_tokens": 1300, "completion_tokens": 45, "total_tokens": 1345},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(handler))
    cfg = {
        "provider": "gateway",
        "base_url": "https://gateway.invalid/v1",
        "model": "kimi-k3.1-pro",
        "api_key": "sk-synthetic",
        "vision": True,
    }
    scope = BillingScope(test_workspace.id, "chat_import:25")
    questions, meta, notes = await extract_questions_via_vision(
        [("interview.png", TINY_PNG)],
        cfg=cfg,
        billing_scope=scope,
        return_notes=True,
    )

    assert questions is not None and len(questions) == 1
    assert questions[0]["title"] == "如何让大模型不使用先验知识？"
    assert questions[0]["extraction_method"] == "vision_llm"
    assert notes == ["反问2min"]
    assert len(captured) == 1
    assert "temperature" not in captured[0]
    assert captured[0]["thinking"] == {"type": "disabled"}
    assert captured[0]["response_format"] == {"type": "json_object"}
    assert any(p.get("type") == "image_url" for p in captured[0]["messages"][1]["content"])

    async with factory() as db:
        rows = list((await db.scalars(select(PrivateModelCall))).all())
    assert len(rows) == 1
    assert rows[0].state == "SETTLED"
    assert rows[0].input_ceiling >= IMAGE_PART_FIXED_TOKENS


def test_ocr_fallback_rules_ignore_phone_clock_timestamp_and_pure_numeric_titles():
    """Mobile screenshot status-bar clock (`22:53`) must not become question #1 titled `'53'`."""
    ocr_text = (
        "22:53\n"
        "品 47%\n"
        "abe\n"
        "关注\n"
        "阶跃agnent研发高强度拷打面试记录\n"
        "时长1小时，整场没有闲聊，一直在高密度的问答，记录一下吧。\n"
        "1. 项目介绍和深挖\n"
        "2. 口述算法题\n"
        "3. 评测怎么做的\n"
        "4. 如何让大模型不使用先验知识\n"
        "反问2min\n"
    )
    raw_items = extract_structured_questions(ocr_text, include_numbered_answers=True)
    kept, notes = split_interview_noise(raw_items, ocr_text)
    titles = [item["title"] for item in kept]
    assert "53" not in titles
    assert titles == ["项目介绍和深挖", "口述算法题", "评测怎么做的", "如何让大模型不使用先验知识"]

    # Real numbered questions with colons still parse cleanly.
    colon_text = "1: RAG 和微调怎么选？\n2: 讲一下 MCP 工具协议\n"
    colon_items = extract_structured_questions(colon_text, include_numbered_answers=True)
    colon_kept, _ = split_interview_noise(colon_items, colon_text)
    assert [item["title"] for item in colon_kept] == ["RAG 和微调怎么选？", "讲一下 MCP 工具协议"]
