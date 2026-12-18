"""Local Zero-Secret Antigravity RSI CLI (`scripts/rsi/rsi_cli.py`, M4).

Bridges remote ECS (or local personal) Owner-Token redacted APIs with the local Antigravity
RSI loop, Git Experiment Ledger (`docs/rsi/ledger.jsonl`), and offline dev regression set.

Security guarantees:
- Never hardcodes or persists tokens/secrets to disk or stdout.
- Reads Owner Token exclusively from environment variable (`INTERVIEWBUDDY_OWNER_TOKEN` / legacy `CAREERPILOT_OWNER_TOKEN`).
- Defensively redacts sensitive patterns before writing any pulled Bad Case to git-tracked dev fixtures.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener, urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LEDGER_PATH = REPO_ROOT / "docs" / "rsi" / "ledger.jsonl"
DEFAULT_DEV_CASES_PATH = REPO_ROOT / "server" / "acceptance" / "rsi_regression" / "dev" / "cases.jsonl"
DEFAULT_RUNS_DIR = REPO_ROOT / ".agent-runs" / "rsi"


def _resolve_main_repo_root(repo_root: Path = REPO_ROOT) -> Path:
    """Resolve main checkout root even when invoked from inside a git worktree."""
    dot_git = repo_root / ".git"
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                gitdir = Path(text.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (repo_root / gitdir).resolve()
                # <main>/.git/worktrees/<name> -> parents[2] is <main>
                if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
                    return gitdir.parent.parent.parent
        except Exception:
            pass
    return repo_root


def _default_personal_path(filename: str) -> Path:
    local = REPO_ROOT / "personal" / filename
    if local.is_file():
        return local
    main_root = _resolve_main_repo_root(REPO_ROOT)
    candidate = main_root / "personal" / filename
    if candidate.is_file():
        return candidate
    return local


DEFAULT_ECS_CONFIG_PATH = _default_personal_path("ecs-cloud.local.json")
DEFAULT_SECRETS_ENV_PATH = _default_personal_path("rsi-secrets.local.env")


def load_local_secrets_env(secrets_path: Path | None = None) -> int:
    """Load gitignored local RSI secrets into os.environ (never overwrites existing vars, never prints values)."""
    target = secrets_path or _default_personal_path("rsi-secrets.local.env")
    if not target.is_file():
        return 0
    loaded = 0
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        k = key.strip()
        v = val.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v
            loaded += 1
    return loaded

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[a-z0-9._\-]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[a-zA-Z0-9_\-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?[^\s'\",;]{8,}['\"]?"), r"\1=[REDACTED]"),
    (re.compile(r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
)

_SENSITIVE_KEYS = frozenset({"api_key", "apikey", "token", "authorization", "password", "secret", "cookie"})


def redact_text(value: str, *, max_len: int = 1200) -> str:
    out = value
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    if len(out) > max_len:
        out = out[:max_len] + "...[TRUNCATED]"
    return out


def redact_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k).lower() in _SENSITIVE_KEYS:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = redact_obj(v)
        return cleaned
    return obj


def _resolve_owner_token(token_env: str = "INTERVIEWBUDDY_OWNER_TOKEN") -> str | None:
    for key in (token_env, "INTERVIEWBUDDY_OWNER_TOKEN", "CAREERPILOT_OWNER_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    return None


def discover_base_url(
    explicit_base_url: str | None = None,
    *,
    ecs_config_path: Path = DEFAULT_ECS_CONFIG_PATH,
) -> str:
    """Resolve target base URL: CLI arg > INTERVIEWBUDDY_RSI_BASE_URL > ecs-cloud.local.json > localhost."""
    if explicit_base_url:
        return explicit_base_url.rstrip("/")
    env_url = (os.environ.get("INTERVIEWBUDDY_RSI_BASE_URL") or os.environ.get("CAREERPILOT_RSI_BASE_URL") or "").strip()
    if env_url:
        return env_url.rstrip("/")
    if ecs_config_path.is_file():
        try:
            cfg = json.loads(ecs_config_path.read_text(encoding="utf-8"))
            # Unfiled ICP domains in Mainland China are blocked at SNI; prefer direct HTTPS publicIp:port.
            icp_filed = cfg.get("icpFiled")
            public_ip = str(cfg.get("publicIp") or "").strip()
            port = cfg.get("port")
            if icp_filed is False and public_ip:
                port_suffix = f":{int(port)}" if port else ""
                return f"https://{public_ip}{port_suffix}".rstrip("/")
            for key in ("base_url", "api_base_url", "url", "domain", "host"):
                val = str(cfg.get(key) or "").strip()
                if val:
                    if not val.startswith(("http://", "https://")):
                        val = f"https://{val}"
                    return val.rstrip("/")
        except Exception:
            pass
    return "http://127.0.0.1:8000"


def _is_raw_ip_host(host: str | None) -> bool:
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _should_use_insecure_ip_tls(url: str, *, ecs_config_path: Path = DEFAULT_ECS_CONFIG_PATH) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not _is_raw_ip_host(parsed.hostname):
        return False
    insecure = (os.environ.get("INTERVIEWBUDDY_RSI_INSECURE_IP") or os.environ.get("CAREERPILOT_RSI_INSECURE_IP") or "").strip().lower()
    if insecure in {"1", "true", "yes"}:
        return True
    if ecs_config_path.is_file():
        try:
            cfg = json.loads(ecs_config_path.read_text(encoding="utf-8"))
            if cfg.get("icpFiled") is False and str(cfg.get("publicIp") or "").strip() == parsed.hostname:
                return True
        except Exception:
            pass
    return False


def _http_json(
    method: str,
    url: str,
    *,
    token: str | None,
    workspace: str | None = None,
    body: Mapping[str, Any] | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Api-Token"] = token
        headers["Authorization"] = f"Bearer {token}"
    if workspace:
        headers["X-Workspace"] = workspace
    data: bytes | None = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=data, headers=headers, method=method.upper())
    parsed = urlparse(url)
    bypass_proxy = parsed.hostname in {"127.0.0.1", "localhost", "::1"} or _is_raw_ip_host(parsed.hostname)
    insecure_ip = _should_use_insecure_ip_tls(url)
    try:
        if bypass_proxy or insecure_ip:
            handlers: list[Any] = []
            if bypass_proxy:
                handlers.append(ProxyHandler({}))
            if insecure_ip:
                handlers.append(HTTPSHandler(context=ssl._create_unverified_context()))
            opener = build_opener(*handlers)
            resp_ctx = opener.open(req, timeout=timeout)
        else:
            resp_ctx = urlopen(req, timeout=timeout)
        with resp_ctx as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {exc.code} {method} {url}: {err_text}") from exc
    except URLError as exc:
        raise RuntimeError(f"Network error {method} {url}: {exc.reason}") from exc


def load_ledger(ledger_path: Path = DEFAULT_LEDGER_PATH) -> list[dict[str, Any]]:
    if not ledger_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        entries.append(json.loads(text))
    return entries


def compute_cooldown_domains(entries: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Return `{domain: reason}` for any domain locked in COOLDOWN.

    Rule (Q12):
    - Last recorded run in domain ended in `ROLLED_BACK` -> COOLDOWN
    - Last 2 consecutive runs in domain ended in `DISCARDED` (or `DISCARD`) -> COOLDOWN
    """
    by_domain: dict[str, list[str]] = defaultdict(list)
    for row in entries:
        dom = str(row.get("target_domain") or "").strip().lower()
        verdict = str(row.get("verdict") or "").strip().upper()
        if dom and verdict:
            by_domain[dom].append(verdict)

    cooled: dict[str, str] = {}
    for dom, verdicts in by_domain.items():
        if not verdicts:
            continue
        if verdicts[-1] == "ROLLED_BACK":
            cooled[dom] = "last_run_rolled_back"
        elif len(verdicts) >= 2 and all(v in {"DISCARD", "DISCARDED"} for v in verdicts[-2:]):
            cooled[dom] = "two_consecutive_discards"
    return cooled


_USER_CONFIG_ERROR_CODES = frozenset({
    "LLM_AUTH_INVALID",
    "LLM_NOT_CONFIGURED",
    "AUTH_BLOCKED",
    "PROJECT_ANALYSIS_AUTH_BLOCKED",
    "BUDGET_EXHAUSTED",
    "DAILY_BUDGET_EXHAUSTED",
    "PROJECT_ANALYSIS_BUDGET_EXHAUSTED",
    "PROJECT_ANALYSIS_DAILY_BUDGET_EXHAUSTED",
    "PODCAST_BUDGET_EXHAUSTED",
    "INSUFFICIENT_QUOTA",
    "UNAUTHORIZED",
    "FORBIDDEN",
    "API_KEY_INVALID",
    "DEV_TOKEN_REVOKED",
    "DEV_TOKEN_EXPIRED",
    "DEV_TOKEN_UNBOUND",
    "DEVELOPER_TIER_REQUIRED",
    "WORKSPACE_READ_ONLY",
    "DEVICE_OFFLINE",
    "DEVICE_REQUIRED",
    "DAEMON_UPGRADE_REQUIRED",
    "CLOUD_BYOK_STORAGE_DISABLED",
    "SINGLE_WORKSPACE_ONLY",
})

_EXTERNAL_NOISE_ERROR_CODES = frozenset({
    "RATE_LIMITED",
    "LLM_RATE_LIMIT",
    "UPSTREAM_429",
    "HTTP_429",
    "LLM_TIMEOUT",
    "UPSTREAM_TIMEOUT",
    "UPSTREAM_5XX",
    "UPSTREAM_UNAVAILABLE",
    "PROJECT_ANALYSIS_RATE_LIMITED",
    "PROJECT_ANALYSIS_PROVIDER_5XX",
    "PROJECT_ANALYSIS_OUTCOME_UNKNOWN",
    "PROJECT_ANALYSIS_WORKER_LOST",
    "NETWORK_ERROR",
    "NETWORK_OFFLINE",
    "TASK_INTERRUPTED_BY_RESTART",
    "EDGE_RPC_TIMEOUT",
})

_REAL_BUG_INTERNAL_CODES = frozenset({
    "INTERNAL_ERROR",
    "DATABASE_ERROR",
    "FRONTEND_RUNTIME_ERROR",
    "FRONTEND_UNHANDLED_REJECTION",
    "PODCAST_SCRIPT_FAILED",
    "PODCAST_AUDIO_FAILED",
    "EXAM_SCORING_FAILED",
    "EXAM_GENERATION_FAILED",
    "PROJECT_ANALYSIS_FAILED",
    "PROJECT_ANALYSIS_CONFIG_CHANGED",
    "PROJECT_ANALYSIS_VALIDATION_FAILED",
    "PROJECT_ANALYSIS_INTERNAL_ERROR",
    "EDGE_LLM_ERROR",
    "EDGE_RPC_ERROR",
    "VOICE_REPORT_INVALID_OUTPUT",
})

