"""W1 tests: Backend NDA removal & Memory Anti-Pollution Rebuild."""
from __future__ import annotations

import datetime as dt
import inspect
import io
import json
from uuid import uuid4

import httpx
import pytest
from pptx import Presentation
from sqlalchemy import delete, event, select

from test_llm_stream_transport import CONFIG, install

from app.ai.llm.adapter import AgentAdapter
from app.ai.memory.long_term import (
    build_layered_memory_context,
    consolidate_turn_memories,
)
from app.ai.memory.long_term import conflict as conflict_mod
from app.ai.memory.long_term.conflict import (
    classify_memory_turn_intent,
    extract_turn_candidates_deterministic,
)
from app.ai.memory.long_term.taxonomy import detect_legacy_noise_memory
from app.api.v1 import memory as memory_api
from app.domains.project import ephemeral_scanner
from app.models import (
    KnowledgeDocument,
    KnowledgeParentChunk,
    MemoryItem,
    Project,
    SearchChunk,
    Workspace,
)

pytestmark = pytest.mark.usefixtures("mock_private_billing")


def _json_completion(content_obj: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-w1-mem",
            "model": CONFIG["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(content_obj, ensure_ascii=False),
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 90, "completion_tokens": 40, "total_tokens": 130},
        },
    )


def _sample_pptx_bytes() -> bytes:
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "多智能体检索架构复盘"
    s1.placeholders[1].text = "通过 Hybrid RRF 与重排，P95 延迟从 820ms 降至 310ms。"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def test_nda_redaction_helpers_removed_and_signatures_clean() -> None:
    assert not hasattr(ephemeral_scanner, "parse_redaction_map_json")
    assert not hasattr(ephemeral_scanner, "apply_redaction_rules")
    assert "redaction_rules" not in inspect.signature(ephemeral_scanner.extract_text_from_upload_bytes).parameters
    assert "redaction_rules" not in inspect.signature(ephemeral_scanner.scan_ephemeral_upload_bytes).parameters

    text, _tree, kind = ephemeral_scanner.extract_text_from_upload_bytes(
        "architecture.md",
        "# RAG Gateway\n\n采用 PostgreSQL + pgvector 混合检索，召回率提升 18%。".encode("utf-8"),
    )
    assert kind == "markdown"
    assert "pgvector" in text
    dossier = ephemeral_scanner.scan_ephemeral_upload_bytes(
        "architecture.md",
        "# RAG Gateway\n\n采用 PostgreSQL + pgvector 混合检索，召回率提升 18%。".encode("utf-8"),
    )
    assert dossier["raw_file_persisted"] is False
    assert "redacted" not in dossier


@pytest.mark.asyncio
async def test_direct_uploads_succeed_without_redaction_map(db_session, enrolled_default_owner) -> None:
    from app.main import app

    ws = Workspace(
        slug=f"w1-no-nda-{uuid4().hex[:8]}",
        name="W1 Direct Upload WS",
        target_role="AI Agent 后端工程师",
        is_demo=False,
    )
    db_session.add(ws)
    await db_session.commit()

    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    md_bytes = "# Agent Harness\n\n核心架构采用有界 ReAct 循环与 SSE 流式输出，吞吐提升 2.3x。".encode("utf-8")
    pptx_bytes = _sample_pptx_bytes()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
            r_proj = await client.post(
                "/api/v1/projects/scan-ephemeral-upload",
                headers=headers,
                files={"file": ("harness.md", md_bytes, "text/markdown")},
                data={"split_multiple": "false"},
            )
            assert r_proj.status_code == 200, r_proj.text
            p_body = r_proj.json()
            assert p_body["imported"] is True
            assert p_body["raw_file_persisted"] is False
            assert "redacted" not in p_body["dossier"]

            r_kb = await client.post(
                "/api/v1/knowledge/documents?sync=true",
                headers=headers,
                files=[("files", ("rag_deck.pptx", pptx_bytes, "application/vnd.openxmlformats-officedocument.presentationml.presentation"))],
            )
            assert r_kb.status_code == 201, r_kb.text
            doc_id = r_kb.json()["items"][0]["id"]
            doc = await db_session.get(KnowledgeDocument, doc_id)
            assert doc is not None and doc.status == KnowledgeDocument.STATUS_READY
            assert "多智能体检索架构复盘" in (doc.parsed_markdown or "")
    finally:
        await db_session.execute(delete(SearchChunk).where(SearchChunk.workspace_id == ws.id))
        await db_session.execute(delete(KnowledgeParentChunk).where(KnowledgeParentChunk.workspace_id == ws.id))
        await db_session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.workspace_id == ws.id))
        await db_session.execute(delete(MemoryItem).where(MemoryItem.workspace_id == ws.id))
        await db_session.execute(delete(Project).where(Project.workspace_id == ws.id))
        await db_session.execute(delete(Workspace).where(Workspace.id == ws.id))
        await db_session.commit()


