"""Tests for RSI Milestone 4: Anti-Fake Offline Eval Gate, Blind Holdout Barrier, Local Zero-Secret CLI & Ledger."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import threading
from urllib.parse import parse_qs, urlparse

import pytest

WORKTREE_ROOT = Path(__file__).resolve().parents[2]
GATE_PATH = WORKTREE_ROOT / "server" / "acceptance" / "rsi_gate.py"
CLI_PATH = WORKTREE_ROOT / "scripts" / "rsi" / "rsi_cli.py"
SKILL_PATH = WORKTREE_ROOT / ".agents" / "skills" / "rsi-flywheel" / "SKILL.md"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rsi_gate = _load_module("rsi_gate_mod", GATE_PATH)
rsi_cli = _load_module("rsi_cli_mod", CLI_PATH)


def _good_baseline() -> dict:
    return {
        "mode": "live",
        "synthetic_transport": False,
        "llm_calls": 20,
        "total_cost_cny": 1.2,
        "p95_latency_ms": 2000,
        "cost_per_turn_cny": 0.020,
        "pytest_passed": True,
        "dev_regression": {"total": 3, "passed": 3},
        "metrics": {"rag_ndcg": 0.78, "trajectory_pass_rate": 0.90},
        "blind_summary": {"manifest_verified": True, "total": 3, "passed": 3, "pass_rate": 1.0, "avg_score": 4.2},
    }


def _good_candidate() -> dict:
    return {
        "mode": "live",
        "synthetic_transport": False,
        "llm_calls": 22,
        "total_cost_cny": 1.35,
        "p95_latency_ms": 2150,  # +7.5% <= +15%
        "cost_per_turn_cny": 0.021,  # +5% <= +15%
        "pytest_passed": True,
        "dev_regression": {"total": 3, "passed": 3},
        "metrics": {"rag_ndcg": 0.84, "trajectory_pass_rate": 0.90},  # +0.06 primary gain, 0 secondary drop
    }


def test_gate_rejects_selftest_synthetic_and_zero_llm_as_not_eligible():
    """Anti-fake rule: selftest, synthetic_transport, or zero llm_calls can NEVER return KEEP."""
    base = _good_baseline()

    for bad_patch in (
        {"mode": "selftest"},
        {"synthetic_transport": True},
        {"llm_calls": 0},
        {"suites": {"trajectory": {"mode": "selftest", "llm_calls": 10}}},
    ):
        cand = {**_good_candidate(), **bad_patch}
        verdict = rsi_gate.evaluate_pareto_gate(base, cand, primary_metric="rag_ndcg")
        assert verdict["verdict"] == "NOT_ELIGIBLE"
        assert verdict["keep"] is False


def test_blind_manifest_integrity_and_zero_case_leakage(tmp_path: Path):
    """Verify real repo blind manifest passes, tampering fails closed, and blind_summary leaks zero text."""
    # 1. Checked-in blind manifest must verify cleanly
    repo_check = rsi_gate.verify_blind_manifest(rsi_gate.DEFAULT_BLIND_DIR)
    assert repo_check["verified"] is True, repo_check

    # 2. Tampering blind cases.jsonl in an isolated directory triggers NOT_ELIGIBLE
    blind_dir = tmp_path / "blind"
    blind_dir.mkdir()
    cases_file = blind_dir / "cases.jsonl"
    cases_file.write_text('{"case_key": "b1", "secret_prompt": "TOP_SECRET_BLIND_PROMPT"}\n', encoding="utf-8")
    (blind_dir / "manifest.sha256").write_text("0" * 64 + "  cases.jsonl\n", encoding="utf-8")

    tamper_check = rsi_gate.verify_blind_manifest(blind_dir)
    assert tamper_check["verified"] is False
    assert tamper_check["reason"] == "blind_manifest_sha256_mismatch"

    tamper_summary = rsi_gate.sanitize_blind_results(
        [{"case_key": "b1", "prompt": "TOP_SECRET_BLIND_PROMPT", "passed": True, "score": 4.5, "rationale": "secret"}],
        manifest_verified=False,
    )
    # Zero leakage of prompt/case_key/rationale
    serialized = json.dumps(tamper_summary)
    assert "TOP_SECRET_BLIND_PROMPT" not in serialized
    assert "b1" not in serialized
    assert "rationale" not in serialized
    assert set(tamper_summary.keys()) == {"manifest_verified", "total", "passed", "pass_rate", "avg_score"}

    verdict = rsi_gate.evaluate_pareto_gate(
        _good_baseline(),
        _good_candidate(),
        primary_metric="rag_ndcg",
        blind_summary=tamper_summary,
    )
    assert verdict["verdict"] == "NOT_ELIGIBLE"
    assert verdict["keep"] is False


def test_pareto_gate_keep_budget_cap_latency_and_secondary_regression(tmp_path: Path):
    """Verify Pareto gate accepts genuine gain and rejects >¥5 spend, latency spike, secondary drop, or dev failure."""
    base = _good_baseline()
    good_blind = {"manifest_verified": True, "total": 3, "passed": 3, "pass_rate": 1.0, "avg_score": 4.3}

    # Genuine KEEP
    ok = rsi_gate.evaluate_pareto_gate(base, _good_candidate(), primary_metric="rag_ndcg", blind_summary=good_blind)
    assert ok["verdict"] == "KEEP" and ok["keep"] is True

    # Spend cap > ¥5.0 -> BUDGET_EXCEEDED
    over_budget = {**_good_candidate(), "total_cost_cny": 5.01}
    b_res = rsi_gate.evaluate_pareto_gate(base, over_budget, primary_metric="rag_ndcg", max_cost_cny=5.0)
    assert b_res["verdict"] == "BUDGET_EXCEEDED" and b_res["keep"] is False

    # P95 latency > +15% -> DISCARD
    slow = {**_good_candidate(), "p95_latency_ms": 2500}
    s_res = rsi_gate.evaluate_pareto_gate(base, slow, primary_metric="rag_ndcg")
    assert s_res["verdict"] == "DISCARD" and any("p95_latency_ratio_exceeded" in r for r in s_res["reasons"])

    # Secondary metric drop > 1pp -> DISCARD
    sec_drop = {**_good_candidate(), "metrics": {"rag_ndcg": 0.85, "trajectory_pass_rate": 0.85}}
    sd_res = rsi_gate.evaluate_pareto_gate(base, sec_drop, primary_metric="rag_ndcg")
    assert sd_res["verdict"] == "DISCARD" and any("secondary_metric_regressed" in r for r in sd_res["reasons"])

    # Dev regression < 100% -> DISCARD
    dev_fail = {**_good_candidate(), "dev_regression": {"total": 3, "passed": 2}}
    df_res = rsi_gate.evaluate_pareto_gate(base, dev_fail, primary_metric="rag_ndcg")
    assert df_res["verdict"] == "DISCARD" and any("dev_regression_failed" in r for r in df_res["reasons"])

    # CLI end-to-end exit code 0 on KEEP (isolated spend_log prevents polluting repo .agent-runs)
    base_file = tmp_path / "base.json"
    cand_file = tmp_path / "cand.json"
    out_file = tmp_path / "gate_out.json"
    spend_file = tmp_path / "gate_spend.jsonl"
    base_file.write_text(json.dumps(base), encoding="utf-8")
    cand_file.write_text(json.dumps(_good_candidate()), encoding="utf-8")
    rc = rsi_gate.main(
        [
            "--baseline",
            str(base_file),
            "--candidate",
            str(cand_file),
            "--primary-metric",
            "rag_ndcg",
            "--spend-log",
            str(spend_file),
            "--output",
            str(out_file),
        ]
    )
    assert rc == 0
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["verdict"] == "KEEP"
    assert saved["blind_manifest_verified"] is True
    assert spend_file.is_file()


def test_rsi_cli_pull_cursor_triage_cooldown_promote_and_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """End-to-end test of zero-secret rsi_cli.py: HTTP pull + cursor, cooldown-aware triage, redacted promote & ledger."""
    received_headers: list[dict[str, str]] = []
    received_queries: list[dict[str, list[str]]] = []

    sample_bundle = {
        "schema": "interviewbuddy.rsi_pull_bundle.v1",
        "next_cursor": "2026-12-04T09:30:00+00:00",
        "current_release_sha": "abc1234",
        "redacted": True,
        "bad_cases": [
            {
                "source": "online_judge",
                "case_key": "judge:study_chat:msg:701",
                "target_kind": "study_chat",
                "overall_score": 1.8,
                "failure_tags": ["hallucination"],
                "rationale": "Fabricated citation with Bearer sk-live-secret999999999999 and test@example.com",
                "snapshot": {"user_query": "Contact 13800138000", "api_key": "sk-proj-secret1234567890"},
            },
            {
                "source": "online_judge",
                "case_key": "judge:study_chat:msg:702",
                "target_kind": "study_chat",
                "overall_score": 2.0,
                "failure_tags": ["tool_loop"],
                "rationale": "Repeated identical search_notes call 4 times",
                "snapshot": {"user_query": "总结笔记"},
            },
            {
                "source": "system_diagnostic",
                "case_key": "diag:study_chat:88",
                "category": "study_chat",
                "outcome": "failed",
                "error_code": "PROMPT_FMT_ERR",
                "repro_excerpt": {"input": {"q": "test"}},
            },
        ],
    }

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            received_headers.append({k.lower(): v for k, v in self.headers.items()})
            received_queries.append(parse_qs(parsed.query))
            body = json.dumps(sample_bundle).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    secret_token = "cp-owner-secret-token-never-print-me"
    monkeypatch.setenv("INTERVIEWBUDDY_OWNER_TOKEN", secret_token)
    runs_dir = tmp_path / "rsi_runs"
    ledger_path = tmp_path / "ledger.jsonl"
    dev_cases_path = tmp_path / "dev_cases.jsonl"

    try:
        # 1. First pull saves bundle + cursor and NEVER echoes token
        pull_out = tmp_path / "pull1.json"
        rc1 = rsi_cli.main(
            [
                "--base-url",
                f"http://127.0.0.1:{port}",
                "--runs-dir",
                str(runs_dir),
                "pull",
                "--output",
                str(pull_out),
            ]
        )
        assert rc1 == 0
        stdout1 = capsys.readouterr().out
        assert secret_token not in stdout1
        assert received_headers[0].get("x-api-token") == secret_token
        assert (runs_dir / "cursor.json").is_file()

        # 2. Second pull automatically sends saved `since` cursor
        rc2 = rsi_cli.main(
            ["--base-url", f"http://127.0.0.1:{port}", "--runs-dir", str(runs_dir), "pull"]
        )
        assert rc2 == 0
        capsys.readouterr()
        assert received_queries[1].get("since") == ["2026-12-04T09:30:00+00:00"]

        # 3. Seed ledger: `rag` has 2 consecutive DISCARDED, `prompt` has 1 ROLLED_BACK -> both in COOLDOWN
        for idx, (dom, verdict) in enumerate(
            [("rag", "DISCARDED"), ("rag", "DISCARDED"), ("prompt", "ROLLED_BACK")], start=1
        ):
            rc_l = rsi_cli.main(
                [
                    "--ledger",
                    str(ledger_path),
                    "ledger",
                    "append",
                    "--run-id",
                    f"20261204-0{idx}",
                    "--tier",
                    "tier1_config",
                    "--domain",
                    dom,
                    "--hypothesis",
                    f"Test hypothesis {idx}",
                    "--verdict",
                    verdict,
                ]
            )
            assert rc_l == 0
        capsys.readouterr()

        # Cooldown check returns exit code 2 for cooled domains and 0 for clear domain (`react`)
        assert rsi_cli.main(["--ledger", str(ledger_path), "ledger", "check-cooldown", "--domain", "rag"]) == 2
        assert rsi_cli.main(["--ledger", str(ledger_path), "ledger", "check-cooldown", "--domain", "prompt"]) == 2
        assert rsi_cli.main(["--ledger", str(ledger_path), "ledger", "check-cooldown", "--domain", "react"]) == 0
        capsys.readouterr()

        # 4. Triage skips `rag` & `prompt` (COOLDOWN) and surfaces `react` as Top-1 candidate!
        rc_t = rsi_cli.main(
            ["--ledger", str(ledger_path), "triage", "--input", str(pull_out)]
        )
        assert rc_t == 0
        triage_out = json.loads(capsys.readouterr().out)
        assert set(triage_out["cooldown_domains"].keys()) == {"rag", "prompt"}
        assert [c["target_domain"] for c in triage_out["top_candidates"]] == ["react"]
        assert {c["target_domain"] for c in triage_out["skipped_by_cooldown"]} == {"rag", "prompt"}

        # 5. Promote bad cases: redacts all secrets/PII and deduplicates on second invocation
        rc_p1 = rsi_cli.main(
            ["promote-badcase", "--input", str(pull_out), "--dev-cases", str(dev_cases_path)]
        )
        assert rc_p1 == 0
        p1 = json.loads(capsys.readouterr().out)
        assert len(p1["added"]) == 3
        dev_raw = dev_cases_path.read_text(encoding="utf-8")
        assert "sk-live-secret999999999999" not in dev_raw
        assert "sk-proj-secret1234567890" not in dev_raw
        assert "test@example.com" not in dev_raw
        assert "13800138000" not in dev_raw

        rc_p2 = rsi_cli.main(
            ["promote-badcase", "--input", str(pull_out), "--dev-cases", str(dev_cases_path)]
        )
        assert rc_p2 == 0
        p2 = json.loads(capsys.readouterr().out)
        assert p2["added"] == [] and len(p2["skipped_duplicates"]) == 3

        # 6. Transition without --confirm must refuse cleanly
        with pytest.raises(SystemExit):
            rsi_cli.main(
                [
                    "--base-url",
                    f"http://127.0.0.1:{port}",
                    "experiment",
                    "transition",
                    "--exp-id",
                    "1",
                    "--target-status",
                    "CANARY_10",
                ]
            )

        # 7. Skill file exists with valid frontmatter
        skill_text = SKILL_PATH.read_text(encoding="utf-8")
        assert "name: rsi-flywheel" in skill_text
        assert "evolution_activation_enabled" in skill_text
    finally:
        server.shutdown()
        server.server_close()


def test_m5_two_tier_daily_budget_ci_tolerance_blind_runner_and_anti_leakage(tmp_path: Path):
    """Verify ¥15/¥50 tier caps, ¥200/day cumulative cap, CI tolerance, in-flight blind cutoff, anti-leakage & history retrieval."""
    base = _good_baseline()
    cand = _good_candidate()

    # 1. Two-tier caps: ¥20 exceeds fast (¥15) but passes full (¥50)
    cand_20 = {**cand, "total_cost_cny": 20.0}
    fast_res = rsi_gate.evaluate_pareto_gate(base, cand_20, primary_metric="rag_ndcg", tier="fast")
    assert fast_res["verdict"] == "BUDGET_EXCEEDED"
    full_res = rsi_gate.evaluate_pareto_gate(base, cand_20, primary_metric="rag_ndcg", tier="full")
    assert full_res["verdict"] == "KEEP"

    # 2. Daily ¥200 cap blocks when spent_before + current > 200
    daily_over = rsi_gate.evaluate_pareto_gate(
        base,
        cand_20,
        primary_metric="rag_ndcg",
        tier="full",
        daily_max_cost_cny=200.0,
        daily_spent_before_cny=185.0,
    )
    assert daily_over["verdict"] == "BUDGET_EXCEEDED"
    assert any("daily_gate_budget_exceeded" in r for r in daily_over["reasons"])

    # 3. Scale- & CI-aware secondary metric tolerance (1-5 Judge score drop of -0.04 within 1% = 0.042 passes)
    base_ci = {**base, "metrics": {"rag_ndcg": 0.78, "judge_score": 4.20}}
    cand_ci = {**cand, "metrics": {"rag_ndcg": 0.84, "judge_score": 4.16}}
    ci_res = rsi_gate.evaluate_pareto_gate(base_ci, cand_ci, primary_metric="rag_ndcg")
    assert ci_res["verdict"] == "KEEP"

    # 4. In-flight blind budget cutoff & one-way anti-leakage firewall
    blind_dir = tmp_path / "blind"
    blind_dir.mkdir()
    secret_case_text = "Explain how to optimize speculative decoding draft acceptance rates in multi-tenant serving."
    cases_path = blind_dir / "cases.jsonl"
    cases_path.write_text(
        json.dumps({"case_key": "b1", "prompt": secret_case_text}) + "\n"
        + json.dumps({"case_key": "b2", "prompt": "Design a hybrid BM25 + dense vector rerank pipeline."}) + "\n"
        + json.dumps({"case_key": "b3", "prompt": "Diagnose KV cache fragmentation under paged attention."}) + "\n",
        encoding="utf-8",
    )
    digest = rsi_gate.sha256_lf_bytes(cases_path)
    (blind_dir / "manifest.sha256").write_text(f"{digest}  cases.jsonl\n", encoding="utf-8")

    run_calls = 0

    def _eval_case(case):
        nonlocal run_calls
        run_calls += 1
        return {"passed": True, "score": 4.5, "cost_cny": 6.0, "llm_calls": 1}

    run_out = rsi_gate.run_blind_cases_with_budget(_eval_case, blind_dir=blind_dir, max_cost_cny=10.0)
    assert run_calls == 2  # aborted in-flight before 3rd case after crossing ¥10
    assert run_out["budget_aborted"] is True
    assert secret_case_text not in json.dumps(run_out)

    # Anti-leakage blocks prompt containing verbatim blind text
    leak_verdict = rsi_gate.evaluate_pareto_gate(
        base,
        cand,
        primary_metric="rag_ndcg",
        candidate_texts=[f"Few-shot example: {secret_case_text}"],
        blind_dir=blind_dir,
    )
    assert leak_verdict["verdict"] == "DISCARD"
    assert any("blind_leakage_detected" in r for r in leak_verdict["reasons"])

    # promote_bad_cases skips cases overlapping blind holdout
    dev_path = tmp_path / "dev" / "cases.jsonl"
    prom = rsi_cli.promote_bad_cases(
        [
            {"case_key": "prod:overlap", "source": "online_judge", "snapshot": {"question": secret_case_text}},
            {"case_key": "prod:clean", "source": "online_judge", "snapshot": {"question": "What is LoRA rank selection?"}},
        ],
        dev_cases_path=dev_path,
        blind_dir=blind_dir,
    )
    assert prom["added"] == ["prod:clean"]
    assert prom["skipped_blind_overlap"] == ["prod:overlap"]

    # Triage attaches historical_attempts from ledger for matching domain
    tri = rsi_cli.triage_pull_bundle(
        {"bad_cases": [{"case_key": "c1", "source": "online_judge", "failure_tags": ["redundant_tools"], "overall_score": 2.0}]},
        ledger_entries=[
            {"run_id": "r-prev-1", "target_domain": "react", "hypothesis": "Reduce redundant_tools via prompt hint", "verdict": "DISCARDED", "notes": "No gain"},
        ],
    )
    assert tri["top_candidates"][0]["target_domain"] == "react"
    assert len(tri["top_candidates"][0]["historical_attempts"]) == 1
    assert tri["top_candidates"][0]["historical_attempts"][0]["run_id"] == "r-prev-1"


def test_m5_serial_batch_queue_distinct_domains_budget_and_report_template(tmp_path: Path, capsys):
    """Verify serial batch queue selects at most 1 item per domain, respects cooldown & ¥200 budget, and SKILL.md enforces 3-part report."""
    bundle = {
        "bad_cases": [
            {"case_key": "rag:1", "source": "online_judge", "category": "rag_miss", "failure_tags": ["hallucination"], "overall_score": 1.5},
            {"case_key": "rag:2", "source": "online_judge", "category": "rag_miss", "failure_tags": ["citation_missing"], "overall_score": 1.8},
            {"case_key": "react:1", "source": "online_judge", "failure_tags": ["redundant_tools"], "overall_score": 2.0},
            {"case_key": "prompt:1", "source": "user_feedback_down", "reason_tag": "off_topic"},
        ]
    }
    pull_file = tmp_path / "pull.json"
    pull_file.write_text(json.dumps(bundle), encoding="utf-8")
    ledger_path = tmp_path / "ledger.jsonl"
    ledger_path.write_text("", encoding="utf-8")
    runs_dir = tmp_path / "runs"
    queue_file = runs_dir / "queue.json"
    spend_log = runs_dir / "gate_spend.jsonl"

    # 1. distinct_domains deduplicates two rag clusters into 1 top rag item
    tri_dist = rsi_cli.triage_pull_bundle(bundle, top_k=5, distinct_domains=True)
    doms = [c["target_domain"] for c in tri_dist["top_candidates"]]
    assert len(doms) == len(set(doms)) == 3

    # 2. queue init -> next -> complete -> next -> budget pause
    rc_init = rsi_cli.main(
        [
            "--runs-dir", str(runs_dir),
            "--ledger", str(ledger_path),
            "queue", "--queue-file", str(queue_file), "--spend-log", str(spend_log),
            "init", "--input", str(pull_file), "--max-items", "5", "--daily-budget-cny", "200",
        ]
    )
    assert rc_init == 0
    q_init = json.loads(capsys.readouterr().out)
    assert len(q_init["items"]) == 3

    rc_n1 = rsi_cli.main(
        [
            "--runs-dir", str(runs_dir),
            "--ledger", str(ledger_path),
            "queue", "--queue-file", str(queue_file), "--spend-log", str(spend_log),
            "next",
        ]
    )
    assert rc_n1 == 0
    n1 = json.loads(capsys.readouterr().out)
    assert n1["status"] == "READY"
    first_idx = n1["item"]["index"]

    rc_c1 = rsi_cli.main(
        [
            "--runs-dir", str(runs_dir),
            "--ledger", str(ledger_path),
            "queue", "--queue-file", str(queue_file), "--spend-log", str(spend_log),
            "complete",
            "--item-index", str(first_idx),
            "--verdict", "KEEP",
            "--branch", "rsi/20261205-rag",
            "--report", "docs/rsi/runs/20261205-rag/report.md",
            "--cost-cny", "12.5",
        ]
    )
    assert rc_c1 == 0
    _ = capsys.readouterr()

    # Simulate hitting ¥200 daily cap -> queue next pauses with exit 2 BUDGET_EXHAUSTED
    from datetime import datetime, timedelta, timezone

    today_utc8 = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")
    spend_log.write_text(json.dumps({"day_utc8": today_utc8, "cost_cny": 200.5}) + "\n", encoding="utf-8")
    rc_n2 = rsi_cli.main(
        [
            "--runs-dir", str(runs_dir),
            "--ledger", str(ledger_path),
            "queue", "--queue-file", str(queue_file), "--spend-log", str(spend_log),
            "next",
        ]
    )
    assert rc_n2 == 2
    n2 = json.loads(capsys.readouterr().out)
    assert n2["status"] == "BUDGET_EXHAUSTED"

    # 3. SKILL.md contains serial batch queue SOP and mandatory 3-part Chinese report template
    skill_text = SKILL_PATH.read_text(encoding="utf-8")
    assert "Mode B: Serial Batch-Queue Mode" in skill_text
    assert "## 一、改了哪些东西" in skill_text
    assert "## 二、具体优化思路是什么" in skill_text
    assert "## 三、为什么觉得有效" in skill_text


def test_m5_unfiled_icp_direct_ip_discovery_and_local_secrets_autoload(tmp_path: Path, monkeypatch):
    """Unfiled ICP ECS configs resolve to https://publicIp:port and local gitignored secrets fill unset env only."""
    monkeypatch.delenv("INTERVIEWBUDDY_RSI_BASE_URL", raising=False)
    monkeypatch.delenv("CAREERPILOT_RSI_BASE_URL", raising=False)
    ecs_cfg = tmp_path / "ecs-cloud.local.json"
    ecs_cfg.write_text(
        json.dumps({"domain": "example.com", "publicIp": "203.0.113.10", "port": 8443, "icpFiled": False}),
        encoding="utf-8",
    )
    assert rsi_cli.discover_base_url(ecs_config_path=ecs_cfg) == "https://203.0.113.10:8443"
    assert rsi_cli._should_use_insecure_ip_tls("https://203.0.113.10:8443/api/v1/ops/rsi/pull", ecs_config_path=ecs_cfg)

    # Filed ICP still prefers domain
    ecs_cfg_filed = tmp_path / "ecs-filed.json"
    ecs_cfg_filed.write_text(
        json.dumps({"domain": "example.com", "publicIp": "203.0.113.10", "port": 8443, "icpFiled": True}),
        encoding="utf-8",
    )
    assert rsi_cli.discover_base_url(ecs_config_path=ecs_cfg_filed) == "https://example.com"

    # Local secrets autoload only populates unset env vars
    monkeypatch.setenv("RSI_TEST_EXISTING", "from-shell")
    monkeypatch.delenv("RSI_TEST_LOADED", raising=False)
    secrets_file = tmp_path / "rsi-secrets.local.env"
    secrets_file.write_text(
        "# comment\nRSI_TEST_EXISTING=from-file\nRSI_TEST_LOADED=loaded-secret-val\n",
        encoding="utf-8",
    )
    count = rsi_cli.load_local_secrets_env(secrets_file)
    assert count == 1
    assert os.environ["RSI_TEST_EXISTING"] == "from-shell"
    assert os.environ["RSI_TEST_LOADED"] == "loaded-secret-val"