_SEVERITY_WEIGHT = {"critical": 4.0, "error": 3.0, "warning": 1.5, "info": 1.0}


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def _synthesize_error_clusters_from_bad_cases(
    bad_cases: Sequence[Mapping[str, Any]],
    *,
    current_release_sha: str | None = None,
) -> list[dict[str, Any]]:
    """Fallback cluster builder for older pull bundles without `error_clusters`."""
    clusters: dict[str, dict[str, Any]] = {}
    for bc in bad_cases:
        if not isinstance(bc, Mapping) or bc.get("source") != "system_diagnostic":
            continue
        if str(bc.get("outcome") or "") != "failed":
            continue
        cat = str(bc.get("category") or "api_error")
        if cat in {"online_eval", "rag_miss", "routing_low_conf"}:
            continue
        code = str(bc.get("error_code") or f"{cat.upper()}_FAILED")
        summ = bc.get("summary") if isinstance(bc.get("summary"), Mapping) else {}
        repro = bc.get("repro_excerpt") if isinstance(bc.get("repro_excerpt"), Mapping) else {}
        path = str(summ.get("request_path") or "")
        status = summ.get("http_status")
        sha = str(bc.get("release_sha") or "") or None
        fp = str(bc.get("fingerprint") or summ.get("fingerprint") or "").strip()
        if not fp:
            raw = f"{cat}|{code}|{status or ''}|{path}|{sha or ''}"
            fp = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]
        entry = clusters.get(fp)
        if entry is None:
            entry = {
                "fingerprint": fp,
                "category": cat,
                "error_code": code,
                "severity": str(bc.get("severity") or "error"),
                "http_status": status,
                "request_path": path or None,
                "http_method": summ.get("http_method"),
                "client_page": summ.get("client_page"),
                "stage": summ.get("stage") or summ.get("error_category"),
                "occurrence_count": 0,
                "affected_workspace_count": 0,
                "first_seen_at": bc.get("created_at"),
                "last_seen_at": bc.get("created_at"),
                "release_shas": [],
                "seen_on_current_release": True,
                "user_actions": {},
                "sample_message": summ.get("message"),
                "sample_error": repro.get("error") or repro.get("client_error"),
                "sample_correlation_ids": [],
                "sample_task_ids": [],
                "sample_diagnostic_ids": [],
            }
            clusters[fp] = entry
        entry["occurrence_count"] += max(1, int(bc.get("occurrence_count") or summ.get("occurrence_count") or 1))
        entry["affected_workspace_count"] = max(
            int(entry["affected_workspace_count"]),
            int(bc.get("affected_workspace_count") or summ.get("affected_workspace_count") or 1),
        )
        if sha and sha not in entry["release_shas"]:
            entry["release_shas"].append(sha)
        created_at = bc.get("created_at")
        if isinstance(created_at, str) and created_at:
            if not entry["first_seen_at"] or created_at < str(entry["first_seen_at"]):
                entry["first_seen_at"] = created_at
            if not entry["last_seen_at"] or created_at > str(entry["last_seen_at"]):
                entry["last_seen_at"] = created_at
        if bc.get("diagnostic_id") is not None:
            entry["sample_diagnostic_ids"].append(bc["diagnostic_id"])
    for entry in clusters.values():
        shas = entry["release_shas"]
        entry["seen_on_current_release"] = True if (not current_release_sha or not shas) else (current_release_sha in shas)
    return list(clusters.values())


def classify_error_cluster(
    cluster: Mapping[str, Any],
    *,
    current_release_sha: str | None = None,
) -> dict[str, Any]:
    """Deterministically separate genuine code bugs from external/user-config/stale noise."""
    cat = str(cluster.get("category") or "").strip().lower()
    code = str(cluster.get("error_code") or "").strip().upper()
    severity = str(cluster.get("severity") or "error").strip().lower()
    status_raw = cluster.get("http_status")
    http_status = int(status_raw) if isinstance(status_raw, int) and not isinstance(status_raw, bool) else None
    occ = max(1, int(cluster.get("occurrence_count") or 1))
    ws_cnt = max(0, int(cluster.get("affected_workspace_count") or 0))
    msg = str(cluster.get("sample_message") or "")
    shas = [str(s) for s in (cluster.get("release_shas") or []) if s]
    seen_current = cluster.get("seen_on_current_release")
    if seen_current is None:
        seen_current = True if (not current_release_sha or not shas) else (current_release_sha in shas)

    # 1. Stale release check
    if not seen_current and current_release_sha and shas:
        return {
            "verdict_class": "STALE_RELEASE",
            "is_real_bug": False,
            "reason": f"Only observed on older release(s) {shas[:3]}, not on current `{current_release_sha}`.",
        }

    # 2. Clear user config / auth / quota / permission errors
    if code in _USER_CONFIG_ERROR_CODES or http_status in {401, 403}:
        return {
            "verdict_class": "LIKELY_NOISE_USER_CONFIG",
            "is_real_bug": False,
            "reason": f"User configuration, credential, permission, or budget limit (`{code or http_status}`).",
        }

    # 3. External transient / rate-limit / restart noise (with escalation for systemic crashes)
    if code in _EXTERNAL_NOISE_ERROR_CODES or http_status in {429, 502, 503, 504}:
        if code == "TASK_INTERRUPTED_BY_RESTART" and (occ >= 5 or ws_cnt >= 3):
            return {
                "verdict_class": "NEEDS_INVESTIGATION",
                "is_real_bug": False,
                "reason": f"Frequent restart interruptions ({occ}x across {ws_cnt} workspaces) may indicate crash/OOM loop.",
            }
        if occ >= 10 and ws_cnt >= 3:
            return {
                "verdict_class": "NEEDS_INVESTIGATION",
                "is_real_bug": False,
                "reason": f"Widespread upstream/transient failures ({occ}x across {ws_cnt} workspaces) warrant circuit-breaker/timeout audit.",
            }
        return {
            "verdict_class": "LIKELY_NOISE_EXTERNAL",
            "is_real_bug": False,
            "reason": f"External upstream transient/rate-limit/network condition (`{code or http_status}`).",
        }

    # 4. Strong real engineering bug indicators
    is_5xx = (http_status is not None and http_status >= 500) or code.startswith("HTTP_5")
    is_runtime_crash = any(
        tok in msg for tok in ("TypeError", "ReferenceError", "Cannot read properties", "Traceback", "AttributeError", "KeyError")
    )
    if (
        is_5xx
        or code in _REAL_BUG_INTERNAL_CODES
        or code.startswith("FRONTEND_")
        or "INTERNAL" in code
        or "CRASH" in code
        or is_runtime_crash
    ):
        return {
            "verdict_class": "REAL_BUG_CANDIDATE",
            "is_real_bug": True,
            "reason": f"Deterministic server/frontend/worker failure (`{code}`, status={http_status}, severity={severity}).",
        }

    # 5. Repeated 4xx contract mismatch (cross-user OR >=3 occurrences in single-workspace mode)
    if http_status in {400, 404, 409, 422} and (ws_cnt >= 2 or occ >= 3):
        return {
            "verdict_class": "REAL_BUG_CANDIDATE",
            "is_real_bug": True,
            "reason": f"HTTP {http_status} (`{code}`) reproduced {occ}x (workspaces={ws_cnt}) — likely API/UI contract bug.",
        }

    # 6. Unknown error-severity failure in backend worker or client
    if severity in {"error", "critical"} and cat in {
        "api_error",
        "client_error",
        "project_analysis",
        "podcast",
        "exam_generation",
        "exam_scoring",
        "study_chat",
        "voice_mock",
        "edge_daemon",
    }:
        return {
            "verdict_class": "REAL_BUG_CANDIDATE",
            "is_real_bug": True,
            "reason": f"Unclassified `{severity}` failure in `{cat}` (`{code}`, {occ}x).",
        }

    # 7. High-frequency single-workspace 4xx/warning -> needs investigation; rare single-user 4xx -> user noise
    if occ >= 5:
        return {
            "verdict_class": "NEEDS_INVESTIGATION",
            "is_real_bug": False,
            "reason": f"Repeated warning/4xx (`{code}`, {occ}x in {ws_cnt} workspace) — inspect before auto-patching.",
        }
    return {
        "verdict_class": "LIKELY_NOISE_USER_CONFIG",
        "is_real_bug": False,
        "reason": f"Low-volume single-workspace 4xx/warning (`{code}`, {occ}x).",
    }


