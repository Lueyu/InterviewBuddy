"""Wave 4 G2 Prometheus /metrics exporter, auth boundary & live PG queue gauge tests."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api import rate_limits as gate
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models import Exam, PodcastEpisode, PodcastSource, Project, ProjectAnalysis, ScoringRun, ScoringStep, AnalysisStep, Question
from app.ai.telemetry.metrics import normalize_http_path, record_llm_call
from credential_fixtures import enroll_token


@pytest.mark.asyncio
async def test_g2_metrics_requires_local_owner_and_exposes_http_llm_and_queue_metrics(
    db_session,
    test_workspace,
    secrets_key,
    monkeypatch,
):
    cfg = get_settings()
    owner_token = secrets.token_urlsafe(32)
    monkeypatch.setattr(cfg, "api_token", owner_token)
    await enroll_token(db_session, owner_token)

    ws_token = secrets.token_urlsafe(32)
    await enroll_token(db_session, ws_token, test_workspace.slug)

    q = Question(
        workspace_id=test_workspace.id,
        short_code=f"G2Q-{secrets.token_hex(3)}",
        title="Prometheus Scrape Security",
        qtype="open",
        topic="eval",
        difficulty=2,
        rubric={"max_points": 5, "points": [{"title": "Auth boundary", "detail": "Owner required"}]},
    )
    exam = Exam(workspace_id=test_workspace.id, title="G2 Queue Exam", kind=Exam.KIND_DIAGNOSIS, status=Exam.STATUS_SCORING)
    proj = Project(
        workspace_id=test_workspace.id,
        name="g2-proj",
        owner="owner",
        repo="repo",
        branch="main",
        repo_url="https://github.com/owner/repo",
    )
    db_session.add_all([q, exam, proj])
    await db_session.flush()

    from app.models import ExamQuestion

    eq = ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=1)
    run = ScoringRun(
        exam_id=exam.id,
        workspace_id=test_workspace.id,
        generation=1,
        mode="OFFICIAL",
        status="RUNNING",
        judge_version="judge-v2",
        model_fingerprint="fp-g2",
        input_hash="h-g2",
    )
    proj_run = ProjectAnalysis(
        project_id=proj.id,
        workspace_id=test_workspace.id,
        request_key=f"g2-req-{secrets.token_hex(4)}",
        generation=1,
        mode="FULL",
        status="RUNNING",
        pipeline_version="v2",
        prompt_bundle_version="pb-v1",
        model_config_fingerprint="fp-proj",
        budget={},
        result_meta={},
    )
    psrc = PodcastSource(
        workspace_id=test_workspace.id,
        question_id=q.id,
        question_code=q.short_code,
        title=q.title,
        topic=q.topic,
        source_type="public",
        answer="answer",
        version="v1",
        series=False,
        language="zh",
    )
    db_session.add_all([eq, run, proj_run, psrc])
    await db_session.flush()

    old_ts = datetime.now(timezone.utc) - timedelta(seconds=120)
    s_step = ScoringStep(
        run_id=run.id,
        exam_question_id=eq.id,
        order_no=1,
        status="QUEUED",
        input_hash="step-h",
        input_json={},
        created_at=old_ts,
    )
    a_step = AnalysisStep(
        run_id=proj_run.id,
        workspace_id=test_workspace.id,
        project_id=proj.id,
        step_key="map:src",
        stage="map",
        input_hash="ah",
        status="RETRY_WAIT",
        updated_at=old_ts,
    )
    a_done = AnalysisStep(
        run_id=proj_run.id,
        workspace_id=test_workspace.id,
        project_id=proj.id,
        step_key="map:done",
        stage="map",
        input_hash="ah-done",
        status="SUCCEEDED",
        updated_at=old_ts,
    )
    ep = PodcastEpisode(
        source_id=psrc.id,
        workspace_id=test_workspace.id,
        part=1,
        title="G2 Ep",
        status="generating",
        lease_token=uuid4(),
        lease_until=old_ts,
    )
    db_session.add_all([s_step, a_step, a_done, ep])
    await db_session.commit()

    record_llm_call(
        provider="deepseek",
        model="deepseek-chat",
        kind="study_chat.generate",
        ok=True,
        duration_ms=420,
        ttft_ms=110,
        prompt_tokens=200,
        completion_tokens=60,
        cached_tokens=150,
        cache_savings_cny=0.00027,
    )
    record_llm_call(
        provider="deepseek",
        model="deepseek-chat",
        kind="study_chat.generate",
        ok=False,
        duration_ms=90,
        error_kind="timeout",
    )

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(gate, "SessionLocal", factory)

    async def override_db():
        async with factory() as s:
            yield s

    monkeypatch.setitem(app.dependency_overrides, get_session, override_db)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Missing token rejected (401), workspace-scoped non-owner rejected (403)
        unauth = await client.get("/metrics")
        assert unauth.status_code == 401
        scoped = await client.get("/metrics", headers={"X-Api-Token": ws_token})
        assert scoped.status_code == 403

        # 2. Warm HTTP metrics via /healthz
        hz = await client.get("/healthz")
        assert hz.status_code == 200

        # 3. Local owner token succeeds
        resp = await client.get("/metrics", headers={"X-Api-Token": owner_token})
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("content-type", "").startswith("text/plain")
        assert resp.headers.get("cache-control") == "no-store"
        body = resp.text
        assert "interviewbuddy_http_requests_total" in body
        assert "interviewbuddy_http_request_duration_seconds_bucket" in body
        assert "interviewbuddy_llm_requests_total" in body
        assert "interviewbuddy_llm_ttft_seconds_bucket" in body
        assert "interviewbuddy_llm_tokens_total" in body
        assert "interviewbuddy_llm_cache_savings_cny_total" in body
        assert "interviewbuddy_llm_errors_total" in body
        assert 'interviewbuddy_worker_queue_depth{queue="assessment_scoring",status="QUEUED"} 1.0' in body
        assert 'interviewbuddy_worker_queue_depth{queue="project_analysis",status="RETRY_WAIT"} 1.0' in body
        assert 'interviewbuddy_worker_queue_depth{queue="podcast_episodes",status="generating"} 1.0' in body
        assert "interviewbuddy_worker_queue_oldest_age_seconds" in body
        assert 'status="SUCCEEDED"' not in body


def test_g2_normalize_http_path_prevents_cardinality_explosion():
    assert normalize_http_path({"path": "/api/v1/exams/12345/report"}) == "/api/v1/exams/{id}/report"
    assert normalize_http_path({"path": "/api/v1/projects/99/analyses/42"}) == "/api/v1/projects/{id}/analyses/{id}"
    assert (
        normalize_http_path({"path": "/api/v1/tasks/550e8400-e29b-41d4-a716-446655440000"})
        == "/api/v1/tasks/{id}"
    )
    assert normalize_http_path({"path": "/api/v1/bank/questions/Q-ABC123/answer"}) == "/api/v1/bank/questions/{id}/answer"
    assert normalize_http_path({"path": "/nonexistent/random-probe-abc123"}, status_code=404) == "/__unmatched__"


def _collect_route_paths(router_or_app) -> set[str]:
    paths: set[str] = set()
    for r in getattr(router_or_app, "routes", ()):
        path = getattr(r, "path", None)
        if path:
            paths.add(path)
        nested = getattr(r, "original_router", None) or getattr(r, "router", None) or getattr(r, "routes", None)
        if nested is not None:
            routes = nested if isinstance(nested, (list, tuple)) else getattr(nested, "routes", ())
            paths.update(_collect_route_paths(type("_R", (), {"routes": routes})()))
    return paths


def test_g2_metrics_route_also_mounted_with_owner_guard():
    from app.api.deps import require_developer_or_owner
    from app.api.metrics import router as metrics_router

    assert "/metrics" in _collect_route_paths(app)
    metrics_routes = [r for r in metrics_router.routes if getattr(r, "path", None) == "/metrics"]
    assert len(metrics_routes) == 1
    deps = [d.dependency for d in getattr(metrics_routes[0], "dependencies", ())]
    assert require_developer_or_owner in deps
