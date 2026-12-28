"""DEV-Calibrated Neural Relevance × Durability Time-Decay Memory Ranking (Slice 2B).

Pruned by isolated DEV grid ablation (`docs/benchmarks/slice2-memory-dev-20261219.json`):
- Removed 14-entry `_TYPE_IMPORTANCE` magic table, `tier_boost`/`user_boost`/`conf_factor` stack,
  discontinuous `+0.26` offset / `rel_gate` jumps, and multi-item `_PROJECT_QUERY_RE` score floor hack.
- Replaced hardcoded `_BGE_ISOTROPIC_FLOOR = 0.36` with model-aware floor (`0.36` only for legacy
  anisotropic `bge-*` embedders, `0.0` for `Qwen3-Embedding-4B` and isotropic models).
- Collapsed 14-entry `_DECAY_PROFILE` into 3 durability tiers (Anchor / Durable / Tactical).
- Retained `sqrt(ce_prob)` cross-encoder calibration (+4.7% Recall@5 on DEV) with weights
  `0.80 * sqrt(ce) + 0.15 * cal_dense + 0.05 * tok_cov`, falling back cleanly when reranker or
  embedder is unavailable.
"""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.long_term.taxonomy import PROJECT_TYPES, eligible
from app.ai.memory.recall_gate import (
    MEMORY_RERANK_POOL_LIMIT,
    clean_lexical_coverage,
    extract_clean_shortlist_tokens,
    rrf_shortlist_indices,
)
from app.ai.rag.knowledge_indexer import extract_query_terms
from app.ai.rag.providers import (
    cosine_similarity,
    get_embedding_provider,
    get_rerank_provider,
)
from app.models import MemoryItem

_IDENTITY_ANCHOR_TYPES: frozenset[str] = frozenset({"Identity", "StandingRule"})
_DURABLE_MEMORY_TYPES: frozenset[str] = frozenset(
    {"CareerGoal", "Preference", "LearningPreference", "ProjectDecision"}
)

# 3-tier durability decay `(half_life_days, asymptotic_floor)` validated on DEV ablation.
_DECAY_ANCHOR: tuple[float, float] = (365.0, 0.90)
_DECAY_DURABLE: tuple[float, float] = (180.0, 0.72)
_DECAY_TACTICAL: tuple[float, float] = (45.0, 0.50)

_ANCHOR_RELEVANCE_FLOOR = 0.36
_LEGACY_BGE_ISOTROPIC_FLOOR = 0.36

_PROJECT_QUERY_RE = re.compile(
    r"项目|经历|经验|简历|深挖|拷打|架构|系统设计|源码|仓库|模块|负责|主导|"
    r"\b(?:star|project|experience|resume|architecture|repo(?:sitory)?|dossier)\b",
    re.I,
)


def _dense_isotropic_floor(model_id: str | None) -> float:
    """Apply legacy 0.36 anisotropic floor only to BGE embedders; isotropic models (Qwen3) use 0.0."""
    low = (model_id or "").strip().lower()
    return _LEGACY_BGE_ISOTROPIC_FLOOR if "bge-" in low else 0.0


def memory_importance(row: MemoryItem) -> float:
    """Pruned 2-tier durability importance (14-type magic dict & tier/user/conf multipliers removed via DEV ablation)."""
    if row.mtype in _IDENTITY_ANCHOR_TYPES or row.mtype in _DURABLE_MEMORY_TYPES:
        base = 1.12
    else:
        base = 0.90
    explicit_imp = getattr(row, "importance", None)
    if (
        isinstance(explicit_imp, (int, float))
        and not isinstance(explicit_imp, bool)
        and math.isfinite(explicit_imp)
        and explicit_imp > 0
    ):
        # Gentle ±0.03 tie-break for explicit importance without distorting neural relevance
        mod = 0.97 + 0.06 * max(0.0, min(1.0, float(explicit_imp)))
    else:
        mod = 1.0
    return round(base * mod, 6)


