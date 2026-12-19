"""Unit & integration tests for Layer 1 SignalEnvelope, Layer 2 TriageEngine, Layer 4 Rollout, and Daily Autopilot."""
from __future__ import annotations

import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.rsi import (  # noqa: E402
    SignalEnvelope,
    TriageEngine,
    evaluate_rollout_health,
    ingest_pull_bundle,
    run_daily_autopilot,
    triage_all,
)
from scripts.rsi.cli import main as cli_main  # noqa: E402


def _rich_sample_bundle(*, breached_watchdog: bool = False) -> dict:
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    recent_iso = (now - timedelta(hours=2)).isoformat()
    active_exp = {
        "id": 91,
        "slug": "canary-prompt-v9",
        "tier": "tier1_config",
        "target_domain": "prompt",
        "status": "CANARY_10",
        "traffic_pct": 10,
        "guardrails": {"quality_min_samples": 10, "max_error_rate_delta_pp": 8.0},
        "comparison": {
            "control": {"calls": 30, "error_rate_pct": 1.0, "judge_hetero_count": 15, "judge_hetero_avg_score": 4.2},
            "canary": {
                "calls": 25,
                "error_rate_pct": 22.0 if breached_watchdog else 1.5,
                "judge_hetero_count": 12,
                "judge_hetero_avg_score": 2.3 if breached_watchdog else 4.4,
            },
            "deltas": {
                "error_rate_pp": 21.0 if breached_watchdog else 0.5,
                "hetero_judge_score_delta": -1.9 if breached_watchdog else 0.2,
                "aligned_canary_hetero_avg": 2.3 if breached_watchdog else 4.4,
                "avg_cost_ratio": 1.05,
            },
        },
    }
    return {
        "schema": "interviewbuddy.rsi_pull_bundle.v1",
        "pulled_at": now_iso,
        "next_cursor": now_iso,
        "current_release_sha": "sha-current",
        "redacted": True,
        "bad_cases": [
            {
                "source": "online_judge",
                "case_key": "judge:study_chat:msg:101",
                "target_kind": "study_chat",
                "overall_score": 1.7,
                "failure_tags": ["hallucination"],
                "rationale": "Fabricated metric with sk-live-secret1234567890 and alice@example.com",
                "created_at": recent_iso,
            },
            {
                "source": "online_judge",
                "case_key": "judge:study_chat:msg:102",
                "target_kind": "study_chat",
                "overall_score": 1.9,
                "failure_tags": ["tool_loop"],
                "rationale": "Looped search_bank 4 times",
                "created_at": recent_iso,
            },
        ],
        "error_clusters": [
            {
                "fingerprint": "fp-real-500",
                "category": "podcast",
                "error_code": "PODCAST_SCRIPT_FAILED",
                "severity": "error",
                "http_status": 500,
                "request_path": "/api/v1/podcasts/commute",
                "occurrence_count": 6,
                "affected_workspace_count": 3,
                "release_shas": ["sha-current"],
                "seen_on_current_release": True,
                "last_seen_at": recent_iso,
                "sample_message": "KeyError: script_segments with Bearer sk-secret-abcdef1234567890",
            },
            {
                "fingerprint": "fp-noise-429",
                "category": "study_chat",
                "error_code": "UPSTREAM_429",
                "severity": "warning",
                "http_status": 429,
                "occurrence_count": 2,
                "affected_workspace_count": 1,
                "release_shas": ["sha-current"],
                "seen_on_current_release": True,
                "last_seen_at": recent_iso,
            },
            {
                "fingerprint": "fp-stale-old",
                "category": "api_error",
                "error_code": "INTERNAL_ERROR",
                "severity": "error",
                "http_status": 500,
                "occurrence_count": 4,
                "affected_workspace_count": 2,
                "release_shas": ["sha-old"],
                "seen_on_current_release": False,
                "last_seen_at": recent_iso,
            },
        ],
        "tool_call_clusters": [
            {
                "fingerprint": "tool:contract123",
                "tool_name": "run_workflow",
                "tool_target": "run_workflow:study_plan.create",
                "error_code": "INVALID_WORKFLOW_PARAMS",
                "error_family": "contract_friction",
                "validation_fields": ["target_days"],
                "occurrence_count": 5,
                "affected_workspace_count": 2,
                "cluster_error_rate": 40.0,
                "target_first_pass_rate": 60.0,
                "self_heal_rate": 20.0,
                "release_shas": ["sha-current"],
                "seen_on_current_release": True,
                "last_seen_at": recent_iso,
            },
            {
                "fingerprint": "tool:guardoffline",
                "tool_name": "code_search",
                "tool_target": "code_search",
                "error_code": "DEVICE_OFFLINE",
                "error_family": "expected_guard",
                "occurrence_count": 12,
                "affected_workspace_count": 4,
                "release_shas": ["sha-current"],
                "seen_on_current_release": True,
                "last_seen_at": recent_iso,
            },
        ],
        "user_feedback": [
            {
                "feedback_key": "fb:snap:501",
                "snapshot_id": 501,
                "source_kind": "global_feedback",
                "status": "NEW",
                "route": "/library",
                "note": "资料库筛选按钮点击后报错卡住，无法切换标签页，希望能稳定恢复。",
                "created_at": recent_iso,
            },
            {
                "feedback_key": "fb:snap:502",
                "snapshot_id": 502,
                "source_kind": "global_feedback",
                "status": "RESOLVED",
                "route": "/chat",
                "note": "Already fixed earlier",
                "created_at": recent_iso,
            },
        ],
        "rsi_overview": {
            "online_judge": {"safety_fuse": {"tripped": False}},
            "experiments": [active_exp],
        },
    }


