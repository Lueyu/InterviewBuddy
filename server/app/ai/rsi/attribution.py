"""Control-vs-Canary & Release SHA cohort attribution analytics for the RSI Control Plane (M3/M5).

Hardening guarantees (M5):
- Excludes internal Online Judge LLM calls (`rsi.online_judge.*`) from user latency/cost cohorts.
- Aligns metric `kind` and Online Judge `(target_kind, rubric_version)` before computing deltas.
- Separates heterogeneous (`same_family_judge=False`) vs same-family judge evaluations.
- Stratifies TTFT & cost by `prompt_tokens` context-length buckets (`<2k / 2k-8k / >=8k`)
  and tracks `distinct_workspaces` for Simpson's Paradox / causality protection.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.cache_metrics import compute_cache_and_reasoning_deltas, summarize_cache_and_reasoning
from app.ai.rsi.context import get_release_sha
from app.ai.rsi.online_judge import check_judge_safety_fuse
from app.ai.rsi.tool_reliability import collect_tool_call_clusters, summarize_tool_spans_for_cohort
from app.ai.telemetry.agent_metrics import percentile, stream_ttfts
from app.models.metric import AgentMetric
from app.models.rsi import MessageFeedback, RsiEvalJob, RsiExperiment, RsiOnlineEval

CONTEXT_BUCKETS: tuple[str, ...] = ("short_lt_2k", "medium_2k_8k", "long_ge_8k")


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def context_length_bucket(prompt_tokens: int | None) -> str:
    if prompt_tokens is None or prompt_tokens < 0:
        return "unknown"
    if prompt_tokens < 2000:
        return "short_lt_2k"
    if prompt_tokens < 8000:
        return "medium_2k_8k"
    return "long_ge_8k"


def _is_internal_judge_metric(m: AgentMetric) -> bool:
    pb = str(getattr(m, "prompt_bundle_version", "") or "").lower()
    kind = str(getattr(m, "kind", "") or "").lower()
    return pb.startswith("rsi.online_judge") or kind.startswith("rsi.online_judge")


def _primary_eval_kind_for_domain(target_domain: str | None) -> str | None:
    dom = str(target_domain or "").strip().lower()
    if dom == "scoring":
        return "exam_scoring"
    if dom in {"prompt", "react", "rag", "routing", "workflow"}:
        return "study_chat"
    return None


def _metric_matches_domain(m: AgentMetric, target_domain: str | None) -> bool:
    dom = str(target_domain or "").strip().lower()
    kind = str(getattr(m, "kind", "") or "").lower()
    if not dom or not kind or kind == "llm" or kind.startswith("llm:"):
        return True
    if dom == "scoring":
        return "scor" in kind or "exam" in kind
    if dom == "voice":
        return "voice" in kind or "battle_report" in kind
    if dom == "edge":
        return "edge" in kind or "device" in kind
    if dom in {"prompt", "react", "rag", "routing", "workflow"}:
        return "study" in kind or "chat" in kind or "rag" in kind or "route" in kind
    return True


def _summarize_metric_rows(
    metrics: list[AgentMetric],
    evals: list[RsiOnlineEval],
    feedbacks: list[MessageFeedback],
) -> dict[str, Any]:
    clean_metrics = [m for m in metrics if not _is_internal_judge_metric(m)]
    calls = len(clean_metrics)
    errors = sum(1 for m in clean_metrics if not m.ok)
    durations = [int(m.duration_ms or 0) for m in clean_metrics]
    ttfts = stream_ttfts(clean_metrics)
    costs = [float(m.cost_cny or 0.0) for m in clean_metrics if m.cost_basis == "configured_price"]
    tokens_list = [int(m.total_tokens) for m in clean_metrics if (m.total_tokens or 0) > 0]
    distinct_workspaces = len({int(m.workspace_id) for m in clean_metrics if m.workspace_id is not None})
    distinct_sessions = len({
        str(m.correlation_id or m.trace_id or m.id)
        for m in clean_metrics
    })

    # Context-length stratified metrics for TTFT & cost
    bucket_rows: dict[str, list[AgentMetric]] = defaultdict(list)
    for m in clean_metrics:
        bucket_rows[context_length_bucket(m.prompt_tokens)].append(m)
    context_buckets: dict[str, dict[str, Any]] = {}
    for b_name, rows in sorted(bucket_rows.items()):
        b_ttfts = stream_ttfts(rows)
        b_costs = [float(r.cost_cny or 0.0) for r in rows if r.cost_basis == "configured_price"]
        context_buckets[b_name] = {
            "calls": len(rows),
            "ttft_count": len(b_ttfts),
            "p95_ttft_ms": percentile(b_ttfts, 0.95),
            "avg_cost_cny": round(sum(b_costs) / len(b_costs), 6) if b_costs else None,
        }

    eval_scores = [float(e.overall_score) for e in evals]
    hetero_evals = [e for e in evals if not bool(e.same_family_judge)]
    same_family_evals = [e for e in evals if bool(e.same_family_judge)]
    hetero_scores = [float(e.overall_score) for e in hetero_evals]

    by_rubric_all: dict[str, list[float]] = defaultdict(list)
    by_rubric_hetero: dict[str, list[float]] = defaultdict(list)
    for e in evals:
        rk = f"{e.target_kind}:{e.rubric_version}"
        by_rubric_all[rk].append(float(e.overall_score))
        if not bool(e.same_family_judge):
            by_rubric_hetero[rk].append(float(e.overall_score))

    judge_by_rubric = {
        rk: {
            "total_count": len(vals),
            "total_avg": round(sum(vals) / len(vals), 3) if vals else None,
            "hetero_count": len(by_rubric_hetero.get(rk, [])),
            "hetero_avg": (
                round(sum(by_rubric_hetero[rk]) / len(by_rubric_hetero[rk]), 3)
                if by_rubric_hetero.get(rk)
                else None
            ),
        }
        for rk, vals in sorted(by_rubric_all.items())
    }

    fb_total = len(feedbacks)
    fb_down = sum(1 for f in feedbacks if f.rating == "down")
    cache_reasoning = summarize_cache_and_reasoning(clean_metrics)

    return {
        "calls": calls,
        "errors": errors,
        "error_rate_pct": round(100.0 * errors / calls, 2) if calls else None,
        "p95_latency_ms": percentile(durations, 0.95),
        "p95_ttft_ms": percentile(ttfts, 0.95),
        "ttft_count": len(ttfts),
        "avg_total_tokens": round(sum(tokens_list) / len(tokens_list), 1) if tokens_list else None,
        "avg_cost_cny": round(sum(costs) / len(costs), 6) if costs else None,
        "distinct_workspaces": distinct_workspaces,
        "distinct_sessions": distinct_sessions,
        "context_buckets": context_buckets,
        **cache_reasoning,
        "judge_count": len(eval_scores),
        "judge_avg_score": round(sum(eval_scores) / len(eval_scores), 3) if eval_scores else None,
        "judge_hetero_count": len(hetero_scores),
        "judge_hetero_avg_score": round(sum(hetero_scores) / len(hetero_scores), 3) if hetero_scores else None,
        "judge_same_family_count": len(same_family_evals),
        "judge_by_rubric": judge_by_rubric,
        "feedback_total": fb_total,
        "feedback_down": fb_down,
        "feedback_down_rate_pct": round(100.0 * fb_down / fb_total, 1) if fb_total else None,
    }


async def compute_experiment_comparison(
    session: AsyncSession,
    exp: RsiExperiment,
    *,
    window_hours: int = 24,
) -> dict[str, Any]:
    """Compute side-by-side Control vs Canary (Tier 1) or Baseline vs Release SHA (Tier 2) cohort metrics."""
    now = datetime.now(timezone.utc)
    created = exp.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    since = max(created or (now - timedelta(hours=window_hours)), now - timedelta(hours=window_hours))

    if exp.tier == RsiExperiment.TIER_1:
        m_rows = (
            await session.scalars(
                select(AgentMetric).where(
                    AgentMetric.is_eval.is_(False),
                    AgentMetric.experiment_id == exp.id,
                    AgentMetric.created_at >= since,
                ).limit(4000)
            )
        ).all()
        e_rows = (
            await session.scalars(
                select(RsiOnlineEval).where(
                    RsiOnlineEval.is_eval.is_(False),
                    RsiOnlineEval.experiment_id == exp.id,
                    RsiOnlineEval.created_at >= since,
                ).limit(2000)
            )
        ).all()
        f_rows = (
            await session.scalars(
                select(MessageFeedback).where(
                    MessageFeedback.is_eval.is_(False),
                    MessageFeedback.experiment_id == exp.id,
                    MessageFeedback.created_at >= since,
                ).limit(2000)
            )
        ).all()

        ctrl_m_all = [m for m in m_rows if m.variant == "control"]
        can_m_all = [m for m in m_rows if m.variant == "canary"]
        ctrl_e_all = [e for e in e_rows if e.variant == "control"]
        can_e_all = [e for e in e_rows if e.variant == "canary"]
        ctrl_f = [f for f in f_rows if f.variant == "control"]
        can_f = [f for f in f_rows if f.variant == "canary"]
    else:
        target_sha = exp.release_sha or ""
        base_sha = exp.baseline_release_sha or ""
        shas = [s for s in (target_sha, base_sha) if s]
        baseline_cutoff = now - timedelta(days=7)
        m_rows = (
            await session.scalars(
                select(AgentMetric).where(
                    AgentMetric.is_eval.is_(False),
                    AgentMetric.release_sha.in_(shas) if shas else False,
                    AgentMetric.created_at >= baseline_cutoff,
                ).limit(4000)
            )
        ).all() if shas else []
        e_rows = (
            await session.scalars(
                select(RsiOnlineEval).where(
                    RsiOnlineEval.is_eval.is_(False),
                    RsiOnlineEval.release_sha.in_(shas) if shas else False,
                    RsiOnlineEval.created_at >= baseline_cutoff,
                ).limit(2000)
            )
        ).all() if shas else []
        f_rows = (
            await session.scalars(
                select(MessageFeedback).where(
                    MessageFeedback.is_eval.is_(False),
                    MessageFeedback.release_sha.in_(shas) if shas else False,
                    MessageFeedback.created_at >= baseline_cutoff,
                ).limit(2000)
            )
        ).all() if shas else []

        ctrl_m_all = [m for m in m_rows if base_sha and m.release_sha == base_sha]
        can_m_all = [m for m in m_rows if target_sha and m.release_sha == target_sha and m.created_at >= since]
        ctrl_e_all = [e for e in e_rows if base_sha and e.release_sha == base_sha]
        can_e_all = [e for e in e_rows if target_sha and e.release_sha == target_sha and e.created_at >= since]
        ctrl_f = [f for f in f_rows if base_sha and f.release_sha == base_sha]
        can_f = [f for f in f_rows if target_sha and f.release_sha == target_sha and f.created_at >= since]

    # Prefer domain-aligned metric kinds when present so exam/chat calls do not confound each other.
    dom_ctrl_m = [m for m in ctrl_m_all if _metric_matches_domain(m, exp.target_domain)]
    dom_can_m = [m for m in can_m_all if _metric_matches_domain(m, exp.target_domain)]
    ctrl_m = dom_ctrl_m if (dom_ctrl_m or dom_can_m) else ctrl_m_all
    can_m = dom_can_m if (dom_ctrl_m or dom_can_m) else can_m_all

    primary_eval_kind = _primary_eval_kind_for_domain(exp.target_domain)
    if primary_eval_kind:
        dom_ctrl_e = [e for e in ctrl_e_all if e.target_kind == primary_eval_kind]
        dom_can_e = [e for e in can_e_all if e.target_kind == primary_eval_kind]
        ctrl_e = dom_ctrl_e if (dom_ctrl_e or dom_can_e) else ctrl_e_all
        can_e = dom_can_e if (dom_ctrl_e or dom_can_e) else can_e_all
    else:
        ctrl_e, can_e = ctrl_e_all, can_e_all

    control = _summarize_metric_rows(ctrl_m, ctrl_e, ctrl_f)
    canary = _summarize_metric_rows(can_m, can_e, can_f)
    if exp.tier == RsiExperiment.TIER_1:
        ctrl_tools = await summarize_tool_spans_for_cohort(session, since=since, experiment_id=exp.id, variant="control")
        can_tools = await summarize_tool_spans_for_cohort(session, since=since, experiment_id=exp.id, variant="canary")
    else:
        ctrl_tools = await summarize_tool_spans_for_cohort(session, since=baseline_cutoff, release_sha=base_sha or None)
        can_tools = await summarize_tool_spans_for_cohort(session, since=since, release_sha=target_sha or None)
    control.update(ctrl_tools)
    canary.update(can_tools)

    def _delta(a: float | None, b: float | None) -> float | None:
        if a is None or b is None:
            return None
        return round(b - a, 3)

    # Strict rubric_version + heterogeneous judge alignment
    ctrl_rubrics = control["judge_by_rubric"]
    can_rubrics = canary["judge_by_rubric"]
    common_hetero_rubrics = [
        rk
        for rk in can_rubrics
        if rk in ctrl_rubrics
        and can_rubrics[rk]["hetero_count"] > 0
        and ctrl_rubrics[rk]["hetero_count"] > 0
    ]
    aligned_rubric: str | None = None
    hetero_judge_delta: float | None = None
    aligned_canary_hetero_count = 0
    aligned_canary_hetero_avg: float | None = None
    rubric_aligned = False
    rubric_incomparable = False

    if common_hetero_rubrics:
        aligned_rubric = max(common_hetero_rubrics, key=lambda rk: can_rubrics[rk]["hetero_count"])
        rubric_aligned = True
        aligned_canary_hetero_count = int(can_rubrics[aligned_rubric]["hetero_count"])
        aligned_canary_hetero_avg = can_rubrics[aligned_rubric]["hetero_avg"]
        hetero_judge_delta = _delta(ctrl_rubrics[aligned_rubric]["hetero_avg"], aligned_canary_hetero_avg)
    elif control["judge_hetero_count"] > 0 and canary["judge_hetero_count"] > 0:
        # Both cohorts have heterogeneous evals, but zero shared (target_kind, rubric_version) -> incomparable!
        rubric_incomparable = True
    elif canary["judge_hetero_count"] > 0:
        # Canary has heterogeneous evals on a single rubric (absolute floor check remains valid)
        hetero_rks = [rk for rk, info in can_rubrics.items() if info["hetero_count"] > 0]
        if len(hetero_rks) == 1:
            aligned_rubric = hetero_rks[0]
            aligned_canary_hetero_count = int(can_rubrics[aligned_rubric]["hetero_count"])
            aligned_canary_hetero_avg = can_rubrics[aligned_rubric]["hetero_avg"]

    # Stratified TTFT ratios across prompt_tokens context-length buckets
    stratified_ttft: dict[str, dict[str, Any]] = {}
    ctrl_buckets = control["context_buckets"]
    can_buckets = canary["context_buckets"]
    for b_name in CONTEXT_BUCKETS:
        cb = ctrl_buckets.get(b_name)
        kb = can_buckets.get(b_name)
        if not cb or not kb:
            continue
        c_p95 = cb.get("p95_ttft_ms")
        k_p95 = kb.get("p95_ttft_ms")
        stratified_ttft[b_name] = {
            "control_ttft_count": int(cb.get("ttft_count") or 0),
            "canary_ttft_count": int(kb.get("ttft_count") or 0),
            "control_p95_ttft_ms": c_p95,
            "canary_p95_ttft_ms": k_p95,
            "p95_ttft_ratio": round(k_p95 / c_p95, 3) if c_p95 and k_p95 else None,
        }

    return {
        "window_hours": window_hours,
        "control": control,
        "canary": canary,
        "stratified_ttft": stratified_ttft,
        "deltas": {
            "error_rate_pp": _delta(control["error_rate_pct"], canary["error_rate_pct"]),
            "tool_actionable_error_rate_pp": _delta(
                control.get("tool_actionable_error_rate_pct"),
                canary.get("tool_actionable_error_rate_pct"),
            ),
            "judge_score_delta": _delta(control["judge_avg_score"], canary["judge_avg_score"]),
            "hetero_judge_score_delta": hetero_judge_delta,
            "aligned_rubric": aligned_rubric,
            "aligned_canary_hetero_count": aligned_canary_hetero_count,
            "aligned_canary_hetero_avg": aligned_canary_hetero_avg,
            "rubric_aligned": rubric_aligned,
            "rubric_incomparable": rubric_incomparable,
            "p95_ttft_ratio": (
                round(canary["p95_ttft_ms"] / control["p95_ttft_ms"], 3)
                if control["p95_ttft_ms"] and canary["p95_ttft_ms"]
                else None
            ),
            "avg_tokens_ratio": (
                round(canary["avg_total_tokens"] / control["avg_total_tokens"], 3)
                if control.get("avg_total_tokens") and canary.get("avg_total_tokens")
                else None
            ),
            "avg_cost_ratio": (
                round(canary["avg_cost_cny"] / control["avg_cost_cny"], 3)
                if control["avg_cost_cny"] and canary["avg_cost_cny"]
                else None
            ),
            **compute_cache_and_reasoning_deltas(control, canary),
        },
    }


def serialize_experiment(exp: RsiExperiment, comparison: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": exp.id,
        "slug": exp.slug,
        "tier": exp.tier,
        "target_domain": exp.target_domain,
        "hypothesis": exp.hypothesis,
        "ledger_run_id": exp.ledger_run_id,
        "status": exp.status,
        "traffic_pct": exp.traffic_pct,
        "override_payload": exp.override_payload or {},
        "release_sha": exp.release_sha,
        "baseline_release_sha": exp.baseline_release_sha,
        "prev_backup_dir": exp.prev_backup_dir,
        "guardrails": exp.guardrails or {},
        "soak_until": _iso(exp.soak_until),
        "rollback_reason": exp.rollback_reason,
        "created_at": _iso(exp.created_at),
        "updated_at": _iso(exp.updated_at),
        "comparison": comparison,
    }


async def build_rsi_overview(session: AsyncSession, *, days: int = 14) -> dict[str, Any]:
    """Aggregate Online Judge 4D trends, safety fuse, active experiments, and low-score queue for `/dev/telemetry`."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    evals = (
        await session.scalars(
            select(RsiOnlineEval)
            .where(RsiOnlineEval.is_eval.is_(False), RsiOnlineEval.created_at >= cutoff)
            .order_by(RsiOnlineEval.id.desc())
            .limit(2000)
        )
    ).all()

    scores = [float(e.overall_score) for e in evals]
    dim_sums: dict[str, float] = defaultdict(float)
    dim_counts: dict[str, int] = defaultdict(int)
    tag_counter: Counter[str] = Counter()
    by_kind_scores: dict[str, list[float]] = defaultdict(list)
    by_rubric_scores: dict[str, list[float]] = defaultdict(list)
    daily_scores: dict[str, list[float]] = defaultdict(list)
    same_family_count = 0

    for e in evals:
        by_kind_scores[e.target_kind].append(float(e.overall_score))
        by_rubric_scores[f"{e.target_kind}:{e.rubric_version}"].append(float(e.overall_score))
        day_key = (_iso(e.created_at) or "")[:10]
        if day_key:
            daily_scores[day_key].append(float(e.overall_score))
        if e.same_family_judge:
            same_family_count += 1
        for k, v in (e.dimension_scores or {}).items():
            if isinstance(v, (int, float)):
                dim_sums[str(k)] += float(v)
                dim_counts[str(k)] += 1
        for tag in (e.failure_tags or []):
            if isinstance(tag, str) and tag.strip():
                tag_counter[tag.strip()] += 1

    dim_avgs = {
        k: round(dim_sums[k] / dim_counts[k], 2)
        for k in sorted(dim_sums)
        if dim_counts[k] > 0
    }
    queue_rows = (
        await session.execute(
            select(RsiEvalJob.status, func.count(RsiEvalJob.id))
            .where(RsiEvalJob.is_eval.is_(False))
            .group_by(RsiEvalJob.status)
        )
    ).all()
    queue_by_status = {str(st): int(cnt) for st, cnt in queue_rows}

    fuse = await check_judge_safety_fuse(session)
    tool_clusters, tool_summary = await collect_tool_call_clusters(
        session, cutoff=cutoff, limit=50, current_sha=get_release_sha(),
    )

    low_evals = [e for e in evals if float(e.overall_score) <= 3.0][:20]
    exps = (
        await session.scalars(
            select(RsiExperiment).order_by(RsiExperiment.updated_at.desc(), RsiExperiment.id.desc()).limit(30)
        )
    ).all()
    full_comp_ids: set[int] = set()
    for exp in exps:
        if exp.status in RsiExperiment.ACTIVE_WATCHDOG_STATUSES and len(full_comp_ids) < 5:
            full_comp_ids.add(int(exp.id))
    for exp in exps:
        if len(full_comp_ids) >= 5:
            break
        full_comp_ids.add(int(exp.id))
    exp_items = []
    for exp in exps:
        comp = await compute_experiment_comparison(session, exp) if int(exp.id) in full_comp_ids else None
        exp_items.append(serialize_experiment(exp, comp))

    from app.ai.rsi.flywheel_stages import build_flywheel_stages
    from app.ai.rsi.meta_eval import compute_judge_meta_eval

    meta_eval = await compute_judge_meta_eval(session, cutoff=cutoff, evals=evals)
    flywheel_stages = await build_flywheel_stages(
        session,
        days=days,
        tool_clusters=tool_clusters,
        experiments=exps,
        exp_items=exp_items,
        safety_fuse=fuse,
        current_release_sha=get_release_sha(),
    )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": days,
        "flywheel_stages": flywheel_stages,
        "meta_eval": meta_eval,
        "online_judge": {
            "total_evaluated": len(evals),
            "avg_overall_score": round(sum(scores) / len(scores), 2) if scores else None,
            "dimension_averages": dim_avgs,
            "by_kind": {
                k: {"count": len(vs), "avg_score": round(sum(vs) / len(vs), 2)}
                for k, vs in by_kind_scores.items()
            },
            "by_rubric": {
                k: {"count": len(vs), "avg_score": round(sum(vs) / len(vs), 2)}
                for k, vs in sorted(by_rubric_scores.items())
            },
            "same_family_ratio": round(100.0 * same_family_count / len(evals), 1) if evals else None,
            "top_failure_tags": [{"tag": t, "count": int(c)} for t, c in tag_counter.most_common(10)],
            "daily_trend": [
                {"date": d, "count": len(vs), "avg_score": round(sum(vs) / len(vs), 2)}
                for d, vs in sorted(daily_scores.items())
            ],
            "queue_by_status": queue_by_status,
            "safety_fuse": fuse,
        },
        "experiments": exp_items,
        "tool_reliability": {
            "summary": tool_summary,
            "top_clusters": [c for c in tool_clusters if c.get("error_family") != "expected_guard"][:10],
        },
        "low_score_evals": [
            {
                "id": e.id,
                "target_kind": e.target_kind,
                "target_id": e.target_id,
                "rubric_version": e.rubric_version,
                "same_family_judge": bool(e.same_family_judge),
                "overall_score": e.overall_score,
                "dimension_scores": e.dimension_scores or {},
                "failure_tags": e.failure_tags or [],
                "rationale": e.rationale,
                "judge_model": e.judge_model,
                "release_sha": e.release_sha,
                "experiment_id": e.experiment_id,
                "variant": e.variant,
                "created_at": _iso(e.created_at),
            }
            for e in low_evals
        ],
    }
