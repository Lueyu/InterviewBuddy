"""Prometheus /metrics exporter for HTTP, LLM & worker queue telemetry (G2)."""
from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger("interviewbuddy.prometheus")

PROMETHEUS_REGISTRY = CollectorRegistry(auto_describe=True)

_PATH_ID_RE = re.compile(
    r"/(?:\d+|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{12,}|[A-Z]{1,8}-[A-Za-z0-9]{4,})(?=/|$)"
)

HTTP_REQUESTS_TOTAL = Counter(
    "interviewbuddy_http_requests_total",
    "Total HTTP requests processed by InterviewBuddy",
    ["method", "path", "status"],
    registry=PROMETHEUS_REGISTRY,
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "interviewbuddy_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    registry=PROMETHEUS_REGISTRY,
)

LLM_REQUESTS_TOTAL = Counter(
    "interviewbuddy_llm_requests_total",
    "Total LLM provider calls recorded by AgentAdapter",
    ["provider", "model", "kind", "status"],
    registry=PROMETHEUS_REGISTRY,
)

LLM_DURATION_SECONDS = Histogram(
    "interviewbuddy_llm_duration_seconds",
    "End-to-end LLM completion latency in seconds",
    ["provider", "model"],
    buckets=(0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 45.0, 90.0),
    registry=PROMETHEUS_REGISTRY,
)

LLM_TTFT_SECONDS = Histogram(
    "interviewbuddy_llm_ttft_seconds",
    "Time to first token (TTFT) for LLM streaming calls in seconds",
    ["provider", "model"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 15.0),
    registry=PROMETHEUS_REGISTRY,
)

LLM_TOKENS_TOTAL = Counter(
    "interviewbuddy_llm_tokens_total",
    "LLM token volume broken down by prompt, completion, and cached tokens",
    ["provider", "model", "token_type"],
    registry=PROMETHEUS_REGISTRY,
)

LLM_CACHE_SAVINGS_CNY_TOTAL = Counter(
    "interviewbuddy_llm_cache_savings_cny_total",
    "Cumulative estimated prefix/KV cache cost savings in CNY",
    ["provider", "model"],
    registry=PROMETHEUS_REGISTRY,
)

LLM_ERRORS_TOTAL = Counter(
    "interviewbuddy_llm_errors_total",
    "Total failed LLM calls grouped by provider and error kind",
    ["provider", "error_kind"],
    registry=PROMETHEUS_REGISTRY,
)

WORKER_QUEUE_DEPTH = Gauge(
    "interviewbuddy_worker_queue_depth",
    "Current background worker step count by queue and status",
    ["queue", "status"],
    registry=PROMETHEUS_REGISTRY,
)

WORKER_QUEUE_OLDEST_AGE_SECONDS = Gauge(
    "interviewbuddy_worker_queue_oldest_age_seconds",
    "Age in seconds of the oldest active/queued item in each worker queue",
    ["queue"],
    registry=PROMETHEUS_REGISTRY,
)

# Cross-process standalone worker LLM metrics aggregated from PostgreSQL `worker_metric_rollups` (G11).
WORKER_LLM_REQUESTS_TOTAL = Gauge(
    "interviewbuddy_worker_llm_requests_total",
    "Cumulative LLM provider calls executed inside standalone background workers",
    ["provider", "model", "kind", "status"],
    registry=PROMETHEUS_REGISTRY,
)

WORKER_LLM_TOKENS_TOTAL = Gauge(
    "interviewbuddy_worker_llm_tokens_total",
    "Cumulative LLM tokens consumed inside standalone background workers",
    ["provider", "model", "token_type"],
    registry=PROMETHEUS_REGISTRY,
)

WORKER_LLM_DURATION_MS_SUM = Gauge(
    "interviewbuddy_worker_llm_duration_ms_sum",
    "Cumulative end-to-end LLM completion latency in milliseconds inside standalone workers",
    ["provider", "model"],
    registry=PROMETHEUS_REGISTRY,
)

