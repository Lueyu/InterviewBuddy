"""RSI Guardrail Circuit-Breaker & Auto-Rollback Watchdog (M3/M5).

Hardened statistical & operational guarantees (M5):
- TTFT triple-gate: requires `p95_ttft_ms > min_p95_ttft_abs_ms` (1500ms) AND
  `p95_ttft_ratio > 1.40` AND `ttft_count >= 30`, plus stratified agreement across
  `prompt_tokens` context-length buckets when eligible strata exist (Simpson's Paradox guard).
- Heterogeneous-only Judge rollback: `same_family_judge=True` evals are downgraded to advisory
  warnings and NEVER trigger automatic rollback; cross-`rubric_version` comparisons are marked
  incomparable and never trigger rollback.
- Causality workspace diversity guard for Tier 1 rollbacks (`min_distinct_workspaces`, default 3).
- Real standalone health probe (`collect_health_status`) for `/healthz`, `WorkerHeartbeat`, and
  recent 5xx burst, wired into both CLI (`python -m app.ai.rsi.watchdog --once`) and `alert_worker`.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
from typing import Any
from urllib.request import Request, urlopen

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.attribution import compute_experiment_comparison
from app.ai.rsi.cache_metrics import evaluate_cache_guardrails
from app.ai.rsi.overrides import invalidate_experiment_prompt_pins, invalidate_override_cache
from app.models import WorkerHeartbeat
from app.models.metric import AgentMetric
from app.models.rsi import RsiExperiment, RsiExperimentEvent
from app.platform.runtime.failure_signals import FailureCode, record_failure
from app.platform.security.chat_secret_guard import scrub_chat_secrets

DEFAULT_GUARDRAILS: dict[str, Any] = {
    "fatal_min_samples": 3,
    "quality_min_samples": 10,
    "ttft_min_samples": 30,
    "min_p95_ttft_abs_ms": 1500,
    "stratified_bucket_min_samples": 10,
    "min_distinct_workspaces": 3,
    "min_distinct_sessions_single_ws": 5,
    "max_5xx_rate_pct": 10.0,
    "max_worker_stale_sec": 180,
    "max_error_rate_delta_pp": 8.0,
    "max_p95_ttft_ratio": 1.40,
    "max_judge_drop": 0.60,
    "min_judge_abs": 2.80,
    "max_tokens_ratio": 1.45,
    "max_cost_ratio": 1.35,
    "tool_error_min_samples": 15,
    "max_tool_error_rate_delta_pp": 12.0,
    "max_tool_error_rate_abs_pct": 35.0,
    "cache_min_samples": 20,
    "max_effective_cache_drop_pp": 20.0,
    "max_cache_write_ratio_pct": 50.0,
    "allow_same_family_judge_rollback": False,
}


def _load_watchdog_state(state_file: Path | None) -> dict[str, Any]:
    if state_file is None or not state_file.is_file():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_watchdog_state(state_file: Path | None, state: dict[str, Any]) -> None:
    if state_file is None:
        return
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _probe_healthz_sync(url: str, *, timeout_sec: float = 5.0) -> bool:
    try:
        ctx = ssl._create_unverified_context() if url.lower().startswith("https://127.0.0.1") or url.lower().startswith("https://localhost") else None
        req = Request(url, method="GET")
        with urlopen(req, timeout=timeout_sec, context=ctx) as resp:
            return 200 <= int(getattr(resp, "status", 0) or resp.getcode()) < 300
    except Exception:
        return False


async def collect_health_status(
    session: AsyncSession,
    *,
    healthz_url: str | None = None,
    state_file: Path | None = None,
    http_window_minutes: int = 5,
) -> dict[str, Any]:
    """Collect real infrastructure health signals for Watchdog fatal redlines."""
    status: dict[str, Any] = {}
    now = datetime.now(timezone.utc)

    # 1. Optional loopback /healthz probe with persistent consecutive failure counter
    if healthz_url:
        state = _load_watchdog_state(state_file)
        ok = await asyncio.to_thread(_probe_healthz_sync, healthz_url)
        fails = 0 if ok else int(state.get("healthz_consecutive_failures") or 0) + 1
        state["healthz_consecutive_failures"] = fails
        state["last_checked_at"] = now.isoformat()
        state["last_healthz_ok"] = ok
        _save_watchdog_state(state_file, state)
        status["healthz_consecutive_failures"] = fails

    # 2. Worker heartbeat freshness from worker_heartbeats
    try:
        last_seen = await session.scalar(select(func.max(WorkerHeartbeat.last_seen_at)))
        if last_seen is not None:
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            status["worker_age_seconds"] = max(0.0, round((now - last_seen).total_seconds(), 1))
    except Exception:
        pass

    # 3. Recent rolling 5xx / server-failure rate from AgentMetric (non-fixture)
    try:
        cutoff = now - timedelta(minutes=max(1, int(http_window_minutes)))
        recent_rows = (
            await session.execute(
                select(AgentMetric.ok, AgentMetric.error_kind)
                .where(
                    AgentMetric.is_eval.is_(False),
                    AgentMetric.created_at >= cutoff,
                    AgentMetric.provider.is_distinct_from("fixture"),
                )
                .limit(500)
            )
        ).all()
        total = len(recent_rows)
        if total > 0:
            five_xx = sum(
                1
                for ok, err_kind in recent_rows
                if (not ok)
                and str(err_kind or "").lower().split(":")[0]
                in {"http_5xx", "server_error", "internal_error", "upstream_5xx", "timeout"}
            )
            status["http_total"] = total
            status["http_5xx_rate_pct"] = round(100.0 * five_xx / total, 2)
    except Exception:
        pass

    return status


def evaluate_guardrails(
    comparison: dict[str, Any],
    *,
    guardrails: dict[str, Any] | None = None,
    health_status: dict[str, Any] | None = None,
    tier: str | None = None,
) -> dict[str, Any]:
    """Deterministic sliding-window guardrail evaluator with statistical & causality protections."""
    cfg = {**DEFAULT_GUARDRAILS, **(guardrails or {})}
    canary = comparison.get("canary") or {}
    deltas = comparison.get("deltas") or {}
    stratified_ttft = comparison.get("stratified_ttft") or {}
    reasons: list[str] = []
    warnings: list[str] = []
    severity = "ok"

    # 1. Fatal infrastructure checks (low sample threshold N >= 3 or direct health probe)
    if isinstance(health_status, dict):
        if int(health_status.get("healthz_consecutive_failures") or 0) >= 2:
            reasons.append("healthz_consecutive_failures>=2")
            severity = "fatal"
        worker_age = health_status.get("worker_age_seconds")
        if worker_age is not None and float(worker_age) > float(cfg["max_worker_stale_sec"]):
            reasons.append(f"worker_heartbeat_stale:{worker_age}s>{cfg['max_worker_stale_sec']}s")
            severity = "fatal"
        http_5xx_rate = health_status.get("http_5xx_rate_pct")
        http_total = int(health_status.get("http_total") or 0)
        if (
            http_5xx_rate is not None
            and http_total >= int(cfg["fatal_min_samples"])
            and float(http_5xx_rate) > float(cfg["max_5xx_rate_pct"])
        ):
            reasons.append(f"http_5xx_rate:{http_5xx_rate}%>{cfg['max_5xx_rate_pct']}%")
            severity = "fatal"

    # 2. Causality workspace-diversity guard for Tier 1 non-fatal cohort rollbacks
    # In single-workspace deployments (or early low-tenant fleets), allow session diversity (>= 5 sessions) to unblock.
    min_ws = int(cfg["min_distinct_workspaces"])
    min_sess = int(cfg.get("min_distinct_sessions_single_ws", 5))
    can_ws = canary.get("distinct_workspaces")
    can_sess = int(canary.get("distinct_sessions") or 0)
    ws_diversity_blocked = bool(
        tier == RsiExperiment.TIER_1
        and min_ws > 1
        and can_ws is not None
        and 0 < int(can_ws) < min_ws
        and not (int(can_ws) == 1 and can_sess >= min_sess)
    )
    if ws_diversity_blocked:
        warnings.append(f"low_workspace_diversity:{can_ws}<{min_ws}")

    # 3. Error rate & cost checks (guarded by quality_min_samples)
    min_n = int(cfg["quality_min_samples"])
    can_calls = int(canary.get("calls") or 0)
    if can_calls >= min_n:
        err_delta = deltas.get("error_rate_pp")
        if err_delta is not None and float(err_delta) > float(cfg["max_error_rate_delta_pp"]):
            # Allow catastrophic error-rate surge (>= +25pp) to bypass low workspace diversity;
            # moderate shifts still require workspace diversity on Tier 1.
            if (not ws_diversity_blocked) or float(err_delta) >= 25.0:
                reasons.append(f"error_rate_delta:+{err_delta}pp>+{cfg['max_error_rate_delta_pp']}pp")
                severity = "fatal" if severity == "fatal" else "degraded"
            else:
                warnings.append(f"error_rate_delta_held_by_low_ws:+{err_delta}pp")

        tokens_ratio = deltas.get("avg_tokens_ratio")
        max_tok_ratio = float(cfg.get("max_tokens_ratio", 1.45))
        if tokens_ratio is not None and float(tokens_ratio) > max_tok_ratio:
            if not ws_diversity_blocked:
                reasons.append(f"avg_tokens_ratio:{tokens_ratio}x>{max_tok_ratio}x")
                severity = "fatal" if severity == "fatal" else "degraded"
            else:
                warnings.append(f"avg_tokens_ratio_held_by_low_ws:{tokens_ratio}x")

        cost_ratio = deltas.get("avg_cost_ratio")
        if cost_ratio is not None and float(cost_ratio) > float(cfg["max_cost_ratio"]):
            if not ws_diversity_blocked:
                reasons.append(f"avg_cost_ratio:{cost_ratio}x>{cfg['max_cost_ratio']}x")
                severity = "fatal" if severity == "fatal" else "degraded"
            else:
                warnings.append(f"avg_cost_ratio_held_by_low_ws:{cost_ratio}x")

    # 4. TTFT Triple-Gate + Stratified Simpson's Paradox Guard
    ttft_min_n = int(cfg["ttft_min_samples"])
    ttft_abs_floor = float(cfg["min_p95_ttft_abs_ms"])
    max_ttft_ratio = float(cfg["max_p95_ttft_ratio"])
    can_ttft_n = int(canary["ttft_count"]) if canary.get("ttft_count") is not None else can_calls
    can_p95_ttft = canary.get("p95_ttft_ms")
    ttft_ratio = deltas.get("p95_ttft_ratio")

    if (
        can_ttft_n >= ttft_min_n
        and can_p95_ttft is not None
        and float(can_p95_ttft) > ttft_abs_floor
        and ttft_ratio is not None
        and float(ttft_ratio) > max_ttft_ratio
    ):
        bucket_min = int(cfg["stratified_bucket_min_samples"])
        eligible_strata = [
            (b_name, b_info)
            for b_name, b_info in stratified_ttft.items()
            if isinstance(b_info, dict)
            and int(b_info.get("canary_ttft_count") or 0) >= bucket_min
            and int(b_info.get("control_ttft_count") or 0) >= bucket_min
            and b_info.get("p95_ttft_ratio") is not None
            and b_info.get("canary_p95_ttft_ms") is not None
        ]
        if eligible_strata:
            breached_strata = [
                b_name
                for b_name, b_info in eligible_strata
                if float(b_info["canary_p95_ttft_ms"]) > ttft_abs_floor
                and float(b_info["p95_ttft_ratio"]) > max_ttft_ratio
            ]
            majority_breached = len(breached_strata) * 2 > len(eligible_strata)
            if not majority_breached:
                warnings.append(
                    f"stratified_ttft_disagreement:{len(breached_strata)}/{len(eligible_strata)}_strata_breached"
                )
            elif not ws_diversity_blocked:
                reasons.append(
                    f"p95_ttft_triple_gate:{can_p95_ttft}ms>{int(ttft_abs_floor)}ms&{ttft_ratio}x>{max_ttft_ratio}x"
                    f"(strata={len(breached_strata)}/{len(eligible_strata)})"
                )
                severity = "fatal" if severity == "fatal" else "degraded"
            else:
                warnings.append(f"p95_ttft_held_by_low_ws:{can_p95_ttft}ms")
        elif not ws_diversity_blocked:
            reasons.append(
                f"p95_ttft_triple_gate:{can_p95_ttft}ms>{int(ttft_abs_floor)}ms&{ttft_ratio}x>{max_ttft_ratio}x"
            )
            severity = "fatal" if severity == "fatal" else "degraded"
        else:
            warnings.append(f"p95_ttft_held_by_low_ws:{can_p95_ttft}ms")

    # 5. Online Judge rollback check: heterogeneous-only & rubric_version-aligned
    allow_same_family = bool(cfg.get("allow_same_family_judge_rollback", False))
    has_hetero_fields = "judge_hetero_count" in canary
    if has_hetero_fields and not allow_same_family:
        eff_judge_n = int(canary.get("judge_hetero_count") or 0)
        eff_judge_avg = (
            deltas.get("aligned_canary_hetero_avg")
            if deltas.get("aligned_canary_hetero_avg") is not None
            else canary.get("judge_hetero_avg_score")
        )
        eff_judge_delta = deltas.get("hetero_judge_score_delta")
        same_fam_n = int(canary.get("judge_same_family_count") or 0)
        if eff_judge_n < min_n and same_fam_n >= min_n:
            warnings.append(f"same_family_judge_advisory_only:same_family_n={same_fam_n},hetero_n={eff_judge_n}")
    else:
        eff_judge_n = int(canary.get("judge_count") or 0)
        eff_judge_avg = canary.get("judge_avg_score")
        eff_judge_delta = deltas.get("judge_score_delta")

    if deltas.get("rubric_incomparable"):
        warnings.append("rubric_version_incomparable:judge_delta_skipped")
        eff_judge_delta = None

    if eff_judge_n >= min_n and eff_judge_avg is not None:
        if float(eff_judge_avg) < float(cfg["min_judge_abs"]):
            if not ws_diversity_blocked:
                reasons.append(f"online_judge_abs:{eff_judge_avg}<{cfg['min_judge_abs']}")
                severity = "fatal" if severity == "fatal" else "degraded"
            else:
                warnings.append(f"online_judge_abs_held_by_low_ws:{eff_judge_avg}")
        if eff_judge_delta is not None and float(eff_judge_delta) < -float(cfg["max_judge_drop"]):
            if not ws_diversity_blocked:
                reasons.append(f"online_judge_drop:{eff_judge_delta}<-{cfg['max_judge_drop']}")
                severity = "fatal" if severity == "fatal" else "degraded"
            else:
                warnings.append(f"online_judge_drop_held_by_low_ws:{eff_judge_delta}")

    # 6. Actionable tool error rate guardrail (expected policy/offline blocks already excluded)
    tool_min_n = int(cfg.get("tool_error_min_samples", 15))
    can_tool_calls = int(canary.get("tool_calls") or 0)
    if can_tool_calls >= tool_min_n:
        tool_delta = deltas.get("tool_actionable_error_rate_pp")
        max_tool_delta = float(cfg.get("max_tool_error_rate_delta_pp", 12.0))
        if tool_delta is not None and float(tool_delta) > max_tool_delta:
            if (not ws_diversity_blocked) or float(tool_delta) >= 25.0:
                reasons.append(f"tool_error_rate_delta:+{tool_delta}pp>+{max_tool_delta}pp")
                severity = "fatal" if severity == "fatal" else "degraded"
            else:
                warnings.append(f"tool_error_rate_delta_held_by_low_ws:+{tool_delta}pp")
        tool_abs = canary.get("tool_actionable_error_rate_pct")
        max_tool_abs = float(cfg.get("max_tool_error_rate_abs_pct", 35.0))
        if tool_abs is not None and float(tool_abs) > max_tool_abs:
            if (not ws_diversity_blocked) or float(tool_abs) >= 60.0:
                reasons.append(f"tool_error_rate_abs:{tool_abs}%>{max_tool_abs}%")
                severity = "fatal" if severity == "fatal" else "degraded"
            else:
                warnings.append(f"tool_error_rate_abs_held_by_low_ws:{tool_abs}%")

    # 7. Effective KV-Cache regression & cache-churn guardrails
    c_reasons, c_warnings = evaluate_cache_guardrails(
        canary, deltas, control=comparison.get("control") or {}, cfg=cfg, ws_diversity_blocked=ws_diversity_blocked
    )
    if c_reasons:
        reasons.extend(c_reasons)
        severity = "fatal" if severity == "fatal" else "degraded"
    if c_warnings:
        warnings.extend(c_warnings)

    return {"breached": bool(reasons), "severity": severity, "reasons": reasons, "warnings": warnings}


def invoke_tier2_rollback_script(
    script_path: Path,
    *,
    install_dir: Path,
    backup_dir: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run PowerShell rollback-release.ps1 for Tier 2 release soak breaches."""
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        raise FileNotFoundError("Neither 'powershell' nor 'pwsh' found in PATH")
    cmd = [shell, "-NoProfile"]
    if os.name == "nt":
        cmd.extend(["-ExecutionPolicy", "Bypass"])
    cmd.extend([
        "-File",
        str(script_path),
        "-InstallDir",
        str(install_dir),
        "-BackupDir",
        str(backup_dir),
    ])
    if dry_run:
        cmd.append("-DryRun")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return {
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "")[-2000:],
        "stderr": (proc.stderr or "")[-2000:],
        "dry_run": dry_run,
    }


