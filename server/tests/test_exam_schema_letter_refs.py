"""Regression tests for human-readable option letters & 1-based blank refs in live exam schemas."""
from __future__ import annotations

from app.domains.assessment.exams.schemas import (
    LIVE_EXAM_FORMAT_EXAMPLES,
    LIVE_EXAM_SYSTEM_PROMPT,
    build_live_exam_system_prompt,
)


def test_live_exam_examples_use_letters_and_one_based_blanks():
    mc_ref = LIVE_EXAM_FORMAT_EXAMPLES["multi_choice"]["reference_answer"]
    assert "A、B、C" in mc_ref
    assert "0、1、2" not in mc_ref

    fb_ref = LIVE_EXAM_FORMAT_EXAMPLES["fill_blank"]["reference_answer"]
    assert "第 1 空" in fb_ref
    assert "第 2 空" in fb_ref
    assert "空 0" not in fb_ref


def test_choice_prompt_appends_letter_guidance_without_altering_system_prefix():
    for fmt in ("single_choice", "multi_choice", "spot_bug"):
        prompt = build_live_exam_system_prompt({fmt: 1})
        assert prompt.startswith(LIVE_EXAM_SYSTEM_PROMPT)
        assert "uppercase letters (A, B, C" in prompt

    open_only = build_live_exam_system_prompt({"open": 2})
    assert open_only.startswith(LIVE_EXAM_SYSTEM_PROMPT)
    assert "uppercase letters (A, B, C" not in open_only
