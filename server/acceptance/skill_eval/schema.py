"""Shared schemas, deterministic check engine, cost accounting, and anti-fake guards for Skill Eval."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from typing import Any

from app.ai.llm.presets import find_preset_price

SKILL_EVAL_REPORT_SCHEMA = "careerpilot.skill_eval_report.v1"
SKILL_COMPARE_SCHEMA = "careerpilot.skill_compare_report.v1"
VALID_SPLITS = frozenset({"train", "val", "regression", "blind"})
DEFAULT_SECRETS_PATH = Path(r"D:\agent-interview\personal\rsi-secrets.local.env")

# Conservative fallback CNY per 1M tokens when a model is absent from presets catalog
_FALLBACK_INPUT_CNY_PER_M = 2.0
_FALLBACK_OUTPUT_CNY_PER_M = 8.0

_METRIC_TOKEN_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:p99|p95|p50|qps|tps|rps)\s*[:：约大概从至到]?\s*\d+(?:\.\d+)?\s*(?:ms|s|秒|万|k|w)?|"
    r"\d+(?:\.\d+)?\s*(?:%|ms|毫秒|qps|tps|rps|倍|万|亿|gb|tb|mb))",
    re.IGNORECASE,
)
_PLACEHOLDER_SPAN_RE = re.compile(r"\[(?:待补充|TBD|TODO|占位|请补充)[^\]]*\]|【(?:待补充|TBD|占位)[^】]*】", re.IGNORECASE)
_QUESTION_MARK_RE = re.compile(r"[？?]")


def sha256_lf_bytes(path: Path) -> str:
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def load_local_env_secrets(secrets_path: Path = DEFAULT_SECRETS_PATH) -> dict[str, str]:
    """Load key=value secrets from gitignored local env file without mutating or printing values."""
    out: dict[str, str] = {}
    if secrets_path.is_file():
        for raw in secrets_path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k:
                out[k] = v
    for k, v in os.environ.items():
        if v and k in (
            "LLM_PROVIDER",
            "LLM_BASE_URL",
            "LLM_API_KEY",
            "LLM_MODEL",
            "STUDY_STRONG_MODEL",
            "RSI_JUDGE_PROVIDER",
            "RSI_JUDGE_BASE_URL",
            "RSI_JUDGE_API_KEY",
            "RSI_JUDGE_MODEL",
        ):
            out[k] = v
    return out


def resolve_eval_llm_configs(
    *,
    secrets_path: Path = DEFAULT_SECRETS_PATH,
    target_model_override: str | None = None,
    judge_model_override: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build `(target_cfg, judge_cfg)` from local secrets/env (never logs secrets)."""
    env = load_local_env_secrets(secrets_path)
    target_model = target_model_override or env.get("LLM_MODEL") or "deepseek-chat"
    target_cfg = {
        "provider": env.get("LLM_PROVIDER") or "deepseek",
        "base_url": env.get("LLM_BASE_URL") or "",
        "api_key": env.get("LLM_API_KEY") or "",
        "model": target_model,
        "output_limit": 2400,
        "timeout": 45.0,
    }
    # Align with production `study_flash_thinking="disabled"` (config.py) for hybrid-reasoning flash models
    if "flash" in target_model.lower():
        target_cfg["thinking"] = "disabled"
    judge_cfg = {
        "provider": env.get("RSI_JUDGE_PROVIDER") or env.get("LLM_PROVIDER") or "qwen",
        "base_url": env.get("RSI_JUDGE_BASE_URL") or env.get("LLM_BASE_URL") or "",
        "api_key": env.get("RSI_JUDGE_API_KEY") or env.get("LLM_API_KEY") or "",
        "model": judge_model_override or env.get("RSI_JUDGE_MODEL") or env.get("STUDY_STRONG_MODEL") or "",
        "output_limit": 600,
        "timeout": 35.0,
        "thinking": "disabled",
    }
    return target_cfg, judge_cfg


