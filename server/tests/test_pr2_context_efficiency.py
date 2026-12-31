"""PR 2 regression tests: exam single-question dedup, routing narrowing, short-reply memory gate, Z4 48h anchor, and chat product feedback."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.ai.harness.context.assembler import compose_context_request
from app.ai.harness.routing import parse_prompt_shared
from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.generic.resource_tools import (
    ProposeResourceChangeArgs,
    QueryResourcesArgs,
    propose_resource_change_tool,
    query_resources_tool,
)
from app.ai.harness.tools.prompts import agent_tools_prompt
from app.ai.memory.long_term.budget_assembler import build_layered_memory_context
from app.ai.memory.long_term.short_reply_gate import should_skip_semantic_memory_recall
from app.domains.assessment.plugin import get_exam_res
from app.domains.study.chat.recent_anchor import format_recent_study_anchor_hint, load_recent_study_anchor
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.models import Exam, ExamQuestion, MemoryItem, Question, Skill, StudyNote, StudyNoteVersion
from app.models.eval import EvalFeedbackSnapshot


@pytest.mark.asyncio
async def test_get_exam_res_omits_redundant_overview_on_single_question_fetch(db_session, test_workspace) -> None:
    skill = Skill(key="state_memory", name="状态管理与 Memory")
    db_session.add(skill)
    await db_session.flush()
    q1 = Question(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="Q1",
        topic="状态管理",
        qtype="short_answer",
        difficulty=3,
        short_code="EX-Q1",
        rubric={"max_points": 10},
    )
    q2 = Question(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="Q2",
        topic="状态管理",
        qtype="short_answer",
        difficulty=3,
        short_code="EX-Q2",
        rubric={"max_points": 10},
    )
    db_session.add_all([q1, q2])
    await db_session.flush()

    exam = Exam(
        workspace_id=test_workspace.id,
        title="阶段诊断试卷",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        score=76.5,
        duration_minutes=45,
        completed_at=datetime.now(timezone.utc),
        summary={"overall": {"weak": ["状态管理与 Memory"]}},
    )
    db_session.add(exam)
    await db_session.flush()
    db_session.add_all([
        ExamQuestion(exam_id=exam.id, question_id=q1.id, order_no=1, creation_snapshot={"title": "Q1", "qtype": "short_answer"}),
        ExamQuestion(exam_id=exam.id, question_id=q2.id, order_no=2, creation_snapshot={"title": "Q2", "qtype": "short_answer"}),
    ])
    await db_session.flush()

    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")
    full_overview = await get_exam_res(db_session, ctx, str(exam.id))
    assert full_overview is not None
    assert "questions" in full_overview  # overview summary list preserved on full exam fetch
    assert full_overview["question"]["order_no"] == 1
    assert "hint" in full_overview

    single_q = await get_exam_res(db_session, ctx, f"{exam.id}:2")
    assert single_q is not None
    assert single_q["exam_id"] == exam.id
    assert single_q["question"]["order_no"] == 2
    assert single_q["user_answer_provenance"] == "user_statement"
    assert single_q["question_count"] == 2
    # Must NOT duplicate the full overview `questions` list or `summary` blob on single-question fetch
    assert "questions" not in single_q
    assert "summary" not in single_q


def test_routing_narrowed_buqiang_and_library_question_lookup() -> None:
    exam_review = parse_prompt_shared("优先补强域「状态管理与 Memory」，请结合这道错题帮我复盘")
    assert exam_review["role"] == "coach"
    assert exam_review["action"] == "explain"

    proj_improve = parse_prompt_shared("帮我做一次项目补强，梳理并发竞态修复方案")
    assert proj_improve["role"] == "resume"
    assert proj_improve["action"] == "improve"

    lib_questions = parse_prompt_shared("资料库里和今天有关的面试题也给我发一下")
    assert lib_questions["role"] == "collect"
    assert lib_questions["intent"] == "questions"
    assert lib_questions["action"] == "explain"


@pytest.mark.asyncio
async def test_short_reply_gate_skips_pgvector_while_keeping_core_memories(
    db_session, test_workspace, monkeypatch
) -> None:
    for q in ("不会", "可以", "确认更新", "AD", "1.不会 2.变成5gb", "好的！", "continue"):
        assert should_skip_semantic_memory_recall(q) is True, f"Expected skip for {q!r}"
    for q in (
        "为什么 KV Cache 会失效？", "RAG 召回慢怎么办", "1. 为什么我的项目要用 Redis？",
        "外层闸门是哪个模块", "1.讲讲RAG", "1.聊聊KV", "1.查下SQL", "1.看看MCP",
    ):
        assert should_skip_semantic_memory_recall(q) is False, f"Must NOT skip for {q!r}"

    # Seam test through `_build_memory_recall_query` & `_fetch_turn_memory` on a named multi-turn session
    from app.domains.study.chat.turn_memory import _build_memory_recall_query, _fetch_turn_memory

    named_row = SimpleNamespace(id=99, workspace_id=test_workspace.id, title="05B TurnFuse 外层熔断", context={"topic": "TurnFuse", "skill_ids": []})
    prior_user = SimpleNamespace(role="user", content="请结合我的项目讲下 TurnFuse 为什么这样设计")
    turn_plain = {
        "question": "1.不会 2.变成5gb",
        "row": named_row,
        "coach": {},
        "history": [SimpleNamespace(role="user", content="1.不会 2.变成5gb"), prior_user],
        "project_id": None,
    }
    assert _build_memory_recall_query(turn_plain) == "1.不会 2.变成5gb"
    # With media/attachment, enrichment MUST remain active (not skipped)
    turn_with_media = {**turn_plain, "question": "好的", "coach": {"context_attachments": [{"label": "报错截图.png", "content_preview": "HTTP 503"}]}}
    assert "报错截图.png" in _build_memory_recall_query(turn_with_media)

    from app.ai.memory.long_term import ranking as ranking_mod

    pgvec_spy = AsyncMock(side_effect=AssertionError("pgvector must not be called on trivial short replies"))
    monkeypatch.setattr(ranking_mod, "query_workspace_memories_pgvector", pgvec_spy)

    # 0 Core memories still reports retrieval_meta.skipped_short_reply=True
    empty_layered = await build_layered_memory_context(db_session, test_workspace.id, query="不会")
    assert empty_layered["retrieval_meta"]["skipped_short_reply"] is True

    core_mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="StandingRule",
        tier=MemoryItem.TIER_CORE,
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        importance=0.95,
        content="禁止跳步，用具体数值演算讲透底层机制。",
    )
    lt_mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        tier=MemoryItem.TIER_LONG_TERM,
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        importance=0.8,
        content="项目采用 TurnFuse 统一外层物理熔断。",
    )
    db_session.add_all([core_mem, lt_mem])
    await db_session.flush()

    layered = await _fetch_turn_memory(db_session, turn_plain, use_parallel=False)
    assert pgvec_spy.await_count == 0
    assert core_mem.id in layered["core_ids"]
    assert layered["recalled_excerpts"] == []
    assert layered["retrieval_meta"]["skipped_short_reply"] is True


@pytest.mark.asyncio
async def test_recent_study_anchor_loads_48h_activity_and_injects_in_z4_only(db_session, test_workspace) -> None:
    now = datetime.now(timezone.utc)
    note_recent = StudyNote(
        workspace_id=test_workspace.id,
        title="05B · TurnFuse 外层物理熔断与流静默看门狗",
        kind="curriculum",
        mastery_status="IN_PROGRESS",
        updated_at=now - timedelta(hours=4),
    )
    note_old = StudyNote(
        workspace_id=test_workspace.id,
        title="旧讲义不应出现在 48h 锚点",
        kind="curriculum",
        mastery_status="MASTERED",
        updated_at=now - timedelta(hours=96),
    )
    note_untouched_bulk = StudyNote(
        workspace_id=test_workspace.id,
        title="批量导入但未开学的讲义不应挤占锚点",
        kind="curriculum",
        mastery_status="UNSTARTED",
        updated_at=now - timedelta(hours=1),
    )
    db_session.add_all([note_recent, note_old, note_untouched_bulk])
    await db_session.flush()
    v1 = StudyNoteVersion(
        note_id=note_recent.id, title=note_recent.title, body="TurnFuse",
        author="assistant", sources=[], session_ids=[], coverage=[],
    )
    v2 = StudyNoteVersion(
        note_id=note_old.id, title=note_old.title, body="Old",
        author="assistant", sources=[], session_ids=[], coverage=[],
    )
    v3 = StudyNoteVersion(
        note_id=note_untouched_bulk.id, title=note_untouched_bulk.title, body="Bulk",
        author="assistant", sources=[], session_ids=[], coverage=[],
    )
    db_session.add_all([v1, v2, v3])
    await db_session.flush()
    note_recent.current_version_id = v1.id
    note_old.current_version_id = v2.id
    note_untouched_bulk.current_version_id = v3.id

    exam_recent = Exam(
        workspace_id=test_workspace.id,
        title="L07 Prefix KV-Cache 阶段测验",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        score=82.0,
        completed_at=now - timedelta(hours=6),
    )
    db_session.add(exam_recent)
    await db_session.flush()

    anchor = await load_recent_study_anchor(db_session, test_workspace.id)
    assert anchor is not None
    assert len(anchor["lessons"]) == 1
    assert anchor["lessons"][0]["note_id"] == note_recent.id
    assert len(anchor["exams"]) == 1
    assert anchor["exams"][0]["exam_id"] == exam_recent.id
    assert len(json.dumps(anchor, ensure_ascii=False)) <= 400

    hint = format_recent_study_anchor_hint(anchor)
    assert "recent_study_anchor" in hint
    # Hint must not duplicate titles verbatim; combined Z4 anchor + hint stays strictly compact
    from app.ai.primitives.token_counter import DEFAULT_TOKEN_COUNTER

    anchor_tok = DEFAULT_TOKEN_COUNTER.count_text(json.dumps(anchor, ensure_ascii=False)).tokens
    combined_tok = DEFAULT_TOKEN_COUNTER.count_text(
        json.dumps({"recent_study_anchor": anchor, "recent_study_anchor_hint": hint}, ensure_ascii=False)
    ).tokens
    assert anchor_tok <= 120
    assert combined_tok <= 200

    # Verify Z1 system instruction remains byte-identical with or without recent_study_anchor
    base_turn = {
        "action": "explain",
        "question": "外层闸门是怎么兜底的？",
        "history": [],
        "sources": [],
        "coach": {"mode": "auto"},
        "row": SimpleNamespace(id=10, workspace_id=test_workspace.id, context={"topic": "闸门"}),
        "reply": None,
    }
    t_without = dict(base_turn)
    t_with = {**base_turn, "recent_study_anchor": anchor, "recent_study_anchor_hint": hint}
    compose_context_request(t_without, {}, language="zh-CN")
    compose_context_request(t_with, {}, language="zh-CN")

    assert t_without["instruction"] == t_with["instruction"]
    assert "recent_study_anchor" in t_with["request_data"]
    assert "recent_study_anchor_hint" in t_with["request_data"]["turn_directives"]


@pytest.mark.asyncio
async def test_chat_product_feedback_tool_persists_redacted_snapshot_for_triage(db_session, test_workspace) -> None:
    from app.ai.harness.tools.generic.resource_tools import GetResourceArgs, get_resource_tool
    from app.domains.config_control.product_feedback_resource import create_product_feedback_op

    bootstrap_all_plugins(reset=True)
    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=485, channel="web")

    # 1) Global tool guard rejects plaintext secrets before write
    blocked = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="product_feedback",
            op="create",
            params={
                "category": "voice_tts",
                "note": "误贴密钥 sk-1234567890abcdef1234567890abcdef",
            },
        ),
    )
    assert blocked["ok"] is False
    assert blocked["error_code"] == "RAW_SECRET_REJECTED"

    # 2) Clean product feedback executes immediately as T1 into eval_feedback_snapshots AND commits across sessions
    from sqlalchemy.ext.asyncio import async_sessionmaker

    session_factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    await db_session.commit()
    async with session_factory() as tool_db:
        res = await propose_resource_change_tool(
            tool_db,
            ctx,
            ProposeResourceChangeArgs(
                kind="product_feedback",
                op="create",
                params={
                    "category": "voice_tts",
                    "note": "语音朗读音色偏生硬且遇到句号会明显卡顿，希望更连贯自然。",
                },
            ),
        )
    assert res["ok"] is True
    assert res["status"] == "applied"
    snap_id = res["snapshot_id"]

    # Read from a brand-new AsyncSession to prove commit survived tool_db context exit (real ReAct lifecycle)
    async with session_factory() as verify_db:
        snap = await verify_db.scalar(select(EvalFeedbackSnapshot).where(EvalFeedbackSnapshot.id == snap_id))
        assert snap is not None
        assert snap.source_kind == "global_feedback"
        assert snap.status == "NEW"
        assert snap.session_id == 485
        assert snap.route == "/chat/485"
        assert snap.context_summary.get("channel") == "chat_tool"
        assert snap.context_summary.get("category") == "voice_tts"

        # 3) Direct handler second-layer redaction still strips sensitive tokens across note/route/reason_tag
        direct = await create_product_feedback_op(
            verify_db,
            ctx,
            {
                "category": "bug",
                "note": "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef1234567890.sig 报错",
                "route": "/chat/485?token=sk-1234567890abcdef1234567890abcdef",
            },
        )
        snap2 = await verify_db.scalar(select(EvalFeedbackSnapshot).where(EvalFeedbackSnapshot.id == direct["snapshot_id"]))
        assert snap2 is not None and "eyJhbGciOiJIUzI1NiJ9" not in (snap2.note or "")
        assert "sk-1234567890" not in (snap2.route or "")

        listed = await query_resources_tool(
            verify_db, ctx, QueryResourcesArgs(kind="product_feedback", filters={"limit": "bad"}, limit=20)
        )
        assert any(item["id"] == snap_id for item in listed["items"])
        fetched = await get_resource_tool(verify_db, ctx, GetResourceArgs(kind="product_feedback", id=str(snap_id)))
        assert fetched["ok"] is True and fetched["item"]["id"] == snap_id

    assert "product_feedback" in agent_tools_prompt("zh-CN", include_project_tools=True)
    assert "product_feedback" in agent_tools_prompt("en", include_project_tools=True)
