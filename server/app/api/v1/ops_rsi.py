"""Owner-only RSI control plane, Online Judge overview, ledger, pull, and OTel trace routes."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Literal as TypingLiteral

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from pydantic import Field as PydanticField
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_local_owner
from app.api.v1.ops_metrics import _agent_block, _engine_block, _parent_attr, _quality_block
from app.api.v1.ops_trajectory import _feedback_block, _trajectory_block
from app.db import get_session
from app.models import Trace

router = APIRouter()


class RsiExperimentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    slug: str = PydanticField(min_length=3, max_length=96, pattern=r"^[a-z0-9][a-z0-9._-]{2,95}$")
    tier: TypingLiteral["tier1_config", "tier2_release"] = "tier1_config"
    target_domain: TypingLiteral[
        "prompt", "react", "rag", "routing", "workflow", "scoring", "voice", "edge", "bugfix", "feedback"
    ]
    hypothesis: str = PydanticField(min_length=5, max_length=2000)
    ledger_run_id: str | None = PydanticField(default=None, max_length=64)
    override_payload: dict = PydanticField(default_factory=dict)
    release_sha: str | None = PydanticField(default=None, max_length=40)
    baseline_release_sha: str | None = PydanticField(default=None, max_length=40)
    prev_backup_dir: str | None = PydanticField(default=None, max_length=320)
    guardrails: dict = PydanticField(default_factory=dict)


class RsiExperimentTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    target_status: TypingLiteral[
        "DEV_ONLY", "CANARY_10", "CANARY_30", "FULL_100", "SOAK", "COMPLETED", "ROLLED_BACK"
    ]
    reason: str | None = PydanticField(default=None, max_length=500)


_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"DEV_ONLY", "CANARY_10", "SOAK", "ROLLED_BACK"},
    "DEV_ONLY": {"CANARY_10", "CANARY_30", "FULL_100", "COMPLETED", "ROLLED_BACK"},
    "CANARY_10": {"CANARY_30", "FULL_100", "COMPLETED", "ROLLED_BACK"},
    "CANARY_30": {"FULL_100", "COMPLETED", "ROLLED_BACK"},
    "FULL_100": {"COMPLETED", "ROLLED_BACK"},
    "SOAK": {"COMPLETED", "ROLLED_BACK"},
    "COMPLETED": set(),
    "ROLLED_BACK": set(),
}

_STATUS_TRAFFIC_PCT: dict[str, int] = {
    "DRAFT": 0,
    "DEV_ONLY": 0,
    "CANARY_10": 10,
    "CANARY_30": 30,
    "FULL_100": 100,
    "SOAK": 100,
    "COMPLETED": 100,
    "ROLLED_BACK": 0,
}


@router.get("/ops/rsi/overview")
async def ops_rsi_overview(
    days: int = Query(14, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only RSI Experiment Lab overview: Online Judge 4D trends, fuse, experiments & low-score queue."""
    from app.ai.rsi.attribution import build_rsi_overview
    from app.ai.rsi.meta_eval import _parse_msg_id_from_trigger_ref, _parse_study_chat_target_msg_id

    data = await build_rsi_overview(session, days=days)
    # Attach implicit feedback directly so Tab 5 avoids firing the heavyweight `/ops/metrics/summary` endpoint
    try:
        async with session.begin_nested():
            fb_block = await _parent_attr("_feedback_block", _feedback_block)(session, days)
        data["implicit_feedback"] = fb_block.get("implicit_rates_pct") if isinstance(fb_block, dict) else None
    except Exception:
        data.setdefault("implicit_feedback", None)

    # Batch-resolve Trace short_code for low_score_evals (`msg:<id>` -> `Trace.short_code`)
    low_evals = data.get("low_score_evals") or []
    mid_to_evals: dict[int, list[dict]] = {}
    for ev in low_evals:
        if ev.get("target_kind") == "study_chat":
            mid = _parse_study_chat_target_msg_id(ev.get("target_id"))
            if mid is not None:
                mid_to_evals.setdefault(mid, []).append(ev)
    if mid_to_evals:
        from sqlalchemy import or_

        cutoff = datetime.now(timezone.utc) - timedelta(days=days, minutes=15)
        like_clauses = [Trace.trigger_ref == f"msg:{m}" for m in mid_to_evals] + [
            Trace.trigger_ref.like(f"%:msg:{m}") for m in mid_to_evals
        ]
        tr_rows = (
            await session.execute(
                select(Trace.trigger_ref, Trace.short_code)
                .where(Trace.is_eval.is_(False), Trace.started_at >= cutoff, or_(*like_clauses))
                .order_by(Trace.id.desc())
            )
        ).all()
        mid_to_sc: dict[int, str] = {}
        for tref, sc in tr_rows:
            parsed = _parse_msg_id_from_trigger_ref(tref) or _parse_study_chat_target_msg_id(tref)
            if parsed is not None and parsed not in mid_to_sc:
                mid_to_sc[parsed] = str(sc)
        for mid, ev_list in mid_to_evals.items():
            sc = mid_to_sc.get(mid)
            for ev in ev_list:
                ev["trace_ref"] = sc
    return data


