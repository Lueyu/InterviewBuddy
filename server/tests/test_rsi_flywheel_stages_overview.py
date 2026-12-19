"""Integration & negative tests for additive 4-stage `flywheel_stages` summary in `/api/v1/ops/rsi/overview`."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.flywheel_stages import build_flywheel_stages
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

            assert "online_judge" in body
            assert "experiments" in body
            assert "tool_reliability" in body
            assert "low_score_evals" in body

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
            fb_track = next(t for t in s2["eligible_top_tracks"] if t["track"] == "track_a_user_feedback")
            assert fb_track["candidates_7d"] == s1["window_7d"]["open_user_feedback"]
            assert fb_track["candidates_open_total"] == s1["open_user_feedback_total"]

            s3 = stages["stage3_gates"]
            assert s3["ledger_exists"] is True
            assert s3["total_runs"] >= 1
            assert s3["blind_holdout"]["verified"] is True
            assert s3["blind_holdout"]["status"] == "VERIFIED"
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


@pytest.mark.asyncio
async def test_flywheel_stages_negative_tampered_blind_corrupt_ledger_cooldown_until_and_tier3_flag(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative tests: tampered blind manifest, missing runtime blind, corrupt ledger, cooldown_until & Tier 3 fuse."""
    # 1. Tampered blind manifest + corrupt ledger with future & past cooldown_until + evolution_activation_enabled=True
    blind_dir = tmp_path / "server" / "acceptance" / "rsi_regression" / "blind"
    blind_dir.mkdir(parents=True)
    (blind_dir / "cases.jsonl").write_text('{"case_key": "b1", "prompt": "tampered"}\n', encoding="utf-8")
    (blind_dir / "manifest.sha256").write_text("0" * 64 + "  cases.jsonl\n", encoding="utf-8")

    now = datetime.now(timezone.utc)
    future_iso = (now + timedelta(days=2)).isoformat()
    past_iso = (now - timedelta(days=2)).isoformat()
    ledger_dir = tmp_path / "docs" / "rsi"
    ledger_dir.mkdir(parents=True)
    (ledger_dir / "ledger.jsonl").write_text(
        "\ufeff{corrupt json line\n"
        + json.dumps({"run_id": "r-fut", "target_domain": "rag", "verdict": "KEEP", "cooldown_until": future_iso}) + "\n"
        + json.dumps({"run_id": "r-past", "target_domain": "prompt", "verdict": "ROLLED_BACK", "cooldown_until": past_iso}) + "\n"
        + json.dumps({"run_id": "r-bad-cd", "target_domain": "routing", "verdict": "ROLLED_BACK", "cooldown_until": "corrupt-ts"}) + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "app.ai.rsi.flywheel_stages.get_settings",
        lambda: SimpleNamespace(evolution_activation_enabled=True),
    )

    # Active FULL_100 experiment with custom full_100_max_abs_error_rate_pct=15.0 and 10% canary error -> HEALTHY (respects custom threshold)
    full100_exp = RsiExperiment(
        id=999,
        slug="exp-full100-custom",
        tier=RsiExperiment.TIER_1,
        target_domain="prompt",
        hypothesis="Custom FULL_100 threshold parity test",
        status=RsiExperiment.STATUS_FULL_100,
        traffic_pct=100,
        guardrails={"full_100_max_abs_error_rate_pct": 15.0},
    )
    stages = await build_flywheel_stages(
        db_session,
        days=7,
        tool_clusters=[{"error_family": "contract_friction", "last_seen_at": None}],
        experiments=[full100_exp],
        exp_items=[{"id": 999, "comparison": {"control": {"calls": 0}, "canary": {"calls": 5, "error_rate_pct": 10.0}, "deltas": {}}}],
        safety_fuse={"tripped": False},
        repo_root=tmp_path,
    )
    # Missing last_seen_at tool cluster counts in 7d ONLY (never blindly in 24h)
    assert stages["stage1_signals"]["window_24h"]["tool_error_clusters"] == 0
    assert stages["stage1_signals"]["window_7d"]["tool_error_clusters"] == 1
    # cooldown_until respected: `rag` active, `prompt` expired, malformed `routing` stays fail-closed!
    assert stages["stage2_triage"]["active_cooldown_domains"] == ["rag", "routing"]
    # Tampered blind manifest blocks Track B eligibility
    assert stages["stage3_gates"]["blind_holdout"]["verified"] is False
    assert stages["stage3_gates"]["blind_holdout"]["status"] == "HASH_MISMATCH"
    track_b = next(t for t in stages["stage2_triage"]["eligible_top_tracks"] if t["track"] == "track_b_ai_quality")
    assert track_b["eligible"] is False
    # Tier 3 flag honestly reflects un-fused state
    assert stages["stage3_gates"]["tier3_evolution_fused_off"] is False
    assert stages["stage3_gates"]["total_runs"] == 3
    # FULL_100 custom guardrail threshold (15.0%) prevents false warning at 10.0%
    assert stages["stage4_rollout"]["watchdog_status"] == "HEALTHY"

    # 2. Missing ledger & missing runtime blind directory -> MISSING_ON_RUNTIME, zero crash
    empty_root = tmp_path / "empty_runtime"
    empty_root.mkdir()
    stages_missing = await build_flywheel_stages(
        db_session,
        days=7,
        tool_clusters=[],
        experiments=[],
        exp_items=[],
        safety_fuse={"tripped": False},
        repo_root=empty_root,
    )
    assert stages_missing["stage3_gates"]["ledger_exists"] is False
    assert stages_missing["stage3_gates"]["blind_holdout"]["status"] == "MISSING_ON_RUNTIME"
    assert stages_missing["stage3_gates"]["blind_holdout"]["verified"] is False
