"""Regression tests for fb:msg:2952 (study note active context & curriculum_author.update proposal)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.ai.harness.context import compose_context_request
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.hitl import approve_tool_invocation
from app.ai.harness.tools.registry import AgentToolContext
from app.api.v1.study_chat_accept_prep import _build_reply_coach_and_update_context
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyNote, StudyNoteVersion
from app.models.tool_invocation import ToolInvocation


@pytest.fixture(autouse=True)
def _bootstrap_plugins() -> None:
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.all():
        reg.packs.load_default_packs()


@pytest.mark.asyncio
async def test_study_context_seam_forwards_repo_external_key_and_format_without_prefix_drift(
    db_session, test_workspace
) -> None:
    """Intake -> assembler seam must keep source_repo, external_key, and content_format in Zone 3 tail only."""
    ws = test_workspace
    note = StudyNote(
        workspace_id=ws.id,
        title="05B · TurnFuse：外层物理熔断五道闸与保缓存收口（零源码可交互精讲）",
        kind="session_note",
        external_key="05b_turnfuse",
        topic_id="05b_turnfuse",
        source_repo="agent-interview",
        mastery_status="IN_PROGRESS",
    )
    db_session.add(note)
    await db_session.flush()

    ver = StudyNoteVersion(
        note_id=note.id,
        title=note.title,
        body="<!doctype html><html><body>demo</body></html>",
        content_format="html_explorable",
        plain_text="TurnFuse 五道闸",
        author="assistant",
        sources=[],
        session_ids=[],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id

    sess = StudySession(
        workspace_id=ws.id,
        title="学习会话",
        status="active",
        active_mode="free",
        context={"pinned_pack_id": "ai-engineering"},
    )
    db_session.add(sess)
    await db_session.flush()

    u_msg = StudyMessage(
        session_id=sess.id,
        request_id="req-fb2952-seam",
        role="user",
        content="你能美化一下生成的HTML吗",
        status="completed",
        action="explain",
        coach={},
        sources=[],
    )
    db_session.add(u_msg)
    await db_session.flush()

    body = SimpleNamespace(
        agent_role="coach",
        revision_of=None,
        request_id="req-fb2952-seam",
        viewport_exam_id=None,
        review_mode=None,
        study_context=SimpleNamespace(
            note_id=note.id,
            active_section_id="act-1",
            toc_outline=[],
            selected_excerpt=None,
            code_ref=None,
            action=None,
        ),
        voice_context=None,
        model_id="local::custom::qwen4-max",
        thinking_mode="enabled",
        disable_nl_project_bind=False,
        active_skills=["tech-tutor"],
        active_skill="tech-tutor",
        skill_params={"stage": "html", "depth": "standard"},
        skill_params_map={"tech-tutor": {"stage": "html", "depth": "standard"}},
        authorized_folder=None,
        context_attachments=None,
        content="你能美化一下生成的HTML吗",
    )
    scrub = SimpleNamespace(redacted=False, detected_kinds=(), suggested_card_kind=None)
    coach = await _build_reply_coach_and_update_context(
        db_session,
        ws,
        sess,
        u_msg.id,
        body,
        mode="auto",
        language="zh-CN",
        corr_id="corr-2952",
        trace_hdr="trace-2952",
        accept_version=1,
        principal=None,
        scrub_res=scrub,
        admission=None,
        workflow_binding=None,
        exam_review_binding=None,
    )

    sc = coach["study_context"]
    assert sc["note_id"] == note.id
    assert sc["source_repo"] == "agent-interview"
    assert sc["external_key"] == "05b_turnfuse"
    assert sc["content_format"] == "html_explorable"

    base_turn = {
        "session_id": sess.id,
        "workspace_id": ws.id,
        "context": {"pack_id": "ai-engineering"},
        "history": [],
        "sources": [],
        "coach": {},
        "action": "explain",
        "question": "你能美化一下生成的HTML吗",
        "agent_role": "coach",
    }
    compose_context_request(base_turn, {}, "zh-CN")
    sys_prefix_without_note = base_turn["instruction"]

    note_turn = {**base_turn, "study_context": sc}
    compose_context_request(note_turn, {}, "zh-CN")
    assert note_turn["instruction"] == sys_prefix_without_note

    pane_dir = note_turn["request_data"]["turn_directives"]["study_pane_context"]
    lesson = pane_dir["lesson"]
    assert lesson["note_id"] == note.id
    assert lesson["source_repo"] == "agent-interview"
    assert lesson["external_key"] == "05b_turnfuse"
    assert lesson["content_format"] == "html_explorable"
    assert f"note_id={note.id}" in pane_dir["guidance"]
    assert "cloud_concept" in pane_dir["guidance"]


@pytest.mark.asyncio
async def test_curriculum_author_update_preflight_blocks_cloud_concept_and_backfills_target_metadata(
    db_session, test_workspace
) -> None:
    """`curriculum_author.update` must reject incompatible cloud_concept BEFORE HITL and enrich blank topic."""
    ws = test_workspace
    note = StudyNote(
        workspace_id=ws.id,
        title="05B · TurnFuse：外层物理熔断五道闸与保缓存收口（零源码可交互精讲）",
        kind="session_note",
        external_key="05b_turnfuse",
        topic_id="05b_turnfuse",
        source_repo="agent-interview",
        mastery_status="IN_PROGRESS",
    )
    db_session.add(note)
    await db_session.flush()

    ver = StudyNoteVersion(
        note_id=note.id,
        title=note.title,
        body="<!doctype html><html><body>demo</body></html>",
        content_format="html_explorable",
        plain_text="TurnFuse",
        author="assistant",
        sources=[],
        session_ids=[],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id

    sess = StudySession(
        workspace_id=ws.id,
        title="会话 477",
        status="active",
        active_mode="free",
        context={"pinned_pack_id": "ai-engineering", "bound_study_note_id": note.id},
    )
    db_session.add(sess)
    await db_session.commit()

    ctx = AgentToolContext(
        workspace_id=ws.id,
        session_id=sess.id,
        tool_call_id="tc-fb2952-1",
        is_owner=True,
        pack_id="ai-engineering",
        session_write_mode="auto",
        settings_values={"session.write_mode": "auto"},
    )

    # 1. Incompatible cloud_concept update on a repo-linked note fails BEFORE persisting a doomed card
    bad_res = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(
            workflow="curriculum_author",
            action="update",
            params={
                "note_id": note.id,
                "topic": "",
                "runner_type": "cloud_concept",
                "runner_id": "cloud_concept",
                "content_format": "html_explorable",
                "user_instructions": "纯视觉美化升级",
            },
        ),
    )
    assert bad_res["ok"] is False
    assert bad_res["error_code"] == "CLOUD_CONCEPT_INCOMPATIBLE_WITH_REPO_LESSON"
    inv_after_bad = list((await db_session.scalars(select(ToolInvocation).where(ToolInvocation.session_id == sess.id))).all())
    assert inv_after_bad == []

    # 2. Missing target note fails cleanly BEFORE persisting a doomed card
    missing_res = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(
            workflow="curriculum_author",
            action="update",
            params={"note_id": 999999, "topic": "", "runner_type": "builtin", "runner_id": "builtin"},
        ),
    )
    assert missing_res["ok"] is False
    assert missing_res["error_code"] == "NOTE_NOT_FOUND"

    # 3. Valid update with empty topic backfills note title/key/format/source_repo into HITL proposal
    ok_prop = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(
            workflow="curriculum_author",
            action="update",
            params={
                "note_id": note.id,
                "topic": "",
                "runner_type": "builtin",
                "runner_id": "builtin",
                "content_format": "html_explorable",
                "user_instructions": "纯视觉美化升级，保留全部微件",
            },
        ),
    )
    assert ok_prop["status"] == "pending_approval"
    inv_id = ok_prop["invocation_id"]
    await db_session.commit()

    inv_row = await db_session.get(ToolInvocation, inv_id)
    assert inv_row is not None
    saved_params = inv_row.arguments_json["params"]
    assert saved_params["note_id"] == note.id
    assert saved_params["topic"] == note.title
    assert saved_params["external_key"] == "05b_turnfuse"
    assert saved_params["source_repo"] == "agent-interview"
    assert saved_params["content_format"] == "html_explorable"
    diff_fields = ok_prop["_ui_proposal_block"]["diff_fields"]
    assert diff_fields[0]["label"] == "目标讲义"
    assert f"#{note.id}" in diff_fields[0]["after"]
    assert "05B · TurnFuse" in diff_fields[0]["after"]

    # Wait: verify legacy approval path remains schema-valid even when device offline returns honest error
    approved = await approve_tool_invocation(
        db_session,
        ws.id,
        inv_id,
        expected_revision=1,
        is_owner=True,
        channel="web",
        pack_id="ai-engineering",
    )
    # Without an online WSS device, builtin dispatch fails cleanly with DEVICE_OFFLINE (not schema error)
    assert approved["result"]["error_code"] == "DEVICE_OFFLINE"
