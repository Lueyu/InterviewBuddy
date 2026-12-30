"""Stage 1 双路候选召回：真 Okapi BM25（Robertson-Walker 饱和词频 + 文档长度归一化）与 pgvector HNSW 迭代扫描。"""
from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.ai.rag.chunking import (
    _VEC_COL_CACHE,
    BM25_B,
    BM25_CANDIDATE_LIMIT,
    BM25_K1,
    DENSE_CANDIDATE_LIMIT,
)
from app.ai.rag.knowledge_indexer import scope_key_for_workspace
from app.ai.rag.providers import cosine_similarity
from app.models import SearchChunk, SearchTermDf, SearchWorkspaceStats

logger = logging.getLogger(__name__)
_JSONB_FALLBACK_MAX_CHUNKS = 500
PUBLIC_SHARED_SOURCE_KINDS: tuple[str, ...] = ("library_question", "library_interview_set")


def _workspace_chunk_clause(workspace_id: int, include_public: bool):
    if not include_public:
        return SearchChunk.workspace_id == workspace_id
    return or_(
        SearchChunk.workspace_id == workspace_id,
        and_(
            SearchChunk.workspace_id.is_(None),
            SearchChunk.source_kind.in_(PUBLIC_SHARED_SOURCE_KINDS),
        ),
    )


def compute_okapi_bm25_idf(total_chunks: int, doc_freq: int) -> float:
    """Robertson-Walker non-negative Okapi BM25 IDF."""
    n = max(1, int(total_chunks))
    df = max(0, min(n, int(doc_freq)))
    return math.log(1.0 + (n - df + 0.5) / (df + 0.5))


def score_chunk_okapi_bm25(
    *,
    query_terms: Sequence[str],
    term_idf: Mapping[str, float],
    token_freq: Mapping[str, int],
    doc_len: int,
    avgdl: float,
    k1: float = BM25_K1,
    b: float = BM25_B,
) -> float:
    if not query_terms or not token_freq:
        return 0.0
    safe_avgdl = max(1.0, float(avgdl))
    dl = max(1, int(doc_len))
    norm_denom_part = k1 * (1.0 - b + b * (dl / safe_avgdl))
    score = 0.0
    for term in query_terms:
        tf = int(token_freq.get(term, 0))
        if tf <= 0:
            continue
        idf = float(term_idf.get(term, 0.0))
        score += idf * ((tf * (k1 + 1.0)) / (tf + norm_denom_part))
    return round(score, 6)


async def _load_bm25_stats_and_idf(
    session: AsyncSession,
    *,
    workspace_id: int,
    include_public: bool,
    query_terms: Sequence[str],
) -> tuple[int, float, dict[str, float]]:
    scopes = [scope_key_for_workspace(workspace_id)]
    if include_public:
        scopes.append("public")

    stats_rows = (
        await session.scalars(select(SearchWorkspaceStats).where(SearchWorkspaceStats.scope_key.in_(scopes)))
    ).all()
    total_chunks = sum(int(r.chunk_count or 0) for r in stats_rows)
    total_len = sum(int(r.total_doc_len or 0) for r in stats_rows)
    avgdl = (total_len / total_chunks) if total_chunks > 0 else 120.0

    df_totals: dict[str, int] = {t: 0 for t in query_terms}
    if query_terms:
        df_rows = (
            await session.scalars(
                select(SearchTermDf).where(
                    SearchTermDf.scope_key.in_(scopes),
                    SearchTermDf.term.in_(list(query_terms)),
                )
            )
        ).all()
        for r in df_rows:
            df_totals[r.term] = df_totals.get(r.term, 0) + int(r.doc_freq or 0)

    term_idf = {
        t: round(compute_okapi_bm25_idf(max(total_chunks, 1), df_totals.get(t, 0)), 6)
        for t in query_terms
    }
    return total_chunks, avgdl, term_idf


def _build_safe_or_tsquery(terms: Sequence[str]) -> str:
    cleaned = []
    for t in terms:
        tok = re.sub(r"[^0-9a-z\u4e00-\u9fff_./+=-]+", "", t.casefold())
        if tok:
            cleaned.append(f"'{tok}'")
    return " | ".join(cleaned)


