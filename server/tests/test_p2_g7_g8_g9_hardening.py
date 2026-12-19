"""Real PG18 verification tests for KNOWN_ISSUES G7, G8, and G9."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.llm import adapter as adapter_pkg
from app.ai.llm.adapter import (
    LLMCallResult,
    LLM_CONNECTIVITY_SETTING_KEY,
    clear_llm_connectivity_cache,
    inspect_llm_health,
    record_llm_connectivity_result,
)
from app.api.v1 import project_autopilot
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models import (
    AgentMetric,
    AnalysisStep,
    AppSetting,
    DecisionRecord,
    Event,
    Project,
    ProjectAnalysis,
    ProjectCard,
    StudyMessage,
    StudySession,
    Trace,
    TraceSpan,
)
from app.platform.db.observability_retention import prune_observability_tables


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:10]}"


@pytest.mark.asyncio
async def test_g7_observability_ttl_retention_batched_idempotent_and_fk_safe(db_session, test_workspace):
    now = datetime.now(timezone.utc)
    old_ts = now - timedelta(days=120)
    fresh_ts = now - timedelta(days=5)

    # Seed old & fresh rows across agent_metrics, traces, trace_spans, events + DecisionRecord FK
    old_metrics = [
        AgentMetric(kind="llm", model="m-old", duration_ms=10, ok=True, created_at=old_ts, workspace_id=test_workspace.id)
        for _ in range(5)
    ]
    fresh_metric = AgentMetric(
        kind="llm", model="m-fresh", duration_ms=10, ok=True, created_at=fresh_ts, workspace_id=test_workspace.id
    )
    db_session.add_all([*old_metrics, fresh_metric])

    old_traces = [
        Trace(
            short_code=_uid("TR-OLD"),
            workspace_id=test_workspace.id,
            kind="study_chat",
            title=f"Old Trace {i}",
            status=Trace.STATUS_SUCCESS,
            started_at=old_ts,
            finished_at=old_ts + timedelta(seconds=1),
        )
        for i in range(3)
    ]
    fresh_trace = Trace(
        short_code=_uid("TR-NEW"),
        workspace_id=test_workspace.id,
        kind="study_chat",
        title="Fresh Trace",
        status=Trace.STATUS_SUCCESS,
        started_at=fresh_ts,
        finished_at=fresh_ts + timedelta(seconds=1),
    )
    db_session.add_all([*old_traces, fresh_trace])
    await db_session.flush()

    old_spans = [
        TraceSpan(trace_id=tr.id, name=f"span-{i}", status=TraceSpan.STATUS_OK, started_at=old_ts, ended_at=old_ts)
        for tr in old_traces
        for i in range(2)
    ]
    fresh_span = TraceSpan(
        trace_id=fresh_trace.id, name="span-fresh", status=TraceSpan.STATUS_OK, started_at=fresh_ts, ended_at=fresh_ts
    )
    db_session.add_all([*old_spans, fresh_span])

    decision = DecisionRecord(
        short_code=_uid("DR-OLD"),
        workspace_id=test_workspace.id,
        trace_id=old_traces[0].id,
        question="which route?",
        chosen="rag",
        alternatives=[],
        evidence_refs=[],
        rationale="audit preserved",
    )
    db_session.add(decision)

    old_events = [
        Event(workspace_id=test_workspace.id, kind="test.old", payload={"i": i}, created_at=old_ts)
        for i in range(4)
    ]
    fresh_event = Event(workspace_id=test_workspace.id, kind="test.fresh", payload={"i": 0}, created_at=fresh_ts)
    db_session.add_all([*old_events, fresh_event])
    await db_session.commit()

    old_metric_ids = [m.id for m in old_metrics]
    old_trace_ids = [t.id for t in old_traces]
    old_event_ids = [e.id for e in old_events]
    decision_id = decision.id

    # Validation guardrails
    with pytest.raises(ValueError):
        await prune_observability_tables(db_session, retention_days=0)
    with pytest.raises(ValueError):
        await prune_observability_tables(db_session, batch_size=0)
    with pytest.raises(ValueError):
        await prune_observability_tables(db_session, tables=("nonexistent",))

    # 1. Dry-run counts eligible rows without deleting anything
    dry = await prune_observability_tables(db_session, retention_days=90, batch_size=2, dry_run=True, now=now)
    assert dry.dry_run is True
    assert dry.total_deleted == 0
    assert dry.tables["agent_metrics"].eligible >= 5
    assert dry.tables["trace_spans"].eligible >= 6
    assert dry.tables["traces"].eligible >= 3
    assert dry.tables["events"].eligible >= 4

    # 2. Bounded single-batch pass respects max_batches=1 and reports truncation
    partial = await prune_observability_tables(
        db_session, retention_days=90, batch_size=2, max_batches=1, dry_run=False, now=now
    )
    assert partial.tables["agent_metrics"].deleted == 2
    assert partial.tables["agent_metrics"].batches == 1
    assert partial.tables["agent_metrics"].truncated is True
    assert partial.any_truncated is True

    # 3. Full batched drain completes cleanly, preserves fresh rows and unlinks DecisionRecord FK
    full = await prune_observability_tables(
        db_session, retention_days=90, batch_size=2, max_batches=100, dry_run=False, now=now
    )
    assert full.any_truncated is False
    assert full.total_deleted > 0

    assert (
        await db_session.scalar(select(func.count(AgentMetric.id)).where(AgentMetric.id.in_(old_metric_ids)))
    ) == 0
    assert await db_session.get(AgentMetric, fresh_metric.id) is not None

    assert (await db_session.scalar(select(func.count(Trace.id)).where(Trace.id.in_(old_trace_ids)))) == 0
    assert (
        await db_session.scalar(select(func.count(TraceSpan.id)).where(TraceSpan.trace_id.in_(old_trace_ids)))
    ) == 0
    assert await db_session.get(Trace, fresh_trace.id) is not None
    assert await db_session.get(TraceSpan, fresh_span.id) is not None

    assert (await db_session.scalar(select(func.count(Event.id)).where(Event.id.in_(old_event_ids)))) == 0
    assert await db_session.get(Event, fresh_event.id) is not None

    preserved_decision = await db_session.get(DecisionRecord, decision_id)
    assert preserved_decision is not None
    assert preserved_decision.trace_id is None

    # 4. Idempotent repeat run deletes 0 rows
    again = await prune_observability_tables(db_session, retention_days=90, batch_size=2, now=now)
    assert again.total_eligible == 0
    assert again.total_deleted == 0


@pytest.mark.asyncio
async def test_g7_workspace_export_includes_bounded_chat_and_projects_with_dual_role_isolation(
    db_session, test_workspace, enrolled_default_owner
):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as tenant_c, httpx.AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as owner_c:
        reg = await tenant_c.post("/api/v1/auth/register", json={"username": _uid("g7std"), "password": "StdPassword99"})
        assert reg.status_code == 201, reg.text
        tenant_ws_id = reg.json()["workspace"]["id"]

        for ws_id, label in ((tenant_ws_id, "std"), (test_workspace.id, "owner")):
            sess = StudySession(workspace_id=ws_id, title=f"Chat {label}", status="active", active_mode="free")
            db_session.add(sess)
            await db_session.flush()
            db_session.add_all([
                StudyMessage(
                    session_id=sess.id,
                    request_id=_uid("req"),
                    role="user",
                    content=f"Hello from {label}",
                    status="completed",
                    action="chat",
                ),
                StudyMessage(
                    session_id=sess.id,
                    request_id=_uid("req"),
                    role="assistant",
                    content=f"Answer for {label}",
                    status="completed",
                    action="chat",
                    coach={"trace": {"internal_only": "TOP_SECRET_TRACE_FIELD"}, "prompt_debug": {"raw": "secret"}},
                ),
            ])
            proj = Project(
                workspace_id=ws_id,
                name=f"Proj {label}",
                repo_url=f"https://github.com/acme/{label}",
                owner="acme",
                repo=label,
                status="SUCCESS",
            )
            db_session.add(proj)
            await db_session.flush()
            db_session.add(
                ProjectCard(
                    workspace_id=ws_id,
                    project_id=proj.id,
                    card_id=_uid("card"),
                    phase="deep",
                    commit_sha="abc1234",
                    repo_name=label,
                    summary=f"Card summary for {label}",
                    card_json={"modules": []},
                    coverage_json={"pct": 95},
                    answerability_score=0.92,
                    authorship_json={},
                    risks_json=[],
                    redaction_report={},
                )
            )
            tr = Trace(short_code=_uid("TRG7"), workspace_id=ws_id, kind="chat", title=f"Trace {label}")
            db_session.add(tr)
            await db_session.flush()
            db_session.add(TraceSpan(trace_id=tr.id, name="span", status="OK"))
        await db_session.commit()

        # Standard tenant: gets chat + project summaries, NEVER internal traces/spans/decisions/coach debug
        std_resp = await tenant_c.get("/api/v1/settings/export")
        assert std_resp.status_code == 200, std_resp.text
        std_data = json.loads(std_resp.content.decode("utf-8"))
        assert len(std_data["study_sessions"]) == 1
        assert std_data["study_sessions"][0]["title"] == "Chat std"
        assert len(std_data["study_messages"]) == 2
        assert all("coach" not in m for m in std_data["study_messages"])
        assert "TOP_SECRET_TRACE_FIELD" not in std_resp.text
        assert len(std_data["projects"]) == 1
        assert std_data["projects"][0]["summary"] == "Card summary for std"
        assert std_data["projects"][0]["summary_source"] == "project_card"
        assert "export_bounds" in std_data
        assert "traces" not in std_data and "trace_spans" not in std_data and "decisions" not in std_data

        # Owner: gets chat + project summaries + developer traces/trace_spans/decisions
        owner_resp = await owner_c.get(
            "/api/v1/settings/export",
            headers={"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": test_workspace.slug},
        )
        assert owner_resp.status_code == 200, owner_resp.text
        owner_data = json.loads(owner_resp.content.decode("utf-8"))
        assert any(s["title"] == "Chat owner" for s in owner_data["study_sessions"])
        assert any(m["content"] == "Answer for owner" for m in owner_data["study_messages"])
        assert any(p["summary"] == "Card summary for owner" for p in owner_data["projects"])
        assert "traces" in owner_data and "trace_spans" in owner_data and "decisions" in owner_data


@pytest.mark.asyncio
async def test_g8_ops_health_distinguishes_unconfigured_declared_and_verified_without_paid_probes(
    db_session, test_workspace, monkeypatch
):
    clear_llm_connectivity_cache()
    await db_session.execute(delete(AppSetting).where(AppSetting.key == LLM_CONNECTIVITY_SETTING_KEY))
    await db_session.commit()

    cfg = get_settings()
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(cfg, "api_token", "owner-" + uuid4().hex)
    await enroll_token(db_session, cfg.api_token)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def request_db():
        async with factory() as conn:
            yield conn

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    headers = {"X-Api-Token": cfg.api_token, "X-Workspace": test_workspace.slug}

    active_cfg: dict[str, str] = {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "model": "",
        "api_key": "sk-secret-g8-test-key-9999",
        "source": "env",
    }

    async def _fake_get_llm_config(*_a, **_kw):
        return dict(active_cfg)

    from app.api.v1 import settings as settings_pkg
    from app.api.v1 import settings_llm as settings_llm_mod

    monkeypatch.setattr(adapter_pkg, "get_llm_config", _fake_get_llm_config)
    monkeypatch.setattr(settings_llm_mod, "get_llm_config", _fake_get_llm_config)
    monkeypatch.setattr(settings_pkg, "get_llm_config", _fake_get_llm_config)

    upstream_calls = 0

    async def _fail_if_called(*_a, **_kw):
        nonlocal upstream_calls
        upstream_calls += 1
        raise AssertionError("Passive /ops/health probe MUST NOT trigger paid upstream LLM requests")

    monkeypatch.setattr(adapter_pkg.adapter, "complete", _fail_if_called)

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            # 1a. Key present but empty model => unconfigured
            h1 = (await client.get("/ops/health", headers=headers)).json()["llm"]
            assert h1["configured"] is False
            assert h1["status"] == "unconfigured"
            assert h1["connectivity_verified"] is False
            assert "model" in h1["missing_fields"]
            assert upstream_calls == 0

            # 1b. Key + model present but invalid/forbidden HTTP URL => unconfigured
            active_cfg["model"] = "deepseek-chat"
            active_cfg["base_url"] = "http://untrusted-remote.example.com"
            h_bad_url = (await client.get("/ops/health", headers=headers)).json()["llm"]
            assert h_bad_url["configured"] is False
            assert h_bad_url["status"] == "unconfigured"
            assert "invalid_base_url" in h_bad_url["missing_fields"]
            assert upstream_calls == 0

            # 2. Valid key + non-empty model + valid HTTPS URL, no active test yet => declared_only
            active_cfg["base_url"] = "https://api.deepseek.com"
            h2 = (await client.get("/ops/health", headers=headers)).json()["llm"]
            assert h2["configured"] is True
            assert h2["status"] == "declared_only"
            assert h2["connectivity_verified"] is False
            assert h2["model"] == "deepseek-chat"
            assert h2["source"] == "env"
            assert upstream_calls == 0

            # 3. Owner actively calls /settings/llm/test => connectivity_verified (persisted without raw key!)
            async def _ok_complete(*_a, **_kw):
                nonlocal upstream_calls
                upstream_calls += 1
                return LLMCallResult(ok=True, content="OK")

            monkeypatch.setattr(adapter_pkg.adapter, "complete", _ok_complete)
            test_resp = await client.post("/settings/llm/test", json={}, headers=headers)
            assert test_resp.status_code == 200 and test_resp.json()["ok"] is True
            assert upstream_calls == 1

            # Ensure passive probe again never triggers upstream calls, even after clearing in-memory cache
            monkeypatch.setattr(adapter_pkg.adapter, "complete", _fail_if_called)
            clear_llm_connectivity_cache()

            h3 = (await client.get("/ops/health", headers=headers)).json()["llm"]
            assert h3["configured"] is True
            assert h3["status"] == "connectivity_verified"
            assert h3["connectivity_verified"] is True
            assert h3["last_test_ok"] is True
            assert h3["verified_at"] is not None
            assert upstream_calls == 1

            # Verify DB persistence never stores raw API key
            probe_row = await db_session.get(AppSetting, LLM_CONNECTIVITY_SETTING_KEY)
            assert probe_row is not None
            assert active_cfg["api_key"] not in json.dumps(probe_row.value)

            # 4. Changing model invalidates verification fingerprint => declared_only again
            active_cfg["model"] = "deepseek-reasoner"
            h4 = (await client.get("/ops/health", headers=headers)).json()["llm"]
            assert h4["configured"] is True
            assert h4["status"] == "declared_only"
            assert h4["connectivity_verified"] is False

            # 5. Unsaved draft test (save_on_success=False with candidate model) & workspace probe MUST NOT clobber global proof
            active_cfg["model"] = "deepseek-chat"
            await record_llm_connectivity_result(active_cfg, ok=True, scope="global", latency_ms=95, session=db_session)
            monkeypatch.setattr(adapter_pkg.adapter, "complete", _ok_complete)
            draft_resp = await client.post(
                "/settings/llm/test",
                json={"model": "deepseek-candidate-draft", "save_on_success": False},
                headers=headers,
            )
            assert draft_resp.status_code == 200 and draft_resp.json()["ok"] is True

            # Record a separate workspace-scoped probe and clear in-memory cache (simulate restart)
            ws_cfg = {**active_cfg, "api_key": "sk-ws-isolated-key-7777"}
            await record_llm_connectivity_result(ws_cfg, ok=True, scope=f"ws:{test_workspace.id}", latency_ms=80, session=db_session)
            await record_llm_connectivity_result(ws_cfg, ok=False, scope=f"ws:{test_workspace.id + 1}", latency_ms=50, session=db_session)
            clear_llm_connectivity_cache()

            monkeypatch.setattr(adapter_pkg.adapter, "complete", _fail_if_called)
            h_global_preserved = (await client.get("/ops/health", headers=headers)).json()["llm"]
            assert h_global_preserved["status"] == "connectivity_verified"
            assert h_global_preserved["connectivity_verified"] is True

            # Workspace scopes are strictly isolated from each other and from global
            ws_ok_health = await inspect_llm_health(ws_cfg, scope=f"ws:{test_workspace.id}", session=db_session)
            ws_fail_health = await inspect_llm_health(ws_cfg, scope=f"ws:{test_workspace.id + 1}", session=db_session)
            assert ws_ok_health["status"] == "connectivity_verified"
            assert ws_fail_health["status"] == "declared_only"
            assert ws_fail_health["last_test_ok"] is False

            # 6. Stale verification beyond TTL expires back to declared_only
            stale_ts = datetime.now(timezone.utc) - timedelta(hours=48)
            await record_llm_connectivity_result(active_cfg, ok=True, scope="global", latency_ms=120, session=db_session, now=stale_ts)
            expired = await inspect_llm_health(active_cfg, scope="global", session=db_session, ttl_seconds=3600)
            assert expired["status"] == "declared_only"
            assert expired["connectivity_verified"] is False
    finally:
        clear_llm_connectivity_cache()
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_g9_project_autopilot_consistent_snapshot_under_concurrent_commit(db_session, test_workspace):
    """Reproduce READ COMMITTED two-query anomaly and prove single-statement atomic read prevents mixed snapshots."""
    proj = Project(
        workspace_id=test_workspace.id,
        name="G9 Snapshot Repo",
        owner="acme",
        repo="g9-repo",
        repo_url="https://github.com/acme/g9-repo",
    )
    db_session.add(proj)
    await db_session.flush()

    run = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=proj.id,
        request_key=_uid("g9"),
        status="RUNNING",
        coverage_status="NONE",
        report_status="PENDING",
        pipeline_version="v2",
    )
    db_session.add(run)
    await db_session.flush()

    step = AnalysisStep(
        workspace_id=test_workspace.id,
        project_id=proj.id,
        run_id=run.id,
        step_key="mod:core",
        stage="module",
        module_key="core",
        input_hash="hash-core-v1",
        status="RUNNING",
    )
    db_session.add(step)
    await db_session.commit()

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    # Phase 1: Prove classic two-query READ COMMITTED mixes old run (RUNNING) with new step (SUCCEEDED)
    async with factory() as reader_a, factory() as writer_b:
        iso = await reader_a.scalar(text("SHOW transaction_isolation"))
        assert iso == "read committed"

        stale_run = await reader_a.scalar(
            select(ProjectAnalysis).where(ProjectAnalysis.id == run.id, ProjectAnalysis.workspace_id == test_workspace.id)
        )
        assert stale_run is not None and stale_run.status == "RUNNING"

        # Concurrent writer commits completion right between the two reads
        w_run = await writer_b.get(ProjectAnalysis, run.id)
        w_step = await writer_b.get(AnalysisStep, step.id)
        assert w_run is not None and w_step is not None
        w_run.status = "SUCCESS"
        w_run.coverage_status = "COMPLETE"
        w_run.report_status = "VALID"
        w_step.status = "SUCCEEDED"
        await writer_b.commit()

        # Naive second query on reader_a observes NEW step alongside OLD run!
        mixed_view = await project_autopilot.run_view(reader_a, stale_run, include_steps=True)
        assert mixed_view["status"] == "RUNNING"
        assert mixed_view["steps"][0]["status"] == "SUCCEEDED"
        assert mixed_view["allowed_actions"] == ["pause", "cancel"]
        assert mixed_view["coverage_status"] == "PARTIAL"

    # Phase 2: Reset to RUNNING and stress-test fixed atomic `owned_run_with_steps` + `run_view` under concurrent commits
    for _ in range(10):
        async with factory() as reset_s:
            r = await reset_s.get(ProjectAnalysis, run.id)
            s = await reset_s.get(AnalysisStep, step.id)
            assert r is not None and s is not None
            r.status = "RUNNING"
            r.coverage_status = "NONE"
            r.report_status = "PENDING"
            s.status = "RUNNING"
            await reset_s.commit()

        async def _reader():
            async with factory() as rs:
                snap_run, snap_steps = await project_autopilot.owned_run_with_steps(rs, test_workspace.id, run.id)
                return await project_autopilot.run_view(rs, snap_run, include_steps=True, steps=snap_steps)

        async def _writer():
            async with factory() as ws_conn:
                wr = await ws_conn.get(ProjectAnalysis, run.id)
                wst = await ws_conn.get(AnalysisStep, step.id)
                assert wr is not None and wst is not None
                wr.status = "SUCCESS"
                wr.coverage_status = "COMPLETE"
                wr.report_status = "VALID"
                wst.status = "SUCCEEDED"
                await ws_conn.commit()

        view, _ = await asyncio.gather(_reader(), _writer())
        step_status = view["steps"][0]["status"]
        if view["status"] == "RUNNING":
            assert step_status == "RUNNING", f"Mixed snapshot detected: {view}"
            assert view["allowed_actions"] == ["pause", "cancel"]
            assert view["coverage_status"] == "NONE"
        else:
            assert view["status"] == "COMPLETED"
            assert step_status == "SUCCEEDED", f"Mixed snapshot detected: {view}"
            assert view["allowed_actions"] == []
            assert view["coverage_status"] == "COMPLETE"

    # Phase 3: Next HTTP-layer call immediately sees the latest committed COMPLETED snapshot
    # and both project_dossier and get_report(analysis_id=current.id) use atomic snapshot reads.
    from app.api.v1 import project_dossier
    from app.models import Workspace

    async with factory() as next_s:
        latest_run_row, latest_steps = await project_autopilot.latest_run_with_steps(next_s, proj)
        assert latest_run_row is not None
        next_view = await project_autopilot.run_view(next_s, latest_run_row, include_steps=True, steps=latest_steps)
        assert next_view["status"] == "COMPLETED"
        assert next_view["coverage_status"] == "COMPLETE"
        assert next_view["report_id"] == run.id
        assert next_view["steps"][0]["status"] == "SUCCEEDED"

        ws_fresh = await next_s.get(Workspace, test_workspace.id)
        assert ws_fresh is not None
        dossier_resp = await project_dossier.get_project_dossier(proj.id, ws=ws_fresh, session=next_s)
        assert dossier_resp["latest_run"]["status"] == "COMPLETED"
        assert dossier_resp["latest_run"]["coverage_status"] == "COMPLETE"

        report_resp = await project_autopilot.get_report(proj.id, analysis_id=run.id, ws=ws_fresh, session=next_s)
        assert report_resp["latest_run"]["status"] == "COMPLETED"
        assert report_resp["latest_run"]["coverage_status"] == "COMPLETE"


@pytest.mark.asyncio
async def test_g7_workspace_export_caps_message_length_and_dev_bounds_without_leaking_to_standard(
    db_session, test_workspace, enrolled_default_owner
):
    from app.api.v1.settings_export import EXPORT_MAX_MESSAGE_CHARS

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as tenant_c, httpx.AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as owner_c:
        reg = await tenant_c.post("/api/v1/auth/register", json={"username": _uid("g7cap"), "password": "StdPassword99"})
        assert reg.status_code == 201, reg.text
        tenant_ws_id = reg.json()["workspace"]["id"]

        sess = StudySession(workspace_id=tenant_ws_id, title="Long Msg Session", status="active", active_mode="free")
        db_session.add(sess)
        await db_session.flush()
        db_session.add(
            StudyMessage(
                session_id=sess.id,
                request_id=_uid("req"),
                role="assistant",
                content="X" * (EXPORT_MAX_MESSAGE_CHARS + 500),
                status="completed",
                action="chat",
                coach={"debug": "SECRET_COACH_BLOB"},
            )
        )
        proj = Project(
            workspace_id=tenant_ws_id,
            name="Analysis Fallback",
            repo_url="https://github.com/acme/an-fallback",
            owner="acme",
            repo="an-fallback",
            status="SUCCESS",
        )
        db_session.add(proj)
        await db_session.flush()
        an = ProjectAnalysis(
            workspace_id=tenant_ws_id,
            project_id=proj.id,
            request_key=_uid("an"),
            status="SUCCESS",
            coverage_status="COMPLETE",
            report_status="VALID",
            report={"summary": "Scalar projected analysis summary", "huge": "Y" * 5000},
        )
        db_session.add(an)
        await db_session.flush()
        proj.latest_valid_analysis_id = an.id
        await db_session.commit()

        std_data = json.loads((await tenant_c.get("/api/v1/settings/export")).content.decode("utf-8"))
        msg = std_data["study_messages"][0]
        assert len(msg["content"]) == EXPORT_MAX_MESSAGE_CHARS
        assert msg["content_truncated"] is True
        assert "SECRET_COACH_BLOB" not in json.dumps(std_data)
        assert std_data["export_bounds"]["study_messages"]["content_truncated_count"] == 1
        assert "traces" not in std_data["export_bounds"]
        assert "trace_spans" not in std_data["export_bounds"]
        assert "decisions" not in std_data["export_bounds"]
        assert std_data["projects"][0]["summary"] == "Scalar projected analysis summary"
        assert std_data["projects"][0]["summary_source"] == "project_analysis"

        owner_data = json.loads(
            (
                await owner_c.get(
                    "/api/v1/settings/export",
                    headers={"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": test_workspace.slug},
                )
            ).content.decode("utf-8")
        )
        assert "traces" in owner_data["export_bounds"]
        assert "trace_spans" in owner_data["export_bounds"]
        assert "decisions" in owner_data["export_bounds"]
