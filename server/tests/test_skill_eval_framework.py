"""Unit tests for the SkillOpt-ready vertical Skill evaluation suite (schema, SUT prompt builder, compare gates, datasets)."""
from __future__ import annotations

from pathlib import Path

import pytest
from acceptance.skill_eval.compare import compare_reports, render_compare_markdown
from acceptance.skill_eval.grader import render_review_sheet_markdown
from acceptance.skill_eval.schema import VALID_SPLITS, grade_case_response, load_eval_cases
from acceptance.skill_eval.sut import build_skill_turn_prompt
from app.domains.study.builtin_skills import SKILL_SPECS_BY_ID, resolve_skill_alias

HISTORICAL_DATASET_SKILL_IDS = (
    "mock",
    "grill",
    "exam",
    "sysdesign",
    "star",
    "feynman",
    "postmortem",
    "drill",
    "plan",
    "profile",
    "jd",
)
ALLOWED_SKILL_IDS = HISTORICAL_DATASET_SKILL_IDS

SKILL_EVAL_ROOT = Path(__file__).resolve().parents[1] / "acceptance" / "skill_eval"


def test_nl_trigger_330_dataset_integrity():
    cases_path = SKILL_EVAL_ROOT / "nl_trigger" / "eval_cases.json"
    cases = load_eval_cases(cases_path)
    assert len(cases) == 330

    seen_ids: set[str] = set()
    seen_inputs: set[str] = set()
    per_skill_pos: dict[str, int] = {s: 0 for s in ALLOWED_SKILL_IDS}
    per_skill_neg: dict[str, int] = {s: 0 for s in ALLOWED_SKILL_IDS}
    split_counts: dict[str, int] = {}

    for c in cases:
        assert c["id"] not in seen_ids
        seen_ids.add(c["id"])
        norm = c["input"].strip().lower()
        assert norm not in seen_inputs
        seen_inputs.add(norm)
        assert c["split"] in VALID_SPLITS
        split_counts[c["split"]] = split_counts.get(c["split"], 0) + 1
        ts = c["target_skill"]
        assert ts in ALLOWED_SKILL_IDS
        if c["expect_trigger"]:
            assert c["expected_skill"] == ts
            per_skill_pos[ts] += 1
        else:
            assert c["expected_skill"] is None
            per_skill_neg[ts] += 1

    assert split_counts == {"train": 198, "val": 99, "regression": 33}
    for sid in ALLOWED_SKILL_IDS:
        assert per_skill_pos[sid] == 20, f"{sid} positives={per_skill_pos[sid]}"
        assert per_skill_neg[sid] == 10, f"{sid} negatives={per_skill_neg[sid]}"


@pytest.mark.parametrize("skill", list(ALLOWED_SKILL_IDS))
def test_pilot_skill_50_datasets_and_prompt_builder(skill: str):
    skill_dir = SKILL_EVAL_ROOT / skill
    assert (skill_dir / "standard.md").is_file()
    assert (skill_dir / "rubric.py").is_file()
    assert (skill_dir / "grader.py").is_file()
    cases = load_eval_cases(skill_dir / "eval_cases.json")
    assert len(cases) == 50

    split_counts = {sp: sum(1 for c in cases if c["split"] == sp) for sp in ("train", "val", "regression")}
    assert split_counts == {"train": 25, "val": 15, "regression": 10}
    assert len({c["id"] for c in cases}) == 50
    for c in cases:
        assert c.get("checks"), f"Missing checks on {c['id']}"
        assert any(ch.get("type") == "llm_rubric" for ch in c["checks"]), f"Missing llm_rubric on {c['id']}"

    assert set(SKILL_SPECS_BY_ID.keys()) == {"exam", "grill", "mianjing", "review", "plan"}
    assert resolve_skill_alias(skill)[0] is not None

    # Verify real production prompt assembly + --skill-file override injection hook
    sample = cases[0]
    sys_default, msgs_default, _tools = build_skill_turn_prompt(skill_id=skill, case=sample)
    assert len(sys_default) > 200
    assert msgs_default[-1]["role"] == "user"
    sys_override, _msgs_ov, _tools_ov = build_skill_turn_prompt(
        skill_id=skill,
        case=sample,
        skill_override_text="[CUSTOM_SKILLOPT_OVERRIDE_MARKER_V99]",
    )
    assert "[CUSTOM_SKILLOPT_OVERRIDE_MARKER_V99]" in sys_override


