"""Systematic-debugging TDD regression tests for Observability & Troubleshooting Console fixes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.loop.replay_service import fork_trajectory_at_step
from app.ai.harness.loop.trajectory import TrajectoryCapture, persist_trajectory_capture
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.ai.telemetry.diagnostics import _record_diagnostic_internal
from app.ai.telemetry.http_middleware import bind_correlation_context
from app.ai.telemetry.trajectory_metrics import aggregate_trajectory_spans
from app.api.v1.ops_agent_agg import _finalize_cost
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models.alert import AlertCondition
from app.models.checkpoint import AgentCheckpoint
from app.models.metric import AgentMetric
from app.models.rsi import MessageFeedback, RsiEvalJob, RsiOnlineEval
from app.models.study_chat import StudyMessage, StudySession
from app.models.system_diagnostic import SystemDiagnostic
from app.models.trace import DecisionRecord, Event, Trace, TraceSpan
from app.models.trajectory import AgentTrajectory
from app.models.workspace import Workspace


async def _clear_global_obs_tables(db) -> None:
    """Clear worker-global ops telemetry tables so xdist test ordering cannot leak counts."""
    await db.rollback()
    await db.execute(update(DecisionRecord).values(trace_id=None))
    await db.execute(
        update(StudyMessage).where(StudyMessage.status == "generating").values(status="interrupted")
    )
    for model in (
        RsiOnlineEval,
        RsiEvalJob,
        MessageFeedback,
        AgentTrajectory,
        TraceSpan,
        Trace,
        AgentMetric,
        SystemDiagnostic,
        AgentCheckpoint,
        AlertCondition,
        Event,
    ):
        await db.execute(model.__table__.delete())
    await db.commit()


async def _setup_owner_client(db_session, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(cfg, "api_token", "owner-" + uuid4().hex)
    await enroll_token(db_session, cfg.api_token)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def request_db():
        async with factory() as conn:
            yield conn

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    return cfg.api_token, factory


@pytest.mark.asyncio
async def test_obs_audit_trace_fault_filters_model_search_and_root_trajectory_link(
    db_session, test_workspace, monkeypatch
):
    token, _ = await _setup_owner_client(db_session, monkeypatch)
    now = datetime.now(timezone.utc)
    try:
        await _clear_global_obs_tables(db_session)
        # 1. Create a study_chat trace with span-level prefix_break_zone and model in detail (NO AgentMetric.trace_id!)
        tr = Trace(
            workspace_id=test_workspace.id,
            short_code="TR-624450D4",
            otel_trace_id="29a6a0d2f37a45001122334455667788",
            kind="study_chat",
            title="AI 教练：ORM-free 是什么 sk-secret1234567890abcdef",
            trigger="study_chat",
            trigger_ref="session:1:msg:9001",
            status="SUCCESS",
            duration_ms=4200,
            cost_cny=0.012,
            started_at=now - timedelta(hours=2),
            is_eval=False,
        )
        db_session.add(tr)
        await db_session.flush()
        db_session.add_all(
            [
                TraceSpan(
                    trace_id=tr.id,
                    otel_trace_id=tr.otel_trace_id,
                    otel_span_id="1111111111111111",
                    span_kind="LLM",
                    name="gen_ai.chat",
                    duration_ms=1800,
                    cost_cny=0.012,
                    status=TraceSpan.STATUS_OK,
                    detail={
                        "model": "qwen4-max",
                        "prefix_break_zone": "z1_system_or_tools",
                        "expected_cacheable_tokens": 4000,
                        "cached_tokens": 0,
                        "cache_hit_rate": 0.0,
                        "four_zone": {"z1_sha": "aaa111222333", "z2_sha": "bbb111222333"},
                    },
                    attributes={"gen_ai.request.model": "qwen4-max", "interviewbuddy.prefix_break_zone": "z1_system_or_tools"},
                ),
                TraceSpan(
                    trace_id=tr.id,
                    otel_trace_id=tr.otel_trace_id,
                    otel_span_id="2222222222222222",
                    span_kind="TOOL",
                    name="tool.search_bank",
                    duration_ms=120,
                    status=TraceSpan.STATUS_ERROR,
                    detail={"tool_name": "search_bank", "error_code": "TOOL_TIMEOUT", "result_preview": "timed out"},
                ),
            ]
        )

        # 2. Attach BOTH original root trajectory AND a newer child replay trajectory to the same trace!
        orig_cap = TrajectoryCapture(model="qwen4-max", provider="custom", stop_reason="duplicate_or_rejected_round")
        orig_cap.record_step(
            step_index=0,
            round_no=1,
            messages=[{"role": "user", "content": "ORM-free?"}],
            result=LLMCallResult(ok=True, content="orig", finish_reason="stop", usage={"total_tokens": 100}),
        )
        orig_traj = await persist_trajectory_capture(
            db_session,
            orig_cap,
            workspace_id=test_workspace.id,
            trace_id=tr.id,
            kind="study_chat_react",
            stop_reason="duplicate_or_rejected_round",
        )
        child_cap = TrajectoryCapture(model="qwen4-max", provider="custom", stop_reason="completed")
        child_cap.record_step(
            step_index=0,
            round_no=1,
            messages=[{"role": "user", "content": "ORM-free?"}],
            result=LLMCallResult(ok=True, content="forked", finish_reason="stop", usage={"total_tokens": 90}),
        )
        child_traj = await persist_trajectory_capture(
            db_session,
            child_cap,
            workspace_id=test_workspace.id,
            trace_id=tr.id,
            kind="fork",
            parent_trajectory_id=orig_traj.id,
            fork_from_step=0,
            replay_mode="step_k_fork",
            stop_reason="completed",
        )

        # 3. Also create a project_autopilot trace with all-digit 32-char otel_trace_id + span cache_savings_cny
        ap_tr = Trace(
            workspace_id=test_workspace.id,
            short_code="TR-AUTOP101",
            otel_trace_id="99999999999999999999999999999999",
            kind="project_autopilot",
            title="Autopilot scan",
            status="SUCCESS",
            duration_ms=500,
            cost_cny=1.23,
            started_at=now - timedelta(hours=1),
            is_eval=False,
        )
        db_session.add(ap_tr)
        await db_session.flush()
        db_session.add(
            TraceSpan(
                trace_id=ap_tr.id,
                otel_trace_id=ap_tr.otel_trace_id,
                otel_span_id="3333333333333333",
                span_kind="LLM",
                name="gen_ai.chat",
                duration_ms=400,
                cost_cny=1.23,
                status=TraceSpan.STATUS_OK,
                detail={"cached_tokens": 2000, "expected_cacheable_tokens": 2000, "cache_savings_cny": 0.123},
            )
        )
        await db_session.commit()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            headers = {"X-Api-Token": token}

            # P0-3a: cache_break fault filter MUST match study_chat traces via span prefix_break_zone
            r_cb = await client.get("/ops/traces?days=14&fault=cache_break", headers=headers)
            assert r_cb.status_code == 200
            assert any(it["short_code"] == "TR-624450D4" for it in r_cb.json()["items"])

            # P0-3b: q=<model> search MUST find study_chat traces by model inside span detail
            r_q = await client.get("/ops/traces?days=14&q=qwen4-max", headers=headers)
            assert r_q.status_code == 200
            assert any(it["short_code"] == "TR-624450D4" for it in r_q.json()["items"])

            # P0-1: linked_trajectory_id MUST return ORIGINAL root trajectory, not child fork!
            r_det = await client.get("/ops/traces/TR-624450D4", headers=headers)
            assert r_det.status_code == 200
            det = r_det.json()
            assert det["linked_trajectory_id"] == orig_traj.id, (
                f"Expected original traj {orig_traj.id}, got {det['linked_trajectory_id']} (child={child_traj.id})"
            )
            assert det["linked_trajectory_count"] >= 2
            # P1-8: four_zone_rounds fallback from LLM spans includes cache_hit_rate
            assert len(det["four_zone_rounds"]) >= 1
            assert det["four_zone_rounds"][0]["prefix_break_zone"] == "z1_system_or_tools"
            assert det["four_zone_rounds"][0]["cache_hit_rate"] == 0.0
            # P1-9: title must be redacted
            assert "sk-secret1234567890abcdef" not in (det["title"] or "")

            # P1-9: 32-digit numeric otel_trace_id must not overflow int4 -> 500, and autopilot redacts cost_cny + cache_savings_cny
            r_ap = await client.get("/ops/traces/99999999999999999999999999999999", headers=headers)
            assert r_ap.status_code == 200
            assert r_ap.json()["short_code"] == "TR-AUTOP101"
            assert r_ap.json()["cost_cny"] is None
            assert r_ap.json()["cache_summary"]["cache_savings_cny"] is None

            r_list_ap = await client.get("/ops/traces?days=14&q=TR-AUTOP101", headers=headers)
            assert r_list_ap.status_code == 200
            ap_item = next(it for it in r_list_ap.json()["items"] if it["short_code"] == "TR-AUTOP101")
            assert ap_item["cost_cny"] is None

            # P0-2: /ops/trajectories supports trace_id & q=TR-xxxx filter and returns trace_short_code
            r_tlist = await client.get(f"/ops/trajectories?trace_id={tr.id}", headers=headers)
            assert r_tlist.status_code == 200
            titems = r_tlist.json()["items"]
            assert len(titems) == 2
            assert all(it["trace_short_code"] == "TR-624450D4" for it in titems)

            r_tq = await client.get("/ops/trajectories?q=TR-624450D4", headers=headers)
            assert r_tq.status_code == 200
            assert len(r_tq.json()["items"]) == 2
    finally:
        await _clear_global_obs_tables(db_session)
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_obs_audit_step_k_fork_preserves_inherited_tokens_and_uses_eval_context(
    db_session, test_workspace, monkeypatch
):
    sess = StudySession(
        workspace_id=test_workspace.id,
        title="Replay context session",
        active_mode="free",
        context={"pinned_pack_id": "ai_engineer"},
    )
    db_session.add(sess)
    await db_session.flush()
    msg = StudyMessage(
        session_id=sess.id,
        request_id="req-fork-ctx-1",
        role="assistant",
        project_id=42,
        content="old final",
        status="completed",
        action="reply",
    )
    db_session.add(msg)
    await db_session.flush()

    cap = TrajectoryCapture(model="qwen4-max", provider="custom", stop_reason="completed")
    cap.record_step(
        step_index=0,
        round_no=1,
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "search_bank", "parameters": {"type": "object"}}}],
        result=LLMCallResult(
            ok=True,
            content="",
            tool_calls=(ToolCallItem(id="tc0", name="search_bank", arguments='{"query":"rag"}'),),
            finish_reason="tool_calls",
            usage={"prompt_tokens": 300, "completion_tokens": 100, "total_tokens": 400},
        ),
        tool_observations=[
            {"tool_call_id": "tc0", "tool_name": "search_bank", "status": "ok", "content": '{"hits":1}'}
        ],
    )
    cap.record_step(
        step_index=1,
        round_no=2,
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "tc0", "type": "function", "function": {"name": "search_bank", "arguments": '{"query":"rag"}'}}]},
            {"role": "tool", "tool_call_id": "tc0", "content": '{"hits":1}'},
        ],
        tools=[{"type": "function", "function": {"name": "search_bank", "parameters": {"type": "object"}}}],
        result=LLMCallResult(
            ok=True,
            content="old final",
            finish_reason="stop",
            usage={"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
        ),
    )
    parent = await persist_trajectory_capture(
        db_session,
        cap,
        workspace_id=test_workspace.id,
        session_id=sess.id,
        message_id=msg.id,
        total_tokens=1000,
        stop_reason="completed",
    )
    await db_session.commit()

    captured_ctx: list[dict] = []
    from app.ai.harness.loop import react as react_mod

    orig_react = react_mod.run_bounded_react_loop

    async def spy_react(*args, **kwargs):
        ctx = kwargs.get("ctx")
        captured_ctx.append({"project_id": getattr(ctx, "project_id", None), "pack_id": getattr(ctx, "pack_id", None)})
        return await orig_react(*args, **kwargs)

    monkeypatch.setattr(react_mod, "run_bounded_react_loop", spy_react)

    call_no = 0
    seen_eval_flags: list[bool] = []

    async def fake_llm(msgs, req_tools, req_tc, _round_no):
        nonlocal call_no
        from app.ai.llm.adapter.telemetry_sink import current_eval_context

        seen_eval_flags.append(current_eval_context())
        call_no += 1
        if call_no == 1:
            return LLMCallResult(
                ok=True,
                content="",
                tool_calls=(ToolCallItem(id="tc1", name="search_bank", arguments='{"query":"rag"}'),),
                finish_reason="tool_calls",
                usage={"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
            )
        return LLMCallResult(
            ok=True,
            content="forked final",
            finish_reason="stop",
            usage={"prompt_tokens": 300, "completion_tokens": 50, "total_tokens": 350},
        )

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    child, _steps, diff = await fork_trajectory_at_step(
        db_session,
        parent.id,
        fork_from_step=1,
        llm_caller=fake_llm,
        session_factory=factory,
        cfg_override={"provider": "custom", "model": "qwen4-max", "api_key": "k", "base_url": "http://x"},
    )
    # P1-1: inherited Step 0 (400) + Step 1 (250) + Step 2 (350) = 1000, NOT 600!
    assert child.total_tokens == 1000, f"Expected 1000 total tokens including inherited Step 0, got {child.total_tokens}"
    assert diff["token_delta"] == 0
    # P1-6: replay/fork runs under eval_context(True) so live metrics never pollute production KPIs
    assert seen_eval_flags and all(seen_eval_flags)
    # Review P1-1: AgentToolContext must hydrate real project_id (StudyMessage) & pack_id (StudySession.context)
    assert captured_ctx == [{"project_id": 42, "pack_id": "ai_engineer"}]


@pytest.mark.asyncio
async def test_obs_audit_harness_reasoning_share_model_filter_and_diagnostics_trace_link(
    db_session, test_workspace, monkeypatch
):
    token, factory = await _setup_owner_client(db_session, monkeypatch)
    now = datetime.now(timezone.utc)
    otel_id = "abcdef0123456789abcdef0123456789"
    try:
        await _clear_global_obs_tables(db_session)
        tr = Trace(
            workspace_id=test_workspace.id,
            short_code="TR-DIAG0001",
            otel_trace_id=otel_id,
            kind="study_chat",
            title="Reasoning & diagnostic trace",
            trigger="study_chat",
            status="SUCCESS",
            duration_ms=2000,
            started_at=now - timedelta(minutes=10),
            is_eval=False,
        )
        db_session.add(tr)
        await db_session.flush()
        db_session.add_all(
            [
                TraceSpan(
                    trace_id=tr.id,
                    otel_trace_id=otel_id,
                    otel_span_id="aaaa1111bbbb2222",
                    span_kind="TOOL",
                    name="tool.search_bank",
                    duration_ms=50,
                    status=TraceSpan.STATUS_ERROR,
                    detail={"tool_name": "search_bank", "error_code": "TOOL_TIMEOUT", "model": "model-a"},
                ),
                TraceSpan(
                    trace_id=tr.id,
                    otel_trace_id=otel_id,
                    otel_span_id="cccc1111dddd2222",
                    span_kind="TOOL",
                    name="tool.code_search",
                    duration_ms=50,
                    status=TraceSpan.STATUS_ERROR,
                    detail={"tool_name": "code_search", "error_code": "TOOL_TIMEOUT", "model": "model-b"},
                ),
            ]
        )

        # Normalized usage: completion_tokens=600 ALREADY includes reasoning_tokens=420 -> 70.0% (NOT 41.2%)
        db_session.add_all(
            [
                AgentMetric(
                    workspace_id=test_workspace.id,
                    provider="custom",
                    model="model-a",
                    kind="study_chat",
                    ok=True,
                    duration_ms=1000,
                    stream=True,
                    ttft_ms=200,
                    prompt_tokens=3000,
                    completion_tokens=600,
                    reasoning_tokens=420,
                    total_tokens=3600,
                    trace_id=otel_id,
                    is_eval=False,
                    created_at=now - timedelta(minutes=5),
                ),
                # Fixture row must be excluded!
                AgentMetric(
                    workspace_id=test_workspace.id,
                    provider="fixture",
                    model="fixture-fake-model",
                    kind="study_chat",
                    ok=True,
                    duration_ms=100,
                    completion_tokens=1000,
                    reasoning_tokens=0,
                    total_tokens=1000,
                    is_eval=False,
                    created_at=now - timedelta(minutes=5),
                ),
            ]
        )
        await db_session.commit()

        # P1-1: _record_diagnostic_internal auto-attaches current_correlation_id + current_trace_id
        with bind_correlation_context("corr-audit-1", otel_id):
            await _record_diagnostic_internal(
                category="routing_low_conf",
                outcome="failed",
                severity="warning",
                workspace_id=test_workspace.id,
                error_code="ROUTING_CLARIFICATION_GATE",
                model="model-a",
                summary={"confidence": 0.41, "candidate": "repo"},
                session_factory=factory,
                deduplicate=False,
            )
            await _record_diagnostic_internal(
                category="rag_miss",
                outcome="failed",
                severity="warning",
                workspace_id=test_workspace.id,
                error_code="RAG_ABSTAINED_OR_EMPTY",
                summary={"query": "what is bm25", "abstained": True, "documents_returned": 0},
                session_factory=factory,
                deduplicate=False,
            )

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            headers = {"X-Api-Token": token}
            r = await client.get("/ops/harness/triage?days=14&model=model-a", headers=headers)
            assert r.status_code == 200
            body = r.json()
            # P0-1: reasoning_token_share_pct = 70.0% (not 41.2%)
            assert body["north_star"]["stream"]["reasoning_token_share_pct"] == 70.0
            # P1-8: available_models populated from non-fixture metrics
            assert "model-a" in body["available_models"]
            assert "fixture-fake-model" not in body["available_models"]
            # P0-2: model=model-a filters tool clusters (excludes model-b)
            cluster_tools = [c["tool_name"] for c in body["tool_triage"]["clusters"]]
            assert "search_bank" in cluster_tools
            assert "code_search" not in cluster_tools
            # P1-1: routing low_conf_samples resolves TR-DIAG0001 via auto-attached otel_trace_id
            low_conf = body["context_and_routing"]["routing"]["low_conf_samples"]
            assert any(s["trace_ref"] == "TR-DIAG0001" for s in low_conf)

            # Tab 2 RAG miss_samples also resolves TR-DIAG0001
            r_cog = await client.get("/ops/cognitive/health?days=14", headers=headers)
            assert r_cog.status_code == 200
            cog = r_cog.json()
            assert any(s["trace_ref"] == "TR-DIAG0001" for s in cog["rag"]["miss_samples"])
    finally:
        await _clear_global_obs_tables(db_session)
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_obs_audit_cognitive_rag_p95_no_epoch_double_count_and_stability_alerts_rsi_overview(
    db_session, test_workspace, monkeypatch
):
    token, _ = await _setup_owner_client(db_session, monkeypatch)
    now = datetime.now(timezone.utc)
    try:
        await _clear_global_obs_tables(db_session)
        # Cognitive: 1 parent rag.parallel_gather (800ms) + 4 tiny child rag.* spans (5ms each)
        tr = Trace(
            workspace_id=test_workspace.id,
            short_code="TR-COG00001",
            otel_trace_id="1234567890abcdef1234567890abcdef",
            kind="study_chat",
            title="RAG & Epoch test",
            trigger="study_chat",
            trigger_ref="session:1:msg:7777",
            status="SUCCESS",
            duration_ms=900,
            started_at=now - timedelta(minutes=15),
            is_eval=False,
        )
        db_session.add(tr)
        await db_session.flush()
        db_session.add_all(
            [
                TraceSpan(
                    trace_id=tr.id, otel_trace_id=tr.otel_trace_id, otel_span_id="1000000000000001",
                    span_kind="RETRIEVAL", name="rag.parallel_gather", duration_ms=800, status=TraceSpan.STATUS_OK,
                ),
                *[
                    TraceSpan(
                        trace_id=tr.id, otel_trace_id=tr.otel_trace_id, otel_span_id=f"100000000000001{i}",
                        span_kind="RETRIEVAL", name=f"rag.child_{i}", duration_ms=5, status=TraceSpan.STATUS_OK,
                    )
                    for i in range(4)
                ],
                # Epoch v2 compaction emits context.rolling_summary with compaction_mode="llm_unified_v2"
                TraceSpan(
                    trace_id=tr.id, otel_trace_id=tr.otel_trace_id, otel_span_id="2000000000000001",
                    span_kind="INTERNAL", name="context.rolling_summary", duration_ms=0, status=TraceSpan.STATUS_OK,
                    detail={"compaction_mode": "llm_unified_v2"},
                ),
            ]
        )
        db_session.add(
            AgentMetric(
                workspace_id=test_workspace.id,
                provider="custom",
                model="qwen4-max",
                kind="context.epoch_compaction_v2",
                ok=True,
                duration_ms=320,
                trace_id=tr.otel_trace_id,
                is_eval=False,
                created_at=now - timedelta(minutes=14),
            )
        )

        # Stability: stale OK alert + multi-scope duplicate alert monitor
        db_session.add_all(
            [
                AlertCondition(
                    scope="default",
                    monitor="heartbeat",
                    observation="OK",
                    incident_state="NORMAL",
                    reason="ok",
                    policy_hash="test-hash-1",
                    observed_at=now - timedelta(hours=3),
                    stale_after_seconds=300,
                ),
                AlertCondition(
                    scope="personal-v1",
                    monitor="heartbeat",
                    observation="OK",
                    incident_state="NORMAL",
                    reason="ok",
                    policy_hash="test-hash-2",
                    observed_at=now - timedelta(hours=2),
                    stale_after_seconds=300,
                ),
            ]
        )

        # RSI overview: low-score eval linked to TR-COG00001 via msg:7777
        eval_job = RsiEvalJob(
            workspace_id=test_workspace.id,
            target_kind="study_chat",
            target_id="msg:7777",
            status="COMPLETED",
            is_eval=False,
        )
        db_session.add(eval_job)
        await db_session.flush()
        db_session.add(
            RsiOnlineEval(
                job_id=eval_job.id,
                workspace_id=test_workspace.id,
                target_kind="study_chat",
                target_id="msg:7777",
                rubric_version="v1",
                judge_model="judge-x",
                overall_score=2.2,
                dimension_scores={"accuracy": 2.0},
                failure_tags=["missed_tool"],
                rationale="missed tool call",
                is_eval=False,
                created_at=now - timedelta(minutes=5),
            )
        )
        await db_session.commit()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            headers = {"X-Api-Token": token}
            # P1-2 & P1-3: RAG retrieval counts parent gather only (1 call, 800ms); rolling_summary NOT double-counted
            cog = (await client.get("/ops/cognitive/health?days=14", headers=headers)).json()
            assert cog["rag"]["retrieval"]["calls"] == 1
            assert cog["rag"]["retrieval"]["p95_ms"] == 800
            pipes = {p["name"]: p for p in cog["memory"]["pipelines"]}
            assert pipes["context.epoch_compaction_v2"]["calls"] == 1
            assert pipes["context.rolling_summary"]["calls"] == 0

            # B1: multi-scope deduplicated to 1 monitor, stale heartbeat degraded to UNKNOWN
            stab = (await client.get("/ops/system/stability?days=14", headers=headers)).json()
            hb = [m for m in stab["queues_and_alerts"]["alerts"]["monitors"] if m["monitor"] == "heartbeat"]
            assert len(hb) == 1
            assert hb[0]["observation"] == "UNKNOWN"

            # C3 & C4: RSI overview returns implicit_feedback AND trace_ref on low_score_evals
            rsi = (await client.get("/ops/rsi/overview?days=14", headers=headers)).json()
            assert "implicit_feedback" in rsi and rsi["implicit_feedback"] is not None
            low = [e for e in rsi["low_score_evals"] if e["target_id"] == "msg:7777"]
            assert len(low) == 1
            assert low[0]["trace_ref"] == "TR-COG00001"
    finally:
        await _clear_global_obs_tables(db_session)
        app.dependency_overrides.clear()


def test_obs_audit_user_cancelled_excluded_from_fuse_denominator_and_replay_frozen_cost_basis():
    # P2-4: 1 completed + 1 fuse + 2 user_cancelled -> user_cancelled excluded from fuse numerator (25%, NOT 75%) and tracked via effective_turns=2
    spans = [
        TraceSpan(trace_id=1, name="turn.study_chat", duration_ms=100, status="OK", detail={"turn_stop_reason": "completed"}),
        TraceSpan(trace_id=2, name="turn.study_chat", duration_ms=100, status="ERROR", detail={"turn_stop_reason": "duplicate_or_rejected_round"}),
        TraceSpan(trace_id=3, name="turn.study_chat", duration_ms=100, status="OK", detail={"turn_stop_reason": "user_cancelled"}),
        TraceSpan(trace_id=4, name="turn.study_chat", duration_ms=100, status="OK", detail={"turn_stop_reason": "user_cancelled"}),
    ]
    agg = aggregate_trajectory_spans(spans)
    assert agg["turn_outcomes"]["effective_turns"] == 2
    assert agg["turn_outcomes"]["fuse_interruption_rate"] == 25.0

    # P2-8: replay_frozen rows counted alongside token_only (unknown == 0)
    _sum, unknown, _basis = _finalize_cost(total=3, priced_count=1, priced_sum=0.05, token_only_count=2)
    assert unknown == 0
