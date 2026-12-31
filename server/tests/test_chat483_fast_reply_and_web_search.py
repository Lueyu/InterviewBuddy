"""Regressions for /chat/483: fast-reply dynamic tail directive, external-spec routing, and web_search recall/relevance."""
from __future__ import annotations

import json
import types
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.ai.harness.context.tool_gating import apply_turn_runtime_directives
from app.ai.harness.loop.turn_runner import TurnDomainHooks, run_turn
from app.ai.harness.tools import AgentToolContext, agent_tools_prompt
from app.ai.harness.tools.generic import WEB_SEARCH_SPEC, reset_web_search_guard_state
from app.ai.harness.tools.generic import search_tool as st_mod
from app.ai.harness.tools.generic.web_search_guard import (
    build_bocha_request_body,
    build_tavily_request_body,
    extract_query_anchors,
    rank_and_assess_web_results,
)
from app.ai.llm.adapter.types import LLMCallResult
from app.domains.study.coach_contract import apply_device_status_context


def _stub_settings(**overrides: Any) -> Any:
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
def _clean_guard(monkeypatch: pytest.MonkeyPatch):
    reset_web_search_guard_state()
    for env_key in ("BOCHA_API_KEY", "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "SEARXNG_BASE_URL", "GITHUB_TOKEN"):
        monkeypatch.delenv(env_key, raising=False)
    yield
    reset_web_search_guard_state()


def test_bocha_and_tavily_request_builders_apply_focus_freshness_and_overfetch() -> None:
    td = build_bocha_request_body("Qwen4 DashScope 上下文缓存 TTL 有效期", focus="tech_docs", max_results=5)
    assert td["freshness"] == "oneYear"
    assert td["exclude"] == "php.cn"
    assert td["count"] >= 8
    assert td["summary"] is True

    gen_recent = build_bocha_request_body("现在qwen4的TTL是多少", focus="general", max_results=5)
    assert gen_recent["freshness"] == "oneYear"
    assert "exclude" not in gen_recent
    assert gen_recent["count"] >= 8

    gen_timeless = build_bocha_request_body("binary search tree rotation", focus="general", max_results=3)
    assert gen_timeless["freshness"] == "noLimit"

    explicit = build_bocha_request_body("MCP spec", focus="general", max_results=4, freshness="month")
    assert explicit["freshness"] == "oneMonth"
    explicit_all = build_bocha_request_body("Qwen4 release", focus="tech_docs", max_results=4, freshness="all")
    assert explicit_all["freshness"] == "noLimit"

    tav_td = build_tavily_request_body(
        "Qwen4 DashScope context cache TTL",
        focus="tech_docs",
        max_results=5,
        api_key="tvly-test",
    )
    assert tav_td["search_depth"] == "advanced"
    assert tav_td["time_range"] == "year"


def test_rank_and_assess_web_results_detects_session483_spam_and_promotes_relevant_hits() -> None:
    exact, stems = extract_query_anchors("Qwen4 DashScope 上下文缓存 TTL 有效期")
    assert "qwen4" in exact
    assert "dashscope" in exact
    assert "qwen" in stems

    # Exact failure mode from production /chat/483: Bocha returned Nginx/IE8/Memcached spam.
    spam_hits = [
        {"title": "缓存有效期怎么配置-Nginx-PHP中文网", "url": "https://www.php.cn/faq/3318297.html", "snippet": "L1本地缓存TTL设1-15分钟"},
        {"title": "第4课: 设置生存时间 (TTL) 值", "url": "http://msdn.microsoft.com/zh-cn/cc956164.aspx", "snippet": "Internet Explorer 8 网页快讯 TTL"},
        {"title": "设置缓存数据过期时间-阿里云", "url": "https://www.aliyun.com/sswd/628928-1.html", "snippet": "Memcached 官方说明 30 days"},
    ]
    ranked_spam, meta_spam = rank_and_assess_web_results(
        "Qwen4 DashScope 上下文缓存 TTL 有效期",
        spam_hits,
        max_results=5,
    )
    assert len(ranked_spam) == 3
    assert meta_spam["low_relevance"] is True
    assert "qwen4" in meta_spam["missing_anchors"]
    assert "refinement_hint" in meta_spam and meta_spam["refinement_hint"]

    # Mixed hits: buried official/on-topic results must float above php.cn Nginx spam.
    mixed_hits = [
        *spam_hits,
        {
            "title": "上下文缓存（Context Cache）-阿里云百炼文档",
            "url": "https://help.aliyun.com/zh/model-studio/context-cache",
            "snippet": "通义千问 Qwen 显式缓存默认 TTL 为 5 分钟，命中自动刷新，DashScope 支持隐式缓存",
        },
        {
            "title": "Qwen4-Max-Preview 接入实测",
            "url": "https://juejin.cn/post/7707147434674520079",
            "snippet": "Qwen4-Max 兼容 OpenAI 和 Anthropic 协议",
        },
    ]
    ranked_mixed, meta_mixed = rank_and_assess_web_results(
        "Qwen4 DashScope 上下文缓存 TTL 有效期",
        mixed_hits,
        max_results=3,
    )
    assert meta_mixed["low_relevance"] is False
    assert ranked_mixed[0]["url"] in {
        "https://help.aliyun.com/zh/model-studio/context-cache",
        "https://juejin.cn/post/7707147434674520079",
    }
    assert "php.cn" not in ranked_mixed[0]["url"]
    assert "php.cn" not in ranked_mixed[1]["url"]


@pytest.mark.asyncio
async def test_web_search_tool_tech_docs_bocha_params_and_low_relevance_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_bodies: list[dict[str, Any]] = []

    def _bocha_spam_only(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "code": 200,
                "data": {
                    "webPages": {
                        "value": [
                            {"name": "Nginx 缓存 TTL", "url": "https://example.org/nginx", "summary": "proxy_cache_valid 10m"},
                        ]
                    }
                },
            },
        )

    monkeypatch.setattr(st_mod, "get_settings", lambda: _stub_settings(bocha_api_key="sk-bocha-12345678"))
    ctx = AgentToolContext(workspace_id=81, session_id=1, message_id=1, web_search_enabled=True)
    res = await st_mod.web_search_tool(
        None,
        ctx,
        st_mod.WebSearchArgs(query="Qwen4 DashScope 上下文缓存 TTL", focus="tech_docs", max_results=5),
        transport=httpx.MockTransport(_bocha_spam_only),
    )
    assert res["ok"] is True
    assert res["provider"] == "bocha"
    assert res["low_relevance"] is True
    assert "refinement_hint" in res
    assert seen_bodies[0]["freshness"] == "oneYear"
    assert seen_bodies[0]["exclude"] == "php.cn"
    assert seen_bodies[0]["count"] >= 8

    # When both Bocha and Tavily are configured and Bocha returns low-relevance hits, fail over to Tavily.
    visited_hosts: list[str] = []

    def _dual_handler(request: httpx.Request) -> httpx.Response:
        visited_hosts.append(request.url.host)
        if request.url.host == "api.bochaai.com":
            return httpx.Response(
                200,
                json={"code": 200, "data": {"webPages": {"value": [{"name": "Nginx TTL", "url": "https://ex.com/n", "summary": "nginx"}]}}},
            )
        if request.url.host == "api.tavily.com":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "DashScope Qwen Context Cache Docs",
                            "url": "https://help.aliyun.com/zh/model-studio/context-cache",
                            "content": "Explicit cache TTL is 5 minutes by default for Qwen models on DashScope.",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        st_mod,
        "get_settings",
        lambda: _stub_settings(bocha_api_key="sk-bocha-12345678", tavily_api_key="tvly-test-12345678"),
    )
    ctx2 = AgentToolContext(workspace_id=82, session_id=1, message_id=2, web_search_enabled=True)
    res2 = await st_mod.web_search_tool(
        None,
        ctx2,
        st_mod.WebSearchArgs(query="Qwen4 DashScope context cache TTL", focus="tech_docs", max_results=3),
        transport=httpx.MockTransport(_dual_handler),
    )
    assert visited_hosts == ["api.bochaai.com", "api.tavily.com"]
    assert res2["ok"] is True
    assert res2["provider"] == "tavily"
    assert res2.get("low_relevance") is not True


