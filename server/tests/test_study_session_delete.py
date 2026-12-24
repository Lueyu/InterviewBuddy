"""End-to-end tests for hardened DELETE /api/v1/study/sessions/{session_id}."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from credential_fixtures import enroll_token
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import study_chat
from app.api.v1 import study_chat_sessions as chat_sessions_api
from app.db import get_session
from app.main import app
from app.models import Exam, Question, Workspace
from app.models.study_chat import StudyInterviewQuestion, StudyMessage, StudySession
from app.models.study_notes import StudyNote
from app.models.tool_invocation import ToolInvocation


@pytest_asyncio.fixture
async def delete_client(db_session, test_workspace, monkeypatch):
    other = Workspace(slug=f"other-{uuid4().hex[:10]}", name="Other tenant")
    demo = Workspace(slug=f"demo-{uuid4().hex[:8]}", name="Demo Workspace", is_demo=True)
    db_session.add_all([other, demo])
    await db_session.commit()
    other_id, demo_id = other.id, demo.id

    tokens = [uuid4().hex for _ in range(3)]
    for space, token in zip((test_workspace, other, demo), tokens):
        await enroll_token(db_session, token, space.slug)

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def request_db():
        async with factory() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1"
        ) as client:
            yield (
                client,
                {"Authorization": "Bearer " + tokens[0], "X-Workspace": test_workspace.slug},
                {"Authorization": "Bearer " + tokens[1], "X-Workspace": other.slug},
                {"Authorization": "Bearer " + tokens[2], "X-Workspace": demo.slug},
                other,
                demo,
                factory,
            )
    finally:
        await db_session.rollback()
        await db_session.execute(delete(Workspace).where(Workspace.id.in_([other_id, demo_id])))
        await db_session.commit()


@pytest.mark.asyncio
async def test_delete_session_soft_hides_preserves_notes_questions_and_exams(delete_client, test_workspace):
    client, owner_h, _, _, _, _, factory = delete_client

    create_res = await client.post("/study/sessions", json={"title": "RAG 混合检索排障"}, headers=owner_h)
    assert create_res.status_code == 201
    sid = create_res.json()["id"]

    async with factory() as db:
        note = StudyNote(
            workspace_id=test_workspace.id,
            title="RRF 笔记",
            personal_notes_md="RRF 融合公式",
            origin_session_id=sid,
            last_study_session_id=sid,
        )
        question = Question(
            short_code=f"Q-{uuid4().hex[:8]}",
            workspace_id=test_workspace.id,
            topic="rag",
            title="如何设计 Hybrid RAG？",
            qtype="open",
            difficulty=3,
            rubric=[],
            tags=["rag"],
        )
        exam = Exam(
            workspace_id=test_workspace.id,
            title="RAG 专项模考报告",
            kind=Exam.KIND_FOCUSED,
            status=Exam.STATUS_COMPLETED,
            interview_config={"origin_session_id": sid},
        )
        db.add_all([note, question, exam])
        await db.flush()
        q_row = StudyInterviewQuestion(
            question_id=question.id,
            session_id=sid,
            snapshot_hash=uuid4().hex,
        )
        db.add(q_row)
        await db.commit()
        note_id, question_id, exam_id = note.id, question.id, exam.id

    del_res = await client.delete(f"/study/sessions/{sid}", headers=owner_h)
    assert del_res.status_code == 200
    assert del_res.json() == {"id": sid}

    list_res = await client.get("/study/sessions", headers=owner_h)
    assert list_res.status_code == 200
    assert all(item["id"] != sid for item in list_res.json()["items"])

    detail_res = await client.get(f"/study/sessions/{sid}", headers=owner_h)
    assert detail_res.status_code == 404

    async with factory() as db:
        persisted_session = await db.get(StudySession, sid)
        assert persisted_session is not None
        assert persisted_session.hidden_at is not None
        assert persisted_session.status == "ended"

        persisted_note = await db.get(StudyNote, note_id)
        assert persisted_note is not None
        assert persisted_note.origin_session_id == sid
        assert persisted_note.last_study_session_id is None
        assert persisted_note.personal_notes_md == "RRF 融合公式"

        persisted_q = await db.get(StudyInterviewQuestion, question_id)
        assert persisted_q is not None

        persisted_exam = await db.get(Exam, exam_id)
        assert persisted_exam is not None


@pytest.mark.asyncio
async def test_delete_working_session_interrupts_notifies_stream_and_rejects_pending_hitl(
    delete_client, test_workspace, monkeypatch
):
    client, owner_h, _, _, other_ws, _, factory = delete_client

    notified_ids: list[int] = []
    orig_notify = study_chat.notify_stream

    def spy_notify(reply):
        notified_ids.append(reply.id)
        orig_notify(reply)

    monkeypatch.setattr(study_chat, "notify_stream", spy_notify)

    create_res = await client.post("/study/sessions", json={"title": "正在生成中的会话"}, headers=owner_h)
    assert create_res.status_code == 201
    sid = create_res.json()["id"]

    async with factory() as db:
        gen_msg = StudyMessage(
            session_id=sid,
            request_id=f"req-{uuid4().hex[:8]}",
            role="assistant",
            content="部分已生成文本",
            status="generating",
            action="explain",
            attempt=2,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            coach={
                "accept_version": 3,
                "trace": {"stage": "streaming", "steps": [{"stage": "retrieval"}]},
            },
        )
        db.add(gen_msg)
        await db.flush()

        pending_inv = ToolInvocation(
            workspace_id=test_workspace.id,
            session_id=sid,
            message_id=gen_msg.id,
            tool_call_id="call_pending_1",
            tool_name="save_study_note",
            idempotency_key=f"idem-pending-{uuid4().hex[:8]}",
            status=ToolInvocation.STATUS_PENDING,
            arguments_json={"title": "待确认笔记"},
            summary_json={"label": "保存笔记"},
        )
        executed_inv = ToolInvocation(
            workspace_id=test_workspace.id,
            session_id=sid,
            message_id=gen_msg.id,
            tool_call_id="call_done_1",
            tool_name="save_study_note",
            idempotency_key=f"idem-done-{uuid4().hex[:8]}",
            status=ToolInvocation.STATUS_EXECUTED,
            arguments_json={"title": "已执行笔记"},
            summary_json={"label": "已执行"},
        )
        other_ws_inv = ToolInvocation(
            workspace_id=other_ws.id,
            session_id=None,
            message_id=None,
            tool_call_id="call_other_1",
            tool_name="save_study_note",
            idempotency_key=f"idem-other-{uuid4().hex[:8]}",
            status=ToolInvocation.STATUS_PENDING,
            arguments_json={"title": "其他工作区待审批"},
            summary_json={"label": "其他工作区"},
        )
        db.add_all([pending_inv, executed_inv, other_ws_inv])
        await db.commit()
        gen_msg_id = gen_msg.id
        pending_inv_id = pending_inv.id
        executed_inv_id = executed_inv.id
        other_ws_inv_id = other_ws_inv.id

    del_res = await client.delete(f"/study/sessions/{sid}", headers=owner_h)
    assert del_res.status_code == 200
    assert gen_msg_id in notified_ids, "Deleting a generating session must notify live SSE subscribers"

    async with factory() as db:
        msg = await db.get(StudyMessage, gen_msg_id)
        assert msg is not None
        assert msg.status == "interrupted"
        assert msg.expires_at is None
        assert msg.error == "会话已移除"
        assert msg.coach["accept_version"] == 4
        assert msg.coach["cancelled"] is True
        assert msg.coach["trace"]["stage"] == "interrupted"
        assert msg.coach["trace"]["error_kind"] == "cancelled"
        assert msg.coach["trace"]["steps"] == [{"stage": "retrieval"}]

        p_inv = await db.get(ToolInvocation, pending_inv_id)
        assert p_inv is not None
        assert p_inv.status == ToolInvocation.STATUS_REJECTED
        assert p_inv.reject_reason == "会话已移除"
        assert p_inv.rejected_at is not None
        assert p_inv.revision == 2

        e_inv = await db.get(ToolInvocation, executed_inv_id)
        assert e_inv is not None
        assert e_inv.status == ToolInvocation.STATUS_EXECUTED

        o_inv = await db.get(ToolInvocation, other_ws_inv_id)
        assert o_inv is not None
        assert o_inv.status == ToolInvocation.STATUS_PENDING


@pytest.mark.asyncio
async def test_delete_session_blocks_demo_workspace_and_cross_tenant_idor(delete_client, test_workspace):
    client, owner_h, other_h, demo_h, _, demo_ws, factory = delete_client

    owner_res = await client.post("/study/sessions", json={"title": "Owner Private"}, headers=owner_h)
    assert owner_res.status_code == 201
    owner_sid = owner_res.json()["id"]

    # Cross-tenant IDOR attempt must 404 and leave owner's session intact
    idor_res = await client.delete(f"/study/sessions/{owner_sid}", headers=other_h)
    assert idor_res.status_code == 404

    async with factory() as db:
        owner_row = await db.get(StudySession, owner_sid)
        assert owner_row is not None and owner_row.hidden_at is None

        demo_session = StudySession(
            workspace_id=demo_ws.id,
            title="演示会话（只读）",
            status="active",
            context={},
        )
        db.add(demo_session)
        await db.commit()
        demo_sid = demo_session.id

    # HTTP route with is_demo=True workspace fails closed (403/404)
    demo_del = await client.delete(f"/study/sessions/{demo_sid}", headers=demo_h)
    assert demo_del.status_code in (403, 404)

    # Direct handler invocation with is_demo=True OR slug="demo" must both fail-closed with 403
    async with factory() as db:
        with pytest.raises(HTTPException) as exc:
            await chat_sessions_api.archive(demo_sid, db, demo_ws)
        assert exc.value.status_code == 403

        slug_demo_ws = Workspace(id=demo_ws.id, slug="demo", name="Slug Demo", is_demo=False)
        with pytest.raises(HTTPException) as slug_exc:
            await chat_sessions_api.archive(demo_sid, db, slug_demo_ws)
        assert slug_exc.value.status_code == 403

        demo_row = await db.scalar(select(StudySession).where(StudySession.id == demo_sid))
        assert demo_row is not None and demo_row.hidden_at is None