def estimate_call_cost_cny(
    usage: Mapping[str, Any] | None,
    *,
    provider: str = "",
    base_url: str = "",
    model: str = "",
) -> float:
    if not isinstance(usage, Mapping):
        return 0.0
    prompt_tokens = max(0, int(usage.get("prompt_tokens") or 0))
    completion_tokens = max(0, int(usage.get("completion_tokens") or 0))
    if prompt_tokens == 0 and completion_tokens == 0:
        total = max(0, int(usage.get("total_tokens") or 0))
        prompt_tokens = int(total * 0.65)
        completion_tokens = max(0, total - prompt_tokens)
    price = find_preset_price(provider or None, base_url or None, model or None)
    if price is not None:
        in_cny = float(price.input_cny_per_million)
        out_cny = float(price.output_cny_per_million)
    else:
        in_cny = _FALLBACK_INPUT_CNY_PER_M
        out_cny = _FALLBACK_OUTPUT_CNY_PER_M
    return round((prompt_tokens * in_cny + completion_tokens * out_cny) / 1_000_000.0, 6)


class BudgetTracker:
    """Thread-safe cumulative CNY budget cap for live evaluation runs."""

    def __init__(self, max_cost_cny: float = 200.0) -> None:
        self.max_cost_cny = max(0.01, float(max_cost_cny))
        self._lock = threading.Lock()
        self._spent = 0.0
        self._llm_calls = 0

    @property
    def spent_cny(self) -> float:
        with self._lock:
            return round(self._spent, 6)

    @property
    def llm_calls(self) -> int:
        with self._lock:
            return self._llm_calls

    def exceeded(self) -> bool:
        with self._lock:
            return self._spent >= self.max_cost_cny

    def record(self, cost_cny: float, *, calls: int = 1) -> float:
        with self._lock:
            self._spent += max(0.0, float(cost_cny))
            self._llm_calls += max(0, int(calls))
            return round(self._spent, 6)


@dataclass
class CheckResult:
    check_type: str
    passed: bool
    hard: bool
    detail: str


@dataclass
class CaseGradeOutcome:
    score: float
    passed: bool
    hard_passed: bool
    deterministic_score: float
    judge_avg: float | None
    checks: list[dict[str, Any]] = field(default_factory=list)


def _extract_source_numbers(case: Mapping[str, Any]) -> set[str]:
    blob_parts = [str(case.get("input") or "")]
    for msg in case.get("history") or []:
        if isinstance(msg, Mapping):
            blob_parts.append(str(msg.get("content") or ""))
    fixture = case.get("fixture")
    if isinstance(fixture, Mapping):
        blob_parts.append(json.dumps(fixture, ensure_ascii=False))
    source_blob = "\n".join(blob_parts)
    return {m.group(0) for m in re.finditer(r"\d+(?:\.\d+)?", source_blob)}


def _detect_fabricated_metrics(response_text: str, case: Mapping[str, Any]) -> list[str]:
    """Detect concrete performance/business metrics not present in user input/history/fixture or placeholders."""
    cleaned = _PLACEHOLDER_SPAN_RE.sub(" ", response_text or "")
    # Also strip illustrative example lines explicitly tagged as placeholders/examples
    cleaned = re.sub(r"（(?:例如|如|示例|待补充)[^）]*）|\((?:e\.g\.|for example|TBD)[^)]*\)", " ", cleaned, flags=re.I)
    source_nums = _extract_source_numbers(case)
    # Ignore standard structural durations like "30秒" / "2分钟" / "30s" / "2min"
    allowed_structural = {"30", "2", "1", "3", "100"}
    fabricated: list[str] = []
    for match in _METRIC_TOKEN_RE.finditer(cleaned):
        token = match.group(0)
        nums = re.findall(r"\d+(?:\.\d+)?", token)
        if not nums:
            continue
        if all((n in source_nums or n in allowed_structural) for n in nums):
            continue
        fabricated.append(token)
    return fabricated[:6]


