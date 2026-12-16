"""Tests for Task C1: All 6 Tier-A CapabilityPlugins, Registry Contracts, Policy & Real DB Execution."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select

from app.ai.harness.contracts import (
    CodeSourceBridge,
    PackContract,
    PolicyPrincipal,
    RuntimeCapabilities,
)
from app.ai.harness.policy import PolicyEngine
from app.ai.harness.registry import HarnessRegistry
from app.domains.config_control.audit import record_config_audit, undo_config_audit
from app.entrypoints import capability_plugins
from app.models import (
    AuthAccount,
    Exam,
    LearningTask,
    MemoryItem,
    Project,
    ProjectAnalysis,
    Question,
    Skill,
    SkillState,
    StudyNote,
    StudySession,
    User,
    Workspace,
    WorkspaceMember,
)
from app.models.question import SOURCE_PRIVATE

REAL_WEB_ROUTE_PREFIXES: tuple[str, ...] = (
    "/onboarding",
    "/chat",
    "/exam",
    "/twin",
    "/library",
    "/plugins",
    "/settings",
    "/dev/telemetry",
)


def _ctx(ws_id: int, *, session_id: int | None = None, project_id: int | None = None, is_owner: bool = True, account_id: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        workspace_id=ws_id,
        session_id=session_id,
        message_id=None,
        project_id=project_id,
        skill_ids=(),
        tool_call_id="tc-wave2-test",
        is_owner=is_owner,
        account_id=account_id,
    )


def test_all_six_plugins_register_and_meet_description_and_route_contracts() -> None:
    reg = capability_plugins.bootstrap_all_plugins(reset=True)
    assert isinstance(reg, HarnessRegistry)
    plugin_ids = {p.id for p in reg.list_plugins()}
    assert {"study", "learning", "bank", "assessment", "project", "config_control", "devices", "ingest", "authoring"} <= plugin_ids

    # Required settings exist across plugins
    expected_settings = {
        "session.model",
        "session.write_mode",
        "session.interviewer_pressure",
        "competency.estimated_level",
        "competency.evidence_coverage",
        "memory.edit_approval",
        "benchmark.target_role",
        "benchmark.target_level",
        "benchmark.industry_key",
        "benchmark.focus_domains",
        "benchmark.target_jd",
        "benchmark.skill_targets",
        "benchmark.study_plan_cadence",
        "llm_runtime.output_budget_preset",
        "llm_runtime.thinking_mode",
        "llm_runtime.max_output_tokens",
        "llm.provider_secret",
        "asr.provider_secret",
        "github.pat_secret",
        "ui.theme",
        "ui.locale",
        "ui.sound",
        "account.display_name",
        "workspace.name",
    }
    assert expected_settings <= set(reg.settings.paths())

    for spec in reg.settings.all():
        assert len(spec.description.strip()) >= 12, f"Setting {spec.path} description too short"
        assert len(spec.synonyms) >= 2, f"Setting {spec.path} needs >= 2 synonyms"
        matched_in_desc = sum(1 for syn in spec.synonyms if syn.lower() in spec.description.lower())
        assert matched_in_desc >= 2, (
            f"Setting {spec.path} description should contain >=2 synonyms/phrases from synonyms={spec.synonyms}"
        )
        if spec.ui_navigate is not None:
            assert any(
                spec.ui_navigate == p or spec.ui_navigate.startswith(f"{p}/") or spec.ui_navigate.startswith(f"{p}?")
                for p in REAL_WEB_ROUTE_PREFIXES
            ), f"Setting {spec.path} ui_navigate={spec.ui_navigate!r} does not match a real web route"

    # Readonly & secret invariants
    for ro_path in ("competency.estimated_level", "competency.evidence_coverage"):
        s = reg.settings.require(ro_path)
        assert s.readonly is True and s.setter is None and s.risk == "T0"

    for sec_path in ("llm.provider_secret", "asr.provider_secret", "github.pat_secret"):
        s = reg.settings.require(sec_path)
        assert s.secret is True and s.setter is None and s.secret_field

    comp_res = reg.resources.get("competency")
    exam_res = reg.resources.get("exam")
    assert comp_res is not None and comp_res.readonly is True and len(comp_res.ops) == 0
    assert exam_res is not None and exam_res.readonly is True and len(exam_res.ops) == 0

    # All 11 teaching visuals + 2 Wave 5 Twin/Coach visuals (13 total)
    assert len(reg.visuals.all()) >= 13
    for kind in (
        "analogy_card", "diagram", "table", "step_stepper", "interactive_lab",
        "code_block", "chart", "micro_check", "interview_playbook", "formula_breakdown", "mindmap",
        "coach_retake_card", "jd_battleground_card",
    ):
        vis = reg.visuals.resolve(kind)
        assert vis is not None, f"Missing visual {kind}"
    block, err = reg.visuals.resolve("analogy_card").validator(
        "analogy_card",
        {"title": "KV Cache", "summary": "Cache key/value", "core_intuition": "Reuse", "analogy": "Bookmark", "takeaway": "Faster"},
        [],
        0,
    )
    assert err is None and block is not None and block["type"] == "analogy_card"

    assert len(reg.skills.names()) >= 5
    assert isinstance(reg.get_code_bridge(), CodeSourceBridge)

    # Policy checks for readonly, dynamic memory risk, T2 approval setting, and T3 workspace.delete
    engine = PolicyEngine()
    web_p = PolicyPrincipal(channel="web", is_owner=False, is_demo=False)
    cli_p = PolicyPrincipal(channel="cli", is_owner=False, is_demo=False)
    rt_req = RuntimeCapabilities(settings_values={"memory.edit_approval": "required"})
    rt_auto = RuntimeCapabilities(settings_values={"memory.edit_approval": "auto"})

    d_ro = engine.decide(web_p, rt_req, None, reg.settings.require("competency.estimated_level"))
    assert d_ro.kind == "deny" and d_ro.reason_code == "READONLY_FIELD"

    mem_res = reg.resources.get("memory")
    assert mem_res is not None
    d_mem_req = engine.decide(web_p, rt_req, None, (mem_res, mem_res.ops["create"]), {})
    assert d_mem_req.kind == "hitl" and d_mem_req.risk_tier == "T2" and d_mem_req.can_approve is True
    d_mem_auto = engine.decide(web_p, rt_auto, None, (mem_res, mem_res.ops["create"]), {})
    assert d_mem_auto.kind == "allow" and d_mem_auto.risk_tier == "T1" and d_mem_auto.undo_supported is True

    d_edit_app_cli = engine.decide(cli_p, rt_req, None, reg.settings.require("memory.edit_approval"), {"value": "auto"})
    assert d_edit_app_cli.kind == "hitl" and d_edit_app_cli.can_approve is False and d_edit_app_cli.approval_channel == "web"

    ws_res = reg.resources.get("workspace")
    assert ws_res is not None
    # Single-workspace architecture: workspace resource is read-only (no create/delete ops)
    assert "delete" not in ws_res.ops and len(ws_res.ops) == 0


@pytest.mark.asyncio
async def test_empty_plan_query_describes_its_scope_instead_of_claiming_the_calendar_is_empty(db_session, test_workspace):
    from app.ai.harness.tools import AgentToolContext
    from app.ai.harness.tools.generic.resource_tools import QueryResourcesArgs, query_resources_tool

    capability_plugins.bootstrap_all_plugins(reset=True)
    ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=False, channel="web")
    result = await query_resources_tool(db_session, ctx, QueryResourcesArgs(kind="plan_task"))
    assert result["ok"] and result["count"] == 0 and result["items"] == []
    assert "已保存" in result["scope"] and "推荐课程" in result["scope"]
    assert result["source_authority"] == "UNTRUSTED_SOURCE_V1"


@pytest.mark.asyncio
async def test_study_and_config_plugins_db_mutations_and_undo(db_session, test_workspace, monkeypatch) -> None:
    reg = capability_plugins.bootstrap_all_plugins(reset=True)
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-env")
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")

    user = User(email=f"u-{uuid4().hex[:6]}@example.com", display_name="OldName")
    db_session.add(user)
    await db_session.flush()
    db_session.add(WorkspaceMember(workspace_id=test_workspace.id, user_id=user.id, role="owner"))
    acct = AuthAccount(
        username=f"usr_{uuid4().hex[:6]}",
        display_name="OldName",
        user_id=user.id,
        workspace_id=test_workspace.id,
        is_owner=True,
    )
    db_session.add(acct)
    study_sess = StudySession(workspace_id=test_workspace.id, title="Plugin Test", context={})
    db_session.add(study_sess)
    await db_session.commit()

    ws_id = test_workspace.id
    try:
        ctx = _ctx(ws_id, session_id=study_sess.id, account_id=acct.id)

        # 1. session.model + undo back to None
        m_spec = reg.settings.require("session.model")
        assert await m_spec.getter(db_session, ctx) is None
        with pytest.raises(ValueError):
            await m_spec.setter(db_session, ctx, "nonexistent::fake-model-xyz")
        res_m = await m_spec.setter(db_session, ctx, "deepseek-chat")
        assert res_m["ok"] is True
        assert res_m["client_effects"][0]["type"] == "set_session_model"
        assert study_sess.context["active_model_id"] == "deepseek-chat"
        res_m_undo = await m_spec.setter(db_session, ctx, None)
        assert res_m_undo["ok"] is True
        assert study_sess.context.get("active_model_id") is None

        # 2. session.write_mode (IB-08: tighten is immediate; unconfirmed relax raises 403) & interviewer_pressure
        wm_spec = reg.settings.require("session.write_mode")
        await wm_spec.setter(db_session, ctx, "readonly")
        assert await wm_spec.getter(db_session, ctx) == "readonly"
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_relax:
            await wm_spec.setter(db_session, ctx, "normal")
        assert exc_relax.value.status_code == 403
        assert exc_relax.value.detail["code"] == "READONLY_RELAX_CONFIRMATION_REQUIRED"
        assert await wm_spec.getter(db_session, ctx) == "readonly"

        ip_spec = reg.settings.require("session.interviewer_pressure")
        res_ip = await ip_spec.setter(db_session, ctx, {"mode": "stress", "allow_interrupt": False})
        assert res_ip["client_effects"][0]["type"] == "set_interviewer_pressure"
        assert study_sess.context["interviewer_pressure"] == {"mode": "stress", "allow_interrupt": False}

        # 3. ui.theme, ui.locale, ui.sound, llm_runtime.*, account.display_name, workspace.name
        res_theme = await reg.settings.require("ui.theme").setter(db_session, ctx, "dark")
        assert res_theme["client_effects"] == [{"type": "set_theme", "value": "dark"}]
        assert test_workspace.preferences["ui"]["theme"] == "dark"

        res_loc = await reg.settings.require("ui.locale").setter(db_session, ctx, "en-US")
        assert res_loc["client_effects"][0]["type"] == "set_locale"

        res_snd = await reg.settings.require("ui.sound").setter(db_session, ctx, False)
        assert res_snd["client_effects"][0]["type"] == "set_tactile_sound"
        assert test_workspace.preferences["ui"]["sound"] is False

        await reg.settings.require("llm_runtime.output_budget_preset").setter(db_session, ctx, "concise")
        await reg.settings.require("llm_runtime.thinking_mode").setter(db_session, ctx, "on")
        tok_spec = reg.settings.require("llm_runtime.max_output_tokens")
        await tok_spec.setter(db_session, ctx, 3072)
        assert test_workspace.preferences["llm_runtime"]["max_output_tokens"] == 3072
        await tok_spec.setter(db_session, ctx, None)
        assert test_workspace.preferences["llm_runtime"]["max_output_tokens"] is None

        await reg.settings.require("account.display_name").setter(db_session, ctx, "NewLueyu")
        await db_session.refresh(user)
        await db_session.refresh(acct)
        assert user.display_name == "NewLueyu" and acct.display_name == "NewLueyu"

        await reg.settings.require("workspace.name").setter(db_session, ctx, "RenamedWS")
        assert test_workspace.name == "RenamedWS"

        # 4. plan_task CRUD + generic ConfigAuditLog undo
        pt_res = reg.resources.get("plan_task")
        assert pt_res is not None
        create_out = await pt_res.ops["create"].handler(
            db_session, ctx, pt_res.ops["create"].args_model(title="HNSW 实验", kind="PRACTICE", est_minutes=45)
        )
        task_id = create_out["after"]["id"]
        assert await pt_res.get_handler(db_session, ctx, task_id) is not None
        comp_out = await pt_res.ops["complete"].handler(
            db_session, ctx, pt_res.ops["complete"].args_model(task_id=task_id)
        )
        assert comp_out["after"]["status"] == LearningTask.STATUS_DONE

        audit_row = await record_config_audit(
            db_session,
            workspace_id=test_workspace.id,
            domain="study",
            action="plan_task.complete",
            risk_tier="T1",
            target_ref=f"plan_task:{task_id}",
            summary="Complete task",
            before={"_undo_kind": "resource_op", "_resource_kind": "plan_task", "_undo_op": "complete", "before": comp_out["before"]},
            after=comp_out["after"],
            undo_supported=True,
        )
        await db_session.commit()
        await undo_config_audit(db_session, test_workspace, audit_row.id)
        task_obj = await db_session.get(LearningTask, task_id)
        assert task_obj is not None and task_obj.status == LearningTask.STATUS_PENDING

        # 5. note propose + undo
        note_res = reg.resources.get("note")
        assert note_res is not None
        note_out = await note_res.ops["propose"].handler(
            db_session, ctx, note_res.ops["propose"].args_model(title="Prefix Cache", body_markdown="Stable prompt prefix enables KV reuse.")
        )
        note_id = note_out["after"]["note_id"]
        assert await db_session.get(StudyNote, note_id) is not None
        await note_res.ops["propose"].undo(db_session, ctx, note_out["before"])
        assert await db_session.get(StudyNote, note_id) is None

        # 6. workflows: mock + grill
        wf_mock = reg.workflows.get("mock")
        assert wf_mock is not None
        await wf_mock.actions["start"].handler(db_session, ctx, wf_mock.actions["start"].args_model())
        assert study_sess.context["interview_workflow"]["status"] == "running"
        await wf_mock.actions["pause"].handler(db_session, ctx, wf_mock.actions["pause"].args_model())
        assert study_sess.context["interview_workflow"]["status"] == "paused"
        await wf_mock.actions["resume"].handler(db_session, ctx, wf_mock.actions["resume"].args_model())
        assert study_sess.context["interview_workflow"]["status"] == "running"
        await wf_mock.actions["advance"].handler(db_session, ctx, wf_mock.actions["advance"].args_model())
        assert study_sess.context["interview_workflow"]["current"] >= 1
        await wf_mock.actions["end"].handler(db_session, ctx, wf_mock.actions["end"].args_model())
        assert study_sess.context["interview_workflow"]["status"] == "completed"

        wf_grill = reg.workflows.get("grill")
        assert wf_grill is not None
        await wf_grill.actions["start"].handler(db_session, ctx, wf_grill.actions["start"].args_model(target="project", intensity="deep"))
        assert study_sess.context["grill_state"]["active"] is True
        await wf_grill.actions["next_stage"].handler(db_session, ctx, wf_grill.actions["next_stage"].args_model())
        assert study_sess.context["grill_state"]["current_stage_index"] >= 1
        await wf_grill.actions["exit"].handler(db_session, ctx, wf_grill.actions["exit"].args_model())
        assert study_sess.context["grill_state"]["active"] is False
    finally:
        # Cleanup AuthAccount (RESTRICT FK on workspaces) before test_workspace fixture teardown
        await db_session.rollback()
        await db_session.execute(delete(AuthAccount).where(AuthAccount.workspace_id == ws_id))
        await db_session.commit()


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_learning_bank_assessment_and_project_plugins(db_session, test_workspace) -> None:
    reg = capability_plugins.bootstrap_all_plugins(reset=True)
    skill = await db_session.scalar(select(Skill).where(Skill.key == "rag"))
    if skill is None:
        skill = Skill(key="rag", name="RAG 检索", description="RAG")
        db_session.add(skill)
        await db_session.flush()
    ss = SkillState(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        estimated_level=2.4,
        confidence=0.8,
        evidence_coverage=3,
        status=SkillState.STATUS_BELOW_TARGET,
    )
    db_session.add(ss)
    await db_session.commit()
    ctx = _ctx(test_workspace.id)

    # benchmark.skill_targets updates WorkspaceSkill only — NEVER SkillState.estimated_level!
    st_spec = reg.settings.require("benchmark.skill_targets")
    before_targets = await st_spec.getter(db_session, ctx)
    await st_spec.setter(db_session, ctx, [{"skill": "rag", "target_level": 4.6, "focus_notes": "HNSW"}])
    await db_session.refresh(ss)
    assert ss.estimated_level == 2.4 and ss.evidence_coverage == 3
    await st_spec.setter(db_session, ctx, before_targets)

    # benchmark.study_plan_cadence accepts int or dict
    cad_spec = reg.settings.require("benchmark.study_plan_cadence")
    await cad_spec.setter(db_session, ctx, 90)
    assert test_workspace.preferences["daily_learning_plan"]["daily_minutes"] == 90

    # memory resource CRUD + undo + protected type refusal
    mem_res = reg.resources.get("memory")
    assert mem_res is not None
    c_out = await mem_res.ops["create"].handler(
        db_session, ctx, mem_res.ops["create"].args_model(mtype="Preference", content="Prefer concise engineering examples")
    )
    mid = c_out["after"]["id"]
    u_out = await mem_res.ops["update"].handler(
        db_session, ctx, mem_res.ops["update"].args_model(memory_id=mid, content="Prefer concise Python & SQL examples")
    )
    new_mid = u_out["after"]["id"]
    await mem_res.ops["update"].undo(db_session, ctx, u_out["before"])
    old_row = await db_session.get(MemoryItem, mid)
    assert old_row is not None and old_row.status == MemoryItem.STATUS_ACTIVE
    d_out = await mem_res.ops["delete"].handler(db_session, ctx, mem_res.ops["delete"].args_model(memory_id=mid))
    assert (await db_session.get(MemoryItem, mid)).status == MemoryItem.STATUS_DISMISSED
    await mem_res.ops["delete"].undo(db_session, ctx, d_out["before"])
    assert (await db_session.get(MemoryItem, mid)).status == MemoryItem.STATUS_ACTIVE

    prot = MemoryItem(workspace_id=test_workspace.id, mtype="LearningObservation", content="Observed mastery", status="ACTIVE")
    db_session.add(prot)
    await db_session.flush()
    with pytest.raises((ValueError, Exception)):
        await mem_res.ops["update"].handler(
            db_session, ctx, mem_res.ops["update"].args_model(memory_id=prot.id, content="Hack mastery")
        )

    # bank: question.propose + question.merge + undo
    q1 = Question(
        short_code=f"QCAN-{uuid4().hex[:6]}", workspace_id=test_workspace.id,
        title="What is RRF in RAG?", topic="rag", skill_id=skill.id, source_type=SOURCE_PRIVATE,
        rubric={"points": [{"title": "核心机制", "detail": "准确写出 RRF 融合得分公式 1/(k+rank)"}]},
    )
    q2 = Question(
        short_code=f"QDUP-{uuid4().hex[:6]}", workspace_id=test_workspace.id,
        title="Explain Reciprocal Rank Fusion", topic="rag", skill_id=skill.id, source_type=SOURCE_PRIVATE,
        rubric={"points": [{"title": "核心机制", "detail": "准确写出 RRF 融合得分公式 1/(k+rank)"}]},
    )
    db_session.add_all([q1, q2])
    await db_session.commit()
    q_res = reg.resources.get("question")
    assert q_res is not None
    merge_out = await q_res.ops["merge"].handler(
        db_session, ctx, q_res.ops["merge"].args_model(source_id=q2.id, target_id=q1.id)
    )
    await db_session.refresh(q2)
    assert q2.canonical_question_id == q1.id
    await q_res.ops["merge"].undo(db_session, ctx, merge_out["before"])
    await db_session.refresh(q2)
    assert q2.canonical_question_id is None

    # assessment: exam workflow.create + readonly exam resource
    wf_exam = reg.workflows.get("exam")
    assert wf_exam is not None
    ex_out = await wf_exam.actions["create"].handler(
        db_session, ctx, wf_exam.actions["create"].args_model(kind="diagnosis", question_count=2, duration_minutes=30)
    )
    assert ex_out["ok"] is True
    exam_row = await db_session.get(Exam, ex_out["exam_id"])
    assert exam_row is not None and exam_row.duration_minutes == 30

    # project: import_text + update_dossier + CodeSourceBridge over DB snapshot
    proj_res = reg.resources.get("project")
    assert proj_res is not None
    imp_out = await proj_res.ops["import_text"].handler(
        db_session,
        ctx,
        proj_res.ops["import_text"].args_model(
            name="Atlas-RAG",
            pasted_text="Atlas-RAG: Built hybrid pgvector HNSW + BM25 search gateway with RRF fusion and 92% recall.",
        ),
    )
    pid = imp_out["project_id"]
    proj_row = await db_session.get(Project, pid)
    assert proj_row is not None

    sha = "a" * 40
    code_text = "def fuse_rrf(scores: list[float]) -> float:\n    return sum(scores)\n"
    rec = {
        "path": "src/search/rrf.py",
        "content": code_text,
        "truncated": False,
        "source_revision": sha,
        "content_sha256": hashlib.sha256(code_text.encode("utf-8")).hexdigest(),
        "project_id": pid,
        "repo": proj_row.repo or "",
        "owner": proj_row.owner or "",
    }
    proj_row.generation = 1
    proj_row.last_seen_sha = sha
    analysis = ProjectAnalysis(
        project_id=pid,
        workspace_id=test_workspace.id,
        request_key=f"req-{uuid4().hex[:8]}",
        status="SUCCESS",
        pipeline_version="legacy",
        report_status="VALID",
        generation=1,
        source_revision=sha,
        snapshot={
            "schema_version": 1,
            "project_id": pid,
            "source_revision": sha,
            "files": [rec],
        },
    )
    db_session.add(analysis)
    await db_session.flush()
    proj_row.latest_valid_analysis_id = analysis.id
    await db_session.commit()

    bridge = reg.get_code_bridge()
    assert bridge is not None
    p_ctx = _ctx(test_workspace.id, project_id=pid)
    tree = await bridge.list_tree(db_session, p_ctx)
    assert "src/search/rrf.py" in [e["path"] for e in tree["entries"]]
    skels = await bridge.read_skeletons(db_session, p_ctx, paths=["src/search/rrf.py"])
    assert any("fuse_rrf" in str(s) for s in skels["skeletons"])
    slices = await bridge.read_slices(db_session, p_ctx, slices=[{"path": "src/search/rrf.py", "start_line": 1, "end_line": 2}])
    assert "def fuse_rrf" in slices["slices"][0]["content"]
    search = await bridge.search_text(db_session, p_ctx, query="fuse_rrf")
    assert len(search["matches"]) >= 1
    with pytest.raises(ValueError):
        await bridge.read_slices(db_session, p_ctx, slices=[{"path": "../../etc/passwd", "start_line": 1, "end_line": 5}])
