"""HTTP contracts for project card/autopilot API, DEVICE_REQUIRED 403 guard, reports & review."""
import importlib.util
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select

from app.api.deps import get_workspace
from app.db import get_session
from app.domains.project.jobs import utcnow
from app.domains.project.runtime_cfg import CONSENT_VERSION, DEFAULT_BUDGET
from app.models import AnalysisStep, AppSetting, MemoryItem, Project, ProjectAnalysis, Workspace
from app.platform.i18n.core import LanguageMiddleware


def test_report_changes_use_the_saved_locale_without_rewriting_originals():
    from app.api.v1.project_autopilot import normalized_report

    original = {
        "sections": [{"id": "overview", "title": "项目用途", "body": "原始报告"}],
        "changes": {"changes": [{"status": "modified", "path": "源码/入口.py"}]},
    }
    frozen = deepcopy(original)
    assert normalized_report(original)["changes"] == ["修改：源码/入口.py"]
    projected = normalized_report({**original, "generation_language": "en"})
    assert projected["changes"] == ["Modified 源码/入口.py"]
    assert projected["sections"][0]["body"] == "原始报告"
    assert original == frozen


def api(session, workspace):
    assert importlib.util.find_spec("app.api.v1.project_autopilot"), "Project Autopilot HTTP API is missing"
    from app.api.v1 import project_analysis, project_autopilot

    app = FastAPI()
    app.add_middleware(LanguageMiddleware)
    app.include_router(project_autopilot.router, prefix="/api/v1")
    app.include_router(project_analysis.router, prefix="/api/v1")

    async def db():
        yield session

    async def ws():
        return workspace

    app.dependency_overrides[get_session] = db
    app.dependency_overrides[get_workspace] = ws
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture/api/v1")


async def project(session, ws, **kw):
    row = Project(
        workspace_id=ws.id,
        name="API fixture",
        owner="fixture",
        repo="repo",
        repo_url="https://github.com/fixture/repo",
        **kw,
    )
    session.add(row)
    await session.commit()
    return row


async def consent(session, ws):
    session.add(
        AppSetting(
            key=f"project-autopilot:{ws.id}",
            value={
                "enabled": True,
                "consent_version": CONSENT_VERSION,
                "consented_at": utcnow().isoformat(),
                "budget": {"max_model_calls": 5, "max_source_bytes": 10000},
                "check_interval_hours": 6,
            },
        )
    )
    await session.commit()