async def _stage1a_okapi_bm25(
    session: AsyncSession,
    *,
    workspace_id: int,
    include_public: bool,
    query_terms: Sequence[str],
    term_idf: Mapping[str, float],
    avgdl: float,
    total_chunks: int = 0,
    document_id: int | None = None,
    source_kinds: Sequence[str] | None = None,
    limit: int = BM25_CANDIDATE_LIMIT,
) -> list[dict[str, Any]]:
    if not query_terms:
        return []
    ordered_terms = sorted(query_terms, key=lambda t: float(term_idf.get(t, 0.0)), reverse=True)
    tsq_all = _build_safe_or_tsquery(ordered_terms)
    if not tsq_all:
        return []

    ws_pred = _workspace_chunk_clause(workspace_id, include_public)

    def _base_stmt(tsq_expr: str):
        s = (
            select(SearchChunk)
            .options(defer(SearchChunk.embedding_json), defer(SearchChunk.segmented_tokens))
            .where(ws_pred, text("tsv @@ to_tsquery('simple', :tsq)"))
        )
        if document_id is not None:
            s = s.where(SearchChunk.document_id == document_id)
        if source_kinds:
            s = s.where(SearchChunk.source_kind.in_(list(source_kinds)))
        return s.params(tsq=tsq_expr)

    rows_by_id: dict[int, SearchChunk] = {}
    if 0 < total_chunks <= limit * 3:
        all_rows = (await session.scalars(_base_stmt(tsq_all).limit(limit * 3))).all()
        for r in all_rows:
            rows_by_id[int(r.id)] = r
    else:
        zero_df_idf = round(compute_okapi_bm25_idf(max(total_chunks or 100000, 1), 0), 6)
        in_corpus_rare = [
            t for t in ordered_terms if 1.35 <= float(term_idf.get(t, 0.0)) < (zero_df_idf - 1e-4)
        ][:4]
        rare_terms = in_corpus_rare or ordered_terms[:3]
        tsq_rare = _build_safe_or_tsquery(rare_terms)
        if tsq_rare:
            rare_rows = (await session.scalars(_base_stmt(tsq_rare).limit(limit))).all()
            for r in rare_rows:
                rows_by_id[int(r.id)] = r
        if len(rows_by_id) < limit * 2 and tsq_all != tsq_rare:
            broad_stmt = (
                _base_stmt(tsq_all)
                .order_by(text("ts_rank(tsv, to_tsquery('simple', :tsq)) DESC"))
                .limit(limit * 2)
                .params(tsq=tsq_all)
            )
            broad_rows = (await session.scalars(broad_stmt, {"tsq": tsq_all})).all()
            for r in broad_rows:
                rows_by_id.setdefault(int(r.id), r)

    scored: list[dict[str, Any]] = []
    for r in rows_by_id.values():
        bm25 = score_chunk_okapi_bm25(
            query_terms=query_terms,
            term_idf=term_idf,
            token_freq=r.token_freq or {},
            doc_len=r.doc_len or 1,
            avgdl=avgdl,
        )
        if bm25 > 0.0:
            scored.append({"row": r, "bm25_score": bm25})

    scored.sort(key=lambda item: (item["bm25_score"], -int(item["row"].chunk_index)), reverse=True)
    return scored[:limit]


_SEARCH_VEC_TYPE_CACHE: dict[tuple[str, str], str] = {}


async def _search_vec_col_type(session: AsyncSession, col_name: str) -> str | None:
    bind = session.get_bind()
    cache_key = (str(getattr(bind, "url", id(bind))), col_name)
    if cache_key in _SEARCH_VEC_TYPE_CACHE:
        return _SEARCH_VEC_TYPE_CACHE[cache_key]
    udt = (
        await session.execute(
            text(
                "SELECT udt_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'search_chunks' AND column_name = :col"
            ),
            {"col": col_name},
        )
    ).scalar_one_or_none()
    if udt in ("halfvec", "vector"):
        _SEARCH_VEC_TYPE_CACHE[cache_key] = str(udt)
        _VEC_COL_CACHE[cache_key] = True
        return str(udt)
    return None


async def _has_search_vec_col(session: AsyncSession, col_name: str) -> bool:
    return (await _search_vec_col_type(session, col_name)) is not None


