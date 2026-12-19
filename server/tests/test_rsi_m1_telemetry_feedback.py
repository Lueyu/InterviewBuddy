"""M1 verification tests: RSI attribution context, full-chain telemetry aggregations, feedback API, and G11 worker rollups."""
from __future__ import annotations

from datetime import datetime, timezone

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from app.ai.rsi.context import bind_rsi_attribution, current_rsi_attribution, get_release_sha
from app.ai.telemetry.diagnostics import record_diagnostic
from app.ai.telemetry.metrics import (
    disable_worker_metric_rollup,
    enable_worker_metric_rollup,
    flush_worker_metric_rollups,
    record_llm_call,
    render_prometheus_metrics,
)
from app.ai.telemetry.tracing import add_span, finish_trace, start_trace
from app.main import app
from app.models.metric import AgentMetric
from app.models.rsi import MessageFeedback, WorkerMetricRollup
from app.models.study_chat import StudyMessage, StudySession
from app.models.system_diagnostic import SystemDiagnostic
from app.models.telemetry import TelemetryEvent
from app.models.tool_invocation import ToolInvocation
from app.models.trace import TraceSpan


@pytest.mark.asyncio
async def test_m1_attribution_context_flows_into_metrics_traces_and_diagnostics(db_session, test_workspace, monkeypatch):
    from uuid import uuid4
    from sqlalchemy.ext.asyncio import async_sessionmaker
    import app.db as app_db

    bill_id = f"bill-m1-attr-{uuid4().hex[:8]}"
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    with bind_rsi_attribution(release_sha="abc123def456", experiment_id=42, variant="canary"):
        attr = current_rsi_attribution()
        assert attr.release_sha == "abc123def456"
        assert attr.experiment_id == 42
        assert attr.variant == "canary"

        from app.ai.llm.adapter.telemetry_sink import write_agent_metric

        await write_agent_metric(
            kind="study_chat.generate",
            provider="deepseek",
            model="deepseek-chat",
            duration_ms=420,
            ttft_ms=110,
            usage={"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200},
            ok=True,
            error_kind=None,
            finish_reason="stop",
            stream=True,
            session=db_session,
            cost_cny=0.002,
            cost_basis="configured_price",
            billing_call_id=bill_id,
            workspace_id=test_workspace.id,
            prompt_bundle_version="study_chat:v3",
            cached_tokens=600,
            cache_hit_rate=0.6,
            cache_savings_cny=0.001,
        )
        tr = await start_trace(db_session, test_workspace.id, "study_chat", "M1 Attr Test")
        await finish_trace(db_session, tr, "SUCCESS", 420, 0.002)
        await db_session.commit()

        diag_id = await record_diagnostic(
            category=SystemDiagnostic.CATEGORY_STUDY_CHAT,
            outcome=SystemDiagnostic.OUTCOME_FAILED,
            severity="warning",
            workspace_id=test_workspace.id,
            error_code="REACT_MAX_ROUNDS_REACHED",
            summary={"stop_reason": "max_rounds_reached", "rounds_used": 5, "tool_calls_executed": 9},
            repro_payload={"input": {"question": "api_key=sk-secret-value-123456"}},
        )
        assert diag_id is not None

    metric = await db_session.scalar(
        select(AgentMetric).where(AgentMetric.billing_call_id == bill_id)
    )
    assert metric is not None
    assert metric.release_sha == "abc123def456"
    assert metric.experiment_id == 42
    assert metric.variant == "canary"
    assert tr.release_sha == "abc123def456"
    assert tr.experiment_id == 42
    assert tr.variant == "canary"

    diag = await db_session.get(SystemDiagnostic, diag_id)
    assert diag is not None
    assert diag.release_sha == "abc123def456"
    assert diag.experiment_id == 42
    assert diag.variant == "canary"
    assert "sk-secret-value-123456" not in str(diag.repro_payload)
    assert current_rsi_attribution().release_sha == get_release_sha()


@pytest.mark.asyncio
async def test_m1_worker_metric_rollups_exposed_on_prometheus_scrape(db_session):
    worker_id = "test-worker-g11-rollup"
    try:
        enable_worker_metric_rollup(worker_id)
        record_llm_call(
            provider="deepseek",
            model="deepseek-reasoner",
            kind="assessment.score",
            ok=True,
            duration_ms=850,
            ttft_ms=210,
            prompt_tokens=1500,
            completion_tokens=400,
            cached_tokens=900,
            cache_savings_cny=0.003,
        )
        record_llm_call(
            provider="deepseek",
            model="deepseek-reasoner",
            kind="assessment.score",
            ok=False,
            duration_ms=300,
            error_kind="timeout",
        )
        flushed = await flush_worker_metric_rollups(db_session)
        assert flushed == 2
    finally:
        disable_worker_metric_rollup()

    rows = (
        await db_session.scalars(
            select(WorkerMetricRollup).where(WorkerMetricRollup.worker_id == worker_id)
        )
    ).all()
    assert len(rows) == 2

    payload, _ = await render_prometheus_metrics(db_session)
    text_out = payload.decode("utf-8")
    assert "interviewbuddy_worker_llm_requests_total" in text_out
    assert 'kind="assessment.score"' in text_out
    assert "interviewbuddy_worker_llm_tokens_total" in text_out
    assert "interviewbuddy_worker_llm_errors_total" in text_out
    assert 'error_kind="timeout"' in text_out


@pytest.mark.asyncio
async def test_m1_feedback_endpoint_and_ops_summary_trajectory_and_feedback(db_session, test_workspace, monkeypatch):
    from uuid import uuid4
    from credential_fixtures import enroll_token
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.config import get_settings
    from app.db import get_session

    cfg = get_settings()
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(cfg, "api_token", "owner-" + uuid4().hex)
    await enroll_token(db_session, cfg.api_token)

    sess = StudySession(workspace_id=test_workspace.id, title="M1 Feedback Session", status="active", context={})
    db_session.add(sess)
    await db_session.flush()
    user_msg = StudyMessage(
        session_id=sess.id,
        request_id="req-m1-fb-1",
        role="user",
        content="解释一下 HNSW iterative scan 原理",
        status="completed",
        action="explain",
        coach={},
        sources=[],
    )
    asst_msg = StudyMessage(
        session_id=sess.id,
        request_id="req-m1-fb-1",
        role="assistant",
        content="这是一个简化回答",
        status="completed",
        action="explain",
        model="deepseek-chat",
        coach={"mode": "auto", "trace": {"correlation_id": "corr-fb-1"}},
        sources=[],
    )
    db_session.add_all([user_msg, asst_msg])

    tr = await start_trace(db_session, test_workspace.id, "study_chat", "Trajectory Test")
    add_span(
        db_session, tr, "turn.study_chat", 900, span_kind="SERVER",
        detail={"react_stop_reason": "max_rounds_reached", "react_rounds_used": 5, "react_tool_calls": 6},
    )
    add_span(
        db_session, tr, "router.hybrid", 20, span_kind="ROUTER",
        detail={"tier": "clarification_gate", "confidence": 0.42},
    )
    add_span(
        db_session, tr, "rag.parallel_gather", 120, span_kind="RETRIEVAL",
        detail={"source_count": 0, "rag_diagnostics": {"abstained": True, "rewrite_triggered": True}},
    )
    add_span(
        db_session, tr, "tool.search_bank", 65, span_kind="TOOL", status=TraceSpan.STATUS_ERROR,
        detail={"tool_name": "search_bank", "tool_status": "error", "truncated": True},
    )
    add_span(
        db_session, tr, "gen_ai.chat · context_shrink", 400, span_kind="LLM", status=TraceSpan.STATUS_HEALED,
        detail={"retry_kind": "context_shrink", "self_healed": True},
    )
    add_span(db_session, tr, "context.rolling_summary", 10, span_kind="INTERNAL", detail={"compaction_mode": "llm"})
    await finish_trace(db_session, tr, "SUCCESS", 900, 0.004)

    db_session.add(
        ToolInvocation(
            workspace_id=test_workspace.id,
            session_id=sess.id,
            tool_name="propose_study_note",
            side_effect_level="PROPOSAL_WRITE",
            idempotency_key=f"m1-hitl-key-{uuid4().hex[:8]}",
            arguments_json={"title": "Test Note"},
            status="EXECUTED",
        )
    )
    from sqlalchemy import delete

    db_session.add(
        TelemetryEvent(
            client_id="m1_client_0001",
            event="chat.regenerate",
            page="/chat",
            created_at=datetime.now(timezone.utc),
        )
    )
    await db_session.commit()

    import app.db as app_db

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(app_db, "SessionLocal", factory)

    async def request_db():
        async with factory() as conn:
            yield conn

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    headers = {"X-Api-Token": cfg.api_token, "X-Workspace": test_workspace.slug}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            fb_res = await client.post(
                f"/api/v1/study/sessions/{sess.id}/messages/{asst_msg.id}/feedback",
                headers=headers,
                json={"rating": "down", "reason_tag": "inaccurate", "note": "缺少过滤空洞说明"},
            )
            assert fb_res.status_code == 200, fb_res.text
            body = fb_res.json()
            assert body["rating"] == "down"
            assert body["reason_tag"] == "inaccurate"

            sess_res = await client.get(f"/api/v1/study/sessions/{sess.id}", headers=headers)
            assert sess_res.status_code == 200
            msgs = sess_res.json()["messages"]
            hydrated_asst = next(m for m in msgs if m["id"] == asst_msg.id)
            assert hydrated_asst["feedback"]["rating"] == "down"
            assert hydrated_asst["feedback"]["reason_tag"] == "inaccurate"

            ops_res = await client.get("/api/v1/ops/metrics/summary?days=14", headers=headers)
            assert ops_res.status_code == 200, ops_res.text
            summary = ops_res.json()
            assert "by_prompt_version" in summary["agent"]
            assert "by_release_sha" in summary["agent"]
            traj = summary["trajectory"]
            assert traj["router_tiers"].get("clarification_gate", 0) >= 1
            assert traj["rag"]["calls"] >= 1
            assert traj["rag"]["abstention_rate"] is not None
            assert traj["react"]["turns"] >= 1
            assert traj["react"]["stop_reasons"].get("max_rounds_reached", 0) >= 1
            assert any(t["tool"] == "search_bank" and t["errors"] >= 1 for t in traj["tools"])
            assert traj["self_heal_count"] >= 1
            assert traj["compactions"] >= 1
            assert traj["hitl"]["total"] >= 1

            fb_block = summary["feedback"]
            assert fb_block["down"] >= 1
            assert any(t["tag"] == "inaccurate" for t in fb_block["top_reason_tags"])
            assert fb_block["implicit_negative"]["chat.regenerate"] >= 1

            exp_res = await client.get(
                "/api/v1/ops/diagnostics/export?format=markdown&days=14&include=kpi,trajectory,feedback",
                headers=headers,
            )
            assert exp_res.status_code == 200
            assert "Prefix KV-Cache" in exp_res.text
            assert "Agent 轨迹与工具效率" in exp_res.text
            assert "用户显式与隐式反馈" in exp_res.text

        async with factory() as check_db:
            fb_diag = await check_db.scalar(
                select(SystemDiagnostic).where(
                    SystemDiagnostic.category == SystemDiagnostic.CATEGORY_STUDY_CHAT,
                    SystemDiagnostic.error_code == "USER_FEEDBACK_INACCURATE",
                )
            )
            assert fb_diag is not None
            fb_row = await check_db.scalar(
                select(MessageFeedback).where(MessageFeedback.message_id == asst_msg.id)
            )
            assert fb_row is not None
            assert fb_row.rating == "down"
    finally:
        await db_session.execute(delete(TelemetryEvent).where(TelemetryEvent.client_id == "m1_client_0001"))
        await db_session.commit()
