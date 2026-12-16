"""Unit and ReAct integration tests for web_search anti-abuse guardrails (Plan A)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import types

import httpx
import pytest

from app.ai.harness.loop import BoundedReActBudget, ReActStepRecord, run_bounded_react_loop
from app.ai.harness.tools import AgentToolContext, ToolsetComposer, agent_tools_prompt
from app.ai.harness.tools.generic import WEB_SEARCH_SPEC, reset_web_search_guard_state
from app.ai.harness.tools.generic import search_tool as st_mod
from app.ai.harness.tools.generic.web_search_guard import (
    CHINA_TZ,
    WebSearchGuard,
    normalize_web_query,
    sanitize_provider_error,
)
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem


class _DummyAsyncSessionCtx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *args):
        return False


def _stub_settings(**overrides):
    defaults = {
        "bocha_api_key": "",
        "tavily_api_key": "",
        "brave_search_api_key": "",
        "searxng_base_url": "",
        "github_token": "",
        "web_search_max_calls_per_turn": 2,
        "web_search_per_minute_limit": 5,
        "web_search_daily_limit": 30,
        "web_search_cache_ttl_seconds": 900,
    }
    defaults.update(overrides)
    return types.SimpleNamespace(**defaults)


@pytest.fixture(autouse=True)
def _clean_guard(monkeypatch):
    reset_web_search_guard_state()
    for env_key in ("BOCHA_API_KEY", "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "SEARXNG_BASE_URL", "GITHUB_TOKEN"):
        monkeypatch.delenv(env_key, raising=False)
    yield
    reset_web_search_guard_state()


def test_web_search_prompt_and_tool_schema_enforce_restraint() -> None:
    zh = agent_tools_prompt("zh", include_web_search_tools=True)
    en = agent_tools_prompt("en", include_web_search_tools=True)
    assert "默认不调用" in zh
    assert "硬上限 2 次" in zh
    assert "search_knowledge" in zh
    assert "OFF by default" in en
    assert "hard cap 2 per turn" in en
    assert "NEVER use for stable textbook concepts" in WEB_SEARCH_SPEC.description
    assert "hard cap 2/turn" in WEB_SEARCH_SPEC.description


def test_web_search_guard_cache_ttl_and_daily_rollover() -> None:
    assert normalize_web_query("  Bocha\u3000AI   Search  ") == "bocha ai search"
    assert "[REDACTED]" in sanitize_provider_error("Auth failed for Bearer sk-1234567890abcdef and tvly-abcdef1234")
    assert "sk-1234567890abcdef" not in sanitize_provider_error("Auth failed for Bearer sk-1234567890abcdef")

    guard = WebSearchGuard(max_cache_entries=16)
    key = ("bocha", "general", "agent benchmark", 3)
    guard.put_cached(key, {"ok": True, "results": [{"title": "A"}]}, ttl_seconds=60, now_mono=100.0)
    hit = guard.get_cached(key, ttl_seconds=60, now_mono=120.0)
    assert hit is not None and hit["cached"] is True
    hit["results"].append({"title": "mutated"})
    hit2 = guard.get_cached(key, ttl_seconds=60, now_mono=125.0)
    assert hit2 is not None and len(hit2["results"]) == 1
    assert guard.get_cached(key, ttl_seconds=60, now_mono=161.0) is None

    # Failed payloads are never cached
    guard.put_cached(key, {"ok": False, "status": "error"}, ttl_seconds=60, now_mono=200.0)
    assert guard.get_cached(key, ttl_seconds=60, now_mono=205.0) is None

    # Per-minute limit + daily limit + UTC+8 midnight rollover
    day1 = datetime(2026, 12, 16, 23, 59, 0, tzinfo=CHINA_TZ)
    day2 = day1 + timedelta(minutes=2)
    assert guard.check_and_consume(1, per_minute_limit=2, daily_limit=3, now_mono=10.0, now_dt=day1).allowed is True
    assert guard.check_and_consume(1, per_minute_limit=2, daily_limit=3, now_mono=20.0, now_dt=day1).allowed is True
    rate_blocked = guard.check_and_consume(1, per_minute_limit=2, daily_limit=3, now_mono=25.0, now_dt=day1)
    assert rate_blocked.allowed is False
    assert rate_blocked.reason_code == "WEB_SEARCH_RATE_LIMITED"
    assert rate_blocked.retry_after_seconds is not None and rate_blocked.retry_after_seconds >= 40

    # After 60s window expires, 3rd daily call succeeds, 4th hits daily cap
    assert guard.check_and_consume(1, per_minute_limit=2, daily_limit=3, now_mono=80.0, now_dt=day1).allowed is True
    day_blocked = guard.check_and_consume(1, per_minute_limit=2, daily_limit=3, now_mono=90.0, now_dt=day1)
    assert day_blocked.allowed is False
    assert day_blocked.reason_code == "WEB_SEARCH_DAILY_QUOTA_EXCEEDED"

    # Separate workspace is unaffected; next UTC+8 day resets workspace 1
    assert guard.check_and_consume(2, per_minute_limit=2, daily_limit=3, now_mono=90.0, now_dt=day1).allowed is True
    assert guard.check_and_consume(1, per_minute_limit=2, daily_limit=3, now_mono=200.0, now_dt=day2).allowed is True


@pytest.mark.asyncio
async def test_web_search_bocha_403_reports_honest_error_without_github_lie(monkeypatch, caplog) -> None:
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "api.bochaai.com":
            return httpx.Response(
                403,
                json={"log_id": "abc", "code": "403", "message": "You do not have enough money or package quota"},
            )
        raise AssertionError(f"Must not silently fall back to {request.url.host} when Bocha is configured")

    monkeypatch.setattr(st_mod, "get_settings", lambda: _stub_settings(bocha_api_key="sk-fake-bocha-12345678"))
    ctx = AgentToolContext(workspace_id=10, session_id=1, message_id=1, web_search_enabled=True)
    with caplog.at_level("WARNING"):
        res = await st_mod.web_search_tool(
            None,
            ctx,
            st_mod.WebSearchArgs(query="MCP 2026 spec", focus="general", max_results=3),
            transport=httpx.MockTransport(_handler),
        )
    assert calls == ["api.bochaai.com"]
    assert res["ok"] is False
    assert res["status"] == "error"
    assert res["error_code"] == "web_search_quota_or_auth_failed"
    assert res["provider"] == "bocha"
    assert res["http_status"] == 403
    assert res["general_web_search_configured"] is True
    assert "enough money or package quota" in res["message"]
    assert "sk-fake-bocha" not in json.dumps(res, ensure_ascii=False)
    assert any("web_search_provider_failed" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_web_search_bocha_cache_and_quota_enforcement(monkeypatch) -> None:
    bocha_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal bocha_calls
        bocha_calls += 1
        return httpx.Response(
            200,
            json={
                "code": 200,
                "data": {
                    "webPages": {
                        "value": [
                            {"name": f"Result {bocha_calls}", "url": "https://example.com/r", "summary": "Fresh summary"}
                        ]
                    }
                },
            },
        )

    monkeypatch.setattr(
        st_mod,
        "get_settings",
        lambda: _stub_settings(
            bocha_api_key="sk-fake-bocha-12345678",
            web_search_per_minute_limit=2,
            web_search_daily_limit=10,
            web_search_cache_ttl_seconds=900,
        ),
    )
    ctx = AgentToolContext(workspace_id=20, session_id=1, message_id=1, web_search_enabled=True)
    transport = httpx.MockTransport(_handler)

    r1 = await st_mod.web_search_tool(None, ctx, st_mod.WebSearchArgs(query="  DeepSeek  R2  ", max_results=2), transport=transport)
    assert r1["ok"] is True and r1["provider"] == "bocha" and r1["cached"] is False
    # Normalized duplicate hits cache without burning quota or hitting network
    r2 = await st_mod.web_search_tool(None, ctx, st_mod.WebSearchArgs(query="deepseek r2", max_results=2), transport=transport)
    assert r2["ok"] is True and r2["cached"] is True and r2["results"] == r1["results"]
    assert bocha_calls == 1

    # 2nd distinct query consumes 2nd per-minute slot
    r3 = await st_mod.web_search_tool(None, ctx, st_mod.WebSearchArgs(query="LangGraph v1", max_results=2), transport=transport)
    assert r3["ok"] is True and bocha_calls == 2

    # 3rd distinct query within same minute is denied cleanly
    r4 = await st_mod.web_search_tool(None, ctx, st_mod.WebSearchArgs(query="Qwen3 release", max_results=2), transport=transport)
    assert r4["ok"] is False and r4["status"] == "denied" and r4["error_code"] == "WEB_SEARCH_RATE_LIMITED"
    assert bocha_calls == 2


@pytest.mark.asyncio
async def test_web_search_falls_over_from_bocha_to_tavily_when_both_configured(monkeypatch) -> None:
    visited: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        visited.append(request.url.host)
        if request.url.host == "api.bochaai.com":
            return httpx.Response(403, json={"code": "403", "message": "quota exhausted"})
        if request.url.host == "api.tavily.com":
            return httpx.Response(200, json={"results": [{"title": "Tavily Hit", "url": "https://t.example", "content": "ok"}]})
        return httpx.Response(404)

    monkeypatch.setattr(
        st_mod,
        "get_settings",
        lambda: _stub_settings(bocha_api_key="sk-bocha-12345678", tavily_api_key="tvly-test-12345678"),
    )
    ctx = AgentToolContext(workspace_id=30, session_id=1, message_id=1, web_search_enabled=True)
    res = await st_mod.web_search_tool(
        None,
        ctx,
        st_mod.WebSearchArgs(query="Agent harness", max_results=2),
        transport=httpx.MockTransport(_handler),
    )
    assert visited == ["api.bochaai.com", "api.tavily.com"]
    assert res["ok"] is True and res["provider"] == "tavily"


@pytest.mark.asyncio
async def test_react_loop_enforces_dedicated_web_search_turn_cap() -> None:
    from app.ai.harness.contracts.specs import RuntimeCapabilities

    tools = ToolsetComposer().compose(RuntimeCapabilities(web_search_enabled=True))
    executed_queries: list[str] = []
    llm_choices: list[str | None] = []

    async def fake_executor(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        del session_factory, ctx, registry, budget
        args = json.loads(tc_arguments) if isinstance(tc_arguments, str) else dict(tc_arguments)
        executed_queries.append(f"{tc_name}:{args.get('query')}")
        payload = {"ok": True, "status": "ok", "results": [{"title": args.get("query"), "url": "https://example.com"}]}
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(payload, ensure_ascii=False)},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def llm_caller(msgs, passed_tools, tool_choice, round_no):
        del msgs, passed_tools
        llm_choices.append(tool_choice)
        if tool_choice == "none":
            return LLMCallResult(ok=True, content="基于前两次检索结果直接作答。", finish_reason="stop")
        return LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(id=f"tc_ws_{round_no + 1}", name="web_search", arguments=json.dumps({"query": f"query {round_no + 1}"})),
            ),
        )

    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_ws_1", name="web_search", arguments='{"query":"query 1"}'),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "查一下最新资料"}],
        tools=tools,
        llm_caller=llm_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1, web_search_enabled=True),
        budget=BoundedReActBudget(max_rounds=6, max_tool_calls=12, max_same_tool_calls_per_turn=8, max_web_search_calls_per_turn=2),
        tool_executor=fake_executor,
    )
    assert executed_queries == ["web_search:query 1", "web_search:query 2"]
    assert outcome.non_visual_tool_calls_executed == 2
    assert outcome.steps[-1].error_code == "web_search_turn_cap_reached"
    assert outcome.stop_reason == "tool_repeat_cap_reached"
    assert llm_choices[-1] == "none"
    assert "直接作答" in outcome.final_text


@pytest.mark.asyncio
async def test_web_search_bocha_http200_error_code_and_zero_key_github_error(monkeypatch) -> None:
    def _bocha_err_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.bochaai.com"
        return httpx.Response(200, json={"code": 403, "msg": "package quota exhausted"})

    monkeypatch.setattr(st_mod, "get_settings", lambda: _stub_settings(bocha_api_key="sk-fake-bocha-12345678"))
    ctx = AgentToolContext(workspace_id=40, session_id=1, message_id=1, web_search_enabled=True)
    res = await st_mod.web_search_tool(
        None,
        ctx,
        st_mod.WebSearchArgs(query="Bocha business code test", max_results=2),
        transport=httpx.MockTransport(_bocha_err_handler),
    )
    assert res["ok"] is False
    assert res["error_code"] == "web_search_quota_or_auth_failed"
    assert res["provider"] == "bocha"
    assert res["general_web_search_configured"] is True

    # Zero-key mode: GitHub 403 rate limit reports honest error instead of ok=True, results=[]
    monkeypatch.setattr(st_mod, "get_settings", lambda: _stub_settings())
    gh_err = await st_mod.web_search_tool(
        None,
        AgentToolContext(workspace_id=41, session_id=1, message_id=1, web_search_enabled=True),
        st_mod.WebSearchArgs(query="some repo", max_results=2),
        transport=httpx.MockTransport(lambda req: httpx.Response(403, json={"message": "API rate limit exceeded"})),
    )
    assert gh_err["ok"] is False
    assert gh_err["provider"] == "github_public_fallback"
    assert gh_err["general_web_search_configured"] is False
    assert gh_err["error_code"] == "web_search_quota_or_auth_failed"


@pytest.mark.asyncio
async def test_react_loop_web_search_cap_does_not_shrink_search_knowledge_cap() -> None:
    from app.ai.harness.contracts.specs import RuntimeCapabilities

    tools = ToolsetComposer().compose(RuntimeCapabilities(web_search_enabled=True))
    executed: list[str] = []

    async def fake_executor(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        del session_factory, ctx, registry, budget
        args = json.loads(tc_arguments) if isinstance(tc_arguments, str) else dict(tc_arguments)
        executed.append(f"{tc_name}:{args.get('query')}")
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True, "hits": []}, ensure_ascii=False)},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def llm_caller(msgs, passed_tools, tool_choice, round_no):
        del msgs, passed_tools
        if tool_choice == "none" or round_no >= 3:
            return LLMCallResult(ok=True, content="知识库三连查询完成。", finish_reason="stop")
        return LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(id=f"tc_sk_{round_no + 1}", name="search_knowledge", arguments=json.dumps({"query": f"kb {round_no + 1}"})),
            ),
        )

    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_sk_1", name="search_knowledge", arguments='{"query":"kb 1"}'),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "对比知识库"}],
        tools=tools,
        llm_caller=llm_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1, web_search_enabled=True),
        budget=BoundedReActBudget(max_rounds=6, max_tool_calls=12, max_same_tool_calls_per_turn=4, max_web_search_calls_per_turn=2),
        tool_executor=fake_executor,
    )
    assert executed == ["search_knowledge:kb 1", "search_knowledge:kb 2", "search_knowledge:kb 3"]
    assert outcome.stop_reason == "completed"

