"""Signal-Uncertainty-Gated Multi-Hop Memory Query Decomposition & Fusion (Slice 2C).

Design principles (`evaluating-arch-tradeoffs` + `AGENTS.md`):
- Zero-regex gating: triggers ONLY when single-query Cross-Encoder top-1 confidence falls below
  `MEMORY_MULTIHOP_UNCERTAINTY_CEILING` (0.20, calibrated on isolated 120-query DEV). Normal
  confident single-hop queries pay 0ms extra latency and ¥0 extra LLM cost.
- Tenant-isolated & billing-scoped: follows `query_rewriter.py` workspace LLM resolution so
  multi-hop planning never bypasses workspace `llm_sharing` or `spend_fuse_tripped`.
- Fail-open to 0ms baseline: when no LLM credential is configured, timeout elapses (3.5s), or
  query is judged single-hop (`is_multihop=false`), returns the exact single-query ranking untouched.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.ai.memory.long_term.ranking import _IDENTITY_ANCHOR_TYPES, rank_memories_hybrid
from app.ai.memory.recall_gate import MEMORY_MULTIHOP_UNCERTAINTY_CEILING
from app.models import MemoryItem

MULTIHOP_DECOMPOSE_SYSTEM = (
    "You are a fast multi-hop memory search query planner.\n"
    "Given a user question, decide if answering it requires retrieving facts from MULTIPLE distinct events, entities, or time points.\n"
    "Return STRICT JSON ONLY: {\"is_multihop\": true|false, \"sub_queries\": [\"...\", \"...\"]}.\n"
    "Rules:\n"
    "- If single-hop (one event, fact, or preference): return {\"is_multihop\": false, \"sub_queries\": []}.\n"
    "- If multi-hop / multi-session / comparison / counting across sessions / temporal ordering of two or more events: "
    "return {\"is_multihop\": true, \"sub_queries\": [2 to 3 concise, self-contained atomic retrieval queries, each focusing on ONE entity, event, or aspect]}.\n"
    "- Keep sub_queries in the same language as the user question. Do NOT invent facts not in the question."
)


class _StructuredMultihopPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_multihop: bool = False
    sub_queries: list[str] = Field(default_factory=list, max_length=4)


def _normalize_sub_queries(raw: Sequence[str] | None, original_query: str, *, max_queries: int = 3) -> list[str]:
    orig_low = (original_query or "").strip().casefold()
    out: list[str] = []
    seen: set[str] = set()
    for item in raw or ():
        clean = str(item or "").strip()
        low = clean.casefold()
        if len(clean) < 3 or low in seen or low == orig_low:
            continue
        seen.add(low)
        out.append(clean[:220])
        if len(out) >= max_queries:
            break
    return out


async def decompose_multihop_query(
    query: str,
    *,
    workspace_id: int | None = None,
    is_owner: bool | None = None,
    billing_scope: Any = None,
    session: Any = None,
    timeout_seconds: float = 3.5,
) -> tuple[list[str], str | None]:
    """Call workspace-scoped fast LLM to decompose a low-confidence query into 2-3 atomic sub-queries.

    Returns `(sub_queries, degraded_reason)`. Empty `sub_queries` with `degraded_reason=None` means
    the planner cleanly determined the query is single-hop.
    """
    clean_q = (query or "").strip()
    if len(clean_q) < 8:
        return [], None
    try:
        from app.ai.llm.adapter import (
            AgentAdapter,
            get_llm_config,
            get_workspace_llm_config,
            prompt_messages,
        )
        from app.ai.llm.billing import BillingScope
        from app.ai.llm.workspace_resolver import resolve_workspace_owner_context
        from app.config import get_settings

        db_session = session if hasattr(session, "execute") else None
        eff_ws_id = workspace_id if workspace_id is not None else getattr(billing_scope, "workspace_id", None)
        eff_scope = billing_scope
        settings = get_settings()
        if eff_ws_id is not None:
            eff_account_id: int | None = None
            if is_owner is None:
                eff_is_owner, eff_account_id = await resolve_workspace_owner_context(
                    db_session,
                    eff_ws_id,
                    default_slug=getattr(settings, "default_workspace_slug", "personal"),
                )
            else:
                eff_is_owner = bool(is_owner)
            cfg = await get_workspace_llm_config(
                eff_ws_id, is_owner=eff_is_owner, session=db_session, slot="fast"
            )
            if eff_scope is None:
                eff_scope = BillingScope(eff_ws_id, "memory:multihop_decompose", account_id=eff_account_id)
        else:
            cfg = await get_llm_config()

        if not (cfg.get("provider") and cfg.get("api_key") and cfg.get("base_url")):
            return [], "no_llm_config"

        plan_cfg = {**cfg, "output_limit": 180}
        if getattr(settings, "study_flash_model", None) and cfg.get("source") in ("owner_default", "shared", None):
            plan_cfg["model"] = settings.study_flash_model
        plan_cfg["thinking"] = "disabled"

        out = await asyncio.wait_for(
            AgentAdapter().complete_structured(
                prompt_messages(MULTIHOP_DECOMPOSE_SYSTEM, clean_q),
                _StructuredMultihopPlan,
                cfg=plan_cfg,
                repair_shots=0,
                timeout=max(1.0, float(timeout_seconds) - 0.3),
                total_timeout=float(timeout_seconds),
                billing_scope=eff_scope,
                session=db_session,
            ),
            timeout=float(timeout_seconds) + 0.3,
        )
        if not out.ok or out.parsed is None:
            return [], f"planner_failed:{out.error_code or 'unknown'}"
        if not out.parsed.is_multihop:
            return [], None
        subs = _normalize_sub_queries(out.parsed.sub_queries, clean_q, max_queries=3)
        return (subs if len(subs) >= 2 else []), None
    except asyncio.TimeoutError:
        return [], "planner_timeout"
    except Exception as exc:
        return [], f"planner_error:{type(exc).__name__}"


def _detach_memory_snapshot(row: Any) -> Any:
    """Create a thread-safe detached snapshot so parallel worker threads never mutate shared ORM rows."""
    return SimpleNamespace(
        id=getattr(row, "id", None),
        workspace_id=getattr(row, "workspace_id", None),
        mtype=getattr(row, "mtype", None),
        content=str(getattr(row, "content", "") or ""),
        source=getattr(row, "source", None),
        tier=getattr(row, "tier", MemoryItem.TIER_LONG_TERM),
        importance=getattr(row, "importance", None),
        extract_confidence=getattr(row, "extract_confidence", None),
        confirmed_at=getattr(row, "confirmed_at", None),
        created_at=getattr(row, "created_at", None),
        updated_at=getattr(row, "updated_at", None),
        embedding_model=str(getattr(row, "embedding_model", "") or ""),
        embedding_json=list(row.embedding_json) if isinstance(getattr(row, "embedding_json", None), list) else None,
        meta=dict(row.meta) if isinstance(getattr(row, "meta", None), dict) else {},
        source_ref=getattr(row, "source_ref", None),
    )


def _top_non_anchor_score(ranked: Sequence[tuple[MemoryItem, float]]) -> float:
    for row, score in ranked:
        if getattr(row, "mtype", None) not in _IDENTITY_ANCHOR_TYPES:
            return float(score)
    return float(ranked[0][1]) if ranked else 0.0


async def rank_memories_with_multihop(
    rows: Sequence[MemoryItem],
    query: str = "",
    *,
    now: datetime | None = None,
    enable_decompose: bool = False,
    uncertainty_ceiling: float = MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
    sub_query_damping: float = 0.92,
    workspace_id: int | None = None,
    is_owner: bool | None = None,
    billing_scope: Any = None,
    session: Any = None,
    ranker_fn: Callable[[Sequence[MemoryItem], str], list[tuple[MemoryItem, float]]] | None = None,
    decomposer_fn: Callable[[str], Awaitable[tuple[list[str], str | None]]] | None = None,
    fetch_subquery_rows_fn: Callable[[str], Awaitable[Sequence[MemoryItem]]] | None = None,
) -> tuple[list[tuple[MemoryItem, float]], dict[str, Any]]:
    """Rank memories with zero-regex Signal-Uncertainty-Gated multi-hop sub-query fusion."""
    meta: dict[str, Any] = {
        "triggered": False,
        "uncertainty_ceiling": float(uncertainty_ceiling),
        "sub_queries": [],
        "promoted_count": 0,
        "degraded_reason": None,
    }
    if not rows:
        return [], meta

    clean_q = (query or "").strip()
    rank_call = ranker_fn or (lambda r, q: rank_memories_hybrid(r, q, now=now))
    base_ranked = await asyncio.to_thread(rank_call, rows, clean_q)
    if not enable_decompose or not clean_q or len(rows) <= 1 or not base_ranked:
        return base_ranked, meta

    top1_score = _top_non_anchor_score(base_ranked)
    meta["initial_top1_score"] = round(top1_score, 4)
    if top1_score >= float(uncertainty_ceiling):
        return base_ranked, meta

    meta["triggered"] = True
    if decomposer_fn is not None:
        sub_queries, degraded_reason = await decomposer_fn(clean_q)
    else:
        sub_queries, degraded_reason = await decompose_multihop_query(
            clean_q,
            workspace_id=workspace_id,
            is_owner=is_owner,
            billing_scope=billing_scope,
            session=session,
        )
    sub_queries = _normalize_sub_queries(sub_queries, clean_q, max_queries=3)
    meta["sub_queries"] = sub_queries
    meta["degraded_reason"] = degraded_reason
    if len(sub_queries) < 2:
        return base_ranked, meta

    # Preserve identity-based dedup keyed by `row.id` (fallback to `id(row)` for unsaved mocks).
    best_by_key: dict[Any, tuple[MemoryItem, float]] = {}
    orig_by_key: dict[Any, MemoryItem] = {}
    for row, sc in base_ranked:
        key = row.id if row.id is not None else id(row)
        best_by_key[key] = (row, float(sc))
        orig_by_key[key] = row

    promoted = 0

    # Fetch optional DB candidates sequentially so shared SQLAlchemy AsyncSessions never overlap queries,
    # then run CPU/rerank calls concurrently across sub-queries on detached snapshots (thread-safe).
    sub_candidates: list[tuple[str, list[Any], dict[Any, MemoryItem]]] = []
    for sq in sub_queries:
        if fetch_subquery_rows_fn is not None:
            try:
                cand_rows = list(await fetch_subquery_rows_fn(sq))
            except Exception:
                cand_rows = list(rows)
        else:
            cand_rows = list(rows)
        if cand_rows:
            local_map: dict[Any, MemoryItem] = {}
            snaps: list[Any] = []
            for r in cand_rows:
                key = r.id if r.id is not None else id(r)
                orig_by_key.setdefault(key, r)
                snap = _detach_memory_snapshot(r)
                local_map[snap.id if snap.id is not None else id(snap)] = orig_by_key[key]
                snaps.append(snap)
            sub_candidates.append((sq, snaps, local_map))

    sub_results = await asyncio.gather(
        *(asyncio.to_thread(rank_call, snaps, sq) for sq, snaps, _ in sub_candidates),
        return_exceptions=True,
    )
    for (_, _, local_map), res in zip(sub_candidates, sub_results):
        if isinstance(res, BaseException):
            continue
        for snap_row, raw_sc in res:
            snap_key = snap_row.id if snap_row.id is not None else id(snap_row)
            orig_row = local_map.get(snap_key, snap_row)
            key = orig_row.id if orig_row.id is not None else id(orig_row)
            damped = round(float(sub_query_damping) * float(raw_sc), 6)
            prev = best_by_key.get(key)
            if prev is None or damped > prev[1]:
                best_by_key[key] = (orig_row, damped)
                promoted += 1

    meta["promoted_count"] = promoted
    fused = sorted(best_by_key.values(), key=lambda pair: (pair[1], pair[0].id or 0), reverse=True)
    return fused, meta


__all__ = [
    "MULTIHOP_DECOMPOSE_SYSTEM",
    "decompose_multihop_query",
    "rank_memories_with_multihop",
]
