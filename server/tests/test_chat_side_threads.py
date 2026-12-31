"""Tests for Chat Side Question persisted sub-threads, Fork-on-Read snapshot, and lightweight toolset isolation."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete

from app.ai.harness.context.assembler import ContextDomainHooks, compose_context_request
from app.ai.harness.context.side_question import SIDE_QUESTION_TOOL_ORDER, build_side_question_directive
from app.ai.harness.contracts.specs import RuntimeCapabilities
from app.ai.harness.tools.toolset import ToolsetComposer
from app.api.v1 import study_chat as api
from app.api.v1.study_chat_side_threads import (
    CreateSideThreadRequest,
    create_side_thread,
    delete_side_thread,
    list_side_threads,
)
from app.models import Workspace
from app.models.study_chat import StudyMessage, StudySession


def test_side_question_toolset_pins_readonly_subset_only():
    sess_ctx = {
        "side_question": {
            "parent_session_id": 42,
            "anchor_message_id": 100,
            "quoted_text": "RRF uses 1/(k+rank) with k=60.",
        }
    }
    runtime = RuntimeCapabilities(
        web_search_enabled=True,
        has_ephemeral_code_upload=True,
        bound_project_id=9,
        paired_devices=("dev-1",),
        online_devices=("dev-1",),
        device_capabilities=frozenset({"docker"}),
        cloud_source_transfer_enabled=True,
    )
    composer = ToolsetComposer()
    tools, fp1 = composer.pin_session_toolset(sess_ctx, runtime)
    names = [t["function"]["name"] for t in tools]

    assert set(SIDE_QUESTION_TOOL_ORDER).issubset(set(names))
    assert "web_search" in names
    for forbidden in (
        "propose_settings_patch",
        "propose_resource_change",
        "run_workflow",
        "ui_navigate",
        "load_skill",
        "update_plan",
        "code_list_tree",
        "code_read_slices",
        "run_readonly_command",
        "sandbox_run",
    ):
        assert forbidden not in names

    # Second call with changed runtime keeps exact byte-stable fingerprint (KV-cache safe)
    runtime_changed = RuntimeCapabilities(web_search_enabled=False)
    tools2, fp2 = composer.pin_session_toolset(sess_ctx, runtime_changed)
    assert fp2 == fp1
    assert [t["function"]["name"] for t in tools2] == names


def test_side_question_context_assembler_injects_directive_and_omits_main_workflows():
    side_ctx = {
        "parent_session_id": 7,
        "anchor_message_id": 12,
        "anchor_role": "assistant",
        "quoted_text": "k=60 is an empirical constant from TREC.",
        "parent_context_snapshot": [
            {"id": 11, "role": "user", "excerpt": "How should BM25 and Dense be merged?"},
            {"id": 12, "role": "assistant", "excerpt": "Use RRF with k=60 before reranking."},
        ],
    }
    directive = build_side_question_directive(side_ctx)
    assert directive is not None
    assert directive["quoted_text"] == "k=60 is an empirical constant from TREC."
    assert len(directive["parent_context_snapshot"]) == 2

    fake_row = SimpleNamespace(
        id=99,
        workspace_id=1,
        parent_session_id=7,
        context={"topic": "Side", "side_question": side_ctx, "pinned_pack_id": "ai-engineering"},
    )
    fake_user = SimpleNamespace(id=201, role="user", content="What if k=10?", project_id=None)
    fake_reply = SimpleNamespace(id=202, role="assistant", content="", project_id=None)
    turn = {
        "action": "explain",
        "question": "What if k=10?",
        "history": [fake_user],
        "sources": [],
        "coach": {"mode": "auto"},
        "reply": fake_reply,
        "row": fake_row,
        "session_id": 99,
        "curriculum_summary": {"total_lessons": 5, "next_lesson_id": 1},
    }
    trace = {}
    compose_context_request(turn, trace, "zh-CN", hooks=ContextDomainHooks())
    td = turn["request_data"].get("turn_directives") or {}
    assert "side_question_context" in td
    assert td["side_question_context"]["quoted_text"] == "k=60 is an empirical constant from TREC."
    assert "curriculum_summon_hint" not in td
    assert "workflow_directive" not in td


@pytest.mark.asyncio
async def test_side_thread_crud_isolation_snapshot_and_cascade_archive(db_session, test_workspace):
    db, ws = db_session, test_workspace
    other = Workspace(slug=uuid4().hex, name="OtherWS")
    demo_ws = Workspace(slug="demo-" + uuid4().hex[:6], name="Demo", is_demo=True)
    db.add_all([other, demo_ws])
    await db.flush()

    try:
        parent = StudySession(
            workspace_id=ws.id,
            title="RAG 工程主会话",
            active_mode="free",
            context={"mode": "auto", "pinned_pack_id": "ai-engineering", "active_model_id": "test-model"},
        )
        db.add(parent)
        await db.flush()

        m1 = StudyMessage(
            session_id=parent.id,
            request_id=f"req-{uuid4().hex[:8]}",
            role="user",
            content="BM25 和 Dense 怎么融合？",
            status="completed",
            action="explain",
            coach={"mode": "auto"},
        )
        m2 = StudyMessage(
            session_id=parent.id,
            request_id=m1.request_id,
            role="assistant",
            content="推荐用 RRF，k=60 稳定融合排名倒数。",
            status="completed",
            action="explain",
            coach={"mode": "auto"},
        )
        m3 = StudyMessage(
            session_id=parent.id,
            request_id=f"req-{uuid4().hex[:8]}",
            role="user",
            content="后面的话题不应该出现在前面锚点的快照里。",
            status="completed",
            action="explain",
            coach={"mode": "auto"},
        )
        db.add_all([m1, m2, m3])
        await db.commit()

        # Create side thread anchored at m2 (Fork-on-Read snapshot excludes m3!)
        created = await create_side_thread(
            parent.id,
            CreateSideThreadRequest(anchor_message_id=m2.id, quoted_text="RRF，k=60 稳定融合排名倒数"),
            db,
            ws,
        )
        side_id = created["id"]
        assert created["parent_session_id"] == parent.id
        assert created["anchor_message_id"] == m2.id
        assert created["anchor_role"] == "assistant"
        assert "RRF" in created["quoted_text"]

        # Main history excludes child side threads
        hist = await api.history(db, ws, offset=0, limit=50, q="")
        hist_ids = {item["id"] for item in hist["items"]}
        assert parent.id in hist_ids
        assert side_id not in hist_ids

        # Parent detail exposes side_thread_count=1 and leaves parent messages untouched
        p_detail = await api.detail(parent.id, db, ws)
        assert p_detail["side_thread_count"] == 1
        assert len(p_detail["messages"]) == 3

        # Side session detail has frozen snapshot up to m2 only (not m3)
        s_detail = await api.detail(side_id, db, ws)
        assert s_detail["parent_session_id"] == parent.id
        assert s_detail["side_thread_count"] == 0
        sq_ctx = s_detail["context"]["side_question"]
        snap_ids = [item["id"] for item in sq_ctx["parent_context_snapshot"]]
        assert snap_ids == [m1.id, m2.id]
        assert m3.id not in snap_ids
        assert s_detail["context"]["active_model_id"] == "test-model"

        # List side threads returns 1 item
        listed = await list_side_threads(parent.id, db, ws)
        assert listed["total"] == 1
        assert listed["items"][0]["id"] == side_id

        # Nested side thread rejected with 422
        with pytest.raises(HTTPException) as exc_nest:
            await create_side_thread(
                side_id,
                CreateSideThreadRequest(quoted_text="nested"),
                db,
                ws,
            )
        assert exc_nest.value.status_code == 422

        # Cross-workspace access rejected with 404
        with pytest.raises(HTTPException) as exc_other:
            await list_side_threads(parent.id, db, other)
        assert exc_other.value.status_code == 404

        # Demo workspace write rejected with 403 (both create and delete)
        with pytest.raises(HTTPException) as exc_demo:
            await create_side_thread(
                parent.id,
                CreateSideThreadRequest(quoted_text="demo blocked"),
                db,
                demo_ws,
            )
        assert exc_demo.value.status_code == 403

        with pytest.raises(HTTPException) as exc_demo_del:
            await delete_side_thread(parent.id, side_id, db, demo_ws)
        assert exc_demo_del.value.status_code == 403

        # Create second side thread, delete first, then archive parent -> cascades hide to second
        created2 = await create_side_thread(
            parent.id,
            CreateSideThreadRequest(anchor_message_id=m2.id, quoted_text="第二条追问"),
            db,
            ws,
        )
        side2_id = created2["id"]
        assert (await list_side_threads(parent.id, db, ws))["total"] == 2

        await delete_side_thread(parent.id, side_id, db, ws)
        listed_after_del = await list_side_threads(parent.id, db, ws)
        assert listed_after_del["total"] == 1
        assert listed_after_del["items"][0]["id"] == side2_id

        await api.archive(parent.id, db, ws)
        with pytest.raises(HTTPException) as exc_gone:
            await api.detail(side2_id, db, ws)
        assert exc_gone.value.status_code == 404
    finally:
        await db.execute(delete(Workspace).where(Workspace.id.in_([other.id, demo_ws.id])))
        await db.commit()
