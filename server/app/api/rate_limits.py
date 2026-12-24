"""ASGI admission boundary using the existing private and registered identities."""
import inspect
import logging
import re

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.routing import Match

from app.api.deps import get_workspace, require_auth, require_local_owner
from app.api.errors import error_response
from app.api.errors import request_id as transport_request_id
from app.config import get_settings
from app.db import SessionLocal
from app.models import Workspace
from app.platform.runtime.rate_limits import admit

logger = logging.getLogger(__name__)

# Generation-capable operations, including deferred work and cached responses.
# GET streams only observe durable results and deliberately do not appear here.
LLM_ROUTES = (
    ("GET", "/learning/tasks/{task_id}/content"),
    ("POST", "/study/sessions/{session_id}/messages"),
    ("POST", "/study/sessions/{session_id}/messages/{message_id}/retry"),
    ("POST", "/study/sessions/{session_id}/interview-question"),
    ("POST", "/study/sessions/{session_id}/note-jobs"),
    ("POST", "/study/sessions/{session_id}/synthesize-note"),
    ("POST", "/study/note-jobs/{job_id}/retry"),
    ("POST", "/study/notes/{note_id}/cards"),
    ("POST", "/study/practices/{practice_id}/answers"),
    ("POST", "/memory/import-dialog"),
    ("POST", "/bank/imports"),
    ("POST", "/bank/imports/upload"),
    ("POST", "/bank/imports/{import_id}/interview-sets"),
    ("POST", "/bank/imports/{import_id}/items/{item_id}/answer"),
    ("POST", "/bank/questions/{short_code}/answer"),
    ("POST", "/bank/imports/{import_id}/items/{item_id}/review"),
    ("POST", "/bank/imports/{import_id}/approve"),
    ("POST", "/projects"),
    ("POST", "/projects/{project_id}/analyses"),
    ("POST", "/question-generation/{task_id}/run"),
    ("POST", "/projects/{project_id}/analyses/{analysis_id}/run"),
    ("POST", "/projects/{project_id}/ai-scan"),
    ("POST", "/projects/{project_id}/reanalyze"),
    ("POST", "/projects/{project_id}/check-updates"),
    ("POST", "/analysis-runs/{run_id}/resume"),
    ("PUT", "/project-autopilot/settings"),
    ("POST", "/exams/{exam_id}/submit"),
    ("POST", "/exams/{exam_id}/rescore"),
    ("POST", "/exams/{exam_id}/shadow-review"),
    ("POST", "/exams/{exam_id}/report/deep"),
    ("POST", "/learning/tasks/{task_id}/help"),
    ("POST", "/learning/activities/{activity_id}/submissions"),
    ("POST", "/learning/submissions/{submission_id}/retry"),
    ("POST", "/learning/activities/{activity_id}/project-submit"),
    ("POST", "/podcasts/import"),
    ("POST", "/podcasts/episodes/{episode_id}/synthesize"),
    ("POST", "/podcasts/episodes/{episode_id}/retry"),
    ("POST", "/career-assets/updates/run"),
    ("POST", "/settings/llm/test"),
    ("POST", "/library/directions"),
    ("POST", "/library/starter"),
    ("POST", "/library/imports/{import_id}/suggest"),
    ("POST", "/coach/threads/{thread_id}/turns"),
    ("POST", "/coach/threads/{thread_id}/turns/{turn_id}/retry"),
    ("POST", "/captures"),
    ("POST", "/captures/screenshots"),
    ("POST", "/study/sessions/{session_id}/import-materials"),
)
_LLM_PATTERNS = [(method, re.compile(re.sub(r"\{[^}]+\}", "[^/]+", path) + "$"))
                 for method, path in LLM_ROUTES]
_DUAL_AUTH_DEPS: dict[tuple[str, str], str] = {
    ("app.api.v1.captures", "_resolve_capture_workspace"): "capture:write",
    ("app.api.v1.project_cards", "_resolve_card_import_target"): "cards:write",
    ("app.api.v1.study_notes", "_resolve_curriculum_import_workspace"): "cards:write",
}


def categories_for(method: str, path: str) -> tuple:
    """Classify private paths and cookie gateway paths with the same route table."""
    path = path.removeprefix("/api/v1").rstrip("/")
    path = path.removeprefix("/native") if path.startswith("/native/") else path
    base = "read" if method in {"GET", "HEAD"} else "write"
    if any(method == verb and pattern.fullmatch(path) for verb, pattern in _LLM_PATTERNS):
        return base, "llm"
    return (base,)


def _dependencies(dependant) -> set:
    return {dependant.call} | {call for child in dependant.dependencies for call in _dependencies(child)}