@pytest.mark.asyncio
async def test_fast_reply_directive_injects_in_z4_only_preserving_z1_prefix_cache() -> None:
    base_req = {"topic": "qwen4 TTL", "turn_directives": {"role_directive": "Coach"}}
    updated_fast = apply_turn_runtime_directives(
        base_req,
        effective_thinking="disabled",
        language="zh-CN",
        active_model="qwen4-max",
    )
    assert "fast_reply_mode" not in base_req["turn_directives"]  # non-mutating
    assert "不限制回答篇幅" in updated_fast["turn_directives"]["fast_reply_mode"]
    assert "保持简明扼要" not in updated_fast["turn_directives"]["fast_reply_mode"]
    assert "qwen4-max" in updated_fast["turn_directives"]["runtime_context"]
    assert updated_fast.get("current_date")

    updated_deep = apply_turn_runtime_directives(
        base_req,
        effective_thinking="enabled",
        language="zh-CN",
        active_model="qwen4-max",
    )
    assert "fast_reply_mode" not in updated_deep["turn_directives"]
    assert "qwen4-max" in updated_deep["turn_directives"]["runtime_context"]

    # End-to-end run_turn check: Z1 system prompt MUST remain byte-identical across fast vs deep toggles.
    captured: dict[str, list[dict[str, Any]]] = {}

    async def _run_with_mode(thinking_mode: str) -> None:
        async def _fake_stream(adapter, cfg, model, messages, allowance, call, *_a, **_kw):
            del adapter, cfg, model, allowance, call
            captured[thinking_mode] = messages
            return LLMCallResult(ok=True, content="显式缓存默认 5 分钟，隐式缓存无固定 TTL。", finish_reason="stop"), []

        candidate = SimpleNamespace(
            tier="flash",
            identity="custom:qwen4-max",
            context=64000,
            output_tokens=16384,
            capabilities=frozenset({"stream", "text"}),
            config={"provider": "custom", "model": "qwen4-max", "base_url": "https://example.invalid/v1", "api_key": "sk-test"},
        )
        ports = SimpleNamespace(
            create_llm_adapter=lambda: None,
            resolve_llm_config=lambda _turn, _dl: _async_val(candidate.config),
            resolve_runtime_prefs=lambda _settings, _turn=None: _async_val({"thinking_mode": thinking_mode, "override_active": True}),
            is_turn_lease_active=lambda **_kw: _async_val(True),
            publish_live_snapshot=lambda *_a, **_kw: None,
            has_active_stream=lambda _mid: False,
            stream_poll_interval=lambda: 0.01,
            build_tool_session_factory=lambda: None,
            make_cancel_check=lambda **_kw: (lambda: _async_val(False)),
            get_checkpoint_store=lambda: None,
        )
        hooks = TurnDomainHooks(
            tutoring_profiles_fn=lambda _base, _s, _m, _i: ([candidate], {}),
            run_stream_attempt_fn=_fake_stream,
            resolve_turn_tool_gating_fn=lambda _t, _q: (False, False, False),
        )
        turn = {
            "row": SimpleNamespace(id=483, workspace_id=1, context={}),
            "mode": "auto",
            "action": "explain",
            "intent": SimpleNamespace(preferred_tier="flash", specialties=frozenset()),
            "artifact": None,
            "question": "现在qwen4的TTL是多少",
            "sources": [],
            "prior": [],
            "coach": {"thinking_mode": thinking_mode},
            "request_data": {"topic": "qwen4 TTL", "turn_directives": {"role_directive": "Coach"}},
            "proactive_diagram": False,
            "message_id": 1,
            "attempt": 1,
            "instruction": "STATIC_SYSTEM_PREFIX_Z1",
            "submitted_at": 0.0,
            "session_id": 483,
            "workspace_id": 1,
        }
        trace: dict[str, Any] = {"latency": {}, "calls": [], "preferred_tier": "flash", "reason": "direct"}
        settings = SimpleNamespace(
            study_output_budget=8192,
            study_attempt_timeout_seconds=30,
            study_first_content_timeout_seconds=30.0,
            subagent_max_concurrent=2,
            study_relay_same_upstream=True,
        )
        await run_turn(
            turn,
            settings,
            deadline=9e12,
            trace=trace,
            save=lambda *_a, **_kw: _async_val(None),
            fail=lambda *_a, **_kw: _async_val(None),
            language="zh-CN",
            ports=ports,
            hooks=hooks,
        )

    await _run_with_mode("enabled")
    await _run_with_mode("disabled")

    assert captured["enabled"][0]["content"] == captured["disabled"][0]["content"]
    assert "fast_reply_mode" not in captured["enabled"][-1]["content"]
    assert "fast_reply_mode" in captured["disabled"][-1]["content"]
    assert "qwen4-max" in captured["disabled"][-1]["content"]