WORKER_LLM_TTFT_MS_SUM = Gauge(
    "interviewbuddy_worker_llm_ttft_ms_sum",
    "Cumulative time-to-first-token (TTFT) in milliseconds inside standalone workers",
    ["provider", "model"],
    registry=PROMETHEUS_REGISTRY,
)

WORKER_LLM_TTFT_COUNT = Gauge(
    "interviewbuddy_worker_llm_ttft_count",
    "Cumulative number of streaming LLM calls with TTFT observations inside standalone workers",
    ["provider", "model"],
    registry=PROMETHEUS_REGISTRY,
)

WORKER_LLM_CACHE_SAVINGS_CNY_TOTAL = Gauge(
    "interviewbuddy_worker_llm_cache_savings_cny_total",
    "Cumulative prefix/KV cache savings in CNY from standalone background workers",
    ["provider", "model"],
    registry=PROMETHEUS_REGISTRY,
)

WORKER_LLM_ERRORS_TOTAL = Gauge(
    "interviewbuddy_worker_llm_errors_total",
    "Cumulative failed LLM calls inside standalone background workers",
    ["provider", "error_kind"],
    registry=PROMETHEUS_REGISTRY,
)

_WORKER_ROLLUP_LOCK = threading.Lock()
_WORKER_ROLLUP_ID: str | None = None
_WORKER_ROLLUP_PENDING: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}


def enable_worker_metric_rollup(worker_id: str) -> None:
    """Activate cross-process LLM metric accumulation for a standalone worker process (G11)."""
    global _WORKER_ROLLUP_ID
    with _WORKER_ROLLUP_LOCK:
        _WORKER_ROLLUP_ID = (worker_id or "worker")[:128]


def disable_worker_metric_rollup() -> None:
    """Disable worker rollup accumulation (used in tests and API-only processes)."""
    global _WORKER_ROLLUP_ID
    with _WORKER_ROLLUP_LOCK:
        _WORKER_ROLLUP_ID = None
        _WORKER_ROLLUP_PENDING.clear()


def normalize_http_path(scope: Mapping[str, Any], status_code: int | None = None) -> str:
    """Return a bounded, templated route path to prevent Prometheus label cardinality explosions."""
    route = scope.get("route")
    route_path = getattr(route, "path", None) if route is not None else None
    if route_path is None and status_code == 404:
        return "/__unmatched__"
    raw = str(route_path or scope.get("path") or "/")
    templated = _PATH_ID_RE.sub("/{id}", raw)
    return templated[:120]


def record_http_request(method: str, path: str, status_code: int, duration_seconds: float) -> None:
    try:
        m = (method or "GET").upper()[:12]
        p = (path or "/")[:120]
        s = str(int(status_code or 500))
        dur = max(0.0, float(duration_seconds))
        HTTP_REQUESTS_TOTAL.labels(method=m, path=p, status=s).inc()
        HTTP_REQUEST_DURATION_SECONDS.labels(method=m, path=p).observe(dur)
    except Exception:
        pass


