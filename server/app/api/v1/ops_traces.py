"""Owner-only Fault-Filterable Trace Stream & Enriched Trace Context Inspector (Tab 3 + Global Drawer)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.meta_eval import _parse_msg_id_from_trigger_ref, _parse_study_chat_target_msg_id
from app.ai.telemetry.trajectory_metrics import is_fuse_interruption
from app.api.deps import require_local_owner
from app.db import get_session
from app.models.metric import AgentMetric
from app.models.rsi import MessageFeedback, RsiOnlineEval
from app.models.study_chat import StudyMessage
from app.models.trace import Trace, TraceSpan
from app.models.trajectory import AgentTrajectory
from app.models.workspace import Workspace
from app.platform.security.chat_secret_guard import redact_telemetry_text

router = APIRouter()

_VALID_FAULTS = frozenset(
    {"tool_error", "cache_break", "context_heal", "fuse_loop", "cognitive_fault", "channel_error", "judge_blindspot"}
)


def _resolve_msg_id(ref: str | None) -> int | None:
    """Resolve message id from production `session:<sid>:msg:<mid>` or `msg:<mid>`."""
    return _parse_msg_id_from_trigger_ref(ref) or _parse_study_chat_target_msg_id(ref)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _sanitize_snapshot_value(val: Any, *, depth: int = 0) -> Any:
    """Recursively scrub secrets/PII from cross-workspace prompt_assembly_snapshot labels."""
    if depth > 4:
        return None
    if isinstance(val, str):
        return redact_telemetry_text(val, max_len=160)
    if isinstance(val, (int, float, bool)) or val is None:
        return val
    if isinstance(val, list):
        return [_sanitize_snapshot_value(item, depth=depth + 1) for item in val[:40]]
    if isinstance(val, dict):
        return {str(k)[:64]: _sanitize_snapshot_value(v, depth=depth + 1) for k, v in list(val.items())[:30]}
    return redact_telemetry_text(str(val), max_len=160)


def _extract_trace_faults(
    t: Trace,
    *,
    break_zones: list[str],
    judge_score: float | None,
    user_rating: str | None,
) -> tuple[list[str], str | None, int]:
    tags: list[str] = []
    model: str | None = None
    llm_rounds = 0
    has_tool_err = False
    has_context_heal = False
    has_fuse_loop = False
    has_cognitive_err = False
    has_channel_err = False

    span_break_zones: list[str] = []

    for s in t.spans or []:
        det = s.detail if isinstance(s.detail, dict) else {}
        attrs = s.attributes if isinstance(s.attributes, dict) else {}
        if not model:
            m_cand = (
                det.get("reported_model")
                or det.get("requested_model")
                or det.get("model")
                or attrs.get("gen_ai.request.model")
            )
            if m_cand:
                model = str(m_cand)
        pbz = (
            det.get("prefix_break_zone")
            or (det.get("four_zone") if isinstance(det.get("four_zone"), dict) else {}).get("prefix_break_zone")
            or attrs.get("interviewbuddy.prefix_break_zone")
        )
        if pbz:
            span_break_zones.append(str(pbz))
        sp_name = str(s.name or "")
        if s.span_kind in ("LLM", "SUBAGENT_LLM") or sp_name.startswith(("gen_ai.", "llm:")):
            if s.span_kind == "LLM" or sp_name.startswith(("gen_ai.chat", "llm:")):
                llm_rounds += 1
            if s.status == TraceSpan.STATUS_ERROR:
                has_channel_err = True
        if s.span_kind in ("TOOL", "SUBAGENT_TOOL") or str(s.name or "").startswith("tool."):
            t_st = str(det.get("tool_status") or "").lower()
            if s.status == TraceSpan.STATUS_ERROR or t_st in ("error", "failed"):
                has_tool_err = True
        if str(s.name or "").startswith(("memory.", "rag.", "context.")):
            if s.status == TraceSpan.STATUS_ERROR or det.get("degraded") or det.get("fallback_used"):
                has_cognitive_err = True
        raw_sr = det.get("react_stop_reason") or det.get("turn_stop_reason") or det.get("stop_reason")
        if raw_sr and is_fuse_interruption(str(raw_sr)):
            has_fuse_loop = True
        if (
            det.get("context_shrink_triggered")
            or det.get("context_shrink_applied")
            or int(det.get("obs_masking_count") or 0) > 0
            or det.get("observation_masking_applied")
            or det.get("headroom_tool_pruned")
            or det.get("headroom_guard_triggered")
        ):
            has_context_heal = True

    if has_tool_err:
        tags.append("tool_error")
    all_break_zones = [*break_zones, *span_break_zones]
    if any(z not in ("none", "cold_start") for z in all_break_zones):
        tags.append("cache_break")
    if has_context_heal:
        tags.append("context_heal")
    if has_fuse_loop:
        tags.append("fuse_loop")
    if has_cognitive_err:
        tags.append("cognitive_fault")
    if has_channel_err or t.status == Trace.STATUS_FAILED:
        tags.append("channel_error")
    if user_rating == "down" and judge_score is not None and judge_score >= 4.0:
        tags.append("judge_blindspot")
    return tags, model, llm_rounds


@router.get("/ops/traces")
async def ops_traces_list(
    days: int = Query(14, ge=1, le=90),
    q: str | None = Query(None, max_length=120),
    fault: str | None = Query(None, max_length=32),
    model: str | None = Query(None, max_length=120),
    limit: int = Query(40, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only filterable Trace stream for Tab 3 left pane (pushes exact/text `q` into SQL)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    fault_norm = (fault or "").strip().lower()
    if fault_norm and fault_norm not in _VALID_FAULTS:
        fault_norm = ""
    q_raw = (q or "").strip()
    q_norm = q_raw.lower()
    model_norm = (model or "").strip().lower()

    preds = [Trace.is_eval.is_(False), Workspace.is_eval.is_(False), Trace.started_at >= cutoff]
    if q_raw:
        # Push direct short_code / otel_trace_id / title / span-name filter into SQL so older traces aren't missed
        escaped = q_raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        if q_raw.upper().startswith("TR-") and len(q_raw) <= 32:
            preds.append(Trace.short_code.ilike(f"{escaped}%", escape="\\"))
        else:
            pat = f"%{escaped}%"
            preds.append(
                or_(
                    Trace.short_code.ilike(pat, escape="\\"),
                    Trace.otel_trace_id.ilike(pat, escape="\\"),
                    Trace.title.ilike(pat, escape="\\"),
                    Trace.kind.ilike(pat, escape="\\"),
                    exists(
                        select(1).where(
                            TraceSpan.trace_id == Trace.id,
                            or_(
                                TraceSpan.name.ilike(pat, escape="\\"),
                                TraceSpan.detail["model"].astext.ilike(pat, escape="\\"),
                                TraceSpan.detail["reported_model"].astext.ilike(pat, escape="\\"),
                                TraceSpan.attributes["gen_ai.request.model"].astext.ilike(pat, escape="\\"),
                            ),
                        )
                    ),
                )
            )

    scan_limit = 300 if (fault_norm or model_norm or q_raw) else 180
    traces = (
        await session.execute(
            select(Trace)
            .join(Workspace, Trace.workspace_id == Workspace.id)
            .where(*preds)
            .order_by(Trace.started_at.desc())
            .limit(scan_limit)
        )
    ).scalars().all()

    if not traces:
        return {"items": [], "total_scanned": 0, "truncated": False}

    trace_keys = {k for t in traces for k in (t.otel_trace_id, t.short_code) if k}
    breaks_by_tid: dict[str, list[str]] = {}
    models_by_tid: dict[str, str] = {}
    if trace_keys:
        m_rows = (
            await session.execute(
                select(AgentMetric.trace_id, AgentMetric.prefix_break_zone, AgentMetric.model).where(
                    AgentMetric.trace_id.in_(trace_keys),
                    AgentMetric.is_eval.is_(False),
                )
            )
        ).all()
        for tid, pbz, m_name in m_rows:
            if not tid:
                continue
            if pbz:
                breaks_by_tid.setdefault(str(tid), []).append(str(pbz))
            if m_name and str(tid) not in models_by_tid:
                models_by_tid[str(tid)] = str(m_name)

    msg_ids = {mid for t in traces if (mid := _resolve_msg_id(t.trigger_ref)) is not None}
    judge_by_msg: dict[int, float] = {}
    fb_by_msg: dict[int, str] = {}
    if msg_ids:
        target_keys = [f"msg:{mid}" for mid in msg_ids] + [str(mid) for mid in msg_ids]
        for tid_str, score in (
            await session.execute(
                select(RsiOnlineEval.target_id, RsiOnlineEval.overall_score).where(
                    RsiOnlineEval.is_eval.is_(False),
                    RsiOnlineEval.target_kind == "study_chat",
                    RsiOnlineEval.target_id.in_(target_keys),
                )
            )
        ).all():
            mid = _parse_study_chat_target_msg_id(tid_str)
            if mid is not None and score is not None:
                judge_by_msg[mid] = float(score)
        for mid, rating in (
            await session.execute(
                select(MessageFeedback.message_id, MessageFeedback.rating).where(
                    MessageFeedback.is_eval.is_(False), MessageFeedback.message_id.in_(msg_ids)
                )
            )
        ).all():
            fb_by_msg[int(mid)] = str(rating)

    items: list[dict[str, Any]] = []
    for t in traces:
        b_zones = breaks_by_tid.get(t.otel_trace_id or "", []) + breaks_by_tid.get(t.short_code or "", [])
        trigger_ref = getattr(t, "trigger_ref", None)
        mid = _resolve_msg_id(trigger_ref)
        j_score = judge_by_msg.get(mid) if mid is not None else None
        u_rating = fb_by_msg.get(mid) if mid is not None else None
        tags, span_model, rounds = _extract_trace_faults(t, break_zones=b_zones, judge_score=j_score, user_rating=u_rating)
        eff_model = span_model or models_by_tid.get(t.otel_trace_id or "") or models_by_tid.get(t.short_code or "")

        if fault_norm and fault_norm not in tags:
            continue
        if model_norm and (eff_model or "").lower() != model_norm:
            continue
        if q_norm:
            tool_names = " ".join(str(s.name or "") for s in (t.spans or []))
            hay = f"{t.short_code} {t.otel_trace_id or ''} {t.title} {t.kind} {eff_model or ''} {tool_names}".lower()
            if q_norm not in hay:
                continue

        items.append(
            {
                "id": t.id,
                "short_code": t.short_code,
                "otel_trace_id": t.otel_trace_id,
                "kind": t.kind,
                "title": redact_telemetry_text(t.title, max_len=120),
                "status": t.status,
                "duration_ms": t.duration_ms,
                "cost_cny": None if t.kind == "project_autopilot" else round(float(t.cost_cny or 0.0), 6),
                "model": eff_model,
                "rounds": rounds,
                "fault_tags": tags,
                "judge_score": j_score,
                "user_rating": u_rating,
                "started_at": _iso(t.started_at),
            }
        )
        if len(items) >= limit:
            break

    return {"items": items, "total_scanned": len(traces), "truncated": len(traces) >= scan_limit}


async def enrich_trace_detail(session: AsyncSession, t: Trace, trace_hex: str) -> dict[str, Any]:
    """Attach sanitized Prompt Assembly Snapshot, real 4-Zone round diff, trajectory link & Judge context."""
    prompt_assembly_snapshot: dict[str, Any] | None = None
    four_zone_rounds: list[dict[str, Any]] = []
    linked_trajectory_id: int | None = None
    judge_eval: dict[str, Any] | None = None
    context_flags: dict[str, bool] = {
        "shrink_applied": False,
        "observation_masked": False,
        "headroom_pruned": False,
    }

    # Extract context self-heal flags from TraceSpan.detail (`turn.study_chat`)
    for s in t.spans or []:
        det = s.detail if isinstance(s.detail, dict) else {}
        if det.get("context_shrink_triggered") or det.get("context_shrink_applied"):
            context_flags["shrink_applied"] = True
        if int(det.get("obs_masking_count") or 0) > 0 or det.get("observation_masking_applied"):
            context_flags["observation_masked"] = True
        if det.get("headroom_tool_pruned") or det.get("headroom_guard_triggered"):
            context_flags["headroom_pruned"] = True

    trigger_ref = getattr(t, "trigger_ref", None)
    mid = _resolve_msg_id(trigger_ref)
    if mid is not None:
        msg = (await session.execute(select(StudyMessage).where(StudyMessage.id == mid))).scalar_one_or_none()
        if msg and isinstance(msg.coach, dict):
            coach_trace = msg.coach.get("trace")
            if isinstance(coach_trace, dict):
                snap = coach_trace.get("prompt_assembly_snapshot")
                if isinstance(snap, dict):
                    prompt_assembly_snapshot = _sanitize_snapshot_value(snap)
                # Top-level prompt_debug (`attach_prompt_debug`) & react flags
                top_pd = coach_trace.get("prompt_debug")
                if isinstance(top_pd, dict):
                    cs = top_pd.get("call_summary") if isinstance(top_pd.get("call_summary"), dict) else top_pd
                    if cs.get("headroom_guard_triggered"):
                        context_flags["headroom_pruned"] = True
                if coach_trace.get("context_shrink_retry"):
                    context_flags["shrink_applied"] = True
                react_info = coach_trace.get("agent_react") or coach_trace.get("react")
                if isinstance(react_info, dict) and int(react_info.get("obs_masking_count") or 0) > 0:
                    context_flags["observation_masked"] = True

                calls = coach_trace.get("calls")
                if isinstance(calls, list):
                    for idx, call in enumerate(calls, start=1):
                        if not isinstance(call, dict):
                            continue
                        if call.get("retry_kind") == "context_shrink":
                            context_flags["shrink_applied"] = True
                        fz = call.get("four_zone")
                        if isinstance(fz, dict):
                            four_zone_rounds.append(
                                {
                                    "round": idx,
                                    "model": call.get("reported_model") or call.get("requested_model") or call.get("model"),
                                    "prefix_break_zone": call.get("prefix_break_zone") or fz.get("prefix_break_zone"),
                                    "z1_sha": fz.get("z1_static_sha") or fz.get("z1_sha"),
                                    "z2_sha": fz.get("z2_checkpoint_sha") or fz.get("z2_sha"),
                                    "z3_sha": fz.get("z3_history_sha") or fz.get("z3_sha"),
                                    "z1_tokens": fz.get("z1_tokens"),
                                    "z2_tokens": fz.get("z2_tokens"),
                                    "z3_tokens": fz.get("z3_tokens"),
                                    "z4_tokens": fz.get("z4_tail_tokens") if fz.get("z4_tail_tokens") is not None else fz.get("z4_tokens"),
                                    "expected_cacheable_tokens": fz.get("expected_cacheable_tokens"),
                                    "cached_tokens": call.get("cached_tokens"),
                                    "cache_hit_rate": call.get("cache_hit_rate"),
                                }
                            )

        ev = (
            await session.execute(
                select(RsiOnlineEval)
                .where(
                    RsiOnlineEval.is_eval.is_(False),
                    RsiOnlineEval.target_kind == "study_chat",
                    RsiOnlineEval.target_id.in_((f"msg:{mid}", str(mid))),
                )
                .order_by(RsiOnlineEval.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        fb = (
            await session.execute(
                select(MessageFeedback)
                .where(MessageFeedback.is_eval.is_(False), MessageFeedback.message_id == mid)
                .order_by(MessageFeedback.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if ev is not None or fb is not None:
            score = float(ev.overall_score) if ev is not None else None
            rating = str(fb.rating) if fb is not None else None
            judge_eval = {
                "overall_score": score,
                "judge_model": ev.judge_model if ev else None,
                "failure_tags": list(ev.failure_tags or []) if ev else [],
                "user_rating": rating,
                "user_reason": fb.reason_tag if fb else None,
                "is_blindspot": bool(rating == "down" and score is not None and score >= 4.0),
            }

    if not four_zone_rounds:
        llm_spans = [
            s
            for s in sorted(t.spans or [], key=lambda x: x.id or 0)
            if s.span_kind == "LLM" or str(s.name or "").startswith(("gen_ai.chat", "llm:"))
        ]
        for idx, sp in enumerate(llm_spans, start=1):
            det = sp.detail if isinstance(sp.detail, dict) else {}
            attrs = sp.attributes if isinstance(sp.attributes, dict) else {}
            fz = det.get("four_zone") if isinstance(det.get("four_zone"), dict) else {}
            pbz = det.get("prefix_break_zone") or fz.get("prefix_break_zone") or attrs.get("interviewbuddy.prefix_break_zone")
            exp_tok = det.get("expected_cacheable_tokens") if det.get("expected_cacheable_tokens") is not None else fz.get("expected_cacheable_tokens")
            cached_tok = det.get("cached_tokens")
            hit_rate = det.get("cache_hit_rate")
            if hit_rate is None and isinstance(exp_tok, (int, float)) and exp_tok > 0 and isinstance(cached_tok, (int, float)):
                hit_rate = round(min(1.0, max(0.0, float(cached_tok) / float(exp_tok))), 4)
            if pbz or fz or exp_tok is not None or cached_tok is not None:
                four_zone_rounds.append(
                    {
                        "round": idx,
                        "model": det.get("reported_model") or det.get("requested_model") or det.get("model") or attrs.get("gen_ai.request.model"),
                        "prefix_break_zone": pbz,
                        "z1_sha": fz.get("z1_static_sha") or fz.get("z1_sha"),
                        "z2_sha": fz.get("z2_checkpoint_sha") or fz.get("z2_sha"),
                        "z3_sha": fz.get("z3_history_sha") or fz.get("z3_sha"),
                        "expected_cacheable_tokens": exp_tok,
                        "cached_tokens": cached_tok,
                        "cache_hit_rate": hit_rate,
                    }
                )

    if not four_zone_rounds:
        metric_res = await session.execute(
            select(AgentMetric)
            .where(or_(AgentMetric.trace_id == trace_hex, AgentMetric.trace_id == t.short_code))
            .order_by(AgentMetric.id.asc())
            .limit(20)
        )
        metric_rows = metric_res.scalars().all() if hasattr(metric_res, "scalars") else []
        for idx, m in enumerate(metric_rows, start=1):
            four_zone_rounds.append(
                {
                    "round": idx,
                    "model": m.model,
                    "prefix_break_zone": m.prefix_break_zone,
                    "z1_sha": (m.prompt_sha256 or "")[:12] or None,
                    "z2_sha": None,
                    "z3_sha": None,
                    "expected_cacheable_tokens": m.expected_cacheable_tokens,
                    "cached_tokens": m.cached_tokens,
                    "cache_hit_rate": m.cache_hit_rate,
                }
            )

    traj_preds = [AgentTrajectory.trace_id == t.id]
    if mid is not None:
        traj_preds.append(AgentTrajectory.message_id == mid)
    traj_res = await session.execute(
        select(AgentTrajectory.id, AgentTrajectory.parent_trajectory_id, AgentTrajectory.kind)
        .where(AgentTrajectory.is_eval.is_(False), or_(*traj_preds))
        .order_by(AgentTrajectory.id.asc())
    )
    linked_rows = traj_res.all() if hasattr(traj_res, "all") else []
    linked_trajectory_count = len(linked_rows)
    root_row = next((r for r in linked_rows if r[1] is None), None)
    chosen_row = root_row or (linked_rows[0] if linked_rows else None)
    if chosen_row is not None and isinstance(chosen_row[0], int) and not isinstance(chosen_row[0], bool):
        linked_trajectory_id = chosen_row[0]

    redact_cost = getattr(t, "kind", None) == "project_autopilot"
    return {
        "cost_cny": None if redact_cost else round(float(getattr(t, "cost_cny", None) or 0.0), 6),
        "trigger_ref": trigger_ref,
        "prompt_assembly_snapshot": prompt_assembly_snapshot,
        "four_zone_rounds": four_zone_rounds,
        "context_flags": context_flags,
        "linked_trajectory_id": linked_trajectory_id,
        "linked_trajectory_count": linked_trajectory_count,
        "judge_eval": judge_eval,
    }
