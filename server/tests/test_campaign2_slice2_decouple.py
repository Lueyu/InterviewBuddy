"""Slice 2A TDD tests: Zero-ORM AutoRecallStorePort, unified recall, and embedding_model vector isolation."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from app.ai.harness.context.auto_recall import build_turn_auto_recall
from app.ai.harness.contracts.ports import AutoRecallStorePort
from app.ai.memory.long_term import nli_resolver as nli_mod
from app.ai.memory.long_term import ranking as ranking_mod
from app.ai.rag.providers import reset_default_rag_providers, using_rag_providers
from app.domains.study.chat.ports import SqlAlchemyAutoRecallStore
from app.models import MemoryItem


class _InMemoryAutoRecallStore:
    """Pure in-memory `AutoRecallStorePort` with zero DB/ORM dependency."""

    def __init__(
        self,
        *,
        memories: list[dict[str, Any]],
        links: list[dict[str, Any]] | None = None,
        misses: list[dict[str, Any]] | None = None,
    ) -> None:
        self._memories = memories
        self._links = links or []
        self._misses = misses or []
        self.last_expanded_ids: list[int] = []

    async def load_active_memories(
        self,
        workspace_id: int,
        *,
        query: str = "",
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        del workspace_id, query
        return list(self._memories[:limit])

    async def load_mid_session_memory_updates(
        self,
        workspace_id: int,
        *,
        since: datetime,
        limit: int = 32,
    ) -> list[dict[str, Any]]:
        del workspace_id, since
        return list(self._memories[:limit])

    async def expand_one_hop_links(
        self,
        workspace_id: int,
        memory_ids: list[int],
        *,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        del workspace_id
        self.last_expanded_ids = list(memory_ids)
        return list(self._links[:limit])

    async def load_recent_exam_misses(
        self,
        workspace_id: int,
        *,
        since: datetime,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        del workspace_id, since
        return list(self._misses[:limit])


class _FakeSemanticEmbedder:
    """Deterministic 512-d embedder for vector-space isolation & semantic recall testing."""

    def __init__(self, model_id: str, vec_map: dict[str, list[float]]) -> None:
        self.model_id = model_id
        self.dim = 512
        self._vec_map = vec_map

    def _lookup(self, text: str) -> list[float]:
        for key, vec in self._vec_map.items():
            if key in text:
                return list(vec)
        vec = [0.0] * 512
        vec[511] = 1.0
        return vec

    def embed_query_sync(self, text: str) -> list[float]:
        return self._lookup(text)

    def embed_documents_sync(self, texts: list[str]) -> list[list[float]]:
        return [self._lookup(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._lookup(text)

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._lookup(t) for t in texts]


class _FailingEmbedder(_FakeSemanticEmbedder):
    """Simulates transient remote embedding outage during backfill while query vector is supplied."""

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("simulated backfill outage")


class _FakeSemanticReranker:
    def __init__(self, target_substr: str) -> None:
        self.model_id = "fake-qwen3-reranker"
        self._target = target_substr

    def rerank_sync(self, query: str, docs: list[str]) -> list[float]:
        del query
        return [0.95 if self._target in d else 0.01 for d in docs]


def _basis(idx: int) -> list[float]:
    v = [0.0] * 512
    v[idx] = 1.0
    return v


def test_auto_recall_module_has_zero_orm_and_zero_sqlalchemy_imports() -> None:
    path = Path(__file__).resolve().parents[1] / "app" / "ai" / "harness" / "context" / "auto_recall.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    forbidden = ("sqlalchemy", "app.models", "app.db", "app.domains", "app.api", "app.entrypoints")
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlalchemy" or alias.name.startswith(forbidden):
                    violations.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "sqlalchemy" or node.module.startswith(forbidden):
                violations.append(node.module)
    assert violations == [], f"Forbidden imports in auto_recall.py: {violations}"


@pytest.mark.asyncio
async def test_build_turn_auto_recall_pure_port_semantic_synonym_and_ood_filtering() -> None:
    now = datetime.now(timezone.utc)
    store = _InMemoryAutoRecallStore(
        memories=[
            {
                "id": 101,
                "mtype": "ProjectDecision",
                "content": "Outbox 事件表采用唯一幂等键防止崩溃重放重复扣费",
                "source": "user_statement",
                "tier": "long_term",
                "importance": 0.9,
                "meta": {"provenance": "user_statement", "corrected": True},
                "supersedes_id": None,
                "updated_at": now,
                "created_at": now - timedelta(minutes=2),
                "semantic_score": 0.84,  # Strong semantic recall with zero literal query overlap
            },
            {
                "id": 102,
                "mtype": "Preference",
                "content": "喜欢在终端使用深色主题配色方案",
                "source": "USER",
                "tier": "long_term",
                "importance": 0.8,
                "meta": {"provenance": "user_statement"},
                "supersedes_id": None,
                "updated_at": now - timedelta(days=5),
                "created_at": now - timedelta(days=5),
                "semantic_score": 0.06,  # Off-topic OOD item must be filtered out
            },
        ],
        links=[
            {
                "entity_kind": "question",
                "entity_id": "55",
                "relation": "evidences",
                "direction": "out",
                "provenance": "exam_debrief",
                "confidence": 0.95,
                "summary": "kill -9 后异步任务如何保证不重复执行？",
            }
        ],
        misses=[{"title": "分布式事务幂等设计", "verdict": "WRONG"}],
    )
    assert isinstance(store, AutoRecallStorePort)

    res = await build_turn_auto_recall(
        store,
        workspace_id=7,
        query="后台 worker 强杀重启怎么防止重复发请求",
        session_created_at=now - timedelta(minutes=10),
        max_tokens=450,
    )
    assert [m["id"] for m in res.memories] == [101]
    assert store.last_expanded_ids == [101]
    assert any(u["kind"] == "memory_update" for u in res.mid_session_updates)
    assert any(u["kind"] == "exam_miss" for u in res.mid_session_updates)
    assert "<turn_auto_recall>" in res.rendered_text
    assert "深色主题" not in res.rendered_text


@pytest.mark.asyncio
async def test_sqlalchemy_auto_recall_store_uses_unified_semantic_ranking_without_mutating_orm(
    db_session, test_workspace
) -> None:
    target = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="KnowledgeGapSignal",
        content="Raft PreVote 预投票机制可防止网络分区孤立节点任期膨胀打断主节点",
        source="USER",
        tier=MemoryItem.TIER_LONG_TERM,
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        embedding_model="",
        embedding_json=None,
    )
    distractor = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="平时喜欢听爵士乐和喝拿铁咖啡",
        source="USER",
        tier=MemoryItem.TIER_LONG_TERM,
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        embedding_model="",
        embedding_json=None,
    )
    db_session.add_all([target, distractor])
    await db_session.commit()

    embedder = _FakeSemanticEmbedder(
        "Qwen/Qwen3-Embedding-4B",
        {
            "分片脑裂": _basis(0),
            "PreVote": _basis(0),
            "爵士乐": _basis(1),
        },
    )
    reranker = _FakeSemanticReranker("PreVote")

    with using_rag_providers(embedder=embedder, reranker=reranker):
        store = SqlAlchemyAutoRecallStore(db_session)
        # Paraphrased query has ZERO literal token overlap with `target`, yet unified semantic recall surfaces it.
        res = await build_turn_auto_recall(
            store,
            test_workspace.id,
            "分布式集群出现分片脑裂怎么避免旧节点干扰 leader",
            limit_memories=3,
        )

    assert [m["id"] for m in res.memories] == [target.id]
    # Read-only purity: detached snapshots prevented mutating attached ORM rows inside worker thread.
    assert target not in db_session.dirty
    assert target.embedding_json is None


@pytest.mark.asyncio
async def test_nli_neighbor_search_isolates_foreign_embedding_model_vectors(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy BGE 512-d vectors must NEVER be cosine-compared against Qwen3-Embedding-4B queries."""
    legacy_bge = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="完全不相关的旧 BGE 向量记忆：周末喜欢去爬山看日出",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        embedding_model="BAAI/bge-small-zh-v1.5",
        # Identical raw direction as query vector in another vector space!
        embedding_json=_basis(0),
    )
    current_qwen = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="当前 Qwen3 向量记忆：目标冲刺上海 AI Agent 工程岗位",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_json=_basis(0),
    )
    db_session.add_all([legacy_bge, current_qwen])
    await db_session.commit()

    failing_backfill_embedder = _FailingEmbedder(
        "Qwen/Qwen3-Embedding-4B",
        {"上海 AI Agent": _basis(0)},
    )
    with using_rag_providers(embedder=failing_backfill_embedder):
        neighbors = await nli_mod.find_similar_active_memories_pgvector(
            db_session,
            workspace_id=test_workspace.id,
            content="我的目标调整为上海 AI Agent 研发",
            mtype="Preference",
            limit=5,
            candidate_embedding=_basis(0),
        )

    sim_by_id = {row.id: sim for row, sim in neighbors}
    # Current Qwen3 vector matches cleanly (1.0), while stale BGE vector is isolated at 0.0!
    assert sim_by_id[current_qwen.id] == pytest.approx(1.0, abs=1e-4)
    assert sim_by_id[legacy_bge.id] == 0.0
    trace = db_session.info.get("last_memory_neighbor_trace") or {}
    assert trace.get("embedding_model") == "Qwen/Qwen3-Embedding-4B"


