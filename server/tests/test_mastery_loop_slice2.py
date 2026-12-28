"""Slice 2 unit & integration tests for Note-linked Pre/Post Mastery Loop, Hake gain & Tutor gap injection."""
from __future__ import annotations

from types import SimpleNamespace
import pytest
from pydantic import ValidationError

from app.ai.harness.context.assembler import compose_context_request
from app.domains.assessment.exams.note_mastery import (
    build_note_phase_prompt_directive,
    compute_hake_gain,
    enforce_exam_timing_guardrail,
    extract_exam_gap_items,
    prepare_note_bound_exam_config,
)
from app.domains.assessment.exams.schemas import InterviewExamConfig
from app.domains.study.mastery_tutor_context import load_study_pane_mastery_context


def test_exam_config_rejects_exam_phase_without_source_note_id() -> None:
    with pytest.raises(ValidationError, match="exam_phase requires source_note_id"):
        InterviewExamConfig(
            mode="test",
            source="ai_live",
            question_types=["open"],
            exam_phase="post",
        )
    with pytest.raises(ValidationError, match="exam_phase requires formal test mode"):
        InterviewExamConfig(
            mode="practice",
            source="ai_live",
            question_types=["open"],
            source_note_id=7,
            exam_phase="post",
        )


def test_exam_timing_guardrail_raises_heavy_open_floor_to_30_minutes() -> None:
    dur, adjusted = enforce_exam_timing_guardrail({"open": 4}, 15)
    assert dur == 30
    assert adjusted is True

    dur2, adjusted2 = enforce_exam_timing_guardrail({"open": 2, "code": 1, "case_proposal": 1}, 20)
    assert dur2 == 30
    assert adjusted2 is True

    dur3, adjusted3 = enforce_exam_timing_guardrail(
        {"single_choice": 1, "multi_choice": 1, "spot_bug": 1, "open": 2}, 25
    )
    assert dur3 == 25
    assert adjusted3 is False


def test_compute_hake_gain_handles_positive_negative_zero_holes_and_full_baseline() -> None:
    # Standard positive gain passing both >=75% and 0 zero-holes
    g, st, passed = compute_hake_gain(20.0, 80.0, zero_rubric_holes=0)
    assert g == 0.75
    assert st == "mastered"
    assert passed is True

    # High score but with a 0-score rubric hole MUST fail closed (not mastered)
    g2, st2, passed2 = compute_hake_gain(20.0, 80.0, zero_rubric_holes=1)
    assert g2 == 0.75
    assert st2 == "in_progress"
    assert passed2 is False

    # Negative gain reported honestly (never clamped to 0)
    g3, st3, passed3 = compute_hake_gain(60.0, 40.0, zero_rubric_holes=0)
    assert g3 == -0.5
    assert st3 == "negative"
    assert passed3 is False

    # Pre == 100% avoids division by zero
    g4, st4, passed4 = compute_hake_gain(100.0, 95.0, zero_rubric_holes=0)
    assert g4 is None
    assert st4 == "baseline_full"
    assert passed4 is True


def test_post_phase_prompt_directive_enforces_unseen_domain_and_anti_collision() -> None:
    pre_dir = build_note_phase_prompt_directive({
        "note_id": 42,
        "note_title": "05A Prefix KV-Cache",
        "exam_phase": "pre",
        "avoid_titles": [],
    })
    assert "PRE-TEST DIAGNOSTIC BASELINE" in pre_dir
    assert "UNSEEN DOMAIN TRANSFER" not in pre_dir

    post_dir = build_note_phase_prompt_directive({
        "note_id": 42,
        "note_title": "05A Prefix KV-Cache",
        "exam_phase": "post",
        "avoid_titles": ["Old stem about RadixAttention"],
    })
    assert "POST-TEST UNSEEN DOMAIN TRANSFER" in post_dir
    assert "STRICT ANTI-COLLISION" in post_dir
    assert "private source filenames" in post_dir