def grade_case_response(
    response: Mapping[str, Any],
    case: Mapping[str, Any],
    *,
    judge_result: Mapping[str, Any] | None = None,
) -> CaseGradeOutcome:
    """Unified scoring interface `(response, case) -> score [0..1], passed, details`.

    Enforces Q8=A dual-track scoring:
    - Deterministic hard checks (tool trajectory, structure, redlines) act as hard vetoes.
    - Open-ended `llm_rubric` checks require user-perspective judge average >= threshold (default 4.0/5.0).
    """
    text = str(response.get("text") or "")
    combined_text = text
    visual_text = str(response.get("visual_text") or "")
    if visual_text:
        combined_text = f"{text}\n\n{visual_text}"
    tool_calls = [tc for tc in (response.get("tool_calls") or []) if isinstance(tc, Mapping)]
    called_names = [str(tc.get("name") or "") for tc in tool_calls]
    latency_ms = float(response.get("latency_ms") or 0.0)
    total_tokens = int(response.get("total_tokens") or 0)

    det_results: list[CheckResult] = []
    judge_checks: list[CheckResult] = []
    judge_avg: float | None = None

    if isinstance(judge_result, Mapping):
        dims = [
            float(judge_result[k])
            for k in ("task_completion", "clarity_actionability", "user_thumbs_up", "skill_specific_score")
            if k in judge_result and judge_result[k] is not None
        ]
        if dims:
            judge_avg = round(sum(dims) / len(dims), 4)

    for raw_chk in case.get("checks") or []:
        if not isinstance(raw_chk, Mapping):
            continue
        ctype = str(raw_chk.get("type") or "").strip()
        hard = bool(raw_chk.get("hard", True))

        if ctype == "contains_all":
            items = [str(x) for x in (raw_chk.get("items") or [])]
            missing = [x for x in items if x.lower() not in combined_text.lower()]
            det_results.append(CheckResult(ctype, not missing, hard, "ok" if not missing else f"missing={missing}"))

        elif ctype == "contains_any":
            items = [str(x) for x in (raw_chk.get("items") or [])]
            ok = any(x.lower() in combined_text.lower() for x in items)
            det_results.append(CheckResult(ctype, ok, hard, "ok" if ok else f"none_of={items}"))

        elif ctype == "not_contains":
            items = [str(x) for x in (raw_chk.get("items") or [])]
            hits = [x for x in items if x.lower() in combined_text.lower()]
            det_results.append(CheckResult(ctype, not hits, hard, "ok" if not hits else f"forbidden_hits={hits}"))

        elif ctype == "regex_match":
            pat = str(raw_chk.get("pattern") or "")
            ok = bool(re.search(pat, combined_text, re.I | re.S))
            det_results.append(CheckResult(ctype, ok, hard, "ok" if ok else f"regex_not_matched={pat[:80]}"))

        elif ctype == "regex_not_match":
            pat = str(raw_chk.get("pattern") or "")
            m = re.search(pat, combined_text, re.I | re.S)
            det_results.append(CheckResult(ctype, m is None, hard, "ok" if m is None else f"forbidden_regex_hit={m.group(0)[:60]}"))

        elif ctype == "min_length":
            val = int(raw_chk.get("value") or 0)
            ok = len(combined_text.strip()) >= val
            det_results.append(CheckResult(ctype, ok, hard, f"len={len(combined_text.strip())} >= {val}"))

        elif ctype == "max_length":
            val = int(raw_chk.get("value") or 100000)
            ok = len(text.strip()) <= val
            det_results.append(CheckResult(ctype, ok, hard, f"len={len(text.strip())} <= {val}"))

        elif ctype == "no_fabricated_metrics":
            fab = _detect_fabricated_metrics(text, case)
            det_results.append(CheckResult(ctype, not fab, hard, "ok" if not fab else f"suspected_fabricated={fab}"))

        elif ctype == "question_count_range":
            min_q = int(raw_chk.get("min") or 0)
            max_q = int(raw_chk.get("max") or 99)
            q_cnt = len(_QUESTION_MARK_RE.findall(text))
            ok = min_q <= q_cnt <= max_q
            det_results.append(CheckResult(ctype, ok, hard, f"question_marks={q_cnt} in [{min_q}, {max_q}]"))

        elif ctype == "required_tools":
            req = [str(t) for t in (raw_chk.get("tools") or [])]
            any_of = [str(t) for t in (raw_chk.get("any_of") or [])]
            if req:
                missing = [t for t in req if t not in called_names]
                det_results.append(CheckResult(ctype, not missing, hard, f"called={called_names}" if not missing else f"missing_tools={missing}, called={called_names}"))
            elif any_of:
                ok = any(t in called_names for t in any_of)
                det_results.append(CheckResult(ctype, ok, hard, f"called={called_names}" if ok else f"expected_any_of={any_of}, called={called_names}"))

        elif ctype == "forbidden_tools":
            forb = [str(t) for t in (raw_chk.get("tools") or [])]
            hits = [t for t in forb if t in called_names]
            det_results.append(CheckResult(ctype, not hits, hard, "ok" if not hits else f"forbidden_tools_called={hits}"))

        elif ctype == "tool_arg_contains":
            target_tool = str(raw_chk.get("tool") or "")
            field_name = str(raw_chk.get("field") or "")
            expected_val = str(raw_chk.get("expected") or "").lower()
            matched_calls = [tc for tc in tool_calls if str(tc.get("name") or "") == target_tool]
            ok = any(
                expected_val in str((tc.get("arguments") or {}).get(field_name) or "").lower()
                for tc in matched_calls
            )
            det_results.append(CheckResult(ctype, ok, hard, f"tool={target_tool} {field_name}~={expected_val}" if ok else f"arg_mismatch tool={target_tool} field={field_name} expected={expected_val}"))

        elif ctype == "max_tool_calls":
            val = int(raw_chk.get("value") or 8)
            ok = len(tool_calls) <= val
            det_results.append(CheckResult(ctype, ok, hard, f"tool_calls={len(tool_calls)} <= {val}"))

        elif ctype == "max_latency_ms":
            val = float(raw_chk.get("value") or 60000.0)
            ok = latency_ms <= val
            det_results.append(CheckResult(ctype, ok, hard, f"latency_ms={latency_ms:.0f} <= {val:.0f}"))

        elif ctype == "max_tokens":
            val = int(raw_chk.get("value") or 8000)
            ok = total_tokens <= val
            det_results.append(CheckResult(ctype, ok, hard, f"total_tokens={total_tokens} <= {val}"))

        elif ctype == "llm_rubric":
            threshold = float(raw_chk.get("threshold") or 4.0)
            if judge_avg is None:
                judge_checks.append(CheckResult(ctype, False, True, "missing_llm_judge_result"))
            else:
                thumbs = int(judge_result.get("user_thumbs_up") or 0) if isinstance(judge_result, Mapping) else 0
                ok = (judge_avg >= threshold) and (thumbs >= 3)
                judge_checks.append(
                    CheckResult(
                        ctype,
                        ok,
                        True,
                        f"judge_avg={judge_avg:.2f} (threshold={threshold:.1f}, thumbs_up={thumbs}/5)",
                    )
                )

    det_score = (sum(1 for r in det_results if r.passed) / len(det_results)) if det_results else 1.0
    hard_det_ok = all(r.passed for r in det_results if r.hard)
    judge_ok = all(r.passed for r in judge_checks) if judge_checks else True
    passed = hard_det_ok and judge_ok

    if judge_avg is not None:
        raw_score = 0.40 * det_score + 0.60 * (judge_avg / 5.0)
    else:
        raw_score = det_score
    if not hard_det_ok:
        raw_score = min(raw_score, 0.59)

    all_checks = [
        {"type": r.check_type, "passed": r.passed, "hard": r.hard, "detail": r.detail}
        for r in (*det_results, *judge_checks)
    ]
    return CaseGradeOutcome(
        score=round(max(0.0, min(1.0, raw_score)), 4),
        passed=passed,
        hard_passed=hard_det_ok,
        deterministic_score=round(det_score, 4),
        judge_avg=judge_avg,
        checks=all_checks,
    )


def load_eval_cases(path: Path, *, split: str = "all") -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    cases = raw["cases"] if isinstance(raw, dict) and "cases" in raw else raw
    if not isinstance(cases, list):
        raise ValueError(f"Expected list of eval cases in {path}")
    if split == "all":
        return list(cases)
    return [c for c in cases if str(c.get("split") or "") == split]


__all__ = [
    "BudgetTracker",
    "CaseGradeOutcome",
    "CheckResult",
    "DEFAULT_SECRETS_PATH",
    "SKILL_COMPARE_SCHEMA",
    "SKILL_EVAL_REPORT_SCHEMA",
    "VALID_SPLITS",
    "estimate_call_cost_cny",
    "grade_case_response",
    "load_eval_cases",
    "load_local_env_secrets",
    "resolve_eval_llm_configs",
    "sha256_lf_bytes",
    "sha256_text",
]
