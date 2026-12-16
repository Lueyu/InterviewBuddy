"""TDD tests for 4-block <=1200-token ProfileCard builder, empty fallback, cold-start flag, and independent misses."""
from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

import pytest

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.domains.learning.delivery_habits import record_habit_turn_observation
from app.domains.learning.profile_card import (
    EMPTY_BLOCK_FALLBACK,
    MAX_PROFILE_CARD_TOKENS,
    ProfileCard,
    build_profile_card,
)
from app.models import (
    Exam,
    ExamAnswer,
    ExamQuestion,
    JdSource,
    LearningActivity,
    LearningGoal,
    LearningSubmission,
    LearningTask,
    MemoryItem,
    Project,
    ProjectCard,
    Question,
    Skill,
    SkillState,
)


@pytest.mark.asyncio
async def test_profile_card_empty_blocks_and_needs_cold_start(db_session, test_workspace):
    card = await build_profile_card(db_session, test_workspace.id, pack_id="ai-engineering")
    assert isinstance(card, ProfileCard)
    assert card.needs_cold_start is True
    assert card.to_dict()["has_active_project"] is False
    assert card.empty_block_count >= 2
    prompt_text = card.to_prompt_text()
    assert EMPTY_BLOCK_FALLBACK in prompt_text
    assert DEFAULT_TOKEN_COUNTER.count_text(prompt_text).tokens <= MAX_PROFILE_CARD_TOKENS


