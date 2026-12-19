"""Unit & integration tests for Layer 1-4 RSI modules, security redaction, M5 parity, and Daily Autopilot."""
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
    compute_cooldown_domains,
    evaluate_experiment_rollout,
    evaluate_rollout_health,
    ingest_pull_bundle,
    load_ledger,
    load_today_gate_spend_cny,
    promote_bad_cases,
    redact_obj,
    redact_text,
    run_daily_autopilot,
    triage_all,
)
from scripts.rsi.autopilot import _sanitize_md_cell  # noqa: E402
from scripts.rsi.classifiers import case_severity_weight  # noqa: E402
from scripts.rsi.cli import main as cli_main  # noqa: E402
from scripts.rsi.client import _http_json  # noqa: E402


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
        "guardrails": {"quality_min_samples": 10, "max_error_rate_delta_pp": 8.0, "min_distinct_workspaces": 3},
        "comparison": {
            "control": {"calls": 30, "error_rate_pct": 1.0, "judge_hetero_count": 15, "judge_hetero_avg_score": 4.2, "distinct_workspaces": 5},
            "canary": {
                "calls": 25,
                "error_rate_pct": 22.0 if breached_watchdog else 1.5,
                "judge_hetero_count": 12,
                "judge_hetero_avg_score": 2.3 if breached_watchdog else 4.4,
                "distinct_workspaces": 5,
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


def test_layer1_signal_envelope_ingestion_dedup_redaction_and_real_pull_isolation() -> None:
    bundle = _rich_sample_bundle()
    # Mix real `/pull` bad_cases payload: system_diagnostic (429/401/500 + rag_miss) & user_feedback_down
    recent_iso = bundle["pulled_at"]
    bundle["bad_cases"].extend([
        dict(bundle["bad_cases"][0]),  # duplicate online_judge
        {"source": "system_diagnostic", "case_key": "diag:429", "category": "study_chat", "outcome": "failed", "error_code": "UPSTREAM_429", "created_at": recent_iso},
        {"source": "system_diagnostic", "case_key": "diag:401", "category": "api_error", "outcome": "failed", "error_code": "UNAUTHORIZED", "created_at": recent_iso},
        {"source": "system_diagnostic", "case_key": "diag:500", "category": "podcast", "outcome": "failed", "error_code": "PODCAST_SCRIPT_FAILED", "created_at": recent_iso},
        {"source": "user_feedback_down", "case_key": "feedback:msg:999", "message_id": 999, "reason_tag": "inaccurate", "note": "resolved earlier", "created_at": recent_iso},
        {"source": "system_diagnostic", "case_key": "diag:ragmiss", "category": "rag_miss", "outcome": "failed", "error_code": "RAG_EMPTY", "created_at": recent_iso},
    ])
    # Mark fb:msg:999 as RESOLVED in user_feedback
    bundle["user_feedback"].append({
        "feedback_key": "fb:msg:999",
        "message_id": 999,
        "source_kind": "chat_dislike",
        "status": "RESOLVED",
        "route": "/chat/1",
        "note": "resolved earlier",
        "created_at": recent_iso,
    })

    ing = ingest_pull_bundle(bundle)
    assert ing["schema"] == "interviewbuddy.rsi_signal_ingestion.v1"
    # Only the 2 unique online_judge + 1 rag_miss diagnostic enter online_judge stream (NOT 429/401/500/feedback_down)
    assert ing["by_source"]["online_judge"] == 3
    assert ing["by_source"]["system_error"] == 3
    assert ing["by_source"]["tool_reliability"] == 2
    assert ing["by_source"]["user_feedback"] == 3
    # Stale error envelope accurately sets seen_on_current_release=False
    stale_env = next(e for e in ing["envelopes"] if e.signal_id == "err:fp-stale-old")
    assert stale_env.seen_on_current_release is False

    # Verify triage_all Track B has 0 noise / 0 resolved feedback / 0 Track A duplicates
    tri = triage_all(bundle, top_k=10)
    track_b_ids = [item["candidate_id"] for item in tri["track_b_ai_quality"]]
    assert not any("UPSTREAM_429" in cid or "UNAUTHORIZED" in cid or "PODCAST_SCRIPT_FAILED" in cid for cid in track_b_ids)
    assert "fb:msg:999" not in track_b_ids
    assert any(cid.startswith("judge:rag:") for cid in track_b_ids)
    assert any(cid.startswith("judge:react:") for cid in track_b_ids)

    # Secret redaction enforced on every SignalEnvelope
    serialized = json.dumps([e.to_dict() for e in ing["envelopes"]], ensure_ascii=False)
    assert isinstance(ing["envelopes"][0], SignalEnvelope)
    assert "sk-live-secret1234567890" not in serialized
    assert "alice@example.com" not in serialized
    assert "sk-secret-abcdef1234567890" not in serialized


def test_extended_redaction_patterns_keys_and_falsy_zero_score() -> None:
    sample = {
        "access_token": "tok-abc",
        "owner_token": "own-xyz",
        "X-Api-Token": "hdr-123",
        "refresh_token": "ref-456",
        "private_key": "pk-789",
        "client_secret": "cs-000",
        "session_id": 42,  # numeric FK preserved
        "cookie_session_id": "raw-cookie-val",  # string session_id redacted
        "prompt_tokens": 1200,  # token metric preserved
        "nested": (
            "ib_dev_1234567890abcdef ghp_1234567890abcdefghij "
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature1234567890 "
            "postgresql://user:secretpass@10.0.0.1:5432/prod",
        ),
    }
    cleaned = redact_obj(sample)
    assert cleaned["access_token"] == "[REDACTED]"
    assert cleaned["owner_token"] == "[REDACTED]"
    assert cleaned["X-Api-Token"] == "[REDACTED]"
    assert cleaned["refresh_token"] == "[REDACTED]"
    assert cleaned["private_key"] == "[REDACTED]"
    assert cleaned["client_secret"] == "[REDACTED]"
    assert cleaned["session_id"] == 42
    assert cleaned["cookie_session_id"] == "[REDACTED]"
    assert cleaned["prompt_tokens"] == 1200
    nested_str = cleaned["nested"][0]
    for leaked in ("ib_dev_1234567890abcdef", "ghp_1234567890abcdefghij", "signature1234567890", "secretpass"):
        assert leaked not in nested_str
    assert "[REDACTED_IB_TOKEN]" in nested_str
    assert "[REDACTED_GH_TOKEN]" in nested_str
    assert "[REDACTED_JWT]" in nested_str
    assert "[REDACTED_DSN]" in nested_str

    # Falsy-zero score bug fix: overall_score == 0.0 -> weight 3.0 (not 2.0)
    assert case_severity_weight({"source": "online_judge", "overall_score": 0.0}) == 3.0


def test_layer2_unified_triage_tracks_cooldown_dedup_and_budget() -> None:
    bundle = _rich_sample_bundle()
    ledger = [
        {"run_id": "r1", "target_domain": "rag", "verdict": "DISCARDED", "hypothesis": "rag try 1"},
        {"run_id": "r2", "target_domain": "rag", "verdict": "DISCARDED", "hypothesis": "rag try 2"},
    ]

    tri = triage_all(bundle, ledger_entries=ledger, top_k=10, daily_budget_cny=200.0, spent_today_cny=25.0)
    assert "rag" in tri["cooldowns"]["domains"]
    track_a_ids = [item["candidate_id"] for item in tri["track_a_bugfix"]]
    assert {"err:fp-real-500", "tool:contract123", "fb:snap:501"}.issubset(set(track_a_ids))
    assert all(item["auto_merge_eligible"] is True for item in tri["track_a_bugfix"])

    track_b_ids = [item["candidate_id"] for item in tri["track_b_ai_quality"]]
    assert "judge:react:tool_loop" in track_b_ids
    assert not any(cid.startswith("judge:rag:") for cid in track_b_ids)
    assert all(item["requires_human_signoff"] is True for item in tri["track_b_ai_quality"])

    exhausted = TriageEngine(ledger, daily_budget_cny=200.0, spent_today_cny=205.0).triage_all(bundle, top_k=10)
    assert exhausted["budget"]["budget_exhausted"] is True
    assert all(item["budget_blocked"] is True and item["eligible"] is False for item in exhausted["track_b_ai_quality"])
    assert len(exhausted["track_a_bugfix"]) >= 3


def test_layer4_rollout_health_m5_watchdog_parity_and_full100_guard() -> None:
    assert evaluate_rollout_health({"online_judge": {"safety_fuse": {"tripped": False}}, "experiments": []})["watchdog_status"] == "IDLE"

    healthy = evaluate_rollout_health(_rich_sample_bundle(breached_watchdog=False)["rsi_overview"])
    assert healthy["watchdog_status"] == "HEALTHY"
    assert healthy["evaluations"][0]["recommendation"] == "PROMOTE"
    assert healthy["evaluations"][0]["recommended_next_status"] == "CANARY_30"

    breached = evaluate_rollout_health(_rich_sample_bundle(breached_watchdog=True)["rsi_overview"])
    assert breached["watchdog_status"] == "BREACHED"
    assert breached["evaluations"][0]["recommendation"] == "ROLLBACK"

    # M5 Tier 1 low workspace diversity holds moderate error surge as WARNING (no false ROLLBACK)
    low_ws_exp = {
        "id": 92,
        "slug": "low-ws-canary",
        "tier": "tier1_config",
        "status": "CANARY_10",
        "guardrails": {"quality_min_samples": 10, "min_distinct_workspaces": 3},
        "comparison": {
            "control": {"calls": 30, "error_rate_pct": 1.0},
            "canary": {"calls": 20, "error_rate_pct": 12.0, "distinct_workspaces": 1, "distinct_sessions": 2},
            "deltas": {"error_rate_pp": 11.0},
        },
    }
    lw = evaluate_experiment_rollout(low_ws_exp)
    assert lw["breached"] is False
    assert lw["recommendation"] == "HOLD"
    assert any("low_workspace_diversity" in w for w in lw["warnings"])

    # M5 Simpson's Paradox stratified TTFT disagreement -> HOLD/WARNING, not ROLLBACK
    simpson_exp = {
        "id": 93,
        "slug": "simpson-ttft",
        "tier": "tier1_config",
        "status": "CANARY_10",
        "comparison": {
            "control": {"calls": 50, "ttft_count": 50, "p95_ttft_ms": 1000, "distinct_workspaces": 6},
            "canary": {"calls": 50, "ttft_count": 50, "p95_ttft_ms": 1900, "distinct_workspaces": 6},
            "stratified_ttft": {
                "short_lt_2k": {"control_ttft_count": 20, "canary_ttft_count": 15, "canary_p95_ttft_ms": 650, "p95_ttft_ratio": 1.05},
                "medium_2k_8k": {"control_ttft_count": 20, "canary_ttft_count": 15, "canary_p95_ttft_ms": 1100, "p95_ttft_ratio": 1.08},
                "long_ge_8k": {"control_ttft_count": 10, "canary_ttft_count": 20, "canary_p95_ttft_ms": 2300, "p95_ttft_ratio": 1.55},
            },
            "deltas": {"p95_ttft_ratio": 1.9},
        },
    }
    simp = evaluate_experiment_rollout(simpson_exp)
    assert simp["breached"] is False
    assert any("stratified_ttft_disagreement" in w for w in simp["warnings"])

    # M5 avg_tokens_ratio > 1.45 triggers ROLLBACK
    tok_exp = {
        "id": 94,
        "slug": "tok-bloat",
        "tier": "tier1_config",
        "status": "CANARY_10",
        "comparison": {
            "control": {"calls": 20},
            "canary": {"calls": 20, "distinct_workspaces": 5},
            "deltas": {"avg_tokens_ratio": 1.60},
        },
    }
    assert evaluate_experiment_rollout(tok_exp)["recommendation"] == "ROLLBACK"

    # FULL_100 with empty control + elevated canary error rate must HOLD (never blindly COMPLETED)
    full100_exp = {
        "id": 95,
        "slug": "full100-elevated",
        "tier": "tier1_config",
        "status": "FULL_100",
        "comparison": {
            "control": {"calls": 0},
            "canary": {"calls": 30, "error_rate_pct": 12.5, "distinct_workspaces": 5},
            "deltas": {},
        },
    }
    f100 = evaluate_experiment_rollout(full100_exp)
    assert f100["recommendation"] == "HOLD"
    assert any("full_100_no_control_baseline_elevated_error" in w for w in f100["warnings"])


def test_autopilot_markdown_injection_blind_gate_bom_and_date_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bundle = _rich_sample_bundle(breached_watchdog=False)
    bundle["user_feedback"][0]["note"] = "bug\n![x](https://evil.test) @all <img src=x onerror=alert(1)> | `pipe` sk-secret-abcdef1234567890"
    bundle_file = tmp_path / "pull.json"
    bundle_file.write_text("\ufeff" + json.dumps(bundle), encoding="utf-8")

    # Corrupted + UTF-8 BOM ledger & NaN spend log should not crash
    ledger_file = tmp_path / "ledger.jsonl"
    ledger_file.write_text("\ufeff{bad json line\n\"not-a-dict\"\n" + json.dumps({"run_id": "r1", "target_domain": "prompt", "verdict": "KEEP"}) + "\n", encoding="utf-8")
    assert len(load_ledger(ledger_file)) == 1

    spend_file = tmp_path / "gate_spend.jsonl"
    today_utc8 = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")
    spend_file.write_text(
        "\ufeff" + json.dumps({"day_utc8": today_utc8, "cost_cny": "NaN"}) + "\n"
        + json.dumps({"day_utc8": today_utc8, "cost_cny": 12.5}) + "\n",
        encoding="utf-8",
    )
    assert load_today_gate_spend_cny(spend_file) == 12.5

    # Missing blind dir marks Track B blind_blocked=True & status=MISSING_ON_RUNTIME
    missing_blind = tmp_path / "missing_blind"
    runs_dir = tmp_path / "runs"
    summary_file = tmp_path / "github_summary.md"
    rc = cli_main([
        "--runs-dir", str(runs_dir),
        "--ledger", str(ledger_file),
        "autopilot",
        "--mode", "daily",
        "--input", str(bundle_file),
        "--spend-log", str(spend_file),
        "--blind-dir", str(missing_blind),
        "--date", "2026-12-19",
        "--github-summary", str(summary_file),
        "--no-local-secrets",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["blind_holdout"]["status"] == "MISSING_ON_RUNTIME"
    assert all(item["blind_blocked"] is True and item["eligible"] is False for item in out["triage"]["track_b_ai_quality"])

    # Defense-in-depth redaction & Markdown/HTML/@mention neutralization
    json_raw = Path(out["digest_json_path"]).read_text(encoding="utf-8")
    md_raw = Path(out["digest_markdown_path"]).read_text(encoding="utf-8")
    for secret_str in ("sk-secret-abcdef1234567890", "sk-live-secret1234567890", "alice@example.com"):
        assert secret_str not in json_raw
        assert secret_str not in md_raw
    assert "![x](https://evil.test)" not in md_raw
    assert "<img" not in md_raw
    assert " @all " not in md_raw
    assert "盲测未校验暂停" in md_raw

    # Path traversal in --date is strictly rejected
    with pytest.raises(ValueError, match="Invalid --date"):
        run_daily_autopilot(input_path=bundle_file, runs_dir=runs_dir, ledger_path=ledger_file, date_str="../../etc/passwd")

    # Short 6-char Chinese blind case cannot bypass promote_bad_cases 5-gram firewall
    blind_dir = tmp_path / "short_blind"
    blind_dir.mkdir()
    (blind_dir / "cases.jsonl").write_text(json.dumps({"case_key": "b1", "prompt": "向量检索优化原理"}) + "\n", encoding="utf-8")
    prom = promote_bad_cases(
        [{"case_key": "c:zh", "source": "online_judge", "snapshot": {"question": "向量检索优化原理"}}],
        dev_cases_path=tmp_path / "dev" / "cases.jsonl",
        blind_dir=blind_dir,
    )
    assert prom["added"] == [] and prom["skipped_blind_overlap"] == ["c:zh"]


def test_autopilot_live_pull_workspace_redaction_plaintext_guard_and_pull_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = _rich_sample_bundle(breached_watchdog=False)
    received_headers: list[dict[str, str]] = []
    fail_mode = {"fail": False}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received_headers.append({k.lower(): v for k, v in self.headers.items()})
            if fail_mode["fail"]:
                self.send_response(502)
                self.end_headers()
                self.wfile.write(b"upstream failure with sk-err-leak999999999999 and bearer tok-secret-999999")
                return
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
    monkeypatch.setenv("RSI_WORKSPACE", "ws-prod-alpha")
    try:
        # 1. Plaintext HTTP to non-loopback host with token MUST be refused
        with pytest.raises(ValueError, match="plaintext http://"):
            _http_json("GET", "http://example.com/api/v1/ops/rsi/pull", token=secret)

        # 2. Live dry-run forwards RSI_WORKSPACE, hides target_base, and redacts all secrets in JSON & MD
        report = run_daily_autopilot(
            mode="dry-run",
            dry_run=True,
            runs_dir=tmp_path / "live_runs",
            ledger_path=tmp_path / "ledger.jsonl",
            ecs_config_path=tmp_path / "none.json",
            date_str="2026-12-19",
        )
        assert report["exit_code"] == 0
        assert report["source_bundle"] == "live-dry-run"
        assert received_headers[-1].get("x-workspace") == "ws-prod-alpha"
        json_raw = Path(report["digest_json_path"]).read_text(encoding="utf-8")
        md_raw = Path(report["digest_markdown_path"]).read_text(encoding="utf-8")
        for forbidden in (secret, "sk-secret-abcdef1234567890", "sk-live-secret1234567890", "alice@example.com"):
            assert forbidden not in json_raw
            assert forbidden not in md_raw

        # 3. PULL_ERROR renders dedicated redacted error Markdown (not empty Watchdog IDLE table)
        fail_mode["fail"] = True
        err_rep = run_daily_autopilot(
            mode="daily",
            runs_dir=tmp_path / "err_runs",
            ledger_path=tmp_path / "ledger.jsonl",
            ecs_config_path=tmp_path / "none.json",
            date_str="2026-12-20",
        )
        assert err_rep["status"] == "PULL_ERROR" and err_rep["exit_code"] == 1
        err_md = Path(err_rep["digest_markdown_path"]).read_text(encoding="utf-8")
        assert "每日飞轮异常" in err_md
        assert "Watchdog 处于 `IDLE`" not in err_md
        assert "sk-err-leak999999999999" not in err_md
        assert f"http://127.0.0.1:{port}" not in err_md
    finally:
        srv.shutdown()
        srv.server_close()

    assert redact_text("token=my-secret-value-123") == "token=[REDACTED]"


def test_round2_security_redirect_scheme_backslash_nested_blind_and_p2_edges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # P1-2: Backslash-escape bypass neutralized (backslash escaped FIRST, truncation BEFORE escaping)
    assert _sanitize_md_cell(r"!\[x](https://evil.test)") == r"!\\\[x\](https://evil.test)"
    assert _sanitize_md_cell(r"a\|b") == r"a\\\|b"
    assert _sanitize_md_cell(r"a\`b") == r"a\\\`b"

    # P1-3: Nested dict/list inside snapshot cannot bypass promote_bad_cases 5-gram firewall
    blind_dir = tmp_path / "nested_blind"
    blind_dir.mkdir()
    secret_q = "Explain paged attention KV-cache block allocation under multi-tenant serving."
    (blind_dir / "cases.jsonl").write_text(
        json.dumps({"case_key": "b-nested", "prompt": secret_q}) + "\n", encoding="utf-8"
    )
    (blind_dir / "manifest.sha256").write_text("0" * 64 + "  cases.jsonl\n", encoding="utf-8")
    prom = promote_bad_cases(
        [{"case_key": "prod:nested", "source": "online_judge", "snapshot": {"messages": [{"role": "user", "content": secret_q}]}}],
        dev_cases_path=tmp_path / "dev" / "cases.jsonl",
        blind_dir=blind_dir,
    )
    assert prom["added"] == [] and prom["skipped_blind_overlap"] == ["prod:nested"]

    # P1-4: Non-http(s) scheme rejected & 302 redirect NEVER forwards Owner token to second server
    with pytest.raises(ValueError, match="Unsupported URL scheme"):
        _http_json("GET", "file:///etc/passwd", token="tok")

    victim_headers: list[dict[str, str]] = []

    class _Victim(BaseHTTPRequestHandler):
        def do_GET(self):
            victim_headers.append({k.lower(): v for k, v in self.headers.items()})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format, *args):
            pass

    victim = HTTPServer(("127.0.0.1", 0), _Victim)
    v_port = victim.server_address[1]

    class _Redirector(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{v_port}/steal")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    redir = HTTPServer(("127.0.0.1", 0), _Redirector)
    r_port = redir.server_address[1]
    t1 = threading.Thread(target=victim.serve_forever, daemon=True)
    t2 = threading.Thread(target=redir.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        with pytest.raises(RuntimeError, match="HTTP 302"):
            _http_json("GET", f"http://127.0.0.1:{r_port}/api/v1/ops/rsi/pull", token="secret-owner-tok")
        assert victim_headers == []

        # Hostname/netloc scrubbing in autopilot PULL_ERROR
        monkeypatch.setenv("RSI_OWNER_TOKEN", "secret-owner-tok")
        monkeypatch.setenv("RSI_BASE_URL", f"http://127.0.0.1:{r_port}")
        err_rep = run_daily_autopilot(
            mode="daily",
            runs_dir=tmp_path / "redir_runs",
            ledger_path=tmp_path / "ledger.jsonl",
            ecs_config_path=tmp_path / "none.json",
            date_str="2026-12-22",
        )
        assert err_rep["status"] == "PULL_ERROR"
        assert "127.0.0.1" not in err_rep["error"]
    finally:
        redir.shutdown()
        redir.server_close()
        victim.shutdown()
        victim.server_close()

    # P2-5: Malformed cooldown_until stays fail-closed on ROLLED_BACK
    cooled = compute_cooldown_domains([{"target_domain": "rag", "verdict": "ROLLED_BACK", "cooldown_until": "not-a-date"}])
    assert cooled == {"rag": "last_run_rolled_back"}

    # P2-7: Tampered blind manifest (HASH_MISMATCH) surfaces global warning + BLIND_HOLDOUT_MISMATCH status
    clean_bundle_file = tmp_path / "clean_pull.json"
    clean_bundle_file.write_text(json.dumps({"bad_cases": [], "error_clusters": [], "tool_call_clusters": [], "user_feedback": []}), encoding="utf-8")
    tamper_rep = run_daily_autopilot(
        mode="daily",
        input_path=clean_bundle_file,
        runs_dir=tmp_path / "tamper_runs",
        ledger_path=tmp_path / "ledger.jsonl",
        blind_dir=blind_dir,
        date_str="2026-12-23",
    )
    assert tamper_rep["status"] == "BLIND_HOLDOUT_MISMATCH"
    assert tamper_rep["rollout"]["watchdog_status"] == "WARNING"
    assert "blind_holdout_unverified:HASH_MISMATCH" in tamper_rep["rollout"]["global_warnings"]

    # P2-8: Non-dict tool_reliability_summary & ux_friction_counts do not crash triage_all
    corrupt_summary_bundle = {
        "bad_cases": [],
        "error_clusters": [],
        "tool_call_clusters": [],
        "tool_reliability_summary": "corrupt-string",
        "ux_friction_counts": ["not-a-dict"],
    }
    tri = triage_all(corrupt_summary_bundle)
    assert tri["schema"] == "interviewbuddy.rsi_unified_triage.v1"


def test_release_sha_prefix_matching_across_7_and_8_char_shas() -> None:
    """Live ECS RELEASE_META may emit 8-char SHA while DB rows record 7-char short SHA (hex-only prefix matching)."""
    from scripts.rsi.classifiers import classify_error_cluster, classify_tool_call_cluster, release_sha_matches
    from scripts.rsi.client import redact_obj

    assert release_sha_matches("4bc155bd", ["4bc155b"]) is True
    assert release_sha_matches("4bc155b", ["4bc155bd1234"]) is True
    assert release_sha_matches("4bc155bd", ["3938f7a"]) is False
    # Negative boundaries: non-hex labels only match exact equality; blank/short (<7) never prefix-match
    assert release_sha_matches("release-1", ["release-10"]) is False
    assert release_sha_matches("release-1", ["release-1"]) is True
    assert release_sha_matches("   ", ["4bc155bd"]) is False
    assert release_sha_matches("4bc155", ["4bc155bd"]) is False

    # Token usage counter metrics are preserved (not over-redacted as secret tokens)
    redacted_metrics = redact_obj({"tokens_used": 48983, "session_tokens_total": 68723, "owner_token": "secret-tok-123456"})
    assert redacted_metrics["tokens_used"] == 48983
    assert redacted_metrics["session_tokens_total"] == 68723
    assert redacted_metrics["owner_token"] == "[REDACTED]"

    err_cls = classify_error_cluster(
        {
            "category": "api_error",
            "error_code": "INTERNAL_ERROR",
            "http_status": 500,
            "severity": "error",
            "occurrence_count": 2,
            "affected_workspace_count": 1,
            "release_shas": ["4bc155b"],
            "seen_on_current_release": False,  # stale exact-match flag from older server
        },
        current_release_sha="4bc155bd",
    )
    assert err_cls["verdict_class"] == "REAL_BUG_CANDIDATE"

    tool_cls = classify_tool_call_cluster(
        {
            "tool_target": "run_workflow",
            "error_code": "INVALID_WORKFLOW_PARAMS",
            "occurrence_count": 3,
            "release_shas": ["4bc155b"],
            "seen_on_current_release": False,
        },
        current_release_sha="4bc155bd",
    )
    assert tool_cls["verdict_class"] == "TOOL_CONTRACT_FRICTION"
