"""TDD tests for W5-C2: Elastic Voice Mock Director (`mock_graph.py`), workflow, calibration grading, and Battle Report."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.tools import approve_tool_invocation
from app.ai.llm.adapter import LLMCallResult
from app.models import (
    AppSetting,
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    JdSource,
    LearningTask,
    PrivateModelCall,
    ProjectCard,
    Question,
    Skill,
    SkillState,
    StudySession,
    ToolInvocation,
    Workspace,
)


def _blueprint(**overrides):
    base = {
        "duration_options_minutes": [15, 30, 45],
        "default_duration_minutes": 30,
        "min_questions": 8,
        "per_question_probe_safety_cap": 6,
        "safety_max_turns": 30,
        "calibration_question_count": 2,
        "supports_inline_exhibit": False,
        "agenda_blocks": [
            {"id": "project_deep_dive", "title_zh": "核心项目架构与个人归因深挖", "target_minutes": 12},
            {"id": "jd_calibration", "title_zh": "JD 核心能力域标尺题", "target_minutes": 11},
            {"id": "tradeoff_failure", "title_zh": "权衡、故障边界与反问", "target_minutes": 7},
        ],
    }
    base.update(overrides)
    return base


def test_director_allows_5_plus_probes_caps_at_6_and_enforces_90s_and_min_8_questions() -> None:
    from app.ai.harness.workflow.mock_graph import (
        VoiceMockTurnSignal,
        advance_voice_mock_director,
    )

    bp = _blueprint()
    state = {
        "status": "active",
        "duration_minutes": 30,
        "base_duration_minutes": 30,
        "turns_count": 0,
        "valid_qa_count": 0,
        "current_block_index": 0,
        "current_question_index": 0,
        "current_question_probe_count": 0,
        "completed_blocks": [],
        "completed_calibration_count": 0,
        "total_calibration_count": 2,
        "agenda_items": [
            {"id": "t1", "block_id": "project_deep_dive", "title": "项目深挖 Q1", "is_calibration": False},
            {"id": "c1", "block_id": "jd_calibration", "title": "标尺题 Q1", "is_calibration": True},
            {"id": "c2", "block_id": "jd_calibration", "title": "标尺题 Q2", "is_calibration": True},
            {"id": "t2", "block_id": "tradeoff_failure", "title": "权衡与故障", "is_calibration": False},
        ],
    }
    sig_probe = VoiceMockTurnSignal(
        decision="probe_deeper",
        reason="需要继续追问幂等键与锁超时窗口",
        detected_habit_id=None,
        detected_habit_quote=None,
    )

    # Probe levels 1..6 all continue probing when block remaining > 90s
    cur = dict(state)
    for expected_probe in range(1, 7):
        res = advance_voice_mock_director(
            cur,
            sig_probe,
            elapsed_seconds=float(expected_probe * 60),
            blueprint=bp,
            current_block_remaining_seconds=300.0,
        )
        assert res.action == "probe_deeper"
        assert res.should_finish is False
        assert res.state["current_question_probe_count"] == expected_probe
        assert "[场控:" in res.tail_clock_directive
        assert "有效问答" in res.tail_clock_directive
        cur = res.state

    assert cur["current_question_probe_count"] == 6

    # Probe level 7 MUST be capped at 6 -> advances topic & resets probe count to 0
    capped = advance_voice_mock_director(
        cur,
        sig_probe,
        elapsed_seconds=420.0,
        blueprint=bp,
        current_block_remaining_seconds=300.0,
    )
    assert capped.action == "move_on"
    assert capped.should_finish is False
    assert capped.state["current_question_probe_count"] == 0
    assert capped.state["current_question_index"] == 1

    # Even with probe_count=1 and probe_deeper signal, block_remaining <= 90s forces move_on
    low_budget = advance_voice_mock_director(
        {**state, "current_question_probe_count": 1},
        sig_probe,
        elapsed_seconds=660.0,
        blueprint=bp,
        current_block_remaining_seconds=85.0,
    )
    assert low_budget.action == "move_on"
    assert low_budget.state["current_question_probe_count"] == 0

    # At 30m (1800s) with valid_qa_count < 8, Python MUST NOT finish prematurely (elastic +10m buffer)
    too_few = advance_voice_mock_director(
        {**state, "turns_count": 5, "valid_qa_count": 5, "current_question_index": 3},
        VoiceMockTurnSignal(decision="move_on", reason="块内完成"),
        elapsed_seconds=1805.0,
        blueprint=bp,
        current_block_remaining_seconds=60.0,
    )
    assert too_few.should_finish is False
    assert too_few.state["valid_qa_count"] == 6  # < 8

    # At 30m+ with valid_qa_count >= 8 and topics exhausted -> finishes cleanly
    enough = advance_voice_mock_director(
        {**state, "turns_count": 8, "valid_qa_count": 8, "current_question_index": 3, "completed_calibration_count": 2},
        VoiceMockTurnSignal(decision="move_on", reason="收尾完成"),
        elapsed_seconds=1810.0,
        blueprint=bp,
        current_block_remaining_seconds=30.0,
    )
    assert enough.should_finish is True
    assert enough.action == "finish"

    # Hard cap safety_max_turns=30 or duration+10m (2400s) ALWAYS stops
    hard_turns = advance_voice_mock_director(
        {**state, "turns_count": 29, "valid_qa_count": 4},
        sig_probe,
        elapsed_seconds=900.0,
        blueprint=bp,
        current_block_remaining_seconds=300.0,
    )
    assert hard_turns.should_finish is True


@pytest.mark.asyncio
async def test_extract_voice_mock_signal_validates_verbatim_habit_quote() -> None:
    from app.ai.harness.workflow.mock_graph import extract_voice_mock_signal

    class FakeAdapter:
        async def complete(self, messages, **kwargs):
            return LLMCallResult(
                ok=True,
                content=(
                    '{"decision":"probe_deeper","reason":"缺少代价分析",'
                    '"detected_habit_id":"no_tradeoff_or_cost",'
                    '"detected_habit_quote":"根本不存在的原话"}'
                ),
                finish_reason="stop",
                usage={"total_tokens": 50},
            )

    habits = [{"id": "no_tradeoff_or_cost", "title_zh": "不谈代价", "detect_rule_zh": "不谈代价", "applies_to": ["tech_qa"], "fix_hint_zh": "说明代价"}]
    sig, source = await extract_voice_mock_signal(
        "我用 Redis 缓存提升了接口吞吐量。",
        current_question="缓存方案如何设计？",
        habits=habits,
        adapter=FakeAdapter(),
        llm_config={"provider": "openai", "model": "gpt-4o-mini", "api_key": "sk-test", "base_url": "https://api.example.com/v1"},
    )
    assert source == "llm_structured"
    assert sig.decision == "probe_deeper"
    # Hallucinated quote MUST be stripped fail-closed!
    assert sig.detected_habit_id is None
    assert sig.detected_habit_quote is None


@pytest.mark.asyncio
async def test_consulting_voice_mock_exhibit_stuck_assisted_vs_independent_skill_state(
    monkeypatch, db_session
) -> None:
    from app.ai.eval import rubric_judge
    from app.domains.study import voice_mock_workflow as vmw

    ws = Workspace(
        slug="test-mc-" + uuid4().hex[:8],
        name="Consulting WS",
        industry_key="management_consulting",
        pack_id="management-consulting",
        target_role="管理咨询顾问",
        target_level="senior_3_5",
        is_demo=False,
    )
    db_session.add(ws)
    await db_session.commit()

    # Add a skill & 2 existing independent evidences on that skill so a 3rd unassisted crosses MIN_INDEPENDENT_OBSERVATIONS=3!
    from app.domains.bank.taxonomy import ensure_workspace_skills

    ws_skills = await ensure_workspace_skills(db_session, ws)
    target_skill = ws_skills[0].skill
    for idx in range(2):
        q_hist = Question(
            short_code=f"HIST-{uuid4().hex[:6]}",
            workspace_id=ws.id,
            title=f"历史独立题 {idx}",
            qtype="open",
            topic=target_skill.key,
            skill_id=target_skill.id,
            rubric={"points": [{"title": "结构完整", "detail": "MECE"}]},
            answer_html="<p>参考</p>",
        )
        db_session.add(q_hist)
        await db_session.flush()
        db_session.add(
            Evidence(
                short_code=f"EV-HIST-{idx}-{uuid4().hex[:4]}",
                workspace_id=ws.id,
                skill_id=target_skill.id,
                kind="EXAM_ANSWER",
                title=f"Hist {idx}",
                detail="PASS",
                grade="VERIFIED",
                support=0.6,
                occurred_at=datetime.now(timezone.utc) - timedelta(days=2 - idx),
                meta={
                    "assessed": True,
                    "assessment_mode": "OFFICIAL",
                    "independent": True,
                    "assistance": {},
                    "question_id": q_hist.id,
                    "canonical_question_id": q_hist.id,
                    "exam_id": 9990 + idx,
                    "exam_question_id": 9990 + idx,
                    "judge_version": "judge-v2",
                    "validation_status": "VALID",
                    "qtype": "open",
                    "score": 4.5,
                    "max_points": 5.0,
                },
            )
        )
    await db_session.commit()

    # Ensure no LLM is called unless our judge stub is called
    judge_calls: list[dict] = []

    async def fake_judge(adapter, *, question_id, answer_revision_id, title, skill_name, rubric, text, **kwargs):
        judge_calls.append({"question_id": question_id, "text": text, "rubric_version": rubric["rubric_version"]})
        crit = rubric["criteria"][0]
        return {
            "question_id": question_id,
            "answer_revision_id": answer_revision_id,
            "rubric_version": rubric["rubric_version"],
            "judge_version": "judge-v2",
            "validation_status": "VALID",
            "calibration_status": "CALIBRATED",
            "points": 4.0,
            "max_points": float(rubric.get("max_points", 5.0)),
            "verdict": "CORRECT",
            "overall_score": 80.0,
            "hit": [crit["title"]],
            "missing": [],
            "hits": [{"title": crit["title"]}],
            "misses": [],
            "reasoning": "定量计算与归因逻辑清晰。",
            "criterion_scores": [
                {
                    "criterion_id": crit["criterion_id"],
                    "title": crit["title"],
                    "score": 4,
                    "max_score": 4,
                    "answer_quotes": [text[:20]],
                    "satisfied_anchors": [f"{crit['criterion_id']}:4"],
                    "missing_points": [],
                    "reasoning_summary": "逻辑扎实",
                    "why_not_higher": "已达最高档",
                }
            ],
            "critical_errors": [],
        }

    monkeypatch.setattr(vmw, "judge_frozen_answer", fake_judge, raising=False)
    monkeypatch.setattr(rubric_judge, "judge_frozen_answer", fake_judge)

    ctx = SimpleNamespace(workspace_id=ws.id, is_owner=True, is_demo=False, channel="web", pack_id="management-consulting")

    # D1A rejects new consulting rooms. Prepare one pre-D1A room for the retained
    # exhibit/assistance/history assertions below; the temporary bypass is fixture-only.
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as frozen_start:
        await vmw.run_voice_mock_action("start", db_session, ctx, {"duration_minutes": 30, "pressure": "realistic"})
    assert frozen_start.value.detail["code"] == "PACK_CREATION_FROZEN"
    with monkeypatch.context() as historical_fixture:
        historical_fixture.setattr(vmw, "require_new_pack", lambda _pack: None)
        historical_room = await vmw.run_voice_mock_action("start", db_session, ctx, {"duration_minutes": 30, "pressure": "realistic"})

    # 1. Start Consulting voice mock (should select pre-built Exhibit + answer_key Case questions)
    started = historical_room
    assert started["ok"] is True
    sid = started["session_id"]
    exam_id = started["exam_id"]
    sess_row = await db_session.get(StudySession, sid)
    exam_row = await db_session.get(Exam, exam_id)
    assert sess_row is not None and sess_row.active_mode == "voice_mock"
    assert exam_row is not None and exam_row.kind == Exam.KIND_VOICE_MOCK
    assert len(exam_row.questions) == 2
    for eq in exam_row.questions:
        snap = eq.creation_snapshot or {}
        meta = (eq.question.generation_meta or {}) if eq.question else {}
        assert meta.get("exhibit") is not None
        assert meta.get("answer_key") is not None
        assert snap.get("exhibit") is not None

    # Force calibration #1 to be ASSISTED via "我卡住了", and calibration #2 to remain independent!
    vm_state = dict((sess_row.context or {})["voice_mock"])
    cal_items = [it for it in vm_state["agenda_items"] if it.get("is_calibration")]
    assert len(cal_items) == 2
    # Position pointer on calibration #1
    cal1_idx = next(i for i, it in enumerate(vm_state["agenda_items"]) if it.get("is_calibration"))
    vm_state["current_question_index"] = cal1_idx
    sess_row.context = {**sess_row.context, "voice_mock": vm_state}
    await db_session.flush()

    stuck_res = await vmw.run_voice_mock_action("stuck", db_session, ctx, {"session_id": sid})
    assert stuck_res["ok"] is True
    assert stuck_res["assisted"] is True
    assert stuck_res["hint"]

    # Record turn for calibration #1 (with hotword replacement & habit quote) -> prefix SHA256 stays constant
    t1 = await vmw.run_voice_mock_action(
        "turn",
        db_session,
        ctx,
        {
            "session_id": sid,
            "transcript": "我觉得是因为外卖占比上升拉低毛利，需要收缩补贴。",
            "raw_transcript": "我觉得是因为外卖占比上升拉低毛利，需要收缩补贴。",
            "elapsed_seconds": 620.0,
        },
    )
    prefix_sha_1 = t1["prefix_sha256"]
    assert "[场控:" in t1["turn_directives"]["voice_mock_clock"]

    # Advance to calibration #2 (UNASSISTED)
    sess_row = await db_session.get(StudySession, sid)
    vm_state = dict(sess_row.context["voice_mock"])
    cal2_idx = [i for i, it in enumerate(vm_state["agenda_items"]) if it.get("is_calibration")][1]
    vm_state["current_question_index"] = cal2_idx
    sess_row.context = {**sess_row.context, "voice_mock": vm_state}
    await db_session.flush()

    t2 = await vmw.run_voice_mock_action(
        "turn",
        db_session,
        ctx,
        {
            "session_id": sid,
            "transcript": "按单台关税差 4.2 万元测算，覆盖 2.4 亿元产线改造需要约 5715 台达到盈亏平衡。",
            "raw_transcript": "按单台关税差 4.2 万元测算，覆盖 2.4 亿元产线改造需要约 5715 台达到盈亏平衡。",
            "corrections": [{"raw": "5715台", "replaced": "5715 台", "hotword": "5715"}],
            "elapsed_seconds": 1080.0,
            "asr_seconds": 12.0,
        },
    )
    assert t2["prefix_sha256"] == prefix_sha_1  # Byte-constant messages[0] across turns!

    # Extend +10 min
    ext = await vmw.run_voice_mock_action("extend", db_session, ctx, {"session_id": sid})
    assert ext["duration_minutes"] == 40

    # Finish -> SUBMITTED -> returns calibration questions for 30s confirmation
    fin = await vmw.run_voice_mock_action("finish", db_session, ctx, {"session_id": sid})
    assert fin["status"] == Exam.STATUS_SUBMITTED
    assert len(fin["calibration_questions"]) == 2
    assert fin["calibration_questions"][0]["assisted"] is True
    assert fin["calibration_questions"][1]["assisted"] is False

    # Confirm transcript -> TRANSCRIPT_CONFIRMED -> rubric_judge runs unmodified -> updates SkillState ONLY for unassisted!
    # Re-assign calibration #1's skill to a distinct skill if needed, or verify exact evidence independence!
    conf = await vmw.run_voice_mock_action(
        "confirm_transcript",
        db_session,
        ctx,
        {
            "session_id": sid,
            "confirmations": [
                {"order_no": 1, "transcript": "我觉得是因为外卖占比上升拉低毛利，需要收缩补贴。"},
                {"order_no": 2, "transcript": "按单台关税差 4.2 万元测算，覆盖 2.4 亿元产线改造需要约 5715 台达到盈亏平衡。"},
            ],
        },
    )
    assert conf["ok"] is True
    assert len(judge_calls) == 2

    await db_session.refresh(exam_row)
    assert exam_row.status == Exam.STATUS_COMPLETED
    eq1, eq2 = exam_row.questions[0], exam_row.questions[1]
    assert (eq1.frozen_snapshot or {}).get("independence", {}).get("eligible_for_independent_verification") is False
    assert (eq1.frozen_snapshot or {}).get("assistance", {}).get("used") is True
    assert (eq2.frozen_snapshot or {}).get("independence", {}).get("eligible_for_independent_verification") is True

    # Verify SkillState only updated from unassisted calibration question (eq2), NOT assisted eq1!
    evs = (await db_session.scalars(select(Evidence).where(Evidence.workspace_id == ws.id, Evidence.source_ref.like(f"exam:{exam_id}#%")))).all()
    assert len(evs) == 2
    ev_by_ref = {e.source_ref: e for e in evs}
    assert ev_by_ref[f"exam:{exam_id}#q1"].meta["independent"] is False
    assert ev_by_ref[f"exam:{exam_id}#q2"].meta["independent"] is True

    # Battle report includes real cost & 1 PolicyDecisionCard batch ToolInvocation for RETEST
    report = conf["battle_report"]
    assert "cost_summary" in report
    assert "jd_match" in report
    assert "block_breakdown" in report
    assert "scripts_90s" in report
    batch_prop = report.get("retest_batch_proposal")
    assert batch_prop is not None and batch_prop["invocation_id"]
    inv_row = await db_session.get(ToolInvocation, batch_prop["invocation_id"])
    assert inv_row is not None and inv_row.status == ToolInvocation.STATUS_PENDING

    # Approving batch proposal creates LearningTask + 1/3/7d RETEST
    approved = await approve_tool_invocation(db_session, ws.id, inv_row.id, channel="web", is_owner=True)
    assert approved["status"] == ToolInvocation.STATUS_EXECUTED
    retests = (
        await db_session.scalars(
            select(LearningTask).where(LearningTask.workspace_id == ws.id, LearningTask.kind == LearningTask.KIND_RETEST)
        )
    ).all()
    assert len(retests) >= 3  # 1, 3, 7 day RETEST chain


@pytest.mark.asyncio
async def test_assisted_only_calibration_never_updates_skill_state(monkeypatch, db_session, test_workspace) -> None:
    from app.domains.bank.taxonomy import ensure_workspace_skills
    from app.domains.study import voice_mock_workflow as vmw

    ws_skills = await ensure_workspace_skills(db_session, test_workspace)
    sk = ws_skills[0].skill

    # Seed 2 independent evidences + initial SkillState (evidence_coverage=2, level=None)
    for idx in range(2):
        q_hist = Question(
            short_code=f"H-{uuid4().hex[:6]}",
            workspace_id=test_workspace.id,
            title=f"Prior {idx}",
            qtype="open",
            topic=sk.key,
            skill_id=sk.id,
            rubric={"points": [{"title": "机制", "detail": "解释机制"}]},
        )
        db_session.add(q_hist)
        await db_session.flush()
        db_session.add(
            Evidence(
                short_code=f"EV-P-{idx}-{uuid4().hex[:4]}",
                workspace_id=test_workspace.id,
                skill_id=sk.id,
                kind="EXAM_ANSWER",
                title="Prior",
                detail="OK",
                grade="VERIFIED",
                support=0.6,
                meta={
                    "assessed": True,
                    "assessment_mode": "OFFICIAL",
                    "independent": True,
                    "assistance": {},
                    "question_id": q_hist.id,
                    "canonical_question_id": q_hist.id,
                    "exam_id": 8800 + idx,
                    "exam_question_id": 8800 + idx,
                    "judge_version": "judge-v2",
                    "validation_status": "VALID",
                    "qtype": "open",
                    "score": 4.0,
                    "max_points": 5.0,
                },
            )
        )
    await db_session.commit()
    from app.domains.assessment.competency import recompute_skill_states

    await recompute_skill_states(db_session, test_workspace.id)
    await db_session.commit()
    before_state = await db_session.scalar(
        select(SkillState).where(SkillState.workspace_id == test_workspace.id, SkillState.skill_id == sk.id)
    )
    assert before_state is not None and before_state.evidence_coverage == 2 and before_state.estimated_level is None

    async def fake_judge(adapter, *, question_id, answer_revision_id, title, skill_name, rubric, text, **kwargs):
        crit = rubric["criteria"][0]
        return {
            "question_id": question_id,
            "answer_revision_id": answer_revision_id,
            "rubric_version": rubric["rubric_version"],
            "judge_version": "judge-v2",
            "validation_status": "VALID",
            "calibration_status": "CALIBRATED",
            "points": 5.0,
            "max_points": float(rubric.get("max_points", 5.0)),
            "verdict": "CORRECT",
            "overall_score": 100.0,
            "hit": [crit["title"]],
            "missing": [],
            "hits": [{"title": crit["title"]}],
            "misses": [],
            "reasoning": "Good",
            "criterion_scores": [
                {
                    "criterion_id": crit["criterion_id"],
                    "title": crit["title"],
                    "score": 4,
                    "max_score": 4,
                    "answer_quotes": [text[:10]],
                    "satisfied_anchors": [f"{crit['criterion_id']}:4"],
                    "missing_points": [],
                    "reasoning_summary": "Good",
                    "why_not_higher": "Top",
                }
            ],
            "critical_errors": [],
        }

    monkeypatch.setattr(vmw, "judge_frozen_answer", fake_judge, raising=False)
    ctx = SimpleNamespace(workspace_id=test_workspace.id, is_owner=True, is_demo=False, channel="web")
    started = await vmw.run_voice_mock_action("start", db_session, ctx, {"calibration_question_count": 1})
    sid = started["session_id"]

    # Jump to calibration question & submit a major manual rewrite with edit_reason -> ASSISTED!
    sess_row = await db_session.get(StudySession, sid)
    vm_state = dict(sess_row.context["voice_mock"])
    cal_idx = next(i for i, it in enumerate(vm_state["agenda_items"]) if it.get("is_calibration"))
    vm_state["current_question_index"] = cal_idx
    sess_row.context = {**sess_row.context, "voice_mock": vm_state}
    await db_session.flush()

    await vmw.run_voice_mock_action(
        "turn",
        db_session,
        ctx,
        {"session_id": sid, "transcript": "初步思路是用缓存。", "raw_transcript": "初步思路是用缓存。", "elapsed_seconds": 120.0},
    )
    await vmw.run_voice_mock_action("finish", db_session, ctx, {"session_id": sid})
    await vmw.run_voice_mock_action(
        "confirm_transcript",
        db_session,
        ctx,
        {
            "session_id": sid,
            "confirmations": [
                {
                    "order_no": 1,
                    "transcript": "完整重写：通过布隆过滤器防穿透，分布式锁防击穿，随机过期防雪崩并做降级熔断。",
                    "is_major_edit": True,
                    "edit_reason": "口误漏掉了核心缓存机制，手动补全",
                }
            ],
        },
    )
    await db_session.refresh(before_state)
    # SkillState MUST NOT change (stays evidence_coverage=2, estimated_level=None)
    assert before_state.evidence_coverage == 2
    assert before_state.estimated_level is None


@pytest.mark.asyncio
async def test_daily_mock_limit_blocks_third_run_and_allows_byok_and_24h_pause_auto_finishes(
    monkeypatch, db_session, test_workspace
) -> None:
    from app.domains.study import voice_mock_workflow as vmw
    from app.platform.runtime import profile as profile_mod

    ctx = SimpleNamespace(workspace_id=test_workspace.id, is_owner=False, is_demo=False, channel="web")

    # Ensure cloud quota enforcement (daily_spend_fuse_cny=40.0) and non-BYOK
    monkeypatch.setattr(vmw, "get_profile_defaults", lambda: profile_mod._CLOUD_DEFAULTS)

    # 1st and 2nd voice mocks succeed
    s1 = await vmw.run_voice_mock_action("start", db_session, ctx, {"fast_8q": True})
    assert s1["ok"] is True
    s2 = await vmw.run_voice_mock_action("start", db_session, ctx, {"fast_8q": True})
    assert s2["ok"] is True

    # 3rd voice mock on same Asia/Shanghai day MUST be blocked with BYOK navigation prompt!
    s3 = await vmw.run_voice_mock_action("start", db_session, ctx, {"fast_8q": True})
    assert s3["ok"] is False
    assert s3["error_code"] == "DAILY_MOCK_LIMIT_REACHED"
    assert s3["ui_navigate"] == "/settings?tab=models"

    # When workspace configures BYOK, 3rd run is unlimited!
    monkeypatch.setattr(vmw, "_workspace_has_byok", AsyncMock(return_value=True))
    s3_byok = await vmw.run_voice_mock_action("start", db_session, ctx, {"fast_8q": True})
    assert s3_byok["ok"] is True

    # Pause & >24h resume auto-finishes with battle report
    sid = s3_byok["session_id"]
    p_res = await vmw.run_voice_mock_action("pause", db_session, ctx, {"session_id": sid, "elapsed_seconds": 300.0})
    assert p_res["status"] == "paused"

    sess_row = await db_session.get(StudySession, sid)
    vm_state = dict(sess_row.context["voice_mock"])
    vm_state["paused_at"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    sess_row.context = {**sess_row.context, "voice_mock": vm_state}
    await db_session.flush()

    resumed = await vmw.run_voice_mock_action("resume", db_session, ctx, {"session_id": sid})
    assert resumed["ok"] is True
    assert resumed["auto_finished"] is True
    assert resumed["reason"] == "paused_over_24h"
    assert "battle_report" in resumed


@pytest.mark.asyncio
async def test_voice_mock_api_router_and_demo_guard(db_session, test_workspace) -> None:
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api.deps import get_workspace
    from app.api.v1.voice_mock import router as vm_router
    from app.db import get_session

    app = FastAPI()
    app.include_router(vm_router, prefix="/api/v1")
    app.dependency_overrides[get_workspace] = lambda: test_workspace
    app.dependency_overrides[get_session] = lambda: db_session

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        st = await client.post("/api/v1/voice-mock/start", json={"fast_8q": True, "duration_minutes": 15})
        assert st.status_code == 200 and st.json()["ok"] is True
        sid = st.json()["session_id"]

        ext = await client.post(f"/api/v1/voice-mock/{sid}/extend")
        assert ext.status_code == 200 and ext.json()["duration_minutes"] == 25

        # Demo workspace MUST be blocked fail-closed with 403!
        demo_ws = await db_session.scalar(select(Workspace).where(Workspace.slug == "demo"))
        if demo_ws is None:
            demo_ws = Workspace(slug="demo", name="Demo", is_demo=True, industry_key="ai_engineering", pack_id="ai-engineering")
            db_session.add(demo_ws)
            await db_session.flush()
        app.dependency_overrides[get_workspace] = lambda: demo_ws
        blocked = await client.post("/api/v1/voice-mock/start", json={"fast_8q": True})
        assert blocked.status_code == 403


@pytest.mark.asyncio
async def test_voice_mock_owner_byok_frozen_snapshot_and_judge_error_422(db_session, monkeypatch) -> None:
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select
    from app.ai.eval.rubric_contract import AssessmentJudgeError
    from app.api.deps import get_workspace
    from app.api.v1.voice_mock import router as vm_router
    from app.db import get_session
    import copy
    from app.domains.study import voice_mock_workflow as vmw
    from app.models import AppSetting, AuthAccount, User
    from app.platform.auth.secret_storage import KEY_ENV, seal_setting
    from cryptography.fernet import Fernet

    monkeypatch.setenv(KEY_ENV, Fernet.generate_key().decode("ascii"))
    orig_llm_row = await db_session.get(AppSetting, "llm")
    orig_sharing_row = await db_session.get(AppSetting, "llm_sharing")
    orig_llm_val = copy.deepcopy(orig_llm_row.value) if orig_llm_row is not None else None
    orig_sharing_val = copy.deepcopy(orig_sharing_row.value) if orig_sharing_row is not None else None

    owner_user = User(email="owner-vm@example.com", display_name="Owner VM User")
    db_session.add(owner_user)
    await db_session.flush()

    owner_ws = Workspace(
        slug="owner-vm-ws",
        name="Owner VM",
        industry_key="ai_engineering",
        pack_id="ai-engineering",
        is_demo=False,
    )
    db_session.add(owner_ws)
    await db_session.flush()

    owner_acct = AuthAccount(
        username="owner_vm_acct",
        display_name="Owner VM Account",
        user_id=owner_user.id,
        workspace_id=owner_ws.id,
        is_owner=True,
    )
    db_session.add(owner_acct)
    await db_session.flush()
    owner_ws.owner_account_id = owner_acct.id
    try:
        await db_session.merge(
            AppSetting(
                key="llm",
                value=seal_setting(
                    "llm",
                    {
                        "provider": "openai",
                        "model": "gpt-4o-mini",
                        "base_url": "https://api.openai.com/v1",
                        "api_key": "sk-owner-byok-key-123456",
                    },
                ),
            )
        )
        await db_session.merge(AppSetting(key="llm_sharing", value={"enabled": False, "per_workspace_daily_limit_cny": "10"}))
        await db_session.flush()

        # Non-null owner_account_id MUST still resolve is_owner=True even with sharing disabled!
        cfg = await vmw._resolve_llm_cfg_for_ws(db_session, owner_ws.id)
        assert cfg.get("source") != "denied"
        assert cfg.get("api_key") == "sk-owner-byok-key-123456"

        q = Question(
            short_code="Q-VM-OWN1",
            workspace_id=owner_ws.id,
            title="Original Frozen Title",
            qtype="open",
            topic="agent",
            difficulty=3,
            rubric={"points": [{"title": "机制设计", "detail": "说明幂等与重试"}]},
            answer_html="说明幂等键与退避策略。",
        )
        db_session.add(q)
        await db_session.commit()

        app = FastAPI()
        app.include_router(vm_router, prefix="/api/v1")
        app.dependency_overrides[get_workspace] = lambda: owner_ws
        app.dependency_overrides[get_session] = lambda: db_session

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            st = await client.post(
                "/api/v1/voice-mock/start",
                json={"fast_8q": False, "calibration_question_count": 1, "duration_minutes": 30},
            )
            assert st.status_code == 200 and st.json()["ok"] is True
            sid = st.json()["session_id"]
            exam_id = st.json()["exam_id"]

            eq = await db_session.scalar(select(ExamQuestion).where(ExamQuestion.exam_id == exam_id))
            assert eq is not None
            assert isinstance((eq.creation_snapshot or {}).get("rubric"), dict)
            assert (eq.creation_snapshot or {}).get("question_version")
            live_q = await db_session.get(Question, eq.question_id)
            assert live_q is not None
            orig_title = live_q.title
            assert (eq.creation_snapshot or {}).get("title") == orig_title

            # Mutate live Question row BEFORE grading: frozen creation_snapshot MUST govern!
            live_q.title = "Mutated Live Title Should Not Leak"
            live_q.rubric = {"review_required": True}
            await db_session.commit()

            async def _fake_judge(*args, **kwargs):
                assert kwargs.get("title") == orig_title
                return {
                    "points": 4.0,
                    "max_points": 5.0,
                    "verdict": "CORRECT",
                    "judge_version": "judge-v2",
                    "validation_status": "VALID",
                    "calibration_status": "CALIBRATED",
                    "hit": ["机制设计"],
                    "missing": [],
                    "reasoning": "Frozen snapshot verified",
                }

            monkeypatch.setattr(vmw, "judge_frozen_answer", _fake_judge)
            conf = await client.post(
                f"/api/v1/voice-mock/{sid}/confirm-transcript",
                json={"confirmations": [{"order_no": eq.order_no, "transcript": "使用幂等键防重放。"}]},
            )
            assert conf.status_code == 200
            cal = conf.json()["battle_report"]["calibration_results"][0]
            assert cal["title"] == orig_title

            # AssessmentJudgeError MUST map to 422 rather than 404!
            async def _err_judge(*args, **kwargs):
                raise AssessmentJudgeError("RUBRIC_INVALID", "Rubric contract mismatch")

            monkeypatch.setattr(vmw, "judge_frozen_answer", _err_judge)
            bad = await client.post(
                f"/api/v1/voice-mock/{sid}/confirm-transcript",
                json={"confirmations": [{"order_no": eq.order_no, "transcript": "重评触发裁判异常。"}]},
            )
            assert bad.status_code == 422
    finally:
        for k, prev in (("llm", orig_llm_val), ("llm_sharing", orig_sharing_val)):
            cur = await db_session.get(AppSetting, k)
            if prev is None and cur is not None:
                await db_session.delete(cur)
            elif prev is not None:
                await db_session.merge(AppSetting(key=k, value=prev))
        await db_session.commit()
