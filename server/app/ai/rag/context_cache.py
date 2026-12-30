"""Stage 4 Context Packing (dedup, recency preference, token cap) & dual-tier bounded TTL LRU caches."""
from __future__ import annotations

import copy
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.knowledge_indexer.tokenizer import count_tokens

CONTEXT_DEDUP_JACCARD_THRESHOLD = 0.82
CONTEXT_RECENCY_SCORE_EPSILON = 0.05
DEFAULT_MAX_CONTEXT_TOKENS = 3600

L1_EMBED_CACHE_MAXSIZE = 512
L1_EMBED_CACHE_TTL_SECONDS = 600.0
L2_RETRIEVAL_CACHE_MAXSIZE = 256
L2_RETRIEVAL_CACHE_TTL_SECONDS = 180.0

_ALNUM_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_./+-]{1,47}", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


class _BoundedTTLLRU:
    """Thread-safe bounded in-process LRU cache with monotonic TTL expiration."""

    def __init__(self, *, maxsize: int, ttl_seconds: float):
        self._maxsize = max(1, int(maxsize))
        self._ttl = max(0.1, float(ttl_seconds))
        self._data: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    def get(self, key: Any) -> tuple[bool, Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self._misses += 1
                return False, None
            expires_at, val = entry
            if expires_at <= now:
                self._data.pop(key, None)
                self._misses += 1
                return False, None
            self._data.move_to_end(key)
            self._hits += 1
            return True, val

    def set(self, key: Any, value: Any) -> None:
        expires_at = time.monotonic() + self._ttl
        with self._lock:
            self._data[key] = (expires_at, value)
            self._data.move_to_end(key)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._data),
                "maxsize": self._maxsize,
                "hits": self._hits,
                "misses": self._misses,
            }


_L1_QUERY_EMBED_CACHE = _BoundedTTLLRU(
    maxsize=L1_EMBED_CACHE_MAXSIZE,
    ttl_seconds=L1_EMBED_CACHE_TTL_SECONDS,
)
_L2_RETRIEVAL_CACHE = _BoundedTTLLRU(
    maxsize=L2_RETRIEVAL_CACHE_MAXSIZE,
    ttl_seconds=L2_RETRIEVAL_CACHE_TTL_SECONDS,
)


def normalize_cache_query(query: str) -> str:
    return " ".join((query or "").strip().lower().split())


def l1_get_query_embedding(embed_model: str, embed_dim: int, effective_q: str) -> list[float] | None:
    key = (str(embed_model), int(embed_dim), normalize_cache_query(effective_q))
    hit, val = _L1_QUERY_EMBED_CACHE.get(key)
    return list(val) if hit and isinstance(val, list) else None


def l1_set_query_embedding(
    embed_model: str, embed_dim: int, effective_q: str, vec: Sequence[float]
) -> None:
    if not vec:
        return
    key = (str(embed_model), int(embed_dim), normalize_cache_query(effective_q))
    _L1_QUERY_EMBED_CACHE.set(key, [float(v) for v in vec])


def build_l2_cache_key(
    *,
    workspace_id: int,
    include_public: bool,
    source_kinds: Sequence[str] | None,
    document_id: int | None,
    mode: str,
    embed_model: str,
    rerank_model: str,
    corpus_fingerprint: str,
    effective_q: str,
    top_k_docs: int,
    include_debug: bool,
    max_context_tokens: int,
) -> tuple[Any, ...]:
    sk_key = tuple(sorted(str(s) for s in source_kinds)) if source_kinds else ()
    return (
        int(workspace_id),
        bool(include_public),
        sk_key,
        int(document_id) if document_id is not None else None,
        str(mode),
        str(embed_model),
        str(rerank_model),
        str(corpus_fingerprint),
        normalize_cache_query(effective_q),
        int(top_k_docs),
        bool(include_debug),
        int(max_context_tokens),
    )


def l2_get_retrieval(key: tuple[Any, ...]) -> dict[str, Any] | None:
    hit, val = _L2_RETRIEVAL_CACHE.get(key)
    return copy.deepcopy(val) if hit and isinstance(val, dict) else None


def l2_set_retrieval(key: tuple[Any, ...], response: Mapping[str, Any]) -> None:
    _L2_RETRIEVAL_CACHE.set(key, copy.deepcopy(dict(response)))


