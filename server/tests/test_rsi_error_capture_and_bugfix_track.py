"""Tests for real-time deduplicated Message Center error capture, clustering, and RSI Bugfix track."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db as app_db
from app.ai.rsi.bad_cases import build_rsi_pull_bundle
from app.ai.telemetry.diagnostics import (
    normalize_error_path,
    record_diagnostic,
)
from app.api.v1 import tasks as tasks_api
from app.config import get_settings
from app.domains.assessment.live_tasks import lifecycle as task_lifecycle
from app.domains.podcast import jobs as podcast_jobs
from app.domains.project import jobs as project_jobs
from app.main import app
from app.models import (
    BackgroundTask,
    PodcastEpisode,
    PodcastSource,
    Question,
    Skill,
    SystemDiagnostic,
)
from app.models.podcast import EpisodeStatus

WORKTREE_ROOT = Path(__file__).resolve().parents[2]
GATE_PATH = WORKTREE_ROOT / "server" / "acceptance" / "rsi_gate.py"
CLI_PATH = WORKTREE_ROOT / "scripts" / "rsi" / "rsi_cli.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rsi_gate = _load_module("rsi_gate_bugfix_mod", GATE_PATH)
rsi_cli = _load_module("rsi_cli_bugfix_mod", CLI_PATH)


def _client(workspace) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test/api/v1/",
        headers={
            "X-Api-Token": get_settings().api_token,
            "X-Workspace": workspace.slug,
        },
    )


@pytest_asyncio.fixture
async def diag_session_factory(db_session, enrolled_default_owner, monkeypatch):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def _dep():
        async with factory() as session:
            yield session

    monkeypatch.setattr(app_db, "SessionLocal", factory)
    monkeypatch.setattr(podcast_jobs, "SessionLocal", factory)
    monkeypatch.setitem(app.dependency_overrides, tasks_api.get_session, _dep)
    tasks_api._CLIENT_ERROR_REPORT_RATE.clear()
    try:
        yield factory
    finally:
        async with factory.begin() as clean:
            await clean.execute(delete(SystemDiagnostic))


@pytest.mark.asyncio
async def test_fingerprint_dedup_coalesces_burst_and_tracks_workspaces(diag_session_factory):
    """25 identical 500 errors across different numeric IDs & 2 workspaces must coalesce into 1 DB row."""
    assert normalize_error_path("/api/v1/exams/101/submit?foo=1") == "/api/v1/exams/:id/submit"
    assert normalize_error_path("/api/v1/exams/202/submit") == "/api/v1/exams/:id/submit"

    test_sha = f"burst-{uuid4().hex[:8]}"
    ids = set()
    for idx in range(25):
        ws_id = 1001 if idx % 2 == 0 else 1002
        diag_id = await record_diagnostic(
            category=SystemDiagnostic.CATEGORY_API_ERROR,
            outcome=SystemDiagnostic.OUTCOME_FAILED,
            severity="error",
            correlation_id=f"corr-burst-{test_sha}-{idx}",
            workspace_id=ws_id,
            error_code="INTERNAL_ERROR",
            release_sha=test_sha,
            summary={
                "http_status": 500,
                "request_path": f"/api/v1/exams/{100 + idx}/submit",
                "http_method": "POST",
                "message": f"Unhandled division by zero on exam #{100 + idx}",
            },
            repro_payload={"error": {"code": "INTERNAL_ERROR", "message": "ZeroDivisionError"}},
            session_factory=diag_session_factory,
        )
        assert diag_id is not None
        ids.add(diag_id)

    assert len(ids) == 1
    async with diag_session_factory() as db:
        rows = (
            await db.scalars(
                select(SystemDiagnostic).where(
                    SystemDiagnostic.error_code == "INTERNAL_ERROR",
                    SystemDiagnostic.release_sha == test_sha,
                )
            )
        ).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.summary["occurrence_count"] == 25
        assert row.summary["affected_workspace_count"] == 2
        assert set(row.summary["affected_workspace_ids"]) == {1001, 1002}
        assert len(row.summary["sample_correlation_ids"]) == 5


@pytest.mark.asyncio
async def test_correlation_id_dedup_and_realtime_client_error_report_endpoint(
    diag_session_factory, test_workspace
):
    """Frontend real-time report merges into matching backend api_error by request_id without double counting,
    and standalone client crashes persist immediately with redaction + dedup (no Clear click required)."""
    shared_corr = f"req-{uuid4().hex[:12]}"
    backend_id = await record_diagnostic(
        category=SystemDiagnostic.CATEGORY_API_ERROR,
        outcome=SystemDiagnostic.OUTCOME_FAILED,
        severity="error",
        correlation_id=shared_corr,
        workspace_id=None,
        error_code="INTERNAL_ERROR",
        summary={
            "http_status": 500,
            "request_path": "/api/v1/study/chat",
            "http_method": "POST",
            "message": "Server boom",
        },
        repro_payload={"error": {"code": "INTERNAL_ERROR", "message": "Server boom"}},
        session_factory=diag_session_factory,
    )
    assert backend_id is not None

    async with _client(test_workspace) as http:
        res1 = await http.post(
            "tasks/errors/report",
            json={
                "errors": [
                    {
                        "code": "INTERNAL_ERROR",
                        "message": "Server boom",
                        "status": 500,
                        "path": "/api/v1/study/chat",
                        "method": "POST",
                        "page": "/chat",
                        "request_id": shared_corr,
                        "source": "message_center",
                    },
                    {
                        "code": "FRONTEND_RUNTIME_ERROR",
                        "message": "TypeError: Cannot read properties of undefined Bearer secret_tok_1234567890",
                        "page": "/library",
                        "source": "window_error",
                        "stack": "at Foo (app.tsx:42) sk-secretkey999999999999",
                        "occurrences": 3,
                    },
                ]
            },
        )
        assert res1.status_code == 202
        body1 = res1.json()
        assert body1["ok"] is True
        assert body1["deduplicated"] == 1
        assert body1["recorded"] == 1

        # Second report of same frontend crash folds instead of adding another row
        res2 = await http.post(
            "tasks/errors/report",
            json={
                "errors": [
                    {
                        "code": "FRONTEND_RUNTIME_ERROR",
                        "message": "TypeError: Cannot read properties of undefined Bearer secret_tok_1234567890",
                        "page": "/library",
                        "source": "window_error",
                        "occurrences": 2,
                    }
                ]
            },
        )
        assert res2.status_code == 202
        assert res2.json()["deduplicated"] == 1
        assert res2.json()["recorded"] == 0

    async with diag_session_factory() as db:
        api_row = await db.get(SystemDiagnostic, backend_id)
        assert api_row is not None
        assert api_row.workspace_id == test_workspace.id
        assert api_row.summary["occurrence_count"] == 1
        assert api_row.summary["client_page"] == "/chat"

        client_rows = (
            await db.scalars(
                select(SystemDiagnostic).where(
                    SystemDiagnostic.category == SystemDiagnostic.CATEGORY_CLIENT_ERROR,
                    SystemDiagnostic.workspace_id == test_workspace.id,
                    SystemDiagnostic.error_code == "FRONTEND_RUNTIME_ERROR",
                )
            )
        ).all()
        assert len(client_rows) == 1
        cr = client_rows[0]
        assert cr.summary["occurrence_count"] == 5
        dumped = json.dumps(cr.repro_payload, ensure_ascii=False)
        assert "secret_tok_1234567890" not in dumped
        assert "sk-secretkey999999999999" not in dumped


@pytest.mark.asyncio
async def test_project_podcast_and_restart_failures_emit_diagnostics_immediately(
    diag_session_factory, test_workspace, monkeypatch
):
    """Project analysis, podcast worker, and restart recovery must emit diagnostics immediately on failure."""
    # 1. Project analysis failure diagnostic
    await project_jobs._emit_project_failure_diagnostic(
        workspace_id=test_workspace.id,
        project_id=77,
        run_id=88,
        stage="analyze_module",
        step_key="mod:api",
        error_category="VALIDATION_FAILED",
        message="Schema mismatch in module report",
        correlation_id="corr-proj-88",
        retry_count=2,
    )

    # 2. Podcast job failure diagnostic (without user ever clicking Clear)
    async with diag_session_factory.begin() as db:
        skill = Skill(key=f"pod-sk-{uuid4().hex[:6]}", name="PodSkill")
        db.add(skill)
        await db.flush()
        q = Question(
            workspace_id=test_workspace.id,
            skill_id=skill.id,
            topic="System",
            title="Podcast diag test q",
            short_code=uuid4().hex[:10],
            qtype="open",
            difficulty=3,
            answer_html="<p>ans</p>",
        )
        db.add(q)
        await db.flush()
        src = PodcastSource(
            workspace_id=test_workspace.id,
            question_id=q.id,
            question_code=q.short_code,
            title=q.title,
            topic=q.topic,
            source_type="question",
            answer="ans",
            version="v1",
            series=False,
            language="zh",
        )
        db.add(src)
        await db.flush()
        lease_tok = uuid4()
        ep = PodcastEpisode(
            workspace_id=test_workspace.id,
            source_id=src.id,
            part=1,
            title="Episode Boom",
            status=EpisodeStatus.SYNTHESIZING,
            lease_token=lease_tok,
            lease_until=datetime.now(timezone.utc) + timedelta(minutes=2),
        )
        db.add(ep)
        await db.flush()
        ep_id = int(ep.id)

    async def _boom(_claim):
        raise RuntimeError("TTS synthesizer segfault")

    monkeypatch.setattr(podcast_jobs, "_generate", _boom)
    claim = podcast_jobs.Claim(
        episode_id=ep_id,
        workspace_id=test_workspace.id,
        status=EpisodeStatus.SYNTHESIZING,
        token=lease_tok,
    )
    await podcast_jobs._run_claim(claim)

    # 3. Restart recovery records deduplicated diagnostic for 2 interrupted background tasks
    async with diag_session_factory.begin() as db:
        db.add_all([
            BackgroundTask(
                id=f"bg_{uuid4().hex[:10]}",
                workspace_id=test_workspace.id,
                status=BackgroundTask.STATUS_RUNNING,
                title="Live Exam A",
            ),
            BackgroundTask(
                id=f"bg_{uuid4().hex[:10]}",
                workspace_id=test_workspace.id,
                status=BackgroundTask.STATUS_QUEUED,
                title="Live Exam B",
            ),
        ])
    recovered = await task_lifecycle.recover_interrupted()
    assert recovered == 2

    async with diag_session_factory() as db:
        proj_diag = await db.scalar(
            select(SystemDiagnostic).where(SystemDiagnostic.source_task_id == "project_analysis:88")
        )
        assert proj_diag is not None
        assert proj_diag.error_code == "PROJECT_ANALYSIS_VALIDATION_FAILED"

        pod_diag = await db.scalar(
            select(SystemDiagnostic).where(SystemDiagnostic.source_task_id == f"podcast:{ep_id}")
        )
        assert pod_diag is not None
        assert pod_diag.error_code == "PODCAST_AUDIO_FAILED"
        assert "TTS synthesizer segfault" in json.dumps(pod_diag.repro_payload, ensure_ascii=False)

        restart_rows = (
            await db.scalars(
                select(SystemDiagnostic).where(
                    SystemDiagnostic.error_code == "TASK_INTERRUPTED_BY_RESTART"
                )
            )
        ).all()
        assert len(restart_rows) == 1
        assert restart_rows[0].summary["occurrence_count"] == 2


@pytest.mark.asyncio
async def test_pull_bundle_builds_error_clusters_with_error_excerpt_and_fallback(
    diag_session_factory, test_workspace
):
    """`build_rsi_pull_bundle` must expose `error_clusters`, keep `repro_excerpt.error`,
    and include unarchived podcast failures as safety net."""
    await record_diagnostic(
        category=SystemDiagnostic.CATEGORY_API_ERROR,
        outcome=SystemDiagnostic.OUTCOME_FAILED,
        severity="error",
        workspace_id=test_workspace.id,
        error_code="INTERNAL_ERROR",
        summary={
            "http_status": 500,
            "request_path": "/api/v1/exams/1/report",
            "http_method": "GET",
            "message": "KeyError: total_score",
        },
        repro_payload={
            "input": {"method": "GET", "path": "/api/v1/exams/1/report"},
            "error": {"code": "INTERNAL_ERROR", "message": "KeyError: total_score"},
        },
        session_factory=diag_session_factory,
    )

    # Seed one historical unarchived podcast failure directly in business table
    async with diag_session_factory.begin() as db:
        skill = Skill(key=f"fb-sk-{uuid4().hex[:6]}", name="FallbackSkill")
        db.add(skill)
        await db.flush()
        q = Question(
            workspace_id=test_workspace.id,
            skill_id=skill.id,
            topic="Fallback",
            title="Historical failed ep q",
            short_code=uuid4().hex[:10],
            qtype="open",
            difficulty=2,
            answer_html="<p>a</p>",
        )
        db.add(q)
        await db.flush()
        src = PodcastSource(
            workspace_id=test_workspace.id,
            question_id=q.id,
            question_code=q.short_code,
            title=q.title,
            topic=q.topic,
            source_type="question",
            answer="a",
            version="v1",
            series=False,
            language="zh",
        )
        db.add(src)
        await db.flush()
        db.add(
            PodcastEpisode(
                workspace_id=test_workspace.id,
                source_id=src.id,
                part=1,
                title="Unarchived Failed Ep",
                status=EpisodeStatus.SCRIPT_FAILED,
                error="Script schema malformed",
            )
        )

    async with diag_session_factory() as db:
        bundle = await build_rsi_pull_bundle(db, ops_summary_data={}, days=14, limit=50)

    clusters = bundle.get("error_clusters") or []
    codes = {c["error_code"] for c in clusters}
    assert "INTERNAL_ERROR" in codes
    assert "PODCAST_SCRIPT_FAILED" in codes

    diag_bc = next(bc for bc in bundle["bad_cases"] if bc.get("error_code") == "INTERNAL_ERROR")
    assert diag_bc["repro_excerpt"]["error"]["message"] == "KeyError: total_score"

    pod_cluster = next(c for c in clusters if c["error_code"] == "PODCAST_SCRIPT_FAILED")
    assert pod_cluster["from_fallback_table"] is True


def test_triage_errors_separates_real_bugs_from_noise_and_respects_cooldown():
    """Verify deterministic noise filtering, stale-SHA filtering, cooldown lock, and regression detection."""
    now_iso = datetime.now(timezone.utc).isoformat()
    old_keep_ts = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    earlier_seen = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()

    bundle = {
        "pulled_at": now_iso,
        "current_release_sha": "sha_current",
        "error_clusters": [
            {
                "fingerprint": "fp_real_500",
                "category": "api_error",
                "error_code": "INTERNAL_ERROR",
                "severity": "error",
                "http_status": 500,
                "request_path": "/api/v1/exams/:id/submit",
                "occurrence_count": 12,
                "affected_workspace_count": 3,
                "last_seen_at": now_iso,
                "release_shas": ["sha_current"],
                "seen_on_current_release": True,
                "user_actions": {"retried": 2},
                "sample_message": "ZeroDivisionError",
            },
            {
                "fingerprint": "fp_multi_ws_422",
                "category": "api_error",
                "error_code": "VALIDATION_ERROR",
                "severity": "warning",
                "http_status": 422,
                "request_path": "/api/v1/study/notes",
                "occurrence_count": 4,
                "affected_workspace_count": 2,
                "last_seen_at": now_iso,
                "release_shas": ["sha_current"],
                "seen_on_current_release": True,
                "sample_message": "Field required: title",
            },
            {
                "fingerprint": "fp_noise_auth",
                "category": "exam_generation",
                "error_code": "LLM_AUTH_INVALID",
                "severity": "error",
                "occurrence_count": 20,
                "affected_workspace_count": 4,
                "last_seen_at": now_iso,
                "release_shas": ["sha_current"],
                "seen_on_current_release": True,
            },
            {
                "fingerprint": "fp_noise_429",
                "category": "project_analysis",
                "error_code": "PROJECT_ANALYSIS_RATE_LIMITED",
                "severity": "warning",
                "occurrence_count": 3,
                "affected_workspace_count": 1,
                "last_seen_at": now_iso,
                "release_shas": ["sha_current"],
                "seen_on_current_release": True,
            },
            {
                "fingerprint": "fp_stale_old_sha",
                "category": "api_error",
                "error_code": "INTERNAL_ERROR",
                "severity": "error",
                "http_status": 500,
                "occurrence_count": 50,
                "affected_workspace_count": 5,
                "last_seen_at": now_iso,
                "release_shas": ["sha_old"],
                "seen_on_current_release": False,
            },
            {
                "fingerprint": "fp_already_fixed",
                "category": "client_error",
                "error_code": "FRONTEND_RUNTIME_ERROR",
                "severity": "error",
                "occurrence_count": 2,
                "affected_workspace_count": 1,
                "last_seen_at": earlier_seen,
                "release_shas": ["sha_current"],
                "seen_on_current_release": True,
            },
            {
                "fingerprint": "fp_regressed_after_fix",
                "category": "podcast",
                "error_code": "PODCAST_AUDIO_FAILED",
                "severity": "error",
                "occurrence_count": 3,
                "affected_workspace_count": 1,
                "last_seen_at": now_iso,
                "release_shas": ["sha_current"],
                "seen_on_current_release": True,
            },
            {
                "fingerprint": "fp_in_cooldown",
                "category": "api_error",
                "error_code": "DATABASE_ERROR",
                "severity": "error",
                "http_status": 500,
                "occurrence_count": 6,
                "affected_workspace_count": 2,
                "last_seen_at": now_iso,
                "release_shas": ["sha_current"],
                "seen_on_current_release": True,
            },
        ],
    }
    ledger = [
        {"run_id": "r1", "target_domain": "bugfix", "verdict": "KEEP", "ts": old_keep_ts, "error_fingerprint": "fp_already_fixed"},
        {"run_id": "r2", "target_domain": "bugfix", "verdict": "KEEP", "ts": old_keep_ts, "error_fingerprint": "fp_regressed_after_fix"},
        {"run_id": "r3", "target_domain": "bugfix", "verdict": "DISCARDED", "ts": earlier_seen, "error_fingerprint": "fp_in_cooldown"},
        {"run_id": "r4", "target_domain": "bugfix", "verdict": "DISCARDED", "ts": old_keep_ts, "error_fingerprint": "fp_in_cooldown"},
    ]

    out = rsi_cli.triage_error_clusters(bundle, ledger_entries=ledger, top_k=10, include_noise=True)
    real_fps = [b["fingerprint"] for b in out["real_bugs"]]
    assert set(real_fps) == {"fp_real_500", "fp_multi_ws_422", "fp_regressed_after_fix"}
    assert real_fps[0] == "fp_real_500"
    regressed = next(b for b in out["real_bugs"] if b["fingerprint"] == "fp_regressed_after_fix")
    assert regressed["is_regression_after_fix"] is True

    assert out["stale_release_count"] == 1
    assert out["already_fixed_count"] == 1
    assert out["skipped_cooldown_count"] == 1
    assert out["filtered_noise_count"] == 2
    noise_map = {n["fingerprint"]: n["verdict_class"] for n in out["filtered_noise"]}
    assert noise_map["fp_noise_auth"] == "LIKELY_NOISE_USER_CONFIG"
    assert noise_map["fp_noise_429"] == "LIKELY_NOISE_EXTERNAL"


def test_bugfix_gate_enforces_red_green_regression_web_and_forbidden_paths(tmp_path: Path, capsys):
    """Anti-fake deterministic bugfix gate rejects missing red repro, failing regression,
    missing web checks on web/ edits, or forbidden blind/evolution mutations."""
    # 1. Missing failing pre-fix reproduction -> NOT_ELIGIBLE
    no_red = rsi_gate.evaluate_bugfix_gate(
        fingerprint="fp1",
        repro_before={"executed": True, "exit_code": 0, "tests_run": 1},
        repro_after={"executed": True, "exit_code": 0, "tests_run": 1},
        regression={"executed": True, "exit_code": 0, "tests_run": 12},
    )
    assert no_red["verdict"] == "NOT_ELIGIBLE"
    assert no_red["keep"] is False

    # 2. Repro test still failing after patch -> DISCARD
    still_red = rsi_gate.evaluate_bugfix_gate(
        fingerprint="fp1",
        repro_before={"executed": True, "exit_code": 1, "tests_run": 1},
        repro_after={"executed": True, "exit_code": 1, "tests_run": 1},
        regression={"executed": True, "exit_code": 0, "tests_run": 12},
    )
    assert still_red["verdict"] == "DISCARD"

    # 3. Web file edited without web checks -> NOT_ELIGIBLE
    missing_web = rsi_gate.evaluate_bugfix_gate(
        fingerprint="fp1",
        repro_before={"executed": True, "exit_code": 1, "tests_run": 1},
        repro_after={"executed": True, "exit_code": 0, "tests_run": 1},
        regression={"executed": True, "exit_code": 0, "tests_run": 12},
        diff_files=["web/src/interview/tasks/TaskCenterContext.tsx"],
    )
    assert missing_web["verdict"] == "NOT_ELIGIBLE"

    # 4. Forbidden Tier 3 / blind file touched -> NOT_ELIGIBLE
    forbidden = rsi_gate.evaluate_bugfix_gate(
        fingerprint="fp1",
        repro_before={"executed": True, "exit_code": 1, "tests_run": 1},
        repro_after={"executed": True, "exit_code": 0, "tests_run": 1},
        regression={"executed": True, "exit_code": 0, "tests_run": 12},
        diff_files=["server/acceptance/rsi_regression/blind/cases.jsonl"],
    )
    assert forbidden["verdict"] == "NOT_ELIGIBLE"

    # 5. Full valid evidence -> KEEP (also verify CLI `bugfix-gate` + `ledger append --tier tier2_bugfix`)
    evidence_file = tmp_path / "ev.json"
    evidence_file.write_text(
        json.dumps({
            "fingerprint": "fp_real_500",
            "repro_before": {"executed": True, "exit_code": 1, "tests_run": 1},
            "repro_after": {"executed": True, "exit_code": 0, "tests_run": 1},
            "regression": {"executed": True, "exit_code": 0, "tests_run": 24},
            "web_checks": {
                "typecheck_executed": True,
                "typecheck_exit_code": 0,
                "tests_executed": True,
                "tests_exit_code": 0,
            },
            "diff_files": ["server/app/api/v1/exams.py", "web/src/api/client.ts"],
        }),
        encoding="utf-8",
    )
    gate_out = tmp_path / "gate.json"
    rc = rsi_cli.main([
        "bugfix-gate",
        "--evidence-file",
        str(evidence_file),
        "--output",
        str(gate_out),
    ])
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["verdict"] == "KEEP"
    assert parsed["keep"] is True
    assert gate_out.is_file()

    ledger_path = tmp_path / "ledger.jsonl"
    rc_led = rsi_cli.main([
        "--ledger",
        str(ledger_path),
        "ledger",
        "append",
        "--run-id",
        "20261208-bugfix-exam-500",
        "--tier",
        "tier2_bugfix",
        "--domain",
        "bugfix",
        "--error-fingerprint",
        "fp_real_500",
        "--hypothesis",
        "Fix exam submit division by zero",
        "--branch",
        "rsi/20261208-bugfix-exam-500",
        "--verdict",
        "KEEP",
    ])
    assert rc_led == 0
    rows = rsi_cli.load_ledger(ledger_path)
    assert len(rows) == 1
    assert rows[0]["error_fingerprint"] == "fp_real_500"
    assert rows[0]["tier"] == "tier2_bugfix"
