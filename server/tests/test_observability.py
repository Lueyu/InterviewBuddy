"""G1 / wave 0: structured JSON logging, rotation, unified X-Request-ID and 3-point correlation.

Covers:
1. Pure unit checks for structlog + foreign stdlib JSON formatting, caplog compatibility,
   RotatingFileHandler size-based rollover, and safe ID validation.
2. Default anti-reflection mode (``trust_request_id_header=False``, preserving E3/F7) vs
   explicit trusted-proxy mode (``trust_request_id_header=True``).
3. Unified ``X-Request-ID`` == error envelope ``request_id`` + SSE stream header propagation.
4. End-to-end 3-point correlation (HTTP ``X-Request-ID`` == worker/background JSON log ==
   PostgreSQL ``AgentMetric.correlation_id``) across ``study_chat``, ``assessment_worker``,
   and ``project_worker`` using isolated PostgreSQL + controlled ``MockTransport`` (zero network).
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import logging.handlers
import re
import runpy
from contextlib import redirect_stderr
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import structlog
from credential_fixtures import enroll_token
from model_transport_fixtures import install_model_transport
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_llm_stream_transport import DONE, Body, event, frame

from app.ai.telemetry import http_middleware as obs
from app.config import Settings, get_settings
from app.db import get_session
from app.models import AgentMetric, Exam, Project, Question, Skill
from app.models.private_model import PrivateModelCall
from app.models.study_chat import StudyMessage
from app.domains.assessment import jobs as assessment_jobs
from app.domains.assessment import worker as assessment_worker
from app.domains.project import runtime_cfg as project_autopilot_config
from app.domains.project.sources import _ensure_codekit; _ensure_codekit()
from codekit import autopilot as project_autopilot_engine
from app.domains.project import jobs as project_jobs
from app.ai.llm import adapter as llm
from app.ai.llm import billing as private_model_billing
from app.domains.study import chat as study_worker
from app.ai.llm.billing import BillingScope

SYNTHETIC_CFG = {
    "provider": "synthetic",
    "base_url": "https://g1-observability.invalid/v1",
    "model": "g1-model",
    "api_key": "synthetic-secret-key",
}


@pytest.fixture
def restored_logging():
    """Undo configure_logging()'s root/structlog mutations after each test."""
    root = logging.getLogger()
    handlers_before = list(root.handlers)
    level_before = root.level
    configured_before = obs._configured
    yield
    for handler in list(root.handlers):
        if handler not in handlers_before:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level_before)
    obs._configured = configured_before
    structlog.reset_defaults()


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, log_file="", log_level="INFO", **overrides)


def _run_asgi(
    middleware_cls,
    headers,
    *,
    path="/api/v1/healthz",
    method="GET",
    body=b"{}",
    middleware_kwargs=None,
):
    """Drive a pure-ASGI middleware; return (status, response headers, state)."""
    messages = []
    state = {}

    async def receive_obj():
        return {"type": "http.request", "body": body, "more_body": False}

    async def downstream(scope, receive, send):
        state["receive_is_same"] = receive is receive_obj
        state["scope_request_id"] = scope.get("state", {}).get("request_id")
        state["ctx_correlation_id"] = obs.current_correlation_id()
        state["ctx_trace_id"] = obs.current_trace_id()
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"token=secret&q=private",
        "root_path": "",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    mw = middleware_cls(downstream, **(middleware_kwargs or {}))
    asyncio.run(mw(scope, receive_obj, send))
    start = next(message for message in messages if message["type"] == "http.response.start")
    response_headers = {key.decode().lower(): value.decode() for key, value in start["headers"]}
    return start["status"], response_headers, state


def test_safe_id_filter_and_context_binding():
    assert obs._accepted_id("abc-123.X_Y:z", generate=False) == "abc-123.X_Y:z"
    assert obs._accepted_id(" spaced ", generate=False) == "spaced"
    assert obs._accepted_id("has space", generate=False) == ""
    assert obs._accepted_id("'; DROP TABLE", generate=False) == ""
    assert obs._accepted_id("a" * 129, generate=False) == ""
    assert re.fullmatch(r"[a-f0-9]{32}", obs._accepted_id(None, generate=True))

    assert obs.current_correlation_id() == ""
    with obs.bind_correlation_context("corr-outer", "trace-outer"):
        assert obs.current_correlation_id() == "corr-outer"
        assert obs.current_trace_id() == "trace-outer"
        with obs.bind_correlation_context("unsafe value!", "bad trace!"):
            assert obs.current_correlation_id() == ""
            assert obs.current_trace_id() == ""
        assert obs.current_correlation_id() == "corr-outer"
    assert obs.current_correlation_id() == ""
    assert obs.current_trace_id() == ""


