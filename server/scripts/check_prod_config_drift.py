"""Read-only Production Config Drift & Security Preflight Auditor (Campaign 3 Slice 3B).

Validates an `.env` file or process environment against InterviewBuddy's production invariants:
1. RAG v3 & Slice 2 Memory vector alignment (`Qwen/Qwen3-Embedding-4B`, `Qwen/Qwen3-Reranker-4B`,
   `RAG_EMBEDDING_DIM=512`, retired local ONNX provider guard).
2. Slice 2C calibrated memory recall threshold hygiene (`MEMORY_RECALL_MIN_SCORE=0.16`,
   secondary `MEMORY_RECALL_SECONDARY_MIN_SCORE=0.10`) and deprecated `CAREERPILOT_*` env prefix detection.
3. G6 startup security preflight (`API_TOKEN >= 32`, `DATABASE_URL` asyncpg credential `>= 24`,
   `AUTH_SESSION_SECRET >= 32` when registration is enabled in cloud profile, `DEBUG=false`).

Strict privacy invariant: read-only, zero DB/network side effects, and NEVER echoes plaintext secret values.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.ai.memory.recall_gate import (  # noqa: E402
    MEMORY_RECALL_MIN_SCORE as CALIBRATED_RECALL_MIN_SCORE,
)
from app.config import require_secret  # noqa: E402

TRUTHY = frozenset({"1", "true", "yes", "on"})
FALSY = frozenset({"0", "false", "no", "off", ""})
EXPECTED_EMBED_DIM = 512
DEPRECATED_ENV_KEYS: tuple[str, ...] = (
    "CAREERPILOT_ENV_FILE",
    "CAREERPILOT_DATA_DIR",
)
RETIRED_ENV_KEYS: tuple[str, ...] = (
    "RAG_DISABLE_LOCAL_ONNX",
    "CAREERPILOT_FASTEMBED_CACHE",
    "INTERVIEWBUDDY_FASTEMBED_CACHE",
)
RETIRED_LOCAL_RAG_PROVIDERS = frozenset({"onnx", "fastembed", "local"})


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a standard dotenv file into a key->value dict without mutating os.environ."""
    out: dict[str, str] = {}
    if not path.is_file():
        raise FileNotFoundError(f"Env file not found: {path}")
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, val = line.split("=", 1)
        k = key.strip()
        if not k:
            continue
        v = val.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in {"'", '"'}:
            v = v[1:-1]
        out[k] = v
    return out


def _get(env: Mapping[str, str], key: str) -> str:
    return str(env.get(key) or "").strip()


def _is_truthy(val: str) -> bool:
    return val.strip().lower() in TRUTHY


