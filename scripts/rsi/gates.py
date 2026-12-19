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

_WS_RE = re.compile(r"\s+")


def load_rsi_gate_module():
    gate_path = REPO_ROOT / "server" / "acceptance" / "rsi_gate.py"
    spec = importlib.util.spec_from_file_location("interviewbuddy_rsi_gate", gate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load rsi_gate module from {gate_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def verify_blind_holdout_integrity(blind_dir: Path = DEFAULT_BLIND_DIR) -> dict[str, Any]:
    """Verify blind holdout SHA-256 manifest strictly on raw bytes without reading/exposing case text."""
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
            "expected_sha256": None,
            "actual_sha256": None,
        }

    if not cases_exists and not manifest_exists:
        return {
            "verified": False,
            "status": "MISSING_ON_RUNTIME",
            "manifest_present": False,
            "reason": "blind_manifest_or_cases_missing",
            "expected_sha256": None,
            "actual_sha256": None,
        }
    if not cases_exists or not manifest_exists:
        return {
            "verified": False,
            "status": "HASH_MISMATCH",
            "manifest_present": manifest_exists,
            "reason": "blind_manifest_or_cases_missing",
            "expected_sha256": None,
            "actual_sha256": None,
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
            "expected_sha256": None,
            "actual_sha256": None,
        }

    verified = bool(expected) and (actual == expected)
    return {
        "verified": verified,
        "status": "VERIFIED" if verified else "HASH_MISMATCH",
        "manifest_present": True,
        "reason": None if verified else "blind_manifest_sha256_mismatch",
        "expected_sha256": expected or None,
        "actual_sha256": actual,
    }


def _collect_nested_strings(val: Any, out: list[str], *, depth: int = 6) -> None:
    if depth <= 0 or val is None:
        return
    if isinstance(val, str):
        if val.strip():
            out.append(val.strip())
        return
    if isinstance(val, Mapping):
        for v in val.values():
            _collect_nested_strings(v, out, depth=depth - 1)
    elif isinstance(val, (list, tuple)):
        for item in val:
            _collect_nested_strings(item, out, depth=depth - 1)


def _extract_case_text(case: Mapping[str, Any]) -> str:
    """Recursively extract candidate/blind text aligned with `rsi_gate.py` (blocks nested dict/list bypass)."""
    parts: list[str] = []
    for k in ("prompt", "question", "user_query", "query", "summary", "expected", "secret_prompt"):
        v = case.get(k)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    inp = case.get("input")
    if inp is not None:
        _collect_nested_strings(inp, parts, depth=6)
    return " ".join(parts)


def _char_ngrams(text: str, n: int = 5) -> set[str]:
    norm = _WS_RE.sub(" ", str(text or "").strip().lower())
    if len(norm) < n:
        return {norm} if len(norm) >= 3 else set()
    return {norm[i : i + n] for i in range(len(norm) - n + 1)}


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
    if blind_dir is not None:
        resolved_blind_dir = blind_dir
    else:
        sibling_blind = dev_cases_path.parent.parent / "blind"
        resolved_blind_dir = sibling_blind if (sibling_blind / "cases.jsonl").is_file() else DEFAULT_BLIND_DIR

    blind_gram_sets: list[set[str]] = []
    blind_cases_file = resolved_blind_dir / "cases.jsonl"
    if blind_cases_file.is_file():
        for bl in blind_cases_file.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            bt = bl.strip()
            if not bt:
                continue
            try:
                bc_obj = json.loads(bt)
                if not isinstance(bc_obj, Mapping):
                    continue
                b_txt = _extract_case_text(bc_obj) or json.dumps(bc_obj, ensure_ascii=False)
                grams = _char_ngrams(b_txt, 5)
                if grams:
                    blind_gram_sets.append(grams)
            except Exception:
                continue

    def _overlaps_blind(record_obj: Mapping[str, Any]) -> bool:
        if not blind_gram_sets:
            return False
        cand_txt = _extract_case_text(record_obj)
        if not cand_txt:
            cand_txt = f"{record_obj.get('summary') or ''} {json.dumps(record_obj.get('input') or {}, ensure_ascii=False)}"
        norm = _WS_RE.sub(" ", cand_txt.strip().lower())
        if len(norm) < 5:
            return False
        c_grams = _char_ngrams(norm, 5)
        if not c_grams:
            return False
        for bg in blind_gram_sets:
            inter = len(c_grams & bg)
            if inter > 0 and (inter / min(len(c_grams), len(bg))) > max_blind_overlap:
                return True
        return False

    existing_keys: set[str] = set()
    if dev_cases_path.is_file():
        for line in dev_cases_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            text = line.strip()
            if not text:
                continue
            try:
                obj = json.loads(text)
                if isinstance(obj, dict):
                    existing_keys.add(str(obj.get("case_key") or ""))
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


def run_shell_check(cmd: str, *, cwd: Path, parse_test_count, timeout: int = 300) -> dict[str, Any]:
    proc = subprocess.run(
        cmd, shell=True, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
    )
    return {
        "executed": True,
        "cmd": cmd,
        "exit_code": int(proc.returncode),
        "tests_run": max(parse_test_count(proc.stdout, proc.stderr), 1 if proc.returncode == 0 and "passed" in proc.stdout.lower() else 0),
        "stdout_tail": (proc.stdout or "")[-600:],
        "stderr_tail": (proc.stderr or "")[-600:],
    }


def detect_git_diff_files(diff_base: str, *, cwd: Path = REPO_ROOT, timeout: int = 30) -> list[str]:
    proc = subprocess.run(
        ["git", "diff", "--name-only", diff_base],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        return []
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def run_web_verification_checks(*, repo_root: Path = REPO_ROOT, timeout: int = 300) -> dict[str, Any]:
    npm_bin = "npm.cmd" if os.name == "nt" else "npm"
    web_dir = repo_root / "web"
    tc = subprocess.run([npm_bin, "run", "typecheck"], cwd=str(web_dir), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    wt = subprocess.run([npm_bin, "test"], cwd=str(web_dir), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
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
        ev = json.loads(evidence_file.read_text(encoding="utf-8-sig", errors="replace"))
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


_TOP_LEVEL_VALUE_FLAGS = frozenset({"--base-url", "--token-env", "--workspace", "--runs-dir", "--ledger"})


def extract_gate_passthrough(argv: Sequence[str]) -> tuple[list[str], list[str]] | None:
    """Split `<global-flags> gate [--] <rsi_gate.py args...>` without argparse REMAINDER errors on Python 3.12."""
    raw = list(argv)
    i, n = 0, len(raw)
    while i < n:
        tok = raw[i]
        if tok in _TOP_LEVEL_VALUE_FLAGS:
            i += 2
        elif any(tok.startswith(f"{flag}=") for flag in _TOP_LEVEL_VALUE_FLAGS):
            i += 1
        elif tok.startswith("-"):
            return None
        elif tok == "gate":
            tail = raw[i + 1 :]
            return raw[: i + 1], (tail[1:] if tail and tail[0] == "--" else tail)
        else:
            return None
    return None


def run_track_b_ai_quality_gate(gate_args: Sequence[str], *, repo_root: Path = REPO_ROOT, timeout: int = 900) -> int:
    """Track B anti-fake AI quality gate: delegates to real-LLM Dev + SHA-256 Blind Holdout + Pareto gate."""
    args = list(gate_args or ())
    if args and args[0] == "--":
        args = args[1:]
    gate_script = repo_root / "server" / "acceptance" / "rsi_gate.py"
    proc = subprocess.run([sys.executable, str(gate_script), *args], timeout=timeout)
    return int(proc.returncode)
