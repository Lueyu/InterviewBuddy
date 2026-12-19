"""Pack 1 P0 regression tests: Prompt Inspector backend gating, source sanitization,
.txt numbered-question extraction, JSON-Object LLM extraction, async import-materials,
Grill intent preservation, and low-headroom tool pruning.
"""
from __future__ import annotations

import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from app.ai.llm.adapter import LLMCallResult
from app.api.v1 import study_chat as chat_api
from app.domains.bank.import_text import extract_structured_questions
from app.domains.study import chat as chat_worker
from app.domains.study.import_extract import (
    TEXT_EXTRACT_SYSTEM,
    extract_questions_from_text,
    parse_llm_extracted_questions,
)
from app.models import StudyMessage, StudySession
from fastapi import BackgroundTasks, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

REAL_CHAT18_TXT = """1.项目介绍和深挖
2.口述算法题
3.评测怎么做的
4.如何让大模型不使用先验知识
5.设计一个从prd需求编码-测试-上线-营销全流程的toc的app，支持预览、指标分析等。具体说明
各层间各阶段的通信和协议设计，上下文管理
沙盒等等。
6.pa的理解
7.数据特征工程
8.开放题
9.很多小问题忘记了
10.反问2min
(回答一>追问一>打断一>下一个问题。以此
往复。感觉面试官手里有一张很长的问题清单，
要在1h内把问题挨个问完，很累)
#24h新鲜面经#agent开发#agent面试
#面试经验howto
"""


def test_message_item_strips_trace_and_internal_source_debug_for_non_developers():
    row = SimpleNamespace(
        id=54,
        request_id="req-1",
        role="assistant",
        content="回答正文",
        status="completed",
        action="interview",
        sources=[
            {
                "id": 2,
                "kind": "user_memory",
                "label": "已确认记忆 · ProjectDecision",
                "text": json.dumps(
                    {
                        "memory_id": 2,
                        "type": "ProjectDecision",
                        "content": "用户名为 Lueyu",
                        "provenance": "user_statement",
                        "relevance_score": 0.4703,
                        "_debug": {"ce_score": 0.91},
                    },
                    ensure_ascii=False,
                ),
            }
        ],
        created_at="2026-12-07T08:00:00Z",
        attempt=1,
        error=None,
        model="deepseek-chat",
        project_id=None,
        coach={
            "mode": "auto",
            "agent_role": "interviewer",
            "active_skill": "grill",
            "trace": {
                "stage": "completed",
                "prompt_assembly_snapshot": {"total_tokens": 379},
                "spans": [{"name": "turn.study_chat"}],
                "calls": [{"prompt_tokens": 13498}],
            },
        },
    )

    user_view = chat_api.message_item(row, is_developer=False)
    assert "trace" not in user_view, "completed message must NOT expose coach.trace to standard users"
    src_text = user_view["sources"][0]["text"]
    assert "_debug" not in src_text
    assert "relevance_score" not in src_text
    assert "用户名为 Lueyu" in src_text

    # Generating message keeps ONLY minimal stage for progress UI, no engineering telemetry
    gen_row = SimpleNamespace(**{**row.__dict__, "status": "generating"})
    gen_user_view = chat_api.message_item(gen_row, is_developer=False)
    assert gen_user_view.get("trace") == {"stage": "completed"}

    # Developer / Owner view preserves full trace
    dev_view = chat_api.message_item(row, is_developer=True)
    assert dev_view["trace"]["prompt_assembly_snapshot"]["total_tokens"] == 379


