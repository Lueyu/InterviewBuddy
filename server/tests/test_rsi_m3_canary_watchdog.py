"""Tests for RSI Milestone 3: Tier 1 canary overrides, Tier 2 rollback, Watchdog & Ops RSI Control Plane."""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.loop.turn_fuse import DEFAULT_MAX_SCALED_OUTER_TOKENS
from app.ai.rsi.overrides import (
    ActiveTier1Experiment,
    invalidate_override_cache,
    refresh_active_tier1_experiments,
    resolve_prompt_override,
    resolve_rag_overrides,
    resolve_react_budget,
    set_cached_experiments,
    workspace_bucket,
)
from app.ai.rsi.watchdog import evaluate_guardrails, run_watchdog_once
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models.metric import AgentMetric
from app.models.rsi import RsiEvalJob, RsiExperiment, RsiExperimentEvent, RsiOnlineEval
from app.models.system_diagnostic import SystemDiagnostic
from app.models.workspace import Workspace

WORKTREE_ROOT = Path(__file__).resolve().parents[2]
ROLLBACK_SCRIPT = WORKTREE_ROOT / "deploy" / "ops" / "rollback-release.ps1"
WRITE_META_SCRIPT = WORKTREE_ROOT / "deploy" / "ops" / "write-release-meta.ps1"


@dataclass(frozen=True)
class _FakeBudget:
    max_rounds: int = 4
    max_tool_calls: int = 8
    max_total_tokens: int = 16000
    per_tool_timeout_seconds: float = 8.0


def test_tier1_overrides_bucketing_dev_only_and_safety_clamping():
    """Verify deterministic workspace bucketing, DEV_ONLY isolation, 3 central hooks, and safety clamps."""
    invalidate_override_cache()
    try:
        # Deterministic bucketing across calls
        b1 = workspace_bucket(42, 1001)
        b2 = workspace_bucket(42, 1001)
        assert b1 == b2 and 0 <= b1 < 100

        # Hook 1: Prompt override in DEV_ONLY mode isolates regular workspaces
        set_cached_experiments(
            [
                ActiveTier1Experiment(
                    id=101,
                    slug="exp-prompt-dev",
                    target_domain="prompt",
                    status=RsiExperiment.STATUS_DEV_ONLY,
                    traffic_pct=0,
                    override_payload={"prompts": {"study_chat_system": "CANARY PROMPT V2"}},
                ),
                ActiveTier1Experiment(
                    id=102,
                    slug="exp-react-full",
                    target_domain="react",
                    status=RsiExperiment.STATUS_FULL_100,
                    traffic_pct=100,
                    override_payload={
                        "max_rounds": 99,  # must clamp to 30
                        "max_tool_calls": 0,  # must clamp to 1
                        "max_total_tokens": 5_000_000,  # must clamp to DEFAULT_MAX_SCALED_OUTER_TOKENS
                        "per_tool_timeout_seconds": 0.5,  # must clamp to 2.0
                    },
                ),
                ActiveTier1Experiment(
                    id=103,
                    slug="exp-rag-full",
                    target_domain="rag",
                    status=RsiExperiment.STATUS_FULL_100,
                    traffic_pct=100,
                    override_payload={
                        "MIN_CE_ANSWERABLE_SCORE": 0.99,  # clamp to 0.40
                        "MIN_CE_KEEP_SCORE": 0.00001,  # clamp to 0.0005
                        "RELATIVE_CE_KEEP_RATIO": 0.05,  # within [0.001, 0.25]
                    },
                ),
            ]
        )

        # Regular user stays on control in DEV_ONLY
        p_ctrl, attr_ctrl = resolve_prompt_override(
            "study_chat_system", "DEFAULT PROMPT", workspace_id=7, is_developer_or_owner=False
        )
        assert p_ctrl == "DEFAULT PROMPT"
        assert attr_ctrl is not None and attr_ctrl.experiment_id == 101 and attr_ctrl.variant == "control"

        # Owner gets canary override
        p_can, attr_can = resolve_prompt_override(
            "study_chat_system", "DEFAULT PROMPT", workspace_id=7, is_developer_or_owner=True
        )
        assert p_can == "CANARY PROMPT V2"
        assert attr_can is not None and attr_can.experiment_id == 101 and attr_can.variant == "canary"

        # Hook 2: ReAct budget clamped to safe ceilings/floors
        budget, b_attr = resolve_react_budget(_FakeBudget(), workspace_id=7)
        assert budget.max_rounds == 30
        assert budget.max_tool_calls == 1
        assert budget.max_total_tokens == DEFAULT_MAX_SCALED_OUTER_TOKENS
        assert budget.per_tool_timeout_seconds == 2.0
        assert b_attr is not None and b_attr.experiment_id == 102 and b_attr.variant == "canary"

        # Hook 3: Hybrid RAG thresholds clamped to safe bounds
        rag_vals, r_attr = resolve_rag_overrides(
            {
                "MIN_CE_ANSWERABLE_SCORE": 0.05,
                "MIN_CE_KEEP_SCORE": 0.01,
                "RELATIVE_CE_KEEP_RATIO": 0.02,
            },
            workspace_id=7,
        )
        assert rag_vals["MIN_CE_ANSWERABLE_SCORE"] == pytest.approx(0.40)
        assert rag_vals["MIN_CE_KEEP_SCORE"] == pytest.approx(0.0005)
        assert rag_vals["RELATIVE_CE_KEEP_RATIO"] == pytest.approx(0.05)
        assert r_attr is not None and r_attr.experiment_id == 103 and r_attr.variant == "canary"
    finally:
        invalidate_override_cache()


