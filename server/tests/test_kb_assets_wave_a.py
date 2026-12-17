"""Wave A Knowledge Base Dual Acceptance Gate (Unit + Real PostgreSQL Integration):
1. Unify `study_note` -> `library_note` and auto-clean legacy `study_note` mirrors
2. Redacted `project_dossier` mirroring (`Project.meta` + `ProjectCard` + `ProjectResumeDraft`) & archive pruning
3. Multi-JD `SHORTLISTED` / `ARCHIVED` (no `PRIMARY`) mirroring, HTTP state toggle, and Stage 4 non-dedup protection
4. Enrich `library_question` with `rubric` criteria only (strictly excluding `answer_html`)
5. 50-doc interference anti-starvation (`scope="all"` pool=16, per-kind soft cap=8 vs single-scope pool=12),
   batch incremental chunk vector reuse (`reused_chunks > 0`), L2 cache auto-invalidation, and `/knowledge/summary` API.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import math
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.ai.harness.tools.generic.search_tool import SearchKnowledgeArgs, search_knowledge_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.rag import (
    JD_STATE_ARCHIVED,
    JD_STATE_SHORTLISTED,
    invalidate_rag_caches,
    retrieve_knowledge_v2,
    sync_workspace_library_chunks,
)
from app.ai.rag import asset_mirrors
from app.ai.rag.asset_mirrors import (
    build_project_dossier_mirror,
    mark_workspace_asset_sync_dirty,
    schedule_workspace_asset_sync,
)
from app.ai.rag.knowledge_indexer import jobs as indexer_jobs
from app.ai.rag.knowledge_indexer.store import reindex_knowledge_document
from app.ai.rag.providers import using_rag_providers
from app.ai.rag.rrf_fusion import fuse_maxp_weighted_rrf
from app.db import get_session
from app.domains.project.import_persistence import archive_project
from app.main import app
from app.models import (
    JdSource,
    KnowledgeDocument,
    KnowledgeParentChunk,
    Project,
    ProjectCard,
    ProjectResumeDraft,
    Question,
    SearchChunk,
    StudyNote,
    StudyNoteVersion,
    StudySession,
)


def _det_vec(text_val: str, dim: int = 512) -> list[float]:
    seed = hashlib.sha256(text_val.encode("utf-8")).digest()
    raw = [((seed[i % len(seed)] / 255.0) - 0.5) for i in range(dim)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [round(v / norm, 6) for v in raw]


class _CountingEmbedProvider:
    def __init__(self, model_id: str = "wave-a-test-embed-512", dim: int = 512) -> None:
        self.model_id = model_id
        self.dim = dim
        self.doc_calls: list[int] = []

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.doc_calls.append(len(texts))
        return [_det_vec(f"{self.model_id}:{t}", self.dim) for t in texts]

    async def embed_query(self, query: str) -> list[float]:
        return _det_vec(f"{self.model_id}:q:{query}", self.dim)


class _TokenRerankProvider:
    def __init__(
        self,
        model_id: str = "wave-a-test-rerank",
        boosts: dict[str, float] | None = None,
        default_score: float = 0.72,
    ) -> None:
        self.model_id = model_id
        self.boosts = boosts or {}
        self.default_score = default_score
        self.last_pool_size: int = 0
        self.last_documents: list[str] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.last_pool_size = len(documents)
        self.last_documents = list(documents)
        scores: list[float] = []
        for doc in documents:
            sc = self.default_score
            for tok, val in self.boosts.items():
                if tok in doc:
                    sc = max(sc, val)
            scores.append(sc)
        return scores


async def _clean_ws(session, ws_id: int) -> None:
    invalidate_rag_caches(clear_l1=True)
    for model in (
        SearchChunk,
        KnowledgeParentChunk,
        KnowledgeDocument,
        ProjectResumeDraft,
        ProjectCard,
        Project,
        JdSource,
        StudyNoteVersion,
        StudyNote,
        StudySession,
        Question,
    ):
        if hasattr(model, "workspace_id"):
            await session.execute(delete(model).where(model.workspace_id == ws_id))
    await session.commit()


def _make_auth_client(db_session, workspace, token: str):
    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Workspace": workspace.slug,
    }
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=headers)


# ── 1. Pure Unit Tests: Soft-Cap Pool & Redaction ──────────────────────────────

def test_rrf_soft_cap_prevents_pdf_starvation_and_releases_on_single_kind() -> None:
    """When 20 PDFs outrank 4 JDs and 2 Projects, soft cap=8 guarantees JDs & Projects enter Top-16;
    when ONLY PDFs exist, soft cap releases so PDFs fill all 16 slots."""
    pdf_rows = [
        SimpleNamespace(id=i, source_kind="knowledge_doc", source_id=f"pdf-{i}")
        for i in range(1, 21)
    ]
    jd_rows = [
        SimpleNamespace(id=100 + i, source_kind="jd_source", source_id=f"jd-{i}")
        for i in range(1, 5)
    ]
    proj_rows = [
        SimpleNamespace(id=200 + i, source_kind="project_dossier", source_id=f"proj-{i}")
        for i in range(1, 3)
    ]

    bm25_mixed = (
        [{"row": r, "bm25_score": 20.0 - idx * 0.2} for idx, r in enumerate(pdf_rows)]
        + [{"row": r, "bm25_score": 5.0 - idx * 0.1} for idx, r in enumerate(jd_rows)]
        + [{"row": r, "bm25_score": 4.0 - idx * 0.1} for idx, r in enumerate(proj_rows)]
    )
    dense_mixed = (
        [{"row": r, "dense_sim": 0.90 - idx * 0.01} for idx, r in enumerate(pdf_rows)]
        + [{"row": r, "dense_sim": 0.62 - idx * 0.01} for idx, r in enumerate(jd_rows)]
        + [{"row": r, "dense_sim": 0.60 - idx * 0.01} for idx, r in enumerate(proj_rows)]
    )
    fused_mixed = fuse_maxp_weighted_rrf(
        bm25_list=bm25_mixed,
        dense_list=dense_mixed,
        active_mode="hybrid_rrf_rerank",
        rrf_k=20,
        bm25_weight=0.35,
        dense_weight=0.65,
        rerank_pool_limit=16,
        max_children_per_doc=2,
        top_k_docs=6,
        max_per_source_kind=8,
    )
    assert len(fused_mixed) == 16
    kinds = [str(e["row"].source_kind) for e in fused_mixed]
    assert kinds.count("jd_source") == 4
    assert kinds.count("project_dossier") == 2
    assert kinds.count("knowledge_doc") <= 10  # 8 capped in primary passes + 2 soft-cap backfill for remaining slots

    # Single-kind workload: ONLY PDFs -> soft cap releases and fills all 16 distinct PDFs
    bm25_only_pdf = [{"row": r, "bm25_score": 20.0 - idx * 0.2} for idx, r in enumerate(pdf_rows)]
    dense_only_pdf = [{"row": r, "dense_sim": 0.90 - idx * 0.01} for idx, r in enumerate(pdf_rows)]
    fused_pdf_only = fuse_maxp_weighted_rrf(
        bm25_list=bm25_only_pdf,
        dense_list=dense_only_pdf,
        active_mode="hybrid_rrf_rerank",
        rrf_k=20,
        bm25_weight=0.35,
        dense_weight=0.65,
        rerank_pool_limit=16,
        max_children_per_doc=2,
        top_k_docs=6,
        max_per_source_kind=8,
    )
    assert len(fused_pdf_only) == 16
    assert len({e["row"].source_id for e in fused_pdf_only}) == 16


def test_project_dossier_builder_strips_secrets_and_local_paths() -> None:
    proj = SimpleNamespace(
        id=42,
        name="OrderEngine",
        archived_at=None,
        last_scanned_at=None,
        created_at=datetime.now(timezone.utc),
        meta={
            "description": (
                "使用 sk-secretkey1234567890abcdef 与 AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz "
                "处理高并发下单，路径 C:\\Users\\dev\\private\\order.py 和 D:/work/secret/repo.py"
            ),
            "profile": {"stack": "Python、PostgreSQL, Redis"},
            "key_highlights": ["幂等 Outbox 防重发"],
        },
    )
    card = SimpleNamespace(
        summary="核心架构在 /home/ubuntu/secret_repo/core.py 实现分层调度",
        card_json={"architecture_summary": "四层单向 DAG", "raw_code": "SECRET_RAW_CODE_SHOULD_NOT_APPEAR"},
        risks_json=["单机写入热点"],
        updated_at=datetime.now(timezone.utc),
    )
    built = build_project_dossier_mirror(proj, card=card, resume_draft=None)
    assert built is not None
    title, body, meta = built
    assert "OrderEngine" in title
    assert "sk-secretkey1234567890abcdef" not in body
    assert "AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz" not in body
    assert "C:\\Users\\dev\\private\\order.py" not in body
    assert "D:/work/secret/repo.py" not in body
    assert "/home/ubuntu/secret_repo/core.py" not in body
    assert "SECRET_RAW_CODE_SHOULD_NOT_APPEAR" not in body
    assert "[REDACTED" in body
    assert "[LOCAL_PATH]" in body
    assert "四层单向 DAG" in body
    assert meta["stack"] == ["Python", "PostgreSQL", "Redis"]
    assert meta["has_card"] is True


@pytest.mark.asyncio
async def test_schedule_sync_prestart_cancel_and_archive_dirty_marker() -> None:
    wid = 987654
    asset_mirrors._RUNNING_WS_IDS.discard(wid)
    asset_mirrors._DIRTY_WS_IDS.discard(wid)

    schedule_workspace_asset_sync(wid)
    assert wid in asset_mirrors._RUNNING_WS_IDS
    mark_workspace_asset_sync_dirty(wid)
    assert wid in asset_mirrors._DIRTY_WS_IDS

    # Cancel BEFORE the scheduled task gets its first event-loop step
    tasks = list(asset_mirrors._ACTIVE_WS_SYNC_TASKS)
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)

    assert wid not in asset_mirrors._RUNNING_WS_IDS
    assert wid not in asset_mirrors._DIRTY_WS_IDS


# ── 2. Real PostgreSQL Integration Tests ───────────────────────────────────────

@pytest.mark.asyncio
async def test_study_note_unification_and_legacy_cleanup(db_session, test_workspace) -> None:
    workspace = test_workspace
    await _clean_ws(db_session, workspace.id)
    embedder = _CountingEmbedProvider()
    reranker = _TokenRerankProvider()

    study_sess = StudySession(workspace_id=workspace.id, title="HNSW 调优会话")
    db_session.add(study_sess)
    await db_session.flush()
    note = StudyNote(workspace_id=workspace.id, origin_session_id=study_sess.id, title="HNSW 调优笔记")
    db_session.add(note)
    await db_session.flush()
    ver = StudyNoteVersion(
        note_id=note.id,
        title="HNSW 调优笔记",
        body="设置 hnsw.iterative_scan 为 relaxed_order 防止多租户空洞。",
        author="user",
        sources=[],
        session_ids=[study_sess.id],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id

    # Inject a legacy stale `study_note` mirrored row to simulate historical mismatch
    stale = KnowledgeDocument(
        workspace_id=workspace.id,
        source_kind="study_note",
        external_ref_id=str(note.id),
        title="HNSW 调优笔记",
        file_name=f"study_note-{note.id}.md",
        file_suffix=".md",
        file_size_bytes=40,
        raw_sha256="legacy_sha",
        parsed_markdown="旧 study_note 残留正文",
        status=KnowledgeDocument.STATUS_READY,
    )
    db_session.add(stale)
    await db_session.commit()

    with using_rag_providers(embedder=embedder, reranker=reranker):
        await indexer_jobs.sync_workspace_notes_and_questions(db_session, workspace.id, include_public=False)
        await sync_workspace_library_chunks(db_session, workspace.id, include_public=False)
        await db_session.commit()

    docs = (
        await db_session.scalars(
            select(KnowledgeDocument).where(KnowledgeDocument.workspace_id == workspace.id)
        )
    ).all()
    kinds = [d.source_kind for d in docs]
    assert "study_note" not in kinds
    assert kinds.count("library_note") == 1


@pytest.mark.asyncio
async def test_question_rubric_indexed_and_answer_html_excluded(db_session, test_workspace) -> None:
    workspace = test_workspace
    await _clean_ws(db_session, workspace.id)
    embedder = _CountingEmbedProvider()
    reranker = _TokenRerankProvider(boosts={"QUORUM_FENCING_RUBRIC_POINT": 0.94})

    q = Question(
        short_code=f"WA-Q-{workspace.id}",
        workspace_id=workspace.id,
        title="分布式任务租约如何防脑裂？",
        qtype="open",
        topic="distributed",
        tags=["outbox", "lease"],
        keywords=["fencing_token"],
        rubric={
            "schema_version": 2,
            "criteria": [
                {"title": "单调递增令牌", "description": "必须说明 QUORUM_FENCING_RUBRIC_POINT 与存储侧校验"},
            ],
            "critical_errors": ["忽略网络分区后的僵尸 Worker 写入"],
        },
        answer_html="<p>完整参考答案含机密剧透词 SPOILER_ANSWER_HTML_SECRET_777 不应进入索引</p>",
        source_type="private",
    )
    db_session.add(q)
    await db_session.commit()

    with using_rag_providers(embedder=embedder, reranker=reranker):
        await indexer_jobs.sync_workspace_notes_and_questions(db_session, workspace.id, include_public=False)
        await sync_workspace_library_chunks(db_session, workspace.id, include_public=False)
        await db_session.commit()

        hit_out = await retrieve_knowledge_v2(
            db_session,
            workspace_id=workspace.id,
            query="QUORUM_FENCING_RUBRIC_POINT",
            source_kinds=("library_question",),
            bypass_cache=True,
            allow_llm_rewrite=False,
        )
        assert len(hit_out["results"]) == 1
        assert "QUORUM_FENCING_RUBRIC_POINT" in hit_out["results"][0]["excerpt"]
        assert "SPOILER_ANSWER_HTML_SECRET_777" not in hit_out["results"][0]["excerpt"]

        spoiler_out = await retrieve_knowledge_v2(
            db_session,
            workspace_id=workspace.id,
            query="SPOILER_ANSWER_HTML_SECRET_777",
            source_kinds=("library_question",),
            mode="bm25_only",
            bypass_cache=True,
            allow_llm_rewrite=False,
        )
        assert spoiler_out["results"] == []


@pytest.mark.asyncio
async def test_fifty_doc_interference_multi_jd_non_dedup_archive_reuse_and_apis(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    """Full Q9 stress gate: 50 long docs + 3 similar shortlisted JDs + 1 archived JD
    + 1 active project (Card + ResumeDraft) + 1 archived project + 10 rubric questions + 2 notes."""
    workspace = test_workspace
    await _clean_ws(db_session, workspace.id)
    embedder = _CountingEmbedProvider()
    reranker = _TokenRerankProvider(
        boosts={
            "字节跳动": 0.96,
            "阿里巴巴": 0.95,
            "MiniMax": 0.94,
            "P99 延迟压降至 42ms": 0.97,
            "RUBRIC_SIGNAL_TOKEN_K9": 0.95,
        },
        default_score=0.68,
    )

    with using_rag_providers(embedder=embedder, reranker=reranker):
        # 1) 50 long technical PDFs saturated with shared Agent keywords
        for i in range(1, 51):
            body = (
                f"# 技术文档 {i}: Agent 架构 并发 调度 容错 评估 指南\n\n"
                + " ".join(
                    f"第 {i}.{j} 段讨论大规模 Agent 架构、并发调度、容错重试与离线评估工程细节。"
                    for j in range(1, 8)
                )
            )
            doc = KnowledgeDocument(
                workspace_id=workspace.id,
                source_kind="uploaded_file",
                title=f"Agent 架构参考手册 #{i}",
                file_name=f"agent_guide_{i}.pdf",
                file_suffix=".pdf",
                file_size_bytes=len(body.encode("utf-8")),
                raw_sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
                parsed_markdown=body,
                status=KnowledgeDocument.STATUS_INDEXING,
            )
            db_session.add(doc)
            await db_session.flush()
            await reindex_knowledge_document(db_session, doc)

        # 2) 3 highly similar SHORTLISTED JDs + 1 ARCHIVED JD (must NOT cross-doc dedup the 3 shortlisted!)
        shared_jd_body = (
            "岗位职责：负责大规模 AI Agent 架构、并发调度、容错与评估体系落地；"
            "要求熟练掌握 Python、PostgreSQL、RAG 混合检索、Tool Calling 与线上可观测链路，"
            "具备生产环境高可用治理与自动化离线评测经验。"
        )
        jd_bd = JdSource(
            workspace_id=workspace.id,
            title="字节跳动 AI Agent 工程师",
            company="字节跳动",
            role="AI Agent 工程师",
            level="2-2",
            raw_text=shared_jd_body + " 加分项：熟悉豆包多模态工作流编排。",
            parsed={"requirements": ["AI Agent 架构", "RAG 混合检索"], "collection_state": JD_STATE_SHORTLISTED},
            status="APPLIED",
        )
        jd_ali = JdSource(
            workspace_id=workspace.id,
            title="阿里巴巴 通义 Agent 工程师",
            company="阿里巴巴",
            role="AI Agent 工程师",
            level="P7",
            raw_text=shared_jd_body + " 加分项：熟悉通义千问长上下文缓存优化。",
            parsed={"requirements": ["AI Agent 架构", "RAG 混合检索"], "collection_state": JD_STATE_SHORTLISTED},
            status="PARSED",
        )
        jd_mm = JdSource(
            workspace_id=workspace.id,
            title="MiniMax Agent 系统工程师",
            company="MiniMax",
            role="Agent 系统工程师",
            level="Senior",
            raw_text=shared_jd_body + " 加分项：熟悉语音实时交互与低延迟推理。",
            parsed={"requirements": ["AI Agent 架构", "RAG 混合检索"], "collection_state": JD_STATE_SHORTLISTED},
            status="PARSED",
        )
        jd_arch = JdSource(
            workspace_id=workspace.id,
            title="已放弃公司 旧岗 JD",
            company="已放弃公司",
            role="旧岗",
            level="P6",
            raw_text="ARCHIVEDJDQWE888 Agent 架构 并发 调度 容错 评估",
            parsed={"collection_state": JD_STATE_ARCHIVED},
            status="PARSED",
        )
        db_session.add_all([jd_bd, jd_ali, jd_mm, jd_arch])

        # 3) 1 active project (with Card + multi-section ResumeDraft) + 1 archived project
        proj_active = Project(
            workspace_id=workspace.id,
            name="InterviewBuddy RAG Engine",
            repo_url="https://github.com/Lueyu/InterviewBuddy",
            owner="Lueyu",
            repo="InterviewBuddy",
            meta={
                "description": "面向 AI Agent 架构、并发调度、容错与评估的混合检索引擎",
                "stack": ["Python", "PostgreSQL", "pgvector"],
                "key_highlights": ["加权 RRF + 4B MRL 512d"],
                "interview_probes": ["如何避免大文档在全局混搜中饿死短 JD"],
            },
        )
        proj_archived = Project(
            workspace_id=workspace.id,
            name="LegacyArchivedProject",
            repo_url="https://github.com/Lueyu/legacy",
            owner="Lueyu",
            repo="legacy",
            archived_at=datetime.now(timezone.utc),
            meta={"description": "ARCHIVEDPROJXYZ999 绝不应被检索到"},
        )
        db_session.add_all([proj_active, proj_archived])
        await db_session.flush()

        card = ProjectCard(
            workspace_id=workspace.id,
            project_id=proj_active.id,
            card_id="card_wave_a_1",
            commit_sha="abc1234",
            repo_name="Lueyu/InterviewBuddy",
            summary="实现 Agent 架构并发调度与容错评估闭环，覆盖 100 题零水分盲测。",
            card_json={"architecture_summary": "四层单向 DAG，读写彻底分离，并行双路检索。"},
            coverage_json={},
            answerability_score=0.95,
            authorship_json={},
            risks_json=["2C2G 单机禁止加载本地 ONNX"],
            redaction_report={"redacted": True},
        )
        long_sec_a = " ".join(
            f"第一部分稳定背景段落 {k}: 设计并落地四层无环架构与事务性 BM25 增量词频统计表，保障多租户隔离与高并发一致性。"
            for k in range(1, 18)
        )
        long_sec_b = " ".join(
            f"第二部分稳定架构段落 {k}: 引入 Small-to-Big 父子切块、加权 MaxP RRF 与双层 TTL 语料指纹缓存降低重复开销。"
            for k in range(1, 18)
        )
        draft = ProjectResumeDraft(
            workspace_id=workspace.id,
            project_id=proj_active.id,
            revision=1,
            contribution=long_sec_a,
            outcome="核心精排阶段将 P99 延迟压降至 42ms，召回率提升至 97.5%。",
            content=long_sec_b + "\n\n最终上线版本号：RELEASE_ALPHA_V1",
        )
        db_session.add_all([card, draft])

        # 4) 10 rubric questions + 2 study notes
        for qi in range(1, 11):
            db_session.add(
                Question(
                    short_code=f"WA-B-{workspace.id}-{qi}",
                    workspace_id=workspace.id,
                    title=f"Agent 评估与容错面试题 #{qi}",
                    qtype="open",
                    topic="agent",
                    tags=["agent", "eval"],
                    rubric=[f"RUBRIC_SIGNAL_TOKEN_K{qi}: 解释异构裁判如何消除同源偏见"],
                    source_type="private",
                )
            )
        for ni in range(1, 3):
            s = StudySession(workspace_id=workspace.id, title=f"RAG 复习会话 #{ni}")
            db_session.add(s)
            await db_session.flush()
            n = StudyNote(workspace_id=workspace.id, origin_session_id=s.id, title=f"RAG 复习笔记 #{ni}")
            db_session.add(n)
            await db_session.flush()
            v = StudyNoteVersion(
                note_id=n.id,
                title=f"RAG 复习笔记 #{ni}",
                body=f"笔记 {ni}：记录 Agent 架构 并发 调度 容错 评估 复盘。",
                author="user",
                sources=[],
                session_ids=[s.id],
                coverage=[],
            )
            db_session.add(v)
            await db_session.flush()
            n.current_version_id = v.id

        await db_session.commit()

        # Sync all mirrored assets
        sync_res = await sync_workspace_library_chunks(db_session, workspace.id, include_public=False)
        await db_session.commit()
        assert sync_res["synced"] == 16  # 3 JDs + 1 active project + 10 questions + 2 notes

        # A) Anti-starvation under 50 long PDFs on `scope="all"`
        all_out = await retrieve_knowledge_v2(
            db_session,
            workspace_id=workspace.id,
            query="Agent 架构 并发 调度 容错 评估",
            source_kinds=None,
            top_k_docs=6,
            include_debug=True,
            bypass_cache=True,
            allow_llm_rewrite=False,
        )
        assert reranker.last_pool_size == 16
        returned_kinds = {r["source_kind"] for r in all_out["results"]}
        assert returned_kinds & {"jd_source", "project_dossier"}

        # B) Specific single scope stays contracted at pool=12
        pdf_only_out = await retrieve_knowledge_v2(
            db_session,
            workspace_id=workspace.id,
            query="Agent 架构 并发 调度 容错 评估",
            source_kinds=("knowledge_doc",),
            top_k_docs=6,
            bypass_cache=True,
            allow_llm_rewrite=False,
        )
        assert reranker.last_pool_size == 12
        assert all(r["source_kind"] == "knowledge_doc" for r in pdf_only_out["results"])

        # C) All 3 highly similar shortlisted JDs survive Stage 4 (NOT cross-doc deduped!)
        tool_ctx = AgentToolContext(workspace_id=workspace.id, session_id=None)
        jd_res = await search_knowledge_tool(
            db_session,
            tool_ctx,
            SearchKnowledgeArgs(query="AI Agent 架构 RAG 混合检索 岗位职责", scope="jd", top_k=6),
        )
        assert jd_res["ok"] is True
        companies = {h.get("asset_meta", {}).get("company") for h in jd_res["hits"]}
        assert {"字节跳动", "阿里巴巴", "MiniMax"}.issubset(companies)
        assert "已放弃公司" not in companies

        # D) Named JD query, un-@-mentioned project query, and rubric query all hit cleanly
        bd_res = await search_knowledge_tool(
            db_session,
            tool_ctx,
            SearchKnowledgeArgs(query="字节跳动 豆包多模态工作流", scope="jd", top_k=3),
        )
        assert bd_res["hits"] and bd_res["hits"][0]["asset_meta"]["company"] == "字节跳动"

        proj_res = await search_knowledge_tool(
            db_session,
            tool_ctx,
            SearchKnowledgeArgs(query="P99 延迟压降至 42ms", scope="projects", top_k=3),
        )
        assert proj_res["hits"] and proj_res["hits"][0]["asset_meta"]["project_id"] == proj_active.id

        rubric_res = await search_knowledge_tool(
            db_session,
            tool_ctx,
            SearchKnowledgeArgs(query="RUBRIC_SIGNAL_TOKEN_K9", scope="bank", top_k=3),
        )
        assert rubric_res["hits"] and "RUBRIC_SIGNAL_TOKEN_K9" in rubric_res["hits"][0]["snippet"]

        # E) Archived project & archived JD have ZERO recall in any scope
        for forbidden_q in ("ARCHIVEDPROJXYZ999", "ARCHIVEDJDQWE888"):
            chk = await retrieve_knowledge_v2(
                db_session,
                workspace_id=workspace.id,
                query=forbidden_q,
                mode="bm25_only",
                bypass_cache=True,
                allow_llm_rewrite=False,
            )
            assert chk["results"] == []

        # F) Populate L2 cache, tweak 1 tail line of ProjectResumeDraft, verify chunk reuse + L2 auto-invalidation
        cached_1 = await retrieve_knowledge_v2(
            db_session,
            workspace_id=workspace.id,
            query="InterviewBuddy 最终上线版本号",
            source_kinds=("project_dossier",),
            bypass_cache=False,
            allow_llm_rewrite=False,
        )
        assert cached_1["results"] and "RELEASE_ALPHA_V1" in cached_1["results"][0]["excerpt"]

        draft.revision = 2
        draft.content = long_sec_b + "\n\n最终上线版本号：RELEASE_BETA_V2_REVISED"
        await db_session.commit()

        await sync_workspace_library_chunks(db_session, workspace.id, include_public=False)
        await db_session.commit()

        proj_doc = await db_session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.workspace_id == workspace.id,
                KnowledgeDocument.source_kind == "project_dossier",
                KnowledgeDocument.external_ref_id == str(proj_active.id),
            )
        )
        assert proj_doc is not None
        reuse_stats = (proj_doc.parser_meta or {}).get("last_reindex_stats") or {}
        assert int(reuse_stats.get("reused_chunks", 0)) > 0

        cached_2 = await retrieve_knowledge_v2(
            db_session,
            workspace_id=workspace.id,
            query="InterviewBuddy 最终上线版本号",
            source_kinds=("project_dossier",),
            bypass_cache=False,
            allow_llm_rewrite=False,
        )
        assert cached_2["results"] and "RELEASE_BETA_V2_REVISED" in cached_2["results"][0]["excerpt"]

        # G) Verify HTTP endpoints: `/knowledge/summary`, `/benchmark/jds`, `PATCH /benchmark/jds/{id}`, and `archive_project`
        try:
            async with _make_auth_client(db_session, workspace, enrolled_default_owner) as client:
                sum_resp = await client.get("/api/v1/knowledge/summary")
                assert sum_resp.status_code == 200
                counts = sum_resp.json()["counts_by_kind"]
                assert counts["uploaded_file"] == 50
                assert counts["jd_source"] == 3
                assert counts["project_dossier"] == 1
                assert counts["library_question"] == 10
                assert counts["library_note"] == 2

                list_jds_resp = await client.get("/api/v1/benchmark/jds")
                assert list_jds_resp.status_code == 200
                jd_items = {it["id"]: it["collection_state"] for it in list_jds_resp.json()["items"]}
                assert jd_items[jd_bd.id] == JD_STATE_SHORTLISTED
                assert jd_items[jd_arch.id] == JD_STATE_ARCHIVED
                assert "PRIMARY" not in set(jd_items.values())

                # Archive ByteDance JD via PATCH -> immediately purged from RAG!
                patch_resp = await client.patch(
                    f"/api/v1/benchmark/jds/{jd_bd.id}",
                    json={"collection_state": "ARCHIVED"},
                )
                assert patch_resp.status_code == 200
                assert patch_resp.json()["collection_state"] == JD_STATE_ARCHIVED

                bd_after = await retrieve_knowledge_v2(
                    db_session,
                    workspace_id=workspace.id,
                    query="字节跳动 豆包多模态工作流",
                    source_kinds=("jd_source",),
                    mode="bm25_only",
                    bypass_cache=True,
                    allow_llm_rewrite=False,
                )
                assert all("字节跳动" not in r["title"] for r in bd_after["results"])

                # Archive active project -> immediately purged from RAG!
                ok_arch = await archive_project(db_session, workspace.id, proj_active.id)
                assert ok_arch is True
                await db_session.commit()
                proj_after = await retrieve_knowledge_v2(
                    db_session,
                    workspace_id=workspace.id,
                    query="P99 延迟压降至 42ms",
                    source_kinds=("project_dossier",),
                    mode="bm25_only",
                    bypass_cache=True,
                    allow_llm_rewrite=False,
                )
                assert proj_after["results"] == []
        finally:
            app.dependency_overrides.clear()
