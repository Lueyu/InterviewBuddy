"""Undo must survive audit redaction without removing subsequent work."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.ai.telemetry.diagnostics import redact_sensitive_payload
from app.domains.study import note_store
from app.domains.study import plugin_resources as ops
from app.models import KnowledgeDocument, StudyNote, StudyNoteVersion, StudySession

pytestmark = pytest.mark.asyncio


async def _conversation(db, workspace):
    row = StudySession(workspace_id=workspace.id, title="保留原对话", context={})
    db.add(row)
    await db.flush()
    return SimpleNamespace(workspace_id=workspace.id, session_id=row.id)


async def _note(db, ctx):
    result = await ops.propose_note_op(db, ctx, {"title": "边界检查", "body_markdown": "保存后再核对版本和会话归属。"})
    return result["before"]


async def test_redacted_legacy_note_undo_keeps_chat_and_removes_only_own_mirror(db_session, test_workspace):
    db = db_session
    ctx = await _conversation(db, test_workspace)
    first, second = await _note(db, ctx), await _note(db, ctx)
    anchor = (await db.get(StudyNote, second["note_id"])).origin_session_id
    assert anchor != ctx.session_id
    for kind in ["library_note", "study_note", "uploaded_file"]:
        db.add(KnowledgeDocument(workspace_id=ctx.workspace_id, title="笔记", source_kind=kind,
                                 external_ref_id=str(first["note_id"]), raw_sha256="b" * 64))
    await db.flush()
    for old_id, note in [(None, first), (anchor, second)]:
        receipt = redact_sensitive_payload({"note_id": note["note_id"], "anchor_session_id": old_id})
        assert receipt["anchor_session_id"] == "[REDACTED]"
        await ops.undo_note_propose(db, ctx, receipt)
        assert await db.get(StudyNote, note["note_id"]) is None
        assert await db.get(StudySession, ctx.session_id) is not None
    assert await db.get(StudySession, anchor) is None
    kinds = await db.scalars(select(KnowledgeDocument.source_kind).where(
        KnowledgeDocument.workspace_id == ctx.workspace_id, KnowledgeDocument.external_ref_id == str(first["note_id"])))
    assert list(kinds) == ["uploaded_file"]


async def test_note_undo_rejects_foreign_and_edited_note(db_session, test_workspace):
    db = db_session
    ctx = await _conversation(db, test_workspace)
    original = await _note(db, ctx)
    other = SimpleNamespace(workspace_id=ctx.workspace_id + 1000000, session_id=ctx.session_id)
    with pytest.raises(HTTPException) as exc:
        await ops.undo_note_propose(db, other, original)
    assert exc.value.status_code == 404
    note_id = original["note_id"]
    await note_store.edit_note(db, ctx.workspace_id, note_id, note_store.EditIn(
        expected_version_id=original["version_id"], title="保留用户后续编辑", body="第二版正文"))
    with pytest.raises(HTTPException) as exc:
        await ops.undo_note_propose(db, ctx, original)
    assert exc.value.status_code == 409
    assert (await db.get(StudyNote, note_id)).title == "保留用户后续编辑"


async def test_note_undo_rejects_derived_cards_and_wrong_version(db_session, test_workspace):
    db = db_session
    ctx = await _conversation(db, test_workspace)
    receipt = await _note(db, ctx)
    with pytest.raises(HTTPException) as exc:
        await ops.undo_note_propose(db, ctx, {**receipt, "version_id": receipt["version_id"] + 1})
    assert exc.value.status_code == 409
    version = await db.get(StudyNoteVersion, receipt["version_id"])
    version.cards_generated = True
    await db.flush()
    with pytest.raises(HTTPException) as exc:
        await ops.undo_note_propose(db, ctx, receipt)
    assert exc.value.status_code == 409
    assert await db.get(StudyNote, receipt["note_id"]) is not None