@router.get("/ops/rsi/ledger")
async def ops_rsi_ledger(
    limit: int = Query(30, ge=1, le=100),
    _owner=Depends(require_local_owner),
):
    """Owner-only read of the Git RSI dual-ledger (`docs/rsi/ledger.jsonl`) and per-domain cooldown status."""
    import json
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    ledger_path = repo_root / "docs" / "rsi" / "ledger.jsonl"
    entries: list[dict] = []
    if ledger_path.is_file():
        for raw_line in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    entries.append(obj)
            except Exception:
                continue

    now_utc = datetime.now(timezone.utc)
    by_domain: dict[str, list[dict]] = defaultdict(list)
    normalized_entries: list[dict] = []
    for e in entries:
        dom = str(e.get("target_domain") or e.get("domain") or "unknown")
        verdict_val = str(e.get("verdict") or e.get("status") or "UNKNOWN").upper()
        delta_text = str(e.get("metric_delta") or e.get("delta") or "").strip()
        if not delta_text:
            notes_str = str(e.get("notes") or "").strip()
            if notes_str:
                delta_text = notes_str[:160]
            elif isinstance(e.get("metrics"), dict) and e["metrics"]:
                parts = [
                    f"{k}={v}"
                    for k, v in list(e["metrics"].items())[:4]
                    if k != "cost_cny"
                ]
                delta_text = " · ".join(parts)
        norm = {
            **e,
            "domain": dom,
            "target_domain": dom,
            "verdict": verdict_val,
            "metric_delta": delta_text or "--",
        }
        normalized_entries.append(norm)
        by_domain[dom].append(norm)

    domain_cooldowns: list[dict] = []
    for dom, d_runs in sorted(by_domain.items()):
        last = d_runs[-1]
        last_status = str(last.get("verdict") or "").upper()
        prev_status = str(d_runs[-2].get("verdict") or "").upper() if len(d_runs) >= 2 else ""
        raw_until = last.get("cooldown_until")
        cooldown_active = False
        if raw_until:
            try:
                until_dt = datetime.fromisoformat(str(raw_until).replace("Z", "+00:00"))
                if until_dt.tzinfo is None:
                    until_dt = until_dt.replace(tzinfo=timezone.utc)
                cooldown_active = until_dt > now_utc
            except Exception:
                cooldown_active = False
        else:
            cooldown_active = last_status == "ROLLED_BACK" or (
                last_status == "DISCARDED" and prev_status == "DISCARDED"
            )
        domain_cooldowns.append({
            "domain": dom,
            "total_runs": len(d_runs),
            "keep_count": sum(1 for r in d_runs if str(r.get("verdict") or "").upper() == "KEEP"),
            "last_run_id": str(last.get("run_id") or ""),
            "last_verdict": last_status or "UNKNOWN",
            "in_cooldown": cooldown_active,
            "cooldown_until": raw_until,
        })

    keep_total = sum(1 for r in normalized_entries if r["verdict"] == "KEEP")
    discarded_total = sum(1 for r in normalized_entries if r["verdict"] == "DISCARDED")
    rolled_back_total = sum(1 for r in normalized_entries if r["verdict"] == "ROLLED_BACK")
    recent_runs = list(reversed(normalized_entries))[:limit]
    return {
        "exists": ledger_path.is_file(),
        "total": len(normalized_entries),
        "summary": {
            "total": len(normalized_entries),
            "keep": keep_total,
            "discarded": discarded_total,
            "rolled_back": rolled_back_total,
            "cooldown_domains": sum(1 for d in domain_cooldowns if d["in_cooldown"]),
        },
        "domain_cooldowns": domain_cooldowns,
        "runs": recent_runs,
    }


