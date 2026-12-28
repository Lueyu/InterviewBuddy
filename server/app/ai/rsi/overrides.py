"""Tier 1 Zero-Business-Intrusion Parameter Override Resolver & Deterministic Bucketing (M3).

Hooks ONLY into 3 centralized entry points:
1. Prompt Registry (`resolve_prompt_override`)
2. ReAct Budget (`resolve_react_budget`)
3. Hybrid RAG Thresholds (`resolve_rag_overrides`)

Fails open to `control` on any parse/DB error so user traffic is never interrupted.
"""
from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.loop.turn_fuse import DEFAULT_MAX_SCALED_OUTER_TOKENS
from app.ai.rsi.context import (
    RsiAttribution,
    get_release_sha,
    is_rsi_attribution_bound,
    is_turn_developer_or_owner,
    update_rsi_attribution,
)
from app.models.rsi import RsiExperiment
from app.platform.runtime.failure_signals import FailureCode, record_failure

CACHE_TTL_SECONDS = 15.0


@dataclass(frozen=True)
class ActiveTier1Experiment:
    id: int
    slug: str
    target_domain: str
    status: str
    traffic_pct: int
    override_payload: dict[str, Any]


_LOCK = threading.Lock()
_CACHED_AT: float = 0.0
_CACHED_EXPERIMENTS: tuple[ActiveTier1Experiment, ...] = ()
_MAX_SESSION_PROMPT_PINS = 2048
# Pin per-(workspace_id, session_key, bundle_id) prompt override decision `(override_text | None, attr)`
# so 15s RSI experiment refreshes never mutate a live session's system prompt and bust Prefix KV-Cache.
_SESSION_PROMPT_PINS: OrderedDict[tuple[int | None, str, str], tuple[str | None, RsiAttribution | None]] = OrderedDict()


def invalidate_session_prompt_pins(session_key: str | int | None = None) -> None:
    """Clear pinned per-session prompt decisions (all sessions or one specific session_key)."""
    with _LOCK:
        if session_key is None:
            _SESSION_PROMPT_PINS.clear()
            return
        target = str(session_key).strip()
        for key in [k for k in _SESSION_PROMPT_PINS if k[1] == target]:
            _SESSION_PROMPT_PINS.pop(key, None)


def invalidate_experiment_prompt_pins(experiment_id: int) -> int:
    """Unpin active sessions bound to a rolled-back experiment without disturbing unrelated sessions."""
    removed = 0
    with _LOCK:
        for key in [
            k for k, (_txt, attr) in _SESSION_PROMPT_PINS.items()
            if attr is not None and attr.experiment_id == experiment_id
        ]:
            _SESSION_PROMPT_PINS.pop(key, None)
            removed += 1
    return removed


def invalidate_override_cache(*, clear_session_pins: bool = False) -> None:
    """Immediately drop cached Tier 1 overrides (called on experiment promotion or rollback)."""
    global _CACHED_AT, _CACHED_EXPERIMENTS
    with _LOCK:
        _CACHED_AT = 0.0
        _CACHED_EXPERIMENTS = ()
        if clear_session_pins:
            _SESSION_PROMPT_PINS.clear()


def set_cached_experiments(items: Sequence[ActiveTier1Experiment]) -> None:
    """Populate in-process cache directly (used after DB refresh or in deterministic unit tests)."""
    global _CACHED_AT, _CACHED_EXPERIMENTS
    with _LOCK:
        _CACHED_EXPERIMENTS = tuple(items)
        _CACHED_AT = time.monotonic()


def get_cached_experiments() -> tuple[ActiveTier1Experiment, ...]:
    with _LOCK:
        if _CACHED_AT <= 0.0 or (time.monotonic() - _CACHED_AT) > CACHE_TTL_SECONDS:
            return ()
        return _CACHED_EXPERIMENTS


def is_override_cache_stale() -> bool:
    with _LOCK:
        return _CACHED_AT <= 0.0 or (time.monotonic() - _CACHED_AT) > CACHE_TTL_SECONDS


async def ensure_tier1_overrides_fresh(session: AsyncSession) -> tuple[ActiveTier1Experiment, ...]:
    """Refresh Tier 1 experiment cache lazily when stale (fail-open, zero request blocking on error)."""
    if not is_override_cache_stale():
        return get_cached_experiments()
    return await refresh_active_tier1_experiments(session)


