"""Stage 3 RAG Cross-Encoder reranking & independent degraded refusal gating."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import logging
import math
from typing import Any

from app.ai.rag.chunking import RRF_K


logger = logging.getLogger(__name__)


LIBRARY_SOURCE_KINDS = frozenset({"library_question", "library_interview_set", "library_note"})


def _compute_idf_term_coverage(
    entry: Mapping[str, Any],
    *,
    query_terms: Sequence[str],
    term_idf: Mapping[str, float],
    total_chunks: int | None = None,
) -> float | None:
    """Compute bounded-IDF coverage over informative query terms in `[0, 1]`.

    Caps unseen (`df=0`) terms' weight at `1.2` so out-of-vocabulary colloquial bigrams do not
    monopolize the denominator, while still penalizing OOD queries whose core entities are absent.
    """
    if not query_terms:
        return None
    row = entry.get("row")
    tf_map = getattr(row, "token_freq", None)
    if not isinstance(tf_map, Mapping) or not tf_map:
        return None

    zero_df_floor = (
        math.log(1.0 + (max(1, int(total_chunks)) + 0.5) / 0.5) - 1e-3
        if total_chunks is not None and int(total_chunks) > 0
        else None
    )
    # Deduplicate overlapping 2-char CJK bigrams already covered by longer query terms
    core_terms: list[str] = []
    for t in query_terms:
        if len(t) == 2 and all("\u4e00" <= ch <= "\u9fff" for ch in t):
            if any(other != t and len(other) >= 3 and t in other for other in query_terms):
                continue
        core_terms.append(t)
    if not core_terms:
        core_terms = list(query_terms)

    total_w = 0.0
    matched_w = 0.0
    for term in core_terms:
        raw_idf = float(term_idf.get(term, 1.0))
        is_unseen = zero_df_floor is not None and raw_idf >= zero_df_floor
        w = 1.2 if is_unseen else max(0.35, min(raw_idf, 4.5))
        total_w += w
        if int(tf_map.get(term, 0)) > 0:
            matched_w += w
    if total_w <= 1e-9:
        return None
    return round(matched_w / total_w, 4)


def _apply_degraded_gate(
    fused: list[dict[str, Any]],
    *,
    use_bm25: bool,
    rag_cfg_mod: Any,
    total_chunks: int | None = None,
    query_terms: Sequence[str] = (),
    term_idf: Mapping[str, float] | None = None,
    max_rrf: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply dev-calibrated refusal & keep thresholds when Cross-Encoder is unavailable."""
    fused.sort(key=lambda x: (x["ce_score"], x["rrf_score"]), reverse=True)
    if use_bm25:
        bm25_ans = float(getattr(rag_cfg_mod, "DEGRADED_BM25_ANSWERABLE_SCORE", 2.8))
        bm25_ratio = float(getattr(rag_cfg_mod, "DEGRADED_BM25_KEEP_RATIO", 0.45))
        min_cov = float(getattr(rag_cfg_mod, "DEGRADED_BM25_MIN_TERM_COVERAGE", 0.42))
        effective_bm25_ans = bm25_ans
        if total_chunks is not None and 0 < int(total_chunks) < 10 and bm25_ans > 0.0:
            idf_scale = math.log(1.0 + (int(total_chunks) - 0.5) / 1.5) / math.log(1.0 + 9.5 / 1.5)
            effective_bm25_ans = round(bm25_ans * max(idf_scale, 0.12), 4)
        # Apply IDF-weighted coverage gate for multi-term queries (>= 3 informative terms)
        use_cov_gate = len(query_terms) >= 3 and min_cov > 0.0
        idf_map = term_idf or {}
        for e in fused:
            e["bm25_term_coverage"] = _compute_idf_term_coverage(
                e, query_terms=query_terms, term_idf=idf_map, total_chunks=total_chunks
            )
        thresholds = {
            "fallback_leg": "bm25",
            "DEGRADED_BM25_ANSWERABLE_SCORE": bm25_ans,
            "effective_DEGRADED_BM25_ANSWERABLE_SCORE": effective_bm25_ans,
            "DEGRADED_BM25_KEEP_RATIO": bm25_ratio,
            "DEGRADED_BM25_MIN_TERM_COVERAGE": min_cov if use_cov_gate else 0.0,
        }
        non_lib = [e for e in fused if str(e["row"].source_kind) not in LIBRARY_SOURCE_KINDS]
        lib_hits = [e for e in fused if str(e["row"].source_kind) in LIBRARY_SOURCE_KINDS and float(e["bm25_score"]) > 0.0]
        kept: list[dict[str, Any]] = []

        def _passes_bm25_cov(entry: Mapping[str, Any]) -> bool:
            if not use_cov_gate:
                return True
            cov = entry.get("bm25_term_coverage")
            if cov is None:
                return True
            # Very high BM25 score (strong multi-occurrence rare identifier) relaxes coverage floor slightly
            relaxed_cov = max(0.28, min_cov - 0.12) if float(entry["bm25_score"]) >= (effective_bm25_ans * 2.2) else min_cov
            return float(cov) >= relaxed_cov

        qualified_non_lib = [
            e for e in non_lib if float(e["bm25_score"]) >= effective_bm25_ans and _passes_bm25_cov(e)
        ]
        if qualified_non_lib:
            best_non_lib = max(float(e["bm25_score"]) for e in qualified_non_lib)
            keep_cutoff = max(effective_bm25_ans * 0.65, best_non_lib * bm25_ratio)
            kept.extend(
                e for e in non_lib if float(e["bm25_score"]) >= keep_cutoff and _passes_bm25_cov(e)
            )
        if lib_hits:
            lib_cutoff = max((float(e["bm25_score"]) for e in lib_hits), default=0.0) * 0.25
            kept.extend(e for e in lib_hits if float(e["bm25_score"]) >= lib_cutoff)
        kept.sort(key=lambda x: (x["ce_score"], x["rrf_score"]), reverse=True)
        return kept, thresholds

    rrf_ans = float(getattr(rag_cfg_mod, "DEGRADED_RRF_ANSWERABLE_SCORE", 0.022))
    min_dense = float(getattr(rag_cfg_mod, "DEGRADED_RRF_MIN_DENSE_SIM", 0.44))
    rrf_ratio = float(getattr(rag_cfg_mod, "DEGRADED_RRF_KEEP_RATIO", 0.45))
    bm25_ans = float(getattr(rag_cfg_mod, "DEGRADED_BM25_ANSWERABLE_SCORE", 2.8))
    min_rrf_floor = round(min(0.016, (max_rrf or (1.0 / (RRF_K + 1))) * 0.35), 6)
    thresholds = {
        "fallback_leg": "hybrid_rrf",
        "DEGRADED_RRF_ANSWERABLE_SCORE": rrf_ans,
        "DEGRADED_RRF_MIN_DENSE_SIM": min_dense,
        "DEGRADED_RRF_KEEP_RATIO": rrf_ratio,
        "DEGRADED_BM25_ANSWERABLE_SCORE": bm25_ans,
    }
    best_rrf = max((float(e["rrf_score"]) for e in fused), default=0.0)
    best_dense = max((float(e["dense_sim"]) for e in fused), default=0.0)
    best_bm25 = max((float(e["bm25_score"]) for e in fused), default=0.0)
    has_lib_match = any(
        str(e["row"].source_kind) in LIBRARY_SOURCE_KINDS
        and (float(e["bm25_score"]) > 0.0 or float(e["dense_sim"]) >= (min_dense - 0.08))
        for e in fused
    )
    if best_dense < min_dense and not (best_bm25 >= bm25_ans and best_rrf >= rrf_ans) and not has_lib_match:
        return [], thresholds
    keep_cutoff = max(best_rrf * rrf_ratio, min_rrf_floor)
    surviving = [
        e
        for e in fused
        if (
            float(e["rrf_score"]) >= keep_cutoff
            and (float(e["dense_sim"]) >= (min_dense - 0.08) or float(e["bm25_score"]) >= 1.4)
        )
        or (
            str(e["row"].source_kind) in LIBRARY_SOURCE_KINDS
            and (float(e["bm25_score"]) > 0.0 or float(e["dense_sim"]) >= (min_dense - 0.08))
        )
    ]
    return surviving, thresholds


