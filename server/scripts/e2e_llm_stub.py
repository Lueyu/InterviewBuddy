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
CONSULTING_MARKER_1 = "CONSULTING_MECE_CHUNK_1"
CONSULTING_MARKER_2 = "CONSULTING_SIZING_CHUNK_2"
CONSULTING_MARKER_FINAL = "CONSULTING_SYNTHESIS_FINAL"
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


def _is_consulting_context(system_text: str, user_text: str) -> bool:
    combined = f"{system_text}\n{user_text}"
    return any(
        kw in combined
        for kw in (
            "管理咨询",
            "management_consulting",
            "management-consulting",
            "MECE",
            "Market Sizing",
            "PEI",
            "/case",
            "/pei",
            "case_proposal",
            "战略与商业分析",
        )
    )


def _consulting_templates() -> dict[str, dict[str, Any]]:
    return {
        "single_choice": _q(
            "single_choice",
            "当一家全国连锁茶饮品牌近两季度同店净利率下滑 4 个百分点时，遵循 MECE 原则的首轮利润树拆解应优先划分为哪两大分支？",
            "盈利能力案例遵循 利润 = 收入 - 成本，先互斥穷举定位收入端与成本端贡献再下钻客群与品类。",
            [{"title": "MECE 利润公式顶层拆解", "detail": "收入（客流×转化×客单价）与成本（固定+变动）互斥穷举。", "keywords": ["MECE", "收入", "成本"]}],
            options=[
                "收入端（客流量×转化率×客单价）与成本端（固定租金人力 + 变动原料包材佣金）",
                "仅考察门店装修风格与社交媒体曝光量",
                "直接假设必须全国涨价 10% 并测算宣传预算",
                "先对比竞品上市时间再决定是否裁员",
            ],
            answer_index=0,
        ),
        "multi_choice": _q(
            "multi_choice",
            "在开展一线城市现磨咖啡年市场规模（Market Sizing）估算时，以下哪些做法符合咨询量化规范？（多选）",
            "需要明确目标客群口径、区隔工作日与周末频次、并用供给侧门店数做交叉验算。",
            [{"title": "假设口径分层与交叉验算", "detail": "自顶向下人口漏斗结合供给侧门店产能校验量级。", "keywords": ["口径分层", "频次", "交叉验算"]}],
            options=[
                "按通勤白领、高校学生与非目标客群做互斥分层假设渗透率与年饮用杯数",
                "在得出需求侧估算后，用单店日均出杯量 × 城市门店数做供给侧交叉校验",
                "跳过单位换算，直接拍脑袋给出最终亿元数字",
                "对最敏感的渗透率与均价假设做 ±15% 敏感性区间说明",
            ],
            answer_indices=[0, 1, 3],
        ),
        "fill_blank": _q(
            "fill_blank",
            "商业尽调中衡量订阅制客户存量扩张健康度的净收入留存率简称 {{blank_0}}，当其持续低于 100% 时说明存量客群正在净流失。",
            "净收入留存率（NRR, Net Revenue Retention）衡量存量客户增购抵消流失后的净留存水平。",
            [{"title": "NRR 指标定义", "detail": "准确识别净收入留存率（NRR）。", "keywords": ["NRR", "净收入留存率"]}],
            difficulty=2,
            blanks=[{"label": "留存指标简称", "accepted_keywords": ["NRR", "Net Revenue Retention", "净收入留存率"], "semantic_hint": "净收入留存率简称"}],
        ),
        "open": _q(
            "open",
            "某高端消费品客户在华东区电商渠道收入增长 18%，但整体毛利率下滑 3.5pct，请按金字塔原则给出你的诊断假设与验证清单。",
            "先给核心假设（高折扣大促稀释均价或高毛利品类占比下降），再拆解品类组合、渠道佣金与退货率三项数据验证，最后提出分层控折方案。",
            [
                {"title": "结论先行与核心假设", "detail": "先给出明确主假设，而非罗列无优先级的清单。", "keywords": ["结论先行", "假设", "毛利率"]},
                {"title": "品类渠道拆解与数据验证", "detail": "区分品类结构偏移、折扣率与平台扣点变动。", "keywords": ["品类结构", "折扣", "佣金"]},
            ],
        ),
        "case_proposal": _q(
            "case_proposal",
            "某连锁精品超市华东区 40 家门店近两季度单店净利下滑 22%，请结合给定经营数据完成 MECE 根因拆解与 90 天止血方案。",
            "1) 问题界定：外卖补贴拉高履约费率且生鲜损耗率上升；2) MECE 拆解：区分堂食/外卖客单、毛利结构与履约成本；3) 90 天落地：设满减门槛、优化生鲜日清预测，目标净利恢复 >=15%。",
            [
                {"title": "MECE 利润树与异常拐点定位", "detail": "互斥拆解收入（堂食/外卖）与成本（生鲜损耗/外卖扣点与履约）。", "keywords": ["MECE", "外卖", "生鲜损耗"]},
                {"title": "90 天分阶段止血方案与验收指标", "detail": "提出可量化落地的定价/履约/库存措施及北极星验收口径。", "keywords": ["90 天", "满减", "净利率"]},
            ],
            difficulty=4,
            code_snippet="经营背景数据：近两季度总营收持平（-1%），但外卖占比由 28% 升至 44%；外卖单均履约与平台佣金占客单价 21%，生鲜品控损耗率由 4.2% 升至 7.6%。",
            advice="按「问题界定与假设 → MECE 定量拆解 → 90 天分阶段落地与风险兜底」结构作答。",
        ),
    }


