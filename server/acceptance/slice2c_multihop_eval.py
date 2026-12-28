"""Slice 2C One-Shot Held-Out Evaluation on SHA-256 Locked 240 Items (BLIND 60 + LongMemEval-S 100 + LoCoMo 80).

Strictly evaluates ACTUAL production Slice 2C code:
- `Arm 4A (slice2c_fast, 0ms / ¥0)`: production `rank_memories_hybrid` (`RRF@40, k=20` + clean lexical)
  + production `select_recalled_memories` (`primary=0.16, secondary=0.10, max_per_session=2, diversity_min_ratio=0.35`).
- `Arm 4B (slice2c_multihop, SCMR)`: production `rank_memories_with_multihop` (`top1 < 0.20`
  zero-regex uncertainty gate -> real `deepseek-v4-flash` decomposer -> parallel sub-query
  `RRF@12 + Qwen3-Reranker` -> `0.92` damped max-score fusion) + production `select_recalled_memories`.

Compares apples-to-apples against frozen Slice 2B (`arm3_calibrated_prod`) and Legacy (`arm2_legacy_prod`)
on the EXACT same SHA-256 locked datasets with Economy (`deepseek-v4-flash` -> `qwen4-max` judge)
and Flagship (`qwen4-max` -> `deepseek-v4-pro` judge) strict cross-family heterogeneous evaluation.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://careerpilot:careerpilot_c4_local_test_pw@127.0.0.1:55432/interviewbuddy_c4_test",
)

from slice2_memory_ablation_bench import (  # noqa: E402
    CHECKPOINT_DIR,
    DOCS_BENCH_DIR,
    FIXTURE_PATH,
    PUBLIC_PATH,
    _CachedProviderEmbedder,
    _CachedProviderReranker,
    _fetch_in_domain_signals,
    _non_core_memories,
    _run_qa_and_hetero_judge_batch,
)
from slice2_memory_harness import (  # noqa: E402
    SECRETS_PATH,
    SERVER_ENV_PATH,
    BudgetLedger,
    JsonlCheckpointer,
    SignalCacheDB,
    SiliconFlowSignalClient,
    call_gateway_llm,
    cosine_sim,
    load_env_file,
    parse_json_object,
)
from slice2_memory_scoring import build_memory_item_from_dict  # noqa: E402

from app.ai.memory.long_term.multihop import MULTIHOP_DECOMPOSE_SYSTEM, rank_memories_with_multihop  # noqa: E402
from app.ai.memory.long_term.ranking import rank_memories_hybrid  # noqa: E402
from app.ai.memory.recall_gate import (  # noqa: E402
    MEMORY_DIVERSITY_MIN_RATIO,
    MEMORY_MAX_PER_SESSION,
    MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
    MEMORY_RECALL_MIN_SCORE,
    MEMORY_RECALL_SECONDARY_MIN_SCORE,
    MEMORY_RERANK_POOL_LIMIT,
    MEMORY_SHORTLIST_RRF_K,
    clean_lexical_coverage,
    extract_clean_shortlist_tokens,
    rrf_shortlist_indices,
    select_recalled_memories,
)
from app.ai.rag.knowledge_indexer import extract_query_terms  # noqa: E402
from app.ai.rag.providers import using_rag_providers  # noqa: E402


def _sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _eval_in_domain_kept(
    queries: list[dict[str, Any]],
    ranked_by_qid: dict[str, list[tuple[dict[str, Any], float]]],
    kept_by_qid: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    r1_l, r3_l, r5_l, mrr_l, ndcg_l, fos_l, avg_k = [], [], [], [], [], [], []
    ood_tp = ood_fn = ood_fp = ans_total = 0
    by_arch: dict[str, dict[str, list[float]]] = {}
    for q in queries:
        qid = q["id"]
        arch = str(q.get("archetype") or "other")
        by_arch.setdefault(arch, {"r5": [], "mrr": [], "ood": []})
        kept = kept_by_qid.get(qid) or []
        kept_ids = [int(m["id"]) for m in kept]
        avg_k.append(float(len(kept_ids)))
        if q.get("is_ood"):
            ok = 1.0 if len(kept_ids) == 0 else 0.0
            ood_tp += int(ok == 1.0)
            ood_fn += int(ok == 0.0)
            by_arch[arch]["ood"].append(ok)
            continue
        ans_total += 1
        if len(kept_ids) == 0:
            ood_fp += 1
        gids = {int(x) for x in q.get("gold_ids") or []}
        sids = {int(x) for x in q.get("stale_ids") or []}
        r1 = len(set(kept_ids[:1]) & gids) / len(gids) if gids else 1.0
        r3 = len(set(kept_ids[:3]) & gids) / len(gids) if gids else 1.0
        r5 = len(set(kept_ids[:5]) & gids) / len(gids) if gids else 1.0
        r1_l.append(r1)
        r3_l.append(r3)
        r5_l.append(r5)
        by_arch[arch]["r5"].append(r5)
        rr = next((1.0 / i for i, mid in enumerate(kept_ids, 1) if mid in gids), 0.0)
        mrr_l.append(rr)
        by_arch[arch]["mrr"].append(rr)
        import math
        dcg = sum((1.0 / math.log2(i + 2)) for i, mid in enumerate(kept_ids[:5]) if mid in gids)
        idcg = sum((1.0 / math.log2(i + 2)) for i in range(min(5, len(gids))))
        ndcg_l.append(dcg / idcg if idcg > 0 else 0.0)
        if sids and gids:
            pos = {int(m["id"]): i for i, (m, _) in enumerate(ranked_by_qid[qid])}
            bg = min((pos.get(g, 999) for g in gids), default=999)
            bs = min((pos.get(st, 999) for st in sids), default=999)
            fos_l.append(1.0 if (any(g in kept_ids for g in gids) and bg < bs) else 0.0)

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 4) if xs else 0.0

    ood_p = ood_tp / (ood_tp + ood_fp) if (ood_tp + ood_fp) > 0 else 0.0
    ood_r = ood_tp / (ood_tp + ood_fn) if (ood_tp + ood_fn) > 0 else 0.0
    ood_f1 = (2 * ood_p * ood_r / (ood_p + ood_r)) if (ood_p + ood_r) > 0 else 0.0
    r5_a, mrr_a, fos_a = _avg(r5_l), _avg(mrr_l), _avg(fos_l)
    obj = round(0.35 * r5_a + 0.25 * mrr_a + 0.20 * fos_a + 0.20 * ood_f1, 4)
    arch_out = {
        k: ({"ood_abstention_acc": _avg(v["ood"]), "n": len(v["ood"])} if v["ood"] else {"recall_at_5": _avg(v["r5"]), "mrr": _avg(v["mrr"]), "n": len(v["r5"])})
        for k, v in sorted(by_arch.items())
    }
    return {
        "primary_cutoff": MEMORY_RECALL_MIN_SCORE,
        "secondary_cutoff": MEMORY_RECALL_SECONDARY_MIN_SCORE,
        "max_per_session": MEMORY_MAX_PER_SESSION,
        "recall_at_1": _avg(r1_l),
        "recall_at_3": _avg(r3_l),
        "recall_at_5": r5_a,
        "mrr": mrr_a,
        "ndcg_at_5": _avg(ndcg_l),
        "fresh_over_stale_rate": fos_a,
        "ood_precision": round(ood_p, 4),
        "ood_recall": round(ood_r, 4),
        "ood_f1": round(ood_f1, 4),
        "false_rejection_rate": round(ood_fp / max(1, ans_total), 4),
        "avg_kept": round(sum(avg_k) / max(1, len(avg_k)), 2),
        "composite_objective": obj,
        "by_archetype": arch_out,
    }


def _eval_public_kept(
    cases: list[dict[str, Any]],
    kept_by_qid: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    import math
    r1_l, r3_l, r5_l, allev_l, mrr_l, ndcg_l, avg_k = [], [], [], [], [], [], []
    ood_tp = ood_fn = ood_fp = ans_total = 0
    by_cat: dict[str, dict[str, list[float]]] = {}
    for c in cases:
        qid = c["id"]
        cat = str(c.get("category") or "other")
        by_cat.setdefault(cat, {"r5": [], "allev": [], "mrr": [], "ood": []})
        kept = kept_by_qid.get(qid) or []
        avg_k.append(float(len(kept)))
        if c.get("is_ood"):
            ok = 1.0 if len(kept) == 0 else 0.0
            ood_tp += int(ok == 1.0)
            ood_fn += int(ok == 0.0)
            by_cat[cat]["ood"].append(ok)
            continue
        ans_total += 1
        if len(kept) == 0:
            ood_fp += 1
        is_lme = c["benchmark"] == "longmemeval_s"
        gset = set(c.get("gold_session_ids") if is_lme else c.get("gold_dia_ids") or [])
        msets = (
            [{str(m.get("session_id") or "")} & gset for m in kept]
            if is_lme
            else [set(m.get("dia_ids") or []) & gset for m in kept]
        )
        r1_l.append(1.0 if (msets and msets[0]) else 0.0)
        r3_l.append(1.0 if any(msets[:3]) else 0.0)
        r5 = 1.0 if any(msets[:5]) else 0.0
        r5_l.append(r5)
        cov = set().union(*msets[:5]) if msets else set()
        allev = len(cov) / len(gset) if gset else 1.0
        allev_l.append(allev)
        rr = next((1.0 / i for i, ms in enumerate(msets[:5], 1) if ms), 0.0)
        mrr_l.append(rr)
        seen_ev: set[str] = set()
        dcg = 0.0
        for idx, ms in enumerate(msets[:5]):
            fresh_ev = ms - seen_ev
            if fresh_ev:
                dcg += len(fresh_ev) / math.log2(idx + 2)
                seen_ev |= fresh_ev
        idcg = sum(1.0 / math.log2(i + 2) for i in range(min(5, len(gset))))
        ndcg_l.append(dcg / idcg if idcg > 0 else 0.0)
        by_cat[cat]["r5"].append(r5)
        by_cat[cat]["allev"].append(allev)
        by_cat[cat]["mrr"].append(rr)

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 4) if xs else 0.0

    ood_p = ood_tp / (ood_tp + ood_fp) if (ood_tp + ood_fp) > 0 else 0.0
    ood_r = ood_tp / (ood_tp + ood_fn) if (ood_tp + ood_fn) > 0 else 0.0
    ood_f1 = (2 * ood_p * ood_r / (ood_p + ood_r)) if (ood_p + ood_r) > 0 else 0.0
    cat_out = {
        k: (
            {"ood_abstention_acc": _avg(v["ood"]), "n": len(v["ood"])}
            if v["ood"]
            else {"hit_at_5": _avg(v["r5"]), "all_evidence_recall_at_5": _avg(v["allev"]), "mrr": _avg(v["mrr"]), "n": len(v["r5"])}
        )
        for k, v in sorted(by_cat.items())
    }
    return {
        "primary_cutoff": MEMORY_RECALL_MIN_SCORE,
        "secondary_cutoff": MEMORY_RECALL_SECONDARY_MIN_SCORE,
        "max_per_session": MEMORY_MAX_PER_SESSION,
        "hit_at_1": _avg(r1_l),
        "hit_at_3": _avg(r3_l),
        "hit_at_5": _avg(r5_l),
        "all_evidence_recall_at_5": _avg(allev_l),
        "mrr": _avg(mrr_l),
        "ndcg_at_5": _avg(ndcg_l),
        "ood_precision": round(ood_p, 4),
        "ood_recall": round(ood_r, 4),
        "ood_f1": round(ood_f1, 4),
        "false_rejection_rate": round(ood_fp / max(1, ans_total), 4),
        "avg_kept": round(sum(avg_k) / max(1, len(avg_k)), 2),
        "by_category": cat_out,
    }


def _apply_prod_gate_top5(ranked: list[tuple[dict[str, Any], float]]) -> list[dict[str, Any]]:
    kept_pairs, _ = select_recalled_memories(
        ranked,
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=5,
        max_per_session=MEMORY_MAX_PER_SESSION,
    )
    return [m for m, _ in kept_pairs]


async def run_slice2c_eval(args: argparse.Namespace) -> None:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    blind = fixture["blind_test"]
    assert _sha256_obj(blind) == fixture["blind_sha256"], "BLIND_TEST SHA-256 mismatch!"
    pub = json.loads(PUBLIC_PATH.read_text(encoding="utf-8"))
    lme_cases: list[dict[str, Any]] = pub["longmemeval_cases"]
    loc_cases: list[dict[str, Any]] = pub["locomo_cases"]
    loc_conv_mems: dict[str, list[dict[str, Any]]] = pub["locomo_conv_memories"]
    assert _sha256_obj(lme_cases) == pub["longmemeval_sha256"], "LongMemEval SHA-256 mismatch!"
    assert _sha256_obj(loc_cases) == pub["locomo_sha256"], "LoCoMo SHA-256 mismatch!"

    rsi_env = load_env_file(SECRETS_PATH)
    srv_env = load_env_file(SERVER_ENV_PATH)
    ledger = BudgetLedger()
    cache = SignalCacheDB()
    sf = SiliconFlowSignalClient(
        srv_env["SILICONFLOW_API_KEY"],
        ledger=ledger,
        cache=cache,
        concurrency=args.concurrency,
        stage="slice2c_eval_signals",
    )
    ckpt = JsonlCheckpointer(CHECKPOINT_DIR / f"slice2c_qa_{args.ckpt_tag}.jsonl")
    dec_ckpt = JsonlCheckpointer(CHECKPOINT_DIR / "slice2c_decompose_v1.jsonl")
    gw_base = rsi_env["LLM_BASE_URL"]
    gw_key = rsi_env["LLM_API_KEY"]
    dec_model = rsi_env.get("LLM_MODEL", "deepseek-v4-flash")
    dec_sem = asyncio.Semaphore(args.concurrency)

    def _make_decomposer(http_client: httpx.AsyncClient, stage: str, stats: dict[str, Any]):
        async def _decomposer(q_text: str) -> tuple[list[str], str | None]:
            stats["triggered"] += 1
            ck = hashlib.sha256(f"v1|{dec_model}|{q_text}".encode()).hexdigest()
            cached = dec_ckpt.get(ck)
            if cached is not None:
                stats["latencies_ms"].append(float(cached.get("latency_ms") or 0.0))
                subs = list(cached.get("sub_queries") or [])
                if cached.get("is_multihop") and len(subs) >= 2:
                    stats["decomposed"] += 1
                    return subs, None
                return [], None
            rec = await call_gateway_llm(
                http_client,
                base_url=gw_base,
                api_key=gw_key,
                model=dec_model,
                system_prompt=MULTIHOP_DECOMPOSE_SYSTEM,
                user_prompt=q_text,
                ledger=ledger,
                stage=stage,
                sem=dec_sem,
                max_tokens=180,
                json_mode=True,
            )
            stats["latencies_ms"].append(round(rec.latency_ms, 2))
            if not rec.ok:
                return [], f"http_err:{rec.error}"
            obj = parse_json_object(rec.content)
            is_mh = bool((obj or {}).get("is_multihop"))
            subs = [str(s).strip() for s in ((obj or {}).get("sub_queries") or []) if str(s).strip()][:3]
            dec_ckpt.put(ck, {"is_multihop": is_mh, "sub_queries": subs, "latency_ms": round(rec.latency_ms, 2)})
            if is_mh and len(subs) >= 2:
                stats["decomposed"] += 1
                return subs, None
            return [], None

        return _decomposer

    async with httpx.AsyncClient() as http_client:
        # ============================
        # PART A: BLIND_TEST (60 items)
        # ============================
        b_personas = blind["personas"]
        b_queries = blind["queries"]
        b_persona_map = {p["persona_id"]: _non_core_memories(p) for p in b_personas}
        ref_now_blind = datetime.fromisoformat(fixture["reference_now"])

        b_signals = await _fetch_in_domain_signals(b_personas, b_queries, sf, http_client)
        b_stats = {"total": len(b_queries), "triggered": 0, "decomposed": 0, "latencies_ms": []}
        b_decomposer = _make_decomposer(http_client, "slice2c_blind_decompose", b_stats)

        b_ranked_4a: dict[str, list[tuple[dict[str, Any], float]]] = {}
        b_ranked_4b: dict[str, list[tuple[dict[str, Any], float]]] = {}

        for q in b_queries:
            qid = q["id"]
            mems = b_persona_map[q["persona_id"]]
            sig_map = b_signals[qid]
            first_sig = next(iter(sig_map.values()))
            m_vecs_local = {str(m["content"]): sig_map[int(m["id"])]["m_vec"] for m in mems}
            embedder = _CachedProviderEmbedder(first_sig["q_vec"], m_vecs_local)
            reranker = _CachedProviderReranker({str(m["content"]): sig_map[int(m["id"])]["ce"] for m in mems})
            orm_rows = [build_memory_item_from_dict(m, ref_now_blind) for m in mems]
            m_by_id = {int(m["id"]): m for m in mems}

            with using_rag_providers(embedder=embedder, reranker=reranker):
                r4a = rank_memories_hybrid(orm_rows, q["query"], now=ref_now_blind)
            b_ranked_4a[qid] = [(m_by_id[int(row.id)], float(sc)) for row, sc in r4a]

            # Arm 4B via ACTUAL production `rank_memories_with_multihop`!
            # Bind loop-local snapshots cleanly (avoids B023 late-binding closure warnings).
            sub_q_cache: dict[str, tuple[list[float], dict[str, float]]] = {}

            async def _blind_sub_ranker_fetch(sq: str, _rows=orm_rows) -> list[Any]:
                del sq
                return _rows

            async def _pre_decompose_and_cache(
                q_text: str, _mems=mems, _cache=sub_q_cache
            ) -> tuple[list[str], str | None]:
                subs, err = await b_decomposer(q_text)
                if len(subs) >= 2:
                    svecs = await sf.embed_texts(http_client, subs, is_query=True)
                    docs = [str(m["content"]) for m in _mems]
                    for sq, sv in zip(subs, svecs):
                        ces = await sf.rerank_docs(http_client, sq, docs)
                        _cache[sq] = (sv, {d: float(c) for d, c in zip(docs, ces)})
                return subs, err

            def _blind_rank_call(
                rows_in,
                q_in: str,
                _orig_q=q["query"],
                _emb=embedder,
                _rr=reranker,
                _cache=sub_q_cache,
                _mvecs=m_vecs_local,
            ):
                if q_in == _orig_q:
                    with using_rag_providers(embedder=_emb, reranker=_rr):
                        return rank_memories_hybrid(rows_in, q_in, now=ref_now_blind)
                sv, cmap = _cache[q_in]
                with using_rag_providers(
                    embedder=_CachedProviderEmbedder(sv, _mvecs),
                    reranker=_CachedProviderReranker(cmap),
                ):
                    return rank_memories_hybrid(rows_in, q_in, now=ref_now_blind)

            r4b, _ = await rank_memories_with_multihop(
                orm_rows,
                q["query"],
                now=ref_now_blind,
                enable_decompose=True,
                uncertainty_ceiling=MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
                ranker_fn=_blind_rank_call,
                decomposer_fn=_pre_decompose_and_cache,
                fetch_subquery_rows_fn=_blind_sub_ranker_fetch,
            )
            b_ranked_4b[qid] = [(m_by_id[int(row.id)], float(sc)) for row, sc in r4b]

        b_kept_4a = {q["id"]: _apply_prod_gate_top5(b_ranked_4a[q["id"]]) for q in b_queries}
        b_kept_4b = {q["id"]: _apply_prod_gate_top5(b_ranked_4b[q["id"]]) for q in b_queries}
        b_ret_4a = _eval_in_domain_kept(b_queries, b_ranked_4a, b_kept_4a)
        b_ret_4b = _eval_in_domain_kept(b_queries, b_ranked_4b, b_kept_4b)
        print(
            f"BLIND RETRIEVAL | 4A: R1={b_ret_4a['recall_at_1']} R5={b_ret_4a['recall_at_5']} MRR={b_ret_4a['mrr']} OOD={b_ret_4a['ood_f1']} obj={b_ret_4a['composite_objective']} "
            f"| 4B: R1={b_ret_4b['recall_at_1']} R5={b_ret_4b['recall_at_5']} MRR={b_ret_4b['mrr']} OOD={b_ret_4b['ood_f1']} obj={b_ret_4b['composite_objective']} "
            f"(trig={b_stats['triggered']}/{b_stats['total']}, decomp={b_stats['decomposed']})"
        )

        # ==============================================================
        # PART B: PUBLIC_TEST_180 (100 LongMemEval-S + 80 LoCoMo)
        # ==============================================================
        all_pub = [*lme_cases, *loc_cases]
        all_q_texts = sorted({str(c["question"]) for c in all_pub})
        q_vecs = dict(zip(all_q_texts, await sf.embed_texts(http_client, all_q_texts, is_query=True)))
        all_m_set = {str(m["content"]) for c in lme_cases for m in c["memories"]} | {
            str(m["content"]) for mems in loc_conv_mems.values() for m in mems
        }
        all_m_texts = sorted(all_m_set)
        m_vecs = dict(zip(all_m_texts, await sf.embed_texts(http_client, all_m_texts, is_query=False)))
        print(f"Public embeddings ready (new embed calls={sf.embed_api_calls}, spend=¥{ledger.total_cny:.4f})")

        pub_stats = {
            "longmemeval_s": {"total": len(lme_cases), "triggered": 0, "decomposed": 0, "latencies_ms": []},
            "locomo": {"total": len(loc_cases), "triggered": 0, "decomposed": 0, "latencies_ms": []},
        }
        p_ranked_4a: dict[str, list[tuple[dict[str, Any], float]]] = {}
        p_ranked_4b: dict[str, list[tuple[dict[str, Any], float]]] = {}

        async def _eval_public_retrieval_case(c: dict[str, Any]) -> None:
            qid = c["id"]
            bname = c["benchmark"]
            q_str = str(c["question"])
            q_toks = extract_query_terms(q_str)
            mems = c["memories"] if bname == "longmemeval_s" else loc_conv_mems[c["conv_id"]]
            ref_iso = str(c.get("question_date") or "2023-12-31T00:00:00+00:00")
            ref_now = datetime.fromisoformat(ref_iso.replace("Z", "+00:00"))
            qv = q_vecs[q_str]

            # Production RRF(dense, clean_lex, k=20) @ Top-40 shortlist (matching ranking.py)
            clean_toks = extract_clean_shortlist_tokens(q_str, q_tokens=q_toks)
            cos_scores = [cosine_sim(qv, m_vecs[str(m["content"])]) for m in mems]
            lex_scores = [clean_lexical_coverage(q_str, str(m["content"]), precomputed=clean_toks) for m in mems]
            sl_idxs = rrf_shortlist_indices(cos_scores, lex_scores, top_n=MEMORY_RERANK_POOL_LIMIT)
            short_mems = [mems[i] for i in sl_idxs]
            ce_scores = await sf.rerank_docs(http_client, q_str, [str(m["content"]) for m in short_mems])

            orm_rows = [build_memory_item_from_dict(m, ref_now) for m in short_mems]
            m_by_id = {int(m["id"]): m for m in mems}
            emb_base = _CachedProviderEmbedder(qv, {str(m["content"]): m_vecs[str(m["content"])] for m in short_mems})
            rr_base = _CachedProviderReranker({str(m["content"]): float(ce) for m, ce in zip(short_mems, ce_scores)})

            with using_rag_providers(embedder=emb_base, reranker=rr_base):
                r4a = rank_memories_hybrid(orm_rows, q_str, now=ref_now)
            p_ranked_4a[qid] = [(m_by_id[int(row.id)], float(sc)) for row, sc in r4a[:12]]

            # Arm 4B via ACTUAL production `rank_memories_with_multihop`!
            sub_payloads: dict[str, tuple[list[Any], _CachedProviderEmbedder, _CachedProviderReranker]] = {}
            base_decomp = _make_decomposer(http_client, f"slice2c_{bname}_decompose", pub_stats[bname])

            async def _pub_decomposer(qt: str) -> tuple[list[str], str | None]:
                subs, err = await base_decomp(qt)
                if len(subs) >= 2:
                    svecs = await sf.embed_texts(http_client, subs, is_query=True)
                    for sq, sv in zip(subs, svecs):
                        sq_toks = extract_query_terms(sq)
                        sq_ctoks = extract_clean_shortlist_tokens(sq, q_tokens=sq_toks)
                        scos = [cosine_sim(sv, m_vecs[str(m["content"])]) for m in mems]
                        slex = [clean_lexical_coverage(sq, str(m["content"]), precomputed=sq_ctoks) for m in mems]
                        sidxs = rrf_shortlist_indices(scos, slex, top_n=12)
                        smems = [mems[i] for i in sidxs]
                        sces = await sf.rerank_docs(http_client, sq, [str(m["content"]) for m in smems])
                        s_orm = [build_memory_item_from_dict(m, ref_now) for m in smems]
                        s_emb = _CachedProviderEmbedder(sv, {str(m["content"]): m_vecs[str(m["content"])] for m in smems})
                        s_rr = _CachedProviderReranker({str(m["content"]): float(ce) for m, ce in zip(smems, sces)})
                        sub_payloads[sq] = (s_orm, s_emb, s_rr)
                return subs, err

            async def _fetch_sub_rows(sq: str) -> list[Any]:
                return sub_payloads[sq][0] if sq in sub_payloads else orm_rows

            def _pub_rank_call(rows_in, q_in: str):
                if q_in == q_str:
                    with using_rag_providers(embedder=emb_base, reranker=rr_base):
                        return rank_memories_hybrid(rows_in, q_in, now=ref_now)
                _, s_emb, s_rr = sub_payloads[q_in]
                with using_rag_providers(embedder=s_emb, reranker=s_rr):
                    return rank_memories_hybrid(rows_in, q_in, now=ref_now)

            r4b, _ = await rank_memories_with_multihop(
                orm_rows,
                q_str,
                now=ref_now,
                enable_decompose=True,
                uncertainty_ceiling=MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
                ranker_fn=_pub_rank_call,
                decomposer_fn=_pub_decomposer,
                fetch_subquery_rows_fn=_fetch_sub_rows,
            )
            p_ranked_4b[qid] = [(m_by_id[int(row.id)], float(sc)) for row, sc in r4b[:12]]

        t1 = time.perf_counter()
        await asyncio.gather(*(_eval_public_retrieval_case(c) for c in all_pub))
        print(f"Public retrieval ready in {time.perf_counter()-t1:.1f}s (new reranks={sf.rerank_api_calls}, spend=¥{ledger.total_cny:.4f})")

        lme_kept_4a = {c["id"]: _apply_prod_gate_top5(p_ranked_4a[c["id"]]) for c in lme_cases}
        lme_kept_4b = {c["id"]: _apply_prod_gate_top5(p_ranked_4b[c["id"]]) for c in lme_cases}
        loc_kept_4a = {c["id"]: _apply_prod_gate_top5(p_ranked_4a[c["id"]]) for c in loc_cases}
        loc_kept_4b = {c["id"]: _apply_prod_gate_top5(p_ranked_4b[c["id"]]) for c in loc_cases}

        ret_public = {
            "longmemeval_s": {
                "arm4a_slice2c_fast": _eval_public_kept(lme_cases, lme_kept_4a),
                "arm4b_slice2c_multihop": _eval_public_kept(lme_cases, lme_kept_4b),
            },
            "locomo": {
                "arm4a_slice2c_fast": _eval_public_kept(loc_cases, loc_kept_4a),
                "arm4b_slice2c_multihop": _eval_public_kept(loc_cases, loc_kept_4b),
            },
        }
        for b in ("longmemeval_s", "locomo"):
            st = pub_stats[b]
            print(f"=== {b.upper()} RETRIEVAL (trig={st['triggered']}/{st['total']}, decomp={st['decomposed']}) ===")
            for arm, m in ret_public[b].items():
                print(
                    f"  {arm}: Hit5={m['hit_at_5']} AllEv5={m['all_evidence_recall_at_5']} MRR={m['mrr']} "
                    f"OOD_F1={m['ood_f1']} FalseRej={m['false_rejection_rate']} avg_k={m['avg_kept']}"
                )

        # ==============================================================
        # PART C: Dual-Tier E2E QA + Strict Cross-Family Judge (240 items)
        # ==============================================================
        tiers = [
            ("economy_deepseek_flash", "deepseek-v4-flash", "qwen4-max"),
            ("flagship_qwen4_max", "qwen4-max", "deepseek-v4-pro"),
        ]

        def _prep_in_qa(kept_map):
            stale_m, gold_m = {}, {}
            for q in b_queries:
                qid = q["id"]
                kids = [int(m["id"]) for m in kept_map[qid]]
                if q.get("is_ood"):
                    gold_m[qid] = len(kids) == 0
                    stale_m[qid] = False
                else:
                    gids = set(q.get("gold_ids") or [])
                    sids = set(q.get("stale_ids") or [])
                    gold_m[qid] = bool(gids & set(kids))
                    pos = {mid: i for i, mid in enumerate(kids)}
                    bg = min((pos.get(g, 999) for g in gids), default=999)
                    bs = min((pos.get(st, 999) for st in sids), default=999)
                    stale_m[qid] = bool(sids and bs < bg)
            return stale_m, gold_m

        def _prep_pub_qa(cases_sub, kept_map):
            stale_m, gold_m = {}, {}
            for c in cases_sub:
                qid = c["id"]
                kept = kept_map[qid]
                if c.get("is_ood"):
                    gold_m[qid] = len(kept) == 0
                    stale_m[qid] = False
                else:
                    is_lme = c["benchmark"] == "longmemeval_s"
                    gset = set(c.get("gold_session_ids") if is_lme else c.get("gold_dia_ids") or [])
                    gold_m[qid] = any(
                        (str(m.get("session_id") or "") in gset) if is_lme else bool(set(m.get("dia_ids") or []) & gset)
                        for m in kept
                    )
                    stale_m[qid] = False
            return stale_m, gold_m

        qa_blind: dict[str, Any] = {}
        qa_public: dict[str, Any] = {"longmemeval_s": {}, "locomo": {}}

        if not args.retrieval_only:
            for arm_label, kmap in (("arm4a_slice2c_fast", b_kept_4a), ("arm4b_slice2c_multihop", b_kept_4b)):
                stale_m, gold_m = _prep_in_qa(kmap)
                for tier_key, g_mod, j_mod in tiers:
                    print(f"Running BLIND QA | {arm_label} | {tier_key}...")
                    qa_blind[f"{arm_label}__{tier_key}"] = await _run_qa_and_hetero_judge_batch(
                        dataset_label="blind_s2c",
                        cases=b_queries,
                        recalled_by_qid=kmap,
                        stale_above_gold_by_qid=stale_m,
                        gold_recalled_by_qid=gold_m,
                        arm_name=arm_label,
                        gen_model=g_mod,
                        judge_model=j_mod,
                        language="zh",
                        gw_base=gw_base,
                        gw_key=gw_key,
                        ledger=ledger,
                        http_client=http_client,
                        ckpt=ckpt,
                        concurrency=args.concurrency,
                    )

            for bname, bcases, k4a, k4b in (
                ("longmemeval_s", lme_cases, lme_kept_4a, lme_kept_4b),
                ("locomo", loc_cases, loc_kept_4a, loc_kept_4b),
            ):
                for arm_label, kmap in (("arm4a_slice2c_fast", k4a), ("arm4b_slice2c_multihop", k4b)):
                    stale_m, gold_m = _prep_pub_qa(bcases, kmap)
                    for tier_key, g_mod, j_mod in tiers:
                        print(f"Running {bname} QA | {arm_label} | {tier_key}...")
                        qa_public[bname][f"{arm_label}__{tier_key}"] = await _run_qa_and_hetero_judge_batch(
                            dataset_label=f"{bname}_s2c",
                            cases=bcases,
                            recalled_by_qid=kmap,
                            stale_above_gold_by_qid=stale_m,
                            gold_recalled_by_qid=gold_m,
                            arm_name=arm_label,
                            gen_model=g_mod,
                            judge_model=j_mod,
                            language="en",
                            gw_base=gw_base,
                            gw_key=gw_key,
                            ledger=ledger,
                            http_client=http_client,
                            ckpt=ckpt,
                            concurrency=args.concurrency,
                        )

    def _summarize_stats(st: dict[str, Any]) -> dict[str, Any]:
        lats = sorted(st["latencies_ms"])
        return {
            "total_queries": st["total"],
            "triggered_count": st["triggered"],
            "trigger_rate": round(st["triggered"] / max(1, st["total"]), 4),
            "decomposed_count": st["decomposed"],
            "decomposer_latency_p50_ms": round(statistics.median(lats), 2) if lats else 0.0,
        }

    report = {
        "benchmark": "slice2c_multihop_memory_eval_v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_locks": {
            "blind_sha256": fixture["blind_sha256"],
            "longmemeval_sha256": pub["longmemeval_sha256"],
            "locomo_sha256": pub["locomo_sha256"],
        },
        "production_params": {
            "shortlist": f"rrf_dense_clean_lex@{MEMORY_RERANK_POOL_LIMIT}",
            "shortlist_rrf_k": MEMORY_SHORTLIST_RRF_K,
            "primary_cutoff": MEMORY_RECALL_MIN_SCORE,
            "secondary_cutoff": MEMORY_RECALL_SECONDARY_MIN_SCORE,
            "max_per_session": MEMORY_MAX_PER_SESSION,
            "diversity_min_ratio": MEMORY_DIVERSITY_MIN_RATIO,
            "multihop_uncertainty_ceiling": MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
            "sub_query_damping": 0.92,
        },
        "gating_telemetry": {
            "blind_60": _summarize_stats(b_stats),
            "longmemeval_s_100": _summarize_stats(pub_stats["longmemeval_s"]),
            "locomo_80": _summarize_stats(pub_stats["locomo"]),
        },
        "retrieval": {
            "blind_60": {
                "arm4a_slice2c_fast": b_ret_4a,
                "arm4b_slice2c_multihop": b_ret_4b,
            },
            **ret_public,
        },
        "end_to_end_qa": {
            "blind_60": qa_blind,
            **qa_public,
        },
        "cumulative_byok_spend_cny": round(ledger.total_cny, 4),
    }

    out_path = Path(args.output) if args.output else (DOCS_BENCH_DIR / "slice2c-multihop-eval-20261219.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSAVED {out_path} (cumulative weekend spend=¥{ledger.total_cny:.4f})")
    for ds_name, qa_dict in (("BLIND_60", qa_blind), ("LONGMEMEVAL_100", qa_public["longmemeval_s"]), ("LOCOMO_80", qa_public["locomo"])):
        if not qa_dict:
            continue
        print(f"=== {ds_name} E2E QA ===")
        for k, v in qa_dict.items():
            print(
                f"  {k}: acc={v['overall_accuracy']} ans={v['answerable_accuracy']} ood={v['ood_abstention_accuracy']} "
                f"p50={v['latency_p50_ms']}ms cost/1k=¥{v['gen_cost_per_1k_queries_cny']} err={v['error_attribution']}"
            )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument("--retrieval-only", action="store_true")
    parser.add_argument("--ckpt-tag", type=str, default="v2")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    asyncio.run(run_slice2c_eval(args))


if __name__ == "__main__":
    main()
