"""Slice 3 regressions for /chat/471:
1. ProfileCard smart boundary & Markdown-safe clipping
2. RSI Online Judge snapshot visibility (attachments, images, prior turns, expanded tool_outputs)
3. HTTP RequestContextMiddleware 202 latency excludes FastAPI BackgroundTasks duration
4. OTel chat_trace chronological span placement (document_parse before router/RAG/LLM; no overlap)
5. Offline TokenCounter calibration (CJK 0.62 weight, IMAGE_PART_FIXED_TOKENS unscaled)
6. part_stream.extract_thought_title hides raw English internal tool/schema-repair thoughts
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, FastAPI
import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.context import token_counter as tc_mod
from app.ai.harness.context.token_counter import IMAGE_PART_FIXED_TOKENS, TokenCounter
from app.ai.harness.loop.part_stream import extract_thought_title
from app.ai.rsi.snapshots import build_study_chat_snapshot
from app.ai.telemetry.http_middleware import RequestContextMiddleware
from app.domains.learning.profile_card import _smart_clip


def test_profile_card_smart_clip_preserves_clause_and_markdown_balance():
    short = "RAG 架构设计"
    assert _smart_clip(short, 40) == short

    # Never leaves an unclosed bold marker `**` or mid-word gibberish
    md_text = "项目核心围绕 **分层上下文管理与前缀缓存优化**，包含多轮 ReAct 工具调用、异步可观测性链路追踪以及边缘守护进程同步机制。"
    clipped = _smart_clip(md_text, 34)
    assert clipped.endswith("…")
    assert len(clipped) <= 34
    assert clipped.count("**") % 2 == 0
    assert clipped.count("`") % 2 == 0

    code_text = "采用 `run_bounded_react_loop` 驱动的并行只读工具调度器与外层物理墙钟熔断"
    clipped_code = _smart_clip(code_text, 24)
    assert clipped_code.count("`") % 2 == 0


def test_rsi_study_chat_snapshot_includes_attachments_images_prior_turns_and_expanded_tool_outputs():
    long_tool_out = "已确认实现位于 server/app/ai/harness/loop/react.py，具体采用并发只读工具组与外层墙钟熔断。" * 8
    snap = build_study_chat_snapshot(
        turn={
            "row": SimpleNamespace(id=471, active_mode="free"),
            "question": "帮我看看这张图怎么结合我项目回答",
            "sources": [],
            "ephemeral_image_attachments": [{"filename": "interview_screenshot.png", "mime": "image/png"}],
            "coach": {
                "context_attachments": [
                    {"filename": "notes.md", "kind": "markdown", "text": "面试官追问了 Multi-Agent 记忆一致性问题"},
                ]
            },
            "request_data": {
                "turns": [
                    {"speaker": "user", "text": "上一轮问了 RAG 召回率指标"},
                    {"speaker": "assistant", "text": "上一轮拆解了 Recall@K 与 MRR 的取舍"},
                ]
            },
        },
        trace={
            "calls": [{"reported_model": "qwen3.5-plus"}],
            "agent_react": {
                "stop_reason": "completed",
                "rounds_used": 2,
                "tool_calls_executed": 1,
                "steps": [
                    {
                        "tool": "code_read_slices",
                        "tool_target": "react.py",
                        "status": "ok",
                        "round": 1,
                        "elapsed_ms": 120,
                        "result_preview": long_tool_out,
                    }
                ],
            },
        },
        content="结合截图中的 Multi-Agent 记忆一致性问题和 react.py 源码，可以分三层作答。",
        message_id=9001,
    )
    injected = snap["injected_context"]
    assert injected["context_attachments"][0]["filename"] == "notes.md"
    assert "Multi-Agent" in injected["context_attachments"][0]["excerpt"]
    assert injected["image_attachments"] == ["interview_screenshot.png"]
    assert len(injected["prior_turns"]) == 2
    assert "Recall@K" in injected["prior_turns"][1]["text"]
    assert len(snap["tool_outputs"][0]["result_preview"]) > 300


@pytest.mark.asyncio
async def test_http_middleware_202_duration_excludes_background_task_runtime(monkeypatch):
    recorded: list[tuple[str, str, int, float]] = []

    def _capture(method: str, path: str, status: int, duration_s: float) -> None:
        recorded.append((method, path, status, duration_s))

    import app.ai.telemetry.metrics as metrics_mod
    monkeypatch.setattr(metrics_mod, "record_http_request", _capture)

    app = FastAPI()
    app.add_middleware(RequestContextMiddleware, log_requests=False)

    async def _slow_bg() -> None:
        await asyncio.sleep(0.35)

    @app.post("/async-job", status_code=202)
    async def _submit(background_tasks: BackgroundTasks):
        background_tasks.add_task(_slow_bg)
        return {"accepted": True}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/async-job")
    assert resp.status_code == 202
    assert len(recorded) == 1
    assert recorded[0][2] == 202
    # Must reflect HTTP response completion (~5-50ms), NOT the 350ms background task!
    assert recorded[0][3] < 0.20, f"Expected HTTP 202 latency <0.20s, got {recorded[0][3]:.3f}s"


@pytest.mark.asyncio
async def test_chat_trace_places_document_parse_before_router_and_llm_without_overlap(
    db_session, test_workspace, monkeypatch
):
    from app.domains.study import chat as chat_worker
    from app.models import StudyMessage, StudySession

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)

    sess = StudySession(workspace_id=test_workspace.id, title="Span Order Test", active_mode="free")
    db_session.add(sess)
    await db_session.flush()
    msg = StudyMessage(session_id=sess.id, request_id="span-order-1", role="assistant", status="generating", action="explain", content="ok")
    db_session.add(msg)
    await db_session.commit()

    trace_payload = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "latency": {"finalizing_ms": 500, "hybrid_router_ms": 15, "gather_sources_ms": 60},
        "hybrid_router": {"tier_used": "rule", "route_mode": "deterministic", "confidence": 0.99, "role": "coach", "action": "explain"},
        "gather_branches": {"memory": 20},
        "document_parse": {"format": "image", "page_count": 1, "char_count": 0, "parser_engine": "multimodal_direct", "duration_ms": 25},
        "rag_diagnostics": {"rewrite_triggered": False, "turn_count": 1, "bm25_candidates": 5, "dense_candidates": 5, "rrf_fused": 5, "stage_timings_ms": {"rewrite_ms": 2, "hybrid_ms": 15}},
        "calls": [{"outcome": "completed", "elapsed_ms": 200, "provider": "dashscope", "requested_model": "qwen3.5-plus", "usage": {"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600}}],
    }
    turn = {"row": sess, "message_id": msg.id, "attempt": 1, "action": "explain", "question": "看图", "coach": {}}
    await chat_worker._persist_study_chat_otel_trace(turn, trace_payload, status="completed")

    by_name = {s["name"]: s for s in trace_payload["spans"]}
    assert by_name["rag.document_parse"]["started_at"] <= by_name["router.hybrid"]["started_at"]
    assert by_name["rag.document_parse"]["ended_at"] <= by_name["router.hybrid"]["started_at"]
    assert by_name["routing.hybrid_intent"]["started_at"] == by_name["router.hybrid"]["started_at"]
    assert by_name["routing.hybrid_intent"]["parent_span_id"] == by_name["router.hybrid"]["otel_span_id"]
    assert by_name["rag.hybrid_retrieve"]["started_at"] >= by_name["rag.parallel_gather"]["started_at"]
    assert by_name["rag.hybrid_retrieve"]["started_at"] < by_name["gen_ai.chat"]["started_at"]


def test_offline_token_counter_does_not_scale_image_fixed_tokens_and_calibrates_cjk(monkeypatch):
    monkeypatch.setattr(tc_mod, "_load_tiktoken_encoding", lambda _name: None)
    counter = TokenCounter()
    msgs = [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "看图"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        },
    ]
    est = counter.count_messages(msgs, provider="dashscope", model="qwen3.5-plus")
    # Image fixed cost (1200) must NOT be multiplied by 1.15 (=1380)!
    assert IMAGE_PART_FIXED_TOKENS < est.tokens < IMAGE_PART_FIXED_TOKENS + 80

    cn = "系统分析检索增强生成中的召回率与上下文预算平衡策略" * 20
    cn_est = counter.count_text(cn, provider="dashscope", model="qwen3.5-plus")
    # 500 CJK chars -> ~357 tokens (~0.71/char), far more accurate than old ~490 (+55% bias)
    assert 300 <= cn_est.tokens <= 400


def test_extract_thought_title_hides_english_internal_tool_recovery_jargon():
    assert extract_thought_title("Fix the diagram schema: nodes must be string list and edges tuples") == "修正图解参数"
    assert extract_thought_title("Invalid_visual_spec error on render_visual, adjusting fields") == "校验并调整图解结构"
    assert extract_thought_title("Let me retry the tool call with narrower arguments") == "调整工具调用策略"
    # Genuine Chinese thoughts and normal English topic titles remain intact
    assert extract_thought_title("梳理 RAG 重排阶段的延迟与精度权衡。") == "梳理 RAG 重排阶段的延迟与精度权衡"
    assert extract_thought_title("Comparing HNSW and IVF-Flat recall latency tradeoffs") == "Comparing HNSW and IVF-Flat recall latency tradeoffs"