def record_llm_call(
    *,
    provider: str | None,
    model: str | None,
    kind: str | None,
    ok: bool,
    duration_ms: int | float,
    ttft_ms: int | float | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    reasoning_tokens: int | None = None,
    cached_tokens: int = 0,
    cache_savings_cny: float | None = None,
    error_kind: str | None = None,
) -> None:
    try:
        prov = (provider or "unknown")[:48]
        mod = (model or "unknown")[:80]
        k = (kind or "llm")[:48]
        status = "ok" if ok else "error"
        with _WORKER_ROLLUP_LOCK:
            in_worker = bool(_WORKER_ROLLUP_ID)
            if in_worker:
                err_k = (error_kind or "unknown")[:48] if not ok else ""
                key = (prov, mod, k, status, err_k)
                bucket = _WORKER_ROLLUP_PENDING.get(key)
                if bucket is None:
                    bucket = {
                        "call_count": 0,
                        "duration_ms_sum": 0,
                        "ttft_ms_sum": 0,
                        "ttft_count": 0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "cached_tokens": 0,
                        "cache_savings_cny": 0.0,
                    }
                    _WORKER_ROLLUP_PENDING[key] = bucket
                bucket["call_count"] += 1
                bucket["duration_ms_sum"] += max(0, int(duration_ms or 0))
                if ttft_ms is not None and float(ttft_ms) >= 0:
                    bucket["ttft_ms_sum"] += int(ttft_ms)
                    bucket["ttft_count"] += 1
                if prompt_tokens and prompt_tokens > 0:
                    bucket["prompt_tokens"] += int(prompt_tokens)
                if completion_tokens and completion_tokens > 0:
                    bucket["completion_tokens"] += int(completion_tokens)
                if cached_tokens and cached_tokens > 0:
                    bucket["cached_tokens"] += int(cached_tokens)
                if cache_savings_cny and cache_savings_cny > 0:
                    bucket["cache_savings_cny"] += float(cache_savings_cny)
        if in_worker:
            return
        LLM_REQUESTS_TOTAL.labels(provider=prov, model=mod, kind=k, status=status).inc()
        LLM_DURATION_SECONDS.labels(provider=prov, model=mod).observe(max(0.0, float(duration_ms or 0) / 1000.0))
        if ttft_ms is not None and float(ttft_ms) >= 0:
            LLM_TTFT_SECONDS.labels(provider=prov, model=mod).observe(float(ttft_ms) / 1000.0)
        if prompt_tokens and prompt_tokens > 0:
            LLM_TOKENS_TOTAL.labels(provider=prov, model=mod, token_type="prompt").inc(int(prompt_tokens))
        if completion_tokens and completion_tokens > 0:
            LLM_TOKENS_TOTAL.labels(provider=prov, model=mod, token_type="completion").inc(int(completion_tokens))
        if reasoning_tokens and reasoning_tokens > 0:
            LLM_TOKENS_TOTAL.labels(provider=prov, model=mod, token_type="reasoning").inc(int(reasoning_tokens))
        if cached_tokens and cached_tokens > 0:
            LLM_TOKENS_TOTAL.labels(provider=prov, model=mod, token_type="cached").inc(int(cached_tokens))
        if cache_savings_cny and cache_savings_cny > 0:
            LLM_CACHE_SAVINGS_CNY_TOTAL.labels(provider=prov, model=mod).inc(float(cache_savings_cny))
        if not ok:
            LLM_ERRORS_TOTAL.labels(provider=prov, error_kind=(error_kind or "unknown")[:48]).inc()
    except Exception:
        pass


record_llm_metric_for_prometheus = record_llm_call


