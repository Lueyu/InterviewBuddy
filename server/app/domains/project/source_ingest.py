"""Multi-source project ingestion engine facade: delegates URL routing to `domains/ingest/router.py`."""
from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any
from urllib.parse import urljoin

import httpx

from app.domains.ingest.router import (
    LOGIN_WALL_PROVIDERS,
    PLATFORM_META,
    _check_metadata_or_private_literal,
    classify_ingest_url,
    normalize_ingest_url,
)
from app.domains.project.source_text import (
    MAX_MULTI_PROJECTS,
    _clean_project_heading,
    _failed_bundle,
    _fetch_webpage_bundle,
    _split_project_blocks,
    detect_blocked_page,
    enrich_multi_projects_with_llm,
    extract_projects_from_text,
    extract_structured_html,
    format_json_resume_to_text,
)
from app.platform.security.chat_secret_guard import scrub_chat_secrets
from app.platform.security.outbound import ModelOutboundPolicy, OutboundPolicyError, vetted_target

logger = logging.getLogger(__name__)

MAX_REMOTE_BYTES = 512 * 1024
MAX_REDIRECTS = 5
_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) InterviewBuddy-Ingest/5.2",
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


@dataclass
class FetchOutcome:
    ok: bool
    status_code: int = 0
    final_url: str = ""
    content_type: str = ""
    body: str = ""
    error_kind: str = ""
    error_detail: str = ""


def normalize_project_url_or_repo(raw: str) -> str:
    return normalize_ingest_url(raw)


def classify_project_source_url(url: str) -> dict[str, Any]:
    """Validate public http/https URL against SSRF rules via `classify_ingest_url`."""
    decision = classify_ingest_url(url)
    if decision.scheme not in ("http", "https") or decision.endpoint is None:
        raise ValueError("Only public http/https URLs without credentials are allowed")
    _check_metadata_or_private_literal(decision.host, allow_private=False)
    return decision.to_legacy_parsed_dict()


async def _vet_url_hop(url: str, *, timeout: float = 4.0) -> str:
    parsed = classify_project_source_url(url)
    await vetted_target(parsed["endpoint"], ModelOutboundPolicy(frozenset()), timeout=timeout)
    return parsed["url"]


async def safe_fetch_external_url(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 8.0,
    max_redirects: int = MAX_REDIRECTS,
    max_bytes: int = MAX_REMOTE_BYTES,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchOutcome:
    """Fetch external URL with per-hop SSRF validation (safe redirect following)."""
    current_url = url
    req_headers = {**_DEFAULT_HEADERS, **(headers or {})}
    client_kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": False}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            for _ in range(max_redirects + 1):
                try:
                    current_url = await _vet_url_hop(current_url, timeout=min(4.0, timeout))
                except (ValueError, OutboundPolicyError) as exc:
                    return FetchOutcome(ok=False, final_url=current_url, error_kind="ssrf_blocked", error_detail=str(exc))
                resp = await client.get(current_url, headers=req_headers)
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location") or ""
                    if not loc:
                        break
                    current_url = urljoin(current_url, loc.strip())
                    continue
                ctype = (resp.headers.get("content-type") or "").lower()
                raw_bytes = resp.content[:max_bytes]
                text = raw_bytes.decode(resp.encoding or "utf-8", errors="replace")
                return FetchOutcome(
                    ok=200 <= resp.status_code < 300,
                    status_code=resp.status_code,
                    final_url=current_url,
                    content_type=ctype,
                    body=text,
                    error_kind="" if 200 <= resp.status_code < 300 else f"http_{resp.status_code}",
                )
        return FetchOutcome(ok=False, final_url=current_url, error_kind="too_many_redirects", error_detail="Too many redirects")
    except httpx.TimeoutException:
        return FetchOutcome(ok=False, final_url=current_url, error_kind="timeout", error_detail="Request timed out")
    except Exception as exc:
        logger.debug("safe_fetch_external_url failed url=%s err=%s", current_url, exc)
        clean_err = scrub_chat_secrets(str(exc)).scrubbed_text[:240]
        return FetchOutcome(ok=False, final_url=current_url, error_kind="network_error", error_detail=f"{type(exc).__name__}: {clean_err}")


async def fetch_external_source_bundle(
    parsed: dict[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    workspace_id: int | None = None,
    account_id: int | None = None,
    is_owner: bool = False,
) -> dict[str, Any]:
    """Fetch static webpages; reject code repository URLs (Edge WSS required) and login-wall sites."""
    del workspace_id, account_id, is_owner
    if str(parsed.get("category") or "").startswith("code"):
        raise ValueError("DEVICE_REQUIRED: repository URLs require online Edge WSS; run interviewbuddy daemon start and open /plugins")
    provider = str(parsed.get("provider") or "portfolio")
    category = str(parsed.get("category") or "")

    # Login-wall recruitment & JS-heavy workspace pages: zero remote HTTP scraping (Spec §19.1)
    if category == "recruitment" or provider in LOGIN_WALL_PROVIDERS:
        label = str(parsed.get("platform_label") or PLATFORM_META.get(provider, PLATFORM_META["portfolio"])["label_zh"])
        return _failed_bundle(
            parsed,
            "login_wall_requires_capture",
            f"{label} 为登录墙/客户端渲染页面，不进行远程抓取，请使用浏览器插件或手机截图导入。",
        )

    return await _fetch_webpage_bundle(parsed, transport=transport)


__all__ = [
    "FetchOutcome",
    "MAX_MULTI_PROJECTS",
    "MAX_REDIRECTS",
    "MAX_REMOTE_BYTES",
    "PLATFORM_META",
    "_clean_project_heading",
    "_failed_bundle",
    "_fetch_webpage_bundle",
    "_split_project_blocks",
    "_vet_url_hop",
    "classify_project_source_url",
    "detect_blocked_page",
    "enrich_multi_projects_with_llm",
    "extract_projects_from_text",
    "extract_structured_html",
    "fetch_external_source_bundle",
    "format_json_resume_to_text",
    "normalize_project_url_or_repo",
    "safe_fetch_external_url",
]
