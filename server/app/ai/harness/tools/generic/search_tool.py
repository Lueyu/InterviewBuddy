"""Generic hybrid knowledge search (`search_knowledge`) & SSRF-guarded external search (`web_search`)."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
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
from app.ai.harness.tools.generic.search_links import enrich_knowledge_hits
from app.ai.harness.tools.generic.web_search_guard import (
    brave_freshness_param,
    build_bocha_request_body,
    build_provider_error_response,
    build_quota_denied_response,
    build_tavily_request_body,
    extract_http_error_detail,
    get_web_search_guard,
    normalize_web_query,
    package_web_search_hits,
    resolve_effective_freshness,
    sanitize_provider_error,
    searxng_time_range_param,
)
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.ai.rag import retrieve_knowledge_v2, search_bank_paginated
from app.ai.rag.indexer import _ensure_unindexed_fixtures_mirrored_if_needed
from app.config import get_settings
from app.platform.runtime.spend_fuse import is_spend_fuse_tripped
from app.platform.security.outbound import ModelOutboundPolicy, model_client, vetted_target
from app.platform.workspace.visibility import is_shared_public_bank_allowed

logger = logging.getLogger(__name__)
_UNTRUSTED = "UNTRUSTED_SOURCE_V1"


class SearchKnowledgeArgs(StrictToolArgs):
    query: str = Field(
        min_length=1,
        max_length=400,
        description="Keywords or natural language query across workspace docs, notes, question bank, project dossiers, and shortlisted JDs.",
    )
    scope: Literal["all", "knowledge_doc", "bank", "notes", "projects", "jd"] = Field(
        default="all",
        description="Search scope: all | knowledge_doc | bank | notes | projects | jd.",
    )
    top_k: int = Field(default=6, ge=1, le=15, description="Maximum number of hits to return (1-15).")


class WebSearchArgs(StrictToolArgs):
    query: str = Field(min_length=2, max_length=300, description="Search query for web pages, technical docs, or public open-source repos.")
    focus: Literal["general", "github", "tech_docs"] = Field(
        default="general",
        description="`github` searches public GitHub repos; `tech_docs` prioritizes recent official/engineering docs (excludes low-signal FAQ farms); `general` searches web with GitHub fallback.",
    )
    freshness: Literal["auto", "day", "week", "month", "year", "all"] = Field(
        default="auto",
        description="Recency filter: `auto` (1y for tech_docs/time-sensitive queries), `day`, `week`, `month`, `year`, or `all`.",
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
        else ("project_dossier",)
        if args.scope == "projects"
        else ("jd_source",)
        if args.scope == "jd"
        else None
    )
    fuse_tripped = bool(getattr(ctx, "spend_fuse_tripped", False))
    if not fuse_tripped and session is not None:
        try:
            fuse_tripped = await is_spend_fuse_tripped(session)
        except Exception:
            fuse_tripped = False
    rag_mode = "bm25_only" if fuse_tripped else None
    allow_public = (
        bool(await is_shared_public_bank_allowed(session, ctx.workspace_id))
        if (session is not None and args.scope in ("all", "bank"))
        else False
    )
    rag_out = await retrieve_knowledge_v2(
        session,
        workspace_id=ctx.workspace_id,
        query=args.query,
        include_public=allow_public,
        include_debug=False,
        source_kinds=scope_kinds,
        mode=rag_mode,
        top_k_docs=args.top_k,
        allow_llm_rewrite=False,
    )
    if not rag_out.get("results"):
        await _ensure_unindexed_fixtures_mirrored_if_needed(session, ctx.workspace_id, include_public=allow_public)
        rag_out = await retrieve_knowledge_v2(
            session,
            workspace_id=ctx.workspace_id,
            query=args.query,
            include_public=allow_public,
            include_debug=False,
            source_kinds=scope_kinds,
            mode=rag_mode,
            top_k_docs=args.top_k,
            allow_llm_rewrite=False,
        )
    for item in list(rag_out.get("results") or [])[: args.top_k]:
        hit_row: dict[str, Any] = {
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
        if isinstance(item.get("asset_meta"), dict):
            hit_row["asset_meta"] = item["asset_meta"]
        hits.append(hit_row)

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
            include_public=allow_public,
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

    hits = hits[: args.top_k]
    await enrich_knowledge_hits(session, ctx.workspace_id, hits)
    return {
        "ok": True,
        "status": "ok",
        "source_authority": _UNTRUSTED,
        "query": args.query,
        "scope": args.scope,
        "top_k": args.top_k,
        "total_hits": len(hits),
        "returned": len(hits),
        "hits": hits,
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


async def _vet_origin(url: str, *, timeout: float = 4.0) -> tuple[str | None, str]:
    try:
        parts = urlsplit(url)
        origin_url = f"{parts.scheme}://{parts.netloc}"
        policy = ModelOutboundPolicy.deployment()
        endpoint = policy.endpoint(origin_url)
        await vetted_target(endpoint, policy, timeout=timeout)
        return origin_url, ""
    except Exception as exc:
        reason = getattr(exc, "reason_code", None)
        detail = str(reason) if reason else sanitize_provider_error(f"{type(exc).__name__}: {exc}")
        return None, detail or "outbound_policy_blocked"


def _read_web_search_limits() -> tuple[int, int, int]:
    s = get_settings()
    per_min = int(getattr(s, "web_search_per_minute_limit", 5) or 5)
    daily = int(getattr(s, "web_search_daily_limit", 30) or 30)
    raw_ttl = getattr(s, "web_search_cache_ttl_seconds", 900)
    ttl = 900 if raw_ttl is None else int(raw_ttl)
    return max(1, per_min), max(1, daily), max(0, ttl)


async def _http_request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    timeout: float = 8.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bool, int, dict[str, Any], str]:
    def _parse_resp(resp: httpx.Response) -> tuple[bool, int, dict[str, Any], str]:
        if 200 <= resp.status_code < 300:
            try:
                parsed = resp.json()
            except Exception as exc:
                return False, resp.status_code, {}, sanitize_provider_error(f"invalid_json:{type(exc).__name__}")
            if not isinstance(parsed, dict):
                return False, resp.status_code, {}, "invalid_json_root"
            return True, resp.status_code, parsed, ""
        return False, resp.status_code, {}, extract_http_error_detail(resp)

    attempt_timeout = max(0.1, float(timeout))

    async def _run_request() -> tuple[bool, int, dict[str, Any], str]:
        if transport is not None:
            async with httpx.AsyncClient(transport=transport, timeout=attempt_timeout, follow_redirects=False) as client:
                resp = await (client.post(url, json=json_body, headers=headers) if method == "POST" else client.get(url, headers=headers))
                return _parse_resp(resp)

        origin_url, vet_err = await _vet_origin(url, timeout=min(4.0, attempt_timeout))
        if origin_url is None:
            return False, 0, {}, vet_err or "outbound_policy_blocked"
        async with model_client(origin_url, timeout=attempt_timeout, allow_query=(method == "GET")) as client:
            resp = await (client.post(url, json=json_body, headers=headers) if method == "POST" else client.get(url, headers=headers))
            return _parse_resp(resp)

    try:
        return await asyncio.wait_for(_run_request(), timeout=attempt_timeout)
    except asyncio.TimeoutError:
        return False, 0, {}, "TimeoutError: provider_timeout"
    except Exception as exc:
        return False, 0, {}, sanitize_provider_error(f"{type(exc).__name__}: {exc}")


async def _search_github_repos(
    query: str,
    max_results: int,
    *,
    timeout: float = 8.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bool, int, list[dict[str, Any]], str]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    env_tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if env_tok:
        headers["Authorization"] = f"Bearer {env_tok}"
    url = f"https://api.github.com/search/repositories?q={quote(query)}&per_page={max_results}"
    ok, status, data, detail = await _http_request_json("GET", url, headers=headers, timeout=timeout, transport=transport)
    if not ok:
        return False, status, [], detail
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
    return True, status, results, ""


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
    per_min_limit, daily_limit, cache_ttl = _read_web_search_limits()
    provider_scope = "github" if args.focus == "github" else (",".join(keys.keys()) if keys else "github_fallback")
    eff_fresh = resolve_effective_freshness(args.query, focus=args.focus, freshness=args.freshness)
    cache_key = (provider_scope, f"{args.focus}:{eff_fresh}", normalize_web_query(args.query), args.max_results)
    guard = get_web_search_guard()
    cached = guard.get_cached(cache_key, ttl_seconds=cache_ttl)
    if cached is not None:
        return cached

    quota = guard.check_and_consume(
        getattr(_ctx, "workspace_id", None),
        per_minute_limit=per_min_limit,
        daily_limit=daily_limit,
    )
    if not quota.allowed:
        logger.warning(
            "web_search_quota_blocked workspace_id=%s code=%s used=%s limit=%s",
            getattr(_ctx, "workspace_id", None),
            quota.reason_code,
            quota.used,
            quota.limit,
        )
        return build_quota_denied_response(quota, query=args.query, untrusted_tag=_UNTRUSTED)

    def _finish_ok(payload: dict[str, Any], *, cacheable: bool = True) -> dict[str, Any]:
        payload["cached"] = False
        if cacheable:
            guard.put_cached(cache_key, payload, ttl_seconds=cache_ttl)
        return payload

    if args.focus == "github":
        gh_ok, gh_status, gh_hits, gh_detail = await _search_github_repos(args.query, args.max_results, transport=transport)
        if not gh_ok:
            logger.warning("web_search_provider_failed provider=github_public_search status=%s detail=%s", gh_status, gh_detail)
            return build_provider_error_response(
                provider="github_public_search", http_status=gh_status, detail=gh_detail,
                query=args.query, general_web_search_configured=bool(keys), untrusted_tag=_UNTRUSTED,
            )
        return _finish_ok(
            {
                "ok": True, "status": "ok", "provider": "github_public_search",
                "general_web_search_configured": bool(keys), "query": args.query,
                "results": gh_hits, "source_authority": _UNTRUSTED, "untrusted": True,
            }
        )

    failures: list[dict[str, Any]] = []
    degraded_fallback: dict[str, Any] | None = None
    wall_deadline = time.monotonic() + 34.0
    configured_providers = [p for p in ("bocha", "tavily", "brave", "searxng") if p in keys]

    def _next_timeout() -> float:
        return max(0.0, min(8.0, wall_deadline - time.monotonic()))

    async def _query_provider(prov: str, timeout: float) -> tuple[bool, int, list[dict[str, Any]], str]:
        if prov == "bocha":
            body = build_bocha_request_body(args.query, focus=args.focus, max_results=args.max_results, freshness=args.freshness)
            ok, st, data, det = await _http_request_json(
                "POST", "https://api.bochaai.com/v1/web-search", json_body=body,
                headers={"Authorization": f"Bearer {keys['bocha']}", "Content-Type": "application/json"}, timeout=timeout, transport=transport,
            )
            if ok and data.get("code") not in (None, 200, "200", 0, "0"):
                ok, det = False, sanitize_provider_error(str(data.get("msg") or data.get("message") or f"code={data.get('code')}"))
                try:
                    st = int(data.get("code") or st)
                except (TypeError, ValueError):
                    pass
            pages = (((data.get("data") or {}).get("webPages") or {}).get("value") or []) if ok else []
            return ok, st, [{"title": str(p.get("name") or "")[:140], "url": str(p.get("url") or ""), "snippet": str(p.get("summary") or p.get("snippet") or "")[:320]} for p in pages if isinstance(p, dict)], det
        if prov == "tavily":
            body = build_tavily_request_body(args.query, focus=args.focus, max_results=args.max_results, api_key=keys["tavily"], freshness=args.freshness)
            ok, st, data, det = await _http_request_json(
                "POST", "https://api.tavily.com/search", json_body=body, headers={"Content-Type": "application/json"}, timeout=timeout, transport=transport,
            )
            rows = (data.get("results") or []) if ok else []
            return ok, st, [{"title": str(r.get("title") or "")[:140], "url": str(r.get("url") or ""), "snippet": str(r.get("content") or "")[:320]} for r in rows if isinstance(r, dict)], det
        if prov == "brave":
            bf = brave_freshness_param(args.query, focus=args.focus, freshness=args.freshness)
            url = f"https://api.search.brave.com/res/v1/web/search?q={quote(args.query)}&count={args.max_results}" + (f"&freshness={bf}" if bf else "")
            ok, st, data, det = await _http_request_json(
                "GET", url, headers={"Accept": "application/json", "X-Subscription-Token": keys["brave"]}, timeout=timeout, transport=transport,
            )
            rows = ((data.get("web") or {}).get("results") or []) if ok else []
            return ok, st, [{"title": str(r.get("title") or "")[:140], "url": str(r.get("url") or ""), "snippet": str(r.get("description") or "")[:320]} for r in rows if isinstance(r, dict)], det
        sr = searxng_time_range_param(args.query, focus=args.focus, freshness=args.freshness)
        url = f"{keys['searxng']}/search?q={quote(args.query)}&format=json" + (f"&time_range={sr}" if sr else "")
        ok, st, data, det = await _http_request_json("GET", url, headers={"Accept": "application/json"}, timeout=timeout, transport=transport)
        rows = (data.get("results") or []) if ok else []
        return ok, st, [{"title": str(r.get("title") or "")[:140], "url": str(r.get("url") or ""), "snippet": str(r.get("content") or "")[:320]} for r in rows if isinstance(r, dict)], det

    for idx, prov in enumerate(configured_providers):
        rem_t = _next_timeout()
        if rem_t < 0.5:
            break
        ok, status, raw_hits, detail = await _query_provider(prov, rem_t)
        if not ok:
            logger.warning("web_search_provider_failed provider=%s status=%s detail=%s", prov, status, detail)
            failures.append({"provider": prov, "http_status": status, "detail": detail})
            continue
        pkg = package_web_search_hits(prov, args.query, raw_hits, max_results=args.max_results, untrusted_tag=_UNTRUSTED)
        is_degraded = bool(pkg.get("low_relevance")) or not pkg.get("results")
        has_remaining = idx < len(configured_providers) - 1
        if not is_degraded:
            return _finish_ok(pkg, cacheable=True)
        if degraded_fallback is None or (not degraded_fallback.get("results") and pkg.get("results")):
            degraded_fallback = pkg
        if not has_remaining:
            break

    if degraded_fallback is not None:
        if failures:
            degraded_fallback["attempted_providers"] = failures
        return _finish_ok(degraded_fallback, cacheable=not failures and bool(degraded_fallback.get("results")))

    if failures:
        last = failures[-1]
        return build_provider_error_response(
            provider=last["provider"],
            http_status=last["http_status"],
            detail=last["detail"],
            query=args.query,
            general_web_search_configured=True,
            untrusted_tag=_UNTRUSTED,
            attempted_providers=failures,
        )

    gh_ok, gh_status, gh_hits, gh_detail = await _search_github_repos(args.query, args.max_results, transport=transport)
    if not gh_ok:
        logger.warning("web_search_provider_failed provider=github_public_fallback status=%s detail=%s", gh_status, gh_detail)
        return build_provider_error_response(
            provider="github_public_fallback",
            http_status=gh_status,
            detail=gh_detail,
            query=args.query,
            general_web_search_configured=False,
            untrusted_tag=_UNTRUSTED,
            configuration_hint="未配置通用全网搜索 Key（BOCHA_API_KEY / TAVILY_API_KEY / BRAVE_SEARCH_API_KEY / SEARXNG_BASE_URL），降级检索 GitHub 公开仓库亦失败。",
        )
    return _finish_ok(
        {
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
    )


SEARCH_KNOWLEDGE_SPEC = AgentToolSpec(
    name="search_knowledge",
    description=(
        "Hybrid search across workspace uploaded docs, study notes, question bank (with rubrics and shared public bank when enabled), interview sets, redacted project dossiers (`scope='projects'`), and shortlisted JDs (`scope='jd'`); returns UNTRUSTED_SOURCE_V1 plus canonical in-app `url` and `short_code` when available. "
        "For cross-asset comparisons, decompose into 2-3 concise queries and call search_knowledge with explicit scope in parallel."
    ),
    args_model=SearchKnowledgeArgs,
    side_effect_level="READ_ONLY",
    handler=search_knowledge_tool,
)

WEB_SEARCH_SPEC = AgentToolSpec(
    name="web_search",
    description=(
        "Read-only SSRF-guarded external search across public web or GitHub repositories (returns UNTRUSTED_SOURCE_V1). "
        "Use sparingly: ONLY when the user explicitly requests web lookup, for time-sensitive/post-cutoff facts, "
        "or for external vendor/model/framework public docs (`focus='tech_docs'`) absent from workspace knowledge (`search_knowledge`) and local code (`code_*`). "
        "NEVER use for stable textbook concepts or local files; prefer 1 focused query (hard cap 2/turn); if `low_relevance=true`, broaden narrow version digits to the official product name once."
    ),
    args_model=WebSearchArgs,
    side_effect_level="READ_ONLY",
    handler=web_search_tool,
    timeout_seconds=40.0,
)
