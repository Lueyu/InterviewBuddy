"""Zero-dependency in-process runtime probes for 2C2G stability, concurrency, memory, RAG & security.

All counters live in the `platform` layer so `platform`, `ai`, `domains`, and `api` can record
without violating the 4-layer acyclic DAG (`test_architecture_boundaries.py`).
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import sys
import threading
import time
import weakref
from collections import deque
from typing import Any

_LOCK = threading.Lock()

_CONCURRENCY_EVENTS: dict[str, int] = {
    "study_capacity_429": 0,
    "rate_limit_read_429": 0,
    "rate_limit_write_429": 0,
    "rate_limit_llm_429": 0,
}
_PEAK_ACTIVE_STUDY_TURNS: int = 0

_SECURITY_EVENTS: dict[str, int] = {
    "secret_redacted": 0,
    "outbound_blocked": 0,
    "budget_blocked": 0,
}

_MEMORY_EVENTS: dict[str, int] = {
    "nli_degraded_no_supersede": 0,
    "nli_lexical_fallback": 0,
    "epoch_llm_fail_open": 0,
}

_RAG_RERANK_MODES: dict[str, int] = {
    "cross_encoder": 0,
    "degraded_bm25": 0,
    "degraded_rrf": 0,
    "refused": 0,
    "skipped": 0,
}

_MCP_BREAKERS: weakref.WeakValueDictionary[str, Any] = weakref.WeakValueDictionary()
_MCP_BREAKER_SEQ: int = 0

_LOOP_LAG_SAMPLES_MS: deque[float] = deque(maxlen=120)
_BOOT_MONOTONIC = time.monotonic()


def record_concurrency_event(kind: str, delta: int = 1) -> None:
    if not kind or delta <= 0:
        return
    with _LOCK:
        _CONCURRENCY_EVENTS[kind] = _CONCURRENCY_EVENTS.get(kind, 0) + int(delta)


def record_study_active_peak(active_count: int) -> None:
    global _PEAK_ACTIVE_STUDY_TURNS
    val = max(0, int(active_count))
    with _LOCK:
        if val > _PEAK_ACTIVE_STUDY_TURNS:
            _PEAK_ACTIVE_STUDY_TURNS = val


def record_security_event(kind: str, delta: int = 1) -> None:
    if not kind or delta <= 0:
        return
    with _LOCK:
        _SECURITY_EVENTS[kind] = _SECURITY_EVENTS.get(kind, 0) + int(delta)


def record_memory_event(kind: str, delta: int = 1) -> None:
    if not kind or delta <= 0:
        return
    with _LOCK:
        _MEMORY_EVENTS[kind] = _MEMORY_EVENTS.get(kind, 0) + int(delta)


def record_rag_rerank_mode(mode: str, delta: int = 1) -> None:
    if not mode or delta <= 0:
        return
    with _LOCK:
        _RAG_RERANK_MODES[mode] = _RAG_RERANK_MODES.get(mode, 0) + int(delta)


def register_mcp_breaker(name: str, breaker: Any) -> str:
    """Keep a weak reference to a live `McpCircuitBreaker` with a collision-free monotonic key."""
    global _MCP_BREAKER_SEQ
    if not name or breaker is None:
        return ""
    with _LOCK:
        _MCP_BREAKER_SEQ += 1
        key = f"{name[:48]}:{_MCP_BREAKER_SEQ}"
        _MCP_BREAKERS[key] = breaker
        return key


def record_event_loop_lag_ms(lag_ms: float) -> None:
    val = max(0.0, round(float(lag_ms), 2))
    with _LOCK:
        _LOOP_LAG_SAMPLES_MS.append(val)


def read_process_rss_mb() -> float | None:
    """Read current process resident set size (MB) using stdlib only (Windows / Linux / macOS)."""
    try:
        if sys.platform == "win32":
            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_uint32),
                    ("PageFaultCount", ctypes.c_uint32),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            get_proc = ctypes.windll.kernel32.GetCurrentProcess
            get_proc.restype = ctypes.c_void_p
            get_mem = ctypes.windll.psapi.GetProcessMemoryInfo
            get_mem.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
            get_mem.restype = ctypes.c_int
            handle = get_proc()
            ok = get_mem(handle, ctypes.byref(counters), counters.cb)
            if ok:
                return round(counters.WorkingSetSize / (1024.0 * 1024.0), 1)
            return None

        if os.path.exists("/proc/self/status"):
            with open("/proc/self/status", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            return round(float(parts[1]) / 1024.0, 1)

        import resource  # POSIX fallback (macOS returns bytes, Linux returns KiB)

        rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
        return round(rss / divisor, 1)
    except Exception:
        return None


def _percentile_float(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return round(ordered[idx], 2)


def get_event_loop_lag_snapshot() -> dict[str, Any]:
    with _LOCK:
        samples = list(_LOOP_LAG_SAMPLES_MS)
    return {
        "samples": len(samples),
        "p50_ms": _percentile_float(samples, 0.50),
        "p95_ms": _percentile_float(samples, 0.95),
        "max_ms": round(max(samples), 2) if samples else None,
    }


def get_mcp_breakers_snapshot() -> list[dict[str, Any]]:
    with _LOCK:
        items = list(_MCP_BREAKERS.items())
    out: list[dict[str, Any]] = []
    for name, brk in items:
        snap_fn = getattr(brk, "snapshot", None)
        if callable(snap_fn):
            try:
                snap = dict(snap_fn())
                snap["name"] = name
                out.append(snap)
            except Exception:
                continue
    out.sort(key=lambda item: (0 if item.get("state") == "OPEN" else 1 if item.get("state") == "HALF_OPEN" else 2, item["name"]))
    return out


async def run_event_loop_lag_sampler(interval_seconds: float = 2.0) -> None:
    """Measure asyncio event-loop scheduling delay periodically until cancelled."""
    interval = max(0.5, float(interval_seconds))
    loop = asyncio.get_running_loop()
    while True:
        started = loop.time()
        await asyncio.sleep(interval)
        lag_ms = max(0.0, (loop.time() - started - interval) * 1000.0)
        record_event_loop_lag_ms(lag_ms)


def runtime_probes_snapshot() -> dict[str, Any]:
    """Return a JSON-safe snapshot of all in-process runtime probes since worker boot."""
    with _LOCK:
        conc = dict(_CONCURRENCY_EVENTS)
        peak = _PEAK_ACTIVE_STUDY_TURNS
        sec = dict(_SECURITY_EVENTS)
        mem = dict(_MEMORY_EVENTS)
        rag = dict(_RAG_RERANK_MODES)
    return {
        "uptime_seconds": int(max(0.0, time.monotonic() - _BOOT_MONOTONIC)),
        "process_rss_mb": read_process_rss_mb(),
        "event_loop_lag": get_event_loop_lag_snapshot(),
        "peak_active_study_turns": peak,
        "concurrency": conc,
        "security": sec,
        "memory": mem,
        "rag_rerank": rag,
        "mcp_breakers": get_mcp_breakers_snapshot(),
    }


def reset_runtime_probes_for_test() -> None:
    """Clear in-process counters and lag samples for deterministic test isolation."""
    global _PEAK_ACTIVE_STUDY_TURNS
    with _LOCK:
        for k in list(_CONCURRENCY_EVENTS):
            _CONCURRENCY_EVENTS[k] = 0
        _PEAK_ACTIVE_STUDY_TURNS = 0
        for k in list(_SECURITY_EVENTS):
            _SECURITY_EVENTS[k] = 0
        for k in list(_MEMORY_EVENTS):
            _MEMORY_EVENTS[k] = 0
        for k in list(_RAG_RERANK_MODES):
            _RAG_RERANK_MODES[k] = 0
        _LOOP_LAG_SAMPLES_MS.clear()
        _MCP_BREAKERS.clear()


__all__ = [
    "get_event_loop_lag_snapshot",
    "get_mcp_breakers_snapshot",
    "read_process_rss_mb",
    "record_concurrency_event",
    "record_event_loop_lag_ms",
    "record_memory_event",
    "record_rag_rerank_mode",
    "record_security_event",
    "record_study_active_peak",
    "register_mcp_breaker",
    "reset_runtime_probes_for_test",
    "run_event_loop_lag_sampler",
    "runtime_probes_snapshot",
]