def invalidate_rag_caches(*, clear_l1: bool = True) -> None:
    """Clear L2 retrieval cache and optionally L1 query-embedding cache (e.g. on provider reset)."""
    if clear_l1:
        _L1_QUERY_EMBED_CACHE.clear()
    _L2_RETRIEVAL_CACHE.clear()


def get_rag_cache_stats() -> dict[str, dict[str, int]]:
    return {
        "l1_query_embed": _L1_QUERY_EMBED_CACHE.stats(),
        "l2_retrieval": _L2_RETRIEVAL_CACHE.stats(),
    }


async def compute_corpus_fingerprint(
    session: AsyncSession,
    *,
    workspace_id: int,
    include_public: bool,
) -> str:
    """Read-only fast corpus version fingerprint invalidating L2 cache on any doc/model change."""
    if not hasattr(session, "execute"):
        return "no-session"
    ws_clause = (
        "(workspace_id = :ws_id OR (workspace_id IS NULL AND source_kind IN ('library_question', 'library_interview_set')))"
        if include_public
        else "workspace_id = :ws_id"
    )
    doc_row = (
        await session.execute(
            text(
                "SELECT COUNT(*), COALESCE(MAX(id), 0), "
                "COALESCE(MAX(EXTRACT(EPOCH FROM updated_at)), 0), "
                "COALESCE(SUM(child_chunk_count), 0), "
                "COALESCE(SUM(hashtext(COALESCE(raw_sha256, '') || ':' || COALESCE(active_embedding_model, '') || ':' || COALESCE(status, ''))::bigint), 0) "
                f"FROM knowledge_documents WHERE {ws_clause}"
            ),
            {"ws_id": int(workspace_id)},
        )
    ).first()
    scopes = [f"ws:{int(workspace_id)}"]
    if include_public:
        scopes.append("public")
    stats_row = (
        await session.execute(
            text(
                "SELECT COALESCE(SUM(chunk_count), 0), COALESCE(SUM(total_doc_len), 0) "
                "FROM search_workspace_stats WHERE scope_key = ANY(:scopes)"
            ),
            {"scopes": scopes},
        )
    ).first()
    d_cnt, d_max_id, d_max_ts, d_chunks, d_hash = (doc_row or (0, 0, 0, 0, 0))
    s_chunks, s_len = (stats_row or (0, 0))
    return f"d:{int(d_cnt)}:{int(d_max_id)}:{float(d_max_ts):.6f}:{int(d_chunks)}:{int(d_hash)}|s:{int(s_chunks)}:{int(s_len)}"


def _text_shingles(body: str) -> frozenset[str]:
    src = (body or "").strip().lower()
    if not src:
        return frozenset()
    shingles: set[str] = set()
    for m in _ALNUM_TOKEN_RE.finditer(src):
        shingles.add(m.group(0))
    for m in _CJK_RUN_RE.finditer(src):
        run = m.group(0)
        if len(run) == 1:
            shingles.add(run)
        else:
            for idx in range(len(run) - 1):
                shingles.add(run[idx : idx + 2])
    return frozenset(shingles)


def shingle_jaccard(text_a: str, text_b: str) -> float:
    sa = _text_shingles(text_a)
    sb = _text_shingles(text_b)
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union > 0 else 0.0


def _updated_timestamp(doc_obj: Any) -> float:
    if doc_obj is None:
        return 0.0
    dt = getattr(doc_obj, "updated_at", None) or getattr(doc_obj, "created_at", None)
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    return 0.0