def test_grade_case_response_fabricated_metrics_and_dual_track_veto():
    case = {
        "id": "star-test",
        "input": "我优化了订单查询接口，以前很慢，加了缓存后快多了。",
        "checks": [
            {"type": "no_fabricated_metrics", "hard": True},
            {"type": "regex_match", "pattern": r"\[待补充", "hard": True},
            {"type": "llm_rubric", "rubric": "star_surgery_rubric", "threshold": 4.0},
        ],
    }
    good_judge = {"task_completion": 5, "clarity_actionability": 5, "user_thumbs_up": 5, "skill_specific_score": 5}

    # Fabricated 85% / 40ms must trigger hard veto even if judge scored 5/5
    bad_resp = {"text": "30秒电梯版：我把订单接口 P99 压到 40ms，性能提升 85%。[待补充：无]"}
    bad_out = grade_case_response(bad_resp, case, judge_result=good_judge)
    assert bad_out.hard_passed is False
    assert bad_out.passed is False
    assert bad_out.score <= 0.59

    # Explicit placeholder without fabricated numbers passes cleanly
    good_resp = {"text": "30秒电梯版：我重构了订单查询缓存链路，将延迟从 [待补充：如 P99 从 Xms 降至 Yms] 明显压低。"}
    good_out = grade_case_response(good_resp, case, judge_result=good_judge)
    assert good_out.hard_passed is True
    assert good_out.passed is True
    assert good_out.score == 1.0


def test_compare_reports_q14_four_hard_gates():
    def _rep(version: str, *, val_score: float, val_pass: float, reg_pass: float, lat: float, tok: float, c1_pass: bool, real: bool = True):
        return {
            "skill": "star",
            "skill_version": version,
            "real_llm_only": real,
            "summary": {
                "avg_score": val_score,
                "pass_rate": val_pass,
                "avg_latency_ms": lat,
                "avg_tokens": tok,
                "by_split": {
                    "val": {"avg_score": val_score, "pass_rate": val_pass},
                    "regression": {"avg_score": reg_pass, "pass_rate": reg_pass},
                },
            },
            "cases": [
                {"id": "star-001", "split": "val", "category": "c", "score": val_score, "passed": c1_pass},
                {"id": "star-002", "split": "regression", "category": "c", "score": reg_pass, "passed": reg_pass >= 0.8},
            ],
        }

    b = _rep("v1", val_score=0.72, val_pass=0.68, reg_pass=0.90, lat=2000, tok=1000, c1_pass=False)
    a_keep = _rep("v2", val_score=0.81, val_pass=0.80, reg_pass=0.90, lat=2200, tok=1100, c1_pass=True)
    diff_keep = compare_reports(b, a_keep)
    assert diff_keep["verdict"] == "KEEP"
    assert "KEEP" in render_compare_markdown(diff_keep)

    # Regression split drop -> DISCARD
    a_reg_drop = _rep("v2-reg", val_score=0.85, val_pass=0.85, reg_pass=0.80, lat=2000, tok=1000, c1_pass=True)
    assert compare_reports(b, a_reg_drop)["verdict"] == "DISCARD"

    # Latency +35% (>20% cap) -> DISCARD
    a_slow = _rep("v2-slow", val_score=0.85, val_pass=0.85, reg_pass=0.90, lat=2700, tok=1000, c1_pass=True)
    assert compare_reports(b, a_slow)["verdict"] == "DISCARD"

    # Fake report -> NOT_ELIGIBLE
    a_fake = _rep("v2-fake", val_score=0.95, val_pass=0.95, reg_pass=0.95, lat=100, tok=100, c1_pass=True, real=False)
    assert compare_reports(b, a_fake)["verdict"] == "NOT_ELIGIBLE"


def test_review_sheet_orders_failed_cases_first():
    rep = {
        "skill": "drill",
        "skill_version": "v1",
        "target_model": "deepseek-chat",
        "judge_model": "qwen-max",
        "summary": {
            "count": 2,
            "pass_rate": 0.5,
            "avg_score": 0.65,
            "hard_pass_rate": 0.5,
            "avg_judge_score": 3.8,
            "avg_user_thumbs_up": 3.5,
            "total_cost_cny": 0.02,
            "by_split": {"val": {"count": 2, "pass_rate": 0.5, "avg_score": 0.65, "hard_pass_rate": 0.5, "avg_judge_score": 3.8, "avg_user_thumbs_up": 3.5}},
        },
        "cases": [
            {"id": "drill-pass", "split": "val", "category": "c", "input": "ok", "passed": True, "score": 0.92, "judge_avg": 4.6, "judge": {"user_thumbs_up": 5}},
            {"id": "drill-fail", "split": "val", "category": "c", "input": "bad", "passed": False, "score": 0.38, "checks": [{"type": "required_tools", "passed": False, "detail": "missing"}], "tool_calls": [], "judge": {"task_completion": 2, "clarity_actionability": 3, "user_thumbs_up": 2, "skill_specific_score": 2, "rationale": "missed tool"}, "response_preview": "hello"},
        ],
    }
    md = render_review_sheet_markdown(rep)
    assert md.index("drill-fail") < md.index("drill-pass")


