"""Tests for constant web_search schema, generic web_search_tool, and project URL resolution."""
from __future__ import annotations


import httpx
import pytest


def test_toolset_composer_pins_web_search_cleanly_and_strict_schemas() -> None:
    from app.ai.harness.contracts.specs import RuntimeCapabilities
    from app.ai.harness.tools import ToolsetComposer, get_agent_tool_registry

    composer = ToolsetComposer()
    tools_no_web = composer.compose(RuntimeCapabilities(web_search_enabled=False))
    tools_with_web = composer.compose(RuntimeCapabilities(web_search_enabled=True))
    assert "web_search" not in [t["function"]["name"] for t in tools_no_web]
    assert "web_search" in [t["function"]["name"] for t in tools_with_web]

    reg = get_agent_tool_registry(include_project_tools=True, include_web_search_tools=True)
    for name in ("search_knowledge", "web_search", "code_search_text", "code_read_slices"):
        assert name in reg
        schema = reg[name].to_openai_schema()
        assert schema["function"]["parameters"]["additionalProperties"] is False

    reg_off = get_agent_tool_registry(include_project_tools=False, include_web_search_tools=False)
    assert "web_search" not in reg_off
    assert "code_search_text" not in reg_off


@pytest.mark.asyncio
async def test_web_search_supports_configured_provider_and_github_fallback(monkeypatch):
    from app.ai.harness.tools import AgentToolContext
    from app.ai.harness.tools.generic import search_tool as st_mod

    async def _noop_vetted(endpoint, policy, timeout=3.0):
        return None

    async def _no_token():
        return ""

    monkeypatch.setattr(st_mod, "vetted_target", _noop_vetted)
    monkeypatch.setenv("GITHUB_TOKEN", "")

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com" and request.url.path == "/search/repositories":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "full_name": "Lueyu/lueyu.github.io",
                            "html_url": "https://github.com/Lueyu/lueyu.github.io",
                            "description": "Pixel-style personal homepage with browser Agent",
                            "language": "TypeScript",
                            "stargazers_count": 12,
                        }
                    ]
                },
            )
        if request.url.host == "api.tavily.com":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Agent Harness Best Practices",
                            "url": "https://example.com/harness",
                            "content": "Bounded ReAct loop with strict tool validation.",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    class _MockAsyncClient:
        def __init__(self, **_kw):
            self._inner = httpx.AsyncClient(transport=httpx.MockTransport(_gh_handler))

        async def __aenter__(self):
            return self._inner

        async def __aexit__(self, *args):
            await self._inner.aclose()

    monkeypatch.setattr(st_mod, "model_client", lambda *a, **kw: _MockAsyncClient())
    monkeypatch.setattr(
        st_mod,
        "get_settings",
        lambda: type("_S", (), {"tavily_api_key": "", "bocha_api_key": "", "brave_search_api_key": "", "searxng_base_url": "", "github_token": ""})(),
    )

    ctx = AgentToolContext(workspace_id=1, session_id=287, message_id=1460)
    fb = await st_mod.web_search_tool(
        None,
        ctx,
        st_mod.WebSearchArgs(query="Lueyu/lueyu.github.io", focus="general", max_results=3),
    )
    assert fb["ok"] is True
    assert fb["source_authority"] == "UNTRUSTED_SOURCE_V1"
    assert fb["results"][0]["title"] == "Lueyu/lueyu.github.io"

    monkeypatch.setattr(
        st_mod,
        "get_settings",
        lambda: type("_S", (), {"tavily_api_key": "tvly-test-key", "bocha_api_key": "", "brave_search_api_key": "", "searxng_base_url": "", "github_token": ""})(),
    )
    tv = await st_mod.web_search_tool(
        None,
        ctx,
        st_mod.WebSearchArgs(query="Agent Harness Best Practices", focus="general", max_results=3),
    )
    assert tv["ok"] is True
    assert tv["provider"] == "tavily"
    assert tv["results"][0]["url"] == "https://example.com/harness"


@pytest.mark.asyncio
async def test_inline_url_resolver_supports_gitee_and_honest_linkedin_notice(monkeypatch):
    from app.domains.project import source_ingest
    from app.domains.study.chat import nl_context_resolver

    async def _noop_vetted(endpoint, policy, timeout=3.0):
        return None

    monkeypatch.setattr(source_ingest, "vetted_target", _noop_vetted)
    code_repo_http_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal code_repo_http_calls
        if request.url.host in ("gitee.com", "github.com", "api.github.com"):
            code_repo_http_calls += 1
            raise AssertionError(f"Zero-cloud source violation: inline resolver must skip code_repo {request.url}")
        if "linkedin.com" in request.url.host:
            return httpx.Response(999, text="<html><title>LinkedIn Login</title><body>authwall</body></html>", headers={"content-type": "text/html"})
        return httpx.Response(404)

    monkeypatch.setattr(nl_context_resolver, "_TEST_TRANSPORT", httpx.MockTransport(_handler), raising=False)
    items = await nl_context_resolver.fetch_inline_url_sources(
        "帮我导入 https://gitee.com/acme/demo 和 https://www.linkedin.com/in/alex-ai"
    )
    # Strict Decision #2: code_repo URLs (gitee/github/gitlab/...) are skipped with ZERO cloud HTTP calls;
    # login-wall profile URLs still return an honest guidance notice.
    assert code_repo_http_calls == 0
    assert len(items) == 1
    texts = " ".join(it["text"] for it in items)
    assert "PDF" in texts or "登录" in texts


@pytest.mark.asyncio
async def test_import_text_endpoint_end_to_end(db_session, test_workspace):
    from fastapi import FastAPI
    from app.api.deps import get_workspace
    from app.api.v1 import projects as projects_api
    from app.db import get_session

    boss_text = (
        "1. 多智能体工单调度系统\n"
        "角色：后端架构负责人\n"
        "基于 Python、FastAPI、PostgreSQL、Redis 实现多 Agent 工具调用路由，工具成功率提升 32%。\n\n"
        "2. 分布式实时风控引擎\n"
        "角色：核心开发\n"
        "基于 Go、Kafka、ClickHouse 构建高并发特征计算管道，峰值 12000 QPS。"
    )
    app = FastAPI()
    app.include_router(projects_api.router)

    async def _ov_session():
        yield db_session

    app.dependency_overrides[get_session] = _ov_session
    app.dependency_overrides[get_workspace] = lambda: test_workspace
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r_http = await client.post(
            "/projects/import-text",
            json={"text": boss_text, "source_platform": "liepin", "split_multiple": True},
        )
        assert r_http.status_code == 200, r_http.text
        data = r_http.json()
        assert data["imported"] is True
        assert len(data["projects"]) == 2
