"""Structured JSON logging, request correlation and log rotation (G1 / wave 0-B).

Naming contract — do not collapse these three ids
--------------------------------------------------
* ``correlation_id``  the SERVER's per-request correlation id, carried in the
  ``X-Request-ID`` HTTP response header and ``scope["state"]["request_id"]``
  (unified with F7 error envelopes). By default the server always mints a fresh
  ``uuid4().hex`` so untrusted client headers are never reflected (E3/F7 safety
  contract). When ``trust_request_id_header=True`` is explicitly enabled behind
  a trusted reverse proxy, a strictly safe ``X-Request-ID`` is accepted and
  unsafe values are regenerated.
* ``trace_id``        a RESERVED slot for distributed tracing. Never generated
  here; copied from ``X-Trace-ID`` only when ``trust_request_id_header=True``
  and safe, otherwise ``""``.
* ``request_id``      the CLIENT's idempotency key in request bodies (study
  chat, study notes, bank import, public coach, ...). It is deliberately NOT
  read, bound, or logged here: it is business data with different lifetime and
  uniqueness scope, and must never be confused with ``correlation_id``.

Only method, path and status are logged for access records — never query
strings, headers, request bodies or credentials.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import re
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

try:
    import structlog
except ModuleNotFoundError:  # pragma: no cover - stripped-PYTHONPATH subprocess fallback
    structlog = None  # type: ignore[assignment]

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import Settings, get_settings

REQUEST_ID_HEADER = "x-request-id"
TRACE_ID_HEADER = "x-trace-id"
RESPONSE_REQUEST_ID_HEADER = "X-Request-ID"
DEFAULT_LOG_FILE = "logs/interviewbuddy.log"

_SAFE_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SERVER_ROOT = Path(__file__).resolve().parents[3]

_correlation_id: ContextVar[str] = ContextVar("interviewbuddy_correlation_id", default="")
_trace_id: ContextVar[str] = ContextVar("interviewbuddy_trace_id", default="")

_configured = False


def new_correlation_id() -> str:
    """Generate a fresh server-side correlation id (uuid4 hex)."""
    return uuid4().hex


def current_correlation_id() -> str:
    return _correlation_id.get()


def current_trace_id() -> str:
    return _trace_id.get()


def sanitize_correlation_id(raw: str | None) -> str:
    """Return ``raw`` (stripped) only when strictly safe, else ``""``."""
    candidate = (raw or "").strip()
    if candidate and _SAFE_ID.fullmatch(candidate):
        return candidate
    return ""


def _accepted_id(raw: str | None, *, generate: bool) -> str:
    """Accept only a strictly safe id; never let header content into logs."""
    safe = sanitize_correlation_id(raw)
    if safe:
        return safe
    return new_correlation_id() if generate else ""


@contextmanager
def bind_correlation_context(correlation_id: str | None, trace_id: str | None = ""):
    """Bind safe correlation/trace ids into ContextVars for async/worker tasks."""
    corr_token = _correlation_id.set(sanitize_correlation_id(correlation_id))
    trace_token = _trace_id.set(sanitize_correlation_id(trace_id))
    try:
        yield
    finally:
        _correlation_id.reset(corr_token)
        _trace_id.reset(trace_token)


def _add_request_context(logger, method_name, event_dict):
    """Bind the server correlation id and the reserved trace id to every event."""
    event_dict["correlation_id"] = _correlation_id.get()
    event_dict["trace_id"] = _trace_id.get()
    return event_dict


def _pre_chain():
    # Shared by structlog-originated events and foreign stdlib LogRecords, so
    # both render with the same JSON shape. `remove_processors_meta` is left
    # out on purpose: it raises on foreign records (no `_record` key).
    return [
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.format_exc_info,
        _add_request_context,
    ]


class _FallbackJsonFormatter(logging.Formatter):
    """Minimal JSON formatter used only if structlog is absent in a subprocess."""

    def format(self, record: logging.LogRecord) -> str:
        payload = dict(getattr(record, "_structured_fields", None) or {})
        payload.update(
            event=record.getMessage(),
            level=record.levelname.lower(),
            logger=record.name,
            timestamp=datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            correlation_id=_correlation_id.get(),
            trace_id=_trace_id.get(),
        )
        return json.dumps(payload, ensure_ascii=False)


class _FallbackBoundLogger:
    def __init__(self, name: str):
        self._logger = logging.getLogger(name)

    def info(self, event: str, **kw) -> None:
        self._logger.info(event, extra={"_structured_fields": kw})

    def warning(self, event: str, **kw) -> None:
        self._logger.warning(event, extra={"_structured_fields": kw})

    def error(self, event: str, **kw) -> None:
        self._logger.error(event, extra={"_structured_fields": kw})


def get_logger(name: str):
    """Return a structured logger backed by structlog once configured, else stdlib."""
    if structlog is not None and _configured:
        return structlog.get_logger(name)
    return _FallbackBoundLogger(name)


def build_rotating_file_handler(
    log_file: str | Path,
    *,
    max_bytes: int,
    backup_count: int,
) -> logging.handlers.RotatingFileHandler:
    """Create the size-rotating JSON log handler used in production."""
    path = Path(log_file)
    if not path.is_absolute():
        path = _SERVER_ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return logging.handlers.RotatingFileHandler(
        path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
    )


def configure_logging(
    settings: Settings | None = None,
    *,
    force: bool = False,
    log_file: str | None = None,
) -> None:
    """Configure structlog JSON output plus rotating file handler.

    Idempotent by default. Only handlers installed by this function are ever
    removed, so pytest's ``caplog`` handler and third-party handlers are preserved.
    """
    global _configured
    if _configured and not force:
        return
    settings = settings or get_settings()
    if structlog is not None:
        chain = _pre_chain()
        structlog.configure(
            processors=[*chain, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
            logger_factory=structlog.stdlib.LoggerFactory(),
            wrapper_class=structlog.stdlib.BoundLogger,
            cache_logger_on_first_use=False,
        )
        formatter: logging.Formatter = structlog.stdlib.ProcessorFormatter(
            processor=structlog.processors.JSONRenderer(),
            foreign_pre_chain=chain,
        )
    else:  # pragma: no cover
        formatter = _FallbackJsonFormatter()

    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, "_interviewbuddy_handler", False):
            root.removeHandler(existing)
            existing.close()

    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    stream._interviewbuddy_handler = True
    root.addHandler(stream)

    target_file = settings.log_file if log_file is None else log_file
    if target_file:
        try:
            rotating = build_rotating_file_handler(
                target_file,
                max_bytes=settings.log_max_bytes,
                backup_count=settings.log_backup_count,
            )
        except OSError:
            if log_file is not None or target_file != DEFAULT_LOG_FILE:
                raise
        else:
            rotating.setFormatter(formatter)
            rotating._interviewbuddy_handler = True
            root.addHandler(rotating)

    root.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    _configured = True


class RequestContextMiddleware:
    """Bind server correlation ids, count HTTP errors and emit structured access logs.

    Unified with ``app.api.errors`` so ``scope["state"]["request_id"]``,
    ``X-Request-ID`` response headers (including errors and SSE streams),
    ``ContextVar`` logs, and ``AgentMetric`` all share one single server ID.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        counts=None,
        log_requests: bool = True,
        trust_request_id_header: bool | None = None,
    ):
        self.app = app
        self.counts = counts
        self.log_requests = log_requests
        self.trust_request_id_header = trust_request_id_header

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        state = scope.setdefault("state", {})
        existing = sanitize_correlation_id(state.get("request_id"))
        trust_header = (
            get_settings().trust_request_id_header
            if self.trust_request_id_header is None
            else self.trust_request_id_header
        )
        if existing:
            correlation_id = existing
            trace_id = (
                _accepted_id(Headers(scope=scope).get(TRACE_ID_HEADER), generate=False)
                if trust_header
                else current_trace_id()
            )
        elif trust_header:
            headers = Headers(scope=scope)
            correlation_id = _accepted_id(headers.get(REQUEST_ID_HEADER), generate=True)
            trace_id = _accepted_id(headers.get(TRACE_ID_HEADER), generate=False)
        else:
            correlation_id = new_correlation_id()
            trace_id = ""

        state["request_id"] = correlation_id
        status_code = 0
        started = time.perf_counter()
        response_completed_at: float | None = None

        async def send_with_context(message):
            nonlocal status_code, response_completed_at
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)[RESPONSE_REQUEST_ID_HEADER] = correlation_id
                if self.counts is not None and 400 <= status_code <= 599:
                    self.counts.add("http_" + str(status_code))
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False) and response_completed_at is None:
                response_completed_at = time.perf_counter()

        with bind_correlation_context(correlation_id, trace_id):
            try:
                await self.app(scope, receive, send_with_context)
            finally:
                duration_s = max(0.0, (response_completed_at or time.perf_counter()) - started)
                try:
                    from app.ai.telemetry.metrics import normalize_http_path, record_http_request

                    record_http_request(
                        scope.get("method", "GET"),
                        normalize_http_path(scope, status_code=status_code),
                        status_code or 500,
                        duration_s,
                    )
                except Exception:
                    pass
                if self.log_requests:
                    get_logger("interviewbuddy.request").info(
                        "http.request.completed",
                        method=scope.get("method", ""),
                        path=scope.get("path", ""),
                        status=status_code,
                        duration_ms=round(duration_s * 1000, 2),
                    )
