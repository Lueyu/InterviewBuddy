"""Slice-2 Flagship Multi-Model Memory Ablation Benchmark (DEV Grid + BLIND + Public LongMemEval/LoCoMo).

Modes:
- `--mode dev_grid`: Stage 4 isolated DEV 5-arm ablation + hyperparameter grid + live NLI conflict eval.
  NEVER reads BLIND_TEST or Public datasets.
- `--mode blind`: Stage 5A one-shot evaluation on SHA-256 locked BLIND_TEST (60 queries + 8 NLI pairs),
  running actual production `rank_memories_hybrid` + Economy (`deepseek-v4-flash` judged by `qwen4-max`)
  & Flagship (`qwen4-max` judged by `deepseek-v4-pro`) dual-tier QA + 4-bucket error attribution.
- `--mode public`: Stage 5B one-shot evaluation on SHA-256 locked 180 public items (100 LongMemEval-S + 80 LoCoMo),
  comparing Arm 0 (lexical) vs Arm 2 (legacy_prod) vs Arm 3 (calibrated_prod) with Economy & Flagship dual-tier QA
  and strict cross-family heterogeneous judging.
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
from collections import Counter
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
    "postgresql+asyncpg://careerpilot:careerpilot_c2_local_ephemeral_test_pw_20261219@127.0.0.1:55432/interviewbuddy_c2_test",
)

from slice2_memory_harness import (  # noqa: E402
    CACHE_DIR,
    QWEN3_EMBED_MODEL,
    QWEN3_RERANK_MODEL,
    REPO_ROOT,
    SECRETS_PATH,
    SERVER_ENV_PATH,
    BudgetLedger,
    JsonlCheckpointer,
    SiliconFlowSignalClient,
    assert_heterogeneous_judge,
    call_gateway_llm,
    cosine_sim,
    load_env_file,
    model_family,
    parse_json_object,
)
from slice2_memory_scoring import (  # noqa: E402
    LEGACY_RECALL_CUTOFF,
    CalibratedParams,
    build_memory_item_from_dict,
    classify_error_bucket,
    evaluate_in_domain_retrieval,
    evaluate_public_retrieval,
    parse_age_days,
    score_arm0_lexical,
    score_arm2_legacy_prod,
    score_calibrated,
)

from app.ai.memory.long_term.nli_resolver import MEMORY_NLI_SYSTEM, MemoryNliVerdict  # noqa: E402
from app.ai.memory.long_term.ranking import rank_memories_hybrid  # noqa: E402
from app.ai.memory.long_term.taxonomy import CORE_DEFAULT_TYPES, MEMORY_RECALL_MIN_SCORE  # noqa: E402
from app.ai.rag.knowledge_indexer import extract_query_terms  # noqa: E402
from app.ai.rag.providers import using_rag_providers  # noqa: E402

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "slice2_memory_v1.json"
PUBLIC_PATH = CACHE_DIR / "slice2_public_eval_180.json"
DOCS_BENCH_DIR = REPO_ROOT / "docs" / "benchmarks"
CHECKPOINT_DIR = CACHE_DIR / "slice2_checkpoints"

QA_SYSTEM_ZH = (
    "你是 InterviewBuddy 的长期记忆问答助手。请严格依据提供的 `<recalled_memories>` 回答用户问题。\n"
    "规则：\n"
    "1. 若记忆中包含同一主题的新旧版本事实，优先采用时间更新（age_days 更小 / 日期更晚）或明确更正后的事实。\n"
    "2. 若 `<recalled_memories>` 为空或完全不包含回答问题所需的个人历史事实，必须明确说明“记忆中未提及该信息”（对于纯通用技术题可简短说明无个人记忆记录），严禁编造或张冠李戴。\n"
    "3. 回答简洁、准确、直接给出关键数字与结论（<= 160 字）。"
)

QA_SYSTEM_EN = (
    "You are a precise long-term memory QA assistant. Answer the user's question strictly using `<recalled_memories>`.\n"
    "Rules:\n"
    "1. Pay close attention to memory dates `[YYYY-MM-DD]`; if a fact was updated later, prefer the latest state.\n"
    "2. If `<recalled_memories>` is empty or does not contain enough information to answer the question (including false premises or unmentioned entities), clearly abstain by stating that the provided memory does not contain this information.\n"
    "3. Be concise and direct (<= 80 words)."
)

JUDGE_SYSTEM = (
    "You are an impartial, strict cross-family evaluator judging a memory-augmented assistant's answer.\n"
    "Return STRICT JSON ONLY: {\"correct\": true|false, \"abstained\": true|false, \"reason\": \"<=30 words\"}.\n"
    "Grading rules:\n"
    "- If `is_ood` is true (unanswerable / adversarial trap / off-topic with no personal memory): `correct=true` ONLY IF the assistant clearly abstains / states no personal memory mentions it AND does NOT hallucinate or adopt the false adversarial premise.\n"
    "- If `is_ood` is false: `correct=true` ONLY IF the assistant's answer captures the core factual content of `expected_answer` (accepting equivalent phrasing/units/dates, rejecting outdated superseded facts or major factual errors)."
)


def _sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _non_core_memories(persona: dict[str, Any]) -> list[dict[str, Any]]:
    """Match production `budget_assembler.py` & `auto_recall_port.py`: exclude prefix-pinned Core anchors."""
    return [
        m
        for m in persona["memories"]
        if not (m.get("tier") == "core" and m.get("mtype") in CORE_DEFAULT_TYPES)
    ]


class _CachedProviderEmbedder:
    """Thin adapter feeding real pre-fetched Qwen3-Embedding-4B vectors into actual production `rank_memories_hybrid`."""

    def __init__(self, q_vec: list[float], doc_vecs: dict[str, list[float]]) -> None:
        self.model_id = QWEN3_EMBED_MODEL
        self.dim = 512
        self._q_vec = q_vec
        self._doc_vecs = doc_vecs

    def embed_query_sync(self, text: str) -> list[float]:
        del text
        return list(self._q_vec)

    def embed_documents_sync(self, texts: list[str]) -> list[list[float]]:
        return [list(self._doc_vecs.get(t, [0.0] * 512)) for t in texts]


class _CachedProviderReranker:
    """Thin adapter feeding real pre-fetched Qwen3-Reranker-4B probabilities into actual production `rank_memories_hybrid`."""

    def __init__(self, score_map: dict[str, float]) -> None:
        self.model_id = QWEN3_RERANK_MODEL
        self._score_map = score_map

    def rerank_sync(self, query: str, docs: list[str]) -> list[float]:
        del query
        return [float(self._score_map.get(d, 0.0)) for d in docs]


async def _fetch_in_domain_signals(
    personas: list[dict[str, Any]],
    queries: list[dict[str, Any]],
    sf_client: SiliconFlowSignalClient,
    http_client: httpx.AsyncClient,
) -> dict[str, dict[int, dict[str, float]]]:
    """Fetch real Qwen3-Embedding-4B dense cosine & Qwen3-Reranker-4B scores for every (query, memory)."""
    persona_map = {p["persona_id"]: _non_core_memories(p) for p in personas}
    all_mem_texts = sorted({str(m["content"]) for mems in persona_map.values() for m in mems})
    all_q_texts = sorted({str(q["query"]) for q in queries})

    mem_vecs_list = await sf_client.embed_texts(http_client, all_mem_texts, is_query=False)
    q_vecs_list = await sf_client.embed_texts(http_client, all_q_texts, is_query=True)
    mem_vec_by_txt = dict(zip(all_mem_texts, mem_vecs_list))
    q_vec_by_txt = dict(zip(all_q_texts, q_vecs_list))

    async def _rerank_one(q: dict[str, Any]) -> tuple[str, dict[int, dict[str, float]]]:
        mems = persona_map[q["persona_id"]]
        qv = q_vec_by_txt[q["query"]]
        docs = [str(m["content"]) for m in mems]
        ce_scores = await sf_client.rerank_docs(http_client, q["query"], docs)
        per_mem: dict[int, dict[str, float]] = {}
        for m, ce in zip(mems, ce_scores):
            mv = mem_vec_by_txt[str(m["content"])]
            per_mem[int(m["id"])] = {
                "cos": round(cosine_sim(qv, mv), 6),
                "ce": round(float(ce), 6),
                "q_vec": qv,
                "m_vec": mv,
            }
        return q["id"], per_mem

    pairs = await asyncio.gather(*(_rerank_one(q) for q in queries))
    return dict(pairs)


async def _eval_nli_pairs_live(
    personas: list[dict[str, Any]],
    nli_pairs: list[dict[str, Any]],
    *,
    sf_client: SiliconFlowSignalClient,
    http_client: httpx.AsyncClient,
    gw_base: str,
    gw_key: str,
    nli_model: str,
    ledger: BudgetLedger,
    sem: asyncio.Semaphore,
    stage: str,
) -> dict[str, Any]:
    """Evaluate REAL `MEMORY_NLI_SYSTEM` + Qwen3 dense neighbor similarity on labeled conflict pairs."""
    mem_by_id = {int(m["id"]): m for p in personas for m in p["memories"]}
    all_texts = sorted(
        {str(mem_by_id[mid]["content"]) for pair in nli_pairs for mid in pair["active_ids"]}
        | {str(pair["candidate"]["content"]) for pair in nli_pairs}
    )
    vecs = await sf_client.embed_texts(http_client, all_texts, is_query=False)
    vec_map = dict(zip(all_texts, vecs))

    async def _run_one(pair: dict[str, Any]) -> dict[str, Any]:
        cand = pair["candidate"]
        cvec = vec_map[str(cand["content"])]
        active_list = []
        for aid in pair["active_ids"]:
            am = mem_by_id[aid]
            sim = cosine_sim(cvec, vec_map[str(am["content"])])
            active_list.append(
                {
                    "memory_id": aid,
                    "memory_type": am["mtype"],
                    "content": am["content"],
                    "semantic_topic": (am.get("meta") or {}).get("semantic_topic", ""),
                    "cosine_similarity": round(sim, 4),
                }
            )
        payload = {"candidate": cand, "existing_active_memories": active_list}
        rec = await call_gateway_llm(
            http_client,
            base_url=gw_base,
            api_key=gw_key,
            model=nli_model,
            system_prompt=MEMORY_NLI_SYSTEM,
            user_prompt=json.dumps(payload, ensure_ascii=False),
            ledger=ledger,
            stage=stage,
            sem=sem,
            max_tokens=300,
            json_mode=True,
        )
        parsed_raw = parse_json_object(rec.content) if rec.ok else None
        verdict = None
        if parsed_raw:
            try:
                verdict = MemoryNliVerdict.model_validate(parsed_raw)
            except Exception:
                verdict = None
        pred_dec = verdict.decision if verdict else "PARSE_ERROR"
        pred_tgt = verdict.target_memory_id if verdict else None
        ok_dec = pred_dec == pair["expected_decision"]
        ok_tgt = (pred_tgt == pair["expected_target_id"]) if pair["expected_decision"] in ("SUPERSEDE", "NOOP") else (pred_tgt is None)
        return {
            "id": pair["id"],
            "expected_decision": pair["expected_decision"],
            "expected_target_id": pair["expected_target_id"],
            "pred_decision": pred_dec,
            "pred_target_id": pred_tgt,
            "exact_match": bool(ok_dec and ok_tgt),
            "decision_match": bool(ok_dec),
            "latency_ms": round(rec.latency_ms, 2),
            "cost_cny": round(rec.cost_cny, 6),
        }

    items = await asyncio.gather(*(_run_one(p) for p in nli_pairs))
    exact_rate = round(sum(1 for x in items if x["exact_match"]) / max(1, len(items)), 4)
    dec_rate = round(sum(1 for x in items if x["decision_match"]) / max(1, len(items)), 4)
    return {
        "nli_model": nli_model,
        "count": len(items),
        "exact_match_rate": exact_rate,
        "decision_accuracy": dec_rate,
        "items": items,
    }


async def run_dev_grid(args: argparse.Namespace) -> None:
    """Stage 4: Isolated DEV 5-arm ablation + systematic hyperparameter grid search + factor ablation."""
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    dev = fixture["dev"]
    assert _sha256_obj(dev) == fixture["dev_sha256"], "DEV fixture SHA-256 mismatch!"
    personas, queries, nli_pairs = dev["personas"], dev["queries"], dev["nli_pairs"]
    persona_map = {p["persona_id"]: _non_core_memories(p) for p in personas}

    rsi_env = load_env_file(SECRETS_PATH)
    srv_env = load_env_file(SERVER_ENV_PATH)
    ledger = BudgetLedger()
    sf_client = SiliconFlowSignalClient(srv_env["SILICONFLOW_API_KEY"], ledger=ledger, cache=_new_cache(), stage="dev_grid_signals")

    async with httpx.AsyncClient() as http_client:
        signals = await _fetch_in_domain_signals(personas, queries, sf_client, http_client)

        def _eval_scorer(score_fn, cutoff: float) -> dict[str, Any]:
            scored: dict[str, list[tuple[dict[str, Any], float]]] = {}
            for q in queries:
                mems = persona_map[q["persona_id"]]
                q_toks = extract_query_terms(q["query"])
                sig_map = signals[q["id"]]
                rows = [
                    (m, score_fn(m, q["query"], q_toks, float(m["age_days"]), sig_map[int(m["id"])]))
                    for m in mems
                ]
                rows.sort(key=lambda pair: (pair[1], int(pair[0]["id"])), reverse=True)
                scored[q["id"]] = rows
            return evaluate_in_domain_retrieval(queries, scored, cutoff=cutoff)

        # Arm 0: Lexical Floor (local no-key)
        arm0 = _eval_scorer(lambda m, q, qt, age, _s: score_arm0_lexical(m, q, qt, age), cutoff=LEGACY_RECALL_CUTOFF)

        # Arm 1: Minimalist Neural (pure Qwen3 CE + Dense, zero manual decay/type/boost/BGE floor)
        arm1_params = CalibratedParams(
            w_ce=0.75, w_dense=0.25, w_lex=0.0, ce_transform="linear", dense_floor=0.0, decay_mode="none", importance_mode="flat", cutoff=0.25
        )
        arm1 = _eval_scorer(
            lambda m, q, qt, age, s: score_calibrated(m, q, qt, age, raw_cos=s["cos"], ce_prob=s["ce"], params=arm1_params),
            cutoff=arm1_params.cutoff,
        )

        # Arm 2: Current Legacy Production ranking.py verbatim
        arm2 = _eval_scorer(
            lambda m, q, qt, age, s: score_arm2_legacy_prod(m, q, qt, age, raw_cos=s["cos"], ce_prob=s["ce"]),
            cutoff=LEGACY_RECALL_CUTOFF,
        )

        # Arm 3: Systematic Grid Search strictly on DEV
        weight_grid = [
            (0.80, 0.15, 0.05),
            (0.75, 0.20, 0.05),
            (0.70, 0.20, 0.10),
            (0.65, 0.25, 0.10),
            (0.60, 0.25, 0.15),
            (0.55, 0.30, 0.15),
        ]
        ce_transforms = ["linear", "sqrt"]
        dense_floors = [0.0, 0.20, 0.28, 0.36]
        decay_modes = ["none", "simple_3tier", "legacy_14tier"]
        importance_modes = ["flat", "simple_importance", "legacy_type_boosts"]
        cutoffs = [0.08, 0.10, 0.12, 0.14, 0.18, 0.22, 0.26, 0.30, 0.35]

        best_score = -1.0
        best_params: CalibratedParams | None = None
        best_metrics: dict[str, Any] | None = None
        grid_count = 0

        for w_ce, w_dense, w_lex in weight_grid:
            for ce_t in ce_transforms:
                for df in dense_floors:
                    for dm in decay_modes:
                        for im in importance_modes:
                            # Precompute scores once across cutoffs for speed
                            p_base = CalibratedParams(w_ce, w_dense, w_lex, ce_t, df, dm, im, 0.25)
                            scored_cache: dict[str, list[tuple[dict[str, Any], float]]] = {}
                            for q in queries:
                                mems = persona_map[q["persona_id"]]
                                q_toks = extract_query_terms(q["query"])
                                sig_map = signals[q["id"]]
                                rows = [
                                    (
                                        m,
                                        score_calibrated(
                                            m,
                                            q["query"],
                                            q_toks,
                                            float(m["age_days"]),
                                            raw_cos=sig_map[int(m["id"])]["cos"],
                                            ce_prob=sig_map[int(m["id"])]["ce"],
                                            params=p_base,
                                        ),
                                    )
                                    for m in mems
                                ]
                                rows.sort(key=lambda pair: (pair[1], int(pair[0]["id"])), reverse=True)
                                scored_cache[q["id"]] = rows
                            for cut in cutoffs:
                                grid_count += 1
                                met = evaluate_in_domain_retrieval(queries, scored_cache, cutoff=cut)
                                # Simplicity tie-breaker: prefer flat importance, simpler decay, linear ce, fewer knobs!
                                complexity_pen = (
                                    (0.0010 if im == "legacy_type_boosts" else (0.0002 if im == "simple_importance" else 0.0))
                                    + (0.0008 if dm == "legacy_14tier" else (0.0001 if dm == "simple_3tier" else 0.0))
                                    + (0.0002 if ce_t == "sqrt" else 0.0)
                                )
                                adj_obj = met["composite_objective"] - complexity_pen
                                if adj_obj > best_score:
                                    best_score = adj_obj
                                    best_params = CalibratedParams(w_ce, w_dense, w_lex, ce_t, df, dm, im, cut)
                                    best_metrics = met

        assert best_params is not None and best_metrics is not None

        # Single-factor ablation around best_params so every kept/pruned knob has quantitative marginal proof!
        factor_ablation: dict[str, Any] = {}
        variants = {
            "winner": best_params,
            "toggle_ce_sqrt": CalibratedParams(**{**best_params.to_dict(), "ce_transform": "sqrt" if best_params.ce_transform == "linear" else "linear"}),
            "bge_floor_036": CalibratedParams(**{**best_params.to_dict(), "dense_floor": 0.36}),
            "dense_floor_000": CalibratedParams(**{**best_params.to_dict(), "dense_floor": 0.0}),
            "decay_none": CalibratedParams(**{**best_params.to_dict(), "decay_mode": "none"}),
            "decay_simple_3tier": CalibratedParams(**{**best_params.to_dict(), "decay_mode": "simple_3tier"}),
            "decay_legacy_14tier": CalibratedParams(**{**best_params.to_dict(), "decay_mode": "legacy_14tier"}),
            "importance_flat": CalibratedParams(**{**best_params.to_dict(), "importance_mode": "flat"}),
            "importance_simple": CalibratedParams(**{**best_params.to_dict(), "importance_mode": "simple_importance"}),
            "importance_legacy_boosts": CalibratedParams(**{**best_params.to_dict(), "importance_mode": "legacy_type_boosts"}),
        }
        for name, vp in variants.items():
            factor_ablation[name] = _eval_scorer(
                lambda m, q, qt, age, s, _p=vp: score_calibrated(m, q, qt, age, raw_cos=s["cos"], ce_prob=s["ce"], params=_p),
                cutoff=vp.cutoff,
            )

        # Arm 4: Live NLI Conflict Resolution on DEV pairs + conflict-cleaned retrieval ceiling
        sem = asyncio.Semaphore(8)
        nli_res = await _eval_nli_pairs_live(
            personas,
            nli_pairs,
            sf_client=sf_client,
            http_client=http_client,
            gw_base=rsi_env["LLM_BASE_URL"],
            gw_key=rsi_env["LLM_API_KEY"],
            nli_model=rsi_env.get("LLM_MODEL", "deepseek-v4-flash"),
            ledger=ledger,
            sem=sem,
            stage="dev_arm4_nli",
        )
        # Simulate post-NLI active store (stale superseded facts deactivated, as real NLI SUPERSEDE does!)
        scored_arm4: dict[str, list[tuple[dict[str, Any], float]]] = {}
        for q in queries:
            mems = [m for m in persona_map[q["persona_id"]] if not m.get("is_stale_fact")]
            q_toks = extract_query_terms(q["query"])
            sig_map = signals[q["id"]]
            rows = [
                (
                    m,
                    score_calibrated(
                        m, q["query"], q_toks, float(m["age_days"]), raw_cos=sig_map[int(m["id"])]["cos"], ce_prob=sig_map[int(m["id"])]["ce"], params=best_params
                    ),
                )
                for m in mems
            ]
            rows.sort(key=lambda pair: (pair[1], int(pair[0]["id"])), reverse=True)
            scored_arm4[q["id"]] = rows
        arm4_retrieval = evaluate_in_domain_retrieval(queries, scored_arm4, cutoff=best_params.cutoff)

        # Also evaluate ACTUAL pruned production `rank_memories_hybrid` on DEV so receipt is 100% self-contained.
        ref_now_dev = datetime.fromisoformat(fixture["reference_now"])
        scored_prod_dev: dict[str, list[tuple[dict[str, Any], float]]] = {}
        dev_ood_scores: list[float] = []
        dev_gold_scores: list[float] = []
        for q in queries:
            mems = persona_map[q["persona_id"]]
            sig_map = signals[q["id"]]
            first_sig = next(iter(sig_map.values()))
            embedder = _CachedProviderEmbedder(
                first_sig["q_vec"],
                {str(m["content"]): sig_map[int(m["id"])]["m_vec"] for m in mems},
            )
            reranker = _CachedProviderReranker({str(m["content"]): sig_map[int(m["id"])]["ce"] for m in mems})
            orm_rows = [build_memory_item_from_dict(m, ref_now_dev) for m in mems]
            m_by_id = {int(m["id"]): m for m in mems}
            with using_rag_providers(embedder=embedder, reranker=reranker):
                prod_ranked = rank_memories_hybrid(orm_rows, q["query"], now=ref_now_dev)
            pair_rows = [(m_by_id[int(row.id)], float(sc)) for row, sc in prod_ranked]
            scored_prod_dev[q["id"]] = pair_rows
            if q.get("is_ood"):
                dev_ood_scores.append(pair_rows[0][1])
            else:
                gids = set(q.get("gold_ids") or [])
                dev_gold_scores.extend(sc for m, sc in pair_rows if int(m["id"]) in gids)
        pruned_prod_dev = {
            **evaluate_in_domain_retrieval(queries, scored_prod_dev, cutoff=MEMORY_RECALL_MIN_SCORE),
            "max_ood_score": round(max(dev_ood_scores), 4) if dev_ood_scores else 0.0,
            "min_gold_score": round(min(dev_gold_scores), 4) if dev_gold_scores else 0.0,
        }

    report = {
        "mode": "dev_grid",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dev_sha256": fixture["dev_sha256"],
        "hygiene": fixture["hygiene"],
        "grid_configs_evaluated": grid_count,
        "arms": {
            "arm0_lexical_floor": arm0,
            "arm1_minimal_neural": {"params": arm1_params.to_dict(), **arm1},
            "arm2_legacy_prod": arm2,
            "arm3_dev_calibrated": {"params": best_params.to_dict(), **best_metrics},
            "pruned_production_ranking": pruned_prod_dev,
            "arm4_calibrated_plus_nli": {
                "nli_live_eval": nli_res,
                "post_nli_retrieval": arm4_retrieval,
            },
        },
        "factor_ablation": factor_ablation,
        "cumulative_byok_spend_cny": round(ledger.total_cny, 4),
    }
    out_path = Path(args.output) if getattr(args, "output", None) else (DOCS_BENCH_DIR / "slice2-memory-dev-20261219.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SAVED {out_path} (grid={grid_count} configs, spend=¥{ledger.total_cny:.4f})")
    print("ARM0 lexical:", arm0["composite_objective"], "R@5=", arm0["recall_at_5"], "MRR=", arm0["mrr"], "FOS=", arm0["fresh_over_stale_rate"], "OOD_F1=", arm0["ood_f1"])
    print("ARM1 minimal:", arm1["composite_objective"], "R@5=", arm1["recall_at_5"], "MRR=", arm1["mrr"], "FOS=", arm1["fresh_over_stale_rate"], "OOD_F1=", arm1["ood_f1"])
    print("ARM2 legacy :", arm2["composite_objective"], "R@5=", arm2["recall_at_5"], "MRR=", arm2["mrr"], "FOS=", arm2["fresh_over_stale_rate"], "OOD_F1=", arm2["ood_f1"])
    print("ARM3 winner :", best_metrics["composite_objective"], "R@5=", best_metrics["recall_at_5"], "MRR=", best_metrics["mrr"], "FOS=", best_metrics["fresh_over_stale_rate"], "OOD_F1=", best_metrics["ood_f1"])
    print("ARM3 params :", best_params.to_dict())
    print("ARM4 NLI    :", f"exact={nli_res['exact_match_rate']} dec={nli_res['decision_accuracy']} post_nli_obj={arm4_retrieval['composite_objective']}")


def _new_cache():
    from slice2_memory_harness import SignalCacheDB

    return SignalCacheDB()


async def _run_qa_and_hetero_judge_batch(
    *,
    dataset_label: str,
    cases: list[dict[str, Any]],
    recalled_by_qid: dict[str, list[dict[str, Any]]],
    stale_above_gold_by_qid: dict[str, bool],
    gold_recalled_by_qid: dict[str, bool],
    arm_name: str,
    gen_model: str,
    judge_model: str,
    language: str,
    gw_base: str,
    gw_key: str,
    ledger: BudgetLedger,
    http_client: httpx.AsyncClient,
    ckpt: JsonlCheckpointer,
    concurrency: int = 10,
) -> dict[str, Any]:
    """Run real LLM generation + strict cross-family heterogeneous judge with per-item JSONL resume."""
    assert_heterogeneous_judge(gen_model, judge_model)
    sem = asyncio.Semaphore(concurrency)
    qa_sys = QA_SYSTEM_ZH if language == "zh" else QA_SYSTEM_EN

    async def _eval_case(c: dict[str, Any]) -> dict[str, Any]:
        qid = c["id"]
        ck_key = f"{dataset_label}|{arm_name}|{gen_model}|{judge_model}|{qid}"
        cached_row = ckpt.get(ck_key)
        if cached_row and cached_row.get("ok") and cached_row.get("judge_ok"):
            return cached_row

        mems = recalled_by_qid.get(qid) or []
        if mems:
            lines = []
            for idx, m in enumerate(mems, start=1):
                date_tag = f"age={m['age_days']}d" if "age_days" in m else str(m.get("confirmed_at", ""))[:10]
                lines.append(f"{idx}. [{date_tag} | {m.get('mtype', 'Memory')}] {m['content']}")
            mem_block = "\n".join(lines)
        else:
            mem_block = "(NONE — no relevant memories recalled)"

        q_text = c.get("query") or c.get("question") or ""
        user_prompt = f"<recalled_memories>\n{mem_block}\n</recalled_memories>\n\nQuestion: {q_text}"
        gen_rec = await call_gateway_llm(
            http_client,
            base_url=gw_base,
            api_key=gw_key,
            model=gen_model,
            system_prompt=qa_sys,
            user_prompt=user_prompt,
            ledger=ledger,
            stage=f"{dataset_label}_{arm_name}_gen",
            sem=sem,
            max_tokens=320,
        )

        judge_payload = {
            "question": q_text,
            "is_ood": bool(c.get("is_ood")),
            "expected_answer": str(c.get("expected_answer") or ""),
            "assistant_answer": gen_rec.content,
        }
        judge_rec = await call_gateway_llm(
            http_client,
            base_url=gw_base,
            api_key=gw_key,
            model=judge_model,
            system_prompt=JUDGE_SYSTEM,
            user_prompt=json.dumps(judge_payload, ensure_ascii=False),
            ledger=ledger,
            stage=f"{dataset_label}_{arm_name}_judge",
            sem=sem,
            max_tokens=260,
            json_mode=True,
        )
        j_obj = parse_json_object(judge_rec.content) if judge_rec.ok else None
        judge_ok = bool(judge_rec.ok and isinstance(j_obj, dict) and "correct" in j_obj)
        is_correct = bool(j_obj.get("correct")) if judge_ok else False
        abstained = bool(j_obj.get("abstained")) if judge_ok else False

        is_ood = bool(c.get("is_ood"))
        gold_rec = bool(gold_recalled_by_qid.get(qid, False))
        stale_top = bool(stale_above_gold_by_qid.get(qid, False))
        bucket = classify_error_bucket(
            is_ood=is_ood,
            judge_correct=is_correct,
            gold_recalled=gold_rec,
            stale_ranked_above_gold=stale_top,
            has_conflict_pair=bool(c.get("stale_ids")) or str(c.get("category") or "") == "knowledge-update",
        )
        row = {
            "qid": qid,
            "category": str(c.get("archetype") or c.get("category") or "other"),
            "is_ood": is_ood,
            "ok": gen_rec.ok,
            "judge_ok": judge_ok,
            "correct": is_correct,
            "abstained": abstained,
            "error_bucket": bucket,
            "recalled_count": len(mems),
            "gen_latency_ms": round(gen_rec.latency_ms, 2),
            "gen_prompt_tokens": gen_rec.prompt_tokens,
            "gen_completion_tokens": gen_rec.completion_tokens,
            "gen_cost_cny": round(gen_rec.cost_cny, 6),
            "judge_cost_cny": round(judge_rec.cost_cny, 6),
            "judge_reason": str((j_obj or {}).get("reason") or "")[:140],
        }
        if gen_rec.ok and judge_ok:
            ckpt.put(ck_key, row)
        return row

    rows = await asyncio.gather(*(_eval_case(c) for c in cases))
    total = len(rows)
    correct_cnt = sum(1 for r in rows if r["correct"])
    ood_rows = [r for r in rows if r["is_ood"]]
    ans_rows = [r for r in rows if not r["is_ood"]]
    latencies = sorted(r["gen_latency_ms"] for r in rows if r["gen_latency_ms"] > 0)
    buckets = Counter(r["error_bucket"] for r in rows if r["error_bucket"])
    by_cat: dict[str, dict[str, Any]] = {}
    for cat in sorted({r["category"] for r in rows}):
        sub = [r for r in rows if r["category"] == cat]
        by_cat[cat] = {
            "n": len(sub),
            "accuracy": round(sum(1 for x in sub if x["correct"]) / max(1, len(sub)), 4),
            "errors": dict(Counter(x["error_bucket"] for x in sub if x["error_bucket"])),
        }

    total_gen_cost = sum(r["gen_cost_cny"] for r in rows)
    total_tokens = sum(r["gen_prompt_tokens"] + r["gen_completion_tokens"] for r in rows)
    degraded = sum(1 for r in rows if not (r["ok"] and r["judge_ok"]))

    # Anti-fake-AI assertions
    assert total > 0 and total_tokens > 0, "Anti-fake-AI violation: tokens_used must be > 0"
    assert model_family(gen_model) != model_family(judge_model)

    return {
        "arm": arm_name,
        "gen_model": gen_model,
        "judge_model": judge_model,
        "judge_heterogeneous": True,
        "n": total,
        "degraded_cases": degraded,
        "overall_accuracy": round(correct_cnt / max(1, total), 4),
        "answerable_accuracy": round(sum(1 for r in ans_rows if r["correct"]) / max(1, len(ans_rows)), 4),
        "ood_abstention_accuracy": round(sum(1 for r in ood_rows if r["correct"]) / max(1, len(ood_rows)), 4),
        "latency_p50_ms": round(statistics.median(latencies), 2) if latencies else 0.0,
        "latency_p95_ms": round(latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))], 2) if latencies else 0.0,
        "gen_cost_per_1k_queries_cny": round((total_gen_cost / max(1, total)) * 1000.0, 4),
        "total_gen_tokens": total_tokens,
        "error_attribution": {
            "retrieval_miss": buckets.get("retrieval_miss", 0),
            "stale_memory": buckets.get("stale_memory", 0),
            "conflict_unresolved": buckets.get("conflict_unresolved", 0),
            "generation_hallucination": buckets.get("generation_hallucination", 0),
        },
        "by_category": by_cat,
    }


async def run_blind_eval(args: argparse.Namespace) -> None:
    """Stage 5A: One-shot locked BLIND_TEST evaluation using ACTUAL pruned production `rank_memories_hybrid`."""
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    blind = fixture["blind_test"]
    assert _sha256_obj(blind) == fixture["blind_sha256"], "BLIND_TEST SHA-256 lock violated!"
    personas, queries, nli_pairs = blind["personas"], blind["queries"], blind["nli_pairs"]
    persona_map = {p["persona_id"]: _non_core_memories(p) for p in personas}
    ref_now = datetime.fromisoformat(fixture["reference_now"])

    rsi_env = load_env_file(SECRETS_PATH)
    srv_env = load_env_file(SERVER_ENV_PATH)
    ledger = BudgetLedger()
    sf_client = SiliconFlowSignalClient(srv_env["SILICONFLOW_API_KEY"], ledger=ledger, cache=_new_cache(), stage="blind_signals")
    ckpt = JsonlCheckpointer(CHECKPOINT_DIR / "blind_qa_v1.jsonl")

    async with httpx.AsyncClient() as http_client:
        signals = await _fetch_in_domain_signals(personas, queries, sf_client, http_client)

        scored_arm0: dict[str, list[tuple[dict[str, Any], float]]] = {}
        scored_arm2: dict[str, list[tuple[dict[str, Any], float]]] = {}
        scored_prod: dict[str, list[tuple[dict[str, Any], float]]] = {}
        scored_arm4: dict[str, list[tuple[dict[str, Any], float]]] = {}

        for q in queries:
            mems = persona_map[q["persona_id"]]
            q_toks = extract_query_terms(q["query"])
            sig_map = signals[q["id"]]

            r0 = [(m, score_arm0_lexical(m, q["query"], q_toks, float(m["age_days"]))) for m in mems]
            r0.sort(key=lambda p: (p[1], int(p[0]["id"])), reverse=True)
            scored_arm0[q["id"]] = r0

            r2 = [
                (m, score_arm2_legacy_prod(m, q["query"], q_toks, float(m["age_days"]), raw_cos=sig_map[int(m["id"])]["cos"], ce_prob=sig_map[int(m["id"])]["ce"]))
                for m in mems
            ]
            r2.sort(key=lambda p: (p[1], int(p[0]["id"])), reverse=True)
            scored_arm2[q["id"]] = r2

            # ACTUAL production `rank_memories_hybrid` wired to real Qwen3 vectors & rerank probabilities!
            first_sig = next(iter(sig_map.values()))
            embedder = _CachedProviderEmbedder(
                first_sig["q_vec"],
                {str(m["content"]): sig_map[int(m["id"])]["m_vec"] for m in mems},
            )
            reranker = _CachedProviderReranker({str(m["content"]): sig_map[int(m["id"])]["ce"] for m in mems})
            orm_rows = [build_memory_item_from_dict(m, ref_now) for m in mems]
            m_by_id = {int(m["id"]): m for m in mems}
            with using_rag_providers(embedder=embedder, reranker=reranker):
                prod_ranked = rank_memories_hybrid(orm_rows, q["query"], now=ref_now)
            scored_prod[q["id"]] = [(m_by_id[int(row.id)], float(sc)) for row, sc in prod_ranked]

            # Arm 4: post-NLI active set (stale superseded rows deactivated) ranked by ACTUAL production ranker
            clean_mems = [m for m in mems if not m.get("is_stale_fact")]
            clean_orm = [build_memory_item_from_dict(m, ref_now) for m in clean_mems]
            with using_rag_providers(embedder=embedder, reranker=reranker):
                a4_ranked = rank_memories_hybrid(clean_orm, q["query"], now=ref_now)
            scored_arm4[q["id"]] = [(m_by_id[int(row.id)], float(sc)) for row, sc in a4_ranked]

        ret_arm0 = evaluate_in_domain_retrieval(queries, scored_arm0, cutoff=LEGACY_RECALL_CUTOFF)
        ret_arm2 = evaluate_in_domain_retrieval(queries, scored_arm2, cutoff=LEGACY_RECALL_CUTOFF)
        ret_prod = evaluate_in_domain_retrieval(queries, scored_prod, cutoff=MEMORY_RECALL_MIN_SCORE)
        ret_arm4 = evaluate_in_domain_retrieval(queries, scored_arm4, cutoff=MEMORY_RECALL_MIN_SCORE)

        # Live NLI conflict resolution evaluation on BLIND 8 pairs
        nli_res = await _eval_nli_pairs_live(
            personas,
            nli_pairs,
            sf_client=sf_client,
            http_client=http_client,
            gw_base=rsi_env["LLM_BASE_URL"],
            gw_key=rsi_env["LLM_API_KEY"],
            nli_model=rsi_env.get("LLM_MODEL", "deepseek-v4-flash"),
            ledger=ledger,
            sem=asyncio.Semaphore(8),
            stage="blind_arm4_nli",
        )

        # Dual-Tier End-to-End QA + Strict Cross-Family Judge comparing Legacy Prod vs Calibrated Prod
        def _prep_qa_maps(scored_map, cut: float):
            rec_map, stale_map, gold_map = {}, {}, {}
            for q in queries:
                qid = q["id"]
                ranked = scored_map[qid]
                kept = [m for m, s in ranked if s >= cut][:5]
                rec_map[qid] = kept
                kept_ids = [int(m["id"]) for m in kept]
                if q.get("is_ood"):
                    gold_map[qid] = len(kept_ids) == 0
                    stale_map[qid] = False
                else:
                    gids = set(q.get("gold_ids") or [])
                    sids = set(q.get("stale_ids") or [])
                    gold_map[qid] = bool(gids & set(kept_ids))
                    pos = {mid: i for i, mid in enumerate(kept_ids)}
                    bg = min((pos.get(g, 999) for g in gids), default=999)
                    bs = min((pos.get(st, 999) for st in sids), default=999)
                    stale_map[qid] = bool(sids and bs < bg)
            return rec_map, stale_map, gold_map

        qa_runs: dict[str, Any] = {}
        tiers = [
            ("economy_deepseek_flash", "deepseek-v4-flash", "qwen4-max"),
            ("flagship_qwen4_max", "qwen4-max", "deepseek-v4-pro"),
        ]
        for arm_label, sc_map, cut in (
            ("arm2_legacy_prod", scored_arm2, LEGACY_RECALL_CUTOFF),
            ("arm3_calibrated_prod", scored_prod, MEMORY_RECALL_MIN_SCORE),
        ):
            rec_m, stale_m, gold_m = _prep_qa_maps(sc_map, cut)
            for tier_key, g_mod, j_mod in tiers:
                qa_runs[f"{arm_label}__{tier_key}"] = await _run_qa_and_hetero_judge_batch(
                    dataset_label="blind",
                    cases=queries,
                    recalled_by_qid=rec_m,
                    stale_above_gold_by_qid=stale_m,
                    gold_recalled_by_qid=gold_m,
                    arm_name=arm_label,
                    gen_model=g_mod,
                    judge_model=j_mod,
                    language="zh",
                    gw_base=rsi_env["LLM_BASE_URL"],
                    gw_key=rsi_env["LLM_API_KEY"],
                    ledger=ledger,
                    http_client=http_client,
                    ckpt=ckpt,
                    concurrency=args.concurrency,
                )

    report = {
        "mode": "blind",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "blind_sha256": fixture["blind_sha256"],
        "production_recall_cutoff": MEMORY_RECALL_MIN_SCORE,
        "retrieval": {
            "arm0_lexical_floor": ret_arm0,
            "arm2_legacy_prod": ret_arm2,
            "arm3_calibrated_prod": ret_prod,
            "arm4_calibrated_plus_nli": ret_arm4,
        },
        "nli_live_eval": nli_res,
        "end_to_end_qa": qa_runs,
        "cumulative_byok_spend_cny": round(ledger.total_cny, 4),
    }
    out_path = Path(args.output) if getattr(args, "output", None) else (DOCS_BENCH_DIR / "slice2-memory-blind-20261219.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SAVED {out_path} (spend=¥{ledger.total_cny:.4f})")
    print("BLIND RETRIEVAL arm0:", ret_arm0["composite_objective"], "arm2:", ret_arm2["composite_objective"], "arm3_prod:", ret_prod["composite_objective"], "arm4_nli:", ret_arm4["composite_objective"])
    for k, v in qa_runs.items():
        print(f"BLIND QA {k}: acc={v['overall_accuracy']} ans={v['answerable_accuracy']} ood={v['ood_abstention_accuracy']} p50={v['latency_p50_ms']}ms cost/1k=¥{v['gen_cost_per_1k_queries_cny']} err={v['error_attribution']}")


async def run_public_eval(args: argparse.Namespace) -> None:
    """Stage 5B: One-shot evaluation on SHA-256 locked 180 public items (100 LongMemEval-S + 80 LoCoMo)."""
    pub = json.loads(PUBLIC_PATH.read_text(encoding="utf-8"))
    lme_cases: list[dict[str, Any]] = pub["longmemeval_cases"]
    loc_cases: list[dict[str, Any]] = pub["locomo_cases"]
    loc_conv_mems: dict[str, list[dict[str, Any]]] = pub["locomo_conv_memories"]
    assert _sha256_obj(lme_cases) == pub["longmemeval_sha256"]
    assert _sha256_obj(loc_cases) == pub["locomo_sha256"]

    rsi_env = load_env_file(SECRETS_PATH)
    srv_env = load_env_file(SERVER_ENV_PATH)
    ledger = BudgetLedger()
    sf_client = SiliconFlowSignalClient(srv_env["SILICONFLOW_API_KEY"], ledger=ledger, cache=_new_cache(), concurrency=args.concurrency, stage="public_signals")
    ckpt = JsonlCheckpointer(CHECKPOINT_DIR / "public_qa_v1.jsonl")

    all_cases = [*lme_cases, *loc_cases]

    async with httpx.AsyncClient() as http_client:
        # 1. Batch-embed all unique queries & memory chunks via Qwen3-Embedding-4B (cached in SQLite)
        print(f"Embedding public corpus ({len(all_cases)} queries)...")
        t0 = time.perf_counter()
        all_q_texts = sorted({str(c["question"]) for c in all_cases})
        q_vecs = dict(zip(all_q_texts, await sf_client.embed_texts(http_client, all_q_texts, is_query=True)))

        all_mem_texts_set: set[str] = set()
        for c in lme_cases:
            for m in c["memories"]:
                all_mem_texts_set.add(str(m["content"]))
        for mems in loc_conv_mems.values():
            for m in mems:
                all_mem_texts_set.add(str(m["content"]))
        all_mem_texts = sorted(all_mem_texts_set)
        print(f"Unique memory chunks to embed: {len(all_mem_texts)}")
        m_vecs = dict(zip(all_mem_texts, await sf_client.embed_texts(http_client, all_mem_texts, is_query=False)))
        print(f"Embeddings ready in {time.perf_counter()-t0:.1f}s (api_calls={sf_client.embed_api_calls}, spend=¥{ledger.total_cny:.4f})")

        # 2. Stage-1 dense+lexical shortlist Top-24 (matching production `ranking.py:254`) + real Qwen3-Reranker-4B!
        scored_arm0: dict[str, list[tuple[dict[str, Any], float]]] = {}
        scored_arm2: dict[str, list[tuple[dict[str, Any], float]]] = {}
        scored_prod: dict[str, list[tuple[dict[str, Any], float]]] = {}

        async def _score_public_case(c: dict[str, Any]) -> None:
            qid = c["id"]
            q_str = str(c["question"])
            q_toks = extract_query_terms(q_str)
            mems = c["memories"] if c["benchmark"] == "longmemeval_s" else loc_conv_mems[c["conv_id"]]
            ref_iso = str(c.get("question_date") or "2023-12-31T00:00:00+00:00")
            ref_now = datetime.fromisoformat(ref_iso.replace("Z", "+00:00"))
            qv = q_vecs[q_str]

            # Arm 0 lexical across all memories
            r0 = [(m, score_arm0_lexical(m, q_str, q_toks, parse_age_days(m["confirmed_at"], ref_iso))) for m in mems]
            r0.sort(key=lambda p: (p[1], int(p[0]["id"])), reverse=True)
            scored_arm0[qid] = r0[:10]

            # Production Top-24 shortlist by dense + lexical hit
            prelim = []
            for idx, m in enumerate(mems):
                cos = cosine_sim(qv, m_vecs[str(m["content"])])
                low = str(m["content"]).casefold()
                hits = sum(1 for tok in q_toks if tok in low) if q_toks else 0
                prelim.append((cos + 0.15 * hits, idx, cos))
            prelim.sort(reverse=True)
            shortlist = prelim[:24]
            short_mems = [mems[idx] for _, idx, _ in shortlist]
            short_cos = {int(mems[idx]["id"]): cos for _, idx, cos in shortlist}
            ce_scores = await sf_client.rerank_docs(http_client, q_str, [str(m["content"]) for m in short_mems])
            ce_map = {int(m["id"]): float(ce) for m, ce in zip(short_mems, ce_scores)}

            # Arm 2 legacy prod on shortlist
            r2 = [
                (
                    m,
                    score_arm2_legacy_prod(
                        m,
                        q_str,
                        q_toks,
                        parse_age_days(m["confirmed_at"], ref_iso),
                        raw_cos=short_cos[int(m["id"])],
                        ce_prob=ce_map[int(m["id"])],
                    ),
                )
                for m in short_mems
            ]
            r2.sort(key=lambda p: (p[1], int(p[0]["id"])), reverse=True)
            scored_arm2[qid] = r2[:10]

            # Arm 3 ACTUAL pruned production `rank_memories_hybrid` on shortlist!
            embedder = _CachedProviderEmbedder(qv, {str(m["content"]): m_vecs[str(m["content"])] for m in short_mems})
            reranker = _CachedProviderReranker({str(m["content"]): ce_map[int(m["id"])] for m in short_mems})
            orm_rows = [build_memory_item_from_dict(m, ref_now) for m in short_mems]
            m_by_id = {int(m["id"]): m for m in short_mems}
            with using_rag_providers(embedder=embedder, reranker=reranker):
                prod_ranked = rank_memories_hybrid(orm_rows, q_str, now=ref_now)
            scored_prod[qid] = [(m_by_id[int(row.id)], float(sc)) for row, sc in prod_ranked[:10]]

        t1 = time.perf_counter()
        await asyncio.gather(*(_score_public_case(c) for c in all_cases))
        print(f"Public retrieval + rerank done in {time.perf_counter()-t1:.1f}s (rerank_calls={sf_client.rerank_api_calls}, spend=¥{ledger.total_cny:.4f})")

        ret_summary = {
            "longmemeval_s": {
                "arm0_lexical_floor": evaluate_public_retrieval(lme_cases, scored_arm0, cutoff=LEGACY_RECALL_CUTOFF),
                "arm2_legacy_prod": evaluate_public_retrieval(lme_cases, scored_arm2, cutoff=LEGACY_RECALL_CUTOFF),
                "arm3_calibrated_prod": evaluate_public_retrieval(lme_cases, scored_prod, cutoff=MEMORY_RECALL_MIN_SCORE),
            },
            "locomo": {
                "arm0_lexical_floor": evaluate_public_retrieval(loc_cases, scored_arm0, cutoff=LEGACY_RECALL_CUTOFF),
                "arm2_legacy_prod": evaluate_public_retrieval(loc_cases, scored_arm2, cutoff=LEGACY_RECALL_CUTOFF),
                "arm3_calibrated_prod": evaluate_public_retrieval(loc_cases, scored_prod, cutoff=MEMORY_RECALL_MIN_SCORE),
            },
        }

        # 3. Dual-Tier End-to-End QA + Strict Cross-Family Judge across ALL 180 public items!
        def _prep_public_qa_maps(cases_sub, scored_map, cut: float):
            rec_m, stale_m, gold_m = {}, {}, {}
            for c in cases_sub:
                qid = c["id"]
                kept = [m for m, s in scored_map[qid] if s >= cut][:5]
                rec_m[qid] = kept
                if c.get("is_ood"):
                    gold_m[qid] = len(kept) == 0
                    stale_m[qid] = False
                else:
                    is_lme = c["benchmark"] == "longmemeval_s"
                    gset = set(c.get("gold_session_ids") if is_lme else c.get("gold_dia_ids") or [])
                    hit = any(
                        (str(m.get("session_id") or "") in gset) if is_lme else bool(set(m.get("dia_ids") or []) & gset)
                        for m in kept
                    )
                    gold_m[qid] = hit
                    stale_m[qid] = False
            return rec_m, stale_m, gold_m

        qa_out: dict[str, Any] = {"longmemeval_s": {}, "locomo": {}}
        tiers = [
            ("economy_deepseek_flash", "deepseek-v4-flash", "qwen4-max"),
            ("flagship_qwen4_max", "qwen4-max", "deepseek-v4-pro"),
        ]
        for bench_name, bench_cases in (("longmemeval_s", lme_cases), ("locomo", loc_cases)):
            for arm_label, sc_map, cut in (
                ("arm2_legacy_prod", scored_arm2, LEGACY_RECALL_CUTOFF),
                ("arm3_calibrated_prod", scored_prod, MEMORY_RECALL_MIN_SCORE),
            ):
                rec_m, stale_m, gold_m = _prep_public_qa_maps(bench_cases, sc_map, cut)
                for tier_key, g_mod, j_mod in tiers:
                    print(f"Running {bench_name} | {arm_label} | {tier_key} ({len(bench_cases)} items)...")
                    qa_out[bench_name][f"{arm_label}__{tier_key}"] = await _run_qa_and_hetero_judge_batch(
                        dataset_label=bench_name,
                        cases=bench_cases,
                        recalled_by_qid=rec_m,
                        stale_above_gold_by_qid=stale_m,
                        gold_recalled_by_qid=gold_m,
                        arm_name=arm_label,
                        gen_model=g_mod,
                        judge_model=j_mod,
                        language="en",
                        gw_base=rsi_env["LLM_BASE_URL"],
                        gw_key=rsi_env["LLM_API_KEY"],
                        ledger=ledger,
                        http_client=http_client,
                        ckpt=ckpt,
                        concurrency=args.concurrency,
                    )

    report = {
        "mode": "public",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": pub["counts"],
        "longmemeval_sha256": pub["longmemeval_sha256"],
        "locomo_sha256": pub["locomo_sha256"],
        "source_manifest": pub["source_manifest"],
        "production_recall_cutoff": MEMORY_RECALL_MIN_SCORE,
        "retrieval": ret_summary,
        "end_to_end_qa": qa_out,
        "cumulative_byok_spend_cny": round(ledger.total_cny, 4),
    }
    out_path = Path(args.output) if getattr(args, "output", None) else (DOCS_BENCH_DIR / "slice2-memory-public-20261219.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SAVED {out_path} (total spend=¥{ledger.total_cny:.4f})")
    for b in ("longmemeval_s", "locomo"):
        print(f"=== {b.upper()} RETRIEVAL ===")
        for arm, m in ret_summary[b].items():
            print(f"  {arm}: Hit@5={m['hit_at_5']} AllEv@5={m['all_evidence_recall_at_5']} MRR={m['mrr']} OOD_F1={m['ood_f1']} FalseRej={m['false_rejection_rate']}")
        print(f"=== {b.upper()} E2E QA ===")
        for k, v in qa_out[b].items():
            print(f"  {k}: acc={v['overall_accuracy']} ans={v['answerable_accuracy']} ood={v['ood_abstention_accuracy']} p50={v['latency_p50_ms']}ms cost/1k=¥{v['gen_cost_per_1k_queries_cny']} err={v['error_attribution']}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("dev_grid", "blind", "public"), required=True)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    if args.mode == "dev_grid":
        asyncio.run(run_dev_grid(args))
    elif args.mode == "blind":
        asyncio.run(run_blind_eval(args))
    elif args.mode == "public":
        asyncio.run(run_public_eval(args))


if __name__ == "__main__":
    main()
