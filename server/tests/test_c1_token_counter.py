"""C1 regression suite: model-aware TokenCounter vs UTF-8 byte distortion,
zero-network cold-cache safety, ToolCallItem dataclass support, model-family honesty,
chat-template framing overhead, and billing_ceiling invariants.
"""
from __future__ import annotations

import socket

from app.ai.primitives import token_counter as tc_mod
from app.ai.llm.adapter import ToolCallItem, prompt_messages
from app.domains.study.chat import fit_messages
from app.ai.primitives.token_counter import TokenCounter


def test_token_counter_eliminates_chinese_utf8_overestimate_and_reports_honest_method():
    counter = TokenCounter()
    chinese_prose = "你好，我们来系统梳理 AI Agent 的上下文工程、ReAct 工具调用循环与评分护栏设计。" * 20

    openai_est = counter.count_text(chinese_prose, provider="openai", model="gpt-4.1-mini")
    if tc_mod._has_local_tiktoken_cache("o200k_base"):
        assert openai_est.exact is True
        assert openai_est.method == "tiktoken:o200k_base"
    assert openai_est.tokens < openai_est.utf8_bytes * 0.55

    gpt4_legacy = counter.count_text(chinese_prose, provider="openai", model="gpt-4-0314")
    if tc_mod._has_local_tiktoken_cache("cl100k_base"):
        assert gpt4_legacy.exact is True
        assert gpt4_legacy.method == "tiktoken:cl100k_base"

    # Generic relay configured as provider="openai" with non-OpenAI model MUST NOT claim exact=True!
    relay_deepseek = counter.count_text(chinese_prose, provider="openai", model="deepseek-v4")
    assert relay_deepseek.exact is False
    assert "not_actual_tokens" in relay_deepseek.method

    empty_model = counter.count_text(chinese_prose, provider="openai", model="")
    assert empty_model.exact is False
    assert "not_actual_tokens" in empty_model.method


def test_cold_tiktoken_cache_never_triggers_network_or_dns(monkeypatch, tmp_path):
    """When TIKTOKEN_CACHE_DIR is empty, TokenCounter must degrade in 0ms with zero DNS/HTTP."""
    tc_mod._load_tiktoken_encoding.cache_clear()
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "empty-cache"))

    def forbid_dns(*args, **kwargs):
        raise AssertionError("TokenCounter must never perform network/DNS on cold cache")

    monkeypatch.setattr(socket, "getaddrinfo", forbid_dns)
    try:
        counter = TokenCounter()
        est = counter.count_text("离线无外网环境下的中文与代码混合测试 def run(): return 1", provider="openai", model="gpt-4o")
        assert est.exact is False
        assert est.method == "calibrated_subword_x1.15_not_actual_tokens"
        assert est.tokens > 0
        assert counter.count_text("", provider="openai", model="gpt-4o").method == "calibrated_subword_x1.15_not_actual_tokens"
    finally:
        tc_mod._load_tiktoken_encoding.cache_clear()


def test_count_messages_and_billing_ceiling_support_frozen_tool_call_item_dataclass():
    counter = TokenCounter()
    tc = ToolCallItem(id="call_99", name="read_claim", arguments='{"claim_id":"C-01"}')
    msgs = [
        {"role": "system", "content": "Agent"},
        {"role": "user", "content": "Check C-01"},
        {"role": "assistant", "content": None, "tool_calls": [tc]},
        {"role": "tool", "tool_call_id": "call_99", "name": "read_claim", "content": '{"ok":true}'},
    ]
    est = counter.count_messages(msgs, provider="openai", model="gpt-4o")
    ceiling = counter.billing_ceiling(msgs, provider="openai", model="gpt-4o")
    assert est.tokens > 20
    assert ceiling >= est.tokens


def test_count_messages_accounts_for_per_message_framing_and_tool_schemas():
    counter = TokenCounter()
    many_short = [{"role": "user" if i % 2 == 0 else "assistant", "content": "a"} for i in range(50)]
    est = counter.count_messages(many_short, provider="openai", model="gpt-4o")
    assert est.utf8_bytes == 50
    assert est.tokens >= 250

    with_tools = counter.count_messages(
        prompt_messages("sys", "use tool"),
        tools=[{"type": "function", "function": {"name": "get_claim", "parameters": {"type": "object"}}}],
        provider="openai",
        model="gpt-4o",
    )
    without_tools = counter.count_messages(prompt_messages("sys", "use tool"), provider="openai", model="gpt-4o")
    assert with_tools.tokens > without_tools.tokens + 15


def test_offline_subword_fallback_handles_chinese_and_dense_code_without_tiktoken(monkeypatch):
    monkeypatch.setattr(tc_mod, "_load_tiktoken_encoding", lambda _name: None)
    counter = TokenCounter()

    cn = "面向对象与函数式编程在并发状态管理上的核心取舍是什么？" * 10
    cn_est = counter.count_text(cn, provider="openai", model="gpt-4o")
    assert cn_est.exact is False
    assert cn_est.method == "calibrated_subword_x1.15_not_actual_tokens"
    assert cn_est.tokens < cn_est.utf8_bytes * 0.6

    dense_symbols = "{a[0]:(b+c)*d-e/f%g^h&i|j~k<l>m!n?o:p;q,r.s}" * 10
    sym_est = counter.count_text(dense_symbols, provider="unknown", model="custom")
    assert sym_est.tokens >= len(dense_symbols) * 0.9


def test_study_chat_fit_messages_retains_more_chinese_turns_under_token_budget():
    turns = [{"id": i, "speaker": "user" if i % 2 == 0 else "assistant", "text": "深入分析检索增强生成" * 90} for i in range(6)]
    fitted = fit_messages({"turns": turns, "materials": []}, "继续追问", "中文教练", 10000, provider="openai", model="gpt-4.1")
    assert len(fitted) == 1 + 6 + 1
    assert "earlier_excerpts" not in fitted[-1]["content"]


def test_billing_ceiling_preserves_wire_floor_and_protects_high_framing_conversations():
    counter = TokenCounter()
    assert counter.billing_ceiling(prompt_messages("s", "u"), provider="synthetic", model="model-a") == 386
    assert counter.billing_ceiling(prompt_messages("", "a" * 4616), provider="synthetic", model="model-a") == 5000

    many = [{"role": "user", "content": "x"} for _ in range(200)]
    ceiling = counter.billing_ceiling(many, provider="openai", model="gpt-4o")
    est = counter.count_messages(many, provider="openai", model="gpt-4o")
    assert ceiling >= est.tokens
