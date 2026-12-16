"""Generated IDE scaffolds are distinct from visible exhibits and from answers."""
import json

import pytest
from pydantic import ValidationError

from app.domains.assessment.exams.schemas import (
    LIVE_EXAM_FORMAT_EXAMPLES,
    LIVE_EXAM_SYSTEM_PROMPT,
    InterviewExamConfig,
    LiveExamPaperSchema,
    LiveExamQuestionSchema,
    build_live_exam_system_prompt,
)
from app.domains.assessment.exams.validator import validate_and_build_live_question_detailed
from app.domains.assessment.versions import question_snapshot


def _validate(raw, *, live=True):
    return validate_and_build_live_question_detailed(
        raw,
        workspace_id=1,
        skill=None,
        config=InterviewExamConfig(mode="test", source="ai_live", question_mix={"code": 1}),
        model_name="test-model",
        expected_formats=["code"],
        live_generation=live,
    )


def test_code_example_demonstrates_both_fields_and_keeps_the_registered_prefix():
    prompt = build_live_exam_system_prompt({"code": 1, "open": 1})
    assert prompt.startswith(LIVE_EXAM_SYSTEM_PROMPT)
    assert "OPTIONAL FOR `code`" not in prompt
    example = json.loads(prompt.split("match keys and types strictly):\n")[1])
    code, other = LiveExamPaperSchema.model_validate(example).questions
    assert code.format == "code" and code.code_language == "python"
    assert "class SlidingWindowLimiter" in code.starter_code
    assert "class SlidingWindowLimiter" not in (code.code_snippet or "")
    assert other.format == "open" and other.starter_code is None
    assert build_live_exam_system_prompt({"open": 1, "code": 0}) == build_live_exam_system_prompt({"open": 1})


@pytest.mark.parametrize("override", [{}, {"starter_code": None}, {"starter_code": " \r\n\t"}])
def test_both_live_entry_points_require_a_separate_starter_but_legacy_items_remain_readable(override):
    old = dict(LIVE_EXAM_FORMAT_EXAMPLES["code"], code_snippet="class Queue:\n    pass\n\nprint(Queue())")
    old.pop("starter_code", None)
    payload = {**old, **override}
    legacy = LiveExamQuestionSchema.model_validate(payload)
    assert _validate(legacy, live=False).question is not None
    with pytest.raises(ValidationError, match="starter_code"):
        LiveExamPaperSchema.model_validate({"questions": [payload]})
    for item in (payload, legacy):
        invalid = _validate(item)
        assert invalid.question is None and invalid.error_fields == ["starter_code:value_error"]
        assert "starter_code" in invalid.error_message and "Queue" not in invalid.error_message


def test_repaired_starter_survives_snapshot_without_copying_the_exhibit_or_grading_it():
    snippet = "assert q.push(1) is None"
    starter = "class Queue:\n    def push(self, value):\n        pass"
    valid = _validate(dict(LIVE_EXAM_FORMAT_EXAMPLES["code"], code_snippet=snippet, starter_code=starter))
    assert valid.question is not None
    valid.question.id = 9
    snapshot = question_snapshot(valid.question)
    assert snapshot["starter_code"] == starter and snapshot["code_snippet"] == snippet
    assert starter != snapshot["answer_html"]


def test_live_question_validation_does_not_relax_extra_fields():
    item = {**LIVE_EXAM_FORMAT_EXAMPLES["code"], "starter_code": "pass", "unknown": 7}
    with pytest.raises(ValidationError, match="extra_forbidden"):
        LiveExamPaperSchema.model_validate({"questions": [item]})