def test_default_mode_mints_server_id_and_never_reflects_caller_headers(restored_logging):
    buffer = io.StringIO()
    with redirect_stderr(buffer):
        obs.configure_logging(_settings(), force=True)
        status, headers, state = _run_asgi(
            obs.RequestContextMiddleware,
            [("X-Request-ID", "untrusted-caller-id"), ("X-Trace-ID", "untrusted-trace")],
        )
    assert status == 204
    minted = headers["x-request-id"]
    assert minted != "untrusted-caller-id"
    assert re.fullmatch(r"[a-f0-9]{32}", minted)
    assert state["scope_request_id"] == minted
    assert state["ctx_correlation_id"] == minted
    assert state["ctx_trace_id"] == ""
    assert "untrusted-caller-id" not in buffer.getvalue()
    assert "untrusted-trace" not in buffer.getvalue()


def test_trusted_proxy_mode_accepts_safe_headers_and_regenerates_unsafe():
    status, headers, state = _run_asgi(
        obs.RequestContextMiddleware,
        [("X-Request-ID", "caller-id-42"), ("X-Trace-ID", "trace-from-upstream")],
        middleware_kwargs={"trust_request_id_header": True},
    )
    assert status == 204
    assert headers["x-request-id"] == "caller-id-42"
    assert state["scope_request_id"] == "caller-id-42"
    assert state["ctx_correlation_id"] == "caller-id-42"
    assert state["ctx_trace_id"] == "trace-from-upstream"

    for bad_header in ([], [("X-Request-ID", "bad id with spaces")], [("X-Request-ID", "x" * 129)]):
        _, bad_headers, bad_state = _run_asgi(
            obs.RequestContextMiddleware,
            bad_header,
            middleware_kwargs={"trust_request_id_header": True},
        )
        assert re.fullmatch(r"[a-f0-9]{32}", bad_headers["x-request-id"])
        assert bad_state["scope_request_id"] == bad_headers["x-request-id"]


def test_middleware_never_reads_the_request_body():
    _, _, state = _run_asgi(obs.RequestContextMiddleware, [], body=b'{"request_id":"client-idem-99"}')
    assert state["receive_is_same"] is True


def test_json_logging_binds_context_for_structlog_and_stdlib_without_clobbering_caplog(
    restored_logging, caplog
):
    buffer = io.StringIO()
    with redirect_stderr(buffer), caplog.at_level(logging.INFO):
        obs.configure_logging(_settings(), force=True)
        with obs.bind_correlation_context("corr-1", "trace-1"):
            structlog.get_logger("interviewbuddy.test").info("sample.event", answer=42)
            logging.getLogger("legacy.stdlib").warning("legacy message %s", "arg")

    events = [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]
    by_event = {ev["event"]: ev for ev in events}

    assert "sample.event" in by_event
    assert "legacy message arg" in by_event
    for ev in by_event.values():
        assert ev["correlation_id"] == "corr-1"
        assert ev["trace_id"] == "trace-1"
        assert ev["level"] in {"info", "warning"}
        assert "timestamp" in ev
        assert "logger" in ev
    assert by_event["sample.event"]["answer"] == 42
    assert "legacy message arg" in caplog.text


