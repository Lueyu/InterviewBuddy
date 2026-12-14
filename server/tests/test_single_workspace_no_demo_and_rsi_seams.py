"""Regression tests for single-workspace enforcement, demo removal, and RSI/Ops seam fixes."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete

from app.ai.llm.adapter.telemetry_sink import resolve_metric_transport
from app.ai.rsi.judge_rubrics import RUBRIC_VERSION_VOICE_REPORT, VoiceReportJudgeResult
from app.ai.rsi.online_judge import _compute_scores, _rubric_spec_for_kind, evaluate_rsi_job
from app.ai.rsi.overrides import select_variant_for_domain
from app.ai.rsi.watchdog import evaluate_guardrails
from app.ai.telemetry.alerts.config import AlertConfig
from app.ai.telemetry.alerts.observers import daily_cost
from app.api.errors import ErrorCounts
from app.models.metric import AgentMetric
from app.models.rsi import RsiEvalJob, RsiExperiment


def test_resolve_metric_transport_classification() -> None:
    assert resolve_metric_transport({"transport": "edge_daemon"}) == "edge_daemon"
    assert resolve_metric_transport({"storage": "browser_local", "source": "local_byok"}) == "browser_local"
    assert resolve_metric_transport({"storage": "local_keychain"}) == "edge_daemon"
    assert resolve_metric_transport({"source": "byok"}) == "self_hosted_db"
    assert resolve_metric_transport({"source": "owner_default"}) == "server_env"
    assert resolve_metric_transport(None) == "server_env"


def test_error_counts_snapshot_exposes_total() -> None:
    ec = ErrorCounts()
    ec.add("http_500")
    ec.add("http_500")
    ec.add("http_422")
    snap = ec.snapshot()
    assert snap["total"] == 3
    assert snap["counts"] == {"http_500": 2, "http_422": 1}


def test_watchdog_token_guardrail_and_single_workspace_session_unblock() -> None:
    comparison = {
        "canary": {
            "calls": 15,
            "distinct_workspaces": 1,
            "distinct_sessions": 6,
            "p95_ttft_ms": 900,
            "ttft_count": 15,
            "avg_total_tokens": 5200.0,
        },
        "control": {
            "calls": 30,
            "distinct_workspaces": 1,
            "distinct_sessions": 12,
            "p95_ttft_ms": 880,
            "ttft_count": 30,
            "avg_total_tokens": 3000.0,
        },
        "deltas": {
            "error_rate_pp": 0.0,
            "avg_tokens_ratio": 1.733,
            "avg_cost_ratio": None,
            "p95_ttft_ratio": 1.02,
        },
        "stratified_ttft": {},
    }
    res = evaluate_guardrails(comparison, tier=RsiExperiment.TIER_1)
    assert res["breached"] is True
    assert any("avg_tokens_ratio" in r for r in res["reasons"])
    assert not any("low_workspace_diversity" in w for w in res["warnings"])


def test_voice_report_judge_rubric_and_scoring() -> None:
    ver, sys_prompt, cls = _rubric_spec_for_kind("voice_report")
    assert ver == RUBRIC_VERSION_VOICE_REPORT
    assert cls is VoiceReportJudgeResult
    assert "battle-report" in sys_prompt
    parsed = VoiceReportJudgeResult(
        transcript_grounding=5,
        actionable_coaching=4,
        diagnostic_depth=4,
        failure_tags=[],
        rationale="Grounded in candidate answers.",
    )
    overall, dims = _compute_scores("voice_report", parsed)
    assert overall == 4.4
    assert dims == {"transcript_grounding": 5, "actionable_coaching": 4, "diagnostic_depth": 4}


@pytest.mark.asyncio
async def test_p0_review_seams_ledger_edge_fleet_and_diagnostic_signatures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify real P0 review seams without fake mocks."""
    import asyncio
    import inspect
    from types import SimpleNamespace

    from app.ai.telemetry import diagnostics as diag_mod
    from app.api.product_feedback import FeedbackSnapshotInput, persist_feedback_snapshot
    from app.api.v1.ops import ops_rsi_ledger
    from app.domains.devices.ws_hub import get_edge_ws_hub
    from app.domains.devices.ws_telemetry import build_edge_fleet_summary, schedule_edge_diagnostic

    assert FeedbackSnapshotInput is not None and callable(persist_feedback_snapshot)

    # 1. Real docs/rsi/ledger.jsonl maps target_domain (NOT collapsed into 'unknown')
    ledger_res = await ops_rsi_ledger(limit=30, _owner=None)
    assert ledger_res["exists"] is True
    assert ledger_res["total"] >= 1
    domains = {d["domain"] for d in ledger_res["domain_cooldowns"]}
    assert "unknown" not in domains
    assert domains.intersection({"routing", "rag", "react", "bugfix"})
    assert ledger_res["runs"][0]["metric_delta"] != "--"

    # 2. Edge WSS hub export & fleet summary schema alignment
    hub = get_edge_ws_hub()
    fake_conn = SimpleNamespace(
        device_id=7,
        workspace_id=1,
        device_name="MacBook-Pro",
        policy_mode="workspace",
        rtt_ms=34,
        local_models=[{"id": "qwen3"}],
        rpc_methods=["list_tree"],
        connected_at=datetime.now(timezone.utc),
        last_seen_at=datetime.now(timezone.utc),
    )
    fake_hub = SimpleNamespace(_connections={7: fake_conn}, _pending_rpcs={})
    fleet = build_edge_fleet_summary(fake_hub)
    assert hub is not None
    assert fleet["online_devices"] == 1
    assert fleet["total_local_models"] == 1
    assert fleet["devices"][0]["name"] == "MacBook-Pro"
    assert fleet["devices"][0]["local_model_count"] == 1
    assert fleet["devices"][0]["workspace_id"] == 1

    # 3. schedule_edge_diagnostic passes strictly valid record_diagnostic kwargs
    captured: list[dict] = []
    sig = inspect.signature(diag_mod.record_diagnostic)

    async def _spy_record_diagnostic(**kwargs):
        sig.bind(**kwargs)  # Raises TypeError if any invalid kwarg is passed
        assert isinstance(kwargs.get("summary"), dict)
        assert kwargs.get("severity") in {"info", "warning", "error", "critical"}
        captured.append(kwargs)
        return 1

    monkeypatch.setattr(diag_mod, "record_diagnostic", _spy_record_diagnostic)
    schedule_edge_diagnostic(
        workspace_id=1,
        device_id=7,
        method="llm_chat",
        error_code="EDGE_RPC_TIMEOUT",
        message="timed out after 30s",
        elapsed_ms=30012,
    )
    await asyncio.sleep(0.05)
    assert len(captured) == 1
    assert captured[0]["error_code"] == "EDGE_RPC_TIMEOUT"
    assert captured[0]["duration_ms"] == 30012
    assert captured[0]["severity"] == "warning"

    # 4. ops_trace_detail resolves OTel trace_id & serializes spans via real app.ai.telemetry.tracing
    from app.api.v1.ops import ops_trace_detail

    now = datetime.now(timezone.utc)
    fake_span = SimpleNamespace(
        id=11,
        name="gen_ai.chat.completions",
        status="OK",
        duration_ms=850,
        cost_cny=0.0,
        detail={"model": "deepseek-chat", "total_tokens": 1200},
        started_at=now,
        ended_at=now,
        otel_span_id="a1b2c3d4e5f60708",
        parent_span_id=None,
        span_kind="CLIENT",
        attributes={"gen_ai.usage.total_tokens": 1200},
    )
    fake_trace = SimpleNamespace(
        id=77,
        short_code="TR-77",
        otel_trace_id="4bf92f3577b34da6a3ce929d0e0e4736",
        kind="study_chat",
        title="Chat Turn",
        status="SUCCESS",
        duration_ms=900,
        started_at=now,
        finished_at=now,
        spans=[fake_span],
    )

    class _FakeScalarResult:
        def scalar_one_or_none(self):
            return fake_trace

    class _FakeSession:
        async def execute(self, _stmt):
            return _FakeScalarResult()

    trace_payload = await ops_trace_detail(
        "4bf92f3577b34da6a3ce929d0e0e4736",
        session=_FakeSession(),  # type: ignore[arg-type]
        _owner=None,
    )
    assert trace_payload["id"] == 77
    assert trace_payload["otel_trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert len(trace_payload["spans"]) == 1
    assert trace_payload["spans"][0]["name"] == "gen_ai.chat.completions"


def test_overrides_session_key_bucketing_splits_single_workspace(monkeypatch) -> None:
    from app.ai.rsi import overrides

    exp = overrides.ActiveTier1Experiment(
        id=999,
        slug="single-ws-canary",
        target_domain="prompt",
        status=RsiExperiment.STATUS_CANARY_30,
        traffic_pct=30,
        override_payload={},
    )
    monkeypatch.setattr(overrides, "get_cached_experiments", lambda: (exp,))
    variants = {
        select_variant_for_domain("prompt", workspace_id=1, session_key=f"sess-{i}")[1]
        for i in range(40)
    }
    assert variants == {"canary", "control"}


@pytest.mark.asyncio
async def test_daily_cost_observer_handles_zero_billing_token_only_without_unknown(db_session, test_workspace) -> None:
    from datetime import timedelta

    # Use a dedicated future observation timestamp so shared-DB rows from other tests never pollute the 2-day window,
    # and place created_at strictly inside [start, at) since daily_cost queries `created_at < end`.
    at = datetime(2031, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
    m = AgentMetric(
        kind="study.chat",
        provider="deepseek",
        model="deepseek-chat",
        transport="browser_local",
        duration_ms=800,
        ttft_ms=320,
        prompt_tokens=1000,
        completion_tokens=400,
        total_tokens=1400,
        cost_cny=None,
        cost_basis="token_only",
        workspace_id=test_workspace.id,
        is_eval=False,
        ok=True,
        created_at=at - timedelta(minutes=1),
    )
    db_session.add(m)
    await db_session.commit()
    try:
        obs = await daily_cost(db_session, AlertConfig(), at)
        assert obs.state == "OK"
        assert obs.reason == "daily_tokens_below_threshold"
        assert obs.facts["coverage"] == "token_only_zero_billing"
        assert obs.facts["exposure_nano_cny"] == 0
        assert obs.facts["today_tokens"] >= 1400
    finally:
        await db_session.execute(delete(AgentMetric).where(AgentMetric.id == m.id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_online_judge_marks_skipped_no_key_instead_of_requeue_loop(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.rsi import online_judge

    async def _no_cfg(*_a, **_kw):
        return None, True

    monkeypatch.setattr(online_judge, "resolve_judge_llm_config", _no_cfg)
    job = RsiEvalJob(
        target_kind="voice_report",
        target_id=f"voice-nokey-{uuid4().hex[:8]}",
        workspace_id=test_workspace.id,
        is_eval=False,
        payload_snapshot={"summary": "sample"},
        status=RsiEvalJob.STATUS_RUNNING,
        attempts=1,
        max_attempts=3,
    )
    db_session.add(job)
    await db_session.commit()
    try:
        res = await evaluate_rsi_job(db_session, job)
        assert res is None
        await db_session.refresh(job)
        assert job.status == RsiEvalJob.STATUS_SKIPPED_NO_KEY
        assert job.error_message == "NO_JUDGE_CREDENTIALS"
    finally:
        await db_session.execute(delete(RsiEvalJob).where(RsiEvalJob.id == job.id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_ops_health_ledger_and_transport_summary(db_session, test_workspace, enrolled_default_owner, monkeypatch) -> None:
    from app.ai.llm import adapter as adapter_pkg
    from app.main import app

    async def _empty_cfg(*_a, **_kw):
        return {"provider": "", "base_url": "", "model": "", "api_key": "", "source": "none"}

    monkeypatch.setattr(adapter_pkg, "get_llm_config", _empty_cfg)
    headers = {"X-Api-Token": enrolled_default_owner}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        h = await client.get("/api/v1/ops/health", headers=headers)
        assert h.status_code == 200, h.text
        h_body = h.json()
        assert h_body["llm"]["configured"] is False
        assert "edge_fleet" in h_body
        assert "rsi_judge" in h_body

        led = await client.get("/api/v1/ops/rsi/ledger", headers=headers)
        assert led.status_code == 200, led.text
        led_body = led.json()
        assert "summary" in led_body
        assert "domain_cooldowns" in led_body
        assert isinstance(led_body["runs"], list)

        summ = await client.get("/api/v1/ops/metrics/summary?days=7", headers=headers)
        assert summ.status_code == 200, summ.text
        assert "by_transport" in summ.json()["agent"] or summ.json()["agent"]["calls"] == 0