@pytest.mark.asyncio
async def test_unpaired_workspace_scan_endpoints_return_403_device_required_and_tick_is_noop(db_session, test_workspace, monkeypatch):
    from app.domains.project import scheduler as project_scheduler

    p = await project(db_session, test_workspace)
    await consent(db_session, test_workspace)

    async def forbidden(*args, **kwargs):
        raise AssertionError("Server must never poll remote repositories")

    monkeypatch.setattr(project_scheduler, "probe_repository", forbidden)

    async with api(db_session, test_workspace) as client:
        for path in (f"/projects/{p.id}/ai-scan", f"/projects/{p.id}/reanalyze", f"/projects/{p.id}/check-updates"):
            resp = await client.post(path, json={"acknowledge_source_transfer": True})
            assert resp.status_code == 403, f"{path}: {resp.text}"
            detail = resp.json().get("detail") or resp.json()
            assert detail["code"] == "DEVICE_REQUIRED"
            assert detail["ui_navigate"] == "/settings?tab=devices"

    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    await project_scheduler.tick(factory)
    assert await db_session.scalar(select(func.count()).select_from(ProjectAnalysis).where(ProjectAnalysis.project_id == p.id)) == 0


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_paired_device_handoff_and_run_control_lifecycle(db_session, test_workspace, monkeypatch):
    from app.api.v1 import project_autopilot
    from app.domains.project import jobs as project_jobs
    from app.domains.project.prompts import PROMPT_BUNDLE_VERSION

    async def paired(_s, _wid):
        return True

    monkeypatch.setattr(project_autopilot, "has_paired_device", paired)
    monkeypatch.setattr("app.domains.project.runtime_cfg.has_paired_device", paired)

    p = await project(db_session, test_workspace)
    old = await project_jobs.enqueue(db_session, p, "existing", prompt_bundle_version="old")
    old.status = "RUNNING"
    generation = p.generation
    db_session.add(AppSetting(key=project_jobs.HANDOFF_KEY, value={"target_prompt": PROMPT_BUNDLE_VERSION}))
    await db_session.commit()
    try:
        async with api(db_session, test_workspace) as client:
            for action in ("ai-scan", "reanalyze", "check-updates", "analyses"):
                response = await client.post(
                    f"/projects/{p.id}/{action}", json={"acknowledge_source_transfer": True} if action != "analyses" else {},
                )
                assert response.status_code == 409, response.text
                detail = response.json()["detail"]
                assert detail["code"] == "LOCAL_ACTION_REQUIRED"
                assert "interviewbuddy research . --deep --push" in detail["message"]
            assert await db_session.scalar(select(func.count(ProjectAnalysis.id)).where(ProjectAnalysis.project_id == p.id)) == 1
            # A pre-migration handoff can still be inspected and cancelled. It must not resume.
            for key in ("first", "second"):
                queued = await project_jobs.enqueue(db_session, p, key, reuse_open=True)
                await db_session.commit()
                data = (await client.get(f"/analysis-runs/{queued.id}")).json()
                assert data["status"] == "WAITING_WORKER" and data["allowed_actions"] == ["cancel"]
            queued = (
                await db_session.scalars(
                    select(ProjectAnalysis).where(ProjectAnalysis.project_id == p.id, ProjectAnalysis.status == "WAITING_WORKER")
                )
            ).one()
            assert "source_transfer_consent" not in (queued.result_meta or {})
            await db_session.refresh(p)
            await db_session.refresh(old)
            assert p.generation == generation and old.status == "RUNNING"
            assert not p.pending_update
            await project_jobs.control_run(db_session, queued.id, test_workspace.id, "cancel")
            assert queued.status == "CANCELLED"
    finally:
        await db_session.execute(delete(AppSetting).where(AppSetting.key == project_jobs.HANDOFF_KEY))
        await db_session.commit()


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_enable_requires_explicit_transfer_consent_without_queueing_when_unpaired(db_session, test_workspace):
    p = await project(db_session, test_workspace)
    await project(db_session, test_workspace, meta={"kind": "manual"})
    async with api(db_session, test_workspace) as client:
        blocked = await client.put(
            "/project-autopilot/settings",
            json={"enabled": True, "budget": {"max_model_calls": 5, "max_source_bytes": 10000}},
        )
        assert blocked.status_code in (400, 422)
        assert await db_session.scalar(select(func.count()).select_from(ProjectAnalysis).where(ProjectAnalysis.workspace_id == test_workspace.id)) == 0
        enabled = await client.put(
            "/project-autopilot/settings",
            json={"enabled": True, "acknowledge_source_transfer": True, "budget": {"max_model_calls": 5, "max_source_bytes": 10000}},
        )
        assert enabled.status_code == 409 and enabled.json()["detail"]["code"] == "LOCAL_ACTION_REQUIRED"
        await consent(db_session, test_workspace)
        prior = await client.get("/project-autopilot/settings")
        assert prior.json()["enabled"] is False and "interviewbuddy research" in prior.json()["source_notice"]
        revoked = await client.put("/project-autopilot/settings", json={"enabled": False})
        assert revoked.status_code == 200
        assert not revoked.json()["consented_at"] and not revoked.json()["consent_version"]
        assert await db_session.scalar(select(func.count()).select_from(ProjectAnalysis).where(ProjectAnalysis.project_id == p.id)) == 0


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_run_detail_never_exposes_raw_stage_payload_and_control_lifecycle(db_session, test_workspace):
    from app.domains.project import jobs as project_jobs
    from app.domains.project.runtime_cfg import model_fingerprint, runtime_config
    from app.domains.project.sources import _ensure_codekit

    _ensure_codekit()
    from codekit.autopilot import PIPELINE_VERSION, PROMPT_BUNDLE_VERSION

    p = await project(db_session, test_workspace)
    await consent(db_session, test_workspace)
    config, _, settings = await runtime_config(db_session, test_workspace.id)
    pipeline, prompt = PIPELINE_VERSION, PROMPT_BUNDLE_VERSION
    run = await project_jobs.enqueue(
        db_session,
        p,
        "fixture-retry",
        mode="full",
        budget=settings["budget"],
        model_config_fingerprint=model_fingerprint(config),
        pipeline_version=pipeline,
        prompt_bundle_version=prompt,
    )
    step = await db_session.scalar(select(AnalysisStep).where(AnalysisStep.run_id == run.id))
    assert step is not None
    step.input_json = {"secret": "fixture-must-not-leak"}
    step.output_json = {"raw_source": "fixture-source-must-not-leak"}
    await db_session.commit()

    async with api(db_session, test_workspace) as client:
        detail = await client.get(f"/analysis-runs/{run.id}")
        assert detail.status_code == 200 and detail.json()["steps"]
        assert "fixture-must-not-leak" not in detail.text and "fixture-source-must-not-leak" not in detail.text
        assert (await client.post(f"/analysis-runs/{run.id}/pause")).json()["status"] == "PAUSED_USER"
        retry = await client.post(f"/analysis-runs/{run.id}/resume")
        assert retry.status_code == 409 and retry.json()["detail"]["code"] == "LOCAL_ACTION_REQUIRED"
        assert (await client.get(f"/analysis-runs/{run.id}")).json()["status"] == "PAUSED_USER"
        assert (await client.post(f"/analysis-runs/{run.id}/cancel")).json()["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_report_keeps_valid_history_separate_from_blocked_partial_run(db_session, test_workspace):
    p = await project(db_session, test_workspace)
    old = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=p.id,
        request_key=uuid4().hex,
        status="COMPLETED",
        report_status="VALID",
        coverage_status="COMPLETE",
        source_revision="a" * 40,
        report={"summary": "Valid older report", "architecture": [], "issues": [], "unknowns": []},
    )
    db_session.add(old)
    await db_session.flush()
    p.latest_valid_analysis_id = old.id
    p.last_seen_sha = "b" * 40
    latest = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=p.id,
        request_key=uuid4().hex,
        status="BLOCKED",
        pipeline_version="autopilot-v1",
        coverage_status="PARTIAL",
        error="模型超时，进度保留",
    )
    db_session.add(latest)
    await db_session.commit()
    async with api(db_session, test_workspace) as client:
        result = await client.get(f"/projects/{p.id}/report")
        assert result.status_code == 200, result.text
        value = result.json()
        assert value["latest_run"]["id"] == latest.id
        assert value["latest_run"]["coverage_status"] == "PARTIAL" and value["report"]["id"] == old.id
        assert value["report"]["freshness"] == "NEEDS_REVIEW"
        assert value["report"]["active_issue_ids"] == []


