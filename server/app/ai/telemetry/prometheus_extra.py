"""Supplementary Prometheus metrics for RAG L1/L2 caches, FailureCode counts & RSI eval queue."""
from __future__ import annotations

import logging
import threading
import weakref

from prometheus_client import CollectorRegistry, Gauge
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.context_cache import get_rag_cache_stats
from app.platform.runtime.failure_signals import failure_snapshot
from app.platform.runtime.runtime_probes import runtime_probes_snapshot

logger = logging.getLogger("interviewbuddy.prometheus.extra")

_RSI_QUEUE_NAME = "rsi_eval_jobs"
_RSI_QUEUE_STATUSES: tuple[str, ...] = (
    "QUEUED",
    "RUNNING",
    "FAILED",
    "SKIPPED_FUSE",
    "SKIPPED_NO_KEY",
)

_REGISTERED_LOCK = threading.Lock()
_REGISTERED: weakref.WeakKeyDictionary[CollectorRegistry, dict[str, Gauge]] = weakref.WeakKeyDictionary()


def _ensure_extra_gauges(registry: CollectorRegistry) -> dict[str, Gauge]:
    with _REGISTERED_LOCK:
        cached = _REGISTERED.get(registry)
        if cached is not None:
            return cached
        gauges = {
            "rag_entries": Gauge(
                "interviewbuddy_rag_cache_entries",
                "Current live entry count in in-process RAG L1/L2 TTL-LRU caches",
                ["tier"],
                registry=registry,
            ),
            "rag_lookups": Gauge(
                "interviewbuddy_rag_cache_lookups_total",
                "Cumulative lookup outcomes in in-process RAG L1/L2 TTL-LRU caches",
                ["tier", "outcome"],
                registry=registry,
            ),
            "rag_hit_rate": Gauge(
                "interviewbuddy_rag_cache_hit_rate",
                "Cumulative hit rate (0.0-1.0) for in-process RAG L1/L2 TTL-LRU caches",
                ["tier"],
                registry=registry,
            ),
            "failure_signals": Gauge(
                "interviewbuddy_internal_failure_signals_total",
                "Process-local internal FailureCode counts since worker startup",
                ["code"],
                registry=registry,
            ),
            "process_rss_mb": Gauge(
                "interviewbuddy_process_rss_mb",
                "Current API process resident set size in megabytes",
                registry=registry,
            ),
            "event_loop_lag_p95_ms": Gauge(
                "interviewbuddy_event_loop_lag_p95_ms",
                "Recent P95 asyncio event loop scheduling lag in milliseconds",
                registry=registry,
            ),
            "study_peak_active_turns": Gauge(
                "interviewbuddy_study_peak_active_turns",
                "High-water mark of concurrent active study_chat turns since worker boot",
                registry=registry,
            ),
            "runtime_probe_events": Gauge(
                "interviewbuddy_runtime_probe_events_total",
                "Monotonic in-process stability, concurrency, memory, RAG rerank, and security event counters",
                ["group", "kind"],
                registry=registry,
            ),
        }
        _REGISTERED[registry] = gauges
        return gauges


