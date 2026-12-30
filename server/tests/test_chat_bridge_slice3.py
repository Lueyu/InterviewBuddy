"""Slice 3 regressions: commute_podcast, knowledge_doc ops, Dreaming/noise cleanup, twin ops, project narratives, voice_mock."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.ai.harness.loop.react_executor import _is_in_place_live_effect
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools import get_study_chat_native_tools
from app.ai.harness.tools.generic.navigate_tool import UiNavigateArgs, ui_navigate_tool
from app.ai.harness.tools.generic.resource_tools import (
    GetResourceArgs,
    ProposeResourceChangeArgs,
    QueryResourcesArgs,
    get_resource_tool,
    propose_resource_change_tool,
    query_resources_tool,
)
from app.ai.harness.tools.generic.search_links import (
    build_knowledge_doc_url,
    build_podcast_url,
    build_voice_companion_url,
    build_voice_mock_report_url,
)
from app.ai.harness.tools.generic.settings_tools import GetSettingsArgs, get_settings_tool
from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.rag.knowledge_indexer import ingest_knowledge_document_bytes
from app.domains.config_control.audit import undo_config_audit
from app.domains.learning import dream_cleanup_ops
from app.domains.learning.dream_cleanup_ops import (
    cleanup_noise_op,
    correct_fact_op,
    dismiss_habit_op,
    undo_cleanup_noise_op,
    undo_correct_fact_op,
    undo_dismiss_habit_op,
)
from app.domains.podcast.plugin_ops import delete_commute_podcast_handler
from app.domains.study.knowledge_doc_ops import delete_knowledge_doc_op
from app.domains.study.voice_mock_ops import undo_voice_mock_retest_batch_wf
from app.models import (
    ConfigAuditLog,
    Exam,
    KnowledgeDocument,
    LearningTask,
    MemoryItem,
    Project,
    Question,
    StudySession,
    ToolInvocation,
    Workspace,
)
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastSource
from app.models.question import SOURCE_PRIVATE


def _ctx(
    ws_id: int,
    *,
    is_owner: bool = True,
    account_tier: str = "standard",
    is_demo: bool = False,
    session_id: int | None = None,
) -> AgentToolContext:
    return AgentToolContext(
        workspace_id=ws_id,
        session_id=session_id,
        is_owner=is_owner,
        account_tier=account_tier,
        is_demo=is_demo,
    )


async def _seed_episode(
    db_session,
    ws: Workspace,
    *,
    status: EpisodeStatus = EpisodeStatus.READY,
    expired: bool = False,
    title: str = "RAG 混合检索通勤复盘",
) -> PodcastEpisode:
    q = Question(
        workspace_id=ws.id,
        short_code=f"POD-{uuid4().hex[:8]}",
        title=title,
        qtype="open",
        topic="rag",
        source_type=SOURCE_PRIVATE,
        answer_html="<p>RRF 只依赖排名倒数融合 BM25 与向量检索。</p>",
    )
    db_session.add(q)
    await db_session.flush()
    src = PodcastSource(
        workspace_id=ws.id,
        question_id=q.id,
        question_code=q.short_code,
        title=title,
        topic="rag",
        source_type=SOURCE_PRIVATE,
        answer=q.answer_html,
        version=uuid4().hex * 2,
        series=False,
        language="zh",
    )
    db_session.add(src)
    await db_session.flush()
    now = datetime.now(timezone.utc)
    ep = PodcastEpisode(
        source_id=src.id,
        workspace_id=ws.id,
        part=1,
        title=title,
        status=status,
        script="欢迎收听本期复盘讲稿。",
        audio_object_key=f"podcasts/{ws.id}/{uuid4().hex}.mp3" if status == EpisodeStatus.READY else None,
        audio_expires_at=(now - timedelta(days=1)) if expired else (now + timedelta(days=20)),
        duration_seconds=185.0 if status == EpisodeStatus.READY else 0.0,
        position_seconds=12.0 if status == EpisodeStatus.READY else 0.0,
    )
    db_session.add(ep)
    await db_session.flush()
    return ep


def test_slice3_tool_surface_and_search_links() -> None:
    ensure_plugins_bootstrapped()
    tools = get_study_chat_native_tools()
    assert len(tools) <= 19
    assert build_podcast_url(7) == "/library/podcasts?episode=7"
    assert build_podcast_url(None) == "/library/podcasts"
    assert build_knowledge_doc_url(19) == "/library/materials?doc=19"
    assert build_voice_companion_url("RAG 混合检索", from_session_id=42) == "/voice?topic=RAG%20%E6%B7%B7%E5%90%88%E6%A3%80%E7%B4%A2&from=/chat/42"
    assert build_voice_mock_report_url(15) == "/chat/15"
    assert build_voice_mock_report_url(None) == "/twin"


def test_in_place_live_effect_play_podcast_validation() -> None:
    assert _is_in_place_live_effect({"type": "play_podcast", "episode_id": 5}, session_id=1) is True
    assert _is_in_place_live_effect({"type": "play_podcast", "episode_id": "12"}, session_id=1) is True
    assert _is_in_place_live_effect({"type": "play_podcast", "episode_id": 0}, session_id=1) is False
    assert _is_in_place_live_effect({"type": "play_podcast", "episode_id": -3}, session_id=1) is False
    assert _is_in_place_live_effect({"type": "play_podcast", "episode_id": True}, session_id=1) is False
    assert _is_in_place_live_effect({"type": "play_podcast", "episode_id": "abc"}, session_id=1) is False
    assert _is_in_place_live_effect({"type": "play_podcast"}, session_id=1) is False


@pytest.mark.asyncio
async def test_commute_podcast_status_play_delete(db_session, test_workspace) -> None:
    ensure_plugins_bootstrapped()
    other_ws = Workspace(slug=f"other-{uuid4().hex[:6]}", name="Other", target_role="AI", target_level="P6")
    db_session.add(other_ws)
    await db_session.flush()

    ready_ep = await _seed_episode(db_session, test_workspace, status=EpisodeStatus.READY)
    draft_ep = await _seed_episode(db_session, test_workspace, status=EpisodeStatus.DRAFT, title="草稿播客")
    expired_ep = await _seed_episode(db_session, test_workspace, status=EpisodeStatus.READY, expired=True, title="过期播客")
    foreign_ep = await _seed_episode(db_session, other_ws, status=EpisodeStatus.READY, title="他人播客")
    ctx = _ctx(test_workspace.id)

    st = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="commute_podcast", action="status", params={"episode_id": ready_ep.id})
    )
    assert st["ok"] is True and st["audio_ready"] is True and st["url"] == f"/library/podcasts?episode={ready_ep.id}"

    played = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="commute_podcast", action="play", params={"episode_id": ready_ep.id})
    )
    assert played["ok"] is True
    assert played["_client_effects"] == [{"type": "play_podcast", "episode_id": ready_ep.id}]
    assert played["url"] == f"/library/podcasts?episode={ready_ep.id}"

    for bad_ep, expected_code in (
        (draft_ep, "PODCAST_NOT_READY"),
        (expired_ep, "PODCAST_AUDIO_EXPIRED"),
        (foreign_ep, "EPISODE_NOT_FOUND"),
    ):
        bad = await run_workflow_tool(
            db_session, ctx, RunWorkflowArgs(workflow="commute_podcast", action="play", params={"episode_id": bad_ep.id})
        )
        assert bad["ok"] is False and bad["error_code"] == expected_code
        assert "_client_effects" not in bad

    # Delete on foreign episode fails closed with NO pending approval card
    foreign_del = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="commute_podcast", op="delete", params={"episode_id": foreign_ep.id})
    )
    assert foreign_del["ok"] is False and foreign_del["error_code"] == "EPISODE_NOT_FOUND"

    # Delete on owned episode requires T2 HITL approval (no immediate deletion)
    prop = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="commute_podcast", op="delete", params={"episode_id": draft_ep.id})
    )
    assert prop["status"] == "pending_approval"
    assert await db_session.get(PodcastEpisode, draft_ep.id) is not None

    # Approved handler deletes episode & orphaned source without committing prematurely
    src_id = draft_ep.source_id
    del_res = await delete_commute_podcast_handler(db_session, ctx, {"episode_id": draft_ep.id})
    assert del_res["ok"] is True and del_res["deleted"] is True and del_res["undo_supported"] is False
    assert await db_session.get(PodcastEpisode, draft_ep.id) is None
    assert await db_session.get(PodcastSource, src_id) is None


@pytest.mark.asyncio
async def test_knowledge_doc_diagnostics_role_split_retry_and_delete(db_session, test_workspace) -> None:
    ensure_plugins_bootstrapped()
    std_ctx = _ctx(test_workspace.id, is_owner=False, account_tier="standard")
    dev_ctx = _ctx(test_workspace.id, is_owner=False, account_tier="developer")

    ready_doc = await ingest_knowledge_document_bytes(
        db_session,
        workspace_id=test_workspace.id,
        file_name="rag-notes.md",
        raw_bytes="# RAG\n\nBM25 + pgvector HNSW RRF 融合策略说明。".encode("utf-8"),
        title="RAG 笔记",
    )
    failed_empty = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="空失败文档",
        file_name="broken.pdf",
        file_suffix=".pdf",
        file_size_bytes=120,
        raw_sha256="a" * 64,
        parsed_markdown="",
        status=KnowledgeDocument.STATUS_FAILED,
        error_code="pdf_corrupt",
        error_message="文件损坏无法解析。",
    )
    db_session.add(failed_empty)
    await db_session.flush()

    std_diag = await get_resource_tool(
        db_session, std_ctx, GetResourceArgs(kind="knowledge_doc", id=f"{failed_empty.id}?diagnostics=1")
    )
    assert std_diag["ok"] is True
    item = std_diag["item"]
    assert item["diagnostics_scope"] == "summary"
    assert item["status"] == KnowledgeDocument.STATUS_FAILED
    assert item["can_retry"] is False
    assert "debug" not in item and "raw_sha256" not in item and "fencing_token" not in item and "error_code" not in item

    dev_diag = await get_resource_tool(
        db_session, dev_ctx, GetResourceArgs(kind="knowledge_doc", id=f"{failed_empty.id}?diagnostics=1")
    )
    assert dev_diag["ok"] is True
    assert dev_diag["item"]["diagnostics_scope"] == "developer"
    assert dev_diag["item"]["debug"]["error_code"] == "pdf_corrupt"
    assert "fencing_token" in dev_diag["item"]["debug"]

    # Retry empty-markdown doc fails closed
    bad_retry = await propose_resource_change_tool(
        db_session, std_ctx, ProposeResourceChangeArgs(kind="knowledge_doc", op="retry", params={"document_id": failed_empty.id})
    )
    assert bad_retry["ok"] is False and bad_retry["error_code"] == "REUPLOAD_REQUIRED"

    # Retry parsed doc succeeds
    ok_retry = await propose_resource_change_tool(
        db_session, std_ctx, ProposeResourceChangeArgs(kind="knowledge_doc", op="retry", params={"document_id": ready_doc.id})
    )
    assert ok_retry["ok"] is True and ok_retry["doc_status"] == KnowledgeDocument.STATUS_READY

    # Delete requires T2 approval card
    del_prop = await propose_resource_change_tool(
        db_session, std_ctx, ProposeResourceChangeArgs(kind="knowledge_doc", op="delete", params={"document_id": ready_doc.id})
    )
    assert del_prop["status"] == "pending_approval"
    assert await db_session.get(KnowledgeDocument, ready_doc.id) is not None

    del_res = await delete_knowledge_doc_op(db_session, std_ctx, {"document_id": ready_doc.id})
    assert del_res["ok"] is True and del_res["deleted"] is True
    assert await db_session.get(KnowledgeDocument, ready_doc.id) is None


@pytest.mark.asyncio
async def test_dream_report_fail_closed_gates_and_noise_cleanup_undo(monkeypatch, db_session, test_workspace) -> None:
    ensure_plugins_bootstrapped()
    ctx = _ctx(test_workspace.id, is_owner=True)

    # Read dream_report via both standalone ResourceKind and memory view filter
    r1 = await query_resources_tool(db_session, ctx, QueryResourcesArgs(kind="dream_report"))
    r2 = await query_resources_tool(db_session, ctx, QueryResourcesArgs(kind="memory", filters={"view": "dream_report"}))
    assert r1["ok"] is True and r2["ok"] is True and r1["items"][0]["status"] == "empty"

    # Gate 1: force=False when disabled/frozen -> DREAMING_DISABLED (no approval card!)
    g_dis = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="memory", op="run_dream", params={"force": False})
    )
    assert g_dis["ok"] is False and g_dis["error_code"] == "DREAMING_DISABLED"

    # Gate 2: Demo workspace -> DEMO_READ_ONLY
    demo_ctx = _ctx(test_workspace.id, is_owner=True, is_demo=True)
    monkeypatch.setattr(dream_cleanup_ops, "check_dream_eligibility", AsyncMock(return_value=(False, "DEMO_READ_ONLY", {})))
    g_demo = await propose_resource_change_tool(
        db_session, demo_ctx, ProposeResourceChangeArgs(kind="memory", op="run_dream", params={"force": True})
    )
    assert g_demo["ok"] is False and g_demo["error_code"] in ("DEMO_READ_ONLY", "POLICY_DENIED")

    # Gate 3: BYOK required -> BYOK_REQUIRED (no approval card!)
    monkeypatch.setattr(dream_cleanup_ops, "check_dream_eligibility", AsyncMock(return_value=(False, "BYOK_REQUIRED", {})))
    g_byok = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="memory", op="run_dream", params={"force": True})
    )
    assert g_byok["ok"] is False and g_byok["error_code"] == "BYOK_REQUIRED"

    # Gate 4: Eligible -> creates T2 HITL approval card
    monkeypatch.setattr(
        dream_cleanup_ops,
        "check_dream_eligibility",
        AsyncMock(return_value=(True, None, {"nightly_token_budget": 100_000})),
    )
    g_ok = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="memory", op="run_dream", params={"force": True})
    )
    assert g_ok["status"] == "pending_approval"
    inv = await db_session.get(ToolInvocation, g_ok["invocation_id"])
    assert inv is not None and inv.status == ToolInvocation.STATUS_PENDING

    # Noise cleanup: empty workspace -> NO_NOISE_MEMORIES (no bogus card)
    empty_clean = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="memory", op="cleanup_noise", params={})
    )
    assert empty_clean["ok"] is False and empty_clean["error_code"] == "NO_NOISE_MEMORIES"

    # Seed protected user memory + legacy noise memory
    user_mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="CareerGoal",
        tier=MemoryItem.TIER_CORE,
        content="目标上海 AI Agent 社招工程师岗位",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
    )
    noise_mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="EpisodicNote",
        tier=MemoryItem.TIER_SHORT_TERM,
        content="",
        source="AI_AUTO",
        status=MemoryItem.STATUS_ACTIVE,
    )
    db_session.add_all([user_mem, noise_mem])
    await db_session.flush()

    preview = await query_resources_tool(
        db_session, ctx, QueryResourcesArgs(kind="memory", filters={"view": "noise_preview"})
    )
    preview_ids = {item["id"] for item in preview["items"]}
    assert noise_mem.id in preview_ids and user_mem.id not in preview_ids

    clean_res = await cleanup_noise_op(db_session, ctx, {"ids": [noise_mem.id, user_mem.id]})
    assert clean_res["ok"] is True and clean_res["archived_ids"] == [noise_mem.id]
    await db_session.refresh(noise_mem)
    await db_session.refresh(user_mem)
    assert noise_mem.status == MemoryItem.STATUS_DISMISSED
    assert user_mem.status == MemoryItem.STATUS_ACTIVE

    await undo_cleanup_noise_op(db_session, ctx, clean_res["before"])
    await db_session.refresh(noise_mem)
    assert noise_mem.status == MemoryItem.STATUS_ACTIVE


@pytest.mark.asyncio
async def test_twin_fact_correct_habit_dismiss_and_project_narratives(monkeypatch, db_session, test_workspace) -> None:
    ensure_plugins_bootstrapped()
    ctx = _ctx(test_workspace.id, is_owner=True)

    fact = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        tier=MemoryItem.TIER_LONG_TERM,
        content="使用单库 SQLite 存储生产状态",
        source="AI_AUTO",
        status=MemoryItem.STATUS_ACTIVE,
    )
    habit = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Feedback",
        tier=MemoryItem.TIER_LONG_TERM,
        slot_key="delivery_habit:ramble",
        content="表达习惯[铺垫过长]",
        source="coach_observation",
        status=MemoryItem.STATUS_ACTIVE,
        meta={"category": "delivery_habit", "habit_id": "ramble", "label": "铺垫过长", "status": "ObservedOnce"},
    )
    proj = Project(
        workspace_id=test_workspace.id,
        name="InterviewBuddy",
        repo_url="https://github.com/Lueyu/InterviewBuddy",
        owner="Lueyu",
        repo="InterviewBuddy",
        status="INDEXED",
        meta={"description": "AI Agent 面试教练"},
    )
    db_session.add_all([fact, habit, proj])
    await db_session.flush()

    bad_secret = await correct_fact_op(
        db_session, ctx, {"memory_id": fact.id, "corrected_content": "sk-1234567890123456789012345678901234"}
    )
    assert bad_secret["ok"] is False and bad_secret["error_code"] == "SECRET_REJECTED"

    corr = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="memory",
            op="correct_fact",
            params={"memory_id": fact.id, "corrected_content": "使用 PostgreSQL + pgvector 存储生产状态"},
        ),
    )
    assert corr["ok"] is True and corr["provenance"] == "user_statement"
    await db_session.refresh(fact)
    assert fact.status == MemoryItem.STATUS_SUPERSEDED
    await undo_correct_fact_op(db_session, ctx, corr["before"])
    await db_session.refresh(fact)
    assert fact.status == MemoryItem.STATUS_ACTIVE

    # Dismiss habit creates EXACTLY ONE ConfigAuditLog row
    before_audits = len((await db_session.scalars(select(ConfigAuditLog).where(ConfigAuditLog.workspace_id == test_workspace.id))).all())
    dism = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="memory", op="dismiss_habit", params={"memory_id": habit.id})
    )
    assert dism["ok"] is True and dism["habit_status"] == MemoryItem.STATUS_DISMISSED
    after_audits = len((await db_session.scalars(select(ConfigAuditLog).where(ConfigAuditLog.workspace_id == test_workspace.id))).all())
    assert after_audits == before_audits + 1
    await undo_dismiss_habit_op(db_session, ctx, dism["before"])
    await db_session.refresh(habit)
    assert habit.status == MemoryItem.STATUS_ACTIVE

    # Project ?narratives=1 calls generate_project_narratives honestly
    from app.domains.project import narratives as narr_mod

    monkeypatch.setattr(
        narr_mod,
        "generate_project_narratives",
        AsyncMock(return_value={"project_id": proj.id, "generation_mode": "degraded_no_llm", "degraded": True, "one_min": {}, "three_min": {}, "ten_min": {}}),
    )
    p_res = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="project", id=f"{proj.id}?narratives=1"))
    assert p_res["ok"] is True and p_res["item"]["narratives"]["degraded"] is True


@pytest.mark.asyncio
async def test_voice_mock_report_retest_batch_and_standard_boundaries(db_session, test_workspace) -> None:
    ensure_plugins_bootstrapped()
    ctx = _ctx(test_workspace.id, is_owner=True)

    # Practice / degraded voice mock -> retest_batch MUST fail closed
    p_exam = Exam(
        workspace_id=test_workspace.id,
        title="语音练习场",
        kind=Exam.KIND_VOICE_MOCK,
        status=Exam.STATUS_COMPLETED,
        duration_minutes=15,
        total_points=0.0,
    )
    db_session.add(p_exam)
    await db_session.flush()
    p_sess = StudySession(
        workspace_id=test_workspace.id,
        title="语音练习场",
        active_mode="free",
        context={"voice_mock": {"status": Exam.STATUS_COMPLETED, "exam_id": p_exam.id}},
    )
    db_session.add(p_sess)
    await db_session.flush()

    rep = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="voice_mock", action="report", params={"session_id": p_sess.id})
    )
    assert rep["ok"] is True and rep["url"] == f"/chat/{p_sess.id}" and rep["battle_report"]["assessment_mode"] == "PRACTICE"

    blocked = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="voice_mock", action="retest_batch", params={"session_id": p_sess.id})
    )
    assert blocked["ok"] is False and blocked["error_code"] == "VOICE_MOCK_FORMAL_RETEST_FROZEN"

    # Real-LLM non-PRACTICE voice mock -> idempotent KIND_PRACTICE drill tasks (formal_retest=False)
    llm_exam = Exam(
        workspace_id=test_workspace.id,
        title="语音模拟评估",
        kind=Exam.KIND_VOICE_MOCK,
        status=Exam.STATUS_COMPLETED,
        duration_minutes=30,
        total_points=100.0,
        score=68.0,
        summary={
            "voice_battle_report": {
                "assessment_mode": "VOICE_MOCK",
                "generation_mode": "llm",
                "degraded": False,
                "overall_score": 68,
                "skill_assessments": [
                    {"skill_key": "rag_retrieval", "skill_name": "RAG 检索", "verdict": "WEAK", "gaps": ["缺 RRF 量化对比"]},
                ],
            }
        },
    )
    db_session.add(llm_exam)
    await db_session.flush()
    llm_sess = StudySession(
        workspace_id=test_workspace.id,
        title="语音模拟评估",
        active_mode="free",
        context={"voice_mock": {"status": Exam.STATUS_COMPLETED, "exam_id": llm_exam.id}},
    )
    db_session.add(llm_sess)
    await db_session.flush()

    batch1 = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="voice_mock", action="retest_batch", params={"session_id": llm_sess.id})
    )
    assert batch1["ok"] is True and batch1["formal_retest"] is False and len(batch1["created_task_ids"]) == 1
    batch2 = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="voice_mock", action="retest_batch", params={"session_id": llm_sess.id})
    )
    assert batch2["ok"] is True and len(batch2["created_task_ids"]) == 0 and batch2["reused_task_ids"] == batch1["created_task_ids"]
    await undo_voice_mock_retest_batch_wf(db_session, ctx, batch1["before"])
    assert await db_session.get(LearningTask, batch1["created_task_ids"][0]) is None

    # Standard role CANNOT navigate to /ops/*, /dev/telemetry, or /settings?tab=diagnostics
    std_ctx = _ctx(test_workspace.id, is_owner=False, account_tier="standard")
    for forbidden in ("/ops/metrics", "/dev/telemetry", "/settings?tab=diagnostics"):
        nav = await ui_navigate_tool(db_session, std_ctx, UiNavigateArgs(target=forbidden))
        assert nav["ok"] is False and "_client_effects" not in nav
    rag_get = await get_settings_tool(db_session, std_ctx, GetSettingsArgs(paths=["rag_settings"]))
    assert rag_get.get("values", {}).get("rag_settings") is None
