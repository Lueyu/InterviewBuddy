"""Admission, idempotency and revocation for transient browser folder grants."""
import json

from fastapi import BackgroundTasks, HTTPException
import pytest
from sqlalchemy import select

from app.api.v1 import study_chat
from app.domains.study import authorized_folder as folders
from app.models.study_chat import StudyMessage, StudySession


@pytest.fixture
def folder(monkeypatch, tmp_path):
    monkeypatch.setattr(folders, "_LEGACY_FOLDER_DIR", tmp_path / "legacy")
    monkeypatch.setattr(folders, "_RAM_FOLDERS", {})
    return {"folder_name": "sample", "files": [{"path": "src/main.py", "content": "\n    SAMPLE_LINE = 73821\n"}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("inline", [True, False])
async def test_cloud_rejects_folder_before_storing_or_accepting_message(
    db_session, test_workspace, monkeypatch, inline, folder,
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    ws, db = test_workspace, db_session
    sid = (await study_chat.create(study_chat.StartSession(), db, ws))["id"]
    with pytest.raises(HTTPException) as denied:
        if inline:
            msg = study_chat.NewMessage(request_id="req1", content="Read the code", authorized_folder=folder)
            await study_chat.send(sid, msg, BackgroundTasks(), db, ws)
        else:
            await study_chat.authorize_session_folder(sid, study_chat.AuthorizedFolderIn(**folder), db, ws)
    assert denied.value.status_code == 403 and denied.value.detail["code"] == "SOURCE_ANALYSIS_LOCAL_ONLY"
    assert not folders.has_authorized_folder(ws.id, sid)
    assert not await db.scalar(select(StudyMessage).where(StudyMessage.session_id == sid))
    assert "authorized_folder" not in (await db.get(StudySession, sid)).context


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_inline_grant_never_persists_files_and_dedupe_detects_different_content(
    db_session, test_workspace, folder,
):
    ws, db = test_workspace, db_session
    sid = (await study_chat.create(study_chat.StartSession(), db, ws))["id"]

    async def send():
        msg = study_chat.NewMessage(request_id="req1", content="Read the code", authorized_folder=folder)
        return await study_chat.send(sid, msg, BackgroundTasks(), db, ws)

    accepted = await send()
    session = await db.get(StudySession, sid)
    assert study_chat.session_item(session)["context"]["authorized_folder"]["file_count"] == 1
    rows = (await db.scalars(select(StudyMessage).where(StudyMessage.session_id == sid))).all()
    assert len(rows) == 2
    assert "SAMPLE_LINE" not in json.dumps([session.context, *[row.coach for row in rows]])
    assert "2:     SAMPLE_LINE = 73821" in folders.read_authorized_folder_lines(ws.id, sid, path="src/main.py")["content"]
    assert (await send())["assistant_message_id"] == accepted["assistant_message_id"]
    folder["files"][0]["content"] = "changed"
    with pytest.raises(HTTPException) as duplicate:
        await send()
    assert duplicate.value.status_code == 409
    assert folders.delete_authorized_folder(ws.id, sid)
    assert "authorized_folder" not in study_chat.session_item(session)["context"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_standalone_folder_preserves_line_numbers_and_revoke_drops_access(db_session, test_workspace, folder):
    ws, db = test_workspace, db_session
    sid = (await study_chat.create(study_chat.StartSession(), db, ws))["id"]
    receipt = await study_chat.authorize_session_folder(sid, study_chat.AuthorizedFolderIn(**folder), db, ws)
    assert "SAMPLE_LINE" not in json.dumps(receipt)
    assert "2:     SAMPLE_LINE = 73821" in folders.read_authorized_folder_lines(ws.id, sid, path="src/main.py")["content"]
    await study_chat.revoke_session_folder(sid, db, ws)
    assert not folders.has_authorized_folder(ws.id, sid)
    assert "authorized_folder" not in (await db.get(StudySession, sid)).context
