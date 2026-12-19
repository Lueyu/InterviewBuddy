"""Layer 0: Zero-secret configuration discovery, defensive redaction, and safe HTTP client."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import ssl
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener, urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LEDGER_PATH = REPO_ROOT / "docs" / "rsi" / "ledger.jsonl"
DEFAULT_DEV_CASES_PATH = REPO_ROOT / "server" / "acceptance" / "rsi_regression" / "dev" / "cases.jsonl"
DEFAULT_RUNS_DIR = REPO_ROOT / ".agent-runs" / "rsi"
DEFAULT_BLIND_DIR = REPO_ROOT / "server" / "acceptance" / "rsi_regression" / "blind"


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
    if ecs_config_path.is_file():
        try:
            cfg = json.loads(ecs_config_path.read_text(encoding="utf-8"))
            # Unfiled ICP domains in Mainland China are blocked at SNI; prefer direct HTTPS publicIp:port.
            icp_filed = cfg.get("icpFiled")
            public_ip = str(cfg.get("publicIp") or "").strip()
            port = cfg.get("port")
            if icp_filed is False and public_ip:
                port_suffix = f":{int(port)}" if port else ""
                return f"https://{public_ip}{port_suffix}".rstrip("/"), "ecs_config_ip"
            for key in ("base_url", "api_base_url", "url", "domain", "host"):
                val = str(cfg.get(key) or "").strip()
                if val:
                    if not val.startswith(("http://", "https://")):
                        val = f"https://{val}"
                    return val.rstrip("/"), f"ecs_config:{key}"
        except Exception:
            pass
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


http_json = _http_json
resolve_owner_token = _resolve_owner_token