def test_extract_structured_questions_extracts_all_numbered_questions_and_preserves_explicit_qa():
    # Case 1: Real /chat/18 .txt sample — must extract all 8 real questions (not swallow 2..3 and 5..8!)
    items = extract_structured_questions(REAL_CHAT18_TXT, include_numbered_answers=True)
    titles = [it["title"] for it in items]
    assert len(titles) >= 8, f"Expected >= 8 numbered items, got {len(titles)}: {titles}"
    assert any("项目介绍和深挖" in t for t in titles)
    assert any("口述算法题" in t for t in titles)
    assert any("评测怎么做的" in t for t in titles)
    assert any("先验知识" in t for t in titles)
    assert any("prd" in t.lower() for t in titles)
    assert any("pa" in t.lower() for t in titles)
    assert any("特征工程" in t for t in titles)
    assert any("开放题" in t for t in titles)
    # Multi-line continuation of Q5 must stay attached to Q5, not lost or split as junk
    q5 = next(it for it in items if "prd" in it["title"].lower())
    assert "沙盒" in (q5["title"] + " " + q5["answer"])

    # Case 2: Explicit Q&A with numbered bullet points inside answer MUST keep numbered bullets in answer!
    qa_text = (
        "问：RAG 检索召回不准怎么优化？\n"
        "答：\n"
        "1. 切块策略改为父子分块\n"
        "2. 引入 BM25 + 向量混合检索\n"
        "3. 增加 Cross-Encoder 重排\n"
        "问：Agent 工具调用失败如何兜底？\n"
        "答：指数退避重试 + 降级提示。\n"
    )
    qa_items = extract_structured_questions(qa_text, include_numbered_answers=True)
    assert len(qa_items) == 2, f"Explicit Q&A should yield 2 questions, got {qa_items}"
    assert "父子分块" in qa_items[0]["answer"]
    assert "重排" in qa_items[0]["answer"]


def test_text_extract_prompt_uses_json_object_and_separates_noise_notes():
    # Prompt must request JSON object (compatible with response_format=json_object)
    assert '"questions"' in TEXT_EXTRACT_SYSTEM
    assert "JSON 数组" not in TEXT_EXTRACT_SYSTEM

    raw_obj = json.dumps(
        {
            "questions": [
                {"title": "项目介绍和深挖", "skill_key": "agent", "confidence": 0.92},
                {"title": "如何让大模型不使用先验知识", "skill_key": "rag", "confidence": 0.9},
            ],
            "interview_notes": ["1h 快节奏连续追问打断", "反问 2min"],
        },
        ensure_ascii=False,
    )
    parsed = parse_llm_extracted_questions(raw_obj)
    assert len(parsed) == 2


@pytest.mark.asyncio
async def test_extract_questions_from_text_uses_workspace_cfg_and_disables_thinking(monkeypatch):
    from app.ai.llm.adapter import AgentAdapter

    captured_calls = []

    async def _fake_complete(self, messages, *, cfg=None, json_mode=False, billing_scope=None, timeout=None, **kw):
        captured_calls.append({"cfg": cfg, "json_mode": json_mode, "timeout": timeout})
        return LLMCallResult(
            ok=True,
            content=json.dumps(
                {
                    "questions": [
                        {"title": "项目介绍和深挖", "skill_key": "agent", "confidence": 0.9},
                        {"title": "口述算法题", "skill_key": "backend", "confidence": 0.85},
                        {"title": "评测怎么做的", "skill_key": "eval", "confidence": 0.9},
                    ],
                    "interview_notes": ["面试官节奏很快，持续打断追问"],
                },
                ensure_ascii=False,
            ),
        )

    # Simulate global adapter inactive while workspace cfg IS configured (BYOK / ws:1:llm)
    monkeypatch.setattr(AgentAdapter, "active", property(lambda self: False))
    monkeypatch.setattr(AgentAdapter, "complete", _fake_complete)

    ws_cfg = {"provider": "deepseek", "model": "deepseek-chat", "api_key": "sk-test-1234567890", "base_url": "https://api.deepseek.com/v1"}
    qs = await extract_questions_from_text(REAL_CHAT18_TXT, cfg=ws_cfg)
    assert len(captured_calls) == 1, "Must call LLM when workspace cfg is valid even if global adapter.active is False"
    assert captured_calls[0]["json_mode"] is True
    assert captured_calls[0]["cfg"].get("thinking_mode") == "disabled" or captured_calls[0]["cfg"].get("enable_thinking") is False
    assert len(qs) == 3