def _truncate_text_to_tokens(body: str, max_tokens: int) -> str:
    if max_tokens <= 0 or not body:
        return ""
    if count_tokens(body) <= max_tokens:
        return body
    lo, hi = 0, len(body)
    best = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = body[:mid].rstrip()
        with_ellipsis = (cand + "…") if cand and len(cand) < len(body) else cand
        if count_tokens(with_ellipsis) <= max_tokens:
            best = with_ellipsis
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def pack_parent_contexts(
    doc_buckets: Sequence[dict[str, Any]],
    *,
    docs_by_id: Mapping[int, Any],
    max_parents_per_doc: int,
    top_k_docs: int,
    max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS,
    dedup_jaccard_threshold: float = CONTEXT_DEDUP_JACCARD_THRESHOLD,
    recency_score_epsilon: float = CONTEXT_RECENCY_SCORE_EPSILON,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rank, deduplicate overlapping parent chunks (preferring newer docs on ties), and cap total tokens."""
    enriched: list[dict[str, Any]] = []
    for bucket in doc_buckets:
        doc_id = bucket.get("document_id")
        kdoc = docs_by_id.get(int(doc_id)) if doc_id is not None else None
        enriched.append(
            {
                **bucket,
                "_updated_ts": _updated_timestamp(kdoc),
            }
        )

    # 1. Primary sort by CE score desc, recency desc; promote strictly newer docs within CE epsilon <= 0.05
    enriched.sort(key=lambda b: (float(b["best_score"]), float(b["_updated_ts"])), reverse=True)
    recency_promotions = 0
    for i in range(len(enriched)):
        best_idx = i
        for j in range(i + 1, len(enriched)):
            score_gap = float(enriched[i]["best_score"]) - float(enriched[j]["best_score"])
            if score_gap > recency_score_epsilon:
                break
            if float(enriched[j]["_updated_ts"]) > float(enriched[best_idx]["_updated_ts"]):
                best_idx = j
        if best_idx != i:
            promoted = enriched.pop(best_idx)
            enriched.insert(i, promoted)
            recency_promotions += 1

    # 2. Cross-doc & intra-doc parent deduplication (Jaccard >= 0.82), preferring newer docs on conflict
    kept_slots: list[dict[str, Any]] = []
    dedup_dropped = 0
    dedup_replaced_with_newer = 0

    for b_idx, bucket in enumerate(enriched):
        candidates = sorted(
            bucket["parent_hits"].values(),
            key=lambda ph: float(ph["score"]),
            reverse=True,
        )[:max_parents_per_doc]
        b_ts = float(bucket["_updated_ts"])
        b_kind = str(bucket.get("source_kind") or "knowledge_doc")
        allow_cross_doc_dedup = b_kind in {"knowledge_doc", "uploaded_file"}
        for ph in candidates:
            body = str(ph.get("body") or "").strip()
            if not body:
                continue
            sh = _text_shingles(body)
            conflict_idx: int | None = None
            for k_idx, existing in enumerate(kept_slots):
                if existing["dropped"]:
                    continue
                if existing["b_idx"] != b_idx and not (
                    allow_cross_doc_dedup and existing["source_kind"] in {"knowledge_doc", "uploaded_file"}
                ):
                    continue
                if not sh or not existing["shingles"]:
                    sim = 1.0 if body == existing["body"] else 0.0
                else:
                    inter = len(sh & existing["shingles"])
                    union = len(sh | existing["shingles"])
                    sim = inter / union if union > 0 else 0.0
                if sim >= dedup_jaccard_threshold:
                    conflict_idx = k_idx
                    break
            if conflict_idx is not None:
                existing = kept_slots[conflict_idx]
                if b_ts > float(existing["updated_ts"]):
                    existing["dropped"] = True
                    dedup_replaced_with_newer += 1
                    kept_slots.append(
                        {
                            "b_idx": b_idx,
                            "source_kind": b_kind,
                            "ph": dict(ph),
                            "body": body,
                            "shingles": sh,
                            "score": float(ph["score"]),
                            "updated_ts": b_ts,
                            "dropped": False,
                        }
                    )
                else:
                    dedup_dropped += 1
            else:
                kept_slots.append(
                    {
                        "b_idx": b_idx,
                        "source_kind": b_kind,
                        "ph": dict(ph),
                        "body": body,
                        "shingles": sh,
                        "score": float(ph["score"]),
                        "updated_ts": b_ts,
                        "dropped": False,
                    }
                )

    parents_by_bucket: dict[int, list[dict[str, Any]]] = {}
    for slot in kept_slots:
        if slot["dropped"]:
            continue
        parents_by_bucket.setdefault(slot["b_idx"], []).append(slot["ph"])

    # 3. Enforce hard total context token budget while preserving top_k_docs and ascending parent order
    budget = max(256, int(max_context_tokens))
    packed_tokens = 0
    budget_truncated = False
    packed_buckets: list[dict[str, Any]] = []

    for b_idx, bucket in enumerate(enriched):
        if len(packed_buckets) >= top_k_docs:
            break
        raw_parents = parents_by_bucket.get(b_idx)
        if not raw_parents:
            continue
        raw_parents.sort(key=lambda ph: int(ph["parent_index"]))
        chosen: list[dict[str, Any]] = []
        for ph in raw_parents:
            body = str(ph.get("body") or "")
            tok = count_tokens(body)
            if packed_tokens + tok <= budget:
                chosen.append(ph)
                packed_tokens += tok
            else:
                remaining = budget - packed_tokens
                if not chosen and remaining >= 120:
                    trimmed = _truncate_text_to_tokens(body, remaining)
                    if trimmed:
                        ph_copy = dict(ph)
                        ph_copy["body"] = trimmed
                        chosen.append(ph_copy)
                        packed_tokens += count_tokens(trimmed)
                budget_truncated = True
                break
        if chosen:
            packed_buckets.append({**bucket, "_packed_parents": chosen})
        if budget_truncated and (budget - packed_tokens) < 120:
            break

    packing_stats = {
        "dedup_dropped": dedup_dropped,
        "dedup_replaced_with_newer": dedup_replaced_with_newer,
        "recency_promotions": recency_promotions,
        "packed_tokens": packed_tokens,
        "token_budget": budget,
        "budget_truncated": budget_truncated,
    }
    return packed_buckets, packing_stats


def resolve_default_prompt_version() -> str:
    try:
        from app.ai.llm.prompts import PROMPT_REGISTRY

        spec = PROMPT_REGISTRY.get("study_chat.system")
        if spec is not None and spec.bundle_version:
            return str(spec.bundle_version)
    except Exception:
        pass
    return "study-chat-system-unknown"


def build_rag_lineage(
    *,
    results: Sequence[Mapping[str, Any]],
    docs_by_id: Mapping[int, Any],
    chunker_version: str,
    embedding_model: str,
    embed_dim: int,
    rerank_model: str,
    prompt_version: str | None = None,
    chat_model: str | None = None,
) -> dict[str, Any]:
    """Assemble 4D RAG lineage snapshot (`doc_versions`, `index_version`, `prompt_version`, `chat_model`)."""
    doc_versions: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for item in results:
        raw_id = item.get("document_id")
        if raw_id is None:
            continue
        did = int(raw_id)
        if did in seen_ids:
            continue
        seen_ids.add(did)
        kdoc = docs_by_id.get(did)
        upd = getattr(kdoc, "updated_at", None) if kdoc is not None else None
        doc_versions.append(
            {
                "document_id": did,
                "title": str(getattr(kdoc, "title", None) or item.get("title") or ""),
                "raw_sha256": getattr(kdoc, "raw_sha256", None) if kdoc is not None else None,
                "updated_at": upd.isoformat() if isinstance(upd, datetime) else None,
            }
        )
    return {
        "doc_versions": doc_versions,
        "index_version": {
            "chunker_version": str(chunker_version),
            "embedding_model": str(embedding_model),
            "embed_dim": int(embed_dim),
            "rerank_model": str(rerank_model),
        },
        "prompt_version": str(prompt_version or resolve_default_prompt_version()),
        "chat_model": str(chat_model) if chat_model else None,
    }


def enrich_rag_lineage_for_trace(
    rag_diag: Mapping[str, Any] | None,
    trace: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Return a shallow copy of `rag_diag` with `rag_lineage.chat_model` and `prompt_version` filled from `trace`."""
    if not isinstance(rag_diag, Mapping):
        return None
    out = dict(rag_diag)
    lineage = dict(out.get("rag_lineage") or {}) if isinstance(out.get("rag_lineage"), Mapping) else {}
    if not lineage:
        return out
    calls = [c for c in ((trace or {}).get("calls") or []) if isinstance(c, Mapping)]
    last_call = calls[-1] if calls else {}
    chat_model = (
        last_call.get("reported_model")
        or last_call.get("requested_model")
        or (trace or {}).get("model")
        or lineage.get("chat_model")
    )
    prompt_ver = (
        last_call.get("prompt_bundle_version")
        or (trace or {}).get("prompt_bundle_version")
        or lineage.get("prompt_version")
        or resolve_default_prompt_version()
    )
    lineage["chat_model"] = str(chat_model) if chat_model else None
    lineage["prompt_version"] = str(prompt_ver)
    out["rag_lineage"] = lineage
    return out