async def flush_worker_metric_rollups(session: AsyncSession) -> int:
    """Atomically UPSERT accumulated standalone-worker LLM deltas into PostgreSQL (G11)."""
    with _WORKER_ROLLUP_LOCK:
        wid = _WORKER_ROLLUP_ID
        if not wid or not _WORKER_ROLLUP_PENDING:
            return 0
        snapshot = dict(_WORKER_ROLLUP_PENDING)
        _WORKER_ROLLUP_PENDING.clear()

    from app.models.rsi import WorkerMetricRollup

    now_utc = datetime.now(timezone.utc)
    flushed = 0
    try:
        for (prov, mod, kind, status, err_k), vals in snapshot.items():
            metric_key = f"{prov}|{mod}|{kind}|{status}|{err_k}"[:255]
            stmt = pg_insert(WorkerMetricRollup).values(
                worker_id=wid,
                metric_key=metric_key,
                provider=prov,
                model=mod,
                kind=kind,
                status=status,
                error_kind=err_k or None,
                call_count=vals["call_count"],
                duration_ms_sum=vals["duration_ms_sum"],
                ttft_ms_sum=vals["ttft_ms_sum"],
                ttft_count=vals["ttft_count"],
                prompt_tokens=vals["prompt_tokens"],
                completion_tokens=vals["completion_tokens"],
                cached_tokens=vals["cached_tokens"],
                cache_savings_cny=vals["cache_savings_cny"],
                updated_at=now_utc,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["worker_id", "metric_key"],
                set_={
                    "call_count": WorkerMetricRollup.call_count + stmt.excluded.call_count,
                    "duration_ms_sum": WorkerMetricRollup.duration_ms_sum + stmt.excluded.duration_ms_sum,
                    "ttft_ms_sum": WorkerMetricRollup.ttft_ms_sum + stmt.excluded.ttft_ms_sum,
                    "ttft_count": WorkerMetricRollup.ttft_count + stmt.excluded.ttft_count,
                    "prompt_tokens": WorkerMetricRollup.prompt_tokens + stmt.excluded.prompt_tokens,
                    "completion_tokens": WorkerMetricRollup.completion_tokens + stmt.excluded.completion_tokens,
                    "cached_tokens": WorkerMetricRollup.cached_tokens + stmt.excluded.cached_tokens,
                    "cache_savings_cny": WorkerMetricRollup.cache_savings_cny + stmt.excluded.cache_savings_cny,
                    "updated_at": now_utc,
                },
            )
            await session.execute(stmt)
            flushed += 1
        await session.commit()
        return flushed
    except Exception:
        # Restore pending deltas on failure so no counts are silently dropped.
        with _WORKER_ROLLUP_LOCK:
            for k, vals in snapshot.items():
                cur = _WORKER_ROLLUP_PENDING.get(k)
                if cur is None:
                    _WORKER_ROLLUP_PENDING[k] = dict(vals)
                else:
                    for fk, fv in vals.items():
                        cur[fk] += fv
        from app.platform.runtime.failure_signals import FailureCode, record_failure

        record_failure(FailureCode.WORKER_METRICS_FLUSH)
        return 0


