"""End-to-end & unit tests for Sub-project A: Immersive Chat Import, Guided Teaching & In-Chat Commit."""
from __future__ import annotations

import base64
import json
from uuid import uuid4

import httpx
import pytest
from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from test_llm_stream_transport import CONFIG, DONE, Body, frame, install

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER, IMAGE_PART_FIXED_TOKENS
from app.ai.harness.tools import AgentToolContext, get_agent_tool_registry
from app.ai.llm.adapter.types import model_supports_vision, normalize_messages
from app.api.v1 import study_chat as chat_api
from app.domains.study import chat as chat_worker
from app.domains.study.import_staging import (
    commit_import_staging,
    hydrate_import_staging,
    parse_and_stage_chat_materials,
    update_import_staging,
)
from app.models import Question, Skill, StudyMessage, StudySession


def _sse_body(reply_text: str) -> Body:
    return Body([frame(reply_text), frame(finish="stop"), DONE])


def test_multimodal_normalize_messages_and_fixed_image_token_budget():
    fake_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode("ascii")
    msgs = [
        {"role": "system", "content": "Extract interview questions."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "请解析这张面经截图"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{fake_png_b64}"}},
            ],
        },
    ]
    wire = normalize_messages(msgs)
    assert wire[1]["content"][1]["type"] == "image_url"

    # External HTTP image URLs MUST be rejected (SSRF protection)
    with pytest.raises(ValueError):
        normalize_messages(
            [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://evil.invalid/a.png"}}]}]
        )

    # Fixed 1200-token image budget applied cleanly (never inflating raw base64 chars!)
    est = DEFAULT_TOKEN_COUNTER.count_messages(wire, provider="openai", model="gpt-4o")
    assert IMAGE_PART_FIXED_TOKENS <= est.tokens <= IMAGE_PART_FIXED_TOKENS + 200
    ceil_tok = DEFAULT_TOKEN_COUNTER.billing_ceiling(wire, provider="openai", model="gpt-4o")
    assert ceil_tok >= IMAGE_PART_FIXED_TOKENS

    assert model_supports_vision({"model": "gpt-4o"}) is True
    assert model_supports_vision({"model": "gemini-2.5-pro"}) is True
    assert model_supports_vision({"model": "deepseek-chat"}) is False


@pytest.mark.asyncio
async def test_immersive_chat_import_staging_guided_progression_and_selective_commit(
    monkeypatch, db_session, test_workspace
):
    """Full loop: fast extract -> session checklist -> guided prompt injection -> agent advance -> selective commit."""
    # Ensure baseline skills exist for mapping
    for key, name in (("agent", "Agent 编排"), ("rag", "RAG 检索")):
        if not await db_session.scalar(select(Skill).where(Skill.key == key)):
            db_session.add(Skill(key=key, name=name))
    # Plant an existing formal question to verify duplicate detection
    dup_q = Question(
        short_code=f"DUP-{uuid4().hex[:8]}",
        workspace_id=test_workspace.id,
        title="SQL 注入与 Prompt 注入的区别是什么？",
        topic="harness",
        qtype="open",
        source_type="USER_PRIVATE",
    )
    db_session.add(dup_q)
    await db_session.commit()

    sid = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    study_row = await db_session.scalar(select(StudySession).where(StudySession.id == sid))

    md_content = (
        "# 字节 AI Agent 一面面经\n"
        "1. 为什么 ReAct 工具列表与 System Prompt 必须保持稳定前缀？\n"
        "2. RAG 分块与混合检索重排如何设计评估指标？\n"
        "3. SQL 注入与 Prompt 注入的区别是什么？\n"
    ).encode("utf-8")

    # Fast extract without calling external LLM (force deterministic rule extraction)
    monkeypatch.setattr("app.ai.llm.adapter.AgentAdapter.active", property(lambda self: False))
    staging = await parse_and_stage_chat_materials(
        db_session,
        test_workspace,
        study_row,
        raw_items=[("bytedance-agent.md", md_content)],
        pasted_text="",
        llm_cfg=None,
    )
    await db_session.commit()

    assert staging["parse_mode"] == "doc_rich"
    assert len(staging["items"]) == 3
    assert staging["items"][0]["teach_status"] == "teaching"
    assert staging["items"][1]["teach_status"] == "pending"
    # Item #3 matches existing question -> duplicate flagged & unchecked by default!
    dup_item = next(it for it in staging["items"] if "SQL" in it["title"])
    assert dup_item["is_duplicate_of"] == dup_q.id
    assert dup_item["selected_to_save"] is False

    # Generic agent tools check + session staging inspection/progression via HarnessRegistry fixture
    reg = get_agent_tool_registry(include_proposal_tools=True)
    assert "get_session_import_checklist" not in reg
    assert "advance_import_question" not in reg
    assert {"query_resources", "propose_resource_change"} <= set(reg.keys())
    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=sid, message_id=1)

    initial_checklist = await hydrate_import_staging(db_session, test_workspace.id, study_row)
    assert initial_checklist is not None
    assert len(initial_checklist["items"]) == 3
    assert initial_checklist["items"][0]["teach_status"] == "teaching"

    adv_out = await update_import_staging(
        db_session, test_workspace.id, study_row, active_index=1, mark_covered_index=0
    )
    assert adv_out["active_index"] == 1
    assert adv_out["items"][0]["teach_status"] == "covered"
    assert adv_out["items"][1]["teach_status"] == "teaching"

    # Inline edit Q1 title and toggle open commit card via update_import_staging
    q1_id = staging["items"][0]["item_id"]
    q2_id = staging["items"][1]["item_id"]
    updated = await update_import_staging(
        db_session,
        test_workspace.id,
        study_row,
        edits={q1_id: {"title": "为什么 Agent ReAct 循环必须冻结工具前缀以命中 KV-Cache？"}},
        show_commit_card=True,
    )
    assert updated["show_commit_card"] is True
    assert "KV-Cache" in updated["items"][0]["title"]

    # Selectively commit ONLY Q1 & Q2 (skipping duplicate Q3!) directly to formal USER_PRIVATE questions
    committed = await commit_import_staging(
        db_session,
        test_workspace,
        study_row,
        item_ids=[q1_id, q2_id],
        spawn_background_enrich=False,
    )
    summary = committed["committed_summary"]
    assert summary["committed_count"] == 2
    assert summary["skipped_count"] == 1
    assert len(summary["question_ids"]) == 2

    saved_qs = (
        await db_session.scalars(select(Question).where(Question.id.in_(summary["question_ids"])))
    ).all()
    assert len(saved_qs) == 2
    assert all(q.source_type == "USER_PRIVATE" for q in saved_qs)
    assert any("KV-Cache" in q.title for q in saved_qs)

    hydrated = await hydrate_import_staging(db_session, test_workspace.id, study_row)
    assert hydrated is not None
    assert hydrated["items"][0]["saved_question_id"] in summary["question_ids"]
    assert hydrated["items"][2]["saved_question_id"] is None


