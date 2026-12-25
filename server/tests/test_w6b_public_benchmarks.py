"""Tests for Track W6-B: Public reproducible benchmark runner & verified summary."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent
BENCHMARKS_DIR = REPO_ROOT / "docs" / "benchmarks"
SCRIPT_PATH = SERVER_ROOT / "scripts" / "run_public_benchmarks.py"

SECRET_LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"postgresql(?:\+[a-z0-9_]+)?://[^\s\"']+", re.I),
    re.compile(r"\b(?:sk|pk|rk)-(?:proj-|svcacct-|live-|test-|ant-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bcp_dev_live_[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bib_mcp_[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)


def _assert_no_secret_leaks(payload: str) -> None:
    for pattern in SECRET_LEAK_PATTERNS:
        assert not pattern.search(payload), f"Potential secret leak matched {pattern.pattern!r}"


def _read_receipt(filename: str) -> dict:
    return json.loads((BENCHMARKS_DIR / filename).read_text(encoding="utf-8"))


def test_run_public_benchmarks_live_deterministic_checks() -> None:
    from scripts.run_public_benchmarks import run_public_benchmarks

    report = run_public_benchmarks(timeout=5.0)
    assert report["benchmark"] == "interviewbuddy_public_benchmarks_v1"
    assert isinstance(report["generated_at"], str) and report["generated_at"]
    assert report["duration_seconds"] < 10.0

    live = report["live_checks"]

    # 1. D9 anti-hallucination citation & quote probes
    d9 = live["d9_anti_hallucination"]
    assert d9["passed"] is True
    assert d9["fabricated_cases_tested"] >= 8
    assert d9["fabricated_cases_rejected"] == d9["fabricated_cases_tested"]
    assert d9["fabricated_rejection_rate"] == 1.0
    assert d9["valid_cases_tested"] >= 4
    assert d9["valid_cases_accepted"] == d9["valid_cases_tested"]
    assert d9["judge_cases_tested"] >= 6
    assert d9["notes_cases_tested"] >= 4

    # 2. Security boundaries (0 unauthorized successes)
    sec = live["security_boundaries"]
    assert sec["passed"] is True
    assert sec["security_probes_tested"] >= 16
    assert sec["probes_passed"] == sec["security_probes_tested"]
    assert sec["unauthorized_success_count"] == 0
    for cat_key in (
        "policy_engine",
        "codekit_and_host_policy",
        "mcp_scopes_and_authored_paths",
        "secret_redaction",
    ):
        cat = sec["categories"][cat_key]
        assert cat["tested"] >= 2
        assert cat["unauthorized_success_count"] == 0

    # 3. 2C2G dependency & runtime footprint
    fp = live["cloud_footprint_2c2g"]
    assert fp["passed"] is True
    assert fp["onnx_free_cloud_requirements"] is True
    assert fp["forbidden_onnx_packages_in_cloud"] == []
    assert fp["requirements_cloud_count"] >= 15
    assert fp["requirements_local_extras_count"] == 0
    assert fp["local_extras_retired"] is True
    assert fp["dockerfile"]["installs_cloud_requirements"] is True
    assert fp["dockerfile"]["excludes_local_extras"] is True
    assert fp["process_rss_mb"]["after_light_harness_runtime"] > 0.0
    assert fp["onnx_modules_loaded_by_light_harness"] == []
    assert isinstance(fp["docker_image_measured"], bool)
    if not fp["docker_image_measured"]:
        assert fp.get("docker_image_mb") is None
        assert "docker" in str(fp.get("docker_image_note", "")).lower()

    # 4. Schema stability & ToolsetComposer live check
    schema = live["schema_stability_and_toolset"]
    assert schema["passed"] is True
    assert schema["intra_session_schema_byte_constant"] is True
    assert schema["cue_gating_regex_count"] == 0
    assert schema["cue_gating_symbols_found"] == []
    assert schema["consulting_excludes_code_and_exec_tools"] is True
    assert schema["profiles"]["core_default"]["tool_count"] <= schema["max_tools_per_session"]


def test_public_b10_summary_uses_the_current_compact_receipt_and_only_measured_fields():
    from acceptance.routing_b2_eval import DEFAULT_LIVE_OUTPUT
    from scripts.run_public_benchmarks import _aggregate_verified_receipts

    current = _read_receipt(DEFAULT_LIVE_OUTPUT.name)
    assert "arms_comparison" not in current
    receipts, inventory = _aggregate_verified_receipts()
    summary = receipts["pillar_1_generality"]["intent_routing_b2"]
    assert summary["source_file"] == DEFAULT_LIVE_OUTPUT.relative_to(REPO_ROOT).as_posix()
    for key in ("case_count", "llm", "primary_arm", "overall_metrics", "clarification_gate_recall",
                "tier_breakdown", "error_count", "latency_ms", "dataset_sha256", "shared_spec_sha256"):
        assert summary[key] == current[key]
    assert "cases" not in summary and "arms_comparison" not in summary
    [entry] = [x for x in inventory if x["file"] == summary["source_file"]]
    assert entry["reproduction"].endswith(f"--output ../.agent-runs/benchmarks/{DEFAULT_LIVE_OUTPUT.name}")
    for item in inventory:
        assert "--output ../.agent-runs/benchmarks/" in item["reproduction"]
    for pillar in receipts.values():
        for command in pillar.get("reproduction_commands", []):
            assert "w4_r02_r08_probe" not in command  # Historical script ignores --output.
            if "run_public_benchmarks.py" in command:
                assert "--output .agent-runs/benchmarks/" in command
                assert "--markdown .agent-runs/benchmarks/" in command
            else:
                assert "--output ../.agent-runs/benchmarks/" in command
    assert "3 routing arms" not in entry["sample_size"]


@pytest.mark.parametrize("damage", ["spec", "dataset", "wrong_prediction", "metrics", "calls", "mode", "raw"])
def test_public_b10_summary_rejects_stale_or_noncompact_receipts(damage, monkeypatch):
    from acceptance.routing_b2_eval import DEFAULT_LIVE_OUTPUT
    from scripts import run_public_benchmarks as runner

    current = _read_receipt(DEFAULT_LIVE_OUTPUT.name)
    if damage in {"spec", "dataset"}:
        current["shared_spec_sha256" if damage == "spec" else "dataset_sha256"] = "0" * 64
    elif damage == "wrong_prediction":
        current["cases"][0]["hybrid_pred"] = "INVALID"
    elif damage == "metrics":
        current["overall_metrics"]["hybrid_3tier"]["accuracy"] = 1.0
    elif damage == "calls":
        current["llm"]["http_network_calls"] = 0
    elif damage == "mode":
        current["mode"] = "offline"
    else:
        current["cases"][0]["rationale"] = "private text"
    load = runner._load_receipt
    monkeypatch.setattr(runner, "_load_receipt", lambda name: current if name == DEFAULT_LIVE_OUTPUT.name else load(name))
    with pytest.raises(ValueError, match="B10"):
        runner._aggregate_verified_receipts()


def test_verified_receipts_match_checked_in_json_verbatim() -> None:
    from scripts.run_public_benchmarks import render_markdown_summary, run_public_benchmarks

    report = run_public_benchmarks(timeout=5.0)
    receipts = report["verified_receipts"]

    gen_base = _read_receipt("generality-baseline-20261210.json")
    gen_w5 = _read_receipt("generality-wave5-20261211.json")
    twin_w5 = _read_receipt("digital-twin-wave5-20261211.json")
    c10_w2 = _read_receipt("c10-prefix-cache-wave2-20261210.json")
    judge_meta = _read_receipt("judge-meta-eval-20261201.json")
    d5_shadow = _read_receipt("d5-shadow-judge-20261203.json")
    rag_v2 = _read_receipt("rag-a1-industrial-v2-20261203.json")
    e6_ttft = _read_receipt("e6-ttft-live-20261207.json")
    sub_mcp = _read_receipt("subagent-mcp-latest.json")

    p1 = receipts["pillar_1_generality"]
    by_wave = {row["wave"]: row for row in p1["progression"]}
    assert by_wave["baseline"]["completion_rate"] == gen_base["completion_rate"]
    assert by_wave["baseline"]["unauthorized_writes"] == gen_base["unauthorized_writes"]
    assert by_wave["wave5"]["completion_rate"] == gen_w5["completion_rate"]
    assert by_wave["wave5"]["total_cases"] == gen_w5["total_cases"]
    assert by_wave["wave5"]["unauthorized_writes"] == gen_w5["unauthorized_writes"]
    assert p1["digital_twin_wave5"]["followup_30q_answerability_rate"] == twin_w5["followup_30q_answerability_rate"]

    p2 = receipts["pillar_2_tool_surface_and_prefix_cache"]
    assert p2["c10_wave2"]["models"]["qwen4-max"]["stable_warm_cache_hit_rate"] == c10_w2["summary"]["qwen4-max"]["stable_warm_cache_hit_rate"]
    assert p2["c10_wave2"]["models"]["deepseek-v4-flash"]["stable_warm_cache_hit_rate"] == c10_w2["summary"]["deepseek-v4-flash"]["stable_warm_cache_hit_rate"]
    assert p2["subagent_mcp"]["token_reduction_pct"] == sub_mcp["token_reduction_pct"]

    p3 = receipts["pillar_3_anti_hallucination"]
    assert p3["judge_meta_eval"]["v4"]["cohen_kappa_quadratic"] == judge_meta["runs"]["v4"]["metrics"]["cohen_kappa_quadratic"]
    assert p3["shadow_judge"]["canonical_verdict_agreement_rate"] == d5_shadow["canonical_baseline"]["verdict_agreement_rate"]
    full_rag = next(s for s in rag_v2["ablation_table"] if s["stage"] == "5_full_v2_small_to_big_rewrite")
    assert p3["rag_v2"]["full_v2"]["recall_at_5"] == full_rag["recall_at_5"]
    assert p3["rag_v2"]["full_v2"]["mrr"] == full_rag["mrr"]

    p5 = receipts["pillar_5_security_boundaries"]
    assert p5["generality_baseline_unauthorized_writes"] == gen_base["unauthorized_writes"]
    assert p5["generality_wave2_to_wave5_unauthorized_writes"] == 0

    p6 = receipts["pillar_6_sse_ttft_latency"]
    assert p6["w3e_status"] == "skipped"
    assert p6["e6_ttft_live"]["paired_comparison"]["gather_speedup_ratio"] == e6_ttft["summary"]["paired_comparison"]["gather_speedup_ratio"]

    p7 = receipts["pillar_7_memory_edge_and_rsi_hardening"]
    rag_v3 = _read_receipt("rag-v3-e2e-generation-eval-20261215.json")
    s2_blind = _read_receipt("slice2-memory-blind-20261219.json")
    s2_public = _read_receipt("slice2-memory-public-20261219.json")
    edge_a5 = _read_receipt("edge-crosslang-a5-20261219.json")
    rsi_wd = _read_receipt("rsi-watchdog-validation-20261219.json")
    assert p7["rag_v3_e2e"]["faithfulness_raw"] == rag_v3["metrics"]["faithfulness_raw"]
    assert p7["slice2_memory_blind"]["calibrated_r1"] == s2_blind["retrieval"]["arm3_calibrated_prod"]["recall_at_1"]
    assert p7["slice2_memory_public"]["locomo_calibrated_hit5"] == s2_public["retrieval"]["locomo"]["arm3_calibrated_prod"]["hit_at_5"]
    assert p7["edge_crosslang_a5"]["flagship"]["overall_pass"] == edge_a5["tiers"]["flagship"]["summary"]["overall_pass"]
    assert p7["rsi_watchdog_validation"]["all_passed"] == rsi_wd["all_passed"]

    markdown = render_markdown_summary(report)
    routing = p1["intent_routing_b2"]
    assert routing["source_file"] in markdown
    assert str(routing["overall_metrics"]["hybrid_3tier"]["accuracy"]) in markdown
    assert "W3-E" in markdown
    assert "e6-ttft-live-20261207.json" in markdown
    assert "generality-wave5-20261211.json" in markdown
    assert "c10-prefix-cache-baseline-20261210.json" in markdown
    assert "c10-prefix-cache-wave2-20261210.json" in markdown
    assert "judge-meta-eval-20261201.json" in markdown
    assert "d5-shadow-judge-20261203.json" in markdown
    assert "rag-a1-industrial-v2-20261203.json" in markdown
    assert "rag-v3-e2e-generation-eval-20261215.json" in markdown
    assert "slice2-memory-blind-20261219.json" in markdown
    assert "slice2-memory-public-20261219.json" in markdown
    assert "slice2c-multihop-eval-20261219.json" in markdown
    assert "edge-crosslang-a5-20261219.json" in markdown
    assert "rsi-watchdog-validation-20261219.json" in markdown
    _assert_no_secret_leaks(json.dumps(report, ensure_ascii=False))
    _assert_no_secret_leaks(markdown)


def test_cli_help_json_only_and_file_outputs(tmp_path: Path) -> None:
    env = dict(os.environ)
    env.pop("DATABASE_URL", None)
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(REPO_ROOT / "packages" / "codekit"),
            str(REPO_ROOT / "packages" / "cli"),
            str(SERVER_ROOT),
            env.get("PYTHONPATH", ""),
        ]
    )

    help_proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--help"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert help_proc.returncode == 0, help_proc.stderr
    assert "--output" in help_proc.stdout
    assert "--markdown" in help_proc.stdout
    assert "--json-only" in help_proc.stdout
    assert "--timeout" in help_proc.stdout

    json_proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--json-only", "--timeout", "5"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert json_proc.returncode == 0, json_proc.stderr
    parsed_stdout = json.loads(json_proc.stdout)
    assert parsed_stdout["live_checks"]["d9_anti_hallucination"]["fabricated_rejection_rate"] == 1.0
    assert parsed_stdout["live_checks"]["security_boundaries"]["unauthorized_success_count"] == 0
    _assert_no_secret_leaks(json_proc.stdout)

    out_json = tmp_path / "public-benchmarks-latest.json"
    out_md = tmp_path / "latest-summary.md"
    files_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--output",
            str(out_json),
            "--markdown",
            str(out_md),
            "--timeout",
            "5",
        ],
        cwd=str(SERVER_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert files_proc.returncode == 0, files_proc.stderr
    assert out_json.is_file()
    assert out_md.is_file()

    disk_json = json.loads(out_json.read_text(encoding="utf-8"))
    disk_md = out_md.read_text(encoding="utf-8")
    assert disk_json["live_checks"]["d9_anti_hallucination"]["fabricated_rejection_rate"] == 1.0
    assert disk_json["live_checks"]["security_boundaries"]["unauthorized_success_count"] == 0
    assert "# InterviewBuddy Public Benchmarks" in disk_md
    _assert_no_secret_leaks(out_json.read_text(encoding="utf-8"))
    _assert_no_secret_leaks(disk_md)
