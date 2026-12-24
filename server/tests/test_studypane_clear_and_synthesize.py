"""Tests for in-place chat clearing, archive pointer cleanup, and direct Markdown note synthesis."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.ai.llm.adapter.types import LLMCallResult
from app.api.v1 import study_chat_sessions as chat_sessions_api
from app.api.v1 import study_notes as notes_api
from app.domains.study import note_synthesis
from app.domains.study import notes as notes_service
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyNote


def _msg(sid: int, role: str, content: str, *, status: str = "completed", coach: dict | None = None) -> StudyMessage:
    return StudyMessage(
        session_id=sid,
        role=role,
        request_id=uuid4().hex,
        content=content,
        status=status,
        action="explain",
        coach=coach or {},
        expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)) if status == "generating" else None,
    )


@pytest.mark.asyncio
async def test_clear_session_messages_in_place_resets_transient_context_and_keeps_settings(
    db_session, test_workspace
):
    db, ws = db_session, test_workspace
    sess = StudySession(
        workspace_id=ws.id,
        title="RAG 精讲",
        active_mode="interview",
        context={
            "project_id": 42,
            "active_model_id": "deepseek-v4-flash",
            "archived_summary": "old summary",
            "archived_message_count": 6,
            "grill_state": {"round": 2},
            "retake_attempts": [{"user_answer": "x"}],
            "study_mastery": {"active": True},
        },
    )
    db.add(sess)
    await db.flush()
    db.add_all([
        _msg(sess.id, "user", "RRF 和加权平均有什么区别？"),
        _msg(sess.id, "assistant", "RRF 按排名倒数融合，避免量纲不一致。"),
    ])
    await db.commit()

    res = await chat_sessions_api.clear_session_messages(sess.id, db, ws)
    assert res == {"session_id": sess.id, "deleted_messages": 2}

    remaining = (await db.scalars(select(StudyMessage).where(StudyMessage.session_id == sess.id))).all()
    assert remaining == []
    await db.refresh(sess)
    assert sess.active_mode == "free"
    assert sess.context["project_id"] == 42
    assert sess.context["active_model_id"] == "deepseek-v4-flash"
    for transient in ("archived_summary", "archived_message_count", "grill_state", "retake_attempts", "study_mastery"):
        assert transient not in sess.context


@pytest.mark.asyncio
async def test_clear_session_messages_blocks_while_generating(db_session, test_workspace):
    db, ws = db_session, test_workspace
    sess = StudySession(workspace_id=ws.id, title="生成中会话")
    db.add(sess)
    await db.flush()
    db.add(_msg(sess.id, "assistant", "partial", status="generating"))
    await db.commit()

    with pytest.raises(HTTPException) as exc:
        await chat_sessions_api.clear_session_messages(sess.id, db, ws)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_archive_session_clears_dangling_last_study_session_id(db_session, test_workspace):
    db, ws = db_session, test_workspace
    sess = StudySession(workspace_id=ws.id, title="即将归档")
    db.add(sess)
    await db.flush()
    note = StudyNote(
        workspace_id=ws.id,
        title="课程精讲 #1",
        kind="curriculum",
        last_study_session_id=sess.id,
        personal_notes_md="保留个人笔记",
    )
    db.add(note)
    await db.commit()

    await chat_sessions_api.archive(sess.id, db, ws)
    await db.refresh(note)
    assert note.last_study_session_id is None
    assert note.personal_notes_md == "保留个人笔记"


@pytest.mark.asyncio
async def test_synthesize_note_endpoint_uses_real_llm_adapter_and_includes_blocks(
    db_session, test_workspace, monkeypatch
):
    db, ws = db_session, test_workspace
    sess = StudySession(workspace_id=ws.id, title="重排架构")
    db.add(sess)
    await db.flush()
    u_msg = _msg(sess.id, "user", "为什么 Cross-Encoder 重排在 CPU 上慢？")
    a_msg = _msg(
        sess.id,
        "assistant",
        "因为必须在线拼接 Query 与文档跑全层自注意力。",
        coach={"blocks": [{"type": "takeaway_card", "title": "硬件约束", "points": ["2C2G 建议精排池 <= 20"]}]},
    )
    note = StudyNote(
        workspace_id=ws.id,
        title="RAG 检索与重排",
        kind="curriculum",
        personal_notes_md="## 已有口述\n- 讲清双路召回。",
    )
    db.add_all([u_msg, a_msg, note])
    await db.commit()

    captured_messages = []
    captured_kwargs = {}

    async def fake_resolve_cfg(_billing_scope=None, *, session=None):
        return {"provider": "openai_compatible", "api_key": "test-key", "model": "deepseek-v4-flash"}

    async def fake_complete(self, messages, **kwargs):
        captured_messages.extend(messages)
        captured_kwargs.update(kwargs)
        return LLMCallResult(
            ok=True,
            content="```markdown\n### 重排延迟边界\n- Cross-Encoder 需在线拼接计算，2C2G 建议候选池 ≤ 20。\n```",
            finish_reason="stop",
            usage={"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165},
            meta={"reported_model": "deepseek-v4-flash"},
        )

    monkeypatch.setattr(notes_service, "_resolve_note_llm_config", fake_resolve_cfg)
    monkeypatch.setattr(note_synthesis.AgentAdapter, "complete", fake_complete)

    res = await notes_api.synthesize_note_from_chat(
        sess.id,
        notes_api.SynthesizeNoteIn(note_id=note.id, focus_message_id=a_msg.id),
        ws=ws,
        db=db,
    )
    assert captured_kwargs.get("stream") is True
    assert res["generation_mode"] == "llm"
    assert res["model"] == "deepseek-v4-flash"
    assert res["tokens_used"] == 165
    assert res["focus_message_id"] == a_msg.id
    assert res["markdown"].startswith("### 重排延迟边界")
    assert "```" not in res["markdown"]
    user_prompt = captured_messages[-1]["content"]
    assert "2C2G 建议精排池 <= 20" in user_prompt
    assert "已有个人笔记" in user_prompt
    assert "[FOCUS]" in user_prompt

    # An empty markdown fence after stripping must fail with 502 instead of returning empty HTTP 200.
    async def fake_empty_fence(self, messages, **kwargs):
        return LLMCallResult(
            ok=True,
            content="```markdown\n   \n```",
            finish_reason="stop",
            usage={"total_tokens": 12},
        )

    monkeypatch.setattr(note_synthesis.AgentAdapter, "complete", fake_empty_fence)
    with pytest.raises(HTTPException) as empty_exc:
        await notes_api.synthesize_note_from_chat(
            sess.id,
            notes_api.SynthesizeNoteIn(note_id=note.id),
            ws=ws,
            db=db,
        )
    assert empty_exc.value.status_code == 502
