"""Slice 2A tests: IRT/Elo difficulty-weighted competency, read-time FSRS forgetting decay,
FSRS-4.5 StudyCard scheduling, and FSRS-adaptive delayed retest intervals.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.api.v1.profile import profile as profile_endpoint
from app.domains.assessment.competency import (
    COMPETENCY_MODEL_VERSION,
    compute_skill_retrievability,
    estimate_skill_level_irt_elo,
    recompute_skill_states,
)
from app.domains.learning.loop import compute_adaptive_retest_intervals, schedule_retests
from app.domains.learning.profile_card import build_profile_card
from app.domains.study.curriculum.srs import (
    FSRS_SCHEDULER_VERSION,
    compute_next_srs_state,
    fsrs_difficulty,
    fsrs_retrievability,
)
from app.models import Evidence, LearningTask, Question, Skill, SkillState


def _make_ev(
    *,
    workspace_id: int,
    skill_id: int,
    qid: int,
    score: float,
    max_points: float = 5.0,
    difficulty: int | None = None,
    occurred_at: datetime | None = None,
) -> Evidence:
    ts = occurred_at or datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    meta = {
        "assessed": True,
        "independent": True,
        "assistance": {},
        "assessment_mode": "OFFICIAL",
        "question_id": qid,
        "canonical_question_id": qid,
        "exam_id": 1000 + qid,
        "exam_question_id": 2000 + qid,
        "judge_version": "judge-v2",
        "validation_status": "VALID",
        "qtype": "open",
        "score": score,
        "max_points": max_points,
    }
    if difficulty is not None:
        meta["difficulty"] = difficulty
    return Evidence(
        workspace_id=workspace_id,
        skill_id=skill_id,
        short_code=f"EV-2A-{uuid4().hex[:8]}",
        kind="EXAM_ANSWER",
        title=f"Q{qid}",
        occurred_at=ts,
        created_at=ts,
        meta=meta,
    )


def test_irt_elo_difficulty_weighting_prevents_easy_inflation_and_credits_hard_items() -> None:
    t0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    easy_perfect = [_make_ev(workspace_id=1, skill_id=1, qid=i, score=5.0, difficulty=1, occurred_at=t0) for i in (1, 2, 3)]
    hard_perfect = [_make_ev(workspace_id=1, skill_id=1, qid=i, score=5.0, difficulty=5, occurred_at=t0) for i in (1, 2, 3)]
    assert estimate_skill_level_irt_elo(easy_perfect) == pytest.approx(4.0, abs=0.01)
    assert estimate_skill_level_irt_elo(hard_perfect) == 5.0

    easy_partial = [_make_ev(workspace_id=1, skill_id=1, qid=i, score=3.0, difficulty=1, occurred_at=t0) for i in (1, 2, 3)]
    mid_partial = [_make_ev(workspace_id=1, skill_id=1, qid=i, score=3.0, difficulty=3, occurred_at=t0) for i in (1, 2, 3)]
    hard_partial = [_make_ev(workspace_id=1, skill_id=1, qid=i, score=3.0, difficulty=5, occurred_at=t0) for i in (1, 2, 3)]
    assert estimate_skill_level_irt_elo(easy_partial) < estimate_skill_level_irt_elo(mid_partial) < estimate_skill_level_irt_elo(hard_partial)
    assert estimate_skill_level_irt_elo(mid_partial) == 3.0

    # Zero score on hard item still yields 0.0 (never free bonus for failing)
    hard_zero = [_make_ev(workspace_id=1, skill_id=1, qid=i, score=0.0, difficulty=5, occurred_at=t0) for i in (1, 2, 3)]
    assert estimate_skill_level_irt_elo(hard_zero) == 0.0

    # Mixed difficulties: hard 5/5 outweighs easy 0/5 due to higher difficulty weight
    mixed = [
        _make_ev(workspace_id=1, skill_id=1, qid=1, score=5.0, difficulty=5, occurred_at=t0),
        _make_ev(workspace_id=1, skill_id=1, qid=2, score=5.0, difficulty=5, occurred_at=t0),
        _make_ev(workspace_id=1, skill_id=1, qid=3, score=0.0, difficulty=1, occurred_at=t0),
    ]
    assert estimate_skill_level_irt_elo(mixed) > 4.0  # unweighted mean would be 3.33


def test_irt_elo_relative_recency_decay_prioritizes_recent_improvement() -> None:
    now = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    old = now - timedelta(days=90)  # 2 half-lives ago -> 0.25x weight
    evs = [
        _make_ev(workspace_id=1, skill_id=1, qid=1, score=0.0, difficulty=3, occurred_at=old),
        _make_ev(workspace_id=1, skill_id=1, qid=2, score=5.0, difficulty=3, occurred_at=now),
        _make_ev(workspace_id=1, skill_id=1, qid=3, score=5.0, difficulty=3, occurred_at=now),
    ]
    # Equal-weight mean is 3.33; with 90d decay (w=0.25 vs 1.0+1.0), level = 10/2.25 = 4.44
    assert estimate_skill_level_irt_elo(evs) == pytest.approx(4.44, abs=0.02)


def test_read_time_fsrs_skill_retrievability_decays_stale_skills() -> None:
    t0 = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
    fresh = compute_skill_retrievability(t0, estimated_level=4.0, evidence_coverage=3, now=t0 + timedelta(days=2))
    stale = compute_skill_retrievability(t0, estimated_level=4.0, evidence_coverage=3, now=t0 + timedelta(days=90))
    assert fresh["retrievability"] > 0.95
    assert fresh["needs_refresh"] is False
    assert stale["retrievability"] < 0.85
    assert stale["needs_refresh"] is True
    assert stale["effective_level"] < 4.0


@pytest.mark.asyncio
async def test_recompute_skill_states_loads_question_difficulty_and_surfaces_retrievability_in_profile(
    db_session, test_workspace
) -> None:
    skill = Skill(key=f"s2a-irt-{uuid4().hex[:8]}", name="S2A Distributed Systems")
    db_session.add(skill)
    await db_session.flush()

    qs = [
        Question(
            short_code=f"Q2A-{uuid4().hex[:8]}",
            workspace_id=test_workspace.id,
            skill_id=skill.id,
            title=f"Hard Q{i}",
            topic="distributed",
            qtype="open",
            difficulty=5,
        )
        for i in range(3)
    ]
    db_session.add_all(qs)
    await db_session.flush()

    stale_ts = datetime.now(timezone.utc) - timedelta(days=90)
    # Omit difficulty in meta to verify DB Question.difficulty batch lookup works
    for q in qs:
        db_session.add(
            _make_ev(
                workspace_id=test_workspace.id,
                skill_id=skill.id,
                qid=q.id,
                score=3.0,
                difficulty=None,
                occurred_at=stale_ts,
            )
        )
    await db_session.commit()

    states = await recompute_skill_states(db_session, test_workspace.id)
    st = next(s for s in states if s.skill_id == skill.id)
    assert st.model_version == COMPETENCY_MODEL_VERSION
    assert st.estimated_level == pytest.approx(3.6, abs=0.01)  # 3.0 + 0.50*(5-3)*0.6 = 3.60

    prof = await profile_endpoint(ws=test_workspace, session=db_session)
    dom = next(d for d in prof["domains"] if d["key"] == skill.key)
    assert dom["level"] == pytest.approx(3.6, abs=0.01)
    assert dom["needs_refresh"] is True
    assert dom["effective_level"] < dom["level"]
    assert dom["retrievability"] < 0.85

    card = await build_profile_card(db_session, test_workspace.id)
    assert "→" in card.prompt_text  # stale strength shows forgetting decay arrow


def test_fsrs_scheduler_lapse_penalty_and_spacing_effect() -> None:
    t0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
    assert fsrs_retrievability(0.0, 10.0) == pytest.approx(1.0, abs=1e-6)
    assert fsrs_retrievability(10.0, 10.0) == pytest.approx(0.9, abs=1e-4)
    assert fsrs_difficulty(lapses=3, streak=0) > fsrs_difficulty(lapses=0, streak=3)

    # 1. Lapse-aware: stubborn card (3 lapses) grows strictly slower than clean card (0 lapses)
    clean = compute_next_srs_state(
        stage=2, interval_days=4, streak=2, lapses=0, rating="good",
        now=t0 + timedelta(days=4), last_reviewed_at=t0,
    )
    lapsed = compute_next_srs_state(
        stage=2, interval_days=4, streak=2, lapses=3, rating="good",
        now=t0 + timedelta(days=4), last_reviewed_at=t0,
    )
    assert clean.interval_days > lapsed.interval_days

    # 2. Spacing effect: overdue recall beats on-time recall, which beats early cramming
    early = compute_next_srs_state(
        stage=2, interval_days=4, streak=2, lapses=0, rating="good",
        now=t0 + timedelta(hours=6), last_reviewed_at=t0,
    )
    ontime = compute_next_srs_state(
        stage=2, interval_days=4, streak=2, lapses=0, rating="good",
        now=t0 + timedelta(days=4), last_reviewed_at=t0,
    )
    overdue = compute_next_srs_state(
        stage=2, interval_days=4, streak=2, lapses=0, rating="good",
        now=t0 + timedelta(days=10), last_reviewed_at=t0,
    )
    assert early.interval_days < ontime.interval_days < overdue.interval_days
    assert FSRS_SCHEDULER_VERSION == "fsrs-4.5"


@pytest.mark.asyncio
async def test_adaptive_retest_intervals_tighten_for_weak_and_expand_for_strong_skills(
    db_session, test_workspace
) -> None:
    assert compute_adaptive_retest_intervals(None, prior_failed_retests=0) == (1, 3, 7)
    assert compute_adaptive_retest_intervals(2.0, prior_failed_retests=0) == (1, 2, 5)
    assert compute_adaptive_retest_intervals(3.5, prior_failed_retests=2) == (1, 2, 4)
    assert compute_adaptive_retest_intervals(4.3, prior_failed_retests=0) == (2, 5, 12)

    weak_skill = Skill(key=f"s2a-weak-{uuid4().hex[:8]}", name="Weak Skill")
    db_session.add(weak_skill)
    await db_session.flush()
    db_session.add(
        SkillState(
            workspace_id=test_workspace.id,
            skill_id=weak_skill.id,
            estimated_level=1.8,
            confidence=0.45,
            evidence_coverage=3,
            status=SkillState.STATUS_BELOW_TARGET,
        )
    )
    completed_at = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    task = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=weak_skill.id,
        kind="UNDERSTAND",
        title="Fix weak retrieval grounding",
        status="DONE",
        completed_at=completed_at,
        retest_round=0,
        content={},
    )
    db_session.add(task)
    await db_session.flush()

    retests = await schedule_retests(db_session, task)
    delays = [int((rt.content or {}).get("scheduled_delay_days", 0)) for rt in retests]
    assert delays == [1, 2, 5]
    assert all((rt.content or {}).get("scheduler") == "fsrs-adaptive-v1" for rt in retests)
    persisted = (
        await db_session.scalars(select(LearningTask).where(LearningTask.retest_of == task.id))
    ).all()
    assert len(persisted) == 3


@pytest.mark.asyncio
async def test_competency_difficulty_lookup_enforces_workspace_isolation_and_ignores_bool_qids(
    db_session, test_workspace
) -> None:
    from app.models import Workspace

    other_ws = Workspace(slug=f"other-ws-{uuid4().hex[:8]}", name="Other Tenant")
    skill = Skill(key=f"s2a-iso-{uuid4().hex[:8]}", name="S2A Isolation Skill")
    db_session.add_all([other_ws, skill])
    await db_session.flush()

    # Private difficulty=5 questions in ANOTHER workspace
    foreign_qs = [
        Question(
            short_code=f"FQ-{uuid4().hex[:8]}",
            workspace_id=other_ws.id,
            skill_id=skill.id,
            title=f"Foreign Hard Q{i}",
            topic="distributed",
            qtype="open",
            difficulty=5,
        )
        for i in range(3)
    ]
    db_session.add_all(foreign_qs)
    await db_session.flush()

    # test_workspace evidences reference foreign question IDs with no meta difficulty -> MUST NOT read other_ws difficulty!
    for q in foreign_qs:
        db_session.add(
            _make_ev(
                workspace_id=test_workspace.id,
                skill_id=skill.id,
                qid=q.id,
                score=3.0,
                difficulty=None,
            )
        )
    await db_session.commit()

    states = await recompute_skill_states(db_session, test_workspace.id)
    st = next(s for s in states if s.skill_id == skill.id)
    assert st.estimated_level == pytest.approx(3.0, abs=0.01)  # default difficulty 3, NOT 3.6 from other_ws

    # Boolean question_id=True must NEVER collide with int key 1 in difficulty_by_question
    t0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    ev_bool = _make_ev(workspace_id=1, skill_id=1, qid=1, score=3.0, difficulty=None, occurred_at=t0)
    ev_bool.meta["question_id"] = True
    ev_bool.meta["canonical_question_id"] = True
    assert estimate_skill_level_irt_elo([ev_bool], difficulty_by_question={1: 5.0}) == 3.0


def test_fsrs_hard_interval_respects_max_cap() -> None:
    t0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    tr = compute_next_srs_state(stage=4, interval_days=300, streak=5, lapses=0, rating="hard", now=t0)
    assert tr.interval_days <= 180

