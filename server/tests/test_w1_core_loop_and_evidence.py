"""W1 Core Loop (IB-01..07, IB-13), Dynamic Pack Twin Profile & /mianjing Grounding Tests (Real Isolated PG)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.contracts.specs import PolicyPrincipal
from app.ai.llm.adapter import LLMCallResult, ToolCallItem
from app.api.deps import get_session, get_workspace, get_workspace_principal
from app.api.v1 import study_chat as study_api
from app.api.v1.learning import router as learning_router
from app.api.v1.twin import router as twin_router
from app.domains.assessment import jobs as assessment_jobs
from app.domains.assessment.competency import recompute_skill_states
from app.domains.assessment.versions import question_snapshot
from app.domains.learning.loop import complete_retest_for_exam
from app.domains.learning.profile_card import build_profile_card
from app.domains.study import chat as study_worker
from app.domains.study.chat.prompt_composer import resolve_turn_tool_gating
from app.domains.study.chat.visual_dedup import assemble_study_blocks_and_prose
from app.domains.study.coach_contract import validate_coach_retake_card, validate_coach_retake_visual_call
from app.models import (
    Event,
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    LearningTask,
    Question,
    Skill,
    StudyMessage,
    StudySession,
    Workspace,
)


def _build_w1_app(db_session, ws) -> FastAPI:
    app = FastAPI()
    app.include_router(learning_router, prefix="/api/v1")
    app.include_router(twin_router, prefix="/api/v1")

    async def _override_session():
        yield db_session

    async def _override_ws():
        return ws

    async def _override_principal():
        return PolicyPrincipal(is_owner=True, is_demo=False, channel="web", account_id=None, workspace_id=ws.id)

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_workspace] = _override_ws
    app.dependency_overrides[get_workspace_principal] = _override_principal
    return app


@pytest.mark.asyncio
async def test_ib01_schedule_retests_persists_real_tasks_and_idempotency_replay(db_session, test_workspace):
    app = _build_w1_app(db_session, test_workspace)
    q_count_before = await db_session.scalar(
        select(func.count()).select_from(Question).where(Question.workspace_id == test_workspace.id)
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        payload = {
            "title": "HNSW 过滤召回空洞与 iterative_scan",
            "source_type": "coach_retake",
            "source_ref": "msg:101",
            "domain_key": "rag_retrieval",
            "intervals_days": [1, 3, 7],
            "client_submission_key": f"ib01-{uuid4().hex[:10]}",
            "notes": "补齐多租户后过滤空洞原理与参数权衡",
        }
        r1 = await client.post("/api/v1/learning/retests/schedule", json=payload)
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["question_added"] is False
        assert d1["deduplicated"] is False
        assert len(d1["task_ids"]) == 3
        assert d1["task_id"] == d1["task_ids"][0]
        assert len(d1["scheduled_dates"]) == 3
        assert len(d1["tasks"]) == 3
        assert all(set(t.keys()) == {"id", "title", "due_at", "status"} for t in d1["tasks"])

        # Replay identical client_submission_key -> atomic dedup, zero extra DB rows
        r2 = await client.post("/api/v1/learning/retests/schedule", json=payload)
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["deduplicated"] is True
        assert d2["task_ids"] == d1["task_ids"]
        assert d2["scheduled_dates"] == d1["scheduled_dates"]
        assert d2["question_added"] is False

        # Distinct key creates a new persisted row
        r3 = await client.post(
            "/api/v1/learning/retests/schedule",
            json={
                "title": "Prefix KV-Cache 恒定工具面",
                "domain_key": "agent_orchestration",
                "intervals_days": [0],
                "client_submission_key": f"ib01-{uuid4().hex[:10]}",
            },
        )
        assert r3.status_code == 200
        assert r3.json()["deduplicated"] is False
        assert len(r3.json()["task_ids"]) == 1

    persisted = (
        await db_session.scalars(
            select(LearningTask).where(
                LearningTask.workspace_id == test_workspace.id,
                LearningTask.kind == LearningTask.KIND_RETEST,
            )
        )
    ).all()
    assert len(persisted) == 4
    q_count_after = await db_session.scalar(
        select(func.count()).select_from(Question).where(Question.workspace_id == test_workspace.id)
    )
    assert q_count_after == q_count_before


@pytest.mark.asyncio
async def test_ib02_due_retest_rejects_premature_reuses_and_updates_only_originating_task(db_session, test_workspace):
    skill = Skill(key=f"ib02-{uuid4().hex[:8]}", name="IB-02 Retest Skill")
    db_session.add(skill)
    await db_session.flush()
    for idx in range(2):
        db_session.add(
            Question(
                short_code=f"IB02-Q{idx}-{uuid4().hex[:6]}",
                workspace_id=test_workspace.id,
                skill_id=skill.id,
                title=f"IB02 fresh transfer question {idx}",
                qtype="open",
                topic="rag",
                rubric={"max_points": 5, "points": [{"title": "Explain mechanism", "detail": "Concrete steps."}]},
            )
        )
    await db_session.commit()

    app = _build_w1_app(db_session, test_workspace)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_due = await client.post(
            "/api/v1/learning/retests/schedule",
            json={"title": "到期任务 A", "skill_id": skill.id, "intervals_days": [0], "client_submission_key": f"due-{uuid4().hex[:6]}"},
        )
        r_sib = await client.post(
            "/api/v1/learning/retests/schedule",
            json={"title": "兄弟任务 B", "skill_id": skill.id, "intervals_days": [0], "client_submission_key": f"sib-{uuid4().hex[:6]}"},
        )
        r_future = await client.post(
            "/api/v1/learning/retests/schedule",
            json={"title": "未来任务 C", "skill_id": skill.id, "intervals_days": [3], "client_submission_key": f"fut-{uuid4().hex[:6]}"},
        )
        due_id = r_due.json()["task_id"]
        sib_id = r_sib.json()["task_id"]
        fut_id = r_future.json()["task_id"]

        # GET daily-plan returns structured due_retests + sprint_timeline
        dp = (await client.get("/api/v1/learning/daily-plan")).json()
        assert "due_retests" in dp and "sprint_timeline" in dp
        by_tid = {item["task_id"]: item for item in dp["due_retests"]}
        assert by_tid[due_id]["is_due"] is True
        assert by_tid[fut_id]["is_due"] is False
        assert by_tid[due_id]["skill_id"] == skill.id
        assert by_tid[due_id]["domain_key"] == skill.key

        # Premature retest BEFORE due date MUST be rejected (409)
        premature = await client.post(f"/api/v1/learning/tasks/{fut_id}/retest")
        assert premature.status_code == 409

        # Due retest opens exam bound to originating task_id and reuses existing in-progress attempt on repeat open
        open1 = await client.post(f"/api/v1/learning/tasks/{due_id}/retest")
        assert open1.status_code == 200, open1.text
        open2 = await client.post(f"/api/v1/learning/tasks/{due_id}/retest")
        assert open2.status_code == 200, open2.text
        assert open1.json()["exam_id"] == open2.json()["exam_id"]
        assert open2.json()["reused"] is True
        assert open1.json()["task_id"] == due_id

    exam = await db_session.get(Exam, open1.json()["exam_id"])
    assert exam is not None and exam.retest_task_id == due_id
    eq = exam.questions[0]
    eq.frozen_snapshot = {
        **(eq.creation_snapshot or {}),
        "answer_revision_id": 1,
        "independence": {"eligible_for_independent_verification": False},
        "assistance": {"hint_used": True},
    }
    eq.answer = ExamAnswer(
        points=5.0,
        max_points=5.0,
        verdict="CORRECT",
        text_answer="Assisted answer",
        feedback={"validation_status": "VALID"},
    )
    exam.status = "COMPLETED"
    exam.score = 100.0
    exam.completed_at = datetime.now(timezone.utc)
    await db_session.flush()
    await complete_retest_for_exam(db_session, exam)
    await db_session.commit()

    t_due = await db_session.get(LearningTask, due_id)
    t_sib = await db_session.get(LearningTask, sib_id)
    t_fut = await db_session.get(LearningTask, fut_id)
    assert t_due.status == LearningTask.STATUS_DONE
    assert t_due.content["retest_result"]["independent_mastery"] is False
    assert t_due.content["retest_result"]["source_criterion_passed"] is None
    assert t_sib.status == LearningTask.STATUS_PENDING
    assert t_fut.status == LearningTask.STATUS_PENDING


@pytest.mark.asyncio
async def test_ib03_profile_card_per_question_mixed_exam_excludes_assisted_and_reference_disclosed(
    db_session, test_workspace, monkeypatch
):
    skill = Skill(key=f"ib03-{uuid4().hex[:8]}", name="IB-03 Mixed Exam Skill")
    db_session.add(skill)
    await db_session.flush()

    q_indep = Question(
        short_code=f"IB03-1-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="INDEP_MISS_VISIBLE_Q1",
        qtype="open",
        topic="rag",
        rubric={"max_points": 5, "points": [{"title": "A"}]},
    )
    q_ref = Question(
        short_code=f"IB03-2-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="REF_DISCLOSED_EXCLUDED_Q2",
        qtype="open",
        topic="rag",
        rubric={"max_points": 5, "points": [{"title": "B"}]},
    )
    q_hint = Question(
        short_code=f"IB03-3-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="HINTED_EXCLUDED_Q3",
        qtype="open",
        topic="rag",
        rubric={"max_points": 5, "points": [{"title": "C"}]},
    )
    q_prac = Question(
        short_code=f"IB03-4-{uuid4().hex[:6]}",
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="PRACTICE_EXCLUDED_Q4",
        qtype="open",
        topic="rag",
        rubric={"max_points": 5, "points": [{"title": "D"}]},
    )
    db_session.add_all([q_indep, q_ref, q_hint, q_prac])
    await db_session.flush()

    mixed_exam = Exam(
        workspace_id=test_workspace.id,
        title="Mixed Official Exam",
        kind=Exam.KIND_FOCUSED,
        status=Exam.STATUS_COMPLETED,
    )
    db_session.add(mixed_exam)
    await db_session.flush()

    eq1 = ExamQuestion(
        exam_id=mixed_exam.id,
        question_id=q_indep.id,
        order_no=1,
        creation_snapshot={},
        frozen_snapshot={
            "assessment_mode": "OFFICIAL",
            "independence": {"eligible_for_independent_verification": True},
            "assistance": {},
        },
    )
    eq2 = ExamQuestion(
        exam_id=mixed_exam.id,
        question_id=q_ref.id,
        order_no=2,
        creation_snapshot={},
        frozen_snapshot={
            "assessment_mode": "OFFICIAL",
            "independence": {"eligible_for_independent_verification": False},
            "assistance": {"reference_viewed": True},
        },
    )
    eq3 = ExamQuestion(
        exam_id=mixed_exam.id,
        question_id=q_hint.id,
        order_no=3,
        creation_snapshot={},
        frozen_snapshot={
            "assessment_mode": "OFFICIAL",
            "independence": {"eligible_for_independent_verification": True},
            "assistance": {"hint_used": True},
        },
    )
    db_session.add_all([eq1, eq2, eq3])
    await db_session.flush()
    db_session.add_all(
        [
            ExamAnswer(exam_question_id=eq1.id, text_answer="wrong1", points=1.0, max_points=5.0, verdict="WRONG"),
            ExamAnswer(exam_question_id=eq2.id, text_answer="wrong2", points=1.0, max_points=5.0, verdict="WRONG"),
            ExamAnswer(exam_question_id=eq3.id, text_answer="wrong3", points=1.0, max_points=5.0, verdict="WRONG"),
        ]
    )

    # Also verify jobs.enqueue(..., mode='PRACTICE') freezes eligible_for_independent_verification=False
    async def _fake_cfg(*args, **kwargs):
        return {"provider": "fixture", "model": "m"}, {}, {}

    monkeypatch.setattr(assessment_jobs, "runtime_config", _fake_cfg)
    prac_exam = Exam(
        workspace_id=test_workspace.id,
        title="Practice Exam",
        kind="practice",
        status="ACTIVE",
        questions=[],
    )
    db_session.add(prac_exam)
    await db_session.flush()
    eq4 = ExamQuestion(
        exam_id=prac_exam.id,
        question_id=q_prac.id,
        question=q_prac,
        order_no=1,
        creation_snapshot={**question_snapshot(q_prac), "assessment_mode": "PRACTICE"},
        answer=ExamAnswer(text_answer="practice miss", points=1.0, max_points=5.0, verdict="WRONG"),
    )
    prac_exam.questions.append(eq4)
    await db_session.flush()
    await assessment_jobs.enqueue(db_session, test_workspace, prac_exam, mode="PRACTICE")
    assert eq4.frozen_snapshot["assessment_mode"] == "PRACTICE"
    assert eq4.frozen_snapshot["independence"]["eligible_for_independent_verification"] is False
    await db_session.commit()

    card = await build_profile_card(db_session, test_workspace.id, pack_id="ai-engineering")
    prompt_text = card.to_prompt_text()
    assert "INDEP_MISS_VISIBLE_Q1" in prompt_text
    assert "REF_DISCLOSED_EXCLUDED_Q2" not in prompt_text
    assert "HINTED_EXCLUDED_Q3" not in prompt_text
    assert "PRACTICE_EXCLUDED_Q4" not in prompt_text


@pytest.mark.asyncio
async def test_ib04_evidence_eligibility_missing_false_true_yields_0_0_3_and_uncalibrated_label(
    db_session, test_workspace
):
    s_missing = Skill(key="rag_retrieval", name="RAG 与知识检索")
    s_false = Skill(key="agent_orchestration", name="Agent Harness 与编排")
    s_true_uncal = Skill(key="memory_long_context", name="Memory 与长上下文")
    s_conflict = Skill(key="eval_observability", name="Eval 与线上可观测")
    s_calibrated = Skill(key="system_architecture", name="系统架构与并发")

    existing_skills = {
        s.key: s
        for s in (
            await db_session.scalars(
                select(Skill).where(
                    Skill.key.in_(
                        ["rag_retrieval", "agent_orchestration", "memory_long_context", "eval_observability", "system_architecture"]
                    )
                )
            )
        ).all()
    }
    skills_map = {}
    for sk in (s_missing, s_false, s_true_uncal, s_conflict, s_calibrated):
        if sk.key in existing_skills:
            skills_map[sk.key] = existing_skills[sk.key]
        else:
            db_session.add(sk)
            skills_map[sk.key] = sk
    await db_session.flush()

    def _mk_ev(skill_obj, idx: int, extra_meta: dict, *, grade: str = "OBSERVED_UNCALIBRATED"):
        return Evidence(
            workspace_id=test_workspace.id,
            skill_id=skill_obj.id,
            short_code=f"IB04-{skill_obj.id}-{idx}-{uuid4().hex[:5]}",
            kind="EXAM_ANSWER",
            grade=grade,
            title=f"Obs {idx}",
            meta={
                "assessed": True,
                "assessment_mode": "OFFICIAL",
                "question_id": skill_obj.id * 100 + idx,
                "canonical_question_id": skill_obj.id * 100 + idx,
                "exam_id": 100 + idx,
                "exam_question_id": skill_obj.id * 100 + idx,
                "judge_version": "judge-v2",
                "validation_status": "VALID",
                "score": 4.8,
                "max_points": 5.0,
                **extra_meta,
            },
        )

    for i in range(1, 4):
        # 1) missing / None independence -> MUST yield 0
        db_session.add(_mk_ev(skills_map["rag_retrieval"], i, {} if i < 3 else {"independent": None}))
        # 2) False independence -> MUST yield 0
        db_session.add(_mk_ev(skills_map["agent_orchestration"], i, {"independent": False}))
        # 3) Explicit True, uncalibrated -> MUST yield 3 (estimated, NOT verified)
        db_session.add(
            _mk_ev(
                skills_map["memory_long_context"],
                i,
                {"independent": True, "assistance": {}, "calibration_status": "LEGACY_UNCALIBRATED"},
                grade="OBSERVED_UNCALIBRATED",
            )
        )
        # 4) Explicit True WITH assistance conflict -> MUST yield 0
        db_session.add(
            _mk_ev(
                skills_map["eval_observability"],
                i,
                {"independent": True, "assistance": {"hint_used": True}},
            )
        )
        # 5) Explicit True + CALIBRATED -> MUST yield 3 AND verified
        db_session.add(
            _mk_ev(
                skills_map["system_architecture"],
                i,
                {"independent": True, "assistance": {}, "calibration_status": "CALIBRATED"},
                grade="VERIFIED",
            )
        )
    await db_session.flush()

    states = await recompute_skill_states(db_session, test_workspace.id)
    by_sid = {s.skill_id: s for s in states}
    cov_triple = [
        by_sid[skills_map["rag_retrieval"].id].evidence_coverage,
        by_sid[skills_map["agent_orchestration"].id].evidence_coverage,
        by_sid[skills_map["memory_long_context"].id].evidence_coverage,
    ]
    assert cov_triple == [0, 0, 3], f"Expected [0, 0, 3], got {cov_triple}"
    assert by_sid[skills_map["eval_observability"].id].evidence_coverage == 0
    assert by_sid[skills_map["system_architecture"].id].evidence_coverage == 3
    await db_session.commit()

    # ProfileCard labels uncalibrated as "近期估计" and calibrated as "已验证强项"
    card = await build_profile_card(db_session, test_workspace.id, pack_id="ai-engineering")
    combat = "\n".join(card.blocks["combat_power"])
    assert "近期估计" in combat
    assert "Memory" in combat or "记忆" in combat
    verified_line = next((ln for ln in card.blocks["combat_power"] if "已验证强项" in ln), "")
    est_line = next((ln for ln in card.blocks["combat_power"] if "近期估计" in ln), "")
    assert skills_map["memory_long_context"].name not in verified_line
    assert skills_map["memory_long_context"].name in est_line
    assert skills_map["system_architecture"].name in verified_line

    # GET /api/v1/twin/profile competency_domains honors calibrated vs estimated strictly
    app = _build_w1_app(db_session, test_workspace)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        prof = (await client.get("/api/v1/twin/profile")).json()
    dom_by_key = {d["key"]: d for d in prof["competency_domains"]}
    assert dom_by_key["rag_retrieval"]["independent_count"] == 0
    assert dom_by_key["rag_retrieval"]["status"] == "unknown"
    assert dom_by_key["agent_orchestration"]["independent_count"] == 0
    assert dom_by_key["memory_long_context"]["independent_count"] == 3
    assert dom_by_key["memory_long_context"]["calibrated"] is False
    assert dom_by_key["memory_long_context"]["status"] == "estimated"
    assert dom_by_key["eval_observability"]["independent_count"] == 0
    assert dom_by_key["system_architecture"]["independent_count"] == 3
    assert dom_by_key["system_architecture"]["calibrated"] is True
    assert dom_by_key["system_architecture"]["status"] == "verified"


@pytest.mark.asyncio
async def test_ib05_and_ib07_retake_always_assisted_invalid_session_rejected_and_idempotent(
    db_session, test_workspace
):
    sess = StudySession(workspace_id=test_workspace.id, title="IB05 Session", status="active", active_mode="free", context={})
    db_session.add(sess)
    await db_session.commit()

    app = _build_w1_app(db_session, test_workspace)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Explicitly invalid session_id MUST fail with 404 BEFORE writing any event or message
        ev_before = await db_session.scalar(
            select(func.count()).select_from(Event).where(Event.workspace_id == test_workspace.id, Event.kind == "twin.retake_submitted")
        )
        msg_before = await db_session.scalar(select(func.count()).select_from(StudyMessage))
        bad = await client.post(
            "/api/v1/twin/retake",
            json={"session_id": 99999999, "user_answer": "Should never persist", "covered_mode": False},
        )
        assert bad.status_code == 404
        ev_after_bad = await db_session.scalar(
            select(func.count()).select_from(Event).where(Event.workspace_id == test_workspace.id, Event.kind == "twin.retake_submitted")
        )
        msg_after_bad = await db_session.scalar(select(func.count()).select_from(StudyMessage))
        assert ev_after_bad == ev_before
        assert msg_after_bad == msg_before

        # 2. covered_mode=False is STILL always recorded as ASSISTED (never INDEPENDENT)
        key1 = f"retake-k1-{uuid4().hex[:8]}"
        r1 = await client.post(
            "/api/v1/twin/retake",
            json={
                "session_id": sess.id,
                "user_answer": "我先讲结论，再展开 Redis + Outbox 幂等权衡。",
                "covered_mode": False,
                "client_submission_key": key1,
            },
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["assistance"] == "ASSISTED"
        assert d1["independent"] is False
        assert d1["deduplicated"] is False
        assert d1["skill_state_mutated"] is False

        # 3. Replaying exact same client_submission_key deduplicates atomically (zero duplicate message/event)
        r1_replay = await client.post(
            "/api/v1/twin/retake",
            json={
                "session_id": sess.id,
                "user_answer": "我先讲结论，再展开 Redis + Outbox 幂等权衡。",
                "covered_mode": False,
                "client_submission_key": key1,
            },
        )
        assert r1_replay.status_code == 200
        d1_replay = r1_replay.json()
        assert d1_replay["deduplicated"] is True
        assert d1_replay["message_id"] == d1["message_id"]
        assert d1_replay["event_id"] == d1["event_id"]
        assert d1_replay["assistance"] == "ASSISTED"

        ev_mid = await db_session.scalar(
            select(func.count()).select_from(Event).where(Event.workspace_id == test_workspace.id, Event.kind == "twin.retake_submitted")
        )
        msg_mid = await db_session.scalar(
            select(func.count()).select_from(StudyMessage).where(StudyMessage.session_id == sess.id)
        )
        assert ev_mid == ev_before + 1
        assert msg_mid == 1

        # 4. Fresh intentional submission with a new client_submission_key persists normally
        key2 = f"retake-k2-{uuid4().hex[:8]}"
        r2 = await client.post(
            "/api/v1/twin/retake",
            json={
                "session_id": sess.id,
                "user_answer": "第二版改口：补上 WAL 幂等主键冲突的补偿路径。",
                "covered_mode": True,
                "client_submission_key": key2,
            },
        )
        assert r2.status_code == 200
        assert r2.json()["deduplicated"] is False
        assert r2.json()["assistance"] == "ASSISTED"
        msg_final = await db_session.scalar(
            select(func.count()).select_from(StudyMessage).where(StudyMessage.session_id == sess.id)
        )
        assert msg_final == 2


def test_ib06_source_verification_blocks_fake_code_badges_for_empty_notes_and_transcripts():
    payload = {
        "content_points": ["说明 Outbox 事务原子性"],
        "script_90s": "我们在 outbox.py 第 12 行做了唯一约束。",
        "evidence_anchors": ["server/src/outbox.py:L12-40"],
    }
    # 1. Empty sources -> unresolved anchor stripped, NO code badge, NO script_90s
    c_empty, err = validate_coach_retake_card(payload, sources=[])
    assert err is None and c_empty is not None
    assert c_empty["has_code_evidence"] is False
    assert c_empty["source_badge"] is None
    assert c_empty["code_evidence_anchors"] == []
    assert c_empty["evidence_anchors"] == []
    assert c_empty["script_90s"] is None

    # 2. Study note source -> NOT code evidence, badge is "note" (never "code")
    note_sources = [{"kind": "study_note", "id": "note-1", "label": "server/src/outbox.py", "provenance": "study_note"}]
    c_note, _ = validate_coach_retake_visual_call(payload, sources=note_sources)
    assert c_note is not None
    assert c_note["has_code_evidence"] is False
    assert c_note["source_badge"] == "note"
    assert c_note["code_evidence_anchors"] == []

    # 3. Oral transcript source -> NOT code evidence, badge is "transcript" (never "code")
    oral_sources = [{"kind": "oral_transcript", "id": "voice-1", "label": "server/src/outbox.py", "provenance": "oral_transcript"}]
    c_oral, _ = validate_coach_retake_visual_call(payload, sources=oral_sources)
    assert c_oral is not None
    assert c_oral["has_code_evidence"] is False
    assert c_oral["source_badge"] == "transcript"
    assert c_oral["code_evidence_anchors"] == []

    # 4. Real verified repository code source -> receives "code" badge and passes code evidence
    code_sources = [
        {
            "kind": "project_code",
            "id": "P1:server/src/outbox.py:12-40",
            "path": "server/src/outbox.py",
            "label": "server/src/outbox.py:12-40",
            "provenance": "repository_observation",
        }
    ]
    c_code, _ = validate_coach_retake_visual_call(payload, sources=code_sources)
    assert c_code is not None
    assert c_code["has_code_evidence"] is True
    assert c_code["source_badge"] == "code"
    assert c_code["code_evidence_anchors"] == ["server/src/outbox.py:L12-40"]
    assert c_code["script_90s"] is not None

    # 5. visual_dedup strips bogus code badge on non-retake block with unresolved/empty sources
    trace: dict = {}
    _, _, blocks = assemble_study_blocks_and_prose(
        raw_text="解释完成。",
        sources=[],
        tool_blocks=[
            {
                "type": "code_block",
                "title": "伪造代码来源",
                "badge": "code",
                "provenance": "code_ast",
                "evidence_anchors": ["fake/path.py:L1-10"],
            }
        ],
        proposal_blocks=[],
        text_only_request=False,
        max_blocks=4,
        extract_blocks_fn=lambda t, s: (t, []),
        strip_dsml_fn=lambda t: (t, False),
        trace=trace,
    )
    assert len(blocks) == 1
    assert blocks[0]["badge"] is None
    assert blocks[0]["has_code_evidence"] is False
    assert blocks[0]["provenance"] == "unverified"


@pytest.mark.asyncio
async def test_ib13_text_only_request_keeps_non_visual_tools_and_executes_react(
    monkeypatch, db_session, test_workspace
):
    clar, _grill, allow_tools = resolve_turn_tool_gating(
        {"action": "explain", "coach": {}},
        "不要画图，纯文字回答并查一下项目代码里的幂等逻辑",
    )
    assert clar is False
    assert allow_tools is True

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(study_worker, "SessionLocal", factory)

    async def _fake_cfg():
        return {"provider": "openai", "api_key": "sk-test", "base_url": "https://api.example.com/v1", "model": "gpt-4o"}

    monkeypatch.setattr(study_worker, "get_llm_config", _fake_cfg)

    seen_tool_names: list[list[str]] = []

    class TextOnlyReActAdapter:
        async def complete(self, messages, *, tools=None, tool_choice=None, on_content=None, **kwargs):
            names = [
                str((t.get("function") or t).get("name") or "")
                for t in (tools or [])
                if isinstance(t, dict)
            ]
            seen_tool_names.append(names)
            if len(seen_tool_names) == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    finish_reason="tool_calls",
                    tool_calls=(
                        ToolCallItem(id="tc-cap-1", name="describe_capabilities", arguments=json.dumps({})),
                    ),
                    usage={"prompt_tokens": 200, "completion_tokens": 20, "total_tokens": 220},
                )
            if on_content:
                await on_content("纯文字总结：已检索能力与资料，未生成任何图示。")
            return LLMCallResult(
                ok=True,
                content="纯文字总结：已检索能力与资料，未生成任何图示。",
                finish_reason="stop",
                usage={"prompt_tokens": 260, "completion_tokens": 35, "total_tokens": 295},
            )

    monkeypatch.setattr(study_worker, "AgentAdapter", TextOnlyReActAdapter)
    sid = (await study_api.create(study_api.StartSession(topic="IB13 Text Only"), db_session, test_workspace))["id"]
    sent = await study_api.send(
        sid,
        study_api.NewMessage(request_id=f"ib13-{uuid4().hex[:8]}", content="不要画图，只要纯文字回答并帮我检索一下"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await study_worker.generate_reply(sent["assistant_message_id"], 1)
    row = await db_session.scalar(select(StudyMessage).where(StudyMessage.id == sent["assistant_message_id"]))
    assert row is not None and row.status == "completed"
    assert len(seen_tool_names) == 2
    # Mask, don't remove (Slice 1): wire `tools` array stays constant across TEXT_ONLY turns to preserve
    # Prefix KV-Cache; visual tools are suppressed at execution time (`allow_visual_tools=False`) + tail directive.
    assert len(seen_tool_names[0]) >= 10
    assert seen_tool_names[0] == seen_tool_names[1]
    assert "search_knowledge" in seen_tool_names[0]
    assert "query_resources" in seen_tool_names[0]
    assert "describe_capabilities" in seen_tool_names[0]
    # ReAct executed the non-visual tool and produced zero visual blocks
    react_trace = (row.coach or {}).get("trace", {}).get("agent_react", {})
    assert react_trace.get("tool_calls_executed", 0) >= 1
    assert ((row.coach or {}).get("blocks") or []) == []


@pytest.mark.asyncio
async def test_twin_profile_dynamic_pack_domains_for_ai_and_management_consulting_and_mianjing_md(
    db_session, test_workspace
):
    # 1. Default ai-engineering workspace loads AI Agent domains dynamically
    app_ai = _build_w1_app(db_session, test_workspace)
    async with AsyncClient(transport=ASGITransport(app=app_ai), base_url="http://test") as client:
        ai_prof = (await client.get("/api/v1/twin/profile")).json()
    assert ai_prof["pack_meta"]["pack_id"] == "ai-engineering"
    assert ai_prof["pack_meta"]["domain_count"] == 6
    ai_names = [d["name_zh"] for d in ai_prof["competency_domains"]]
    assert ai_names == [
        "RAG 与知识检索",
        "Agent Harness 与编排",
        "Memory 与长上下文",
        "Eval 与线上可观测",
        "系统架构与并发",
        "生产稳定性与排障",
    ]

    # 2. Management-consulting workspace loads consulting domains dynamically from packs/management-consulting/
    mc_ws = Workspace(
        slug=f"mc-twin-{uuid4().hex[:8]}",
        name="Consulting Dynamic Workspace",
        industry_key="management_consulting",
        target_role="管理咨询顾问",
        target_level="senior_3_5",
    )
    db_session.add(mc_ws)
    await db_session.flush()

    mc_skill = await db_session.scalar(select(Skill).where(Skill.key == "mc-mece-structuring"))
    if mc_skill is None:
        mc_skill = Skill(key="mc-mece-structuring", name="MECE 商业案例拆解", description="MECE")
        db_session.add(mc_skill)
        await db_session.flush()
    for idx in range(1, 4):
        db_session.add(
            Evidence(
                workspace_id=mc_ws.id,
                skill_id=mc_skill.id,
                short_code=f"MC-EV-{idx}-{uuid4().hex[:5]}",
                kind="EXAM_ANSWER",
                grade="VERIFIED",
                title=f"Case {idx}",
                meta={
                    "assessed": True,
                    "assessment_mode": "OFFICIAL",
                    "independent": True,
                    "assistance": {},
                    "question_id": 8000 + idx,
                    "canonical_question_id": 8000 + idx,
                    "exam_id": 800 + idx,
                    "exam_question_id": 8000 + idx,
                    "judge_version": "judge-v2",
                    "validation_status": "VALID",
                    "calibration_status": "CALIBRATED",
                    "score": 4.5,
                    "max_points": 5.0,
                },
            )
        )
    await db_session.commit()

    app_mc = _build_w1_app(db_session, mc_ws)
    async with AsyncClient(transport=ASGITransport(app=app_mc), base_url="http://test") as client:
        mc_prof = (await client.get("/api/v1/twin/profile")).json()
    assert mc_prof["pack_meta"]["pack_id"] == "management-consulting"
    assert mc_prof["pack_meta"]["domain_count"] == len(mc_prof["competency_domains"]) == 6
    mc_keys = [d["key"] for d in mc_prof["competency_domains"]]
    assert "mc-mece-structuring" in mc_keys
    assert "mc-market-sizing-quant" in mc_keys
    assert "rag_retrieval" not in mc_keys
    assert "agent_orchestration" not in mc_keys
    mece_dom = next(d for d in mc_prof["competency_domains"] if d["key"] == "mc-mece-structuring")
    assert mece_dom["independent_count"] == 3
    assert mece_dom["calibrated"] is True
    assert mece_dom["status"] == "verified"
    assert mece_dom["score_estimate"] == 4.5

    # 3. Verify /mianjing skill directive explicitly binds probing to ProfileCard & project chips
    mianjing_md = (
        Path(__file__).resolve().parent.parent
        / "app"
        / "domains"
        / "study"
        / "skill_directives"
        / "mianjing.md"
    ).read_text(encoding="utf-8")
    assert "ProfileCard" in mianjing_md
    assert "把每道面经追问落到候选人的真实项目架构与技术权衡上" in mianjing_md
