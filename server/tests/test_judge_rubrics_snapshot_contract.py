"""Producer-to-consumer contract tests between snapshots.py (PR #620) and judge_rubrics.py."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.ai.rsi.judge_rubrics import (
    _CHAT_JUDGE_SYSTEM,
    _EXAM_GEN_JUDGE_SYSTEM,
    _EXAM_SCORING_JUDGE_SYSTEM,
    ExamGenJudgeResult,
    ExamScoringJudgeResult,
    StudyChatJudgeResult,
    VoiceReportJudgeResult,
)
from app.ai.rsi.online_judge import _rubric_spec_for_kind
from app.ai.rsi.snapshots import (
    build_exam_generation_snapshot,
    build_exam_scoring_snapshot,
    build_study_chat_snapshot,
)


def test_chat_judge_prompt_honors_snapshot_placeholder_and_omission_contract() -> None:
    snap = build_study_chat_snapshot(
        turn={"row": SimpleNamespace(id=101), "sources": []},
        trace={
            "agent_react": {
                "steps": [
                    {
                        "tool": "get_resource",
                        "status": "ok",
                        "round": 1,
                        "result_preview": "已完成查证并纳入本轮推导",
                    }
                    for _ in range(7)
                ]
            }
        },
        content="ok",
        message_id=202,
    )
    assert snap["tool_outputs"][0]["placeholder_preview"] is True
    assert snap["react"]["included_tool_outputs_count"] == 6
    assert snap["react"]["omitted_tool_outputs_count"] == 1

    _, prompt, schema_cls = _rubric_spec_for_kind("study_chat")
    assert prompt == _CHAT_JUDGE_SYSTEM
    assert schema_cls is StudyChatJudgeResult
    for term in (
        "placeholder_preview",
        "omitted_tool_outputs_count",
        "included_tool_outputs_count",
        "hallucination",
        "groundedness",
        "injected_context",
        "reply_truncated",
        "elapsed_ms",
    ):
        assert term in prompt, f"missing {term!r} in _CHAT_JUDGE_SYSTEM"


def test_exam_gen_judge_prompt_honors_truncation_and_objective_rubric_contract() -> None:
    q_mcq = SimpleNamespace(
        qtype="single_choice",
        difficulty="mid",
        title="Which design avoids cascading timeouts?",
        options=["A" * 300, "B", "C", "D"],
        rubric={"max_points": 2, "answer_index": 0, "criteria": ["Select option A"]},
        answer_html="<p>Option A</p>",
    )
    snap = build_exam_generation_snapshot(
        exam_id=11,
        task_id="task-11",
        model="m",
        outcome="completed",
        target_total=4,
        bank_filled_count=0,
        summary={},
        final_questions=[q_mcq, q_mcq, q_mcq, q_mcq],
    )
    assert snap["sample_questions"][0]["options_truncated"] is True
    assert snap["sample_questions"][0]["rubric"]["has_answer_index"] is True
    assert snap["omitted_questions_count"] == 1
    assert "options" in snap["truncated_fields"]
    assert "sample_questions" in snap["truncated_fields"]

    _, prompt, schema_cls = _rubric_spec_for_kind("exam_generation")
    assert prompt == _EXAM_GEN_JUDGE_SYSTEM
    assert schema_cls is ExamGenJudgeResult
    for term in (
        "options_truncated",
        "omitted_questions_count",
        "truncated_fields",
        "format_broken",
        "has_answer_index",
    ):
        assert term in prompt, f"missing {term!r} in _EXAM_GEN_JUDGE_SYSTEM"


def test_exam_scoring_judge_prompt_honors_step_counts_truncation_and_partial_threshold() -> None:
    steps = [
        SimpleNamespace(
            order_no=i + 1,
            input_json={"qtype": "open", "title": f"Q{i + 1}", "submitted_answer": {"text_answer": "ans"}},
            result_json={"points": 2.0, "max_points": 5.0, "verdict": "PARTIAL", "reasoning": "hit key point"},
        )
        for i in range(6)
    ]
    snap = build_exam_scoring_snapshot(
        run_id=31,
        exam_id=12,
        mode="full",
        score=40.0,
        gained_points=12.0,
        total_points=30.0,
        steps=steps,
        max_steps_bytes=700,
    )
    assert snap["total_steps_count"] == 6
    assert snap["included_steps_count"] < snap["total_steps_count"]
    assert snap["omitted_steps_count"] == snap["total_steps_count"] - snap["included_steps_count"]
    assert "step_results" in snap["truncated_fields"]

    snap_details = build_exam_scoring_snapshot(
        run_id=32,
        exam_id=12,
        mode="full",
        score=40.0,
        gained_points=12.0,
        total_points=30.0,
        steps=steps,
        max_steps_bytes=8000,
    )
    assert "step_details" in snap_details["truncated_fields"]

    _, prompt, schema_cls = _rubric_spec_for_kind("exam_scoring")
    assert prompt == _EXAM_SCORING_JUDGE_SYSTEM
    assert schema_cls is ExamScoringJudgeResult
    for term in (
        "gained_points",
        "total_points",
        "total_steps_count",
        "included_steps_count",
        "omitted_steps_count",
        "truncated_fields",
        "step_results",
        "step_details",
        "PARTIAL",
        "WRONG",
        "0.4",
    ):
        assert term in prompt, f"missing {term!r} in _EXAM_SCORING_JUDGE_SYSTEM"


@pytest.mark.parametrize(
    ("schema_cls", "payload"),
    [
        (
            StudyChatJudgeResult,
            {
                "groundedness": 4,
                "tool_efficiency": 4,
                "instruction_following": 4,
                "helpfulness": 4,
                "failure_tags": [],
                "rationale": "ok",
            },
        ),
        (
            ExamGenJudgeResult,
            {
                "clarity": 4,
                "depth": 4,
                "rubric_rigor": 4,
                "failure_tags": [],
                "rationale": "ok",
            },
        ),
        (
            ExamScoringJudgeResult,
            {
                "evidence_alignment": 4,
                "calibration_consistency": 4,
                "failure_tags": [],
                "rationale": "ok",
            },
        ),
        (
            VoiceReportJudgeResult,
            {
                "transcript_grounding": 4,
                "actionable_coaching": 4,
                "diagnostic_depth": 4,
                "failure_tags": [],
                "rationale": "ok",
            },
        ),
    ],
)
def test_judge_result_schemas_remain_strict_extra_forbid(schema_cls, payload: dict) -> None:
    assert schema_cls.model_config.get("extra") == "forbid"
    assert schema_cls.model_validate(payload)
    with pytest.raises(ValidationError):
        schema_cls.model_validate({**payload, "unexpected_field": 1})