def test_evaluate_guardrails_fatal_and_quality_thresholds():
    """Verify guardrail breach verdicts enforce TTFT triple-gate, Simpson's Paradox stratification, hetero-only judge & causality."""
    # Below quality_min_samples -> no breach
    small_comp = {
        "control": {"calls": 20, "error_rate_pct": 1.0, "p95_ttft_ms": 1000, "judge_count": 20, "judge_avg_score": 4.2},
        "canary": {"calls": 5, "error_rate_pct": 50.0, "p95_ttft_ms": 5000, "judge_count": 5, "judge_avg_score": 1.5},
        "deltas": {"error_rate_pp": 49.0, "p95_ttft_ratio": 5.0, "judge_score_delta": -2.7, "avg_cost_ratio": 2.0},
    }
    assert evaluate_guardrails(small_comp)["breached"] is False

    # TTFT ratio > 1.40x but below 1500ms absolute floor (e.g. 300ms -> 480ms) -> MUST NOT breach
    low_abs_ttft = {
        "control": {"calls": 40, "ttft_count": 40, "error_rate_pct": 1.0, "p95_ttft_ms": 300, "distinct_workspaces": 10},
        "canary": {"calls": 40, "ttft_count": 40, "error_rate_pct": 1.0, "p95_ttft_ms": 480, "distinct_workspaces": 10},
        "deltas": {"error_rate_pp": 0.0, "p95_ttft_ratio": 1.6, "avg_cost_ratio": 1.0},
    }
    assert evaluate_guardrails(low_abs_ttft, tier=RsiExperiment.TIER_1)["breached"] is False

    # TTFT > 1500ms & > 1.40x, but N=15 < ttft_min_samples (30) -> MUST NOT breach on TTFT
    low_n_ttft = {
        "control": {"calls": 30, "ttft_count": 30, "error_rate_pct": 1.0, "p95_ttft_ms": 1000, "distinct_workspaces": 10},
        "canary": {"calls": 15, "ttft_count": 15, "error_rate_pct": 1.0, "p95_ttft_ms": 1800, "distinct_workspaces": 10},
        "deltas": {"error_rate_pp": 0.0, "p95_ttft_ratio": 1.8, "avg_cost_ratio": 1.0},
    }
    assert evaluate_guardrails(low_n_ttft, tier=RsiExperiment.TIER_1)["breached"] is False

    # Simpson's Paradox guard: overall P95 breaches, but only 1/3 context buckets breached -> advisory warning, NO rollback
    simpson_comp = {
        "control": {"calls": 50, "ttft_count": 50, "error_rate_pct": 1.0, "p95_ttft_ms": 1000, "distinct_workspaces": 10},
        "canary": {"calls": 50, "ttft_count": 50, "error_rate_pct": 1.0, "p95_ttft_ms": 1900, "distinct_workspaces": 10},
        "stratified_ttft": {
            "short_lt_2k": {"control_ttft_count": 20, "canary_ttft_count": 15, "control_p95_ttft_ms": 600, "canary_p95_ttft_ms": 650, "p95_ttft_ratio": 1.08},
            "medium_2k_8k": {"control_ttft_count": 20, "canary_ttft_count": 15, "control_p95_ttft_ms": 1100, "canary_p95_ttft_ms": 1150, "p95_ttft_ratio": 1.05},
            "long_ge_8k": {"control_ttft_count": 10, "canary_ttft_count": 20, "control_p95_ttft_ms": 1500, "canary_p95_ttft_ms": 2300, "p95_ttft_ratio": 1.53},
        },
        "deltas": {"error_rate_pp": 0.0, "p95_ttft_ratio": 1.9, "avg_cost_ratio": 1.0},
    }
    simp_res = evaluate_guardrails(simpson_comp, tier=RsiExperiment.TIER_1)
    assert simp_res["breached"] is False
    assert any("stratified_ttft_disagreement" in w for w in simp_res["warnings"])

    # Same-family judge low score -> advisory warning ONLY, NEVER triggers rollback
    same_fam_comp = {
        "control": {"calls": 30, "error_rate_pct": 1.0, "judge_count": 20, "judge_avg_score": 4.3, "judge_hetero_count": 0, "judge_same_family_count": 20},
        "canary": {"calls": 30, "error_rate_pct": 1.0, "judge_count": 20, "judge_avg_score": 2.1, "judge_hetero_count": 0, "judge_same_family_count": 20, "distinct_workspaces": 8},
        "deltas": {"error_rate_pp": 0.0, "judge_score_delta": -2.2, "hetero_judge_score_delta": None},
    }
    sf_res = evaluate_guardrails(same_fam_comp, tier=RsiExperiment.TIER_1)
    assert sf_res["breached"] is False
    assert any("same_family_judge_advisory_only" in w for w in sf_res["warnings"])

    # Incomparable rubric versions -> advisory warning, NO delta rollback
    incomp_rubric = {
        "control": {"calls": 30, "error_rate_pct": 1.0, "judge_hetero_count": 15, "judge_hetero_avg_score": 4.4},
        "canary": {"calls": 30, "error_rate_pct": 1.0, "judge_hetero_count": 15, "judge_hetero_avg_score": 3.2, "distinct_workspaces": 8},
        "deltas": {"error_rate_pp": 0.0, "hetero_judge_score_delta": -1.2, "rubric_incomparable": True},
    }
    ir_res = evaluate_guardrails(incomp_rubric, tier=RsiExperiment.TIER_1)
    assert ir_res["breached"] is False
    assert any("rubric_version_incomparable" in w for w in ir_res["warnings"])

    # Above all thresholds (hetero judge + TTFT triple-gate + error rate + workspace diversity) -> breaches
    big_comp = {
        "control": {"calls": 40, "ttft_count": 40, "error_rate_pct": 1.0, "p95_ttft_ms": 1000, "judge_hetero_count": 15, "judge_hetero_avg_score": 4.2, "distinct_workspaces": 8},
        "canary": {"calls": 35, "ttft_count": 35, "error_rate_pct": 15.0, "p95_ttft_ms": 1800, "judge_hetero_count": 12, "judge_hetero_avg_score": 2.4, "distinct_workspaces": 6},
        "deltas": {"error_rate_pp": 14.0, "p95_ttft_ratio": 1.8, "hetero_judge_score_delta": -1.8, "aligned_canary_hetero_avg": 2.4, "avg_cost_ratio": 1.5},
    }
    res = evaluate_guardrails(big_comp, tier=RsiExperiment.TIER_1)
    assert res["breached"] is True
    assert any("error_rate_delta" in r for r in res["reasons"])
    assert any("p95_ttft_triple_gate" in r for r in res["reasons"])
    assert any("online_judge_abs" in r for r in res["reasons"])
    assert any("online_judge_drop" in r for r in res["reasons"])

    # Fatal healthz failure breaches immediately even with 0 calls
    fatal_res = evaluate_guardrails(
        {"control": {}, "canary": {"calls": 0}, "deltas": {}},
        health_status={"healthz_consecutive_failures": 2},
    )
    assert fatal_res["breached"] is True
    assert fatal_res["severity"] == "fatal"


