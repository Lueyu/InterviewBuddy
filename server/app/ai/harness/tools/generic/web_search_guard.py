"""In-process query TTL cache, per-minute/daily quota guard, and error sanitizer for `web_search`."""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import re
import threading
import time
from typing import Any

CHINA_TZ = timezone(timedelta(hours=8))
_DEFAULT_CACHE_MAX_ENTRIES = 256
_SECRET_TOKEN_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._\-]{8,}|(?:sk|tvly|ghp|gho|github_pat|BSA)[A-Za-z0-9_\-]{6,})",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"[\s\u3000]+")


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


_DEFAULT_GUARD = WebSearchGuard()


def get_web_search_guard() -> WebSearchGuard:
    return _DEFAULT_GUARD


def reset_web_search_guard_state() -> None:
    _DEFAULT_GUARD.reset()


__all__ = [
    "CHINA_TZ",
    "WebSearchGuard",
    "WebSearchQuotaCheck",
    "build_provider_error_response",
    "build_quota_denied_response",
    "extract_http_error_detail",
    "get_web_search_guard",
    "normalize_web_query",
    "reset_web_search_guard_state",
    "sanitize_provider_error",
]