def _matching_route(routes, scope):
    for candidate in routes:
        if candidate.matches(scope)[0] != Match.FULL:
            continue
        if isinstance(candidate, APIRoute):
            return candidate
        # FastAPI's included-router contexts hold the effective prefix and dependencies.
        if hasattr(candidate, "effective_route_contexts"):
            for route in candidate.effective_route_contexts():
                if route.matches(scope)[0] == Match.FULL:
                    return route
    return None


async def _subject(request: Request, route: APIRoute, session) -> str | None:
    calls = _dependencies(route.dependant)
    dual_scope = next(
        (
            req_scope
            for fn in calls
            if (req_scope := _DUAL_AUTH_DEPS.get((getattr(fn, "__module__", ""), getattr(fn, "__name__", ""))))
        ),
        None,
    )
    if dual_scope is not None:
        auth_hdr = request.headers.get("authorization") or ""
        bearer = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else None
        from app.domains.devices.pairing import DEVICE_TOKEN_PREFIX, authenticate_device_token

        if bearer and bearer.startswith(DEVICE_TOKEN_PREFIX):
            dev = await authenticate_device_token(session, bearer, required_scope=dual_scope, touch_seen=False)
            ws_row = (
                await session.execute(select(Workspace.id, Workspace.is_eval).where(Workspace.id == dev.workspace_id))
            ).one_or_none()
            if ws_row is None:
                raise HTTPException(404, "workspace not found")
            if ws_row[1]:
                return None
            return f"workspace:{ws_row[0]}"
        ws_override = request.app.dependency_overrides.get(get_workspace)
        if ws_override is not None:
            ws = await ws_override() if inspect.iscoroutinefunction(ws_override) else ws_override()
            if getattr(ws, "is_eval", False):
                return None
            return f"workspace:{ws.id}"
        scope = await require_auth(
            request=request,
            authorization=request.headers.get("authorization"),
            x_api_token=request.headers.get("x-api-token"),
        )
        ws = await get_workspace(
            request=request,
            session=session,
            _auth=scope,
            x_workspace=request.headers.get("x-workspace"),
        )
        if getattr(ws, "is_eval", False):
            return None
        return f"workspace:{ws.id}"
    if not calls & {get_workspace, require_auth, require_local_owner}:
        return None
    scope = await require_auth(
        request=request,
        authorization=request.headers.get("authorization"),
        x_api_token=request.headers.get("x-api-token"),
    )
    if require_local_owner in calls and not scope.is_owner:
        raise HTTPException(403, "local owner required")
    if get_workspace in calls:
        ws = await get_workspace(
            request=request,
            session=session,
            _auth=scope,
            x_workspace=request.headers.get("x-workspace"),
        )
        if getattr(ws, "is_eval", False):
            return None
        return f"workspace:{ws.id}"
    if not scope.is_owner:
        ws_row = (
            await session.execute(
                select(Workspace.id, Workspace.is_eval).where(Workspace.id == scope.workspace_id)
            )
        ).one_or_none()
        if ws_row is None:
            raise HTTPException(404, "workspace not found")
        if ws_row[1]:
            return None
        return f"workspace:{ws_row[0]}"
    return scope.subject


class ApiRateLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/v1/") or scope["method"] == "OPTIONS":
            return await self.app(scope, receive, send)
        request = Request(scope, receive=receive)
        request_id = transport_request_id(scope)

        async def identified_send(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        route = _matching_route(scope["app"].router.routes, scope)
        if route is None:
            return await self.app(scope, receive, identified_send)
        categories = categories_for(scope["method"], scope["path"])
        subject = None
        try:
            async with SessionLocal() as session:
                subject = await _subject(request, route, session)
            if subject is not None:
                async with SessionLocal() as session:
                    await admit(session, subject, categories, get_settings().api_rate_limits)
        except HTTPException as exc:
            if exc.status_code == 429:
                logger.info("api_quota_rejected request_id=%s subject=%s categories=%s route=%s retry_after=%s",
                            request_id, subject, categories, route.path, exc.headers["Retry-After"])
            return await error_response(
                scope,
                exc.status_code,
                exc.detail,
                exc.headers,
                error_code=getattr(exc, "reason_code", None),
                context=getattr(exc, "error_context", None),
                retry_after=getattr(exc, "retry_after", None),
            )(scope, receive, identified_send)
        except SQLAlchemyError:
            logger.warning("api_quota_unavailable request_id=%s route=%s", request_id, route.path)
            return await error_response(scope, 503, {"code": "API_QUOTA_UNAVAILABLE"})(scope, receive, identified_send)
        await self.app(scope, receive, identified_send)