async def run_stage3_rerank_gate(
    fused: list[dict[str, Any]],
    *,
    effective_q: str,
    active_mode: str,
    workspace_id: int,
    dense_list: list[dict[str, Any]],
    degraded_dense: bool,
    degraded_reasons: list[str],
    get_rerank_provider_fn: Any,
    rag_cfg_mod: Any,
    total_chunks: int | None = None,
    query_terms: Sequence[str] = (),
    term_idf: Mapping[str, float] | None = None,
    max_rrf: float | None = None,
    rerank_pool_limit: int | None = None,
) -> dict[str, Any]:
    """Score RRF candidates with Cross-Encoder or explicit degraded gate (no fake 1.0 ce_eff_prob)."""
    rerank_model_id = "bm25_degraded"
    degraded_rerank = False
    rerank_unavailable = False
    rerank_status = (
        "empty_candidates"
        if not fused
        else ("ok" if active_mode == "hybrid_rrf_rerank" else f"skipped_{active_mode}")
    )
    thresholds_used: dict[str, Any] = {}
    surviving_children: list[dict[str, Any]] = []
    retrieval_confidence = "none"

    if not fused:
        return {
            "surviving_children": surviving_children,
            "rerank_model_id": rerank_model_id,
            "degraded_rerank": degraded_rerank,
            "rerank_unavailable": rerank_unavailable,
            "rerank_status": rerank_status,
            "thresholds_used": thresholds_used,
            "retrieval_confidence": retrieval_confidence,
        }

    ce_cap = max(4, int(rerank_pool_limit)) if rerank_pool_limit is not None else len(fused)
    ce_pool = fused[:ce_cap]
    probs: list[float] | None = None
    if active_mode == "hybrid_rrf_rerank":
        try:
            reranker = get_rerank_provider_fn()
            rerank_model_id = reranker.model_id
            ce_texts = [str(e["row"].chunk_text)[:700] for e in ce_pool]
            probs = await reranker.rerank(effective_q, ce_texts)
        except Exception as exc:
            degraded_rerank = True
            rerank_unavailable = True
            rerank_status = "rerank_unavailable"
            rerank_model_id = "bm25_degraded"
            degraded_reasons.append(f"rerank:{type(exc).__name__}")
            logger.warning("rag_rerank_degraded_to_bm25 (%s)", type(exc).__name__)

    if probs is not None:
        fused = ce_pool
        rrf_norm_cap = max(1e-6, float(max_rrf or (1.0 / (RRF_K + 1))))
        for entry, prob in zip(fused, probs):
            ce_p = float(prob)
            ce_eff = (
                max(ce_p, min(0.18, 0.025 * float(entry["bm25_score"])))
                if (entry.get("bm25_doc_rank") == 1 and entry["bm25_score"] >= 5.2 and ce_p >= 0.008)
                else ce_p
            )
            rrf_norm = min(1.0, float(entry["rrf_score"]) / rrf_norm_cap)
            entry["ce_raw_prob"] = ce_p
            entry["ce_eff_prob"] = ce_eff
            entry["ce_score_source"] = "cross_encoder"
            entry["rerank_unavailable"] = False
            entry["ce_score"] = round(ce_eff + 0.10 * rrf_norm, 6)
        fused.sort(key=lambda x: (x["ce_score"], x["rrf_score"]), reverse=True)
        best_eff_ce = max((e["ce_eff_prob"] for e in fused), default=0.0)
        exact_catalog_hit = any(
            str(e["row"].source_kind) in {"library_question", "library_interview_set", "library_note"}
            and e["bm25_score"] >= 1.4
            and e["dense_sim"] >= 0.46
            and e["ce_raw_prob"] >= 0.006
            for e in fused[:4]
        )
        rag_thresholds = {
            "MIN_CE_ANSWERABLE_SCORE": float(rag_cfg_mod.MIN_CE_ANSWERABLE_SCORE),
            "MIN_CE_KEEP_SCORE": float(rag_cfg_mod.MIN_CE_KEEP_SCORE),
            "RELATIVE_CE_KEEP_RATIO": float(rag_cfg_mod.RELATIVE_CE_KEEP_RATIO),
        }
        try:
            from app.ai.rsi.overrides import resolve_rag_overrides

            rag_thresholds, _ = resolve_rag_overrides(rag_thresholds, workspace_id=workspace_id)
        except Exception:
            pass
        thresholds_used = dict(rag_thresholds)
        if best_eff_ce >= rag_thresholds["MIN_CE_ANSWERABLE_SCORE"] or exact_catalog_hit:
            cutoff = max(
                rag_thresholds["MIN_CE_KEEP_SCORE"],
                best_eff_ce * rag_thresholds["RELATIVE_CE_KEEP_RATIO"],
            )
            for e in fused:
                sk = str(e["row"].source_kind)
                is_library_item = sk in {"library_question", "library_interview_set", "library_note"}
                has_dual_support = e["bm25_score"] > 0.0 and e["dense_sim"] >= 0.43 and e["ce_raw_prob"] >= 0.0015
                if (
                    e["ce_eff_prob"] >= cutoff
                    or (is_library_item and has_dual_support)
                    or (e["bm25_rank"] is not None and e["bm25_rank"] <= 8 and e["dense_sim"] >= 0.45 and e["ce_raw_prob"] >= 0.002)
                ):
                    surviving_children.append(e)
            if surviving_children:
                retrieval_confidence = "high" if best_eff_ce >= 0.45 else "medium"
    else:
        use_bm25 = active_mode in {"bm25_only", "chunked_bm25"} or (degraded_dense and not dense_list)
        score_source = (
            "bm25_score"
            if use_bm25
            else ("dense_sim" if active_mode == "dense_only" else "rrf_score")
        )
        for entry in fused:
            entry["ce_eff_prob"] = None
            entry["ce_score_source"] = "rerank_unavailable" if degraded_rerank else score_source
            entry["rerank_unavailable"] = bool(rerank_unavailable)
            entry["ce_score"] = round(
                float(
                    entry["bm25_score"]
                    if use_bm25
                    else (entry["dense_sim"] if active_mode == "dense_only" else entry["rrf_score"])
                ),
                6,
            )
        if degraded_rerank:
            surviving_children, thresholds_used = _apply_degraded_gate(
                fused,
                use_bm25=use_bm25,
                rag_cfg_mod=rag_cfg_mod,
                total_chunks=total_chunks,
                query_terms=query_terms,
                term_idf=term_idf,
                max_rrf=max_rrf,
            )
            if surviving_children:
                retrieval_confidence = "lexical_only" if use_bm25 else "medium"
        else:
            surviving_children = fused
            if surviving_children:
                retrieval_confidence = "lexical_only" if use_bm25 else "medium"

    from app.platform.runtime.runtime_probes import record_rag_rerank_mode

    if not surviving_children:
        record_rag_rerank_mode("refused")
    elif probs is not None:
        record_rag_rerank_mode("cross_encoder")
    elif degraded_rerank:
        record_rag_rerank_mode("degraded_bm25" if use_bm25 else "degraded_rrf")
    else:
        record_rag_rerank_mode("skipped")

    return {
        "surviving_children": surviving_children,
        "rerank_model_id": rerank_model_id,
        "degraded_rerank": degraded_rerank,
        "rerank_unavailable": rerank_unavailable,
        "rerank_status": rerank_status,
        "thresholds_used": thresholds_used,
        "retrieval_confidence": retrieval_confidence,
    }
