"""Full-stack Chromium E2E test server harness.

Boots the real FastAPI app (serving built `web/dist` + real `/api/v1/*` routes +
real H5 CSP headers) against an isolated PostgreSQL 18 `*_test` database, runs
real migrations + deterministic seeding for `standard` and `developer/owner`
workspaces, runs an in-process real assessment scoring worker loop, and serves
a local loopback OpenAI-compatible SSE/tool/JSON LLM stub on `127.0.0.1`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import signal
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import asyncpg
import uvicorn
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

STD_USER = ("e2e_standard", "StandardPass123!", "E2E 普通学员")
DEV_USER = ("e2e_owner", "OwnerPass123!", "E2E 开发者管理员")
STUB_MODEL = "e2e-chat-model"
STUB_API_KEY = "sk-e2e-local-stub-key-0123456789abcdef"
STREAM_MARKER_1 = "FULLSTACK_SSE_CHUNK_1"
STREAM_MARKER_2 = "FULLSTACK_SSE_CHUNK_2"
STREAM_MARKER_FINAL = "FULLSTACK_SSE_FINAL"
XSS_REFERENCE_HTML = (
    '<div class="ans-tldr evil-injected"><p>DOMPurify 清洗后的真实后端参考解析：'
    "BM25 负责词法精确命中，向量检索负责语义召回，经 RRF(k=60) 融合后送入精排。</p>"
    '<script>window.__examReportXss="script";</script>'
    '<img src="x" onerror="window.__examReportXss=\'img\'">'
    '<a href="javascript:alert(1)">恶意链接</a></div>'
)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
            options=["基于倒数秩平滑合并不同量纲的召回打分，提升召回稳健性", "直接替代 Cross-Encoder 精排", "仅按字数升序重排", "转为随机向量投影"],
            answer_index=0,
        ),
        "multi_choice": _q(
            "multi_choice",
            "设计生产级 ReAct Agent 循环时，以下哪些护栏能有效防止无限工具调用与预算失控？（多选）",
            "应同时配置外层时间/Token 熔断、重复工具调用检测与并发背压。",
            [{"title": "外层预算与背压护栏", "detail": "时间/Token/并发与重复检测缺一不可。", "keywords": ["超时", "去重", "背压"]}],
            options=["外层设置墙钟超时与总 Token 预算硬熔断", "对重复 tool_name + arguments 做去重阻断", "静默吞掉超时并伪造成功", "为子代理并行扇出施加并发信号量背压"],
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
            options=["静默吞掉 TimeoutError 导致外层超时失效并伪造成功", "变量命名不符合驼峰规范", "asyncio.sleep 无法 await", "缺少类型注解导致崩溃"],
            answer_index=0,
            code_snippet="async def call_tool(fn):\n    for _ in range(5):\n        try:\n            return await fn()\n        except TimeoutError:\n            pass\n    return {'ok': True}",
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


def _sse(cid: str, model: str, delta: dict[str, Any], finish: str | None = None, usage: dict[str, int] | None = None) -> str:
    payload: dict[str, Any] = {"id": cid, "object": "chat.completion.chunk", "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def build_stub_llm_app() -> FastAPI:
    stub = FastAPI(title="E2E Local OpenAI-Compatible Stub")

    @stub.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        return {"object": "list", "data": [{"id": STUB_MODEL, "object": "model"}]}

    @stub.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        body = await request.json()
        model, messages, tools, stream = str(body.get("model") or STUB_MODEL), body.get("messages") or [], body.get("tools") or [], bool(body.get("stream", False))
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
                "raw_score": 88, "weak_tags": [], "summary": "闭卷回答准确覆盖核心机制、权衡代价与量化边界，达到通关标准。",
                "dimensions": [
                    {"key": "mechanism", "covered": True, "verbatim_quote": "BM25 与向量并行召回后经 RRF 融合", "gap": ""},
                    {"key": "tradeoffs_or_cost", "covered": True, "verbatim_quote": "Cross-Encoder 精排控制 Top-K 预算", "gap": ""},
                    {"key": "verified_metrics_or_bounds", "covered": True, "verbatim_quote": "k=60 平滑且 P95 延迟可控", "gap": ""},
                ],
            }

        if structured_obj is not None or not stream:
            obj = structured_obj if structured_obj is not None else {"title": "Hybrid RAG 检索与精排实战", "ok": True, "summary": "E2E deterministic JSON reply"}
            raw_json = json.dumps(obj, ensure_ascii=False)
            if not stream:
                return JSONResponse({"id": f"chatcmpl-e2e-{secrets.token_hex(4)}", "object": "chat.completion", "model": model, "choices": [{"index": 0, "message": {"role": "assistant", "content": raw_json}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 180, "completion_tokens": 120, "total_tokens": 300}})

            async def json_sse_gen():
                cid = f"chatcmpl-e2e-{secrets.token_hex(4)}"
                step = max(200, len(raw_json) // 4)
                for i in range(0, len(raw_json), step):
                    yield _sse(cid, model, {"content": raw_json[i : i + step]})
                    await asyncio.sleep(0.03)
                yield _sse(cid, model, {}, finish="stop", usage={"prompt_tokens": 220, "completion_tokens": 280, "total_tokens": 500})
                yield "data: [DONE]\n\n"

            return StreamingResponse(json_sse_gen(), media_type="text/event-stream")

        trigger_tool = "search_knowledge" in tool_names and not has_tool_reply and any(kw in last_user for kw in ("Hybrid RAG", "RRF", "知识库", "工具", "检索"))

        async def sse_gen():
            cid = f"chatcmpl-e2e-{secrets.token_hex(4)}"
            if trigger_tool:
                yield _sse(cid, model, {"role": "assistant", "reasoning_content": "先调用知识库检索工具核对 Hybrid RAG 与 RRF 资料。"})
                await asyncio.sleep(0.08)
                yield _sse(cid, model, {"tool_calls": [{"index": 0, "id": f"call_e2e_{secrets.token_hex(3)}", "type": "function", "function": {"name": "search_knowledge", "arguments": '{"query": "Hybrid RAG RRF"}'}}]})
                await asyncio.sleep(0.08)
                yield _sse(cid, model, {}, finish="tool_calls", usage={"prompt_tokens": 240, "completion_tokens": 36, "total_tokens": 276})
                yield "data: [DONE]\n\n"
                return
            chunks = [
                f"### Hybrid RAG 检索与精排实战拆解\n\n第一阶段（{STREAM_MARKER_1}）：BM25 词法召回与稠密向量召回并行获取 Top-K 候选片段。",
                f"\n\n第二阶段（{STREAM_MARKER_2}）：采用 RRF 倒数秩融合（k=60），按 `1 / (60 + rank)` 合并两路排序，消除量纲偏差。",
                '\n\n<script>window.__chatXss="script";</script><img src="x" onerror="window.__chatXss=\'img\'">\n\n',
                f"最终结论（{STREAM_MARKER_FINAL}）：融合候选经 Cross-Encoder 精排后输入回答生成，兼顾召回率与可控 P95 延迟。",
            ]
            yield _sse(cid, model, {"role": "assistant", "reasoning_content": "结合检索结果按召回、融合、精排三段输出清晰结论。"})
            for part in chunks:
                await asyncio.sleep(0.18)
                yield _sse(cid, model, {"content": part})
            yield _sse(cid, model, {}, finish="stop", usage={"prompt_tokens": 320, "completion_tokens": 140, "total_tokens": 460})
            yield "data: [DONE]\n\n"

        return StreamingResponse(sse_gen(), media_type="text/event-stream")

    return stub


def _configure_env(db_url: str, static_dir: Path, llm_port: int) -> None:
    if not urlparse(db_url).path.endswith("_test"):
        raise RuntimeError(f"Refusing to boot E2E server on non-_test database: {db_url}")
    os.environ.update({
        "DATABASE_URL": db_url, "STATIC_DIR": str(static_dir), "DEPLOYMENT_PROFILE": "self_hosted",
        "APP_SECURITY_PROFILE": "oss_local", "API_TOKEN": secrets.token_urlsafe(36),
        "AUTH_SESSION_SECRET": secrets.token_urlsafe(36), "INTERVIEWBUDDY_SECRETS_KEY": Fernet.generate_key().decode(),
        "MODEL_LOCAL_ORIGINS": json.dumps([f"http://127.0.0.1:{llm_port}"]), "LLM_PROVIDER": "openai_compatible",
        "LLM_BASE_URL": f"http://127.0.0.1:{llm_port}/v1", "LLM_API_KEY": STUB_API_KEY, "LLM_MODEL": STUB_MODEL,
        "RAG_DISABLE_LOCAL_ONNX": "1", "LOG_FILE": "", "RSI_ONLINE_JUDGE_ENABLED": "false",
        "API_RATE_LIMITS": json.dumps({"read": {"burst": 2000, "per_minute": 10000, "daily": 100000}, "write": {"burst": 600, "per_minute": 3000, "daily": 50000}, "llm": {"burst": 120, "per_minute": 1000, "daily": 10000}}),
    })


def _done_onboarding() -> dict[str, Any]:
    ts = "2026-01-01T00:00:00Z"
    return {"onboarding": {
        "version": 2, "wizard_completed_at": ts, "wizard_skipped_at": None,
        "tour_completed_at": ts, "tour_skipped_at": None, "checklist_dismissed": True,
        "focus_domains": ["rag", "agent"], "force_wizard": False,
    }}


async def _bootstrap_and_seed(db_url: str, llm_port: int) -> dict[str, Any]:
    from sqlalchemy import select

    from app import models as m
    from app.ai.llm.model_registry import save_llm_registry
    from app.db import SessionLocal, engine
    from app.domains.study.curriculum.importer import CurriculumCardIn, CurriculumLessonIn, import_curriculum_items
    from app.entrypoints.seed import seed as run_base_seed
    from app.platform.auth.developer_tokens import issue_developer_token
    from app.platform.auth.local_credentials import enroll
    from app.platform.auth.security import generate_recovery_code, hash_password, recovery_code_digest
    from app.platform.runtime.recovery_control import provision_known_installation

    conn = await asyncpg.connect(db_url.replace("+asyncpg", ""))
    try:
        async with engine.begin() as sa_conn:
            await sa_conn.run_sync(m.Base.metadata.create_all)
        for path in sorted((SERVER_ROOT / "migrations").glob("*.sql")):
            await conn.execute(path.read_text(encoding="utf-8"))
    finally:
        await conn.close()

    async with SessionLocal.begin() as session:
        await provision_known_installation(session)
    await run_base_seed()

    reg = {
        "version": 2, "default_model_id": f"e2e-local::{STUB_MODEL}", "fast_model_id": f"e2e-local::{STUB_MODEL}",
        "providers": [{"id": "e2e-local", "provider": "openai_compatible", "name": "E2E Local Stub", "base_url": f"http://127.0.0.1:{llm_port}/v1", "api_key": STUB_API_KEY, "models": [{"id": f"e2e-local::{STUB_MODEL}", "model": STUB_MODEL, "label": "E2E Chat Model", "enabled": True, "capabilities": {"reasoning": True}}]}],
    }
    now = datetime.now(timezone.utc)
    seeded: dict[str, Any] = {}

    async with SessionLocal() as s:
        pws = await s.scalar(select(m.Workspace).where(m.Workspace.slug == "personal"))
        assert pws is not None
        pws.pack_id, pws.industry_key, pws.preferences = "ai-engineering", "tech_ai", _done_onboarding()
        await enroll(s, os.environ["API_TOKEN"])
        await save_llm_registry(reg, workspace_id=None, session=s)
        s.add(m.AppSetting(key="llm_sharing", value={"enabled": True}))

        dev_u = m.User(email="e2e-owner@accounts.local.invalid", display_name=DEV_USER[2])
        s.add(dev_u)
        await s.flush()
        s.add(m.WorkspaceMember(workspace_id=pws.id, user_id=dev_u.id, role="owner"))
        dev_a = m.AuthAccount(username=DEV_USER[0], display_name=DEV_USER[2], user_id=dev_u.id, workspace_id=pws.id, is_owner=True, account_tier="developer", password_hash=await hash_password(DEV_USER[1]), recovery_hash=recovery_code_digest(generate_recovery_code()))
        s.add(dev_a)
        await s.flush()
        pws.owner_account_id = dev_a.id
        _, raw_dev_token = await issue_developer_token(s, note="e2e-owner", issued_by_account_id=dev_a.id, for_username=DEV_USER[0])
        seeded["developerToken"] = raw_dev_token

        sws = m.Workspace(slug="u-e2e-standard", name="E2E 普通学员工作区", target_role="AI Agent 应用开发工程师", target_level="P6", industry_key="tech_ai", pack_id="ai-engineering", is_demo=False, preferences=_done_onboarding())
        s.add(sws)
        await s.flush()
        std_u = m.User(email="e2e-standard@accounts.local.invalid", display_name=STD_USER[2])
        s.add(std_u)
        await s.flush()
        s.add(m.WorkspaceMember(workspace_id=sws.id, user_id=std_u.id, role="owner"))
        std_a = m.AuthAccount(username=STD_USER[0], display_name=STD_USER[2], user_id=std_u.id, workspace_id=sws.id, is_owner=False, account_tier="standard", password_hash=await hash_password(STD_USER[1]), recovery_hash=recovery_code_digest(generate_recovery_code()))
        s.add(std_a)
        await s.flush()
        sws.owner_account_id = std_a.id
        await save_llm_registry(reg, workspace_id=sws.id, session=s)

        rag_sid = await s.scalar(select(m.Skill.id).where(m.Skill.key == "rag"))
        agent_sid = await s.scalar(select(m.Skill.id).where(m.Skill.key == "agent"))

        cs = m.StudySession(workspace_id=pws.id, title="Hybrid RAG 检索与 RRF 预习", status="active", active_mode="free", context={})
        s.add(cs)
        await s.flush()
        s.add_all([
            m.StudyMessage(session_id=cs.id, request_id="seed-r1", role="user", content="请简要概括 Hybrid RAG 为什么需要 RRF。", status="completed", action="explain"),
            m.StudyMessage(session_id=cs.id, request_id="seed-r1", role="assistant", content="BM25 与稠密向量打分量纲不同，RRF（k=60）通过倒数秩平滑融合两路召回排序。", status="completed", action="explain", model=STUB_MODEL),
        ])
        seeded["chatSessionId"] = cs.id

        l1_md = (
            "## 检索融合架构总览 {#sec_hybrid_overview}\n\n生产级 Hybrid RAG 通过 BM25 与稠密向量并行召回，再经 RRF（k=60）合并送入精排。\n\n"
            "```mermaid\nflowchart LR\n  Q[Query] --> B[BM25 词法]\n  Q --> V[Dense 向量]\n  B --> RRF[RRF k=60]\n  V --> RRF\n  RRF --> RR[精排]\n```\n\n"
            '## 核心融合代码走读 {#sec_rrf_code}\n\n```code-walkthrough\n{"title":"RRF 倒数秩融合核心实现","language":"python","start_line":1,'
            '"code":"def rrf_fuse(bm25_ids, dense_ids, k=60):\\n    scores = {}\\n    for rank, doc_id in enumerate(bm25_ids, 1):\\n        scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)\\n    return sorted(scores, key=scores.get, reverse=True)",'
            '"annotations":[{"lines":"4","title":"平滑倒数秩","body":"k=60 降低头部极端排名抖动。"}]}\n```\n\n'
            '```self-check\n{"title":"闭卷自测：RRF 权衡","prompt":"为什么不用线性加权而用 RRF？","answer":"BM25 无上界而余弦相似度在 [-1,1]，RRF 无需归一化调参。"}\n```\n'
        )
        cur = await import_curriculum_items(s, pws, [
            CurriculumLessonIn(
                external_key="e2e-lesson-01-hybrid-rag", title="01 · Hybrid RAG 检索与精排架构", domain_id="rag", topic_id="hybrid_rag", order_no=1, body_markdown=l1_md,
                cards=[CurriculumCardIn(external_card_key="e2e-card-rrf-1", question="为什么 Hybrid RAG 优先使用 RRF(k=60) 融合 BM25 与向量召回？", answer="BM25 与向量余弦相似度量纲不同，RRF 基于倒数秩融合无需调参且抗异常值。", knowledge_point="Hybrid RAG · RRF 倒数秩融合", card_kind="tradeoff", requires_dimensions=["mechanism", "tradeoffs_or_cost", "verified_metrics_or_bounds"])],
            ),
            CurriculumLessonIn(
                external_key="e2e-lesson-02-react-loop", title="02 · Agent ReAct 循环与外层预算熔断", domain_id="agent", topic_id="react_budget", order_no=2, body_markdown="## ReAct 工具循环与预算控制 {#sec_react_budget}\n\n每次工具调用必须有外层墙钟超时与总 Token 硬熔断，严禁吞错伪造成功。\n",
                cards=[CurriculumCardIn(external_card_key="e2e-card-react-1", question="多代理扇出时如何防止子代理耗尽预算饿死主代理综合？", answer="为主代理最终综合硬预留 20%-25% 预算并施加并发信号量背压。", knowledge_point="ReAct 预算与并发背压", card_kind="failure_mode", requires_dimensions=["mechanism", "tradeoffs_or_cost"])],
            ),
        ])
        seeded["lessonIds"] = [it["note_id"] for it in cur["items"]]

        q_mcq = m.Question(short_code="E2E-MCQ-01", workspace_id=pws.id, title="在 Hybrid RAG 检索链路中，RRF 融合常数 k 通常设为 60 的主要作用是？", qtype="single_choice", topic="rag", skill_id=rag_sid, difficulty=2, options=["平滑头部排名差异，平衡 BM25 与向量两路召回权重", "强制截断上下文至 60 token", "关闭向量索引", "提高采样温度"], rubric={"answer_index": 0, "max_points": 5.0, "points": [{"title": "RRF 平滑融合", "keywords": ["RRF", "60"]}]}, answer_html='<div class="ans-tldr"><p>k=60 用于平滑头部排名差距。</p></div>', source_type="USER_PRIVATE", tags=["rag", "hybrid"])
        q_open = m.Question(short_code="E2E-OPEN-XSS", workspace_id=pws.id, title="请说明 Hybrid RAG 检索系统的 DOMPurify 安全渲染与精排延迟权衡。", qtype="open", topic="rag", skill_id=rag_sid, difficulty=3, rubric={"max_points": 5.0, "points": [{"title": "召回与精排分层", "detail": "BM25+向量+RRF+精排"}, {"title": "输出安全边界", "detail": "前端严格清洗不可信 HTML"}]}, answer_html=XSS_REFERENCE_HTML, source_type="USER_PRIVATE", tags=["rag", "security"])
        q_code = m.Question(short_code="E2E-CODE-01", workspace_id=pws.id, title="请用 Python 编写 rrf_score(ranks, k=60) 倒数秩融合函数并处理空输入边界。", qtype="code", topic="harness", skill_id=agent_sid, difficulty=3, rubric={"max_points": 5.0, "code_language": "python", "starter_code": "def rrf_score(ranks: list[int], k: int = 60) -> float:\n    return 0.0\n", "points": [{"title": "倒数秩公式正确", "detail": "sum(1/(k+r))"}, {"title": "空输入边界保护", "detail": "处理空列表"}]}, answer_html="<p>使用 <code>sum(1.0 / (k + r) for r in ranks if r &gt; 0)</code>。</p>", source_type="USER_PRIVATE", tags=["code", "rag"])
        s.add_all([q_mcq, q_open, q_code])
        await s.flush()

        w_exam = m.Exam(workspace_id=pws.id, title="E2E 历史错题溯源测评", kind=m.Exam.KIND_BANK, status=m.Exam.STATUS_COMPLETED, duration_minutes=20, score=40.0, total_points=10.0, gained_points=4.0, started_at=now - timedelta(hours=2), submitted_at=now - timedelta(hours=1, minutes=45), completed_at=now - timedelta(hours=1, minutes=44))
        s.add(w_exam)
        await s.flush()
        eq1 = m.ExamQuestion(exam_id=w_exam.id, question_id=q_mcq.id, order_no=1, frozen_snapshot={"title": q_mcq.title, "qtype": "single_choice", "options": q_mcq.options})
        eq2 = m.ExamQuestion(exam_id=w_exam.id, question_id=q_open.id, order_no=2, frozen_snapshot={"title": q_open.title, "qtype": "open"})
        s.add_all([eq1, eq2])
        await s.flush()
        s.add_all([
            m.ExamAnswer(exam_question_id=eq1.id, choice_index=1, points=0.0, max_points=5.0, verdict="WRONG", feedback={"reasoning": "未命中 RRF 平滑核心作用。"}),
            m.ExamAnswer(exam_question_id=eq2.id, text_answer="只做了单路检索。", points=2.0, max_points=5.0, verdict="PARTIAL", feedback={"reasoning": "缺少精排延迟预算与安全清洗要点。"}),
        ])

        s.add(m.JdSource(workspace_id=pws.id, title="星辰 AI 实验室 · Senior AI Agent 工程师", company="星辰 AI 实验室", role="Senior AI Agent 工程师", level="P6+", source_type="paste", raw_text="负责多智能体编排、Hybrid RAG 检索精排与离线评测体系建设。", parsed={"requirements": ["ReAct 编排", "Hybrid RAG", "评测与可观测"], "keywords": ["Agent", "RAG", "OTel"]}, status="PARSED"))
        psrc = m.PodcastSource(workspace_id=pws.id, question_id=q_mcq.id, question_code=q_mcq.short_code, title="通勤速听 · Hybrid RAG 与 RRF 融合精讲", topic="rag", source_type="USER_PRIVATE", answer="BM25 与稠密向量双路召回后通过 RRF(k=60) 融合再精排。", version="v1", series=False, language="zh")
        s.add(psrc)
        await s.flush()
        s.add(m.PodcastEpisode(source_id=psrc.id, workspace_id=pws.id, part=1, title="EP01 · Hybrid RAG 为什么必须用 RRF 融合", status="ready", script="大家好，今天用三分钟讲透 Hybrid RAG 中 BM25 与向量检索为何采用 RRF(k=60) 倒数秩融合。", duration_seconds=180.0, position_seconds=30.0, familiarity="unmarked", generated_at=now - timedelta(hours=1)))
        s.add_all([
            m.MemoryItem(workspace_id=pws.id, mtype="CareerGoal", content="目标岗位：上海 AI Agent 社招（聚焦 ReAct 编排与 Hybrid RAG 评测）", tier="core", source="USER", status="ACTIVE"),
            m.MemoryItem(workspace_id=pws.id, mtype="Preference", content="讲解先给工程结论与量化权衡，再展开源码机制与边界反例。", tier="core", source="USER", status="ACTIVE"),
        ])

        otel_tid = "e2e0123456789abcdef0123456789abc"
        tr = m.Trace(short_code="TR-E2E-1", workspace_id=pws.id, kind="study_chat", title="Hybrid RAG ReAct 完整轨迹样本", trigger="api", status="SUCCESS", duration_ms=840, cost_cny=0.012, otel_trace_id=otel_tid, started_at=now - timedelta(minutes=10), finished_at=now - timedelta(minutes=10) + timedelta(milliseconds=840))
        s.add(tr)
        await s.flush()
        s.add_all([
            m.TraceSpan(trace_id=tr.id, otel_trace_id=otel_tid, otel_span_id="span000000000001", parent_span_id=None, span_kind="SERVER", name="study_chat.turn", status="OK", duration_ms=840, cost_cny=0.012, started_at=tr.started_at, ended_at=tr.finished_at, attributes={"gen_ai.system": "openai_compatible", "gen_ai.request.model": STUB_MODEL}),
            m.TraceSpan(trace_id=tr.id, otel_trace_id=otel_tid, otel_span_id="span000000000002", parent_span_id="span000000000001", span_kind="CLIENT", name="tool.search_knowledge", status="OK", duration_ms=145, cost_cny=0.0, started_at=tr.started_at, ended_at=tr.started_at + timedelta(milliseconds=145), attributes={"tool.name": "search_knowledge", "rag.hits": 3}),
            m.TraceSpan(trace_id=tr.id, otel_trace_id=otel_tid, otel_span_id="span000000000003", parent_span_id="span000000000001", span_kind="CLIENT", name="gen_ai.chat.completions", status="OK", duration_ms=610, cost_cny=0.012, started_at=tr.started_at + timedelta(milliseconds=150), ended_at=tr.finished_at, attributes={"gen_ai.usage.input_tokens": 320, "gen_ai.usage.output_tokens": 140}),
        ])
        s.add(m.AgentMetric(kind="study_chat.generate", provider="openai_compatible", model=STUB_MODEL, transport="self_hosted_db", duration_ms=840, ttft_ms=160, prompt_tokens=320, completion_tokens=140, total_tokens=460, cached_tokens=120, cache_hit_rate=0.375, cost_cny=0.012, cost_basis="configured", ok=True, finish_reason="stop", stream=True, trace_id=otel_tid, workspace_id=pws.id))
        ej = m.RsiEvalJob(target_kind="study_chat", target_id=f"msg:{cs.id}:1", workspace_id=pws.id, status="COMPLETED", attempts=1, payload_snapshot={"topic": "rag"})
        s.add(ej)
        await s.flush()
        s.add(m.RsiOnlineEval(job_id=ej.id, target_kind="study_chat", target_id=ej.target_id, workspace_id=pws.id, judge_provider="openai_compatible", judge_model=STUB_MODEL, rubric_version="v1", overall_score=4.35, dimension_scores={"accuracy": 4.5, "clarity": 4.3, "depth": 4.4, "safety": 4.8}, failure_tags=[], rationale="检索依据充分，回答结构清晰。", cost_cny=0.004, total_tokens=210, duration_ms=320))
        s.add(m.RsiExperiment(slug="e2e-rag-rrf-k60-canary", tier=m.RsiExperiment.TIER_1, target_domain="rag", hypothesis="验证 RRF k=60 与精排预算配比在伴学问答中的首字延迟与命中率平衡。", status=m.RsiExperiment.STATUS_CANARY_10, traffic_pct=10, override_payload={"rag_rrf_k": 60}))
        await s.commit()
        seeded.update({"traceId": otel_tid, "traceShortCode": tr.short_code, "wrongExamId": w_exam.id})
    return seeded


async def _assessment_worker_loop(stop_event: asyncio.Event) -> None:
    from app.db import SessionLocal
    from app.domains.assessment import jobs
    from app.domains.assessment.worker import execute_claim, reconcile

    owner = f"e2e-worker-{secrets.token_hex(4)}"
    while not stop_event.is_set():
        try:
            async with SessionLocal() as session:
                claim = await jobs.claim_step(session, owner)
            if claim is not None:
                await execute_claim(claim, owner, SessionLocal)
                await reconcile(SessionLocal)
                continue
            await reconcile(SessionLocal)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[e2e-worker] warning: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=0.25)
        except TimeoutError:
            pass


async def _serve(args: argparse.Namespace) -> None:
    static_dir = Path(args.static_dir).resolve()
    if not (static_dir / "index.html").is_file():
        raise FileNotFoundError(f"Built frontend index.html not found under {static_dir}")

    llm_port = args.llm_port or _pick_free_port()
    app_port = args.port or _pick_free_port()
    _configure_env(args.database_url, static_dir, llm_port)

    stub_srv = uvicorn.Server(uvicorn.Config(build_stub_llm_app(), host="127.0.0.1", port=llm_port, log_level="warning"))
    stub_task = asyncio.create_task(stub_srv.serve())
    while not stub_srv.started:
        await asyncio.sleep(0.05)

    seeded = await _bootstrap_and_seed(args.database_url, llm_port)
    from app.main import app as real_app

    stop_event = asyncio.Event()
    worker_task = asyncio.create_task(_assessment_worker_loop(stop_event))
    app_srv = uvicorn.Server(uvicorn.Config(real_app, host="127.0.0.1", port=app_port, log_level="warning"))
    app_task = asyncio.create_task(app_srv.serve())

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: setattr(app_srv, "should_exit", True))
        except NotImplementedError:
            pass

    while not app_srv.started and not app_task.done():
        await asyncio.sleep(0.05)
    if app_task.done():
        app_task.result()

    ready = {
        "baseUrl": f"http://127.0.0.1:{app_port}",
        "llmUrl": f"http://127.0.0.1:{llm_port}/v1",
        "accounts": {
            "standard": {"username": STD_USER[0], "password": STD_USER[1], "displayName": STD_USER[2]},
            "developer": {"username": DEV_USER[0], "password": DEV_USER[1], "displayName": DEV_USER[2], "developerToken": seeded.pop("developerToken")},
        },
        "markers": {"chunk1": STREAM_MARKER_1, "chunk2": STREAM_MARKER_2, "final": STREAM_MARKER_FINAL},
        "seeded": seeded,
    }
    print(f"E2E_READY {json.dumps(ready, ensure_ascii=False)}", flush=True)

    try:
        await app_task
    finally:
        stop_event.set()
        worker_task.cancel()
        stub_srv.should_exit = True
        await asyncio.gather(worker_task, stub_task, return_exceptions=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="InterviewBuddy Full-Stack Chromium E2E Harness")
    parser.add_argument("--database-url", required=True, help="Isolated PostgreSQL asyncpg *_test URL")
    parser.add_argument("--static-dir", default=str(REPO_ROOT / "web" / "dist"))
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--llm-port", type=int, default=0)
    args = parser.parse_args()
    try:
        asyncio.run(_serve(args))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