def test_access_log_is_json_and_leaks_no_sensitive_fields(restored_logging):
    buffer = io.StringIO()
    with redirect_stderr(buffer):
        obs.configure_logging(_settings(), force=True)
        _run_asgi(
            obs.RequestContextMiddleware,
            [("X-Request-ID", "server-corr-7")],
            path="/api/v1/study/chat",
            method="POST",
            body=b'{"request_id":"client-idem-99","api_key":"secret"}',
            middleware_kwargs={"trust_request_id_header": True},
        )

    events = [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]
    access = next(ev for ev in events if ev["event"] == "http.request.completed")

    assert access["method"] == "POST"
    assert access["path"] == "/api/v1/study/chat"
    assert access["status"] == 204
    assert isinstance(access["duration_ms"], (int, float))
    assert access["correlation_id"] == "server-corr-7"
    assert access["trace_id"] == ""
    for forbidden in ("query", "token", "secret", "api_key", "request_id", "body", "headers"):
        assert forbidden not in access


def test_configure_logging_is_idempotent(restored_logging):
    settings = _settings()
    obs.configure_logging(settings, force=True)
    root = logging.getLogger()
    installed = sum(1 for h in root.handlers if getattr(h, "_interviewbuddy_handler", False))
    obs.configure_logging(settings)
    assert sum(1 for h in root.handlers if getattr(h, "_interviewbuddy_handler", False)) == installed


