"""InterviewBuddy 后端入口: app 组装 + CORS + lifespan 建表。"""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException

from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.registry import ensure_default_tools_bootstrapped
from app.ai.rag.knowledge_indexer import (
    recover_interrupted_knowledge_jobs,
    shutdown_knowledge_tasks,
)
from app.ai.rsi.overrides import refresh_active_tier1_experiments, run_tier1_override_refresher
from app.ai.telemetry.http_middleware import RequestContextMiddleware, configure_logging, get_logger
from app.api import metrics as metrics_api
from app.api.errors import ErrorBoundary, install_error_handlers
from app.api.input_boundary import JsonInputBoundary
from app.api.rate_limits import ApiRateLimitMiddleware
from app.api.recovery_guard import RecoveryGuardMiddleware
from app.api.security_headers import SecurityHeadersMiddleware
from app.api.v1 import (
    assessment_feedback,
    audio,
    auth,
    bank,
    benchmark,
    captures,
    checkpoints,
    config_actions,
    curation,
    curriculum_author,
    dashboard,
    devices,
    dreaming,
    exams,
    feedback,
    feedback_snapshot,
    knowledge,
    learning,
    learning_feedback,
    library,
    mcp_http,
    memory,
    model_registry,
    observatory,
    onboarding,
    ops,
    ops_eval,
    packs,
    podcasts,
    profile,
    project_analysis,
    project_autopilot,
    project_cards,
    project_dossier,
    projects,
    question_generation,
    rag_settings,
    retest_mappings,
    runtime,
    sandbox,
    settings,
    study_chat,
    study_notes,
    study_practice,
    tasks,
    telemetry,
    tool_invocations,
    trajectories,
    twin,
    voice_companion,
    voice_mock,
)
from app.config import get_settings
from app.db import SessionLocal, engine
from app.domains.assessment.live_tasks import recover_interrupted as recover_live_exam_tasks
from app.domains.assessment.live_tasks import shutdown_active_tasks as shutdown_live_exam_tasks
from app.domains.assessment.local_runner import shutdown_local_grading
from app.domains.devices.install_scripts import (
    build_local_package_tarball,
    get_edge_bundle_manifest,
    render_install_ps1,
    render_install_sh,
)
from app.domains.devices.sandbox_dispatch import run_device_mailbox_wakeup_loop
from app.domains.devices.service import lookup_workspace_devices
from app.domains.podcast.jobs import run_worker as run_podcast_worker
from app.domains.podcast.jobs import shutdown_browser_batches
from app.domains.study.chat import recover_interrupted as recover_study_chat
from app.domains.study.chat import shutdown_active_generations
from app.domains.study.notes import shutdown_local_notes
from app.entrypoints import personal_startup as _personal_startup  # noqa: F401, I001 (preflight before runtime imports)
from app.entrypoints.runtime_assembly import register_runtime_hooks
from app.models import Base  # noqa: F401  (注册全部模型)
from app.platform.i18n.core import LanguageMiddleware
from app.platform.runtime import ensure_oss_local_bootstrap
from app.platform.runtime.capabilities import set_device_lookup_hook
from app.platform.runtime.readiness import readiness_response
from app.platform.runtime.recovery_control import RecoveryBlocked, require_normal
from app.platform.runtime.runtime_probes import run_event_loop_lag_sampler
from app.platform.security.outbound import close_model_clients


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    loop = asyncio.get_running_loop()
    prior_loop_exception_handler = None
    win_exception_handler = None
    if sys.platform == "win32":
        prior_loop_exception_handler = loop.get_exception_handler()

        def _win_loop_exception_handler(target_loop: asyncio.AbstractEventLoop, context: dict) -> None:
            exc = context.get("exception")
            if isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054:
                return
            if prior_loop_exception_handler is not None:
                prior_loop_exception_handler(target_loop, context)
            else:
                target_loop.default_exception_handler(context)

        win_exception_handler = _win_loop_exception_handler
        loop.set_exception_handler(win_exception_handler)

    podcast_worker = None
    rsi_override_refresher = None
    rag_warmup_task = None
    device_mailbox_wakeup_task = None
    event_loop_lag_task = None
    try:
        register_runtime_hooks()
        bootstrapped_reg = ensure_plugins_bootstrapped()
        if bootstrapped_reg is not None:
            ensure_default_tools_bootstrapped()
        set_device_lookup_hook(lookup_workspace_devices)
        get_settings().require_secure_personal_startup()
        # 模型定义用于启动建表；部署入口另以单写 advisory lock 执行版本化 migrations/*.sql。
        async with engine.begin() as conn:
            if getattr(getattr(conn, "dialect", None), "name", None) == "postgresql" and hasattr(conn, "execute"):
                await conn.execute(text("SELECT pg_advisory_xact_lock(2026121402)"))
            await conn.run_sync(Base.metadata.create_all)
        try:
            async with SessionLocal() as rsi_session:
                await refresh_active_tier1_experiments(rsi_session)
                from app.ai.rag.settings_store import load_local_rag_settings_into_runtime

                await load_local_rag_settings_into_runtime(rsi_session)
        except Exception as exc:
            get_logger("interviewbuddy.lifecycle").warning(
                "lifecycle.degraded",
                stage="startup_rsi_refresh",
                reason_code=type(exc).__name__,
            )
        try:
            await ensure_oss_local_bootstrap()
            await require_normal()
        except RecoveryBlocked as exc:
            get_logger("interviewbuddy.lifecycle").warning(
                "lifecycle.recovery_blocked",
                stage="startup_recovery_gate",
                reason_code=getattr(exc, "code", None) or "RECOVERY_QUARANTINED",
            )  # Health remains available, but no recovered work is resumed.
        else:
            await question_generation.recover_interrupted()
            await project_analysis.recover_interrupted()
            await recover_study_chat()
            await recover_live_exam_tasks()
            await recover_interrupted_knowledge_jobs()
            podcast_worker = asyncio.create_task(run_podcast_worker())
            rsi_override_refresher = asyncio.create_task(run_tier1_override_refresher(SessionLocal))
            device_mailbox_wakeup_task = asyncio.create_task(run_device_mailbox_wakeup_loop(SessionLocal))
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                event_loop_lag_task = asyncio.create_task(run_event_loop_lag_sampler(2.0))

            async def _warm_library_indexes() -> None:
                import os as _os

                if _os.environ.get("PYTEST_CURRENT_TEST") or get_settings().database_url.rstrip("/").endswith("_test"):
                    return
                try:
                    def _warm_jieba() -> None:
                        try:
                            import jieba  # type: ignore

                            jieba.initialize()
                        except Exception:
                            pass

                    await asyncio.to_thread(_warm_jieba)
                    await asyncio.sleep(3.0)
                    from sqlalchemy import select as _sa_select

                    from app.ai.rag import sync_workspace_library_chunks
                    from app.models import Workspace

                    async with SessionLocal() as warm_session:
                        ws_ids = list((await warm_session.scalars(_sa_select(Workspace.id).order_by(Workspace.id.asc()).limit(20))).all())
                    for ws_id in ws_ids:
                        async with SessionLocal() as warm_session:
                            await sync_workspace_library_chunks(warm_session, int(ws_id), include_public=True)
                            await warm_session.commit()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    get_logger("interviewbuddy.lifecycle").warning(
                        "lifecycle.degraded",
                        stage="startup_rag_warmup",
                        reason_code=type(exc).__name__,
                    )

            rag_warmup_task = asyncio.create_task(_warm_library_indexes())
        yield
    finally:
        for stage_name, bg_task in (
            ("shutdown_podcast_worker", podcast_worker),
            ("shutdown_rsi_refresher", rsi_override_refresher),
            ("shutdown_rag_warmup", rag_warmup_task),
            ("shutdown_device_mailbox_wakeup", device_mailbox_wakeup_task),
            ("shutdown_event_loop_lag_sampler", event_loop_lag_task),
        ):
            if bg_task is not None:
                bg_task.cancel()
                try:
                    await bg_task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    get_logger("interviewbuddy.lifecycle").warning(
                        "lifecycle.shutdown_degraded",
                        stage=stage_name,
                        reason_code=type(exc).__name__,
                    )
        # A completed note can enqueue its index just as the server is stopping.
        # Drain the producer before cancelling outstanding indexing work.
        try:
            await shutdown_local_notes()
        except Exception as exc:
            get_logger("interviewbuddy.lifecycle").warning(
                "lifecycle.shutdown_degraded", stage="shutdown_local_notes", reason_code=type(exc).__name__,
            )
        shutdown_steps = (
            ("shutdown_podcast_batches", shutdown_browser_batches()),
            ("shutdown_live_exam_tasks", shutdown_live_exam_tasks()),
            ("shutdown_local_grading", shutdown_local_grading()),
            ("shutdown_study_generations", shutdown_active_generations()),
            ("shutdown_knowledge_tasks", shutdown_knowledge_tasks()),
            ("shutdown_mcp_http_managers", mcp_http.shutdown_mcp_http_managers()),
            ("shutdown_bank_import_tasks", bank.shutdown_import_tasks()),
            ("shutdown_question_generation_tasks", question_generation.shutdown_generation_tasks()),
        )
        shutdown_results = await asyncio.gather(*(coro for _, coro in shutdown_steps), return_exceptions=True)
        for (stage_name, _), outcome in zip(shutdown_steps, shutdown_results):
            if isinstance(outcome, BaseException):
                get_logger("interviewbuddy.lifecycle").warning(
                    "lifecycle.shutdown_degraded",
                    stage=stage_name,
                    reason_code=type(outcome).__name__,
                )
        await close_model_clients()
        await engine.dispose()
        if win_exception_handler is not None and loop.get_exception_handler() is win_exception_handler:
            loop.set_exception_handler(prior_loop_exception_handler)