@pytest.mark.asyncio
async def test_profile_card_respects_1200_token_budget_independent_misses_and_supersede(db_session, test_workspace):
    test_workspace.target_role = "ai_agent_engineer"
    test_workspace.target_level = "P7"

    # Seed JdSources
    for idx in range(5):
        db_session.add(
            JdSource(
                workspace_id=test_workspace.id,
                title=f"Agent Architect JD {idx}",
                company=f"TechCorp {idx}",
                role="ai_agent_engineer",
                level="P7",
                source_type="paste",
                raw_text="要求精通 Multi-Agent 编排、Hybrid RAG 检索引擎、长程上下文与沙盒工具安全边界。",
                parsed={
                    "requirements": [
                        f"精通 Agent 编排与 ReAct 容错机制 {idx}",
                        f"熟悉 Hybrid RAG 与 pgvector 调优 {idx}",
                        f"具备生产级安全沙盒与可观测经验 {idx}",
                        "额外细项不应超出 Top3",
                    ]
                },
                status="active",
            )
        )

    # Seed 8 verbose projects & ProjectCards to test <=1200 token hard compression & <=3 lines/project.
    for p_idx in range(8):
        proj = Project(
            workspace_id=test_workspace.id,
            name=f"Project-{p_idx}-{'X'*20}",
            repo_url=f"https://github.com/test/proj-{p_idx}",
            owner="test",
            repo=f"proj-{p_idx}",
            status="active",
        )
        db_session.add(proj)
        await db_session.flush()
        db_session.add(
            ProjectCard(
                workspace_id=test_workspace.id,
                project_id=proj.id,
                card_id=f"pc-{p_idx}-{uuid4().hex[:6]}",
                schema_version="project-card.v1",
                phase="fast",
                commit_sha=f"sha{p_idx}abcd",
                repo_name=proj.name,
                summary=f"Very long project summary {p_idx}: " + ("分布式检索与异步任务调度系统 " * 8),
                card_json={
                    "decisions": [
                        {"title": f"采用 WAL Outbox 与 HNSW {p_idx}", "provenance": "code_ast"},
                        {"title": f"降级兜底队列 {p_idx}", "provenance": "user_statement"},
                    ],
                    "weak_points": [{"claim": f"缺少全链路压测基准 {p_idx}"}],
                },
                coverage_json={"score": 0.9, "dimensions": []},
                authorship_json={"available": True, "commit_share": 0.9},
                redaction_report={"secrets_redacted_count": 0},
                answerability_score=0.91 if p_idx % 2 == 0 else 0.72,
                risks_json=[{"summary": f"单点风险 {p_idx}"}],
                source="cli",
            )
        )

    # Seed skills + SkillState strengths
    skills = []
    for s_idx, (key, name) in enumerate(
        [
            ("rag_retrieval", "Hybrid RAG"),
            ("agent_harness", "Agent Harness"),
            ("context_caching", "Context Caching"),
            ("sandbox_policy", "Policy Sandbox"),
        ]
    ):
        sk = Skill(key=f"{key}_{uuid4().hex[:4]}", name=name, description=name, dimensions=["depth"])
        db_session.add(sk)
        await db_session.flush()
        skills.append(sk)
        db_session.add(
            SkillState(
                workspace_id=test_workspace.id,
                skill_id=sk.id,
                estimated_level=4 if s_idx < 3 else 2,
                confidence=0.9,
                evidence_coverage=0.85,
                status=SkillState.STATUS_ABOVE_TARGET if s_idx < 3 else SkillState.STATUS_BELOW_TARGET,
            )
        )

    # Seed exams: 1 independent WRONG miss, 1 ASSISTED WRONG (must be excluded!), 1 due RETEST task.
    q_indep = Question(
        short_code=f"Q-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        title="解释 HNSW iterative_scan 为什么缓解过滤零召回",
        qtype="open",
        topic="rag",
        skill_id=skills[0].id,
        difficulty=3,
        source_type="user",
    )
    q_assisted = Question(
        short_code=f"Q-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        title="ASSISTED_HIDDEN_MISS 不应计入独立失分",
        qtype="open",
        topic="agent",
        skill_id=skills[1].id,
        difficulty=2,
        source_type="user",
    )
    db_session.add_all([q_indep, q_assisted])
    await db_session.flush()

    exam_indep = Exam(
        workspace_id=test_workspace.id,
        title="独立模拟测试",
        kind=Exam.KIND_FOCUSED,
        status=Exam.STATUS_COMPLETED,
    )
    exam_assisted = Exam(
        workspace_id=test_workspace.id,
        title="遮住重说提示练习",
        kind=Exam.KIND_FOCUSED,
        status=Exam.STATUS_COMPLETED,
        interview_config={"assistance": "ASSISTED"},
    )
    db_session.add_all([exam_indep, exam_assisted])
    await db_session.flush()

    eq1 = ExamQuestion(
        exam_id=exam_indep.id,
        question_id=q_indep.id,
        order_no=1,
        frozen_snapshot={
            "assessment_mode": "OFFICIAL",
            "independence": {"eligible_for_independent_verification": True},
            "assistance": {},
        },
        creation_snapshot={},
    )
    eq2 = ExamQuestion(exam_id=exam_assisted.id, question_id=q_assisted.id, order_no=1, frozen_snapshot={}, creation_snapshot={})
    db_session.add_all([eq1, eq2])
    await db_session.flush()

    db_session.add_all(
        [
            ExamAnswer(exam_question_id=eq1.id, text_answer="答偏了", points=1.0, max_points=10.0, verdict="WRONG"),
            ExamAnswer(exam_question_id=eq2.id, text_answer="辅助重说", points=2.0, max_points=10.0, verdict="WRONG"),
        ]
    )

    goal = LearningGoal(
        workspace_id=test_workspace.id,
        origin_key=f"goal-{uuid4().hex[:6]}",
        gap_type="missing_concept",
        target_behavior="Retest target",
        success_criteria_version="v1",
        status="ACTIVE",
    )
    db_session.add(goal)
    await db_session.flush()
    act = LearningActivity(
        workspace_id=test_workspace.id,
        goal_id=goal.id,
        kind="PRACTICE",
        title="Covered practice",
        content_version="v1",
    )
    db_session.add(act)
    await db_session.flush()
    db_session.add(
        LearningSubmission(
            workspace_id=test_workspace.id,
            goal_id=goal.id,
            activity_id=act.id,
            revision=1,
            request_key=f"rk-{uuid4().hex[:8]}",
            input_hash=f"ih-{uuid4().hex[:8]}",
            activity_version=1,
            assistance={"mode": "ASSISTED", "independent": False},
            exam_id=exam_assisted.id,
            status="COMPLETED",
        )
    )
    db_session.add(
        LearningTask(
            workspace_id=test_workspace.id,
            skill_id=skills[0].id,
            title="到期复测：HNSW 并发写安全",
            kind=LearningTask.KIND_RETEST,
            due_date=date.today() - timedelta(days=1),
            status=LearningTask.STATUS_PENDING,
        )
    )

    # Seed 3 PinnedActive habits (profile card must cap to max 2)
    for hid, quote in [
        ("no_governing_thought", "就是说我们系统"),
        ("we_instead_of_i", "我们团队做了缓存"),
        ("missing_quant_metrics", "效果明显变好了"),
    ]:
        await record_habit_turn_observation(
            db_session,
            test_workspace.id,
            habit_id=hid,
            session_id=1,
            scenario="project_intro",
            hit=True,
            user_quote=quote,
            user_answer=quote,
            pack_id="ai-engineering",
        )
        await record_habit_turn_observation(
            db_session,
            test_workspace.id,
            habit_id=hid,
            session_id=2,
            scenario="tech_qa",
            hit=True,
            user_quote=quote,
            user_answer=quote,
            pack_id="ai-engineering",
        )

    # Superseded fact vs active user_statement correction
    old_mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="OLD_FACT_MYSQL_ONLY 我们最初只用了 MySQL 全文检索",
        tier="long_term",
        status=MemoryItem.STATUS_SUPERSEDED,
        source="code_ast",
    )
    new_mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="实际线上核心是 pgvector HNSW + BM25 混合检索",
        tier="long_term",
        status=MemoryItem.STATUS_ACTIVE,
        source="user_statement",
    )
    db_session.add_all([old_mem, new_mem])
    await db_session.flush()
    old_mem.superseded_by = new_mem.id
    new_mem.supersedes_id = old_mem.id
    await db_session.commit()

    card = await build_profile_card(db_session, test_workspace.id, pack_id="ai-engineering")
    prompt_text = card.to_prompt_text()
    counted = DEFAULT_TOKEN_COUNTER.count_text(prompt_text).tokens
    assert counted <= MAX_PROFILE_CARD_TOKENS, f"ProfileCard exceeded 1200 tokens: {counted}"
    assert card.token_count == counted
    assert card.needs_cold_start is False
    assert card.empty_block_count == 0

    # Block 1: target focus + JD Top 3
    assert "ai_agent_engineer" in prompt_text and "P7" in prompt_text
    assert len(card.blocks["pinned_habits"]) <= 2

    # Block 2: <= 3 lines per project
    for proj_entry in card.blocks["project_chips"]:
        assert len(proj_entry.splitlines()) <= 3

    # Block 3: independent miss included, ASSISTED miss excluded, due retest included
    assert "HNSW iterative_scan" in prompt_text
    assert "ASSISTED_HIDDEN_MISS" not in prompt_text
    assert "到期复测：HNSW 并发写安全" in prompt_text

    # Superseded fact must NOT leak into profile card
    assert "OLD_FACT_MYSQL_ONLY" not in prompt_text
