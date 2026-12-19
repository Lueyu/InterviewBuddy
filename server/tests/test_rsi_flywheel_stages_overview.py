"""Integration tests for additive 4-stage `flywheel_stages` summary in `/api/v1/ops/rsi/overview`."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.overrides import invalidate_override_cache
from app.db import get_session
from app.main import app
from app.models.eval import EvalFeedbackSnapshot
from app.models.metric import AgentMetric
from app.models.rsi import RsiEvalJob, RsiExperiment, RsiExperimentEvent, RsiOnlineEval
from app.models.system_diagnostic import SystemDiagnostic
from app.models.trace import Trace, TraceSpan
from app.models.workspace import Workspace


@pytest.mark.asyncio
async def test_ops_rsi_overview_includes_4_stage_flywheel_telemetry(
    db_session: AsyncSession,
    test_workspace: Workspace,
) -> None:
    """Verify `/api/v1/ops/rsi/overview` returns additive `flywheel_stages` across all 4 SOTA stages."""
    tag = uuid4().hex[:8]
    now = datetime.now(timezone.utc)
    owner_token = f"ib-owner-flywheel-{tag}-{uuid4().hex}"
    await enroll_token(db_session, owner_token)

    # Seed Stage 1 signals: 1 Online Judge low score (24h), 1 SystemDiagnostic failure (24h),
    # 1 actionable tool error span (24h), 1 open user feedback + 1 resolved feedback (should not count as open)
    job = RsiEvalJob(
        workspace_id=test_workspace.id,
        target_kind="study_chat",
        target_id=f"msg:{tag}",
        status=RsiEvalJob.STATUS_COMPLETED,
        payload_snapshot={},
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        RsiOnlineEval(
            job_id=job.id,
            workspace_id=test_workspace.id,
            target_kind="study_chat",
            target_id=job.target_id,
            rubric_version="v1",
            judge_model="qwen-max",
            same_family_judge=False,
            overall_score=2.1,
            dimension_scores={"groundedness": 2.0},
            failure_tags=["hallucination"],
            rationale="Unsupported claim",
            created_at=now - timedelta(hours=1),
        )
    )
    db_session.add(
        SystemDiagnostic(
            workspace_id=test_workspace.id,
            category="podcast",
            outcome=SystemDiagnostic.OUTCOME_FAILED,
            severity="error",
            error_code="PODCAST_SCRIPT_FAILED",
            summary={"fingerprint": f"fp-stage1-{tag}", "message": "Script failed"},
            created_at=now - timedelta(hours=2),
        )
    )
    trace = Trace(
        workspace_id=test_workspace.id,
        short_code=f"tr{tag[:6]}",
        kind="study_chat",
        title="Stage1 tool trace",
        status=Trace.STATUS_SUCCESS,
        started_at=now - timedelta(hours=1),
    )
    db_session.add(trace)
    await db_session.flush()
    db_session.add(
        TraceSpan(
            trace_id=trace.id,
            name="tool.run_workflow",
            span_kind="TOOL",
            status=TraceSpan.STATUS_ERROR,
            started_at=now - timedelta(hours=1),
            detail={
                "tool_name": "run_workflow",
                "tool_target": "run_workflow:study_plan.create",
                "error_code": "INVALID_WORKFLOW_PARAMS",
                "validation_fields": ["target_days"],
            },
        )
    )
    db_session.add_all([
        EvalFeedbackSnapshot(
            workspace_id=test_workspace.id,
            source_kind="global_feedback",
            status="NEW",
            route="/library",
            viewport="1440x900",
            note=f"Open feedback {tag}",
            created_at=now - timedelta(hours=1),
        ),
        EvalFeedbackSnapshot(
            workspace_id=test_workspace.id,
            source_kind="global_feedback",
            status="RESOLVED",
            route="/library",
            viewport="1440x900",
            note=f"Resolved feedback {tag}",
            created_at=now - timedelta(hours=1),
        ),
    ])

    # Seed Stage 4 active degraded experiment + watchdog event -> watchdog_status == BREACHED
    exp = RsiExperiment(
        slug=f"exp-stage4-{tag}",
        tier=RsiExperiment.TIER_1,
        target_domain="prompt",
        hypothesis="Test breached canary surfaced in stage4_rollout",
        status=RsiExperiment.STATUS_CANARY_10,
        traffic_pct=10,
        guardrails={"quality_min_samples": 3, "max_error_rate_delta_pp": 5.0, "min_distinct_workspaces": 1},
    )
    db_session.add(exp)
    await db_session.flush()
    for _ in range(4):
        db_session.add(
            AgentMetric(
                workspace_id=test_workspace.id,
                kind="study_chat.generate",
                model="test-model",
                ok=True,
                duration_ms=300,
                experiment_id=exp.id,
                variant="control",
            )
        )
        db_session.add(
            AgentMetric(
                workspace_id=test_workspace.id,
                kind="study_chat.generate",
                model="test-model",
                ok=False,
                duration_ms=350,
                error_kind="internal_error",
                experiment_id=exp.id,
                variant="canary",
            )
        )
    db_session.add(
        RsiExperimentEvent(
            experiment_id=exp.id,
            actor="watchdog",
            action="auto_rollback",
            from_status="CANARY_10",
            to_status="ROLLED_BACK",
            detail={"reasons": ["synthetic_test"]},
        )
    )
    await db_session.commit()

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    headers = {"X-Api-Token": owner_token, "X-Workspace": test_workspace.slug}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/v1/ops/rsi/overview?days=14", headers=headers)
            assert resp.status_code == 200, resp.text
            body = resp.json()

            # Existing fields remain backward compatible
            assert "online_judge" in body
            assert "experiments" in body
            assert "tool_reliability" in body
            assert "low_score_evals" in body

            # New additive 4-stage flywheel summary
            stages = body["flywheel_stages"]
            s1 = stages["stage1_signals"]
            assert s1["window_24h"]["judge_bad_cases"] >= 1
            assert s1["window_24h"]["system_error_clusters"] >= 1
            assert s1["window_24h"]["tool_error_clusters"] >= 1
            assert s1["window_24h"]["open_user_feedback"] >= 1
            assert s1["window_7d"]["judge_bad_cases"] >= s1["window_24h"]["judge_bad_cases"]
            assert s1["open_user_feedback_total"] >= 1

            s2 = stages["stage2_triage"]
            assert isinstance(s2["active_cooldown_domains"], list)
            assert s2["daily_budget_cap_cny"] == 200.0
            assert s2["daily_budget_remaining_cny"] >= 0.0
            assert len(s2["eligible_top_tracks"]) == 4

            s3 = stages["stage3_gates"]
            assert s3["ledger_exists"] is True
            assert s3["total_runs"] >= 1
            assert s3["blind_holdout"]["verified"] is True
            assert s3["tier3_evolution_fused_off"] is True

            s4 = stages["stage4_rollout"]
            assert s4["active_experiments_count"] >= 1
            assert s4["soak_stage"] in {"CANARY_10", "CANARY_30", "FULL_100", "SOAK", "DEV_ONLY"}
            assert s4["watchdog_status"] == "BREACHED"
            assert any(f"exp-stage4-{tag}" in r for r in s4["watchdog_reasons"])
            assert s4["latest_watchdog_event"] is not None
            assert s4["latest_watchdog_event"]["action"] == "auto_rollback"
    finally:
        app.dependency_overrides.pop(get_session, None)
        invalidate_override_cache()
