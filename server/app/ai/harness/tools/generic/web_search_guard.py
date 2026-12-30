"""In-process query TTL cache, per-minute/daily quota guard, and error sanitizer for `web_search`."""
from __future__ import annotations

import math
import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

CHINA_TZ = timezone(timedelta(hours=8))
_DEFAULT_CACHE_MAX_ENTRIES = 256
_SECRET_TOKEN_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._\-]{8,}|(?:sk|tvly|ghp|gho|github_pat|BSA)[A-Za-z0-9_\-]{6,})",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"[\s\u3000]+")
_LATIN_TOKEN_RE = re.compile(r"[a-z][a-z0-9_.\-]{1,32}", re.IGNORECASE)
_VERSION_STEM_RE = re.compile(r"^([a-z]{3,})(?:[-_]?(?:v?\d+(?:\.\d+)*)(?:-[a-z0-9._-]+)?)$", re.IGNORECASE)
_RECENCY_CUE_RE = re.compile(
    r"(?:现在|最新|当前|近期|今年|202[5-9]|203\d|\blatest\b|\brecent\b|\brelease\b|\bchangelog\b|"
    r"\bpricing\b|\bqwen[3-9]|\bdeepseek[- ]?(?:r[1-9]|v[3-9])|\bclaude[- ]?[4-9]|\bgpt-?5|\bgemini[- ]?[2-9])",
    re.IGNORECASE,
)
_GENERIC_STOPWORDS = frozenset({
    "is", "are", "was", "were", "be", "been", "being", "do", "does", "did", "in", "on", "of", "to", "at",
    "by", "as", "or", "an", "it", "its", "no", "not", "if", "so", "up", "out", "off", "can", "could",
    "will", "would", "should", "may", "might", "has", "have", "had", "my", "your", "our", "this", "that",
    "these", "those", "about", "over", "under", "than", "then", "just", "only", "also", "now", "today",
    "currently", "default", "server", "client", "support", "supported", "value", "values", "setting",
    "settings", "option", "options", "param", "params", "parameter", "parameters", "time", "duration",
    "window", "size", "length", "number", "count", "list", "type", "status", "info", "detail", "details",
    "example", "examples", "feature", "features", "service", "platform", "cloud", "official",
    "documentation", "reference", "manual",
    "ttl", "api", "sdk", "doc", "docs", "cache", "caches", "caching", "context", "prompt",
    "token", "tokens", "http", "https", "json", "yaml", "code", "error", "errors", "config",
    "timeout", "limit", "max", "min", "how", "what", "why", "when", "where", "who", "the",
    "and", "for", "with", "from", "into", "implicit", "explicit", "expiration", "expire",
    "mode", "model", "models", "llm", "ai", "agent", "web", "search", "query", "price",
    "pricing", "rate", "cost", "vs", "use", "using", "best", "guide", "spec", "specs",
    "version", "new", "latest", "recent", "current", "preview", "pro", "plus", "mini", "flash",
})
_CJK_BRAND_ANCHORS: tuple[str, ...] = (
    "阿里云百炼", "通义千问", "火山引擎", "月之暗面", "腾讯混元", "阿里云", "百炼", "千问",
    "豆包", "智谱", "混元", "文心", "昇腾", "扣子", "飞书", "钉钉", "微信", "字节", "华为",
)
_ANCHOR_SYNONYMS: dict[str, tuple[str, ...]] = {
    "qwen": ("千问", "通义千问"),
    "dashscope": ("百炼", "阿里云百炼"),
    "千问": ("qwen",),
    "通义千问": ("qwen", "千问"),
    "百炼": ("dashscope",),
    "阿里云百炼": ("百炼", "dashscope"),
    "deepseek": ("深度求索",),
    "zhipu": ("智谱",),
    "智谱": ("zhipu", "glm"),
}
_OFFICIAL_DOC_HOSTS: tuple[str, ...] = (
    "help.aliyun.com", "alibabacloud.com", "platform.openai.com", "docs.anthropic.com",
    "anthropic.com", "ai.google.dev", "api-docs.deepseek.com", "github.com", "arxiv.org",
    "huggingface.co", "pytorch.org", "python.org", "postgresql.org", "modelscope.cn",
)
_LOW_SIGNAL_FARM_HOSTS = frozenset({"php.cn", "www.php.cn"})
_BOCHA_FRESHNESS_MAP: dict[str, str] = {
    "day": "oneDay", "week": "oneWeek", "month": "oneMonth", "year": "oneYear", "all": "noLimit",
}
_TAVILY_TIME_RANGE_MAP: dict[str, str] = {
    "day": "day", "week": "week", "month": "month", "year": "year",
}
_BRAVE_FRESHNESS_MAP: dict[str, str] = {
    "day": "pd", "week": "pw", "month": "pm", "year": "py",
}