_enable_openapi = os.environ.get("INTERVIEWBUDDY_ENABLE_OPENAPI", "").strip().lower() in ("1", "true", "yes")
app = FastAPI(
    title="InterviewBuddy API",
    version="0.1.0",
    description="Evidence-driven career growth platform for AI engineers",
    docs_url="/api/docs" if _enable_openapi else None,
    redoc_url="/api/redoc" if _enable_openapi else None,
    openapi_url="/api/openapi.json" if _enable_openapi else None,
    lifespan=lifespan,
)

install_error_handlers(app)
from app.platform.runtime.local_byok import LocalByokMiddleware

app.add_middleware(LocalByokMiddleware)
app.add_middleware(JsonInputBoundary)
app.add_middleware(ApiRateLimitMiddleware)
app.add_middleware(RecoveryGuardMiddleware)
app.add_middleware(LanguageMiddleware)
_configured_origin = (get_settings().auth_public_origin or "").strip().rstrip("/")
_allow_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
if _configured_origin and _configured_origin not in _allow_origins:
    _allow_origins.append(_configured_origin)

_CORS_OPTIONS = dict(
    allow_origins=_allow_origins,
    allow_origin_regex=r"http://(?:localhost|127\.0\.0\.1)(?::\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID", "Retry-After", "X-Audio-Format", "X-Audio-Sample-Rate"],
)