def test_memory_turn_intent_classification_and_noise_filters() -> None:
    assert not hasattr(conflict_mod, "_OFFLINE_TIER_FALLBACKS")
    assert extract_turn_candidates_deterministic("我是张三，以后回答请直接给结论，最近在看分布式锁。") == []

    # Explicit memory commands
    for txt in (
        "记住我目前专注上海 AI Agent 后端社招",
        "帮我记住我擅长 Go 和 PostgreSQL",
        "以后回答请直接给架构结论，少说客套",
        "以后请用中文回复并给代码例子",
        "remember that I prefer concrete code examples",
    ):
        assert classify_memory_turn_intent(txt) == "explicit", txt

    # Explicit correction / forget commands
    for txt in (
        "更正一下，我的目标岗位改成上海 AI Agent 架构师",
        "纠正一下，我不是应届生，有五年后端经验",
        "forget my old java career goal",
        "忘掉我之前说的转前端计划",
    ):
        assert classify_memory_turn_intent(txt) == "explicit_correction", txt

    # Casual / implicit chat turns
    for txt in (
        "我最近在看 Redis 分布式锁",
        "我想复习一下 RAG 重排",
        "我准备下周面试字节后端",
    ):
        assert classify_memory_turn_intent(txt) == "implicit", txt

    # Pure technical study questions (including wrapped Grill context header)
    for txt in (
        "什么是令牌桶限流？",
        "帮我讲讲什么是幂等键？",
        "[Grill 场景 | 对象=project | 阶段=功能层 | 卡壳=False]\n什么是幂等键？",
    ):
        assert classify_memory_turn_intent(txt) == "none", txt

    # Noise detection catches internal headers, slash commands, acknowledgements, and auto-saved questions
    assert detect_legacy_noise_memory("EpisodicNote", "[Grill 场景 | 对象=project]\n卡壳了")[0] is True
    assert detect_legacy_noise_memory("WorkingFocus", "/grill InterviewBuddy")[0] is True
    assert detect_legacy_noise_memory("Preference", "好的谢谢")[0] is True
    assert detect_legacy_noise_memory("WorkingFocus", "什么是令牌桶限流？", source="AI_AUTO")[0] is True


@pytest.mark.asyncio
async def test_consolidator_fails_closed_when_llm_unavailable_or_errors(monkeypatch, db_session, test_workspace) -> None:
    # 1. Missing adapter / config -> fail closed ([]), zero DB writes
    ev_none = await consolidate_turn_memories(
        db_session,
        workspace_id=test_workspace.id,
        session_id=1,
        user_message_id=10,
        user_text="记住我是王猎宇，以后回答请直接给架构结论。",
        llm_adapter=None,
        llm_config=None,
    )
    assert ev_none == []

    # 2. LLM HTTP 500 error -> fail closed ([]), zero regex fallback pollution
    async def _err_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "upstream unavailable"})

    install(monkeypatch, None, handler=_err_handler)
    ev_err = await consolidate_turn_memories(
        db_session,
        workspace_id=test_workspace.id,
        session_id=1,
        user_message_id=11,
        user_text="记住我是王猎宇，以后回答请直接给架构结论。",
        llm_adapter=AgentAdapter(),
        llm_config=CONFIG,
    )
    assert ev_err == []

    # 3. Malformed non-JSON response -> fail closed ([]), zero DB writes
    async def _bad_json_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not-valid-json")

    install(monkeypatch, None, handler=_bad_json_handler)
    ev_bad = await consolidate_turn_memories(
        db_session,
        workspace_id=test_workspace.id,
        session_id=1,
        user_message_id=12,
        user_text="我最近在重点准备分布式锁和高并发面试。",
        llm_adapter=AgentAdapter(),
        llm_config=CONFIG,
    )
    assert ev_bad == []

    rows = (await db_session.scalars(select(MemoryItem).where(MemoryItem.workspace_id == test_workspace.id))).all()
    assert rows == []