@pytest.mark.asyncio
async def test_candidate_review_is_versioned_and_unknown_ids_do_not_activate(db_session, test_workspace):
    p = await project(db_session, test_workspace)
    run = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=p.id,
        request_key=uuid4().hex,
        status="COMPLETED",
        report_status="VALID",
        coverage_status="COMPLETE",
    )
    db_session.add(run)
    await db_session.flush()
    p.latest_valid_analysis_id = run.id
    candidate = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectIssue",
        content="Fixture issue",
        source="SYSTEM",
        status="PENDING_REVIEW",
        freshness="CURRENT",
        revision=2,
        meta={"project_id": p.id, "analysis_id": run.id},
    )
    db_session.add(candidate)
    await db_session.commit()
    async with api(db_session, test_workspace) as client:
        listed = await client.get(f"/projects/{p.id}/memory-candidates")
        assert listed.status_code == 200
        assert listed.json()["items"][0]["revision"] == 2
        conflict = await client.post(
            "/memory-candidates/review",
            json={"items": [{"candidate_id": candidate.id, "expected_revision": 1, "action": "confirm"}]},
        )
        assert conflict.json()["results"][0]["status"] == "CONFLICT"
        await db_session.refresh(candidate)
        assert candidate.status == "PENDING_REVIEW"
        confirmed = await client.post(
            "/memory-candidates/review",
            json={"items": [{"candidate_id": candidate.id, "expected_revision": 2, "action": "confirm", "edited_content": "User confirmed correction"}]},
        )
        assert confirmed.json()["results"][0]["status"] == "CONFIRMED"
        await db_session.refresh(candidate)
        assert candidate.content == "User confirmed correction" and candidate.confirmed_at
        assert (await client.get("/analysis-runs/2147483647")).status_code == 404
        assert (await client.post("/projects/2147483647/reanalyze", json={"mode": "full"})).status_code == 404


