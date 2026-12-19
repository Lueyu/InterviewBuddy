"""Full-stack Chromium E2E test server harness.

Boots the real FastAPI app (serving built `web/dist` + real `/api/v1/*` routes +
real H5 CSP headers) against an isolated loopback PostgreSQL 18 `*_test`
database, runs real `create_all` + `migrate.apply_migrations`, seeds
deterministic `standard` and `developer/owner` workspaces, runs the real
in-process assessment scoring worker, and hosts `e2e_llm_stub` on `127.0.0.1`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import signal
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import uvicorn
from cryptography.fernet import Fernet

SERVER_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SERVER_ROOT.parent
for _p in (str(SERVER_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from e2e_llm_stub import (  # noqa: E402
    CONSULTING_MARKER_1,
    CONSULTING_MARKER_2,
    CONSULTING_MARKER_FINAL,
    HITL_NOTE_TITLE,
    HITL_TASK_TITLE,
    STREAM_MARKER_1,
    STREAM_MARKER_2,
    STREAM_MARKER_FINAL,
    STUB_API_KEY,
    STUB_MODEL,
    XSS_REFERENCE_HTML,
    build_stub_llm_app,
)

STD_USER = ("e2e_standard", "StandardPass123!", "E2E 普通学员")
DEV_USER = ("e2e_owner", "OwnerPass123!", "E2E 开发者管理员")
MC_USER = ("e2e_consulting", "ConsultingPass123!", "E2E 管理咨询学员")
_ALLOWED_SCHEMES = frozenset({"postgresql", "postgresql+asyncpg"})
_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _validate_e2e_database_url(db_url: str) -> str:
    parsed = urlparse(db_url)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        raise RuntimeError(f"Refusing E2E boot on unsupported DB scheme: {parsed.scheme!r}")
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_HOSTS:
        raise RuntimeError(f"Refusing E2E boot on non-loopback DB host: {host!r}")
    db_name = parsed.path.lstrip("/")
    if "/" in db_name or len(db_name) <= 5 or not db_name.endswith("_test"):
        raise RuntimeError(f"Refusing E2E boot on invalid/non-_test database name: {db_name!r}")
    return db_url


def _configure_env(db_url: str, static_dir: Path, llm_port: int) -> None:
    _validate_e2e_database_url(db_url)
    os.environ.update({
        "DATABASE_URL": db_url,
        "STATIC_DIR": str(static_dir),
        "DEPLOYMENT_PROFILE": "self_hosted",
        "APP_SECURITY_PROFILE": "oss_local",
        "API_TOKEN": secrets.token_urlsafe(36),
        "AUTH_SESSION_SECRET": secrets.token_urlsafe(36),
        "INTERVIEWBUDDY_SECRETS_KEY": Fernet.generate_key().decode(),
        "MODEL_LOCAL_ORIGINS": json.dumps([f"http://127.0.0.1:{llm_port}"]),
        "LLM_PROVIDER": "openai_compatible",
        "LLM_BASE_URL": f"http://127.0.0.1:{llm_port}/v1",
        "LLM_API_KEY": STUB_API_KEY,
        "LLM_MODEL": STUB_MODEL,
        "RAG_DISABLE_LOCAL_ONNX": "1",
        "LOG_FILE": "",
        "RSI_ONLINE_JUDGE_ENABLED": "false",
        "API_RATE_LIMITS": json.dumps({
            "read": {"burst": 2000, "per_minute": 10000, "daily": 100000},
            "write": {"burst": 600, "per_minute": 3000, "daily": 50000},
            "llm": {"burst": 120, "per_minute": 1000, "daily": 10000},
        }),
    })


def _done_onboarding(focus_domains: list[str] | None = None) -> dict[str, Any]:
    ts = "2026-01-01T00:00:00Z"
    return {
        "onboarding": {
            "version": 3, "wizard_completed_at": ts, "wizard_skipped_at": None, "pack_locked_at": ts,
            "tour_completed_at": ts, "tour_skipped_at": None, "checklist_dismissed": True,
            "focus_domains": focus_domains or ["rag", "agent"], "force_wizard": False,
        }
    }


async def _bootstrap_and_seed(db_url: str, llm_port: int) -> dict[str, Any]:
    from sqlalchemy import select

    import migrate
    from app import models as m
    from app.ai.llm.model_registry import save_llm_registry
    from app.db import SessionLocal, engine
    from app.domains.study.curriculum.importer import CurriculumCardIn, CurriculumLessonIn, import_curriculum_items
    from app.entrypoints.seed import seed as run_base_seed
    from app.platform.auth.developer_tokens import issue_developer_token
    from app.platform.auth.local_credentials import enroll
    from app.platform.auth.security import generate_recovery_code, hash_password, recovery_code_digest
    from app.platform.runtime.recovery_control import provision_known_installation

    # Mirror production container boot: bootstrap create_all -> versioned migrate.apply_migrations
    async with engine.begin() as sa_conn:
        await sa_conn.run_sync(m.Base.metadata.create_all)
    asyncpg_dsn = db_url.replace("postgresql+asyncpg://", "postgresql://", 1).split("?")[0]
    await migrate.apply_migrations(asyncpg_dsn)

    async with SessionLocal.begin() as session:
        await provision_known_installation(session)
    await run_base_seed()

    reg = {
        "version": 2,
        "default_model_id": f"e2e-local::{STUB_MODEL}",
        "fast_model_id": f"e2e-local::{STUB_MODEL}",
        "providers": [{
            "id": "e2e-local", "provider": "openai_compatible", "name": "E2E Local Stub",
            "base_url": f"http://127.0.0.1:{llm_port}/v1", "api_key": STUB_API_KEY,
            "models": [{
                "id": f"e2e-local::{STUB_MODEL}", "model": STUB_MODEL,
                "label": "E2E Chat Model", "enabled": True, "capabilities": {"reasoning": True},
            }],
        }],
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
        dev_a = m.AuthAccount(
            username=DEV_USER[0], display_name=DEV_USER[2], user_id=dev_u.id, workspace_id=pws.id,
            is_owner=True, account_tier="developer",
            password_hash=await hash_password(DEV_USER[1]),
            recovery_hash=recovery_code_digest(generate_recovery_code()),
        )
        s.add(dev_a)
        await s.flush()
        pws.owner_account_id = dev_a.id
        _, raw_dev_token = await issue_developer_token(
            s, note="e2e-owner", issued_by_account_id=dev_a.id, for_username=DEV_USER[0],
        )
        seeded["developerToken"] = raw_dev_token

        sws = m.Workspace(
            slug="u-e2e-standard", name="E2E 普通学员工作区", target_role="AI Agent 应用开发工程师",
            target_level="P6", industry_key="tech_ai", pack_id="ai-engineering",
            is_demo=False, preferences=_done_onboarding(),
        )
        s.add(sws)
        await s.flush()
        std_u = m.User(email="e2e-standard@accounts.local.invalid", display_name=STD_USER[2])
        s.add(std_u)
        await s.flush()
        s.add(m.WorkspaceMember(workspace_id=sws.id, user_id=std_u.id, role="owner"))
        std_a = m.AuthAccount(
            username=STD_USER[0], display_name=STD_USER[2], user_id=std_u.id, workspace_id=sws.id,
            is_owner=False, account_tier="standard",
            password_hash=await hash_password(STD_USER[1]),
            recovery_hash=recovery_code_digest(generate_recovery_code()),
        )
        s.add(std_a)
        await s.flush()
        sws.owner_account_id = std_a.id
        await save_llm_registry(reg, workspace_id=sws.id, session=s)

        mc_ws = m.Workspace(
            slug="u-e2e-consulting", name="E2E 管理咨询工作区", target_role="管理咨询顾问",
            target_level="senior_3_5", industry_key="management_consulting", pack_id="management-consulting",
            is_demo=False, preferences=_done_onboarding(["MECE 商业案例拆解", "市场规模测算 (Sizing)"]),
        )
        s.add(mc_ws)
        await s.flush()
        mc_u = m.User(email="e2e-consulting@accounts.local.invalid", display_name=MC_USER[2])
        s.add(mc_u)
        await s.flush()
        s.add(m.WorkspaceMember(workspace_id=mc_ws.id, user_id=mc_u.id, role="owner"))
        mc_a = m.AuthAccount(
            username=MC_USER[0], display_name=MC_USER[2], user_id=mc_u.id, workspace_id=mc_ws.id,
            is_owner=False, account_tier="standard",
            password_hash=await hash_password(MC_USER[1]),
            recovery_hash=recovery_code_digest(generate_recovery_code()),
        )
        s.add(mc_a)
        await s.flush()
        mc_ws.owner_account_id = mc_a.id
        await save_llm_registry(reg, workspace_id=mc_ws.id, session=s)

        q_mc = m.Question(
            short_code="E2E-MC-CASE-01", workspace_id=mc_ws.id,
            title="某现制茶饮华东区单店净利下滑 22%，请给出 MECE 盈利树拆解与止血措施。",
            qtype="case_proposal", topic="profitability", difficulty=3,
            rubric={"max_points": 5.0, "points": [{"title": "MECE 盈利树拆解", "detail": "收入与成本互斥穷举"}, {"title": "90 天落地止血", "detail": "含可量化验收指标"}]},
            answer_html="<p>先拆收入（杯量×实收单价）与成本（原料/佣金/租金），再定位外卖补贴漏损。</p>",
            source_type="USER_PRIVATE", tags=["case_proposal", "profitability"],
        )
        s.add(q_mc)
        await s.flush()
        mc_wexam = m.Exam(
            workspace_id=mc_ws.id, title="E2E 咨询历史错题复盘", kind=m.Exam.KIND_BANK, status=m.Exam.STATUS_COMPLETED,
            duration_minutes=20, score=50.0, total_points=5.0, gained_points=2.5,
            started_at=now - timedelta(hours=2), submitted_at=now - timedelta(hours=1, minutes=40), completed_at=now - timedelta(hours=1, minutes=39),
        )
        s.add(mc_wexam)
        await s.flush()
        mc_eq = m.ExamQuestion(exam_id=mc_wexam.id, question_id=q_mc.id, order_no=1, frozen_snapshot={"title": q_mc.title, "qtype": "case_proposal"})
        s.add(mc_eq)
        await s.flush()
        s.add(m.ExamAnswer(exam_question_id=mc_eq.id, text_answer="需要压缩成本并优化定价。", points=2.5, max_points=5.0, verdict="PARTIAL", feedback={"reasoning": "缺少 MECE 收入成本拆分与量化口径。"}))
        mc_psrc = m.PodcastSource(
            workspace_id=mc_ws.id, question_id=q_mc.id, question_code=q_mc.short_code,
            title="通勤速听 · 零售盈利下滑 MECE 拆解精讲", topic="profitability", source_type="USER_PRIVATE",
            answer="按客流、转化、客单价与固定变动成本拆解单店盈利下滑。", version="v1", series=False, language="zh",
        )
        s.add(mc_psrc)
        await s.flush()
        s.add(m.PodcastEpisode(
            source_id=mc_psrc.id, workspace_id=mc_ws.id, part=1, title="EP01 · 零售盈利下滑 MECE 拆解精讲",
            status="ready", script="大家好，今天用三分钟讲透连锁零售单店盈利下滑的 MECE 拆解路径。",
            duration_seconds=180.0, position_seconds=20.0, familiarity="unmarked", generated_at=now - timedelta(hours=1),
        ))
        s.add(m.MemoryItem(
            workspace_id=mc_ws.id, mtype="CareerGoal",
            content="目标岗位：MBB 管理咨询顾问（聚焦 MECE 盈利拆解与 PEI 领导力）",
            tier="core", source="USER", status="ACTIVE",
        ))
        seeded["consultingWrongExamId"] = mc_wexam.id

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
                external_key="e2e-lesson-01-hybrid-rag", title="01 · Hybrid RAG 检索与精排架构",
                domain_id="rag", topic_id="hybrid_rag", order_no=1, body_markdown=l1_md,
                cards=[CurriculumCardIn(
                    external_card_key="e2e-card-rrf-1",
                    question="为什么 Hybrid RAG 优先使用 RRF(k=60) 融合 BM25 与向量召回？",
                    answer="BM25 与向量余弦相似度量纲不同，RRF 基于倒数秩融合无需调参且抗异常值。",
                    knowledge_point="Hybrid RAG · RRF 倒数秩融合", card_kind="tradeoff",
                    requires_dimensions=["mechanism", "tradeoffs_or_cost", "verified_metrics_or_bounds"],
                )],
            ),
            CurriculumLessonIn(
                external_key="e2e-lesson-02-react-loop", title="02 · Agent ReAct 循环与外层预算熔断",
                domain_id="agent", topic_id="react_budget", order_no=2,
                body_markdown="## ReAct 工具循环与预算控制 {#sec_react_budget}\n\n每次工具调用必须有外层墙钟超时与总 Token 硬熔断，严禁吞错伪造成功。\n",
                cards=[CurriculumCardIn(
                    external_card_key="e2e-card-react-1",
                    question="多代理扇出时如何防止子代理耗尽预算饿死主代理综合？",
                    answer="为主代理最终综合硬预留 20%-25% 预算并施加并发信号量背压。",
                    knowledge_point="ReAct 预算与并发背压", card_kind="failure_mode",
                    requires_dimensions=["mechanism", "tradeoffs_or_cost"],
                )],
            ),
        ])
        seeded["lessonIds"] = [it["note_id"] for it in cur["items"]]

        q_mcq = m.Question(
            short_code="E2E-MCQ-01", workspace_id=pws.id,
            title="在 Hybrid RAG 检索链路中，RRF 融合常数 k 通常设为 60 的主要作用是？",
            qtype="single_choice", topic="rag", skill_id=rag_sid, difficulty=2,
            options=["平滑头部排名差异，平衡 BM25 与向量两路召回权重", "强制截断上下文至 60 token", "关闭向量索引", "提高采样温度"],
            rubric={"answer_index": 0, "max_points": 5.0, "points": [{"title": "RRF 平滑融合", "keywords": ["RRF", "60"]}]},
            answer_html='<div class="ans-tldr"><p>k=60 用于平滑头部排名差距。</p></div>',
            source_type="USER_PRIVATE", tags=["rag", "hybrid"],
        )
        q_open = m.Question(
            short_code="E2E-OPEN-XSS", workspace_id=pws.id,
            title="请说明 Hybrid RAG 检索系统的 DOMPurify 安全渲染与精排延迟权衡。",
            qtype="open", topic="rag", skill_id=rag_sid, difficulty=3,
            rubric={"max_points": 5.0, "points": [{"title": "召回与精排分层", "detail": "BM25+向量+RRF+精排"}, {"title": "输出安全边界", "detail": "前端严格清洗不可信 HTML"}]},
            answer_html=XSS_REFERENCE_HTML, source_type="USER_PRIVATE", tags=["rag", "security"],
        )
        q_code = m.Question(
            short_code="E2E-CODE-01", workspace_id=pws.id,
            title="请用 Python 编写 rrf_score(ranks, k=60) 倒数秩融合函数并处理空输入边界。",
            qtype="code", topic="harness", skill_id=agent_sid, difficulty=3,
            rubric={"max_points": 5.0, "code_language": "python", "starter_code": "def rrf_score(ranks: list[int], k: int = 60) -> float:\n    return 0.0\n", "points": [{"title": "倒数秩公式正确", "detail": "sum(1/(k+r))"}, {"title": "空输入边界保护", "detail": "处理空列表"}]},
            answer_html="<p>使用 <code>sum(1.0 / (k + r) for r in ranks if r &gt; 0)</code>。</p>",
            source_type="USER_PRIVATE", tags=["code", "rag"],
        )
        s.add_all([q_mcq, q_open, q_code])
        await s.flush()

        w_exam = m.Exam(
            workspace_id=pws.id, title="E2E 历史错题溯源测评", kind=m.Exam.KIND_BANK, status=m.Exam.STATUS_COMPLETED,
            duration_minutes=20, score=40.0, total_points=10.0, gained_points=4.0,
            started_at=now - timedelta(hours=2), submitted_at=now - timedelta(hours=1, minutes=45), completed_at=now - timedelta(hours=1, minutes=44),
        )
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

        s.add(m.JdSource(
            workspace_id=pws.id, title="星辰 AI 实验室 · Senior AI Agent 工程师", company="星辰 AI 实验室",
            role="Senior AI Agent 工程师", level="P6+", source_type="paste",
            raw_text="负责多智能体编排、Hybrid RAG 检索精排与离线评测体系建设。",
            parsed={"requirements": ["ReAct 编排", "Hybrid RAG", "评测与可观测"], "keywords": ["Agent", "RAG", "OTel"]},
            status="PARSED",
        ))
        psrc = m.PodcastSource(
            workspace_id=pws.id, question_id=q_mcq.id, question_code=q_mcq.short_code,
            title="通勤速听 · Hybrid RAG 与 RRF 融合精讲", topic="rag", source_type="USER_PRIVATE",
            answer="BM25 与稠密向量双路召回后通过 RRF(k=60) 融合再精排。", version="v1", series=False, language="zh",
        )
        s.add(psrc)
        await s.flush()
        s.add(m.PodcastEpisode(
            source_id=psrc.id, workspace_id=pws.id, part=1, title="EP01 · Hybrid RAG 为什么必须用 RRF 融合",
            status="ready", script="大家好，今天用三分钟讲透 Hybrid RAG 中 BM25 与向量检索为何采用 RRF(k=60) 倒数秩融合。",
            duration_seconds=180.0, position_seconds=30.0, familiarity="unmarked", generated_at=now - timedelta(hours=1),
        ))
        s.add_all([
            m.MemoryItem(workspace_id=pws.id, mtype="CareerGoal", content="目标岗位：上海 AI Agent 社招（聚焦 ReAct 编排与 Hybrid RAG 评测）", tier="core", source="USER", status="ACTIVE"),
            m.MemoryItem(workspace_id=pws.id, mtype="Preference", content="讲解先给工程结论与量化权衡，再展开源码机制与边界反例。", tier="core", source="USER", status="ACTIVE"),
        ])

        otel_tid = "e2e0123456789abcdef0123456789abc"
        tr = m.Trace(
            short_code="TR-E2E-1", workspace_id=pws.id, kind="study_chat", title="Hybrid RAG ReAct 完整轨迹样本",
            trigger="api", status="SUCCESS", duration_ms=840, cost_cny=0.012, otel_trace_id=otel_tid,
            started_at=now - timedelta(minutes=10), finished_at=now - timedelta(minutes=10) + timedelta(milliseconds=840),
        )
        s.add(tr)
        await s.flush()
        s.add_all([
            m.TraceSpan(trace_id=tr.id, otel_trace_id=otel_tid, otel_span_id="span000000000001", parent_span_id=None, span_kind="SERVER", name="study_chat.turn", status="OK", duration_ms=840, cost_cny=0.012, started_at=tr.started_at, ended_at=tr.finished_at, attributes={"gen_ai.system": "openai_compatible", "gen_ai.request.model": STUB_MODEL}),
            m.TraceSpan(trace_id=tr.id, otel_trace_id=otel_tid, otel_span_id="span000000000002", parent_span_id="span000000000001", span_kind="CLIENT", name="tool.search_knowledge", status="OK", duration_ms=145, cost_cny=0.0, started_at=tr.started_at, ended_at=tr.started_at + timedelta(milliseconds=145), attributes={"tool.name": "search_knowledge", "rag.hits": 3}),
            m.TraceSpan(trace_id=tr.id, otel_trace_id=otel_tid, otel_span_id="span000000000003", parent_span_id="span000000000001", span_kind="CLIENT", name="gen_ai.chat.completions", status="OK", duration_ms=610, cost_cny=0.012, started_at=tr.started_at + timedelta(milliseconds=150), ended_at=tr.finished_at, attributes={"gen_ai.usage.input_tokens": 320, "gen_ai.usage.output_tokens": 140}),
        ])
        s.add(m.AgentMetric(
            kind="study_chat.generate", provider="openai_compatible", model=STUB_MODEL, transport="self_hosted_db",
            duration_ms=840, ttft_ms=160, prompt_tokens=320, completion_tokens=140, total_tokens=460,
            cached_tokens=120, cache_hit_rate=0.375, cost_cny=0.012, cost_basis="configured",
            ok=True, finish_reason="stop", stream=True, trace_id=otel_tid, workspace_id=pws.id,
        ))
        ej = m.RsiEvalJob(target_kind="study_chat", target_id=f"msg:{cs.id}:1", workspace_id=pws.id, status="COMPLETED", attempts=1, payload_snapshot={"topic": "rag"})
        s.add(ej)
        await s.flush()
        s.add(m.RsiOnlineEval(
            job_id=ej.id, target_kind="study_chat", target_id=ej.target_id, workspace_id=pws.id,
            judge_provider="openai_compatible", judge_model=STUB_MODEL, rubric_version="v1", overall_score=4.35,
            dimension_scores={"accuracy": 4.5, "clarity": 4.3, "depth": 4.4, "safety": 4.8},
            failure_tags=[], rationale="检索依据充分，回答结构清晰。", cost_cny=0.004, total_tokens=210, duration_ms=320,
        ))
        s.add(m.RsiExperiment(
            slug="e2e-rag-rrf-k60-canary", tier=m.RsiExperiment.TIER_1, target_domain="rag",
            hypothesis="验证 RRF k=60 与精排预算配比在伴学问答中的首字延迟与命中率平衡。",
            status=m.RsiExperiment.STATUS_CANARY_10, traffic_pct=10, override_payload={"rag_rrf_k": 60},
        ))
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
    while app_port == llm_port:
        app_port = _pick_free_port()
    _configure_env(args.database_url, static_dir, llm_port)

    stub_srv = uvicorn.Server(uvicorn.Config(build_stub_llm_app(), host="127.0.0.1", port=llm_port, log_level="warning"))
    stub_srv.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    stub_task = asyncio.create_task(stub_srv.serve())
    while not stub_srv.started and not stub_task.done():
        await asyncio.sleep(0.05)
    if stub_task.done():
        stub_task.result()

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
            "consulting": {"username": MC_USER[0], "password": MC_USER[1], "displayName": MC_USER[2]},
            "developer": {
                "username": DEV_USER[0], "password": DEV_USER[1],
                "displayName": DEV_USER[2], "developerToken": seeded.pop("developerToken"),
            },
        },
        "markers": {
            "chunk1": STREAM_MARKER_1, "chunk2": STREAM_MARKER_2, "final": STREAM_MARKER_FINAL,
            "consultingChunk1": CONSULTING_MARKER_1,
            "consultingChunk2": CONSULTING_MARKER_2,
            "consultingFinal": CONSULTING_MARKER_FINAL,
            "hitlNoteTitle": HITL_NOTE_TITLE, "hitlTaskTitle": HITL_TASK_TITLE,
        },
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
    parser.add_argument("--database-url", required=True, help="Isolated loopback PostgreSQL *_test URL")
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