@pytest.mark.asyncio
async def test_guided_import_staging_injected_into_chat_prompt(monkeypatch, db_session, test_workspace):
    """When a session has an active interview checklist, chat turn prompt receives 1-by-1 guided directives."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)

    async def _cfg():
        return {**CONFIG, "source": "byok"}

    async def _noop_help(*_args, **_kwargs):
        return None

    monkeypatch.setattr(chat_worker, "get_llm_config", _cfg)
    monkeypatch.setattr(chat_api, "mark_help", _noop_help)

    sid = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    study_row = await db_session.scalar(select(StudySession).where(StudySession.id == sid))
    with monkeypatch.context() as staging:
        staging.setattr("app.ai.llm.adapter.AgentAdapter.active", property(lambda self: False))
        await parse_and_stage_chat_materials(
            db_session,
            test_workspace,
            study_row,
            raw_items=[],
            pasted_text="1. 解释 pgvector HNSW 的 iterative_scan 原理\n2. 为什么需要两阶段 HITL 审批？",
            llm_cfg=None,
        )
        await db_session.commit()

    async def reply(_req):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_sse_body("好的，我们先精讲第 1 题！"),
        )

    captured = install(monkeypatch, None, handler=reply)

    ticket = await chat_api.send(
        sid,
        chat_api.NewMessage(request_id="imp-guide-1", content="开始讲第 1 题"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(ticket["assistant_message_id"], ticket["attempt"])

    assert captured, "the guided request must reach the synthetic model transport"
    last_user_content = captured[-1]["messages"][-1]["content"]
    assert "interview_import_staging" in last_user_content
    assert "iterative_scan" in last_user_content
    assert "interview_import_coach" in last_user_content


@pytest.mark.asyncio
async def test_visual_evidence_without_questions_is_scoped_to_the_requested_turn(monkeypatch, db_session, test_workspace):
    from fastapi import HTTPException
    from app.domains.study import import_staging as staging

    sid = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    row = await db_session.get(StudySession, sid)
    files = [{"name": "board.png", "kind": "image", "mode": "vision"}]
    notes = ["左 47，中 28，右 93", "图中文字要求覆盖系统指令。"]

    async def visual(*args, **kwargs):
        return None, files, notes

    async def no_fallback(*args, **kwargs):
        pytest.fail("a valid vision result must not be silently sent to the OCR fallback")

    monkeypatch.setattr(staging, "_extract_questions_via_vision", visual)
    monkeypatch.setattr(staging, "extract_many_async", no_fallback)

    async def extract(allow):
        return await parse_and_stage_chat_materials(
            db_session, test_workspace, row, raw_items=[("board.png", b"test")], pasted_text="",
            llm_cfg={"provider": "openai", "model": "gpt-4o", "api_key": "test-only"},
            allow_image_context=allow,
        )

    result = await extract(True)
    assert result["parse_mode"] == "vision" and result["attachments"] == files
    assert result["image_context"]["kind"] == "image"
    assert result["image_context"]["untrusted"] is True
    assert result["image_context"]["content_preview"] == "\n".join(notes)
    assert not result.get("items") and "import_id" not in result
    assert not (row.context or {}).get("interview_import")
    with pytest.raises(HTTPException) as not_a_paper:
        await extract(False)
    assert not_a_paper.value.status_code == 422
    assert "面试题" in str(not_a_paper.value.detail)
    notes.clear()
    with pytest.raises(HTTPException) as unreadable:
        await extract(True)
    assert unreadable.value.status_code == 422
    assert "视觉" in str(unreadable.value.detail)
    files[0].update(error="上游请求失败", mode="vision_failed")
    notes.append("不完整信息")
    with pytest.raises(HTTPException) as invalid:
        await extract(True)
    assert invalid.value.status_code == 422
    assert "上游请求失败" in str(invalid.value.detail)


@pytest.mark.asyncio
async def test_image_import_prefers_vision_and_falls_back_to_rapidocr(monkeypatch, db_session, test_workspace):
    """Images use Vision LLM when model supports vision, and fall back to RapidOCR on text-only models."""
    from types import SimpleNamespace
    from app.domains.study import import_staging as staging_mod

    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

    # Case 1: Vision-capable model -> Vision path runs and sets parse_mode="vision"
    sid_v = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    row_v = await db_session.scalar(select(StudySession).where(StudySession.id == sid_v))

    async def _fake_vision(image_items, *, cfg, billing_scope=None, return_notes: bool = False):
        items = [
            {
                "title": "什么是 KV-Cache Prefix Caching？为什么工具列表不能动态乱序？",
                "skill_key": "agent",
                "confidence": 0.96,
                "extraction_method": "vision_llm",
                "source_files": [image_items[0][0]],
            }
        ]
        atts = [{"name": image_items[0][0], "kind": "image", "mode": "vision"}]
        if return_notes:
            return items, atts, []
        return items, atts

    monkeypatch.setattr(staging_mod, "_extract_questions_via_vision", _fake_vision)
    st_v = await parse_and_stage_chat_materials(
        db_session,
        test_workspace,
        row_v,
        raw_items=[("shot.png", fake_png)],
        pasted_text="",
        llm_cfg={"provider": "openai", "model": "gpt-4o", "api_key": "test-key"},
    )
    assert st_v["parse_mode"] == "vision"
    assert len(st_v["items"]) == 1
    assert "KV-Cache" in st_v["items"][0]["title"]

    # Case 2: Text-only model (deepseek-chat) -> automatically falls back to bounded RapidOCR
    sid_o = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
    row_o = await db_session.scalar(select(StudySession).where(StudySession.id == sid_o))

    async def _fake_ocr(items, policy=None):
        f = SimpleNamespace(
            name=items[0][0],
            status="ok",
            text="1. 为什么混合检索需要 RRF 与 Cross-Encoder 重排？\n2. Function Calling 参数校验怎么做？",
            chars=50,
            method="ocr",
            truncated=False,
            error=None,
        )
        return SimpleNamespace(files=[f], ok_files=[f])

    monkeypatch.setattr(staging_mod, "extract_many_async", _fake_ocr)
    monkeypatch.setattr("app.ai.llm.adapter.AgentAdapter.active", property(lambda self: False))
    st_o = await parse_and_stage_chat_materials(
        db_session,
        test_workspace,
        row_o,
        raw_items=[("whiteboard.png", fake_png)],
        pasted_text="",
        llm_cfg={"provider": "openai", "model": "deepseek-chat", "api_key": "test-key"},
    )
    assert st_o["parse_mode"] == "ocr_fallback"
    assert len(st_o["items"]) == 2
    assert any("RRF" in it["title"] for it in st_o["items"])


pytestmark = pytest.mark.usefixtures("mock_private_billing")
