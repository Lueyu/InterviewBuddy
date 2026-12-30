"""Regression tests for `fb:msg:2986` (`snapshot_id: 29`): exam.create slice scoping and honest selection_scope."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.domains.assessment.plugin import create_exam_wf
from app.models import Exam, ExamQuestion, Question, Skill, StudyNote, Workspace


async def _get_or_create_skill(db_session, key: str, name: str) -> Skill:
    existing = await db_session.scalar(select(Skill).where(Skill.key == key))
    if existing is not None:
        return existing
    skill = Skill(key=key, name=name)
    db_session.add(skill)
    await db_session.flush()
    return skill


def _make_open_question(
    *,
    workspace_id: int | None,
    title: str,
    topic: str,
    skill: Skill,
    tags: list[str] | None = None,
    keywords: str | None = None,
    generation_meta: dict | None = None,
) -> Question:
    return Question(
        short_code=f"FB2986-{uuid4().hex[:10]}",
        workspace_id=workspace_id,
        title=title,
        qtype="open",
        topic=topic,
        skill_id=skill.id,
        skill=skill,
        tags=tags or [],
        keywords=keywords,
        answer_html="<p>CLOSED_BOOK_SECRET_ANSWER</p>",
        rubric={"max_points": 5, "points": [{"title": "SECRET_RUBRIC_POINT"}]},
        generation_meta=generation_meta,
    )


async def _exam_question_ids(db_session, exam_id: int) -> list[int]:
    return list(
        (
            await db_session.scalars(
                select(ExamQuestion.question_id)
                .where(ExamQuestion.exam_id == exam_id)
                .order_by(ExamQuestion.order_no.asc())
            )
        ).all()
    )


@pytest.mark.asyncio
async def test_create_exam_wf_scopes_by_topic_without_generic_padding(db_session, test_workspace):
    agent_skill = await _get_or_create_skill(db_session, "agent", "Agent 编排")
    q_match = _make_open_question(
        workspace_id=test_workspace.id,
        title="TurnFuse 外层物理熔断器的看门狗如何设计",
        topic="harness",
        skill=agent_skill,
        tags=["限流熔断与幂等"],
        keywords="TurnFuse watchdog 熔断",
    )
    q_generic_1 = _make_open_question(
        workspace_id=test_workspace.id,
        title="ReAct 规划循环防死循环机制",
        topic="harness",
        skill=agent_skill,
        tags=["ReAct与编排范式"],
        keywords="ReAct loop",
    )
    q_generic_2 = _make_open_question(
        workspace_id=test_workspace.id,
        title="多 Agent 协作时的上下文隔离边界",
        topic="harness",
        skill=agent_skill,
        tags=["多Agent协作与隔离"],
        keywords="subagent isolation",
    )
    db_session.add_all([q_match, q_generic_1, q_generic_2])
    await db_session.flush()

    res = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {
            "kind": Exam.KIND_FOCUSED,
            "question_count": 5,
            "duration_minutes": 25,
            "topic": "TurnFuse",
        },
    )
    assert res["ok"] is True
    assert res["question_count"] == 1
    assert await _exam_question_ids(db_session, res["exam_id"]) == [q_match.id]

    scope = res["selection_scope"]
    assert scope["scoped"] is True
    assert scope["matched_scope"] is True
    assert scope["generic_fallback_used"] is False
    assert scope["applied_filters"]["topic"] == "TurnFuse"
    assert scope["requested_count"] == 5
    assert scope["matched_count"] == 1
    assert scope["selected_count"] == 1
    assert scope["shortfall"] == 4

    # Closed-book anti-peek: never expose stems, answers, options, or rubrics in creation receipt.
    serialized = str(res)
    assert "TurnFuse 外层物理熔断器的看门狗如何设计" not in serialized
    assert "CLOSED_BOOK_SECRET_ANSWER" not in serialized
    assert "SECRET_RUBRIC_POINT" not in serialized


@pytest.mark.asyncio
async def test_create_exam_wf_scopes_by_tags_requiring_all_tags(db_session, test_workspace):
    agent_skill = await _get_or_create_skill(db_session, "agent", "Agent 编排")
    q_both = _make_open_question(
        workspace_id=test_workspace.id,
        title="分布式熔断与幂等键设计",
        topic="harness",
        skill=agent_skill,
        tags=["限流熔断与幂等", "TurnFuse切片"],
    )
    q_one_tag = _make_open_question(
        workspace_id=test_workspace.id,
        title="普通接口限流策略",
        topic="harness",
        skill=agent_skill,
        tags=["限流熔断与幂等"],
    )
    db_session.add_all([q_both, q_one_tag])
    await db_session.flush()

    res = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {
            "kind": Exam.KIND_FOCUSED,
            "question_count": 3,
            "duration_minutes": 20,
            "tags": ["限流熔断与幂等", "TurnFuse切片"],
        },
    )
    assert res["ok"] is True
    assert res["question_count"] == 1
    assert await _exam_question_ids(db_session, res["exam_id"]) == [q_both.id]
    assert res["selection_scope"]["applied_filters"]["tags"] == ["限流熔断与幂等", "TurnFuse切片"]
    assert res["selection_scope"]["matched_scope"] is True
    assert res["selection_scope"]["generic_fallback_used"] is False


@pytest.mark.asyncio
async def test_create_exam_wf_scopes_by_note_id_and_lesson_code(db_session, test_workspace):
    agent_skill = await _get_or_create_skill(db_session, "agent", "Agent 编排")
    backend_skill = await _get_or_create_skill(db_session, "backend", "后端与推理")

    q_turnfuse = _make_open_question(
        workspace_id=test_workspace.id,
        title="TurnFuse 流静默看门狗与外层总 Token 账本",
        topic="harness",
        skill=agent_skill,
        tags=["Agent循环与防死循环"],
        keywords="TurnFuse watchdog",
    )
    q_unrelated_same_skill = _make_open_question(
        workspace_id=test_workspace.id,
        title="工具 Schema 校验失败自愈提示设计",
        topic="harness",
        skill=agent_skill,
        tags=["工具调用与参数重试"],
        keywords="schema retry",
    )
    q_kv = _make_open_question(
        workspace_id=test_workspace.id,
        title="Prefix KV Cache 失配排查与成本估算",
        topic="infer",
        skill=backend_skill,
        tags=["KV-Cache与推理加速"],
        keywords="kv cache prefix",
    )
    db_session.add_all([q_turnfuse, q_unrelated_same_skill, q_kv])
    await db_session.flush()

    note_turnfuse = StudyNote(
        workspace_id=test_workspace.id,
        title="05B · TurnFuse：外层物理熔断五道闸与保缓存收口（零源码可交互精讲）",
        kind="curriculum",
        domain_id="agent",
    )
    note_l07 = StudyNote(
        workspace_id=test_workspace.id,
        title="推理加速精讲",
        kind="curriculum",
        external_key="bank-tutor-L07",
        domain_id="backend",
    )
    db_session.add_all([note_turnfuse, note_l07])
    await db_session.flush()

    res_note = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {"kind": Exam.KIND_FOCUSED, "question_count": 5, "duration_minutes": 30, "note_id": note_turnfuse.id},
    )
    assert res_note["ok"] is True
    assert await _exam_question_ids(db_session, res_note["exam_id"]) == [q_turnfuse.id]
    created_exam = await db_session.get(Exam, res_note["exam_id"])
    assert created_exam is not None and created_exam.source_note_id == note_turnfuse.id
    assert res_note["selection_scope"]["matched_scope"] is True
    assert res_note["selection_scope"]["applied_filters"]["note_id"] == note_turnfuse.id

    res_l07 = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {"kind": Exam.KIND_FOCUSED, "question_count": 5, "duration_minutes": 25, "note_id": note_l07.id},
    )
    assert res_l07["ok"] is True
    assert await _exam_question_ids(db_session, res_l07["exam_id"]) == [q_kv.id]
    assert res_l07["selection_scope"]["matched_scope"] is True
    assert res_l07["selection_scope"]["applied_filters"]["lesson_code"] == "L07"


@pytest.mark.asyncio
async def test_create_exam_wf_scopes_by_question_ids_and_rejects_practice_only(db_session, test_workspace):
    agent_skill = await _get_or_create_skill(db_session, "agent", "Agent 编排")
    q1 = _make_open_question(
        workspace_id=test_workspace.id,
        title="指定题目一",
        topic="harness",
        skill=agent_skill,
    )
    q2 = _make_open_question(
        workspace_id=test_workspace.id,
        title="未指定题目二",
        topic="harness",
        skill=agent_skill,
    )
    q_practice_only = _make_open_question(
        workspace_id=test_workspace.id,
        title="仅练习题",
        topic="harness",
        skill=agent_skill,
        generation_meta={"assessment_use": "PRACTICE_ONLY"},
    )
    db_session.add_all([q1, q2, q_practice_only])
    await db_session.flush()

    res = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {"kind": "bank", "question_count": 3, "duration_minutes": 20, "question_ids": [q1.id]},
    )
    assert res["ok"] is True
    assert res["question_count"] == 1
    assert await _exam_question_ids(db_session, res["exam_id"]) == [q1.id]
    assert res["selection_scope"]["applied_filters"]["question_ids"] == [q1.id]
    assert res["selection_scope"]["shortfall"] == 2

    res_bad = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {"kind": "bank", "question_count": 1, "duration_minutes": 15, "question_ids": [q_practice_only.id]},
    )
    assert res_bad["ok"] is False
    assert res_bad["error_code"] == "QUESTION_NOT_ELIGIBLE"
    assert res_bad["selection_scope"]["matched_scope"] is False


@pytest.mark.asyncio
async def test_create_exam_wf_unmatched_scope_fails_closed_without_creating_exam(db_session, test_workspace):
    agent_skill = await _get_or_create_skill(db_session, "agent", "Agent 编排")
    q_generic = _make_open_question(
        workspace_id=test_workspace.id,
        title="普通 ReAct 面试题",
        topic="harness",
        skill=agent_skill,
        tags=["ReAct与编排范式"],
    )
    note_unmatched = StudyNote(
        workspace_id=test_workspace.id,
        title="99Z · QuantumFluxTokenizer：虚构课节零题库",
        kind="curriculum",
        domain_id="agent",
    )
    db_session.add_all([q_generic, note_unmatched])
    await db_session.flush()

    for payload in (
        {"kind": Exam.KIND_FOCUSED, "question_count": 5, "topic": "QuantumFluxTokenizer"},
        {"kind": Exam.KIND_FOCUSED, "question_count": 5, "tags": ["不存在的切片标签"]},
        {"kind": Exam.KIND_FOCUSED, "question_count": 5, "note_id": note_unmatched.id},
    ):
        res = await create_exam_wf(db_session, SimpleNamespace(workspace_id=test_workspace.id), payload)
        assert res["ok"] is False
        assert res["error_code"] == "NO_SCOPED_QUESTIONS"
        scope = res["selection_scope"]
        assert scope["scoped"] is True
        assert scope["matched_scope"] is False
        assert scope["generic_fallback_used"] is False
        assert scope["matched_count"] == 0
        assert scope["selected_count"] == 0
        assert res.get("suggestions")

    exams_in_ws = list(
        (await db_session.scalars(select(Exam).where(Exam.workspace_id == test_workspace.id))).all()
    )
    assert exams_in_ws == []


@pytest.mark.asyncio
async def test_create_exam_wf_unfiltered_backward_compatible_reports_honest_scope(db_session, test_workspace):
    agent_skill = await _get_or_create_skill(db_session, "agent", "Agent 编排")
    q1 = _make_open_question(
        workspace_id=test_workspace.id,
        title="通用诊断题一",
        topic="harness",
        skill=agent_skill,
    )
    db_session.add(q1)
    await db_session.flush()

    res = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {"kind": Exam.KIND_DIAGNOSIS, "question_count": 1, "duration_minutes": 15},
    )
    assert res["ok"] is True
    assert res["question_count"] == 1
    scope = res["selection_scope"]
    assert scope["scoped"] is False
    assert scope["matched_scope"] is False
    assert scope["generic_fallback_used"] is False
    assert scope["applied_filters"] == {}
    assert "未指定" in scope["scope_summary"]


@pytest.mark.asyncio
async def test_create_exam_wf_cross_workspace_note_and_question_ids_fail_closed(db_session, test_workspace):
    agent_skill = await _get_or_create_skill(db_session, "agent", "Agent 编排")
    other_ws = Workspace(slug=f"u-other-{uuid4().hex[:8]}", name="Other tenant", is_demo=False)
    db_session.add(other_ws)
    await db_session.flush()

    other_q = _make_open_question(
        workspace_id=other_ws.id,
        title="其他租户私有题目 SECRET_TENANT_STEM",
        topic="harness",
        skill=agent_skill,
    )
    other_note = StudyNote(
        workspace_id=other_ws.id,
        title="其他租户私有讲义 SECRET_TENANT_NOTE",
        kind="curriculum",
        domain_id="agent",
    )
    db_session.add_all([other_q, other_note])
    await db_session.flush()

    res_q = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {"kind": "bank", "question_count": 1, "question_ids": [other_q.id]},
    )
    assert res_q["ok"] is False
    assert res_q["error_code"] == "QUESTION_NOT_FOUND"
    assert "SECRET_TENANT_STEM" not in str(res_q)

    res_n = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {"kind": Exam.KIND_FOCUSED, "question_count": 1, "note_id": other_note.id},
    )
    assert res_n["ok"] is False
    assert res_n["error_code"] == "NOTE_NOT_FOUND"
    assert "SECRET_TENANT_NOTE" not in str(res_n)

    exams_in_ws = list(
        (await db_session.scalars(select(Exam).where(Exam.workspace_id == test_workspace.id))).all()
    )
    assert exams_in_ws == []


@pytest.mark.asyncio
async def test_run_workflow_exam_create_exposes_scoping_end_to_end(db_session, test_workspace):
    agent_skill = await _get_or_create_skill(db_session, "agent", "Agent 编排")
    q_match = _make_open_question(
        workspace_id=test_workspace.id,
        title="TurnFuse 外层总预算与熔断策略",
        topic="harness",
        skill=agent_skill,
        keywords="TurnFuse budget",
    )
    q_other = _make_open_question(
        workspace_id=test_workspace.id,
        title="常规记忆召回排序",
        topic="rag",
        skill=agent_skill,
    )
    db_session.add_all([q_match, q_other])
    await db_session.flush()

    ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=True, channel="web")

    ok_res = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(
            workflow="exam",
            action="create",
            params={"kind": "focused", "question_count": 4, "topic": "TurnFuse"},
        ),
    )
    assert ok_res["ok"] is True
    assert ok_res["question_count"] == 1
    assert ok_res["selection_scope"]["matched_scope"] is True
    assert ok_res["selection_scope"]["generic_fallback_used"] is False

    miss_res = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(
            workflow="exam",
            action="create",
            params={"kind": "focused", "question_count": 4, "topic": "NoSuchSliceXYZ"},
        ),
    )
    assert miss_res["ok"] is False
    assert miss_res["status"] == "error"
    assert miss_res["error_code"] == "NO_SCOPED_QUESTIONS"
    assert miss_res["selection_scope"]["matched_scope"] is False
    assert miss_res["selection_scope"]["generic_fallback_used"] is False
