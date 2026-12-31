"""Append-only 4-layer developer diagnostics recorder & sensitive-data redactor.

Guarantees:
- Never stores API keys, Bearer tokens, cookies, passwords, or raw auth secrets.
- Every write runs in a short-lived independent transaction and fails safely so
  diagnostic storage errors can NEVER disrupt user requests, exam generation, or billing.
- Rolling retention (30 days / max 5000 rows) keeps storage bounded automatically.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import delete, select

from app import db as app_db
from app.ai.telemetry.error_fingerprint import (
    DEDUP_OUTCOMES,
    DEFAULT_DEDUP_WINDOW_SECONDS,
    FINGERPRINT_DEDUP_CATEGORIES,
    compute_error_fingerprint,
    init_summary_metadata,
    merge_into_existing_row,
    normalize_error_message,
    normalize_error_path,
    record_client_error_batch,
)
from app.models.system_diagnostic import SystemDiagnostic
from app.platform.runtime.failure_signals import FailureCode, record_failure

__all__ = [
    "DEFAULT_DEDUP_WINDOW_SECONDS",
    "compute_error_fingerprint",
    "extract_base_url_host",
    "normalize_error_message",
    "normalize_error_path",
    "record_client_error_batch",
    "record_diagnostic",
    "record_user_action",
    "redact_sensitive_payload",
    "redact_sensitive_text",
    "schedule_api_error_diagnostic",
    "should_record_api_error",
]

MAX_RAW_OUTPUT_BYTES = 65_536
RETENTION_DAYS = 30
RETENTION_MAX_ROWS = 5_000
_PRUNE_INTERVAL_SECONDS = 600.0
_last_prune_mono = 0.0

_NUMERIC_ID_SAFE_KEYS = frozenset({"session_id", "study_session_id"})

_SENSITIVE_KEY_TOKENS = (
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "password",
    "secret",
    "token",
    "credential",
    "private_key",
    "session_id",
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-~+/=]{8,}"), "Bearer [REDACTED]"),
    (re.compile(r"\b(?:cp_dev_live_|ib_dev_|ibd_|ib_mcp_)[A-Za-z0-9_-]{12,}\b"), "ib_tok_[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"), "sk-[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), "AIza[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"), "gh_[REDACTED]"),
    (re.compile(r"(?i)(postgres(?:ql)?(?:\+\w+)?://)[^\s'\"`<>]+"), r"\1[REDACTED_DSN]"),
    (re.compile(r"(?i)(api[_-]?key|secret|password|authorization|cookie)\s*[:=]\s*['\"]?[^\s'\",;}{]{6,}['\"]?"), r"\1=[REDACTED]"),
)

_IGNORED_API_ERROR_PREFIXES = (
    "/healthz",
    "/readyz",
    "/api/v1/auth/me",
    "/api/v1/auth/login",
    "/api/v1/auth/session",
    "/api/v1/telemetry/events",
    "/api/v1/tasks/errors/report",
)


def extract_base_url_host(base_url: str | None) -> str | None:
    raw = str(base_url or "").strip()
    if not raw:
        return None
    try:
        parsed = urlparse(raw)
        if parsed.hostname:
            host = parsed.hostname
            if parsed.port:
                host = f"{host}:{parsed.port}"
            return host[:160]
    except Exception:
        pass
    return None


def redact_sensitive_text(text: str, *, max_bytes: int = MAX_RAW_OUTPUT_BYTES) -> str:
    if not isinstance(text, str):
        text = str(text)
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    encoded = cleaned.encode("utf-8", errors="ignore")
    if len(encoded) <= max_bytes:
        return cleaned
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return truncated + "\n...[TRUNCATED_AT_64KB]"


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().lower()
    if low in {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "reasoning_tokens",
        "max_tokens",
        "output_limit",
        "tokens",
        "token_only",
        "token_delta",
        "billing_mode",
    } or low.endswith("_tokens"):
        return False
    return any(tok in low for tok in _SENSITIVE_KEY_TOKENS)


def redact_sensitive_payload(
    value: Any,
    *,
    max_str_bytes: int = MAX_RAW_OUTPUT_BYTES,
    max_depth: int = 10,
    max_items: int = 120,
) -> Any:
    if max_depth <= 0:
        return "[MAX_DEPTH]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_sensitive_text(value, max_bytes=max_str_bytes)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= max_items:
                out["__truncated_keys__"] = True
                break
            ks = str(k)
            if ks.strip().lower() in _NUMERIC_ID_SAFE_KEYS and (v is None or (isinstance(v, int) and not isinstance(v, bool))):
                out[ks] = v
            elif _is_sensitive_key(ks):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = redact_sensitive_payload(
                    v, max_str_bytes=max_str_bytes, max_depth=max_depth - 1, max_items=max_items
                )
        return out
    if isinstance(value, (list, tuple, set)):
        seq = list(value)
        clipped = seq[:max_items]
        result = [
            redact_sensitive_payload(
                item, max_str_bytes=max_str_bytes, max_depth=max_depth - 1, max_items=max_items
            )
            for item in clipped
        ]
        if len(seq) > max_items:
            result.append(f"...[{len(seq) - max_items} more items truncated]")
        return result
    return redact_sensitive_text(str(value), max_bytes=min(4096, max_str_bytes))


async def _maybe_prune(db) -> None:
    global _last_prune_mono
    now_m = time.monotonic()
    if now_m - _last_prune_mono < _PRUNE_INTERVAL_SECONDS:
        return
    _last_prune_mono = now_m
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=RETENTION_DAYS)
    await db.execute(delete(SystemDiagnostic).where(SystemDiagnostic.created_at < cutoff))
    nth_id = await db.scalar(
        select(SystemDiagnostic.id).order_by(SystemDiagnostic.id.desc()).offset(RETENTION_MAX_ROWS).limit(1)
    )
    if nth_id is not None:
        await db.execute(delete(SystemDiagnostic).where(SystemDiagnostic.id <= nth_id))


async def _record_diagnostic_internal(
    *,
    category: str,
    outcome: str,
    severity: str = "info",
    correlation_id: str | None = None,
    workspace_id: int | None = None,
    source_task_id: str | None = None,
    error_code: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    prompt_bundle_version: str | None = None,
    prompt_sha256: str | None = None,
    duration_ms: int | None = None,
    ttft_ms: int | None = None,
    user_action: str | None = None,
    summary: Mapping[str, Any] | None = None,
    repro_payload: Mapping[str, Any] | None = None,
    release_sha: str | None = None,
    experiment_id: int | None = None,
    variant: str | None = None,
    deduplicate: bool = True,
    dedup_window_seconds: int = DEFAULT_DEDUP_WINDOW_SECONDS,
    occurrence_delta: int = 1,
    session_factory: Any | None = None,
) -> tuple[int | None, bool]:
    """Persist or coalesce one redacted diagnostic row inside an isolated transaction."""
    try:
        from app.ai.rsi.context import current_rsi_attribution

        rsi_attr = current_rsi_attribution()
        resolved_release = (release_sha or rsi_attr.release_sha or "")[:40] or None
        resolved_exp_id = experiment_id if experiment_id is not None else rsi_attr.experiment_id
        resolved_variant = (variant or rsi_attr.variant or "")[:16] or None
        clean_cat = str(category)[:32]
        clean_outcome = str(outcome)[:32]
        clean_err_code = str(error_code)[:64] if error_code else None
        from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id

        clean_corr = str(correlation_id or current_correlation_id() or "")[:128] or None
        clean_task_id = str(source_task_id)[:64] if source_task_id else None
        delta = max(1, min(int(occurrence_delta or 1), 50))

        safe_summary_raw = redact_sensitive_payload(dict(summary or {}), max_str_bytes=4096)
        safe_summary = safe_summary_raw if isinstance(safe_summary_raw, dict) else {}
        if not safe_summary.get("otel_trace_id") and (ctx_tid := current_trace_id()):
            safe_summary["otel_trace_id"] = ctx_tid[:64]
        safe_repro_raw = redact_sensitive_payload(dict(repro_payload or {}), max_str_bytes=MAX_RAW_OUTPUT_BYTES)
        safe_repro = safe_repro_raw if isinstance(safe_repro_raw, dict) else {}
        now_utc = dt.datetime.now(dt.timezone.utc)
        now_iso = now_utc.isoformat()
        fp = str(safe_summary.get("fingerprint") or "").strip()[:32] or compute_error_fingerprint(
            category=clean_cat,
            error_code=clean_err_code,
            summary=safe_summary,
            repro_payload=safe_repro,
            release_sha=resolved_release,
            redact_fn=redact_sensitive_text,
        )

        factory = session_factory or app_db.SessionLocal
        async with factory.begin() as db:
            from app.ai.llm.adapter.telemetry_sink import current_eval_context
            from app.models.workspace import Workspace

            is_eval = current_eval_context()
            if not is_eval and workspace_id is not None:
                is_eval = bool(
                    await db.scalar(select(Workspace.is_eval).where(Workspace.id == workspace_id))
                )
            if deduplicate and clean_outcome in DEDUP_OUTCOMES:
                if clean_corr:
                    existing_corr = await db.scalar(
                        select(SystemDiagnostic)
                        .where(
                            SystemDiagnostic.is_eval.is_(is_eval),
                            SystemDiagnostic.correlation_id == clean_corr,
                            SystemDiagnostic.outcome == clean_outcome,
                        )
                        .order_by(SystemDiagnostic.id.desc())
                        .limit(1)
                    )
                    if existing_corr is not None and (
                        existing_corr.error_code == clean_err_code
                        or {existing_corr.category, clean_cat}
                        <= {SystemDiagnostic.CATEGORY_API_ERROR, SystemDiagnostic.CATEGORY_CLIENT_ERROR}
                    ):
                        merge_into_existing_row(
                            existing_corr,
                            now_utc=now_utc,
                            now_iso=now_iso,
                            fingerprint=fp,
                            workspace_id=workspace_id,
                            correlation_id=clean_corr,
                            source_task_id=clean_task_id,
                            safe_summary=safe_summary,
                            safe_repro=safe_repro,
                            occurrence_delta=delta,
                            increment_count=False,
                        )
                        return int(existing_corr.id), True

                if clean_task_id:
                    existing_task = await db.scalar(
                        select(SystemDiagnostic)
                        .where(
                            SystemDiagnostic.is_eval.is_(is_eval),
                            SystemDiagnostic.source_task_id == clean_task_id,
                            SystemDiagnostic.category == clean_cat,
                            SystemDiagnostic.outcome == clean_outcome,
                        )
                        .order_by(SystemDiagnostic.id.desc())
                        .limit(1)
                    )
                    if existing_task is not None:
                        merge_into_existing_row(
                            existing_task,
                            now_utc=now_utc,
                            now_iso=now_iso,
                            fingerprint=fp,
                            workspace_id=workspace_id,
                            correlation_id=clean_corr,
                            source_task_id=clean_task_id,
                            safe_summary=safe_summary,
                            safe_repro=safe_repro,
                            occurrence_delta=delta,
                            increment_count=True,
                        )
                        return int(existing_task.id), True

                if clean_cat in FINGERPRINT_DEDUP_CATEGORIES and dedup_window_seconds > 0:
                    window_start = now_utc - dt.timedelta(seconds=dedup_window_seconds)
                    fp_stmt = select(SystemDiagnostic).where(
                        SystemDiagnostic.is_eval.is_(is_eval),
                        SystemDiagnostic.category == clean_cat,
                        SystemDiagnostic.outcome == clean_outcome,
                        SystemDiagnostic.created_at >= window_start,
                        SystemDiagnostic.summary["fingerprint"].astext == fp,
                    )
                    fp_stmt = (
                        fp_stmt.where(SystemDiagnostic.release_sha.is_(None))
                        if resolved_release is None
                        else fp_stmt.where(SystemDiagnostic.release_sha == resolved_release)
                    )
                    existing_fp = await db.scalar(fp_stmt.order_by(SystemDiagnostic.id.desc()).limit(1))
                    if existing_fp is not None:
                        merge_into_existing_row(
                            existing_fp,
                            now_utc=now_utc,
                            now_iso=now_iso,
                            fingerprint=fp,
                            workspace_id=workspace_id,
                            correlation_id=clean_corr,
                            source_task_id=clean_task_id,
                            safe_summary=safe_summary,
                            safe_repro=safe_repro,
                            occurrence_delta=delta,
                            increment_count=True,
                        )
                        return int(existing_fp.id), True

            enriched_summary = init_summary_metadata(
                safe_summary,
                fingerprint=fp,
                now_iso=now_iso,
                workspace_id=workspace_id,
                correlation_id=clean_corr,
                source_task_id=clean_task_id,
                occurrence_delta=delta,
            )
            row = SystemDiagnostic(
                created_at=now_utc,
                category=clean_cat,
                outcome=clean_outcome,
                severity=str(severity)[:16],
                correlation_id=clean_corr,
                workspace_id=workspace_id,
                is_eval=is_eval,
                source_task_id=clean_task_id,
                error_code=clean_err_code,
                provider=(str(provider)[:64] if provider else None),
                model=(str(model)[:120] if model else None),
                base_url_host=extract_base_url_host(base_url),
                prompt_bundle_version=(str(prompt_bundle_version)[:80] if prompt_bundle_version else None),
                prompt_sha256=(str(prompt_sha256)[:64] if prompt_sha256 else None),
                release_sha=resolved_release,
                experiment_id=resolved_exp_id,
                variant=resolved_variant,
                duration_ms=int(duration_ms) if isinstance(duration_ms, (int, float)) else None,
                ttft_ms=int(ttft_ms) if isinstance(ttft_ms, (int, float)) else None,
                user_action=(str(user_action)[:32] if user_action else None),
                user_action_at=now_utc if user_action else None,
                summary=enriched_summary,
                repro_payload=safe_repro,
            )
            db.add(row)
            await db.flush()
            diag_id = int(row.id)
            await _maybe_prune(db)
            return diag_id, False
    except Exception:
        record_failure(FailureCode.DIAGNOSTIC_WRITE)
        return None, False


async def record_diagnostic(**kwargs: Any) -> int | None:
    """Persist one redacted 4-layer diagnostic row inside an isolated transaction (with dedup)."""
    diag_id, _ = await _record_diagnostic_internal(**kwargs)
    return diag_id


async def record_user_action(
    source_task_id: str,
    action: str,
    *,
    workspace_id: int | None = None,
    fallback_snapshot: Mapping[str, Any] | None = None,
) -> int | None:
    """Attach a user disposal action to an existing diagnostic, or archive from fallback_snapshot."""
    if not source_task_id:
        return None
    try:
        now_utc = dt.datetime.now(dt.timezone.utc)
        clean_tid = str(source_task_id)[:64]
        corr_id = (
            str(fallback_snapshot.get("correlation_id") or "").strip()[:128]
            if isinstance(fallback_snapshot, Mapping)
            else ""
        )
        async with app_db.SessionLocal.begin() as db:
            row = await db.scalar(
                select(SystemDiagnostic)
                .where(SystemDiagnostic.source_task_id == clean_tid)
                .order_by(SystemDiagnostic.id.desc())
                .limit(1)
            )
            if row is None:
                row = await db.scalar(
                    select(SystemDiagnostic)
                    .where(SystemDiagnostic.summary["sample_task_ids"].contains([clean_tid]))
                    .order_by(SystemDiagnostic.id.desc())
                    .limit(1)
                )
            if row is None and corr_id:
                row = await db.scalar(
                    select(SystemDiagnostic)
                    .where(SystemDiagnostic.correlation_id == corr_id)
                    .order_by(SystemDiagnostic.id.desc())
                    .limit(1)
                )
            if row is not None:
                clean_action = str(action)[:32]
                row.user_action = clean_action
                row.user_action_at = now_utc
                cur_summary = dict(row.summary) if isinstance(row.summary, dict) else {}
                action_counts = dict(cur_summary.get("user_action_counts") or {})
                action_counts[clean_action] = int(action_counts.get(clean_action) or 0) + 1
                cur_summary["user_action_counts"] = action_counts
                row.summary = cur_summary
                return int(row.id)
        if fallback_snapshot is not None:
            snap = dict(fallback_snapshot)
            return await record_diagnostic(
                category=str(snap.get("category") or SystemDiagnostic.CATEGORY_EXAM_GENERATION),
                outcome=str(snap.get("outcome") or SystemDiagnostic.OUTCOME_FAILED),
                severity=str(snap.get("severity") or "error"),
                correlation_id=snap.get("correlation_id"),
                workspace_id=workspace_id if workspace_id is not None else snap.get("workspace_id"),
                source_task_id=source_task_id,
                error_code=snap.get("error_code"),
                provider=snap.get("provider"),
                model=snap.get("model"),
                base_url=snap.get("base_url"),
                prompt_bundle_version=snap.get("prompt_bundle_version"),
                prompt_sha256=snap.get("prompt_sha256"),
                duration_ms=snap.get("duration_ms"),
                ttft_ms=snap.get("ttft_ms"),
                user_action=action,
                summary=snap.get("summary") if isinstance(snap.get("summary"), Mapping) else {},
                repro_payload=snap.get("repro_payload") if isinstance(snap.get("repro_payload"), Mapping) else {},
            )
        return None
    except Exception:
        record_failure(FailureCode.DIAGNOSTIC_WRITE)
        return None


def should_record_api_error(path: str, status: int, error_code: str | None) -> bool:
    if status < 400:
        return False
    clean_path = str(path or "").strip()
    if not clean_path.startswith("/api/"):
        return False
    if any(clean_path.startswith(prefix) for prefix in _IGNORED_API_ERROR_PREFIXES):
        return False
    if status in (401, 403, 404) and error_code in (None, "UNAUTHORIZED", "FORBIDDEN", "NOT_FOUND", "HTTP_ERROR"):
        return False
    return True


_BACKGROUND_DIAG_TASKS: set[asyncio.Task[Any]] = set()


def schedule_api_error_diagnostic(
    *,
    path: str,
    method: str,
    status: int,
    error_code: str | None,
    correlation_id: str | None,
    error_obj: Mapping[str, Any] | None,
    workspace_id: int | None = None,
    context: Mapping[str, Any] | None = None,
) -> None:
    """Fire-and-forget safe archiving of structured API errors into system_diagnostics."""
    if not should_record_api_error(path, status, error_code):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if loop.is_closed():
        return

    ctx = dict(context or {})
    task = loop.create_task(
        record_diagnostic(
            category=SystemDiagnostic.CATEGORY_API_ERROR,
            outcome=SystemDiagnostic.OUTCOME_FAILED,
            severity="error" if status >= 500 else "warning",
            correlation_id=correlation_id,
            workspace_id=workspace_id,
            error_code=error_code or f"HTTP_{status}",
            provider=ctx.get("provider"),
            model=ctx.get("model"),
            base_url=ctx.get("base_url"),
            summary={
                "http_status": status,
                "request_path": path[:200],
                "http_method": method[:12],
                "message": (error_obj or {}).get("message") if isinstance(error_obj, Mapping) else None,
            },
            repro_payload={
                "input": {"method": method, "path": path, "context": ctx},
                "error": dict(error_obj or {}) if isinstance(error_obj, Mapping) else {},
            },
        )
    )
    _BACKGROUND_DIAG_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_DIAG_TASKS.discard)
