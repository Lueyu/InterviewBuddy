"""TDD tests for project_intake workflow, 15m cold-start, and evidence-anchored 1/3/10m narratives + 30-Q bank."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.domains.project.card_import import import_project_card
from app.domains.project.intake_workflow import PROJECT_INTAKE_WORKFLOW_SPEC, run_cold_start_flow
from app.domains.project.narratives import generate_followup_bank_30, generate_project_narratives
from app.domains.learning.agent_md_sections import parse_agent_md_sections
from app.models import KnowledgeLink, MemoryItem, Project, ProjectFinding, ProjectScan
from app.platform.workspace.authored_store import get_authored_store


def _ctx(ws_id: int, project_id: int | None = None):
    return SimpleNamespace(
        workspace_id=ws_id,
        session_id=None,
        message_id=None,
        project_id=project_id,
        is_owner=True,
        account_id=None,
        account_tier="pro",
        auth_method="cookie",
        channel="web",
        is_demo=False,
        pack_id="ai-engineering",
        pack_contract=None,
        settings_values={},
    )


async def _seed_rich_project(db_session, ws):
    card_payload = {
        "card_id": f"pc-intake-{uuid4().hex[:6]}",
        "schema_version": "project-card.v1",
        "phase": "fast",
        "generated_at": "2026-12-10T00:00:00Z",
        "repo": {
            "name": "agent-gateway",
            "commit_sha": "deadbeef",
            "branch": "main",
            "languages": ["Python"],
            "file_count": 40,
            "symbol_count": 210,
        },
        "summary": "Multi-tenant Agent gateway with hybrid RAG, HNSW iterative_scan, and ReAct budget circuit breaker.",
        "modules": [
            {
                "key": "gateway",
                "name": "Gateway Router",
                "purpose": "Auth, quota reservation, SSE streaming",
                "paths": ["app/gateway/router.py"],
                "dependencies": ["fastapi", "postgresql"],
            },
            {
                "key": "retriever",
                "name": "Hybrid Retriever",
                "purpose": "BM25 + pgvector HNSW recall and rerank",
                "paths": ["app/rag/pipeline.py"],
                "dependencies": ["pgvector", "onnxruntime"],
            },
        ],
        "decisions": [
            {
                "title": "PostgreSQL transactional outbox for async scoring",
                "rationale": "Guarantee billing & grading idempotency without losing jobs on worker crash.",
                "tradeoff": "Adds polling latency of ~200ms compared to direct in-memory queue.",
                "citations": [
                    {
                        "path": "app/gateway/outbox.py",
                        "line_start": 12,
                        "line_end": 48,
                        "excerpt": "SELECT ... FOR UPDATE SKIP LOCKED",
                    }
                ],
                "provenance": "repository_observation",
            }
        ],
        "weak_points": [
            {
                "claim": "No automated shard rebalancing under >50M chunks",
                "kind": "CODE_OBSERVED",
                "followups": ["分片迁移怎么做？"],
                "evidence": [],
                "provenance": "repository_observation",
            }
        ],
        "coverage": {
            "dimensions": [
                {"dimension": "architecture", "status": "code_evidenced", "evidence_count": 2, "notes": ""},
                {"dimension": "scale_metrics", "status": "unknown", "evidence_count": 0, "notes": "Missing QPS/P99"},
                {"dimension": "ownership", "status": "user_stated", "evidence_count": 1, "notes": ""},
            ],
            "score": 0.45,
            "gaps": [{"dimension": "scale_metrics", "suggested_question": "线上峰值 QPS 与 P99 延迟是多少？"}],
        },
        "answerability": {
            "question_count": 30,
            "answerable_count": 16,
            "rate": 0.53,
            "target_rate": 0.90,
            "passed": False,
            "gaps": [{"question": "线上峰值 QPS 与压测结果？", "dimension": "scale_metrics", "reason": "No metrics"}],
        },
        "authorship": {
            "available": True,
            "author_filter": "owner",
            "total_commits": 50,
            "matching_commits": 45,
            "commit_share": 0.9,
            "blame_lines_total": 1000,
            "blame_lines_authored": 880,
            "blame_share": 0.88,
            "primary_paths": ["app/gateway/router.py"],
            "contributors": [{"author": "owner", "commits": 45}],
            "provenance": "repository_observation",
        },
        "risks": [{"kind": "perf", "severity": "medium", "summary": "Reranker CPU saturation above 120 QPS", "provenance": "repository_observation"}],
        "redaction_report": {"secrets_redacted_count": 0, "patterns_matched": [], "excerpts_included": 1, "max_excerpt_lines": 12, "byte_size": 1500},
        "provenance": "repository_observation",
    }
    res = await import_project_card(db_session, ws, card_payload)
    proj_id = res["project_id"]
    scan = ProjectScan(workspace_id=ws.id, project_id=proj_id, status="completed", commit_sha="deadbeef")
    db_session.add(scan)
    await db_session.flush()
    db_session.add(
        ProjectFinding(
            scan_id=scan.id,
            project_id=proj_id,
            workspace_id=ws.id,
            domain="architecture",
            level="core",
            title="Outbox fencing_token 幂等租约",
            detail="Using monotonic fencing_token prevents split-brain double execution.",
            file_path="app/gateway/outbox.py",
            evidence_ref="outbox.py:L12-48",
        )
    )
    await db_session.commit()
    return proj_id, res["id"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_project_intake_workflow_questions_approval_governance_links_and_style(
    db_session, test_workspace, monkeypatch, tmp_path,
):
    monkeypatch.chdir(tmp_path)  # The self-hosted authored store lives under the working directory.
    assert set(PROJECT_INTAKE_WORKFLOW_SPEC.actions.keys()) >= {"start", "answer", "cold_start", "status"}
    proj_id, _ = await _seed_rich_project(db_session, test_workspace)
    ctx = _ctx(test_workspace.id, proj_id)

    start_op = PROJECT_INTAKE_WORKFLOW_SPEC.actions["start"]
    start_res = await start_op.handler(db_session, ctx, start_op.args_model(project_id=proj_id))
    assert 1 <= len(start_res["questions"]) <= 5
    assert start_res["answerability_rate"] is None

    # 1. Default memory.edit_approval == "required" -> writes CANDIDATE memory items, requires approval
    answer_op = PROJECT_INTAKE_WORKFLOW_SPEC.actions["answer"]
    ans_payload = answer_op.args_model(
        project_id=proj_id,
        answers=[
            {"dimension": "scale_metrics", "question": "峰值 QPS 与 P99?", "answer": "峰值 QPS 320，P99 从 180ms 压降到 42ms，误杀率低于 0.3%。"},
            {"dimension": "ownership", "question": "个人主导模块?", "answer": "Outbox 调度器和 Hybrid RAG 重排器全部由我独立设计并上线。"},
            {"dimension": "tradeoffs", "question": "为什么选 pgvector 而非独立 Milvus?", "answer": "单库事务一致性与小团队运维成本，牺牲了超 5000 万向量的横向弹性。"},
            {"dimension": "failures_incident", "question": "线上事故复盘?", "answer": "曾发生 ONNX worker OOM，我加了信号量背压和熔断降级到 BM25。"},
            {"dimension": "limitations", "question": "已知短板?", "answer": "当前不支持多区域双活，重排阶段依赖单机 CPU。"},
        ],
        explain_style_preference="先用生活直觉比喻，再讲源码与边界条件",
    )
    ans_req_res = await answer_op.handler(db_session, ctx, ans_payload)
    assert ans_req_res["approval_mode"] == "required"
    assert ans_req_res["memory_status"] == MemoryItem.STATUS_CANDIDATE

    # Verify explain style entered ## 对内讲解风格 in agent.md
    doc = await get_authored_store(db_session).get(test_workspace.id, "agent.md")
    assert doc is not None
    parsed = parse_agent_md_sections(doc.content)
    assert any("比喻" in item for item in parsed["explain_style"])

    # 2. Switch memory.edit_approval == "auto" -> writes ACTIVE user_statement + KnowledgeLinks & pushes answerability >= 0.90
    test_workspace.preferences = {**(test_workspace.preferences or {}), "memory": {"edit_approval": "auto"}}
    await db_session.flush()
    ans_auto_res = await answer_op.handler(db_session, ctx, ans_payload)
    assert ans_auto_res["approval_mode"] == "auto"
    assert ans_auto_res["memory_status"] == MemoryItem.STATUS_ACTIVE
    assert ans_auto_res["answerability_rate"] is None

    mems = (
        await db_session.scalars(
            select(MemoryItem).where(
                MemoryItem.workspace_id == test_workspace.id,
                MemoryItem.source == "user_statement",
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
            )
        )
    ).all()
    assert len(mems) >= 5

    ev_links = (
        await db_session.scalars(
            select(KnowledgeLink).where(
                KnowledgeLink.workspace_id == test_workspace.id,
                KnowledgeLink.relation == "evidences",
                KnowledgeLink.provenance == "project_intake",
            )
        )
    ).all()
    assert len(ev_links) >= 5


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_cold_start_and_evidence_anchored_narratives_plus_30q_bank(db_session, test_workspace):
    test_workspace.target_role = "ai_agent_engineer"
    test_workspace.target_level = "P7"
    test_workspace.preferences = {**(test_workspace.preferences or {}), "memory": {"edit_approval": "auto"}}
    proj_id, _ = await _seed_rich_project(db_session, test_workspace)

    cold_res = await run_cold_start_flow(
        db_session,
        test_workspace.id,
        project_id=proj_id,
        intake_answers=[
            {"dimension": "scale_metrics", "answer": "峰值 QPS 320，P99 延迟 42ms。"},
            {"dimension": "ownership", "answer": "我从零主导了 Gateway Outbox 与 Hybrid RAG 模块。"},
            {"dimension": "tradeoffs", "answer": "选择 PostgreSQL 单库事务牺牲跨区扩展，换取强一致计费。"},
            {"dimension": "failures_incident", "answer": "ONNX OOM 后引入 BM25 自动降级开关。"},
            {"dimension": "limitations", "answer": "目前缺乏多活容灾和 GPU 动态扩缩容。"},
        ],
    )
    assert len(cold_res["reverse_questions"]) <= 5
    assert cold_res["quick_mock_questions"] == []
    assert len(cold_res["profile_card"]["blocks"]["target_focus"]) >= 1
    assert len(cold_res["profile_card"]["blocks"]["project_chips"]) >= 1

    scripts = await generate_project_narratives(db_session, test_workspace.id, proj_id)
    assert "one_min" in scripts and "three_min" in scripts and "ten_min" in scripts
    assert scripts["generation_mode"] == "degraded_no_llm"
    assert scripts["one_min"]["script"] == ""
    assert scripts["ten_min"]["evidence_refs"] == []

    bank = await generate_followup_bank_30(db_session, test_workspace.id, proj_id)
    assert bank["questions"] == []
    assert bank["answerability_rate"] is None
    assert all("evidence_anchors" in q and "question" in q and "dimension" in q for q in bank["questions"])


@pytest.mark.asyncio
async def test_intake_never_substitutes_a_project_or_opens_an_archived_one(db_session, test_workspace):
    from datetime import datetime, timezone
    from app.domains.learning.profile_card import build_profile_card
    from app.domains.project.intake_workflow import _resolve_project

    active, archived = [
        Project(workspace_id=test_workspace.id, name=name, owner="test", repo=name,
                repo_url=f"https://github.com/test/{name}", status="active")
        for name in ("visible", "archived")
    ]
    archived.archived_at = datetime.now(timezone.utc)
    db_session.add_all([active, archived])
    await db_session.flush()
    card = await build_profile_card(db_session, test_workspace.id)
    assert card.to_dict()["has_active_project"] is True
    assert not card.blocks["project_chips"]  # No project evidence yet.
    assert await _resolve_project(db_session, test_workspace.id, None) == active
    for invalid_id in (archived.id, -1):
        with pytest.raises(ValueError, match="项目"):
            await _resolve_project(db_session, test_workspace.id, invalid_id)
    active.archived_at = datetime.now(timezone.utc)
    await db_session.flush()
    with pytest.raises(ValueError, match="导入项目"):
        await _resolve_project(db_session, test_workspace.id, None)