def compute_fingerprint_ledger_state(entries: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Track cooldown & prior KEEP history per error fingerprint in `docs/rsi/ledger.jsonl`."""
    by_fp: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in entries:
        fp = str(
            row.get("error_fingerprint")
            or ((row.get("metrics") or {}).get("error_fingerprint") if isinstance(row.get("metrics"), Mapping) else "")
            or ""
        ).strip()
        if fp:
            by_fp[fp].append(row)

    states: dict[str, dict[str, Any]] = {}
    for fp, rows in by_fp.items():
        verdicts = [str(r.get("verdict") or "").strip().upper() for r in rows if r.get("verdict")]
        cooldown_reason: str | None = None
        if verdicts:
            if verdicts[-1] == "ROLLED_BACK":
                cooldown_reason = "last_run_rolled_back"
            elif len(verdicts) >= 2 and all(v in {"DISCARD", "DISCARDED"} for v in verdicts[-2:]):
                cooldown_reason = "two_consecutive_discards"
        keep_rows = [r for r in rows if str(r.get("verdict") or "").strip().upper() == "KEEP"]
        last_keep = keep_rows[-1] if keep_rows else None
        states[fp] = {
            "attempts": len(rows),
            "last_verdict": verdicts[-1] if verdicts else None,
            "in_cooldown": cooldown_reason is not None,
            "cooldown_reason": cooldown_reason,
            "last_keep_ts": last_keep.get("ts") if last_keep else None,
            "last_keep_run_id": last_keep.get("run_id") if last_keep else None,
            "last_keep_release_sha": last_keep.get("release_sha") if last_keep else None,
        }
    return states


def _error_cluster_priority(cluster: Mapping[str, Any], *, now_utc: datetime) -> float:
    sev = _SEVERITY_WEIGHT.get(str(cluster.get("severity") or "error").lower(), 2.0)
    occ = max(1, int(cluster.get("occurrence_count") or 1))
    ws_cnt = max(1, int(cluster.get("affected_workspace_count") or 0))
    freq_factor = 1.0 + math.log2(occ)
    breadth_factor = 1.0 + 1.5 * ws_cnt
    last_dt = _parse_iso_dt(cluster.get("last_seen_at"))
    recency_boost = 1.35 if (last_dt is not None and (now_utc - last_dt) <= timedelta(hours=24)) else 1.0
    actions = cluster.get("user_actions") if isinstance(cluster.get("user_actions"), Mapping) else {}
    pain_hits = int(actions.get("retried") or 0) + int(actions.get("cleared") or 0) + int(actions.get("deleted") or 0)
    pain_boost = 1.2 if pain_hits > 0 else 1.0
    return round(sev * freq_factor * breadth_factor * recency_boost * pain_boost, 2)


def triage_error_clusters(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 5,
    include_noise: bool = False,
) -> dict[str, Any]:
    """Filter noise, check fingerprint cooldown/fixes, and rank real engineering bug candidates."""
    current_sha = str(bundle.get("current_release_sha") or "").strip() or None
    raw_clusters = bundle.get("error_clusters")
    if isinstance(raw_clusters, list) and raw_clusters:
        clusters = [c for c in raw_clusters if isinstance(c, Mapping)]
    else:
        clusters = _synthesize_error_clusters_from_bad_cases(
            bundle.get("bad_cases") or [],
            current_release_sha=current_sha,
        )

    fp_states = compute_fingerprint_ledger_state(ledger_entries)
    now_utc = _parse_iso_dt(bundle.get("pulled_at")) or datetime.now(timezone.utc)

    real_bugs: list[dict[str, Any]] = []
    needs_investigation: list[dict[str, Any]] = []
    filtered_noise: list[dict[str, Any]] = []
    stale_release: list[dict[str, Any]] = []
    already_fixed: list[dict[str, Any]] = []
    skipped_cooldown: list[dict[str, Any]] = []

    for cluster in clusters:
        fp = str(cluster.get("fingerprint") or "").strip()
        cls = classify_error_cluster(cluster, current_release_sha=current_sha)
        score = _error_cluster_priority(cluster, now_utc=now_utc)
        fp_state = fp_states.get(fp)
        enriched = {
            **dict(cluster),
            "verdict_class": cls["verdict_class"],
            "classification_reason": cls["reason"],
            "priority_score": score,
            "ledger_state": fp_state,
        }

        if cls["verdict_class"] == "STALE_RELEASE":
            stale_release.append(enriched)
            continue
        if cls["verdict_class"] in {"LIKELY_NOISE_EXTERNAL", "LIKELY_NOISE_USER_CONFIG"}:
            filtered_noise.append(enriched)
            continue

        if fp_state and fp_state.get("in_cooldown"):
            skipped_cooldown.append(enriched)
            continue

        # Skip errors already fixed unless they recurred AFTER the recorded KEEP timestamp
        if fp_state and fp_state.get("last_keep_ts"):
            keep_dt = _parse_iso_dt(fp_state.get("last_keep_ts"))
            last_dt = _parse_iso_dt(cluster.get("last_seen_at"))
            if keep_dt is not None and (last_dt is None or last_dt <= keep_dt):
                already_fixed.append(enriched)
                continue
            enriched["is_regression_after_fix"] = True
            enriched["priority_score"] = round(score * 1.5, 2)

        if cls["verdict_class"] == "REAL_BUG_CANDIDATE":
            enriched["target_domain"] = "bugfix"
            enriched["recommended_tier"] = "tier2_bugfix"
            enriched["single_variable_hypothesis"] = (
                f"Fix real `{cluster.get('category')}` bug `{cluster.get('error_code')}` "
                f"(fp={fp}, {cluster.get('occurrence_count', 1)}x across "
                f"{cluster.get('affected_workspace_count', 0)} workspaces) with Red->Green regression test."
            )
            real_bugs.append(enriched)
        else:
            needs_investigation.append(enriched)

    real_bugs.sort(key=lambda x: (-float(x["priority_score"]), -int(x.get("occurrence_count") or 1), str(x.get("fingerprint") or "")))
    needs_investigation.sort(key=lambda x: (-float(x["priority_score"]), str(x.get("fingerprint") or "")))
    noise_by_class = Counter(str(item.get("verdict_class") or "") for item in filtered_noise)

    return {
        "total_clusters": len(clusters),
        "current_release_sha": current_sha,
        "real_bug_count": len(real_bugs),
        "needs_investigation_count": len(needs_investigation),
        "filtered_noise_count": len(filtered_noise),
        "filtered_noise_by_class": dict(noise_by_class),
        "stale_release_count": len(stale_release),
        "already_fixed_count": len(already_fixed),
        "skipped_cooldown_count": len(skipped_cooldown),
        "real_bugs": real_bugs[: max(1, int(top_k))],
        "needs_investigation": needs_investigation[: max(1, int(top_k))],
        "skipped_by_cooldown": skipped_cooldown,
        "already_fixed": already_fixed,
        "stale_release": stale_release[:10],
        "filtered_noise": filtered_noise if include_noise else filtered_noise[:10],
    }


_TOOL_EXPECTED_GUARD_CODES = frozenset({
    "DEVICE_OFFLINE",
    "DEVICE_REQUIRED",
    "DEVICE_CAPABILITY_REQUIRED",
    "SOURCE_DISCLOSURE_NOT_AUTHORIZED",
    "PATH_NOT_AUTHORIZED",
    "DIRECTORY_NOT_AUTHORIZED",
    "UNSAFE_COMMAND_BLOCKED",
    "UNSAFE_PATH_BLOCKED",
    "COMMAND_NOT_ALLOWED",
    "DEMO_READ_ONLY",
    "READONLY_FIELD",
    "PACK_FORBIDDEN",
    "OWNER_ONLY",
    "QUOTA_EXHAUSTED",
    "DAILY_MOCK_LIMIT_REACHED",
    "SESSION_READONLY",
    "SESSION_READONLY_LOCKED",
    "SECRET_FORM_REQUIRED",
    "RAW_SECRET_REJECTED",
    "READONLY_RELAX_CONFIRMATION_REQUIRED",
    "MISSING_CONFIRM_PHRASE",
    "BYOK_KEY_REQUIRED",
    "POLICY_DENY",
    "UNAUTHORIZED_NAVIGATE_TARGET",
    "NO_CODE_SOURCE",
    "WEB_SEARCH_RATE_LIMITED",
    "WEB_SEARCH_DAILY_QUOTA_EXCEEDED",
    "WEB_SEARCH_QUOTA_OR_AUTH_FAILED",
    "TURN_CANCELLED",
    "BUDGET_EXHAUSTED",
    "DAILY_BUDGET_EXHAUSTED",
})

_TOOL_CONTRACT_FRICTION_CODES = frozenset({
    "INVALID_WORKFLOW_PARAMS",
    "INVALID_OP_PARAMS",
    "INVALID_TOOL_ARGUMENTS",
    "MALFORMED_JSON_ARGUMENTS",
    "INVALID_ARGUMENT_TYPE",
    "INVALID_SETTING_VALUE",
    "UNKNOWN_SETTING_PATH",
    "UNKNOWN_WORKFLOW",
    "UNKNOWN_WORKFLOW_ACTION",
    "UNKNOWN_RESOURCE_KIND",
    "UNKNOWN_RESOURCE_OP",
    "UNKNOWN_OR_FORBIDDEN_TOOL",
    "UNKNOWN_SKILL",
    "INVALID_NAVIGATE_TARGET",
    "INVALID_VISUAL_SPEC",
    "INVALID_VISUAL_SCHEMA",
    "VISUAL_SCHEMA_RETRY_EXHAUSTED",
    "UNKNOWN_VISUAL_KIND",
    "VISUAL_VALIDATION_FAILED",
    "DISALLOWED_READONLY_COMMAND",
    "INVALID_CAPABILITY_SCOPE",
    "INVALID_CODE_PATH",
    "INVALID_SANDBOX_SPEC",
    "RESOURCE_NOT_FOUND",
    "SCAN_JOB_ID_REQUIRED",
})

_TOOL_RUNTIME_BUG_CODES = frozenset({
    "TOOL_EXECUTION_FAILED",
    "TOOL_TIMEOUT",
    "WALL_TIME_EXHAUSTED",
    "CODE_BRIDGE_INVALID_RESPONSE",
    "CODE_BRIDGE_ERROR",
    "EDGE_RPC_ERROR",
    "DEVICE_MAILBOX_UNAVAILABLE",
    "DEVICE_TASK_ENQUEUE_FAILED",
    "WEB_SEARCH_PROVIDER_FAILED",
})

_TOOL_LOOP_BUDGET_CODES = frozenset({
    "TOOL_CALL_BUDGET_EXHAUSTED",
    "TOOL_REPEAT_CAP_REACHED",
    "WEB_SEARCH_TURN_CAP_REACHED",
})

_TOOL_CLASS_WEIGHT: dict[str, float] = {
    "TOOL_RUNTIME_BUG": 3.5,
    "TOOL_CONTRACT_FRICTION": 3.0,
    "TOOL_MODEL_DRIFT": 2.6,
    "TOOL_LOOP_OR_BUDGET": 2.4,
    "NEEDS_INVESTIGATION": 1.8,
}


def _resolve_tool_error_family(cluster: Mapping[str, Any]) -> str:
    fam = str(cluster.get("error_family") or "").strip().lower()
    if fam in {"expected_guard", "contract_friction", "runtime_bug", "loop_budget"}:
        return fam
    code = str(cluster.get("error_code") or "").strip().upper()
    if code in _TOOL_EXPECTED_GUARD_CODES:
        return "expected_guard"
    if code in _TOOL_CONTRACT_FRICTION_CODES:
        return "contract_friction"
    if code in _TOOL_RUNTIME_BUG_CODES:
        return "runtime_bug"
    if code in _TOOL_LOOP_BUDGET_CODES:
        return "loop_budget"
    return "unknown"


def _detect_tool_model_drift(cluster: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Return `(drifting_models, healthy_reference_models)` when errors isolate to specific model(s)."""
    models = [m for m in (cluster.get("models") or []) if isinstance(m, Mapping)]
    if len(models) < 2:
        return [], []
    healthy: list[str] = []
    drifting: list[str] = []
    drifting_errs = 0
    total_errs = max(1, int(cluster.get("occurrence_count") or 0))
    for m in models:
        name = str(m.get("model") or "").strip()
        if not name or name == "unknown":
            continue
        calls = int(m.get("target_calls") or 0)
        c_errs = int(m.get("cluster_errors") or 0)
        fpr = m.get("target_first_pass_rate")
        if calls >= 3 and fpr is not None and float(fpr) >= 90.0 and c_errs == 0:
            healthy.append(name)
        elif calls >= 3 and c_errs >= 3 and (100.0 * c_errs / calls) >= 25.0:
            drifting.append(name)
            drifting_errs += c_errs
    if healthy and drifting and drifting_errs >= 0.8 * total_errs:
        return drifting, healthy
    return [], []


def classify_tool_call_cluster(
    cluster: Mapping[str, Any],
    *,
    current_release_sha: str | None = None,
) -> dict[str, Any]:
    """Classify a `tool_call_clusters` entry into contract friction, runtime bug, model drift, or expected guard."""
    target = str(cluster.get("tool_target") or cluster.get("tool_name") or "unknown")
    code = str(cluster.get("error_code") or "TOOL_ERROR").strip().upper()
    occ = max(1, int(cluster.get("occurrence_count") or 1))
    shas = [str(s).strip() for s in (cluster.get("release_shas") or []) if str(s).strip()]

    if current_release_sha:
        if cluster.get("seen_on_current_release") is False or (shas and current_release_sha not in shas):
            return {
                "verdict_class": "STALE_RELEASE",
                "actionable": False,
                "reason": f"Only observed on older release(s) {shas[:3]}, not on current `{current_release_sha}`.",
            }

    family = _resolve_tool_error_family(cluster)
    if family == "expected_guard":
        return {
            "verdict_class": "EXPECTED_GUARD_BLOCK",
            "actionable": False,
            "reason": f"Expected fail-closed policy/offline/quota guard `{code}` on `{target}` ({occ}x) — do not relax.",
        }

    if family == "runtime_bug":
        return {
            "verdict_class": "TOOL_RUNTIME_BUG",
            "actionable": True,
            "target_domain": "bugfix",
            "recommended_tier": "tier2_bugfix",
            "reason": f"Runtime failure `{code}` on `{target}` ({occ}x) — fix engineering defect with Red->Green test.",
        }

    if family in {"contract_friction", "loop_budget"}:
        drifting, healthy = _detect_tool_model_drift(cluster)
        if drifting and healthy:
            return {
                "verdict_class": "TOOL_MODEL_DRIFT",
                "actionable": True,
                "target_domain": "react",
                "recommended_tier": "tier1_config",
                "drifting_models": drifting,
                "healthy_reference_models": healthy,
                "reason": (
                    f"Model-specific `{code}` on `{target}` ({occ}x): isolated to {drifting[:3]} "
                    f"while {healthy[:3]} maintain >=90% first-pass rate."
                ),
            }

    if family == "contract_friction":
        fields = [str(f) for f in (cluster.get("validation_fields") or []) if str(f).strip()]
        field_hint = f" (fields: {', '.join(fields)})" if fields else ""
        return {
            "verdict_class": "TOOL_CONTRACT_FRICTION",
            "actionable": True,
            "target_domain": "workflow",
            "recommended_tier": "tier2_release",
            "reason": (
                f"Schema/parameter friction `{code}` on `{target}`{field_hint} ({occ}x) — "
                f"clarify tool contract/output hints or add safe parameter fallback."
            ),
        }

    if family == "loop_budget":
        return {
            "verdict_class": "TOOL_LOOP_OR_BUDGET",
            "actionable": True,
            "target_domain": "react",
            "recommended_tier": "tier1_config",
            "reason": f"ReAct repeat/budget cap `{code}` on `{target}` ({occ}x) — tune ReAct loop/guidance.",
        }

    return {
        "verdict_class": "NEEDS_INVESTIGATION",
        "actionable": False,
        "reason": f"Unclassified tool error `{code}` on `{target}` ({occ}x) — inspect sample trace before patching.",
    }


def _tool_cluster_priority(
    cluster: Mapping[str, Any],
    *,
    verdict_class: str,
    now_utc: datetime,
) -> float:
    base = _TOOL_CLASS_WEIGHT.get(verdict_class, 1.5)
    occ = max(1, int(cluster.get("occurrence_count") or 1))
    ws_cnt = max(1, int(cluster.get("affected_workspace_count") or 1))
    err_rate = max(0.0, min(100.0, float(cluster.get("cluster_error_rate") or 0.0)))
    heal_rate = max(0.0, min(100.0, float(cluster.get("self_heal_rate") or 0.0)))
    freq_factor = 1.0 + math.log2(occ)
    breadth_factor = 1.0 + 1.5 * ws_cnt
    rate_factor = 1.0 + (err_rate / 100.0)
    unhealed_boost = 1.25 if heal_rate < 50.0 else 1.0
    last_dt = _parse_iso_dt(cluster.get("last_seen_at"))
    recency_boost = 1.35 if (last_dt is not None and (now_utc - last_dt) <= timedelta(hours=24)) else 1.0
    return round(base * freq_factor * breadth_factor * rate_factor * unhealed_boost * recency_boost, 2)


def _synthesize_tool_clusters_from_bad_cases(
    bad_cases: Sequence[Mapping[str, Any]],
    *,
    current_release_sha: str | None = None,
) -> list[dict[str, Any]]:
    """Fallback extractor for older pull bundles without `tool_call_clusters`."""
    clusters: dict[str, dict[str, Any]] = {}
    for bc in bad_cases:
        if not isinstance(bc, Mapping) or bc.get("source") != "system_diagnostic":
            continue
        if str(bc.get("category") or "") != "study_chat":
            continue
        repro = bc.get("repro_excerpt") if isinstance(bc.get("repro_excerpt"), Mapping) else {}
        vals = repro.get("validation") if isinstance(repro.get("validation"), list) else []
        sha = str(bc.get("release_sha") or "").strip() or None
        created = str(bc.get("created_at") or "").strip() or None
        for v in vals:
            if not isinstance(v, Mapping) or v.get("passed", True):
                continue
            t_name = str(v.get("tool") or "unknown")[:64]
            t_target = str(v.get("tool_target") or t_name).strip()[:120]
            code = str(v.get("error_code") or "TOOL_ERROR").strip().upper()[:64]
            norm_fields = sorted({str(f).strip().lower()[:64] for f in (v.get("validation_fields") or []) if str(f).strip()})[:6]
            raw_fp = f"{t_target.lower()}|{code}|{','.join(norm_fields)}"
            fp = "tool:" + hashlib.sha256(raw_fp.encode("utf-8", errors="ignore")).hexdigest()[:16]
            created_dt = _parse_iso_dt(created)
            ent = clusters.setdefault(
                fp,
                {
                    "fingerprint": fp,
                    "tool_name": t_name,
                    "tool_target": t_target,
                    "error_code": code,
                    "error_family": _resolve_tool_error_family({"error_code": code}),
                    "validation_fields": norm_fields,
                    "occurrence_count": 0,
                    "target_total_calls": 0,
                    "cluster_error_rate": 0.0,
                    "target_first_pass_rate": None,
                    "self_healed_count": 0,
                    "self_heal_rate": 0.0,
                    "affected_workspace_count": 1,
                    "affected_trace_count": 0,
                    "models": [],
                    "release_shas": [],
                    "seen_on_current_release": True,
                    "first_seen_at": created_dt.isoformat() if created_dt else created,
                    "last_seen_at": created_dt.isoformat() if created_dt else created,
                },
            )
            ent["occurrence_count"] += 1
            ent["affected_trace_count"] += 1
            if created_dt is not None:
                cur_first = _parse_iso_dt(ent.get("first_seen_at"))
                cur_last = _parse_iso_dt(ent.get("last_seen_at"))
                if cur_first is None or created_dt < cur_first:
                    ent["first_seen_at"] = created_dt.isoformat()
                if cur_last is None or created_dt > cur_last:
                    ent["last_seen_at"] = created_dt.isoformat()
            if sha and sha not in ent["release_shas"]:
                ent["release_shas"].append(sha)
            if current_release_sha and ent["release_shas"]:
                ent["seen_on_current_release"] = current_release_sha in ent["release_shas"]
    return list(clusters.values())


def triage_tool_call_clusters(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 5,
    include_expected: bool = False,
) -> dict[str, Any]:
    """Filter expected policy/offline guards, enforce fingerprint cooldowns, and rank actionable tool issues."""
    current_sha = str(bundle.get("current_release_sha") or "").strip() or None
    raw_clusters = bundle.get("tool_call_clusters")
    if "tool_call_clusters" in bundle and isinstance(raw_clusters, list):
        clusters = [c for c in raw_clusters if isinstance(c, Mapping)]
    else:
        clusters = _synthesize_tool_clusters_from_bad_cases(
            bundle.get("bad_cases") or [],
            current_release_sha=current_sha,
        )

    fp_states = compute_fingerprint_ledger_state(ledger_entries)
    now_utc = _parse_iso_dt(bundle.get("pulled_at")) or datetime.now(timezone.utc)

    actionable: list[dict[str, Any]] = []
    needs_investigation: list[dict[str, Any]] = []
    expected_guards: list[dict[str, Any]] = []
    stale_release: list[dict[str, Any]] = []
    already_fixed: list[dict[str, Any]] = []
    skipped_cooldown: list[dict[str, Any]] = []

    for cluster in clusters:
        fp = str(cluster.get("fingerprint") or "").strip()
        cls = classify_tool_call_cluster(cluster, current_release_sha=current_sha)
        v_cls = str(cls["verdict_class"])
        score = _tool_cluster_priority(cluster, verdict_class=v_cls, now_utc=now_utc)
        fp_state = fp_states.get(fp)
        enriched: dict[str, Any] = {
            **dict(cluster),
            "verdict_class": v_cls,
            "classification_reason": cls["reason"],
            "priority_score": score,
            "ledger_state": fp_state,
        }
        if str(cluster.get("error_code") or "").strip().upper() in {"RAW_SECRET_REJECTED", "SECRET_FORM_REQUIRED"}:
            enriched.pop("sample_arguments_preview", None)
            enriched.pop("sample_result_preview", None)
        else:
            for prev_key in ("sample_arguments_preview", "sample_result_preview"):
                if enriched.get(prev_key):
                    enriched[prev_key] = redact_obj(enriched[prev_key])
        if cls.get("drifting_models"):
            enriched["drifting_models"] = cls["drifting_models"]
            enriched["healthy_reference_models"] = cls.get("healthy_reference_models") or []

        if v_cls == "STALE_RELEASE":
            stale_release.append(enriched)
            continue
        if v_cls == "EXPECTED_GUARD_BLOCK":
            expected_guards.append(enriched)
            continue
        if fp_state and fp_state.get("in_cooldown"):
            skipped_cooldown.append(enriched)
            continue

        if fp_state and fp_state.get("last_keep_ts"):
            keep_dt = _parse_iso_dt(fp_state.get("last_keep_ts"))
            last_dt = _parse_iso_dt(cluster.get("last_seen_at"))
            if keep_dt is not None and (last_dt is None or last_dt <= keep_dt):
                already_fixed.append(enriched)
                continue
            enriched["is_regression_after_fix"] = True
            enriched["priority_score"] = round(score * 1.5, 2)

        if cls.get("actionable"):
            dom = str(cls.get("target_domain") or "workflow")
            tier = str(cls.get("recommended_tier") or "tier2_release")
            enriched["target_domain"] = dom
            enriched["recommended_tier"] = tier
            fields = [str(f) for f in (cluster.get("validation_fields") or []) if str(f).strip()]
            field_suffix = f" fields={fields}" if fields else ""
            enriched["single_variable_hypothesis"] = (
                f"[{v_cls}] Fix `{cluster.get('tool_target')}` `{cluster.get('error_code')}`{field_suffix} "
                f"(fp={fp}, {cluster.get('occurrence_count', 1)}x, first_pass={cluster.get('target_first_pass_rate')}%)"
            )
            actionable.append(enriched)
        else:
            needs_investigation.append(enriched)

    actionable.sort(
        key=lambda x: (
            -float(x["priority_score"]),
            -int(x.get("occurrence_count") or 1),
            str(x.get("fingerprint") or ""),
        )
    )
    needs_investigation.sort(key=lambda x: (-float(x["priority_score"]), str(x.get("fingerprint") or "")))
    by_class = Counter(str(item.get("verdict_class") or "") for item in actionable)

    return {
        "total_clusters": len(clusters),
        "current_release_sha": current_sha,
        "tool_reliability_summary": dict(bundle.get("tool_reliability_summary") or {}),
        "actionable_count": len(actionable),
        "actionable_by_class": dict(by_class),
        "needs_investigation_count": len(needs_investigation),
        "expected_guard_count": len(expected_guards),
        "stale_release_count": len(stale_release),
        "already_fixed_count": len(already_fixed),
        "skipped_cooldown_count": len(skipped_cooldown),
        "actionable_clusters": actionable[: max(1, int(top_k))],
        "needs_investigation": needs_investigation[: max(1, int(top_k))],
        "skipped_by_cooldown": skipped_cooldown,
        "already_fixed": already_fixed,
        "stale_release": stale_release[:10],
        "expected_guard_blocks": expected_guards if include_expected else expected_guards[:10],
    }


def _infer_domain(bc: Mapping[str, Any]) -> str:
    src = str(bc.get("source") or "")
    cat = str(bc.get("category") or "")
    kind = str(bc.get("target_kind") or "")
    tags = [str(t).lower() for t in (bc.get("failure_tags") or [])]
    reason_tag = str(bc.get("reason_tag") or "").lower()

    if cat == "rag_miss" or any("hallucinat" in t or "faithfulness" in t or "citation" in t for t in tags):
        return "rag"
    if cat == "routing_low_conf" or any("route" in t or "intent" in t for t in tags):
        return "routing"
    if cat == "exam_scoring" or kind == "exam_scoring":
        return "scoring"
    if any("tool" in t or "loop" in t or "budget" in t for t in tags):
        return "react"
    if kind == "exam_generation" or cat in {"exam_gen", "exam_generation"}:
        return "prompt"
    if reason_tag in {"inaccurate", "off_topic", "too_verbose", "missing_context"}:
        return "prompt"
    if cat == "study_chat" or src == "online_judge":
        return "prompt"
    return "workflow"


def _case_severity_weight(bc: Mapping[str, Any]) -> float:
    src = str(bc.get("source") or "")
    if src == "system_diagnostic":
        outcome = str(bc.get("outcome") or "")
        return 3.0 if outcome == "failed" else 2.0
    if src == "online_judge":
        score = float(bc.get("overall_score") or 3.0)
        return 3.0 if score <= 2.0 else 2.0
    if src == "user_feedback_down":
        return 2.5
    return 1.5


def triage_pull_bundle(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 3,
    distinct_domains: bool = False,
) -> dict[str, Any]:
    """Deterministic failure clustering -> Top-K single-variable candidate hypotheses (cooldown-aware)."""
    cooldowns = compute_cooldown_domains(ledger_entries)
    bad_cases = bundle.get("bad_cases") or []
    clusters: dict[tuple[str, str], dict[str, Any]] = {}

    for bc in bad_cases:
        if not isinstance(bc, Mapping):
            continue
        dom = _infer_domain(bc)
        tags = bc.get("failure_tags") or []
        label = (
            str(tags[0])
            if isinstance(tags, list) and tags
            else str(bc.get("error_code") or bc.get("reason_tag") or bc.get("category") or bc.get("target_kind") or "general")
        )
        key = (dom, label)
        entry = clusters.setdefault(
            key,
            {
                "target_domain": dom,
                "failure_signature": label,
                "count": 0,
                "weighted_score": 0.0,
                "sample_case_keys": [],
                "recommended_tier": "tier1_config" if dom in {"prompt", "react", "rag"} else "tier2_release",
            },
        )
        entry["count"] += 1
        entry["weighted_score"] = round(entry["weighted_score"] + _case_severity_weight(bc), 2)
        ck = str(bc.get("case_key") or "")
        if ck and len(entry["sample_case_keys"]) < 5:
            entry["sample_case_keys"].append(ck)

    ranked = sorted(clusters.values(), key=lambda x: (-x["weighted_score"], -x["count"], x["target_domain"]))
    candidates: list[dict[str, Any]] = []
    skipped_cooldown: list[dict[str, Any]] = []

    def _retrieve_history(domain: str, signature: str, limit: int = 5) -> list[dict[str, Any]]:
        sig_low = signature.lower()
        scored: list[tuple[int, int, dict[str, Any]]] = []
        for idx, row in enumerate(ledger_entries):
            if str(row.get("target_domain") or "").strip().lower() != domain:
                continue
            hyp = str(row.get("hypothesis") or "")
            notes = str(row.get("notes") or "")
            sig_hit = 1 if (sig_low and (sig_low in hyp.lower() or sig_low in notes.lower())) else 0
            scored.append(
                (
                    sig_hit,
                    idx,
                    {
                        "run_id": row.get("run_id"),
                        "verdict": row.get("verdict"),
                        "hypothesis": hyp[:200],
                        "metrics": row.get("metrics") or {},
                        "notes": notes[:200],
                    },
                )
            )
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [item[2] for item in scored[:limit]]

    seen_domains: set[str] = set()
    for item in ranked:
        dom = item["target_domain"]
        history = _retrieve_history(dom, item["failure_signature"])
        if dom in cooldowns:
            skipped_cooldown.append({**item, "cooldown_reason": cooldowns[dom], "historical_attempts": history})
            continue
        if distinct_domains and dom in seen_domains:
            continue
        if len(candidates) < top_k:
            seen_domains.add(dom)
            candidates.append(
                {
                    **item,
                    "historical_attempts": history,
                    "single_variable_hypothesis": (
                        f"Address `{item['failure_signature']}` in `{dom}` domain "
                        f"({item['count']} observed bad cases) via one focused {item['recommended_tier']} change."
                    ),
                }
            )

    ux_items = [
        item for item in (bundle.get("ux_feedback") or [])
        if isinstance(item, Mapping)
    ]
    if not ux_items:
        ux_items = [
            bc for bc in bad_cases
            if isinstance(bc, Mapping)
            and bc.get("source") == "user_feedback_down"
            and (str(bc.get("reason_tag") or "") in {"context_lost", "ux_friction"} or bool(str(bc.get("note") or "").strip()))
        ]
    ux_by_tag: dict[str, int] = {}
    for ux in ux_items:
        tag = str(ux.get("reason_tag") or "note_only")
        ux_by_tag[tag] = ux_by_tag.get(tag, 0) + 1

    err_triage = triage_error_clusters(bundle, ledger_entries=ledger_entries, top_k=3, include_noise=False)
    tool_triage = triage_tool_call_clusters(bundle, ledger_entries=ledger_entries, top_k=5, include_expected=False)
    fb_triage = triage_user_feedback(bundle, ledger_entries=ledger_entries, top_k=5, include_resolved=False)
    tool_sum = dict(bundle.get("tool_reliability_summary") or {})
    return {
        "total_bad_cases": len(bad_cases),
        "cooldown_domains": cooldowns,
        "skipped_by_cooldown": skipped_cooldown,
        "top_candidates": candidates,
        "error_bugfix_summary": {
            "total_clusters": err_triage["total_clusters"],
            "real_bug_count": err_triage["real_bug_count"],
            "needs_investigation_count": err_triage["needs_investigation_count"],
            "filtered_noise_count": err_triage["filtered_noise_count"],
            "top_real_bugs": [
                {
                    "fingerprint": b.get("fingerprint"),
                    "category": b.get("category"),
                    "error_code": b.get("error_code"),
                    "occurrence_count": b.get("occurrence_count"),
                    "affected_workspace_count": b.get("affected_workspace_count"),
                    "priority_score": b.get("priority_score"),
                    "request_path": b.get("request_path"),
                }
                for b in err_triage["real_bugs"]
            ],
        },
        "tool_reliability_summary": {
            "total_calls": tool_sum.get("total_calls", 0),
            "actionable_first_pass_rate": tool_sum.get("actionable_first_pass_rate"),
            "total_clusters": tool_triage["total_clusters"],
            "actionable_count": tool_triage["actionable_count"],
            "actionable_by_class": tool_triage["actionable_by_class"],
            "expected_guard_count": tool_triage["expected_guard_count"],
            "top_actionable_tools": [
                {
                    "fingerprint": t.get("fingerprint"),
                    "verdict_class": t.get("verdict_class"),
                    "tool_target": t.get("tool_target"),
                    "error_code": t.get("error_code"),
                    "validation_fields": t.get("validation_fields") or [],
                    "occurrence_count": t.get("occurrence_count"),
                    "target_first_pass_rate": t.get("target_first_pass_rate"),
                    "self_heal_rate": t.get("self_heal_rate"),
                    "target_domain": t.get("target_domain"),
                    "priority_score": t.get("priority_score"),
                }
                for t in tool_triage["actionable_clusters"][:5]
            ],
        },
        "user_feedback_summary": {
            "total_items": fb_triage["total_items"],
            "pending_count": fb_triage["pending_count"],
            "already_resolved_count": fb_triage["already_resolved_count"],
            "skipped_cooldown_count": fb_triage["skipped_cooldown_count"],
            "top_pending": [
                {
                    "feedback_key": f.get("feedback_key"),
                    "snapshot_id": f.get("snapshot_id"),
                    "source_kind": f.get("source_kind"),
                    "route": f.get("route"),
                    "suggested_track": f.get("suggested_track"),
                    "priority_score": f.get("priority_score"),
                    "note": str(f.get("note") or "")[:240],
                }
                for f in fb_triage["pending_feedback"][:5]
            ],
        },
        "ux_feedback_dossier": {
            "count": len(ux_items),
            "by_reason_tag": ux_by_tag,
            "friction_counts": dict(bundle.get("ux_friction_counts") or {}),
            "positive_golden_count": len(bundle.get("positive_goldens") or []),
            "samples": [
                {
                    "case_key": u.get("case_key"),
                    "reason_tag": u.get("reason_tag"),
                    "note": str(u.get("note") or "")[:240],
                }
                for u in ux_items[:10]
            ],
        },
    }


_TERMINAL_FEEDBACK_DB_STATUSES = frozenset({"RESOLVED", "PROMOTED", "DISMISSED"})


def compute_feedback_ledger_state(entries: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Track prior KEEP resolutions and cooldown locks per feedback key in `docs/rsi/ledger.jsonl`."""
    by_key: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in entries:
        keys: list[str] = []
        raw_ids = row.get("feedback_ids")
        if isinstance(raw_ids, list):
            keys.extend(str(k).strip() for k in raw_ids if str(k).strip())
        single_id = str(row.get("feedback_id") or "").strip()
        if single_id:
            keys.append(single_id)
        metrics = row.get("metrics")
        if isinstance(metrics, Mapping):
            m_ids = metrics.get("feedback_ids")
            if isinstance(m_ids, list):
                keys.extend(str(k).strip() for k in m_ids if str(k).strip())
        for k in dict.fromkeys(keys):
            by_key[k].append(row)

    states: dict[str, dict[str, Any]] = {}
    for fb_key, rows in by_key.items():
        verdicts = [str(r.get("verdict") or "").strip().upper() for r in rows if r.get("verdict")]
        cooldown_reason: str | None = None
        if verdicts:
            if verdicts[-1] == "ROLLED_BACK":
                cooldown_reason = "last_run_rolled_back"
            elif len(verdicts) >= 2 and all(v in {"DISCARD", "DISCARDED"} for v in verdicts[-2:]):
                cooldown_reason = "two_consecutive_discards"
        keep_rows = [r for r in rows if str(r.get("verdict") or "").strip().upper() == "KEEP"]
        last_keep = keep_rows[-1] if keep_rows else None
        states[fb_key] = {
            "attempts": len(rows),
            "last_verdict": verdicts[-1] if verdicts else None,
            "in_cooldown": cooldown_reason is not None,
            "cooldown_reason": cooldown_reason,
            "resolved_in_ledger": last_keep is not None,
            "last_keep_run_id": last_keep.get("run_id") if last_keep else None,
            "last_keep_ts": last_keep.get("ts") if last_keep else None,
            "last_keep_branch": last_keep.get("branch") if last_keep else None,
            "last_keep_notes": str(last_keep.get("notes") or "")[:240] if last_keep else None,
        }
    return states


def _synthesize_user_feedback_from_bundle(bundle: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Fallback user feedback extractor for older pull bundles without `user_feedback`."""
    items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for src_list in (bundle.get("ux_feedback") or [], bundle.get("bad_cases") or []):
        for row in src_list:
            if not isinstance(row, Mapping):
                continue
            src = str(row.get("source") or "")
            if src not in {"user_feedback_down", "product_feedback", "exam_ambiguity"}:
                continue
            note = str(row.get("note") or "").strip()
            reason_tag = row.get("reason_tag")
            if not note and not reason_tag:
                continue
            msg_id = row.get("message_id")
            snap_id = row.get("snapshot_id")
            if src == "user_feedback_down" and msg_id is not None:
                fb_key = f"fb:msg:{msg_id}"
                source_kind = "chat_dislike"
            elif snap_id is not None:
                fb_key = f"fb:snap:{snap_id}"
                source_kind = "global_feedback" if src == "product_feedback" else src
            else:
                fb_key = str(row.get("case_key") or f"fb:legacy:{len(items)}")
                source_kind = "global_feedback" if src == "product_feedback" else "chat_dislike"
            if fb_key in seen_keys:
                continue
            seen_keys.add(fb_key)
            route = str(row.get("route") or (f"/chat/{row.get('session_id')}" if row.get("session_id") else "/"))
            raw = f"{source_kind}|{route}|{' '.join(note.lower().split())}"
            items.append({
                "feedback_key": fb_key,
                "snapshot_id": snap_id,
                "all_snapshot_ids": [snap_id] if snap_id is not None else [],
                "source_kind": source_kind,
                "status": str(row.get("status") or "NEW").upper(),
                "workspace_id": row.get("workspace_id"),
                "session_id": row.get("session_id"),
                "message_id": msg_id,
                "trace_id": row.get("trace_id"),
                "route": route,
                "viewport": row.get("viewport"),
                "reason_tag": reason_tag,
                "note": note,
                "context_summary": dict(row.get("context_summary") or {}) if isinstance(row.get("context_summary"), Mapping) else {},
                "content_fingerprint": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16],
                "resolved_run_id": row.get("resolved_run_id"),
                "resolved_branch": row.get("resolved_branch"),
                "resolved_note": row.get("resolved_note"),
                "resolved_at": row.get("resolved_at"),
                "created_at": row.get("created_at"),
            })
    return items


def _classify_user_feedback_item(item: Mapping[str, Any]) -> tuple[str, str]:
    """Return `(suggested_track, suggested_domain)` for one user feedback item."""
    kind = str(item.get("source_kind") or "").strip().lower()
    note = str(item.get("note") or "").lower()
    route = str(item.get("route") or "").lower()
    reason_tag = str(item.get("reason_tag") or "").lower()

    if kind == "exam_ambiguity":
        return ("exam_ambiguity", "scoring")
    if kind == "global_feedback":
        if any(tok in note for tok in ("卡住", "报错", "不可用", "无法", "失败", "静默", "bug", "error", "401", "403", "500", "截断")):
            return ("product_bug_or_ux", "feedback")
        return ("product_feature_or_ux", "feedback")
    # chat_dislike
    if reason_tag in {"ux_friction"} or any(tok in note for tok in ("截断", "按钮", "卡住", "不可用", "界面", "卡片", "样式", "流式")):
        return ("ux_and_agent", "feedback")
    if any(tok in note for tok in ("ttft", "延迟", "太慢", "耗时")):
        return ("performance_and_agent", "routing")
    if any(tok in note for tok in ("个人背景", "项目内容", "上下文", "记忆", "资料库")):
        return ("context_and_rag", "rag")
    if route.startswith("/library"):
        return ("product_feature_or_ux", "feedback")
    return ("agent_quality", "prompt")


def _feedback_priority_score(item: Mapping[str, Any], *, now_utc: datetime) -> float:
    kind = str(item.get("source_kind") or "").strip().lower()
    base = 3.5 if kind == "global_feedback" else (2.5 if kind == "exam_ambiguity" else 2.2)
    note = str(item.get("note") or "").strip()
    detail_boost = 1.3 if len(note) >= 40 else (1.15 if note else 0.8)
    dt = _parse_iso_dt(item.get("created_at"))
    recency_boost = 1.35 if (dt is not None and (now_utc - dt) <= timedelta(hours=48)) else 1.0
    return round(base * detail_boost * recency_boost, 2)


def triage_user_feedback(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    top_k: int = 10,
    include_resolved: bool = False,
) -> dict[str, Any]:
    """Incrementally triage user suggestions ("提意见") & chat feedback, skipping already-resolved items."""
    raw_items = bundle.get("user_feedback")
    if isinstance(raw_items, list) and raw_items:
        items = [dict(x) for x in raw_items if isinstance(x, Mapping)]
    else:
        items = _synthesize_user_feedback_from_bundle(bundle)

    fb_states = compute_feedback_ledger_state(ledger_entries)
    now_utc = _parse_iso_dt(bundle.get("pulled_at")) or datetime.now(timezone.utc)

    deduped: dict[str, dict[str, Any]] = {}
    for item in items:
        if str(item.get("reason_tag") or "").strip().lower() == "eval_smoke_probe":
            continue
        if bool(item.get("is_eval", False)):
            continue
        fb_key = str(item.get("feedback_key") or "").strip()
        if not fb_key:
            snap_id = item.get("snapshot_id")
            msg_id = item.get("message_id")
            fb_key = f"fb:snap:{snap_id}" if snap_id is not None else (f"fb:msg:{msg_id}" if msg_id is not None else "")
        if not fb_key:
            continue
        if fb_key not in deduped:
            deduped[fb_key] = dict(item)
            deduped[fb_key]["feedback_key"] = fb_key
            all_ids = list(deduped[fb_key].get("all_snapshot_ids") or [])
            if deduped[fb_key].get("snapshot_id") is not None and deduped[fb_key]["snapshot_id"] not in all_ids:
                all_ids.insert(0, deduped[fb_key]["snapshot_id"])
            deduped[fb_key]["all_snapshot_ids"] = all_ids
        else:
            existing = deduped[fb_key]
            snap_id = item.get("snapshot_id")
            if snap_id is not None and snap_id not in existing["all_snapshot_ids"]:
                existing["all_snapshot_ids"].append(snap_id)

    pending: list[dict[str, Any]] = []
    already_resolved: list[dict[str, Any]] = []
    skipped_cooldown: list[dict[str, Any]] = []

    for item in deduped.values():
        fb_key = item["feedback_key"]
        fp = str(item.get("content_fingerprint") or "").strip()
        db_status = str(item.get("status") or "NEW").strip().upper()
        ledger_state = fb_states.get(fb_key) or (fb_states.get(f"fp:{fp}") if fp else None) or (fb_states.get(fp) if fp else None)

        track, dom = _classify_user_feedback_item(item)
        score = _feedback_priority_score(item, now_utc=now_utc)
        enriched = {
            **item,
            "status": db_status,
            "suggested_track": track,
            "suggested_domain": dom,
            "priority_score": score,
            "ledger_state": ledger_state,
        }

        db_resolved = db_status in _TERMINAL_FEEDBACK_DB_STATUSES
        ledger_resolved = bool(ledger_state and ledger_state.get("resolved_in_ledger"))
        # For chat_dislike, allow reopening only if user submitted an updated note strictly AFTER the prior ledger KEEP
        if ledger_resolved and not db_resolved and item.get("source_kind") == "chat_dislike":
            item_dt = _parse_iso_dt(item.get("created_at"))
            keep_dt = _parse_iso_dt(ledger_state.get("last_keep_ts") if ledger_state else None)
            if item_dt is not None and keep_dt is not None and item_dt > keep_dt:
                ledger_resolved = False
                enriched["reopened_after_fix"] = True

        if db_resolved or ledger_resolved:
            resolved_source = "both" if (db_resolved and ledger_resolved) else ("db" if db_resolved else "ledger")
            enriched["triage_status"] = "ALREADY_RESOLVED"
            enriched["resolved_source"] = resolved_source
            if not enriched.get("resolved_run_id") and ledger_state:
                enriched["resolved_run_id"] = ledger_state.get("last_keep_run_id")
            if not enriched.get("resolved_branch") and ledger_state:
                enriched["resolved_branch"] = ledger_state.get("last_keep_branch")
            already_resolved.append(enriched)
            continue

        if ledger_state and ledger_state.get("in_cooldown"):
            enriched["triage_status"] = "COOLDOWN"
            enriched["cooldown_reason"] = ledger_state.get("cooldown_reason")
            skipped_cooldown.append(enriched)
            continue

        enriched["triage_status"] = "PENDING"
        pending.append(enriched)

    pending.sort(key=lambda x: (-float(x["priority_score"]), -(int(x.get("snapshot_id") or 0)), str(x.get("feedback_key") or "")))
    already_resolved.sort(key=lambda x: str(x.get("resolved_at") or x.get("created_at") or ""), reverse=True)

    return {
        "total_items": len(deduped),
        "pending_count": len(pending),
        "already_resolved_count": len(already_resolved),
        "skipped_cooldown_count": len(skipped_cooldown),
        "positive_goldens_count": len(bundle.get("positive_goldens") or []),
        "pending_feedback": pending[: max(1, int(top_k))],
        "already_resolved": already_resolved if include_resolved else already_resolved[:10],
        "skipped_cooldown": skipped_cooldown,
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
                b_txt = re.sub(r"\s+", " ", json.dumps(bc_obj.get("input") or bc_obj.get("prompt") or bc_obj.get("question") or bc_obj, ensure_ascii=False).lower()).strip()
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

        record = redact_obj(
            {
                "case_key": case_key,
                "source": bc.get("source"),
                "target_domain": _infer_domain(bc),
                "target_kind": bc.get("target_kind") or bc.get("category") or "study_chat",
                "severity": "high" if _case_severity_weight(bc) >= 2.5 else "medium",
                "failure_tags": bc.get("failure_tags") or ([bc["reason_tag"]] if bc.get("reason_tag") else []),
                "summary": bc.get("rationale") or bc.get("note") or bc.get("error_code") or "promoted_prod_bad_case",
                "input": bc.get("snapshot") or bc.get("repro_excerpt") or {"message_id": bc.get("message_id")},
                "promoted_at": datetime.now(timezone.utc).isoformat(),
            }
        )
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


def append_ledger_entry(
    entry: Mapping[str, Any],
    *,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
) -> dict[str, Any]:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "run_id": str(entry["run_id"]),
        "ts": str(entry.get("ts") or datetime.now(timezone.utc).isoformat()),
        "tier": str(entry["tier"]),
        "target_domain": str(entry["target_domain"]),
        "hypothesis": str(entry["hypothesis"]),
        "branch": str(entry.get("branch") or ""),
        "verdict": str(entry["verdict"]).upper(),
        "release_sha": entry.get("release_sha"),
        "experiment_id": entry.get("experiment_id"),
        "metrics": entry.get("metrics") or {},
        "notes": str(entry.get("notes") or ""),
    }
    if entry.get("error_fingerprint"):
        record["error_fingerprint"] = str(entry["error_fingerprint"]).strip()[:64]
    raw_fb_ids = entry.get("feedback_ids")
    if isinstance(raw_fb_ids, (list, tuple)):
        cleaned_fb_ids = [str(x).strip()[:64] for x in raw_fb_ids if str(x).strip()]
        if cleaned_fb_ids:
            record["feedback_ids"] = list(dict.fromkeys(cleaned_fb_ids))
    with ledger_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(redact_obj(record), ensure_ascii=False) + "\n")
    return record


