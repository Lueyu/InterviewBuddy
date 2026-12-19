"""TDD tests for per-turn tail Auto-Recall (memories + 1-hop links + mid-session updates) and strict DAG."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from app.ai.harness.context.auto_recall import build_turn_auto_recall
from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.domains.study.chat.ports import SqlAlchemyAutoRecallStore
from app.models import KnowledgeLink, MemoryItem, Project, Question


def test_auto_recall_has_zero_domain_api_entrypoint_imports():
    path = Path(__file__).resolve().parents[1] / "app" / "ai" / "harness" / "context" / "auto_recall.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    forbidden = ("app.domains", "app.api", "app.entrypoints")
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(forbidden):
                    violations.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith(forbidden):
                violations.append(node.module)
    assert violations == [], f"DAG violation in ai/harness/context/auto_recall.py: {violations}"


@pytest.mark.asyncio
async def test_auto_recall_retrieves_relevant_memories_one_hop_links_and_mid_session_deltas(db_session, test_workspace):
    t_session_start = datetime.now(timezone.utc) - timedelta(minutes=10)
    proj = Project(
        workspace_id=test_workspace.id,
        name="VectorSearchSvc",
        repo_url="https://github.com/test/vector-search",
        owner="test",
        repo="vector-search",
        status="active",
    )
    db_session.add(proj)
    await db_session.flush()

    mems = []
    for idx in range(5):
        m = MemoryItem(
            workspace_id=test_workspace.id,
            mtype="ProjectDecision",
            content=f"HNSW 向量检索引擎调优项 {idx}：ef_search={64 + idx * 16} 保证 95% 召回。",
            tier="long_term",
            status=MemoryItem.STATUS_ACTIVE,
            source="code_ast",
            meta={"project_id": proj.id, "provenance": "code_ast"},
            created_at=t_session_start - timedelta(hours=2),
        )
        mems.append(m)
    superseded = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="OLD_SUPERSEDED_HNSW 已被纠正的旧事实",
        tier="long_term",
        status=MemoryItem.STATUS_SUPERSEDED,
        source="code_ast",
        created_at=t_session_start - timedelta(hours=3),
    )
    mid_session_fix = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="用户刚刚纠偏：HNSW 分片按 tenant_id 做 hash 路由而非按时间分区。",
        tier="long_term",
        status=MemoryItem.STATUS_ACTIVE,
        source="user_statement",
        meta={"project_id": proj.id, "provenance": "user_statement", "corrected": True},
        created_at=datetime.now(timezone.utc),
    )
    db_session.add_all([*mems, superseded, mid_session_fix])
    await db_session.flush()

    linked_q = Question(
        short_code=f"Q-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        title="pgvector HNSW 多租户分片与 iterative_scan 如何协同？",
        qtype="open",
        topic="rag",
        difficulty=3,
        source_type="user",
    )
    db_session.add(linked_q)
    await db_session.flush()

    db_session.add(
        KnowledgeLink(
            workspace_id=test_workspace.id,
            src_kind="memory",
            src_id=str(mems[0].id),
            dst_kind="question",
            dst_id=str(linked_q.id),
            relation="evidences",
            provenance="exam_debrief",
            confidence=0.92,
            meta={},
        )
    )
    await db_session.commit()

    res = await build_turn_auto_recall(
        SqlAlchemyAutoRecallStore(db_session),
        test_workspace.id,
        "解释 HNSW 向量检索的 ef_search 和多租户过滤问题",
        session_created_at=t_session_start,
        max_tokens=500,
    )
    assert 1 <= len(res.memories) <= 5
    assert all("OLD_SUPERSEDED_HNSW" not in m["content"] for m in res.memories)
    assert all(m.get("provenance") for m in res.memories)
    assert any(lnk["entity_kind"] == "question" and lnk["relation"] == "evidences" for lnk in res.linked_items)
    assert any("按 tenant_id 做 hash 路由" in c["content"] for c in res.mid_session_updates)

    rendered = res.to_directive_text()
    assert DEFAULT_TOKEN_COUNTER.count_text(rendered).tokens <= 500
    assert "user_statement" in rendered or "code_ast" in rendered
