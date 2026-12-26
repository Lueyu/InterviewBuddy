"""Layer 0: Zero-secret configuration discovery, defensive redaction, and safe HTTP client."""
from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
import re
import ssl
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LEDGER_PATH = REPO_ROOT / "docs" / "rsi" / "ledger.jsonl"
DEFAULT_DEV_CASES_PATH = REPO_ROOT / "server" / "acceptance" / "rsi_regression" / "dev" / "cases.jsonl"
DEFAULT_RUNS_DIR = REPO_ROOT / ".agent-runs" / "rsi"
DEFAULT_BLIND_DIR = REPO_ROOT / "server" / "acceptance" / "rsi_regression" / "blind"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def safe_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        out = float(val)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError):
        return default


def _resolve_main_repo_root(repo_root: Path = REPO_ROOT) -> Path:
    """Resolve main checkout root even when invoked from inside a git worktree."""
    dot_git = repo_root / ".git"
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8-sig", errors="replace").strip()
            if text.startswith("gitdir:"):
                gitdir = Path(text.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (repo_root / gitdir).resolve()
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
    for raw_line in target.read_text(encoding="utf-8-sig", errors="replace").splitlines():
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
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-~+/=]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:cp_dev_live_|ib_dev_|ibd_|ib_mcp_)[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_IB_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)(postgres(?:ql)?(?:\+\w+)?://)[^\s'\"`<>]+"), r"\1[REDACTED_DSN]"),
    (
        re.compile(
            r"(?i)(api[_-]?key|access[_-]?token|owner[_-]?token|refresh[_-]?token|"
            r"client[_-]?secret|private[_-]?key|token|secret|password|authorization|cookie)"
            r"\s*[:=]\s*['\"]?[^\s'\",;}{]{6,}['\"]?"
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
)

_NUMERIC_ID_SAFE_KEYS = frozenset({"session_id", "study_session_id"})
_SAFE_TOKEN_METRIC_KEYS = frozenset({
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "reasoning_tokens",
    "max_tokens",
    "output_limit",
    "tokens",
    "tokens_used",
    "session_tokens_total",
    "token_only",
    "token_delta",
    "avg_tokens_ratio",
    "max_tokens_ratio",
    "billing_mode",
})
_SENSITIVE_KEY_TOKENS = (
    "api_key",
    "api-key",
    "apikey",
    "authorization",
    "cookie",
    "password",
    "secret",
    "token",
    "credential",
    "private_key",
    "private-key",
    "session_id",
)


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().lower()
    if low in _SAFE_TOKEN_METRIC_KEYS or low.endswith("_tokens"):
        return False
    return any(tok in low for tok in _SENSITIVE_KEY_TOKENS)


def redact_text(value: str, *, max_len: int = 1200) -> str:
    out = value if isinstance(value, str) else str(value)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    if len(out) > max_len:
        out = out[:max_len] + "...[TRUNCATED]"
    return out


def redact_obj(obj: Any, *, _depth: int = 12) -> Any:
    if _depth <= 0:
        return "[MAX_DEPTH]"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, (list, tuple)):
        return [redact_obj(x, _depth=_depth - 1) for x in obj]
    if isinstance(obj, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if ks.strip().lower() in _NUMERIC_ID_SAFE_KEYS and (
                v is None or (isinstance(v, int) and not isinstance(v, bool))
            ):
                cleaned[ks] = v
            elif _is_sensitive_key(ks):
                cleaned[ks] = "[REDACTED]"
            else:
                cleaned[ks] = redact_obj(v, _depth=_depth - 1)
        return cleaned
    return obj


def parse_iso_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def _resolve_owner_token(token_env: str = "INTERVIEWBUDDY_OWNER_TOKEN") -> str | None:
    for key in (token_env, "RSI_OWNER_TOKEN", "INTERVIEWBUDDY_OWNER_TOKEN", "CAREERPILOT_OWNER_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    return None


def resolve_workspace(explicit: str | None = None) -> str | None:
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    for key in ("RSI_WORKSPACE", "INTERVIEWBUDDY_RSI_WORKSPACE", "CAREERPILOT_RSI_WORKSPACE"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    return None


def _load_ecs_config(ecs_config_path: Path) -> dict[str, Any] | None:
    if not ecs_config_path.is_file():
        return None
    try:
        data = json.loads(ecs_config_path.read_text(encoding="utf-8-sig", errors="replace"))
        if isinstance(data, dict):
            return data
        print(f"[rsi] warning: ignoring non-object ECS config at {ecs_config_path}", file=sys.stderr)
    except Exception as exc:
        print(f"[rsi] warning: failed to parse ECS config {ecs_config_path}: {type(exc).__name__}", file=sys.stderr)
    return None


def _discover_base_url_with_source(
    explicit_base_url: str | None = None,
    *,
    ecs_config_path: Path = DEFAULT_ECS_CONFIG_PATH,
) -> tuple[str, str]:
    if explicit_base_url:
        return explicit_base_url.rstrip("/"), "cli_arg"
    for env_key in ("INTERVIEWBUDDY_RSI_BASE_URL", "RSI_BASE_URL", "CAREERPILOT_RSI_BASE_URL"):
        env_url = os.environ.get(env_key, "").strip()
        if env_url:
            return env_url.rstrip("/"), f"env:{env_key}"
    cfg = _load_ecs_config(ecs_config_path)
    if cfg is not None:
        icp_filed = cfg.get("icpFiled")
        public_ip = str(cfg.get("publicIp") or "").strip()
        port = cfg.get("port")
        if icp_filed is False and public_ip:
            port_suffix = f":{safe_int(port)}" if safe_int(port) > 0 else ""
            return f"https://{public_ip}{port_suffix}".rstrip("/"), "ecs_config_ip"
        for key in ("base_url", "api_base_url", "url", "domain", "host"):
            val = str(cfg.get(key) or "").strip()
            if val:
                if not val.startswith(("http://", "https://")):
                    val = f"https://{val}"
                return val.rstrip("/"), f"ecs_config:{key}"
    return "http://127.0.0.1:8000", "default_localhost"


def discover_base_url(
    explicit_base_url: str | None = None,
    *,
    ecs_config_path: Path = DEFAULT_ECS_CONFIG_PATH,
) -> str:
    """Resolve target base URL: CLI arg > RSI_BASE_URL / INTERVIEWBUDDY_RSI_BASE_URL > ecs-cloud.local.json > localhost."""
    url, _source = _discover_base_url_with_source(explicit_base_url, ecs_config_path=ecs_config_path)
    return url


def detect_remote_config(
    *,
    explicit_base_url: str | None = None,
    token_env: str = "INTERVIEWBUDDY_OWNER_TOKEN",
    ecs_config_path: Path = DEFAULT_ECS_CONFIG_PATH,
) -> dict[str, Any]:
    """Inspect whether remote pull configuration is present without exposing secret values."""
    base_url, source = _discover_base_url_with_source(explicit_base_url, ecs_config_path=ecs_config_path)
    has_token = _resolve_owner_token(token_env) is not None
    has_explicit_target = source != "default_localhost"
    missing: list[str] = []
    if not has_token:
        missing.append("RSI_OWNER_TOKEN (or INTERVIEWBUDDY_OWNER_TOKEN)")
    if not has_explicit_target:
        missing.append("RSI_BASE_URL (or INTERVIEWBUDDY_RSI_BASE_URL / --base-url / personal/ecs-cloud.local.json)")
    return {
        "configured": has_token and has_explicit_target,
        "base_url": base_url if has_explicit_target else None,
        "resolved_url": base_url,
        "base_url_source": source,
        "has_token": has_token,
        "missing": missing,
    }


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
    insecure = (
        os.environ.get("INTERVIEWBUDDY_RSI_INSECURE_IP")
        or os.environ.get("RSI_INSECURE_IP")
        or os.environ.get("CAREERPILOT_RSI_INSECURE_IP")
        or ""
    ).strip().lower()
    if insecure in {"1", "true", "yes"}:
        return True
    cfg = _load_ecs_config(ecs_config_path)
    if cfg is not None and cfg.get("icpFiled") is False and str(cfg.get("publicIp") or "").strip() == parsed.hostname:
        return True
    return False


def _safe_url_label(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.hostname or "unknown"
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path or "/"
    return f"{parsed.scheme or 'https'}://{host}{port}{path}"


class _NoRedirectHandler(HTTPRedirectHandler):
    """Block 3xx redirects so Owner tokens are never forwarded cross-host or downgraded to plaintext HTTP."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, f"Redirect blocked ({code})", headers, fp)


def _http_json(
    method: str,
    url: str,
    *,
    token: str | None,
    workspace: str | None = None,
    body: Mapping[str, Any] | None = None,
    timeout: int = 30,
    ecs_config_path: Path = DEFAULT_ECS_CONFIG_PATH,
) -> dict[str, Any]:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme {scheme!r}; only http and https are allowed.")
    host = (parsed.hostname or "").lower()
    if token and scheme == "http" and host not in _LOOPBACK_HOSTS:
        raise ValueError("Refusing to transmit owner token over plaintext http:// to a non-loopback host.")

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
    bypass_proxy = host in _LOOPBACK_HOSTS or _is_raw_ip_host(parsed.hostname)
    insecure_ip = _should_use_insecure_ip_tls(url, ecs_config_path=ecs_config_path)
    safe_target = _safe_url_label(url)
    try:
        handlers: list[Any] = [_NoRedirectHandler()]
        if bypass_proxy:
            handlers.append(ProxyHandler({}))
        if insecure_ip:
            handlers.append(HTTPSHandler(context=ssl._create_unverified_context()))
        opener = build_opener(*handlers)
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.strip():
                return {}
            parsed_json = json.loads(raw)
            if not isinstance(parsed_json, dict):
                raise RuntimeError(f"Expected JSON object from {method} {safe_target}, got {type(parsed_json).__name__}")
            return parsed_json
    except HTTPError as exc:
        err_text = ""
        try:
            err_text = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            err_text = ""
        raise RuntimeError(f"HTTP {exc.code} {method} {safe_target}: {redact_text(err_text, max_len=360)}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON response from {method} {safe_target}: {exc.msg}") from exc
    except (URLError, TimeoutError, ssl.SSLError, http.client.HTTPException, OSError) as exc:
        reason = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
        raise RuntimeError(f"Network error {method} {safe_target}: {redact_text(str(reason), max_len=240)}") from exc


http_json = _http_json
resolve_owner_token = _resolve_owner_token