@pytest.mark.asyncio
async def test_saved_module_is_visible_as_partial_before_final_report_exists(db_session, test_workspace):
    p = await project(db_session, test_workspace)
    run = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=p.id,
        request_key=uuid4().hex,
        status="RUNNING",
        pipeline_version="autopilot-v1",
    )
    db_session.add(run)
    await db_session.flush()
    db_session.add(
        AnalysisStep(
            run_id=run.id,
            workspace_id=test_workspace.id,
            project_id=p.id,
            step_key="module:one",
            stage="module",
            module_key="api",
            input_hash="fixture",
            status="SUCCEEDED",
            output_json={"claims": [{"text": "Saved module observation"}]},
        )
    )
    await db_session.commit()
    async with api(db_session, test_workspace) as client:
        value = (await client.get(f"/projects/{p.id}/report")).json()
        assert value["latest_run"]["coverage_status"] == "PARTIAL"
        assert value["report"] is None
        assert "Saved module observation" in str(value["partial_preview"])


@pytest.mark.asyncio
async def test_all_report_run_and_candidate_paths_reject_another_workspace(db_session, test_workspace):
    p = await project(db_session, test_workspace)
    run = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=p.id,
        request_key=uuid4().hex,
        status="QUEUED",
        pipeline_version="autopilot-v1",
    )
    db_session.add(run)
    await db_session.flush()
    candidate = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectIssue",
        content="Private fixture observation",
        source="SYSTEM",
        status="PENDING_REVIEW",
        meta={"project_id": p.id, "analysis_id": run.id},
    )
    other = Workspace(slug="other-" + uuid4().hex, name="Other isolated fixture")
    db_session.add_all([candidate, other])
    await db_session.commit()
    try:
        async with api(db_session, other) as client:
            for path in (f"/projects/{p.id}/report", f"/projects/{p.id}/memory-candidates", f"/analysis-runs/{run.id}"):
                assert (await client.get(path)).status_code == 404, path
            for path in (f"/projects/{p.id}/check-updates", f"/projects/{p.id}/reanalyze", f"/analysis-runs/{run.id}/cancel"):
                assert (await client.post(path, json={})).status_code == 404, path
            reviewed = await client.post(
                "/memory-candidates/review",
                json={"items": [{"candidate_id": candidate.id, "expected_revision": 1, "action": "confirm"}]},
            )
            assert reviewed.json()["results"][0]["status"] == "NOT_FOUND"
            assert (await client.get("/memory-candidates")).json()["items"] == []
        await db_session.refresh(candidate)
        assert candidate.status == "PENDING_REVIEW"
    finally:
        await db_session.execute(delete(Workspace).where(Workspace.id == other.id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_report_response_normalizes_chapters_without_rewriting_frozen_report(db_session, test_workspace):
    p = await project(db_session, test_workspace, last_seen_sha="a" * 40)
    raw = {
        "summary": "Summary",
        "architecture": [],
        "issues": [],
        "unknowns": [],
        "sections": [{"id": "purpose", "title": "用途", "paragraphs": [{"text": "Real paragraph", "claim_ids": ["C1"]}]}],
        "claims": [{"id": "C1", "text": "Claim", "citations": []}],
        "changes": {"complete": True, "changes": [{"status": "added", "path": "app.py"}]},
    }
    run = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=p.id,
        request_key=uuid4().hex,
        status="COMPLETED",
        report_status="VALID",
        coverage_status="COMPLETE",
        source_revision="a" * 40,
        report=raw,
    )
    db_session.add(run)
    await db_session.flush()
    p.latest_valid_analysis_id = run.id
    await db_session.commit()
    async with api(db_session, test_workspace) as client:
        report = (await client.get(f"/projects/{p.id}/report")).json()["report"]["report"]
        assert report["sections"][0]["body"] == "Real paragraph" and report["sections"][0]["claim_ids"] == ["C1"]
        assert report["changes"] == ["新增：app.py"]
        await db_session.refresh(run)
        assert run.report == raw


@pytest.mark.asyncio
async def test_removed_project_report_returns_scoped_readonly_identity_and_no_allowed_writes(db_session, test_workspace):
    p = await project(db_session, test_workspace, archived_at=utcnow())
    async with api(db_session, test_workspace) as client:
        response = await client.get(f"/projects/{p.id}/report")
        assert response.status_code == 200
        assert response.json()["project"]["id"] == p.id and response.json()["project"]["archived_at"]
        assert response.json()["allowed_actions"] == []
        assert (await client.post(f"/projects/{p.id}/reanalyze", json={"mode": "full"})).status_code == 404
        assert (await client.get(f"/projects/{p.id}/memory-candidates")).status_code == 404


@pytest.mark.asyncio
async def test_excerpt_identity_keeps_distinct_source_versions_at_the_same_path(db_session, test_workspace, monkeypatch):
    from app.api.v1 import project_analysis

    p = await project(db_session, test_workspace, last_seen_sha="b" * 40)
    run = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=p.id,
        request_key=uuid4().hex,
        status="COMPLETED",
        report_status="VALID",
        coverage_status="COMPLETE",
        source_revision="b" * 40,
        report={"summary": "Two sources", "architecture": [], "issues": [], "unknowns": []},
    )
    db_session.add(run)
    await db_session.flush()
    p.latest_valid_analysis_id = run.id
    await db_session.commit()
    excerpts = [
        {"path": "app.py", "start_line": 1, "end_line": 2, "source_id": "source-" + version, "source_version": version, "excerpt": "version " + version, "excerpt_truncated": False}
        for version in ("a", "b")
    ]

    async def detail(*args, **kwargs):
        return {"source_excerpts": excerpts}

    monkeypatch.setattr(project_analysis, "get_analysis", detail)
    async with api(db_session, test_workspace) as client:
        value = (await client.get(f"/projects/{p.id}/report")).json()
        assert len(value["report"]["source_excerpts"]) == 2


