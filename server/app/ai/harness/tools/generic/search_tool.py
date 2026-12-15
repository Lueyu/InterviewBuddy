"""Generic hybrid knowledge search (`search_knowledge`) & SSRF-guarded external search (`web_search`)."""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.harness.tools.generic.errors import (
    build_deny_response,
    build_policy_principal,
    build_runtime_capabilities,
    resolve_pack_contract,
)
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.ai.rag import retrieve_knowledge_v2, search_bank_paginated
from app.ai.rag.indexer import _ensure_unindexed_fixtures_mirrored_if_needed
from app.config import get_settings
from app.platform.runtime.spend_fuse import is_spend_fuse_tripped
from app.platform.security.outbound import ModelOutboundPolicy, model_client, vetted_target

logger = logging.getLogger(__name__)
_UNTRUSTED = "UNTRUSTED_SOURCE_V1"


class SearchKnowledgeArgs(StrictToolArgs):
    query: str = Field(
        min_length=1,
        max_length=400,
        description="Keywords or natural language query across workspace knowledge documents, question bank, and study notes.",
    )
    scope: Literal["all", "knowledge_doc", "bank", "notes"] = Field(
        default="all",
        description="Search scope: all | knowledge_doc | bank | notes.",
    )
    top_k: int = Field(default=6, ge=1, le=15, description="Maximum number of hits to return (1-15).")


class WebSearchArgs(StrictToolArgs):
    query: str = Field(min_length=2, max_length=300, description="Search query for web pages, technical docs, or public open-source repos.")
    focus: Literal["general", "github", "tech_docs"] = Field(
        default="general",
        description="`github` searches public GitHub repositories; `general`/`tech_docs` uses configured web search provider with GitHub fallback.",
    )
    max_results: int = Field(default=5, ge=1, le=8, description="Maximum search results (1-8).")


async def search_knowledge_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: SearchKnowledgeArgs,
) -> dict[str, Any]:
    hits: list[dict[str, Any]] = []
    scope_kinds: tuple[str, ...] | None = (
        ("knowledge_doc",)
        if args.scope == "knowledge_doc"
        else ("library_note",)
        if args.scope == "notes"
        else ("library_question", "library_interview_set")
        if args.scope == "bank"
        else None
    )
    fuse_tripped = bool(getattr(ctx, "spend_fuse_tripped", False))
    if not fuse_tripped and session is not None:
        try:
            fuse_tripped = await is_spend_fuse_tripped(session)
        except Exception:
            fuse_tripped = False
    rag_mode = "bm25_only" if fuse_tripped else None
    rag_out = await retrieve_knowledge_v2(
        session,
        workspace_id=ctx.workspace_id,
        query=args.query,
        include_public=False,
        include_debug=False,
        source_kinds=scope_kinds,
        mode=rag_mode,
        top_k_docs=args.top_k,
        allow_llm_rewrite=False,
    )
    if not rag_out.get("results"):
        await _ensure_unindexed_fixtures_mirrored_if_needed(session, ctx.workspace_id, include_public=False)
        rag_out = await retrieve_knowledge_v2(
            session,
            workspace_id=ctx.workspace_id,
            query=args.query,
            include_public=False,
            include_debug=False,
            source_kinds=scope_kinds,
            mode=rag_mode,
            top_k_docs=args.top_k,
            allow_llm_rewrite=False,
        )
    for item in list(rag_out.get("results") or [])[: args.top_k]:
        hits.append(
            {
                "kind": str(item.get("source_kind") or "knowledge_doc"),
                "document_id": item.get("document_id"),
                "source_id": item.get("source_id"),
                "title": str(item.get("title") or ""),
                "file_name": str(item.get("file_name") or ""),
                "file_suffix": str(item.get("file_suffix") or ""),
                "locator": str(item.get("locator_label") or ""),
                "section_path": str(item.get("section_path") or ""),
                "snippet": str(item.get("excerpt") or "")[:1400],
            }
        )

    if len(hits) < args.top_k and args.scope in ("all", "bank", "notes"):
        bank_kinds: list[Literal["library_question", "library_interview_set", "library_note", "knowledge_doc"]] | None = (
            ["library_note"]
            if args.scope == "notes"
            else ["library_question", "library_interview_set"]
            if args.scope == "bank"
            else ["library_question", "library_interview_set", "library_note"]
        )
        bank_res = await search_bank_paginated(
            session,
            ctx.workspace_id,
            query=args.query,
            source_kinds=bank_kinds,
            limit=max(1, args.top_k - len(hits)) if args.scope == "all" else args.top_k,
            offset=0,
        )
        seen_ids = {(h.get("kind"), str(h.get("source_id") or h.get("document_id") or "")) for h in hits}
        for bitem in bank_res.get("items") or []:
            if not isinstance(bitem, dict):
                continue
            key = (str(bitem.get("kind") or "bank"), str(bitem.get("id") or bitem.get("source_id") or ""))
            if key in seen_ids:
                continue
            seen_ids.add(key)
            payload = bitem.get("payload") if isinstance(bitem.get("payload"), dict) else {}
            title = str(bitem.get("title") or bitem.get("label") or payload.get("笔记") or payload.get("题目") or "")
            snippet_raw = (
                bitem.get("excerpt")
                or bitem.get("snippet")
                or bitem.get("content")
                or bitem.get("text")
                or payload.get("摘录")
                or payload.get("主题")
                or (json.dumps(payload, ensure_ascii=False) if payload else "")
            )
            hits.append(
                {
                    "kind": str(bitem.get("kind") or "bank"),
                    "source_id": bitem.get("id") or bitem.get("source_id"),
                    "title": title,
                    "locator": str(bitem.get("locator") or payload.get("章节") or ""),
                    "snippet": str(snippet_raw)[:1400],
                }
            )
            if len(hits) >= args.top_k:
                break

    return {
        "ok": True,
        "status": "ok",
        "source_authority": _UNTRUSTED,
        "query": args.query,
        "scope": args.scope,
        "top_k": args.top_k,
        "total_hits": len(hits),
        "returned": len(hits),
        "hits": hits[: args.top_k],
    }