async def run_tier1_override_refresher(session_factory: Any, *, interval_seconds: float = CACHE_TTL_SECONDS) -> None:
    """Periodic background loop keeping API process Tier 1 override cache warm."""
    sleep_sec = max(5.0, float(interval_seconds))
    while True:
        try:
            async with session_factory() as session:
                await refresh_active_tier1_experiments(session)
        except asyncio.CancelledError:
            raise
        except Exception:
            record_failure(FailureCode.RSI_OVERRIDE)
        await asyncio.sleep(sleep_sec)


async def refresh_active_tier1_experiments(session: AsyncSession) -> tuple[ActiveTier1Experiment, ...]:
    """Load active Tier 1 experiments from PostgreSQL into the 15s process cache."""
    try:
        rows = (
            await session.scalars(
                select(RsiExperiment)
                .where(
                    RsiExperiment.tier == RsiExperiment.TIER_1,
                    RsiExperiment.status.in_(RsiExperiment.ACTIVE_TIER1_STATUSES),
                )
                .order_by(RsiExperiment.id.desc())
            )
        ).all()
        items = tuple(
            ActiveTier1Experiment(
                id=int(r.id),
                slug=str(r.slug),
                target_domain=str(r.target_domain),
                status=str(r.status),
                traffic_pct=max(0, min(100, int(r.traffic_pct or 0))),
                override_payload=dict(r.override_payload or {}),
            )
            for r in rows
        )
        set_cached_experiments(items)
        return items
    except Exception:
        record_failure(FailureCode.RSI_OVERRIDE)
        return get_cached_experiments()