def cmd_pull(args: argparse.Namespace) -> int:
    base_url = discover_base_url(args.base_url)
    token = _resolve_owner_token(args.token_env)
    runs_dir: Path = args.runs_dir
    cursor_path = runs_dir / "cursor.json"
    since = args.since
    if since is None and not args.no_cursor and cursor_path.is_file():
        try:
            since = json.loads(cursor_path.read_text(encoding="utf-8")).get("next_cursor")
        except Exception:
            since = None

    params: dict[str, Any] = {"days": args.days, "limit": args.limit}
    if since:
        params["since"] = since
    url = f"{base_url}/api/v1/ops/rsi/pull?{urlencode(params)}"
    bundle = _http_json("GET", url, token=token, workspace=args.workspace)

    pulls_dir = runs_dir / "pulls"
    pulls_dir.mkdir(parents=True, exist_ok=True)
    ts_slug = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = args.output or (pulls_dir / f"pull-{ts_slug}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if bundle.get("next_cursor") and not args.no_cursor:
        cursor_path.parent.mkdir(parents=True, exist_ok=True)
        cursor_path.write_text(
            json.dumps(
                {"next_cursor": bundle["next_cursor"], "updated_at": datetime.now(timezone.utc).isoformat()},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    user_fb_items = bundle.get("user_feedback") or []
    pending_user_fb = [
        item for item in user_fb_items
        if isinstance(item, Mapping)
        and str(item.get("status") or "NEW").upper() not in _TERMINAL_FEEDBACK_DB_STATUSES
    ]
    tool_summary = bundle.get("tool_reliability_summary") if isinstance(bundle.get("tool_reliability_summary"), Mapping) else {}
    print(
        json.dumps(
            {
                "ok": True,
                "saved_to": str(out_path),
                "bad_case_count": len(bundle.get("bad_cases") or []),
                "error_cluster_count": len(bundle.get("error_clusters") or []),
                "tool_call_cluster_count": len(bundle.get("tool_call_clusters") or []),
                "tool_actionable_first_pass_rate": tool_summary.get("actionable_first_pass_rate"),
                "user_feedback_count": len(user_fb_items),
                "pending_user_feedback_count": len(pending_user_fb),
                "next_cursor": bundle.get("next_cursor"),
                "current_release_sha": bundle.get("current_release_sha"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _resolve_latest_pull_bundle(input_path: Path | None, runs_dir: Path) -> Path:
    if input_path is not None:
        return input_path
    pulls_dir = runs_dir / "pulls"
    files = sorted(pulls_dir.glob("pull-*.json")) if pulls_dir.is_dir() else []
    if not files:
        raise SystemExit("No pull bundle found. Run `rsi_cli.py pull` first or pass --input.")
    return files[-1]


def cmd_triage(args: argparse.Namespace) -> int:
    input_path = _resolve_latest_pull_bundle(args.input, args.runs_dir)
    bundle = json.loads(input_path.read_text(encoding="utf-8"))
    ledger = load_ledger(args.ledger)
    result = triage_pull_bundle(
        bundle,
        ledger_entries=ledger,
        top_k=args.top_k,
        distinct_domains=bool(getattr(args, "distinct_domains", False)),
    )
    result["source_bundle"] = str(input_path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_triage_errors(args: argparse.Namespace) -> int:
    input_path = _resolve_latest_pull_bundle(args.input, args.runs_dir)
    bundle = json.loads(input_path.read_text(encoding="utf-8"))
    ledger = load_ledger(args.ledger)
    result = triage_error_clusters(
        bundle,
        ledger_entries=ledger,
        top_k=args.top_k,
        include_noise=bool(args.include_noise),
    )
    result["source_bundle"] = str(input_path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_triage_tools(args: argparse.Namespace) -> int:
    input_path = _resolve_latest_pull_bundle(args.input, args.runs_dir)
    bundle = json.loads(input_path.read_text(encoding="utf-8"))
    ledger = load_ledger(args.ledger)
    result = triage_tool_call_clusters(
        bundle,
        ledger_entries=ledger,
        top_k=args.top_k,
        include_expected=bool(args.include_expected),
    )
    result["source_bundle"] = str(input_path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_triage_feedback(args: argparse.Namespace) -> int:
    input_path = _resolve_latest_pull_bundle(args.input, args.runs_dir)
    bundle = json.loads(input_path.read_text(encoding="utf-8"))
    ledger = load_ledger(args.ledger)
    result = triage_user_feedback(
        bundle,
        ledger_entries=ledger,
        top_k=args.top_k,
        include_resolved=bool(args.include_resolved),
    )
    result["source_bundle"] = str(input_path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_feedback(args: argparse.Namespace) -> int:
    base_url = discover_base_url(args.base_url)
    token = _resolve_owner_token(args.token_env)
    if args.feedback_action == "list":
        params = urlencode({"status": args.status, "limit": args.limit})
        res = _http_json(
            "GET",
            f"{base_url}/api/v1/ops/eval/feedback-snapshots?{params}",
            token=token,
            workspace=args.workspace,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.feedback_action == "resolve":
        updated: list[dict[str, Any]] = []
        body: dict[str, Any] = {"status": args.status}
        if args.run_id:
            body["resolved_run_id"] = args.run_id
        if args.branch:
            body["resolved_branch"] = args.branch
        if args.note:
            body["resolved_note"] = args.note
        for snap_id in dict.fromkeys(args.snapshot_id):
            res = _http_json(
                "PATCH",
                f"{base_url}/api/v1/ops/eval/feedback-snapshots/{int(snap_id)}",
                token=token,
                workspace=args.workspace,
                body=body,
            )
            updated.append(res)
        print(json.dumps({"ok": True, "updated": updated}, ensure_ascii=False, indent=2))
        return 0
    return 1


def _load_rsi_gate_module():
    gate_path = REPO_ROOT / "server" / "acceptance" / "rsi_gate.py"
    spec = importlib.util.spec_from_file_location("interviewbuddy_rsi_gate", gate_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load rsi_gate module from {gate_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_shell_check(cmd: str, *, cwd: Path, parse_test_count) -> dict[str, Any]:
    proc = subprocess.run(cmd, shell=True, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace")
    return {
        "executed": True,
        "cmd": cmd,
        "exit_code": int(proc.returncode),
        "tests_run": max(parse_test_count(proc.stdout, proc.stderr), 1 if proc.returncode == 0 and "passed" in proc.stdout.lower() else 0),
        "stdout_tail": (proc.stdout or "")[-600:],
        "stderr_tail": (proc.stderr or "")[-600:],
    }


def cmd_bugfix_gate(args: argparse.Namespace) -> int:
    gate_mod = _load_rsi_gate_module()
    if args.evidence_file is not None:
        ev = json.loads(args.evidence_file.read_text(encoding="utf-8"))
        repro_before = ev.get("repro_before") or {}
        repro_after = ev.get("repro_after") or {}
        regression = ev.get("regression") or {}
        web_checks = ev.get("web_checks")
        diff_files = list(ev.get("diff_files") or [])
        fp = str(args.fingerprint or ev.get("fingerprint") or "").strip()
    else:
        fp = str(args.fingerprint or "").strip()
        repro_before = {
            "executed": args.repro_before_exit is not None,
            "exit_code": args.repro_before_exit,
            "tests_run": args.repro_before_tests,
        }
        repro_after = (
            _run_shell_check(args.repro_cmd, cwd=REPO_ROOT, parse_test_count=gate_mod.parse_test_count)
            if args.repro_cmd
            else {"executed": False, "exit_code": None, "tests_run": 0}
        )
        regression = (
            _run_shell_check(args.regression_cmd, cwd=REPO_ROOT, parse_test_count=gate_mod.parse_test_count)
            if args.regression_cmd
            else {"executed": False, "exit_code": None, "tests_run": 0}
        )
        diff_files = list(args.diff_file or [])
        if not diff_files and args.diff_base:
            proc = subprocess.run(
                ["git", "diff", "--name-only", args.diff_base],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode == 0:
                diff_files = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        web_checks = None
        if args.web_check or any(f.replace("\\", "/").startswith("web/") for f in diff_files):
            npm_bin = "npm.cmd" if os.name == "nt" else "npm"
            web_dir = REPO_ROOT / "web"
            tc = subprocess.run(
                [npm_bin, "run", "typecheck"],
                cwd=str(web_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            wt = subprocess.run(
                [npm_bin, "test"],
                cwd=str(web_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            web_checks = {
                "typecheck_executed": True,
                "typecheck_exit_code": int(tc.returncode),
                "tests_executed": True,
                "tests_exit_code": int(wt.returncode),
            }

    result = gate_mod.evaluate_bugfix_gate(
        fingerprint=fp,
        repro_before=repro_before,
        repro_after=repro_after,
        regression=regression,
        web_checks=web_checks,
        require_web_checks=bool(args.web_check),
        diff_files=diff_files,
    )
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if result["keep"] else 2


def cmd_promote_badcase(args: argparse.Namespace) -> int:
    bundle = json.loads(args.input.read_text(encoding="utf-8"))
    only_keys = set(args.case_key) if args.case_key else None
    res = promote_bad_cases(
        bundle.get("bad_cases") or [],
        dev_cases_path=args.dev_cases,
        only_case_keys=only_keys,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    gate_script = REPO_ROOT / "server" / "acceptance" / "rsi_gate.py"
    cmd = [sys.executable, str(gate_script), *args.gate_args]
    proc = subprocess.run(cmd)
    return proc.returncode


def cmd_experiment(args: argparse.Namespace) -> int:
    base_url = discover_base_url(args.base_url)
    token = _resolve_owner_token(args.token_env)
    if args.exp_action == "list":
        res = _http_json("GET", f"{base_url}/api/v1/ops/rsi/experiments", token=token, workspace=args.workspace)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.exp_action == "create":
        payload = json.loads(args.payload_file.read_text(encoding="utf-8"))
        res = _http_json(
            "POST", f"{base_url}/api/v1/ops/rsi/experiments", token=token, workspace=args.workspace, body=payload
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.exp_action == "transition":
        if not args.confirm:
            raise SystemExit("Refusing experiment transition without --confirm flag.")
        body: dict[str, Any] = {"target_status": args.target_status}
        if args.reason:
            body["reason"] = args.reason
        res = _http_json(
            "POST",
            f"{base_url}/api/v1/ops/rsi/experiments/{args.exp_id}/transition",
            token=token,
            workspace=args.workspace,
            body=body,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


def _load_today_gate_spend_cny(spend_log_path: Path) -> float:
    if not spend_log_path.is_file():
        return 0.0
    from datetime import timedelta

    today = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")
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


def build_optimization_queue(
    bundle: Mapping[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    max_items: int = 5,
    daily_budget_cny: float = 200.0,
    source_bundle: str = "",
) -> dict[str, Any]:
    """Create a deterministic serial optimization queue (at most 1 item per distinct domain)."""
    tri = triage_pull_bundle(
        bundle,
        ledger_entries=ledger_entries,
        top_k=max(1, int(max_items)),
        distinct_domains=True,
    )
    batch_id = datetime.now(timezone.utc).strftime("batch-%Y%m%d-%H%M%S")
    items: list[dict[str, Any]] = []
    for idx, cand in enumerate(tri["top_candidates"], start=1):
        items.append(
            {
                "index": idx,
                "status": "PENDING",
                "target_domain": cand["target_domain"],
                "failure_signature": cand["failure_signature"],
                "recommended_tier": cand["recommended_tier"],
                "count": cand["count"],
                "weighted_score": cand["weighted_score"],
                "sample_case_keys": cand["sample_case_keys"],
                "single_variable_hypothesis": cand["single_variable_hypothesis"],
                "historical_attempts": cand.get("historical_attempts") or [],
                "verdict": None,
                "branch": None,
                "report_path": None,
                "cost_cny": 0.0,
                "notes": "",
            }
        )
    return {
        "schema": "interviewbuddy.rsi_batch_queue.v1",
        "batch_id": batch_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_bundle": source_bundle,
        "daily_budget_cny": float(daily_budget_cny),
        "cooldown_domains": tri["cooldown_domains"],
        "skipped_by_cooldown": tri["skipped_by_cooldown"],
        "items": items,
    }


def pop_next_queue_item(
    queue_state: dict[str, Any],
    *,
    ledger_entries: Sequence[Mapping[str, Any]] = (),
    spent_today_cny: float = 0.0,
) -> dict[str, Any]:
    """Return the next eligible PENDING item in order, auto-skipping newly cooled domains & pausing on budget."""
    budget_cap = float(queue_state.get("daily_budget_cny") or 200.0)
    remaining = round(max(0.0, budget_cap - float(spent_today_cny)), 4)
    if remaining <= 0.0:
        return {
            "status": "BUDGET_EXHAUSTED",
            "spent_today_cny": round(float(spent_today_cny), 4),
            "daily_budget_cny": budget_cap,
            "remaining_budget_cny": 0.0,
            "item": None,
        }

    cooldowns = compute_cooldown_domains(ledger_entries)
    for item in queue_state.get("items") or []:
        if item.get("status") != "PENDING":
            continue
        dom = str(item.get("target_domain") or "").strip().lower()
        if dom in cooldowns:
            item["status"] = "SKIPPED_COOLDOWN"
            item["notes"] = f"auto_skipped:{cooldowns[dom]}"
            continue
        item["status"] = "IN_PROGRESS"
        item["started_at"] = datetime.now(timezone.utc).isoformat()
        return {
            "status": "READY",
            "spent_today_cny": round(float(spent_today_cny), 4),
            "daily_budget_cny": budget_cap,
            "remaining_budget_cny": remaining,
            "item": item,
        }

    return {
        "status": "QUEUE_COMPLETED",
        "spent_today_cny": round(float(spent_today_cny), 4),
        "daily_budget_cny": budget_cap,
        "remaining_budget_cny": remaining,
        "item": None,
    }


def mark_queue_item_completed(
    queue_state: dict[str, Any],
    *,
    item_index: int,
    verdict: str,
    branch: str = "",
    report_path: str = "",
    cost_cny: float = 0.0,
    notes: str = "",
) -> dict[str, Any]:
    """Record completion verdict, branch, and report path for a queue item."""
    for item in queue_state.get("items") or []:
        if int(item.get("index") or 0) == int(item_index):
            v = verdict.strip().upper()
            item["status"] = v
            item["verdict"] = v
            item["branch"] = branch
            item["report_path"] = report_path
            item["cost_cny"] = round(max(0.0, float(cost_cny)), 6)
            item["notes"] = notes
            item["completed_at"] = datetime.now(timezone.utc).isoformat()
            return item
    raise ValueError(f"Queue item index {item_index} not found")


def cmd_queue(args: argparse.Namespace) -> int:
    queue_path = args.queue_file or (args.runs_dir / "queue.json")
    spend_log = args.spend_log or (args.runs_dir / "gate_spend.jsonl")
    ledger = load_ledger(args.ledger)

    if args.queue_action == "init":
        input_path: Path | None = args.input
        if input_path is None:
            pulls_dir = args.runs_dir / "pulls"
            files = sorted(pulls_dir.glob("pull-*.json")) if pulls_dir.is_dir() else []
            if not files:
                raise SystemExit("No pull bundle found. Run `rsi_cli.py pull` first or pass --input.")
            input_path = files[-1]
        bundle = json.loads(input_path.read_text(encoding="utf-8"))
        q = build_optimization_queue(
            bundle,
            ledger_entries=ledger,
            max_items=args.max_items,
            daily_budget_cny=args.daily_budget_cny,
            source_bundle=str(input_path),
        )
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text(json.dumps(q, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(q, ensure_ascii=False, indent=2))
        return 0

    if not queue_path.is_file():
        raise SystemExit(f"Queue file not found: {queue_path}. Run `rsi_cli.py queue init` first.")
    q = json.loads(queue_path.read_text(encoding="utf-8"))

    if args.queue_action == "next":
        spent = _load_today_gate_spend_cny(spend_log)
        res = pop_next_queue_item(q, ledger_entries=ledger, spent_today_cny=spent)
        queue_path.write_text(json.dumps(q, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] == "READY" else 2

    if args.queue_action == "complete":
        updated = mark_queue_item_completed(
            q,
            item_index=args.item_index,
            verdict=args.verdict,
            branch=args.branch or "",
            report_path=args.report or "",
            cost_cny=args.cost_cny or 0.0,
            notes=args.notes or "",
        )
        queue_path.write_text(json.dumps(q, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(updated, ensure_ascii=False, indent=2))
        return 0

    # status
    spent = _load_today_gate_spend_cny(spend_log)
    cap = float(q.get("daily_budget_cny") or 200.0)
    by_status = Counter(str(i.get("status") or "") for i in (q.get("items") or []))
    print(
        json.dumps(
            {
                "batch_id": q.get("batch_id"),
                "queue_file": str(queue_path),
                "total_items": len(q.get("items") or []),
                "by_status": dict(by_status),
                "spent_today_cny": spent,
                "remaining_budget_cny": round(max(0.0, cap - spent), 4),
                "items": q.get("items") or [],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_ledger(args: argparse.Namespace) -> int:
    if args.ledger_action == "append":
        metrics = json.loads(args.metrics_json) if args.metrics_json else {}
        rec = append_ledger_entry(
            {
                "run_id": args.run_id,
                "tier": args.tier,
                "target_domain": args.domain,
                "hypothesis": args.hypothesis,
                "branch": args.branch,
                "verdict": args.verdict,
                "release_sha": args.release_sha,
                "experiment_id": args.experiment_id,
                "error_fingerprint": args.error_fingerprint,
                "feedback_ids": list(args.feedback_id or []),
                "metrics": metrics,
                "notes": args.notes or "",
            },
            ledger_path=args.ledger,
        )
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0

    entries = load_ledger(args.ledger)
    cooldowns = compute_cooldown_domains(entries)
    if args.ledger_action == "check-cooldown":
        dom = args.domain.strip().lower()
        in_cd = dom in cooldowns
        print(
            json.dumps(
                {"domain": dom, "in_cooldown": in_cd, "reason": cooldowns.get(dom)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2 if in_cd else 0

    by_verdict = Counter(str(e.get("verdict") or "") for e in entries)
    by_domain = Counter(str(e.get("target_domain") or "") for e in entries)
    print(
        json.dumps(
            {
                "total_runs": len(entries),
                "by_verdict": dict(by_verdict),
                "by_domain": dict(by_domain),
                "cooldown_domains": cooldowns,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="InterviewBuddy Local Zero-Secret RSI CLI")
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--token-env", default="INTERVIEWBUDDY_OWNER_TOKEN")
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER_PATH)
    sub = parser.add_subparsers(dest="command", required=True)

    p_pull = sub.add_parser("pull", help="Pull redacted telemetry & bad cases incrementally")
    p_pull.add_argument("--days", type=int, default=14)
    p_pull.add_argument("--limit", type=int, default=50)
    p_pull.add_argument("--since", default=None)
    p_pull.add_argument("--no-cursor", action="store_true")
    p_pull.add_argument("--output", type=Path, default=None)
    p_pull.set_defaults(func=cmd_pull)

    p_tri = sub.add_parser("triage", help="Cluster bad cases and propose Top-K hypotheses (cooldown-aware)")
    p_tri.add_argument("--input", type=Path, default=None)
    p_tri.add_argument("--top-k", type=int, default=3)
    p_tri.add_argument("--distinct-domains", action="store_true", help="Keep at most one top bottleneck per domain")
    p_tri.set_defaults(func=cmd_triage)

    p_te = sub.add_parser("triage-errors", help="Classify Message Center & system error clusters into real bugs vs noise")
    p_te.add_argument("--input", type=Path, default=None)
    p_te.add_argument("--top-k", type=int, default=5)
    p_te.add_argument("--include-noise", action="store_true", help="Include full filtered noise list in output")
    p_te.set_defaults(func=cmd_triage_errors)

    p_tt = sub.add_parser("triage-tools", help="Classify tool call failures into contract friction, runtime bugs, model drift, vs expected guards")
    p_tt.add_argument("--input", type=Path, default=None)
    p_tt.add_argument("--top-k", type=int, default=5)
    p_tt.add_argument("--include-expected", action="store_true", help="Include full filtered expected guard blocks in output")
    p_tt.set_defaults(func=cmd_triage_tools)

    p_tf = sub.add_parser("triage-feedback", help="Incrementally triage user suggestions (提意见) & chat feedback, skipping resolved items")
    p_tf.add_argument("--input", type=Path, default=None)
    p_tf.add_argument("--top-k", type=int, default=10)
    p_tf.add_argument("--include-resolved", action="store_true", help="Include full already-resolved history in output")
    p_tf.set_defaults(func=cmd_triage_feedback)

    p_fb = sub.add_parser("feedback", help="List or mark user feedback snapshots resolved on ECS/local")
    fb_sub = p_fb.add_subparsers(dest="feedback_action", required=True)
    p_fbl = fb_sub.add_parser("list", help="List EvalFeedbackSnapshot rows from /api/v1/ops/eval/feedback-snapshots")
    p_fbl.add_argument("--status", default="NEW")
    p_fbl.add_argument("--limit", type=int, default=50)
    p_fbr = fb_sub.add_parser("resolve", help="Mark one or more feedback snapshots as RESOLVED/TRIAGED/DISMISSED")
    p_fbr.add_argument("--snapshot-id", type=int, action="append", required=True)
    p_fbr.add_argument("--status", default="RESOLVED", choices=["NEW", "TRIAGED", "IN_PROGRESS", "RESOLVED", "PROMOTED", "DISMISSED"])
    p_fbr.add_argument("--run-id", default=None)
    p_fbr.add_argument("--branch", default=None)
    p_fbr.add_argument("--note", default=None)
    p_fb.set_defaults(func=cmd_feedback)

    p_bg = sub.add_parser("bugfix-gate", help="Run deterministic Red->Green + regression verification gate for bugfix RSI track")
    p_bg.add_argument("--fingerprint", default="", help="Target error cluster fingerprint")
    p_bg.add_argument("--evidence-file", type=Path, default=None, help="Pre-collected bugfix evidence JSON")
    p_bg.add_argument("--repro-before-exit", type=int, default=None, help="Non-zero exit code of repro test BEFORE patch")
    p_bg.add_argument("--repro-before-tests", type=int, default=1, help="Number of tests executed in pre-fix repro run")
    p_bg.add_argument("--repro-cmd", default=None, help="Command to execute reproduction test AFTER patch")
    p_bg.add_argument("--regression-cmd", default=None, help="Command to execute regression test suite AFTER patch")
    p_bg.add_argument("--web-check", action="store_true", help="Require and execute web typecheck + npm test")
    p_bg.add_argument("--diff-base", default=None, help="Git ref to inspect modified files via `git diff --name-only`")
    p_bg.add_argument("--diff-file", action="append", default=None, help="Explicit changed file path(s)")
    p_bg.add_argument("--output", type=Path, default=None)
    p_bg.set_defaults(func=cmd_bugfix_gate)

    p_q = sub.add_parser("queue", help="Manage serial multi-domain RSI batch optimization queue")
    p_q.add_argument("--queue-file", type=Path, default=None)
    p_q.add_argument("--spend-log", type=Path, default=None)
    q_sub = p_q.add_subparsers(dest="queue_action", required=True)
    p_qi = q_sub.add_parser("init", help="Build ordered distinct-domain queue from latest pull bundle")
    p_qi.add_argument("--input", type=Path, default=None)
    p_qi.add_argument("--max-items", type=int, default=5)
    p_qi.add_argument("--daily-budget-cny", type=float, default=200.0)
    q_sub.add_parser("next", help="Claim next eligible PENDING domain (respects cooldown & ¥200/day budget)")
    q_sub.add_parser("status", help="Show batch queue progress and remaining daily budget")
    p_qc = q_sub.add_parser("complete", help="Mark a queue item finished with verdict, branch & report path")
    p_qc.add_argument("--item-index", type=int, required=True)
    p_qc.add_argument("--verdict", required=True, choices=["KEEP", "DISCARDED", "NOT_ELIGIBLE", "BUDGET_EXCEEDED", "ROLLED_BACK"])
    p_qc.add_argument("--branch", default="")
    p_qc.add_argument("--report", default="")
    p_qc.add_argument("--cost-cny", type=float, default=0.0)
    p_qc.add_argument("--notes", default="")
    p_q.set_defaults(func=cmd_queue)

    p_prom = sub.add_parser("promote-badcase", help="Promote redacted bad cases into dev regression cases.jsonl")
    p_prom.add_argument("--input", type=Path, required=True)
    p_prom.add_argument("--case-key", action="append", default=None)
    p_prom.add_argument("--dev-cases", type=Path, default=DEFAULT_DEV_CASES_PATH)
    p_prom.set_defaults(func=cmd_promote_badcase)

    p_gate = sub.add_parser("gate", help="Delegate to server/acceptance/rsi_gate.py")
    p_gate.add_argument("gate_args", nargs=argparse.REMAINDER)
    p_gate.set_defaults(func=cmd_gate)

    p_exp = sub.add_parser("experiment", help="Manage RSI experiments via /api/v1/ops/rsi/experiments")
    exp_sub = p_exp.add_subparsers(dest="exp_action", required=True)
    exp_sub.add_parser("list")
    p_ec = exp_sub.add_parser("create")
    p_ec.add_argument("--payload-file", type=Path, required=True)
    p_et = exp_sub.add_parser("transition")
    p_et.add_argument("--exp-id", type=int, required=True)
    p_et.add_argument("--target-status", required=True)
    p_et.add_argument("--reason", default=None)
    p_et.add_argument("--confirm", action="store_true")
    p_exp.set_defaults(func=cmd_experiment)

    p_led = sub.add_parser("ledger", help="Manage Git Experiment Ledger (docs/rsi/ledger.jsonl)")
    led_sub = p_led.add_subparsers(dest="ledger_action", required=True)
    led_sub.add_parser("summary")
    p_lc = led_sub.add_parser("check-cooldown")
    p_lc.add_argument("--domain", required=True)
    p_la = led_sub.add_parser("append")
    p_la.add_argument("--run-id", required=True)
    p_la.add_argument("--tier", required=True, choices=["tier1_config", "tier2_release", "tier2_bugfix", "tier2_feedback"])
    p_la.add_argument("--domain", required=True)
    p_la.add_argument("--hypothesis", required=True)
    p_la.add_argument("--branch", default="")
    p_la.add_argument("--verdict", required=True, choices=["KEEP", "DISCARDED", "NOT_ELIGIBLE", "BUDGET_EXCEEDED", "ROLLED_BACK"])
    p_la.add_argument("--release-sha", default=None)
    p_la.add_argument("--experiment-id", type=int, default=None)
    p_la.add_argument("--error-fingerprint", default=None)
    p_la.add_argument("--feedback-id", action="append", default=None, help="Resolved user feedback key(s), e.g. fb:snap:12 or fb:msg:764")
    p_la.add_argument("--metrics-json", default=None)
    p_la.add_argument("--notes", default="")
    p_led.set_defaults(func=cmd_ledger)

    return parser


def main(argv: list[str] | None = None) -> int:
    load_local_secrets_env()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