def test_layer1_signal_envelope_ingestion_dedup_and_redaction() -> None:
    bundle = _rich_sample_bundle()
    # Add duplicate bad case to confirm deterministic dedup
    bundle["bad_cases"].append(dict(bundle["bad_cases"][0]))
    ing = ingest_pull_bundle(bundle)

    assert ing["schema"] == "interviewbuddy.rsi_signal_ingestion.v1"
    assert ing["by_source"]["online_judge"] == 2
    assert ing["by_source"]["system_error"] == 3
    assert ing["by_source"]["tool_reliability"] == 2
    assert ing["by_source"]["user_feedback"] == 2
    assert ing["filtered_noise_signals"] >= 3  # 429 noise + stale error + DEVICE_OFFLINE guard

    # Secret redaction enforced on every SignalEnvelope
    serialized = json.dumps([e.to_dict() for e in ing["envelopes"]], ensure_ascii=False)
    assert isinstance(ing["envelopes"][0], SignalEnvelope)
    assert "sk-live-secret1234567890" not in serialized
    assert "alice@example.com" not in serialized
    assert "sk-secret-abcdef1234567890" not in serialized


def test_layer2_unified_triage_tracks_cooldown_dedup_and_budget() -> None:
    bundle = _rich_sample_bundle()
    ledger = [
        # `rag` domain cooled down by 2 consecutive DISCARDED
        {"run_id": "r1", "target_domain": "rag", "verdict": "DISCARDED", "hypothesis": "rag try 1"},
        {"run_id": "r2", "target_domain": "rag", "verdict": "DISCARDED", "hypothesis": "rag try 2"},
        # `fp-real-500` NOT cooled down; `fb:snap:502` resolved in DB
    ]

    tri = triage_all(bundle, ledger_entries=ledger, top_k=10, daily_budget_cny=200.0, spent_today_cny=25.0)
    assert tri["schema"] == "interviewbuddy.rsi_unified_triage.v1"
    assert "rag" in tri["cooldowns"]["domains"]

    # Track A contains real bug + tool contract friction + deterministic UI bug feedback
    track_a_ids = [item["candidate_id"] for item in tri["track_a_bugfix"]]
    assert "err:fp-real-500" in track_a_ids
    assert "tool:contract123" in track_a_ids
    assert "fb:snap:501" in track_a_ids
    assert all(item["auto_merge_eligible"] is True for item in tri["track_a_bugfix"])
    assert "err:fp-noise-429" not in track_a_ids
    assert "tool:guardoffline" not in track_a_ids
    assert "fb:snap:502" not in track_a_ids

    # Track B skips cooled-down `rag`, surfaces `react` requiring human signoff
    track_b_ids = [item["candidate_id"] for item in tri["track_b_ai_quality"]]
    assert "judge:react:tool_loop" in track_b_ids
    assert not any(cid.startswith("judge:rag:") for cid in track_b_ids)
    assert all(item["requires_human_signoff"] is True for item in tri["track_b_ai_quality"])
    assert tri["budget"]["budget_exhausted"] is False

    # Daily budget exhaustion flags Track B as budget_blocked without blocking Track A
    exhausted = TriageEngine(ledger, daily_budget_cny=200.0, spent_today_cny=205.0).triage_all(bundle, top_k=10)
    assert exhausted["budget"]["budget_exhausted"] is True
    assert all(item["budget_blocked"] is True for item in exhausted["track_b_ai_quality"])
    assert len(exhausted["track_a_bugfix"]) >= 3


def test_layer4_rollout_health_evaluator_states() -> None:
    # 1. IDLE when no active experiments & fuse healthy
    idle = evaluate_rollout_health({"online_judge": {"safety_fuse": {"tripped": False}}, "experiments": []})
    assert idle["watchdog_status"] == "IDLE"

    # 2. HEALTHY + PROMOTE recommendation
    healthy = evaluate_rollout_health(_rich_sample_bundle(breached_watchdog=False)["rsi_overview"])
    assert healthy["watchdog_status"] == "HEALTHY"
    assert healthy["ready_to_promote_count"] == 1
    assert healthy["evaluations"][0]["recommendation"] == "PROMOTE"
    assert healthy["evaluations"][0]["recommended_next_status"] == "CANARY_30"

    # 3. BREACHED + ROLLBACK recommendation
    breached = evaluate_rollout_health(_rich_sample_bundle(breached_watchdog=True)["rsi_overview"])
    assert breached["watchdog_status"] == "BREACHED"
    assert breached["breached_count"] == 1
    assert breached["evaluations"][0]["recommendation"] == "ROLLBACK"

    # 4. WARNING when safety fuse tripped
    warn = evaluate_rollout_health({"online_judge": {"safety_fuse": {"tripped": True, "reason": "daily_cap"}}, "experiments": []})
    assert warn["watchdog_status"] == "WARNING"
    assert warn["safety_fuse_tripped"] is True