def test_extract_exam_gap_items_identifies_zero_criteria_and_missed_points() -> None:
    eq1 = SimpleNamespace(
        order_no=1,
        frozen_snapshot={
            "title": "Explain KV-Cache invalidation causes",
            "rubric": {
                "criteria": [
                    {"criterion_id": "c1", "title": "Core mechanism"},
                    {"criterion_id": "c2", "title": "Observability & CI guard"},
                ]
            },
        },
        creation_snapshot=None,
        question=None,
        answer=SimpleNamespace(
            verdict="PARTIAL",
            points=2.0,
            max_points=5.0,
            feedback={
                "missed_points": ["Missing miss_reason metric"],
                "critical_errors": [
                    {
                        "error_id": "ce_prefix_mutation",
                        "answer_quotes": ["inject timestamp into system prompt"],
                        "reasoning_summary": "Injecting per-turn timestamp into system prompt destroys prefix KV-Cache",
                    }
                ],
                "criterion_scores": [
                    {"criterion_id": "c1", "score": 3},
                    {"criterion_id": "c2", "score": 0},
                ],
                "advice": "Include hit_rate and TTFT P95 guardrails.",
            },
        ),
    )
    eq2 = SimpleNamespace(
        order_no=2,
        frozen_snapshot={"title": "Correct MCQ"},
        creation_snapshot=None,
        question=None,
        answer=SimpleNamespace(
            verdict="CORRECT",
            points=5.0,
            max_points=5.0,
            feedback={"hit_points": ["All correct"]},
        ),
    )
    exam = SimpleNamespace(id=35, exam_phase="post", questions=[eq2, eq1])
    gaps, zero_holes = extract_exam_gap_items(exam)  # type: ignore[arg-type]
    assert zero_holes == 1
    assert len(gaps) == 1
    assert gaps[0]["order_no"] == 1
    assert gaps[0]["zero_criteria"] == ["Observability & CI guard"]
    assert "Missing miss_reason metric" in gaps[0]["missed_points"]
    assert any("destroys prefix KV-Cache" in c for c in gaps[0]["critical_errors"])


def test_extract_exam_gap_items_counts_zero_holes_beyond_max_items_cap() -> None:
    """P1-1 regression: >8 missed items must still accumulate zero_rubric_holes on later questions."""
    questions = []
    for idx in range(1, 11):
        is_tenth = idx == 10
        questions.append(
            SimpleNamespace(
                order_no=idx,
                frozen_snapshot={"title": f"Q{idx}"},
                creation_snapshot=None,
                question=None,
                answer=SimpleNamespace(
                    verdict="WRONG" if is_tenth else "PARTIAL",
                    points=0.0 if is_tenth else 2.5,
                    max_points=5.0,
                    feedback={"missed_points": [f"gap-{idx}"]},
                ),
            )
        )
    exam = SimpleNamespace(id=99, exam_phase="post", questions=questions)
    gaps, zero_holes = extract_exam_gap_items(exam, max_items=8)  # type: ignore[arg-type]
    assert len(gaps) == 8
    assert zero_holes == 1


@pytest.mark.asyncio
async def test_build_note_mastery_loop_skips_unanswered_overdue_active_and_tracks_retry_wait() -> None:
    """P1-4 regression: unanswered overdue ACTIVE exams must not hijack active_exam; retry-wait counts as active."""
    import datetime as dt
    from app.domains.assessment.exams.note_mastery import build_note_mastery_loop_summary
    from app.models.exam import Exam

    old_overdue_blank = SimpleNamespace(
        id=101,
        title="Stale abandoned pre-test",
        kind=Exam.KIND_BANK,
        exam_phase="pre",
        status=Exam.STATUS_ACTIVE,
        score=None,
        duration_minutes=20,
        interview_config={"mode": "test", "source": "ai_live"},
        active_scoring_run_id=None,
        started_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3),
        completed_at=None,
        questions=[SimpleNamespace(order_no=1, answer=None, frozen_snapshot=None, creation_snapshot=None, question=None)],
    )
    completed_pre = SimpleNamespace(
        id=100,
        title="Completed pre-test",
        kind=Exam.KIND_BANK,
        exam_phase="pre",
        status=Exam.STATUS_COMPLETED,
        score=40.0,
        duration_minutes=25,
        interview_config={"mode": "test", "source": "ai_live"},
        active_scoring_run_id=None,
        started_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1),
        completed_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1),
        questions=[],
    )

    class _FakeScalarResult:
        def __init__(self, items):
            self._items = items

        def all(self):
            return self._items

    class _FakeSession:
        def __init__(self, items):
            self._items = items

        async def scalars(self, _stmt):
            return _FakeScalarResult(self._items)

    summary = await build_note_mastery_loop_summary(_FakeSession([old_overdue_blank, completed_pre]), 1, 7)  # type: ignore[arg-type]
    assert summary["active_exam"] is None
    assert summary["pre_exam"]["exam_id"] == 100
    assert summary["recommended_action"] == "start_post"

    retry_wait = SimpleNamespace(
        id=102,
        title="Scoring retry wait",
        kind=Exam.KIND_BANK,
        exam_phase="post",
        status=Exam.STATUS_SCORING_RETRY_WAIT,
        score=None,
        duration_minutes=25,
        interview_config={"mode": "test", "source": "ai_live"},
        active_scoring_run_id=None,
        started_at=dt.datetime.now(dt.timezone.utc),
        completed_at=None,
        questions=[],
    )
    summary2 = await build_note_mastery_loop_summary(_FakeSession([retry_wait, completed_pre]), 1, 7)  # type: ignore[arg-type]
    assert summary2["active_exam"]["exam_id"] == 102
    assert summary2["active_exam"]["status"] == Exam.STATUS_SCORING_RETRY_WAIT
    assert summary2["recommended_action"] == "resume_exam"