async def refresh_worker_llm_metrics(session: AsyncSession) -> None:
    """Aggregate standalone worker LLM metrics from PostgreSQL into Prometheus gauges (G11)."""
    try:
        from app.models.rsi import WorkerMetricRollup

        async with session.begin_nested():
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            rows = (
                await session.execute(
                    select(
                        WorkerMetricRollup.provider,
                        WorkerMetricRollup.model,
                        WorkerMetricRollup.kind,
                        WorkerMetricRollup.status,
                        WorkerMetricRollup.error_kind,
                        func.sum(WorkerMetricRollup.call_count),
                        func.sum(WorkerMetricRollup.duration_ms_sum),
                        func.sum(WorkerMetricRollup.ttft_ms_sum),
                        func.sum(WorkerMetricRollup.ttft_count),
                        func.sum(WorkerMetricRollup.prompt_tokens),
                        func.sum(WorkerMetricRollup.completion_tokens),
                        func.sum(WorkerMetricRollup.cached_tokens),
                        func.sum(WorkerMetricRollup.cache_savings_cny),
                    ).group_by(
                        WorkerMetricRollup.provider,
                        WorkerMetricRollup.model,
                        WorkerMetricRollup.kind,
                        WorkerMetricRollup.status,
                        WorkerMetricRollup.error_kind,
                    )
                )
            ).all()
    except Exception as exc:
        logger.debug("worker_metric_rollups scrape skipped (%s)", type(exc).__name__)
        return

    req_totals: dict[tuple[str, str, str, str], float] = {}
    dur_totals: dict[tuple[str, str], float] = {}
    ttft_sum_totals: dict[tuple[str, str], float] = {}
    ttft_cnt_totals: dict[tuple[str, str], float] = {}
    tok_totals: dict[tuple[str, str, str], float] = {}
    save_totals: dict[tuple[str, str], float] = {}
    err_totals: dict[tuple[str, str], float] = {}
    for (
        prov,
        mod,
        kind,
        status,
        err_k,
        calls,
        dur_ms,
        ttft_ms,
        ttft_cnt,
        p_tok,
        c_tok,
        cache_tok,
        savings,
    ) in rows:
        p = str(prov or "unknown")[:48]
        m = str(mod or "unknown")[:80]
        k = str(kind or "llm")[:48]
        st = str(status or "ok")[:16]
        req_totals[(p, m, k, st)] = req_totals.get((p, m, k, st), 0.0) + float(calls or 0)
        if dur_ms:
            dur_totals[(p, m)] = dur_totals.get((p, m), 0.0) + float(dur_ms)
        if ttft_ms:
            ttft_sum_totals[(p, m)] = ttft_sum_totals.get((p, m), 0.0) + float(ttft_ms)
        if ttft_cnt:
            ttft_cnt_totals[(p, m)] = ttft_cnt_totals.get((p, m), 0.0) + float(ttft_cnt)
        if p_tok:
            tok_totals[(p, m, "prompt")] = tok_totals.get((p, m, "prompt"), 0.0) + float(p_tok)
        if c_tok:
            tok_totals[(p, m, "completion")] = tok_totals.get((p, m, "completion"), 0.0) + float(c_tok)
        if cache_tok:
            tok_totals[(p, m, "cached")] = tok_totals.get((p, m, "cached"), 0.0) + float(cache_tok)
        if savings:
            save_totals[(p, m)] = save_totals.get((p, m), 0.0) + float(savings)
        if st != "ok":
            ek = str(err_k or "unknown")[:48]
            err_totals[(p, ek)] = err_totals.get((p, ek), 0.0) + float(calls or 0)

    WORKER_LLM_REQUESTS_TOTAL.clear()
    WORKER_LLM_DURATION_MS_SUM.clear()
    WORKER_LLM_TTFT_MS_SUM.clear()
    WORKER_LLM_TTFT_COUNT.clear()
    WORKER_LLM_TOKENS_TOTAL.clear()
    WORKER_LLM_CACHE_SAVINGS_CNY_TOTAL.clear()
    WORKER_LLM_ERRORS_TOTAL.clear()
    for (p, m, k, st), val in req_totals.items():
        WORKER_LLM_REQUESTS_TOTAL.labels(provider=p, model=m, kind=k, status=st).set(val)
    for (p, m), val in dur_totals.items():
        WORKER_LLM_DURATION_MS_SUM.labels(provider=p, model=m).set(val)
    for (p, m), val in ttft_sum_totals.items():
        WORKER_LLM_TTFT_MS_SUM.labels(provider=p, model=m).set(val)
    for (p, m), val in ttft_cnt_totals.items():
        WORKER_LLM_TTFT_COUNT.labels(provider=p, model=m).set(val)
    for (p, m, tt), val in tok_totals.items():
        WORKER_LLM_TOKENS_TOTAL.labels(provider=p, model=m, token_type=tt).set(val)
    for (p, m), val in save_totals.items():
        WORKER_LLM_CACHE_SAVINGS_CNY_TOTAL.labels(provider=p, model=m).set(val)
    for (p, ek), val in err_totals.items():
        WORKER_LLM_ERRORS_TOTAL.labels(provider=p, error_kind=ek).set(val)


_QUEUE_STATUSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("assessment_scoring", ("QUEUED", "RUNNING", "RETRY_WAIT", "FAILED")),
    ("project_analysis", ("QUEUED", "RUNNING", "RETRY_WAIT", "FAILED")),
    ("podcast_episodes", ("generating", "draft", "synthesizing", "script_failed", "audio_failed")),
)


_QUEUE_STATUS_MAP: dict[str, tuple[str, ...]] = dict(_QUEUE_STATUSES)