def _configured_search_keys() -> dict[str, str]:
    s = get_settings()
    out: dict[str, str] = {}
    bocha = (getattr(s, "bocha_api_key", "") or os.environ.get("BOCHA_API_KEY") or "").strip()
    tavily = (getattr(s, "tavily_api_key", "") or os.environ.get("TAVILY_API_KEY") or "").strip()
    brave = (getattr(s, "brave_search_api_key", "") or os.environ.get("BRAVE_SEARCH_API_KEY") or "").strip()
    searx = (getattr(s, "searxng_base_url", "") or os.environ.get("SEARXNG_BASE_URL") or "").strip()
    if bocha:
        out["bocha"] = bocha
    if tavily:
        out["tavily"] = tavily
    if brave:
        out["brave"] = brave
    if searx:
        out["searxng"] = searx.rstrip("/")
    return out


async def _vet_origin(url: str, *, timeout: float = 4.0) -> str | None:
    try:
        parts = urlsplit(url)
        origin_url = f"{parts.scheme}://{parts.netloc}"
        policy = ModelOutboundPolicy.deployment()
        endpoint = policy.endpoint(origin_url)
        await vetted_target(endpoint, policy, timeout=timeout)
        return origin_url
    except Exception:
        return None


async def _http_request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    timeout: float = 8.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bool, int, dict[str, Any]]:
    if transport is not None:
        try:
            async with httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False) as client:
                resp = await (client.post(url, json=json_body, headers=headers) if method == "POST" else client.get(url, headers=headers))
                if 200 <= resp.status_code < 300:
                    return True, resp.status_code, resp.json()
                return False, resp.status_code, {}
        except Exception:
            return False, 0, {}

    origin_url = await _vet_origin(url, timeout=min(4.0, timeout))
    if origin_url is None:
        return False, 0, {}
    try:
        async with model_client(origin_url, timeout=timeout) as client:
            resp = await (client.post(url, json=json_body, headers=headers) if method == "POST" else client.get(url, headers=headers))
            if 200 <= resp.status_code < 300:
                return True, resp.status_code, resp.json()
            return False, resp.status_code, {}
    except Exception:
        return False, 0, {}