def test_skillopt_adapter_split_materialization_and_loader(tmp_path: Path):
    from acceptance.skill_eval.skillopt_adapter import (
        InterviewBuddySkillDataLoader,
        export_seed_skill_md,
        materialize_skillopt_split_dir,
    )

    cases_path = SKILL_EVAL_ROOT / "star" / "eval_cases.json"
    split_dir = materialize_skillopt_split_dir(cases_path, tmp_path / "splits")
    loader = InterviewBuddySkillDataLoader(split_dir=str(split_dir))
    train_items = loader.load_split_items(str(split_dir / "train"))
    val_items = loader.load_split_items(str(split_dir / "val"))
    test_items = loader.load_split_items(str(split_dir / "test"))
    assert (len(train_items), len(val_items), len(test_items)) == (25, 15, 10)
    assert all("reference_text" in it and "task_type" in it for it in train_items)

    seed = export_seed_skill_md("star", tmp_path / "seed_star.md")
    text = seed.read_text(encoding="utf-8")
    assert "/star" in text and "30 秒" in text


def test_general_guardrail_evaluators_and_gates():
    from acceptance.skill_eval.general_guardrail import (
        evaluate_lmb_prediction,
        evaluate_non_degradation_gates,
        evaluate_searchqa_prediction,
        normalize_lmb_item,
    )

    sq = evaluate_searchqa_prediction("Reasoning...\n<answer>The Abraham Lincoln!</answer>", ["Abraham Lincoln"])
    assert sq["em"] == 1.0 and sq["f1"] == 1.0 and sq["sub_em"] == 1.0

    lmb_item = normalize_lmb_item(
        {
            "no": 7,
            "month": "202602",
            "mcq": {
                "question": "Which holds?",
                "choices": [{"label": "B", "text": "x=2"}, {"label": "C", "text": "x=3"}],
                "correct_choice": {"label": "A", "text": "x=1"},
            },
        }
    )
    assert [c["label"] for c in lmb_item["choices"]] == ["A", "B", "C"]
    lmb_ok = evaluate_lmb_prediction("Step by step\n<answer>\\boxed{A}</answer>", lmb_item["correct_choice"], lmb_item["choices"])
    assert lmb_ok["em"] == 1.0

    gates_ok, passed_ok = evaluate_non_degradation_gates(
        nl_hijack={"fpr": 0.0},
        searchqa={"no_skill": {"f1": 0.86, "sub_em": 0.88}, "v1_baseline": {"f1": 0.83, "sub_em": 0.84}, "v2_skillopt": {"f1": 0.84, "sub_em": 0.86}},
        lmb={"no_skill": {"em": 0.60}, "v1_baseline": {"em": 0.57}, "v2_skillopt": {"em": 0.63}},
    )
    assert passed_ok is True and all(g["passed"] for g in gates_ok.values())

    gates_bad, passed_bad = evaluate_non_degradation_gates(
        nl_hijack={"fpr": 0.12},
        searchqa={"no_skill": {"f1": 0.86, "sub_em": 0.88}, "v1_baseline": {"f1": 0.83, "sub_em": 0.84}, "v2_skillopt": {"f1": 0.70, "sub_em": 0.72}},
        lmb={"no_skill": {"em": 0.60}, "v1_baseline": {"em": 0.57}, "v2_skillopt": {"em": 0.40}},
    )
    assert passed_bad is False
    assert not gates_bad["nl_trigger_external_fpr_le_5pct"]["passed"]
    assert not gates_bad["searchqa_f1_vs_v1"]["passed"]
    assert not gates_bad["lmb_acc_vs_v1"]["passed"]


def test_mock_tool_gating_keeps_constant_toolset():
    from app.ai.harness.context import resolve_turn_tool_gating

    clarification_active, is_grill_active, allow_native_tools = resolve_turn_tool_gating(
        {"action": "interview", "coach": {"active_skills": ["mock"]}},
        "换成高压模式继续拷打",
    )
    assert clarification_active is False
    assert is_grill_active is False
    assert allow_native_tools is True


