"""Neural Relevance × Importance × Exponential Time-Decay Memory Ranking (KNOWN_ISSUES A6 v2).

Upgrades A6 from in-Python 256-d hashed vectors + manual `_CONCEPT_AXES` to:
1. Persistent 512-d neural embeddings (`BAAI/bge-small-zh-v1.5` or configured HTTP provider) stored on `memory_items` (`embedding_512` HNSW + `embedding_json`),
2. PostgreSQL `pgvector` HNSW candidate recall (`query_workspace_memories_pgvector`) with `iterative_scan = 'relaxed_order'`,
3. True Cross-Encoder semantic scoring (`BAAI/bge-reranker-base`) combined with calibrated dense cosine, lexical overlap, durability `Importance`, and half-life `TimeDecay`.
"""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.long_term.taxonomy import PROJECT_TYPES, eligible
from app.ai.rag.knowledge_indexer import extract_query_terms
from app.ai.rag.providers import (
    cosine_similarity,
    get_embedding_provider,
    get_rerank_provider,
)
from app.models import MemoryItem

_TYPE_IMPORTANCE: dict[str, float] = {
    "Identity": 1.28,
    "StandingRule": 1.22,
    "CareerGoal": 1.12,
    "ProjectDecision": 1.04,
    "WorkingFocus": 1.02,
    "LearningObservation": 0.98,
    "Preference": 0.96,
    "LearningPreference": 0.96,
    "KnowledgeGapSignal": 0.95,
    "ProjectIssue": 0.92,
    "BankReviewFeedback": 0.90,
    "ProjectUnderstanding": 0.88,
    "EpisodicNote": 0.88,
    "Feedback": 0.85,
}

# (half_life_days, asymptotic_floor)
_DECAY_PROFILE: dict[str, tuple[float, float]] = {
    "Identity": (365.0, 0.92),
    "StandingRule": (365.0, 0.88),
    "CareerGoal": (180.0, 0.72),
    "Preference": (180.0, 0.72),
    "LearningPreference": (180.0, 0.72),
    "ProjectDecision": (150.0, 0.68),
    "ProjectUnderstanding": (90.0, 0.55),
    "EpisodicNote": (90.0, 0.55),
    "ProjectIssue": (60.0, 0.50),
    "LearningObservation": (45.0, 0.45),
    "KnowledgeGapSignal": (45.0, 0.45),
    "BankReviewFeedback": (60.0, 0.50),
    "Feedback": (45.0, 0.45),
    "WorkingFocus": (14.0, 0.35),
}

_IDENTITY_ANCHOR_TYPES: frozenset[str] = frozenset({"Identity", "StandingRule"})
_PROFILE_PREFERENCE_TYPES: frozenset[str] = frozenset(
    {"CareerGoal", "Preference", "LearningPreference"}
)

_BGE_ISOTROPIC_FLOOR = 0.36
_PROJECT_QUERY_RE = re.compile(
    r"项目|经历|经验|简历|深挖|拷打|架构|系统设计|源码|仓库|模块|负责|主导|"
    r"\b(?:star|project|experience|resume|architecture|repo(?:sitory)?|dossier)\b",
    re.I,
)


def memory_importance(row: MemoryItem) -> float:
    base = _TYPE_IMPORTANCE.get(row.mtype, 0.85)
    explicit_imp = getattr(row, "importance", None)
    if isinstance(explicit_imp, (int, float)) and math.isfinite(explicit_imp) and explicit_imp > 0:
        # Respect user/consolidator importance override while preserving type baseline ordering
        imp_factor = 0.85 + 0.30 * max(0.1, min(1.0, float(explicit_imp)))
    else:
        imp_factor = 1.0
    tier_boost = 1.12 if getattr(row, "tier", None) == MemoryItem.TIER_CORE else 1.0
    user_boost = 1.05 if row.source == "USER" else 1.0
    raw_conf = float(row.extract_confidence) if row.extract_confidence is not None else 0.9
    conf = raw_conf if math.isfinite(raw_conf) else 0.9
    conf_factor = 0.92 + 0.08 * max(0.0, min(1.0, conf))
    return round(base * imp_factor * tier_boost * user_boost * conf_factor, 6)