@pytest.mark.asyncio
async def test_pgvector_sql_queries_bind_embedding_model_filter(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify SQL statements in both `ranking.py` and `nli_resolver.py` enforce `embedding_model = :embed_model`."""
    rows = [
        MemoryItem(
            workspace_id=test_workspace.id,
            mtype="Preference",
            content=f"偏好记忆 #{i}：关于模型推理与缓存策略",
            source="USER",
            status=MemoryItem.STATUS_ACTIVE,
            freshness="CURRENT",
            embedding_model="Qwen/Qwen3-Embedding-4B",
            embedding_json=_basis(i % 10),
        )
        for i in range(6)
    ]
    db_session.add_all(rows)
    await db_session.commit()

    captured_sql: list[tuple[str, dict[str, Any]]] = []
    real_execute = db_session.execute

    async def _spy_execute(stmt: Any, params: Any = None, *args: Any, **kwargs: Any):
        sql_txt = str(stmt)
        if "FROM memory_items" in sql_txt and "embedding_512" in sql_txt:
            captured_sql.append((sql_txt, dict(params or {})))

            class _FakeRes:
                def scalars(self):
                    class _S:
                        def all(self):
                            return [rows[0].id]

                    return _S()

                def all(self):
                    return [(rows[0].id, 0.91)]

            return _FakeRes()
        return await real_execute(stmt, params, *args, **kwargs)

    embedder = _FakeSemanticEmbedder("Qwen/Qwen3-Embedding-4B", {"缓存策略": _basis(0)})
    monkeypatch.setattr(ranking_mod, "_memory_vec512_type", lambda _s: _async_val("halfvec"))
    monkeypatch.setattr(nli_mod, "_memory_vec512_type", lambda _s: _async_val("halfvec"))
    monkeypatch.setattr(db_session, "execute", _spy_execute)

    with using_rag_providers(embedder=embedder):
        await ranking_mod.query_workspace_memories_pgvector(
            db_session,
            workspace_id=test_workspace.id,
            query="缓存策略",
            mtypes=("Preference",),
            limit=2,
        )
        await nli_mod.find_similar_active_memories_pgvector(
            db_session,
            workspace_id=test_workspace.id,
            content="缓存策略",
            mtype="Preference",
            limit=2,
            candidate_embedding=_basis(0),
        )

    assert len(captured_sql) == 2
    for sql_txt, params in captured_sql:
        assert "embedding_model = :embed_model" in sql_txt
        assert params.get("embed_model") == "Qwen/Qwen3-Embedding-4B"


@pytest.mark.asyncio
async def test_sqlalchemy_auto_recall_graceful_lexical_fallback_when_no_key(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.delenv("RAG_EMBEDDING_API_KEY", raising=False)
    monkeypatch.delenv("RAG_EMBEDDING_BASE_URL", raising=False)
    monkeypatch.delenv("RAG_RERANK_API_KEY", raising=False)
    reset_default_rag_providers(clear_override=True)
    try:
        target = MemoryItem(
            workspace_id=test_workspace.id,
            mtype="ProjectDecision",
            content="本地无 Key 模式下用 BM25 + lexical coverage 兜底召回 HNSW 分片设计",
            source="USER",
            status=MemoryItem.STATUS_ACTIVE,
            freshness="CURRENT",
        )
        distractor = MemoryItem(
            workspace_id=test_workspace.id,
            mtype="Preference",
            content="平时喜欢听古典音乐和喝乌龙茶",
            source="USER",
            status=MemoryItem.STATUS_ACTIVE,
            freshness="CURRENT",
        )
        core_identity = MemoryItem(
            workspace_id=test_workspace.id,
            mtype="Identity",
            tier=MemoryItem.TIER_CORE,
            content="我是系统作者王猎宇",
            source="USER",
            status=MemoryItem.STATUS_ACTIVE,
            freshness="CURRENT",
        )
        core_rule = MemoryItem(
            workspace_id=test_workspace.id,
            mtype="StandingRule",
            tier=MemoryItem.TIER_CORE,
            content="以后回答结论先行，少说废话",
            source="USER",
            status=MemoryItem.STATUS_ACTIVE,
            freshness="CURRENT",
        )
        db_session.add_all([target, distractor, core_identity, core_rule])
        await db_session.commit()

        # Pass naive datetime to verify timezone-naive vs PostgreSQL TIMESTAMPTZ normalization never crashes.
        naive_since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)
        res = await build_turn_auto_recall(
            SqlAlchemyAutoRecallStore(db_session),
            test_workspace.id,
            "HNSW 分片设计怎么兜底",
            session_created_at=naive_since,
        )
        recalled_ids = [item["id"] for item in res.memories]
        assert target.id in recalled_ids
        # Multi-item missing-embedder fallback excludes unrelated distractors AND prefix-pinned Core anchors!
        assert distractor.id not in recalled_ids
        assert core_identity.id not in recalled_ids
        assert core_rule.id not in recalled_ids
        # Mid-session Core updates still surface cleanly via `mid_session_updates`.
        assert any(u.get("id") == core_identity.id for u in res.mid_session_updates)
    finally:
        reset_default_rag_providers(clear_override=True)


@pytest.mark.asyncio
async def test_pgvector_mixed_legacy_and_current_model_retains_unmigrated_rows_without_mixing_vectors(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under partial backfill outage, pgvector SQL isolates foreign vectors while retaining unmigrated rows safely."""
    current_row = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="当前模型已迁移偏好：优先使用 PostgreSQL 事务锁",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        embedding_model="Qwen/Qwen3-Embedding-4B",
        embedding_json=_basis(0),
    )
    unmigrated_exact = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="旧模型未迁移偏好：目标城市切换至上海",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        embedding_model="BAAI/bge-small-zh-v1.5",
        embedding_json=_basis(1),
    )
    extra_current = [
        MemoryItem(
            workspace_id=test_workspace.id,
            mtype="Preference",
            content=f"当前模型填充项 #{i}：前端构建参数记录",
            source="USER",
            status=MemoryItem.STATUS_ACTIVE,
            freshness="CURRENT",
            embedding_model="Qwen/Qwen3-Embedding-4B",
            embedding_json=_basis(2 + i),
        )
        for i in range(4)
    ]
    db_session.add_all([current_row, unmigrated_exact, *extra_current])
    await db_session.commit()

    real_execute = db_session.execute

    async def _spy_execute(stmt: Any, params: Any = None, *args: Any, **kwargs: Any):
        sql_txt = str(stmt)
        if "FROM memory_items" in sql_txt and "embedding_512" in sql_txt:
            assert "embedding_model = :embed_model" in sql_txt

            class _PartialRes:
                def scalars(self):
                    class _S:
                        def all(self):
                            return [current_row.id]

                    return _S()

                def all(self):
                    return [(current_row.id, 0.88)]

            return _PartialRes()
        return await real_execute(stmt, params, *args, **kwargs)

    failing_backfill = _FailingEmbedder("Qwen/Qwen3-Embedding-4B", {"上海": _basis(0)})
    monkeypatch.setattr(ranking_mod, "_memory_vec512_type", lambda _s: _async_val("halfvec"))
    monkeypatch.setattr(nli_mod, "_memory_vec512_type", lambda _s: _async_val("halfvec"))
    monkeypatch.setattr(db_session, "execute", _spy_execute)

    with using_rag_providers(embedder=failing_backfill):
        # 1. Ranking recall with partial pgvector hits (< limit) retains unmigrated row for lexical/rerank
        recalled = await ranking_mod.query_workspace_memories_pgvector(
            db_session,
            workspace_id=test_workspace.id,
            query="上海",
            mtypes=("Preference",),
            limit=3,
        )
        recalled_ids = {r.id for r in recalled}
        assert current_row.id in recalled_ids
        assert unmigrated_exact.id in recalled_ids

        # 2. NLI neighbor recall retains unmigrated exact-text match with sim=0.0 (never foreign cosine!)
        neighbors = await nli_mod.find_similar_active_memories_pgvector(
            db_session,
            workspace_id=test_workspace.id,
            content="旧模型未迁移偏好：目标城市切换至上海",
            mtype="Preference",
            limit=3,
            candidate_embedding=_basis(0),
        )
        sim_map = {r.id: sim for r, sim in neighbors}
        assert sim_map[current_row.id] == pytest.approx(0.88, abs=1e-4)
        assert sim_map[unmigrated_exact.id] == 0.0


async def _async_val(val: Any) -> Any:
    return val
