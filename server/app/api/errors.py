"""HTTP error contract. Correlation IDs belong to transport, never business input."""
import logging
import os
from collections import Counter
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from threading import Lock

from fastapi.exceptions import RequestValidationError
from fastapi.utils import is_body_allowed_for_status_code
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

from app.api.error_catalog import ERROR_CATALOG, build_error_object, summarize_validation_errors
from app.platform.i18n.core import negotiated_language
from app.ai.telemetry.http_middleware import RequestContextMiddleware, current_correlation_id, new_correlation_id

logger = logging.getLogger(__name__)
_CODES = {400: "BAD_REQUEST", 401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND",
          405: "METHOD_NOT_ALLOWED", 409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE",
          422: "VALIDATION_ERROR", 429: "RATE_LIMITED", 500: "INTERNAL_ERROR",
          502: "BAD_GATEWAY", 503: "SERVICE_UNAVAILABLE", 504: "GATEWAY_TIMEOUT"}


def request_id(scope) -> str:
    state = scope.setdefault("state", {})
    if "request_id" not in state:
        state["request_id"] = current_correlation_id() or new_correlation_id()
    return state["request_id"]


def _is_public_scope(scope) -> bool:
    app = scope.get("app") if isinstance(scope, dict) else None
    state = getattr(app, "state", None)
    return bool(getattr(state, "error_exposure_public", False))


def _parse_retry_after(headers, fallback=None) -> int | None:
    if isinstance(fallback, int) and fallback > 0:
        return fallback
    if not headers:
        return None
    for key, value in headers.items():
        if str(key).lower() == "retry-after":
            try:
                parsed = int(str(value).strip())
                return parsed if parsed > 0 else None
            except ValueError:
                return None
    return None


def error_payload(
    scope,
    status: int,
    detail,
    *,
    headers=None,
    error_code: str | None = None,
    context: dict | None = None,
    retry_after: int | None = None,
) -> dict:
    code = _CODES.get(status, "HTTP_ERROR")
    lang = negotiated_language(Headers(scope=scope).get("accept-language", ""))
    english = lang == "en"
    public = _is_public_scope(scope)
    req_id = request_id(scope)
    resolved_retry = _parse_retry_after(headers, retry_after)
    ctx = dict(context or {})

    message_override: str | None = None
    structured_code: str | None = error_code

    if status == 500:
        code = "INTERNAL_ERROR"
        structured_code = "INTERNAL_ERROR"
        message = "Internal server error. Please try again later." if english else "服务暂时出错，请稍后重试。"
        detail = {"code": "INTERNAL_ERROR", "message": message}
    elif status == 422 and isinstance(detail, list):
        summary, fields = summarize_validation_errors(detail, english=english)
        message = summary
        message_override = summary
        if fields:
            ctx.setdefault("fields", fields)
    elif isinstance(detail, dict):
        code = detail.get("code", code)
        if not structured_code:
            structured_code = code
        if "phase" in detail and "phase" not in ctx:
            ctx["phase"] = detail["phase"]
        if code in ERROR_CATALOG and structured_code in ERROR_CATALOG:
            # Catalog-managed codes render localized messages dynamically per Accept-Language.
            message = ""
        else:
            raw_msg = detail.get("message")
            message = raw_msg if isinstance(raw_msg, str) and raw_msg else ("Request failed." if english else "请求未能完成。")
            message_override = message
    elif isinstance(detail, str) and detail.strip():
        message = detail
        message_override = detail
    else:
        message = "Invalid request." if (status == 422 and english) else (
            "请求参数格式不正确。" if status == 422 else ("Request failed." if english else "请求未能完成。")
        )

    error_obj = build_error_object(
        structured_code or code,
        lang=lang,
        context=ctx,
        public=public,
        retry_after=resolved_retry,
        request_id=None,
        message_override=message_override,
        status=status,
    )
    if not message:
        message = error_obj["message"]
    return {
        "detail": detail,
        "code": code,
        "message": message,
        "request_id": req_id,
        "error": error_obj,
    }


def error_response(
    scope,
    status: int,
    detail,
    headers=None,
    *,
    error_code: str | None = None,
    context: dict | None = None,
    retry_after: int | None = None,
) -> JSONResponse:
    payload = error_payload(
        scope,
        status,
        detail,
        headers=headers,
        error_code=error_code,
        context=context,
        retry_after=retry_after,
    )
    try:
        from app.ai.telemetry.diagnostics import schedule_api_error_diagnostic

        scope_state = scope.get("state")
        ws_id = scope_state.get("workspace_id") if isinstance(scope_state, dict) else getattr(scope_state, "workspace_id", None)
        schedule_api_error_diagnostic(
            path=str(scope.get("path") or ""),
            method=str(scope.get("method") or "GET"),
            status=status,
            error_code=str(payload.get("code") or ""),
            correlation_id=str(payload.get("request_id") or "") or None,
            workspace_id=int(ws_id) if isinstance(ws_id, int) else None,
            error_obj=payload.get("error") if isinstance(payload.get("error"), dict) else None,
            context=context,
        )
    except Exception:
        pass
    return JSONResponse(
        payload,
        status_code=status,
        headers=headers,
    )