def test_rotating_file_handler_rotates_by_size_and_emits_json(tmp_path, restored_logging):
    target = tmp_path / "nested" / "interviewbuddy.log"
    settings = Settings(
        _env_file=None,
        log_file=str(target),
        log_level="INFO",
        log_max_bytes=512,
        log_backup_count=2,
    )
    obs.configure_logging(settings, force=True)
    with obs.bind_correlation_context("rotate-corr-1"):
        for idx in range(30):
            structlog.get_logger("interviewbuddy.rotate").info(
                "rotation.probe", seq=idx, padding="x" * 64
            )
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.handlers.RotatingFileHandler):
            handler.flush()

    assert target.is_file()
    assert (tmp_path / "nested" / "interviewbuddy.log.1").is_file()
    assert (tmp_path / "nested" / "interviewbuddy.log.2").is_file()
    assert not (tmp_path / "nested" / "interviewbuddy.log.3").exists()

    lines = [
        json.loads(line)
        for path in (target, tmp_path / "nested" / "interviewbuddy.log.1")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert lines
    assert all(item["correlation_id"] == "rotate-corr-1" for item in lines)


@pytest.mark.asyncio
async def test_unified_request_id_matches_error_envelope_and_sse_headers(db_session, monkeypatch):
    from starlette.responses import StreamingResponse

    app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "app" / "main.py"))["app"]

    @app.get("/api/v1/__g1/boom")
    async def boom():
        raise RuntimeError("G1_INTERNAL_SECRET")

    @app.get("/api/v1/__g1/sse")
    async def sse():
        corr_inside = obs.current_correlation_id()

        async def chunks():
            yield f"data: {corr_inside}\n\n".encode()

        return StreamingResponse(chunks(), media_type="text/event-stream")

    monkeypatch.setattr(get_settings(), "trust_request_id_header", True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://g1.test") as client:
        err = await client.get("/api/v1/__g1/boom", headers={"X-Request-ID": "corr-err-500"})
        assert err.status_code == 500
        assert err.headers["X-Request-ID"] == "corr-err-500"
        assert err.json()["request_id"] == "corr-err-500"
        assert "G1_INTERNAL_SECRET" not in err.text

        unauth = await client.get("/api/v1/ops/http-errors", headers={"X-Request-ID": "corr-err-401"})
        assert unauth.status_code == 401
        assert unauth.headers["X-Request-ID"] == "corr-err-401"
        assert unauth.json()["request_id"] == "corr-err-401"

        stream_resp = await client.get("/api/v1/__g1/sse", headers={"X-Request-ID": "corr-sse-200"})
        assert stream_resp.status_code == 200
        assert stream_resp.headers["X-Request-ID"] == "corr-sse-200"
        assert stream_resp.text == "data: corr-sse-200\n\n"


def _configure_metered_llm(monkeypatch, factory):
    """Wire isolated DB SessionLocal + synthetic pricing so _record_metric writes real rows."""
    import app.db

    monkeypatch.setattr(app.db, "SessionLocal", factory)
    monkeypatch.setattr(private_model_billing, "SessionLocal", factory)
    monkeypatch.setattr(study_worker, "SessionLocal", factory)
    monkeypatch.setattr(study_worker, "_EXECUTION_SLOTS", None)
    monkeypatch.setattr(study_worker, "_WAITING_GENERATIONS", 0)

    priced_settings = get_settings().model_copy(
        update={
            "log_file": "",
            "log_level": "INFO",
            "private_llm_daily_budget_cny": "5.0",
            "private_llm_prices": [
                {
                    "provider": SYNTHETIC_CFG["provider"],
                    "base_url": SYNTHETIC_CFG["base_url"],
                    "model": SYNTHETIC_CFG["model"],
                    "input_cny_per_million": "1",
                    "output_cny_per_million": "2",
                }
            ],
        }
    )
    monkeypatch.setattr(private_model_billing, "get_settings", lambda: priced_settings)
    monkeypatch.setattr(llm, "get_settings", lambda: priced_settings)
    monkeypatch.setattr(study_worker, "get_settings", lambda: priced_settings)
    return priced_settings


@pytest.mark.asyncio
async def test_e2e_three_point_correlation_trusted_proxy_study_chat(
    db_session, test_workspace, monkeypatch, restored_logging
):
    """Trusted proxy mode: X-Request-ID: corr-e2e-check-42 flows to header, worker JSON log, and AgentMetric."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    async with factory.begin() as clean_db:
        await clean_db.execute(delete(PrivateModelCall))
        await clean_db.execute(delete(AgentMetric))

    priced = _configure_metered_llm(monkeypatch, factory)
    priced.trust_request_id_header = True
    monkeypatch.setattr(get_settings(), "trust_request_id_header", True)

    async def fake_llm_cfg(*_args, **_kwargs):
        return {**SYNTHETIC_CFG, "source": "byok"}

    monkeypatch.setattr(study_worker, "get_llm_config", fake_llm_cfg)
    monkeypatch.setattr(study_worker.AgentAdapter, "_effective_for_workspace", fake_llm_cfg)

    def stream_dispatch(_request):
        stream_body = Body(
            [
                frame("全链路关联测试通过。"),
                frame(finish="stop"),
                event({"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}}),
                DONE,
            ]
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream_body)

    install_model_transport(monkeypatch, httpx.MockTransport(stream_dispatch))

    app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "app" / "main.py"))["app"]
    token = "synthetic-g1-" + uuid4().hex
    await enroll_token(db_session, token, test_workspace.slug)
    await db_session.commit()

    async def override_db():
        async with factory() as s:
            yield s

    monkeypatch.setitem(app.dependency_overrides, get_session, override_db)

    log_buffer = io.StringIO()
    with redirect_stderr(log_buffer):
        obs.configure_logging(_settings(), force=True)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://g1-e2e.test",
            headers={"X-Api-Token": token},
        ) as client:
            created = await client.post("/api/v1/study/sessions", json={})
            assert created.status_code == 201, created.text
            sid = created.json()["id"]

            resp = await client.post(
                f"/api/v1/study/sessions/{sid}/messages",
                json={"request_id": "idem-client-key-1", "content": "解释全链路关联 ID 的作用"},
                headers={"X-Request-ID": "corr-e2e-check-42", "X-Trace-ID": "trace-e2e-99"},
            )
            assert resp.status_code == 202, resp.text
            # (1) HTTP response X-Request-ID header
            assert resp.headers["X-Request-ID"] == "corr-e2e-check-42"
            reply_id = resp.json()["assistant_message_id"]

    # Ambient context outside HTTP must be clean.
    assert obs.current_correlation_id() == ""
    assert obs.current_trace_id() == ""

    # (2) Structured JSON log output from background execution
    events = [json.loads(line) for line in log_buffer.getvalue().splitlines() if line.strip()]
    worker_log = next(ev for ev in events if ev.get("event") == "study.reply.finished")
    assert worker_log["correlation_id"] == "corr-e2e-check-42"
    assert worker_log["trace_id"] == "trace-e2e-99"
    assert worker_log["message_id"] == reply_id
    assert worker_log["stage"] == "completed"

    # (3) Persisted StudyMessage trace + PostgreSQL AgentMetric row
    async with factory() as verify_db:
        saved_msg = await verify_db.get(StudyMessage, reply_id)
        assert saved_msg.status == "completed"
        assert saved_msg.coach["trace"]["correlation_id"] == "corr-e2e-check-42"

        metrics = list((await verify_db.scalars(select(AgentMetric).order_by(AgentMetric.id.desc()))).all())
        assert len(metrics) >= 1
        assert metrics[0].correlation_id == "corr-e2e-check-42"
        assert metrics[0].trace_id == "trace-e2e-99"
        assert metrics[0].ok is True


@pytest.mark.asyncio
async def test_e2e_three_point_correlation_default_mode_and_durable_workers(
    db_session, test_workspace, monkeypatch, tmp_path, restored_logging
):
    """Default mode (trust_request_id_header=False): minted server ID spans HTTP, durable workers, and AgentMetric."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    async with factory.begin() as clean_db:
        await clean_db.execute(delete(PrivateModelCall))
        await clean_db.execute(delete(AgentMetric))

    _configure_metered_llm(monkeypatch, factory)
    monkeypatch.setattr(get_settings(), "trust_request_id_header", False)
    monkeypatch.setattr(assessment_worker, "OUTBOX_ROOT", tmp_path / "assessment-outbox")

    async def fake_runtime_cfg(_session, _ws_id, require_consent=True):
        return dict(SYNTHETIC_CFG), {}, {}

    monkeypatch.setattr(assessment_jobs, "runtime_config", fake_runtime_cfg)
    monkeypatch.setattr(assessment_worker, "runtime_config", fake_runtime_cfg)
    monkeypatch.setattr(project_autopilot_config, "runtime_config", fake_runtime_cfg)
    from app.entrypoints.workers import project_worker as project_worker_mod

    monkeypatch.setattr(project_worker_mod, "runtime_config", fake_runtime_cfg)

    def json_dispatch(_request):
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(json_dispatch))

    # Prepare an exam with 1 question and save an answer so HTTP /submit enqueues a ScoringRun.
    async with factory() as seed_db:
        skill = Skill(key=f"g1-skill-{uuid4().hex[:8]}", name="Observability Skill")
        seed_db.add(skill)
        await seed_db.flush()
        q = Question(
            short_code=f"Q-g1-{uuid4().hex[:8]}",
            workspace_id=test_workspace.id,
            title="Explain correlation IDs",
            qtype="mcq",
            topic="observability",
            skill_id=skill.id,
            options=["propagate across workers", "drop on queue"],
            rubric={
                "answer_index": 0,
                "max_points": 5,
                "points": [{"title": "correlation", "keywords": ["propagate"]}],
            },
        )
        seed_db.add(q)
        await seed_db.commit()
        skill_key = skill.key

    app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "app" / "main.py"))["app"]
    token = "synthetic-g1-default-" + uuid4().hex
    await enroll_token(db_session, token, test_workspace.slug)
    await db_session.commit()

    async def override_db():
        async with factory() as s:
            yield s

    monkeypatch.setitem(app.dependency_overrides, get_session, override_db)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://g1-default.test",
        headers={"X-Api-Token": token},
    ) as client:
        exam_resp = await client.post(
            "/api/v1/exams",
            json={"question_count": 1, "skill_key": skill_key, "idempotency_key": f"g1-{uuid4().hex}"},
        )
        assert exam_resp.status_code in (200, 201), exam_resp.text
        exam_id = exam_resp.json()["id"]

        ans_resp = await client.post(
            f"/api/v1/exams/{exam_id}/answers",
            json={"order_no": 1, "choice_index": 0},
        )
        assert ans_resp.status_code == 200, ans_resp.text

        submit_resp = await client.post(
            f"/api/v1/exams/{exam_id}/submit",
            headers={"X-Request-ID": "untrusted-caller-must-not-reflect"},
        )
        assert submit_resp.status_code in (200, 202), submit_resp.text
        # (1) Server-minted X-Request-ID (anti-reflection preserved!)
        minted_corr_id = submit_resp.headers["X-Request-ID"]
        assert minted_corr_id != "untrusted-caller-must-not-reflect"
        assert re.fullmatch(r"[a-f0-9]{32}", minted_corr_id)

    # HTTP scope has completely exited; ContextVar is empty before worker claims from PostgreSQL!
    assert obs.current_correlation_id() == ""

    original_evaluate = assessment_worker.evaluate

    async def evaluate_with_model_call(claim, cfg, repair=None):
        # Trigger a real AgentAdapter.complete call inside the worker step execution
        # so _record_metric captures the worker's bound correlation_id in PostgreSQL.
        await llm.AgentAdapter().complete(
            llm.prompt_messages("system", "score check"),
            cfg=cfg,
            span_name="exam.score",
            billing_scope=BillingScope(claim.workspace_id, f"assessment:{claim.run_id}:step:{claim.step_id}"),
        )
        return await original_evaluate(claim, cfg, repair)

    monkeypatch.setattr(assessment_worker, "evaluate", evaluate_with_model_call)

    worker_log_buf = io.StringIO()
    with redirect_stderr(worker_log_buf):
        obs.configure_logging(_settings(), force=True)
        async with factory() as worker_db:
            claim = await assessment_jobs.claim_step(worker_db, "g1-assessment-worker")
        assert claim is not None
        assert claim.correlation_id == minted_corr_id
        await assessment_worker.execute_claim(claim, "g1-assessment-worker", factory)

        # Also verify project_jobs -> project_worker out-of-request correlation propagation!
        async with factory() as proj_db:
            project = Project(
                workspace_id=test_workspace.id,
                name="G1 Project",
                repo_url="https://github.com/example/g1",
                owner="example",
                repo="g1",
            )
            proj_db.add(project)
            await proj_db.flush()
            with obs.bind_correlation_context("corr-proj-worker-88", "trace-proj-11"):
                proj_run = await project_jobs.enqueue(
                    proj_db,
                    project,
                    request_key=f"g1-proj-{uuid4().hex}",
                    model_config_fingerprint=project_autopilot_config.model_fingerprint(SYNTHETIC_CFG),
                )
            await proj_db.commit()
            assert proj_run.result_meta["correlation_id"] == "corr-proj-worker-88"

        assert obs.current_correlation_id() == ""

        async def fake_execute_stage(stage, stage_input, runtime):
            await llm.AgentAdapter().complete(
                llm.prompt_messages("system", f"stage:{stage}"),
                cfg=runtime.llm_config,
                span_name=f"project.{stage}",
                billing_scope=BillingScope(runtime.workspace_id, f"project:{runtime.project_id}:{stage}"),
            )
            return {"artifact": {"resolved_sha": "abc1234"}, "usage": {"prompt_tokens": 8, "completion_tokens": 4}}

        monkeypatch.setattr(project_autopilot_engine, "execute_stage", fake_execute_stage)
        monkeypatch.setattr(project_worker_mod, "assert_compatible", lambda run, artifacts: None)

        async with factory() as proj_claim_db:
            proj_claim = await project_jobs.claim_step(proj_claim_db, "g1-project-worker")
        assert proj_claim is not None
        assert proj_claim.correlation_id == "corr-proj-worker-88"
        await project_worker_mod.execute_claim(proj_claim, "g1-project-worker", factory)

    # (2) Structured JSON logs from both durable workers carry the exact correlation_ids
    worker_events = [json.loads(line) for line in worker_log_buf.getvalue().splitlines() if line.strip()]
    assess_done = next(ev for ev in worker_events if ev.get("event") == "assessment.step.completed")
    assert assess_done["correlation_id"] == minted_corr_id
    assert "untrusted-caller-must-not-reflect" not in worker_log_buf.getvalue()

    proj_done = next(ev for ev in worker_events if ev.get("event") == "project.step.completed")
    assert proj_done["correlation_id"] == "corr-proj-worker-88"
    assert proj_done["trace_id"] == "trace-proj-11"

    # (3) PostgreSQL AgentMetric rows carry the exact correlation_ids for both workers
    async with factory() as check_db:
        exam_row = await check_db.get(Exam, exam_id)
        assert exam_row is not None
        metrics = list((await check_db.scalars(select(AgentMetric).order_by(AgentMetric.id.asc()))).all())
        by_kind = {m.kind: m for m in metrics}
        assert by_kind["exam.score"].correlation_id == minted_corr_id
        assert by_kind["project.resolve"].correlation_id == "corr-proj-worker-88"
        assert by_kind["project.resolve"].trace_id == "trace-proj-11"