async def run_watchdog_once(
    session: AsyncSession,
    *,
    health_status: dict[str, Any] | None = None,
    probe_health: bool = False,
    healthz_url: str | None = None,
    state_file: Path | None = None,
    rollback_script: Path | None = None,
    install_dir: Path | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Evaluate all active RSI experiments and atomically trigger rollback on guardrail breach."""
    exps = (
        await session.scalars(
            select(RsiExperiment)
            .where(RsiExperiment.status.in_(RsiExperiment.ACTIVE_WATCHDOG_STATUSES))
            .order_by(RsiExperiment.id.asc())
        )
    ).all()

    resolved_health = health_status
    if resolved_health is None and (probe_health or healthz_url) and any(e.tier == RsiExperiment.TIER_2 for e in exps):
        resolved_health = await collect_health_status(
            session,
            healthz_url=healthz_url,
            state_file=state_file,
        )

    results: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    for exp in exps:
        comparison = await compute_experiment_comparison(session, exp)
        verdict = evaluate_guardrails(
            comparison,
            guardrails=exp.guardrails if isinstance(exp.guardrails, dict) else None,
            health_status=resolved_health if exp.tier == RsiExperiment.TIER_2 else None,
            tier=exp.tier,
        )
        entry: dict[str, Any] = {
            "experiment_id": exp.id,
            "slug": exp.slug,
            "tier": exp.tier,
            "status": exp.status,
            "verdict": verdict,
            "action": "none",
        }
        if verdict["breached"]:
            exp_id, exp_tier, exp_backup = exp.id, exp.tier, exp.prev_backup_dir
            prev_status = exp.status
            reason = "; ".join(verdict["reasons"])
            claimed = await session.scalar(
                update(RsiExperiment)
                .where(RsiExperiment.id == exp_id, RsiExperiment.status.in_(RsiExperiment.ACTIVE_WATCHDOG_STATUSES))
                .values(status=RsiExperiment.STATUS_ROLLED_BACK, traffic_pct=0, rollback_reason=reason[:500], updated_at=now)
                .returning(RsiExperiment.id)
            )
            if claimed is None:
                await session.rollback()
                continue
            await session.commit()
            invalidate_override_cache()
            invalidate_experiment_prompt_pins(int(exp_id))
            detail: dict[str, Any] = {"reasons": verdict["reasons"], "warnings": verdict.get("warnings") or [], "comparison": comparison}
            if exp_tier == RsiExperiment.TIER_2 and rollback_script and exp_backup and install_dir:
                try:
                    detail["rollback_script"] = await asyncio.to_thread(
                        invoke_tier2_rollback_script, rollback_script,
                        install_dir=install_dir, backup_dir=exp_backup, dry_run=dry_run,
                    )
                except Exception as exc:
                    clean_err = scrub_chat_secrets(str(exc)).scrubbed_text[:240]
                    detail["rollback_script_error"] = f"{type(exc).__name__}: {clean_err}"
                    record_failure(FailureCode.RSI_WATCHDOG)
            session.add(RsiExperimentEvent(
                experiment_id=exp_id, actor="watchdog", action="auto_rollback",
                from_status=prev_status, to_status=RsiExperiment.STATUS_ROLLED_BACK, detail=detail,
            ))
            await session.commit()
            entry["action"] = "auto_rollback"
            entry["status"] = RsiExperiment.STATUS_ROLLED_BACK
        elif exp.tier == RsiExperiment.TIER_2 and exp.status == RsiExperiment.STATUS_SOAK and exp.soak_until and now >= exp.soak_until:
            prev_status = exp.status
            claimed_done = await session.scalar(
                update(RsiExperiment)
                .where(RsiExperiment.id == exp.id, RsiExperiment.status == RsiExperiment.STATUS_SOAK)
                .values(status=RsiExperiment.STATUS_COMPLETED, updated_at=now)
                .returning(RsiExperiment.id)
            )
            if claimed_done is None:
                await session.rollback()
                continue
            session.add(RsiExperimentEvent(
                experiment_id=exp.id, actor="watchdog", action="soak_completed",
                from_status=prev_status, to_status=RsiExperiment.STATUS_COMPLETED,
                detail={"comparison": comparison, "warnings": verdict.get("warnings") or []},
            ))
            await session.commit()
            entry["action"] = "soak_completed"
            entry["status"] = RsiExperiment.STATUS_COMPLETED
        results.append(entry)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="InterviewBuddy RSI Guardrail Watchdog")
    parser.add_argument("--once", action="store_true", help="Run one evaluation pass and exit")
    parser.add_argument("--dry-run", action="store_true", help="Pass -DryRun to Tier 2 rollback script")
    parser.add_argument("--rollback-script", type=Path, default=None)
    parser.add_argument("--install-dir", type=Path, default=None)
    parser.add_argument("--healthz-url", type=str, default=None, help="Loopback /healthz URL to probe")
    parser.add_argument("--state-file", type=Path, default=None, help="Persistent consecutive-failure counter JSON")
    args = parser.parse_args(argv)

    state_file = args.state_file
    if state_file is None and args.install_dir is not None:
        state_file = args.install_dir / "logs" / "rsi_watchdog_state.json"

    async def _run() -> list[dict[str, Any]]:
        from app.db import SessionLocal

        async with SessionLocal() as session:
            return await run_watchdog_once(
                session,
                probe_health=True,
                healthz_url=args.healthz_url,
                state_file=state_file,
                rollback_script=args.rollback_script,
                install_dir=args.install_dir,
                dry_run=args.dry_run,
            )

    out = asyncio.run(_run())
    print(json.dumps({"checked": len(out), "results": out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