def memory_time_decay(row: MemoryItem, *, now: datetime | None = None) -> float:
    """3-tier exponential half-life decay (Anchor / Durable / Tactical)."""
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    anchor_ts = row.confirmed_at or row.created_at
    if anchor_ts is None:
        return 1.0
    if anchor_ts.tzinfo is None:
        anchor_ts = anchor_ts.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (ref_now - anchor_ts).total_seconds() / 86400.0)
    if row.mtype in _IDENTITY_ANCHOR_TYPES:
        half_life, floor = _DECAY_ANCHOR
    elif row.mtype in _DURABLE_MEMORY_TYPES:
        half_life, floor = _DECAY_DURABLE
    else:
        half_life, floor = _DECAY_TACTICAL
    decay = floor + (1.0 - floor) * math.pow(2.0, -age_days / half_life)
    return round(decay, 6)


def memory_relevance(
    row: MemoryItem,
    query: str,
    *,
    q_vec: Sequence[float] | None = None,
    q_tokens: Sequence[str] | None = None,
    row_vec: Sequence[float] | None = None,
    ce_prob: float | None = None,
    embed_model_id: str | None = None,
) -> float:
    clean_q = (query or "").strip()
    if not clean_q:
        if row.mtype in _IDENTITY_ANCHOR_TYPES:
            return 0.70
        if row.mtype in _DURABLE_MEMORY_TYPES:
            return 0.62
        return 0.55

    toks_q = list(q_tokens) if q_tokens is not None else extract_query_terms(clean_q)
    content = str(row.content or "")
    content_low = content.casefold()
    cal_dense = 0.0
    has_dense = False
    model_id = embed_model_id or ""
    try:
        if q_vec is not None and row_vec is not None:
            vec_q, vec_m = q_vec, row_vec
            has_dense = bool(vec_q and vec_m)
        else:
            embedder = get_embedding_provider()
            model_id = model_id or embedder.model_id
            vec_q = list(q_vec) if q_vec is not None else embedder.embed_query_sync(clean_q)
            if row_vec is not None:
                vec_m = row_vec
            elif (
                row.embedding_model == embedder.model_id
                and isinstance(row.embedding_json, list)
                and len(row.embedding_json) == embedder.dim
            ):
                vec_m = row.embedding_json
            else:
                vec_m = embedder.embed_documents_sync([content])[0]
                row.embedding_json = vec_m
                row.embedding_model = embedder.model_id
            has_dense = bool(vec_q and vec_m)
        if has_dense:
            raw_cos = cosine_similarity(vec_q, vec_m)
            dense_floor = _dense_isotropic_floor(model_id or row.embedding_model)
            cal_dense = max(0.0, (raw_cos - dense_floor) / max(1e-6, 1.0 - dense_floor))
    except Exception:
        cal_dense = 0.0
        has_dense = False

    tok_cov = 0.0
    if toks_q:
        hits = sum(1 for tok in toks_q if tok in content_low)
        tok_cov = min(1.0, hits / max(1, min(len(toks_q), 4)))

    if ce_prob is not None:
        ce_signal = math.sqrt(max(0.0, float(ce_prob)))
        raw_rel = 0.80 * ce_signal + 0.15 * cal_dense + 0.05 * tok_cov
    elif has_dense:
        raw_rel = 0.75 * cal_dense + 0.25 * tok_cov
    else:
        raw_rel = 0.60 * tok_cov

    floor = _ANCHOR_RELEVANCE_FLOOR if row.mtype in _IDENTITY_ANCHOR_TYPES else 0.0
    return round(min(1.0, max(floor, raw_rel)), 6)


def score_memory_item(
    row: MemoryItem,
    query: str = "",
    *,
    now: datetime | None = None,
    q_vec: Sequence[float] | None = None,
    q_tokens: Sequence[str] | None = None,
    row_vec: Sequence[float] | None = None,
    ce_prob: float | None = None,
    embed_model_id: str | None = None,
) -> float:
    rel = memory_relevance(
        row,
        query,
        q_vec=q_vec,
        q_tokens=q_tokens,
        row_vec=row_vec,
        ce_prob=ce_prob,
        embed_model_id=embed_model_id,
    )
    imp = memory_importance(row)
    dec = memory_time_decay(row, now=now)
    return round(rel * imp * dec, 6)