def resolve_effective_freshness(query: str, *, focus: str, freshness: str = "auto") -> str:
    """Resolve `auto` freshness to `year` for tech_docs or time-sensitive/modern-tech queries."""
    clean = str(freshness or "auto").strip().lower()
    if focus == "github":
        return "all"
    if clean in ("day", "week", "month", "year", "all"):
        return clean
    if focus == "tech_docs" or _RECENCY_CUE_RE.search(normalize_web_query(query)):
        return "year"
    return "all"


def build_bocha_request_body(
    query: str,
    *,
    focus: str,
    max_results: int,
    freshness: str = "auto",
) -> dict[str, Any]:
    """Build a Bocha /v1/web-search request with recency filtering, candidate over-fetch, and tech_docs spam exclusion."""
    eff_fresh = resolve_effective_freshness(query, focus=focus, freshness=freshness)
    overfetch = min(10, max(int(max_results) * 2, 8))
    body: dict[str, Any] = {
        "query": query,
        "count": overfetch,
        "summary": True,
        "freshness": _BOCHA_FRESHNESS_MAP.get(eff_fresh, "noLimit"),
    }
    if focus == "tech_docs":
        body["exclude"] = "php.cn"
    return body


def build_tavily_request_body(
    query: str,
    *,
    focus: str,
    max_results: int,
    api_key: str,
    freshness: str = "auto",
) -> dict[str, Any]:
    """Build a Tavily /search request respecting `focus='tech_docs'` depth and recency."""
    eff_fresh = resolve_effective_freshness(query, focus=focus, freshness=freshness)
    body: dict[str, Any] = {
        "api_key": api_key,
        "query": query,
        "max_results": max_results,
        "search_depth": "advanced" if focus == "tech_docs" else "basic",
    }
    tr = _TAVILY_TIME_RANGE_MAP.get(eff_fresh)
    if tr:
        body["time_range"] = tr
    return body


def brave_freshness_param(query: str, *, focus: str, freshness: str = "auto") -> str | None:
    """Map effective freshness to Brave Search `freshness` query param (`pd`/`pw`/`pm`/`py`)."""
    return _BRAVE_FRESHNESS_MAP.get(resolve_effective_freshness(query, focus=focus, freshness=freshness))


def searxng_time_range_param(query: str, *, focus: str, freshness: str = "auto") -> str | None:
    """Map effective freshness to SearXNG `time_range` query param (`day`/`week`/`month`/`year`)."""
    return _TAVILY_TIME_RANGE_MAP.get(resolve_effective_freshness(query, focus=focus, freshness=freshness))


def extract_query_anchors(query: str) -> tuple[list[str], list[str]]:
    """Extract `(exact_anchors, family_stems)` representing core product/model/vendor entities in `query`."""
    raw = str(query or "")
    exact: list[str] = []
    stems: list[str] = []

    def _add(target: list[str], item: str) -> None:
        val = item.strip().lower()
        if val and val not in target:
            target.append(val)

    for m in _LATIN_TOKEN_RE.finditer(raw):
        tok = m.group(0).lower().strip("._-")
        if not tok or tok in _GENERIC_STOPWORDS or tok.isdigit():
            continue
        _add(exact, tok)
        vm = _VERSION_STEM_RE.match(tok)
        if vm:
            stem = vm.group(1).lower()
            if stem not in _GENERIC_STOPWORDS:
                _add(stems, stem)
                for syn in _ANCHOR_SYNONYMS.get(stem, ()):
                    _add(stems, syn)
        for syn in _ANCHOR_SYNONYMS.get(tok, ()):
            _add(stems, syn)
        if "-" in tok:
            head = tok.split("-", 1)[0]
            if len(head) >= 3 and head not in _GENERIC_STOPWORDS and head != tok:
                _add(exact, head)
                hm = _VERSION_STEM_RE.match(head)
                if hm and hm.group(1).lower() not in _GENERIC_STOPWORDS:
                    _add(stems, hm.group(1).lower())
                    for syn in _ANCHOR_SYNONYMS.get(hm.group(1).lower(), ()):
                        _add(stems, syn)

    # Match longest CJK brand anchors first so compound names ("阿里云百炼") do not emit broad sub-brands ("阿里云").
    remaining_cjk = raw
    for brand in sorted(_CJK_BRAND_ANCHORS, key=len, reverse=True):
        if brand in remaining_cjk:
            _add(exact, brand)
            for syn in _ANCHOR_SYNONYMS.get(brand, ()):
                _add(stems, syn)
            remaining_cjk = remaining_cjk.replace(brand, " ")

    return exact, stems


