"""Database integration tests with a controlled report adapter for voice grounding, sync and recall."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
from sqlalchemy import func, select

from app.ai.harness.context.auto_recall import build_turn_auto_recall
from app.ai.llm.adapter import AgentAdapter, LLMCallResult
from app.domains.assessment.competency import recompute_skill_states
from app.domains.bank.taxonomy import sync_workspace_skills_from_profile
from app.domains.learning.profile_card import build_profile_card
from app.domains.study import voice_mock_workflow as vmw
from app.domains.study.exam_context import load_exam_review_sources, resolve_fallback_exam_review_id
from app.domains.study.voice_mock_grounding import load_voice_grounding_bundle, personalize_agenda_prompt
from app.models import (
    Evidence,
    Exam,
    JdSource,
    KnowledgeDocument,
    KnowledgeLink,
    LearningTask,
    MemoryItem,
    Project,
    ProjectCard,
    StudySession,
)

_FAKE_CFG = {
    "provider": "openai",
    "model": "gpt-4o-mini",
    "api_key": "synthetic-test-key",
    "base_url": "https://example.invalid/v1",
    "source": "byok",
}


def _sample_report_json(*, score: int = 76, skill_key: str = "rag", skill_name: str = "RAG 检索与知识工程") -> str:
    return json.dumps(
        {
            "overall_score": score,
            "readiness_level": "almost_ready" if score >= 70 else "needs_work",
            "executive_summary": "主流程讲清楚了，但缺少线上延迟量化指标与上游熔断降级边界。",
            "dimension_scores": [
                {"key": "depth", "label": "技术原理深度", "score": score, "evidence_quote": "双路召回和父块回填", "analysis": "能讲清检索融合，缺少 RRF 参数取舍。"},
                {"key": "project", "label": "项目实证与量化", "score": max(40, score - 14), "evidence_quote": "优化了检索", "analysis": "缺少优化前后 Recall@5 与 P95 延迟实测数据。"},
                {"key": "tradeoff", "label": "架构权衡与容错", "score": max(45, score - 8), "evidence_quote": "超时降级", "analysis": "需要补充超时预算传递与 429 退避策略。"},
                {"key": "delivery", "label": "口述结构清晰度", "score": min(95, score + 6), "evidence_quote": "先讲结论", "analysis": "结构较稳，建议减少模糊指代。"},
            ],
            "skill_assessments": [
                {
                    "skill_key": skill_key,
                    "skill_name": skill_name,
                    "observed_level": 2.4 if score < 80 else 3.8,
                    "verdict": "WEAK" if score < 80 else "STRONG",
                    "strengths": ["理解 BM25 与向量混合检索基本链路"],
                    "gaps": ["缺少 Recall@5 与 P95 压测量化证据", "未说明向量服务不可用时的降级边界"],
                    "evidence_quote": "双路召回和父块回填",
                }
            ],
            "question_reviews": [
                {
                    "turn_index": 1,
                    "question": "核心项目深挖",
                    "user_answer_summary": "介绍了双路召回与父块回填流程。",
                    "score_10": 6,
                    "verdict": "PARTIAL",
                    "what_worked": ["先讲结论，流程清晰"],
                    "missing_points": ["缺少优化前后指标对比", "未讲个人主导的代码边界"],
                    "interviewer_insight": "面试官需要确认这是你独立推动的工程优化而非背八股。",
                    "improved_answer_90s": "我在 OrderRAG 项目里负责检索链路改造，引入 BM25+向量 RRF 融合和父块回填，并在【待补充你的实测指标】上验证召回提升与降级稳定性。",
                    "evidence_anchors": ["OrderRAG", "RAG 混合检索笔记"],
                }
            ],
            "jd_alignment": {
                "score_pct": score,
                "summary": "与在投 AI Agent 工程师 JD 核心要求贴合度中等偏上，需补齐量化评测。",
                "matched_points": ["熟悉混合检索链路"],
                "gap_points": ["缺少生产可观测与压测指标"],
            },
            "delivery_feedback": [
                {"issue": "个人归因偏弱", "quote": "优化了检索", "fix": "改用「我负责拆解并落地了…」明确个人贡献。"}
            ],
            "coaching_plan": [
                {
                    "priority": 1,
                    "title": "补齐 RAG 召回评估与降级口径",
                    "skill_key": skill_key,
                    "why": "语音面中缺少量化验证与故障降级边界",
                    "action_type": "chat_drill",
                    "suggested_chat_prompt": "请结合我的 RAG 混合检索笔记和 OrderRAG 项目，带我练一遍 90 秒量化回答。",
                    "linked_doc_titles": ["RAG 混合检索笔记"],
                }
            ],
            "memory_signals": [
                {
                    "mtype": "ProjectIssue",
                    "skill_key": skill_key,
                    "project_name": "OrderRAG",
                    "content": "OrderRAG 项目讲述时缺少 Recall@5 与 P95 延迟实测指标支撑",
                    "importance": 0.91,
                }
            ],
        },
        ensure_ascii=False,
    )


async def _seed_workspace_ecosystem(db_session, ws):
    proj = Project(
        workspace_id=ws.id,
        name="OrderRAG",
        repo_url="https://example.invalid/example/order-rag",
        owner="example",
        repo="order-rag",
        meta={"description": "企业级订单检索与 Agent 问答系统"},
    )
    db_session.add(proj)
    await db_session.flush()
    card = ProjectCard(
        workspace_id=ws.id,
        project_id=proj.id,
        card_id=f"card_order_rag_{ws.id}",
        commit_sha="1234567890abcdef",
        repo_name="OrderRAG",
        summary="采用 BM25 + 向量混合检索与父块回填架构",
        card_json={"weak_points": [{"claim": "缺少检索降级阈值与压测 P95 数据"}]},
        coverage_json={"files_read": 12},
        answerability_score=0.62,
        authorship_json={"primary_author": True},
        risks_json=[],
        redaction_report={"redacted_count": 0},
    )
    jd = JdSource(
        workspace_id=ws.id,
        title="高级 AI Agent 工程师",
        company="StarLab",
        role="AI Agent 应用开发工程师",
        level="资深",
        status="active",
        raw_text="负责 RAG 检索优化、工具调用编排与线上稳定性压测。",
        parsed={"requirements": ["精通混合 RAG 检索与重排", "具备线上容错降级与量化评测能力"]},
    )
    doc = KnowledgeDocument(
        workspace_id=ws.id,
        title="RAG 混合检索笔记",
        source_kind="uploaded_file",
        file_name="rag-notes.md",
        file_suffix=".md",
        raw_sha256="a" * 64,
        parsed_markdown="# RAG 混合检索\nRRF k=20 融合 BM25 与向量检索。",
        status=KnowledgeDocument.STATUS_READY,
    )
    db_session.add_all([card, jd, doc])
    await db_session.flush()
    return proj, jd, doc


@pytest.mark.asyncio
async def test_voice_grounding_personalizes_prompts_from_project_jd_and_rag(db_session, test_workspace):
    proj, _jd, doc = await _seed_workspace_ecosystem(db_session, test_workspace)
    bundle = await load_voice_grounding_bundle(db_session, test_workspace)
    assert bundle.target_role == "AI Agent 应用开发工程师"
    assert any(p["id"] == proj.id and p["name"] == "OrderRAG" for p in bundle.projects)
    assert doc.id in bundle.rag_doc_ids
    ctx = bundle.to_interviewer_context()
    assert ctx["projects"][0]["name"] == "OrderRAG"
    assert "RAG 混合检索笔记" in ctx["study_materials"]
    prompt = personalize_agenda_prompt("project_deep_dive", "fallback", bundle)
    assert "OrderRAG" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_quote", [False, True])
async def test_voice_mock_report_evidence_controls_agent_sync(db_session, test_workspace, invalid_quote):
    # Use an explicit domain. An isolated run may not have inherited the legacy seed taxonomy.
    skills = await sync_workspace_skills_from_profile(
        db_session, test_workspace, focus_domains=["RAG 检索与知识工程"],
    )
    proj, _jd, doc = await _seed_workspace_ecosystem(db_session, test_workspace)
    ctx = SimpleNamespace(workspace_id=test_workspace.id, is_owner=True, is_demo=False, pack_id="ai-engineering")

    started = await vmw.run_voice_mock_action("start", db_session, ctx, {"fast_8q": True})
    sess = await db_session.get(StudySession, started["session_id"])
    exam = await db_session.get(Exam, started["exam_id"])
    assert "OrderRAG" in started["interviewer_text"]

    # Build the same record shape used for a completed turn.
    vm = dict(sess.context["voice_mock"])
    vm["valid_qa_count"] = 2
    vm["turn_logs"] = [
        {
            "turn_id": "t1",
            "block_id": "project_deep_dive",
            "title": "OrderRAG 核心深挖",
            "question": started["interviewer_text"],
            "transcript": "我们在 OrderRAG 里做了双路召回和父块回填，先讲结论，做了超时降级，优化了检索。",
            "interviewer_text": "超时降级具体阈值怎么定的？",
        }
    ]
    sess.context = {**sess.context, "voice_mock": vm}
    await db_session.flush()

    await vmw.run_voice_mock_action("finish", db_session, ctx, {"session_id": sess.id})

    response = json.loads(_sample_report_json(score=76, skill_key=skills[0].key))
    if invalid_quote:
        response["delivery_feedback"][0]["quote"] = "我们优化了检索"
    fake_adapter = create_autospec(AgentAdapter, instance=True)
    fake_adapter.complete = AsyncMock(
        return_value=LLMCallResult(
            ok=True,
            content=json.dumps(response, ensure_ascii=False),
            finish_reason="stop",
            usage={"prompt_tokens": 420, "completion_tokens": 310, "total_tokens": 730},
        )
    )
    fake_rag = AsyncMock(
        return_value={
            "results": [
                {
                    "document_id": doc.id,
                    "source_kind": "uploaded_file",
                    "source_id": str(doc.id),
                    "title": doc.title,
                    "excerpt": "RRF k=20 融合 BM25 与向量检索。",
                    "section_path": "混合检索",
                }
            ]
        }
    )

    with (
        patch.object(vmw, "_resolve_llm_cfg_for_ws", AsyncMock(return_value=_FAKE_CFG)),
        patch("app.domains.study.voice_mock_report.AgentAdapter", return_value=fake_adapter),
        patch("app.domains.study.voice_mock_report.retrieve_knowledge_v2", fake_rag),
    ):
        confirmed = await vmw.run_voice_mock_action(
            "confirm_transcript",
            db_session,
            ctx,
            {"session_id": sess.id, "confirmations": []},
        )

    report = confirmed["battle_report"]
    if invalid_quote:
        assert report["degraded_reason"] == "invalid_evidence"
        assert report["tokens_used"] == 730 and report["score"] is None and report["agent_sync"] is None
        for model in (LearningTask, MemoryItem, Evidence, KnowledgeLink):
            assert not await db_session.scalar(select(func.count(model.id)).where(model.workspace_id == test_workspace.id))
        return
    assert report["generation_mode"] == "llm"
    assert "无计费" not in report["cost_summary"]["reason"]
    assert report["overall_score"] == 76
    assert report["tokens_used"] == 730
    assert len(report["dimension_scores"]) >= 4
    assert report["question_reviews"][0]["improved_answer_90s"]
    assert report["rag_references"][0]["doc_id"] == doc.id

    sync_info = report["agent_sync"]
    assert sync_info["synced"] is True
    assert sync_info["memories_synced"] >= 2
    assert sync_info["rag_docs_linked"] >= 1
    assert sync_info["projects_linked"] >= 1
    assert sync_info["tasks_created"] >= 1

    # 1. VOICE_MOCK_ASSESSMENT evidence written while closed-book SkillState remains unpolluted
    voice_evs = (
        await db_session.scalars(
            select(Evidence).where(Evidence.workspace_id == test_workspace.id, Evidence.kind == "VOICE_MOCK_ASSESSMENT")
        )
    ).all()
    assert len(voice_evs) >= 1
    states = await recompute_skill_states(db_session, test_workspace.id)
    assert all(s.evidence_coverage == 0 for s in states)

    # 2. KnowledgeLinks connect synced memories to skill, project, and RAG knowledge_doc
    links = (
        await db_session.scalars(select(KnowledgeLink).where(KnowledgeLink.workspace_id == test_workspace.id))
    ).all()
    dst_kinds = {lnk.dst_kind for lnk in links}
    assert {"skill", "project", "knowledge_doc"}.issubset(dst_kinds)

    # 3. LearningTask created
    tasks = (
        await db_session.scalars(
            select(LearningTask).where(LearningTask.workspace_id == test_workspace.id, LearningTask.source_exam_id == exam.id)
        )
    ).all()
    assert len(tasks) >= 1

    # 4. ProfileCard reflects synced voice mock diagnostics within 1200-token cap
    card = await build_profile_card(db_session, test_workspace.id, pack_id="ai-engineering")
    assert card.token_count <= 1200
    assert any("76/100" in line for line in card.blocks["combat_power"])

    # 5. Auto-Recall surfaces mid-session voice_mock_sync delta + 1-hop links
    from app.domains.study.chat.ports import SqlAlchemyAutoRecallStore

    earlier = datetime.now(timezone.utc) - timedelta(minutes=5)
    recall = await build_turn_auto_recall(
        SqlAlchemyAutoRecallStore(db_session),
        test_workspace.id,
        "帮我针对 RAG 检索和 OrderRAG 项目短板辅导",
        session_created_at=earlier,
    )
    assert any(u.get("kind") == "voice_mock_sync" for u in recall.mid_session_updates)
    assert any(lnk["entity_kind"] in ("knowledge_doc", "project", "skill") for lnk in recall.linked_items)

    # 6. Chat exam review context loads full voice battle report + RAG materials
    resolved_id = await resolve_fallback_exam_review_id(db_session, test_workspace.id, sess.id, "复盘刚才的语音面试并针对性辅导我")
    assert resolved_id == exam.id
    review_sources = await load_exam_review_sources(db_session, test_workspace.id, exam.id)
    assert all(f"#{exam.id}" not in src["label"] for src in review_sources)
    assert any(src["kind"] == "exam_report" and src["id"] == exam.id for src in review_sources)
    kinds = {s["kind"] for s in review_sources}
    assert {"exam_report", "exam_question_assessment", "voice_rag_materials"}.issubset(kinds)

    # 7. Idempotent regenerate_report does NOT duplicate memories or tasks
    mem_count_before = await db_session.scalar(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == test_workspace.id))
    task_count_before = await db_session.scalar(select(func.count(LearningTask.id)).where(LearningTask.workspace_id == test_workspace.id))
    with (
        patch.object(vmw, "_resolve_llm_cfg_for_ws", AsyncMock(return_value=_FAKE_CFG)),
        patch("app.domains.study.voice_mock_report.AgentAdapter", return_value=fake_adapter),
        patch("app.domains.study.voice_mock_report.retrieve_knowledge_v2", fake_rag),
    ):
        regen = await vmw.run_voice_mock_action("regenerate_report", db_session, ctx, {"session_id": sess.id})
    assert regen["battle_report"]["overall_score"] == 76
    mem_count_after = await db_session.scalar(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == test_workspace.id))
    task_count_after = await db_session.scalar(select(func.count(LearningTask.id)).where(LearningTask.workspace_id == test_workspace.id))
    assert mem_count_after == mem_count_before
    assert task_count_after == task_count_before

    # A failed re-evaluation must not replace the graded report while leaving its score behind.
    fake_adapter.complete.return_value = LLMCallResult(
        ok=True, content='{"overall_score":', finish_reason="length", usage={"total_tokens": 3200},
    )
    with (
        patch.object(vmw, "_resolve_llm_cfg_for_ws", AsyncMock(return_value=_FAKE_CFG)),
        patch("app.domains.study.voice_mock_report.AgentAdapter", return_value=fake_adapter),
        patch("app.domains.study.voice_mock_report.retrieve_knowledge_v2", fake_rag),
    ):
        failed = await vmw.run_voice_mock_action("regenerate_report", db_session, ctx, {"session_id": sess.id})
    assert failed["ok"] is False and failed["degraded_reason"] == "truncated"
    assert failed["tokens_used"] == 3200 and "保留" in failed["message"]
    historical = await vmw.build_voice_mock_battle_report(db_session, test_workspace, sess, exam)
    assert historical["overall_score"] == 76 and historical["generation_mode"] == "llm"
    assert exam.summary["voice_battle_report"]["overall_score"] == 76