async def _async_val(val: Any) -> Any:
    return val


def test_prompts_and_device_notice_prevent_local_repo_rabbit_hole_for_external_specs() -> None:
    zh = agent_tools_prompt("zh-CN", include_project_tools=True, include_web_search_tools=True)
    en = agent_tools_prompt("en", include_project_tools=True, include_web_search_tools=True)
    assert "tech_docs" in zh
    assert "外部模型" in zh or "云厂商" in zh
    assert "tech_docs" in en
    assert "external" in en.lower()
    assert "tech_docs" in WEB_SEARCH_SPEC.description

    req: dict[str, Any] = {}
    dirs: dict[str, Any] = {}
    apply_device_status_context(
        {"online_wss": True, "cloud_source_transfer_enabled": True, "authorized_roots": ["agent-interview:agent-interview"]},
        req,
        dirs,
    )
    assert "PREFER direct fast parallel" in dirs["device_status_notice"]
    assert "third-party" in dirs["device_status_notice"].lower() or "own repo" in dirs["device_status_notice"].lower()


def test_anchor_extraction_blocks_stopwords_substrings_and_nested_cjk_false_matches() -> None:
    spam_hits = [
        {"title": "缓存有效期怎么配置-Nginx-PHP中文网", "url": "https://www.php.cn/faq/3318297.html", "snippet": "L1本地缓存TTL设1-15分钟"},
        {"title": "设置缓存数据过期时间-阿里云", "url": "https://www.aliyun.com/sswd/628928-1.html", "snippet": "Memcached 官方说明 30 days"},
    ]
    # Natural English query with stopwords must not pollute anchors or trigger false relevance hits.
    exact_en, _ = extract_query_anchors("what is the default TTL of Qwen4 on DashScope")
    assert exact_en == ["qwen4", "dashscope"]
    _, meta_en = rank_and_assess_web_results("what is the default TTL of Qwen4 on DashScope", spam_hits, max_results=5)
    assert meta_en["low_relevance"] is True
    assert meta_en["missing_anchors"] == ["qwen4", "dashscope"]

    exact_does, _ = extract_query_anchors("does Qwen4 support context cache")
    assert exact_does == ["qwen4"]

    # Word-boundary matching: short Latin anchor "go" must NOT match "google" or "algorithm".
    _, meta_go = rank_and_assess_web_results(
        "Go context cancel",
        [{"title": "Google Algorithm Update", "url": "https://example.com/google-algo", "snippet": "ranking update"}],
        max_results=5,
    )
    assert meta_go["low_relevance"] is True

    # Compound CJK brand "阿里云百炼" must NOT emit broad "阿里云" that matches generic Memcached spam.
    exact_cjk, stems_cjk = extract_query_anchors("阿里云百炼 上下文缓存 TTL")
    assert "阿里云百炼" in exact_cjk
    assert "阿里云" not in exact_cjk
    assert "百炼" in stems_cjk and "dashscope" in stems_cjk
    _, meta_cjk = rank_and_assess_web_results("阿里云百炼 上下文缓存 TTL", spam_hits, max_results=5)
    assert meta_cjk["low_relevance"] is True