@pytest.mark.asyncio
async def test_implicit_turn_auto_activates_high_confidence_blocks_forget_and_filters_low_confidence(
    monkeypatch, db_session, test_workspace
) -> None:
    now = dt.datetime.now(dt.timezone.utc)
    user_goal = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="CareerGoal",
        tier=MemoryItem.TIER_LONG_TERM,
        slot_key="career_target_role",
        content="目标岗位：上海 AI Agent 后端工程师（手动确认）",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now,
    )
    db_session.add(user_goal)
    await db_session.commit()

    # On an implicit turn:
    # - FORGET is strictly blocked (explicit_correction only)
    # - low-confidence (< 0.75) speculative remarks are silently dropped (no CANDIDATE backlog)
    # - high-confidence (>= 0.75) ADD/UPDATE write ACTIVE directly, supersede old facts with audit trail,
    #   and remain atomically reversible via rollback_memory_item
    async def _implicit_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        if "memory_nli_v1" in body["messages"][0]["content"]:
            return _json_completion({"decision": "ADD", "target_memory_id": None, "rationale": "新独立事实", "confidence": 0.9})
        return _json_completion(
            {
                "operations": [
                    {
                        "action": "FORGET",
                        "target_memory_id": user_goal.id,
                        "mtype": "CareerGoal",
                        "tier": "long_term",
                        "content": "",
                        "confidence": 0.95,
                        "reason": "attempt forget on implicit turn",
                    },
                    {
                        "action": "ADD",
                        "mtype": "Preference",
                        "tier": "long_term",
                        "content": "可能随便看看前端框架",
                        "confidence": 0.45,
                        "reason": "low confidence casual speculation",
                    },
                    {
                        "action": "ADD",
                        "mtype": "WorkingFocus",
                        "tier": "short_term",
                        "content": "最近准备复习 Redis 集群与分布式锁",
                        "confidence": 0.88,
                        "reason": "clear working focus",
                    },
                    {
                        "action": "UPDATE",
                        "target_memory_id": user_goal.id,
                        "mtype": "CareerGoal",
                        "tier": "long_term",
                        "slot_key": "career_target_role",
                        "content": "目标岗位升级为上海 AI Agent 架构师",
                        "confidence": 0.90,
                        "reason": "updated target role",
                    },
                ]
            }
        )

    install(monkeypatch, None, handler=_implicit_handler)
    events = await consolidate_turn_memories(
        db_session,
        workspace_id=test_workspace.id,
        session_id=7,
        user_message_id=70,
        user_text="我最近准备重点复习 Redis 集群与分布式锁，目标也升级成上海 AI Agent 架构师了。",
        llm_adapter=AgentAdapter(),
        llm_config=CONFIG,
    )
    await db_session.commit()

    assert len(events) == 2
    by_mtype = {ev["mtype"]: ev for ev in events}
    assert by_mtype["WorkingFocus"]["action"] == "created"
    assert by_mtype["WorkingFocus"]["status"] == MemoryItem.STATUS_ACTIVE
    assert by_mtype["CareerGoal"]["action"] == "updated"
    assert by_mtype["CareerGoal"]["status"] == MemoryItem.STATUS_ACTIVE
    assert by_mtype["CareerGoal"]["superseded_id"] == user_goal.id

    # Old record is atomically superseded (never deleted), zero CANDIDATE backlog created
    await db_session.refresh(user_goal)
    assert user_goal.status == MemoryItem.STATUS_SUPERSEDED
    assert user_goal.freshness == "OUTDATED"
    assert user_goal.superseded_by == by_mtype["CareerGoal"]["memory_id"]

    cand_rows = (
        await db_session.scalars(
            select(MemoryItem).where(
                MemoryItem.workspace_id == test_workspace.id,
                MemoryItem.status == MemoryItem.STATUS_CANDIDATE,
            )
        )
    ).all()
    assert cand_rows == []

    # Immediately recallable on the next turn
    layered = await build_layered_memory_context(
        db_session,
        test_workspace.id,
        query="Redis 集群和分布式锁怎么复习",
    )
    assert by_mtype["WorkingFocus"]["memory_id"] in set(layered["all_memory_ids"])

    # One-click rollback cleanly restores original USER CareerGoal
    from app.ai.memory.long_term.consolidator import rollback_memory_item

    rb = await rollback_memory_item(db_session, test_workspace.id, by_mtype["CareerGoal"]["memory_id"])
    await db_session.commit()
    assert rb is not None and rb["restored_id"] == user_goal.id
    await db_session.refresh(user_goal)
    assert user_goal.status == MemoryItem.STATUS_ACTIVE
    assert user_goal.superseded_by is None