def _build_live_exam_payload(user_text: str, system_text: str = "") -> dict[str, Any]:
    consulting = _is_consulting_context(system_text, user_text)
    mix: dict[str, int] = (
        {"single_choice": 1, "open": 1, "case_proposal": 1}
        if consulting
        else {"single_choice": 1, "open": 1, "code": 1}
    )
    if m := re.search(
        r'\{[^{}]*"(?:single_choice|open|code|multi_choice|fill_blank|spot_bug|case_proposal)"[^{}]*\}',
        user_text,
    ):
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                filtered = {k: int(v) for k, v in parsed.items() if isinstance(v, int) and v > 0}
                if filtered:
                    mix = filtered
        except ValueError:
            pass

    templates: dict[str, dict[str, Any]] = _consulting_templates() if consulting else {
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
        "case_proposal": _consulting_templates()["case_proposal"],
    }
    include_focus_domain = "onboarding_starter_pack" in user_text or "STARTER PACK EXTENSION" in system_text
    questions: list[dict[str, Any]] = []
    for fmt, qty in mix.items():
        tpl = templates.get(fmt, templates["open"])
        for idx in range(qty):
            item = dict(tpl)
            if idx > 0:
                item["title"] = f"{tpl['title']}（变体 {idx + 1}）"
            if include_focus_domain:
                item["focus_domain"] = "MECE 商业案例拆解" if consulting else "RAG 检索架构"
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
    if "SLICE1_ENTITY_LINK_PROBE" in last_user and "query_resources" in tool_names:
        return (
            "先查询工作区未解决错题本获取真实题号与站内链接。",
            "query_resources",
            json.dumps({"kind": "question", "filters": {"scope": "wrong", "wrong_status": "unresolved"}}, ensure_ascii=False),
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
            structured_obj = _build_live_exam_payload(last_user, system_text)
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

            if "SLICE1_ENTITY_LINK_PROBE" in last_user:
                tool_items = []
                for tm in messages[last_user_idx + 1 :]:
                    if tm.get("role") == "tool":
                        try:
                            parsed = json.loads(str(tm.get("content") or "{}"))
                            if isinstance(parsed.get("items"), list):
                                tool_items.extend(parsed["items"])
                        except Exception:
                            pass
                first_item = next((it for it in tool_items if it.get("short_code") == "E2E-MCQ-01"), None) or (tool_items[0] if tool_items else {})
                code = first_item.get("short_code") or "E2E-MCQ-01"
                url = first_item.get("url") or f"/library/questions?code={code}"
                title = str(first_item.get("title") or "RRF 融合常数 k=60 原理")[:48]
                chunks = [
                    "已从错题本检索到以下未解决错题，点击芯片即可查看原题：\n\n",
                    f"1. [{title}]({url})（未解决错题）\n",
                    "2. 外链拦截校验：[不可点击外链](https://evil.example/phish)\n",
                ]
            elif "HITL_APPROVE_NOTE" in last_user:
                chunks = [
                    f"已为你生成学习笔记提案「{HITL_NOTE_TITLE}」（状态：待审批）。",
                    "\n\n请在下方审批卡片中核对内容，点击「批准执行」后才会正式写入知识库。",
                ]
            elif "HITL_REJECT_TASK" in last_user:
                chunks = [
                    f"已为你生成练习任务提案「{HITL_TASK_TITLE}」（状态：待审批）。",
                    "\n\n你可以在下方审批卡片中选择批准或驳回，未确认前不会写入任务列表。",
                ]
            elif _is_consulting_context(system_text, last_user):
                if "/pei" in last_user.lower() or "pei" in last_user.lower() or "领导力" in last_user:
                    chunks = [
                        f"### PEI 领导力深度追问（{CONSULTING_MARKER_1}）\n\n请你用 60 秒先交代当时最棘手的业务阻力，以及**你个人**而非团队拍板的关键决定。",
                        f"\n\n定量核查（{CONSULTING_MARKER_2}）：请明确指出在推动跨部门对齐前后，核心经营指标（如毛利率或周转天数）变化了多少？",
                        f"\n\n追问收口（{CONSULTING_MARKER_FINAL}）：如果当时对方拒绝配合，你的备选沟通路径与风险兜底是什么？",
                    ]
                else:
                    chunks = [
                        f"### MECE 商业案例拆解与假设树（{CONSULTING_MARKER_1}）\n\n先做口径澄清：盈利下滑需互斥拆解为**收入端（客流 × 转化 × 客单价）**与**成本端（固定租金人力 + 变动原料佣金）**。",
                        f"\n\n定量估算校验（{CONSULTING_MARKER_2}）：建议用单店日均订单与毛利率变动交叉核对，优先锁定贡献超过 60% 跌幅的主因分支。",
                        f"\n\n金字塔收口建议（{CONSULTING_MARKER_FINAL}）：请先给出你的首轮主假设，再列出最想先向客户调取的 2 项财务数据。",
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

    # Minimal valid MPEG-1 Layer-3 silent frame (128kbps, 44.1kHz, 417 bytes = 26ms)
    _SILENT_MP3_FRAME = b"\xff\xfb\x90\x00" + (b"\x00" * 413)

    @stub.post("/v1/audio/speech")
    async def audio_speech(_request: Request):
        async def _chunks():
            for _ in range(18):
                await asyncio.sleep(0.015)
                yield _SILENT_MP3_FRAME

        return StreamingResponse(_chunks(), media_type="audio/mpeg")

    @stub.post("/v1/audio/transcriptions")
    async def audio_transcriptions(_request: Request):
        return JSONResponse({"text": "结合我的项目，再追问一下断线重连后的幂等保障。"})

    return stub