def _anchor_matches(anchor: str, hay: str) -> bool:
    if not anchor:
        return False
    if anchor.isascii():
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(anchor)}(?![a-z0-9])", hay))
    return anchor in hay


def _host_of(url: str) -> str:
    try:
        return (urlsplit(str(url or "")).hostname or "").lower()
    except Exception:
        return ""


def _is_official_doc_host(host: str) -> bool:
    if not host:
        return False
    if host.startswith(("docs.", "developer.", "developers.", "api-docs.")):
        return True
    return any(host == h or host.endswith(f".{h}") for h in _OFFICIAL_DOC_HOSTS)


def rank_and_assess_web_results(
    query: str,
    results: list[dict[str, Any]],
    *,
    max_results: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Re-rank hits by entity anchor relevance & doc authority, flagging 0-anchor off-topic results."""
    exact, stems = extract_query_anchors(query)
    if not results:
        return [], {"low_relevance": False}
    if not exact and not stems:
        return results[:max_results], {"low_relevance": False}

    scored: list[tuple[int, int, int, dict[str, Any]]] = []
    any_anchor_hit = False
    for idx, hit in enumerate(results):
        hay = f"{hit.get('title') or ''} {hit.get('url') or ''} {hit.get('snippet') or ''}".lower()
        exact_hits = sum(1 for a in exact if _anchor_matches(a, hay))
        stem_hits = sum(1 for s in stems if _anchor_matches(s, hay))
        matched = exact_hits + stem_hits
        if matched > 0:
            any_anchor_hit = True
        host = _host_of(str(hit.get("url") or ""))
        score = exact_hits * 3 + stem_hits * 2
        if _is_official_doc_host(host) and matched > 0:
            score += 2
        elif _is_official_doc_host(host):
            score += 1
        if host in _LOW_SIGNAL_FARM_HOSTS and matched == 0:
            score -= 3
        scored.append((score, matched, -idx, hit))

    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    top_hits = [item[3] for item in scored[:max_results]]
    top_matched = any(item[1] > 0 for item in scored[:max_results])
    if not any_anchor_hit or not top_matched:
        missing = exact[:4] or stems[:4]
        return top_hits, {
            "low_relevance": True,
            "missing_anchors": missing,
            "refinement_hint": (
                f"Returned results did not match the core query entities ({', '.join(missing)}). "
                "Do NOT fabricate answers from off-topic hits. If retrying once, drop narrow version digits "
                "and search the official product/platform name + technical feature instead."
            ),
        }
    return top_hits, {"low_relevance": False}


def normalize_web_query(query: str) -> str:
    """Normalize query casing and whitespace for cross-turn TTL cache deduplication."""
    return _WHITESPACE_RE.sub(" ", str(query or "").strip()).lower()


def sanitize_provider_error(raw: str, *, max_len: int = 180) -> str:
    """Redact potential secret tokens and bound upstream error detail length."""
    cleaned = _SECRET_TOKEN_RE.sub("[REDACTED]", str(raw or "").strip())
    cleaned = _WHITESPACE_RE.sub(" ", cleaned)
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


@dataclass(frozen=True)
class WebSearchQuotaCheck:
    allowed: bool
    reason_code: str | None
    limit: int | None
    used: int
    retry_after_seconds: int | None
    day: str


class WebSearchGuard:
    """Thread-safe in-process LRU TTL cache and per-workspace rate/daily quota limiter."""

    def __init__(self, *, max_cache_entries: int = _DEFAULT_CACHE_MAX_ENTRIES) -> None:
        self._lock = threading.Lock()
        self._max_cache_entries = max(16, int(max_cache_entries))
        self._cache: OrderedDict[tuple[str, str, str, int], tuple[float, dict[str, Any]]] = OrderedDict()
        self._minute_hits: dict[int, deque[float]] = {}
        self._daily_hits: dict[int, tuple[str, int]] = {}

    def get_cached(
        self,
        key: tuple[str, str, str, int],
        *,
        ttl_seconds: int,
        now_mono: float | None = None,
    ) -> dict[str, Any] | None:
        if ttl_seconds <= 0:
            return None
        now = time.monotonic() if now_mono is None else float(now_mono)
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            expires_at, payload = entry
            if expires_at <= now:
                self._cache.pop(key, None)
                return None
            self._cache.move_to_end(key)
            return self._clone_payload(payload, cached=True)

    def put_cached(
        self,
        key: tuple[str, str, str, int],
        payload: dict[str, Any],
        *,
        ttl_seconds: int,
        now_mono: float | None = None,
    ) -> None:
        if ttl_seconds <= 0 or payload.get("ok") is not True:
            return
        now = time.monotonic() if now_mono is None else float(now_mono)
        stored = self._clone_payload(payload, cached=False)
        with self._lock:
            self._cache[key] = (now + float(ttl_seconds), stored)
            self._cache.move_to_end(key)
            while len(self._cache) > self._max_cache_entries:
                self._cache.popitem(last=False)

    def check_and_consume(
        self,
        workspace_id: int | None,
        *,
        per_minute_limit: int,
        daily_limit: int,
        now_mono: float | None = None,
        now_dt: datetime | None = None,
    ) -> WebSearchQuotaCheck:
        ws_key = int(workspace_id or 0)
        now = time.monotonic() if now_mono is None else float(now_mono)
        day_str = (now_dt or datetime.now(CHINA_TZ)).astimezone(CHINA_TZ).date().isoformat()
        per_min = max(1, int(per_minute_limit))
        per_day = max(1, int(daily_limit))

        with self._lock:
            recent = self._minute_hits.setdefault(ws_key, deque())
            cutoff = now - 60.0
            while recent and recent[0] <= cutoff:
                recent.popleft()

            if len(recent) >= per_min:
                retry_after = max(1, int(math.ceil(60.0 - (now - recent[0]))))
                return WebSearchQuotaCheck(
                    allowed=False,
                    reason_code="WEB_SEARCH_RATE_LIMITED",
                    limit=per_min,
                    used=len(recent),
                    retry_after_seconds=retry_after,
                    day=day_str,
                )

            prev_day, prev_count = self._daily_hits.get(ws_key, (day_str, 0))
            daily_used = prev_count if prev_day == day_str else 0
            if daily_used >= per_day:
                self._daily_hits[ws_key] = (day_str, daily_used)
                return WebSearchQuotaCheck(
                    allowed=False,
                    reason_code="WEB_SEARCH_DAILY_QUOTA_EXCEEDED",
                    limit=per_day,
                    used=daily_used,
                    retry_after_seconds=None,
                    day=day_str,
                )

            recent.append(now)
            daily_used += 1
            self._daily_hits[ws_key] = (day_str, daily_used)
            return WebSearchQuotaCheck(
                allowed=True,
                reason_code=None,
                limit=per_day,
                used=daily_used,
                retry_after_seconds=None,
                day=day_str,
            )

    def reset(self) -> None:
        with self._lock:
            self._cache.clear()
            self._minute_hits.clear()
            self._daily_hits.clear()

    @staticmethod
    def _clone_payload(payload: dict[str, Any], *, cached: bool) -> dict[str, Any]:
        cloned = dict(payload)
        raw_results = payload.get("results")
        if isinstance(raw_results, list):
            cloned["results"] = [dict(item) if isinstance(item, dict) else item for item in raw_results]
        cloned["cached"] = cached
        return cloned


def extract_http_error_detail(resp: Any) -> str:
    """Extract and sanitize an upstream HTTP error message without leaking secrets."""
    try:
        body = resp.json()
        if isinstance(body, dict):
            for field in ("message", "msg", "detail", "error"):
                val = body.get(field)
                if isinstance(val, str) and val.strip():
                    return sanitize_provider_error(val)
                if isinstance(val, dict) and isinstance(val.get("message"), str) and val["message"].strip():
                    return sanitize_provider_error(val["message"])
    except Exception:
        pass
    return sanitize_provider_error(getattr(resp, "text", "") or getattr(resp, "reason_phrase", "") or f"HTTP {getattr(resp, 'status_code', 0)}")


def build_quota_denied_response(quota: WebSearchQuotaCheck, *, query: str, untrusted_tag: str) -> dict[str, Any]:
    msg = (
        f"联网搜索触发每分钟频率限制（{quota.used}/{quota.limit}），请 {quota.retry_after_seconds}s 后再试或直接基于已有信息作答。"
        if quota.reason_code == "WEB_SEARCH_RATE_LIMITED"
        else f"今日联网搜索额度已达上限（{quota.used}/{quota.limit}，{quota.day}），已暂停外部联网搜索。"
    )
    return {
        "ok": False,
        "status": "denied",
        "error_code": quota.reason_code,
        "limit": quota.limit,
        "used": quota.used,
        "retry_after_seconds": quota.retry_after_seconds,
        "day": quota.day,
        "query": query,
        "results": [],
        "message": msg,
        "recovery_hint": "Web search quota reached; answer directly using model knowledge and local workspace evidence without calling web_search again.",
        "source_authority": untrusted_tag,
        "untrusted": True,
    }


def build_provider_error_response(
    *,
    provider: str,
    http_status: int,
    detail: str,
    query: str,
    general_web_search_configured: bool,
    untrusted_tag: str,
    attempted_providers: list[dict[str, Any]] | None = None,
    configuration_hint: str | None = None,
) -> dict[str, Any]:
    is_quota_or_auth = http_status in (401, 402, 403, 429)
    if general_web_search_configured and provider != "github_public_search":
        msg = (
            f"已配置的联网搜索服务（{provider}）调用失败（HTTP {http_status}）：{detail or '鉴权或额度异常'}。"
            if http_status
            else f"已配置的联网搜索服务（{provider}）调用失败：{detail or '网络或出站策略受限'}。"
        )
    elif provider == "github_public_search":
        msg = f"GitHub 公开仓库搜索失败（HTTP {http_status or 'network'}）：{detail or '网络或限流异常'}。"
    else:
        msg = f"未配置全网搜索 Key 且 GitHub 公开搜索失败（HTTP {http_status or 'network'}）：{detail or '网络或限流异常'}。"
    out: dict[str, Any] = {
        "ok": False,
        "status": "error",
        "error_code": "web_search_quota_or_auth_failed" if is_quota_or_auth else "web_search_provider_failed",
        "provider": provider,
        "http_status": http_status,
        "general_web_search_configured": general_web_search_configured,
        "query": query,
        "results": [],
        "message": msg,
        "recovery_hint": "External web search failed; do not retry blindly. Answer from existing knowledge/local evidence or inform the user transparently without fabricating citations.",
        "source_authority": untrusted_tag,
        "untrusted": True,
    }
    if attempted_providers:
        out["attempted_providers"] = attempted_providers
    if configuration_hint:
        out["configuration_hint"] = configuration_hint
    return out


def package_web_search_hits(
    provider: str,
    query: str,
    raw_hits: list[dict[str, Any]],
    *,
    max_results: int,
    untrusted_tag: str,
) -> dict[str, Any]:
    """Rank hits, attach low-relevance diagnostics when 0 anchors match, and wrap into standard tool payload."""
    ranked, rel_meta = rank_and_assess_web_results(query, raw_hits, max_results=max_results)
    out: dict[str, Any] = {
        "ok": True, "status": "ok", "provider": provider, "general_web_search_configured": True,
        "query": query, "results": ranked, "source_authority": untrusted_tag, "untrusted": True,
    }
    if rel_meta.get("low_relevance"):
        out["low_relevance"] = True
        out["missing_anchors"] = rel_meta.get("missing_anchors") or []
        out["refinement_hint"] = rel_meta.get("refinement_hint") or ""
    return out


_DEFAULT_GUARD = WebSearchGuard()


def get_web_search_guard() -> WebSearchGuard:
    return _DEFAULT_GUARD


def reset_web_search_guard_state() -> None:
    _DEFAULT_GUARD.reset()


__all__ = [
    "CHINA_TZ",
    "WebSearchGuard",
    "WebSearchQuotaCheck",
    "brave_freshness_param",
    "build_bocha_request_body",
    "build_provider_error_response",
    "build_quota_denied_response",
    "build_tavily_request_body",
    "extract_http_error_detail",
    "extract_query_anchors",
    "get_web_search_guard",
    "normalize_web_query",
    "package_web_search_hits",
    "rank_and_assess_web_results",
    "reset_web_search_guard_state",
    "resolve_effective_freshness",
    "sanitize_provider_error",
    "searxng_time_range_param",
]
