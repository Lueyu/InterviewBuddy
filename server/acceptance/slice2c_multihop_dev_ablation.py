"""Slice 2C Isolated DEV Multi-Hop Calibration & Ablation Harness.

Strictly ZERO overlap with locked `BLIND_TEST` (60) and `PUBLIC_TEST_180` (100 LongMemEval-S + 80 LoCoMo):
- Builds SHA-256 locked `DEV_MULTIHOP_80` (40 disjoint LongMemEval-S + 40 disjoint LoCoMo) from raw corpora,
  asserting 0% ID/question overlap with `slice2_public_eval_180.json`.
- Combines with existing in-domain `DEV_40` (40 queries across P1..P4) for 120-query isolated calibration.
- Runs systematic ablations for:
  1. Stage-1 Pre-Rerank Shortlist Hygiene (unbounded substring hits vs dense-only vs bounded clean lex vs RRF, Top-24 vs Top-32)
  2. Two-Stage Decoupled Recall Gate (Query-level OOD gate vs Secondary multi-hop support threshold)
  3. Decay-Decoupled Relevance Gating (`rank = rel*imp*dec`, `gate = rel`)
  4. Optional Gated Multi-Hop Sub-Query Decomposition + Max-Score Fusion (when `--with-decompose` is passed)
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import re
import sys
import time
from collections import defaultdict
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

from build_slice2_datasets import _parse_lme_date  # noqa: E402
from slice2_memory_harness import (  # noqa: E402
    CACHE_DIR,
    SECRETS_PATH,
    SERVER_ENV_PATH,
    BudgetLedger,
    SignalCacheDB,
    SiliconFlowSignalClient,
    call_gateway_llm,
    cosine_sim,
    load_env_file,
    parse_json_object,
)
from slice2_memory_scoring import parse_age_days  # noqa: E402

from app.ai.memory.long_term.taxonomy import CORE_DEFAULT_TYPES  # noqa: E402
from app.ai.rag.knowledge_indexer import extract_query_terms  # noqa: E402

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "slice2_memory_v1.json"
PUBLIC_TEST_PATH = CACHE_DIR / "slice2_public_eval_180.json"
DEV_MULTIHOP_PATH = CACHE_DIR / "slice2c_dev_multihop_80.json"
DEV_SEED = 20261220

_EN_SHORT_STOPWORDS = frozenset(
    {
        "in", "on", "at", "to", "of", "is", "it", "be", "as", "by", "or", "an", "if",
        "so", "no", "up", "do", "we", "me", "my", "he", "us", "am", "go",
        "the", "and", "for", "are", "but", "not", "you", "all", "can", "had",
        "her", "was", "one", "our", "out", "has", "his", "how", "man", "did",
        "get", "may", "now", "old", "see", "two", "way", "who", "any", "day",
        "what", "when", "with", "that", "this", "from", "have", "they", "were",
        "been", "will", "more", "some", "them", "than", "then", "into", "just",
        "about", "which", "their", "there", "would", "could", "should", "does",
    }
)
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9_.-]*")


def _sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def clean_lexical_coverage(query: str, content: str) -> float:
    """Bounded [0, 1] lexical coverage avoiding short English stopword substring traps."""
    q_low = (query or "").casefold()
    c_low = (content or "").casefold()
    # Latin word-boundary tokens (skip stopwords)
    en_words = [w for w in dict.fromkeys(_WORD_RE.findall(q_low)) if w not in _EN_SHORT_STOPWORDS and len(w) >= 2]
    c_words = set(_WORD_RE.findall(c_low))
    # CJK 2-grams via extract_query_terms filtered to non-ASCII
    cjk_toks = [t for t in extract_query_terms(query) if not t.isascii() and len(t) >= 2]
    toks = en_words[:12] + cjk_toks[:12]
    if not toks:
        return 0.0
    hits = 0
    for tok in toks:
        if tok.isascii():
            if tok in c_words:
                hits += 1
        elif tok in c_low:
            hits += 1
    return min(1.0, hits / max(1, min(len(toks), 6)))


def build_disjoint_dev_multihop_80() -> dict[str, Any]:
    """Build SHA-256 locked 80-item disjoint calibration set strictly excluding `PUBLIC_TEST_180`."""
    pub = json.loads(PUBLIC_TEST_PATH.read_text(encoding="utf-8"))
    pub_lme_ids = {c["id"].removeprefix("lme_") for c in pub["longmemeval_cases"]}
    pub_loc_qs = {(c["conv_id"], str(c["question"])) for c in pub["locomo_cases"]}

    if DEV_MULTIHOP_PATH.exists():
        doc = json.loads(DEV_MULTIHOP_PATH.read_text(encoding="utf-8"))
        # Verify zero leakage against locked PUBLIC_TEST_180
        dev_lme_ids = {c["id"].removeprefix("dev_lme_") for c in doc["longmemeval_cases"]}
        dev_loc_qs = {(c["conv_id"], str(c["question"])) for c in doc["locomo_cases"]}
        assert not (dev_lme_ids & pub_lme_ids), "LEAKAGE: DEV LongMemEval overlaps PUBLIC_TEST_180!"
        assert not (dev_loc_qs & pub_loc_qs), "LEAKAGE: DEV LoCoMo overlaps PUBLIC_TEST_180!"
        assert _sha256_obj(doc["longmemeval_cases"]) == doc["longmemeval_sha256"]
        assert _sha256_obj(doc["locomo_cases"]) == doc["locomo_sha256"]
        return doc

    rng = random.Random(DEV_SEED)

    # 1. Disjoint LongMemEval-S (40 items)
    lme_raw = json.loads((CACHE_DIR / "longmemeval_s_cleaned.json").read_text(encoding="utf-8"))
    lme_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in lme_raw:
        qid = str(item.get("question_id", ""))
        if qid in pub_lme_ids:
            continue
        is_abs = qid.endswith("_abs")
        bkey = "abstention" if is_abs else str(item.get("question_type") or "other")
        lme_buckets[bkey].append(item)

    lme_quotas = {
        "multi-session": 12,
        "temporal-reasoning": 10,
        "knowledge-update": 5,
        "single-session-user": 4,
        "single-session-preference": 3,
        "abstention": 6,
    }
    lme_cases: list[dict[str, Any]] = []
    for bkey, quota in lme_quotas.items():
        pool = sorted(lme_buckets[bkey], key=lambda x: str(x["question_id"]))
        rng.shuffle(pool)
        for item in pool[:quota]:
            is_abs = str(item["question_id"]).endswith("_abs")
            memories: list[dict[str, Any]] = []
            mid = 1
            for sid, sdate, turns in zip(
                item["haystack_session_ids"], item["haystack_dates"], item["haystack_sessions"]
            ):
                iso_ts = _parse_lme_date(sdate)
                date_label = iso_ts[:10]
                for t_idx in range(0, max(1, len(turns)), 2):
                    pair = turns[t_idx : t_idx + 2]
                    lines = [f"[{date_label}]"]
                    for trn in pair:
                        role = str(trn.get("role") or "user").capitalize()
                        content = re.sub(r"\s+", " ", str(trn.get("content") or "").strip())[:520]
                        lines.append(f"{role}: {content}")
                    chunk_text = "\n".join(lines)[:1200]
                    memories.append(
                        {
                            "id": mid,
                            "session_id": str(sid),
                            "mtype": "Preference" if item["question_type"] == "single-session-preference" else "EpisodicNote",
                            "confirmed_at": iso_ts,
                            "content": chunk_text,
                        }
                    )
                    mid += 1
            lme_cases.append(
                {
                    "id": f"dev_lme_{item['question_id']}",
                    "benchmark": "longmemeval_s",
                    "category": "abstention" if is_abs else str(item["question_type"]),
                    "is_ood": is_abs,
                    "question_date": _parse_lme_date(item.get("question_date", "")),
                    "question": str(item["question"]),
                    "expected_answer": str(item["answer"]),
                    "gold_session_ids": [] if is_abs else [str(x) for x in item.get("answer_session_ids", [])],
                    "memories": memories,
                }
            )

    # 2. Disjoint LoCoMo (40 items, reusing identical conversation memory slices from pub)
    loc_raw = json.loads((CACHE_DIR / "locomo10.json").read_text(encoding="utf-8"))
    loc_conv_memories: dict[str, list[dict[str, Any]]] = pub["locomo_conv_memories"]
    loc_buckets: dict[int, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for conv in loc_raw:
        cid = str(conv["sample_id"])
        for qa in conv.get("qa") or []:
            cat = int(qa.get("category") or 0)
            if cat in (1, 2, 3, 4, 5) and (cid, str(qa["question"])) not in pub_loc_qs:
                loc_buckets[cat].append((cid, qa))

    loc_quotas = {1: 14, 2: 8, 3: 4, 4: 6, 5: 8}
    cat_labels = {1: "multi_hop", 2: "temporal", 3: "open_inference", 4: "single_hop", 5: "adversarial_unanswerable"}
    loc_cases: list[dict[str, Any]] = []
    for cat, quota in loc_quotas.items():
        pool = list(loc_buckets[cat])
        rng.shuffle(pool)
        for idx, (cid, qa) in enumerate(pool[:quota]):
            is_ood = cat == 5
            ev_ids: list[str] = []
            for raw_ev in qa.get("evidence") or []:
                for part in str(raw_ev).split(";"):
                    p = part.strip()
                    if p:
                        ev_ids.append(p)
            loc_cases.append(
                {
                    "id": f"dev_loc_{cid}_c{cat}_{idx:02d}",
                    "benchmark": "locomo",
                    "conv_id": cid,
                    "category": cat_labels[cat],
                    "is_ood": is_ood,
                    "question_date": "2023-12-31T00:00:00+00:00",
                    "question": str(qa["question"]),
                    "expected_answer": (
                        f"UNANSWERABLE (adversarial false trap: {qa.get('adversarial_answer', '')})"
                        if is_ood
                        else str(qa.get("answer", ""))
                    ),
                    "gold_dia_ids": [] if is_ood else ev_ids,
                }
            )

    # Zero-overlap hard assertions
    dev_lme_ids = {c["id"].removeprefix("dev_lme_") for c in lme_cases}
    dev_loc_qs = {(c["conv_id"], str(c["question"])) for c in loc_cases}
    assert not (dev_lme_ids & pub_lme_ids), "Overlap detected on LongMemEval!"
    assert not (dev_loc_qs & pub_loc_qs), "Overlap detected on LoCoMo!"

    doc = {
        "schema_version": "slice2c_dev_multihop_80_v1",
        "seed": DEV_SEED,
        "counts": {"longmemeval_s": len(lme_cases), "locomo": len(loc_cases), "total": len(lme_cases) + len(loc_cases)},
        "longmemeval_sha256": _sha256_obj(lme_cases),
        "locomo_sha256": _sha256_obj(loc_cases),
        "longmemeval_cases": lme_cases,
        "locomo_conv_memories": loc_conv_memories,
        "locomo_cases": loc_cases,
    }
    DEV_MULTIHOP_PATH.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return doc


def _prod_rel_imp_dec(m: dict[str, Any], q_str: str, q_toks: list[str], age_days: float, cos: float, ce: float) -> tuple[float, float, float]:
    """Exact Slice 2B production relevance, importance, decay components."""
    mtype = str(m.get("mtype") or "EpisodicNote")
    cal_dense = max(0.0, float(cos))
    low = str(m.get("content") or "").casefold()
    tok_cov = min(1.0, sum(1 for tok in q_toks if tok in low) / max(1, min(len(q_toks), 4))) if q_toks else 0.0
    rel = min(1.0, 0.80 * math.sqrt(max(0.0, float(ce))) + 0.15 * cal_dense + 0.05 * tok_cov)

    if mtype in ("Identity", "StandingRule", "CareerGoal", "Preference", "LearningPreference", "ProjectDecision"):
        base_imp = 1.12
    else:
        base_imp = 0.90
    exp_imp = m.get("importance")
    if isinstance(exp_imp, (int, float)) and not isinstance(exp_imp, bool) and math.isfinite(exp_imp) and exp_imp > 0:
        mod = 0.97 + 0.06 * max(0.0, min(1.0, float(exp_imp)))
    else:
        mod = 1.0
    imp = round(base_imp * mod, 6)

    if mtype in ("Identity", "StandingRule"):
        hl, fl = 365.0, 0.90
    elif mtype in ("CareerGoal", "Preference", "LearningPreference", "ProjectDecision"):
        hl, fl = 180.0, 0.72
    else:
        hl, fl = 45.0, 0.50
    dec = round(fl + (1.0 - fl) * math.pow(2.0, -max(0.0, age_days) / hl), 6)
    return round(rel, 6), imp, dec


def _select_with_gate(
    ranked: list[tuple[dict[str, Any], float, float]],  # (mem, rank_score, gate_score)
    *,
    primary_cutoff: float,
    secondary_abs: float,
    secondary_ratio: float,
    top_k: int = 5,
) -> list[dict[str, Any]]:
    """Two-stage decoupled gate:
    1. Query-level OOD gate: top-1 `gate_score >= primary_cutoff` (else abstain `[]`).
    2. Secondary retention for ranks #2..#k: `gate_score >= min(primary_cutoff, max(secondary_abs, top1_gate * secondary_ratio))`.
    """
    if not ranked:
        return []
    top1_gate = ranked[0][2]
    if top1_gate < primary_cutoff:
        return []
    sec_floor = min(primary_cutoff, max(secondary_abs, top1_gate * secondary_ratio))
    kept: list[dict[str, Any]] = [ranked[0][0]]
    for mem, _rscore, gscore in ranked[1:]:
        if len(kept) >= top_k:
            break
        if gscore >= sec_floor:
            kept.append(mem)
    return kept


def _eval_public_cases(
    cases: list[dict[str, Any]],
    kept_by_qid: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    r1_l, r5_l, allev_l, mrr_l, avg_k_l = [], [], [], [], []
    ood_tp = ood_fn = ood_fp = ans_total = 0
    by_cat: dict[str, dict[str, list[float]]] = {}
    for c in cases:
        qid = c["id"]
        cat = str(c.get("category") or "other")
        by_cat.setdefault(cat, {"r5": [], "allev": [], "mrr": [], "ood_ok": []})
        kept = kept_by_qid.get(qid) or []
        avg_k_l.append(float(len(kept)))
        if c.get("is_ood"):
            ok = 1.0 if len(kept) == 0 else 0.0
            ood_tp += int(ok == 1.0)
            ood_fn += int(ok == 0.0)
            by_cat[cat]["ood_ok"].append(ok)
            continue
        ans_total += 1
        if len(kept) == 0:
            ood_fp += 1
        is_lme = c["benchmark"] == "longmemeval_s"
        gset = set(c.get("gold_session_ids") if is_lme else c.get("gold_dia_ids") or [])
        if is_lme:
            matched_sets = [{str(m.get("session_id") or "")} & gset for m in kept]
        else:
            matched_sets = [set(m.get("dia_ids") or []) & gset for m in kept]
        r1 = 1.0 if (matched_sets and matched_sets[0]) else 0.0
        r5 = 1.0 if any(matched_sets) else 0.0
        covered = set().union(*matched_sets) if matched_sets else set()
        allev = len(covered) / len(gset) if gset else 1.0
        rr = 0.0
        for idx, ms in enumerate(matched_sets, start=1):
            if ms:
                rr = 1.0 / idx
                break
        r1_l.append(r1)
        r5_l.append(r5)
        allev_l.append(allev)
        mrr_l.append(rr)
        by_cat[cat]["r5"].append(r5)
        by_cat[cat]["allev"].append(allev)
        by_cat[cat]["mrr"].append(rr)

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 4) if xs else 0.0

    ood_p = ood_tp / (ood_tp + ood_fp) if (ood_tp + ood_fp) > 0 else 0.0
    ood_r = ood_tp / (ood_tp + ood_fn) if (ood_tp + ood_fn) > 0 else 0.0
    ood_f1 = (2 * ood_p * ood_r / (ood_p + ood_r)) if (ood_p + ood_r) > 0 else 0.0
    cat_out = {}
    for cat, d in sorted(by_cat.items()):
        if d["ood_ok"]:
            cat_out[cat] = {"ood_acc": _avg(d["ood_ok"]), "n": len(d["ood_ok"])}
        else:
            cat_out[cat] = {"hit5": _avg(d["r5"]), "allev5": _avg(d["allev"]), "mrr": _avg(d["mrr"]), "n": len(d["r5"])}
    return {
        "hit_at_1": _avg(r1_l),
        "hit_at_5": _avg(r5_l),
        "all_ev_at_5": _avg(allev_l),
        "mrr": _avg(mrr_l),
        "ood_f1": round(ood_f1, 4),
        "ood_recall": round(ood_r, 4),
        "false_rej": round(ood_fp / max(1, ans_total), 4),
        "avg_kept": round(sum(avg_k_l) / max(1, len(avg_k_l)), 2),
        "by_cat": cat_out,
    }


def _eval_in_domain_dev(
    queries: list[dict[str, Any]],
    ranked_by_qid: dict[str, list[tuple[dict[str, Any], float, float]]],
    kept_by_qid: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    r1_l, r5_l, mrr_l, fos_l, mh_l, avg_k_l = [], [], [], [], [], []
    ood_tp = ood_fn = ood_fp = ans_total = 0
    for q in queries:
        qid = q["id"]
        kept = kept_by_qid.get(qid) or []
        kept_ids = [int(m["id"]) for m in kept]
        avg_k_l.append(float(len(kept_ids)))
        if q.get("is_ood"):
            if len(kept_ids) == 0:
                ood_tp += 1
            else:
                ood_fn += 1
            continue
        ans_total += 1
        if len(kept_ids) == 0:
            ood_fp += 1
        gids = {int(x) for x in q.get("gold_ids") or []}
        sids = {int(x) for x in q.get("stale_ids") or []}
        r1 = len(set(kept_ids[:1]) & gids) / len(gids) if gids else 1.0
        r5 = len(set(kept_ids[:5]) & gids) / len(gids) if gids else 1.0
        r1_l.append(r1)
        r5_l.append(r5)
        if q.get("archetype") == "project_decision_multihop" or len(gids) > 1:
            mh_l.append(r5)
        rr = 0.0
        for i, mid in enumerate(kept_ids, start=1):
            if mid in gids:
                rr = 1.0 / i
                break
        mrr_l.append(rr)
        if sids and gids:
            pos = {int(m["id"]): i for i, (m, _, _) in enumerate(ranked_by_qid[qid])}
            bg = min((pos.get(g, 999) for g in gids), default=999)
            bs = min((pos.get(s, 999) for s in sids), default=999)
            fos_l.append(1.0 if (any(g in kept_ids for g in gids) and bg < bs) else 0.0)

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 4) if xs else 0.0

    ood_p = ood_tp / (ood_tp + ood_fp) if (ood_tp + ood_fp) > 0 else 0.0
    ood_r = ood_tp / (ood_tp + ood_fn) if (ood_tp + ood_fn) > 0 else 0.0
    ood_f1 = (2 * ood_p * ood_r / (ood_p + ood_r)) if (ood_p + ood_r) > 0 else 0.0
    return {
        "recall_at_1": _avg(r1_l),
        "recall_at_5": _avg(r5_l),
        "multihop_r5": _avg(mh_l),
        "mrr": _avg(mrr_l),
        "fos": _avg(fos_l),
        "ood_f1": round(ood_f1, 4),
        "false_rej": round(ood_fp / max(1, ans_total), 4),
        "avg_kept": round(sum(avg_k_l) / max(1, len(avg_k_l)), 2),
    }


def _shortlist_indices(
    mems: list[dict[str, Any]],
    q_str: str,
    q_toks: list[str],
    qv: list[float],
    m_vecs: dict[str, list[float]],
    strategy: str,
    top_n: int,
) -> list[tuple[int, float]]:
    cos_list = [cosine_sim(qv, m_vecs[str(m["content"])]) for m in mems]
    if strategy == "legacy_unbounded":
        rows = []
        for idx, m in enumerate(mems):
            low = str(m["content"]).casefold()
            hits = sum(1 for tok in q_toks if tok in low) if q_toks else 0
            rows.append((cos_list[idx] + 0.15 * hits, idx))
        rows.sort(reverse=True)
        return [(idx, cos_list[idx]) for _, idx in rows[:top_n]]
    if strategy == "dense_only":
        rows = sorted(((cos_list[idx], idx) for idx in range(len(mems))), reverse=True)
        return [(idx, cos_list[idx]) for _, idx in rows[:top_n]]
    if strategy == "bounded_clean_lex":
        rows = []
        for idx, m in enumerate(mems):
            lc = clean_lexical_coverage(q_str, str(m["content"]))
            rows.append((cos_list[idx] + 0.12 * lc, idx))
        rows.sort(reverse=True)
        return [(idx, cos_list[idx]) for _, idx in rows[:top_n]]
    if strategy == "rrf_dense_clean_lex":
        dense_order = sorted(range(len(mems)), key=lambda i: cos_list[i], reverse=True)
        lex_scores = [clean_lexical_coverage(q_str, str(m["content"])) for m in mems]
        lex_order = sorted(range(len(mems)), key=lambda i: (lex_scores[i], cos_list[i]), reverse=True)
        d_rank = {idx: r for r, idx in enumerate(dense_order, start=1)}
        l_rank = {idx: r for r, idx in enumerate(lex_order, start=1)}
        rows = []
        for idx in range(len(mems)):
            rrf = (1.0 / (60.0 + d_rank[idx])) + (0.45 / (60.0 + l_rank[idx]) if lex_scores[idx] > 0 else 0.0)
            rows.append((rrf, cos_list[idx], idx))
        rows.sort(reverse=True)
        return [(idx, cos_list[idx]) for _, _, idx in rows[:top_n]]
    raise ValueError(f"Unknown strategy: {strategy}")


DECOMPOSE_SYSTEM = (
    "You are a fast multi-hop memory search query planner.\n"
    "Given a user question, decide if answering it requires retrieving facts from MULTIPLE distinct events, entities, or time points.\n"
    "Return STRICT JSON ONLY: {\"is_multihop\": true|false, \"sub_queries\": [\"...\", \"...\"]}.\n"
    "Rules:\n"
    "- If single-hop (one event/fact/preference): return {\"is_multihop\": false, \"sub_queries\": []}.\n"
    "- If multi-hop / multi-session / comparison / counting across sessions / temporal ordering of two events: "
    "return {\"is_multihop\": true, \"sub_queries\": [2 to 3 concise, self-contained atomic retrieval queries, each focusing on ONE entity, event, or aspect]}.\n"
    "- Keep sub_queries in the same language as the question. Do NOT invent facts not in the question."
)


async def run_ablation(args: argparse.Namespace) -> None:
    dev_pub = build_disjoint_dev_multihop_80()
    lme_cases = dev_pub["longmemeval_cases"]
    loc_cases = dev_pub["locomo_cases"]
    loc_conv_mems = dev_pub["locomo_conv_memories"]
    all_pub_cases = [*lme_cases, *loc_cases]

    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    dev_in = fixture["dev"]
    in_personas = {
        p["persona_id"]: [m for m in p["memories"] if not (m.get("tier") == "core" and m.get("mtype") in CORE_DEFAULT_TYPES)]
        for p in dev_in["personas"]
    }
    in_queries = dev_in["queries"]

    srv_env = load_env_file(SERVER_ENV_PATH)
    rsi_env = load_env_file(SECRETS_PATH)
    ledger = BudgetLedger()
    cache = SignalCacheDB()
    sf = SiliconFlowSignalClient(
        srv_env["SILICONFLOW_API_KEY"],
        ledger=ledger,
        cache=cache,
        concurrency=args.concurrency,
        stage="slice2c_dev_signals",
    )

    t0 = time.perf_counter()
    async with httpx.AsyncClient() as http_client:
        # 1. Embed DEV_40 + DEV_MULTIHOP_80 queries & memories (mostly cached!)
        in_q_texts = sorted({str(q["query"]) for q in in_queries})
        in_m_texts = sorted({str(m["content"]) for mems in in_personas.values() for m in mems})
        pub_q_texts = sorted({str(c["question"]) for c in all_pub_cases})
        pub_m_set: set[str] = set()
        for c in lme_cases:
            for m in c["memories"]:
                pub_m_set.add(str(m["content"]))
        for mems in loc_conv_mems.values():
            for m in mems:
                pub_m_set.add(str(m["content"]))
        pub_m_texts = sorted(pub_m_set)

        q_vecs = dict(
            zip(
                [*in_q_texts, *pub_q_texts],
                await sf.embed_texts(http_client, [*in_q_texts, *pub_q_texts], is_query=True),
            )
        )
        m_vecs = dict(
            zip(
                [*in_m_texts, *pub_m_texts],
                await sf.embed_texts(http_client, [*in_m_texts, *pub_m_texts], is_query=False),
            )
        )
        print(
            f"Embeddings ready in {time.perf_counter()-t0:.1f}s "
            f"(new embed calls={sf.embed_api_calls}, total spend=¥{ledger.total_cny:.4f})"
        )

        # 2. Stage-1 Shortlist Pool Recall Ablation on DEV_MULTIHOP_80 (ZERO extra API calls!)
        print("\n=== STAGE 1: PRE-RERANK SHORTLIST POOL RECALL (DEV_MULTIHOP_80) ===")
        s1_configs = [
            ("legacy_unbounded", 24),
            ("dense_only", 24),
            ("dense_only", 32),
            ("bounded_clean_lex", 24),
            ("bounded_clean_lex", 32),
            ("rrf_dense_clean_lex", 24),
            ("rrf_dense_clean_lex", 32),
        ]
        s1_shortlists: dict[tuple[str, int], dict[str, list[tuple[int, float]]]] = {}
        for strat, top_n in s1_configs:
            sl_map: dict[str, list[tuple[int, float]]] = {}
            for bench_label, sub_cases in (("LME_DEV40", lme_cases), ("LOC_DEV40", loc_cases)):
                hits, allevs = [], []
                mh_allevs = []
                for c in sub_cases:
                    mems = c["memories"] if c["benchmark"] == "longmemeval_s" else loc_conv_mems[c["conv_id"]]
                    sl = _shortlist_indices(
                        mems, c["question"], extract_query_terms(c["question"]), q_vecs[c["question"]], m_vecs, strat, top_n
                    )
                    sl_map[c["id"]] = sl
                    if c.get("is_ood"):
                        continue
                    is_lme = c["benchmark"] == "longmemeval_s"
                    gset = set(c["gold_session_ids"] if is_lme else c["gold_dia_ids"])
                    kept_mems = [mems[i] for i, _ in sl]
                    if is_lme:
                        covered = {str(m["session_id"]) for m in kept_mems} & gset
                    else:
                        covered = set().union(*(set(m["dia_ids"]) & gset for m in kept_mems)) if kept_mems else set()
                    hits.append(1.0 if covered else 0.0)
                    ev_r = len(covered) / len(gset) if gset else 1.0
                    allevs.append(ev_r)
                    if c["category"] in ("multi-session", "temporal-reasoning", "multi_hop"):
                        mh_allevs.append(ev_r)
                print(
                    f"  {strat:20s}@{top_n:2d} | {bench_label}: "
                    f"PoolHit={sum(hits)/len(hits):.4f} PoolAllEv={sum(allevs)/len(allevs):.4f} "
                    f"MultiHopAllEv={sum(mh_allevs)/len(mh_allevs):.4f}"
                )
            s1_shortlists[(strat, top_n)] = sl_map

        # 3. Rerank union of top candidates (legacy_24 U bounded_clean_lex_32 U dense_only_32) in ONE cached pass
        async def _rerank_pub_case(c: dict[str, Any]) -> tuple[str, dict[int, float]]:
            qid = c["id"]
            mems = c["memories"] if c["benchmark"] == "longmemeval_s" else loc_conv_mems[c["conv_id"]]
            union_idxs = sorted(
                {idx for cfg in (("legacy_unbounded", 24), ("dense_only", 32), ("bounded_clean_lex", 32), ("rrf_dense_clean_lex", 32)) for idx, _ in s1_shortlists[cfg][qid]}
            )
            docs = [str(mems[i]["content"]) for i in union_idxs]
            scores = await sf.rerank_docs(http_client, c["question"], docs)
            return qid, {int(mems[i]["id"]): float(sc) for i, sc in zip(union_idxs, scores)}

        pub_ce_map = dict(await asyncio.gather(*(_rerank_pub_case(c) for c in all_pub_cases)))

        # Also rerank DEV_40
        async def _rerank_in_case(q: dict[str, Any]) -> tuple[str, dict[int, float]]:
            mems = in_personas[q["persona_id"]]
            scores = await sf.rerank_docs(http_client, q["query"], [str(m["content"]) for m in mems])
            return q["id"], {int(m["id"]): float(sc) for m, sc in zip(mems, scores)}

        in_ce_map = dict(await asyncio.gather(*(_rerank_in_case(q) for q in in_queries)))
        print(f"\nRerank union ready (new rerank calls={sf.rerank_api_calls}, total spend=¥{ledger.total_cny:.4f})")

        # 4. Evaluate post-CE Top-5 ranking across Stage-1 strategies at current flat 0.14 cutoff
        def _build_ranked_pub(cfg: tuple[str, int], gate_on_rel: bool = False) -> dict[str, list[tuple[dict[str, Any], float, float]]]:
            out = {}
            for c in all_pub_cases:
                qid = c["id"]
                mems = c["memories"] if c["benchmark"] == "longmemeval_s" else loc_conv_mems[c["conv_id"]]
                q_toks = extract_query_terms(c["question"])
                ref_iso = str(c.get("question_date") or "2023-12-31T00:00:00+00:00")
                rows = []
                for idx, cos in s1_shortlists[cfg][qid]:
                    m = mems[idx]
                    ce = pub_ce_map[qid][int(m["id"])]
                    rel, imp, dec = _prod_rel_imp_dec(m, c["question"], q_toks, parse_age_days(m["confirmed_at"], ref_iso), cos, ce)
                    rscore = round(rel * imp * dec, 6)
                    gscore = rel if gate_on_rel else rscore
                    rows.append((m, rscore, gscore))
                rows.sort(key=lambda x: (x[1], int(x[0]["id"])), reverse=True)
                out[qid] = rows
            return out

        def _build_ranked_in(gate_on_rel: bool = False) -> dict[str, list[tuple[dict[str, Any], float, float]]]:
            out = {}
            for q in in_queries:
                qid = q["id"]
                mems = in_personas[q["persona_id"]]
                q_toks = extract_query_terms(q["query"])
                qv = q_vecs[q["query"]]
                rows = []
                for m in mems:
                    cos = cosine_sim(qv, m_vecs[str(m["content"])])
                    ce = in_ce_map[qid][int(m["id"])]
                    rel, imp, dec = _prod_rel_imp_dec(m, q["query"], q_toks, float(m["age_days"]), cos, ce)
                    rscore = round(rel * imp * dec, 6)
                    gscore = rel if gate_on_rel else rscore
                    rows.append((m, rscore, gscore))
                rows.sort(key=lambda x: (x[1], int(x[0]["id"])), reverse=True)
                out[qid] = rows
            return out

        print("\n=== STAGE 1B: POST-CE RANKING IMPACT AT FLAT CUTOFF=0.14 ===")
        for cfg in (("legacy_unbounded", 24), ("dense_only", 24), ("dense_only", 32), ("bounded_clean_lex", 24), ("bounded_clean_lex", 32), ("rrf_dense_clean_lex", 32)):
            rk = _build_ranked_pub(cfg, gate_on_rel=False)
            kept_lme = {c["id"]: _select_with_gate(rk[c["id"]], primary_cutoff=0.14, secondary_abs=0.14, secondary_ratio=0.0) for c in lme_cases}
            kept_loc = {c["id"]: _select_with_gate(rk[c["id"]], primary_cutoff=0.14, secondary_abs=0.14, secondary_ratio=0.0) for c in loc_cases}
            ml = _eval_public_cases(lme_cases, kept_lme)
            mc = _eval_public_cases(loc_cases, kept_loc)
            print(
                f"  {cfg[0]:20s}@{cfg[1]:2d} | LME: Hit5={ml['hit_at_5']:.4f} AllEv5={ml['all_ev_at_5']:.4f} MRR={ml['mrr']:.4f} OOD_F1={ml['ood_f1']:.4f} "
                f"| LOC: Hit5={mc['hit_at_5']:.4f} AllEv5={mc['all_ev_at_5']:.4f} MRR={mc['mrr']:.4f} OOD_F1={mc['ood_f1']:.4f}"
            )

        # 5. Stage-2 Decoupled Two-Stage Gate & Decay-Separation Grid on DEV_40 + DEV_MULTIHOP_80
        print("\n=== STAGE 2: TWO-STAGE GATE & DECAY-SEPARATION GRID (USING bounded_clean_lex@32) ===")
        best_s1 = ("bounded_clean_lex", 32)
        grid_rows = []
        for gate_on_rel in (False, True):
            rk_in = _build_ranked_in(gate_on_rel=gate_on_rel)
            rk_pub = _build_ranked_pub(best_s1, gate_on_rel=gate_on_rel)
            prim_vals = [0.14, 0.16, 0.18, 0.22, 0.25] if gate_on_rel else [0.12, 0.14, 0.16]
            for prim in prim_vals:
                for sec_abs in (0.04, 0.06, 0.08, 0.10, 0.14):
                    if sec_abs > prim:
                        continue
                    for sec_rat in (0.0, 0.15, 0.25, 0.35):
                        k_in = {q["id"]: _select_with_gate(rk_in[q["id"]], primary_cutoff=prim, secondary_abs=sec_abs, secondary_ratio=sec_rat) for q in in_queries}
                        k_lme = {c["id"]: _select_with_gate(rk_pub[c["id"]], primary_cutoff=prim, secondary_abs=sec_abs, secondary_ratio=sec_rat) for c in lme_cases}
                        k_loc = {c["id"]: _select_with_gate(rk_pub[c["id"]], primary_cutoff=prim, secondary_abs=sec_abs, secondary_ratio=sec_rat) for c in loc_cases}
                        mi = _eval_in_domain_dev(in_queries, rk_in, k_in)
                        ml = _eval_public_cases(lme_cases, k_lme)
                        mc = _eval_public_cases(loc_cases, k_loc)
                        # Balanced composite: preserve DEV_40 OOD/FOS/R5 + lift LME/LOC AllEv@5 & OOD!
                        obj = (
                            0.25 * mi["recall_at_5"]
                            + 0.15 * mi["ood_f1"]
                            + 0.10 * mi["fos"]
                            + 0.20 * ml["all_ev_at_5"]
                            + 0.10 * ml["ood_f1"]
                            + 0.15 * mc["all_ev_at_5"]
                            + 0.05 * mc["ood_f1"]
                        )
                        grid_rows.append(
                            {
                                "obj": round(obj, 4),
                                "gate_rel": gate_on_rel,
                                "prim": prim,
                                "sec_abs": sec_abs,
                                "sec_rat": sec_rat,
                                "in_r5": mi["recall_at_5"],
                                "in_mh": mi["multihop_r5"],
                                "in_ood": mi["ood_f1"],
                                "in_fos": mi["fos"],
                                "in_k": mi["avg_kept"],
                                "lme_allev": ml["all_ev_at_5"],
                                "lme_ms": ml["by_cat"].get("multi-session", {}).get("allev5", 0.0),
                                "lme_tr": ml["by_cat"].get("temporal-reasoning", {}).get("allev5", 0.0),
                                "lme_ood": ml["ood_f1"],
                                "lme_ood_rec": ml["ood_recall"],
                                "lme_k": ml["avg_kept"],
                                "loc_hit5": mc["hit_at_5"],
                                "loc_allev": mc["all_ev_at_5"],
                                "loc_mh": mc["by_cat"].get("multi_hop", {}).get("allev5", 0.0),
                                "loc_ood": mc["ood_f1"],
                                "loc_k": mc["avg_kept"],
                            }
                        )
        grid_rows.sort(key=lambda r: (r["obj"], r["lme_allev"], r["loc_allev"]), reverse=True)
        # Also print baseline row explicitly
        base_row = next(r for r in grid_rows if not r["gate_rel"] and r["prim"] == 0.14 and r["sec_abs"] == 0.14 and r["sec_rat"] == 0.0)
        print("  BASELINE (flat 0.14 on bounded_clean_lex@32):", base_row)
        print("  TOP 10 GATE CONFIGS ON ISOLATED DEV (120 queries):")
        for r in grid_rows[:10]:
            print(
                f"    obj={r['obj']:.4f} rel_gate={str(r['gate_rel']):5s} prim={r['prim']:.2f} sec={r['sec_abs']:.2f} rat={r['sec_rat']:.2f} | "
                f"IN:R5={r['in_r5']:.3f}/MH={r['in_mh']:.3f}/OOD={r['in_ood']:.3f}/k={r['in_k']:.2f} | "
                f"LME:AllEv={r['lme_allev']:.3f}(ms={r['lme_ms']:.3f},tr={r['lme_tr']:.3f})/OOD={r['lme_ood']:.3f}/k={r['lme_k']:.2f} | "
                f"LOC:Hit5={r['loc_hit5']:.3f}/AllEv={r['loc_allev']:.3f}(mh={r['loc_mh']:.3f})/k={r['loc_k']:.2f}"
            )

        # 6. Diagnose remaining misses on DEV_MULTIHOP_80 under top 0ms winner
        top_cfg = grid_rows[0]
        rk_win = _build_ranked_pub(best_s1, gate_on_rel=top_cfg["gate_rel"])
        print("\n=== DIAGNOSTIC: REMAINING MULTI-HOP MISSES ON DEV_MULTIHOP_80 AFTER 0ms FIX ===")
        for label, sub in (("LME", lme_cases), ("LOC", loc_cases)):
            in_pool_miss = 0
            out_pool_miss = 0
            total_mh = 0
            examples = []
            for c in sub:
                if c.get("is_ood"):
                    continue
                is_lme = c["benchmark"] == "longmemeval_s"
                gset = set(c["gold_session_ids"] if is_lme else c["gold_dia_ids"])
                if len(gset) <= 1 and c["category"] not in ("multi-session", "temporal-reasoning", "multi_hop"):
                    continue
                total_mh += 1
                kept = _select_with_gate(
                    rk_win[c["id"]],
                    primary_cutoff=top_cfg["prim"],
                    secondary_abs=top_cfg["sec_abs"],
                    secondary_ratio=top_cfg["sec_rat"],
                )
                pool_mems = [m for m, _, _ in rk_win[c["id"]]]
                if is_lme:
                    cov_k = {str(m["session_id"]) for m in kept} & gset
                    cov_p = {str(m["session_id"]) for m in pool_mems} & gset
                else:
                    cov_k = set().union(*(set(m["dia_ids"]) & gset for m in kept)) if kept else set()
                    cov_p = set().union(*(set(m["dia_ids"]) & gset for m in pool_mems)) if pool_mems else set()
                if len(cov_k) < len(gset):
                    if len(cov_p) < len(gset):
                        out_pool_miss += 1
                    else:
                        in_pool_miss += 1
                    if len(examples) < 5:
                        examples.append((c["id"], c["category"], len(cov_k), len(cov_p), len(gset), c["question"][:90]))
            print(f"  {label}: total_mh={total_mh} | missed_outside_top32={out_pool_miss} | in_top32_but_outside_top5={in_pool_miss}")
            for ex in examples:
                print("    ex:", ex)

        # 7. Optional Stage-3: Gated Multi-Hop Sub-Query Decomposition + Max-Score Fusion on DEV_MULTIHOP_80
        if args.with_decompose:
            print("\n=== STAGE 3: GATED SUB-QUERY DECOMPOSITION + MAX-SCORE FUSION (DEV_MULTIHOP_80) ===")
            sem = asyncio.Semaphore(8)
            gw_base = rsi_env["LLM_BASE_URL"]
            gw_key = rsi_env["LLM_API_KEY"]
            dec_model = rsi_env.get("LLM_MODEL", "deepseek-v4-flash")

            async def _decompose_one(c: dict[str, Any]) -> tuple[str, bool, list[str], float]:
                rec = await call_gateway_llm(
                    http_client,
                    base_url=gw_base,
                    api_key=gw_key,
                    model=dec_model,
                    system_prompt=DECOMPOSE_SYSTEM,
                    user_prompt=c["question"],
                    ledger=ledger,
                    stage="slice2c_dev_decompose",
                    sem=sem,
                    max_tokens=180,
                    json_mode=True,
                )
                obj = parse_json_object(rec.content) if rec.ok else None
                is_mh = bool((obj or {}).get("is_multihop"))
                subs = [str(s).strip() for s in ((obj or {}).get("sub_queries") or []) if str(s).strip()][:3]
                return c["id"], is_mh, subs, rec.latency_ms

            dec_results = await asyncio.gather(*(_decompose_one(c) for c in all_pub_cases))
            dec_map = {qid: (is_mh, subs, lat) for qid, is_mh, subs, lat in dec_results}
            trig_cnt = sum(1 for _, (is_mh, subs, _) in dec_map.items() if is_mh and len(subs) >= 2)
            print(f"  LLM Decomposer triggered on {trig_cnt}/{len(all_pub_cases)} DEV_MULTIHOP_80 queries")

            all_subs = sorted({s for _, (is_mh, subs, _) in dec_map.items() if is_mh and len(subs) >= 2 for s in subs})
            sub_vecs = dict(zip(all_subs, await sf.embed_texts(http_client, all_subs, is_query=True))) if all_subs else {}

            async def _fused_rank_case(c: dict[str, Any]) -> tuple[str, list[tuple[dict[str, Any], float, float]]]:
                qid = c["id"]
                is_mh, subs, _ = dec_map[qid]
                base_rows = rk_win[qid]
                if not (is_mh and len(subs) >= 2):
                    return qid, base_rows
                mems = c["memories"] if c["benchmark"] == "longmemeval_s" else loc_conv_mems[c["conv_id"]]
                ref_iso = str(c.get("question_date") or "2023-12-31T00:00:00+00:00")
                best_by_id: dict[int, tuple[dict[str, Any], float, float]] = {int(m["id"]): (m, rs, gs) for m, rs, gs in base_rows}

                # For each sub-query, shortlist Top-12 via bounded_clean_lex and rerank with Qwen3-Reranker
                for sq in subs:
                    sq_toks = extract_query_terms(sq)
                    sl = _shortlist_indices(mems, sq, sq_toks, sub_vecs[sq], m_vecs, "bounded_clean_lex", 12)
                    sq_mems = [mems[i] for i, _ in sl]
                    sq_ce = await sf.rerank_docs(http_client, sq, [str(m["content"]) for m in sq_mems])
                    for (idx, cos), ce in zip(sl, sq_ce):
                        m = mems[idx]
                        rel, imp, dec = _prod_rel_imp_dec(m, sq, sq_toks, parse_age_days(m["confirmed_at"], ref_iso), cos, float(ce))
                        rs = round(rel * imp * dec, 6)
                        gs = rel if top_cfg["gate_rel"] else rs
                        mid = int(m["id"])
                        prev = best_by_id.get(mid)
                        # Take max of original query score & sub-query score (slightly damped 0.92 so exact full-query hit stays #1)
                        damped_rs = round(0.92 * rs, 6)
                        damped_gs = round(0.92 * gs, 6)
                        if prev is None or damped_rs > prev[1]:
                            best_by_id[mid] = (m, damped_rs, max(damped_gs, prev[2] if prev else 0.0))

                fused = sorted(best_by_id.values(), key=lambda x: (x[1], int(x[0]["id"])), reverse=True)
                return qid, fused

            fused_map = dict(await asyncio.gather(*(_fused_rank_case(c) for c in all_pub_cases)))
            for label, sub in (("LME_DEV40", lme_cases), ("LOC_DEV40", loc_cases)):
                k0 = {c["id"]: _select_with_gate(rk_win[c["id"]], primary_cutoff=top_cfg["prim"], secondary_abs=top_cfg["sec_abs"], secondary_ratio=top_cfg["sec_rat"]) for c in sub}
                k1 = {c["id"]: _select_with_gate(fused_map[c["id"]], primary_cutoff=top_cfg["prim"], secondary_abs=top_cfg["sec_abs"], secondary_ratio=top_cfg["sec_rat"]) for c in sub}
                m0 = _eval_public_cases(sub, k0)
                m1 = _eval_public_cases(sub, k1)
                print(f"  {label} BEFORE decompose: Hit5={m0['hit_at_5']:.4f} AllEv5={m0['all_ev_at_5']:.4f} MRR={m0['mrr']:.4f} OOD_F1={m0['ood_f1']:.4f} cats={m0['by_cat']}")
                print(f"  {label} AFTER  decompose: Hit5={m1['hit_at_5']:.4f} AllEv5={m1['all_ev_at_5']:.4f} MRR={m1['mrr']:.4f} OOD_F1={m1['ood_f1']:.4f} cats={m1['by_cat']}")
            print(f"  Total spend after Stage 3: ¥{ledger.total_cny:.4f}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--with-decompose", action="store_true")
    args = parser.parse_args()
    asyncio.run(run_ablation(args))


if __name__ == "__main__":
    main()
