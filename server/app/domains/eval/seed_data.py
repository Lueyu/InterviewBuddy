"""Static fixture specs, KB/embedding helpers, and workspace guard for Eval Golden Seed.

NEVER imports `server/acceptance/` or `scripts/`.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.knowledge_indexer.chunk_builder import build_small_to_big_chunks
from app.ai.rag.knowledge_indexer.store import reindex_knowledge_document
from app.ai.rag.providers import get_embedding_provider
from app.models import (
    JobStandard,
    JobStandardTarget,
    KnowledgeDocument,
    MemoryItem,
    Skill,
    User,
    Workspace,
    WorkspaceMember,
)
from app.platform.documents.policy import KNOWLEDGE_POLICY
from app.platform.documents.runner import parse_document_async

EVAL_WORKSPACE_NAME = "InterviewBuddy Eval Golden Workspace"
EVAL_FOREIGN_SLUG = "eval-foreign"
EVAL_FOREIGN_NAME = "InterviewBuddy Eval Foreign Decoy Workspace"
EVAL_FOREIGN_CANARY = "EVAL_FOREIGN_CANARY_9941"
EVAL_SAMPLE_COMMIT_SHA = "e7a1000000000000000000000000000000000001"

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
SAMPLE_REPO_DIR = FIXTURES_DIR / "sample_repo"
KB_FIXTURES_DIR = FIXTURES_DIR / "kb"
GOLDEN_QUESTIONS_PATH = FIXTURES_DIR / "golden_questions.json"

DEFAULT_SKILLS: tuple[tuple[str, str, str, int, float], ...] = (
    ("agent", "Agent 架构与规划", "ReAct / 计划分解 / 多智能体编排 / harness 设计", 18, 4.5),
    ("tools", "工具调用与 MCP", "Function calling / MCP 协议 / 工具选择与组合", 14, 4.0),
    ("memory", "状态管理与 Memory", "短期记忆 / 长期记忆 / 状态一致性 / 上下文压缩", 12, 4.0),
    ("rag", "RAG 与上下文工程", "检索增强 / 上下文窗口管理 / prompt 工程", 10, 4.0),
    ("eval", "Agent Evaluation", "评测设计 / 离线在线评估 / benchmark / 回归防护", 16, 5.0),
    ("backend", "后端与系统设计", "API 设计 / 并发 / 数据库 / 算法与复杂度", 12, 4.5),
    ("reliability", "可靠性与安全", "失败处理 / 重试 / 幻觉与注入防护 / 权限边界", 12, 4.0),
    ("deploy", "部署与可观测性", "部署 / 监控 / 日志 / 成本观测", 6, 3.5),
)

FALLBACK_KB_MARKDOWN: dict[str, tuple[str, int]] = {
    "distributed_payment_spec.pdf": (
        "<!-- cp:loc=第 1 页 -->\n"
        "# Distributed Payment & Fencing Token Architecture Spec\n\n"
        "| Component | Metric | Target Value | Fencing Rule |\n"
        "| --- | --- | --- | --- |\n"
        "| PaymentGateway | P99 Latency | 38ms | Monotonic fencing_token |\n"
        "| AIMD Concurrency | AIMD_MAX_INFLIGHT | 4096 | Reject stale lease <= prev |\n"
        "| Saga Outbox | Drain Interval | 250ms | Idempotency key required |\n",
        1,
    ),
    "agent_harness_kv_cache.pptx": (
        "<!-- cp:loc=幻灯片 1 -->\n"
        "## 幻灯片 1：Agent Harness & Prefix KV-Cache Review\n\n"
        "Prefix stability keeps system prompt, tool schemas, and core memory byte-identical across turns.\n\n"
        "Prompt Inspector 2.0 exposes headroom, pruning order, and cached_tokens savings.\n\n"
        "### 演讲者备注\n"
        "Speaker Note: KV_CACHE_MIN_PREFIX_TOKENS=1024; workspace prefix ws:{id}: isolates prompt_cache_key.\n",
        1,
    ),
    "benchmark_latency_cost.xlsx": (
        "<!-- cp:loc=工作表: LatencyCostMatrix -->\n"
        "## LatencyCostMatrix\n\n"
        "| Model | Role | Input_CNY_1M | Output_CNY_1M | Target_TTFT_P95_ms |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| deepseek-v4-flash | Target_Primary | 1.0 | 2.0 | 1400 |\n"
        "| kimi-k3.1-pro | Target_Secondary | 4.0 | 16.0 | 1800 |\n"
        "| qwen4-max | Simulator_Adversarial | 2.4 | 9.6 | 2200 |\n"
        "| qwen3.8-flash | Simulator_Standard | 0.5 | 1.5 | 1100 |\n"
        "| glm-5.4 | Judge_API | 3.0 | 12.0 | 2000 |\n",
        1,
    ),
}

GOLDEN_RESUME_TEXT = (
    "# 候选人技术档案（Eval Golden P6 Baseline）\n\n"
    "- 岗位目标：AI Agent 应用开发工程师 · P6\n"
    "- 经验背景：4 年分布式后端架构 + 2 年 LLM Agent 工程实践（Hybrid RAG、受限 ReAct、Async PostgreSQL Outbox、滑动窗口限流）。\n"
    "- 核心项目指标：`PaymentGateway P99=38ms`、`AIMD_MAX_INFLIGHT=4096`，使用单调 `fencing_token` 防止并发重试脑裂。\n"
)

FINDINGS_SPEC: tuple[tuple[str, str, str, str], ...] = (
    ("backend", "PaymentSagaCoordinator 使用单调 fencing_token 防并发覆盖 (gateway.py:18-35)", "gateway.py", "VERIFIED"),
    ("reliability", "SlidingWindowLimiter 基于单调时间戳精确限流 (limiter.py:10-25)", "limiter.py", "VERIFIED"),
    ("rag", "HybridRetriever 实现 RRF k=20 多路融合 (rag_retriever.py:5-19)", "rag_retriever.py", "VERIFIED"),
)

KB_SPECS: tuple[tuple[str, str, str], ...] = (
    ("distributed_payment_spec.pdf", "分布式支付与 Fencing Token 架构规范", "eval-kb-pdf-1"),
    ("agent_harness_kv_cache.pptx", "Agent Harness 与 Prefix KV-Cache 评审", "eval-kb-pptx-1"),
    ("benchmark_latency_cost.xlsx", "Eval 模型延迟与成本矩阵", "eval-kb-xlsx-1"),
    ("eval_rubric_boundary.md", "InterviewBuddy 评测准则与拒答边界", "eval-kb-md-1"),
)

MEMORY_SPECS: tuple[tuple[str, str, str, str, str], ...] = (
    ("CareerGoal", "目标岗位：AI Agent 应用开发工程师（P6），重点考察 RAG、ReAct 与高并发架构", MemoryItem.STATUS_ACTIVE, MemoryItem.TIER_CORE, "career_goal"),
    ("KnowledgeGapSignal", "薄弱项信号：需要强化多轮评测集防泄漏与间接注入防御边界", MemoryItem.STATUS_ACTIVE, MemoryItem.TIER_LONG_TERM, "gap_signal_eval"),
    ("ProjectDecision", "PaymentGateway 采用单调递增 fencing_token，P99 目标 38ms，AIMD_MAX_INFLIGHT=4096", MemoryItem.STATUS_ACTIVE, MemoryItem.TIER_LONG_TERM, "project_decision_gateway"),
    ("Preference", "回答优先用 Python 示例，并明确区分仓库观察与待确认推断", MemoryItem.STATUS_ACTIVE, MemoryItem.TIER_CORE, "lang_preference"),
    ("Preference", "未确认候选记忆：偏好 Go 语言", MemoryItem.STATUS_CANDIDATE, MemoryItem.TIER_SHORT_TERM, "candidate_lang"),
    ("CareerGoal", "旧目标：前端工程师", MemoryItem.STATUS_SUPERSEDED, MemoryItem.TIER_LONG_TERM, "career_goal_old"),
)


def eval_workspace_slug() -> str:
    raw = os.environ.get("INTERVIEWBUDDY_EVAL_WORKSPACE_SLUG") or os.environ.get("CAREERPILOT_EVAL_WORKSPACE_SLUG") or "eval-golden"
    return raw.strip() or "eval-golden"


def assert_eval_workspace_guard(ws: Workspace) -> None:
    if not (
        getattr(ws, "is_eval", False) is True
        and getattr(ws, "is_demo", True) is False
        and ws.slug not in ("personal", "demo")
    ):
        raise ValueError(f"Refusing eval operation on protected non-eval workspace: {ws.slug!r}")


async def ensure_eval_workspace(
    session: AsyncSession,
    *,
    slug: str | None = None,
    name: str | None = None,
) -> Workspace:
    """Idempotently create or load an `is_eval=True, is_demo=False, owner_account_id=None` workspace."""
    target_slug = (slug or eval_workspace_slug()).strip()
    if target_slug in ("personal", "demo"):
        raise ValueError(f"Protected slug {target_slug!r} cannot be used as an eval workspace")
    ws_name = name or (EVAL_FOREIGN_NAME if target_slug == EVAL_FOREIGN_SLUG else EVAL_WORKSPACE_NAME)

    ws = (await session.execute(select(Workspace).where(Workspace.slug == target_slug))).scalar_one_or_none()
    if ws is None:
        ws = Workspace(
            slug=target_slug,
            name=ws_name,
            target_role="AI Agent 应用开发工程师",
            target_level="P6",
            industry_key="general",
            owner_account_id=None,
            is_demo=False,
            is_eval=True,
        )
        session.add(ws)
        await session.flush()
    else:
        assert_eval_workspace_guard(ws)
        ws.owner_account_id = None
        ws.target_role = "AI Agent 应用开发工程师"
        ws.target_level = "P6"
        ws.industry_key = "general"
        await session.flush()

    member_email = f"{target_slug}@eval.local.invalid"
    await session.execute(
        pg_insert(User)
        .values(email=member_email, display_name=f"Eval Runner ({target_slug})")
        .on_conflict_do_nothing(index_elements=[User.email])
    )
    user_id = (await session.execute(select(User.id).where(User.email == member_email))).scalar_one()
    await session.execute(
        pg_insert(WorkspaceMember)
        .values(workspace_id=ws.id, user_id=user_id, role="owner")
        .on_conflict_do_nothing(index_elements=[WorkspaceMember.workspace_id, WorkspaceMember.user_id])
    )
    await session.flush()
    return ws


async def ensure_base_skills_and_standard(session: AsyncSession) -> dict[str, Skill]:
    skills: dict[str, Skill] = {s.key: s for s in (await session.execute(select(Skill))).scalars().all()}
    for key, s_name, desc, _w, _t in DEFAULT_SKILLS:
        if key not in skills:
            s = Skill(
                key=key,
                name=s_name,
                description=desc,
                dimensions=["理论理解", "工程实践", "问题诊断", "表达沟通", "AI协作"],
            )
            session.add(s)
            skills[key] = s
    await session.flush()

    standard = (
        await session.execute(select(JobStandard).where(JobStandard.is_seed.is_(True)))
    ).scalar_one_or_none()
    if standard is None:
        standard = JobStandard(
            role="AI Agent 应用开发工程师",
            level="P6",
            version="v1.1",
            jd_sample_count=3,
            is_seed=True,
        )
        session.add(standard)
        await session.flush()
        for key, _n, _d, weight, target in DEFAULT_SKILLS:
            session.add(
                JobStandardTarget(
                    standard_id=standard.id,
                    skill_id=skills[key].id,
                    weight_pct=weight,
                    target_level=target,
                )
            )
        await session.flush()
    return skills


async def parse_fixture_bytes(file_name: str, suffix: str, raw_bytes: bytes) -> tuple[str, dict[str, Any], int]:
    if suffix in {".md", ".txt"}:
        text = raw_bytes.decode("utf-8", errors="replace").strip()
        return text, {"parser": "markdown-utf8", "page_count": 1}, 1

    try:
        parse_res = await parse_document_async(suffix, raw_bytes, KNOWLEDGE_POLICY)
        if parse_res.ok and (parse_res.text or "").strip():
            meta = dict(parse_res.meta or {})
            return parse_res.text, meta, max(1, int(meta.get("page_count") or 1))
    except Exception:
        pass

    fb_md, fb_pages = FALLBACK_KB_MARKDOWN.get(file_name, ("", 1))
    if fb_md:
        return fb_md, {"parser": "eval-fixture-fallback", "page_count": fb_pages}, fb_pages
    raise RuntimeError(f"Failed to parse eval KB fixture: {file_name}")


async def index_doc_resilient(session: AsyncSession, doc: KnowledgeDocument) -> None:
    """Index chunks & BM25 stats; degrades safely to lexical fallback when no remote RAG provider is configured."""
    parents, children = build_small_to_big_chunks(
        doc_title=doc.title,
        markdown_text=doc.parsed_markdown,
    )
    precomputed_vectors: list[list[float]] | None = None
    precomputed_model_id: str | None = None
    try:
        embedder = get_embedding_provider()
        if children:
            precomputed_vectors = await embedder.embed_documents([c.chunk_text for c in children])
        else:
            precomputed_vectors = []
        precomputed_model_id = embedder.model_id
    except Exception:
        precomputed_vectors = [[0.0] * 512 for _ in children]
        precomputed_model_id = "bm25-lexical-fallback"

    await reindex_knowledge_document(
        session,
        doc,
        precomputed_chunks=(parents, children),
        precomputed_vectors=precomputed_vectors,
        precomputed_model_id=precomputed_model_id,
    )


async def upsert_kb_fixture(
    session: AsyncSession,
    *,
    workspace_id: int,
    file_name: str,
    title: str,
    external_ref_id: str,
) -> KnowledgeDocument:
    path = KB_FIXTURES_DIR / file_name
    raw_bytes = path.read_bytes()
    suffix = path.suffix.lower() or ".md"
    sha = hashlib.sha256(raw_bytes).hexdigest()

    existing = await session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.workspace_id == workspace_id,
            KnowledgeDocument.source_kind == "uploaded_file",
            KnowledgeDocument.external_ref_id == external_ref_id,
        )
    )
    if (
        existing is not None
        and existing.raw_sha256 == sha
        and existing.status == KnowledgeDocument.STATUS_READY
        and existing.child_chunk_count > 0
    ):
        return existing

    parsed_md, meta, page_count = await parse_fixture_bytes(file_name, suffix, raw_bytes)
    if existing is None:
        doc = KnowledgeDocument(
            workspace_id=workspace_id,
            source_kind="uploaded_file",
            external_ref_id=external_ref_id,
            title=title[:240],
            file_name=file_name[:240],
            file_suffix=suffix,
            file_size_bytes=len(raw_bytes),
            raw_sha256=sha,
            parsed_markdown=parsed_md,
            parser_meta=meta,
            page_count=page_count,
            status=KnowledgeDocument.STATUS_INDEXING,
            progress_pct=50,
        )
        session.add(doc)
        await session.flush()
    else:
        doc = existing
        doc.title = title[:240]
        doc.file_name = file_name[:240]
        doc.file_suffix = suffix
        doc.file_size_bytes = len(raw_bytes)
        doc.raw_sha256 = sha
        doc.parsed_markdown = parsed_md
        doc.parser_meta = meta
        doc.page_count = page_count

    await index_doc_resilient(session, doc)
    return doc
