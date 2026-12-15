"""知识库文档解析、Small-to-Big 父子块落库、BM25 语料统计增量维护与 512 维向量写入。"""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.knowledge_indexer.chunk_builder import build_small_to_big_chunks
from app.ai.rag.knowledge_indexer.tokenizer import scope_key_for_workspace
from app.ai.rag.providers import get_embedding_provider
from app.models import (
    KnowledgeDocument,
    KnowledgeParentChunk,
    SearchChunk,
    SearchTermDf,
    SearchWorkspaceStats,
)
from app.platform.documents.markdown import extract_outline_from_markdown
from app.platform.documents.policy import KNOWLEDGE_POLICY
from app.platform.documents.runner import parse_document_async

_PGVECTOR_COL_CACHE: dict[tuple[str, str, str], bool] = {}
_PGVECTOR_COL_TYPE_CACHE: dict[tuple[str, str, str], str] = {}


async def _pgvector_column_type(session: AsyncSession, table_name: str, column_name: str) -> str | None:
    bind = session.get_bind()
    cache_key = (str(getattr(bind, "url", id(bind))), table_name, column_name)
    cached = _PGVECTOR_COL_TYPE_CACHE.get(cache_key)
    if cached in ("halfvec", "vector"):
        return cached
    udt = (
        await session.execute(
            text(
                "SELECT udt_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :tbl AND column_name = :col"
            ),
            {"tbl": table_name, "col": column_name},
        )
    ).scalar_one_or_none()
    if udt in ("halfvec", "vector"):
        _PGVECTOR_COL_TYPE_CACHE[cache_key] = str(udt)
        _PGVECTOR_COL_CACHE[cache_key] = True
        return str(udt)
    return None


async def _has_pgvector_column(session: AsyncSession, table_name: str, column_name: str) -> bool:
    return (await _pgvector_column_type(session, table_name, column_name)) is not None


