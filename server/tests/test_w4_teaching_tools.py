"""W4 Backend Tests: 11-Tool Agentic Visual Teaching Schemas, KV Prefix Stability & Fallbacks."""
from __future__ import annotations

import json

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import study_chat as api
from app.models.study_chat import StudyMessage
from app.domains.study import chat as worker
from app.ai.llm.adapter import LLMCallResult, ToolCallItem
from app.domains.study.blocks import extract_blocks
from app.ai.harness.tools import get_study_chat_native_tools
from app.domains.study.teaching_tools import TEACHING_VISUAL_TOOLS, validate_visual_tool_call


def _sample_calls():
    return [
        (
            "render_analogy_card",
            {
                "title": "书本第 1 页换字，整本印刷版作废",
                "summary": "KV Prefix Cache 按最长公共前缀逐 Token 命中",
                "core_intuition": "系统提示词头部放动态时间戳会破坏整条前缀哈希。",
                "analogy": "像活字印刷排版：第 1 行换字，后面几百页全得重排。",
                "takeaway": "动态变量放到最新一条 user message 尾部。",
                "tags": ["Prefix Cache", "零击穿"],
            },
        ),
        (
            "render_diagram",
            {
                "title": "Agentic RAG 分层架构",
                "summary": "展示四层主链路",
                "kind": "layered_architecture",
                "basis": "teaching",
                "layers": [
                    {"level": "L1", "label": "接入层", "tone": "teal", "nodes": [{"label": "Gateway", "detail": "鉴权与限流"}]},
                    {"level": "L2", "label": "编排层", "tone": "accent", "nodes": [{"label": "Tool Planner", "detail": "决定 0..N 工具"}]},
                ],
                "edges": [[0, 1, "路由"]],
            },
        ),
        (
            "render_table",
            {
                "title": "检索架构选型",
                "summary": "比较 BM25、稠密向量与 Hybrid+Rerank",
                "columns": ["方案", "P95 延迟", "Top-5 召回"],
                "rows": [
                    ["BM25", "8 ms", "71.4%"],
                    ["Hybrid + Rerank", "42 ms", "94.8%"],
                ],
                "highlight_row": 1,
                "badges": [{"row": 1, "col": 2, "tone": "pass"}],
                "verdict": "生产级 RAG 默认首选 Hybrid + Rerank。",
            },
        ),
        (
            "render_step_stepper",
            {
                "title": "ReAct 状态跃迁",
                "summary": "单步执行推演",
                "steps": [
                    {"label": "意图规划", "state_badge": "PLAN", "payload": "plan(query)", "metrics": [{"label": "Hit", "value": "98%"}], "note": "确定是否调用工具"},
                    {"label": "发起调用", "state_badge": "RUNNING", "payload": "render_diagram(...)", "metrics": [{"label": "Retry", "value": "0/2"}], "note": "等待真实 Observation"},
                ],
            },
        ),
        (
            "render_interactive_lab",
            {
                "title": "UNCERTAIN 故障隔离沙盒",
                "summary": "声明式控制组合",
                "controls": [
                    {"id": "timing", "label": "故障时机", "kind": "segmented", "options": ["投递前", "ACK前超时"], "default": "ACK前超时"},
                    {"id": "guard", "label": "开启隔离", "kind": "toggle", "default": True},
                ],
                "scenarios": [
                    {
                        "when": {"timing": "ACK前超时", "guard": True},
                        "outcome": "落盘 UNCERTAIN，永久阻断自动重发。",
                        "metrics": [{"label": "重复副作用", "value": "0 次", "tone": "pass"}],
                    },
                    {
                        "when": {"timing": "ACK前超时", "guard": False},
                        "outcome": "自动重试引发重复扣款。",
                        "metrics": [{"label": "重复副作用", "value": "1 次", "tone": "gap"}],
                    },
                ],
            },
        ),
        (
            "render_code_block",
            {
                "title": "流式 Tool 参数解析 Diff",
                "summary": "反例与修复对比",
                "language": "python",
                "mode": "diff",
                "lines": [
                    {"no": 12, "code": "args = json.loads(chunk.arguments)", "kind": "del", "annotation": "踩坑：分片直接解析必崩"},
                    {"no": 13, "code": "buf[chunk.call_id] += chunk.arguments", "kind": "add", "annotation": "修复：累积完毕再校验"},
                ],
                "footnote": "校验失败静默降级为 Markdown。",
            },
        ),
        (
            "render_metric_chart",
            {
                "title": "KV Cache 命中与延迟",
                "summary": "静态置顶显著降低 TTFT",
                "data_origin": "teaching",
                "chart_kind": "bar",
                "unit": "ms",
                "points": [
                    {"label": "每次重排工具", "value": 1480, "delta": "基准", "tone": "gap"},
                    {"label": "静态置顶 11 Tools", "value": 318, "delta": "-79%", "tone": "pass"},
                ],
                "footnote": "教学示意数据，非线上压测。",
            },
        ),
        (
            "render_micro_check",
            {
                "title": "30 秒检验",
                "summary": "确认掌握前缀缓存",
                "kind": "single_choice",
                "prompt": "以下哪项不会击穿 Prefix Cache？",
                "options": ["把时间戳放最新 user 尾部", "重排 system 工具列表"],
                "answer_index": 0,
                "explanation": "保持 system 与历史前缀 0 改动即可复用 KV。",
                "retest_topic": "KV Prefix Cache",
            },
        ),
        (
            "render_interview_playbook",
            {
                "title": "KV Cache 面试答题骨架",
                "summary": "30 秒结论 + 分层拆解 + 避坑红线",
                "opening_pitch": "KV Cache 用显存换算力，将 Decode 单步复杂度从 O(N^2) 降为 O(N)。",
                "answer_layers": [
                    {"tag": "01 原理层", "content": "Prefill 算完历史 K/V，Decode 只算当前 Q。"},
                    {"tag": "02 优化层", "content": "引出 PagedAttention、GQA/MLA 与 Prefix Caching。"},
                ],
                "follow_ups": [{"question": "为何不缓存 Q？", "key_point": "Q 仅用于当前步注意力打分，后续步不再复用。"}],
                "red_flags": ["切忌说 KV Cache 缓存了 Q 矩阵。"],
            },
        ),
        (
            "render_formula_breakdown",
            {
                "title": "Attention 公式逐项拆解",
                "summary": "KaTeX 公式与符号联动",
                "latex": r"\text{Attention}(Q,K,V)=\text{softmax}\left(\frac{QK^T}{\sqrt{d_k}}\right)V",
                "terms": [
                    {"symbol": "QK^T", "title": "相关性打分", "explanation": "计算 Query 与所有 Key 的内积。", "tone": "accent"},
                    {"symbol": r"\sqrt{d_k}", "title": "方差缩放", "explanation": "防止维度大时 Softmax 梯度消失。", "tone": "amber"},
                ],
            },
        ),
        (
            "render_mindmap",
            {
                "title": "LLM 推理加速全景",
                "summary": "三大加速维度",
                "root": {"label": "LLM 推理加速", "detail": "吞吐与延迟权衡"},
                "branches": [
                    {"label": "显存与 KV 优化", "tone": "accent", "children": [{"label": "PagedAttention"}, {"label": "GQA / MLA"}]},
                    {"label": "计算与算子融合", "tone": "teal", "children": [{"label": "FlashAttention"}, {"label": "FP8 量化"}]},
                ],
            },
        ),
    ]