def memory_time_decay(row: MemoryItem, *, now: datetime | None = None) -> float:
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    anchor_ts = row.confirmed_at or row.created_at
    if anchor_ts is None:
        return 1.0
    if anchor_ts.tzinfo is None:
        anchor_ts = anchor_ts.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (ref_now - anchor_ts).total_seconds() / 86400.0)
    half_life, floor = _DECAY_PROFILE.get(row.mtype, (60.0, 0.50))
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
) -> float:
    clean_q = (query or "").strip()
    if not clean_q:
        if row.mtype in _IDENTITY_ANCHOR_TYPES:
            return 0.70
        if row.mtype in _PROFILE_PREFERENCE_TYPES:
            return 0.62
        return 0.55

    toks_q = list(q_tokens) if q_tokens is not None else extract_query_terms(clean_q)
    content = str(row.content or "")
    content_low = content.casefold()
    cal_dense = 0.0
    try:
        embedder = get_embedding_provider()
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
        raw_cos = cosine_similarity(vec_q, vec_m)
        cal_dense = max(0.0, (raw_cos - _BGE_ISOTROPIC_FLOOR) / (1.0 - _BGE_ISOTROPIC_FLOOR))
    except Exception:
        cal_dense = 0.0

    tok_cov = 0.0
    if toks_q:
        hits = sum(1 for tok in toks_q if tok in content_low)
        tok_cov = min(1.0, hits / max(1, min(len(toks_q), 4)))

    ce_signal = math.sqrt(max(0.0, float(ce_prob))) if ce_prob is not None else 0.0
    raw_rel = 0.80 * ce_signal + 0.35 * cal_dense + 0.30 * tok_cov
    if row.mtype in ("ProjectUnderstanding", "ProjectDecision") and _PROJECT_QUERY_RE.search(clean_q):
        raw_rel = max(raw_rel, 0.22)

    floor = 0.26 if row.mtype in _IDENTITY_ANCHOR_TYPES else 0.05
    rel_gate = 0.14 if row.mtype in _PROFILE_PREFERENCE_TYPES else 0.08
    if raw_rel > rel_gate:
        return round(min(1.0, max(floor, 0.26 + raw_rel)), 6)
    return round(floor, 6)


def score_memory_item(
    row: MemoryItem,
    query: str = "",
    *,
    now: datetime | None = None,
    q_vec: Sequence[float] | None = None,
    q_tokens: Sequence[str] | None = None,
    row_vec: Sequence[float] | None = None,
    ce_prob: float | None = None,
) -> float:
    rel = memory_relevance(
        row,
        query,
        q_vec=q_vec,
        q_tokens=q_tokens,
        row_vec=row_vec,
        ce_prob=ce_prob,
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

    # Single-item fast-path: 1 active memory has only 1 permutation; avoid ~0.3–1.1s ONNX pre-LLM latency.
    if len(rows) == 1:
        only = rows[0]
        q_tokens = extract_query_terms(clean_q)
        content_low = str(only.content or "").casefold()
        tok_cov = (
            min(1.0, sum(1 for tok in q_tokens if tok in content_low) / max(1, min(len(q_tokens), 4)))
            if q_tokens
            else 0.0
        )
        floor = 0.26 if only.mtype in _IDENTITY_ANCHOR_TYPES else 0.05
        is_proj_item = only.mtype in (*PROJECT_TYPES, "ProjectDecision")
        if tok_cov > 0.0:
            rel = round(min(1.0, max(floor, 0.26 + 0.30 * tok_cov)), 6)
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
    try:
        embedder = get_embedding_provider()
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

    # Pre-select up to Top-24 by dense+lexical to feed Cross-Encoder in one fast batch.
    ce_probs_map: dict[int, float] = {}
    if len(rows) > 1:
        prelim = []
        for idx, row in enumerate(rows):
            cos = cosine_similarity(q_vec, row_vecs[idx])
            content_low = str(row.content or "").casefold()
            hits = sum(1 for tok in q_tokens if tok in content_low) if q_tokens else 0
            prelim.append((cos + 0.15 * hits, idx))
        prelim.sort(reverse=True)
        ce_indices = [idx for _, idx in prelim[:24]]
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
    limit: int = 32,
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