async def _stage1b_pgvector_hnsw(
    session: AsyncSession,
    *,
    workspace_id: int,
    include_public: bool,
    query_vec: Sequence[float],
    embedding_model: str | None = None,
    document_id: int | None = None,
    source_kinds: Sequence[str] | None = None,
    limit: int = DENSE_CANDIDATE_LIMIT,
) -> list[dict[str, Any]]:
    dim = len(query_vec)
    col_name = "embedding_512" if dim == 512 else ("embedding_1024" if dim == 1024 else "")
    vec_type = await _search_vec_col_type(session, col_name) if col_name else None
    clean_embed_model = (embedding_model or "").strip()
    if col_name and vec_type:
        vec_lit = "[" + ",".join(f"{float(v):.6f}" for v in query_vec) + "]"
        where_parts = [
            (
                "(workspace_id = :ws_id OR (workspace_id IS NULL AND source_kind IN ('library_question', 'library_interview_set')))"
                if include_public
                else "workspace_id = :ws_id"
            ),
            f"{col_name} IS NOT NULL",
        ]
        params: dict[str, Any] = {"ws_id": workspace_id, "qvec": vec_lit, "lim": limit}
        if clean_embed_model:
            where_parts.append("embedding_model = :embed_model")
            params["embed_model"] = clean_embed_model
        if document_id is not None:
            where_parts.append("document_id = :doc_id")
            params["doc_id"] = document_id
        if source_kinds:
            where_parts.append("source_kind = ANY(:skinds)")
            params["skinds"] = list(source_kinds)

        sql = (
            f"SELECT id, 1.0 - ({col_name} <=> CAST(:qvec AS {vec_type})) AS sim "
            f"FROM search_chunks WHERE {' AND '.join(where_parts)} "
            f"ORDER BY {col_name} <=> CAST(:qvec AS {vec_type}) LIMIT :lim"
        )
        try:
            async with session.begin_nested():
                try:
                    async with session.begin_nested():
                        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
                except Exception:
                    pass
                await session.execute(text("SET LOCAL hnsw.ef_search = 80"))
                id_sim_rows = (await session.execute(text(sql), params)).all()
            if not id_sim_rows:
                return []
            sim_by_id = {int(r[0]): float(r[1]) for r in id_sim_rows}
            chunk_rows = (
                await session.scalars(
                    select(SearchChunk)
                    .options(defer(SearchChunk.embedding_json), defer(SearchChunk.segmented_tokens))
                    .where(SearchChunk.id.in_(list(sim_by_id.keys())))
                )
            ).all()
            row_by_id = {int(c.id): c for c in chunk_rows}
            ordered = [
                {"row": row_by_id[cid], "dense_sim": round(sim_by_id[cid], 6)}
                for cid, _ in id_sim_rows
                if cid in row_by_id
            ]
            return ordered
        except Exception:
            pass

    # Bounded JSONB cosine fallback when `vector` extension is unavailable:
    # Never load thousands of JSONB vectors onto the event loop on memory-constrained hosts.
    ws_pred = _workspace_chunk_clause(workspace_id, include_public)
    filter_preds = [ws_pred, SearchChunk.embedding_json.is_not(None)]
    if clean_embed_model:
        filter_preds.append(SearchChunk.embedding_model == clean_embed_model)
    if document_id is not None:
        filter_preds.append(SearchChunk.document_id == document_id)
    if source_kinds:
        filter_preds.append(SearchChunk.source_kind.in_(list(source_kinds)))

    candidate_ids = (
        await session.scalars(select(SearchChunk.id).where(*filter_preds).limit(_JSONB_FALLBACK_MAX_CHUNKS + 1))
    ).all()
    candidate_cnt = len(candidate_ids)
    if candidate_cnt == 0:
        return []
    if candidate_cnt > _JSONB_FALLBACK_MAX_CHUNKS:
        logger.warning(
            "rag_dense_skipped_no_pgvector_large_corpus (workspace_id=%s chunks>%s)",
            workspace_id,
            _JSONB_FALLBACK_MAX_CHUNKS,
        )
        return []

    stmt = (
        select(SearchChunk)
        .options(defer(SearchChunk.segmented_tokens))
        .where(*filter_preds)
    )
    rows = (await session.scalars(stmt.limit(_JSONB_FALLBACK_MAX_CHUNKS))).all()
    # Detach plain numeric vectors on the event loop; never touch SQLAlchemy ORM instances in worker threads.
    candidates: list[tuple[int, list[float]]] = [
        (idx, list(r.embedding_json))
        for idx, r in enumerate(rows)
        if isinstance(r.embedding_json, list) and len(r.embedding_json) == dim
    ]
    if not candidates:
        return []

    def _score_vectors() -> list[tuple[int, float]]:
        scored = [(idx, round(cosine_similarity(query_vec, vec), 6)) for idx, vec in candidates]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:limit]

    top = await asyncio.to_thread(_score_vectors)
    return [{"row": rows[idx], "dense_sim": sim} for idx, sim in top]


async def detect_embedding_model_mismatch(
    session: AsyncSession,
    *,
    workspace_id: int,
    include_public: bool,
    active_embedding_model: str | None,
    document_id: int | None = None,
    source_kinds: Sequence[str] | None = None,
) -> list[str]:
    """Return distinct indexed embedding_model IDs that differ from the active query model."""
    clean_active = (active_embedding_model or "").strip()
    if not clean_active:
        return []
    ws_pred = _workspace_chunk_clause(workspace_id, include_public)
    preds: list[Any] = [
        ws_pred,
        func.coalesce(SearchChunk.embedding_model, "") != clean_active,
        or_(func.coalesce(SearchChunk.embedding_model, "") != "", SearchChunk.embedding_json.is_not(None)),
    ]
    if document_id is not None:
        preds.append(SearchChunk.document_id == document_id)
    if source_kinds:
        preds.append(SearchChunk.source_kind.in_(list(source_kinds)))
    try:
        async with session.begin_nested():
            rows = (
                await session.scalars(
                    select(SearchChunk.embedding_model).distinct().where(*preds).limit(5)
                )
            ).all()
    except Exception:
        return []
    out: list[str] = []
    for raw in rows:
        label = str(raw or "").strip() or "legacy_unlabeled"
        if label not in out:
            out.append(label)
    return sorted(out)