@pytest.mark.asyncio
async def test_watchdog_tier1_atomic_rollback_and_tier2_soak_lifecycle(
    db_session: AsyncSession,
    test_workspace: Workspace,
    tmp_path: Path,
):
    """Verify Watchdog atomically rolls back breached Tier 1 & Tier 2 (dry-run) and completes healthy Tier 2 soak."""
    tag = uuid4().hex[:8]
    now = datetime.now(timezone.utc)

    # 1. Tier 1 experiment with degraded canary metrics
    exp_t1 = RsiExperiment(
        slug=f"t1-breach-{tag}",
        tier=RsiExperiment.TIER_1,
        target_domain="prompt",
        hypothesis="Test bad prompt canary auto rollback",
        status=RsiExperiment.STATUS_CANARY_10,
        traffic_pct=10,
        override_payload={"prompts": {"study_chat_system": "BAD PROMPT"}},
        guardrails={"quality_min_samples": 3, "max_error_rate_delta_pp": 5.0},
    )
    db_session.add(exp_t1)
    await db_session.flush()

    for i in range(4):
        db_session.add(
            AgentMetric(
                workspace_id=test_workspace.id,
                kind="study_chat.generate",
                model="test-model",
                ok=True,
                duration_ms=400,
                ttft_ms=100,
                experiment_id=exp_t1.id,
                variant="control",
            )
        )
        db_session.add(
            AgentMetric(
                workspace_id=test_workspace.id,
                kind="study_chat.generate",
                model="test-model",
                ok=(i == 0),  # 75% error rate vs 0% control
                duration_ms=500,
                ttft_ms=120,
                experiment_id=exp_t1.id,
                variant="canary",
            )
        )

    # 2. Tier 2 soak experiment past soak_until with healthy metrics -> COMPLETED
    exp_t2_ok = RsiExperiment(
        slug=f"t2-healthy-{tag}",
        tier=RsiExperiment.TIER_2,
        target_domain="workflow",
        hypothesis="Healthy Tier 2 soak completion",
        status=RsiExperiment.STATUS_SOAK,
        traffic_pct=100,
        release_sha=f"ok{tag}"[:12],
        baseline_release_sha=f"bs{tag}"[:12],
        soak_until=now - timedelta(minutes=5),
    )
    db_session.add(exp_t2_ok)

    # 3. Tier 2 soak experiment with fatal healthz breach -> calls rollback-release.ps1 -DryRun
    backup_dir = tmp_path / f"pre-v1-{tag}"
    (backup_dir / "server").mkdir(parents=True)
    (backup_dir / "web-dist").mkdir(parents=True)
    (backup_dir / "web-dist" / "index.html").write_text("<html>prev</html>", encoding="utf-8")
    install_dir = tmp_path / f"install-{tag}"
    install_dir.mkdir(parents=True)

    exp_t2_bad = RsiExperiment(
        slug=f"t2-fatal-{tag}",
        tier=RsiExperiment.TIER_2,
        target_domain="routing",
        hypothesis="Fatal healthz breach triggers Tier 2 rollback",
        status=RsiExperiment.STATUS_SOAK,
        traffic_pct=100,
        release_sha=f"bd{tag}"[:12],
        baseline_release_sha=f"bs{tag}"[:12],
        prev_backup_dir=str(backup_dir),
        soak_until=now + timedelta(hours=20),
    )
    db_session.add(exp_t2_bad)
    await db_session.commit()

    # Load into Tier 1 cache before running watchdog
    cached_before = await refresh_active_tier1_experiments(db_session)
    assert any(e.id == exp_t1.id for e in cached_before)

    # First pass without health fault: T1 rolls back, T2 healthy completes, T2 bad stays SOAK
    out1 = await run_watchdog_once(db_session, health_status={})
    by_slug1 = {r["slug"]: r for r in out1}
    assert by_slug1[exp_t1.slug]["action"] == "auto_rollback"
    assert by_slug1[exp_t2_ok.slug]["action"] == "soak_completed"
    assert by_slug1[exp_t2_bad.slug]["action"] == "none"

    await db_session.refresh(exp_t1)
    assert exp_t1.status == RsiExperiment.STATUS_ROLLED_BACK
    assert exp_t1.traffic_pct == 0
    assert exp_t1.rollback_reason and "error_rate_delta" in exp_t1.rollback_reason

    await db_session.refresh(exp_t2_ok)
    assert exp_t2_ok.status == RsiExperiment.STATUS_COMPLETED

    # Second pass with fatal healthz fault: T2 bad rolls back via rollback-release.ps1 -DryRun
    out2 = await run_watchdog_once(
        db_session,
        health_status={"healthz_consecutive_failures": 2},
        rollback_script=ROLLBACK_SCRIPT,
        install_dir=install_dir,
        dry_run=True,
    )
    by_slug2 = {r["slug"]: r for r in out2}
    assert by_slug2[exp_t2_bad.slug]["action"] == "auto_rollback"
    await db_session.refresh(exp_t2_bad)
    assert exp_t2_bad.status == RsiExperiment.STATUS_ROLLED_BACK

    ev = await db_session.scalar(
        select(RsiExperimentEvent)
        .where(RsiExperimentEvent.experiment_id == exp_t2_bad.id, RsiExperimentEvent.action == "auto_rollback")
        .order_by(RsiExperimentEvent.id.desc())
    )
    assert ev is not None
    assert ev.detail["rollback_script"]["returncode"] == 0
    assert "ROLLBACK_DRY_RUN=OK" in ev.detail["rollback_script"]["stdout"]