@pytest.mark.asyncio
async def test_web_search_uniform_failover_empty_results_cache_bypass_and_canonical_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) Tavily -> Brave failover (no Bocha configured) + Brave freshness param forwarding.
    seen_urls: list[str] = []

    def _tavily_to_brave(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.host == "api.tavily.com":
            return httpx.Response(200, json={"results": [{"title": "Nginx TTL", "url": "https://ex.com/n", "content": "nginx"}]})
        if request.url.host == "api.search.brave.com":
            return httpx.Response(
                200,
                json={"web": {"results": [{"title": "Qwen4 Context Cache", "url": "https://help.aliyun.com/qwen", "description": "5m TTL"}]}},
            )
        return httpx.Response(404)

    monkeypatch.setattr(st_mod, "get_settings", lambda: _stub_settings(tavily_api_key="tvly-test-12345678", brave_search_api_key="BSA-test-12345678"))
    r_tb = await st_mod.web_search_tool(
        None,
        AgentToolContext(workspace_id=91, session_id=1, message_id=1, web_search_enabled=True),
        st_mod.WebSearchArgs(query="Qwen4 DashScope TTL", focus="tech_docs", max_results=3),
        transport=httpx.MockTransport(_tavily_to_brave),
    )
    assert r_tb["ok"] is True and r_tb["provider"] == "brave"
    assert any("api.search.brave.com" in u and "freshness=py" in u for u in seen_urls)

    # 2) Bocha empty [] result fails over to Tavily.
    visited_empty: list[str] = []

    def _bocha_empty_to_tavily(request: httpx.Request) -> httpx.Response:
        visited_empty.append(request.url.host)
        if request.url.host == "api.bochaai.com":
            return httpx.Response(200, json={"code": 200, "data": {"webPages": {"value": []}}})
        if request.url.host == "api.tavily.com":
            return httpx.Response(200, json={"results": [{"title": "Qwen4 Docs", "url": "https://help.aliyun.com/q", "content": "qwen4"}]})
        return httpx.Response(404)

    monkeypatch.setattr(st_mod, "get_settings", lambda: _stub_settings(bocha_api_key="sk-bocha-12345678", tavily_api_key="tvly-test-12345678"))
    r_empty = await st_mod.web_search_tool(
        None,
        AgentToolContext(workspace_id=92, session_id=1, message_id=2, web_search_enabled=True),
        st_mod.WebSearchArgs(query="Qwen4 empty bocha test", focus="tech_docs", max_results=3),
        transport=httpx.MockTransport(_bocha_empty_to_tavily),
    )
    assert visited_empty == ["api.bochaai.com", "api.tavily.com"]
    assert r_empty["ok"] is True and r_empty["provider"] == "tavily"

    # 3) Degraded failover (Bocha low_relevance + Tavily 500) discloses failures and MUST NOT poison cache.
    tavily_down = [True]

    def _transient_tavily(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.bochaai.com":
            return httpx.Response(200, json={"code": 200, "data": {"webPages": {"value": [{"name": "Nginx", "url": "https://ex.com", "summary": "nginx"}]}}})
        if request.url.host == "api.tavily.com":
            if tavily_down[0]:
                return httpx.Response(500, json={"error": "upstream overloaded"})
            return httpx.Response(200, json={"results": [{"title": "Qwen4 Cache", "url": "https://help.aliyun.com/c", "content": "qwen4 ttl 5m"}]})
        return httpx.Response(404)

    ctx93 = AgentToolContext(workspace_id=93, session_id=1, message_id=3, web_search_enabled=True)
    r_deg = await st_mod.web_search_tool(
        None, ctx93, st_mod.WebSearchArgs(query="Qwen4 transient failover test", focus="tech_docs", max_results=3),
        transport=httpx.MockTransport(_transient_tavily),
    )
    assert r_deg["ok"] is True and r_deg["provider"] == "bocha" and r_deg["low_relevance"] is True
    assert r_deg["attempted_providers"][0]["provider"] == "tavily"

    tavily_down[0] = False
    r_rec = await st_mod.web_search_tool(
        None, ctx93, st_mod.WebSearchArgs(query="Qwen4 transient failover test", focus="tech_docs", max_results=3),
        transport=httpx.MockTransport(_transient_tavily),
    )
    assert r_rec["ok"] is True and r_rec["provider"] == "tavily" and r_rec.get("cached") is False

    # 4) Canonical cache key: tech_docs freshness="auto" resolves to "year" and hits cache for explicit "year".
    r_cached = await st_mod.web_search_tool(
        None, ctx93, st_mod.WebSearchArgs(query="Qwen4 transient failover test", focus="tech_docs", freshness="year", max_results=3),
        transport=httpx.MockTransport(_transient_tavily),
    )
    assert r_cached["ok"] is True and r_cached["cached"] is True and r_cached["provider"] == "tavily"


@pytest.mark.asyncio
async def test_runtime_context_uses_selected_candidate_model_and_clears_stale_fast_reply() -> None:
    reused_req = {"topic": "test", "turn_directives": {"fast_reply_mode": "stale"}}
    cleared = apply_turn_runtime_directives(reused_req, effective_thinking="enabled", language="zh-CN", active_model="qwen4-max")
    assert "fast_reply_mode" not in cleared["turn_directives"]

    seen_user_msgs: list[str] = []

    async def _fake_stream(adapter, cfg, model, messages, allowance, call, *_a, **_kw):
        del adapter, cfg, model, allowance, call
        seen_user_msgs.append(messages[-1]["content"])
        return LLMCallResult(ok=True, content="ok", finish_reason="stop"), []

    candidate = SimpleNamespace(
        tier="flash", identity="custom:qwen4-flash", context=64000, output_tokens=8192,
        capabilities=frozenset({"stream", "text"}),
        config={"provider": "custom", "model": "qwen4-flash", "base_url": "https://example.invalid/v1", "api_key": "sk-test"},
    )
    ports = SimpleNamespace(
        create_llm_adapter=lambda: None,
        resolve_llm_config=lambda _turn, _dl: _async_val({"provider": "custom", "model": "base-default-model"}),
        resolve_runtime_prefs=lambda _settings, _turn=None: _async_val({"thinking_mode": "enabled"}),
        is_turn_lease_active=lambda **_kw: _async_val(True),
        publish_live_snapshot=lambda *_a, **_kw: None,
        has_active_stream=lambda _mid: False,
        stream_poll_interval=lambda: 0.01,
        build_tool_session_factory=lambda: None,
        make_cancel_check=lambda **_kw: (lambda: _async_val(False)),
        get_checkpoint_store=lambda: None,
    )
    hooks = TurnDomainHooks(
        tutoring_profiles_fn=lambda _base, _s, _m, _i: ([candidate], {}),
        run_stream_attempt_fn=_fake_stream,
        resolve_turn_tool_gating_fn=lambda _t, _q: (False, False, False),
    )
    turn = {
        "row": SimpleNamespace(id=483, workspace_id=1, context={}),
        "mode": "auto", "action": "explain",
        "intent": SimpleNamespace(preferred_tier="flash", specialties=frozenset()),
        "artifact": None, "question": "hello", "sources": [], "prior": [],
        "coach": {"thinking_mode": "enabled"},
        "request_data": {"topic": "hello", "turn_directives": {"fast_reply_mode": "stale"}},
        "proactive_diagram": False, "message_id": 1, "attempt": 1,
        "instruction": "STATIC_Z1", "submitted_at": 0.0, "session_id": 483, "workspace_id": 1,
    }
    trace: dict[str, Any] = {"latency": {}, "calls": [], "preferred_tier": "flash", "reason": "direct"}
    settings = SimpleNamespace(
        study_output_budget=8192, study_attempt_timeout_seconds=30,
        study_first_content_timeout_seconds=30.0, subagent_max_concurrent=2, study_relay_same_upstream=True,
    )
    await run_turn(
        turn, settings, deadline=9e12, trace=trace,
        save=lambda *_a, **_kw: _async_val(None), fail=lambda *_a, **_kw: _async_val(None),
        language="zh-CN", ports=ports, hooks=hooks,
    )
    assert "qwen4-flash" in seen_user_msgs[0]
    assert "base-default-model" not in seen_user_msgs[0]
    assert "fast_reply_mode" not in seen_user_msgs[0]
