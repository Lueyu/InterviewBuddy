"""Tests for A6: Relevance × Importance × Exponential Time-Decay Memory Ranking."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from rag_test_fakes import DeterministicHashEmbeddingProvider, DeterministicOverlapRerankProvider

from app.ai.memory.long_term import build_memory_context, get_user_memory
from app.ai.memory.long_term.ranking import memory_importance, memory_time_decay, rank_memories_hybrid
from app.ai.rag.providers import reset_default_rag_providers, using_rag_providers
from app.domains.bank.review_memory import load_review_feedback, record_review_feedback
from app.domains.learning.memory import attach_learning_context
from app.domains.study.context_snapshot import project_sources
from app.models import ImportItem, ImportSession, MemoryItem, Project, Skill
from app.models.learning_feedback import LearningGoal


@pytest.fixture(autouse=True)
def _use_deterministic_rag_providers():
    reset_default_rag_providers()
    with using_rag_providers(
        embedder=DeterministicHashEmbeddingProvider(),
        reranker=DeterministicOverlapRerankProvider(),
    ):
        yield
    reset_default_rag_providers()


def test_six_month_old_core_goal_and_relevant_memory_beat_recent_trivial_noise():
    now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
    six_months_ago = now - timedelta(days=180)
    yesterday = now - timedelta(days=1)

    old_goal = MemoryItem(
        id=1,
        workspace_id=1,
        mtype="CareerGoal",
        content="长期目标岗位：冲刺上海 AI Agent 研发工程师（专注 Hybrid RAG 与 Bounded ReAct）",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=six_months_ago,
        extract_confidence=1.0,
    )
    old_relevant_gap = MemoryItem(
        id=2,
        workspace_id=1,
        mtype="KnowledgeGapSignal",
        content="在事务性 Outbox 与 kill -9 崩溃幂等重放题型上曾遗漏唯一键去重",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now - timedelta(days=120),
        extract_confidence=0.95,
    )
    recent_noise = [
        MemoryItem(
            id=10 + i,
            workspace_id=1,
            mtype="Feedback",
            content=f"近期琐碎记录 #{i}：今天语音语速稍微快了一点，停顿自然度还行",
            source="SYSTEM",
            status="ACTIVE",
            freshness="CURRENT",
            confirmed_at=yesterday,
            extract_confidence=0.6,
        )
        for i in range(8)
    ]

    # Identity/durable anchor (`CareerGoal`) decays slowly (>= 0.85 at 180d) and retains higher
    # durability weight than 1-day tactical `Feedback` noise.
    assert memory_time_decay(old_goal, now=now) >= 0.85
    assert memory_importance(old_goal) > memory_importance(recent_noise[0])
    assert (
        memory_importance(old_goal) * memory_time_decay(old_goal, now=now)
        > memory_importance(recent_noise[0]) * memory_time_decay(recent_noise[0], now=now)
    )

    # Colloquial query about crash replay puts `old_relevant_gap` #1 above recall cutoff while all 8
    # recent trivial feedback items stay strictly below `MEMORY_RECALL_MIN_SCORE`.
    from app.ai.memory.long_term.taxonomy import MEMORY_RECALL_MIN_SCORE

    ranked = rank_memories_hybrid(
        [old_goal, old_relevant_gap, *recent_noise],
        "怎么用 Outbox 幂等重放防止进程崩溃重复扣费",
        now=now,
    )
    assert ranked[0][0].id == old_relevant_gap.id
    assert ranked[0][1] >= MEMORY_RECALL_MIN_SCORE
    noise_ids = {n.id for n in recent_noise}
    assert all(score < MEMORY_RECALL_MIN_SCORE for row, score in ranked if row.id in noise_ids)


def test_equal_relevance_prefers_fresher_observation_via_time_decay():
    now = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
    fresh = MemoryItem(
        id=20,
        workspace_id=1,
        mtype="LearningObservation",
        content="在 pgvector HNSW efSearch 调优练习中混淆了召回率与构建耗时",
        source="SYSTEM",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now - timedelta(days=2),
    )
    stale = MemoryItem(
        id=19,
        workspace_id=1,
        mtype="LearningObservation",
        content="在 pgvector HNSW efSearch 调优练习中混淆了召回率与构建耗时",
        source="SYSTEM",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now - timedelta(days=240),
    )
    ranked = rank_memories_hybrid([stale, fresh], "pgvector HNSW efSearch 调优", now=now)
    assert ranked[0][0].id == fresh.id
    assert ranked[0][1] > ranked[1][1]


@pytest.mark.asyncio
async def test_a6_joint_ranking_across_chat_learning_bank_and_project(db_session, test_workspace):
    now = datetime.now(timezone.utc)
    skill = Skill(key=f"a6-rag-{uuid4().hex[:8]}", name=f"A6 Memory Fixture {uuid4().hex[:8]}")
    proj = Project(
        workspace_id=test_workspace.id,
        name="AgentCore",
        repo_url="https://example.invalid/agent",
        owner="",
        repo="",
    )
    imp = ImportSession(short_code=f"A6-{uuid4().hex[:12]}", workspace_id=test_workspace.id, status="REVIEW")
    items = [ImportItem(title=f"草稿 #{i}", suggested_skill_key=skill.key) for i in range(10)]
    imp.items = items
    db_session.add_all([skill, proj, imp])
    await db_session.flush()

    # 1. Learning observations: 6 items for same skill, oldest #0 directly matches goal target_behavior ("RRF 倒数排名融合")
    old_exact_obs = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="LearningObservation",
        content="练习 RRF 倒数排名融合 k=60 时未说明多路分数尺度归一化优势",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now - timedelta(days=60),
        meta={"skill_ids": [skill.id]},
    )
    db_session.add(old_exact_obs)
    await db_session.flush()
    for i in range(6):
        db_session.add(
            MemoryItem(
                workspace_id=test_workspace.id,
                mtype="LearningObservation",
                content=f"近期泛泛记录 #{i}：口头表达条理还可以继续精炼",
                status="ACTIVE",
                freshness="CURRENT",
                confirmed_at=now - timedelta(days=1),
                meta={"skill_ids": [skill.id]},
            )
        )

    goal = LearningGoal(
        workspace_id=test_workspace.id,
        origin_key=uuid4().hex,
        target_behavior="推导并解释混合检索 RRF 倒数排名融合 k=60 的作用",
        origin_refs={"exam_id": 1, "criterion_id": "rrf"},
        skill_ids=[skill.id],
        success_criteria={},
        success_criteria_version="v1",
        evidence_status="VALID",
    )
    db_session.add(goal)
    await db_session.flush()
    refs = await attach_learning_context(db_session, goal)
    assert len(refs) == 5
    assert refs[0]["id"] == old_exact_obs.id

    # 2. Bank review feedback: oldest #0 matches query ("Cross-Encoder 重排延迟"), followed by 9 generic cases
    await record_review_feedback(
        db_session,
        test_workspace.id,
        imp.id,
        items[0].id,
        skill.key,
        "regenerate",
        f"req-0-{uuid4().hex[:6]}",
        "出题必须要求候选人量化 Cross-Encoder 重排 Top-50 到 Top-8 的延迟开销",
    )
    for idx in range(1, 10):
        await record_review_feedback(
            db_session,
            test_workspace.id,
            imp.id,
            items[idx].id,
            skill.key,
            "approve",
            f"req-{idx}-{uuid4().hex[:6]}",
            f"常规排版微调备注 #{idx}：题干标点符号已统一",
        )
    await db_session.flush()

    ranked_cases = await load_review_feedback(
        db_session, test_workspace.id, [skill.key], query="Cross-Encoder 重排延迟"
    )
    assert len(ranked_cases) == 8
    assert "Cross-Encoder" in ranked_cases[0]["feedback"]

    # 3. Project memories: 4 active memories, #0 matches SSRF DNS Rebinding while #1..#3 are generic
    pm_target = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectUnderstanding",
        content="出站网关通过 VettedDialTarget 钉死解析后的 IP 防止 SSRF 与 DNS Rebinding",
        source="SYSTEM",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now - timedelta(days=45),
        meta={"project_id": proj.id, "source_revision": "sha1", "excerpts": []},
    )
    db_session.add(pm_target)
    await db_session.flush()
    for i in range(3):
        db_session.add(
            MemoryItem(
                workspace_id=test_workspace.id,
                mtype="ProjectUnderstanding",
                content=f"静态目录说明 #{i}：前端图标统一使用线性描边组件",
                source="SYSTEM",
                status="ACTIVE",
                freshness="CURRENT",
                confirmed_at=now - timedelta(days=1),
                meta={"project_id": proj.id, "source_revision": "sha1", "excerpts": []},
            )
        )
    await db_session.flush()

    psrc = await project_sources(
        db_session, test_workspace.id, [], proj.id, query="怎么防止内网地址探测与 DNS Rebinding"
    )
    proj_mem_texts = [s["text"] for s in psrc if s["kind"] == "project_memory"]
    assert any("VettedDialTarget" in t for t in proj_mem_texts)

    # 4. C5 build_memory_context + get_user_memory automatically use A6 hybrid ranker
    mem_ctx = await build_memory_context(
        db_session, test_workspace.id, query="RRF 倒数排名融合", project_id=proj.id, max_items=3
    )
    assert mem_ctx and mem_ctx[0]["id"] == old_exact_obs.id
    tool_mem = await get_user_memory(
        db_session, test_workspace.id, query="内网地址探测 SSRF", project_id=proj.id, limit=2
    )
    assert tool_mem["items"][0]["memory_id"] == pm_target.id


def test_single_memory_item_skips_cross_encoder_rerank(monkeypatch):
    """Single-item memory ranking cannot change order and must skip expensive Cross-Encoder pass."""
    from app.ai.memory.long_term import ranking as ranking_mod

    class _FailReranker:
        def rerank_sync(self, query, docs):
            raise AssertionError("Cross-Encoder reranker must not be called for a single memory item")

    monkeypatch.setattr(ranking_mod, "get_rerank_provider", lambda: _FailReranker())
    only = MemoryItem(
        id=99,
        workspace_id=1,
        mtype="ProjectDecision",
        content="用户正在维护 InterviewBuddy AI 工程面试系统。",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=datetime.now(timezone.utc),
    )
    ranked = rank_memories_hybrid([only], "InterviewBuddy TTFT 优化")
    assert len(ranked) == 1 and ranked[0][0].id == 99 and ranked[0][1] > 0.0


def test_off_topic_technical_query_does_not_bleed_career_goal_or_schedule_while_preserving_anchors():
    """Fix C1: Off-topic pure technical queries must not lift unrelated CareerGoal/schedule above recall cutoff."""
    from app.ai.memory.long_term.taxonomy import MEMORY_RECALL_MIN_SCORE

    now = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    career_goal = MemoryItem(
        id=201,
        workspace_id=1,
        mtype="CareerGoal",
        tier=MemoryItem.TIER_LONG_TERM,
        content="长期目标岗位：AI Agent 应用开发工程师 P6 档案，重点冲刺大模型应用架构",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        importance=0.95,
        confirmed_at=now,
        extract_confidence=1.0,
    )
    schedule_pref = MemoryItem(
        id=202,
        workspace_id=1,
        mtype="LearningPreference",
        tier=MemoryItem.TIER_LONG_TERM,
        content="学习时间安排：工作日120分钟、周末180分钟推进复习",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        importance=0.88,
        confirmed_at=now,
        extract_confidence=0.95,
    )
    identity = MemoryItem(
        id=203,
        workspace_id=1,
        mtype="Identity",
        tier=MemoryItem.TIER_CORE,
        content="我是王猎宇，我是这个系统的开发者",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        importance=1.0,
        confirmed_at=now,
        extract_confidence=1.0,
    )
    standing_rule = MemoryItem(
        id=204,
        workspace_id=1,
        mtype="StandingRule",
        tier=MemoryItem.TIER_CORE,
        content="以后回答直接给架构结论，少说客套",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        importance=0.98,
        confirmed_at=now,
        extract_confidence=0.95,
    )

    off_topic_query = "分布式限流多节点怎么做才不超卖？"

    # Multi-memory path: unrelated CareerGoal & schedule stay strictly below MEMORY_RECALL_MIN_SCORE,
    # while strict Identity & StandingRule anchors remain above threshold.
    multi_scores = {
        row.id: score
        for row, score in rank_memories_hybrid(
            [career_goal, schedule_pref, identity, standing_rule],
            off_topic_query,
            now=now,
        )
    }
    assert multi_scores[career_goal.id] < MEMORY_RECALL_MIN_SCORE
    assert multi_scores[schedule_pref.id] < MEMORY_RECALL_MIN_SCORE
    assert multi_scores[identity.id] >= MEMORY_RECALL_MIN_SCORE
    assert multi_scores[standing_rule.id] >= MEMORY_RECALL_MIN_SCORE

    # Single-memory fast path (tok_cov == 0.0): must NOT blindly award 0.55/0.40 to non-anchor memories.
    single_goal_score = rank_memories_hybrid([career_goal], off_topic_query, now=now)[0][1]
    single_sched_score = rank_memories_hybrid([schedule_pref], off_topic_query, now=now)[0][1]
    single_id_score = rank_memories_hybrid([identity], off_topic_query, now=now)[0][1]
    single_rule_score = rank_memories_hybrid([standing_rule], off_topic_query, now=now)[0][1]
    assert single_goal_score < MEMORY_RECALL_MIN_SCORE
    assert single_sched_score < MEMORY_RECALL_MIN_SCORE
    assert single_id_score >= MEMORY_RECALL_MIN_SCORE
    assert single_rule_score >= MEMORY_RECALL_MIN_SCORE

    # Relevant query recalls CareerGoal & LearningPreference cleanly above cutoff.
    on_topic_scores = {
        row.id: score
        for row, score in rank_memories_hybrid(
            [career_goal, schedule_pref],
            "按我的目标岗位和每周学习时间安排制定 AI Agent 复习计划",
            now=now,
        )
    }
    assert on_topic_scores[career_goal.id] >= MEMORY_RECALL_MIN_SCORE
    assert on_topic_scores[schedule_pref.id] >= MEMORY_RECALL_MIN_SCORE
