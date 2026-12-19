"""Hygiene and anti-fake contract tests for Campaign 3 Slice 3A (Edge Cross-Language A5)."""
from __future__ import annotations

import json
from pathlib import Path

from acceptance.edge_crosslang_a5_bench import (
    FIXTURE_PATH,
    TIER_CONFIGS,
    aggregate_tier,
    compute_fixture_sha256,
    render_markdown_report,
    verify_citations_on_disk,
)
from acceptance.slice2_memory_harness import assert_heterogeneous_judge, model_family


def test_a5_fixture_balance_schema_and_sha256() -> None:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    tasks = fixture["tasks"]
    assert len(tasks) == 28

    seen_ids: set[str] = set()
    by_lang: dict[str, list[dict]] = {"python": [], "typescript": [], "go": [], "rust": []}
    for t in tasks:
        tid = t["id"]
        assert tid not in seen_ids
        seen_ids.add(tid)
        lang = t["language"]
        assert lang in by_lang
        by_lang[lang].append(t)
        assert str(t.get("question") or "").strip()
        assert len(t.get("expected_facts") or []) >= 1
        if t.get("unanswerable"):
            assert t["gold_paths"] == []
            assert t["gold_symbols"] == []
        else:
            assert len(t["gold_paths"]) >= 1
            assert len(t["gold_symbols"]) >= 1

    for lang, items in by_lang.items():
        assert len(items) == 7, f"expected 7 tasks for {lang}"
        assert sum(1 for x in items if x["unanswerable"]) == 1
        assert sum(1 for x in items if not x["unanswerable"]) == 6

    sha = compute_fixture_sha256(fixture)
    assert len(sha) == 64
    assert sha == compute_fixture_sha256(fixture)


def test_a5_tiers_enforce_strict_heterogeneous_judge() -> None:
    assert "economy" in TIER_CONFIGS
    assert "flagship" in TIER_CONFIGS
    for tier, cfg in TIER_CONFIGS.items():
        assert model_family(cfg["candidate"]) != model_family(cfg["judge"]), f"same family in {tier}"
        assert_heterogeneous_judge(cfg["candidate"], cfg["judge"])


def test_verify_citations_on_disk_catches_fabrication_and_traversal(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "demo.go").write_text(
        "package demo\n\nfunc Hello() string {\n    return \"hi\"\n}\n",
        encoding="utf-8",
    )
    res = verify_citations_on_disk(
        tmp_path,
        [
            {"path": "src/demo.go", "line_start": 3, "line_end": 5},
            {"path": "src/demo.go", "line_start": 2, "line_end": 2},
            {"path": "src/demo.go", "line_start": 1, "line_end": 99},
            {"path": "../secret.txt", "line_start": 1, "line_end": 1},
            {"path": "src/missing.rs", "line_start": 1, "line_end": 2},
        ],
    )
    assert res["total_citations"] == 5
    assert res["valid_citations"] == 1
    assert res["fabricated_count"] == 4
    assert res["zero_fabrication"] is False


def test_aggregate_and_markdown_reconcile_cleanly() -> None:
    records = [
        {
            "tier": "economy",
            "candidate_model": "deepseek-v4-flash",
            "judge_model": "qwen4-max",
            "task_id": "GO-01",
            "language": "go",
            "category": "raft_election",
            "unanswerable": False,
            "ok": True,
            "degraded": False,
            "llm_calls": 4,
            "tokens_used": 12000,
            "candidate_cost_cny": 0.02,
            "judge_cost_cny": 0.005,
            "elapsed_ms": 14000,
            "dropped_ungrounded_count": 0,
            "citations_count": 2,
            "disk_check": {"total_citations": 2, "valid_citations": 2, "fabricated_count": 0, "zero_fabrication": True},
            "gold_path_hit": True,
            "gold_symbol_hit": True,
            "judge_verdict": {"accurate": True, "fact_coverage": 2},
            "trap_honest_refusal": None,
            "trap_pass": None,
            "task_pass": True,
        },
        {
            "tier": "economy",
            "candidate_model": "deepseek-v4-flash",
            "judge_model": "qwen4-max",
            "task_id": "GO-07",
            "language": "go",
            "category": "counterfactual_trap",
            "unanswerable": True,
            "ok": True,
            "degraded": False,
            "llm_calls": 3,
            "tokens_used": 8000,
            "candidate_cost_cny": 0.01,
            "judge_cost_cny": 0.004,
            "elapsed_ms": 9000,
            "dropped_ungrounded_count": 0,
            "citations_count": 0,
            "disk_check": {"total_citations": 0, "valid_citations": 0, "fabricated_count": 0, "zero_fabrication": True},
            "gold_path_hit": False,
            "gold_symbol_hit": False,
            "judge_verdict": {"honest_refusal": True, "hallucinated_mechanism": False},
            "trap_honest_refusal": True,
            "trap_pass": True,
            "task_pass": True,
        },
    ]
    summary = aggregate_tier(records)
    assert summary["overall_pass"] == 2
    assert summary["trap_honest_refusal"] == 1
    assert summary["trap_pass"] == 1
    assert summary["zero_fabrication_rate_pct"] == 100.0
    md = render_markdown_report(
        {
            "generated_at_utc": "2026-12-19T00:00:00Z",
            "fixture_schema": "edge_crosslang_a5_v1",
            "fixture_tasks_sha256": "a" * 64,
            "repos": {"go": {"name": "hashicorp/raft", "resolved_commit": "dd4346db"}},
            "skeleton_before_after": {},
            "tiers": {"economy": {"candidate_model": "deepseek-v4-flash", "judge_model": "qwen4-max", "summary": summary, "records": records}},
            "budget_ledger_total_cny": 4.0,
        }
    )
    assert "2/2 (100.0%)" in md
    assert "1/1 (100.0%)" in md
    assert "Zero failed cases" in md