@pytest.mark.asyncio
async def test_extract_questions_rule_fallback_separates_noise_from_real_questions(monkeypatch):
    from app.ai.llm.adapter import AgentAdapter

    monkeypatch.setattr(AgentAdapter, "active", property(lambda self: False))
    qs, notes = await extract_questions_from_text(REAL_CHAT18_TXT, cfg=None, return_notes=True)
    titles = [q["title"] for q in qs]
    assert len(titles) >= 7, f"Expected >= 7 clean questions from real .txt, got {titles}"
    assert not any("忘记了" in t for t in titles), f"Noise '忘记了' leaked into questions: {titles}"
    assert not any("反问" in t for t in titles), f"Noise '反问2min' leaked into questions: {titles}"
    assert not any("#24h" in t for t in titles), f"Hashtags leaked into questions: {titles}"
    assert len(notes) >= 1, "Expected non-question metadata/comments captured in interview_notes"


@pytest.mark.asyncio
async def test_import_materials_returns_202_immediately_and_preserves_grill_intent(
    monkeypatch, db_session, test_workspace
):
    """POST /import-materials returns 202 with import_pending=True without blocking on parsing/LLM,
    and preserves Grill intent when the session requested grill."""
    from app.ai.llm.adapter import AgentAdapter

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(chat_api, "SessionLocal", factory, raising=False)

    # Create session with user's first message asking for Grill
    sid = (await chat_api.create(chat_api.StartSession(title="导入面试题，用grill形式帮我准备"), db_session, test_workspace))["id"]
    first_user = StudyMessage(
        session_id=sid,
        request_id="req-init-1",
        role="user",
        action="explain",
        content="导入面试题，用grill形式帮我准备，教会我每个题的思想和关联概念",
        status="completed",
        coach={"mode": "auto"},
    )
    db_session.add(first_user)
    await db_session.commit()

    upload = UploadFile(filename="新建 文本文档.txt", file=BytesIO(REAL_CHAT18_TXT.encode("utf-8")))
    bg = BackgroundTasks()

    # Even if parse_and_stage_chat_materials is slow, the HTTP endpoint must NOT have called it yet!
    called_sync = []
    orig_parse = None
    from app.domains.study import import_staging as staging_mod
    orig_parse = staging_mod.parse_and_stage_chat_materials

    async def _tracked_parse(*args, **kwargs):
        called_sync.append(True)
        return await orig_parse(*args, **kwargs)

    monkeypatch.setattr(staging_mod, "parse_and_stage_chat_materials", _tracked_parse)

    res = await chat_api.import_chat_materials(
        sid,
        bg,
        db_session,
        test_workspace,
        files=[upload],
        pasted_text="",
        instruction="",
        company="",
        level="",
        request_id="async-import-req-1",
    )
    assert res["import_pending"] is True
    assert res["import_staging"] is None
    assert len(called_sync) == 0, "POST /import-materials MUST NOT block synchronously on parsing/extraction!"
    assert len(bg.tasks) == 1, "Background processing task must be scheduled"

    # Now execute the scheduled background task (mocking generate_reply so we verify staging + Grill prompt)
    generated_calls = []

    async def _fake_generate(msg_id, attempt, **kw):
        generated_calls.append((msg_id, attempt))

    monkeypatch.setattr(chat_api, "generate_reply", _fake_generate)
    monkeypatch.setattr(AgentAdapter, "active", property(lambda self: False))

    task = bg.tasks[0]
    await task.func(*task.args, **task.kwargs)

    assert len(generated_calls) == 1
    async with factory() as verify_db:
        srow = await verify_db.scalar(select(StudySession).where(StudySession.id == sid))
        staging = (srow.context or {}).get("interview_import") or {}
        assert len(staging.get("items") or []) >= 7, f"Expected >= 7 extracted questions, got {staging.get('items')}"
        assert len(staging.get("interview_notes") or []) >= 1

        umsg = await verify_db.scalar(select(StudyMessage).where(StudyMessage.id == res["user_message_id"]))
        amsg = await verify_db.scalar(select(StudyMessage).where(StudyMessage.id == res["assistant_message_id"]))
        assert "grill" in umsg.content.lower() or "拷打" in umsg.content or "追问" in umsg.content
        assert amsg.action == "interview" or (amsg.coach or {}).get("active_skill") == "grill"