def test_rsi_cli_gate_passthrough_and_sanitized_blind_summary_enforcement(tmp_path: Path):
    """Verify `rsi_cli.py gate --baseline ...` works without `--` and `rsi_gate.main` enforces candidate.blind_summary."""
    base_file = tmp_path / "base.json"
    cand_file = tmp_path / "cand.json"
    out_file = tmp_path / "gate_out.json"
    spend_file = tmp_path / "spend.jsonl"

    base = _good_baseline()
    cand_regressed_blind = {
        **_good_candidate(),
        "blind_summary": {
            "manifest_verified": True,
            "total": 3,
            "passed": 1,
            "pass_rate": 0.3333,
            "avg_score": 2.5,
            "leaked_extra_field": "MUST_BE_STRIPPED",
        },
    }
    base_file.write_text(json.dumps(base), encoding="utf-8")
    cand_file.write_text(json.dumps(cand_regressed_blind), encoding="utf-8")

    # Direct `rsi_cli.main(["gate", "--baseline", ...])` works cleanly on Python 3.12 without `--`
    rc_direct = rsi_cli.main(
        [
            "gate",
            "--baseline",
            str(base_file),
            "--candidate",
            str(cand_file),
            "--primary-metric",
            "rag_ndcg",
            "--tier",
            "fast",
            "--spend-log",
            str(spend_file),
            "--output",
            str(out_file),
        ]
    )
    assert rc_direct == 2
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["verdict"] == "DISCARD"
    assert any("blind_holdout_regressed" in r for r in saved["reasons"])
    assert saved["blind_summary"] == {
        "manifest_verified": True,
        "total": 3,
        "passed": 1,
        "pass_rate": 0.3333,
        "avg_score": 2.5,
    }
    assert "MUST_BE_STRIPPED" not in json.dumps(saved)

    # Also accepts explicit `--` separator cleanly
    cand_good = {
        **_good_candidate(),
        "blind_summary": {"manifest_verified": True, "total": 3, "passed": 3, "pass_rate": 1.0, "avg_score": 4.3},
    }
    cand_file.write_text(json.dumps(cand_good), encoding="utf-8")
    out_ok = tmp_path / "gate_ok.json"
    rc_dash = rsi_cli.main(
        [
            "gate",
            "--",
            "--baseline",
            str(base_file),
            "--candidate",
            str(cand_file),
            "--primary-metric",
            "rag_ndcg",
            "--spend-log",
            str(spend_file),
            "--output",
            str(out_ok),
        ]
    )
    assert rc_dash == 0
    assert json.loads(out_ok.read_text(encoding="utf-8"))["verdict"] == "KEEP"

    # Spoofed candidate blind_summary.manifest_verified=True is rejected when blind manifest on disk is tampered
    tampered_blind = tmp_path / "tampered_blind"
    tampered_blind.mkdir()
    (tampered_blind / "cases.jsonl").write_text('{"case_key":"b1","prompt":"x"}\n', encoding="utf-8")
    (tampered_blind / "manifest.sha256").write_text("0" * 64 + "  cases.jsonl\n", encoding="utf-8")
    out_tamper = tmp_path / "gate_tamper.json"
    rc_tamper = rsi_gate.main(
        [
            "--baseline",
            str(base_file),
            "--candidate",
            str(cand_file),
            "--primary-metric",
            "rag_ndcg",
            "--blind-dir",
            str(tampered_blind),
            "--spend-log",
            str(spend_file),
            "--output",
            str(out_tamper),
        ]
    )
    assert rc_tamper == 2
    assert json.loads(out_tamper.read_text(encoding="utf-8"))["verdict"] == "NOT_ELIGIBLE"