def rank_memories_hybrid(
    rows: Sequence[MemoryItem],
    query: str = "",
    *,
    now: datetime | None = None,
) -> list[tuple[MemoryItem, float]]:
    """Rank `MemoryItem`s by `Relevance × Importance × TimeDecay` (tie-breaking by `id DESC`)."""
    if not rows:
        return []
    clean_q = (query or "").strip()
    ref_now = now or datetime.now(timezone.utc)
    if not clean_q:
        scored_empty = [(row, score_memory_item(row, "", now=ref_now)) for row in rows]
        scored_empty.sort(key=lambda pair: (pair[1], pair[0].id or 0), reverse=True)
        return scored_empty

    # Single-item fast-path: 1 active memory has only 1 permutation; avoid ~0.3–1.1s reranker latency.
    if len(rows) == 1:
        only = rows[0]
        q_tokens = extract_query_terms(clean_q)
        content_low = str(only.content or "").casefold()
        tok_cov = (
            min(1.0, sum(1 for tok in q_tokens if tok in content_low) / max(1, min(len(q_tokens), 4)))
            if q_tokens
            else 0.0
        )
        floor = _ANCHOR_RELEVANCE_FLOOR if only.mtype in _IDENTITY_ANCHOR_TYPES else 0.0
        is_proj_item = only.mtype in (*PROJECT_TYPES, "ProjectDecision")
        if tok_cov > 0.0:
            rel = round(min(1.0, max(floor, 0.60 * tok_cov)), 6)
        elif only.mtype in _IDENTITY_ANCHOR_TYPES:
            rel = round(max(floor, 0.55), 6)
        elif is_proj_item and _PROJECT_QUERY_RE.search(clean_q):
            rel = 0.55
        else:
            rel = floor
        score = round(rel * memory_importance(only) * memory_time_decay(only, now=ref_now), 6)
        return [(only, score)]

    q_tokens = extract_query_terms(clean_q)
    q_vec: list[float] = []
    row_vecs: list[list[float]] = [[] for _ in rows]
    embed_model_id = ""
    try:
        embedder = get_embedding_provider()
        embed_model_id = embedder.model_id
        q_vec = embedder.embed_query_sync(clean_q)
        missing_indices: list[int] = []
        missing_texts: list[str] = []
        for idx, row in enumerate(rows):
            if (
                row.embedding_model == embedder.model_id
                and isinstance(row.embedding_json, list)
                and len(row.embedding_json) == embedder.dim
            ):
                row_vecs[idx] = row.embedding_json
            else:
                missing_indices.append(idx)
                missing_texts.append(str(row.content or ""))
        if missing_texts:
            computed = embedder.embed_documents_sync(missing_texts)
            for idx, vec in zip(missing_indices, computed):
                row_vecs[idx] = vec
                rows[idx].embedding_json = vec
                rows[idx].embedding_model = embedder.model_id
    except Exception:
        q_vec = []
        row_vecs = [[] for _ in rows]

    # Pre-select up to Top-40 via RRF(dense_rank, clean_lex_rank, k=20) to feed Cross-Encoder in one batch
    # without unbounded stopword substring hits swamping dense cosine similarity.
    ce_probs_map: dict[int, float] = {}
    if len(rows) > 1:
        clean_toks = extract_clean_shortlist_tokens(clean_q, q_tokens=q_tokens)
        cos_scores = [cosine_similarity(q_vec, row_vecs[idx]) for idx in range(len(rows))]
        lex_scores = [clean_lexical_coverage(clean_q, str(row.content or ""), precomputed=clean_toks) for row in rows]
        ce_indices = rrf_shortlist_indices(cos_scores, lex_scores, top_n=MEMORY_RERANK_POOL_LIMIT)
        if ce_indices:
            try:
                reranker = get_rerank_provider()
                if reranker is not None:
                    ce_scores = reranker.rerank_sync(clean_q, [str(rows[i].content or "") for i in ce_indices])
                    for idx, prob in zip(ce_indices, ce_scores):
                        ce_probs_map[idx] = prob
            except Exception:
                pass

    scored = [
        (
            row,
            score_memory_item(
                row,
                clean_q,
                now=ref_now,
                q_vec=q_vec,
                q_tokens=q_tokens,
                row_vec=row_vecs[idx],
                ce_prob=ce_probs_map.get(idx),
                embed_model_id=embed_model_id,
            ),
        )
        for idx, row in enumerate(rows)
    ]
    scored.sort(key=lambda pair: (pair[1], pair[0].id or 0), reverse=True)
    return scored