def workspace_bucket(experiment_id: int, workspace_id: int | str) -> int:
    """Deterministic 0..99 hash bucket for stable workspace-level traffic splitting."""
    digest = hashlib.sha256(f"{experiment_id}:{workspace_id}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 100


def select_variant_for_domain(
    target_domain: str,
    *,
    workspace_id: int | None,
    is_developer_or_owner: bool = False,
    session_key: str | int | None = None,
) -> tuple[ActiveTier1Experiment | None, str]:
    """Resolve whether this turn lands in `canary` or `control` for `target_domain`.

    Supports session-level bucketing (`session_key`) in single-workspace deployments while
    staying deterministic per workspace when `session_key` is omitted.
    """
    try:
        exps = [e for e in get_cached_experiments() if e.target_domain == target_domain]
        if not exps:
            return None, "control"
        exp = exps[0]
        eff_dev = bool(is_developer_or_owner or is_turn_developer_or_owner())
        if exp.status == RsiExperiment.STATUS_DEV_ONLY:
            return (exp, "canary") if eff_dev else (exp, "control")
        if exp.status == RsiExperiment.STATUS_FULL_100 or exp.traffic_pct >= 100:
            return exp, "canary"
        bucket_subject: int | str | None = (
            f"ws:{workspace_id}:sess:{session_key}"
            if (session_key is not None and workspace_id is not None)
            else (session_key if session_key is not None else workspace_id)
        )
        if bucket_subject is None or exp.traffic_pct <= 0:
            return exp, "control"
        b = workspace_bucket(exp.id, bucket_subject)
        return (exp, "canary") if b < exp.traffic_pct else (exp, "control")
    except Exception:
        record_failure(FailureCode.RSI_OVERRIDE)
        return None, "control"


def _propagate_attribution(attr: RsiAttribution) -> RsiAttribution:
    if is_rsi_attribution_bound():
        update_rsi_attribution(attr)
    return attr


def resolve_prompt_override(
    bundle_id: str,
    default_text: str,
    *,
    workspace_id: int | None = None,
    is_developer_or_owner: bool = False,
    session_key: str | int | None = None,
) -> tuple[str, RsiAttribution | None]:
    """Central Hook 1: Resolve optional Tier 1 prompt override for `bundle_id`.

    When `session_key` is provided, pins the resolved override decision (`override_text | None`,
    `attribution`) for the lifetime of that session so periodic 15s RSI cache refreshes never
    flip a live conversation's system prompt and bust Prefix KV-Cache.
    """
    clean_sess = str(session_key).strip() if session_key is not None and str(session_key).strip() else None
    pin_key = (workspace_id, clean_sess, bundle_id) if clean_sess is not None else None
    if pin_key is not None:
        with _LOCK:
            pinned = _SESSION_PROMPT_PINS.get(pin_key)
            if pinned is not None:
                _SESSION_PROMPT_PINS.move_to_end(pin_key)
                pinned_override, pinned_attr = pinned
                if pinned_attr is not None:
                    _propagate_attribution(pinned_attr)
                return (pinned_override if pinned_override is not None else default_text), pinned_attr

    exp, variant = select_variant_for_domain(
        "prompt",
        workspace_id=workspace_id,
        is_developer_or_owner=is_developer_or_owner,
        session_key=clean_sess,
    )
    override_text: str | None = None
    attr: RsiAttribution | None = None
    if exp is not None:
        attr = _propagate_attribution(RsiAttribution(release_sha=get_release_sha(), experiment_id=exp.id, variant=variant))
        if variant == "canary":
            try:
                overrides = exp.override_payload.get("prompts")
                if isinstance(overrides, Mapping) and isinstance(overrides.get(bundle_id), str):
                    candidate = overrides[bundle_id].strip()
                    if candidate:
                        override_text = candidate
            except Exception:
                record_failure(FailureCode.RSI_OVERRIDE)

    if pin_key is not None:
        with _LOCK:
            existing = _SESSION_PROMPT_PINS.get(pin_key)
            if existing is not None:
                _SESSION_PROMPT_PINS.move_to_end(pin_key)
                override_text, attr = existing
                if attr is not None:
                    _propagate_attribution(attr)
            else:
                _SESSION_PROMPT_PINS[pin_key] = (override_text, attr)
                _SESSION_PROMPT_PINS.move_to_end(pin_key)
                while len(_SESSION_PROMPT_PINS) > _MAX_SESSION_PROMPT_PINS:
                    _SESSION_PROMPT_PINS.popitem(last=False)

    return (override_text if override_text is not None else default_text), attr


def resolve_react_budget(
    base_budget: Any,
    *,
    workspace_id: int | None = None,
    is_developer_or_owner: bool = False,
) -> tuple[Any, RsiAttribution | None]:
    """Central Hook 2: Resolve optional Tier 1 BoundedReActBudget overrides with hard safety bounds."""
    exp, variant = select_variant_for_domain(
        "react", workspace_id=workspace_id, is_developer_or_owner=is_developer_or_owner
    )
    if exp is None:
        return base_budget, None
    attr = _propagate_attribution(RsiAttribution(release_sha=get_release_sha(), experiment_id=exp.id, variant=variant))
    if variant != "canary":
        return base_budget, attr
    try:
        p = exp.override_payload
        updates: dict[str, Any] = {}
        if isinstance(p.get("max_rounds"), int) and not isinstance(p.get("max_rounds"), bool):
            updates["max_rounds"] = max(1, min(30, p["max_rounds"]))
        if isinstance(p.get("max_tool_calls"), int) and not isinstance(p.get("max_tool_calls"), bool):
            updates["max_tool_calls"] = max(1, min(64, p["max_tool_calls"]))
        if isinstance(p.get("max_total_tokens"), int) and not isinstance(p.get("max_total_tokens"), bool):
            updates["max_total_tokens"] = max(4000, min(DEFAULT_MAX_SCALED_OUTER_TOKENS, p["max_total_tokens"]))
        if isinstance(p.get("per_tool_timeout_seconds"), (int, float)) and not isinstance(p.get("per_tool_timeout_seconds"), bool):
            updates["per_tool_timeout_seconds"] = max(2.0, min(60.0, float(p["per_tool_timeout_seconds"])))
        if updates:
            return replace(base_budget, **updates), attr
    except Exception:
        record_failure(FailureCode.RSI_OVERRIDE)
    return base_budget, attr


def resolve_rag_overrides(
    base_values: Mapping[str, float | int],
    *,
    workspace_id: int | None = None,
    is_developer_or_owner: bool = False,
) -> tuple[dict[str, float | int], RsiAttribution | None]:
    """Central Hook 3: Resolve optional Tier 1 Hybrid RAG thresholds with hard safety bounds."""
    resolved = dict(base_values)
    exp, variant = select_variant_for_domain(
        "rag", workspace_id=workspace_id, is_developer_or_owner=is_developer_or_owner
    )
    if exp is None:
        return resolved, None
    attr = _propagate_attribution(RsiAttribution(release_sha=get_release_sha(), experiment_id=exp.id, variant=variant))
    if variant != "canary":
        return resolved, attr
    try:
        p = exp.override_payload
        bounds: dict[str, tuple[float, float]] = {
            "MIN_CE_ANSWERABLE_SCORE": (0.005, 0.40),
            "MIN_CE_KEEP_SCORE": (0.0005, 0.10),
            "RELATIVE_CE_KEEP_RATIO": (0.001, 0.25),
        }
        for key, (lo, hi) in bounds.items():
            val = p.get(key)
            if isinstance(val, (int, float)):
                resolved[key] = max(lo, min(hi, float(val)))
    except Exception:
        record_failure(FailureCode.RSI_OVERRIDE)
    return resolved, attr
