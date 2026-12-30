"""Implicit feedback rates, Agent Usability North Star SLO & Online Judge meta-monitoring."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.tool_error_taxonomy import classify_tool_error_code
from app.ai.telemetry.trajectory_metrics import is_fuse_interruption
from app.models import Exam, StudyMessage, StudySession, TelemetryEvent, Trace, TraceSpan, Workspace
from app.models.rsi import MessageFeedback, RsiOnlineEval

POSITIVE_ADOPTION_EVENTS: tuple[str, ...] = (
    "chat.copy",
    "chat.citation_click",
    "chat.apply_suggestion",
    "chat.export",
)

_NON_ERROR_FALSE_OK = frozenset({"pending_approval", "queued", "deferred", "degraded_no_llm"})
_OK_TOOL_STATUSES = frozenset({"ok", "rendered", "pending_approval", "applied"})
_SAFE_VARIANT_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
_MAX_IMPLICIT_VARIANTS = 32


def _rate_pct(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round(100.0 * num / den, 1)


def _float_percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    idx = min(len(ordered) - 1, max(0, int(math.ceil(q * len(ordered))) - 1))
    return round(ordered[idx], 2)


def _stddev(values: Sequence[float]) -> float | None:
    if len(values) < 2:
        return 0.0 if len(values) == 1 else None
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    return round(math.sqrt(var), 3)


def _parse_msg_id_from_trigger_ref(ref: str | None) -> int | None:
    if not ref or ":msg:" not in ref:
        return None
    tail = ref.rsplit(":msg:", 1)[-1].strip()
    return int(tail) if (0 < len(tail) <= 18 and tail.isascii() and tail.isdigit()) else None


def _parse_study_chat_target_msg_id(target_id: str | None) -> int | None:
    """Parse production `msg:<id>` and legacy bare `<id>` target IDs for `study_chat` evals."""
    raw = str(target_id or "").strip()
    if raw.startswith("msg:"):
        raw = raw[4:].strip()
    return int(raw) if (0 < len(raw) <= 18 and raw.isascii() and raw.isdigit()) else None


def _parse_safe_exp_variant(props: Mapping[str, Any]) -> str | None:
    raw_exp = props.get("experiment_id")
    if isinstance(raw_exp, bool):
        return None
    if isinstance(raw_exp, int) and 0 < raw_exp <= 2_147_483_647:
        exp_int = raw_exp
    elif isinstance(raw_exp, str) and 0 < len(raw_exp) <= 10 and raw_exp.isascii() and raw_exp.isdigit() and 0 < int(raw_exp) <= 2_147_483_647:
        exp_int = int(raw_exp)
    else:
        return None
    raw_var = props.get("variant")
    if not isinstance(raw_var, str):
        return None
    var = raw_var.strip()
    if not _SAFE_VARIANT_RE.fullmatch(var):
        return None
    return f"exp:{exp_int}:{var}"


async def compute_implicit_feedback_rates(
    session: AsyncSession,
    *,
    cutoff: datetime,
    implicit_counts: Mapping[str, int],
) -> dict[str, Any]:
    """Compute denominator-normalized implicit negative rates, positive adoption & bounded variant attribution."""
    status_rows = (
        await session.execute(
            select(StudyMessage.status, func.count(StudyMessage.id))
            .join(StudySession, StudyMessage.session_id == StudySession.id)
            .join(Workspace, StudySession.workspace_id == Workspace.id)
            .where(
                Workspace.is_eval.is_(False),
                StudyMessage.role == "assistant",
                StudyMessage.status.in_(("completed", "interrupted", "failed")),
                StudyMessage.created_at >= cutoff,
            )
            .group_by(StudyMessage.status)
        )
    ).all()
    by_msg_status = {str(st): int(cnt) for st, cnt in status_rows}
    completed_turns = by_msg_status.get("completed", 0)
    interrupted_turns = by_msg_status.get("interrupted", 0)
    early_stop_den = completed_turns + interrupted_turns

    exams_in_window = int(
        (
            await session.scalar(
                select(func.count(Exam.id))
                .join(Workspace, Exam.workspace_id == Workspace.id)
                .where(Workspace.is_eval.is_(False), Exam.created_at >= cutoff)
            )
        )
        or 0
    )

    pos_counts: dict[str, int] = {ev: 0 for ev in POSITIVE_ADOPTION_EVENTS}
    pos_rows = (
        await session.execute(
            select(TelemetryEvent.event, func.count(TelemetryEvent.id))
            .where(
                TelemetryEvent.is_eval.is_(False),
                TelemetryEvent.created_at >= cutoff,
                TelemetryEvent.event.in_(POSITIVE_ADOPTION_EVENTS),
            )
            .group_by(TelemetryEvent.event)
        )
    ).all()
    for ev, cnt in pos_rows:
        if str(ev) in pos_counts:
            pos_counts[str(ev)] = int(cnt)

    imp_events = tuple(implicit_counts.keys())
    by_variant: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    if imp_events:
        prop_rows = (
            await session.execute(
                select(TelemetryEvent.event, TelemetryEvent.props)
                .where(
                    TelemetryEvent.is_eval.is_(False),
                    TelemetryEvent.created_at >= cutoff,
                    TelemetryEvent.event.in_(imp_events),
                    TelemetryEvent.props.is_not(None),
                )
                .order_by(TelemetryEvent.id.desc())
                .limit(2000)
            )
        ).all()
        for ev, props in prop_rows:
            if not isinstance(props, Mapping):
                continue
            key = _parse_safe_exp_variant(props)
            if key is not None:
                by_variant[key][str(ev)] += 1

    ranked_variants = sorted(by_variant.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))[:_MAX_IMPLICIT_VARIANTS]

    regen = int(implicit_counts.get("chat.regenerate") or 0)
    early_stop = int(implicit_counts.get("chat.stop_stream") or 0)
    quick_reask = int(implicit_counts.get("chat.quick_reask") or 0)
    mock_abandon = int(implicit_counts.get("mock.abandon") or 0)
    pos_total = sum(pos_counts.values())

    return {
        "denominators": {
            "completed_assistant_turns": completed_turns,
            "interrupted_assistant_turns": interrupted_turns,
            "exams_in_window": exams_in_window,
        },
        "implicit_rates_pct": {
            "regenerate_rate_pct": _rate_pct(regen, completed_turns),
            "early_stop_rate_pct": _rate_pct(early_stop, early_stop_den),
            "quick_reask_rate_pct": _rate_pct(quick_reask, completed_turns),
            "mock_abandon_rate_pct": _rate_pct(mock_abandon, exams_in_window),
        },
        "positive_adoption": {
            "total": pos_total,
            "adoption_rate_pct": _rate_pct(pos_total, completed_turns),
            "by_event": pos_counts,
        },
        "implicit_by_variant": {k: dict(v) for k, v in ranked_variants},
    }


def _trace_has_unhealed_tool_error(spans: Sequence[TraceSpan]) -> bool:
    tool_spans = [
        sp
        for sp in sorted(spans, key=lambda s: int(s.id or 0))
        if (sp.span_kind == "TOOL" or (sp.name or "").startswith("tool."))
        and not (sp.name or "").startswith("subagent.")
    ]
    for idx, sp in enumerate(tool_spans):
        det = sp.detail if isinstance(sp.detail, Mapping) else {}
        t_st = str(det.get("tool_status") or "").strip().lower()
        is_err = (
            sp.status == TraceSpan.STATUS_ERROR
            or t_st in ("error", "failed", "evaluation_failed", "unknown")
            or (det.get("ok") is False and t_st not in _NON_ERROR_FALSE_OK)
        )
        if not is_err:
            continue
        if classify_tool_error_code(det.get("error_code")) == "expected_guard":
            continue
        explicit = det.get("tool_self_healed")
        if explicit is True:
            continue
        if explicit is False:
            return True
        t_name = str(det.get("tool_name") or (sp.name or "").removeprefix("tool.") or "unknown")
        t_target = str(det.get("tool_target") or t_name)
        healed = False
        for later in tool_spans[idx + 1:]:
            ldet = later.detail if isinstance(later.detail, Mapping) else {}
            l_st = str(ldet.get("tool_status") or "").strip().lower()
            if (l_st in _OK_TOOL_STATUSES) or (not l_st and later.status == TraceSpan.STATUS_OK):
                l_name = str(ldet.get("tool_name") or (later.name or "").removeprefix("tool.") or "unknown")
                l_target = str(ldet.get("tool_target") or l_name)
                if l_target == t_target or (":" not in t_target and l_name == t_name):
                    healed = True
                    break
        if not healed:
            return True
    return False


async def compute_agent_usability_slo(
    session: AsyncSession,
    *,
    cutoff: datetime,
    max_turns: int = 2000,
) -> dict[str, Any]:
    """Compute North Star Agent Usability SLO: Effective Turn Success Rate & Cost per Successful Turn."""
    out: dict[str, Any] = {
        "total_turns": 0,
        "effective_successful_turns": 0,
        "effective_turn_success_rate_pct": None,
        "study_chat_cost_cny": 0.0,
        "cost_per_successful_turn_cny": None,
        "failure_breakdown": {
            "failed_or_interrupted": 0,
            "fuse_or_loop_truncated": 0,
            "degraded_no_llm": 0,
            "unhealed_tool_error": 0,
            "user_thumbs_down": 0,
            "low_judge_score": 0,
        },
    }
    msg_rows = (
        await session.execute(
            select(StudyMessage.id, StudyMessage.session_id, StudyMessage.status)
            .join(StudySession, StudyMessage.session_id == StudySession.id)
            .join(Workspace, StudySession.workspace_id == Workspace.id)
            .where(
                Workspace.is_eval.is_(False),
                StudyMessage.role == "assistant",
                StudyMessage.status.in_(("completed", "failed", "interrupted")),
                StudyMessage.created_at >= cutoff,
            )
            .order_by(StudyMessage.id.desc())
            .limit(max(1, int(max_turns)))
        )
    ).all()
    if not msg_rows:
        return out

    msg_ids = [int(mid) for mid, _sid, _st in msg_rows]
    msg_id_set = set(msg_ids)
    eval_target_ids = [f"msg:{mid}" for mid in msg_ids] + [str(mid) for mid in msg_ids]
    trigger_refs = [f"session:{int(sid)}:msg:{int(mid)}" for mid, sid, _st in msg_rows]

    failed_status_ids = {int(mid) for mid, _sid, st in msg_rows if st != "completed"}

    down_ids = {
        int(mid)
        for mid in (
            await session.scalars(
                select(MessageFeedback.message_id).where(
                    MessageFeedback.is_eval.is_(False),
                    MessageFeedback.rating == "down",
                    MessageFeedback.message_id.in_(msg_ids),
                )
            )
        ).all()
    }

    low_judge_ids: set[int] = set()
    for tid in (
        await session.scalars(
            select(RsiOnlineEval.target_id).where(
                RsiOnlineEval.is_eval.is_(False),
                RsiOnlineEval.target_kind == "study_chat",
                RsiOnlineEval.overall_score <= 3.0,
                RsiOnlineEval.target_id.in_(eval_target_ids),
            )
        )
    ).all():
        parsed_mid = _parse_study_chat_target_msg_id(tid)
        if parsed_mid is not None and parsed_mid in msg_id_set:
            low_judge_ids.add(parsed_mid)

    # Match traces directly by `trigger_ref` (with a 15-min lookback buffer for backdated `started_at`).
    trace_rows = (
        await session.execute(
            select(Trace.id, Trace.status, Trace.trigger_ref, Trace.cost_cny)
            .join(Workspace, Trace.workspace_id == Workspace.id)
            .where(
                Trace.is_eval.is_(False),
                Workspace.is_eval.is_(False),
                Trace.trigger == "study_chat",
                Trace.started_at >= cutoff - timedelta(minutes=15),
                Trace.trigger_ref.in_(trigger_refs),
            )
            .order_by(Trace.id.desc())
        )
    ).all()
    trace_to_msg: dict[int, int] = {}
    seen_mids: set[int] = set()
    chat_cost = 0.0
    for tid, _tst, tref, t_cost in trace_rows:
        mid = _parse_msg_id_from_trigger_ref(tref)
        if mid is None or mid not in msg_id_set:
            continue
        chat_cost += max(0.0, float(t_cost or 0.0))
        if mid not in seen_mids:
            seen_mids.add(mid)
            trace_to_msg[int(tid)] = mid

    fuse_truncated_ids: set[int] = set()
    degraded_ids: set[int] = set()
    unhealed_tool_ids: set[int] = set()
    if trace_to_msg:
        spans = (
            await session.scalars(
                select(TraceSpan)
                .where(TraceSpan.trace_id.in_(list(trace_to_msg.keys())))
                .order_by(TraceSpan.id.asc())
            )
        ).all()
        spans_by_trace: dict[int, list[TraceSpan]] = defaultdict(list)
        for sp in spans:
            spans_by_trace[int(sp.trace_id)].append(sp)
        for tid, t_spans in spans_by_trace.items():
            mid = trace_to_msg[tid]
            for sp in t_spans:
                det = sp.detail if isinstance(sp.detail, Mapping) else {}
                if sp.name == "turn.study_chat":
                    if is_fuse_interruption(det.get("react_stop_reason")) or is_fuse_interruption(det.get("turn_stop_reason")):
                        fuse_truncated_ids.add(mid)
                    if str(det.get("generation_mode") or "").strip().lower() == "degraded_no_llm":
                        degraded_ids.add(mid)
                elif (sp.span_kind == "TOOL" or (sp.name or "").startswith("tool.")) and not (sp.name or "").startswith("subagent."):
                    if str(det.get("tool_status") or "").strip().lower() == "degraded_no_llm":
                        degraded_ids.add(mid)
            if _trace_has_unhealed_tool_error(t_spans):
                unhealed_tool_ids.add(mid)

    unsuccessful = failed_status_ids | fuse_truncated_ids | degraded_ids | unhealed_tool_ids | down_ids | low_judge_ids
    total_turns = len(msg_ids)
    effective_ok = max(0, total_turns - len(unsuccessful))

    out["total_turns"] = total_turns
    out["effective_successful_turns"] = effective_ok
    out["effective_turn_success_rate_pct"] = _rate_pct(effective_ok, total_turns)
    out["study_chat_cost_cny"] = round(chat_cost, 6)
    out["cost_per_successful_turn_cny"] = round(chat_cost / effective_ok, 6) if effective_ok > 0 else None
    out["failure_breakdown"] = {
        "failed_or_interrupted": len(failed_status_ids),
        "fuse_or_loop_truncated": len(fuse_truncated_ids),
        "degraded_no_llm": len(degraded_ids),
        "unhealed_tool_error": len(unhealed_tool_ids),
        "user_thumbs_down": len(down_ids),
        "low_judge_score": len(low_judge_ids),
    }
    return out


async def compute_judge_meta_eval(
    session: AsyncSession,
    *,
    cutoff: datetime,
    evals: Sequence[RsiOnlineEval] | None = None,
) -> dict[str, Any]:
    """Compute Judge-vs-Human agreement, blindspot rate, false alarm rate & Judge score drift."""
    msg_id_str = cast(MessageFeedback.message_id, String)
    pair_rows = (
        await session.execute(
            select(
                RsiOnlineEval.overall_score,
                MessageFeedback.rating,
                MessageFeedback.message_id,
                MessageFeedback.session_id,
                MessageFeedback.reason_tag,
                RsiOnlineEval.judge_model,
            )
            .join(
                MessageFeedback,
                or_(
                    RsiOnlineEval.target_id == func.concat("msg:", msg_id_str),
                    RsiOnlineEval.target_id == msg_id_str,
                ),
            )
            .where(
                RsiOnlineEval.is_eval.is_(False),
                MessageFeedback.is_eval.is_(False),
                RsiOnlineEval.target_kind == "study_chat",
                RsiOnlineEval.created_at >= cutoff,
            )
            .order_by(RsiOnlineEval.id.desc())
        )
    ).all()

    matched = len(pair_rows)
    agreed = 0
    blindspots = 0
    false_alarms = 0
    borderline = 0
    human_down_total = 0
    human_up_total = 0
    raw_blindspots: list[tuple[int, int | None, str | None, float, str | None]] = []
    for score_raw, rating, mid, sid, reason_tag, j_model in pair_rows:
        score = float(score_raw)
        if rating == "down":
            human_down_total += 1
            if score <= 3.0:
                agreed += 1
            elif score >= 4.0:
                blindspots += 1
                if len(raw_blindspots) < 8:
                    raw_blindspots.append((int(mid), int(sid) if sid is not None else None, reason_tag, round(score, 2), j_model))
            else:
                borderline += 1
        elif rating == "up":
            human_up_total += 1
            if score >= 3.5:
                agreed += 1
            elif score <= 2.5:
                false_alarms += 1
            else:
                borderline += 1

    eval_rows = list(evals) if evals is not None else list(
        (
            await session.scalars(
                select(RsiOnlineEval)
                .where(RsiOnlineEval.is_eval.is_(False), RsiOnlineEval.created_at >= cutoff)
                .order_by(RsiOnlineEval.id.desc())
                .limit(2000)
            )
        ).all()
    )
    scores = [float(e.overall_score) for e in eval_rows]
    by_model: dict[str, list[float]] = defaultdict(list)
    for e in eval_rows:
        by_model[str(e.judge_model or "unknown")[:120]].append(float(e.overall_score))

    blindspot_samples: list[dict[str, Any]] = []
    if raw_blindspots:
        exact_refs: list[str] = []
        for mid, sid, _, _, _ in raw_blindspots:
            exact_refs.append(f"msg:{mid}")
            if sid is not None:
                exact_refs.append(f"session:{sid}:msg:{mid}")
        tr_rows = (
            await session.execute(
                select(Trace.trigger_ref, Trace.short_code)
                .where(
                    Trace.is_eval.is_(False),
                    Trace.started_at >= cutoff - timedelta(minutes=15),
                    Trace.trigger_ref.in_(exact_refs),
                )
                .order_by(Trace.id.desc())
            )
        ).all()
        mid_to_sc: dict[int, str] = {}
        for tref, sc in tr_rows:
            parsed_mid = _parse_msg_id_from_trigger_ref(tref) or _parse_study_chat_target_msg_id(tref)
            if parsed_mid is not None and parsed_mid not in mid_to_sc:
                mid_to_sc[parsed_mid] = str(sc)
        for mid, _sid, rtag, sc_val, jm in raw_blindspots:
            blindspot_samples.append(
                {
                    "message_id": mid,
                    "reason_tag": rtag,
                    "judge_score": sc_val,
                    "judge_model": jm,
                    "trace_ref": mid_to_sc.get(mid),
                }
            )

    return {
        "matched_pairs": matched,
        "agreed_count": agreed,
        "agreement_rate_pct": _rate_pct(agreed, matched),
        "judge_blindspot_count": blindspots,
        "judge_blindspot_rate_pct": _rate_pct(blindspots, human_down_total),
        "blindspot_samples": blindspot_samples,
        "false_alarm_count": false_alarms,
        "false_alarm_rate_pct": _rate_pct(false_alarms, human_up_total),
        "borderline_count": borderline,
        "score_distribution": {
            "sample_count": len(scores),
            "mean": round(sum(scores) / len(scores), 3) if scores else None,
            "stddev": _stddev(scores),
            "p10": _float_percentile(scores, 0.10),
            "p50": _float_percentile(scores, 0.50),
            "p90": _float_percentile(scores, 0.90),
        },
        "by_judge_model": {
            m: {
                "count": len(vs),
                "mean": round(sum(vs) / len(vs), 3),
                "stddev": _stddev(vs),
            }
            for m, vs in sorted(by_model.items())
        },
    }


__all__ = [
    "POSITIVE_ADOPTION_EVENTS",
    "compute_agent_usability_slo",
    "compute_implicit_feedback_rates",
    "compute_judge_meta_eval",
]
