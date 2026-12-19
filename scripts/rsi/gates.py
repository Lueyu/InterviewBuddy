"""Layer 3: Dual-Track Anti-Fake Verification Gates (Track A bugfix vs Track B real-LLM blind holdout)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.rsi.classifiers import case_severity_weight, infer_domain
from scripts.rsi.client import DEFAULT_BLIND_DIR, DEFAULT_DEV_CASES_PATH, REPO_ROOT, redact_obj


def load_rsi_gate_module():
    gate_path = REPO_ROOT / "server" / "acceptance" / "rsi_gate.py"
    spec = importlib.util.spec_from_file_location("interviewbuddy_rsi_gate", gate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load rsi_gate module from {gate_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def verify_blind_holdout_integrity(blind_dir: Path = DEFAULT_BLIND_DIR) -> dict[str, Any]:
    """Verify blind holdout SHA-256 manifest without reading or leaking any holdout case contents."""
    cases_path = blind_dir / "cases.jsonl"
    manifest_path = blind_dir / "manifest.sha256"
    if not cases_path.is_file() or not manifest_path.is_file():
        return {
            "verified": False,
            "manifest_present": manifest_path.is_file(),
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
    actual = hashlib.sha256(cases_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    verified = bool(expected) and (actual == expected)
    return {
        "verified": verified,
        "manifest_present": True,
        "reason": None if verified else "blind_manifest_sha256_mismatch",
        "expected_sha256": expected or None,
        "actual_sha256": actual,
    }


def promote_bad_cases(
    bad_cases: Sequence[Mapping[str, Any]],
    *,
    dev_cases_path: Path = DEFAULT_DEV_CASES_PATH,
    only_case_keys: set[str] | None = None,
    blind_dir: Path | None = None,
    max_blind_overlap: float = 0.35,
) -> dict[str, Any]:
    """Defensively redact, blind-leakage-filter, and deduplicate Bad Cases into `dev/cases.jsonl`."""
    dev_cases_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_blind_dir = blind_dir if blind_dir is not None else (dev_cases_path.parent.parent / "blind")
    blind_gram_sets: list[set[str]] = []
    blind_cases_file = resolved_blind_dir / "cases.jsonl"
    if blind_cases_file.is_file():
        for bl in blind_cases_file.read_text(encoding="utf-8").splitlines():
            bt = bl.strip()
            if not bt:
                continue
            try:
                bc_obj = json.loads(bt)
                b_txt = re.sub(
                    r"\s+",
                    " ",
                    json.dumps(bc_obj.get("input") or bc_obj.get("prompt") or bc_obj.get("question") or bc_obj, ensure_ascii=False).lower(),
                ).strip()
                if len(b_txt) >= 5:
                    blind_gram_sets.append({b_txt[i : i + 5] for i in range(len(b_txt) - 4)})
            except Exception:
                continue

    def _overlaps_blind(record_obj: Mapping[str, Any]) -> bool:
        if not blind_gram_sets:
            return False
        cand_txt = re.sub(
            r"\s+",
            " ",
            f"{record_obj.get('summary') or ''} {json.dumps(record_obj.get('input') or {}, ensure_ascii=False)}".lower(),
        ).strip()
        if len(cand_txt) < 10:
            return False
        c_grams = {cand_txt[i : i + 5] for i in range(len(cand_txt) - 4)}
        for bg in blind_gram_sets:
            inter = len(c_grams & bg)
            if inter > 0 and (inter / min(len(c_grams), len(bg))) > max_blind_overlap:
                return True
        return False

    existing_keys: set[str] = set()
    if dev_cases_path.is_file():
        for line in dev_cases_path.read_text(encoding="utf-8").splitlines():
            text = line.strip()
            if not text:
                continue
            try:
                existing_keys.add(str(json.loads(text).get("case_key") or ""))
            except Exception:
                continue

    added: list[str] = []
    skipped_dup: list[str] = []
    skipped_blind: list[str] = []
    lines_to_append: list[str] = []

    for bc in bad_cases:
        if not isinstance(bc, Mapping):
            continue
        case_key = str(bc.get("case_key") or "").strip()
        if not case_key:
            continue
        if only_case_keys is not None and case_key not in only_case_keys:
            continue
        if case_key in existing_keys:
            skipped_dup.append(case_key)
            continue

        record = redact_obj({
            "case_key": case_key,
            "source": bc.get("source"),
            "target_domain": infer_domain(bc),
            "target_kind": bc.get("target_kind") or bc.get("category") or "study_chat",
            "severity": "high" if case_severity_weight(bc) >= 2.5 else "medium",
            "failure_tags": bc.get("failure_tags") or ([bc["reason_tag"]] if bc.get("reason_tag") else []),
            "summary": bc.get("rationale") or bc.get("note") or bc.get("error_code") or "promoted_prod_bad_case",
            "input": bc.get("snapshot") or bc.get("repro_excerpt") or {"message_id": bc.get("message_id")},
            "promoted_at": datetime.now(timezone.utc).isoformat(),
        })
        if _overlaps_blind(record):
            skipped_blind.append(case_key)
            continue
        lines_to_append.append(json.dumps(record, ensure_ascii=False))
        existing_keys.add(case_key)
        added.append(case_key)

    if lines_to_append:
        with dev_cases_path.open("a", encoding="utf-8", newline="\n") as fh:
            for ln in lines_to_append:
                fh.write(ln + "\n")

    return {
        "added": added,
        "skipped_duplicates": skipped_dup,
        "skipped_blind_overlap": skipped_blind,
        "path": str(dev_cases_path),
    }


def run_shell_check(cmd: str, *, cwd: Path, parse_test_count) -> dict[str, Any]:
    proc = subprocess.run(cmd, shell=True, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace")
    return {
        "executed": True,
        "cmd": cmd,
        "exit_code": int(proc.returncode),
        "tests_run": max(parse_test_count(proc.stdout, proc.stderr), 1 if proc.returncode == 0 and "passed" in proc.stdout.lower() else 0),
        "stdout_tail": (proc.stdout or "")[-600:],
        "stderr_tail": (proc.stderr or "")[-600:],
    }


def detect_git_diff_files(diff_base: str, *, cwd: Path = REPO_ROOT) -> list[str]:
    proc = subprocess.run(
        ["git", "diff", "--name-only", diff_base],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return []
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def run_web_verification_checks(*, repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    npm_bin = "npm.cmd" if os.name == "nt" else "npm"
    web_dir = repo_root / "web"
    tc = subprocess.run([npm_bin, "run", "typecheck"], cwd=str(web_dir), capture_output=True, text=True, encoding="utf-8", errors="replace")
    wt = subprocess.run([npm_bin, "test"], cwd=str(web_dir), capture_output=True, text=True, encoding="utf-8", errors="replace")
    return {
        "typecheck_executed": True,
        "typecheck_exit_code": int(tc.returncode),
        "tests_executed": True,
        "tests_exit_code": int(wt.returncode),
    }


def evaluate_track_a_bugfix_gate(
    *,
    fingerprint: str = "",
    evidence_file: Path | None = None,
    repro_before_exit: int | None = None,
    repro_before_tests: int = 1,
    repro_cmd: str | None = None,
    regression_cmd: str | None = None,
    web_check: bool = False,
    diff_base: str | None = None,
    diff_files: Sequence[str] | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Track A deterministic gate: verified Red->Green + regression + web check -> CI auto-merge eligible."""
    gate_mod = load_rsi_gate_module()
    if evidence_file is not None:
        ev = json.loads(evidence_file.read_text(encoding="utf-8"))
        repro_before = ev.get("repro_before") or {}
        repro_after = ev.get("repro_after") or {}
        regression = ev.get("regression") or {}
        web_checks = ev.get("web_checks")
        resolved_diff_files = list(ev.get("diff_files") or [])
        fp = str(fingerprint or ev.get("fingerprint") or "").strip()
    else:
        fp = str(fingerprint or "").strip()
        repro_before = {"executed": repro_before_exit is not None, "exit_code": repro_before_exit, "tests_run": repro_before_tests}
        repro_after = (
            run_shell_check(repro_cmd, cwd=repo_root, parse_test_count=gate_mod.parse_test_count)
            if repro_cmd
            else {"executed": False, "exit_code": None, "tests_run": 0}
        )
        regression = (
            run_shell_check(regression_cmd, cwd=repo_root, parse_test_count=gate_mod.parse_test_count)
            if regression_cmd
            else {"executed": False, "exit_code": None, "tests_run": 0}
        )
        resolved_diff_files = list(diff_files or [])
        if not resolved_diff_files and diff_base:
            resolved_diff_files = detect_git_diff_files(diff_base, cwd=repo_root)
        web_checks = (
            run_web_verification_checks(repo_root=repo_root)
            if (web_check or any(f.replace("\\", "/").startswith("web/") for f in resolved_diff_files))
            else None
        )

    result = gate_mod.evaluate_bugfix_gate(
        fingerprint=fp,
        repro_before=repro_before,
        repro_after=repro_after,
        regression=regression,
        web_checks=web_checks,
        require_web_checks=bool(web_check),
        diff_files=resolved_diff_files,
    )
    result["track"] = "track_a_bugfix"
    result["auto_merge_eligible"] = bool(result.get("keep"))
    result["requires_human_signoff"] = False
    return result


def run_track_b_ai_quality_gate(gate_args: Sequence[str], *, repo_root: Path = REPO_ROOT) -> int:
    """Track B anti-fake AI quality gate: delegates to real-LLM Dev + SHA-256 Blind Holdout + Pareto gate."""
    gate_script = repo_root / "server" / "acceptance" / "rsi_gate.py"
    proc = subprocess.run([sys.executable, str(gate_script), *gate_args])
    return int(proc.returncode)
