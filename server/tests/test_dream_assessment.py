"""Scored observations flow into review without manufacturing knowledge gaps."""
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.ai.memory.long_term import dreaming
from app.domains.learning.planner import plan_tasks_for_exam
from app.models import Evidence, Exam, ExamAnswer, ExamQuestion, LearningTask, Question, Skill


async def _seed(session, workspace, *, points=1, missed=None, **meta):
    skill = Skill(key="gap-" + uuid4().hex[:12], name="数据库")
    criteria = [{"title": "要点: 隔离", "criterion_id": "c1"}, {"title": "回滚", "criterion_id": "c2"}]
    rubric = {"rubric_version": "rubric-2", "criteria": criteria}
    question = Question(workspace_id=workspace.id, short_code="Q-" + uuid4().hex[:9], skill=skill,
                        title="如何处理异常？", qtype="open", topic="sql", rubric=rubric)
    feedback = {
        "validation_status": "VALID", "missed_points": missed if missed is not None else ["要点: 隔离", "回滚"],
        "advice": "总评混合了两个评分项。" * 32,
        "criterion_scores": [
            {"criterion_id": "c2", "why_not_higher": "没有说明如何回滚。"},
            {"criterion_id": "c1", "why_not_higher": "未说明隔离级别。", "missing_points": ["可重复读"]},
        ],
    }
    answer = ExamAnswer(points=points, max_points=5, verdict="PARTIAL", feedback=feedback,
                        text_answer="需要事务", judge_version="judge-v2")
    eq = ExamQuestion(order_no=1, question=question, answer=answer,
                      frozen_snapshot={"title": question.title, "rubric": rubric, "answer_revision_id": 15})
    exam = Exam(workspace_id=workspace.id, status="COMPLETED", kind="bank_exam", title="事务测评", questions=[eq])
    session.add(exam)
    await session.flush()
    evidence = Evidence(workspace_id=workspace.id, skill_id=skill.id, short_code=f"EV-X{exam.id}-1",
                        kind="EXAM_ANSWER", title="观察", grade="OBSERVED_UNCALIBRATED", support=0,
                        source_ref=f"exam:{exam.id}#q1", meta={"assessment_mode": "OFFICIAL", "assessed": True,
                        "independent": True, "validation_status": "VALID", "exam_id": exam.id,
                        "exam_question_id": eq.id, "question_id": question.id, "score": points, "max_points": 5,
                        "rubric_version": "rubric-2", "answer_revision_id": 15, "judge_version": "judge-v2", **meta})
    session.add(evidence)
    await session.flush()
    return exam, eq, evidence


async def _review(session, ws):
    return await dreaming._phase2_extract_weak_spots(session, ws, date_shanghai="2026-12-15")


@pytest.mark.asyncio
async def test_one_source_per_observation_and_correct_criterion_order(db_session, test_workspace):
    exam, eq, evidence = await _seed(db_session, test_workspace, missed=[{"title": "隔离"}, "回滚"])
    tasks = await plan_tasks_for_exam(db_session, test_workspace.id, exam)
    assert "未说明隔离级别。" in tasks[0].why and "没有说明如何回滚。" in tasks[1].why
    assert all("总评" not in task.why and f"考试 {exam.id}" not in task.why for task in tasks)
    spots, batch = await _review(db_session, test_workspace)
    assert len(spots) == 1 and spots[0]["title"] == "隔离"
    assert spots[0]["evidence_ref"] == evidence.short_code
    assert "未说明隔离级别。" in spots[0]["detail"] and "总评" not in str(spots)
    assert len(batch) == 2 and "未说明隔离级别。" in batch[0]["content"]
    assert "要点:" not in batch[0]["content"] and "回滚" not in batch[0]["content"]
    report = await dreaming.run_workspace_dream(db_session, test_workspace, force=True)
    from app.ai.harness.tools import approve_tool_invocation
    await approve_tool_invocation(db_session, test_workspace.id, report["tool_invocation_id"], channel="web")
    task = await db_session.scalar(select(LearningTask).where(
        LearningTask.workspace_id == test_workspace.id, LearningTask.kind == "RETEST"))
    assert task.source_exam_question_id == eq.id and task.source_evidence_id == evidence.id
    assert task.source_criterion == "要点: 隔离" and "未说明隔离级别。" in task.why
    assert task.content["observation"]["criterion_id"] == "c1"
    assert task.content["observation"]["rubric_version"] == "rubric-2"
    assert task.content["observation"]["answer_revision_id"] == 15


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    {"independent": False}, {"assessed": False}, {"assessment_mode": "PRACTICE"},
    {"rubric_version": "old"}, {"answer_revision_id": 16}, {"score": 2}, {"judge_version": "unknown"},
    {"points": None}, {"validation_status": "INVALID"}, {"exam_question_id": -1}, {"question_id": -1},
    {"missed": []}, {"missed": "malformed"}, {"missed": [{"unknown": "item"}]},
])
async def test_ineligible_or_unlabelled_answer_is_not_a_gap(db_session, test_workspace, invalid):
    await _seed(db_session, test_workspace, **invalid)
    assert await _review(db_session, test_workspace) == ([], [])