async def _memory_vec512_type(session: AsyncSession) -> str | None:
    udt = (
        await session.execute(
            text(
                "SELECT udt_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'memory_items' AND column_name = 'embedding_512'"
            )
        )
    ).scalar_one_or_none()
    return str(udt) if udt in ("halfvec", "vector") else None


async def _has_memory_vec512(session: AsyncSession) -> bool:
    return (await _memory_vec512_type(session)) is not None


async def ensure_memory_embeddings(session: AsyncSession, items: Sequence[MemoryItem]) -> int:
    """Persist 512-d embeddings (`embedding_json` + `embedding_512` HNSW) for unindexed `MemoryItem` rows.

    Returns the number of rows backfilled and flushed in this call.
    """
    if not items:
        return 0
    try:
        embedder = get_embedding_provider()
    except Exception:
        return 0
    stale = [
        it
        for it in items
        if it.id is not None
        and (
            it.embedding_model != embedder.model_id
            or not isinstance(it.embedding_json, list)
            or len(it.embedding_json) != embedder.dim
        )
    ]
    if not stale:
        return 0

    try:
        vectors = await embedder.embed_documents([str(it.content or "") for it in stale])
    except Exception:
        return 0
    vec_type = await _memory_vec512_type(session) if embedder.dim == 512 else None
    for it, vec in zip(stale, vectors):
        it.embedding_model = embedder.model_id
        it.embedding_json = vec
    await session.flush()

    if vec_type:
        for it, vec in zip(stale, vectors):
            vec_lit = "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"
            await session.execute(
                text(f"UPDATE memory_items SET embedding_512 = CAST(:v AS {vec_type}) WHERE id = :mid"),
                {"v": vec_lit, "mid": it.id},
            )
    sess_info = getattr(session, "info", None)
    if isinstance(sess_info, dict):
        sess_info["memory_embeddings_backfilled"] = int(sess_info.get("memory_embeddings_backfilled") or 0) + len(stale)
    return len(stale)


async def _load_workspace_project_maps(
    session: AsyncSession,
    workspace_id: int,
) -> tuple[dict[int, str], set[int]]:
    """Return `(active_project_names, archived_project_ids)` for the workspace."""
    from app.models.project import Project

    try:
        rows = (
            await session.execute(
                select(Project.id, Project.name, Project.archived_at).where(Project.workspace_id == workspace_id)
            )
        ).all()
    except Exception:
        return {}, set()
    active: dict[int, str] = {}
    archived: set[int] = set()
    for pid, name, archived_at in rows:
        if pid is None:
            continue
        if archived_at is None:
            active[int(pid)] = str(name or f"Project #{pid}")
        else:
            archived.add(int(pid))
    return active, archived