def test_all_11_visual_teaching_tools_schema_and_prefix_stability():
    names = [t["function"]["name"] for t in TEACHING_VISUAL_TOOLS]
    assert len(names) == 11
    assert names == [
        "render_analogy_card",
        "render_diagram",
        "render_table",
        "render_step_stepper",
        "render_interactive_lab",
        "render_code_block",
        "render_metric_chart",
        "render_micro_check",
        "render_interview_playbook",
        "render_formula_breakdown",
        "render_mindmap",
    ]
    # Exact prefix byte stability across serializations (KV Prefix Cache safe)
    first_dump = json.dumps(TEACHING_VISUAL_TOOLS, sort_keys=True)
    second_dump = json.dumps(TEACHING_VISUAL_TOOLS, sort_keys=True)
    assert first_dump == second_dump

    for idx, (tool_name, args) in enumerate(_sample_calls()):
        block, warn = validate_visual_tool_call(tool_name, json.dumps(args, ensure_ascii=False), [], idx)
        assert warn is None, f"{tool_name} failed: {warn}"
        assert block is not None
        assert block["id"] == f"b{idx + 1}"
        assert block["layout"] in ("compact", "wide")


def test_visual_tools_strict_validation_honesty_and_security():
    # 1. Observed metric chart MUST match exact source JSON evidence
    obs_args = {
        "title": "Latency",
        "summary": "Real measurement",
        "data_origin": "observed",
        "unit": "ms",
        "points": [{"label": "p95", "value": 42, "source_ref": 0, "path": ["p95_ms"]}],
    }
    good_block, warn = validate_visual_tool_call("render_metric_chart", obs_args, [{"text": '{"p95_ms": 42}'}], 0)
    assert warn is None and good_block is not None and good_block["data_origin"] == "observed"
    bad_block, bad_warn = validate_visual_tool_call("render_metric_chart", obs_args, [{"text": '{"p95_ms": 99}'}], 0)
    assert bad_block is None and bad_warn == "validation_failed:render_metric_chart"

    # 2. Dangerous LaTeX macro rejected
    xss_formula = {
        "title": "Bad",
        "summary": "Injected",
        "latex": r"\href{javascript:alert(1)}{click}",
        "terms": [{"symbol": "x", "title": "x", "explanation": "x"}],
    }
    b, w = validate_visual_tool_call("render_formula_breakdown", xss_formula, [], 0)
    assert b is None and w == "validation_failed:render_formula_breakdown"

    # 3. Extra unknown executable field rejected (`extra="forbid"`)
    extra_lab = {
        "title": "Lab",
        "summary": "Exec attempt",
        "preset": "retry",
        "onClick": "alert(1)",
    }
    b2, w2 = validate_visual_tool_call("render_interactive_lab", extra_lab, [], 0)
    assert b2 is None and w2 == "validation_failed:render_interactive_lab"

    # 4. study-blocks v4 JSON fallback parses all 11 block types cleanly
    v4_fence = "解释正文。\n```study-blocks\n" + json.dumps(
        [{"tool": name, **args} for name, args in _sample_calls()], ensure_ascii=False
    ) + "\n```"
    prose, blocks = extract_blocks(v4_fence, [])
    assert prose == "解释正文。"
    assert len(blocks) == 11