def error_response_policy(responder):
    return CORSMiddleware(LanguageMiddleware(responder), **_CORS_OPTIONS)


app.add_middleware(CORSMiddleware, **_CORS_OPTIONS)
app.add_middleware(ErrorBoundary, counts=app.state.http_error_counts, response_policy=error_response_policy)
app.add_middleware(RequestContextMiddleware, counts=app.state.http_error_counts)
app.add_middleware(ops_eval.OpsEvalNoStoreMiddleware)
app.add_middleware(SecurityHeadersMiddleware, static_dir=get_settings().static_dir)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(onboarding.router, prefix="/api/v1")
# 认证在 get_workspace 依赖链内(require_auth), /healthz 开放
for router in (study_chat.router, study_notes.router, study_practice.router, dashboard.router, benchmark.router, profile.router, exams.router, bank.router, learning.router, memory.router, observatory.router, ops.router, settings.router, config_actions.router, projects.router, telemetry.router):
    app.include_router(router, prefix="/api/v1")
app.include_router(podcasts.router, prefix="/api/v1")
app.include_router(library.router, prefix="/api/v1")
app.include_router(knowledge.router, prefix="/api/v1")
app.include_router(question_generation.router, prefix="/api/v1")
app.include_router(project_analysis.router, prefix="/api/v1")
app.include_router(project_autopilot.router, prefix="/api/v1")
app.include_router(project_cards.router, prefix="/api/v1")
app.include_router(project_dossier.router, prefix="/api/v1")
app.include_router(assessment_feedback.router, prefix="/api/v1")
app.include_router(learning_feedback.router, prefix="/api/v1")
app.include_router(retest_mappings.router, prefix="/api/v1")
app.include_router(feedback.router, prefix="/api/v1")
app.include_router(tasks.router, prefix="/api/v1")
app.include_router(curation.router, prefix="/api/v1")
app.include_router(model_registry.router, prefix="/api/v1")
app.include_router(rag_settings.router, prefix="/api/v1")
app.include_router(audio.router, prefix="/api/v1")
app.include_router(tool_invocations.router, prefix="/api/v1")
app.include_router(ops_eval.router, prefix="/api/v1")
app.include_router(feedback_snapshot.router, prefix="/api/v1")
app.include_router(trajectories.router, prefix="/api/v1")
app.include_router(checkpoints.router, prefix="/api/v1")
app.include_router(sandbox.router, prefix="/api/v1")
app.include_router(runtime.router, prefix="/api/v1")
app.include_router(devices.router, prefix="/api/v1")
app.include_router(packs.router, prefix="/api/v1")
app.include_router(captures.router, prefix="/api/v1")
app.include_router(twin.router, prefix="/api/v1")
app.include_router(dreaming.router, prefix="/api/v1")
app.include_router(voice_companion.router, prefix="/api/v1")
app.include_router(voice_mock.router, prefix="/api/v1")
app.include_router(curriculum_author.router, prefix="/api/v1")
app.include_router(mcp_http.router)
app.include_router(metrics_api.router)
register_runtime_hooks()
set_device_lookup_hook(lookup_workspace_devices)


