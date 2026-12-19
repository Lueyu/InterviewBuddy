"""Black-box acceptance & regression suite for `/chat/19` deep audit & harness optimization (M1-M5).

Tests observable behavior and public contracts from SPEC.md without relying on internal implementation details.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from app.ai.harness.context import attach_prompt_debug
from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.harness.loop.react import BoundedReActBudget, run_bounded_react_loop
from app.ai.harness.routing.router import clear_route_decision_cache, route_hybrid_intent
from app.ai.harness.tools import AgentToolContext, agent_tools_prompt, get_study_chat_native_tools
from app.ai.llm.adapter import AgentAdapter, LLMCallResult, ToolCallItem, model_supports_vision
from app.ai.llm.model_registry import normalize_llm_registry_payload, save_llm_registry
from app.ai.llm.presets import model_capabilities_for
from app.ai.llm.stream import ChatCompletionStream, strip_dsml_markup
from app.ai.memory.long_term.budget_assembler import build_memory_context
from app.api.v1 import study_chat as chat_api
from app.config import get_settings
from app.domains.project.sources import _ensure_codekit
from app.domains.study import chat as chat_worker
from app.domains.study.blocks import block_prompt, extract_blocks
from app.domains.study.import_extract import _fast_extraction_cfg, parse_llm_extracted_questions
from app.domains.study.import_staging import parse_and_stage_chat_materials
from app.domains.study.routing_policy import profile as routing_profile
from app.domains.study.routing_policy import tutoring_intent, tutoring_profiles
from app.models import MemoryItem, Project, StudyMessage, StudySession
from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_llm_stream_transport import CONFIG, DONE, Body, event, frame, install

_ensure_codekit()
from codekit.autopilot import sources as autopilot_sources  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers & /chat/19 realistic fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture(autouse=True)
async def _dispose_global_engine_after_test():
    yield
    from app import db as app_db

    await app_db.engine.dispose()


def _sample_analogy_args() -> dict:
    return {
        "title": "评测兜底就像发布前的质检流水线",
        "summary": "通过确定性断言与多维打分防止模型退化",
        "core_intuition": "生成结果先经过结构化校验与离线门禁，再放行给用户。",
        "analogy": "像汽车出厂前的自动化检测线，不合格直接拦截在车间内。",
        "takeaway": "把评测兜底放到生成链路最外层。",
        "tags": ["评测", "兜底"],
    }


def _sample_diagram_dict(title: str = "Agentic RAG 分层架构") -> dict:
    return {
        "type": "diagram",
        "kind": "layered_architecture",
        "basis": "teaching",
        "title": title,
        "summary": "展示五层容错与评测兜底链路",
        "layers": [
            {
                "level": "L1",
                "label": "输入隔离",
                "tone": "teal",
                "nodes": [{"label": "Prompt Guard", "detail": "隔离不可信上下文"}],
            },
            {
                "level": "L5",
                "label": "评测兜底",
                "tone": "accent",
                "nodes": [{"label": "Gate Check", "detail": "格式与事实校验"}],
            },
        ],
        "edges": [[0, 1, "校验"]],
    }


def _sample_playbook_dict() -> dict:
    return {
        "type": "playbook",
        "title": "算法题口述答题框架",
        "summary": "30 秒定性 + 分层拆解 + 边界追问",
        "opening_pitch": "先明确时间复杂度与空间复杂度目标，再给核心数据结构。",
        "answer_layers": [
            {"tag": "定性", "content": "识别单调栈或滑动窗口模型"},
            {"tag": "实现", "content": "口述状态转移与边界条件"},
        ],
        "follow_ups": [
            {"question": "输入流无限长怎么办？", "key_point": "切换为固定窗口或采样统计"}
        ],
        "red_flags": ["未说明边界空输入处理"],
    }


def _sample_micro_check_dict() -> dict:
    return {
        "type": "micro_check",
        "title": "30 秒自测",
        "summary": "检验对评测兜底的理解",
        "kind": "single_choice",
        "prompt": "为何不能仅靠单次主观打分放行线上变更？",
        "options": ["缺乏可复现门禁与回归基线", "Token 成本一定更高"],
        "answer_index": 0,
        "explanation": "需要确定性回归门禁防止线上静默退化。",
        "retest_topic": "Agent 评测体系",
    }


class _DelayedReasoningBody(httpx.AsyncByteStream):
    """Yields periodic reasoning deltas past first_content_timeout before emitting content."""

    def __init__(self, delays_and_chunks: list[tuple[float, bytes]]) -> None:
        self._items = delays_and_chunks
        self.closed = False

    async def __aiter__(self):
        for delay, chunk in self._items:
            if delay > 0:
                await asyncio.sleep(delay)
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# M1: DSML Sanitizer, Reasoning Timeout Grace & Vision Registry
# ---------------------------------------------------------------------------

def test_m1_strip_dsml_markup_handles_paired_unclosed_and_stray_tags():
    clean, changed = strip_dsml_markup("普通中文回答，无任何 DSML 标签。")
    assert clean == "普通中文回答，无任何 DSML 标签。"
    assert changed is False

    # Real /chat/19 msg 70/72 fullwidth double-bar & single-bar DSML patterns
    polluted = (
        "我们先看结论。\n"
        "<｜｜DSML｜｜function_calls>\n"
        '<｜｜DSML｜｜invoke name="render_diagram">\n'
        '<｜｜DSML｜｜parameter name="title" string="true">图</｜｜DSML｜｜parameter>\n'
        "</｜｜DSML｜｜invoke>\n"
        "</｜｜DSML｜｜function_calls>\n"
        "<｜DSML｜tool_calls><｜DSML｜invoke name=\"render_table\"></｜DSML｜invoke></｜DSML｜tool_calls>"
    )
    cleaned, changed = strip_dsml_markup(polluted)
    assert changed is True
    assert "DSML" not in cleaned
    assert "我们先看结论。" in cleaned

    # Unclosed trailing DSML block
    trailing = "前置说明\n<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name=\"render_micro_check\""
    cleaned_t, changed_t = strip_dsml_markup(trailing)
    assert changed_t is True
    assert cleaned_t == "前置说明"
    assert "DSML" not in cleaned_t


@pytest.mark.asyncio
async def test_m1_chunked_dsml_stream_never_leaks_and_dsml_only_with_tools_does_not_fail_empty(
    monkeypatch, mock_private_billing
):
    # Split opening <｜｜DSML｜｜function_calls> across multiple SSE deltas
    deltas = [
        "这是有效正文。",
        "<｜",
        "｜DSML｜",
        "｜function_calls>",
        '<｜DSML｜invoke name="render_diagram"></｜DSML｜invoke>',
        "</｜｜DSML｜｜function_calls>",
        "后半句结论。",
    ]
    raw = b"".join(frame(d) for d in deltas) + frame(finish="stop") + DONE
    install(monkeypatch, Body([raw]))

    emitted: list[str] = []

    async def on_content(chunk: str) -> None:
        emitted.append(chunk)

    adapter = AgentAdapter()
    res = await adapter.complete(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}],
        cfg=CONFIG,
        stream=True,
        on_content=on_content,
    )
    assert res.ok is True
    joined = "".join(emitted)
    assert "DSML" not in joined
    assert "function_calls" not in joined
    assert "这是有效正文。" in joined
    assert "后半句结论。" in joined
    assert "DSML" not in (res.content or "")
    assert res.meta.get("dsml_stripped") is True

    # DSML-only output alongside tool_calls (msg 70 / msg 72 pattern) must NOT raise empty_content
    dsml_only_raw = (
        event(
            {
                "id": "dsml-only-1",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "content": '<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name="render_diagram"></｜｜DSML｜｜invoke></｜｜DSML｜｜function_calls>',
                        },
                        "finish_reason": None,
                    }
                ],
            }
        )
        + event(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_a1",
                                    "type": "function",
                                    "function": {"name": "render_analogy_card", "arguments": "{}"},
                                }
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        )
        + DONE
    )
    install(monkeypatch, Body([dsml_only_raw]))
    res_only = await adapter.complete(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}],
        cfg=CONFIG,
        tools=[{"type": "function", "function": {"name": "render_analogy_card", "parameters": {"type": "object"}}}],
        stream=True,
    )
    assert res_only.ok is True
    assert res_only.meta.get("dsml_stripped") is True
    assert "DSML" not in (res_only.content or "")
    assert len(res_only.tool_calls) == 1


@pytest.mark.asyncio
async def test_m1_reasoning_stream_timeout_grace_and_stalled_abort():
    # Active reasoning chunks arrive past first_content_timeout=0.12s -> succeeds
    body_active = _DelayedReasoningBody(
        [
            (0.02, frame(role="assistant", reasoning_content="步骤一思考...")),
            (0.08, frame(reasoning_content="步骤二思考...")),
            (0.08, frame(reasoning_content="步骤三思考...")),
            (0.02, frame("最终可见回答")),
            (0.0, frame(finish="stop") + DONE),
        ]
    )
    stream_ok = ChatCompletionStream(meta={}, started_at=time.monotonic(), first_content_timeout=0.12)
    resp_ok = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body_active)
    out = await stream_ok.read(resp_ok)
    assert out["content"] == "最终可见回答"
    assert "first_reasoning_ms" in stream_ok.meta

    # Completely stalled stream with no chunks -> still aborts on first_content_timeout
    from app.ai.llm.stream import StreamFailure

    stream_stall = ChatCompletionStream(meta={}, started_at=time.monotonic(), first_content_timeout=0.08)
    resp_stall = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body([], stall=True))
    with pytest.raises((StreamFailure, TimeoutError)):
        await asyncio.wait_for(stream_stall.read(resp_stall), timeout=2.0)


def test_m1_vision_capability_detection_and_stale_false_upgrade():
    for v_model in ("kimi-k3.1-pro", "kimi-k2.5", "kimi-vl", "qwen3-vl-plus", "glm-4.5v", "gpt-4o"):
        assert model_supports_vision({"model": v_model}) is True, f"{v_model} must support vision"
        assert model_capabilities_for(v_model)["vision"] is True

    assert model_supports_vision({"model": "deepseek-chat"}) is False

    # Stored v2 registry with stale capabilities={"vision": False} for kimi-k3.1-pro must auto-upgrade
    normalized = normalize_llm_registry_payload(
        {
            "version": 2,
            "default_model_id": "gateway::kimi-k3.1-pro",
            "providers": [
                {
                    "id": "gateway",
                    "provider": "openai",
                    "base_url": "https://gateway.example/v1",
                    "api_key": "sk-test-gateway",
                    "models": [
                        {
                            "id": "gateway::kimi-k3.1-pro",
                            "model": "kimi-k3.1-pro",
                            "label": "Kimi K3.1 Pro",
                            "enabled": True,
                            "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
                        }
                    ],
                }
            ],
        }
    )
    model_entry = normalized["providers"][0]["models"][0]
    assert model_entry["capabilities"]["vision"] is True


# ---------------------------------------------------------------------------
# M2: ReAct KV-Cache Preservation, Counting, Block Extraction & Visual Dedup
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_m2_react_keeps_tool_choice_auto_counts_visual_calls_and_sanitizes_dsml(
    monkeypatch, db_session, test_workspace
):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    calls_seen: list[dict] = []
    tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)

    async def fake_llm_caller(messages, passed_tools, tool_choice, round_no):
        calls_seen.append(
            {
                "round_no": round_no,
                "tool_choice": tool_choice,
                "tools": passed_tools,
                "messages": json.loads(json.dumps(messages, ensure_ascii=False)),
            }
        )
        if len(calls_seen) == 1:
            # Round 2 after initial visual tool call: return clean prose, no more tools
            return LLMCallResult(ok=True, content="这是结合视觉类比卡的最终文字精讲。", tool_calls=(), finish_reason="stop")
        return LLMCallResult(ok=True, content="兜底完成。", tool_calls=(), finish_reason="stop")

    initial = LLMCallResult(
        ok=True,
        content=(
            "前置导语。\n"
            '<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name="render_diagram"></｜｜DSML｜｜invoke></｜｜DSML｜｜function_calls>'
        ),
        tool_calls=(
            ToolCallItem(
                id="tc_vis_1",
                name="render_analogy_card",
                arguments=json.dumps(_sample_analogy_args(), ensure_ascii=False),
            ),
        ),
        finish_reason="tool_calls",
        usage={"prompt_tokens": 500, "completion_tokens": 80},
    )

    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[
            {"role": "system", "content": "You are a tutor."},
            {"role": "user", "content": "评测怎么做的？"},
        ],
        tools=tools,
        llm_caller=fake_llm_caller,
        session_factory=factory,
        ctx=AgentToolContext(workspace_id=test_workspace.id, session_id=1, message_id=1),
        allow_visual_tools=True,
        include_proposal_tools=False,
        budget=BoundedReActBudget(max_rounds=5, max_tool_calls=12, max_total_tokens=64_000),
    )

    assert len(calls_seen) == 1
    assert calls_seen[0]["tool_choice"] != "none"
    assert calls_seen[0]["tool_choice"] in (None, "auto")
    assert calls_seen[0]["tools"] == tools
    # Assistant message placed into working_messages must be stripped of DSML
    wire_str = json.dumps(calls_seen[0]["messages"], ensure_ascii=False)
    assert "DSML" not in wire_str
    # Visual render_* call MUST be counted in tool_calls_executed
    assert outcome.tool_calls_executed >= 1
    assert len(outcome.visual_blocks) == 1
    assert "DSML" not in outcome.final_text
    assert "最终文字精讲" in outcome.final_text


@pytest.mark.asyncio
async def test_m2_react_dsml_only_followup_never_revives_initial_dsml_and_caps_visual_retries(
    monkeypatch, db_session, test_workspace
):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)
    round_calls = 0

    async def fake_llm_caller(messages, passed_tools, tool_choice, round_no):
        nonlocal round_calls
        round_calls += 1
        assert tool_choice != "none"
        # Model keeps trying to emit another visual tool + DSML
        return LLMCallResult(
            ok=True,
            content='<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name="render_micro_check"></｜｜DSML｜｜invoke></｜｜DSML｜｜function_calls>',
            tool_calls=(
                ToolCallItem(
                    id=f"tc_vis_{round_calls + 1}",
                    name="render_diagram",
                    arguments=json.dumps(
                        {k: v for k, v in _sample_diagram_dict().items() if k != "type"},
                        ensure_ascii=False,
                    ),
                ),
            ),
            finish_reason="tool_calls",
            meta={"dsml_stripped": True},
        )

    initial = LLMCallResult(
        ok=True,
        content='<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name="render_table"></｜｜DSML｜｜invoke></｜｜DSML｜｜function_calls>',
        tool_calls=(
            ToolCallItem(
                id="tc_vis_1",
                name="render_analogy_card",
                arguments=json.dumps(_sample_analogy_args(), ensure_ascii=False),
            ),
        ),
        finish_reason="tool_calls",
        meta={"dsml_stripped": True},
    )

    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "讲解"},
        ],
        tools=tools,
        llm_caller=fake_llm_caller,
        session_factory=factory,
        ctx=AgentToolContext(workspace_id=test_workspace.id, session_id=1, message_id=1),
        allow_visual_tools=True,
        include_proposal_tools=False,
        budget=BoundedReActBudget(max_rounds=5, max_tool_calls=12, max_total_tokens=64_000, max_visual_followup_retries=1),
    )
    assert "DSML" not in outcome.final_text
    assert outcome.tool_calls_executed >= 1
    assert round_calls <= 2


def test_m2_extract_blocks_fault_tolerant_with_playbook_alias_invalid_sibling_and_trailing_prose():
    # Msg 68 real pattern: [diagram, playbook, micro_check] + trailing text
    payload = [_sample_diagram_dict(), _sample_playbook_dict(), _sample_micro_check_dict()]
    content = (
        "先看口述算法题思路：\n"
        "```study-blocks\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n```\n"
        "以上是核心答题路径。"
    )
    prose, blocks = extract_blocks(content, [])
    assert "study-blocks" not in prose
    assert "先看口述算法题思路" in prose
    assert "以上是核心答题路径" in prose
    assert len(blocks) == 3
    assert any(b.get("type") == "interview_playbook" for b in blocks)
    assert any(b.get("type") == "diagram" for b in blocks)
    assert any(b.get("type") == "micro_check" for b in blocks)

    # One corrupted sibling MUST NOT discard valid siblings or leak raw fence
    mixed = [
        _sample_diagram_dict("保留图"),
        {"type": "nonexistent_block_v99", "title": "坏块"},
        _sample_micro_check_dict(),
    ]
    mixed_text = "正文。\n```study-blocks\n" + json.dumps(mixed, ensure_ascii=False) + "\n```"
    prose2, blocks2 = extract_blocks(mixed_text, [])
    assert "study-blocks" not in prose2
    assert len(blocks2) == 2
    assert {b["type"] for b in blocks2} == {"diagram", "micro_check"}


def test_m2_block_prompt_suppresses_study_blocks_and_demo_when_visual_tools_enabled():
    prompt = block_prompt(
        "explain",
        "如何设计分布式缓存故障恢复？",
        [],
        language="zh-CN",
        include_visual_tools=True,
        omit_fence_instructions=True,
    )
    assert "study-blocks" not in prompt
    assert '"preset":"checkpoint"' not in prompt
    assert "故障窗口" not in prompt

    # Default call without omit_fence_instructions keeps PROMPT_REGISTRY frozen manifest parity
    default_prompt = block_prompt("explain", "如何设计分布式缓存故障恢复？", [], language="zh-CN")
    assert "study-blocks" in default_prompt


@pytest.mark.asyncio
async def test_m2_study_chat_deduplicates_duplicate_diagrams_and_recovers_from_dsml_only_text(
    monkeypatch, db_session, test_workspace, mock_private_billing
):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(
        chat_worker,
        "get_settings",
        lambda: get_settings().model_copy(
            update={
                "llm_provider": "deepseek",
                "llm_base_url": "https://api.deepseek.com",
                "llm_model": "deepseek-chat",
                "llm_api_key": "sk-test-m2-only",
                "study_strong_model": "",
                "study_strong_api_key": "",
            }
        ),
    )

    async def fake_resolve(*args, **kwargs):
        return {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "api_key": "sk-test-m2-only",
            "source": "env",
            "context_limit": 32768,
            "override_applied": False,
        }

    monkeypatch.setattr("app.domains.study.chat.turn_model_config.resolve_turn_llm_config", fake_resolve)
    monkeypatch.setattr(chat_worker, "resolve_turn_llm_config", fake_resolve)

    # Simulate LLM calling render_diagram once, then emitting duplicate diagram inside study-blocks + DSML
    dup_diag = _sample_diagram_dict("核心流程")
    call_idx = 0

    async def handler(request):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            raw = (
                event(
                    {
                        "id": "m2-r1",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "role": "assistant",
                                    "content": "<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name=\"render_table\"></｜｜DSML｜｜invoke></｜｜DSML｜｜function_calls>",
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_d1",
                                            "type": "function",
                                            "function": {
                                                "name": "render_diagram",
                                                "arguments": json.dumps(
                                                    {k: v for k, v in dup_diag.items() if k != "type"},
                                                    ensure_ascii=False,
                                                ),
                                            },
                                        }
                                    ],
                                },
                                "finish_reason": "tool_calls",
                            }
                        ],
                    }
                )
                + DONE
            )
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body([raw]))

        # Round 2: returns DSML-only + duplicate study-blocks fence
        raw2 = (
            frame(
                '<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name="render_micro_check"></｜｜DSML｜｜invoke></｜｜DSML｜｜function_calls>\n'
                "```study-blocks\n"
                + json.dumps([dup_diag], ensure_ascii=False)
                + "\n```"
            )
            + frame(finish="stop")
            + DONE
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body([raw2]))

    install(monkeypatch, Body([]), handler=handler)

    sid = (await chat_api.create(chat_api.StartSession(topic="M2 Dedup"), db_session, test_workspace))["id"]
    ticket = await chat_api.send(
        sid,
        chat_api.NewMessage(request_id=f"m2-{uuid4().hex}", content="解释一下评测兜底的架构流程"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    rid = ticket["assistant_message_id"]
    await chat_worker.generate_reply(rid, ticket["attempt"])

    row = await db_session.get(StudyMessage, rid)
    assert row is not None
    assert row.status == "completed", f"Expected completed, got {row.status} error={row.error!r}"
    assert "DSML" not in (row.content or "")
    assert "study-blocks" not in (row.content or "")
    assert (row.content or "").strip() != ""
    blocks = (row.coach or {}).get("blocks") or []
    assert len(blocks) == 1
    assert blocks[0]["type"] == "diagram"


# ---------------------------------------------------------------------------
# M3: Tool Gating, Honest Prompt Snapshot, Override, Memory Recall & Router
# ---------------------------------------------------------------------------

def test_m3_tool_registry_categorization_intent_gating_and_prompt_alignment(self_hosted_source_runtime):
    from app.ai.harness.contracts import PackContract

    # Code-capable default pack (Decision #3 Option A): always exposes 16 constant tools (11 core + 4 code_* + run_readonly_command)
    tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)
    names = [t["function"]["name"] for t in tools]
    assert {
        "describe_capabilities",
        "get_settings",
        "propose_settings_patch",
        "query_resources",
        "get_resource",
        "propose_resource_change",
        "run_workflow",
        "load_skill",
        "render_visual",
        "ui_navigate",
        "search_knowledge",
        "code_list_tree",
        "code_read_skeletons",
        "code_read_slices",
        "code_search_text",
        "run_readonly_command",
    } == set(names)
    assert len(tools) == 16

    # Non-code pack (management-consulting) gates off code_* and run_readonly_command -> exact 11 core tools
    consulting_pack = PackContract(
        id="management-consulting",
        capabilities=frozenset(),
        ui_capabilities={"repo_scan": False},
    )
    consulting_tools = get_study_chat_native_tools(
        include_project_tools=False, include_web_search_tools=False, pack=consulting_pack
    )
    consulting_names = [t["function"]["name"] for t in consulting_tools]
    assert not any(n.startswith("code_") for n in consulting_names)
    assert "run_readonly_command" not in consulting_names
    assert len(consulting_tools) == 11

    tool_tokens = DEFAULT_TOKEN_COUNTER.count_messages(
        [], tools=tools, provider="deepseek", model="deepseek-chat"
    ).tokens
    assert tool_tokens < 8000

    sha1 = hashlib.sha256(json.dumps(tools, sort_keys=False).encode("utf-8")).hexdigest()
    tools_2 = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)
    sha2 = hashlib.sha256(json.dumps(tools_2, sort_keys=False).encode("utf-8")).hexdigest()
    assert sha1 == sha2

    sys_prompt = agent_tools_prompt("zh-CN", include_project_tools=False)
    assert "`code_search_text`" not in sys_prompt
    assert "`code_read_slices`" not in sys_prompt


def test_m3_attach_prompt_debug_records_honest_prompt_assembly_snapshot():
    long_system = "系统指令：" + ("A" * 2400)
    long_user = "用户提问：" + ("B" * 1600)
    messages = [{"role": "system", "content": long_system}, {"role": "user", "content": long_user}]
    call_tools = get_study_chat_native_tools(
        include_proposal_tools=False,
        include_project_tools=False,
        include_visual_tools=True,
        include_import_tools=False,
    )
    trace: dict = {}
    selected = SimpleNamespace(
        tier="flash",
        context=32768,
        output_tokens=4096,
        config={"provider": "openai", "model": "kimi-k3.1-pro"},
    )
    call = {
        "provider": "openai",
        "requested_model": "kimi-k3.1-pro",
        "tier": "flash",
        "usage": {"prompt_tokens": 2500, "completion_tokens": 120},
        "finish_reason": "stop",
        "outcome": "completed",
    }
    turn = {
        "action": "explain",
        "mode": "free",
        "question": long_user,
        "coach": {},
        "request_data": {},
        "sources": [],
    }
    attach_prompt_debug(
        trace,
        messages=messages,
        call_tools=call_tools,
        selected=selected,
        call=call,
        turn=turn,
        allowance=20000,
        fit_meta={},
        tools_fallback_used=False,
    )
    snapshot = trace.get("prompt_assembly_snapshot") or (trace.get("prompt_debug") or {}).get("prompt_assembly_snapshot")
    assert snapshot is not None, "prompt_assembly_snapshot must be recorded in trace or prompt_debug"
    # Must reflect real tool schemas & messages tokens, never hardcoded 5 / 379
    layer0_tool_tokens = next(
        (b.get("tokens", 0) for b in snapshot.get("layer0_blocks", []) if b.get("kind") == "tool_schemas"),
        0,
    )
    tool_schema_tokens = (
        snapshot.get("tool_schemas_tokens")
        or snapshot.get("tool_schema_tokens")
        or layer0_tool_tokens
        or snapshot.get("tool_schemas", 0)
    )
    total_tokens = snapshot.get("total_tokens", 0)
    assert tool_schema_tokens > 500
    assert total_tokens > 1000


def test_m3_routing_policy_override_vs_auto_and_conceptual_how_question():
    settings = get_settings().model_copy(
        update={
            "llm_provider": "openai",
            "llm_base_url": "https://gateway.example/v1",
            "llm_model": "deepseek-v4-flash",
            "llm_api_key": "sk-test-flash",
            "study_flash_model": "deepseek-chat",
            "study_strong_provider": "openai",
            "study_strong_base_url": "https://gateway.example/v1",
            "study_strong_model": "deepseek-v4-pro",
            "study_strong_api_key": "sk-test-strong",
        }
    )

    # 1. Explicit override (kimi-k3.1-pro) MUST NOT be overwritten by study_flash_model/study_strong_model
    override_base = {
        "provider": "openai",
        "base_url": "https://gateway.example/v1",
        "model": "kimi-k3.1-pro",
        "api_key": "sk-test-kimi",
        "override_applied": True,
    }
    prof_flash = routing_profile(override_base, "flash", settings)
    assert prof_flash["model"] == "kimi-k3.1-pro"
    assert "thinking" not in prof_flash

    intent = tutoring_intent("explain", "如何让大模型不使用先验知识？", [], [], None, False)
    # General conceptual "如何..." question must stay on fast flash tier rather than slow reasoning strong tier
    assert intent.preferred_tier == "flash"

    override_profiles, _ = tutoring_profiles(override_base, settings, "auto", intent)
    assert override_profiles[0].config["model"] == "kimi-k3.1-pro"

    # 2. Default model with override_applied=False keeps normal auto tiering
    default_base = {
        "provider": "openai",
        "base_url": "https://gateway.example/v1",
        "model": "deepseek-v4-flash",
        "api_key": "sk-test-flash",
        "override_applied": False,
    }
    complex_intent = tutoring_intent(
        "explain",
        "在线上高并发分布式环境下，既要保证吞吐又要控制尾延迟，如何定位故障窗口并设计幂等恢复架构？",
        [],
        [],
        None,
        False,
    )
    auto_profiles, _ = tutoring_profiles(default_base, settings, "auto", complex_intent)
    assert auto_profiles[0].tier in ("flash", "strong")
    assert {p.tier for p in auto_profiles} >= {"flash", "strong"}


@pytest.mark.asyncio
async def test_m3_project_understanding_memory_recall_archived_filter_and_backfill(
    monkeypatch, db_session, test_workspace
):
    # Create one active Project and one archived Project
    active_proj = Project(
        workspace_id=test_workspace.id,
        name="InterviewBuddy",
        repo_url="https://github.com/Lueyu/InterviewBuddy",
        owner="Lueyu",
        repo="InterviewBuddy",
        branch="main",
        archived_at=None,
    )
    archived_proj = Project(
        workspace_id=test_workspace.id,
        name="ArchivedLegacy",
        repo_url="https://github.com/Lueyu/ArchivedLegacy",
        owner="Lueyu",
        repo="ArchivedLegacy",
        branch="main",
        archived_at=datetime.now(timezone.utc) - timedelta(days=10),
    )
    db_session.add_all([active_proj, archived_proj])
    await db_session.flush()

    m_active = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectUnderstanding",
        content="InterviewBuddy 采用 Bounded ReAct 与 Hybrid RAG 进行 AI 工程师面试辅导。",
        source="SYSTEM",
        source_ref=f"project:{active_proj.id}",
        meta={"project_id": active_proj.id, "project_name": "InterviewBuddy"},
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=datetime.now(timezone.utc),
        embedding_json=None,
    )
    m_archived = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectUnderstanding",
        content="ArchivedLegacy 是已归档的旧项目，不应在无绑定时召回。",
        source="SYSTEM",
        source_ref=f"project:{archived_proj.id}",
        meta={"project_id": archived_proj.id, "project_name": "ArchivedLegacy"},
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=datetime.now(timezone.utc),
        embedding_json=None,
    )
    db_session.add_all([m_active, m_archived])
    await db_session.commit()

    # Recall with project_id=None on a project-background question
    recalled = await build_memory_context(
        db_session,
        test_workspace.id,
        query="第 1 题：项目介绍和深挖",
        project_id=None,
    )
    recalled_texts = " ".join(str(item.get("text", "")) for item in recalled)
    assert "InterviewBuddy" in recalled_texts
    assert "ArchivedLegacy" not in recalled_texts


@pytest.mark.asyncio
async def test_m3_router_hybrid_reports_http_prototype_when_http_provider_active(monkeypatch):
    clear_route_decision_cache()
    monkeypatch.setenv("RAG_EMBEDDING_PROVIDER", "http")
    monkeypatch.setenv("RAG_EMBEDDING_BASE_URL", "https://embed.invalid/v1")
    monkeypatch.setenv("RAG_DISABLE_LOCAL_ONNX", "1")

    class _FakeHttpEmbedder:
        provider_name = "http"

        def embed_documents_sync(self, texts: list[str]) -> list[list[float]]:
            return [[0.01] * 16 for _ in texts]

        async def embed_query(self, text: str) -> list[float]:
            return [0.01] * 16

    monkeypatch.setattr("app.ai.rag.providers.get_embedding_provider", lambda: _FakeHttpEmbedder())
    monkeypatch.setattr("app.ai.harness.routing.vector_tier.get_embedding_provider", lambda: _FakeHttpEmbedder())

    decision = await route_hybrid_intent(
        "请帮我讲一下注意力缩放因子的作用",
        explicit_action="explain",
        flash_llm_config=None,
    )
    assert "onnx" not in decision.tier_used.lower()
    assert "onnx" not in decision.route_mode.lower()


# ---------------------------------------------------------------------------
# M4: Image Import VLM Routing, just_imported Lifecycle & Timing Attribution
# ---------------------------------------------------------------------------

def test_m4_fast_extraction_cfg_and_vision_notes_parsing():
    cfg = _fast_extraction_cfg({"provider": "deepseek", "model": "deepseek-chat"})
    assert cfg.get("thinking") == "disabled"

    raw_json = json.dumps(
        {
            "questions": [
                {"title": "项目介绍和深挖", "skill_key": "agent", "confidence": 0.95},
                {"title": "口述算法题", "skill_key": "backend", "confidence": 0.9},
            ],
            "interview_notes": ["一面 45min，反问 5min", "面试官侧重系统稳定性"],
        },
        ensure_ascii=False,
    )
    questions, notes = parse_llm_extracted_questions(raw_json, return_notes=True)
    assert len(questions) == 2
    assert notes == ["一面 45min，反问 5min", "面试官侧重系统稳定性"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_m4_import_staging_uses_session_vision_model_and_preserves_notes(
    monkeypatch, db_session, test_workspace, secrets_key, mock_private_billing
):
    # Configure v2 registry with kimi-k3.1-pro (explicitly marked vision=False in DB to also test stale-False upgrade)
    registry_payload = {
        "version": 2,
        "default_model_id": "gateway::deepseek-v4-flash",
        "fast_model_id": "gateway::deepseek-v4-flash",
        "providers": [
            {
                "id": "gateway",
                "provider": "openai",
                "base_url": "https://gateway.invalid/v1",
                "api_key": "sk-test-m4-gateway",
                "models": [
                    {
                        "id": "gateway::deepseek-v4-flash",
                        "model": "deepseek-v4-flash",
                        "label": "DeepSeek Flash",
                        "enabled": True,
                        "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
                    },
                    {
                        "id": "gateway::kimi-k3.1-pro",
                        "model": "kimi-k3.1-pro",
                        "label": "Kimi K3.1 Pro",
                        "enabled": True,
                        "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
                    },
                ],
            }
        ],
    }
    await save_llm_registry(registry_payload, workspace_id=test_workspace.id, session=db_session)

    sid = (await chat_api.create(chat_api.StartSession(topic="Import Vision"), db_session, test_workspace))["id"]
    study_row = await db_session.get(StudySession, sid)
    assert study_row is not None
    study_row.context = {**(study_row.context or {}), "active_model_id": "gateway::kimi-k3.1-pro"}
    await db_session.commit()

    # Valid tiny 1x1 PNG bytes
    tiny_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
    )

    seen_models: list[str] = []

    async def handler(request):
        body = json.loads(request.content)
        seen_models.append(body["model"])
        vlm_payload = json.dumps(
            {
                "questions": [
                    {"title": "项目介绍和深挖", "skill_key": "agent", "confidence": 0.94},
                    {"title": "评测怎么做的", "skill_key": "eval", "confidence": 0.91},
                ],
                "interview_notes": ["面试时长 50 分钟"],
            },
            ensure_ascii=False,
        )
        return httpx.Response(
            200,
            json={
                "id": "vlm-1",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": vlm_payload}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 60, "total_tokens": 1260},
            },
        )

    install(monkeypatch, Body([]), handler=handler)

    staging = await parse_and_stage_chat_materials(
        db_session,
        test_workspace,
        study_row,
        raw_items=[("面经截图.png", tiny_png)],
        model_id="gateway::kimi-k3.1-pro",
    )
    assert seen_models == ["kimi-k3.1-pro"]
    assert staging["parse_mode"] == "vision"
    assert len(staging["items"]) == 2
    assert staging.get("interview_notes") == ["面试时长 50 分钟"]


@pytest.mark.asyncio
async def test_m4_import_materials_sets_just_imported_and_separates_import_parse_ms(
    monkeypatch, db_session, test_workspace, mock_private_billing
):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_api, "SessionLocal", factory)

    captured_generate_calls: list[dict] = []

    async def fake_parse_and_stage(*args, **kwargs):
        await asyncio.sleep(0.05)
        return {
            "import_id": 99,
            "source_label": "面经.md",
            "parse_mode": "text",
            "active_index": 0,
            "items": [
                {
                    "item_id": 1,
                    "order_no": 1,
                    "title": "项目介绍和深挖",
                    "suggested_skill_key": "agent",
                    "teach_status": "pending",
                    "selected_to_save": True,
                }
            ],
        }

    async def fake_generate_reply(message_id, attempt, *, submitted_at=None, accepted_at=None, **kwargs):
        captured_generate_calls.append(
            {
                "message_id": message_id,
                "attempt": attempt,
                "submitted_at": submitted_at,
                "accepted_at": accepted_at,
            }
        )
        async with factory() as peer:
            msg = await peer.get(StudyMessage, message_id)
            if msg is not None:
                msg.status = "completed"
                msg.content = "已为你提取 1 道面试题，请问你想如何继续？"
                msg.expires_at = None
                await peer.commit()

    monkeypatch.setattr("app.domains.study.import_staging.parse_and_stage_chat_materials", fake_parse_and_stage)
    monkeypatch.setattr(chat_api, "generate_reply", fake_generate_reply)

    sid = (await chat_api.create(chat_api.StartSession(topic="Import Timing"), db_session, test_workspace))["id"]
    tasks = BackgroundTasks()
    resp = await chat_api.import_chat_materials(
        sid,
        tasks,
        db_session,
        test_workspace,
        files=[],
        pasted_text="1. 项目介绍和深挖\n2. 评测怎么做的",
        instruction="导入面经",
        model_id="gateway::kimi-k3.1-pro",
        request_id=f"imp-{uuid4().hex}",
    )
    assert resp["status"] == "generating"
    # Run the scheduled background task directly
    for task in tasks.tasks:
        await task.func(*task.args, **task.kwargs)

    assert len(captured_generate_calls) == 1
    call_info = captured_generate_calls[0]
    # Fresh post-parse submitted_at should be >= accepted_at (not pre-parse start)
    assert call_info["submitted_at"] is not None
    if call_info["accepted_at"] is not None:
        assert call_info["submitted_at"] >= call_info["accepted_at"]

    row = await db_session.get(StudySession, sid)
    assert row is not None
    await db_session.refresh(row)
    staging = (row.context or {}).get("interview_import") or {}
    assert staging.get("just_imported") is True
    assert row.context.get("active_model_id") == "gateway::kimi-k3.1-pro"

    # Follow-up message omitting model_id preserves active_model_id
    follow_tasks = BackgroundTasks()
    await chat_api.send(
        sid,
        chat_api.NewMessage(request_id=f"follow-{uuid4().hex}", content="请精讲第 1 题"),
        follow_tasks,
        db_session,
        test_workspace,
    )
    await db_session.refresh(row)
    assert (row.context or {}).get("active_model_id") == "gateway::kimi-k3.1-pro"

    # Patching active_index clears just_imported
    await chat_api.patch_chat_import_staging(
        sid,
        chat_api.ImportStagingPatchReq(active_index=0),
        db_session,
        test_workspace,
    )
    await db_session.refresh(row)
    assert ((row.context or {}).get("interview_import") or {}).get("just_imported") is False


# ---------------------------------------------------------------------------
# M5: GitHub ?recursive=1 Single Request, Truncated Fallback, Isolation & Win10054
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_m5_github_recursive_tree_single_call_truncated_fallback_and_credential_isolation(monkeypatch):
    sha = "a" * 40
    tree_sha = "b" * 40
    project = {"kind": "github", "owner": "Lueyu", "repo": "InterviewBuddy", "branch": "main"}

    # 1. Single-call ?recursive=1 when truncated=False, ignoring global GITHUB_TOKEN
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_forbidden_global_token")
    requests_seen: list[httpx.Request] = []

    async def handler_ok(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        assert "ghp_forbidden_global_token" not in request.headers.get("authorization", "")
        if request.url.path.endswith(f"/git/trees/{tree_sha}"):
            assert request.url.params.get("recursive") == "1"
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": "server/app/main.py", "type": "blob", "sha": "1" * 40, "size": 120},
                        {"path": ".env", "type": "blob", "sha": "2" * 40, "size": 20},
                    ],
                    "truncated": False,
                },
            )
        raise AssertionError(f"Unexpected path: {request.url}")

    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: orig_client(transport=httpx.MockTransport(handler_ok), **kw))

    page = await autopilot_sources.fetch_manifest_page(
        project,
        {"target_sha": sha, "tree_sha": tree_sha},
        None,
        {},
    )
    assert len(requests_seen) == 1
    assert page["complete"] is True
    assert page["next_cursor"] is None
    assert any(e["path"] == "server/app/main.py" for e in page["entries"])

    # 2. Fallback to BFS when recursive=1 returns truncated=True
    bfs_requests: list[str] = []

    async def handler_truncated(request: httpx.Request) -> httpx.Response:
        bfs_requests.append(str(request.url))
        if request.url.params.get("recursive") == "1":
            return httpx.Response(200, json={"tree": [], "truncated": True})
        if request.url.path.endswith(f"/git/trees/{tree_sha}"):
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": "src", "type": "tree", "sha": "c" * 40},
                        {"path": "README.md", "type": "blob", "sha": "d" * 40, "size": 50},
                    ],
                    "truncated": False,
                },
            )
        if request.url.path.endswith("c" * 40):
            return httpx.Response(
                200,
                json={"tree": [{"path": "index.py", "type": "blob", "sha": "e" * 40, "size": 10}], "truncated": False},
            )
        raise AssertionError(f"Unexpected path: {request.url}")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: orig_client(transport=httpx.MockTransport(handler_truncated), **kw))

    p1 = await autopilot_sources.fetch_manifest_page(
        project,
        {"target_sha": sha, "tree_sha": tree_sha},
        None,
        {"github_token": "explicit-ws-token"},
    )
    assert p1["complete"] is False
    assert p1["next_cursor"] is not None
    all_entries = list(p1["entries"])
    cursor = p1["next_cursor"]
    pages = 1
    while cursor is not None and pages < 5:
        nxt = await autopilot_sources.fetch_manifest_page(
            project,
            {"target_sha": sha, "tree_sha": tree_sha},
            cursor,
            {"github_token": "explicit-ws-token"},
        )
        all_entries.extend(nxt["entries"])
        cursor = nxt["next_cursor"]
        pages += 1
    assert cursor is None
    assert any(e["path"] == "src/index.py" for e in all_entries)


@pytest.mark.asyncio
async def test_m5_windows_winerror_10054_exception_handler_suppresses_benign_disconnect(monkeypatch):
    monkeypatch.setattr(
        get_settings(),
        "database_url",
        "postgresql+asyncpg://interviewbuddy:synthetic_24_char_pw_123456@127.0.0.1:5432/interviewbuddy_core_test",
    )
    monkeypatch.setattr(get_settings(), "api_token", "synthetic-owner-token-24chars-min")
    import app.main as app_main

    # Test with a dedicated loop + patched lifespan dependencies so no external DB/worker is touched
    loop = asyncio.get_running_loop()
    prev_handler = loop.get_exception_handler()
    forwarded: list[dict] = []

    def spy_default(lp, context):
        forwarded.append(context)

    loop.set_exception_handler(spy_default)

    # Check if app.main exposes a helper or installs during lifespan
    handler_fn = getattr(app_main, "_win_proactor_exception_handler", None)
    if handler_fn is None:
        # Exercise lifespan with harmless stubs to verify handler installation on Windows
        monkeypatch.setattr(app_main, "configure_logging", lambda *a, **kw: None)
        async def _noop(*a, **kw):
            return None
        monkeypatch.setattr(app_main, "recover_study_chat", _noop)
        monkeypatch.setattr(app_main, "recover_live_exam_tasks", _noop)
        monkeypatch.setattr(app_main, "recover_interrupted_knowledge_jobs", _noop)
        monkeypatch.setattr(app_main, "refresh_active_tier1_experiments", _noop)
        monkeypatch.setattr(app_main, "shutdown_active_generations", _noop)
        monkeypatch.setattr(app_main, "shutdown_live_exam_tasks", _noop)
        monkeypatch.setattr(app_main, "shutdown_knowledge_tasks", _noop)
        monkeypatch.setattr(app_main, "close_model_clients", _noop)
        monkeypatch.setattr(app_main, "run_podcast_worker", lambda: asyncio.sleep(3600))
        monkeypatch.setattr(app_main, "run_tier1_override_refresher", lambda: asyncio.sleep(3600))
        monkeypatch.setattr(app_main.sys, "platform", "win32")
        # Stub engine/Base metadata create_all
        class _DummyConn:
            async def run_sync(self, fn):
                return None

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        async def _raise_recovery_blocked(*a, **kw):
            raise app_main.RecoveryBlocked()

        monkeypatch.setattr(app_main, "require_normal", _raise_recovery_blocked)
        monkeypatch.setattr(app_main, "engine", SimpleNamespace(begin=lambda: _DummyConn(), dispose=_noop))
        monkeypatch.setattr(app_main, "SessionLocal", lambda: _DummyConn())

        try:
            async with app_main.lifespan(app_main.app):
                installed = loop.get_exception_handler()
                assert installed is not None
                err_10054 = ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host")
                err_10054.winerror = 10054
                installed(loop, {"message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost", "exception": err_10054})
                assert len(forwarded) == 0

                other_err = RuntimeError("unrelated loop bug")
                installed(loop, {"message": "Unhandled error", "exception": other_err})
                assert len(forwarded) == 1
        finally:
            loop.set_exception_handler(prev_handler)
    else:
        try:
            err_10054 = ConnectionResetError(10054, "Connection reset")
            err_10054.winerror = 10054
            handler_fn(
                loop,
                {"message": "Exception in callback _ProactorBasePipeTransport._call_connection_lost", "exception": err_10054},
                previous_handler=spy_default,
            )
            assert len(forwarded) == 0

            other_err = RuntimeError("unrelated loop bug")
            handler_fn(loop, {"message": "Unhandled", "exception": other_err}, previous_handler=spy_default)
            assert len(forwarded) == 1
        finally:
            loop.set_exception_handler(prev_handler)


# ---------------------------------------------------------------------------
# Gate 2 Permanent Regression Cases (a)-(d)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_gate2_react_blocks_pruned_tool_call_execution(monkeypatch, db_session, test_workspace):
    from app.ai.harness.contracts import PackContract

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    consulting_pack = PackContract(
        id="management-consulting",
        capabilities=frozenset(),
        ui_capabilities={"repo_scan": False},
    )
    tools = get_study_chat_native_tools(
        include_project_tools=False,
        include_web_search_tools=False,
        pack=consulting_pack,
    )
    assert all(t["function"]["name"] != "code_search_text" for t in tools)

    async def fake_caller(messages, passed_tools, tool_choice, round_no):
        return LLMCallResult(ok=True, content="未绑定项目时不执行源码检索。", tool_calls=(), finish_reason="stop")

    initial = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(
            ToolCallItem(id="tc_pruned_1", name="code_search_text", arguments='{"query":"orchestrator"}'),
        ),
        finish_reason="tool_calls",
    )

    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "看看源码"},
        ],
        tools=tools,
        llm_caller=fake_caller,
        session_factory=factory,
        ctx=AgentToolContext(workspace_id=test_workspace.id, session_id=1, message_id=1),
        allow_visual_tools=True,
        include_proposal_tools=False,
    )
    assert any(
        s.tool_name == "code_search_text" and s.status == "error" and s.error_code == "unknown_or_forbidden_tool"
        for s in outcome.steps
    )
    assert "未绑定项目" in outcome.final_text


@pytest.mark.asyncio
async def test_gate2_turn_loader_embedding_backfill_commits_and_nl_ambiguous_filters(
    monkeypatch, db_session, test_workspace
):
    from app.domains.study.chat import turn_loader

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)

    proj_a = Project(
        workspace_id=test_workspace.id,
        name="InterviewBuddy",
        repo_url="https://github.com/Lueyu/InterviewBuddy",
        owner="Lueyu",
        repo="InterviewBuddy",
        branch="main",
        archived_at=None,
    )
    proj_b = Project(
        workspace_id=test_workspace.id,
        name="AlphaBot",
        repo_url="https://github.com/Lueyu/AlphaBot",
        owner="Lueyu",
        repo="AlphaBot",
        branch="main",
        archived_at=None,
    )
    db_session.add_all([proj_a, proj_b])
    await db_session.flush()

    mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectUnderstanding",
        content="InterviewBuddy 使用 PostgreSQL pgvector 与 Bounded ReAct 驱动面试辅导。",
        source="SYSTEM",
        source_ref=f"project:{proj_a.id}",
        meta={"project_id": proj_a.id, "project_name": "InterviewBuddy"},
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=datetime.now(timezone.utc),
        embedding_model="",
        embedding_json=None,
    )
    mem_non_project = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="KnowledgeGapSignal",
        tier=MemoryItem.TIER_LONG_TERM,
        content="在系统项目架构设计面试中，需要重点巩固长短期记忆检索与降级策略。",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=datetime.now(timezone.utc),
        embedding_model="",
        embedding_json=None,
    )
    db_session.add_all([mem, mem_non_project])
    await db_session.flush()

    sid = (await chat_api.create(chat_api.StartSession(topic="Gate2 Backfill"), db_session, test_workspace))["id"]
    sess_row = await db_session.get(StudySession, sid)
    await db_session.commit()
    mem_id = mem.id

    class _Fake512Embedder:
        model_id = "fake-bge-512"
        dim = 512

        async def embed_documents(self, texts):
            return [[0.05] * 512 for _ in texts]

        def embed_documents_sync(self, texts):
            return [[0.05] * 512 for _ in texts]

        async def embed_query(self, text):
            return [0.05] * 512

        def embed_query_sync(self, text):
            return [0.05] * 512

    fake_emb = _Fake512Embedder()
    monkeypatch.setattr("app.ai.memory.long_term.ranking.get_embedding_provider", lambda: fake_emb)
    monkeypatch.setattr("app.ai.rag.providers.get_embedding_provider", lambda: fake_emb)
    monkeypatch.setattr("app.ai.memory.long_term.ranking.get_rerank_provider", lambda: None)

    async def _noop_save(*a, **kw):
        return None

    # 1. With nl_ambiguous_projects non-empty, ambiguous project memories are excluded
    ambig_trace: dict = {}
    turn_ambig = {
        "question": "介绍一下项目架构",
        "action": "explain",
        "project_id": None,
        "row": sess_row,
        "history": [],
        "prior": [],
        "sources": [],
        "project_relevant": True,
        "has_bound_project": False,
        "has_unarchived_projects": True,
        "nl_ambiguous_projects": ["InterviewBuddy", "AlphaBot"],
        "coach": {"trace": ambig_trace},
        "trace": ambig_trace,
    }
    await turn_loader._gather_sources(db_session, turn_ambig, timeout=5.0, save=_noop_save)
    mem_trace = turn_ambig["coach"]["trace"].get("memory_context") or {}
    ambig_recalled_ids = mem_trace.get("recalled_ids") or []
    assert len(ambig_recalled_ids) > 0, f"Expected non-project memory recall to run, got {mem_trace}"
    assert mem_id not in ambig_recalled_ids
    assert all(
        "InterviewBuddy 使用 PostgreSQL" not in str(s.get("text", ""))
        for s in turn_ambig["sources"]
    )

    # 2. With use_parallel=False (only 1 branch: memory, since need_dossier_fetch=False) and no ambiguity,
    # ensure_memory_embeddings flush() + turn_loader commit() persists embedding_json to DB
    backfill_trace: dict = {}
    turn_backfill = {
        "question": "详细介绍 InterviewBuddy 项目的 Bounded ReAct 架构",
        "action": "explain",
        "project_id": None,
        "row": sess_row,
        "history": [],
        "prior": [],
        "sources": [],
        "project_relevant": True,
        "has_bound_project": False,
        "has_unarchived_projects": False,  # forces need_dossier_fetch=False -> concurrent_branches=1 -> use_parallel=False
        "nl_ambiguous_projects": [],
        "coach": {"trace": backfill_trace},
        "trace": backfill_trace,
    }
    await turn_loader._gather_sources(db_session, turn_backfill, timeout=5.0, save=_noop_save)

    async with factory() as verify_sess:
        persisted = await verify_sess.get(MemoryItem, mem_id)
        assert persisted is not None
        assert isinstance(persisted.embedding_json, list) and len(persisted.embedding_json) == 512


def test_gate2_tool_fit_attach_prompt_debug_zero_tools_ignores_stale_fit_meta():
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    trace: dict = {}
    selected = SimpleNamespace(
        tier="flash",
        context=32768,
        output_tokens=4096,
        config={"provider": "openai", "model": "deepseek-chat"},
    )
    call = {
        "provider": "openai",
        "requested_model": "deepseek-chat",
        "tier": "flash",
        "usage": {"prompt_tokens": 50, "completion_tokens": 10},
        "finish_reason": "stop",
        "outcome": "completed",
    }
    turn = {
        "action": "explain",
        "mode": "free",
        "question": "hi",
        "coach": {},
        "request_data": {},
        "sources": [],
    }
    attach_prompt_debug(
        trace,
        messages=messages,
        call_tools=None,
        selected=selected,
        call=call,
        turn=turn,
        allowance=20000,
        fit_meta={"tools_tokens_est": 9999},
        tools_fallback_used=True,
    )
    snapshot = trace.get("prompt_assembly_snapshot") or (trace.get("prompt_debug") or {}).get("prompt_assembly_snapshot")
    assert snapshot is not None
    layer0_tool_tokens = next(
        (b.get("tokens", 0) for b in snapshot.get("layer0_blocks", []) if b.get("kind") == "tool_schemas"),
        0,
    )
    assert snapshot.get("tool_schemas_tokens", 0) == 0
    assert layer0_tool_tokens == 0


def test_gate2_extract_blocks_indented_fence_and_same_line_trailing_prose():
    payload = [_sample_diagram_dict("缩进围栏图"), _sample_micro_check_dict()]
    content = (
        "前面导语。\n"
        "  ```study-blocks\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n  ``` 继续同行正文"
    )
    prose, blocks = extract_blocks(content, [])
    assert len(blocks) == 2
    assert "study-blocks" not in prose
    assert "前面导语。" in prose
    assert "继续同行正文" in prose


# ---------------------------------------------------------------------------
# Eval Remediation M2: ReAct Dedup/Caps, Timeout Grace & Clarification Gate
# ---------------------------------------------------------------------------

class _DummyAsyncSessionCtx:
    async def __aenter__(self):
        return SimpleNamespace(scalar=lambda *a, **kw: None)

    async def __aexit__(self, *args):
        return False


def test_visual_inspection_matches_multiple_terms_and_known_aliases_only():
    from app.ai.harness.tools.generic.errors import resolve_harness_registry

    visuals = resolve_harness_registry().visuals
    for query in ["diagram state machine", "STATE   render_diagram", "state machine diagram"]:
        [item] = visuals.describe(query)
        assert item["kind"] == "diagram"
        assert item["args_schema"]["properties"]["node_details"]["type"] == "array"
    assert visuals.describe("diagram fabricated_filter") == []


def test_diagram_retry_names_only_actual_evidence_indices_and_a_safe_example_mode():
    from app.ai.harness.tools.generic.visual_tool import RENDER_VISUAL_SPEC, validate_render_visual_call

    spec = {"title": "State", "summary": "Explain transitions", "kind": "state",
            "nodes": ["start", "end"], "edges": [[0, 1, "advance"]], "basis": "project", "sources": [0, 1]}
    unavailable = [
        {"kind": "scope_gap"}, {"kind": "user_memory"},
        {"kind": "project_code", "path": "private.txt"},
        {"kind": "project_code", "path": "claimed.py", "provenance": "user_statement"},
    ]
    for sources in ([], unavailable, [{"kind": "scope_gap"}]):
        block, error = validate_render_visual_call("diagram", spec, sources)
        assert block is None and error["error_code"] == "VISUAL_VALIDATION_FAILED"
        assert "No verified code indices" in error["message"]
        assert 'basis="teaching"' in error["message"] and "sources=[]" in error["message"]
    for i in (2, 3):
        assert validate_render_visual_call("diagram", {**spec, "sources": [i]}, unavailable)[0] is None
    real = [*unavailable, {"kind": "project_code", "path": "verified.py"}]
    block, error = validate_render_visual_call("diagram", spec, real)
    assert block is None and "Verified code indices: [4]" in error["message"]
    assert all(path not in error["message"] for path in ("private.txt", "claimed.py", "verified.py"))
    block, error = validate_render_visual_call("diagram", {**spec, "sources": [4]}, real)
    assert error is None and block["basis"] == "project" and block["sources"] == [4]
    assert 'basis="teaching"' in RENDER_VISUAL_SPEC.description and "sources=[]" in RENDER_VISUAL_SPEC.description
    assert spec["basis"] == "project" and spec["sources"] == [0, 1]


def test_diagram_repair_reports_safe_fields_and_never_invents_project_sources():
    from app.ai.harness.tools.generic.visual_tool import validate_render_visual_call

    spec = {"title": "Flow", "summary": "Exercise", "kind": "state",
            "nodes": ["start", "end"], "edges": [[0, 1, "advance"]]}
    private = "untrusted-field-do-not-echo"
    block, err = validate_render_visual_call("diagram", {**spec, "type": "diagram", private: private})
    assert block is None and err["error_code"] == "INVALID_VISUAL_SPEC"
    assert "extra_forbidden" in err["message"] and "nodes" in err["message"]
    assert private not in json.dumps(err) and len(err["message"]) < 640
    block, err = validate_render_visual_call("diagram", {**spec, "title": {"payload": private}})
    assert block is None and "spec.title" in err["message"] and private not in json.dumps(err)
    for invalid in ([private, private], {"0": private}):
        block, err = validate_render_visual_call("diagram", {**spec, "node_details": invalid})
        assert block is None and err["error_code"] == "INVALID_VISUAL_SPEC"
        assert "spec.node_details" in err["message"] and private not in json.dumps(err)
        assert "label" in err["message"] and "detail" in err["message"] and "optional" in err["message"].lower()
        assert len(err["message"]) < 640
    project = {**spec, "basis": "project", "sources": [0]}
    block, err = validate_render_visual_call("diagram", project, [{"kind": "scope_gap"}])
    assert block is None and err["error_code"] == "VISUAL_VALIDATION_FAILED"
    assert 'basis="teaching"' in err["message"] and "sources" in err["message"]
    assert project["basis"] == "project"
    block, err = validate_render_visual_call("diagram", project, [{"kind": "project_code", "path": "app.py"}])
    assert err is None and block["basis"] == "project"
    block, err = validate_render_visual_call("diagram", spec)
    assert err is None and block["basis"] == "teaching" and not block["sources"]


@pytest.mark.asyncio
@pytest.mark.parametrize("next_read", [False, True])
@pytest.mark.parametrize("describe", [False, True])
async def test_visual_retry_keeps_current_bounded_reads_without_unmasking_history(next_read, describe):
    from app.ai.harness.loop.react_helpers import PER_TOOL_OUTPUT_BUDGET, ReActStepRecord

    # The names can collide with an earlier turn. Pin observations by their wire position.
    old = {"role": "tool", "tool_call_id": "src", "content": "old" * 400}
    limits = PER_TOOL_OUTPUT_BUDGET.max_chars
    outputs = {"src": "s" * 1048, "test": "t" * 593, "denied": "d" * 800,
            "change": "c" * 600, "extra": "x" * (limits - 800), "new": "n" * 900, "meta": "m" * 2608}
    seen = []

    async def execute(_sf, _ctx, *, tc_id, tc_name, round_no, **kwargs):
        error = "denied" if tc_id == "denied" else None
        level = "WRITE" if tc_id == "change" else "READ_ONLY"
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": outputs[tc_id]},
            ReActStepRecord(round_no, tc_id, tc_name, level, "error" if error else "ok", 1, error_code=error),
            None,
        )

    def read(key):
        return ToolCallItem(id=key, name="code_read_slices", arguments=json.dumps({"path": key}))

    def calls(*items):
        return LLMCallResult(ok=True, content="", finish_reason="tool_calls", tool_calls=items,
                             usage={"total_tokens": 4000})

    async def followup(msgs, tools, tool_choice, round_no):
        seen.append([m["content"] for m in msgs if m["role"] == "tool"])
        if round_no == 1:
            return calls(ToolCallItem(id="bad", name="render_diagram", arguments="{}"))
        if round_no == 2 and describe:
            return calls(ToolCallItem(id="meta", name="describe_capabilities",
                                      arguments='{"scope":"visuals","query":"diagram"}'))
        if round_no == 2 + int(describe):
            return calls(ToolCallItem(id="fixed", name="render_analogy_card",
                                      arguments=json.dumps(_sample_analogy_args())))
        if round_no == 3 + int(describe) and next_read:
            return calls(read("new"))
        return LLMCallResult(ok=True, content="done", finish_reason="stop")

    outcome = await run_bounded_react_loop(
        initial_result=calls(*(read(key) for key in outputs if key not in {"new", "meta"})),
        base_messages=[{"role": "assistant", "content": "", "tool_calls": [
            {"id": "src", "type": "function", "function": {"name": "code_read_slices", "arguments": "{}"}}
        ]}, old, {"role": "user", "content": "compare the implementation and test"}],
        tools=get_study_chat_native_tools(include_project_tools=True, include_web_search_tools=False),
        llm_caller=followup, session_factory=_DummyAsyncSessionCtx,
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_visual_followup_retries=int(next_read)),
        tool_executor=execute,
    )
    assert outcome.stop_reason == "completed"
    assert len(seen) == 3 + int(describe) + int(next_read)
    assert [step.status for step in outcome.steps[5:7 + int(describe)]] == (
        ["error", "ok", "rendered"] if describe else ["error", "rendered"]
    )
    for batch in seen[1:3 + int(describe)]:
        assert batch[1:3] == [outputs["src"], outputs["test"]]
        assert all(batch[i].startswith("[observation_masked ") for i in (0, 3, 4, 5))
    if describe:
        assert seen[2][-1] == outputs["meta"]
        assert seen[3][-2].startswith("[observation_masked ")
    if next_read:
        assert seen[-1][-1] == outputs["new"]
        assert all(m.startswith("[observation_masked ") for m in seen[-1][:6])
    history = [m["content"] for m in outcome.messages_history if m["role"] == "tool"]
    assert all(m.startswith("[observation_masked ") for m in history[:6])
    assert old["content"] == "old" * 400


@pytest.mark.asyncio
async def test_eval_m2_non_visual_dedup_repeat_cap_and_visual_retry_exhaustion():
    exec_calls: list[tuple[str, str]] = []

    async def fake_executor(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        exec_calls.append((tc_name, str(tc_arguments)))
        payload = {"ok": True, "status": "ok", "hits": [f"hit-{len(exec_calls)}"]}
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(payload)},
            ReActStepRecord(
                round_no=round_no,
                tool_call_id=tc_id,
                tool_name=tc_name,
                side_effect_level="READ_ONLY",
                status="ok",
                elapsed_ms=1.0,
            ),
            None,
        )

    # 1. Identical non-visual tool call deduplication -> duplicate_skipped + tool_choice="none" synthesis
    llm_choices_dedup: list[str | None] = []

    async def dup_caller(msgs, tools, tool_choice, round_no):
        llm_choices_dedup.append(tool_choice)
        if round_no == 1:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(ToolCallItem(id="tc_dup_2", name="search_knowledge", arguments='{"query": "prefs"}'),),
            )
        return LLMCallResult(ok=True, content="已基于缓存观测直接总结。", finish_reason="stop")

    tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)

    outcome_dedup = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_dup_1", name="search_knowledge", arguments='{"query":"prefs"}'),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "prefs"}],
        tools=tools,
        llm_caller=dup_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        tool_executor=fake_executor,
    )
    assert len(exec_calls) == 1
    assert outcome_dedup.non_visual_tool_calls_executed == 1
    assert [s.status for s in outcome_dedup.steps] == ["ok", "duplicate_skipped"]
    assert llm_choices_dedup == ["auto", "none"]
    assert "直接总结" in outcome_dedup.final_text

    # 2. max_same_tool_calls_per_turn=3 cap triggers tool_repeat_cap_reached and forces synthesis
    exec_calls.clear()
    llm_choices_cap: list[str | None] = []

    async def cap_caller(msgs, passed_tools, tool_choice, round_no):
        llm_choices_cap.append(tool_choice)
        if tool_choice == "none":
            return LLMCallResult(ok=True, content="达到同名工具上限后直接输出结论。", finish_reason="stop")
        return LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(id=f"tc_sk_{round_no + 1}", name="search_knowledge", arguments=json.dumps({"query": f"q{round_no + 1}"})),
            ),
        )

    outcome_cap = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_sk_1", name="search_knowledge", arguments='{"query":"q1"}'),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "kb"}],
        tools=tools,
        llm_caller=cap_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=6, max_tool_calls=12, max_total_tokens=64_000, max_same_tool_calls_per_turn=3),
        tool_executor=fake_executor,
    )
    assert len(exec_calls) == 3
    assert outcome_cap.non_visual_tool_calls_executed == 3
    assert outcome_cap.steps[-1].error_code == "tool_repeat_cap_reached"
    assert outcome_cap.stop_reason == "tool_repeat_cap_reached"
    assert llm_choices_cap[-1] == "none"

    # 3. max_visual_schema_retries=1 triggers visual_schema_retry_exhausted and forces synthesis
    vis_choices: list[str | None] = []

    async def bad_visual_caller(msgs, passed_tools, tool_choice, round_no):
        vis_choices.append(tool_choice)
        if tool_choice == "none":
            return LLMCallResult(ok=True, content="改用纯文本说明架构。", finish_reason="stop")
        return LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id=f"tc_bad_vis_{round_no}", name="render_diagram", arguments='{"title":"bad2"}'),),
        )

    outcome_vis = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(
                    id="tc_ok_vis_0",
                    name="render_analogy_card",
                    arguments=json.dumps(_sample_analogy_args(), ensure_ascii=False),
                ),
                ToolCallItem(id="tc_bad_vis_0", name="render_diagram", arguments='{"title":"bad1"}'),
            ),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "diagram"}],
        tools=tools,
        llm_caller=bad_visual_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=5, max_total_tokens=64_000, max_visual_schema_retries=1),
        tool_executor=fake_executor,
    )
    assert [s.error_code for s in outcome_vis.steps] == [None, "invalid_visual_schema", "visual_schema_retry_exhausted"]
    assert outcome_vis.stop_reason == "visual_schema_retry_exhausted"
    assert vis_choices == ["auto", "none"]
    assert "纯文本" in outcome_vis.final_text

    # 4a. Single invalid render_diagram on Round 0 allows 1 self-heal retry with tool_choice="auto"
    heal_choices: list[str | None] = []
    valid_diag = {k: v for k, v in _sample_diagram_dict("自愈成功图").items() if k != "type"}

    async def heal_visual_caller(msgs, passed_tools, tool_choice, round_no):
        heal_choices.append(tool_choice)
        if round_no == 1:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(ToolCallItem(id="tc_heal_ok", name="render_diagram", arguments=json.dumps(valid_diag, ensure_ascii=False)),),
            )
        return LLMCallResult(ok=True, content="自愈渲染成功并给出正文说明。", finish_reason="stop")

    outcome_vis_heal = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_heal_bad0", name="render_diagram", arguments='{"title":"bad"}'),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "diagram"}],
        tools=tools,
        llm_caller=heal_visual_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=5, max_total_tokens=64_000, max_visual_schema_retries=1),
        tool_executor=fake_executor,
    )
    assert [s.error_code for s in outcome_vis_heal.steps] == ["invalid_visual_schema", None]
    assert len(outcome_vis_heal.visual_blocks) == 1
    assert heal_choices == ["auto", "auto"]
    assert "自愈渲染成功" in outcome_vis_heal.final_text

    # 4b. Two consecutive invalid render_diagram calls across Round 0 -> Round 1 hit visual_schema_retry_exhausted and tool_choice="none"
    two_bad_choices: list[str | None] = []

    async def two_bad_caller(msgs, passed_tools, tool_choice, round_no):
        two_bad_choices.append(tool_choice)
        if tool_choice == "none":
            return LLMCallResult(ok=True, content="两次视觉校验失败后改用纯文本。", finish_reason="stop")
        return LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id=f"tc_2bad_{round_no}", name="render_diagram", arguments='{"title":"still_bad"}'),),
        )

    outcome_2bad = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_2bad_0", name="render_diagram", arguments='{"title":"bad"}'),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "diagram"}],
        tools=tools,
        llm_caller=two_bad_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=5, max_total_tokens=64_000, max_visual_schema_retries=1),
        tool_executor=fake_executor,
    )
    assert [s.error_code for s in outcome_2bad.steps] == ["invalid_visual_schema", "visual_schema_retry_exhausted"]
    assert outcome_2bad.stop_reason == "visual_schema_retry_exhausted"
    assert two_bad_choices == ["auto", "none"]
    assert "改用纯文本" in outcome_2bad.final_text


@pytest.mark.asyncio
async def test_eval_m2_stream_reasoning_stall_limit_and_timeout_defaults(monkeypatch):
    from app.ai.llm import stream as stream_mod

    settings = get_settings()
    assert settings.study_attempt_timeout_seconds == 360
    assert settings.study_first_content_timeout_seconds == 180
    assert stream_mod._REASONING_STALL_TIMEOUT_SECONDS == 120.0

    # When first_content_timeout >= stall constant, stall_limit must use max(...) rather than clamping to _REASONING_STALL_TIMEOUT_SECONDS
    monkeypatch.setattr(stream_mod, "_REASONING_STALL_TIMEOUT_SECONDS", 0.04)
    body_slow_reasoning = _DelayedReasoningBody(
        [
            (0.01, frame(role="assistant", reasoning_content="step 1")),
            (0.10, frame(reasoning_content="step 2")),  # > 0.04s, < 0.30s
            (0.02, frame("最终回复")),
            (0.0, frame(finish="stop") + DONE),
        ]
    )
    s_ok = ChatCompletionStream(meta={}, started_at=time.monotonic(), first_content_timeout=0.30)
    resp_ok = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body_slow_reasoning)
    out = await s_ok.read(resp_ok)
    assert out["content"] == "最终回复"


@pytest.mark.asyncio
async def test_eval_m2_run_stream_attempt_active_grace_and_silent_hang(monkeypatch):
    from app.ai.harness.loop import run_stream_attempt
    from app.domains.study import chat as pkg
    from app.domains.study.chat.channels import STREAM_LIVE_PUSH_SECONDS
    from app.domains.study.chat.ports import StudyTurnRuntimePorts

    monkeypatch.setattr(pkg, "STREAM_POLL_SECONDS", 60.0)
    monkeypatch.setattr(pkg, "_publish_live", lambda *_a, **_kw: None)

    class _ActiveCheckSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def scalar(self, *_a, **_kw):
            return 1

    monkeypatch.setattr(pkg, "SessionLocal", lambda: _ActiveCheckSession())

    async def _noop_save(*_a, **_kw):
        return None

    turn = {
        "row": SimpleNamespace(id=1, workspace_id=1, context={}),
        "submitted_at": time.monotonic(),
        "language": "zh-CN",
    }

    # Case 1: Active stream emitting chunks past remaining=0.15s completes cleanly with extended total_timeout
    seen_timeouts: list[tuple[float, float | None]] = []

    class _ActiveSlowAdapter:
        async def complete(self, messages, *, timeout=60.0, total_timeout=None, on_reasoning=None, on_content=None, **_kw):
            seen_timeouts.append((timeout, total_timeout))
            for idx in range(4):
                await asyncio.sleep(0.08)
                if on_reasoning:
                    await on_reasoning(f"think-{idx}")
            if on_content:
                await on_content("流式续传成功完成。")
            return LLMCallResult(ok=True, content="流式续传成功完成。", finish_reason="stop")

    call_ok = {"latency": {}}
    trace_ok = {"latency": {}, "calls": [call_ok]}
    res_ok, _ = await run_stream_attempt(
        _ActiveSlowAdapter(),
        {"provider": "openai", "model": "kimi-k3.1-pro"},
        "kimi-k3.1-pro",
        [{"role": "user", "content": "hi"}],
        1024,
        call_ok,
        0.15,
        0.15,
        turn=turn,
        artifact=None,
        message_id=1,
        attempt=1,
        trace=trace_ok,
        save=_noop_save,
        ports=StudyTurnRuntimePorts(pkg),
        live_push_interval_seconds=STREAM_LIVE_PUSH_SECONDS,
        outer_deadline=time.monotonic() + 5.0,
    )
    assert res_ok.ok is True
    assert res_ok.content == "流式续传成功完成。"
    assert seen_timeouts and seen_timeouts[0][1] is not None and seen_timeouts[0][1] > 0.15

    # Case 2: Genuine silent hang still aborts with timeout
    class _SilentHangAdapter:
        async def complete(self, messages, **_kw):
            await asyncio.sleep(10.0)
            return LLMCallResult(ok=True, content="never", finish_reason="stop")

    call_hang = {"latency": {}}
    trace_hang = {"latency": {}, "calls": [call_hang]}
    res_hang, _ = await run_stream_attempt(
        _SilentHangAdapter(),
        {"provider": "openai", "model": "kimi-k3.1-pro"},
        "kimi-k3.1-pro",
        [{"role": "user", "content": "hi"}],
        1024,
        call_hang,
        0.15,
        0.15,
        turn=turn,
        artifact=None,
        message_id=1,
        attempt=1,
        trace=trace_hang,
        save=_noop_save,
        ports=StudyTurnRuntimePorts(pkg),
        live_push_interval_seconds=STREAM_LIVE_PUSH_SECONDS,
        outer_deadline=time.monotonic() + 5.0,
    )
    assert res_hang.ok is False
    assert (res_hang.error or {}).get("kind") == "timeout"


@pytest.mark.asyncio
async def test_eval_m2_router_never_disables_tools_and_keeps_system_prefix_stable(monkeypatch):
    from app.ai.harness.context import resolve_turn_tool_gating
    from app.domains.study.chat.ports import _compose_request

    hd = SimpleNamespace(
        needs_clarification=True,
        confidence=0.35,
        clarification_options=("项目源码排查", "分布式理论答疑"),
        role="coach",
        action="explain",
        panel_intent=None,
        matched_rule_id="default_concept_explain",
    )
    row = SimpleNamespace(id=77, workspace_id=1, context={"topic": "Non-blocking Router"}, active_mode="free")
    reply = SimpleNamespace(id=101, project_id=None, action="explain", sources=[])
    user_msg = SimpleNamespace(id=100, role="user", content="帮我看看那个东西为什么不对劲", project_id=None)
    turn = {
        "action": "explain",
        "question": "帮我看看那个东西为什么不对劲",
        "history": [user_msg],
        "project_id": None,
        "sources": [],
        "coach": {},
        "reply": reply,
        "row": row,
        "prior": [],
        "hybrid_decision": hd,
        "submitted_at": time.monotonic(),
        "message_id": 101,
        "attempt": 1,
    }
    trace = {"latency": {}, "calls": []}
    _compose_request(turn, trace, "zh-CN")

    clar_active, _is_grill, allow_tools = resolve_turn_tool_gating(turn, turn["question"])
    assert clar_active is False
    assert allow_tools is True
    assert "clarification_gate" not in (turn["request_data"].get("turn_directives") or {})

    hd_high = SimpleNamespace(
        needs_clarification=False,
        confidence=0.88,
        clarification_options=(),
        role="interviewer",
        action="interview",
        panel_intent="mock",
        matched_rule_id="intent_mock",
    )
    turn["hybrid_decision"] = hd_high
    prefix_before = turn["instruction"]
    _compose_request(turn, trace, "zh-CN")
    assert turn["instruction"] == prefix_before
    assert "Non-blocking router hint" in (turn["request_data"].get("turn_directives") or {}).get("router_hint", "")


@pytest.mark.asyncio
async def test_eval_m2_multi_round_visual_prose_preserved_on_continuation_and_round1_failure():
    tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)
    valid_diag = {k: v for k, v in _sample_diagram_dict("幂等重试流程").items() if k != "type"}
    round0_prose = "## 一、核心原理\n\n请求携带唯一幂等键，服务端先查重再执行状态变更。"

    # Case A: Round 1 continues with "## 三、..." -> both sections preserved in final_text
    async def cont_caller(msgs, passed_tools, tool_choice, round_no):
        return LLMCallResult(
            ok=True,
            content="## 三、总结与工程权衡\n\n配合租约与状态机防止并发双写。",
            finish_reason="stop",
        )

    outcome_cont = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content=round0_prose,
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_vis_c0", name="render_diagram", arguments=json.dumps(valid_diag, ensure_ascii=False)),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "讲清楚幂等重试"}],
        tools=tools,
        llm_caller=cont_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=5, max_total_tokens=64_000),
    )
    assert len(outcome_cont.visual_blocks) == 1
    assert "## 一、核心原理" in outcome_cont.final_text
    assert "## 三、总结与工程权衡" in outcome_cont.final_text

    # Case B: Round 1 fails (HTTP 400 / timeout) -> Round 0 prose and visual_blocks NOT wiped out
    async def fail_caller(msgs, passed_tools, tool_choice, round_no):
        return LLMCallResult(ok=False, error={"kind": "http", "status": 400})

    outcome_fail = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content=round0_prose,
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_vis_f0", name="render_diagram", arguments=json.dumps(valid_diag, ensure_ascii=False)),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "讲清楚幂等重试"}],
        tools=tools,
        llm_caller=fail_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=5, max_total_tokens=64_000),
    )
    assert len(outcome_fail.visual_blocks) == 1
    assert "## 一、核心原理" in outcome_fail.final_text
    assert "唯一幂等键" in outcome_fail.final_text


@pytest.mark.asyncio
async def test_eval_m2_tool_calls_wire_arg_sanitization_and_transient_reasoning_dialect(monkeypatch, mock_private_billing):
    from app.ai.llm.adapter.types import normalize_messages
    from app.ai.llm.dialect import resolve_dialect

    # 1. Invalid JSON arguments sanitized + transient reasoning_content forwarded to llm_caller (and stripped from history)
    seen_assistant_wires: list[dict] = []

    async def inspect_caller(msgs, passed_tools, tool_choice, round_no):
        seen_assistant_wires.extend(m for m in msgs if m.get("role") == "assistant")
        return LLMCallResult(ok=True, content="降级纯文本回复。", finish_reason="stop")

    tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)

    initial_meta = {"_transient_reasoning_content": "先分析 tool_calls 参数结构"}
    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="先看说明。",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_bad_json", name="render_diagram", arguments='{"title": "unterminated'),),
            meta=initial_meta,
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "解释架构"}],
        tools=tools,
        llm_caller=inspect_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=5, max_total_tokens=64_000),
    )
    assert "_transient_reasoning_content" not in initial_meta
    assert len(seen_assistant_wires) == 1
    wire = seen_assistant_wires[0]
    parsed_args = json.loads(wire["tool_calls"][0]["function"]["arguments"])
    assert "_raw_invalid_arguments" in parsed_args
    assert wire.get("reasoning_content") == "先分析 tool_calls 参数结构"
    assert all("reasoning_content" not in m for m in outcome.messages_history)

    # 2. normalize_messages preserves reasoning_content; DeepSeek/Kimi keep it while OpenAI strips it
    norm = normalize_messages([wire])
    assert norm[0].get("reasoning_content") == "先分析 tool_calls 参数结构"

    ds_payload = {"model": "deepseek-chat", "messages": [dict(norm[0])]}
    resolve_dialect("deepseek", "deepseek-chat").apply_request_options(
        ds_payload, cfg={"model": "deepseek-chat"}, stream=False, json_mode=False,
        response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
    )
    assert ds_payload["messages"][0].get("reasoning_content") == "先分析 tool_calls 参数结构"

    kimi_payload = {"model": "kimi-k3.1-pro", "messages": [dict(norm[0])]}
    resolve_dialect("openai", "kimi-k3.1-pro").apply_request_options(
        kimi_payload, cfg={"model": "kimi-k3.1-pro"}, stream=False, json_mode=False,
        response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
    )
    assert kimi_payload["messages"][0].get("reasoning_content") == "先分析 tool_calls 参数结构"

    oai_payload = {"model": "gpt-4.1", "messages": [dict(norm[0])]}
    resolve_dialect("openai", "gpt-4.1").apply_request_options(
        oai_payload, cfg={"model": "gpt-4.1"}, stream=False, json_mode=False,
        response_format=None, tools=None, tool_choice=None, reasoning_effort=None,
    )
    assert "reasoning_content" not in oai_payload["messages"][0]

    # 3. Streaming tool_calls captures transient reasoning_content into call_meta
    raw_sse = (
        event({"id": "rc-tc-1", "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": "流式推理内容"}, "finish_reason": None}]})
        + event({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_r1", "type": "function", "function": {"name": "get_user_memory", "arguments": '{"query":"x"}'}}]}, "finish_reason": "tool_calls"}]})
        + DONE
    )
    install(monkeypatch, Body([raw_sse]))
    res = await AgentAdapter().complete(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        cfg=CONFIG,
        tools=[{"type": "function", "function": {"name": "get_user_memory", "parameters": {"type": "object"}}}],
        stream=True,
    )
    assert res.ok is True
    assert res.finish_reason == "tool_calls"
    assert res.meta.get("_transient_reasoning_content") == "流式推理内容"



@pytest.mark.asyncio
@pytest.mark.parametrize("devices, upload, denied", [(("one",), False, True), (("one", "two"), False, False), (("one",), True, False)])
@pytest.mark.parametrize("implicit_tree", [False, True])
async def test_source_denial_gates_only_the_same_repository_in_one_batch(devices, upload, denied, implicit_tree):
    from app.ai.harness.loop.react_helpers import ReActStepRecord

    dispatched, wires = [], []
    code = "SOURCE_DISCLOSURE_NOT_AUTHORIZED"

    async def execute(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        dispatched.append(tc_id)
        error = code if tc_id == "first" else None
        status = "error" if error else "ok"
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": not error, "status": status, "error_code": error})},
            ReActStepRecord(round_no, tc_id, tc_name, "READ_ONLY", status, 3.0, error_code=error),
            None,
        )

    def read(id_, repo, query):
        args = {"query": query}
        if repo is not None or not implicit_tree:
            args["repo"] = repo
        return ToolCallItem(id=id_, name="code_search_text", arguments=json.dumps(args))

    async def followup(msgs, tools, tool_choice, round_no):
        if round_no == 1:
            wires.extend(msg for msg in msgs if msg["role"] == "tool")
            return LLMCallResult(ok=True, content="", finish_reason="tool_calls", tool_calls=(read("later", "A", "another"),))
        return LLMCallResult(ok=True, content="Done", finish_reason="stop")

    first = ToolCallItem(id="first", name="run_readonly_command", arguments='{"repo":"A","argv":["git","status"]}')
    if implicit_tree:
        first = ToolCallItem(id="first", name="code_list_tree", arguments='{"path":"src"}')
    result = await run_bounded_react_loop(
        initial_result=LLMCallResult(ok=True, content="", finish_reason="tool_calls", tool_calls=(
            first, read("same", None if implicit_tree else "A", "head"), read("other", "B", "head"), read("implicit", "A" if implicit_tree else None, "tail"),
        )),
        base_messages=[{"role": "user", "content": "read both"}],
        tools=[{"type": "function", "function": {"name": name}} for name in ("run_readonly_command", "code_search_text", "code_list_tree")],
        llm_caller=followup, session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, online_devices=devices, has_ephemeral_code_upload=upload),
        tool_executor=execute,
    )
    assert [msg["tool_call_id"] for msg in wires] == ["first", "same", "other", "implicit"]
    assert dispatched == (["first", "other", "implicit", "later"] if denied else ["first", "same", "other", "implicit", "later"])
    assert result.non_visual_tool_calls_executed == len(dispatched)
    if denied:
        skipped = json.loads(wires[1]["content"])
        assert skipped["error_code"] == code and not skipped["ok"] and not skipped["executed"]
        assert "未发往设备" in skipped["message"]
        assert "没有新源码证据" in skipped["recovery_hint"]
        assert result.steps[1].side_effect_level == "POLICY_GATE"
        assert result.steps[1].status == "error"


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", [True, False])
async def test_recovery_navigation_keeps_the_link_without_leaving_the_answer(blocked):
    from app.ai.harness.loop.react_helpers import ReActStepRecord

    target = "/settings?tab=devices"
    card = {"card_kind": "status_card", "ui_navigate": target}
    nav = {"type": "navigate", "target": target}
    refresh = {"type": "refresh_context"}

    async def execute(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        failed = blocked and tc_name == "code_read_slices"
        step = ReActStepRecord(round_no, tc_id, tc_name, "READ_ONLY", "error" if failed else "ok", 1.0)
        if failed:
            step.error_code = "SOURCE_DISCLOSURE_NOT_AUTHORIZED"
        if tc_name == "ui_navigate":
            step.config_cards = [card]
            step.client_effects = [nav, refresh]
        return {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": not failed})}, step, None

    async def followup(msgs, tools, tool_choice, round_no):
        if round_no == 1:
            call = ToolCallItem(id="link", name="ui_navigate", arguments=json.dumps({"target": target}))
            return LLMCallResult(ok=True, content="", finish_reason="tool_calls", tool_calls=(call,))
        return LLMCallResult(ok=True, content="Done", finish_reason="stop")

    read = ToolCallItem(id="read", name="code_read_slices", arguments='{"repo":"A"}')
    result = await run_bounded_react_loop(
        initial_result=LLMCallResult(ok=True, content="", finish_reason="tool_calls", tool_calls=(read,)),
        base_messages=[{"role": "user", "content": "read and open settings"}],
        tools=[{"type": "function", "function": {"name": name}} for name in ("code_read_slices", "ui_navigate")],
        llm_caller=followup, session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1), tool_executor=execute,
    )
    assert result.config_cards == [card]
    assert result.client_effects == ([refresh] if blocked else [nav, refresh])