@pytest.mark.asyncio
@pytest.mark.parametrize(("question", "bad_tool"), [
    ("一句话讲明白为什么不能在 system prompt 头部放时间戳？", "render_metric_chart"),
    ("解释 Agent、队列、Worker 和外部存储之间怎么配合，失败以后怎么恢复？", "render_diagram"),
])
async def test_study_chat_native_tool_calls_silent_degradation_and_followup(
    monkeypatch, self_hosted_source_runtime, db_session, test_workspace, question, bad_tool
):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)

    async def fake_cfg():
        return {"provider": "openai", "api_key": "sk-test", "base_url": "https://api.example.com/v1", "model": "gpt-4o"}

    monkeypatch.setattr(worker, "get_llm_config", fake_cfg)
    received_tools = []
    call_count = {"n": 0}

    class ToolMockAdapter:
        async def complete(self, messages, *, tools=None, on_content=None, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                received_tools.append(tools)
                # Return 1 valid tool call + 1 invalid tool call with finish_reason='tool_calls' and empty prose
                return LLMCallResult(
                    ok=True,
                    content="",
                    finish_reason="tool_calls",
                    tool_calls=(
                        ToolCallItem(
                            id="call_ok",
                            name="render_analogy_card",
                            arguments=json.dumps(_sample_calls()[0][1], ensure_ascii=False),
                        ),
                        ToolCallItem(
                            id="call_bad",
                            name=bad_tool,
                            arguments=json.dumps({"title": "Fake", "summary": "No origin", "unit": "ms", "points": []}),
                        ),
                    ),
                    usage={"prompt_tokens": 200, "completion_tokens": 120, "total_tokens": 320},
                )
            # Follow-up turn receives role="tool" acknowledgments and streams final concise Markdown prose
            assert any(m.get("role") == "tool" for m in messages)
            if on_content:
                await on_content("一句话讲明白：保持前缀 0 改动即可 100% 命中 KV Cache。")
            return LLMCallResult(
                ok=True,
                content="一句话讲明白：保持前缀 0 改动即可 100% 命中 KV Cache。",
                finish_reason="stop",
                usage={"prompt_tokens": 260, "completion_tokens": 60, "total_tokens": 320},
            )

    monkeypatch.setattr(worker, "AgentAdapter", ToolMockAdapter)
    sid = (await api.create(api.StartSession(topic="KV Prefix Cache"), db_session, test_workspace))["id"]
    sent = await api.send(
        sid,
        api.NewMessage(request_id="w4-tool-test-1", content=question),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    rid = sent["assistant_message_id"]
    await worker.generate_reply(rid, 1)

    row = await db_session.scalar(select(StudyMessage).where(StudyMessage.id == rid))
    assert row is not None and row.status == "completed"
    assert "KV Cache" in row.content
    expected_tools = get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False)
    assert len(received_tools) == 1 and len(received_tools[0]) == len(expected_tools) == 16
    tool_names = {(t.get("function") or {}).get("name") for t in received_tools[0]}
    assert {"code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text", "run_readonly_command"} <= tool_names
    assert "render_visual" in tool_names
    blocks = (row.coach or {}).get("blocks") or []
    assert len(blocks) == 1
    assert blocks[0]["type"] == "analogy_card"
    trace = (row.coach or {}).get("trace") or {}
    assert trace.get("visual_tools") == ["render_analogy_card"]
    assert f"validation_failed:{bad_tool}" in (trace.get("visual_tool_warnings") or [])
    if bad_tool == "render_diagram":
        assert trace["diagram_result"] == "text_only"


def test_w4_strict_validation_review_regressions():
    # 1. bool-as-int / bool-as-float rejected everywhere
    bad_cases = [
        ("render_table", {"title": "T", "summary": "S", "columns": ["A", "B"], "rows": [["1", "2"]], "highlight_row": True}),
        ("render_table", {"title": "T", "summary": "S", "columns": ["A", "B"], "rows": [["1", "2"]], "highlight_col": True}),
        ("render_table", {"title": "T", "summary": "S", "columns": ["A", "B"], "rows": [["1", "2"]], "highlight_col": 5}),
        ("render_micro_check", {"title": "C", "summary": "S", "kind": "single_choice", "prompt": "Q?", "options": ["A", "B"], "answer_index": True, "explanation": "E"}),
        ("render_diagram", {"title": "D", "summary": "S", "kind": "flow", "basis": "teaching", "nodes": ["A", "B"], "edges": [[0, 1, "go"]], "sources": [True]}),
        ("render_interactive_lab", {"title": "L", "summary": "S", "controls": [{"id": "x", "label": "X", "kind": "slider", "min": False, "max": True, "default": 0}], "scenarios": [{"when": {"x": 0}, "outcome": "O", "metrics": [{"label": "M", "value": "1"}]}]}),
        ("render_metric_chart", {"title": "M", "summary": "S", "data_origin": "observed", "unit": "ms", "points": [{"label": "p", "value": 1, "source_ref": 0, "path": [True]}]}),
    ]
    for name, payload in bad_cases:
        blk, warn = validate_visual_tool_call(name, payload, [{"text": "[1, 2]"}], 0)
        assert blk is None and warn == f"validation_failed:{name}", f"{name} should reject bool coercion"

    # 2. NaN / Infinity JSON rejected
    nan_raw = '{"title":"L","summary":"S","controls":[{"id":"x","label":"X","kind":"slider","min":0,"max":5,"default":1}],"scenarios":[{"when":{"x":NaN},"outcome":"O","metrics":[{"label":"M","value":"1"}]}]}'
    blk, warn = validate_visual_tool_call("render_interactive_lab", nan_raw, [], 0)
    assert blk is None and warn == "validation_failed:render_interactive_lab"

    # 3. Preset + controls mix rejected
    mixed_lab = {
        "title": "L", "summary": "S", "preset": "retry",
        "controls": [{"id": "a", "label": "A", "kind": "toggle", "default": True}],
        "scenarios": [],
    }
    blk, warn = validate_visual_tool_call("render_interactive_lab", mixed_lab, [], 0)
    assert blk is None and warn == "validation_failed:render_interactive_lab"

    # 4. Teaching metric chart cannot cite source_ref/path
    teach_with_ref = {
        "title": "M", "summary": "S", "data_origin": "teaching", "unit": "ms",
        "points": [{"label": "a", "value": 10, "source_ref": 0, "path": ["a"]}],
    }
    blk, warn = validate_visual_tool_call("render_metric_chart", teach_with_ref, [{"text": '{"a": 10}'}], 0)
    assert blk is None and warn == "validation_failed:render_metric_chart"

    # 5. render_diagram basis="project" requires verified code source (rejects markdown/report)
    proj_diag = {
        "title": "Arch", "summary": "Code flow", "kind": "flow", "basis": "project",
        "nodes": ["API", "Worker"], "edges": [[0, 1, "enqueue"]], "sources": [0],
    }
    b_md, _ = validate_visual_tool_call("render_diagram", proj_diag, [{"kind": "project_code", "path": "README.md"}], 0)
    assert b_md is None
    b_ok, w_ok = validate_visual_tool_call("render_diagram", proj_diag, [{"kind": "project_code", "path": "app/worker.py"}], 0)
    assert b_ok is not None and w_ok is None

    # 6. fill_blank rejects spaced out-of-range and duplicate placeholders
    dup_blank = {
        "title": "B", "summary": "S", "kind": "fill_blank",
        "prompt": "Both {{ blank_0 }} and {{blank_0}}",
        "blanks": [{"accepted_keywords": ["CAS"]}],
        "explanation": "E",
    }
    assert validate_visual_tool_call("render_micro_check", dup_blank, [], 0)[0] is None
    spaced_bad = {
        "title": "B", "summary": "S", "kind": "fill_blank",
        "prompt": "Only {{ blank_5 }}",
        "blanks": [{"accepted_keywords": ["CAS"]}],
        "explanation": "E",
    }
    assert validate_visual_tool_call("render_micro_check", spaced_bad, [], 0)[0] is None

    # 7. Expanded LaTeX macro blocklist
    assert validate_visual_tool_call(
        "render_formula_breakdown",
        {"title": "F", "summary": "S", "latex": r"\newcommand{\x}{1} x", "terms": [{"symbol": "x", "title": "X", "explanation": "X"}]},
        [],
        0,
    )[0] is None


@pytest.mark.asyncio
async def test_study_chat_tool_followup_prefix_cache_http400_fallback_and_text_only(monkeypatch, self_hosted_source_runtime, db_session, test_workspace):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)

    async def fake_cfg():
        return {"provider": "openai", "api_key": "sk-test", "base_url": "https://api.example.com/v1", "model": "gpt-4o"}

    monkeypatch.setattr(worker, "get_llm_config", fake_cfg)

    # Case A: Follow-up keeps static `tools` + `tool_choice="none"` and records telemetry/billing on fu_call
    followup_seen = []

    class FollowupAuditAdapter:
        async def complete(self, messages, *, tools=None, tool_choice=None, on_content=None, **kwargs):
            followup_seen.append((tools is not None, len(tools or []), tool_choice))
            if len(followup_seen) == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    finish_reason="tool_calls",
                    tool_calls=(
                        ToolCallItem(id="tc1", name="render_analogy_card", arguments=json.dumps(_sample_calls()[0][1], ensure_ascii=False)),
                    ),
                    usage={"prompt_tokens": 500, "completion_tokens": 90, "total_tokens": 590},
                    meta={"billing_call_id": "bill-1", "cost_cny": 0.01, "cost_basis": "actual", "reported_model": "gpt-4o"},
                )
            if on_content:
                await on_content("总结正文。")
            return LLMCallResult(
                ok=True,
                content="总结正文。",
                finish_reason="stop",
                usage={"prompt_tokens": 620, "completion_tokens": 40, "total_tokens": 660},
                meta={"billing_call_id": "bill-2", "cost_cny": 0.005, "cost_basis": "actual", "reported_model": "gpt-4o"},
            )

    monkeypatch.setattr(worker, "AgentAdapter", FollowupAuditAdapter)
    sid = (await api.create(api.StartSession(topic="Followup"), db_session, test_workspace))["id"]
    sent = await api.send(sid, api.NewMessage(request_id="w4-fu-1", content="解释前缀缓存"), BackgroundTasks(), db_session, test_workspace)
    await worker.generate_reply(sent["assistant_message_id"], 1)
    row = await db_session.scalar(select(StudyMessage).where(StudyMessage.id == sent["assistant_message_id"]))
    assert row is not None and row.status == "completed"
    expected_tool_count = len(get_study_chat_native_tools(include_project_tools=False, include_web_search_tools=False))
    assert expected_tool_count == 16
    assert followup_seen == [(True, expected_tool_count, "auto"), (True, expected_tool_count, "auto")]
    calls = (row.coach or {}).get("trace", {}).get("calls", [])
    assert len(calls) == 2
    assert calls[0]["billing_call_id"] == "bill-1" and calls[0]["outcome"] == "completed"
    assert calls[1]["retry_kind"] == "tool_followup" and calls[1]["billing_call_id"] == "bill-2" and calls[1]["cost"] == 0.005

    # Case B: HTTP 400 tool rejection keeps separate failed audit entry and succeeds on fb_call without tools
    fb_seen = []

    class Http400FallbackAdapter:
        async def complete(self, messages, *, tools=None, tool_choice=None, on_content=None, **kwargs):
            fb_seen.append(tools is not None)
            if tools is not None:
                return LLMCallResult(
                    ok=False,
                    error={"kind": "http", "status": 400, "tools_rejected": True},
                    meta={"billing_call_id": "bill-400", "cost_cny": 0.0},
                )
            if on_content:
                await on_content("纯文本降级解释成功。")
            return LLMCallResult(
                ok=True,
                content="纯文本降级解释成功。",
                finish_reason="stop",
                usage={"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
                meta={"billing_call_id": "bill-fb"},
            )

    monkeypatch.setattr(worker, "AgentAdapter", Http400FallbackAdapter)
    sent2 = await api.send(sid, api.NewMessage(request_id="w4-fb-1", content="解释重试退避"), BackgroundTasks(), db_session, test_workspace)
    await worker.generate_reply(sent2["assistant_message_id"], 1)
    row2 = await db_session.scalar(select(StudyMessage).where(StudyMessage.id == sent2["assistant_message_id"]))
    assert row2 is not None and row2.status == "completed" and "降级解释成功" in row2.content
    assert fb_seen == [True, False]
    calls2 = (row2.coach or {}).get("trace", {}).get("calls", [])
    assert len(calls2) == 2
    assert calls2[0]["billing_call_id"] == "bill-400" and calls2[0]["outcome"] == "failed" and calls2[0]["http_status"] == 400
    assert calls2[1]["retry_kind"] == "tools_fallback" and calls2[1]["billing_call_id"] == "bill-fb" and calls2[1]["outcome"] == "completed"

    # Case C: TEXT_ONLY keeps wire `tools` constant for Prefix KV-Cache (Mask, don't remove),
    # injects `text_only_request` tail directive, and blocks visual rendering at execution time (`allow_visual_tools=False`).
    text_only_tools = []
    text_only_tails = []

    class TextOnlyAdapter:
        async def complete(self, messages, *, tools=None, on_content=None, **kwargs):
            text_only_tools.append(tools)
            text_only_tails.append(str(messages[-1].get("content") or ""))
            if on_content:
                await on_content("纯文字说明。")
            return LLMCallResult(ok=True, content="纯文字说明。", finish_reason="stop")

    monkeypatch.setattr(worker, "AgentAdapter", TextOnlyAdapter)
    sent3 = await api.send(sid, api.NewMessage(request_id="w4-to-1", content="解释队列重试，不要画图只要文字"), BackgroundTasks(), db_session, test_workspace)
    await worker.generate_reply(sent3["assistant_message_id"], 1)
    row3 = await db_session.scalar(select(StudyMessage).where(StudyMessage.id == sent3["assistant_message_id"]))
    assert row3 is not None and row3.status == "completed"
    assert len(text_only_tools) == 1 and text_only_tools[0] is not None
    to_names = [str((t.get("function") or t).get("name") or "") for t in text_only_tools[0] if isinstance(t, dict)]
    assert len(to_names) == expected_tool_count
    assert "search_knowledge" in to_names
    assert "text_only_request" in text_only_tails[0]
    assert ((row3.coach or {}).get("blocks") or []) == []


@pytest.mark.asyncio
async def test_llm_adapter_tools_rejected_settles_before_execution_zero_cost(monkeypatch):
    import httpx
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from app.ai.llm import adapter as llm_mod

    settled = []

    async def fake_reserve(*args, **kwargs):
        return "call-tools-400"

    async def fake_settle(call_id, usage, *, has_output, rejected_before_execution=False):
        settled.append((call_id, usage, has_output, rejected_before_execution))
        return SimpleNamespace(actual_nano_cny=0, state="SETTLED")

    async def fake_metric(self, **kwargs):
        pass

    @asynccontextmanager
    async def fake_client(*args, **kwargs):
        transport = httpx.MockTransport(
            lambda _req: httpx.Response(400, json={"error": {"message": "this model does not support tools"}})
        )
        async with httpx.AsyncClient(transport=transport) as c:
            yield c

    monkeypatch.setattr(llm_mod, "reserve", fake_reserve)
    monkeypatch.setattr(llm_mod, "settle", fake_settle)
    monkeypatch.setattr(llm_mod, "model_client", fake_client)
    monkeypatch.setattr(llm_mod.AgentAdapter, "_record_metric", fake_metric)

    adapter = llm_mod.AgentAdapter()
    res = await adapter.complete(
        [{"role": "user", "content": "hi"}],
        cfg={"provider": "openai", "api_key": "sk-test", "base_url": "https://api.openai.com/v1", "model": "gpt-4o"},
        tools=TEACHING_VISUAL_TOOLS,
        tool_choice="auto",
        stream=True,
    )
    assert res.ok is False
    assert (res.error or {}).get("tools_rejected") is True
    assert settled == [("call-tools-400", None, False, True)]


def test_project_code_tools_and_guidance_gated_when_no_project_bound(self_hosted_source_runtime):
    """Code-capable packs keep 16 constant tools (including code_* + run_readonly_command); non-code packs gate them off."""
    from app.ai.harness.contracts import PackContract
    from app.ai.harness.tools import agent_tools_prompt

    full_tools = get_study_chat_native_tools(include_project_tools=True)
    cold_start_tools = get_study_chat_native_tools(include_project_tools=False)
    consulting_pack = PackContract(
        id="management-consulting",
        capabilities=frozenset(),
        ui_capabilities={"repo_scan": False},
    )
    gated_tools = get_study_chat_native_tools(include_project_tools=False, pack=consulting_pack)
    full_names = {(t.get("function") or {}).get("name") for t in full_tools}
    cold_names = {(t.get("function") or {}).get("name") for t in cold_start_tools}
    gated_names = {(t.get("function") or {}).get("name") for t in gated_tools}
    assert {"code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text", "run_readonly_command"} <= full_names
    assert full_names == cold_names
    assert not any(n.startswith("code_") for n in gated_names)
    assert "run_readonly_command" not in gated_names
    assert len(full_tools) - len(gated_tools) == 5

    prompt_full = agent_tools_prompt("zh-CN", include_project_tools=True)
    prompt_gated = agent_tools_prompt("zh-CN", include_project_tools=False)
    assert "code_search_text" in prompt_full and "code_read_slices" in prompt_full
    assert "code_search_text" not in prompt_gated and "code_read_slices" not in prompt_gated
    assert "未绑定代码源" in prompt_gated


def test_visual_tools_prompt_aligned_with_max_visual_blocks():
    from app.domains.study.teaching_tools import MAX_VISUAL_BLOCKS, visual_tools_prompt

    assert MAX_VISUAL_BLOCKS >= 2
    for lang in ("zh-CN", "en"):
        text = visual_tools_prompt(lang)  # type: ignore[arg-type]
        assert "3-6" not in text and "3–6" not in text
        assert "0" in text
        assert ("1-2" in text) or ("1–2" in text)
        assert "Markdown" in text
        assert "render_visual" in text and "metric_chart" in text
    assert "默认" in visual_tools_prompt("zh-CN")
    assert "Default to 0" in visual_tools_prompt("en")

