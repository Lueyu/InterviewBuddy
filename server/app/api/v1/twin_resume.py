"""Digital Twin Resume Intake API (`/api/v1/twin/resume/*`): preview, commit, delete."""
from __future__ import annotations

import sys
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, get_workspace
from app.domains.learning.resume_intake import (
    commit_resume_dossier,
    delete_resume_dossier,
    extract_resume_markdown_in_memory,
    parse_resume_preview,
)
from app.domains.learning.resume_intake_models import ResumeCommitRequest
from app.domains.project.ephemeral_scanner import MAX_UPLOAD_BYTES
from app.models import Workspace
from app.platform.workspace.authored_store import AuthoredSecretRejectedError

router = APIRouter()


def _parent_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get("app.api.v1.twin")
    return getattr(mod, name, default) if mod is not None else default


def _forbid_demo(ws: Workspace) -> None:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览，登录后可导入你的个人简历。")


@router.post("/resume/parse-preview")
async def post_twin_resume_parse_preview(
    file: UploadFile | None = File(default=None),
    pasted_text: str = Form(default=""),
    allow_external_model: bool = Form(default=False),
    redact_contact: bool = Form(default=True),
    role_hint: str | None = Form(default=None),
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    """Parse an uploaded resume file or pasted text strictly in RAM and return a reviewable preview."""
    _forbid_demo(ws)
    extract_fn = _parent_attr("extract_resume_markdown_in_memory", extract_resume_markdown_in_memory)
    parse_fn = _parent_attr("parse_resume_preview", parse_resume_preview)

    raw_text = ""
    source_filename = "pasted_resume.txt"
    file_meta: dict[str, Any] = {"file_kind": "text", "page_count": 1, "parser": "pasted_text", "warning": ""}

    if file is not None and (file.filename or "").strip():
        source_filename = (file.filename or "resume.pdf").strip()
        raw_buf: bytearray | None = bytearray()
        try:
            chunk_size = 64 * 1024
            while True:
                remaining = MAX_UPLOAD_BYTES - len(raw_buf)
                chunk = await file.read(min(chunk_size, remaining + 1))
                if not chunk:
                    break
                if len(raw_buf) + len(chunk) > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail={
                            "code": "PAYLOAD_TOO_LARGE",
                            "message": f"上传文件体积超过上限（最大 {max(1, MAX_UPLOAD_BYTES // (1024 * 1024))} MB）。",
                        },
                    )
                raw_buf.extend(chunk)
            raw_text, file_meta = await extract_fn(
                filename=source_filename,
                raw_bytes=bytes(raw_buf),
                session=session,
                workspace_id=ws.id,
                allow_external_model=bool(allow_external_model is True),
            )
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            if raw_buf is not None:
                if len(raw_buf):
                    raw_buf[:] = b"\x00" * len(raw_buf)
                raw_buf.clear()
            await file.close()
    elif (pasted_text or "").strip():
        raw_text = pasted_text.strip()
        source_filename = "粘贴简历文本"
    else:
        raise HTTPException(status_code=422, detail="请上传简历文件或粘贴简历正文。")

    try:
        return await parse_fn(
            session,
            ws,
            raw_text=raw_text,
            source_filename=source_filename,
            file_meta=file_meta,
            allow_external_model=bool(allow_external_model is True),
            redact_contact=bool(redact_contact),
            role_hint=role_hint,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/resume/commit")
async def post_twin_resume_commit(
    body: ResumeCommitRequest,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    """Persist user-reviewed resume dossier into CareerAsset(RESUME), create/merge Projects, and mirror to RAG."""
    _forbid_demo(ws)
    commit_fn = _parent_attr("commit_resume_dossier", commit_resume_dossier)
    try:
        return await commit_fn(session, ws, body)
    except (AuthoredSecretRejectedError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/resume")
async def delete_twin_resume(
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    """Remove the workspace's stored resume snapshot and clear its RAG mirror (keeps user's projects)."""
    _forbid_demo(ws)
    del_fn = _parent_attr("delete_resume_dossier", delete_resume_dossier)
    deleted = await del_fn(session, ws.id)
    return {"deleted": deleted}
