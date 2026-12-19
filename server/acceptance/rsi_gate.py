"""Unified Anti-Fake Offline Evaluation Gate for InterviewBuddy Agent RSI (M4/M5).

Enforces:
1. `real_llm_only=true`: Rejects `selftest`, `synthetic_transport=True`, or `llm_calls==0`
   for LLM suites as `NOT_ELIGIBLE` (cannot produce `KEEP`).
2. Dev vs SHA-256 Locked Blind Holdout isolation: verifies `blind/manifest.sha256` before
   evaluating and ONLY emits aggregate `blind_summary` (zero individual case details).
3. Two-tier per-run spend caps (`fast` <= ¥15, `full` <= ¥50) + UTC+8 daily cumulative
   spend cap (`<= ¥200/day`) with in-flight cutoff during blind holdout execution.
4. Scale- & CI-aware Pareto secondary regression checks (never demanding literal 0.0 float drop).
5. One-way n-gram anti-leakage barrier rejecting prompt/dev changes overlapping blind holdout.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

GATE_SCHEMA = "interviewbuddy.rsi_gate_result.v2"
BUGFIX_GATE_SCHEMA = "interviewbuddy.rsi_bugfix_gate_result.v1"
DEFAULT_DEV_DIR = Path(__file__).resolve().parent / "rsi_regression" / "dev"
DEFAULT_BLIND_DIR = Path(__file__).resolve().parent / "rsi_regression" / "blind"
DEFAULT_SPEND_LOG = Path(__file__).resolve().parents[2] / ".agent-runs" / "rsi" / "gate_spend.jsonl"
FORBIDDEN_FAKE_MODES = frozenset({"selftest", "mock", "stub", "fake", "offline_fake", "synthetic"})

GATE_TIER_CAPS_CNY: dict[str, float] = {
    "fast": 15.0,
    "full": 50.0,
}
DEFAULT_DAILY_MAX_COST_CNY = 200.0
_UTC8 = timezone(timedelta(hours=8))
_WS_RE = re.compile(r"\s+")


def sha256_lf_bytes(path: Path) -> str:
    """Compute SHA-256 over LF-normalized file bytes so Windows/Linux checkouts match."""
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def verify_blind_manifest(blind_dir: Path = DEFAULT_BLIND_DIR) -> dict[str, Any]:
    """Verify blind holdout `cases.jsonl` against locked `manifest.sha256`."""
    cases_path = blind_dir / "cases.jsonl"
    manifest_path = blind_dir / "manifest.sha256"
    if not cases_path.is_file() or not manifest_path.is_file():
        return {
            "verified": False,
            "reason": "blind_manifest_or_cases_missing",
            "expected_sha256": None,
            "actual_sha256": None,
        }
    expected = ""
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if parts:
            expected = parts[0].lower()
            break
    actual = sha256_lf_bytes(cases_path)
    verified = bool(expected) and (actual == expected)
    return {
        "verified": verified,
        "reason": None if verified else "blind_manifest_sha256_mismatch",
        "expected_sha256": expected or None,
        "actual_sha256": actual,
    }


def load_jsonl_cases(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    cases: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        cases.append(json.loads(text))
    return cases


def _utc8_today_str(now: datetime | None = None) -> str:
    cur = (now or datetime.now(timezone.utc)).astimezone(_UTC8)
    return cur.strftime("%Y-%m-%d")


def load_daily_gate_spend_cny(
    spend_log_path: Path = DEFAULT_SPEND_LOG,
    *,
    now: datetime | None = None,
) -> float:
    """Return total recorded offline gate spend (CNY) for the current UTC+8 day."""
    if not spend_log_path.is_file():
        return 0.0
    today = _utc8_today_str(now)
    total = 0.0
    for line in spend_log_path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
            if str(row.get("day_utc8") or "") == today:
                total += max(0.0, float(row.get("cost_cny") or 0.0))
        except Exception:
            continue
    return round(total, 6)


def record_gate_spend_cny(
    cost_cny: float,
    *,
    spend_log_path: Path = DEFAULT_SPEND_LOG,
    tier: str = "fast",
    verdict: str = "",
    now: datetime | None = None,
) -> None:
    if cost_cny <= 0.0:
        return
    cur = now or datetime.now(timezone.utc)
    spend_log_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": cur.isoformat(),
        "day_utc8": _utc8_today_str(cur),
        "tier": tier,
        "cost_cny": round(float(cost_cny), 6),
        "verdict": verdict,
    }
    with spend_log_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _char_ngrams(text: str, n: int = 5) -> set[str]:
    norm = _WS_RE.sub(" ", str(text or "").strip().lower())
    if len(norm) < n:
        return {norm} if len(norm) >= 3 else set()
    return {norm[i : i + n] for i in range(len(norm) - n + 1)}


def _extract_case_text(case: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for k in ("prompt", "question", "user_query", "query", "summary", "expected", "secret_prompt"):
        v = case.get(k)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    inp = case.get("input")
    if isinstance(inp, str) and inp.strip():
        parts.append(inp.strip())
    elif isinstance(inp, Mapping):
        for v in inp.values():
            if isinstance(v, str) and v.strip():
                parts.append(v.strip())
    return " ".join(parts)


def check_blind_leakage(
    candidate_texts: Sequence[str],
    *,
    blind_dir: Path = DEFAULT_BLIND_DIR,
    ngram_size: int = 5,
    max_overlap: float = 0.35,
) -> dict[str, Any]:
    """One-way n-gram overlap firewall against blind holdout cases (returns ZERO blind text)."""
    cases_path = blind_dir / "cases.jsonl"
    blind_cases = load_jsonl_cases(cases_path)
    blind_gram_sets = [_char_ngrams(_extract_case_text(c), ngram_size) for c in blind_cases]
    blind_gram_sets = [g for g in blind_gram_sets if len(g) >= 5]

    max_ratio = 0.0
    checked = 0
    for raw in candidate_texts:
        grams = _char_ngrams(raw, ngram_size)
        if len(grams) < 5:
            continue
        checked += 1
        for bg in blind_gram_sets:
            inter = len(grams & bg)
            if inter == 0:
                continue
            # Containment against the blind case (detects verbatim/near-verbatim injection into long prompt)
            containment = inter / min(len(grams), len(bg))
            if containment > max_ratio:
                max_ratio = containment

    return {
        "leaked": max_ratio > float(max_overlap),
        "max_overlap": round(max_ratio, 4),
        "threshold": float(max_overlap),
        "checked_texts": checked,
        "blind_cases_scanned": len(blind_gram_sets),
    }


def run_blind_cases_with_budget(
    eval_fn: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    *,
    blind_dir: Path = DEFAULT_BLIND_DIR,
    max_cost_cny: float = 50.0,
    daily_remaining_cny: float = DEFAULT_DAILY_MAX_COST_CNY,
) -> dict[str, Any]:
    """Execute blind holdout cases in-process with in-flight spend cutoff and zero case leakage."""
    manifest = verify_blind_manifest(blind_dir)
    if not manifest["verified"]:
        return {
            "blind_summary": sanitize_blind_results([], manifest_verified=False),
            "spend_cny": 0.0,
            "budget_aborted": False,
            "abort_reason": manifest["reason"],
            "llm_calls": 0,
        }

    cases = load_jsonl_cases(blind_dir / "cases.jsonl")
    hard_cap = min(float(max_cost_cny), max(0.0, float(daily_remaining_cny)))
    spent = 0.0
    llm_calls = 0
    raw_results: list[Mapping[str, Any]] = []
    budget_aborted = False
    abort_reason: str | None = None

    for case in cases:
        if spent >= hard_cap:
            budget_aborted = True
            abort_reason = f"in_flight_budget_cutoff:{spent:.4f}>={hard_cap:.2f}"
            break
        res = eval_fn(case)
        case_cost = max(0.0, float(res.get("cost_cny") or 0.0))
        spent += case_cost
        llm_calls += max(0, int(res.get("llm_calls") or 1))
        raw_results.append(res)
        if spent > hard_cap:
            budget_aborted = True
            abort_reason = f"in_flight_budget_cutoff:{spent:.4f}>{hard_cap:.2f}"
            break

    return {
        "blind_summary": sanitize_blind_results(raw_results, manifest_verified=True),
        "spend_cny": round(spent, 6),
        "budget_aborted": budget_aborted,
        "abort_reason": abort_reason,
        "llm_calls": llm_calls,
    }


def validate_report_authenticity(
    report: Mapping[str, Any],
    *,
    require_llm: bool = True,
) -> dict[str, Any]:
    """Reject selftest, synthetic transport, or zero-LLM-call reports as `NOT_ELIGIBLE`."""
    reasons: list[str] = []

    def _inspect_one(label: str, payload: Mapping[str, Any], check_llm: bool) -> None:
        mode = str(payload.get("mode") or "").strip().lower()
        if mode in FORBIDDEN_FAKE_MODES:
            reasons.append(f"{label}:selftest_or_fake_mode_forbidden({mode})")
        if bool(payload.get("synthetic_transport")):
            reasons.append(f"{label}:synthetic_transport_forbidden")
        if payload.get("real_llm_only") is False:
            reasons.append(f"{label}:real_llm_only_disabled")
        if check_llm:
            llm_calls = payload.get("llm_calls")
            if llm_calls is None or int(llm_calls) <= 0:
                reasons.append(f"{label}:zero_llm_calls")

    _inspect_one("root", report, require_llm)

    suites = report.get("suites")
    if isinstance(suites, Mapping):
        for suite_name, suite_payload in suites.items():
            if isinstance(suite_payload, Mapping):
                suite_needs_llm = require_llm and bool(suite_payload.get("requires_llm", True))
                _inspect_one(f"suite:{suite_name}", suite_payload, suite_needs_llm)

    eligible = len(reasons) == 0
    return {
        "eligible": eligible,
        "status": "ELIGIBLE" if eligible else "NOT_ELIGIBLE",
        "reasons": reasons,
    }


def sanitize_blind_results(
    raw_case_results: Sequence[Mapping[str, Any]],
    *,
    manifest_verified: bool,
) -> dict[str, Any]:
    """Information barrier: collapse blind case results into aggregate numbers only (zero case leakage)."""
    total = len(raw_case_results)
    passed = sum(1 for item in raw_case_results if bool(item.get("passed")))
    scores = [
        float(item["score"])
        for item in raw_case_results
        if isinstance(item.get("score"), (int, float))
    ]
    return {
        "manifest_verified": bool(manifest_verified),
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else None,
        "avg_score": round(sum(scores) / len(scores), 4) if scores else None,
    }


def evaluate_pareto_gate(
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    primary_metric: str,
    tier: str = "fast",
    max_cost_cny: float | None = None,
    daily_max_cost_cny: float = DEFAULT_DAILY_MAX_COST_CNY,
    daily_spent_before_cny: float = 0.0,
    min_primary_gain: float = 0.01,
    max_secondary_drop: float = 0.01,
    max_secondary_rel_drop: float = 0.01,
    max_latency_ratio: float = 1.15,
    max_cost_ratio: float = 1.15,
    blind_summary: Mapping[str, Any] | None = None,
    candidate_texts: Sequence[str] | None = None,
    blind_dir: Path = DEFAULT_BLIND_DIR,
    max_blind_overlap: float = 0.35,
    require_real_llm: bool = True,
) -> dict[str, Any]:
    """Apply anti-fake, two-tier + daily budget, anti-leakage, blind isolation, and CI-aware Pareto checks."""
    auth = validate_report_authenticity(candidate, require_llm=require_real_llm)
    reasons: list[str] = []
    effective_run_cap = (
        float(max_cost_cny)
        if max_cost_cny is not None
        else float(GATE_TIER_CAPS_CNY.get(tier, GATE_TIER_CAPS_CNY["fast"]))
    )

    sanitized_blind: dict[str, Any] | None = None
    if blind_summary is not None:
        sanitized_blind = {
            "manifest_verified": bool(blind_summary.get("manifest_verified")),
            "total": int(blind_summary.get("total") or 0),
            "passed": int(blind_summary.get("passed") or 0),
            "pass_rate": blind_summary.get("pass_rate"),
            "avg_score": blind_summary.get("avg_score"),
        }

    # 1. Anti-fake real-LLM authenticity gate
    if not auth["eligible"]:
        return {
            "schema": GATE_SCHEMA,
            "evaluated_at": datetime.now(timezone.utc).isoformat(),
            "tier": tier,
            "verdict": "NOT_ELIGIBLE",
            "keep": False,
            "authenticity": auth,
            "reasons": list(auth["reasons"]),
            "deltas": {},
            "blind_summary": sanitized_blind,
        }

    # 2. Locked blind manifest integrity check
    if sanitized_blind is not None and not sanitized_blind["manifest_verified"]:
        return {
            "schema": GATE_SCHEMA,
            "evaluated_at": datetime.now(timezone.utc).isoformat(),
            "tier": tier,
            "verdict": "NOT_ELIGIBLE",
            "keep": False,
            "authenticity": auth,
            "reasons": ["blind_manifest_not_verified"],
            "deltas": {},
            "blind_summary": sanitized_blind,
        }

    # 3. Two-tier per-run & UTC+8 daily cumulative live spend cap (default ¥200/day)
    total_cost = float(candidate.get("total_cost_cny") or 0.0)
    daily_projected = round(float(daily_spent_before_cny) + total_cost, 6)
    if total_cost > effective_run_cap:
        return {
            "schema": GATE_SCHEMA,
            "evaluated_at": datetime.now(timezone.utc).isoformat(),
            "tier": tier,
            "verdict": "BUDGET_EXCEEDED",
            "keep": False,
            "authenticity": auth,
            "reasons": [f"gate_cost_cny:{total_cost:.4f}>{effective_run_cap:.2f}(tier={tier})"],
            "deltas": {"total_cost_cny": round(total_cost, 6), "daily_projected_cny": daily_projected},
            "blind_summary": sanitized_blind,
        }
    if daily_projected > float(daily_max_cost_cny):
        return {
            "schema": GATE_SCHEMA,
            "evaluated_at": datetime.now(timezone.utc).isoformat(),
            "tier": tier,
            "verdict": "BUDGET_EXCEEDED",
            "keep": False,
            "authenticity": auth,
            "reasons": [f"daily_gate_budget_exceeded:{daily_projected:.4f}>{float(daily_max_cost_cny):.2f}"],
            "deltas": {"total_cost_cny": round(total_cost, 6), "daily_projected_cny": daily_projected},
            "blind_summary": sanitized_blind,
        }

    # 4. One-way blind holdout anti-leakage check (zero blind text disclosed)
    leakage_report: dict[str, Any] | None = None
    if candidate_texts:
        leakage_report = check_blind_leakage(
            candidate_texts,
            blind_dir=blind_dir,
            max_overlap=max_blind_overlap,
        )
        if leakage_report["leaked"]:
            reasons.append(
                f"blind_leakage_detected:overlap={leakage_report['max_overlap']:.3f}>{leakage_report['threshold']:.2f}"
            )

    # 5. Pytest & Dev regression 100% gate
    if candidate.get("pytest_passed") is False:
        reasons.append("pytest_failed")

    dev_reg = candidate.get("dev_regression")
    if isinstance(dev_reg, Mapping):
        dev_total = int(dev_reg.get("total") or 0)
        dev_passed = int(dev_reg.get("passed") or 0)
        if dev_total > 0 and dev_passed < dev_total:
            reasons.append(f"dev_regression_failed:{dev_passed}/{dev_total}")

    # 6. Primary & scale/CI-aware Secondary metric Pareto comparison
    base_metrics = baseline.get("metrics") if isinstance(baseline.get("metrics"), Mapping) else {}
    cand_metrics = candidate.get("metrics") if isinstance(candidate.get("metrics"), Mapping) else {}
    base_ci = baseline.get("metric_ci") if isinstance(baseline.get("metric_ci"), Mapping) else {}
    cand_ci = candidate.get("metric_ci") if isinstance(candidate.get("metric_ci"), Mapping) else {}
    deltas: dict[str, Any] = {
        "total_cost_cny": round(total_cost, 6),
        "daily_projected_cny": daily_projected,
    }

    base_primary = base_metrics.get(primary_metric)
    cand_primary = cand_metrics.get(primary_metric)
    if not isinstance(base_primary, (int, float)) or not isinstance(cand_primary, (int, float)):
        reasons.append(f"missing_primary_metric:{primary_metric}")
    else:
        primary_delta = round(float(cand_primary) - float(base_primary), 6)
        deltas[f"primary:{primary_metric}"] = primary_delta
        if primary_delta < float(min_primary_gain):
            reasons.append(
                f"primary_metric_gain_insufficient:{primary_metric}({primary_delta:+.4f}<+{min_primary_gain:.4f})"
            )

    for key, base_val in base_metrics.items():
        if key == primary_metric or not isinstance(base_val, (int, float)):
            continue
        cand_val = cand_metrics.get(key)
        if isinstance(cand_val, (int, float)):
            diff = round(float(cand_val) - float(base_val), 6)
            deltas[f"secondary:{key}"] = diff
            ci_tol = 0.0
            for ci_map in (base_ci, cand_ci):
                val = ci_map.get(key)
                if isinstance(val, (int, float)) and val > ci_tol:
                    ci_tol = float(val)
            scale_tol = max(abs(float(base_val)) * float(max_secondary_rel_drop), float(max_secondary_drop), ci_tol)
            if diff < -scale_tol:
                reasons.append(
                    f"secondary_metric_regressed:{key}({diff:+.4f}<-{scale_tol:.4f})"
                )

    # 7. Blind holdout non-regression check (aggregate only, CI-aware)
    base_blind = baseline.get("blind_summary") if isinstance(baseline.get("blind_summary"), Mapping) else None
    if sanitized_blind and base_blind:
        b_rate = base_blind.get("pass_rate")
        c_rate = sanitized_blind.get("pass_rate")
        if isinstance(b_rate, (int, float)) and isinstance(c_rate, (int, float)):
            blind_delta = round(float(c_rate) - float(b_rate), 4)
            deltas["blind_pass_rate_delta"] = blind_delta
            blind_ci_tol = float(cand_ci.get("blind_pass_rate") or base_ci.get("blind_pass_rate") or 0.0)
            blind_tol = max(float(max_secondary_drop), blind_ci_tol)
            if blind_delta < -blind_tol:
                reasons.append(
                    f"blind_holdout_regressed:({blind_delta:+.4f}<-{blind_tol:.4f})"
                )

    # 8. P95 latency & cost/turn ratio guardrails (<= +15%)
    base_p95 = baseline.get("p95_latency_ms")
    cand_p95 = candidate.get("p95_latency_ms")
    if isinstance(base_p95, (int, float)) and isinstance(cand_p95, (int, float)) and base_p95 > 0:
        lat_ratio = round(float(cand_p95) / float(base_p95), 4)
        deltas["p95_latency_ratio"] = lat_ratio
        if lat_ratio > float(max_latency_ratio):
            reasons.append(f"p95_latency_ratio_exceeded:{lat_ratio:.3f}x>{max_latency_ratio:.2f}x")

    base_cpt = baseline.get("cost_per_turn_cny")
    cand_cpt = candidate.get("cost_per_turn_cny")
    if isinstance(base_cpt, (int, float)) and isinstance(cand_cpt, (int, float)) and base_cpt > 0:
        cost_ratio = round(float(cand_cpt) / float(base_cpt), 4)
        deltas["cost_per_turn_ratio"] = cost_ratio
        if cost_ratio > float(max_cost_ratio):
            reasons.append(f"cost_per_turn_ratio_exceeded:{cost_ratio:.3f}x>{max_cost_ratio:.2f}x")

    keep = len(reasons) == 0
    return {
        "schema": GATE_SCHEMA,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "tier": tier,
        "verdict": "KEEP" if keep else "DISCARD",
        "keep": keep,
        "authenticity": auth,
        "reasons": reasons,
        "deltas": deltas,
        "blind_summary": sanitized_blind,
        "leakage_check": leakage_report,
    }


_PYTEST_COUNT_RE = re.compile(r"\b(\d+)\s+(?:passed|failed|error|errors)\b", re.IGNORECASE)
_NODE_TEST_COUNT_RE = re.compile(r"(?:^|\n)\s*[#ℹ]?\s*(?:tests|pass|fail)\s+(\d+)\b", re.IGNORECASE)
_FORBIDDEN_BUGFIX_PATHS = (
    "server/acceptance/rsi_regression/blind/",
    "server/app/domains/learning/evolution.py",
    "server/app/ai/evolution.py",
)


def parse_test_count(stdout: str = "", stderr: str = "") -> int:
    """Extract executed test count from pytest / node:test / vitest console output."""
    combined = f"{stdout or ''}\n{stderr or ''}"
    pytest_hits = [int(m.group(1)) for m in _PYTEST_COUNT_RE.finditer(combined)]
    if pytest_hits:
        return sum(pytest_hits)
    node_hits = [int(m.group(1)) for m in _NODE_TEST_COUNT_RE.finditer(combined)]
    if node_hits:
        return max(node_hits)
    return 0


def evaluate_bugfix_gate(
    *,
    fingerprint: str,
    repro_before: Mapping[str, Any],
    repro_after: Mapping[str, Any],
    regression: Mapping[str, Any],
    web_checks: Mapping[str, Any] | None = None,
    require_web_checks: bool = False,
    diff_files: Sequence[str] = (),
) -> dict[str, Any]:
    """Deterministic anti-fake verification gate for engineering bugfix RSI track.

    Enforces:
    1. Valid target error fingerprint & zero mutations to forbidden blind/Tier-3 files.
    2. Real failing reproduction test BEFORE fix (Red: executed, exit_code != 0, tests_run >= 1).
    3. Passing reproduction test AFTER fix (Green: executed, exit_code == 0, tests_run >= 1).
    4. Passing regression test suite (executed, exit_code == 0, tests_run >= 1).
    5. Mandatory frontend typecheck + tests whenever `require_web_checks=True` or `web/` files changed.
    """
    reasons: list[str] = []
    fp = str(fingerprint or "").strip()
    if not fp:
        reasons.append("not_eligible:missing_error_fingerprint")

    norm_files = [str(f).replace("\\", "/").lstrip("./") for f in diff_files if str(f).strip()]
    for path in norm_files:
        for forbidden in _FORBIDDEN_BUGFIX_PATHS:
            if forbidden in path or path.endswith("/evolution.py"):
                reasons.append(f"not_eligible:forbidden_file_mutated:{path}")

    needs_web = bool(require_web_checks) or any(f.startswith("web/") for f in norm_files)

    before_exec = bool(repro_before.get("executed"))
    before_exit = repro_before.get("exit_code")
    before_runs = int(repro_before.get("tests_run") or 0)
    if not before_exec or before_exit is None or int(before_exit) == 0 or before_runs < 1:
        reasons.append(
            f"not_eligible:missing_failing_repro_before_fix"
            f"(executed={before_exec},exit={before_exit},tests_run={before_runs})"
        )

    after_exec = bool(repro_after.get("executed"))
    after_exit = repro_after.get("exit_code")
    after_runs = int(repro_after.get("tests_run") or 0)
    if not after_exec or after_exit is None or after_runs < 1:
        reasons.append(
            f"not_eligible:missing_repro_after_fix"
            f"(executed={after_exec},exit={after_exit},tests_run={after_runs})"
        )
    elif int(after_exit) != 0:
        reasons.append(f"repro_after_still_failing(exit={after_exit})")

    reg_exec = bool(regression.get("executed"))
    reg_exit = regression.get("exit_code")
    reg_runs = int(regression.get("tests_run") or 0)
    if not reg_exec or reg_exit is None or reg_runs < 1:
        reasons.append(
            f"not_eligible:missing_regression_suite"
            f"(executed={reg_exec},exit={reg_exit},tests_run={reg_runs})"
        )
    elif int(reg_exit) != 0:
        reasons.append(f"regression_suite_failed(exit={reg_exit})")

    web_summary: dict[str, Any] = {"required": needs_web, "passed": True}
    if needs_web:
        wc = dict(web_checks or {})
        tc_exec = bool(wc.get("typecheck_executed"))
        tc_exit = wc.get("typecheck_exit_code")
        wt_exec = bool(wc.get("tests_executed"))
        wt_exit = wc.get("tests_exit_code")
        web_summary.update({
            "typecheck_executed": tc_exec,
            "typecheck_exit_code": tc_exit,
            "tests_executed": wt_exec,
            "tests_exit_code": wt_exit,
        })
        if not tc_exec or tc_exit is None or not wt_exec or wt_exit is None:
            web_summary["passed"] = False
            reasons.append("not_eligible:missing_required_web_checks")
        elif int(tc_exit) != 0 or int(wt_exit) != 0:
            web_summary["passed"] = False
            reasons.append(f"web_checks_failed(typecheck={tc_exit},tests={wt_exit})")

    has_not_eligible = any(r.startswith("not_eligible:") for r in reasons)
    if not reasons:
        verdict = "KEEP"
    elif has_not_eligible:
        verdict = "NOT_ELIGIBLE"
    else:
        verdict = "DISCARD"

    return {
        "schema": BUGFIX_GATE_SCHEMA,
        "track": "bugfix",
        "deterministic_only": True,
        "error_fingerprint": fp,
        "verdict": verdict,
        "keep": verdict == "KEEP",
        "reasons": reasons,
        "repro_before": {
            "executed": before_exec,
            "exit_code": before_exit,
            "tests_run": before_runs,
        },
        "repro_after": {
            "executed": after_exec,
            "exit_code": after_exit,
            "tests_run": after_runs,
        },
        "regression": {
            "executed": reg_exec,
            "exit_code": reg_exit,
            "tests_run": reg_runs,
        },
        "web_checks": web_summary,
        "diff_files": norm_files,
    }


def run_pytest_targets(targets: Sequence[str], *, cwd: Path) -> bool:
    if not targets:
        return True
    cmd = [sys.executable, "-m", "pytest", *targets, "-q"]
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    return proc.returncode == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="InterviewBuddy Anti-Fake RSI Offline Evaluation Gate")
    parser.add_argument("--baseline", type=Path, required=True, help="Baseline live eval JSON report")
    parser.add_argument("--candidate", type=Path, required=True, help="Candidate live eval JSON report")
    parser.add_argument("--primary-metric", type=str, required=True, help="Primary target metric key in metrics{}")
    parser.add_argument("--tier", choices=("fast", "full"), default="fast", help="Gate tier: fast (¥15) or full (¥50)")
    parser.add_argument("--max-cost-cny", type=float, default=None, help="Override per-run live eval spend cap (CNY)")
    parser.add_argument("--daily-max-cost-cny", type=float, default=DEFAULT_DAILY_MAX_COST_CNY, help="UTC+8 daily spend cap (CNY)")
    parser.add_argument("--spend-log", type=Path, default=DEFAULT_SPEND_LOG, help="Daily gate spend ledger JSONL")
    parser.add_argument("--min-primary-gain", type=float, default=0.01)
    parser.add_argument("--max-secondary-drop", type=float, default=0.01)
    parser.add_argument("--max-secondary-rel-drop", type=float, default=0.01)
    parser.add_argument("--max-latency-ratio", type=float, default=1.15)
    parser.add_argument("--max-cost-ratio", type=float, default=1.15)
    parser.add_argument("--dev-dir", type=Path, default=DEFAULT_DEV_DIR)
    parser.add_argument("--blind-dir", type=Path, default=DEFAULT_BLIND_DIR)
    parser.add_argument("--blind-results", type=Path, default=None, help="Optional raw blind run JSON (sanitized before output)")
    parser.add_argument("--prompt-diff-file", type=Path, default=None, help="Optional changed prompt text/diff file for one-way blind leakage check")
    parser.add_argument("--max-blind-overlap", type=float, default=0.35)
    parser.add_argument("--pytest-targets", nargs="*", default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    candidate = json.loads(args.candidate.read_text(encoding="utf-8"))

    if args.pytest_targets:
        candidate["pytest_passed"] = run_pytest_targets(args.pytest_targets, cwd=Path(__file__).resolve().parents[1])

    manifest_check = verify_blind_manifest(args.blind_dir)
    blind_summary: dict[str, Any] | None = None
    if args.blind_results is not None and args.blind_results.is_file():
        raw_blind = json.loads(args.blind_results.read_text(encoding="utf-8"))
        rows = raw_blind.get("cases", raw_blind) if isinstance(raw_blind, dict) else raw_blind
        blind_summary = sanitize_blind_results(
            rows if isinstance(rows, list) else [],
            manifest_verified=bool(manifest_check["verified"]),
        )
    elif isinstance(candidate.get("blind_cases"), list):
        blind_summary = sanitize_blind_results(
            candidate["blind_cases"],
            manifest_verified=bool(manifest_check["verified"]),
        )
    elif isinstance(candidate.get("blind_summary"), Mapping):
        raw_bs = candidate["blind_summary"]
        blind_summary = {
            "manifest_verified": bool(manifest_check["verified"]) and bool(raw_bs.get("manifest_verified")),
            "total": int(raw_bs.get("total") or 0),
            "passed": int(raw_bs.get("passed") or 0),
            "pass_rate": raw_bs.get("pass_rate"),
            "avg_score": raw_bs.get("avg_score"),
        }
    elif not manifest_check["verified"]:
        blind_summary = {
            "manifest_verified": False,
            "total": 0,
            "passed": 0,
            "pass_rate": None,
            "avg_score": None,
        }

    candidate_texts: list[str] = []
    if args.prompt_diff_file is not None and args.prompt_diff_file.is_file():
        candidate_texts.append(args.prompt_diff_file.read_text(encoding="utf-8", errors="ignore"))

    spent_before = load_daily_gate_spend_cny(args.spend_log)
    result = evaluate_pareto_gate(
        baseline,
        candidate,
        primary_metric=args.primary_metric,
        tier=args.tier,
        max_cost_cny=args.max_cost_cny,
        daily_max_cost_cny=args.daily_max_cost_cny,
        daily_spent_before_cny=spent_before,
        min_primary_gain=args.min_primary_gain,
        max_secondary_drop=args.max_secondary_drop,
        max_secondary_rel_drop=args.max_secondary_rel_drop,
        max_latency_ratio=args.max_latency_ratio,
        max_cost_ratio=args.max_cost_ratio,
        blind_summary=blind_summary,
        candidate_texts=candidate_texts or None,
        blind_dir=args.blind_dir,
        max_blind_overlap=args.max_blind_overlap,
        require_real_llm=True,
    )
    result["dev_case_count"] = len(load_jsonl_cases(args.dev_dir / "cases.jsonl"))
    result["blind_manifest_verified"] = bool(manifest_check["verified"])
    result["daily_spent_before_cny"] = spent_before
    result["daily_max_cost_cny"] = float(args.daily_max_cost_cny)

    run_cost = float(candidate.get("total_cost_cny") or 0.0)
    if result["verdict"] != "NOT_ELIGIBLE" and run_cost > 0:
        record_gate_spend_cny(run_cost, spend_log_path=args.spend_log, tier=args.tier, verdict=result["verdict"])

    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if result["keep"] else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