async def http_error(request: Request, exc: HTTPException):
    if not is_body_allowed_for_status_code(exc.status_code):
        return Response(status_code=exc.status_code, headers=exc.headers)
    return error_response(
        request.scope,
        exc.status_code,
        exc.detail,
        exc.headers,
        error_code=getattr(exc, "reason_code", None),
        context=getattr(exc, "error_context", None),
        retry_after=getattr(exc, "retry_after", None),
    )


async def validation_error(request: Request, exc: RequestValidationError):
    # Keep FastAPI's list shape/locations/messages, without echoing input or ctx values.
    detail = []
    for item in exc.errors()[:50]:
        kind = str(item.get("type", "validation_error"))[:80]
        location = [part if isinstance(part, int) else str(part)[:80] for part in item.get("loc", ())[:16]]
        message = {
            "missing": "Field required", "int_parsing": "Input should be a valid integer",
            "float_parsing": "Input should be a valid number", "bool_parsing": "Input should be a valid boolean",
            "json_invalid": "Invalid JSON", "string_type": "Input should be a valid string",
            "list_type": "Input should be a valid list", "dict_type": "Input should be a valid dictionary",
        }.get(kind, "Invalid value")
        detail.append({"type": kind, "loc": location, "msg": message})
    return error_response(request.scope, 422, detail)


class ErrorCounts:
    def __init__(self):
        self.started_at = datetime.now(UTC).isoformat()
        self._counts = Counter()
        self._lock = Lock()

    def add(self, category):
        with self._lock:
            self._counts[category] += 1

    def snapshot(self):
        with self._lock:
            counts = dict(self._counts)
            return {"scope": "application_process", "pid": os.getpid(), "started_at": self.started_at,
                    "reset": "process restart", "durable": False, "total": sum(counts.values()), "counts": counts}


class ResponsePhase(Enum):
    BEFORE_START = "before_start"
    STARTED = "started"
    COMPLETED = "completed"


class StreamAborted(RuntimeError):
    """Fixed safe failure for the ASGI server to close an incomplete response."""


class ErrorBoundary:
    def __init__(self, app, *, counts, response_policy):
        self.app = app
        self.counts = counts
        self.response_policy = response_policy

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        phase = ResponsePhase.BEFORE_START
        disconnected = False
        transport_failed = False

        async def observed_receive():
            nonlocal disconnected, transport_failed
            try:
                message = await receive()
            except OSError:
                disconnected = True
                transport_failed = True
                raise
            disconnected |= message["type"] == "http.disconnect"
            return message

        async def observed_send(message):
            nonlocal phase, disconnected, transport_failed
            if message["type"] == "http.response.start":
                phase = ResponsePhase.STARTED
            try:
                await send(message)
            except OSError:
                disconnected = True
                transport_failed = True
                raise
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                phase = ResponsePhase.COMPLETED

        abort_stream = False
        abort_disconnect = False
        send_fallback = False
        try:
            await self.app(scope, observed_receive, observed_send)
        except ClientDisconnect:
            abort_disconnect = True
        except Exception as exc:
            if disconnected:
                abort_disconnect = True
            if not transport_failed:
                # No repr, message, URL, body, headers, traceback text, locals or source lines.
                location = exc.__traceback__
                while location is not None and location.tb_next is not None:
                    location = location.tb_next
                filename = Path(location.tb_frame.f_code.co_filename).name if location else "unknown"
                line = location.tb_lineno if location else 0
                fault_phase = "disconnected" if disconnected else phase.value
                logger.error("http_unexpected_error request_id=%s phase=%s exception_type=%s source=%s line=%d",
                             request_id(scope), fault_phase, type(exc).__name__, filename, line)
                self.counts.add("unexpected_" + fault_phase)
                if not disconnected and phase is ResponsePhase.BEFORE_START:
                    send_fallback = True
                elif not disconnected and phase is ResponsePhase.STARTED:
                    abort_stream = True
            # A completed response (e.g. failing BackgroundTask) is already immutable.
        if send_fallback:
            try:
                detail = {"code": "INTERNAL_ERROR", "message": error_payload(scope, 500, None)["message"]}
                response = self.response_policy(error_response(scope, 500, detail))
                await response(scope, observed_receive, observed_send)
            except (ClientDisconnect, OSError):
                abort_disconnect = True
            except Exception as exc:
                logger.error("http_error_response_failed request_id=%s exception_type=%s",
                             request_id(scope), type(exc).__name__)
                abort_stream = True
        if abort_disconnect:
            raise ClientDisconnect("HTTP client disconnected; request_id=" + request_id(scope))
        if abort_stream:
            # Outside the except block: no original exception context reaches uvicorn.
            raise StreamAborted("HTTP stream aborted; request_id=" + request_id(scope))


class RequestCorrelation(RequestContextMiddleware):
    """Unified correlation middleware delegating to observability.RequestContextMiddleware."""

    def __init__(self, app, *, counts=None, log_requests: bool = True, trust_request_id_header: bool | None = None):
        super().__init__(
            app,
            counts=counts,
            log_requests=log_requests,
            trust_request_id_header=trust_request_id_header,
        )


def install_error_handlers(app, *, public: bool = False):
    app.state.http_error_counts = ErrorCounts()
    app.state.error_exposure_public = bool(public)
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