@pytest.mark.asyncio
async def test_prepare_note_bound_exam_config_backfills_domain_skill_and_timing() -> None:
    fake_note = SimpleNamespace(id=7, workspace_id=1, title="05A Prefix KV-Cache", domain_id="memory_long_context")

    class _FakeSession:
        async def scalar(self, _stmt):
            return fake_note

    cfg = InterviewExamConfig(
        mode="test",
        source="ai_live",
        question_mix={"open": 4},
        duration_minutes=15,
        source_note_id=7,
        exam_phase="pre",
    )
    updated, note, eff_dur = await prepare_note_bound_exam_config(
        _FakeSession(), 1, cfg, fallback_count=4, requested_duration=15  # type: ignore[arg-type]
    )
    assert note is fake_note
    assert updated is not None
    assert updated.skill_key == "memory_long_context"
    assert updated.topic == "05A Prefix KV-Cache"
    assert updated.duration_minutes == 30
    assert eff_dur == 30


@pytest.mark.asyncio
async def test_study_pane_mastery_context_and_assembler_injection(monkeypatch) -> None:
    async def _fake_summary(_session, _ws_id, _note_id):
        return {
            "note_id": 7,
            "attempt_count": 2,
            "completed_count": 2,
            "active_exam": None,
            "pre_exam": {"exam_id": 34, "score": 19.4, "phase": "pre"},
            "post_exam": {"exam_id": 35, "score": 55.0, "phase": "post", "zero_rubric_holes": 2},
            "latest_completed_exam": {"exam_id": 35, "score": 55.0, "phase": "post"},
            "hake_gain": 0.4417,
            "hake_status": "in_progress",
            "passed": False,
            "zero_rubric_holes": 2,
            "latest_gaps": [
                {
                    "exam_id": 35,
                    "phase": "post",
                    "order_no": 3,
                    "question_title": "Cache hit drop troubleshooting",
                    "verdict": "PARTIAL",
                    "points": 2.0,
                    "max_points": 5.0,
                    "missed_points": ["Stop-the-bleeding rollback first"],
                    "zero_criteria": ["Observability & CI guard"],
                    "critical_errors": [],
                    "advice": "Use 4-block answer skeleton",
                }
            ],
            "recommended_action": "patch_and_retest",
        }

    monkeypatch.setattr(
        "app.domains.study.mastery_tutor_context.build_note_mastery_loop_summary",
        _fake_summary,
    )
    ctx = await load_study_pane_mastery_context(None, 1, 7)  # type: ignore[arg-type]
    assert ctx is not None
    assert ctx["pre_score"] == 19.4
    assert ctx["post_score"] == 55.0
    assert ctx["zero_rubric_holes"] == 2
    assert "TECH-TUTOR V3 GAP-TARGETED DERIVATION" in ctx["directive"]
    assert "4-block interview answer skeleton" in ctx["directive"]

    # Verify AI-layer assembler attaches mastery_loop strictly as dynamic turn directive
    from app.entrypoints.runtime_assembly import assemble_web_runtime

    assemble_web_runtime()
    turn = {
        "session_id": 12,
        "question": "帮我围绕失分点推演",
        "action": "explain",
        "history": [SimpleNamespace(id=1, role="user", content="帮我围绕失分点推演")],
        "row": SimpleNamespace(id=12, context={}),
        "coach": {},
        "sources": [],
        "active_skills": [],
        "study_context": {"note_id": 7, "note_title": "05A Prefix KV-Cache", "active_section_id": "act-1"},
        "study_mastery_loop": ctx,
        "pack_id": "ai-engineering",
    }
    compose_context_request(turn, {}, "zh-CN")
    pane_dir = turn["request_data"]["turn_directives"]["study_pane_context"]
    assert pane_dir["mastery_loop"]["pre_score"] == 19.4
    assert pane_dir["mastery_loop"]["latest_gaps"][0]["zero_criteria"] == ["Observability & CI guard"]
    assert "TECH-TUTOR V3 GAP-TARGETED DERIVATION" in pane_dir["guidance"]