async def query_workspace_memories_pgvector(
    session: AsyncSession,
    *,
    workspace_id: int,
    query: str,
    mtypes: Sequence[str],
    project_id: int | None = None,
    limit: int = MEMORY_RERANK_POOL_LIMIT,
    include_project_memories: bool | None = None,
    ambiguous_project_names: Sequence[str] = (),
) -> list[MemoryItem]:
    """Fetch eligible workspace memories using PostgreSQL `pgvector` HNSW + permanent identity anchors."""
    allowed = tuple(mtypes)
    if not allowed:
        return []

    active_projects_map, archived_project_ids = await _load_workspace_project_maps(session, workspace_id)
    has_ambiguous = bool(ambiguous_project_names)

    base_rows = (
        await session.scalars(
            select(MemoryItem).where(
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.freshness == "CURRENT",
                MemoryItem.mtype.in_(allowed),
            )
        )
    ).all()

    eligible_rows: list[MemoryItem] = []
    for row in base_rows:
        if not eligible(row):
            continue
        row_pid = (row.meta or {}).get("project_id")
        row_pid_int: int | None = None
        if row_pid is not None:
            try:
                row_pid_int = int(row_pid)
            except (TypeError, ValueError):
                row_pid_int = None

        if row_pid_int is not None and row_pid_int in archived_project_ids:
            continue
        if include_project_memories is False and (row.mtype in PROJECT_TYPES or row.mtype == "ProjectDecision"):
            continue

        if row.mtype in PROJECT_TYPES:
            if project_id is not None:
                if row_pid_int is None or row_pid_int != int(project_id):
                    continue
            else:
                if has_ambiguous or include_project_memories is False:
                    continue
                if include_project_memories is None:
                    explicit_proj_only = mtypes is not None and set(allowed) <= set(PROJECT_TYPES)
                    if not explicit_proj_only and not (query and _PROJECT_QUERY_RE.search(query.strip())):
                        continue
                if row_pid_int is None or row_pid_int not in active_projects_map:
                    continue
        elif row.mtype == "ProjectDecision" and row_pid_int is not None and project_id is None:
            if has_ambiguous:
                continue
            if (active_projects_map or archived_project_ids) and row_pid_int not in active_projects_map:
                continue

        eligible_rows.append(row)

    if not eligible_rows:
        return []

    await ensure_memory_embeddings(session, eligible_rows)

    clean_q = (query or "").strip()
    if not clean_q or len(eligible_rows) <= limit:
        return eligible_rows

    try:
        embedder = get_embedding_provider()
        vec_type = await _memory_vec512_type(session) if embedder.dim == 512 else None
        if vec_type:
            q_vec = await embedder.embed_query(clean_q)
            vec_lit = "[" + ",".join(f"{float(v):.6f}" for v in q_vec) + "]"
            eligible_ids = [r.id for r in eligible_rows if r.id is not None]
            async with session.begin_nested():
                try:
                    async with session.begin_nested():
                        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
                except Exception:
                    pass
                top_ids = list(
                    (
                        await session.execute(
                            text(
                                "SELECT id FROM memory_items "
                                "WHERE workspace_id = :ws AND id = ANY(:ids) "
                                "AND embedding_512 IS NOT NULL AND embedding_model = :embed_model "
                                f"ORDER BY embedding_512 <=> CAST(:qvec AS {vec_type}) "
                                "LIMIT :lim"
                            ),
                            {
                                "ws": workspace_id,
                                "ids": eligible_ids,
                                "embed_model": embedder.model_id,
                                "qvec": vec_lit,
                                "lim": limit,
                            },
                        )
                    ).scalars().all()
                )
            if not top_ids:
                return eligible_rows
            keep_ids = set(top_ids)
            unmigrated_ids = {
                r.id
                for r in eligible_rows
                if r.id is not None and r.embedding_model != embedder.model_id
            }
            if unmigrated_ids and len(keep_ids) < limit:
                return [
                    r
                    for r in eligible_rows
                    if r.id in keep_ids or r.id in unmigrated_ids or r.mtype in _IDENTITY_ANCHOR_TYPES
                ]
            return [
                r
                for r in eligible_rows
                if r.id in keep_ids or r.mtype in _IDENTITY_ANCHOR_TYPES
            ]
    except Exception:
        return eligible_rows

    return eligible_rows
