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


async def _audit(db, ctx, operation, result, *, nested=False):
    from app.domains.config_control.audit import record_config_audit

    row = await record_config_audit(
        db, workspace_id=ctx.workspace_id, session_id=ctx.session_id, domain="plan_task",
        action=f"plan_task.{operation}", summary=result["summary"], target_ref=result["target_ref"],
        before={"_undo_kind": "resource_op", "_resource_kind": "plan_task", "_undo_op": operation,
                "before": result["before"]},
        after={"after": result["after"]} if nested else result["after"], undo_supported=True,
    )
    await db.commit()
    return row


async def test_plan_must_undo_in_order_without_overwriting_an_edit(db_session, test_workspace):
    from app.domains.config_control.audit import undo_config_audit

    db, ws = db_session, test_workspace
    ctx = await _conversation(db, ws)
    new = await ops.create_plan_task_op(db, ctx, {"title": "幂等重放", "est_minutes": 25})
    task = {"task_id": new["after"]["id"]}
    created = await _audit(db, ctx, "create", new, nested=True)
    change = await ops.update_plan_task_op(db, ctx, {**task, "title": "保留新计划", "est_minutes": 30})
    changed = await _audit(db, ctx, "update", change)
    done = await _audit(db, ctx, "complete", await ops.complete_plan_task_op(db, ctx, task))
    for earlier in (created, changed):
        with pytest.raises(HTTPException) as exc:
            await undo_config_audit(db, ws, earlier.id)
        assert exc.value.status_code == 409
        assert earlier.undone_at is None
    assert (await ops.get_plan_task(db, ctx, task["task_id"]))["status"] == "DONE"
    await undo_config_audit(db, ws, done.id)
    assert (await undo_config_audit(db, ws, done.id))["already_undone"] is True
    assert await ops.get_plan_task(db, ctx, task["task_id"]) == change["after"]
    await undo_config_audit(db, ws, changed.id)
    assert await ops.get_plan_task(db, ctx, task["task_id"]) == new["after"]
    await undo_config_audit(db, ws, created.id)
    assert await ops.get_plan_task(db, ctx, task["task_id"]) is None


async def test_plan_reopen_restores_actual_completion_and_rejects_out_of_order_undo(db_session, test_workspace):
    from app.domains.config_control.audit import undo_config_audit

    db, ws = db_session, test_workspace
    ctx = await _conversation(db, ws)
    new = await ops.create_plan_task_op(db, ctx, {"title": "保留完成时间"})
    task = {"task_id": new["after"]["id"]}
    finished = await ops.complete_plan_task_op(db, ctx, task)
    done = await _audit(db, ctx, "complete", finished)
    reopened = await _audit(db, ctx, "update", await ops.update_plan_task_op(db, ctx, {**task, "status": "IN_PROGRESS"}))
    with pytest.raises(HTTPException) as exc:
        await undo_config_audit(db, ws, done.id)
    assert exc.value.status_code == 409
    await undo_config_audit(db, ws, reopened.id)
    assert await ops.get_plan_task(db, ctx, task["task_id"]) == finished["after"]
    await undo_config_audit(db, ws, done.id)
    assert await ops.get_plan_task(db, ctx, task["task_id"]) == new["after"]


async def test_session_cards_overlay_undo_only_on_matching_workspace_and_conversation(db_session, test_workspace):
    from app.domains.config_control.audit import hydrate_undo_state, undo_config_audit

    db, ws = db_session, test_workspace
    ctx = await _conversation(db, ws)
    created = await _audit(db, ctx, "create", await ops.create_plan_task_op(db, ctx, {"title": "旧卡片刷新"}))
    persisted = {"audit_id": created.id, "undo_supported": True}
    messages = [{"config_cards": [persisted]}, {"tool_proposals": [persisted, {"audit_id": None}]}]
    await hydrate_undo_state(db, ws.id, ctx.session_id, messages)
    assert "undone" not in messages[0]["config_cards"][0]
    await undo_config_audit(db, ws, created.id)
    for wid, sid in [(ws.id + 1, ctx.session_id), (ws.id, ctx.session_id + 1)]:
        await hydrate_undo_state(db, wid, sid, messages)
        assert "undone" not in messages[1]["tool_proposals"][0]
    await hydrate_undo_state(db, ws.id, ctx.session_id, messages)
    expected = {"audit_id": created.id, "undo_supported": False, "undone": True}
    assert messages == [{"config_cards": [expected]}, {"tool_proposals": [expected, {"audit_id": None}]}]
    assert persisted == {"audit_id": created.id, "undo_supported": True}