def refresh_in_memory_extra_metrics(registry: CollectorRegistry) -> None:
    """Sync in-process RAG L1/L2 cache counters and FailureCode snapshot into Prometheus gauges."""
    gauges = _ensure_extra_gauges(registry)
    try:
        cache_stats = get_rag_cache_stats()
        for tier, st in cache_stats.items():
            hits = max(0, int(st.get("hits") or 0))
            misses = max(0, int(st.get("misses") or 0))
            size = max(0, int(st.get("size") or 0))
            total = hits + misses
            gauges["rag_entries"].labels(tier=tier).set(float(size))
            gauges["rag_lookups"].labels(tier=tier, outcome="hit").set(float(hits))
            gauges["rag_lookups"].labels(tier=tier, outcome="miss").set(float(misses))
            gauges["rag_hit_rate"].labels(tier=tier).set(round(hits / total, 4) if total > 0 else 0.0)
    except Exception as exc:
        logger.debug("rag cache prometheus scrape skipped (%s)", type(exc).__name__)

    try:
        snap = failure_snapshot()
        counts = snap.get("counts") if isinstance(snap, dict) else {}
        if isinstance(counts, dict):
            for code, cnt in counts.items():
                gauges["failure_signals"].labels(code=str(code)[:64]).set(float(max(0, int(cnt or 0))))
    except Exception as exc:
        logger.debug("failure_signals prometheus scrape skipped (%s)", type(exc).__name__)

    try:
        probes = runtime_probes_snapshot()
        rss = probes.get("process_rss_mb")
        if isinstance(rss, (int, float)):
            gauges["process_rss_mb"].set(float(rss))
        lag_p95 = (probes.get("event_loop_lag") or {}).get("p95_ms")
        if isinstance(lag_p95, (int, float)):
            gauges["event_loop_lag_p95_ms"].set(float(lag_p95))
        peak_turns = probes.get("peak_active_study_turns")
        if isinstance(peak_turns, (int, float)):
            gauges["study_peak_active_turns"].set(float(max(0, peak_turns)))
        for grp in ("concurrency", "security", "memory", "rag_rerank"):
            bucket = probes.get(grp)
            if isinstance(bucket, dict):
                for kind, cnt in bucket.items():
                    if isinstance(cnt, (int, float)):
                        gauges["runtime_probe_events"].labels(group=grp, kind=str(kind)[:48]).set(float(max(0, cnt)))
    except Exception as exc:
        logger.debug("runtime_probes prometheus scrape skipped (%s)", type(exc).__name__)


async def refresh_rsi_queue_metrics(
    session: AsyncSession,
    *,
    queue_depth_gauge: Gauge,
    queue_age_gauge: Gauge,
) -> None:
    """Publish bounded `rsi_eval_jobs` active/failed queue depth & oldest pending age."""
    depths: dict[str, float] = {st: 0.0 for st in _RSI_QUEUE_STATUSES}
    oldest_age = 0.0
    try:
        from app.models.rsi import RsiEvalJob

        async with session.begin_nested():
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            rows = (
                await session.execute(
                    select(RsiEvalJob.status, func.count())
                    .where(
                        RsiEvalJob.is_eval.is_(False),
                        RsiEvalJob.status.in_(_RSI_QUEUE_STATUSES),
                    )
                    .group_by(RsiEvalJob.status)
                )
            ).all()
            for st, cnt in rows:
                if str(st) in depths:
                    depths[str(st)] = float(cnt)
            raw_age = await session.scalar(
                select(func.extract("epoch", func.now() - func.min(RsiEvalJob.created_at))).where(
                    RsiEvalJob.is_eval.is_(False),
                    RsiEvalJob.status.in_(("QUEUED", "RUNNING")),
                )
            )
            oldest_age = max(0.0, float(raw_age)) if raw_age is not None else 0.0
    except Exception as exc:
        logger.debug("rsi_eval_jobs queue scrape skipped (%s)", type(exc).__name__)

    queue_age_gauge.labels(queue=_RSI_QUEUE_NAME).set(oldest_age)
    for st in _RSI_QUEUE_STATUSES:
        queue_depth_gauge.labels(queue=_RSI_QUEUE_NAME, status=st).set(depths[st])


async def refresh_extra_prometheus_metrics(
    session: AsyncSession | None,
    *,
    registry: CollectorRegistry,
    queue_depth_gauge: Gauge,
    queue_age_gauge: Gauge,
) -> None:
    """Refresh all supplementary Prometheus gauges (in-process + `rsi_eval_jobs` queue)."""
    refresh_in_memory_extra_metrics(registry)
    if session is not None:
        await refresh_rsi_queue_metrics(
            session,
            queue_depth_gauge=queue_depth_gauge,
            queue_age_gauge=queue_age_gauge,
        )


__all__ = [
    "refresh_extra_prometheus_metrics",
    "refresh_in_memory_extra_metrics",
    "refresh_rsi_queue_metrics",
]
