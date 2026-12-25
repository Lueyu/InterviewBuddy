"""TDD tests for KnowledgeLink service, card_import linking, and 1-hop RAG recall."""
from __future__ import annotations

import ast
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.ai.rag import sync_workspace_library_chunks
from app.ai.rag.pipeline import retrieve_library_hybrid
from app.domains.learning.knowledge_links import (
    VALID_KNOWLEDGE_LINK_RELATIONS,
    expand_linked_entities,
    link_entities,
    list_links,
)
from app.domains.project.card_import import import_project_card
from app.models import KnowledgeLink, MemoryItem, Project, Question, Workspace


def test_rag_pipeline_has_zero_domain_api_entrypoint_imports():
    pipeline_path = Path(__file__).resolve().parents[1] / "app" / "ai" / "rag" / "pipeline.py"
    tree = ast.parse(pipeline_path.read_text(encoding="utf-8"), filename=str(pipeline_path))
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
    assert violations == [], f"DAG violation in ai/rag/pipeline.py: {violations}"


@pytest.mark.asyncio
async def test_knowledge_links_idempotent_all_relations_and_tenant_isolation(db_session, test_workspace):
    other_ws = Workspace(slug=f"kl-other-{uuid4().hex[:6]}", name="Other WS")
    db_session.add(other_ws)
    await db_session.flush()

    assert set(VALID_KNOWLEDGE_LINK_RELATIONS) == {
        "evidences",
        "about_project",
        "tests_skill",
        "contradicts",
        "derived_from",
        "asked_in",
    }

    created_rows = []
    for idx, rel in enumerate(VALID_KNOWLEDGE_LINK_RELATIONS):
        row = await link_entities(
            db_session,
            test_workspace.id,
            "project_card",
            100 + idx,
            "skill",
            200 + idx,
            rel,
            provenance="test_seed",
            confidence=0.85,
            meta={"step": idx},
        )
        created_rows.append(row)
    assert len(created_rows) == 6

    # Re-linking the exact edge must be idempotent and merge metadata/confidence.
    updated = await link_entities(
        db_session,
        test_workspace.id,
        "project_card",
        100,
        "skill",
        200,
        "evidences",
        provenance="user_confirmed",
        confidence=0.98,
        meta={"verified": True},
    )
    assert updated.id == created_rows[0].id
    assert updated.confidence == pytest.approx(0.98)
    assert updated.provenance == "user_confirmed"
    assert updated.meta.get("step") == 0 and updated.meta.get("verified") is True

    all_ws_links = await list_links(db_session, test_workspace.id, src_kind="project_card")
    assert len(all_ws_links) == 6

    # Invalid relation must raise ValueError.
    with pytest.raises(ValueError):
        await link_entities(
            db_session,
            test_workspace.id,
            "project",
            1,
            "memory",
            2,
            "invalid_rel",
        )

    # Tenant isolation: links in other_ws are unseen in test_workspace.
    await link_entities(
        db_session,
        other_ws.id,
        "project_card",
        100,
        "skill",
        999,
        "evidences",
    )
    scoped = await list_links(db_session, test_workspace.id, src_kind="project_card", src_id=100)
    assert all(str(item.dst_id) != "999" for item in scoped)

    # 1-hop expansion supports outbound + inbound and hydrates MemoryItem summary.
    mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="为了避免 post-filter 零召回，启用了 HNSW iterative_scan。",
        tier="long_term",
        status="ACTIVE",
        source="user_statement",
        meta={"provenance": "user_statement"},
    )
    db_session.add(mem)
    await db_session.flush()

    await link_entities(
        db_session,
        test_workspace.id,
        "memory",
        mem.id,
        "project",
        501,
        "about_project",
        provenance="project_intake",
    )
    inbound = await expand_linked_entities(
        db_session,
        test_workspace.id,
        seeds=[("project", 501)],
        relations=["about_project"],
    )
    assert any(
        item["entity_kind"] == "memory"
        and str(item["entity_id"]) == str(mem.id)
        and item["direction"] == "in"
        and "iterative_scan" in (item.get("summary") or "")
        for item in inbound
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_card_import_emits_evidences_and_about_project_links(db_session, test_workspace):
    card_payload = {
        "card_id": f"card-{uuid4().hex[:8]}",
        "schema_version": "project-card.v1",
        "phase": "fast",
        "generated_at": "2026-12-10T00:00:00Z",
        "repo": {
            "name": "rag-engine",
            "commit_sha": "abc1234",
            "branch": "main",
            "languages": ["Python"],
            "file_count": 24,
            "symbol_count": 120,
        },
        "summary": "Hybrid RAG service with iterative HNSW scan and reranker.",
        "modules": [
            {
                "key": "retriever",
                "name": "Hybrid Retriever",
                "purpose": "BM25 + pgvector HNSW recall",
                "paths": ["app/rag/retriever.py"],
                "dependencies": ["pgvector"],
            }
        ],
        "decisions": [
            {
                "title": "Enable HNSW iterative_scan for filtered queries",
                "rationale": "Avoid empty recall under selective workspace filters.",
                "tradeoff": "Slight tail latency increase at 95th percentile.",
                "citations": [
                    {
                        "path": "app/rag/retriever.py",
                        "line_start": 10,
                        "line_end": 35,
                        "excerpt": "SET LOCAL hnsw.iterative_scan = 'relaxed_order'",
                    }
                ],
                "provenance": "repository_observation",
            }
        ],
        "weak_points": [
            {
                "claim": "Zero cold-start fallback if vector index corrupts",
                "kind": "CODE_OBSERVED",
                "followups": ["如何兜底？"],
                "evidence": [],
                "provenance": "repository_observation",
            }
        ],
        "coverage": {
            "dimensions": [{"dimension": "architecture", "status": "code_evidenced", "evidence_count": 1, "notes": "ok"}],
            "score": 0.85,
            "gaps": [],
        },
        "answerability": {"question_count": 10, "answerable_count": 9, "rate": 0.9, "target_rate": 0.9, "passed": True, "gaps": []},
        "authorship": {
            "available": True,
            "author_filter": "dev",
            "total_commits": 10,
            "matching_commits": 9,
            "commit_share": 0.9,
            "blame_lines_total": 400,
            "blame_lines_authored": 360,
            "blame_share": 0.9,
            "primary_paths": ["app/rag/retriever.py"],
            "contributors": [{"author": "dev", "commits": 9}],
            "provenance": "repository_observation",
        },
        "risks": [],
        "redaction_report": {
            "secrets_redacted_count": 0,
            "patterns_matched": [],
            "excerpts_included": 1,
            "max_excerpt_lines": 12,
            "byte_size": 1200,
        },
        "provenance": "repository_observation",
    }

    res = await import_project_card(db_session, test_workspace, card_payload)
    card_row_id = str(res["id"])
    project_id = str(res["project_id"])
    assert res["imported_memories_count"] >= 1

    links = (
        await db_session.scalars(
            select(KnowledgeLink).where(
                KnowledgeLink.workspace_id == test_workspace.id,
                KnowledgeLink.src_kind == "project_card",
                KnowledgeLink.src_id == card_row_id,
            )
        )
    ).all()
    assert any(
        link.relation == "about_project" and link.dst_kind == "project" and link.dst_id == project_id
        for link in links
    )
    assert any(link.relation == "evidences" and link.dst_kind == "memory" for link in links)

    # Idempotent re-import must not duplicate edges.
    await import_project_card(db_session, test_workspace, card_payload)
    links_after = (
        await db_session.scalars(
            select(KnowledgeLink).where(
                KnowledgeLink.workspace_id == test_workspace.id,
                KnowledgeLink.src_kind == "project_card",
                KnowledgeLink.src_id == card_row_id,
            )
        )
    ).all()
    assert len(links_after) == len(links)


@pytest.mark.asyncio
async def test_rag_hybrid_expands_one_hop_knowledge_links(db_session, test_workspace, monkeypatch, request):
    from app.ai.rag.providers import reset_default_rag_providers

    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.delenv("RAG_EMBEDDING_API_KEY", raising=False)
    monkeypatch.delenv("RAG_EMBEDDING_BASE_URL", raising=False)
    reset_default_rag_providers()
    request.addfinalizer(reset_default_rag_providers)
    proj = Project(
        workspace_id=test_workspace.id,
        name="TwinSearchProject",
        repo_url="https://github.com/test/twin-search",
        owner="test",
        repo="twin-search",
        status="active",
    )
    db_session.add(proj)
    await db_session.flush()

    q = Question(
        short_code=f"Q-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        title="HNSW iterative_scan 为什么能解决过滤后零召回？",
        qtype="open",
        topic="rag",
        difficulty=2,
        source_type="user",
        tags=["hnsw", "pgvector"],
    )
    db_session.add(q)
    await db_session.flush()

    mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="生产压测中 P99 延迟因 iterative_scan 从 18ms 升至 24ms，但召回率从 42% 恢复到 96%。",
        tier="long_term",
        status="ACTIVE",
        source="user_statement",
        meta={"project_id": proj.id},
    )
    db_session.add(mem)
    await db_session.flush()

    await link_entities(
        db_session,
        test_workspace.id,
        "question",
        q.id,
        "memory",
        mem.id,
        "evidences",
        provenance="project_intake",
        confidence=0.95,
    )
    await db_session.commit()
    await sync_workspace_library_chunks(db_session, test_workspace.id)

    out = await retrieve_library_hybrid(
        db_session,
        test_workspace.id,
        "HNSW iterative_scan 过滤零召回",
        terms=["hnsw", "iterative_scan"],
        skill_ids=set(),
    )
    linked = out.get("linked_context") or []
    assert any(
        item.get("relation") == "evidences"
        and item.get("provenance") == "project_intake"
        and item.get("entity_kind") == "memory"
        and "96%" in (item.get("summary") or "")
        for item in linked
    )