def _format_pgvector_literal(vec: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


async def _apply_bm25_corpus_deltas(
    session: AsyncSession,
    *,
    scope_key: str,
    old_stats: Sequence[tuple[int, dict[str, int]]],
    new_stats: Sequence[tuple[int, dict[str, int]]],
) -> None:
    """Atomically update `search_term_df` and `search_workspace_stats` in deterministic lock order."""
    delta_chunks = len(new_stats) - len(old_stats)
    delta_doc_len = sum(int(dl or 0) for dl, _ in new_stats) - sum(int(dl or 0) for dl, _ in old_stats)

    term_deltas: Counter[str] = Counter()
    for _, tf_map in old_stats:
        for term in (tf_map or {}).keys():
            term_deltas[term] -= 1
    for _, tf_map in new_stats:
        for term in (tf_map or {}).keys():
            term_deltas[term] += 1

    non_zero_terms = sorted((t, int(d)) for t, d in term_deltas.items() if d != 0 and t)
    for offset in range(0, len(non_zero_terms), 400):
        batch = non_zero_terms[offset : offset + 400]
        values_sql = ", ".join(f"(:scope, :t{i}, :d{i})" for i in range(len(batch)))
        params: dict[str, Any] = {"scope": scope_key}
        for i, (term, d_val) in enumerate(batch):
            params[f"t{i}"] = term[:128]
            params[f"d{i}"] = d_val
        await session.execute(
            text(
                f"INSERT INTO search_term_df (scope_key, term, doc_freq) VALUES {values_sql} "
                "ON CONFLICT (scope_key, term) DO UPDATE "
                "SET doc_freq = GREATEST(0, search_term_df.doc_freq + EXCLUDED.doc_freq)"
            ),
            params,
        )
    if non_zero_terms:
        await session.execute(
            text("DELETE FROM search_term_df WHERE scope_key = :scope AND doc_freq <= 0"),
            {"scope": scope_key},
        )

    await session.execute(
        text(
            "INSERT INTO search_workspace_stats (scope_key, chunk_count, total_doc_len, updated_at) "
            "VALUES (:scope, GREATEST(0, :dc), GREATEST(0, :dl), now()) "
            "ON CONFLICT (scope_key) DO UPDATE SET "
            "chunk_count = GREATEST(0, search_workspace_stats.chunk_count + :dc), "
            "total_doc_len = GREATEST(0, search_workspace_stats.total_doc_len + :dl), "
            "updated_at = now()"
        ),
        {"scope": scope_key, "dc": delta_chunks, "dl": delta_doc_len},
    )


async def _replace_document_chunks(
    session: AsyncSession,
    doc: KnowledgeDocument,
    *,
    source_kind_override: str | None = None,
    source_id_override: str | None = None,
    precomputed_chunks: tuple[list[Any], list[Any]] | None = None,
    precomputed_vectors: Sequence[list[float]] | None = None,
    precomputed_model_id: str | None = None,
    defer_bm25_bucket: dict[str, tuple[list[tuple[int, dict[str, int]]], list[tuple[int, dict[str, int]]]]] | None = None,
) -> tuple[int, int, str]:
    """Compute Small-to-Big chunks + embeddings and atomically replace DB rows + BM25 stats."""
    if precomputed_chunks is not None:
        parents, children = precomputed_chunks
    else:
        parents, children = build_small_to_big_chunks(
            doc_title=doc.title,
            markdown_text=doc.parsed_markdown,
        )
    if precomputed_vectors is not None and precomputed_model_id is not None:
        vectors = list(precomputed_vectors)
        embed_model_id = precomputed_model_id
    else:
        try:
            embedder = get_embedding_provider()
            vectors = await embedder.embed_documents([c.chunk_text for c in children]) if children else []
            embed_model_id = embedder.model_id
        except Exception:
            vectors = [[0.0] * 512 for _ in children]
            embed_model_id = "bm25-lexical-fallback"

    src_kind = source_kind_override or (
        "knowledge_doc" if doc.source_kind == "uploaded_file" else doc.source_kind
    )
    src_id = source_id_override or (doc.external_ref_id or str(doc.id))
    scope_key = scope_key_for_workspace(doc.workspace_id)

    old_rows = (
        await session.execute(
            select(SearchChunk.doc_len, SearchChunk.token_freq).where(
                SearchChunk.document_id == doc.id
            )
        )
    ).all()
    if not old_rows and doc.external_ref_id:
        old_rows = (
            await session.execute(
                select(SearchChunk.doc_len, SearchChunk.token_freq).where(
                    SearchChunk.workspace_id.is_(doc.workspace_id)
                    if doc.workspace_id is None
                    else SearchChunk.workspace_id == doc.workspace_id,
                    SearchChunk.source_kind == src_kind,
                    SearchChunk.source_id == src_id,
                )
            )
        ).all()

    old_stats = [(int(r[0] or 0), dict(r[1] or {})) for r in old_rows]
    new_stats = [(c.doc_len, c.token_freq) for c in children]

    # Clear previous child & parent chunks for this document / source
    await session.execute(delete(SearchChunk).where(SearchChunk.document_id == doc.id))
    if doc.workspace_id is None:
        await session.execute(
            delete(SearchChunk).where(
                SearchChunk.workspace_id.is_(None),
                SearchChunk.source_kind == src_kind,
                SearchChunk.source_id == src_id,
            )
        )
    else:
        await session.execute(
            delete(SearchChunk).where(
                SearchChunk.workspace_id == doc.workspace_id,
                SearchChunk.source_kind == src_kind,
                SearchChunk.source_id == src_id,
            )
        )
    await session.execute(delete(KnowledgeParentChunk).where(KnowledgeParentChunk.document_id == doc.id))
    await session.flush()

    parent_id_by_idx: dict[int, int] = {}
    for p_spec in parents:
        p_row = KnowledgeParentChunk(
            document_id=doc.id,
            workspace_id=doc.workspace_id,
            parent_index=p_spec.parent_index,
            section_path=p_spec.section_path,
            locator_label=p_spec.locator_label,
            body_markdown=p_spec.body_markdown,
            char_count=p_spec.char_count,
        )
        session.add(p_row)
        await session.flush()
        parent_id_by_idx[p_spec.parent_index] = p_row.id

    vec_type_512 = await _pgvector_column_type(session, "search_chunks", "embedding_512")
    vec_type_1024 = await _pgvector_column_type(session, "search_chunks", "embedding_1024")

    inserted_ids_and_vecs: list[tuple[int, list[float]]] = []
    for c_spec, vec in zip(children, vectors):
        c_row = SearchChunk(
            workspace_id=doc.workspace_id,
            document_id=doc.id,
            parent_chunk_id=parent_id_by_idx.get(c_spec.parent_index),
            source_kind=src_kind,
            source_id=src_id,
            chunk_index=c_spec.chunk_index,
            locator_label=c_spec.locator_label,
            content_sha256=c_spec.content_sha256,
            contextual_header=c_spec.contextual_header,
            title=c_spec.title,
            chunk_text=c_spec.chunk_text,
            segmented_tokens=c_spec.segmented_tokens,
            doc_len=c_spec.doc_len,
            token_freq=c_spec.token_freq,
            embedding_model=embed_model_id,
            embedding_json=vec,
            meta={
                "doc_title": doc.title,
                "file_name": doc.file_name,
                "file_suffix": doc.file_suffix,
                "section_path": parents[c_spec.parent_index].section_path if c_spec.parent_index < len(parents) else "",
                "locator_label": c_spec.locator_label,
                "parent_index": c_spec.parent_index,
                "raw_chars": len(c_spec.raw_body),
                "token_count": int(getattr(c_spec, "token_count", 0) or 0),
            },
        )
        session.add(c_row)
        await session.flush()
        inserted_ids_and_vecs.append((c_row.id, vec))

    if inserted_ids_and_vecs and embed_model_id != "bm25-lexical-fallback":
        if len(inserted_ids_and_vecs[0][1]) == 512 and vec_type_512:
            for cid, vec in inserted_ids_and_vecs:
                await session.execute(
                    text(f"UPDATE search_chunks SET embedding_512 = CAST(:v AS {vec_type_512}) WHERE id = :cid"),
                    {"v": _format_pgvector_literal(vec), "cid": cid},
                )
        elif len(inserted_ids_and_vecs[0][1]) == 1024 and vec_type_1024:
            for cid, vec in inserted_ids_and_vecs:
                await session.execute(
                    text(f"UPDATE search_chunks SET embedding_1024 = CAST(:v AS {vec_type_1024}) WHERE id = :cid"),
                    {"v": _format_pgvector_literal(vec), "cid": cid},
                )

    if defer_bm25_bucket is not None:
        bucket = defer_bm25_bucket.setdefault(scope_key, ([], []))
        bucket[0].extend(old_stats)
        bucket[1].extend(new_stats)
    else:
        await _apply_bm25_corpus_deltas(
            session,
            scope_key=scope_key,
            old_stats=old_stats,
            new_stats=new_stats,
        )
    return len(parents), len(children), embed_model_id


async def reindex_knowledge_document(
    session: AsyncSession,
    doc: KnowledgeDocument,
    *,
    precomputed_chunks: tuple[list[Any], list[Any]] | None = None,
    precomputed_vectors: Sequence[list[float]] | None = None,
    precomputed_model_id: str | None = None,
    defer_bm25_bucket: dict[str, tuple[list[tuple[int, dict[str, int]]], list[tuple[int, dict[str, int]]]]] | None = None,
) -> KnowledgeDocument:
    """Re-chunk and re-embed an already-parsed `KnowledgeDocument` in-place."""
    doc.status = KnowledgeDocument.STATUS_INDEXING
    doc.progress_pct = 65
    doc.outline_json = extract_outline_from_markdown(doc.parsed_markdown)
    p_cnt, c_cnt, model_id = await _replace_document_chunks(
        session,
        doc,
        precomputed_chunks=precomputed_chunks,
        precomputed_vectors=precomputed_vectors,
        precomputed_model_id=precomputed_model_id,
        defer_bm25_bucket=defer_bm25_bucket,
    )
    doc.parent_chunk_count = p_cnt
    doc.child_chunk_count = c_cnt
    doc.active_embedding_model = model_id
    doc.status = KnowledgeDocument.STATUS_READY
    doc.progress_pct = 100
    doc.error_code = None
    doc.error_message = None
    doc.lease_owner = None
    doc.lease_until = None
    await session.flush()
    return doc


async def delete_knowledge_document_index(session: AsyncSession, doc: KnowledgeDocument) -> None:
    """Decrement exact BM25 DF/workspace stats and delete `KnowledgeDocument` + cascading chunks."""
    from sqlalchemy import inspect as sa_inspect

    ident = sa_inspect(doc).identity
    doc_id = int(ident[0]) if ident else int(doc.id)
    fresh_doc = await session.get(KnowledgeDocument, doc_id)
    if fresh_doc is None:
        return
    scope_key = scope_key_for_workspace(fresh_doc.workspace_id)
    old_rows = (
        await session.execute(
            select(SearchChunk.doc_len, SearchChunk.token_freq).where(SearchChunk.document_id == doc_id)
        )
    ).all()
    old_stats = [(int(r[0] or 0), dict(r[1] or {})) for r in old_rows]
    if old_stats:
        await _apply_bm25_corpus_deltas(
            session,
            scope_key=scope_key,
            old_stats=old_stats,
            new_stats=[],
        )
    await session.delete(fresh_doc)
    await session.flush()


async def ingest_knowledge_document_bytes(
    session: AsyncSession,
    *,
    workspace_id: int | None,
    file_name: str,
    raw_bytes: bytes,
    title: str | None = None,
    source_kind: str = "uploaded_file",
    external_ref_id: str | None = None,
) -> KnowledgeDocument:
    """Parse raw bytes in bounded `KNOWLEDGE_POLICY` subprocess and index Small-to-Big chunks."""
    clean_name = Path(file_name or "document.md").name[:240]
    suffix = Path(clean_name).suffix.lower() or ".md"
    shown_title = (title or Path(clean_name).stem or clean_name).strip()[:240]
    sha = hashlib.sha256(raw_bytes).hexdigest()

    doc = KnowledgeDocument(
        workspace_id=workspace_id,
        source_kind=source_kind,
        external_ref_id=external_ref_id,
        title=shown_title,
        file_name=clean_name,
        file_suffix=suffix,
        file_size_bytes=len(raw_bytes),
        raw_sha256=sha,
        status=KnowledgeDocument.STATUS_PARSING,
        progress_pct=20,
    )
    session.add(doc)
    await session.flush()

    parse_res = await parse_document_async(suffix, raw_bytes, KNOWLEDGE_POLICY)
    if not parse_res.ok:
        doc.status = KnowledgeDocument.STATUS_FAILED
        doc.progress_pct = 0
        doc.error_code = parse_res.kind or "parse_failed"
        doc.error_message = parse_res.error or "文档解析失败。"
        await session.commit()
        await session.refresh(doc)
        return doc

    meta = dict(parse_res.meta or {})
    if parse_res.warning:
        meta["warning"] = parse_res.warning
    doc.parsed_markdown = parse_res.text
    doc.parser_meta = meta
    doc.page_count = max(1, int(meta.get("page_count") or 1))
    await reindex_knowledge_document(session, doc)
    await session.commit()
    await session.refresh(doc)
    return doc