@pytest.mark.asyncio
async def test_explicit_remember_and_correction_activate_atomically_with_rollback_trail(
    monkeypatch, db_session, test_workspace
) -> None:
    now = dt.datetime.now(dt.timezone.utc)
    user_identity = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Identity",
        tier=MemoryItem.TIER_CORE,
        slot_key="user_identity",
        content="用户是 5 年经验后端架构师（手动编辑）",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now,
    )
    db_session.add(user_identity)
    await db_session.commit()

    # 1. Explicit "记住..." activates new StandingRule and supersedes Identity with full rollback audit trail
    async def _explicit_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        if "memory_nli_v1" in body["messages"][0]["content"]:
            return _json_completion({"decision": "ADD", "target_memory_id": None, "rationale": "新常驻规则", "confidence": 0.92})
        return _json_completion(
            {
                "operations": [
                    {
                        "action": "ADD",
                        "mtype": "StandingRule",
                        "tier": "core",
                        "content": "回答问题时先给结论，再给关键权衡与量化对比",
                        "confidence": 0.95,
                        "reason": "用户显式要求",
                    },
                    {
                        "action": "UPDATE",
                        "target_memory_id": user_identity.id,
                        "mtype": "Identity",
                        "tier": "core",
                        "slot_key": "user_identity",
                        "content": "用户是 6 年经验后端架构师",
                        "confidence": 0.92,
                        "reason": "更新年限",
                    },
                ]
            }
        )

    install(monkeypatch, None, handler=_explicit_handler)
    ev1 = await consolidate_turn_memories(
        db_session,
        workspace_id=test_workspace.id,
        session_id=8,
        user_message_id=80,
        user_text="帮我记住，以后回答请先给结论，再给关键权衡与量化对比；我现在是 6 年经验后端架构师。",
        llm_adapter=AgentAdapter(),
        llm_config=CONFIG,
    )
    await db_session.commit()

    by_mtype = {e["mtype"]: e for e in ev1}
    assert by_mtype["StandingRule"]["action"] == "created"
    assert by_mtype["StandingRule"]["status"] == MemoryItem.STATUS_ACTIVE
    assert by_mtype["Identity"]["action"] == "updated"
    assert by_mtype["Identity"]["status"] == MemoryItem.STATUS_ACTIVE
    assert by_mtype["Identity"]["superseded_id"] == user_identity.id
    await db_session.refresh(user_identity)
    assert user_identity.status == MemoryItem.STATUS_SUPERSEDED

    # 2. Explicit correction ("更正一下...") supersedes the latest active Identity atomically
    latest_identity_id = by_mtype["Identity"]["memory_id"]

    async def _correction_handler(_req: httpx.Request) -> httpx.Response:
        return _json_completion(
            {
                "operations": [
                    {
                        "action": "UPDATE",
                        "target_memory_id": latest_identity_id,
                        "mtype": "Identity",
                        "tier": "core",
                        "slot_key": "user_identity",
                        "content": "用户是 6 年经验 AI Agent 与后端架构师",
                        "confidence": 0.96,
                        "reason": "用户显式更正背景",
                    }
                ]
            }
        )

    install(monkeypatch, None, handler=_correction_handler)
    ev2 = await consolidate_turn_memories(
        db_session,
        workspace_id=test_workspace.id,
        session_id=8,
        user_message_id=81,
        user_text="更正一下，我现在是 6 年经验的 AI Agent 与后端架构师。",
        llm_adapter=AgentAdapter(),
        llm_config=CONFIG,
    )
    await db_session.commit()

    assert len(ev2) == 1
    assert ev2[0]["action"] == "updated"
    assert ev2[0]["status"] == MemoryItem.STATUS_ACTIVE
    assert ev2[0]["superseded_id"] == latest_identity_id