@router.get("/ops/rsi/experiments")
async def ops_rsi_experiments_list(
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    from app.ai.rsi.attribution import compute_experiment_comparison, serialize_experiment
    from app.models.rsi import RsiExperiment

    rows = (
        await session.scalars(
            select(RsiExperiment).order_by(RsiExperiment.updated_at.desc(), RsiExperiment.id.desc()).limit(50)
        )
    ).all()
    items = [serialize_experiment(r, await compute_experiment_comparison(session, r)) for r in rows]
    return {"items": items}


@router.post("/ops/rsi/experiments", status_code=201)
async def ops_rsi_experiment_create(
    body: RsiExperimentCreate,
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    from app.ai.rsi.attribution import serialize_experiment
    from app.ai.rsi.context import get_release_sha
    from app.models.rsi import RsiExperiment, RsiExperimentEvent

    existing = await session.scalar(select(RsiExperiment.id).where(RsiExperiment.slug == body.slug))
    if existing is not None:
        raise HTTPException(409, detail={"code": "RSI_EXPERIMENT_SLUG_EXISTS", "slug": body.slug})

    exp = RsiExperiment(
        slug=body.slug,
        tier=body.tier,
        target_domain=body.target_domain,
        hypothesis=body.hypothesis,
        ledger_run_id=body.ledger_run_id,
        status=RsiExperiment.STATUS_DRAFT,
        traffic_pct=0,
        override_payload=body.override_payload,
        release_sha=body.release_sha or get_release_sha(),
        baseline_release_sha=body.baseline_release_sha,
        prev_backup_dir=body.prev_backup_dir,
        guardrails=body.guardrails,
    )
    session.add(exp)
    await session.flush()
    session.add(
        RsiExperimentEvent(
            experiment_id=exp.id,
            actor="owner",
            action="create",
            from_status=None,
            to_status=exp.status,
            detail={"tier": exp.tier, "target_domain": exp.target_domain},
        )
    )
    await session.commit()
    return serialize_experiment(exp)


@router.post("/ops/rsi/experiments/{exp_id}/transition")
async def ops_rsi_experiment_transition(
    exp_id: int,
    body: RsiExperimentTransition,
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    from app.ai.rsi.attribution import compute_experiment_comparison, serialize_experiment
    from app.ai.rsi.overrides import invalidate_experiment_prompt_pins, invalidate_override_cache
    from app.models.rsi import RsiExperiment, RsiExperimentEvent

    exp = await session.get(RsiExperiment, exp_id)
    if exp is None:
        raise HTTPException(404, detail={"code": "RSI_EXPERIMENT_NOT_FOUND", "id": exp_id})

    allowed = _parent_attr("_ALLOWED_TRANSITIONS", _ALLOWED_TRANSITIONS).get(exp.status, set())
    if body.target_status not in allowed:
        raise HTTPException(
            409,
            detail={
                "code": "RSI_INVALID_TRANSITION",
                "from": exp.status,
                "to": body.target_status,
                "allowed": sorted(allowed),
            },
        )
    prev = exp.status
    now = datetime.now(timezone.utc)
    exp.status = body.target_status
    status_pct = _parent_attr("_STATUS_TRAFFIC_PCT", _STATUS_TRAFFIC_PCT)
    exp.traffic_pct = status_pct.get(body.target_status, exp.traffic_pct)
    if body.target_status == RsiExperiment.STATUS_SOAK and exp.soak_until is None:
        exp.soak_until = now + timedelta(hours=24)
    if body.target_status == RsiExperiment.STATUS_ROLLED_BACK:
        exp.rollback_reason = (body.reason or "manual_owner_rollback")[:500]
    exp.updated_at = now
    session.add(
        RsiExperimentEvent(
            experiment_id=exp.id,
            actor="owner",
            action="rollback" if body.target_status == RsiExperiment.STATUS_ROLLED_BACK else "transition",
            from_status=prev,
            to_status=body.target_status,
            detail={"reason": body.reason, "traffic_pct": exp.traffic_pct},
        )
    )
    await session.commit()
    invalidate_override_cache()
    if body.target_status == RsiExperiment.STATUS_ROLLED_BACK:
        invalidate_experiment_prompt_pins(int(exp.id))
    comp = await compute_experiment_comparison(session, exp)
    return serialize_experiment(exp, comp)


@router.get("/ops/rsi/pull")
async def ops_rsi_pull(
    since: str | None = Query(None, max_length=64),
    days: int = Query(14, ge=1, le=90),
    limit: int = Query(50, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only incremental redacted pull bundle for local Antigravity RSI CLI."""
    from app.ai.rsi.bad_cases import build_rsi_pull_bundle
    from app.ai.rsi.meta_eval import compute_agent_usability_slo
    from app.api.v1.ops_metrics import _window_start

    slo_snapshot: dict = {}
    try:
        async with session.begin_nested():
            slo_snapshot = await compute_agent_usability_slo(
                session, cutoff=_parent_attr("_window_start", _window_start)(days),
            )
    except Exception:
        slo_snapshot = {}
    summary_snapshot = {
        "agent": await _parent_attr("_agent_block", _agent_block)(session, days),
        "quality": await _parent_attr("_quality_block", _quality_block)(session),
        "engine": await _parent_attr("_engine_block", _engine_block)(session),
        "trajectory": await _parent_attr("_trajectory_block", _trajectory_block)(session, days),
        "feedback": await _parent_attr("_feedback_block", _feedback_block)(session, days),
        "slo": slo_snapshot,
    }
    return await build_rsi_pull_bundle(
        session,
        ops_summary_data=summary_snapshot,
        since=since,
        days=days,
        limit=limit,
    )


@router.get("/ops/traces/{trace_ref}")
async def ops_trace_detail(
    trace_ref: str,
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only cross-account OTel Trace lookup by numeric Trace.id, otel_trace_id, or short_code."""
    from app.ai.telemetry.tracing import build_span_tree, derive_otel_trace_id, serialize_span_node, summarize_trace_cache
    from app.platform.security.chat_secret_guard import redact_telemetry_text

    ref = trace_ref.strip()
    if not ref:
        raise HTTPException(404, detail="trace not found")
    stmt = select(Trace).where(
        (Trace.otel_trace_id == ref) | (Trace.short_code == ref)
    )
    if ref.isdigit() and len(ref) <= 10 and int(ref) <= 2_147_483_647:
        stmt = select(Trace).where(
            (Trace.id == int(ref)) | (Trace.otel_trace_id == ref) | (Trace.short_code == ref)
        )
    t = (await session.execute(stmt.order_by(Trace.id.desc()).limit(1))).scalar_one_or_none()
    if t is None:
        raise HTTPException(404, detail="trace not found")
    redact = t.kind == "project_autopilot"
    trace_hex = getattr(t, "otel_trace_id", None) or derive_otel_trace_id(t.id or t.short_code)
    ordered_spans = sorted(t.spans, key=lambda x: x.id or 0)
    nodes = build_span_tree(
        [
            serialize_span_node(
                s,
                trace_started_at=t.started_at,
                fallback_trace_id=trace_hex,
                redact_cost=redact,
            )
            for s in ordered_spans
        ]
    )
    from app.api.v1.ops_traces import enrich_trace_detail

    extra = await enrich_trace_detail(session, t, trace_hex)
    cache_summary = summarize_trace_cache(ordered_spans, redact_cost=redact)
    return {
        "id": t.id,
        "short_code": t.short_code,
        "otel_trace_id": trace_hex,
        "kind": t.kind,
        "title": redact_telemetry_text(t.title, max_len=120),
        "status": t.status,
        "fail_reason": redact_telemetry_text(getattr(t, "fail_reason", None), max_len=240) if getattr(t, "fail_reason", None) else None,
        "duration_ms": t.duration_ms,
        "started_at": t.started_at.isoformat() if t.started_at else None,
        "finished_at": t.finished_at.isoformat() if t.finished_at else None,
        "cache_summary": cache_summary,
        "spans": nodes,
        **extra,
    }
