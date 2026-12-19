"""Local loopback OpenAI-compatible SSE/tool/JSON LLM stub for full-stack E2E.

Runs exclusively on `127.0.0.1` inside the E2E harness so the real FastAPI
backend orchestrator, ReAct tool loop, HITL PolicyEngine, SSE streaming wire
protocol, AI live exam generator, and strict rubric judge execute 100%
end-to-end against PostgreSQL 18 without external network calls.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

STUB_MODEL = "e2e-chat-model"
STUB_API_KEY = "sk-e2e-local-stub-key-0123456789abcdef"
STREAM_MARKER_1 = "FULLSTACK_SSE_CHUNK_1"
STREAM_MARKER_2 = "FULLSTACK_SSE_CHUNK_2"
STREAM_MARKER_FINAL = "FULLSTACK_SSE_FINAL"
HITL_NOTE_TITLE = "E2E HITL 审批沉淀笔记"
HITL_TASK_TITLE = "E2E HITL 驳回验证任务"

XSS_REFERENCE_HTML = (
    '<div class="ans-tldr evil-injected"><p>DOMPurify 清洗后的真实后端参考解析：'
    "BM25 负责词法精确命中，向量检索负责语义召回，经 RRF(k=60) 融合后送入精排。</p>"
    '<script>window.__examReportXss="script";</script>'
    '<img src="x" onerror="window.__examReportXss=\'img\'">'
    '<a href="javascript:alert(1)">恶意链接</a></div>'
)


def _extract_rubric_titles(user_text: str) -> tuple[list[str], float]:
    max_pts = float(m.group(1)) if (m := re.search(r"满分[：:]\s*([0-9]+(?:\.[0-9]+)?)", user_text)) else 5.0
    titles: list[str] = []
    if block_m := re.search(r"评分要点（rubric）[：:]\s*\n(.*?)\n参考答案摘要", user_text, re.S):
        for line in block_m.group(1).splitlines():
            if item_m := re.match(r"^\s*\d+\.\s*(.+?)\s*$", line):
                if raw := item_m.group(1).split(" —— ", 1)[0].strip():
                    titles.append(raw)
    return titles, max_pts


def _q(fmt: str, title: str, ref: str, pts: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "format": fmt, "title": title, "difficulty": 3, "options": None, "answer_index": None,
        "answer_indices": None, "blanks": None, "code_snippet": None, "rubric_points": pts,
        "reference_answer": ref, "advice": "结合工程权衡与生产观测记忆。",
    }
    base.update(extra)
    return base


def _build_live_exam_payload(user_text: str) -> dict[str, Any]:
    mix: dict[str, int] = {"single_choice": 1, "open": 1, "code": 1}
    if m := re.search(r"\{[^{}]*\"(?:single_choice|open|code|multi_choice|fill_blank|spot_bug)\"[^{}]*\}", user_text):
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                filtered = {k: int(v) for k, v in parsed.items() if isinstance(v, int) and v > 0}
                if filtered:
                    mix = filtered
        except ValueError:
            pass

    templates: dict[str, dict[str, Any]] = {
        "single_choice": _q(
            "single_choice",
            "在 Hybrid RAG 检索中，使用 RRF（k=60）融合 BM25 与向量检索的主要目的是什么？",
            "RRF 使用 1/(k+rank) 将多路异构排序映射至同一无量纲空间。",
            [{"title": "倒数秩融合消除量纲偏差", "detail": "基于排名而非原始分数融合。", "keywords": ["RRF", "倒数秩"]}],
            options=[
                "基于倒数秩平滑合并不同量纲的召回打分，提升召回稳健性",
                "直接替代 Cross-Encoder 精排",
                "仅按字数升序重排",
                "转为随机向量投影",
            ],
            answer_index=0,
        ),
        "multi_choice": _q(
            "multi_choice",
            "设计生产级 ReAct Agent 循环时，以下哪些护栏能有效防止无限工具调用与预算失控？（多选）",
            "应同时配置外层时间/Token 熔断、重复工具调用检测与并发背压。",
            [{"title": "外层预算与背压护栏", "detail": "时间/Token/并发与重复检测缺一不可。", "keywords": ["超时", "去重", "背压"]}],
            options=[
                "外层设置墙钟超时与总 Token 预算硬熔断",
                "对重复 tool_name + arguments 做去重阻断",
                "静默吞掉超时并伪造成功",
                "为子代理并行扇出施加并发信号量背压",
            ],
            answer_indices=[0, 1, 3],
        ),
        "fill_blank": _q(
            "fill_blank",
            "在 RRF 倒数秩融合公式中，融合分等于各路召回的 1 / ({{blank_0}} + rank) 之和，常取常数 k=60。",
            "公式为 sum(1 / (k + rank))，工程默认 k=60。",
            [{"title": "RRF 平滑常数 k", "detail": "分母包含平滑常数 k。", "keywords": ["k", "60"]}],
            difficulty=2,
            blanks=[{"label": "平滑常数", "accepted_keywords": ["k", "60", "常数k"], "semantic_hint": "RRF 平滑常数 k"}],
        ),
        "spot_bug": _q(
            "spot_bug",
            "下方异步工具重试代码在生产环境会导致哪类严重问题？",
            "捕获 TimeoutError 后返回 ok=True 属于静默吞错与工具层假成功。",
            [{"title": "禁止静默吞错伪造成功", "detail": "吞掉 TimeoutError 并返回 ok=True 会掩盖真实超时。", "keywords": ["TimeoutError", "假成功"]}],
            options=[
                "静默吞掉 TimeoutError 导致外层超时失效并伪造成功",
                "变量命名不符合驼峰规范",
                "asyncio.sleep 无法 await",
                "缺少类型注解导致崩溃",
            ],
            answer_index=0,
            code_snippet=(
                "async def call_tool(fn):\n    for _ in range(5):\n        try:\n"
                "            return await fn()\n        except TimeoutError:\n            pass\n    return {'ok': True}"
            ),
        ),
        "open": _q(
            "open",
            "请结合工程经验，拆解 Hybrid RAG（BM25 + 向量检索 + RRF + Rerank）的召回精排闭环及延迟优化要点。",
            XSS_REFERENCE_HTML,
            [
                {"title": "双路召回互补机制", "detail": "BM25 保精确词法，向量保语义泛化。", "keywords": ["BM25", "向量"]},
                {"title": "RRF 融合与精排控延迟", "detail": "RRF(k=60) 合并排序后对 Top-N 精排。", "keywords": ["RRF", "精排"]},
            ],
        ),
        "code": _q(
            "code",
            "请用 Python 实现 rrf_merge(bm25_ids, dense_ids, k=60) 函数，返回按 RRF 分数降序排列的文档 ID 列表。",
            "遍历两路列表用 1.0/(k+rank) 累加到 scores 字典，最后按分数降序返回键列表。",
            [
                {"title": "倒数秩累加公式", "detail": "对两路列表按位次累加 1/(k+rank)。", "keywords": ["scores", "enumerate"]},
                {"title": "按总分降序稳定排序", "detail": "使用 sorted(..., reverse=True) 输出文档 ID。", "keywords": ["sorted", "reverse"]},
            ],
            code_language="python",
            starter_code="def rrf_merge(bm25_ids: list[str], dense_ids: list[str], k: int = 60) -> list[str]:\n    scores: dict[str, float] = {}\n    return []\n",
        ),
    }
    questions: list[dict[str, Any]] = []
    for fmt, qty in mix.items():
        tpl = templates.get(fmt, templates["open"])
        for idx in range(qty):
            item = dict(tpl)
            if idx > 0:
                item["title"] = f"{tpl['title']}（变体 {idx + 1}）"
            questions.append(item)
    return {"questions": questions}


def _build_strict_judgement(user_text: str) -> dict[str, Any]:
    req = json.loads(user_text)
    answer = str(req.get("answer") or "")
    quote = next((line.strip() for line in answer.splitlines() if line.strip()), answer.strip())[:80]
    quotes = [quote] if quote else []
    scores = []
    for c in (req.get("rubric") or {}).get("criteria") or []:
        anchors = c.get("score_anchors") or []
        sc = 4 if quotes else 0
        anc = next((a for a in anchors if a.get("score") == sc), anchors[-1])
        scores.append({
            "criterion_id": c["criterion_id"], "score": sc, "max_score": 4, "answer_quotes": quotes,
            "satisfied_anchors": [anc["anchor_id"]], "missing_points": [] if sc == 4 else [c.get("title", "要点缺失")],
            "reasoning_summary": "候选人原答准确阐述核心机制与边界权衡。" if sc == 4 else "未提供有效作答内容。",
            "why_not_higher": "已达到最高档要求。" if sc == 4 else "缺少机制展开与量化边界。",
        })
    return {
        "question_id": req["question_id"], "answer_revision_id": req["answer_revision_id"],
        "rubric_version": req["rubric_version"], "judge_version": req["judge_version"],
        "criterion_scores": scores, "critical_errors": [],
        "strengths": ["作答结构清晰，覆盖关键机制。"] if quotes else [],
        "improvements": [] if quotes else ["补充机制与量化指标。"],
    }


def _sse(
    cid: str,
    model: str,
    delta: dict[str, Any],
    finish: str | None = None,
    usage: dict[str, int] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "id": cid, "object": "chat.completion.chunk", "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    if usage is not None:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _resolve_tool_call(tool_names: list[str], last_user: str, has_tool_reply: bool) -> tuple[str, str, str] | None:
    if has_tool_reply:
        return None
    if "propose_resource_change" in tool_names and "HITL_APPROVE_NOTE" in last_user:
        args = {
            "kind": "note",
            "op": "propose",
            "params": {
                "title": HITL_NOTE_TITLE,
                "body_markdown": "## HITL 审批实战沉淀\n\n本笔记通过真实 PolicyDecisionCard 审批流落库至 PostgreSQL。",
                "tags": ["e2e", "hitl"],
            },
        }
        return (
            "先发起 T2 学习笔记写入提案，待用户在卡片中批准后正式落库。",
            "propose_resource_change",
            json.dumps(args, ensure_ascii=False),
        )
    if "propose_resource_change" in tool_names and "HITL_REJECT_TASK" in last_user:
        args = {
            "kind": "plan_task",
            "op": "create",
            "params": {
                "title": HITL_TASK_TITLE,
                "kind": "PRACTICE",
                "est_minutes": 20,
                "why": "用于验证 T2 审批驳回后不落库",
            },
        }
        return (
            "先发起 T2 学习任务创建提案，等待用户在审批卡片确认或驳回。",
            "propose_resource_change",
            json.dumps(args, ensure_ascii=False),
        )
    if "search_knowledge" in tool_names and any(kw in last_user for kw in ("Hybrid RAG", "RRF", "知识库", "工具", "检索")):
        return (
            "先调用知识库检索工具核对 Hybrid RAG 与 RRF 资料。",
            "search_knowledge",
            '{"query": "Hybrid RAG RRF"}',
        )
    return None


def build_stub_llm_app() -> FastAPI:
    stub = FastAPI(title="E2E Local OpenAI-Compatible Stub")

    @stub.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        return {"object": "list", "data": [{"id": STUB_MODEL, "object": "model"}]}

    @stub.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        body = await request.json()
        model = str(body.get("model") or STUB_MODEL)
        messages = body.get("messages") or []
        tools = body.get("tools") or []
        stream = bool(body.get("stream", False))
        system_text = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
        user_msgs = [str(m.get("content") or "") for m in messages if m.get("role") == "user"]
        last_user = user_msgs[-1] if user_msgs else ""
        tool_names = [str((t.get("function") or {}).get("name") or "") for t in tools if isinstance(t, dict)]
        last_user_idx = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
        has_tool_reply = any(m.get("role") == "tool" for m in messages[last_user_idx + 1 :])

        structured_obj: dict[str, Any] | None = None
        if "冻结评分标准" in system_text or ('"rubric_version"' in last_user and '"criterion_scores"' in last_user):
            structured_obj = _build_strict_judgement(last_user)
        elif "面试评分官" in system_text or "评分要点（rubric）" in last_user:
            titles, max_pts = _extract_rubric_titles(last_user)
            structured_obj = {"points": max_pts, "reasoning": "候选人作答紧扣题干机制，覆盖全部评分要点。", "hit": titles, "missing": []}
        elif "multi-format exam paper" in system_text or '"question_mix"' in last_user:
            structured_obj = _build_live_exam_payload(last_user)
        elif "3-question mastery gate" in system_text or "required_dimensions" in last_user:
            structured_obj = {
                "raw_score": 88, "weak_tags": [],
                "summary": "闭卷回答准确覆盖核心机制、权衡代价与量化边界，达到通关标准。",
                "dimensions": [
                    {"key": "mechanism", "covered": True, "verbatim_quote": "BM25 与向量并行召回后经 RRF 融合", "gap": ""},
                    {"key": "tradeoffs_or_cost", "covered": True, "verbatim_quote": "Cross-Encoder 精排控制 Top-K 预算", "gap": ""},
                    {"key": "verified_metrics_or_bounds", "covered": True, "verbatim_quote": "k=60 平滑且 P95 延迟可控", "gap": ""},
                ],
            }

        if structured_obj is not None or not stream:
            obj = structured_obj if structured_obj is not None else {
                "title": "Hybrid RAG 检索与精排实战", "ok": True, "summary": "E2E deterministic JSON reply",
            }
            raw_json = json.dumps(obj, ensure_ascii=False)
            if not stream:
                return JSONResponse({
                    "id": f"chatcmpl-e2e-{secrets.token_hex(4)}", "object": "chat.completion", "model": model,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": raw_json}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 180, "completion_tokens": 120, "total_tokens": 300},
                })

            async def json_sse_gen():
                cid = f"chatcmpl-e2e-{secrets.token_hex(4)}"
                step = max(200, len(raw_json) // 4)
                for i in range(0, len(raw_json), step):
                    yield _sse(cid, model, {"content": raw_json[i : i + step]})
                    await asyncio.sleep(0.03)
                yield _sse(cid, model, {}, finish="stop", usage={"prompt_tokens": 220, "completion_tokens": 280, "total_tokens": 500})
                yield "data: [DONE]\n\n"

            return StreamingResponse(json_sse_gen(), media_type="text/event-stream")

        planned_tool = _resolve_tool_call(tool_names, last_user, has_tool_reply)

        async def sse_gen():
            cid = f"chatcmpl-e2e-{secrets.token_hex(4)}"
            if planned_tool is not None:
                reasoning, tool_name, tool_args = planned_tool
                yield _sse(cid, model, {"role": "assistant", "reasoning_content": reasoning})
                await asyncio.sleep(0.06)
                yield _sse(cid, model, {"tool_calls": [{
                    "index": 0,
                    "id": f"call_e2e_{secrets.token_hex(3)}",
                    "type": "function",
                    "function": {"name": tool_name, "arguments": tool_args},
                }]})
                await asyncio.sleep(0.06)
                yield _sse(cid, model, {}, finish="tool_calls", usage={"prompt_tokens": 240, "completion_tokens": 42, "total_tokens": 282})
                yield "data: [DONE]\n\n"
                return

            if "HITL_APPROVE_NOTE" in last_user:
                chunks = [
                    f"已为你生成学习笔记提案「{HITL_NOTE_TITLE}」（状态：待审批）。",
                    "\n\n请在下方审批卡片中核对内容，点击「批准执行」后才会正式写入知识库。",
                ]
            elif "HITL_REJECT_TASK" in last_user:
                chunks = [
                    f"已为你生成练习任务提案「{HITL_TASK_TITLE}」（状态：待审批）。",
                    "\n\n你可以在下方审批卡片中选择批准或驳回，未确认前不会写入任务列表。",
                ]
            else:
                chunks = [
                    f"### Hybrid RAG 检索与精排实战拆解\n\n第一阶段（{STREAM_MARKER_1}）：BM25 词法召回与稠密向量召回并行获取 Top-K 候选片段。",
                    f"\n\n第二阶段（{STREAM_MARKER_2}）：采用 RRF 倒数秩融合（k=60），按 `1 / (60 + rank)` 合并两路排序，消除量纲偏差。",
                    '\n\n<script>window.__chatXss="script";</script><img src="x" onerror="window.__chatXss=\'img\'">\n\n',
                    f"最终结论（{STREAM_MARKER_FINAL}）：融合候选经 Cross-Encoder 精排后输入回答生成，兼顾召回率与可控 P95 延迟。",
                ]

            yield _sse(cid, model, {"role": "assistant", "reasoning_content": "结合检索与策略结果输出结构化回复。"})
            for part in chunks:
                await asyncio.sleep(0.16)
                yield _sse(cid, model, {"content": part})
            yield _sse(cid, model, {}, finish="stop", usage={"prompt_tokens": 320, "completion_tokens": 140, "total_tokens": 460})
            yield "data: [DONE]\n\n"

        return StreamingResponse(sse_gen(), media_type="text/event-stream")

    return stub