def _ps_cmd(script: Path, *args: str) -> list[str]:
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        pytest.skip("Neither powershell nor pwsh available in PATH")
    cmd = [shell, "-NoProfile"]
    if os.name == "nt":
        cmd.extend(["-ExecutionPolicy", "Bypass"])
    cmd.extend(["-File", str(script), *args])
    return cmd


def test_powershell_write_meta_and_rollback_preserves_env_and_venv(tmp_path: Path):
    """Real PowerShell test against isolated temp directories: restores server+web while preserving .env/.venv/logs."""
    install_dir = tmp_path / "app"
    (install_dir / "server" / ".venv").mkdir(parents=True)
    (install_dir / "server" / "logs").mkdir(parents=True)
    (install_dir / "web-dist").mkdir(parents=True)

    # Current broken release files + critical runtime files that MUST survive rollback
    (install_dir / "server" / "app_version.txt").write_text("BROKEN_V2", encoding="utf-8")
    (install_dir / "server" / ".env").write_text("SECRET_KEEP=1", encoding="utf-8")
    (install_dir / "server" / ".venv" / "pyvenv.cfg").write_text("keep_venv=true", encoding="utf-8")
    (install_dir / "server" / "logs" / "app.log").write_text("keep_log=true", encoding="utf-8")
    (install_dir / "web-dist" / "index.html").write_text("<html>BROKEN_V2</html>", encoding="utf-8")

    # Verified pre-release backup
    backup_dir = tmp_path / "backups" / "pre-v2-20261204"
    (backup_dir / "server").mkdir(parents=True)
    (backup_dir / "web-dist").mkdir(parents=True)
    (backup_dir / "server" / "app_version.txt").write_text("STABLE_V1", encoding="utf-8")
    (backup_dir / "server" / ".env").write_text("OLD_BACKUP_ENV_MUST_NOT_OVERWRITE", encoding="utf-8")
    (backup_dir / "web-dist" / "index.html").write_text("<html>STABLE_V1</html>", encoding="utf-8")

    # 1. Write RELEASE_META.json via write-release-meta.ps1
    meta_proc = subprocess.run(
        _ps_cmd(
            WRITE_META_SCRIPT,
            "-InstallDir",
            str(install_dir),
            "-ReleaseSha",
            "abc1234567",
            "-BaselineReleaseSha",
            "0001112223",
            "-PreviousBackupDir",
            str(backup_dir),
        ),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert meta_proc.returncode == 0, meta_proc.stderr
    assert (install_dir / "RELEASE_META.json").exists()

    # 2. Run rollback-release.ps1 reading BackupDir from RELEASE_META.json with -SkipServiceRestart
    rb_proc = subprocess.run(
        _ps_cmd(
            ROLLBACK_SCRIPT,
            "-InstallDir",
            str(install_dir),
            "-SkipServiceRestart",
        ),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert rb_proc.returncode == 0, rb_proc.stderr
    assert "ROLLBACK_OK=TRUE" in rb_proc.stdout
    assert (install_dir / "server" / "app_version.txt").read_text(encoding="utf-8") == "STABLE_V1"
    assert (install_dir / "web-dist" / "index.html").read_text(encoding="utf-8") == "<html>STABLE_V1</html>"
    # Runtime secrets, venv, and logs MUST remain untouched
    assert (install_dir / "server" / ".env").read_text(encoding="utf-8") == "SECRET_KEEP=1"
    assert (install_dir / "server" / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8") == "keep_venv=true"
    assert (install_dir / "server" / "logs" / "app.log").read_text(encoding="utf-8") == "keep_log=true"


@pytest.mark.asyncio
async def test_ops_rsi_endpoints_owner_auth_lifecycle_and_redacted_pull(
    db_session: AsyncSession,
    test_workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify /ops/rsi/* CRUD, state transition guard (409), overview aggregation, and redacted pull bundle."""
    cfg = get_settings()
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(cfg, "api_token", "owner-" + uuid4().hex)
    await enroll_token(db_session, cfg.api_token)
    tag = uuid4().hex[:8]

    # Seed a low-score online eval + failed diagnostic containing a fake secret to verify redaction
    job = RsiEvalJob(
        target_kind="study_chat",
        target_id=f"msg:m3:{tag}",
        workspace_id=test_workspace.id,
        status=RsiEvalJob.STATUS_COMPLETED,
        payload_snapshot={
            "user_query": "Authorization: Bearer sk-secret-token-should-be-redacted-1234567890",
            "assistant_answer": "weak answer",
        },
    )
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        RsiOnlineEval(
            job_id=job.id,
            target_kind="study_chat",
            target_id=job.target_id,
            workspace_id=test_workspace.id,
            judge_model="judge-x",
            rubric_version="v1",
            overall_score=2.0,
            dimension_scores={"correctness": 2, "faithfulness": 2, "relevance": 2, "actionability": 2},
            failure_tags=["hallucination"],
            rationale="Unsupported claim in answer",
        )
    )
    db_session.add(
        SystemDiagnostic(
            workspace_id=test_workspace.id,
            category=SystemDiagnostic.CATEGORY_STUDY_CHAT,
            outcome=SystemDiagnostic.OUTCOME_FAILED,
            error_code="STUDY_STREAM_ERR",
            summary={"detail": "stream interrupted"},
            repro_payload={"input": {"api_key": "sk-proj-supersecretkey999999999999"}},
        )
    )
    await db_session.commit()

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    headers = {"X-Api-Token": cfg.api_token, "X-Workspace": test_workspace.slug}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Unauthenticated -> 401
            unauth = await client.get("/api/v1/ops/rsi/overview")
            assert unauth.status_code == 401

            # Create Tier 1 experiment
            create_res = await client.post(
                "/api/v1/ops/rsi/experiments",
                headers=headers,
                json={
                    "slug": f"exp-api-{tag}",
                    "tier": "tier1_config",
                    "target_domain": "prompt",
                    "hypothesis": "Tighten citation instruction to cut hallucination",
                    "override_payload": {"prompts": {"study_chat_system": "Always cite retrieved docs."}},
                },
            )
            assert create_res.status_code == 201, create_res.text
            exp = create_res.json()
            assert exp["status"] == "DRAFT"

            # Valid transition: DRAFT -> DEV_ONLY -> CANARY_10 -> ROLLED_BACK
            t1 = await client.post(
                f"/api/v1/ops/rsi/experiments/{exp['id']}/transition",
                headers=headers,
                json={"target_status": "DEV_ONLY"},
            )
            assert t1.status_code == 200 and t1.json()["status"] == "DEV_ONLY"

            t2 = await client.post(
                f"/api/v1/ops/rsi/experiments/{exp['id']}/transition",
                headers=headers,
                json={"target_status": "CANARY_10"},
            )
            assert t2.status_code == 200 and t2.json()["traffic_pct"] == 10

            t3 = await client.post(
                f"/api/v1/ops/rsi/experiments/{exp['id']}/transition",
                headers=headers,
                json={"target_status": "ROLLED_BACK", "reason": "manual drill"},
            )
            assert t3.status_code == 200 and t3.json()["status"] == "ROLLED_BACK"

            # Invalid transition out of terminal ROLLED_BACK -> 409
            t4 = await client.post(
                f"/api/v1/ops/rsi/experiments/{exp['id']}/transition",
                headers=headers,
                json={"target_status": "CANARY_30"},
            )
            assert t4.status_code == 409

            # Overview includes Online Judge low scores + our experiment
            ov = await client.get("/api/v1/ops/rsi/overview?days=14", headers=headers)
            assert ov.status_code == 200
            ov_body = ov.json()
            assert ov_body["online_judge"]["total_evaluated"] >= 1
            assert any(e["slug"] == f"exp-api-{tag}" for e in ov_body["experiments"])
            assert any(e["target_id"] == job.target_id for e in ov_body["low_score_evals"])

            # Redacted pull bundle strips API tokens and secrets
            pull = await client.get("/api/v1/ops/rsi/pull?days=14&limit=50", headers=headers)
            assert pull.status_code == 200
            pull_text = pull.text
            assert "sk-secret-token-should-be-redacted-1234567890" not in pull_text
            assert "sk-proj-supersecretkey999999999999" not in pull_text
            pull_body = pull.json()
            assert pull_body["schema"] == "interviewbuddy.rsi_pull_bundle.v1"
            assert pull_body["redacted"] is True
            assert pull_body["next_cursor"]
            assert any(bc["case_key"] == f"judge:study_chat:{job.target_id}" for bc in pull_body["bad_cases"])
    finally:
        app.dependency_overrides.pop(get_session, None)
        invalidate_override_cache()


@pytest.mark.asyncio
async def test_m5_tier1_attribution_propagation_and_watchdog_health_probe(
    db_session: AsyncSession,
    test_workspace: Workspace,
    tmp_path: Path,
):
    """Verify Tier 1 hooks propagate attribution into bound ContextVar and collect_health_status tracks /healthz."""
    from app.ai.rsi.context import bind_rsi_attribution, current_rsi_attribution
    from app.ai.rsi.overrides import ensure_tier1_overrides_fresh
    from app.ai.rsi.watchdog import collect_health_status

    invalidate_override_cache()
    tag = uuid4().hex[:8]
    exp = RsiExperiment(
        slug=f"t1-ctx-{tag}",
        tier=RsiExperiment.TIER_1,
        target_domain="prompt",
        hypothesis="Test DEV_ONLY ContextVar propagation",
        status=RsiExperiment.STATUS_DEV_ONLY,
        traffic_pct=0,
        override_payload={"prompts": {"study_chat_system": "DEV CANARY SYSTEM PROMPT"}},
    )
    db_session.add(exp)
    await db_session.commit()
    try:
        await ensure_tier1_overrides_fresh(db_session)
        with bind_rsi_attribution(is_developer_or_owner=True):
            prompt_text, attr = resolve_prompt_override(
                "study_chat_system", "DEFAULT", workspace_id=test_workspace.id
            )
            assert prompt_text == "DEV CANARY SYSTEM PROMPT"
            assert attr is not None and attr.experiment_id == exp.id and attr.variant == "canary"
            bound_now = current_rsi_attribution()
            assert bound_now.experiment_id == exp.id and bound_now.variant == "canary"
        # Outside bound scope -> cleanly reset
        assert current_rsi_attribution().experiment_id is None

        # Consecutive /healthz failure persistence across two Watchdog ticks
        state_file = tmp_path / "wd_state.json"
        h1 = await collect_health_status(
            db_session,
            healthz_url="http://127.0.0.1:1/healthz",
            state_file=state_file,
        )
        assert h1["healthz_consecutive_failures"] == 1
        h2 = await collect_health_status(
            db_session,
            healthz_url="http://127.0.0.1:1/healthz",
            state_file=state_file,
        )
        assert h2["healthz_consecutive_failures"] == 2
    finally:
        exp.status = RsiExperiment.STATUS_ROLLED_BACK
        await db_session.commit()
        invalidate_override_cache()
