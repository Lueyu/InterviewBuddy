"""Async interview-note import + autonomous curation & RL feedback API."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.api.deps import get_workspace, get_workspace_principal
from app.db import get_session
from app.domains.bank.autonomous_curation import (
    admit_question_from_trace,
    enqueue_interview_note_import_task,
)
from app.domains.bank.curation_inputs import MAX_BATCH_BYTES, MAX_FILES
from app.platform.documents.text_extract import MAX_FILE_BYTES, MAX_TEXT_CHARS
from app.models.curation_trace import CurationDecisionTrace
from app.models.question import Question
from app.models.workspace import Workspace

router = APIRouter(tags=["curation"])


class CurationFeedbackIn(BaseModel):
    action: Literal["dismiss", "salvage"]
    reason: str | None = Field(default=None, max_length=500)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _serialize_admitted(trace: CurationDecisionTrace, q: Question) -> dict[str, Any]:
    meta = q.generation_meta or {}
    return {
        "id": q.id,
        "question_id": q.id,
        "short_code": q.short_code,
        "title": q.title,
        "original_title": (trace.raw_question_json or {}).get("title") or q.title,
        "topic": q.topic,
        "skill": q.skill.name if q.skill else None,
        "qtype": q.qtype,
        "difficulty": q.difficulty,
        "company": q.company,
        "role": q.role,
        "tags": list(q.tags or []),
        "trace_id": trace.id,
        "task_id": trace.task_id,
        "ai_action": trace.ai_action,
        "decision_source": ((trace.implicit_signals_json or {}).get("review") or {}).get("decision_source", "legacy"),
        "confidence": trace.confidence,
        "ai_rationale": trace.rationale,
        "matched_project": meta.get("matched_project"),
        "adapted_prompt": meta.get("adapted_prompt") or "",
        "answer_markdown": q.answer_html or "",
        "explicit_reward": trace.explicit_reward,
        "created_at": trace.created_at.isoformat() if trace.created_at else None,
    }


@router.post("/tasks/import-interview-notes", status_code=202)
async def import_interview_notes_async(
    request: Request,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    principal = get_workspace_principal(ws)
    content_type = (request.headers.get("content-type") or "").lower()
    pasted_text = ""
    url: str | None = None
    source_kind: str | None = None
    company: str | None = None
    role: str | None = None
    files_mem: list[tuple[str, bytearray]] = []

    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            pasted_text = str(form.get("pasted_text") or form.get("text") or "")
            raw_url = str(form.get("url") or "").strip()
            url = raw_url or None
            source_kind = str(form.get("source_kind") or "").strip() or None
            company = str(form.get("company") or "").strip() or None
            role = str(form.get("role") or "").strip() or None
            uploads = [*form.getlist("files"), *form.getlist("file")]
            total = 0
            try:
                if len(uploads) > MAX_FILES:
                    raise HTTPException(422, "每批最多上传 12 个文件。")
                for item in uploads:
                    if not isinstance(item, StarletteUploadFile):
                        raise HTTPException(422, "请上传有效的面经文件。")
                    data = await item.read(min(MAX_FILE_BYTES, MAX_BATCH_BYTES - total) + 1)
                    total += len(data)
                    if not data or len(data) > MAX_FILE_BYTES or total > MAX_BATCH_BYTES:
                        raise HTTPException(422, "文件不能为空，单个不超过 12 MB，总计不超过 24 MB。")
                    files_mem.append((item.filename or "notes.txt", bytearray(data)))
                    del data
            finally:
                await form.close()
        else:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=422, detail="Invalid JSON payload") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=422, detail="Payload must be a JSON object")
            pasted_text = str(body.get("pasted_text") or body.get("text") or "")
            raw_url = str(body.get("url") or "").strip()
            url = raw_url or None
            source_kind = str(body.get("source_kind") or "").strip() or None
            company = str(body.get("company") or "").strip() or None
            role = str(body.get("role") or "").strip() or None

        if not pasted_text.strip() and not url and not files_mem:
            raise HTTPException(status_code=422, detail="请提供面经文本、链接或上传文件")

        if len(pasted_text) > MAX_TEXT_CHARS or len(url or "") > 2048:
            raise HTTPException(422, "面经文本最多 6 万字，链接最多 2048 个字符。")
        inferred_kind = source_kind or ("file" if files_mem else ("url" if url else "text"))
        return await enqueue_interview_note_import_task(
            session,
            ws,
            pasted_text=pasted_text,
            url=url,
            files_mem=files_mem,
            source_kind=inferred_kind,
            company=company,
            role=role,
            is_owner=bool(principal and principal.is_owner),
        )
    finally:
        for _, buf in files_mem:
            if len(buf):
                buf[:] = b"\x00" * len(buf)
            buf.clear()
        files_mem.clear()


@router.get("/bank/curation/admitted")
async def list_curation_admitted(
    limit: int = Query(default=100, ge=1, le=200),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    rows = (
        await session.execute(
            select(CurationDecisionTrace, Question)
            .join(Question, Question.id == CurationDecisionTrace.admitted_question_id)
            .where(
                CurationDecisionTrace.workspace_id == ws.id,
                Question.workspace_id == ws.id,
                CurationDecisionTrace.admitted_question_id.is_not(None),
                CurationDecisionTrace.explicit_reward >= 0,
            )
            .order_by(CurationDecisionTrace.created_at.desc(), CurationDecisionTrace.id.desc())
            .limit(limit)
        )
    ).all()
    items = [
        _serialize_admitted(trace, q)
        for trace, q in rows
        if not bool((q.generation_meta or {}).get("archived"))
    ]
    return {"items": items, "total": len(items)}


@router.get("/bank/curation/filtered")
async def list_curation_filtered(
    limit: int = Query(default=100, ge=1, le=200),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    cutoff = _utc_now() - timedelta(days=30)
    rows = (
        await session.scalars(
            select(CurationDecisionTrace)
            .where(
                CurationDecisionTrace.workspace_id == ws.id,
                or_(
                    and_(
                        CurationDecisionTrace.ai_action == CurationDecisionTrace.ACTION_SKIP,
                        CurationDecisionTrace.admitted_question_id.is_(None),
                        CurationDecisionTrace.explicit_reward == 0,
                        CurationDecisionTrace.created_at >= cutoff,
                    ),
                    and_(
                        CurationDecisionTrace.explicit_reward == -1,
                        CurationDecisionTrace.explicit_feedback_at >= cutoff,
                    ),
                ),
            )
            .order_by(
                func.coalesce(CurationDecisionTrace.explicit_feedback_at, CurationDecisionTrace.created_at).desc(),
                CurationDecisionTrace.id.desc(),
            )
            .limit(limit)
        )
    ).all()
    items = [
        {
            "trace_id": t.id,
            "task_id": t.task_id,
            "source_kind": t.source_kind,
            "title": str((t.raw_question_json or {}).get("title") or ""),
            "raw_question": t.raw_question_json or {},
            "ai_action": t.ai_action,
            "decision_source": ((t.implicit_signals_json or {}).get("review") or {}).get("decision_source", "legacy"),
            "confidence": t.confidence,
            "ai_rationale": t.rationale,
            "explicit_reward": t.explicit_reward,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t in rows
    ]
    return {"items": items, "total": len(items), "window_days": 30}


@router.post("/bank/curation/{trace_id}/feedback")
async def submit_curation_feedback(
    trace_id: int,
    body: CurationFeedbackIn,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    trace = await session.scalar(
        select(CurationDecisionTrace).where(
            CurationDecisionTrace.id == trace_id,
            CurationDecisionTrace.workspace_id == ws.id,
        ).with_for_update()
    )
    if trace is None:
        raise HTTPException(status_code=404, detail="Curation trace not found")

    now = _utc_now()
    signals = dict(trace.implicit_signals_json or {})

    q = None
    if trace.admitted_question_id is not None:
        q = await session.scalar(select(Question).where(
            Question.id == trace.admitted_question_id, Question.workspace_id == ws.id
        ).with_for_update(of=Question))
        if q is None:
            raise HTTPException(409, "原题不可用，请刷新后再试。")

    if body.action == "dismiss":
        if q is None:
            raise HTTPException(409, "题目尚未收录，请先刷新列表。")
        trace.explicit_reward = -1
        trace.explicit_feedback_at = now
        if body.reason:
            signals["dismiss_reason"] = body.reason.strip()
        trace.implicit_signals_json = signals
        q.generation_meta = {
            **(q.generation_meta or {}),
            "archived": True,
            "archived_at": now.isoformat(),
            "dismissed_by_user": True,
            "assessment_use": "PRACTICE_ONLY",
            "origin": "curation_dismissed",
        }
        await session.commit()
        return {
            "trace_id": trace.id,
            "action": "dismiss",
            "explicit_reward": -1,
            "admitted_question_id": trace.admitted_question_id,
            "archived": True,
        }

    trace.explicit_reward = 1
    trace.explicit_feedback_at = now
    if body.reason:
        signals["salvage_reason"] = body.reason.strip()
    trace.implicit_signals_json = signals
    if q is None:
        q = await admit_question_from_trace(session, ws, trace)
    elif (q.generation_meta or {}).get("origin") == "curation_dismissed":
        meta = dict(q.generation_meta)
        meta.update(archived=False, origin="library_import", assessment_use="PRACTICE_ONLY")
        meta.pop("archived_at", None)
        meta.pop("dismissed_by_user", None)
        q.generation_meta = meta

    await session.commit()
    return {
        "trace_id": trace.id,
        "action": "salvage",
        "explicit_reward": 1,
        "admitted_question_id": q.id,
        "question": _serialize_admitted(trace, q),
    }
