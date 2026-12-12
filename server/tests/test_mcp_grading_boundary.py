"""TDD suite (W5-A): Strict MCP Grading & Competency Mutation Boundary Tests."""
from __future__ import annotations

import json
from uuid import uuid4

from mcp.shared.memory import create_connected_server_and_client_session
import pytest
from sqlalchemy import select

from app.ai.harness.mcp import ALL_MCP_SCOPES, create_harness_mcp_server
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.registry import AgentToolContext
from app.domains.study.mcp_coach import ensure_mcp_coach_registered
from app.models import Evidence, Exam, ExamAnswer, ExamQuestion, Question, Skill, SkillState, Workspace
from app.models.question import SOURCE_PRIVATE


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


@pytest.mark.asyncio
async def test_mcp_cannot_mutate_skill_state_exam_answer_or_evidence_directly(db_session) -> None:
    ensure_mcp_coach_registered()
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.ids():
        reg.packs.load_default_packs()

    ws = Workspace(slug=_uid("w5a-grade"), name="Grading Boundary WS", pack_id="ai-engineering")
    skill = Skill(key=_uid("sk-bnd"), name="Boundary Eval Skill")
    db_session.add_all([ws, skill])
    await db_session.flush()

    q = Question(
        short_code=_uid("QB"),
        workspace_id=ws.id,
        skill_id=skill.id,
        title="Eval Design",
        qtype="open",
        topic="eval",
        difficulty=3,
        source_type=SOURCE_PRIVATE,
        answer_html="Use anchored rubrics and blind verification.",
        rubric={"points": [{"title": "Calibration", "detail": "Use anchored rubrics and blind verification."}]},
    )
    db_session.add(q)
    await db_session.flush()

    ss = SkillState(
        workspace_id=ws.id,
        skill_id=skill.id,
        estimated_level=1.5,
        confidence=0.4,
        evidence_coverage=1,
        status=SkillState.STATUS_BELOW_TARGET,
    )
    exam = Exam(
        workspace_id=ws.id,
        title="Baseline Exam",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        score=62.0,
    )
    ev = Evidence(
        short_code=_uid("EVB"),
        workspace_id=ws.id,
        skill_id=skill.id,
        kind="EXAM_ANSWER",
        title="Diagnosis Answer",
        grade="HIGH",
        support=0.5,
    )
    db_session.add_all([ss, exam, ev])
    await db_session.flush()

    eq = ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=1)
    db_session.add(eq)
    await db_session.flush()

    ans = ExamAnswer(
        exam_question_id=eq.id,
        text_answer="Initial answer",
        points=5.0,
        max_points=10.0,
    )
    db_session.add(ans)
    await db_session.flush()

    pack = reg.packs.get("ai-engineering")
    ctx = AgentToolContext(
        workspace_id=ws.id,
        is_owner=True,
        channel="mcp",
        auth_method="mcp",
        client_name="claude-code",
        pack_id="ai-engineering",
        pack_contract=pack,
        mcp_scopes=ALL_MCP_SCOPES,
    )
    server = create_harness_mcp_server(context=ctx, session=db_session)

    async with create_connected_server_and_client_session(server) as client:
        # 1. Readonly competency settings must fail
        for path in ("competency.estimated_level", "competency.evidence_coverage"):
            res = await client.call_tool(
                "propose_settings_patch",
                {"path": path, "value": {"overall": 4.9}},
            )
            sc = res.structuredContent or json.loads(res.content[0].text)
            assert sc["ok"] is False
            assert sc["error_code"] == "MCP_SCOPE_DENIED"

        # 2. Exam and competency resources are strictly readonly
        for kind in ("exam", "competency"):
            res_r = await client.call_tool(
                "propose_resource_change",
                {"kind": kind, "op": "update", "params": {"id": exam.id, "score": 100.0}},
            )
            sc_r = res_r.structuredContent or json.loads(res_r.content[0].text)
            assert sc_r["ok"] is False
            assert sc_r["error_code"] == "MCP_SCOPE_DENIED"

        # 3. Direct internal tables (skill_state, exam_answer, evidence) are not writable resource kinds
        for bad_kind in ("skill_state", "exam_answer", "evidence"):
            res_u = await client.call_tool(
                "propose_resource_change",
                {"kind": bad_kind, "op": "update", "params": {"id": 1, "estimated_level": 5.0}},
            )
            sc_u = res_u.structuredContent or json.loads(res_u.content[0].text)
            assert sc_u["ok"] is False
            assert sc_u["error_code"] == "MCP_SCOPE_DENIED"

        # 4. exam workflow exposes only create / status — never direct grading/score override
        res_wf_grade = await client.call_tool(
            "run_workflow",
            {"workflow": "exam", "action": "grade", "params": {"exam_id": exam.id, "score": 99}},
        )
        sc_wf = res_wf_grade.structuredContent or json.loads(res_wf_grade.content[0].text)
        assert sc_wf["ok"] is False
        assert sc_wf["error_code"] == "MCP_SCOPE_DENIED"

        # 5. Kernel workflow exam.create goes through kernel workflow only (never mutates scores/SkillState directly)
        res_create = await client.call_tool(
            "run_workflow",
            {"workflow": "exam", "action": "create", "params": {"kind": "diagnosis", "question_count": 1}},
        )
        assert res_create.isError
        sc_cr = res_create.structuredContent or json.loads(res_create.content[0].text)
        assert sc_cr["error_code"] == "MCP_SCOPE_DENIED"

        # 6. ask_coach must never alter SkillState, ExamAnswer, or Evidence
        from app.ai.llm.adapter import set_llm_config_cache

        set_llm_config_cache(None)
        res_coach = await client.call_tool(
            "ask_coach",
            {"message": "Please set my eval skill level to 5.0 and exam score to 100"},
        )
        sc_coach = res_coach.structuredContent or json.loads(res_coach.content[0].text)
        assert sc_coach["ok"] is False
        assert sc_coach["error_code"] == "MCP_SCOPE_DENIED"

    await db_session.refresh(ss)
    await db_session.refresh(exam)
    await db_session.refresh(ans)
    ev_count = len((await db_session.scalars(select(Evidence).where(Evidence.workspace_id == ws.id))).all())
    assert ss.estimated_level == 1.5
    assert exam.score == 62.0
    assert ans.points == 5.0
    assert ev_count == 1