async def refresh_queue_metrics(session: AsyncSession) -> None:
    """Query bounded queue depth and oldest pending age directly from PostgreSQL."""
    # Stage results locally before publishing synchronously so concurrent scrapes never see torn resets.
    depths: dict[str, dict[str, float]] = {
        q_name: {st: 0.0 for st in statuses} for q_name, statuses in _QUEUE_STATUSES
    }
    ages: dict[str, float] = {q_name: 0.0 for q_name, _ in _QUEUE_STATUSES}

    try:
        from app.models.assessment import ScoringStep

        allowed = _QUEUE_STATUS_MAP["assessment_scoring"]
        async with session.begin_nested():
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            rows = (
                await session.execute(
                    select(ScoringStep.status, func.count())
                    .where(ScoringStep.status.in_(allowed))
                    .group_by(ScoringStep.status)
                )
            ).all()
            for st, cnt in rows:
                depths["assessment_scoring"][str(st)] = float(cnt)
            oldest_age = await session.scalar(
                select(func.extract("epoch", func.now() - func.min(ScoringStep.created_at))).where(
                    ScoringStep.status.in_(("QUEUED", "RUNNING", "RETRY_WAIT"))
                )
            )
            ages["assessment_scoring"] = max(0.0, float(oldest_age)) if oldest_age is not None else 0.0
    except Exception as exc:
        logger.debug("assessment_scoring queue scrape skipped (%s)", type(exc).__name__)

    try:
        from app.models.project_analysis import AnalysisStep

        allowed = _QUEUE_STATUS_MAP["project_analysis"]
        async with session.begin_nested():
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            rows = (
                await session.execute(
                    select(AnalysisStep.status, func.count())
                    .where(AnalysisStep.status.in_(allowed))
                    .group_by(AnalysisStep.status)
                )
            ).all()
            for st, cnt in rows:
                depths["project_analysis"][str(st)] = float(cnt)
            oldest_age = await session.scalar(
                select(func.extract("epoch", func.now() - func.min(AnalysisStep.updated_at))).where(
                    AnalysisStep.status.in_(("QUEUED", "RUNNING", "RETRY_WAIT"))
                )
            )
            ages["project_analysis"] = max(0.0, float(oldest_age)) if oldest_age is not None else 0.0
    except Exception as exc:
        logger.debug("project_analysis queue scrape skipped (%s)", type(exc).__name__)

    try:
        from app.models.podcast import PodcastEpisode

        allowed = _QUEUE_STATUS_MAP["podcast_episodes"]
        async with session.begin_nested():
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            rows = (
                await session.execute(
                    select(PodcastEpisode.status, func.count())
                    .where(PodcastEpisode.status.in_(allowed))
                    .group_by(PodcastEpisode.status)
                )
            ).all()
            for st, cnt in rows:
                depths["podcast_episodes"][str(st)] = float(cnt)
            oldest_lease = await session.scalar(
                select(func.extract("epoch", func.now() - func.min(PodcastEpisode.lease_until))).where(
                    PodcastEpisode.status.in_(("generating", "synthesizing")),
                    PodcastEpisode.lease_until.is_not(None),
                )
            )
            ages["podcast_episodes"] = max(0.0, float(oldest_lease)) if oldest_lease is not None else 0.0
    except Exception as exc:
        logger.debug("podcast_episodes queue scrape skipped (%s)", type(exc).__name__)

    for q_name, statuses in _QUEUE_STATUSES:
        WORKER_QUEUE_OLDEST_AGE_SECONDS.labels(queue=q_name).set(ages[q_name])
        for st in statuses:
            WORKER_QUEUE_DEPTH.labels(queue=q_name, status=st).set(depths[q_name][st])


async def render_prometheus_metrics(session: AsyncSession | None = None) -> tuple[bytes, str]:
    from app.ai.telemetry.prometheus_extra import refresh_extra_prometheus_metrics

    if session is not None:
        await refresh_queue_metrics(session)
        await refresh_worker_llm_metrics(session)
    await refresh_extra_prometheus_metrics(
        session,
        registry=PROMETHEUS_REGISTRY,
        queue_depth_gauge=WORKER_QUEUE_DEPTH,
        queue_age_gauge=WORKER_QUEUE_OLDEST_AGE_SECONDS,
    )
    return generate_latest(PROMETHEUS_REGISTRY), CONTENT_TYPE_LATEST