@app.get("/healthz")
async def healthz():
    return {"ok": True, "service": "interviewbuddy-api", "scorer_model": get_settings().scorer_model_version}


@app.get("/readyz")
async def readyz():
    return await readiness_response("interviewbuddy-api")


def _installer_origin(request: Request) -> str:
    configured = (get_settings().auth_public_origin or "").strip().rstrip("/")
    return configured or str(request.base_url).rstrip("/")


@app.api_route("/install.ps1", methods=["GET", "HEAD"], response_class=PlainTextResponse)
async def get_install_ps1(request: Request) -> PlainTextResponse:
    return PlainTextResponse(
        content=render_install_ps1(server_origin=_installer_origin(request)),
        media_type="text/plain; charset=utf-8",
    )


@app.api_route("/install.sh", methods=["GET", "HEAD"], response_class=PlainTextResponse)
async def get_install_sh(request: Request) -> PlainTextResponse:
    return PlainTextResponse(
        content=render_install_sh(server_origin=_installer_origin(request)),
        media_type="text/x-shellscript; charset=utf-8",
    )


@app.api_route("/downloads/interviewbuddy-codekit.tar.gz", methods=["GET", "HEAD"], include_in_schema=False)
async def get_codekit_tarball() -> Response:
    return Response(
        content=build_local_package_tarball("codekit"),
        media_type="application/gzip",
    )


@app.api_route("/downloads/interviewbuddy-cli.tar.gz", methods=["GET", "HEAD"], include_in_schema=False)
async def get_cli_tarball() -> Response:
    return Response(
        content=build_local_package_tarball("cli"),
        media_type="application/gzip",
    )


@app.api_route("/downloads/edge-bundle-manifest.json", methods=["GET", "HEAD"], include_in_schema=False)
async def get_edge_bundle_manifest_endpoint() -> dict[str, object]:
    return get_edge_bundle_manifest()


# 可选静态托管（生产部署：STATIC_DIR 指向前端构建产物目录，如 web/dist）。
# 未设置时行为与本地开发完全一致（不挂载任何静态路由）。
static_dir = get_settings().static_dir
if static_dir:
    _static_root = Path(static_dir).resolve()
    _static_files = StaticFiles(directory=_static_root, check_dir=False)
    _has_assets = (_static_root / "assets").is_dir()

    _SPA_PUBLIC_EXACT = {"", "index.html", "welcome", "docs", "login", "register"}

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa_fallback(request: Request, full_path: str):
        normalized = full_path.strip("/")
        namespace = normalized.partition("/")[0]
        if namespace in ("api", "downloads") or normalized in ("install.ps1", "install.sh", "openapi.json"):
            raise HTTPException(status_code=404, detail="Not Found")

        if normalized not in _SPA_PUBLIC_EXACT and not normalized.startswith("docs/"):
            try:
                return await _static_files.get_response(full_path, request.scope)
            except HTTPException as exc:
                if exc.status_code != 404 or (_has_assets and full_path.startswith("assets/")):
                    raise

        # Revalidate the entrypoint before using its build-specific asset URLs.
        response = await _static_files.get_response("index.html", request.scope)
        response.headers["Cache-Control"] = "no-cache"
        return response
