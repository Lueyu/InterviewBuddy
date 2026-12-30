"""Slice 1 regressions: search_knowledge public bank + URLs, bank plugin multi-tag/wrong-book, question_peek_context seam."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.ai.harness.context.assembler import compose_context_request
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.generic.resource_tools import (
    GetResourceArgs,
    QueryResourcesArgs,
    get_resource_tool,
    query_resources_tool,
)
from app.ai.harness.tools.generic.search_links import build_knowledge_hit_url, enrich_knowledge_hits
from app.ai.harness.tools.generic.search_tool import SearchKnowledgeArgs, search_knowledge_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.rag.asset_mirrors import build_question_mirror, extract_rag_asset_meta
from app.api.v1.study_chat_accept_prep import _build_reply_coach_and_update_context
from app.api.v1.study_chat_schemas import NewMessage, QuestionPeekContextIn
from app.models import (
    Event,
    Exam,
    ExamAnswer,
    ExamQuestion,
    Question,
    Skill,
    StudyMessage,
    StudyNote,
    StudyNoteVersion,
    StudySession,
    Workspace,
)
from app.models.question import SOURCE_PRIVATE, SOURCE_PUBLIC


def _ctx(ws_id: int) -> AgentToolContext:
    return AgentToolContext(workspace_id=ws_id, session_id=1, is_owner=True)


def test_build_question_mirror_and_asset_meta_include_short_code_and_url():
    q = Question(
        id=42,
        short_code="Q-RAG-042",
        title="RRF 倒数排名融合原理",
        qtype="open",
        topic="七、RAG与记忆系统",
        difficulty=4,
        source_type=SOURCE_PRIVATE,
        tags=["七、RAG与记忆系统", "混合检索与重排融合"],
        rubric={"criteria": ["量纲异质性", "k=60 平滑"]},
    )
    _, _, pmeta = build_question_mirror(q)
    assert pmeta["short_code"] == "Q-RAG-042"
    assert pmeta["url"] == "/library/questions?code=Q-RAG-042"
    meta = extract_rag_asset_meta("library_question", pmeta)
    assert meta is not None
    assert meta["short_code"] == "Q-RAG-042"
    assert meta["url"] == "/library/questions?code=Q-RAG-042"


@pytest.mark.asyncio
async def test_enrich_knowledge_hits_backfills_legacy_short_code_and_urls(db_session, test_workspace):
    tag = uuid4().hex[:6]
    pub_q = Question(
        workspace_id=None,
        short_code=f"SL1-PUB-{tag}",
        title=f"公共 RAG 题 {tag}",
        qtype="open",
        topic="七、RAG与记忆系统",
        difficulty=3,
        source_type=SOURCE_PUBLIC,
    )
    db_session.add(pub_q)
    await db_session.flush()

    hits = [
        {"kind": "library_question", "source_id": pub_q.id, "title": pub_q.title},
        {"kind": "library_note", "source_id": 15, "title": "L18"},
        {"kind": "knowledge_doc", "document_id": 88, "title": "RAG报告.pdf"},
        {"kind": "project_dossier", "source_id": 3, "title": "MyRepo"},
        {"kind": "jd_source", "source_id": 9, "title": "ByteDance JD"},
    ]
    await enrich_knowledge_hits(db_session, test_workspace.id, hits)
    assert hits[0]["short_code"] == pub_q.short_code
    assert hits[0]["url"] == f"/library/questions?code={pub_q.short_code}"
    assert hits[1]["url"] == "/chat?study_note=15&tab=read"
    assert hits[2]["url"] == "/library/materials?doc=88"
    assert hits[3]["url"] == "/library/projects"
    assert hits[4]["url"] == "/library/materials?tab=jds"
    assert build_knowledge_hit_url("library_question", source_id=pub_q.id) is None


@pytest.mark.asyncio
async def test_search_knowledge_respects_shared_public_bank_toggle(db_session, test_workspace, monkeypatch):
    tag = uuid4().hex[:6]
    priv_q = Question(
        workspace_id=test_workspace.id,
        short_code=f"SL1-PRIV-{tag}",
        title=f"私有题 {tag}",
        qtype="open",
        topic="七、RAG与记忆系统",
        difficulty=3,
        source_type=SOURCE_PRIVATE,
    )
    pub_q = Question(
        workspace_id=None,
        short_code=f"SL1-PUBS-{tag}",
        title=f"公共题 {tag}",
        qtype="open",
        topic="七、RAG与记忆系统",
        difficulty=4,
        source_type=SOURCE_PUBLIC,
    )
    db_session.add_all([priv_q, pub_q])
    await db_session.flush()

    captured_flags: list[bool] = []

    async def _fake_retrieve(_session, **kw):
        captured_flags.append(bool(kw.get("include_public")))
        rows = [
            {
                "document_id": None,
                "source_kind": "library_question",
                "source_id": priv_q.id,
                "title": priv_q.title,
                "excerpt": "private excerpt",
            }
        ]
        if kw.get("include_public"):
            rows.append(
                {
                    "document_id": None,
                    "source_kind": "library_question",
                    "source_id": pub_q.id,
                    "title": pub_q.title,
                    "excerpt": "public excerpt",
                }
            )
        return {"results": rows}

    async def _fake_bank_paginated(_session, _ws_id, **kw):
        captured_flags.append(bool(kw.get("include_public")))
        return {"items": []}

    monkeypatch.setattr("app.ai.harness.tools.generic.search_tool.retrieve_knowledge_v2", _fake_retrieve)
    monkeypatch.setattr("app.ai.harness.tools.generic.search_tool.search_bank_paginated", _fake_bank_paginated)

    async def _allow_true(_s, _w):
        return True

    monkeypatch.setattr("app.ai.harness.tools.generic.search_tool.is_shared_public_bank_allowed", _allow_true)
    res_on = await search_knowledge_tool(
        db_session, _ctx(test_workspace.id), SearchKnowledgeArgs(query=tag, scope="bank", top_k=6)
    )
    assert res_on["ok"] is True
    assert all(flag is True for flag in captured_flags)
    codes_on = {h.get("short_code") for h in res_on["hits"]}
    assert {priv_q.short_code, pub_q.short_code}.issubset(codes_on)
    assert any(h.get("url") == f"/library/questions?code={pub_q.short_code}" for h in res_on["hits"])

    captured_flags.clear()

    async def _allow_false(_s, _w):
        return False

    monkeypatch.setattr("app.ai.harness.tools.generic.search_tool.is_shared_public_bank_allowed", _allow_false)
    res_off = await search_knowledge_tool(
        db_session, _ctx(test_workspace.id), SearchKnowledgeArgs(query=tag, scope="bank", top_k=6)
    )
    assert all(flag is False for flag in captured_flags)
    assert pub_q.short_code not in {h.get("short_code") for h in res_off["hits"]}


@pytest.mark.asyncio
async def test_bank_plugin_multi_tag_wrong_book_and_full_get_resource(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    tag = uuid4().hex[:6]
    skill = await db_session.scalar(select(Skill).where(Skill.key == "rag"))
    now = datetime.now(timezone.utc)

    q1 = Question(
        workspace_id=test_workspace.id,
        short_code=f"SL1-Q1-{tag}",
        title=f"RRF 融合与量纲问题 {tag}",
        qtype="open",
        topic="七、RAG与记忆系统",
        skill_id=skill.id if skill else None,
        difficulty=4,
        company="AcmeAI",
        source_type=SOURCE_PRIVATE,
        tags=["七、RAG与记忆系统", "混合检索与重排融合"],
        keywords=["rrf", f"kw-{tag}"],
        options=["A. 线性相加", "B. 倒数排名融合"],
        rubric={"criteria": [{"title": "量纲异质性", "detail": "BM25 无界 vs 余弦有界"}]},
        answer_html="<p>RRF 使用 <strong>1/(k+rank)</strong> 平滑。</p>",
    )
    q2 = Question(
        workspace_id=test_workspace.id,
        short_code=f"SL1-Q2-{tag}",
        title=f"缓存击穿与幂等设计 {tag}",
        qtype="mcq",
        topic="一、工程底子",
        difficulty=2,
        company="BetaCorp",
        source_type=SOURCE_PRIVATE,
        tags=["一、工程底子", "缓存与存储设计"],
    )
    q3 = Question(
        workspace_id=test_workspace.id,
        short_code=f"SL1-Q3-{tag}",
        title=f"RAG 父子分块策略 {tag}",
        qtype="open",
        topic="七、RAG与记忆系统",
        difficulty=3,
        company="AcmeAI",
        source_type=SOURCE_PRIVATE,
        tags=["七、RAG与记忆系统", "文档解析与分块策略"],
    )
    db_session.add_all([q1, q2, q3])
    await db_session.flush()

    note = StudyNote(
        workspace_id=test_workspace.id,
        external_key="bank-tutor-L18",
        title="L18 混合检索与重排",
        topic_id="rag",
    )
    db_session.add(note)
    await db_session.flush()
    ver = StudyNoteVersion(
        note_id=note.id,
        title="L18 混合检索与重排",
        body="<h1>L18</h1>",
        content_format="html_explorable",
        author="system",
        sources=[],
        session_ids=[],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id

    exam = Exam(workspace_id=test_workspace.id, title="RAG 测验", kind="diagnostic", status=Exam.STATUS_COMPLETED, completed_at=now)
    db_session.add(exam)
    await db_session.flush()
    eq = ExamQuestion(exam_id=exam.id, question_id=q1.id, order_no=1, frozen_snapshot={"title": q1.title})
    db_session.add(eq)
    await db_session.flush()
    db_session.add(
        ExamAnswer(
            exam_question_id=eq.id,
            verdict="PARTIAL",
            points=2.0,
            max_points=5.0,
            feedback={"advice": "漏了 k=60 平滑常数"},
            updated_at=now,
        )
    )
    await db_session.flush()

    ctx = _ctx(test_workspace.id)

    # Multi-tag intersection + total_matched preserved when limit=1
    inter = await query_resources_tool(
        db_session,
        ctx,
        QueryResourcesArgs(
            kind="question",
            filters={"tags": ["七、RAG与记忆系统", "混合检索与重排融合"], "tag_mode": "all"},
            limit=1,
        ),
    )
    assert inter["ok"] is True
    assert inter["total_matched"] >= 1
    assert [it["short_code"] for it in inter["items"]] == [q1.short_code]
    assert inter["items"][0]["url"] == f"/library/questions?code={q1.short_code}"

    # Multi-tag union
    union = await query_resources_tool(
        db_session,
        ctx,
        QueryResourcesArgs(
            kind="question",
            filters={"tags": ["混合检索与重排融合", "缓存与存储设计"], "tag_mode": "any"},
            limit=10,
        ),
    )
    union_codes = {it["short_code"] for it in union["items"]}
    assert {q1.short_code, q2.short_code}.issubset(union_codes)

    # Keyword search hits `keywords` array even when not in title
    kw_res = await query_resources_tool(
        db_session,
        ctx,
        QueryResourcesArgs(kind="question", filters={"query": f"kw-{tag}"}, limit=10),
    )
    assert [it["short_code"] for it in kw_res["items"]] == [q1.short_code]

    # qtype & difficulty filters
    diff_res = await query_resources_tool(
        db_session,
        ctx,
        QueryResourcesArgs(kind="question", filters={"qtype": "mcq", "max_difficulty": 2, "company": "Beta"}, limit=10),
    )
    assert q2.short_code in {it["short_code"] for it in diff_res["items"]}
    assert q1.short_code not in {it["short_code"] for it in diff_res["items"]}

    # Wrong book scope
    wrong_res = await query_resources_tool(
        db_session,
        ctx,
        QueryResourcesArgs(
            kind="question",
            filters={"scope": "wrong", "wrong_status": "unresolved", "pillar": "七、RAG与记忆系统"},
            limit=10,
        ),
    )
    assert wrong_res["ok"] is True
    assert wrong_res["wrong_counts"]["unresolved"] >= 1
    q1_wrong = next(it for it in wrong_res["items"] if it["short_code"] == q1.short_code)
    assert q1_wrong["mistake"]["verdict"] == "PARTIAL"
    assert q1_wrong["mistake"]["resolution_status"] == "unresolved"
    assert "k=60" in (q1_wrong["mistake"]["gap_summary"] or "")
    assert q1_wrong["url"] == f"/library/questions?code={q1.short_code}"

    # Full get_resource detail + related_lesson + mistake + reference exposure event
    detail_res = await get_resource_tool(
        db_session,
        ctx,
        GetResourceArgs(kind="question", id=q1.short_code),
    )
    assert detail_res["ok"] is True
    item = detail_res["item"]
    assert item["short_code"] == q1.short_code
    assert item["url"] == f"/library/questions?code={q1.short_code}"
    assert item["options"] == ["A. 线性相加", "B. 倒数排名融合"]
    assert item["rubric"] is not None
    assert "1/(k+rank)" in (item["answer_summary"] or "")
    assert item["related_lesson"]["url"] == f"/chat?study_note={note.id}&tab=read"
    assert item["mistake"]["resolution_status"] == "unresolved"

    exposure_ev = await db_session.scalar(
        select(Event).where(
            Event.workspace_id == test_workspace.id,
            Event.kind == "learning.reference_exposed",
            Event.ref_id == q1.id,
        )
    )
    assert exposure_ev is not None
    assert (exposure_ev.payload or {}).get("source") == "agent_get_question"


@pytest.mark.asyncio
async def test_question_peek_context_real_accept_prep_seam_and_prefix_stability(db_session, test_workspace):
    tag = uuid4().hex[:6]
    other_ws = Workspace(slug=f"sl1-other-{tag}", name="Other WS", is_demo=False)
    db_session.add(other_ws)
    await db_session.flush()

    own_q = Question(
        workspace_id=test_workspace.id,
        short_code=f"SL1-PK-{tag}",
        title="真实题目标题（防前端伪造）",
        qtype="open",
        topic="七、RAG与记忆系统",
        difficulty=3,
        source_type=SOURCE_PRIVATE,
    )
    foreign_q = Question(
        workspace_id=other_ws.id,
        short_code=f"SL1-FOR-{tag}",
        title="他域私有题",
        qtype="open",
        topic="rag",
        difficulty=3,
        source_type=SOURCE_PRIVATE,
    )
    sess = StudySession(workspace_id=test_workspace.id, title="Slice 1 Test", context={})
    db_session.add_all([own_q, foreign_q, sess])
    await db_session.flush()
    user_msg = StudyMessage(
        session_id=sess.id,
        request_id=f"seed-msg-{tag}",
        role="user",
        action="explain",
        content="继续追问这道题",
        status="completed",
    )
    db_session.add(user_msg)
    await db_session.flush()

    scrub_noop = SimpleNamespace(redacted=False, detected_kinds=[], suggested_card_kind=None)

    body_own = NewMessage(
        request_id=f"req-own-{tag}",
        content="解释一下评分要点",
        question_peek_context=QuestionPeekContextIn(short_code=own_q.short_code, title="spoofed title"),
    )
    coach_own = await _build_reply_coach_and_update_context(
        db_session, test_workspace, sess, user_msg.id, body_own,
        mode="auto", language="zh-CN", corr_id=None, trace_hdr=None, accept_version=1,
        principal=None, scrub_res=scrub_noop, admission=None,
        workflow_binding=None, exam_review_binding=None,
    )
    assert coach_own["question_peek_context"] == {
        "short_code": own_q.short_code,
        "title": own_q.title,
    }

    # Foreign private question must NOT be trusted or leaked into coach
    body_foreign = NewMessage(
        request_id=f"req-for-{tag}",
        content="解释一下",
        question_peek_context=QuestionPeekContextIn(short_code=foreign_q.short_code, title="fake"),
    )
    coach_foreign = await _build_reply_coach_and_update_context(
        db_session, test_workspace, sess, user_msg.id, body_foreign,
        mode="auto", language="zh-CN", corr_id=None, trace_hdr=None, accept_version=1,
        principal=None, scrub_res=scrub_noop, admission=None,
        workflow_binding=None, exam_review_binding=None,
    )
    assert "question_peek_context" not in coach_foreign

    # System Prefix must stay byte-for-byte identical whether question_peek_context is open or closed
    turn_base = {
        "action": "explain",
        "question": "解释评分要点",
        "history": [user_msg],
        "row": sess,
        "session_id": sess.id,
        "workspace_id": test_workspace.id,
        "coach": {},
        "sources": [],
    }
    turn_peek = {**turn_base, "question_peek_context": coach_own["question_peek_context"]}
    trace_a: dict = {}
    trace_b: dict = {}
    compose_context_request(turn_base, trace_a, "zh-CN")
    compose_context_request(turn_peek, trace_b, "zh-CN")

    assert turn_base["instruction"] == turn_peek["instruction"]
    assert "question_peek_context" not in (turn_base["request_data"].get("turn_directives") or {})
    peek_dir = turn_peek["request_data"]["turn_directives"]["question_peek_context"]
    assert peek_dir["short_code"] == own_q.short_code
    assert f"id='{own_q.short_code}'" in peek_dir["guidance"]


@pytest.mark.asyncio
async def test_execute_single_agent_tool_persists_reference_exposure_and_live_question_effect(
    db_session, test_workspace
):
    """P1 regression: real ReAct `execute_single_agent_tool` must durably commit `learning.reference_exposed`
    for `get_resource(kind="question")` across a fresh session, and `_is_in_place_live_effect` must allow
    same-session `?question=` effects while rejecting cross-session targets."""
    from app.ai.harness.loop.react_executor import _is_in_place_live_effect
    from app.ai.harness.loop.react_helpers import DEFAULT_REACT_BUDGET, execute_single_agent_tool
    from app.ai.harness.tools.generic.resource_tools import GET_RESOURCE_SPEC
    from app.db import SessionLocal

    # 1. Live SSE in-place effect parity with frontend `isInPlaceLiveClientEffect`
    assert _is_in_place_live_effect({"type": "navigate", "target": "/chat/42?question=Q-01"}, session_id=42) is True
    assert _is_in_place_live_effect({"type": "navigate", "target": "/chat?question=Q-01"}, session_id=42) is True
    assert _is_in_place_live_effect({"type": "navigate", "target": "/chat/99?question=Q-01"}, session_id=42) is False
    assert _is_in_place_live_effect({"type": "navigate", "target": "/library/questions?code=Q-01"}, session_id=42) is False

    # 2. Seed a committed private question so a fresh SessionLocal sees it
    tag = uuid4().hex[:6]
    q = Question(
        workspace_id=test_workspace.id,
        short_code=f"SL1-EXP-{tag}",
        title="ReAct 工具曝光持久化验证题",
        qtype="open",
        topic="七、RAG与记忆系统",
        difficulty=3,
        source_type=SOURCE_PRIVATE,
        answer_html="<p>答案包含关键推导</p>",
        rubric={"points": ["推导清晰"]},
    )
    db_session.add(q)
    await db_session.commit()
    qid = q.id
    qcode = q.short_code

    ctx = AgentToolContext(workspace_id=test_workspace.id, is_demo=False, is_owner=True)
    msg_dict, step, _ = await execute_single_agent_tool(
        SessionLocal,
        ctx,
        tc_id=f"tc-exp-{tag}",
        tc_name="get_resource",
        tc_arguments={"kind": "question", "id": qcode},
        round_no=1,
        registry={"get_resource": GET_RESOURCE_SPEC},
        budget=DEFAULT_REACT_BUDGET,
    )
    assert step.status == "ok", msg_dict

    # Verify persistence in an independent brand-new session
    async with SessionLocal() as verify_sess:
        ev = await verify_sess.scalar(
            select(Event).where(
                Event.workspace_id == test_workspace.id,
                Event.kind == "learning.reference_exposed",
                Event.ref_id == qid,
            )
        )
        assert ev is not None, "learning.reference_exposed must survive execute_single_agent_tool transaction end"
        assert (ev.payload or {}).get("source") == "agent_get_question"