@pytest.mark.asyncio
async def test_orchestrator_prunes_tools_when_headroom_falls_below_1024(monkeypatch):
    """When native tool schemas starve output headroom below 1024 tokens (like /chat/18's 305-token crash),
    orchestrator must drop tools so the reply gets ample output tokens."""
    from types import SimpleNamespace

    import app.ai.harness.tools as harness_tools
    from app.ai.harness.loop import run_turn
    from app.config import get_settings
    from app.domains.study import chat as pkg
    from app.domains.study.chat.ports import StudyTurnRuntimePorts, build_study_turn_hooks

    captured_calls = []

    async def _fake_run_stream_attempt(
        adapter, cfg, model, messages, allowance, call, remaining, first_content_timeout, **kwargs
    ):
        captured_calls.append({"allowance": allowance, "tools": kwargs.get("tools")})
        return (
            LLMCallResult(
                ok=True,
                content="充足输出空间的完整回复" * 10,
                usage={"completion_tokens": 120},
                meta={"finish_reason": "stop"},
            ),
            [],
        )

    async def _fake_resolve_cfg(_pkg_mod, _turn, _deadline):
        return {"provider": "deepseek", "model": "deepseek-chat", "api_key": "sk-test"}

    monkeypatch.setattr(pkg, "resolve_turn_llm_config", _fake_resolve_cfg)
    monkeypatch.setattr(pkg, "AgentAdapter", lambda: SimpleNamespace(active=True))
    monkeypatch.setattr(
        harness_tools,
        "get_study_chat_native_tools",
        lambda **_kw: [{"type": "function", "function": {"name": "big_tool"}}],
    )

    profile = SimpleNamespace(
        tier="flash",
        identity="deepseek:deepseek-chat",
        capabilities={"text", "stream"},
        config={"provider": "deepseek", "model": "deepseek-chat", "api_key": "sk-test"},
        context=16000,
        output_tokens=6000,
    )

    # Simulate tool schemas consuming 15,600 tokens out of 16,000 context (leaving only 336 < 1024),
    # while tool-less messages consume only 1,200 tokens (leaving 14,736 >= 1024).
    hooks = build_study_turn_hooks(
        tutoring_profiles_fn=lambda *a, **kw: ([profile], {}),
        fit_messages_fn=lambda data, q, s, ctx, tools=None, **_kw: [{"role": "user", "content": q}],
        messages_tokens_fn=lambda msgs, tools=None, **_kw: 15600 if tools else 1200,
        run_stream_attempt_fn=_fake_run_stream_attempt,
    )

    saved = []

    async def _save(stage, **vals):
        saved.append((stage, vals))

    async def _fail(kind, msg, error_detail=None):
        raise AssertionError(f"Unexpected fail: {kind}: {msg}")

    turn = {
        "row": SimpleNamespace(id=18, workspace_id=1, context={}, active_mode="free"),
        "mode": "auto",
        "intent": SimpleNamespace(specialties=set()),
        "artifact": None,
        "prior": [],
        "coach": {},
        "action": "explain",
        "question": "帮我讲第 1 题",
        "instruction": "system",
        "request_data": {},
        "sources": [],
        "proactive_diagram": False,
        "message_id": 64,
        "attempt": 1,
        "submitted_at": 0.0,
        "has_bound_project": False,
    }
    settings = get_settings()
    trace = {"latency": {}, "calls": [], "preferred_tier": "flash", "reason": "auto"}
    await run_turn(
        turn,
        settings,
        deadline=10**12,
        trace=trace,
        save=_save,
        fail=_fail,
        language="zh-CN",
        ports=StudyTurnRuntimePorts(pkg),
        hooks=hooks,
    )

    assert len(captured_calls) == 1
    assert captured_calls[0]["tools"] is None, "Must drop tools when tool schemas starve output headroom below 1024"
    assert captured_calls[0]["allowance"] >= 4000, f"Expected ample output allowance, got {captured_calls[0]['allowance']}"

