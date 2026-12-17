"""Stage 2 加权 MaxP 文档级 RRF 融合、Query 特征动态加权与精排候选池组装。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any

from app.models import SearchChunk

_IDENT_SIGNAL_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+|"
    r"[A-Za-z][A-Za-z0-9]*\.[A-Za-z_][A-Za-z0-9_]*|"
    r"[a-z]+[A-Z][A-Za-z0-9]*|"
    r"[A-Z]{2,}[0-9_]+[A-Z0-9_]*|"
    r"`[^`]{2,48}`|"
    r"\b(?:0x[0-9a-fA-F]+|HTTP\s*\d{3}|\d+(?:\.\d+)?(?:ms|mb|gb|kb|%))\b"
)
_COLLOQUIAL_CONCEPT_RE = re.compile(
    r"(?:怎么办|怎么解决|怎么避免|为什么会|怎么理解|通俗|原理是什么|有啥区别|怎么防止|"
    r"how\s+to\s+(?:avoid|prevent|handle|fix)|why\s+does|what\s+causes)",
    re.IGNORECASE,
)


def compute_rrf_weights(
    query: str,
    query_terms: Sequence[str],
    *,
    base_bm25_weight: float = 0.65,
    base_dense_weight: float = 0.35,
    dynamic: bool = False,
) -> tuple[float, float, str]:
    """Resolve `(bm25_weight, dense_weight, profile_label)` using static or query-feature routing."""
    wb = max(0.0, float(base_bm25_weight))
    wd = max(0.0, float(base_dense_weight))
    total = wb + wd
    if total <= 1e-9:
        wb, wd = 0.5, 0.5
    else:
        wb, wd = wb / total, wd / total

    if not dynamic:
        return round(wb, 4), round(wd, 4), "static"

    q = (query or "").strip()
    ident_hits = len(_IDENT_SIGNAL_RE.findall(q))
    has_colloquial = bool(_COLLOQUIAL_CONCEPT_RE.search(q))
    has_exact_term = any(("_" in t or "." in t or "=" in t) for t in query_terms)

    if ident_hits >= 1 or has_exact_term:
        # Exact technical parameter/code/numeric queries favor lexical precision
        adj_b = min(0.82, max(wb, 0.72))
        return round(adj_b, 4), round(1.0 - adj_b, 4), "dynamic_lexical_heavy"
    if has_colloquial and ident_hits == 0:
        # Colloquial conceptual questions benefit from higher semantic weight
        adj_d = min(0.65, max(wd, 0.55))
        return round(1.0 - adj_d, 4), round(adj_d, 4), "dynamic_semantic_heavy"
    return round(wb, 4), round(wd, 4), "dynamic_balanced"


def _row_dkey(r_obj: SearchChunk) -> tuple[str, str]:
    return (str(r_obj.source_kind), str(r_obj.source_id))


def fuse_maxp_weighted_rrf(
    *,
    bm25_list: Sequence[Mapping[str, Any]],
    dense_list: Sequence[Mapping[str, Any]],
    active_mode: str,
    rrf_k: int,
    bm25_weight: float,
    dense_weight: float,
    rerank_pool_limit: int,
    max_children_per_doc: int,
    top_k_docs: int,
    document_id: int | None = None,
    max_per_source_kind: int | None = None,
) -> list[dict[str, Any]]:
    """Fuse BM25 & Dense candidate lists using weighted MaxP document-rank RRF and build rerank pool."""
    merged: dict[int, dict[str, Any]] = {}
    bm25_doc_ranks: dict[tuple[str, str], int] = {}
    bm25_doc_seen_children: dict[tuple[str, str], int] = {}

    for rank_idx, item in enumerate(bm25_list, start=1):
        r_obj = item["row"]
        cid = int(r_obj.id)
        dk = _row_dkey(r_obj)
        if dk not in bm25_doc_ranks:
            bm25_doc_ranks[dk] = len(bm25_doc_ranks) + 1
        intra_idx = bm25_doc_seen_children.get(dk, 0)
        bm25_doc_seen_children[dk] = intra_idx + 1
        d_rank = bm25_doc_ranks[dk]
        merged[cid] = {
            "row": r_obj,
            "bm25_score": float(item["bm25_score"]),
            "bm25_rank": rank_idx,
            "bm25_doc_rank": d_rank,
            "dense_sim": 0.0,
            "dense_rank": None,
            "dense_doc_rank": None,
            "rrf_score": bm25_weight / (rrf_k + d_rank + 0.25 * intra_idx),
        }

    dense_doc_ranks: dict[tuple[str, str], int] = {}
    dense_doc_seen_children: dict[tuple[str, str], int] = {}
    for rank_idx, item in enumerate(dense_list, start=1):
        r_obj = item["row"]
        cid = int(r_obj.id)
        dk = _row_dkey(r_obj)
        if dk not in dense_doc_ranks:
            dense_doc_ranks[dk] = len(dense_doc_ranks) + 1
        intra_idx = dense_doc_seen_children.get(dk, 0)
        dense_doc_seen_children[dk] = intra_idx + 1
        d_rank = dense_doc_ranks[dk]
        rrf_contrib = dense_weight / (rrf_k + d_rank + 0.25 * intra_idx)
        if cid in merged:
            merged[cid]["dense_sim"] = float(item["dense_sim"])
            merged[cid]["dense_rank"] = rank_idx
            merged[cid]["dense_doc_rank"] = d_rank
            merged[cid]["rrf_score"] += rrf_contrib
        else:
            merged[cid] = {
                "row": r_obj,
                "bm25_score": 0.0,
                "bm25_rank": None,
                "bm25_doc_rank": None,
                "dense_sim": float(item["dense_sim"]),
                "dense_rank": rank_idx,
                "dense_doc_rank": d_rank,
                "rrf_score": rrf_contrib,
            }

    # Propagate document-level dual-leg weighted RRF bonus to each document's best child
    best_doc_rrf: dict[tuple[str, str], float] = {}
    for dk in set(bm25_doc_ranks) | set(dense_doc_ranks):
        b_rk = bm25_doc_ranks.get(dk)
        d_rk = dense_doc_ranks.get(dk)
        best_doc_rrf[dk] = (
            (bm25_weight / (rrf_k + b_rk) if b_rk else 0.0)
            + (dense_weight / (rrf_k + d_rk) if d_rk else 0.0)
        )
    for entry in merged.values():
        dk = _row_dkey(entry["row"])
        if best_doc_rrf.get(dk, 0.0) > entry["rrf_score"]:
            entry["rrf_score"] = 0.85 * best_doc_rrf[dk] + 0.15 * entry["rrf_score"]

    if active_mode in {"bm25_only", "chunked_bm25"}:
        ordered_all = sorted(merged.values(), key=lambda x: x["bm25_score"], reverse=True)
    elif active_mode == "dense_only":
        ordered_all = sorted(merged.values(), key=lambda x: x["dense_sim"], reverse=True)
    else:
        ordered_all = sorted(
            merged.values(),
            key=lambda x: (x["rrf_score"], x["bm25_score"], x["dense_sim"]),
            reverse=True,
        )

    fused: list[dict[str, Any]] = []
    if active_mode == "hybrid_rrf_rerank":
        # Keep `pool_limit` for Cross-Encoder inference budget, while preserving up to `top_k_docs`
        # so catalog lookups (`top_k_docs=24`) do not truncate hits when reranker degrades/is unconfigured.
        pool_limit = max(4, int(rerank_pool_limit), int(top_k_docs))
        if document_id is not None:
            fused = ordered_all[: min(pool_limit, 10)]
        else:
            seen_cids: set[int] = set()
            doc_counts: dict[tuple[str, str], int] = {}
            kind_counts: dict[str, int] = {}

            def _try_pin(cand: dict[str, Any], max_per_doc: int = 1, *, enforce_kind_cap: bool = True) -> bool:
                cid_val = int(cand["row"].id)
                if cid_val in seen_cids:
                    return False
                dk = _row_dkey(cand["row"])
                if doc_counts.get(dk, 0) >= max_per_doc:
                    return False
                sk = str(cand["row"].source_kind)
                if enforce_kind_cap and max_per_source_kind is not None and kind_counts.get(sk, 0) >= max_per_source_kind:
                    return False
                seen_cids.add(cid_val)
                doc_counts[dk] = doc_counts.get(dk, 0) + 1
                kind_counts[sk] = kind_counts.get(sk, 0) + 1
                fused.append(cand)
                return True

            # Prioritize top fused RRF docs first, while pinning guaranteed slots from each leg proportional to weights
            bm25_pin_quota = max(2, min(pool_limit - 2, int(round(pool_limit * max(0.35, min(0.65, bm25_weight))))))
            dense_pin_quota = max(2, min(pool_limit - bm25_pin_quota, int(round(pool_limit * max(0.25, dense_weight)))))

            # 1. Always take top-4 consensus RRF leaders first (respecting per-kind soft cap)
            for cand in ordered_all:
                if len(fused) >= min(4, pool_limit):
                    break
                _try_pin(cand, max_per_doc=1)

            # 2. Pin guaranteed distinct BM25 and Dense docs within contracted pool budget
            bm25_pinned = 0
            for it in bm25_list:
                if len(fused) >= pool_limit or bm25_pinned >= bm25_pin_quota:
                    break
                if _try_pin(merged[int(it["row"].id)], max_per_doc=1):
                    bm25_pinned += 1

            dense_pinned = 0
            for it in dense_list:
                if len(fused) >= pool_limit or dense_pinned >= dense_pin_quota:
                    break
                if _try_pin(merged[int(it["row"].id)], max_per_doc=1):
                    dense_pinned += 1

            # 3. Fill remaining distinct documents by weighted RRF score (with soft per-kind cap)
            for cand in ordered_all:
                if len(fused) >= pool_limit:
                    break
                _try_pin(cand, max_per_doc=1)

            # 3b. Soft-cap release: if other source_kinds lacked enough hits, backfill distinct docs without kind cap
            if max_per_source_kind is not None and len(fused) < pool_limit:
                for cand in ordered_all:
                    if len(fused) >= pool_limit:
                        break
                    _try_pin(cand, max_per_doc=1, enforce_kind_cap=False)

            # 4. Fill any leftover slots with complementary 2nd child chunks
            for cand in ordered_all:
                if len(fused) >= pool_limit:
                    break
                sk = str(cand["row"].source_kind)
                if sk in {"library_question", "library_interview_set"}:
                    continue
                _try_pin(cand, max_per_doc=max_children_per_doc, enforce_kind_cap=False)

            fused.sort(key=lambda x: (x["rrf_score"], x["bm25_score"], x["dense_sim"]), reverse=True)
    else:
        max_docs_ablation = max(top_k_docs * 2, 24)
        doc_counts_ab: dict[tuple[str, str], int] = {}
        seen_cids_ab: set[int] = set()
        for cand in ordered_all:
            cid_val = int(cand["row"].id)
            if cid_val in seen_cids_ab:
                continue
            dk = _row_dkey(cand["row"])
            if dk not in doc_counts_ab and len(doc_counts_ab) >= max_docs_ablation:
                continue
            if doc_counts_ab.get(dk, 0) >= max_children_per_doc:
                continue
            seen_cids_ab.add(cid_val)
            doc_counts_ab[dk] = doc_counts_ab.get(dk, 0) + 1
            fused.append(cand)
        if active_mode == "hybrid_rrf":
            fused.sort(key=lambda x: (x["rrf_score"], x["bm25_score"], x["dense_sim"]), reverse=True)

    for idx, entry in enumerate(fused, start=1):
        entry["rrf_rank"] = idx
    return fused
