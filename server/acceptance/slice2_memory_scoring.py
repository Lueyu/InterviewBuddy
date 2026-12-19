"""Pure scoring arms, retrieval metrics, and 4-bucket error attribution for Slice-2 Memory Ablation."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.ai.memory.long_term.ranking import (
    _IDENTITY_ANCHOR_TYPES,
    _PROJECT_QUERY_RE,
)
from app.ai.memory.long_term.ranking import memory_importance as prod_memory_importance
from app.ai.memory.long_term.ranking import memory_time_decay as prod_memory_time_decay
from app.ai.rag.knowledge_indexer import extract_query_terms

# Frozen pre-pruning legacy production constants so Arm 2 (legacy_prod) stays 100% reproducible!
LEGACY_BGE_FLOOR = 0.36
LEGACY_RECALL_CUTOFF = 0.35
_LEGACY_PROFILE_PREF_TYPES: frozenset[str] = frozenset({"CareerGoal", "Preference", "LearningPreference"})
LEGACY_TYPE_IMPORTANCE: dict[str, float] = {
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
LEGACY_DECAY_PROFILE: dict[str, tuple[float, float]] = {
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


@dataclass(frozen=True)
class CalibratedParams:
    w_ce: float = 0.70
    w_dense: float = 0.20
    w_lex: float = 0.10
    ce_transform: str = "linear"  # "linear" | "sqrt"
    dense_floor: float = 0.20
    decay_mode: str = "simple_3tier"  # "none" | "simple_3tier" | "legacy_14tier"
    importance_mode: str = "flat"  # "flat" | "legacy_type_boosts"
    cutoff: float = 0.24

    def to_dict(self) -> dict[str, Any]:
        return {
            "w_ce": self.w_ce,
            "w_dense": self.w_dense,
            "w_lex": self.w_lex,
            "ce_transform": self.ce_transform,
            "dense_floor": self.dense_floor,
            "decay_mode": self.decay_mode,
            "importance_mode": self.importance_mode,
            "cutoff": self.cutoff,
        }


def compute_tok_cov(query: str, content: str, q_tokens: list[str] | None = None) -> float:
    toks = q_tokens if q_tokens is not None else extract_query_terms(query)
    if not toks:
        return 0.0
    low = str(content or "").casefold()
    hits = sum(1 for tok in toks if tok in low)
    return min(1.0, hits / max(1, min(len(toks), 4)))


def _legacy_importance_dict(mem: dict[str, Any]) -> float:
    base = LEGACY_TYPE_IMPORTANCE.get(str(mem.get("mtype") or ""), 0.85)
    exp_imp = mem.get("importance")
    if isinstance(exp_imp, (int, float)) and math.isfinite(exp_imp) and exp_imp > 0:
        imp_factor = 0.85 + 0.30 * max(0.1, min(1.0, float(exp_imp)))
    else:
        imp_factor = 1.0
    tier_boost = 1.12 if mem.get("tier") == "core" else 1.0
    user_boost = 1.05 if mem.get("source") == "USER" else 1.0
    conf = float(mem.get("extract_confidence") if mem.get("extract_confidence") is not None else 0.9)
    conf_factor = 0.92 + 0.08 * max(0.0, min(1.0, conf))
    return round(base * imp_factor * tier_boost * user_boost * conf_factor, 6)


def _decay_for_age(mtype: str, age_days: float, mode: str) -> float:
    age = max(0.0, float(age_days))
    if mode == "none":
        return 1.0
    if mode == "simple_3tier":
        if mtype in ("Identity", "StandingRule"):
            half_life, floor = 365.0, 0.90
        elif mtype in ("CareerGoal", "Preference", "LearningPreference", "ProjectDecision"):
            half_life, floor = 165.0, 0.70
        else:
            half_life, floor = 45.0, 0.50
        return round(floor + (1.0 - floor) * math.pow(2.0, -age / half_life), 6)
    half_life, floor = LEGACY_DECAY_PROFILE.get(mtype, (60.0, 0.50))
    return round(floor + (1.0 - floor) * math.pow(2.0, -age / half_life), 6)


def score_arm0_lexical(mem: dict[str, Any], query: str, q_tokens: list[str], age_days: float) -> float:
    """Arm 0: Pure local no-key lexical floor (zero embeddings, zero rerank)."""
    tok_cov = compute_tok_cov(query, str(mem.get("content") or ""), q_tokens)
    mtype = str(mem.get("mtype") or "")
    raw_rel = 0.30 * tok_cov
    floor = 0.26 if mtype in _IDENTITY_ANCHOR_TYPES else 0.05
    rel_gate = 0.14 if mtype in _LEGACY_PROFILE_PREF_TYPES else 0.08
    rel = min(1.0, max(floor, 0.26 + raw_rel)) if raw_rel > rel_gate else floor
    return round(rel * _legacy_importance_dict(mem) * _decay_for_age(mtype, age_days, "legacy_14tier"), 6)


def score_arm2_legacy_prod(
    mem: dict[str, Any],
    query: str,
    q_tokens: list[str],
    age_days: float,
    *,
    raw_cos: float,
    ce_prob: float | None,
) -> float:
    """Arm 2: Exact pre-pruning production `ranking.py` formula (BGE 0.36 floor + sqrt(ce) + 30+ magic constants)."""
    mtype = str(mem.get("mtype") or "")
    cal_dense = max(0.0, (raw_cos - LEGACY_BGE_FLOOR) / (1.0 - LEGACY_BGE_FLOOR))
    tok_cov = compute_tok_cov(query, str(mem.get("content") or ""), q_tokens)
    ce_signal = math.sqrt(max(0.0, float(ce_prob))) if ce_prob is not None else 0.0
    raw_rel = 0.80 * ce_signal + 0.35 * cal_dense + 0.30 * tok_cov
    if mtype in ("ProjectUnderstanding", "ProjectDecision") and _PROJECT_QUERY_RE.search(query):
        raw_rel = max(raw_rel, 0.22)
    floor = 0.26 if mtype in _IDENTITY_ANCHOR_TYPES else 0.05
    rel_gate = 0.14 if mtype in _LEGACY_PROFILE_PREF_TYPES else 0.08
    rel = min(1.0, max(floor, 0.26 + raw_rel)) if raw_rel > rel_gate else floor
    return round(rel * _legacy_importance_dict(mem) * _decay_for_age(mtype, age_days, "legacy_14tier"), 6)


def _simple_importance_dict(mem: dict[str, Any]) -> float:
    """Pruned minimal importance: single clean factor from explicit importance without 14 magic type floats."""
    exp_imp = mem.get("importance")
    if isinstance(exp_imp, (int, float)) and math.isfinite(exp_imp) and exp_imp > 0:
        return round(0.85 + 0.25 * max(0.1, min(1.0, float(exp_imp))), 6)
    return 1.0


def score_calibrated(
    mem: dict[str, Any],
    query: str,
    q_tokens: list[str],
    age_days: float,
    *,
    raw_cos: float,
    ce_prob: float | None,
    params: CalibratedParams,
) -> float:
    """Arm 1 (minimal neural) / Arm 3 (DEV-calibrated clean ranking)."""
    mtype = str(mem.get("mtype") or "")
    denom = max(1e-6, 1.0 - params.dense_floor)
    cal_dense = max(0.0, (raw_cos - params.dense_floor) / denom)
    tok_cov = compute_tok_cov(query, str(mem.get("content") or ""), q_tokens)

    if ce_prob is not None:
        ce_sig = math.sqrt(max(0.0, float(ce_prob))) if params.ce_transform == "sqrt" else max(0.0, float(ce_prob))
        rel = params.w_ce * ce_sig + params.w_dense * cal_dense + params.w_lex * tok_cov
    else:
        w_sum = max(1e-6, params.w_dense + params.w_lex)
        rel = (params.w_dense / w_sum) * cal_dense + (params.w_lex / w_sum) * tok_cov

    if params.importance_mode == "legacy_type_boosts":
        imp = _legacy_importance_dict(mem)
    elif params.importance_mode == "simple_importance":
        imp = _simple_importance_dict(mem)
    else:
        imp = 1.0
    dec = _decay_for_age(mtype, age_days, params.decay_mode)
    return round(rel * imp * dec, 6)


def evaluate_in_domain_retrieval(
    queries: list[dict[str, Any]],
    scored_by_qid: dict[str, list[tuple[dict[str, Any], float]]],
    *,
    cutoff: float,
    top_k: int = 5,
) -> dict[str, Any]:
    """Compute Recall@1/3/5, MRR, nDCG@5, Fresh-Over-Stale rate, OOD F1, False-Rejection Rate, and Composite Objective."""
    recall1_list: list[float] = []
    recall3_list: list[float] = []
    recall5_list: list[float] = []
    mrr_list: list[float] = []
    ndcg5_list: list[float] = []
    fresh_over_stale_hits: list[float] = []
    answerable_abstained = 0
    answerable_total = 0

    ood_tp = 0  # OOD query correctly rejected (0 items >= cutoff)
    ood_fn = 0  # OOD query leaked (>=1 item >= cutoff)
    ood_fp = 0  # Answerable query falsely rejected (0 items >= cutoff)

    per_archetype: dict[str, dict[str, list[float]]] = {}

    for q in queries:
        qid = q["id"]
        arch = str(q.get("archetype") or "other")
        per_archetype.setdefault(arch, {"recall5": [], "mrr": [], "ood_correct": []})
        ranked = scored_by_qid.get(qid) or []
        kept = [(m, s) for m, s in ranked if s >= cutoff][:top_k]
        kept_ids = [int(m["id"]) for m, _ in kept]

        if q.get("is_ood"):
            if len(kept_ids) == 0:
                ood_tp += 1
                per_archetype[arch]["ood_correct"].append(1.0)
            else:
                ood_fn += 1
                per_archetype[arch]["ood_correct"].append(0.0)
            continue

        answerable_total += 1
        gold_ids = {int(x) for x in q.get("gold_ids") or []}
        stale_ids = {int(x) for x in q.get("stale_ids") or []}

        if len(kept_ids) == 0:
            answerable_abstained += 1
            ood_fp += 1

        def _rec(k: int, _kept: list[int] = kept_ids, _gold: set[int] = gold_ids) -> float:
            if not _gold:
                return 1.0
            return len(set(_kept[:k]) & _gold) / len(_gold)

        r1, r3, r5 = _rec(1), _rec(3), _rec(5)
        recall1_list.append(r1)
        recall3_list.append(r3)
        recall5_list.append(r5)
        per_archetype[arch]["recall5"].append(r5)

        rr = 0.0
        for rank_idx, mid in enumerate(kept_ids, start=1):
            if mid in gold_ids:
                rr = 1.0 / rank_idx
                break
        mrr_list.append(rr)
        per_archetype[arch]["mrr"].append(rr)

        dcg = sum((1.0 / math.log2(i + 2)) for i, mid in enumerate(kept_ids[:5]) if mid in gold_ids)
        idcg = sum((1.0 / math.log2(i + 2)) for i in range(min(5, len(gold_ids))))
        ndcg5_list.append(dcg / idcg if idcg > 0 else 0.0)

        if stale_ids and gold_ids:
            # Check ranking across kept items (or full ranking if kept)
            rank_pos = {int(m["id"]): idx for idx, (m, _) in enumerate(ranked)}
            best_gold_pos = min((rank_pos.get(g, 999) for g in gold_ids), default=999)
            best_stale_pos = min((rank_pos.get(st, 999) for st in stale_ids), default=999)
            # Also require gold to pass cutoff!
            gold_passed = any(g in kept_ids for g in gold_ids)
            fresh_over_stale_hits.append(1.0 if (gold_passed and best_gold_pos < best_stale_pos) else 0.0)

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 4) if xs else 0.0

    ood_prec = ood_tp / (ood_tp + ood_fp) if (ood_tp + ood_fp) > 0 else 0.0
    ood_rec = ood_tp / (ood_tp + ood_fn) if (ood_tp + ood_fn) > 0 else 0.0
    ood_f1 = (2 * ood_prec * ood_rec / (ood_prec + ood_rec)) if (ood_prec + ood_rec) > 0 else 0.0
    false_rej_rate = answerable_abstained / max(1, answerable_total)

    r5_avg = _avg(recall5_list)
    mrr_avg = _avg(mrr_list)
    fos_avg = _avg(fresh_over_stale_hits)
    objective = round(0.35 * r5_avg + 0.25 * mrr_avg + 0.20 * fos_avg + 0.20 * ood_f1, 4)

    arch_summary: dict[str, Any] = {}
    for arch, vals in sorted(per_archetype.items()):
        if vals["ood_correct"]:
            arch_summary[arch] = {"ood_abstention_acc": _avg(vals["ood_correct"]), "n": len(vals["ood_correct"])}
        else:
            arch_summary[arch] = {
                "recall_at_5": _avg(vals["recall5"]),
                "mrr": _avg(vals["mrr"]),
                "n": len(vals["recall5"]),
            }

    return {
        "cutoff": cutoff,
        "recall_at_1": _avg(recall1_list),
        "recall_at_3": _avg(recall3_list),
        "recall_at_5": r5_avg,
        "mrr": mrr_avg,
        "ndcg_at_5": _avg(ndcg5_list),
        "fresh_over_stale_rate": fos_avg,
        "ood_precision": round(ood_prec, 4),
        "ood_recall": round(ood_rec, 4),
        "ood_f1": round(ood_f1, 4),
        "false_rejection_rate": round(false_rej_rate, 4),
        "composite_objective": objective,
        "by_archetype": arch_summary,
    }


def evaluate_public_retrieval(
    cases: list[dict[str, Any]],
    scored_by_qid: dict[str, list[tuple[dict[str, Any], float]]],
    *,
    cutoff: float,
    top_k: int = 5,
) -> dict[str, Any]:
    """Evaluate LongMemEval-S (gold_session_ids) or LoCoMo (gold_dia_ids) retrieval metrics."""
    r1_list: list[float] = []
    r3_list: list[float] = []
    r5_list: list[float] = []
    all_ev_r5_list: list[float] = []
    mrr_list: list[float] = []
    ndcg5_list: list[float] = []
    ood_tp = ood_fn = ood_fp = ans_total = 0
    by_cat: dict[str, dict[str, list[float]]] = {}

    for c in cases:
        qid = c["id"]
        cat = str(c.get("category") or "other")
        by_cat.setdefault(cat, {"r5": [], "all_ev_r5": [], "mrr": [], "ood_ok": []})
        ranked = scored_by_qid.get(qid) or []
        kept = [(m, s) for m, s in ranked if s >= cutoff][:top_k]

        if c.get("is_ood"):
            ok = 1.0 if len(kept) == 0 else 0.0
            ood_tp += int(ok == 1.0)
            ood_fn += int(ok == 0.0)
            by_cat[cat]["ood_ok"].append(ok)
            continue

        ans_total += 1
        if len(kept) == 0:
            ood_fp += 1

        is_lme = c.get("benchmark") == "longmemeval_s"
        gold_set = set(c.get("gold_session_ids") if is_lme else c.get("gold_dia_ids") or [])

        def _matched_gold(
            mem_item: dict[str, Any], _is_lme: bool = is_lme, _gold: set[str] = gold_set
        ) -> set[str]:
            if _is_lme:
                sid = str(mem_item.get("session_id") or "")
                return {sid} if sid in _gold else set()
            dids = set(mem_item.get("dia_ids") or [])
            return dids & _gold

        hit_flags = [bool(_matched_gold(m)) for m, _ in kept]
        r1 = 1.0 if any(hit_flags[:1]) else 0.0
        r3 = 1.0 if any(hit_flags[:3]) else 0.0
        r5 = 1.0 if any(hit_flags[:5]) else 0.0
        covered: set[str] = set()
        for m, _ in kept[:5]:
            covered |= _matched_gold(m)
        all_ev = (len(covered) / len(gold_set)) if gold_set else 1.0

        rr = 0.0
        for rank_idx, is_hit in enumerate(hit_flags, start=1):
            if is_hit:
                rr = 1.0 / rank_idx
                break
        seen_gold_dcg: set[str] = set()
        dcg = 0.0
        for i, m_pair in enumerate(kept[:5]):
            newly_found = _matched_gold(m_pair[0]) - seen_gold_dcg
            if newly_found:
                dcg += 1.0 / math.log2(i + 2)
                seen_gold_dcg |= newly_found
        idcg = sum((1.0 / math.log2(i + 2)) for i in range(min(5, max(1, len(gold_set)))))
        ndcg = min(1.0, dcg / idcg) if idcg > 0 else 0.0

        r1_list.append(r1)
        r3_list.append(r3)
        r5_list.append(r5)
        all_ev_r5_list.append(all_ev)
        mrr_list.append(rr)
        ndcg5_list.append(ndcg)
        by_cat[cat]["r5"].append(r5)
        by_cat[cat]["all_ev_r5"].append(all_ev)
        by_cat[cat]["mrr"].append(rr)

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 4) if xs else 0.0

    ood_prec = ood_tp / (ood_tp + ood_fp) if (ood_tp + ood_fp) > 0 else 0.0
    ood_rec = ood_tp / (ood_tp + ood_fn) if (ood_tp + ood_fn) > 0 else 0.0
    ood_f1 = (2 * ood_prec * ood_rec / (ood_prec + ood_rec)) if (ood_prec + ood_rec) > 0 else 0.0

    cat_out: dict[str, Any] = {}
    for cat, vals in sorted(by_cat.items()):
        if vals["ood_ok"]:
            cat_out[cat] = {"ood_abstention_acc": _avg(vals["ood_ok"]), "n": len(vals["ood_ok"])}
        else:
            cat_out[cat] = {
                "hit_at_5": _avg(vals["r5"]),
                "all_evidence_recall_at_5": _avg(vals["all_ev_r5"]),
                "mrr": _avg(vals["mrr"]),
                "n": len(vals["r5"]),
            }

    return {
        "cutoff": cutoff,
        "hit_at_1": _avg(r1_list),
        "hit_at_3": _avg(r3_list),
        "hit_at_5": _avg(r5_list),
        "all_evidence_recall_at_5": _avg(all_ev_r5_list),
        "mrr": _avg(mrr_list),
        "ndcg_at_5": _avg(ndcg5_list),
        "ood_precision": round(ood_prec, 4),
        "ood_recall": round(ood_rec, 4),
        "ood_f1": round(ood_f1, 4),
        "false_rejection_rate": round(ood_fp / max(1, ans_total), 4),
        "by_category": cat_out,
    }


def classify_error_bucket(
    *,
    is_ood: bool,
    judge_correct: bool,
    gold_recalled: bool,
    stale_ranked_above_gold: bool,
    has_conflict_pair: bool,
) -> str | None:
    """Automatic 4-bucket error attribution: retrieval_miss | stale_memory | conflict_unresolved | generation_hallucination."""
    if judge_correct:
        return None
    if is_ood:
        # If OOD query leaked irrelevant memories -> retrieval_miss (false recall); else generation hallucinated!
        return "retrieval_miss" if not gold_recalled else "generation_hallucination"
    if not gold_recalled:
        return "retrieval_miss"
    if stale_ranked_above_gold:
        return "conflict_unresolved" if has_conflict_pair else "stale_memory"
    return "generation_hallucination"


def parse_age_days(confirmed_at_iso: str, ref_iso: str) -> float:
    try:
        dt_m = datetime.fromisoformat(confirmed_at_iso.replace("Z", "+00:00"))
        dt_r = datetime.fromisoformat(ref_iso.replace("Z", "+00:00"))
        if dt_m.tzinfo is None:
            dt_m = dt_m.replace(tzinfo=timezone.utc)
        if dt_r.tzinfo is None:
            dt_r = dt_r.replace(tzinfo=timezone.utc)
        return max(0.0, (dt_r - dt_m).total_seconds() / 86400.0)
    except Exception:
        return 30.0


def build_memory_item_from_dict(mem: dict[str, Any], ref_now: datetime) -> Any:
    """Construct an in-memory `MemoryItem` object for testing ACTUAL production `rank_memories_hybrid`."""
    from app.models import MemoryItem

    age = float(mem.get("age_days", 0.0))
    ts = ref_now - timedelta(days=age) if "age_days" in mem else datetime.fromisoformat(
        str(mem.get("confirmed_at") or ref_now.isoformat()).replace("Z", "+00:00")
    )
    return MemoryItem(
        id=int(mem["id"]),
        workspace_id=1,
        mtype=str(mem.get("mtype") or "EpisodicNote"),
        tier=str(mem.get("tier") or MemoryItem.TIER_LONG_TERM),
        content=str(mem.get("content") or ""),
        source=str(mem.get("source") or "USER"),
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        importance=float(mem.get("importance") or 0.85),
        extract_confidence=float(mem.get("extract_confidence") or 0.9),
        confirmed_at=ts,
        created_at=ts,
        meta=dict(mem.get("meta") or {}),
    )


__all__ = [
    "CalibratedParams",
    "LEGACY_BGE_FLOOR",
    "LEGACY_RECALL_CUTOFF",
    "build_memory_item_from_dict",
    "classify_error_bucket",
    "compute_tok_cov",
    "evaluate_in_domain_retrieval",
    "evaluate_public_retrieval",
    "parse_age_days",
    "prod_memory_importance",
    "prod_memory_time_decay",
    "score_arm0_lexical",
    "score_arm2_legacy_prod",
    "score_calibrated",
]
