"""4-Stage SOTA RSI Flywheel telemetry summary builder for `/api/v1/ops/rsi/overview`."""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.tool_reliability import collect_tool_call_clusters
from app.ai.rsi.user_feedback import FEEDBACK_SNAPSHOT_ACTIONABLE_KINDS, FEEDBACK_SNAPSHOT_OPEN_STATUSES
from app.config import get_settings
from app.models.eval import EvalFeedbackSnapshot
from app.models.rsi import RsiExperiment, RsiExperimentEvent, RsiOnlineEval
from app.models.system_diagnostic import SystemDiagnostic

_UTC8 = timezone(timedelta(hours=8))
_DEFAULT_DAILY_BUDGET_CNY = 200.0
_EXCLUDED_DIAG_CATEGORIES = (
    SystemDiagnostic.CATEGORY_ONLINE_EVAL,
    SystemDiagnostic.CATEGORY_RAG_MISS,
    SystemDiagnostic.CATEGORY_ROUTING_LOW_CONF,
)
_STAGE_PRIORITY = ("SOAK", "FULL_100", "CANARY_30", "CANARY_10", "DEV_ONLY")
_ACTIVE_STAGE4_STATUSES = frozenset((*RsiExperiment.ACTIVE_WATCHDOG_STATUSES, RsiExperiment.STATUS_FULL_100))


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _parse_iso(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _load_git_ledger(repo_root: Path) -> tuple[bool, list[dict[str, Any]]]:
    ledger_path = repo_root / "docs" / "rsi" / "ledger.jsonl"
    try:
        if not ledger_path.is_file():
            return False, []
        raw_text = ledger_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return False, []
    entries: list[dict[str, Any]] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                entries.append(obj)
        except Exception:
            continue
    return True, entries


def _compute_cooldown_domains(
    entries: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
) -> dict[str, str]:
    """Compute per-domain cooldowns respecting explicit `cooldown_until` (matching `ops_rsi.py`)."""
    by_domain: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in entries:
        dom = str(row.get("target_domain") or row.get("domain") or "").strip().lower()
        verdict = str(row.get("verdict") or row.get("status") or "").strip().upper()
        if dom and verdict:
            by_domain[dom].append(row)

    cooled: dict[str, str] = {}
    for dom, rows in by_domain.items():
        if not rows:
            continue
        last = rows[-1]
        raw_until = last.get("cooldown_until")
        if raw_until is not None and str(raw_until).strip():
            until_dt = _parse_iso(raw_until)
            if until_dt is not None:
                if until_dt > now:
                    cooled[dom] = f"cooldown_until:{until_dt.isoformat()}"
                continue
        verdicts = [str(r.get("verdict") or r.get("status") or "").strip().upper() for r in rows]
        if verdicts[-1] == "ROLLED_BACK":
            cooled[dom] = "last_run_rolled_back"
        elif len(verdicts) >= 2 and all(v in {"DISCARD", "DISCARDED"} for v in verdicts[-2:]):
            cooled[dom] = "two_consecutive_discards"
    return cooled


def _load_today_gate_spend_cny(repo_root: Path, *, now: datetime) -> float:
    spend_path = repo_root / ".agent-runs" / "rsi" / "gate_spend.jsonl"
    try:
        if not spend_path.is_file():
            return 0.0
        raw_text = spend_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return 0.0
    today = now.astimezone(_UTC8).strftime("%Y-%m-%d")
    total = 0.0
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            if str(row.get("day_utc8") or "") == today:
                cost = float(row.get("cost_cny") or 0.0)
                if math.isfinite(cost) and cost > 0.0:
                    total += cost
        except Exception:
            continue
    return round(total, 4)


def _check_blind_holdout_integrity(repo_root: Path) -> dict[str, Any]:
    """Verify blind holdout SHA-256 manifest strictly on raw bytes (zero case text reads)."""
    blind_dir = repo_root / "server" / "acceptance" / "rsi_regression" / "blind"
    cases_path = blind_dir / "cases.jsonl"
    manifest_path = blind_dir / "manifest.sha256"
    try:
        cases_exists = cases_path.is_file()
        manifest_exists = manifest_path.is_file()
    except OSError as exc:
        return {
            "verified": False,
            "status": "IO_ERROR",
            "manifest_present": False,
            "reason": f"blind_manifest_io_error:{type(exc).__name__}",
        }

    if not cases_exists and not manifest_exists:
        return {
            "verified": False,
            "status": "MISSING_ON_RUNTIME",
            "manifest_present": False,
            "reason": "blind_manifest_or_cases_missing",
        }
    if not cases_exists or not manifest_exists:
        return {
            "verified": False,
            "status": "HASH_MISMATCH",
            "manifest_present": manifest_exists,
            "reason": "blind_manifest_or_cases_missing",
        }
    try:
        expected = ""
        for line in manifest_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            if parts:
                expected = parts[0].lower()
                break
        actual = hashlib.sha256(cases_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    except OSError as exc:
        return {
            "verified": False,
            "status": "IO_ERROR",
            "manifest_present": True,
            "reason": f"blind_manifest_io_error:{type(exc).__name__}",
        }

    verified = bool(expected) and (actual == expected)
    return {
        "verified": verified,
        "status": "VERIFIED" if verified else "HASH_MISMATCH",
        "manifest_present": True,
        "reason": None if verified else "blind_manifest_sha256_mismatch",
    }


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def _count_signal_windows(
    session: AsyncSession,
    *,
    cutoff_24h: datetime,
    cutoff_7d: datetime,
    tool_clusters_7d: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, int], dict[str, int], int]:
    """Single-pass 7d DB queries split into 24h & 7d counts for 2C2G memory/latency efficiency."""
    judge_row = (
        await session.execute(
            select(
                func.count(RsiOnlineEval.id),
                func.coalesce(func.sum(case((RsiOnlineEval.created_at >= cutoff_24h, 1), else_=0)), 0),
            ).where(
                RsiOnlineEval.is_eval.is_(False),
                RsiOnlineEval.overall_score <= 3.0,
                RsiOnlineEval.created_at >= cutoff_7d,
            )
        )
    ).one()
    judge_7d, judge_24h = int(judge_row[0] or 0), int(judge_row[1] or 0)

    diag_rows = (
        await session.execute(
            select(
                SystemDiagnostic.category,
                SystemDiagnostic.error_code,
                SystemDiagnostic.summary,
                SystemDiagnostic.created_at,
            )
            .where(
                SystemDiagnostic.is_eval.is_(False),
                SystemDiagnostic.outcome == SystemDiagnostic.OUTCOME_FAILED,
                SystemDiagnostic.category.notin_(_EXCLUDED_DIAG_CATEGORIES),
                SystemDiagnostic.created_at >= cutoff_7d,
            )
            .order_by(SystemDiagnostic.id.desc())
            .limit(1000)
        )
    ).all()
    err_fps_7d: set[str] = set()
    err_fps_24h: set[str] = set()
    for cat, code, summ, created_at in diag_rows:
        fp = str((summ or {}).get("fingerprint") or "").strip() if isinstance(summ, dict) else ""
        key = fp or f"{cat}|{code or ''}"
        err_fps_7d.add(key)
        created_utc = _as_utc(created_at)
        if created_utc is not None and created_utc >= cutoff_24h:
            err_fps_24h.add(key)

    fb_row = (
        await session.execute(
            select(
                func.count(EvalFeedbackSnapshot.id),
                func.coalesce(func.sum(case((EvalFeedbackSnapshot.created_at >= cutoff_7d, 1), else_=0)), 0),
                func.coalesce(func.sum(case((EvalFeedbackSnapshot.created_at >= cutoff_24h, 1), else_=0)), 0),
            ).where(
                EvalFeedbackSnapshot.is_eval.is_(False),
                EvalFeedbackSnapshot.source_kind.in_(FEEDBACK_SNAPSHOT_ACTIONABLE_KINDS),
                EvalFeedbackSnapshot.status.in_(FEEDBACK_SNAPSHOT_OPEN_STATUSES),
                or_(
                    EvalFeedbackSnapshot.reason_tag.is_(None),
                    EvalFeedbackSnapshot.reason_tag != "eval_smoke_probe",
                ),
            )
        )
    ).one()
    open_fb_total, open_fb_7d, open_fb_24h = int(fb_row[0] or 0), int(fb_row[1] or 0), int(fb_row[2] or 0)

    tool_err_24h = 0
    tool_err_7d = 0
    for cl in tool_clusters_7d:
        if cl.get("error_family") == "expected_guard":
            continue
        last_dt = _parse_iso(cl.get("last_seen_at"))
        if last_dt is None:
            tool_err_7d += 1
        else:
            if last_dt >= cutoff_7d:
                tool_err_7d += 1
            if last_dt >= cutoff_24h:
                tool_err_24h += 1

    w24 = {
        "judge_bad_cases": judge_24h,
        "tool_error_clusters": tool_err_24h,
        "system_error_clusters": len(err_fps_24h),
        "open_user_feedback": open_fb_24h,
    }
    w7d = {
        "judge_bad_cases": judge_7d,
        "tool_error_clusters": tool_err_7d,
        "system_error_clusters": len(err_fps_7d),
        "open_user_feedback": open_fb_7d,
    }
    return w24, w7d, open_fb_total


async def build_flywheel_stages(
    session: AsyncSession,
    *,
    days: int,
    tool_clusters: Sequence[Mapping[str, Any]],
    experiments: Sequence[RsiExperiment],
    exp_items: Sequence[Mapping[str, Any]],
    safety_fuse: Mapping[str, Any],
    current_release_sha: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Assemble the additive 4-stage SOTA RSI flywheel summary for `/api/v1/ops/rsi/overview`."""
    from app.ai.rsi.watchdog import evaluate_guardrails

    now = datetime.now(timezone.utc)
    root = repo_root or _repo_root()
    cutoff_24h = now - timedelta(hours=24)
    cutoff_7d = now - timedelta(days=7)

    if days >= 7:
        tool_clusters_7d = list(tool_clusters)
    else:
        tool_clusters_7d, _ = await collect_tool_call_clusters(
            session, cutoff=cutoff_7d, limit=50, current_sha=current_release_sha
        )

    w24, w7d, open_fb_total = await _count_signal_windows(
        session,
        cutoff_24h=cutoff_24h,
        cutoff_7d=cutoff_7d,
        tool_clusters_7d=tool_clusters_7d,
    )

    ledger_exists, ledger_entries = _load_git_ledger(root)
    cooldown_details = _compute_cooldown_domains(ledger_entries, now=now)
    active_cooldown_domains = sorted(cooldown_details.keys())
    spent_today = _load_today_gate_spend_cny(root, now=now)
    remaining_budget = round(max(0.0, _DEFAULT_DAILY_BUDGET_CNY - spent_today), 4)
    blind_status = _check_blind_holdout_integrity(root)

    eligible_top_tracks = [
        {
            "track": "track_a_bugfix",
            "label": "System Error Bugfix",
            "ship_policy": "auto_merge_eligible",
            "candidates_7d": w7d["system_error_clusters"],
            "eligible": w7d["system_error_clusters"] > 0,
        },
        {
            "track": "track_a_tool_reliability",
            "label": "Tool Contract & Runtime",
            "ship_policy": "auto_merge_eligible",
            "candidates_7d": w7d["tool_error_clusters"],
            "eligible": w7d["tool_error_clusters"] > 0,
        },
        {
            "track": "track_a_user_feedback",
            "label": "Open User Feedback",
            "ship_policy": "auto_merge_or_triage",
            "candidates_7d": w7d["open_user_feedback"],
            "candidates_open_total": open_fb_total,
            "eligible": open_fb_total > 0,
        },
        {
            "track": "track_b_ai_quality",
            "label": "AI Quality (Real-LLM Holdout)",
            "ship_policy": "human_signoff_required",
            "candidates_7d": w7d["judge_bad_cases"],
            "eligible": w7d["judge_bad_cases"] > 0 and remaining_budget > 0.0 and bool(blind_status["verified"]),
        },
    ]

    verdicts = Counter(str(e.get("verdict") or e.get("status") or "").upper() for e in ledger_entries)
    recent_runs = [
        {
            "run_id": str(e.get("run_id") or ""),
            "target_domain": str(e.get("target_domain") or e.get("domain") or "unknown"),
            "tier": str(e.get("tier") or ""),
            "verdict": str(e.get("verdict") or e.get("status") or "UNKNOWN").upper(),
            "ts": e.get("ts"),
        }
        for e in reversed(ledger_entries[-5:])
    ]
    tier3_fused_off = not bool(get_settings().evolution_activation_enabled)

    # Stage 4: Rollout & Watchdog Health (aligned with rollout.py including FULL_100)
    by_status = Counter(str(e.status) for e in experiments)
    exp_by_id = {int(item["id"]): item for item in exp_items if item.get("id") is not None}
    active_exps = [e for e in experiments if e.status in _ACTIVE_STAGE4_STATUSES]

    watchdog_reasons: list[str] = []
    watchdog_warnings: list[str] = []
    breached_any = False
    for exp in active_exps:
        item = exp_by_id.get(int(exp.id)) or {}
        comp = item.get("comparison") if isinstance(item.get("comparison"), Mapping) else None
        if comp:
            verdict = evaluate_guardrails(
                dict(comp),
                guardrails=exp.guardrails if isinstance(exp.guardrails, dict) else None,
                tier=exp.tier,
            )
            if verdict["breached"]:
                breached_any = True
                watchdog_reasons.extend(f"{exp.slug}:{r}" for r in verdict["reasons"])
            watchdog_warnings.extend(f"{exp.slug}:{w}" for w in (verdict.get("warnings") or []))
            if exp.status == RsiExperiment.STATUS_FULL_100:
                ctrl_calls = int((comp.get("control") or {}).get("calls") or 0)
                can_err = (comp.get("canary") or {}).get("error_rate_pct")
                raw_max = (exp.guardrails or {}).get("full_100_max_abs_error_rate_pct", 5.0) if isinstance(exp.guardrails, dict) else 5.0
                try:
                    max_full100_abs = float(raw_max)
                except (TypeError, ValueError):
                    max_full100_abs = 5.0
                if ctrl_calls == 0 and can_err is not None and float(can_err) > max_full100_abs:
                    watchdog_warnings.append(f"{exp.slug}:full_100_no_control_baseline_elevated_error:{can_err}%")

    if bool(safety_fuse.get("tripped")):
        watchdog_warnings.append(f"online_judge_safety_fuse_tripped:{safety_fuse.get('reason') or 'unknown'}")

    if breached_any:
        watchdog_status = "BREACHED"
    elif watchdog_warnings:
        watchdog_status = "WARNING"
    elif active_exps:
        watchdog_status = "HEALTHY"
    else:
        watchdog_status = "IDLE"

    active_statuses = {e.status for e in active_exps}
    soak_stage = next((st for st in _STAGE_PRIORITY if st in active_statuses), "NONE")

    latest_wd_row = (
        await session.scalars(
            select(RsiExperimentEvent)
            .where(RsiExperimentEvent.actor == "watchdog")
            .order_by(RsiExperimentEvent.id.desc())
            .limit(1)
        )
    ).first()
    latest_wd_event = (
        {
            "id": latest_wd_row.id,
            "experiment_id": latest_wd_row.experiment_id,
            "action": latest_wd_row.action,
            "from_status": latest_wd_row.from_status,
            "to_status": latest_wd_row.to_status,
            "created_at": _iso(latest_wd_row.created_at),
        }
        if latest_wd_row is not None
        else None
    )

    return {
        "stage1_signals": {
            "window_24h": w24,
            "window_7d": w7d,
            "open_user_feedback_total": open_fb_total,
        },
        "stage2_triage": {
            "active_cooldown_domains": active_cooldown_domains,
            "cooldown_details": cooldown_details,
            "eligible_top_tracks": eligible_top_tracks,
            "daily_budget_cap_cny": _DEFAULT_DAILY_BUDGET_CNY,
            "daily_budget_spent_cny": spent_today,
            "daily_budget_remaining_cny": remaining_budget,
        },
        "stage3_gates": {
            "ledger_exists": ledger_exists,
            "total_runs": len(ledger_entries),
            "keep_count": int(verdicts.get("KEEP", 0)),
            "discard_count": int(verdicts.get("DISCARDED", 0) + verdicts.get("DISCARD", 0)),
            "rollback_count": int(verdicts.get("ROLLED_BACK", 0)),
            "recent_runs": recent_runs,
            "blind_holdout": blind_status,
            "tier3_evolution_fused_off": tier3_fused_off,
        },
        "stage4_rollout": {
            "active_experiments_count": len(active_exps),
            "active_experiments": [
                {
                    "id": e.id,
                    "slug": e.slug,
                    "tier": e.tier,
                    "target_domain": e.target_domain,
                    "status": e.status,
                    "traffic_pct": e.traffic_pct,
                    "soak_until": _iso(e.soak_until),
                }
                for e in active_exps
            ],
            "by_status": dict(by_status),
            "soak_stage": soak_stage,
            "watchdog_status": watchdog_status,
            "watchdog_reasons": watchdog_reasons[:10],
            "watchdog_warnings": watchdog_warnings[:10],
            "latest_watchdog_event": latest_wd_event,
        },
    }