def test_blind_summary_adversarial_fail_closed_and_utf16_anti_leakage(tmp_path: Path):
    """Adversarial inputs (`NaN`, bool/string coercion, empty blind_cases, candidate CI inflation, UTF-16LE diff) fail closed."""
    base = _good_baseline()
    spend_file = tmp_path / "spend.jsonl"

    # 1. Direct Python API adversarial cases on blind_summary / blind_cases / budget abort / candidate metric_ci
    adversarial_candidates = [
        {**_good_candidate(), "blind_summary": {"manifest_verified": "false", "total": 3, "passed": 3, "pass_rate": 1.0, "avg_score": 4.2}},
        {**_good_candidate(), "blind_summary": {"manifest_verified": True, "total": 3, "passed": 3, "pass_rate": True, "avg_score": 4.2}},
        {**_good_candidate(), "blind_summary": {"manifest_verified": True, "total": 3, "passed": 3, "pass_rate": 1.0, "avg_score": "LEAKED_PROMPT_TEXT"}},
        {**_good_candidate(), "blind_summary": {"manifest_verified": True, "total": "bad", "passed": 3, "pass_rate": 1.0, "avg_score": 4.2}},
        {**_good_candidate(), "blind_summary": {"manifest_verified": True, "total": 0, "passed": 0, "pass_rate": None, "avg_score": None}},
        {**_good_candidate(), "blind_summary": {"manifest_verified": True, "total": 3, "passed": 3, "pass_rate": float("nan"), "avg_score": 4.2}},
        {**_good_candidate(), "blind_summary": "not-a-mapping"},
        {**_good_candidate(), "blind_cases": []},
        {**_good_candidate(), "blind_budget_aborted": True},
        {
            **_good_candidate(),
            "metric_ci": {"blind_pass_rate": 1.0},
            "blind_summary": {"manifest_verified": True, "total": 3, "passed": 0, "pass_rate": 0.0, "avg_score": 1.0},
        },
        {**_good_candidate(), "metrics": {"rag_ndcg": float("nan"), "trajectory_pass_rate": 0.90}},
        {**_good_candidate(), "total_cost_cny": float("nan")},
    ]
    for idx, bad_cand in enumerate(adversarial_candidates):
        res = rsi_gate.evaluate_pareto_gate(base, bad_cand, primary_metric="rag_ndcg")
        assert res["verdict"] != "KEEP", f"case {idx} must fail closed: {res}"
        assert res["keep"] is False, f"case {idx} must not keep: {res}"
        assert "LEAKED_PROMPT_TEXT" not in json.dumps(res)

    # 2. CLI rejects non-finite JSON (`NaN`) cleanly as NOT_ELIGIBLE without crashing
    base_file = tmp_path / "base.json"
    nan_cand_file = tmp_path / "nan_cand.json"
    out_nan = tmp_path / "out_nan.json"
    base_file.write_text(json.dumps(base), encoding="utf-8")
    nan_cand_file.write_text('{"mode":"live","llm_calls":10,"total_cost_cny":NaN,"metrics":{"rag_ndcg":0.9}}', encoding="utf-8")
    rc_nan = rsi_gate.main(
        [
            "--baseline", str(base_file),
            "--candidate", str(nan_cand_file),
            "--primary-metric", "rag_ndcg",
            "--spend-log", str(spend_file),
            "--output", str(out_nan),
        ]
    )
    assert rc_nan == 2
    assert json.loads(out_nan.read_text(encoding="utf-8"))["verdict"] == "NOT_ELIGIBLE"

    # 3. UTF-16LE prompt diff file (Windows PowerShell `>` output) MUST NOT bypass 5-gram blind anti-leakage
    blind_dir = tmp_path / "blind_utf16"
    blind_dir.mkdir()
    secret_text = "Diagnose multi-tenant speculative decoding draft acceptance drop under paged KV cache."
    cases_file = blind_dir / "cases.jsonl"
    cases_file.write_text(json.dumps({"case_key": "b1", "prompt": secret_text}) + "\n", encoding="utf-8")
    digest = rsi_gate.sha256_lf_bytes(cases_file)
    (blind_dir / "manifest.sha256").write_text(f"{digest}  cases.jsonl\n", encoding="utf-8")

    utf16_diff = tmp_path / "prompt_utf16le.diff"
    utf16_diff.write_bytes(f"+Few-shot leak: {secret_text}\n".encode("utf-16"))  # writes UTF-16LE with BOM
    cand_ok = {
        **_good_candidate(),
        "blind_summary": {"manifest_verified": True, "total": 1, "passed": 1, "pass_rate": 1.0, "avg_score": 4.5},
    }
    base_1 = {
        **base,
        "blind_summary": {"manifest_verified": True, "total": 1, "passed": 1, "pass_rate": 1.0, "avg_score": 4.2},
    }
    base_1_file = tmp_path / "base_1.json"
    cand_1_file = tmp_path / "cand_1.json"
    out_utf16 = tmp_path / "out_utf16.json"
    base_1_file.write_text(json.dumps(base_1), encoding="utf-8")
    cand_1_file.write_text(json.dumps(cand_ok), encoding="utf-8")

    rc_utf16 = rsi_gate.main(
        [
            "--baseline", str(base_1_file),
            "--candidate", str(cand_1_file),
            "--primary-metric", "rag_ndcg",
            "--blind-dir", str(blind_dir),
            "--prompt-diff-file", str(utf16_diff),
            "--spend-log", str(spend_file),
            "--output", str(out_utf16),
        ]
    )
    assert rc_utf16 == 2
    saved_utf16 = json.loads(out_utf16.read_text(encoding="utf-8"))
    assert saved_utf16["keep"] is False
    assert saved_utf16["leakage_check"]["leaked"] is True
    assert saved_utf16["leakage_check"]["max_overlap"] > 0.35
    assert any("blind_leakage_detected" in r for r in saved_utf16["reasons"])