@pytest.mark.asyncio
async def test_unsupported_claim_is_not_assessment_evidence(db_session, test_workspace):
    db_session.add(Evidence(workspace_id=test_workspace.id, short_code="claim", title="我认为不擅长并发",
                            grade="LOW", support=-1, kind="CLAIM", source_ref="manual"))
    await db_session.flush()
    assert await _review(db_session, test_workspace) == ([], [])


@pytest.mark.asyncio
async def test_disputed_source_between_review_and_approval_invalidates_the_batch(db_session, test_workspace):
    from fastapi import HTTPException

    from app.ai.harness.tools.registry import AgentToolContext
    from app.models import MemoryItem

    _, _, evidence = await _seed(db_session, test_workspace)
    _, batch = await _review(db_session, test_workspace)
    assert len(batch) == 2
    evidence.meta = {**evidence.meta, "assessed": False}
    await db_session.flush()
    with pytest.raises(HTTPException) as error:
        await dreaming._apply_batch_and_audit(
            db_session, AgentToolContext(workspace_id=test_workspace.id), batch, risk_tier="T2",
            summary="复测", target_ref="review", run_id="test",
        )
    assert error.value.status_code == 409
    for model in (LearningTask, MemoryItem):
        assert not await db_session.scalar(select(model.id).where(model.workspace_id == test_workspace.id))


@pytest.mark.asyncio
async def test_newer_correct_attempt_suppresses_earlier_gap_for_same_question(db_session, test_workspace):
    _, first, _ = await _seed(db_session, test_workspace)
    _, second, _ = await _seed(db_session, test_workspace)
    second.question.canonical_question_id = first.question.id
    second.answer.verdict = "CORRECT"
    await db_session.flush()
    assert await _review(db_session, test_workspace) == ([], [])


@pytest.mark.asyncio
async def test_retracted_observation_cannot_be_regenerated_or_replayed(db_session, test_workspace):
    from fastapi import HTTPException

    from app.ai.harness.tools.registry import AgentToolContext
    from app.domains.config_control.audit import undo_config_audit

    await _seed(db_session, test_workspace)
    _, batch = await _review(db_session, test_workspace)
    ctx = AgentToolContext(workspace_id=test_workspace.id)

    async def apply():
        return await dreaming._apply_batch_and_audit(
            db_session, ctx, batch, risk_tier="T1", summary="整理", target_ref="review", run_id="day1",
        )

    audit, count = await apply()
    assert count == 2
    _, next_day = await dreaming._phase2_extract_weak_spots(db_session, test_workspace, date_shanghai="2026-12-16")
    assert next_day == []
    await undo_config_audit(db_session, test_workspace, audit, is_owner=True)
    assert await _review(db_session, test_workspace) == ([], [])
    with pytest.raises(HTTPException) as reason:
        await apply()
    assert reason.value.status_code == 409
    # A different attempt with its own source is still reviewable.
    _, eq, _ = await _seed(db_session, test_workspace)
    gaps, fresh = await _review(db_session, test_workspace)
    assert len(gaps) == 1 and gaps[0]["source_exam_question_id"] == eq.id and len(fresh) == 2