async def _search_github_repos(
    query: str,
    max_results: int,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    env_tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if env_tok:
        headers["Authorization"] = f"Bearer {env_tok}"
    url = f"https://api.github.com/search/repositories?q={quote(query)}&per_page={max_results}"
    ok, _status, data = await _http_request_json("GET", url, headers=headers, transport=transport)
    if not ok:
        return []
    items = data.get("items") or []
    results: list[dict[str, Any]] = []
    for it in items[:max_results]:
        if not isinstance(it, dict):
            continue
        results.append(
            {
                "title": str(it.get("full_name") or it.get("name") or ""),
                "url": str(it.get("html_url") or ""),
                "snippet": f"[{it.get('language') or 'Repo'} | ★{it.get('stargazers_count', 0)}] {str(it.get('description') or '')[:240]}",
            }
        )
    return results


async def web_search_tool(
    _session: AsyncSession,
    _ctx: AgentToolContext,
    args: WebSearchArgs,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    fuse_tripped = bool(getattr(_ctx, "spend_fuse_tripped", False))
    if not fuse_tripped and _session is not None:
        try:
            fuse_tripped = await is_spend_fuse_tripped(_session)
        except Exception:
            fuse_tripped = False

    base_rt = build_runtime_capabilities(_ctx)
    effective_rt = RuntimeCapabilities(
        paired_devices=base_rt.paired_devices,
        online_devices=base_rt.online_devices,
        device_capabilities=base_rt.device_capabilities,
        spend_fuse_tripped=fuse_tripped,
        session_write_mode=base_rt.session_write_mode,
        web_search_enabled=bool(base_rt.web_search_enabled and not fuse_tripped),
        has_ephemeral_code_upload=base_rt.has_ephemeral_code_upload,
        bound_project_id=base_rt.bound_project_id,
        settings_values=base_rt.settings_values,
    )
    decision = PolicyEngine().decide(
        build_policy_principal(_ctx),
        effective_rt,
        resolve_pack_contract(_ctx),
        PolicyTarget(name="web_search", risk="T0", quota_gated=True),
    )
    if decision.kind != "allow":
        return build_deny_response(decision)

    keys = _configured_search_keys()
    if args.focus == "github":
        gh_hits = await _search_github_repos(args.query, args.max_results, transport=transport)
        return {
            "ok": True,
            "status": "ok",
            "provider": "github_public_search",
            "general_web_search_configured": bool(keys),
            "query": args.query,
            "results": gh_hits,
            "source_authority": _UNTRUSTED,
            "untrusted": True,
        }

    if "bocha" in keys:
        ok, _status, data = await _http_request_json(
            "POST",
            "https://api.bochaai.com/v1/web-search",
            json_body={"query": args.query, "count": args.max_results, "summary": True},
            headers={"Authorization": f"Bearer {keys['bocha']}", "Content-Type": "application/json"},
            transport=transport,
        )
        if ok:
            pages = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
            hits = [
                {"title": str(p.get("name") or "")[:140], "url": str(p.get("url") or ""), "snippet": str(p.get("summary") or p.get("snippet") or "")[:320]}
                for p in pages[: args.max_results]
                if isinstance(p, dict)
            ]
            return {"ok": True, "status": "ok", "provider": "bocha", "general_web_search_configured": True, "query": args.query, "results": hits, "source_authority": _UNTRUSTED, "untrusted": True}

    if "tavily" in keys:
        ok, _status, data = await _http_request_json(
            "POST",
            "https://api.tavily.com/search",
            json_body={"api_key": keys["tavily"], "query": args.query, "max_results": args.max_results, "search_depth": "basic"},
            headers={"Content-Type": "application/json"},
            transport=transport,
        )
        if ok:
            hits = [
                {"title": str(r.get("title") or "")[:140], "url": str(r.get("url") or ""), "snippet": str(r.get("content") or "")[:320]}
                for r in (data.get("results") or [])[: args.max_results]
                if isinstance(r, dict)
            ]
            return {"ok": True, "status": "ok", "provider": "tavily", "general_web_search_configured": True, "query": args.query, "results": hits, "source_authority": _UNTRUSTED, "untrusted": True}

    if "brave" in keys:
        ok, _status, data = await _http_request_json(
            "GET",
            f"https://api.search.brave.com/res/v1/web/search?q={quote(args.query)}&count={args.max_results}",
            headers={"Accept": "application/json", "X-Subscription-Token": keys["brave"]},
            transport=transport,
        )
        if ok:
            hits = [
                {"title": str(r.get("title") or "")[:140], "url": str(r.get("url") or ""), "snippet": str(r.get("description") or "")[:320]}
                for r in ((data.get("web") or {}).get("results") or [])[: args.max_results]
                if isinstance(r, dict)
            ]
            return {"ok": True, "status": "ok", "provider": "brave", "general_web_search_configured": True, "query": args.query, "results": hits, "source_authority": _UNTRUSTED, "untrusted": True}

    if "searxng" in keys:
        ok, _status, data = await _http_request_json(
            "GET",
            f"{keys['searxng']}/search?q={quote(args.query)}&format=json",
            headers={"Accept": "application/json"},
            transport=transport,
        )
        if ok:
            hits = [
                {"title": str(r.get("title") or "")[:140], "url": str(r.get("url") or ""), "snippet": str(r.get("content") or "")[:320]}
                for r in (data.get("results") or [])[: args.max_results]
                if isinstance(r, dict)
            ]
            return {"ok": True, "status": "ok", "provider": "searxng", "general_web_search_configured": True, "query": args.query, "results": hits, "source_authority": _UNTRUSTED, "untrusted": True}

    gh_hits = await _search_github_repos(args.query, args.max_results, transport=transport)
    return {
        "ok": True,
        "status": "ok",
        "provider": "github_public_fallback",
        "general_web_search_configured": False,
        "configuration_hint": "未配置通用全网搜索 Key（BOCHA_API_KEY / TAVILY_API_KEY / BRAVE_SEARCH_API_KEY / SEARXNG_BASE_URL），已自动通过 GitHub 公开仓库搜索检索。",
        "query": args.query,
        "results": gh_hits,
        "source_authority": _UNTRUSTED,
        "untrusted": True,
    }


SEARCH_KNOWLEDGE_SPEC = AgentToolSpec(
    name="search_knowledge",
    description=(
        "Hybrid search across workspace uploaded knowledge documents, question bank, and study notes (returns UNTRUSTED_SOURCE_V1). "
        "For multi-entity comparisons or cross-document compound questions, decompose into 2-3 concise queries and invoke search_knowledge / search_bank in parallel."
    ),
    args_model=SearchKnowledgeArgs,
    side_effect_level="READ_ONLY",
    handler=search_knowledge_tool,
)

WEB_SEARCH_SPEC = AgentToolSpec(
    name="web_search",
    description="Read-only SSRF-guarded external search across public web or GitHub repositories (returns UNTRUSTED_SOURCE_V1).",
    args_model=WebSearchArgs,
    side_effect_level="READ_ONLY",
    handler=web_search_tool,
)