def test_autopilot_offline_input_digest_watchdog_breach_and_unconfigured_graceful(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bundle_file = tmp_path / "pull.json"
    bundle_file.write_text(json.dumps(_rich_sample_bundle(breached_watchdog=False)), encoding="utf-8")
    ledger_file = tmp_path / "ledger.jsonl"
    ledger_file.write_text("", encoding="utf-8")
    runs_dir = tmp_path / "runs"
    summary_file = tmp_path / "github_summary.md"

    # 1. Deterministic offline daily autopilot generates JSON, Markdown & GitHub Summary
    rc = cli_main([
        "--runs-dir", str(runs_dir),
        "--ledger", str(ledger_file),
        "autopilot",
        "--mode", "daily",
        "--input", str(bundle_file),
        "--date", "2026-12-19",
        "--github-summary", str(summary_file),
        "--no-local-secrets",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "ACTIONABLE_CANDIDATES_FOUND"
    assert out["track_a_count"] >= 3
    assert out["track_b_count"] >= 1
    assert out["rollout"]["watchdog_status"] == "HEALTHY"
    assert Path(out["digest_json_path"]).is_file()
    md_text = Path(out["digest_markdown_path"]).read_text(encoding="utf-8")
    assert "Track A" in md_text and "Track B" in md_text
    assert summary_file.is_file() and "四层飞轮态势总览" in summary_file.read_text(encoding="utf-8")

    # 2. Watchdog breach with --fail-on-watchdog-breach returns exit code 3
    breach_bundle = tmp_path / "pull_breach.json"
    breach_bundle.write_text(json.dumps(_rich_sample_bundle(breached_watchdog=True)), encoding="utf-8")
    rc_breach = cli_main([
        "--runs-dir", str(runs_dir),
        "--ledger", str(ledger_file),
        "autopilot",
        "--mode", "daily",
        "--input", str(breach_bundle),
        "--date", "2026-12-20",
        "--fail-on-watchdog-breach",
        "--no-local-secrets",
    ])
    assert rc_breach == 3
    out_breach = json.loads(capsys.readouterr().out)
    assert out_breach["status"] == "WATCHDOG_BREACHED"
    assert out_breach["rollout"]["watchdog_status"] == "BREACHED"

    # 3. Unconfigured CI mode NEVER crashes — emits structured SKIPPED_UNCONFIGURED with exit 0
    for env_key in (
        "RSI_OWNER_TOKEN",
        "INTERVIEWBUDDY_OWNER_TOKEN",
        "CAREERPILOT_OWNER_TOKEN",
        "RSI_BASE_URL",
        "INTERVIEWBUDDY_RSI_BASE_URL",
        "CAREERPILOT_RSI_BASE_URL",
    ):
        monkeypatch.delenv(env_key, raising=False)
    missing_ecs_cfg = tmp_path / "nonexistent-ecs.json"
    rc_skip = cli_main([
        "--runs-dir", str(runs_dir),
        "--ledger", str(ledger_file),
        "autopilot",
        "--mode", "daily-digest",
        "--ecs-config", str(missing_ecs_cfg),
        "--date", "2026-12-21",
        "--no-local-secrets",
    ])
    assert rc_skip == 0
    out_skip = json.loads(capsys.readouterr().out)
    assert out_skip["status"] == "SKIPPED_UNCONFIGURED"
    assert len(out_skip["missing_config"]) == 2
    assert "RSI_OWNER_TOKEN" in Path(out_skip["digest_markdown_path"]).read_text(encoding="utf-8")


def test_autopilot_live_pull_loopback_never_leaks_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = _rich_sample_bundle(breached_watchdog=False)

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(sample).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    secret = "rsi-super-secret-owner-token-99999"
    monkeypatch.setenv("RSI_OWNER_TOKEN", secret)
    monkeypatch.setenv("RSI_BASE_URL", f"http://127.0.0.1:{port}")
    try:
        report = run_daily_autopilot(
            mode="daily",
            runs_dir=tmp_path / "live_runs",
            ledger_path=tmp_path / "ledger.jsonl",
            ecs_config_path=tmp_path / "none.json",
            date_str="2026-12-19",
        )
        assert report["exit_code"] == 0
        assert report["status"] == "ACTIONABLE_CANDIDATES_FOUND"
        assert secret not in json.dumps(report)
        assert secret not in Path(report["digest_markdown_path"]).read_text(encoding="utf-8")
    finally:
        srv.shutdown()
        srv.server_close()