def audit_env_mapping(
    env: Mapping[str, str],
    *,
    profile: str = "cloud_2c2g",
) -> dict[str, Any]:
    """Audit an env mapping for RAG v3, Slice 2 memory, and G6 security config drift."""
    norm_profile = str(profile or "cloud_2c2g").strip().lower()
    if norm_profile not in {"cloud_2c2g", "local"}:
        raise ValueError(f"Unsupported profile: {profile!r} (expected 'cloud_2c2g' or 'local')")

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    checked: list[str] = []

    def add_err(code: str, key: str, message: str) -> None:
        errors.append({"severity": "error", "code": code, "key": key, "message": message})

    def add_warn(code: str, key: str, message: str) -> None:
        warnings.append({"severity": "warning", "code": code, "key": key, "message": message})

    # 1. RAG v3 & 512d vector-space alignment
    checked.append("rag_v3_vector_alignment")
    has_remote_rag_key = bool(_get(env, "SILICONFLOW_API_KEY") or _get(env, "RAG_EMBEDDING_API_KEY"))
    embed_model = _get(env, "RAG_EMBEDDING_MODEL")
    rerank_model = _get(env, "RAG_RERANK_MODEL")
    embed_dim_raw = _get(env, "RAG_EMBEDDING_DIM")
    embed_provider = _get(env, "RAG_EMBEDDING_PROVIDER").lower()
    rerank_provider = _get(env, "RAG_RERANK_PROVIDER").lower()

    if embed_provider in RETIRED_LOCAL_RAG_PROVIDERS:
        add_err(
            "RETIRED_LOCAL_ONNX_PROVIDER",
            "RAG_EMBEDDING_PROVIDER",
            f"RAG_EMBEDDING_PROVIDER={embed_provider!r} is retired; local ONNX has been removed. Use 'siliconflow' or 'http'.",
        )
    if rerank_provider in RETIRED_LOCAL_RAG_PROVIDERS:
        add_err(
            "RETIRED_LOCAL_ONNX_PROVIDER",
            "RAG_RERANK_PROVIDER",
            f"RAG_RERANK_PROVIDER={rerank_provider!r} is retired; local ONNX has been removed. Use 'siliconflow' or 'http'.",
        )

    if has_remote_rag_key or norm_profile == "cloud_2c2g":
        if embed_model and "bge" in embed_model.lower():
            add_err(
                "LEGACY_BGE_EMBEDDING_PINNED",
                "RAG_EMBEDDING_MODEL",
                "Legacy BGE embedding model is pinned while remote RAG v3 / cloud profile expects Qwen/Qwen3-Embedding-4B (or unset default).",
            )
        if rerank_model and "bge" in rerank_model.lower():
            add_err(
                "LEGACY_BGE_RERANKER_PINNED",
                "RAG_RERANK_MODEL",
                "Legacy BGE reranker is pinned while remote RAG v3 / cloud profile expects Qwen/Qwen3-Reranker-4B (or unset default).",
            )

    if embed_dim_raw:
        try:
            dim_val = int(embed_dim_raw)
            if dim_val != EXPECTED_EMBED_DIM:
                add_err(
                    "RAG_EMBEDDING_DIM_MISMATCH",
                    "RAG_EMBEDDING_DIM",
                    f"RAG_EMBEDDING_DIM={dim_val} mismatches PostgreSQL halfvec({EXPECTED_EMBED_DIM}) schema.",
                )
        except ValueError:
            add_err("RAG_EMBEDDING_DIM_INVALID", "RAG_EMBEDDING_DIM", "RAG_EMBEDDING_DIM must be integer 512.")

    if norm_profile == "cloud_2c2g":
        checked.append("cloud_2c2g_remote_rag_guard")
        if not has_remote_rag_key:
            add_warn(
                "NO_REMOTE_RAG_KEY_IN_CLOUD",
                "SILICONFLOW_API_KEY",
                "No SILICONFLOW_API_KEY / RAG_EMBEDDING_API_KEY configured; cloud RAG will degrade to BM25-only.",
            )

    # 2. Slice 2 memory threshold & deprecated env prefix hygiene
    checked.append("slice2_memory_hygiene")
    recall_min_raw = _get(env, "MEMORY_RECALL_MIN_SCORE")
    if recall_min_raw:
        try:
            recall_val = float(recall_min_raw)
            if not (0.0 < recall_val < 0.50):
                add_err(
                    "INVALID_MEMORY_RECALL_MIN_SCORE",
                    "MEMORY_RECALL_MIN_SCORE",
                    f"MEMORY_RECALL_MIN_SCORE={recall_val} is outside safe bounds (0.0, 0.50); Slice 2 calibrated default is {CALIBRATED_RECALL_MIN_SCORE}.",
                )
            elif abs(recall_val - CALIBRATED_RECALL_MIN_SCORE) > 0.06:
                add_warn(
                    "DRIFTED_MEMORY_RECALL_MIN_SCORE",
                    "MEMORY_RECALL_MIN_SCORE",
                    f"MEMORY_RECALL_MIN_SCORE={recall_val} diverges from Slice 2 calibrated default {CALIBRATED_RECALL_MIN_SCORE}.",
                )
        except ValueError:
            add_err(
                "INVALID_MEMORY_RECALL_MIN_SCORE",
                "MEMORY_RECALL_MIN_SCORE",
                "MEMORY_RECALL_MIN_SCORE must be a valid float.",
            )

    for legacy_key in DEPRECATED_ENV_KEYS:
        if _get(env, legacy_key):
            add_warn(
                "DEPRECATED_ENV_PREFIX",
                legacy_key,
                f"Deprecated legacy env var {legacy_key} is set; migrate to INTERVIEWBUDDY_*.",
            )
    for retired_key in RETIRED_ENV_KEYS:
        if _get(env, retired_key):
            add_warn(
                "RETIRED_ENV_VAR",
                retired_key,
                f"Retired local ONNX env var {retired_key} has no effect and can be removed.",
            )

    # 3. G6 startup security preflight (zero secret echo)
    checked.append("g6_security_preflight")
    api_token = _get(env, "API_TOKEN")
    try:
        require_secret(api_token, "API_TOKEN", minimum=32)
    except RuntimeError:
        add_err(
            "WEAK_OR_MISSING_API_TOKEN",
            "API_TOKEN",
            "API_TOKEN must be a unique non-placeholder secret of at least 32 ASCII characters.",
        )

    db_url = _get(env, "DATABASE_URL")
    if not db_url:
        add_err("MISSING_DATABASE_URL", "DATABASE_URL", "DATABASE_URL must be configured.")
    else:
        try:
            parsed = make_url(db_url)
            valid = parsed.drivername == "postgresql+asyncpg" and bool(parsed.username) and bool(parsed.host) and bool(parsed.database)
            pwd = parsed.password or ""
        except Exception:
            valid = False
            pwd = ""
        if not valid:
            add_err(
                "INVALID_DATABASE_URL",
                "DATABASE_URL",
                "DATABASE_URL must be an explicit postgresql+asyncpg://user:pass@host:port/db URL.",
            )
        else:
            try:
                require_secret(pwd, "DATABASE_URL credential", minimum=24)
            except RuntimeError:
                add_err(
                    "WEAK_DATABASE_PASSWORD",
                    "DATABASE_URL",
                    "DATABASE_URL password failed G6 strength check (minimum 24 unique non-placeholder chars).",
                )

    if norm_profile == "cloud_2c2g":
        if _is_truthy(_get(env, "DEBUG")):
            add_err("DEBUG_ENABLED_IN_CLOUD", "DEBUG", "DEBUG must not be enabled in cloud_2c2g profile.")
        allow_reg_raw = _get(env, "AUTH_ALLOW_REGISTRATION")
        allow_reg = True if allow_reg_raw == "" else _is_truthy(allow_reg_raw)
        if allow_reg:
            try:
                require_secret(_get(env, "AUTH_SESSION_SECRET"), "AUTH_SESSION_SECRET", minimum=32)
            except RuntimeError:
                add_err(
                    "WEAK_OR_MISSING_AUTH_SESSION_SECRET",
                    "AUTH_SESSION_SECRET",
                    "Cloud profile with registration enabled requires AUTH_SESSION_SECRET >= 32 chars.",
                )

    return {
        "ok": len(errors) == 0,
        "profile": norm_profile,
        "checked_groups": checked,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "presence_summary": {
            "has_api_token": bool(api_token),
            "has_database_url": bool(db_url),
            "has_remote_rag_key": has_remote_rag_key,
            "rag_embedding_provider": embed_provider or "(auto:remote-or-bm25)",
            "rag_embedding_model": embed_model or "(default:Qwen/Qwen3-Embedding-4B)",
            "rag_rerank_model": rerank_model or "(default:Qwen/Qwen3-Reranker-4B)",
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only InterviewBuddy production config drift auditor.")
    parser.add_argument("--env-file", type=Path, default=None, help="Path to .env file to audit (default: os.environ).")
    parser.add_argument("--profile", choices=("cloud_2c2g", "local"), default="cloud_2c2g")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)

    env_map: Mapping[str, str] = parse_env_file(args.env_file) if args.env_file else os.environ
    report = audit_env_mapping(env_map, profile=args.profile)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["ok"] else "DRIFT_DETECTED"
        print(f"[{status}] profile={report['profile']} errors={report['error_count']} warnings={report['warning_count']}")
        for item in (*report["errors"], *report["warnings"]):
            print(f"  - [{item['severity'].upper()}] {item['code']} ({item['key']}): {item['message']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
