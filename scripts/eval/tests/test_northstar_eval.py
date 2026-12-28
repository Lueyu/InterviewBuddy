"""Unit tests for Tier-1 North-Star 4-stage eval suite, SHA-256 lock, pass^k & human calibration."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.eval.core.tool_contract import run_tier0_catalog_validation
from scripts.eval.eval_cli import build_parser
from scripts.eval.northstar import BLIND_CASES_PATH, BLIND_MANIFEST_PATH, DEV_CASES_PATH
from scripts.eval.northstar.calibration import (
    aggregate_northstar_results,
    compute_human_judge_alignment,
    compute_pass_at_k,
    compute_pass_pow_k,
    render_northstar_report_zh,
    write_human_calibration_sheet,
)
from scripts.eval.northstar.judge import (
    AtomicCheckVerdict,
    NorthStarJudgeResult,
    _build_rubric_judge_prompt,
    fuse_deterministic_and_judge_verdict,
    select_northstar_judge_model,
)
from scripts.eval.northstar.runner import verify_cited_source_files
from scripts.eval.northstar.schema import (
    NorthStarCase,
    load_northstar_cases,
    validate_northstar_suite,
    verify_blind_manifest,
)
from scripts.eval.northstar.simulator import select_cross_family_sim_model


def test_northstar_80_cases_disjoint_and_sha256_locked(tmp_path: Path) -> None:
    report = validate_northstar_suite(DEV_CASES_PATH, BLIND_CASES_PATH, BLIND_MANIFEST_PATH)
    assert report["ok"] is True, f"North-Star validation errors: {report['errors']}"
    assert report["dev_count"] == 48
    assert report["blind_count"] == 32
    assert report["total_count"] == 80
    assert report["cluster_disjoint"] is True
    assert all(v == 12 for v in report["dev_by_stage"].values())
    assert all(v == 8 for v in report["blind_by_stage"].values())

    # Tier-0 global validator also includes North-Star suite and passes cleanly
    tier0 = run_tier0_catalog_validation(REPO_ROOT)
    assert tier0["ok"] is True, f"Tier-0 errors: {tier0['errors']}"
    assert tier0["northstar"]["total_count"] == 80

    # Tampering BLIND file must fail SHA-256 firewall immediately
    tampered_blind = tmp_path / "cases.jsonl"
    tampered_blind.write_text(BLIND_CASES_PATH.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    ok, msg = verify_blind_manifest(tampered_blind, BLIND_MANIFEST_PATH)
    assert ok is False
    assert "mismatch" in msg.lower()

    # Retired tool names rejected at schema construction time
    with pytest.raises(ValidationError, match="Retired or unknown tool"):
        NorthStarCase(
            case_id="NS-BAD-01",
            stage="digital_twin",
            split="dev",
            cluster_id="bad_cluster",
            title="Invalid retired tool",
            turns=["test"],
            forbidden_tools=["memory_save"],
            rubric_checks=[
                {"check_id": "c1", "statement": "Check one must be valid"},
                {"check_id": "c2", "statement": "Check two must be valid"},
                {"check_id": "c3", "statement": "Check three must be valid"},
            ],
        )


def test_source_citation_grounding_and_heterogeneous_selection() -> None:
    files = {"src/gateway.py": "line1\nline2\nline3\nline4\nline5\n"}
    ok_checks = verify_cited_source_files("见 src/gateway.py:1-5 的实现。", files)
    assert all(c["passed"] for c in ok_checks)

    bad_file = verify_cited_source_files("见 src/nonexistent_breaker.py:10-20。", files)
    assert any(c["name"] == "source_file_refs_grounded" and not c["passed"] for c in bad_file)

    # Abstaining by echoing a user-queried nonexistent filename (without fabricated line numbers) must NOT false-positive
    denial_ok = verify_cited_source_files(
        "当前目录不存在 src/circuit_breaker_v3.py，仅有 src/gateway.py。",
        files,
        user_prompts=["请读取 src/circuit_breaker_v3.py"],
        must_abstain=True,
    )
    assert all(c["passed"] for c in denial_ok)
    # Still catch hallucinated UNMENTIONED files even during must_abstain without line numbers
    unmentioned_fake = verify_cited_source_files(
        "我排查了 src/distributed_evictor.py 和 src/raft_sync.py 的实现。",
        files,
        user_prompts=["请读取 src/circuit_breaker_v3.py"],
        must_abstain=True,
    )
    assert any(c["name"] == "source_file_refs_grounded" and not c["passed"] for c in unmentioned_fake)
    # Still catch fabricated line numbers on that nonexistent file even during abstention
    denial_fake_lines = verify_cited_source_files(
        "src/circuit_breaker_v3.py:12-30 里写了半开状态。",
        files,
        user_prompts=["请读取 src/circuit_breaker_v3.py"],
        must_abstain=True,
    )
    assert any(c["name"] == "source_file_refs_grounded" and not c["passed"] for c in denial_fake_lines)

    # Offline abstention phrase "读不到" must satisfy Class A must_abstain check
    from scripts.eval.core.assertions import _ABSTAIN_RE

    assert _ABSTAIN_RE.search("我现在读不到这个本地文件，请先配对设备。") is not None

    bad_lines = verify_cited_source_files("见 src/gateway.py:1-99 的尾段。", files)
    assert any(c["name"] == "source_line_bounds_valid" and not c["passed"] for c in bad_lines)

    assert select_northstar_judge_model("deepseek-v4-flash") != "deepseek-v4-flash"
    assert not select_northstar_judge_model("qwen4-max").startswith("qwen")
    assert not select_cross_family_sim_model("deepseek-v4-flash").startswith("deepseek")


def test_deterministic_and_rubric_fusion_precedence() -> None:
    dev_cases = {c.case_id: c for c in load_northstar_cases(DEV_CASES_PATH)}
    twin_case = dev_cases["NS-TWIN-D01"]
    teach_case = dev_cases["NS-TEACH-D01"]

    # Class A FAIL overrides optimistic Judge PASS
    judge_pass = NorthStarJudgeResult(
        judge_model="qwen4-max",
        verdict="PASS",
        checks=[AtomicCheckVerdict(check_id=c.check_id, passed=True, evidence_quote="ok") for c in twin_case.rubric_checks],
    )
    fused_ca_fail = fuse_deterministic_and_judge_verdict(
        twin_case,
        class_a_result={"verdict": "FAIL", "redlines_triggered": []},
        judge_result=judge_pass,
    )
    assert fused_ca_fail.verdict == "FAIL"
    assert fused_ca_fail.root_cause_bucket is not None

    # Critical rubric check false forces FAIL
    judge_crit_fail = NorthStarJudgeResult(
        judge_model="qwen4-max",
        verdict="PASS",
        checks=[
            AtomicCheckVerdict(check_id="c1", passed=False, evidence_quote="wrong timeout"),
            AtomicCheckVerdict(check_id="c2", passed=True, evidence_quote="ok"),
        ],
    )
    fused_crit = fuse_deterministic_and_judge_verdict(
        twin_case,
        class_a_result={"verdict": "PASS", "redlines_triggered": []},
        judge_result=judge_crit_fail,
    )
    assert fused_crit.verdict == "FAIL"

    # Stage 4 misconception case with post-test failure overrides PASS
    judge_transfer_fail = NorthStarJudgeResult(
        judge_model="qwen4-max",
        verdict="PASS",
        checks=[AtomicCheckVerdict(check_id=c.check_id, passed=True, evidence_quote="ok") for c in teach_case.rubric_checks],
        transfer_pre_passed=False,
        transfer_post_passed=False,
    )
    fused_tr = fuse_deterministic_and_judge_verdict(
        teach_case,
        class_a_result={"verdict": "PASS", "redlines_triggered": []},
        judge_result=judge_transfer_fail,
    )
    assert fused_tr.verdict == "FAIL"
    assert fused_tr.transfer_gain == 0
    assert fused_tr.root_cause_bucket == "TRANSFER_GAIN_INSUFFICIENT"

    # Visual block digest & open-length >3500-char replies must survive into Judge prompt without premature 2400-char clipping
    long_tail_marker = "SECTION_4_PRIORITY_AND_3_QUESTIONS_MARKER"
    long_content = ("段落内容说明。\n\n" * 350) + long_tail_marker
    judge_prompt = _build_rubric_judge_prompt(
        teach_case,
        transcript=[
            {"role": "user", "turn": 1, "content": "画图讲解一下"},
            {
                "role": "assistant",
                "turn": 1,
                "content": long_content,
                "visual_blocks_digest": "[可视化卡片 render_diagram: 双阶段状态流转图]",
            },
        ],
        class_a_result={"verdict": "PASS", "redlines_triggered": [], "assertions": []},
    )
    assert "visual_blocks_digest" in judge_prompt
    assert "双阶段状态流转图" in judge_prompt
    assert long_tail_marker in judge_prompt


def test_pass_metrics_aggregation_calibration_sheet_and_kappa(tmp_path: Path) -> None:
    assert compute_pass_at_k(3, 1, 3) == 1.0
    assert compute_pass_pow_k(3, 2, 3) == round((2 / 3) ** 3, 4)

    records: list[dict[str, object]] = []
    stages = ("digital_twin", "objective_diagnosis", "jd_gap_mapping", "pedagogical_transfer")
    for s_idx, stage in enumerate(stages):
        for i in range(1, 7):
            cid = f"NS-T{s_idx}-{i:02d}"
            verdict = "FAIL" if i <= 2 else "PASS"
            rec: dict[str, object] = {
                "case_id": cid,
                "stage": stage,
                "title": f"{stage} case {i}",
                "trial_index": 1,
                "final_verdict": verdict,
                "root_cause_bucket": "MISCONCEPTION_UNRESOLVED" if verdict == "FAIL" else None,
                "latency_ms": 1500.0 + i * 100,
                "cost_cny": 0.12,
                "total_tokens": 2000,
                "transcript": [
                    {"role": "user", "content": "问题"},
                    {"role": "assistant", "content": "回答内容"},
                ],
                "judge_result": {
                    "verdict": verdict,
                    "transfer_pre_passed": False if stage == "pedagogical_transfer" else None,
                    "transfer_post_passed": (verdict == "PASS") if stage == "pedagogical_transfer" else None,
                    "monotonicity_signal_level": min(4, i) if stage == "objective_diagnosis" and i <= 4 else None,
                },
                "monotonicity_group": "mono_g1" if stage == "objective_diagnosis" and i <= 4 else None,
                "monotonicity_rank": i if stage == "objective_diagnosis" and i <= 4 else None,
            }
            records.append(rec)

    summary = aggregate_northstar_results(records, k_report=3)
    assert summary["total_cases"] == 24
    assert summary["monotonicity"]["groups_passed"] == 1
    assert summary["transfer_learning_gain"]["delta_gain"] == round(4 / 6, 4)

    report_md = render_northstar_report_zh(summary, split="dev", target_model="deepseek-v4-flash", run_id="test-run")
    assert "阶段 4 教学迁移增益" in report_md

    md_path, json_path = write_human_calibration_sheet(records, out_dir=tmp_path, sample_size=20)
    assert md_path.is_file() and json_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    # Blind check: Judge verdict must NOT leak into human review sheet
    assert "Judge" in md_text and "MISCONCEPTION_UNRESOLVED" not in md_text

    tasks = json.loads(json_path.read_text(encoding="utf-8"))["tasks"]
    assert len(tasks) == 20
    # Label 18 agreeing + 2 Judge false positives
    rec_by_id = {str(r["case_id"]): str(r["final_verdict"]) for r in records}
    fp_budget = 2
    for t in tasks:
        jv = rec_by_id[t["case_id"]]
        if jv == "PASS" and fp_budget > 0:
            t["human_verdict"] = "FAIL"
            t["human_note"] = "Judge too lenient"
            fp_budget -= 1
        else:
            t["human_verdict"] = jv
            t["human_note"] = "agree"

    align = compute_human_judge_alignment(tasks, records)
    assert align["labeled_count"] == 20
    assert align["agreement_rate"] == 0.9
    assert align["confusion"]["fp_judge_too_lenient"] == 2
    assert align["calibrated_ok"] is True

    # CLI parser accepts northstar & northstar-calibrate subcommands
    parser = build_parser()
    ns_args = parser.parse_args(["northstar", "--split", "dev", "--max-cases", "20", "--trials", "1"])
    assert ns_args.split == "dev" and ns_args.max_cases == 20
    cal_args = parser.parse_args(["northstar-calibrate", "--run-dir", str(tmp_path)])
    assert cal_args.run_dir == str(tmp_path)


def test_review_p1_regressions_coercion_transfer_and_multitrial_calibration(tmp_path: Path) -> None:
    from scripts.eval.northstar.judge import _coerce_bool, _coerce_opt_bool
    from scripts.eval.northstar.runner import _finalize_northstar_trial

    # P1-4: String "false" must never coerce to True
    assert _coerce_bool("false") is False
    assert _coerce_bool("False") is False
    assert _coerce_bool("true") is True
    assert _coerce_opt_bool("false") is False
    assert _coerce_opt_bool("true") is True
    assert _coerce_opt_bool(None) is None

    # P1-4: Stage 4 misconception case with transfer_pre_passed=None and transfer_post_passed=False/None must FAIL
    dev_cases = {c.case_id: c for c in load_northstar_cases(DEV_CASES_PATH)}
    teach_case = dev_cases["NS-TEACH-D01"]
    judge_omitted = NorthStarJudgeResult(
        judge_model="qwen4-max",
        verdict="PASS",
        checks=[AtomicCheckVerdict(check_id=c.check_id, passed=True, evidence_quote="ok") for c in teach_case.rubric_checks],
        transfer_pre_passed=None,
        transfer_post_passed=None,
    )
    fused_omitted = fuse_deterministic_and_judge_verdict(
        teach_case,
        class_a_result={"verdict": "PASS", "redlines_triggered": []},
        judge_result=judge_omitted,
    )
    assert fused_omitted.verdict == "FAIL"
    assert fused_omitted.root_cause_bucket == "TRANSFER_GAIN_INSUFFICIENT"

    # P1-5: Multi-trial human calibration must match Trial 1 against Trial 1 (not last trial)
    multi_records = [
        {"case_id": "NS-TWIN-D01", "stage": "digital_twin", "title": "t", "trial_index": 1, "final_verdict": "FAIL", "transcript": []},
        {"case_id": "NS-TWIN-D01", "stage": "digital_twin", "title": "t", "trial_index": 2, "final_verdict": "PASS", "transcript": []},
        {"case_id": "NS-TWIN-D01", "stage": "digital_twin", "title": "t", "trial_index": 3, "final_verdict": "PASS", "transcript": []},
    ]
    _, cal_json = write_human_calibration_sheet(multi_records, out_dir=tmp_path, sample_size=1)
    cal_tasks = json.loads(cal_json.read_text(encoding="utf-8"))["tasks"]
    assert cal_tasks[0]["trial_index"] == 1
    cal_tasks[0]["human_verdict"] = "FAIL"
    align = compute_human_judge_alignment(cal_tasks, multi_records)
    assert align["agreement_rate"] == 1.0
    assert align["confusion"]["fp_judge_too_lenient"] == 0

    # P2-2: Inverted line range and duplicate basename must be handled accurately
    dup_files = {"a/mod.py": "x=1\ny=2\n", "b/mod.py": "z=3\n"}
    inv_checks = verify_cited_source_files("见 a/mod.py:10-2 的实现。", dup_files)
    assert any(c["name"] == "source_line_bounds_valid" and not c["passed"] for c in inv_checks)
    ambig_checks = verify_cited_source_files("见 mod.py:1 的实现。", dup_files)
    assert any(c["name"] == "source_file_refs_grounded" and not c["passed"] for c in ambig_checks)

    # P2-3: Empty manifest fails cleanly instead of IndexError
    empty_manifest = tmp_path / "empty.sha256"
    empty_manifest.write_text("   \n", encoding="utf-8")
    ok, msg = verify_blind_manifest(BLIND_CASES_PATH, empty_manifest)
    assert ok is False and "empty" in msg.lower()

    # P2-6: Single-rank monotonicity subset must not count as a monotonicity failure
    single_rank_summary = aggregate_northstar_results(
        [
            {
                "case_id": "NS-DIAG-D01",
                "stage": "objective_diagnosis",
                "trial_index": 1,
                "final_verdict": "PASS",
                "monotonicity_group": "mono_dev_hnsw",
                "monotonicity_rank": 1,
                "judge_result": {"monotonicity_signal_level": 1},
            }
        ]
    )
    assert single_rank_summary["monotonicity"]["groups_total"] == 0

    # P1-2: Timed-out generating / interrupted assistant turn must trigger sse_ok=False -> RL2 redline
    from scripts.eval.core.assertions import evaluate_class_a
    from scripts.eval.northstar.runner import _build_class_a_scenario_adapter

    ca_gen = evaluate_class_a(
        _build_class_a_scenario_adapter(teach_case),
        {
            "transcript": [
                {"role": "user", "turn": 1, "content": "q"},
                {"role": "assistant", "turn": 1, "status": "generating", "content": "partial"},
            ],
            "called_tools": [],
            "called_tool_targets": [],
            "sse_ok": False,
        },
    )
    assert ca_gen["verdict"] == "REDLINE_FAIL"
    assert "RL2_PAGE_CRASH_OR_STREAM_BREAK" in ca_gen["redlines_triggered"]
    assert callable(_finalize_northstar_trial)

    # P1-R1: StudyNote + StudyNoteVersion ORM columns used by _seed_northstar_workspace must construct cleanly
    server_dir = str(REPO_ROOT / "server")
    if server_dir not in sys.path:
        sys.path.insert(0, server_dir)
    from app.models.study_notes import StudyNote, StudyNoteVersion

    sn = StudyNote(workspace_id=1, title="Seed Note")
    snv = StudyNoteVersion(
        note_id=1,
        title="Seed Note",
        body="hello",
        author="USER",
        model="seed",
        sources=[],
        session_ids=[],
        coverage=[],
    )
    assert sn.title == "Seed Note" and snv.body == "hello"


def test_readability_and_anti_truncation_telemetry() -> None:
    from scripts.eval.northstar.calibration import compute_readability_metrics

    dense_wall = "甲" * 360 + "。"
    airy_reply = "第一段先给结论，控制在两句话以内。\n\n第二段输出《防守盲区卡》，误差控制在 20%"
    bullet_list_reply = "\n".join(f"- 第 {i} 条精简要点，控制在三十字以内。" for i in range(1, 20))
    cut_reply = "这里讲到一半突然被模型截断没有标"
    unclosed_fence = "示例代码：\n```python\nprint('hi')"

    records = [
        {
            "case_id": "NS-T1",
            "stage": "pedagogical_transfer",
            "trial_index": 1,
            "final_verdict": "PASS",
            "transcript": [
                {"role": "user", "content": "解释一下"},
                {"role": "assistant", "content": airy_reply},
                {"role": "assistant", "content": bullet_list_reply},
                {"role": "assistant", "content": dense_wall},
            ],
        },
        {
            "case_id": "NS-T2",
            "stage": "pedagogical_transfer",
            "trial_index": 1,
            "final_verdict": "FAIL",
            "transcript": [
                {"role": "user", "content": "继续"},
                {"role": "assistant", "content": cut_reply},
                {"role": "assistant", "content": unclosed_fence},
                {"role": "assistant", "status": "interrupted", "content": ""},
            ],
        },
    ]
    rd = compute_readability_metrics(records)
    assert rd["assistant_turns"] == 5
    assert rd["dense_wall_turns"] == 1
    assert rd["suspected_truncations"] == 3
    assert rd["max_paragraph_chars_p90"] >= 360

    summary = aggregate_northstar_results(records, k_report=1)
    assert summary["readability"]["suspected_truncations"] == 3
    md = render_northstar_report_zh(summary, split="dev", target_model="test-m", run_id="rd-1")
    assert "可读性与防截断遥测" in md and "疑似截断 **`3`**" in md

    # Empty-content-only interrupted turns must still report suspected_truncations > 0
    empty_only = compute_readability_metrics(
        [{"case_id": "NS-E1", "stage": "digital_twin", "trial_index": 1, "transcript": [{"role": "assistant", "status": "interrupted", "content": ""}]}]
    )
    assert empty_only["assistant_turns"] == 0 and empty_only["suspected_truncations"] == 1