@pytest.mark.asyncio
async def test_memory_hygiene_api_list_confirm_dismiss_and_cleanup_auto(db_session, test_workspace) -> None:
    now = dt.datetime.now(dt.timezone.utc)
    m_user = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Identity",
        tier=MemoryItem.TIER_CORE,
        content="资深后端研发工程师，目标上海 AI Agent 社招",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now,
    )
    m_manual = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="CareerGoal",
        tier=MemoryItem.TIER_LONG_TERM,
        content="重点冲刺大模型 Agent 工程与检索架构岗",
        source="MANUAL",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now,
    )
    m_sys_obs = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="LearningObservation",
        tier=MemoryItem.TIER_LONG_TERM,
        content="在分布式事务隔离级别题中需要补齐幻读与间隙锁细节",
        source="SYSTEM",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now,
    )
    m_to_confirm = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        tier=MemoryItem.TIER_LONG_TERM,
        content="讲解分布式算法时优先配状态机图和边界反例",
        source="CHAT_AUTO",
        status=MemoryItem.STATUS_CANDIDATE,
        freshness="CURRENT",
        confirmed_at=None,
    )
    m_pending_keep = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="WorkingFocus",
        tier=MemoryItem.TIER_SHORT_TERM,
        content="本周梳理 LLM-as-a-Judge 评测偏差消减方案",
        source="CHAT_AUTO",
        status=MemoryItem.STATUS_CANDIDATE,
        freshness="CURRENT",
        confirmed_at=None,
    )
    m_auto_garbage_1 = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="WorkingFocus",
        tier=MemoryItem.TIER_SHORT_TERM,
        content="我最近想随便看看面经",
        source="AI_AUTO",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now,
    )
    m_auto_garbage_2 = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="EpisodicNote",
        tier=MemoryItem.TIER_LONG_TERM,
        content="刚才聊了一下今天天气不错顺便刷两题",
        source="AI_AUTO",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now,
    )
    m_legacy_noise = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="TaskCompletion",
        tier=MemoryItem.TIER_LONG_TERM,
        content="已记录考试完成：日常练习",
        source="SYSTEM",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now,
    )
    db_session.add_all(
        [m_user, m_manual, m_sys_obs, m_to_confirm, m_pending_keep, m_auto_garbage_1, m_auto_garbage_2, m_legacy_noise]
    )
    await db_session.commit()

    # Confirm one candidate -> upgrades source to CONFIRMED and moves into active_items
    conf = await memory_api.confirm_memory(m_to_confirm.id, ws=test_workspace, session=db_session)
    assert conf["status"] == "ACTIVE"
    assert conf["source"] == "CONFIRMED"

    # GET /memory exposes pending_candidates, active_items, is_auto_generated, and performs 0 SQL writes
    executed_sql: list[str] = []
    sync_engine = db_session.bind.sync_engine

    def _capture(_conn, _cursor, statement, _params, _ctx, _execmany):
        executed_sql.append(statement.strip())

    event.listen(sync_engine, "before_cursor_execute", _capture)
    try:
        listed = await memory_api.list_memory(ws=test_workspace, session=db_session)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture)

    for stmt in executed_sql:
        assert not stmt.upper().startswith(("INSERT", "UPDATE", "DELETE"))

    assert [c["id"] for c in listed["pending_candidates"]] == [m_pending_keep.id]
    assert listed["pending_candidates"][0]["is_auto_generated"] is True
    active_by_id = {a["id"]: a for a in listed["active_items"]}
    assert active_by_id[m_user.id]["is_auto_generated"] is False
    assert active_by_id[m_manual.id]["is_auto_generated"] is False
    assert active_by_id[m_to_confirm.id]["is_auto_generated"] is False
    assert active_by_id[m_auto_garbage_1.id]["is_auto_generated"] is True
    assert listed["auto_generated_count"] == 3  # 2 AI_AUTO active + 1 CHAT_AUTO candidate

    # 1. Dry-run cleanup-auto previews 3 items (2 AI_AUTO + 1 legacy noise) without modifying DB
    dry = await memory_api.cleanup_auto_memories(
        memory_api.CleanupAutoReq(dry_run=True),
        ws=test_workspace,
        session=db_session,
    )
    assert dry["dry_run"] is True
    assert dry["matched_count"] == 3
    assert dry["archived_count"] == 0
    assert dry["archived_ids"] == []
    assert {p["id"] for p in dry["preview_items"]} == {m_auto_garbage_1.id, m_auto_garbage_2.id, m_legacy_noise.id}
    assert dry["remaining_active_count"] == 4  # m_user, m_manual, m_sys_obs, m_to_confirm

    # Ensure dry_run touched nothing
    for mid in (m_auto_garbage_1.id, m_auto_garbage_2.id, m_legacy_noise.id):
        row = await db_session.get(MemoryItem, mid, populate_existing=True)
        assert row is not None and row.status == MemoryItem.STATUS_ACTIVE

    # 2. Apply cleanup-auto (even if caller tries to include USER/MANUAL/CONFIRMED/SYSTEM, protected non-noise stay!)
    applied = await memory_api.cleanup_auto_memories(
        memory_api.CleanupAutoReq(
            dry_run=False,
            include_sources=["AI_AUTO", "USER", "MANUAL", "CONFIRMED", "SYSTEM"],
        ),
        ws=test_workspace,
        session=db_session,
    )
    assert applied["dry_run"] is False
    assert applied["matched_count"] == 3
    assert applied["archived_count"] == 3
    assert set(applied["archived_ids"]) == {m_auto_garbage_1.id, m_auto_garbage_2.id, m_legacy_noise.id}
    assert applied["remaining_active_count"] == 4

    for mid in (m_auto_garbage_1.id, m_auto_garbage_2.id, m_legacy_noise.id):
        row = await db_session.get(MemoryItem, mid, populate_existing=True)
        assert row is not None
        assert row.status == MemoryItem.STATUS_DISMISSED
        assert row.freshness == "OUTDATED"
        assert row.revision >= 2

    for keep_id in (m_user.id, m_manual.id, m_sys_obs.id, m_to_confirm.id):
        row = await db_session.get(MemoryItem, keep_id, populate_existing=True)
        assert row is not None and row.status == MemoryItem.STATUS_ACTIVE

    # 3. Dismiss remaining pending candidate cleanly via POST /memory/{id}/dismiss
    dismissed = await memory_api.dismiss_memory(m_pending_keep.id, ws=test_workspace, session=db_session)
    assert dismissed["id"] == m_pending_keep.id
    assert dismissed["status"] == MemoryItem.STATUS_DISMISSED
    refreshed_cand = await db_session.get(MemoryItem, m_pending_keep.id, populate_existing=True)
    assert refreshed_cand is not None and refreshed_cand.freshness == "OUTDATED"