@pytest.mark.asyncio
async def test_cloud_uses_evidence_only_even_when_paired_with_old_consent(db_session, test_workspace, monkeypatch):
    from app.api.v1 import project_autopilot
    from app.domains.project import jobs, runtime_cfg

    async def paired(*args):
        return True

    monkeypatch.setattr(project_autopilot, "has_paired_device", paired)
    monkeypatch.setattr(runtime_cfg, "has_paired_device", paired)
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    item = await project(db_session, test_workspace)
    fresh = await project_autopilot.autopilot_view(db_session, item)
    assert fresh["allowed_actions"] == ["remove"] and not fresh["consent_required"]
    assert not fresh["worker"]["online"] and "配对电脑" in fresh["user_status"]
    await consent(db_session, test_workspace)
    run = await jobs.enqueue(db_session, item, "prior-run")
    run.status = "PAUSED_USER"
    await db_session.commit()

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    status = await project_autopilot.autopilot_view(db_session, item)
    assert status["allowed_actions"] == ["remove"]
    assert not status["enabled"] and not status["consent_required"]
    assert "摘要" in status["user_status"] and "自托管" in status["user_status"]
    assert status["latest_run"]["allowed_actions"] == ["cancel"]
    async with api(db_session, test_workspace) as client:
        settings = "/project-autopilot/settings"
        requests = [
            ("GET", settings, None),
            ("PUT", settings, {"enabled": False}),
            ("POST", f"/analysis-runs/{run.id}/resume", None),
            ("POST", f"/projects/{item.id}/analyses/{run.id}/run", None),
            ("POST", f"/projects/{item.id}/analyses", {}),
            ("POST", f"/projects/{item.id}/check-updates", None),
            ("POST", f"/projects/{item.id}/ai-scan", {"acknowledge_source_transfer": True}),
            ("POST", f"/projects/{item.id}/reanalyze", {"acknowledge_source_transfer": True}),
        ]
        for method, url, payload in requests:
            resp = await client.request(method, url, json=payload)
            assert resp.status_code == 403, (url, resp.text)
            assert resp.json()["detail"]["code"] == "SOURCE_ANALYSIS_LOCAL_ONLY"
        assert (await client.get(f"/analysis-runs/{run.id}")).status_code == 200
        assert (await client.get(f"/projects/{item.id}/analyses")).status_code == 200
    assert (await runtime_cfg.settings_for(db_session, test_workspace.id))["enabled"]
    assert await db_session.scalar(select(func.count(ProjectAnalysis.id)).where(ProjectAnalysis.project_id == item.id)) == 1
    await db_session.refresh(run)
    await db_session.refresh(item)
    assert run.status == "PAUSED_USER" and item.next_check_at is None
