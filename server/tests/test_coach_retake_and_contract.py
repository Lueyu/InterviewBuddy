"""TDD tests for dual-mode coach contract, messages[0] pinning, coach_retake_card validator, and /api/v1/twin endpoints."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from app.ai.harness.contracts.specs import PolicyPrincipal
from app.ai.memory.post_turn import _extract_prefix_pin_patch
from app.api.deps import get_session, get_workspace, get_workspace_principal
from app.api.v1.twin import router as twin_router
from app.domains.learning.delivery_habits import record_habit_turn_observation
from app.domains.study.chat.channels import fit_messages
from app.domains.study.chat.ports import (
    _compose_request,
    apply_prefix_pins_to_session,
    assemble_study_blocks_and_prose,
)
from app.domains.study.chat.turn_loader import _gather_sources, _load_turn
from app.domains.study.coach_contract import (
    COACH_RETAKE_VISUAL_SPEC,
    JD_BATTLEGROUND_VISUAL_SPEC,
    MAX_AUTO_RETAKE_CARDS_PER_SESSION,
    SESSION_COACH_FEEDBACK_SETTING,
    validate_coach_retake_card,
)
from app.models import (
    JdSource,
    MemoryItem,
    Project,
    ProjectCard,
    Skill,
    SkillState,
    StudyMessage,
    StudySession,
)
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


def _build_twin_test_app(db_session, ws) -> FastAPI:
    app = FastAPI()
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


def test_session_coach_feedback_setting_metadata():
    s = SESSION_COACH_FEEDBACK_SETTING
    assert s.path == "session.coach_feedback"
    assert s.risk == "T1"
    assert len(s.description) >= 12
    assert len(s.synonyms) >= 2
    assert sum(1 for syn in s.synonyms if syn in s.description) >= 2
    assert COACH_RETAKE_VISUAL_SPEC.kind == "coach_retake_card"
    assert JD_BATTLEGROUND_VISUAL_SPEC.kind == "jd_battleground_card"


def test_coach_retake_validator_strict_anti_hallucination_capping_and_visual_dedup():
    user_answer = "我们当时用了 Redis 分布式锁加上幂等表，大概压测能抗三千并发吧。"

    # 1. Non-verbatim quote or unknown habit -> strips delivery_issue cleanly!
    res_fake_quote, err1 = validate_coach_retake_card(
        {
            "card_type": "coach_retake_card",
            "content_points": ["说明 Redis 锁续期 watch-dog 与 DB 唯一键兜底"],
            "script_90s": "我在 Gateway 里通过 Redis + 唯一索引保障幂等。",
            "evidence_anchors": ["Gateway outbox.py:L12-48"],
            "delivery_issue": {
                "habit_id": "missing_quant_metrics",
                "user_quote": "绝对不存在的幻觉原话",
                "coach_tip": "把大概换成具体压测数值。",
            },
        },
        user_answer=user_answer,
        pack_id="ai-engineering",
        coach_feedback="on",
        auto_retake_count=0,
    )
    assert err1 is None and res_fake_quote is not None
    assert res_fake_quote.get("delivery_issue") is None

    # 2. Valid verbatim quote + evidence anchor keeps 1 delivery_issue and script_90s
    res_valid, err2 = validate_coach_retake_card(
        {
            "card_type": "coach_retake_card",
            "content_points": ["点明幂等主键冲突后的补偿流程"],
            "script_90s": "我在 Gateway 通过幂等键实现三千并发零重复扣费。",
            "evidence_anchors": ["Gateway outbox.py:L12-48"],
            "delivery_issue": {
                "habit_id": "missing_quant_metrics",
                "user_quote": "大概压测能抗三千并发吧",
                "coach_tip": "去掉模糊限定词，直接报实测数字。",
            },
        },
        user_answer=user_answer,
        pack_id="ai-engineering",
        coach_feedback="on",
        auto_retake_count=1,
    )
    assert err2 is None and res_valid is not None
    assert res_valid["delivery_issue"]["habit_id"] == "missing_quant_metrics"
    assert res_valid["script_90s"] is not None

    # 3. Missing evidence_anchors degrades script_90s to None (only content_points kept)
    res_no_anchor, _ = validate_coach_retake_card(
        {
            "card_type": "coach_retake_card",
            "content_points": ["补齐你的真实项目案例证据"],
            "script_90s": "不应在无证据锚点时生成完整代答逐字稿。",
            "evidence_anchors": [],
        },
        user_answer=user_answer,
        pack_id="ai-engineering",
    )
    assert res_no_anchor is not None
    assert res_no_anchor["script_90s"] is None
    assert len(res_no_anchor["content_points"]) == 1

    # 4. coach_feedback == "off" suppresses auto-cards unless force_retake=True
    suppressed_off, _ = validate_coach_retake_card(
        {"content_points": ["要点A"], "evidence_anchors": ["mem:1"]},
        user_answer=user_answer,
        coach_feedback="off",
        auto_retake_count=0,
        force_retake=False,
    )
    assert suppressed_off is None

    forced_off, _ = validate_coach_retake_card(
        {"content_points": ["要点A"], "evidence_anchors": ["mem:1"], "force_retake": True},
        user_answer=user_answer,
        coach_feedback="off",
        auto_retake_count=5,
        force_retake=True,
    )
    assert forced_off is not None

    # 5. >= 3 auto cards per session suppresses 4th auto-card
    suppressed_cap, _ = validate_coach_retake_card(
        {"content_points": ["要点A"], "evidence_anchors": ["mem:1"]},
        user_answer=user_answer,
        coach_feedback="on",
        auto_retake_count=MAX_AUTO_RETAKE_CARDS_PER_SESSION,
        force_retake=False,
    )
    assert suppressed_cap is None

    # 6. visual_dedup.assemble_study_blocks_and_prose enforces coach_retake_card validation cleanly!
    trace: dict = {"coach_context": {"user_answer": user_answer, "pack_id": "ai-engineering", "coach_feedback": "on", "auto_retake_count": 0}}
    _, _, blocks = assemble_study_blocks_and_prose(
        raw_text="这里可以顺一下表达。",
        sources=[],
        tool_blocks=[
            {
                "kind": "coach_retake_card",
                "data": {
                    "content_points": ["先给结论再给数据"],
                    "script_90s": "逐字稿示例",
                    "evidence_anchors": [],
                    "delivery_issue": {"habit_id": "missing_quant_metrics", "user_quote": "幻觉引文", "coach_tip": "去掉模糊词"},
                },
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
    assert blocks[0]["data"]["delivery_issue"] is None
    assert blocks[0]["data"]["script_90s"] is None


@pytest.mark.asyncio
async def test_study_chat_messages0_sha256_byte_constant_while_tail_recall_updates(db_session, test_workspace):
    proj = Project(
        workspace_id=test_workspace.id,
        name="PinCheckProj",
        repo_url="https://github.com/test/pin-check",
        owner="test",
        repo="pin-check",
        status="active",
    )
    db_session.add(proj)
    await db_session.flush()
    db_session.add(
        MemoryItem(
            workspace_id=test_workspace.id,
            mtype="ProjectDecision",
            content="INITIAL_FACT Redis 幂等键 TTL 24 小时",
            tier="long_term",
            status=MemoryItem.STATUS_ACTIVE,
            source="code_ast",
            meta={"project_id": proj.id},
        )
    )
    sess = StudySession(
        workspace_id=test_workspace.id,
        title="Twin Prefix Pin Check",
        status="active",
        active_mode="free",
        context={"topic": "Redis 幂等键架构", "target_role": "ai_agent_engineer"},
    )
    db_session.add(sess)
    await db_session.flush()
    req1_id = f"req1-{uuid4().hex[:8]}"
    exp_future = datetime.now(timezone.utc) + timedelta(minutes=10)
    u1 = StudyMessage(session_id=sess.id, request_id=req1_id, role="user", content="为什么用 Redis 做幂等键？", status="completed", action="explain")
    db_session.add(u1)
    await db_session.flush()
    a1 = StudyMessage(
        session_id=sess.id,
        request_id=req1_id,
        role="assistant",
        content="",
        status="generating",
        action="explain",
        attempt=1,
        expires_at=exp_future,
        coach={"parent_message_id": u1.id},
    )
    db_session.add(a1)
    await db_session.commit()

    async def _save_stage(_stage: str) -> None:
        return None

    # Turn 1 load + compose + post_turn pin persistence
    turn1 = await _load_turn(db_session, a1.id, 1, {}, {})
    await _gather_sources(db_session, turn1, 10.0, _save_stage)
    _compose_request(turn1, {}, "zh-CN")
    msgs1 = fit_messages(turn1["request_data"], turn1["question"], turn1["instruction"], 24000, language="zh-CN")
    msg0_turn1 = msgs1[0]["content"]
    sha_turn1 = hashlib.sha256(msg0_turn1.encode("utf-8")).hexdigest()
    assert "Scenario A" in msg0_turn1 or "A 类" in msg0_turn1
    assert "Scenario B" in msg0_turn1 or "B 类" in msg0_turn1
    assert "INITIAL_FACT" in msg0_turn1

    pins1 = _extract_prefix_pin_patch(turn1)
    if pins1:
        await apply_prefix_pins_to_session(db_session, session_id=int(turn1["row"].id), pins=pins1)
    a1.status = "completed"
    a1.content = "项目里用 Redis 幂等键..."
    await db_session.commit()
    await db_session.refresh(sess)

    # Between turns: supersede fact + retire a delivery_habit!
    db_session.add(
        MemoryItem(
            workspace_id=test_workspace.id,
            mtype="ProjectDecision",
            content="MID_SESSION_CORRECTION 实际主存储是 PostgreSQL 唯一约束 + Redis 预拦截。",
            tier="long_term",
            status=MemoryItem.STATUS_ACTIVE,
            source="user_statement",
            meta={"project_id": proj.id, "corrected": True},
            created_at=datetime.now(timezone.utc),
        )
    )
    await record_habit_turn_observation(
        db_session,
        test_workspace.id,
        habit_id="no_governing_thought",
        session_id=sess.id,
        scenario="project_intro",
        hit=True,
        user_quote="就是说我们先做了",
        user_answer="就是说我们先做了缓存。",
        pack_id="ai-engineering",
    )
    await record_habit_turn_observation(
        db_session,
        test_workspace.id,
        habit_id="no_governing_thought",
        session_id=sess.id + 1,
        scenario="project_intro",
        hit=True,
        user_quote="大概就这样",
        user_answer="大概就这样吧。",
        pack_id="ai-engineering",
    )
    for sc in ("project_intro", "sysdesign_answer", "tech_qa"):
        await record_habit_turn_observation(
            db_session,
            test_workspace.id,
            habit_id="no_governing_thought",
            session_id=sess.id + 2,
            scenario=sc,
            hit=False,
            pack_id="ai-engineering",
        )
    await db_session.commit()

    # Turn 2 in SAME session
    req2_id = f"req2-{uuid4().hex[:8]}"
    u2 = StudyMessage(
        session_id=sess.id,
        request_id=req2_id,
        role="user",
        content="那 Redis 宕机怎么办？幂等如何保证？",
        status="completed",
        action="explain",
        coach={"parent_message_id": a1.id},
    )
    db_session.add(u2)
    await db_session.flush()
    a2 = StudyMessage(
        session_id=sess.id,
        request_id=req2_id,
        role="assistant",
        content="",
        status="generating",
        action="explain",
        attempt=1,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        coach={"parent_message_id": u2.id},
    )
    db_session.add(a2)
    await db_session.commit()

    turn2 = await _load_turn(db_session, a2.id, 1, {}, {})
    await _gather_sources(db_session, turn2, 10.0, _save_stage)
    _compose_request(turn2, {}, "zh-CN")
    msgs2 = fit_messages(turn2["request_data"], turn2["question"], turn2["instruction"], 24000, language="zh-CN")
    msg0_turn2 = msgs2[0]["content"]
    sha_turn2 = hashlib.sha256(msg0_turn2.encode("utf-8")).hexdigest()

    assert sha_turn1 == sha_turn2, "messages[0] SHA-256 drifted between turns!"
    directives_text = str((turn2["request_data"] or {}).get("turn_directives") or {})
    assert "MID_SESSION_CORRECTION" in directives_text
    assert "no_governing_thought" in directives_text or "结论后置" in directives_text


@pytest.mark.asyncio
async def test_twin_api_endpoints_facts_retake_assisted_zero_skill_mutation_and_jd_battleground(db_session, test_workspace):
    proj = Project(
        workspace_id=test_workspace.id,
        name="TwinAPIProj",
        repo_url="https://github.com/test/twin-api",
        owner="test",
        repo="twin-api",
        status="active",
    )
    sk = Skill(key=f"agent_{uuid4().hex[:4]}", name="Agent Orchestration", description="Multi-agent", dimensions=["depth"])
    db_session.add_all([proj, sk])
    await db_session.flush()

    st = SkillState(
        workspace_id=test_workspace.id,
        skill_id=sk.id,
        estimated_level=3,
        confidence=0.8,
        evidence_coverage=70,
        status=SkillState.STATUS_MEETS_TARGET,
        updated_at=datetime.now(timezone.utc),
    )
    old_mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="OLD_WRONG_MEM 当初用了单线程同步队列。",
        tier="long_term",
        status=MemoryItem.STATUS_ACTIVE,
        source="code_ast",
        meta={"project_id": proj.id},
    )
    jd = JdSource(
        workspace_id=test_workspace.id,
        title="Senior Agent Engineer",
        company="OpenAI-Like",
        role="ai_agent_engineer",
        level="P7",
        source_type="paste",
        raw_text="Multi-agent orchestration, HNSW RAG, RLHF evaluation",
        parsed={
            "requirements": [
                {"text": "Multi-agent orchestration & ReAct loop", "topic": "Agent Orchestration"},
                {"text": "Hybrid RAG with HNSW tuning", "topic": "Hybrid RAG"},
                {"text": "RLHF PPO alignment pipeline", "topic": "RLHF"},
            ]
        },
        status="active",
    )
    db_session.add_all([st, old_mem, jd])
    await db_session.flush()
    db_session.add(
        ProjectCard(
            workspace_id=test_workspace.id,
            project_id=proj.id,
            card_id=f"pc-twin-{uuid4().hex[:6]}",
            schema_version="project-card.v1",
            phase="fast",
            commit_sha="deadbeef",
            repo_name="TwinAPIProj",
            summary="Multi-agent orchestration and Hybrid RAG gateway.",
            card_json={"decisions": [{"title": "Multi-agent orchestration", "provenance": "repository_observation"}]},
            coverage_json={"score": 0.9, "dimensions": []},
            authorship_json={"available": True, "commit_share": 0.9},
            redaction_report={"secrets_redacted_count": 0},
            answerability_score=0.92,
            source="cli",
        )
    )
    sess = StudySession(workspace_id=test_workspace.id, title="Retake Session", status="active", active_mode="free", context={})
    db_session.add(sess)
    await db_session.commit()

    app = _build_twin_test_app(db_session, test_workspace)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. GET /profile
        r_prof = await client.get("/api/v1/twin/profile")
        assert r_prof.status_code == 200
        assert "blocks" in r_prof.json()

        # 2. POST /facts/correct -> supersedes old_mem, writes user_statement, logs T1 audit
        r_corr = await client.post(
            "/api/v1/twin/facts/correct",
            json={"memory_id": old_mem.id, "corrected_content": "实际用 asyncio 并发队列 + Outbox"},
        )
        assert r_corr.status_code == 200
        await db_session.refresh(old_mem)
        assert old_mem.status == MemoryItem.STATUS_SUPERSEDED

        r_prof2 = await client.get("/api/v1/twin/profile")
        assert "OLD_WRONG_MEM" not in str(r_prof2.json())

        # 3. POST /jd-battleground -> 🟢 / 🟡 / 🔴
        r_jd = await client.post("/api/v1/twin/jd-battleground", json={"jd_id": jd.id, "duration_minutes": 30})
        assert r_jd.status_code == 200
        bg = r_jd.json()
        assert len(bg["green_home"]) >= 1
        assert len(bg["red_danger"]) >= 1
        assert bg["duration_minutes"] == 30

        # 4. POST /retake with covered_mode=True ("遮住重说") -> records ASSISTED, ZERO SkillState update!
        before_level = st.estimated_level
        before_cov = st.evidence_coverage
        r_retake = await client.post(
            "/api/v1/twin/retake",
            json={
                "session_id": sess.id,
                "question": "介绍你的 Multi-agent 编排架构",
                "user_answer": "我们先立架构结论再展开三个关键权衡。",
                "covered_mode": True,
                "force_retake": True,
            },
        )
        assert r_retake.status_code == 200
        ret_json = r_retake.json()
        assert ret_json["assistance"] == "ASSISTED"
        assert ret_json["skill_state_mutated"] is False
        await db_session.refresh(st)
        assert st.estimated_level == before_level
        assert st.evidence_coverage == before_cov

        # 5. PUT /agent-md secret rejected
        r_sec = await client.put("/api/v1/twin/agent-md", json={"explain_items": ["sk-secret1234567890abcdef"]})
        assert r_sec.status_code == 400


@pytest.mark.asyncio
async def test_render_visual_twin_specs_and_coach_context_wiring(db_session, test_workspace) -> None:
    from app.ai.harness.registry import ensure_plugins_bootstrapped
    from app.ai.harness.tools.generic.visual_tool import validate_render_visual_call
    from app.domains.learning.delivery_habits import (
        STATUS_MASTERED_RETIRED,
        ack_retired_habit_notices,
        peek_retired_habit_notices,
    )
    from app.domains.study.chat.ports import assemble_study_blocks_and_prose
    from app.domains.study.coach_contract import load_twin_session_pins, validate_coach_retake_visual_call

    ensure_plugins_bootstrapped()

    retake_blk, retake_err = validate_render_visual_call(
        "coach_retake_card",
        {
            "title": "重构口径",
            "content_points": ["先给 QPS 对比", "补充 OOM 降级"],
            "script_90s": "峰值 QPS 3200...",
            "evidence_anchors": ["ProjectCard:atlas"],
            "delivery_issue": {"habit_id": "vague_quantification", "user_quote": "大概有三千吧", "coach_tip": "替换具体数值"},
        },
        sources=[],
        position=0,
    )
    assert retake_err is None and retake_blk is not None
    assert retake_blk["id"] == "b1"
    assert retake_blk["type"] == "coach_retake_card"
    assert retake_blk["tool"] == "render_visual"
    assert retake_blk["title"] == "重构口径"
    assert retake_blk["summary"]

    jd_blk, jd_err = validate_render_visual_call(
        "jd_battleground_card",
        {
            "jd_title": "Agent 工程师",
            "company": "Acme",
            "green_home": [{"requirement": "Multi-Agent", "evidence": "ProjectCard:atlas", "reason": "ok"}],
        },
        sources=[],
        position=1,
    )
    assert jd_err is None and jd_blk is not None
    assert jd_blk["id"] == "b2"
    assert jd_blk["type"] == "jd_battleground_card"
    assert jd_blk["tool"] == "render_visual"
    assert jd_blk["summary"]

    sess = StudySession(
        workspace_id=test_workspace.id,
        title="Coach Trace Session",
        status="active",
        active_mode="free",
        context={"coach_feedback": "off", "auto_retake_cards_count": 0},
    )
    db_session.add(sess)
    await db_session.flush()
    trace: dict = {}
    await load_twin_session_pins(
        db_session,
        sess,
        sess.context,
        pack_id="ai-engineering",
        response_language="zh-CN",
        trace=trace,
        question="这里大概有三千并发吧",
    )
    assert trace["coach_context"]["coach_feedback"] == "off"
    assert trace["coach_context"]["user_answer"] == "这里大概有三千并发吧"

    # Muted session suppresses automatic coach_retake_card in both visual_dedup and visual validator
    _, _, out_blks = assemble_study_blocks_and_prose(
        raw_text="",
        initial_dsml_stripped=False,
        tool_blocks=[retake_blk],
        proposal_blocks=[],
        sources=[],
        text_only_request=False,
        max_blocks=4,
        trace=trace,
        strip_dsml_fn=lambda s: (s, False),
        extract_blocks_fn=lambda s, _src: (s, []),
    )
    assert out_blks == []
    assert trace.get("coach_retake_suppressed") is True

    supp_blk, supp_err = validate_coach_retake_visual_call(retake_blk, [trace["coach_context"]])
    assert supp_blk is None and supp_err == "suppressed"

    # peek_retired_habit_notices must not mutate before explicit ack + commit
    hab = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Feedback",
        tier="long_term",
        content="habit",
        slot_key="delivery_habit:vague_quantification",
        status=MemoryItem.STATUS_ACTIVE,
        meta={"habit_id": "vague_quantification", "label": "虚量化", "status": STATUS_MASTERED_RETIRED, "retired_pending_notice": True},
    )
    db_session.add(hab)
    await db_session.commit()
    peeked1 = await peek_retired_habit_notices(db_session, test_workspace.id)
    assert len(peeked1) == 1
    peeked2 = await peek_retired_habit_notices(db_session, test_workspace.id)
    assert len(peeked2) == 1
    acked = await ack_retired_habit_notices(db_session, test_workspace.id, [hab.id])
    assert acked == 1
    await db_session.commit()
    assert await peek_retired_habit_notices(db_session, test_workspace.id) == []
