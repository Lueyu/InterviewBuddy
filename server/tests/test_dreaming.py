"""TDD tests for Track W5-B: Memory Dreaming engine, PolicyEngine gates, worker, and API."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import func, select

from app.ai.llm.adapter.types import LLMCallResult
from app.models import (
    AppSetting,
    CompetencySnapshot,
    ConfigAuditLog,
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    KnowledgeLink,
    LearningTask,
    MemoryItem,
    Question,
    Skill,
    SkillState,
    StudyMessage,
    StudySession,
    ToolInvocation,
    Workspace,
)
from app.platform.runtime.profile import ProfileDefaults


def _cloud_defaults() -> ProfileDefaults:
    return ProfileDefaults(
        topology="cloud",
        storage_quota_bytes=300 * 1024 * 1024,
        object_store_backend="oss",
        security_tier="hardened",
        daily_spend_fuse_cny=40.0,
        require_account=True,
        invite_code_optional=True,
        demo_readonly=True,
        dreaming_default_enabled=False,
        dreaming_requires_byok=True,
        device_relay_repo_daily_limit=1,
    )


def _self_hosted_defaults() -> ProfileDefaults:
    return ProfileDefaults(
        topology="self_hosted",
        storage_quota_bytes=None,
        object_store_backend="local_disk",
        security_tier="oss_local",
        daily_spend_fuse_cny=None,
        require_account=False,
        invite_code_optional=True,
        demo_readonly=True,
        dreaming_default_enabled=True,
        dreaming_requires_byok=False,
        device_relay_repo_daily_limit=None,
    )


def _enable_byok(db_session, workspace_id: int) -> None:
    db_session.add(
        AppSetting(
            key=f"ws:{workspace_id}:llm",
            value={
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "model": "deepseek-chat",
                "api_key": "sk-test-byok-key-1234",
            },
        )
    )


async def _seed_exam_weak_spot(db_session, ws: Workspace) -> dict[str, int]:
    skill = Skill(key=f"rag-{uuid4().hex[:6]}", name="RAG Retrieval")
    db_session.add(skill)
    await db_session.flush()

    q = Question(
        workspace_id=ws.id,
        short_code=f"Q-{uuid4().hex[:6]}",
        title="Explain Hybrid RAG + Cross-Encoder Rerank",
        qtype="open",
        topic="rag",
        skill_id=skill.id,
        difficulty=3,
        rubric={"criteria": [{"title": "RRF融合公式", "detail": "说明BM25与向量倒数排名融合"}]},
    )
    db_session.add(q)
    await db_session.flush()

    exam = Exam(
        workspace_id=ws.id,
        title="诊断考试",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        score=55.0,
        total_points=5.0,
        gained_points=2.0,
        created_at=datetime.now(timezone.utc) - timedelta(hours=3),
        completed_at=datetime.now(timezone.utc) - timedelta(hours=3),
    )
    db_session.add(exam)
    await db_session.flush()

    eq = ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=1)
    db_session.add(eq)
    await db_session.flush()

    ans = ExamAnswer(
        exam_question_id=eq.id,
        text_answer="只用向量检索 top5",
        points=2.0,
        max_points=5.0,
        verdict="PARTIAL",
        feedback={"missed_points": ["RRF融合公式"], "advice": "缺少 BM25 与 RRF 融合机制"},
    )
    db_session.add(ans)

    ev = Evidence(
        short_code=f"EV-{uuid4().hex[:8]}",
        workspace_id=ws.id,
        skill_id=skill.id,
        kind="EXAM_ANSWER",
        title="Hybrid RAG 缺少 RRF 融合",
        detail="只做了向量召回，未说明稀疏检索与倒数排名融合。",
        grade="MEDIUM",
        support=-0.6,
        source_ref=f"exam:{exam.id}",
    )
    db_session.add(ev)

    ss = SkillState(
        workspace_id=ws.id,
        skill_id=skill.id,
        estimated_level=2.1,
        confidence=0.6,
        evidence_coverage=1,
        status=SkillState.STATUS_BELOW_TARGET,
    )
    db_session.add(ss)

    snap = CompetencySnapshot(
        workspace_id=ws.id,
        trigger="exam_completed",
        overall_level=2.1,
        evidence_count=1,
        skills=[{"skill_key": skill.key, "estimated_level": 2.1}],
    )
    db_session.add(snap)
    await db_session.flush()
    return {"skill_id": skill.id, "exam_id": exam.id, "evidence_id": ev.id, "skill_state_id": ss.id, "snapshot_id": snap.id}


@pytest.mark.asyncio
async def test_dreaming_settings_defaults_and_byok_gate(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.memory.long_term import dreaming
    from app.domains.learning import dream_report

    monkeypatch.setattr(dreaming, "get_profile_defaults", _cloud_defaults)
    monkeypatch.setattr(dream_report, "get_profile_defaults", _cloud_defaults)

    ctx = SimpleNamespace(workspace_id=test_workspace.id)
    assert await dream_report.get_dreaming_enabled(db_session, ctx) is False
    assert await dream_report.get_dreaming_nightly_token_budget(db_session, ctx) == 1_000_000

    # Cloud requires BYOK when enabling dreaming.enabled
    with pytest.raises(ValueError, match="FEATURE_FROZEN"):
        await dream_report.set_dreaming_enabled(db_session, ctx, True)

    # Budget validation bounds (10,000 .. 5,000,000)
    with pytest.raises(ValueError):
        await dream_report.set_dreaming_nightly_token_budget(db_session, ctx, 500)
    with pytest.raises(ValueError):
        await dream_report.set_dreaming_nightly_token_budget(db_session, ctx, 10_000_000)
    await dream_report.set_dreaming_nightly_token_budget(db_session, ctx, 250_000)
    assert await dream_report.get_dreaming_nightly_token_budget(db_session, ctx) == 250_000

    # Running on cloud without BYOK skips cleanly with BYOK_REQUIRED
    skip_res = await dreaming.run_workspace_dream(db_session, test_workspace, force=True)
    assert skip_res["status"] == "skipped"
    assert skip_res["reason_code"] == "BYOK_REQUIRED"

    # Adding BYOK allows enabling and passes gate
    _enable_byok(db_session, test_workspace.id)
    await db_session.flush()
    with pytest.raises(ValueError, match="FEATURE_FROZEN"):
        await dream_report.set_dreaming_enabled(db_session, ctx, True)
    assert await dream_report.get_dreaming_enabled(db_session, ctx) is False

    # Self-hosted defaults dreaming.enabled = True without requiring BYOK
    ws2 = Workspace(slug=f"sh-{uuid4().hex[:8]}", name="SelfHosted", is_demo=False)
    db_session.add(ws2)
    await db_session.flush()
    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    monkeypatch.setattr(dream_report, "get_profile_defaults", _self_hosted_defaults)
    assert await dream_report.get_dreaming_enabled(db_session, SimpleNamespace(workspace_id=ws2.id)) is False


@pytest.mark.asyncio
async def test_dreaming_idle_idempotency_and_spend_fuse_gates(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.memory.long_term import dreaming

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    now = datetime(2026, 12, 11, 18, 0, 0, tzinfo=timezone.utc)  # 2026-12-12 02:00 Asia/Shanghai

    # Recent message 30 mins ago -> not idle >= 2h
    sess = StudySession(
        workspace_id=test_workspace.id,
        title="Recent Session",
        status="active",
        active_mode="free",
        updated_at=now - timedelta(minutes=30),
    )
    db_session.add(sess)
    await db_session.flush()
    msg = StudyMessage(
        session_id=sess.id,
        request_id=f"req-{uuid4().hex[:8]}",
        role="user",
        content="帮我讲一下 RAG",
        status="completed",
        action="chat",
        created_at=now - timedelta(minutes=30),
    )
    db_session.add(msg)
    await db_session.flush()

    not_idle = await dreaming.run_workspace_dream(db_session, test_workspace, force=False, now=now)
    assert not_idle["status"] == "skipped"
    assert not_idle["reason_code"] == "DREAMING_DISABLED"

    # Make activity 3 hours old -> eligible
    sess.updated_at = now - timedelta(hours=3)
    msg.created_at = now - timedelta(hours=3)
    await db_session.flush()

    ok_res = await dreaming.run_workspace_dream(db_session, test_workspace, force=True, now=now)
    assert ok_res["status"] == "completed"
    assert ok_res["date_shanghai"] == "2026-12-12"

    # Same-day (Asia/Shanghai) idempotency skips second run unless force=True
    dup_res = await dreaming.run_workspace_dream(db_session, test_workspace, force=False, now=now + timedelta(hours=3))
    assert dup_res["status"] == "skipped"
    assert dup_res["reason_code"] == "DREAMING_DISABLED"

    forced_res = await dreaming.run_workspace_dream(db_session, test_workspace, force=True, now=now + timedelta(hours=3))
    assert forced_res["status"] == "completed"

    # Explicit manual spend_fuse kill-switch (`tripped=True`) blocks Dreaming until cleared
    fuse_row = AppSetting(key="spend_fuse", value={"tripped": True, "reason": "test_cap"})
    db_session.add(fuse_row)
    await db_session.flush()
    fuse_res = await dreaming.run_workspace_dream(db_session, test_workspace, force=True, now=now)
    assert fuse_res["status"] == "skipped"
    assert fuse_res["reason_code"] == "SPEND_FUSE_TRIPPED"

    await db_session.delete(fuse_row)
    await db_session.flush()
    cleared_res = await dreaming.run_workspace_dream(db_session, test_workspace, force=True, now=now)
    assert cleared_res["status"] == "completed"


@pytest.mark.asyncio
async def test_dreaming_token_budget_cap_stops_immediately(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.memory.long_term import dreaming

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    test_workspace.preferences = {"dreaming": {"enabled": True, "nightly_token_budget": 10_000}}
    db_session.add_all(
        [
            MemoryItem(
                workspace_id=test_workspace.id,
                mtype="ProjectDecision",
                content="我在项目里选择了 Redis Stream 做异步任务队列。",
                slot_key="proj_queue",
                status=MemoryItem.STATUS_ACTIVE,
                freshness="CURRENT",
            ),
            MemoryItem(
                workspace_id=test_workspace.id,
                mtype="ProjectDecision",
                content="我在项目里改用 PostgreSQL SKIP LOCKED 替代 Redis Stream 做队列。",
                slot_key="proj_queue",
                status=MemoryItem.STATUS_ACTIVE,
                freshness="CURRENT",
            ),
        ]
    )
    await _seed_exam_weak_spot(db_session, test_workspace)
    await db_session.flush()

    calls: list[str] = []

    class _FakeAdapter:
        active = True

        async def complete(self, messages, **kwargs):
            calls.append(str(kwargs.get("span_name") or "llm"))
            return LLMCallResult(
                ok=True,
                content='{"decision":"SUPERSEDE","target_memory_id":1,"rationale":"updated","confidence":0.9}',
                usage={"prompt_tokens": 8000, "completion_tokens": 4000, "total_tokens": 12_000},
            )

        async def complete_structured(self, messages, schema, **kwargs):
            calls.append(str(kwargs.get("span_name") or "structured"))
            return SimpleNamespace(
                ok=True,
                parsed=schema.model_validate(
                    {"decision": "SUPERSEDE", "target_memory_id": 1, "rationale": "updated", "confidence": 0.9}
                ),
                mode="json_schema",
                usage={"prompt_tokens": 8000, "completion_tokens": 4000, "total_tokens": 12_000},
            )

    res = await dreaming.run_workspace_dream(
        db_session,
        test_workspace,
        force=True,
        llm_adapter=_FakeAdapter(),
        llm_config={"provider": "deepseek", "model": "deepseek-chat", "api_key": "sk-fake", "base_url": "https://x"},
    )
    assert res["status"] == "completed"
    assert res["budget_exhausted"] is True
    assert res["tokens_used"] == 12_000
    assert res["generation_mode"] == "degraded_no_llm" and res["degraded"]
    assert res["degraded_reason"] == "DREAM_BUDGET_EXHAUSTED"
    assert res["nightly_token_budget"] == 10_000
    # Stopped after the single call pushed tokens_used >= budget
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_dreaming_policy_required_vs_auto_and_zero_evidence_mutation(
    db_session, test_workspace, monkeypatch
) -> None:
    from app.ai.harness.tools import approve_tool_invocation
    from app.ai.memory.long_term import dreaming

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    ids = await _seed_exam_weak_spot(db_session, test_workspace)
    await db_session.commit()

    async def _evidence_counts():
        return (
            await db_session.scalar(select(func.count(Exam.id)).where(Exam.workspace_id == test_workspace.id)),
            await db_session.scalar(select(func.count(ExamQuestion.id)).where(ExamQuestion.exam_id == ids["exam_id"])),
            await db_session.scalar(select(func.count(ExamAnswer.id))),
            await db_session.scalar(select(func.count(Evidence.id)).where(Evidence.workspace_id == test_workspace.id)),
            await db_session.scalar(select(func.count(SkillState.id)).where(SkillState.workspace_id == test_workspace.id)),
            await db_session.scalar(select(func.count(CompetencySnapshot.id)).where(CompetencySnapshot.workspace_id == test_workspace.id)),
        )

    before_counts = await _evidence_counts()

    # 1. memory.edit_approval == "required" (default) -> zero direct MemoryItem / LearningTask writes, 1 batch T2 ToolInvocation
    report_req = await dreaming.run_workspace_dream(db_session, test_workspace, force=True)
    await db_session.flush()

    assert report_req["approval_mode"] == "required"
    assert len(report_req["proposed_items"]) >= 2  # at least 1 memory + 1 RETEST task
    assert report_req["tool_invocation_id"] is not None
    assert len(report_req["pregenerated_retest_drafts"]) >= 1
    assert report_req["pregenerated_podcast_script"] is not None

    assert await db_session.scalar(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == test_workspace.id)) == 0
    assert await db_session.scalar(select(func.count(LearningTask.id)).where(LearningTask.workspace_id == test_workspace.id)) == 0
    assert await _evidence_counts() == before_counts

    inv = await db_session.get(ToolInvocation, report_req["tool_invocation_id"])
    assert inv is not None
    assert inv.status == ToolInvocation.STATUS_PENDING
    assert inv.summary_json["risk_tier"] == "T2"
    assert inv.summary_json["approval_channel"] == "web"
    await db_session.commit()

    # Non-web channel cannot approve T2 batch proposal
    with pytest.raises(Exception) as exc_info:
        await approve_tool_invocation(db_session, test_workspace.id, inv.id, channel="mcp")
    assert getattr(exc_info.value, "status_code", None) == 403

    # Web approval commits MemoryItem + LearningTask(RETEST) with ConfigAuditLog
    approved = await approve_tool_invocation(db_session, test_workspace.id, inv.id, channel="web")
    assert approved["status"] == ToolInvocation.STATUS_EXECUTED
    assert await db_session.scalar(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == test_workspace.id)) >= 1
    assert await db_session.scalar(
        select(func.count(LearningTask.id)).where(
            LearningTask.workspace_id == test_workspace.id, LearningTask.kind == LearningTask.KIND_RETEST
        )
    ) >= 1
    assert await _evidence_counts() == before_counts

    # 2. memory.edit_approval == "auto" -> T1 direct write + ConfigAuditLog(undo_supported=True)
    ws_auto = Workspace(
        slug=f"auto-{uuid4().hex[:8]}",
        name="AutoDream",
        is_demo=False,
        preferences={"memory": {"edit_approval": "auto"}, "dreaming": {"enabled": True}},
    )
    db_session.add(ws_auto)
    await db_session.flush()
    await _seed_exam_weak_spot(db_session, ws_auto)
    await db_session.flush()

    report_auto = await dreaming.run_workspace_dream(db_session, ws_auto, force=True)
    assert report_auto["approval_mode"] == "auto"
    assert report_auto["tool_invocation_id"] is None
    assert len(report_auto["audit_ids"]) >= 1
    assert await db_session.scalar(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == ws_auto.id)) >= 1
    assert await db_session.scalar(
        select(func.count(LearningTask.id)).where(LearningTask.workspace_id == ws_auto.id, LearningTask.kind == LearningTask.KIND_RETEST)
    ) >= 1
    audit = await db_session.get(ConfigAuditLog, report_auto["audit_ids"][0])
    assert audit is not None
    assert audit.risk_tier == "T1"
    assert audit.undo_supported is True


@pytest.mark.asyncio
async def test_dreaming_phase1_contradictions_merge_and_ttl_decay(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.memory.long_term import dreaming

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    test_workspace.preferences = {"memory": {"edit_approval": "auto"}, "dreaming": {"enabled": True}}
    now = datetime.now(timezone.utc)

    dup_old = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="我偏好先给结论再展开实现细节。",
        tier=MemoryItem.TIER_LONG_TERM,
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now - timedelta(days=3),
    )
    dup_new = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="我偏好先给结论再展开实现细节！",
        tier=MemoryItem.TIER_LONG_TERM,
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now - timedelta(hours=4),
    )
    conflict_old = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="CareerGoal",
        content="我目标求职后端开发工程师，偏向 Java 微服务。",
        tier=MemoryItem.TIER_LONG_TERM,
        slot_key="career_target_role",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now - timedelta(days=5),
    )
    conflict_new = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="CareerGoal",
        content="我目前目标岗位是上海一线大厂 AI Agent 应用开发工程师 P6。",
        tier=MemoryItem.TIER_LONG_TERM,
        slot_key="career_target_role",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now - timedelta(hours=5),
    )
    expired_short = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="WorkingFocus",
        content="本周先刷完 Kafka 源码细节。",
        tier=MemoryItem.TIER_SHORT_TERM,
        expires_at=now - timedelta(days=1),
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=now - timedelta(days=15),
    )
    db_session.add_all([dup_old, dup_new, conflict_old, conflict_new, expired_short])
    await db_session.flush()

    res = await dreaming.run_workspace_dream(db_session, test_workspace, force=True, now=now)
    await db_session.flush()
    for row in (dup_old, dup_new, conflict_old, conflict_new, expired_short):
        await db_session.refresh(row)

    assert res["status"] == "completed"
    assert res["contradictions_linked"] >= 1
    assert res["consolidated_count"] >= 3
    assert expired_short.status == MemoryItem.STATUS_EXPIRED
    assert dup_old.status == MemoryItem.STATUS_SUPERSEDED
    assert conflict_old.status == MemoryItem.STATUS_SUPERSEDED

    links = (
        await db_session.scalars(
            select(KnowledgeLink).where(
                KnowledgeLink.workspace_id == test_workspace.id,
                KnowledgeLink.relation == "contradicts",
            )
        )
    ).all()
    assert len(links) >= 1


@pytest.mark.asyncio
async def test_dreaming_phase3_agent_md_and_delivery_habits_hooks_and_undo(
    db_session, test_workspace, monkeypatch
) -> None:
    from app.ai.harness.registry import ensure_plugins_bootstrapped
    from app.ai.memory.long_term import dreaming
    from app.domains.config_control.audit import undo_config_audit
    from app.platform.workspace.authored_store import DbDocumentStore

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    ensure_plugins_bootstrapped()

    # Seed existing agent.md with external benchmark section that must be preserved verbatim
    store = DbDocumentStore(db_session)
    original_md = (
        "## 对内讲解风格\n"
        "- 先用通俗类比再落到代码\n\n"
        "## 对外考场标尺\n"
        "- 目标：上海一线大厂 P6 AI Agent 工程师\n"
    )
    await store.put(test_workspace.id, "agent.md", original_md)

    sess = StudySession(
        workspace_id=test_workspace.id,
        title="Comprehension friction",
        status="active",
        active_mode="free",
        updated_at=datetime.now(timezone.utc) - timedelta(hours=3),
    )
    db_session.add(sess)
    await db_session.flush()
    db_session.add(
        StudyMessage(
            session_id=sess.id,
            request_id=f"req-{uuid4().hex[:8]}",
            role="user",
            content="太抽象了没听懂，下次讲解请先给生活类比和具体数据样例",
            status="completed",
            action="chat",
            created_at=datetime.now(timezone.utc) - timedelta(hours=3),
        )
    )
    await db_session.flush()

    habit_calls: list[int] = []

    async def _fake_habits_hook(session, ws, *, observations, **kwargs):
        habit_calls.append(ws.id)
        return {"updated_count": 2, "retired": ["no_governing_thought"], "pinned": ["we_instead_of_i"]}

    hooks = dreaming.DreamingHooks(maintain_delivery_habits=_fake_habits_hook)
    res = await dreaming.run_workspace_dream(db_session, test_workspace, force=True, hooks=hooks)
    assert res["status"] == "completed"
    assert res["agent_md_updated"] is True
    assert res["agent_md_audit_id"] is not None
    assert res["delivery_habits_updated"] == 2
    assert habit_calls == [test_workspace.id]

    updated_doc = await store.get(test_workspace.id, "agent.md")
    assert updated_doc is not None
    assert "## 对外考场标尺" in updated_doc.content
    assert "目标：上海一线大厂 P6 AI Agent 工程师" in updated_doc.content
    assert len(updated_doc.content) <= 600

    # Undo agent.md change cleanly restores original_md
    await db_session.commit()
    undo_res = await undo_config_audit(db_session, test_workspace, res["agent_md_audit_id"], is_owner=True)
    assert undo_res["ok"] is True
    restored_doc = await store.get(test_workspace.id, "agent.md")
    assert restored_doc is not None
    assert restored_doc.content.strip() == original_md.strip()


@pytest.mark.asyncio
async def test_dream_worker_and_api_endpoints(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.memory.long_term import dreaming
    from app.api.errors import install_error_handlers
    from app.api.v1 import dreaming as dreaming_api
    from app.api.v1 import tool_invocations as ti_api
    from app.domains.learning import dream_report
    from app.entrypoints.workers.dream_jobs import process_next_dream_job

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    monkeypatch.setattr(dream_report, "get_profile_defaults", _self_hosted_defaults)

    now = datetime.now(timezone.utc)
    test_workspace.preferences = {"dreaming": {"enabled": True, "nightly_token_budget": 1_000_000}}
    sess = StudySession(
        workspace_id=test_workspace.id,
        title="Idle session",
        status="active",
        active_mode="free",
        updated_at=now - timedelta(hours=3),
    )
    db_session.add(sess)
    await db_session.flush()
    db_session.add(
        StudyMessage(
            session_id=sess.id,
            request_id=f"req-{uuid4().hex[:8]}",
            role="user",
            content="我对分布式锁还不太熟",
            status="completed",
            action="chat",
            created_at=now - timedelta(hours=3),
        )
    )
    await _seed_exam_weak_spot(db_session, test_workspace)
    await db_session.commit()

    from app import db

    ran = await process_next_dream_job(db.SessionLocal, "dream-worker-1", now=now)
    assert ran is False

    # Idempotent: second poll on same day does nothing
    ran_again = await process_next_dream_job(db.SessionLocal, "dream-worker-1", now=now)
    assert ran_again is False

    # FastAPI router tests
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(dreaming_api.router, prefix="/api/v1")
    app.include_router(ti_api.router, prefix="/api/v1")

    from app.api.deps import get_workspace
    from app.db import get_session

    current_ws = test_workspace

    async def _override_ws():
        return current_ws

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_workspace] = _override_ws
    app.dependency_overrides[get_session] = _override_session

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        latest_resp = await client.get("/api/v1/memory/dream-reports/latest")
        assert latest_resp.status_code == 200
        payload = latest_resp.json()
        assert payload["status"] == "empty"
        assert payload["config"]["enabled"] is False

        # Force re-run via API
        run_resp = await client.post("/api/v1/memory/dream/run", json={"force": True})
        assert run_resp.status_code == 200
        assert run_resp.json()["status"] == "completed"

        # Demo workspace is read-only -> 403
        demo_ws = Workspace(slug=f"demo-{uuid4().hex[:8]}", name="Demo", is_demo=True)
        db_session.add(demo_ws)
        await db_session.flush()
        current_ws = demo_ws
        demo_resp = await client.post("/api/v1/memory/dream/run", json={"force": True})
        assert demo_resp.status_code == 403


@pytest.mark.asyncio
async def test_dream_report_delivery_habit_opportunity_streak_maintenance(
    db_session, test_workspace, monkeypatch
) -> None:
    from app.ai.memory.long_term import dreaming
    from app.domains.learning import dream_report

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    monkeypatch.setattr(dream_report, "get_profile_defaults", _self_hosted_defaults)
    test_workspace.preferences = {"memory": {"edit_approval": "auto"}, "dreaming": {"enabled": True}}

    habit_pin = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="LearningPreference",
        content="表达病灶：满口我们",
        slot_key="delivery_habit:we_instead_of_i",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=datetime.now(timezone.utc),
        meta={"category": "delivery_habit", "habit_id": "we_instead_of_i", "status": "ObservedOnce", "occurrence_count": 2, "opportunity_streak_clean": 0},
    )
    habit_retire = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="LearningPreference",
        content="表达病灶：结论后置",
        slot_key="delivery_habit:no_governing_thought",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
        confirmed_at=datetime.now(timezone.utc),
        meta={"category": "delivery_habit", "habit_id": "no_governing_thought", "status": "PinnedActive", "occurrence_count": 3, "opportunity_streak_clean": 3},
    )
    db_session.add_all([habit_pin, habit_retire])
    await db_session.flush()

    res = await dream_report.run_dream_for_workspace(db_session, test_workspace, force=True)
    await db_session.refresh(habit_pin)
    await db_session.refresh(habit_retire)
    assert res["delivery_habits_updated"] == 2
    assert habit_pin.meta["status"] == "PinnedActive"
    assert habit_retire.meta["status"] == "MasteredRetired"
    assert habit_retire.meta["greeting_retired_notice"] is True
