"""Stage 3 RAG Cross-Encoder reranking & independent degraded refusal gating."""
from __future__ import annotations

import logging
import math
from typing import Any

from app.ai.rag.chunking import RRF_K


logger = logging.getLogger(__name__)


LIBRARY_SOURCE_KINDS = frozenset({"library_question", "library_interview_set", "library_note"})


def _apply_degraded_gate(
    fused: list[dict[str, Any]],
    *,
    use_bm25: bool,
    rag_cfg_mod: Any,
    total_chunks: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply dev-calibrated refusal & keep thresholds when Cross-Encoder is unavailable."""
    fused.sort(key=lambda x: (x["ce_score"], x["rrf_score"]), reverse=True)
    if use_bm25:
        bm25_ans = float(getattr(rag_cfg_mod, "DEGRADED_BM25_ANSWERABLE_SCORE", 2.8))
        bm25_ratio = float(getattr(rag_cfg_mod, "DEGRADED_BM25_KEEP_RATIO", 0.45))
        effective_bm25_ans = bm25_ans
        if total_chunks is not None and 0 < int(total_chunks) < 10 and bm25_ans > 0.0:
            # Tiny workspaces (<10 chunks) suffer Okapi IDF collapse (N=1,df=1 -> IDF=0.288);
            # scale the answerability floor relative to a 10-chunk corpus so literal small-corpus hits survive.
            idf_scale = math.log(1.0 + (int(total_chunks) - 0.5) / 1.5) / math.log(1.0 + 9.5 / 1.5)
            effective_bm25_ans = round(bm25_ans * max(idf_scale, 0.12), 4)
        thresholds = {
            "fallback_leg": "bm25",
            "DEGRADED_BM25_ANSWERABLE_SCORE": bm25_ans,
            "effective_DEGRADED_BM25_ANSWERABLE_SCORE": effective_bm25_ans,
            "DEGRADED_BM25_KEEP_RATIO": bm25_ratio,
        }
        non_lib = [e for e in fused if str(e["row"].source_kind) not in LIBRARY_SOURCE_KINDS]
        lib_hits = [e for e in fused if str(e["row"].source_kind) in LIBRARY_SOURCE_KINDS and float(e["bm25_score"]) > 0.0]
        kept: list[dict[str, Any]] = []
        best_non_lib = max((float(e["bm25_score"]) for e in non_lib), default=0.0)
        if best_non_lib >= effective_bm25_ans:
            keep_cutoff = best_non_lib * bm25_ratio
            kept.extend(e for e in non_lib if float(e["bm25_score"]) >= keep_cutoff)
        if lib_hits:
            # Small personal workspaces (e.g. 2-30 notes/interview sets) have flattened IDF (< 2.8).
            lib_cutoff = max((float(e["bm25_score"]) for e in lib_hits), default=0.0) * 0.25
            kept.extend(e for e in lib_hits if float(e["bm25_score"]) >= lib_cutoff)
        kept.sort(key=lambda x: (x["ce_score"], x["rrf_score"]), reverse=True)
        return kept, thresholds

    rrf_ans = float(getattr(rag_cfg_mod, "DEGRADED_RRF_ANSWERABLE_SCORE", 0.044))
    min_dense = float(getattr(rag_cfg_mod, "DEGRADED_RRF_MIN_DENSE_SIM", 0.44))
    rrf_ratio = float(getattr(rag_cfg_mod, "DEGRADED_RRF_KEEP_RATIO", 0.45))
    bm25_ans = float(getattr(rag_cfg_mod, "DEGRADED_BM25_ANSWERABLE_SCORE", 2.8))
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
    keep_cutoff = max(best_rrf * rrf_ratio, 0.020)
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

    if not fused:
        return {
            "surviving_children": surviving_children,
            "rerank_model_id": rerank_model_id,
            "degraded_rerank": degraded_rerank,
            "rerank_unavailable": rerank_unavailable,
            "rerank_status": rerank_status,
            "thresholds_used": thresholds_used,
        }

    probs: list[float] | None = None
    if active_mode == "hybrid_rrf_rerank":
        try:
            reranker = get_rerank_provider_fn()
            rerank_model_id = reranker.model_id
            ce_texts = [str(e["row"].chunk_text)[:390] for e in fused]
            probs = await reranker.rerank(effective_q, ce_texts)
        except Exception as exc:
            degraded_rerank = True
            rerank_unavailable = True
            rerank_status = "rerank_unavailable"
            rerank_model_id = "bm25_degraded"
            degraded_reasons.append(f"rerank:{type(exc).__name__}")
            logger.warning("rag_rerank_degraded_to_bm25 (%s)", type(exc).__name__)

    if probs is not None:
        max_rrf = 2.0 / (RRF_K + 1)
        for entry, prob in zip(fused, probs):
            ce_p = float(prob)
            ce_eff = (
                max(ce_p, min(0.18, 0.025 * float(entry["bm25_score"])))
                if (entry.get("bm25_doc_rank") == 1 and entry["bm25_score"] >= 5.2 and ce_p >= 0.008)
                else ce_p
            )
            rrf_norm = min(1.0, float(entry["rrf_score"]) / max_rrf)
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
            )
        else:
            surviving_children = fused

    return {
        "surviving_children": surviving_children,
        "rerank_model_id": rerank_model_id,
        "degraded_rerank": degraded_rerank,
        "rerank_unavailable": rerank_unavailable,
        "rerank_status": rerank_status,
        "thresholds_used": thresholds_used,
    }
