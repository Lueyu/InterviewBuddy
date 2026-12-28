from __future__ import annotations

import inspect
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.ai.eval.curriculum_validator import render_explorable_html_document
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.api.deps import get_workspace, require_auth
from app.db import get_session
from app.domains.devices.service import authenticate_device_token, is_device_token
from app.domains.study import note_store as notebook
from app.domains.study import notes as service
from app.domains.study.curriculum import (
    CurriculumImportBatchIn,
    CurriculumLessonIn,
    MasteryAbortArgs,
    MasteryPeekArgs,
    MasteryStartArgs,
    PersonalNotesPatchIn,
    abort_mastery_gate,
    apply_srs_review,
    build_curriculum_progress,
    build_explorable_response_headers,
    import_curriculum_items,
    list_curriculum_lessons,
    mark_mastery_peeked,
    normalize_explorable_theme,
    recompute_note_mastery_status,
    serialize_study_card,
    start_mastery_gate,
    update_personal_notes,
    verify_explorable_frame_ticket,
)
from app.domains.study.note_store import EditIn
from app.models import Workspace
from app.models.study_notes import StudyCard, StudyCardEvent, StudyNote, StudyNoteJob
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import request_language, using_language
from app.platform.security.outbound import OutboundPolicyError

router = APIRouter(prefix="/study", tags=["study-notes"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class JobIn(Input):
    focus_message_id: int | None = Field(default=None, gt=0)
    request_id: str = Field(min_length=1, max_length=100)
    note_id: int | None = Field(default=None, gt=0)
    force_full: bool = False


class SynthesizeNoteIn(Input):
    focus_message_id: int | None = Field(default=None, gt=0)
    note_id: int | None = Field(default=None, gt=0)


class CardGenIn(Input):
    version_id: int = Field(gt=0)
    note_job_id: int | None = Field(default=None, gt=0)


class CardEditIn(Input):
    question: str | None = Field(default=None, min_length=1, max_length=3000)
    answer: str | None = Field(default=None, min_length=1, max_length=5000)
    knowledge_point: str | None = Field(default=None, min_length=1, max_length=180)
    status: Literal["ACTIVE", "SKIPPED"] | None = None


class ReviewIn(Input):
    rating: Literal["again", "hard", "good"]
    request_id: str = Field(min_length=1, max_length=100)


def expired(job):
    return job.status == "RUNNING" and job.lease_until and job.lease_until < service.utcnow()


def job_view(job):
    stale = expired(job)
    status = "FAILED" if stale else job.status
    error = service.interrupted_note_error(job) if stale else job.error
    if status == "FAILED" and not error:
        error = localized_message("note.failed", service.note_output_language(job.snapshot))
    return {"id": job.id, "session_id": job.session_id, "status": status,
            "stage": service.job_stage(job.id) if status == "RUNNING" else None,
            "base_version_id": job.base_version_id, "version_id": job.version_id, "note_id": job.note_id,
            "request_id": job.request_id, "conflict": job.conflict, "created_at": job.created_at,
            "message_ids": [m["id"] for m in job.snapshot],
            "error": error}


@router.post("/sessions/{session_id}/note-jobs", status_code=202)
async def enqueue_note(session_id: int, body: JobIn, ws=Depends(get_workspace), db=Depends(get_session)):
    return job_view(
        await service.enqueue(
            db,
            ws.id,
            session_id,
            body.request_id,
            body.note_id,
            body.focus_message_id,
            force_full=body.force_full,
        )
    )


@router.post("/sessions/{session_id}/synthesize-note")
async def synthesize_note_from_chat(
    session_id: int,
    body: SynthesizeNoteIn = Body(default_factory=SynthesizeNoteIn),
    ws: Workspace = Depends(get_workspace),
    db=Depends(get_session),
):
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式，无法提炼学习笔记。")
    try:
        return await service.synthesize_session_note_draft(
            db,
            ws.id,
            session_id,
            focus_message_id=body.focus_message_id,
            note_id=body.note_id,
            language=request_language(),
        )
    except BudgetPolicyError as exc:
        raise HTTPException(402, str(exc)) from exc
    except OutboundPolicyError as exc:
        raise HTTPException(403, str(exc)) from exc
    except service.GenerationError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/sessions/{session_id}/note-jobs")
async def session_jobs(session_id: int, ws=Depends(get_workspace), db=Depends(get_session)):
    await service.own_session(db, ws.id, session_id)
    jobs = (await db.scalars(select(StudyNoteJob).where(StudyNoteJob.workspace_id == ws.id,
              StudyNoteJob.session_id == session_id).order_by(StudyNoteJob.id.desc()))).all()
    summary = await notebook.get_session_note_summary(db, ws.id, session_id)
    return {"items": [job_view(job) for job in jobs], "session_summary": summary}


async def own_job(db, workspace_id, job_id, *, lock=False):
    query = select(StudyNoteJob).where(StudyNoteJob.workspace_id == workspace_id, StudyNoteJob.id == job_id)
    job = await db.scalar(query.with_for_update() if lock else query)
    if not job:
        raise HTTPException(404, localized_message("errors.note_generation_job_not_found"))
    return job


@router.get("/note-jobs/{job_id}")
async def get_job(job_id: int, ws=Depends(get_workspace), db=Depends(get_session)):
    return job_view(await own_job(db, ws.id, job_id))


@router.post("/note-jobs/{job_id}/retry", status_code=202)
async def retry_job(job_id: int, ws=Depends(get_workspace), db=Depends(get_session)):
    job = await own_job(db, ws.id, job_id, lock=True)
    if job.status == "FAILED" or expired(job):
        job.generation += 1
        job.status, job.error, job.lease_until = "QUEUED", None, None
        await service.dispatch(db, job)
    return job_view(job)


async def _resolve_curriculum_import_workspace(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    db=Depends(get_session),
) -> Workspace:
    bearer = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
    if is_device_token(bearer):
        device = await authenticate_device_token(db, bearer, required_scope="cards:write")
        ws = await db.get(Workspace, device.workspace_id)
        if ws is None:
            raise HTTPException(404, "未找到设备关联的工作区。")
        if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
            raise HTTPException(403, "演示工作区为只读模式，不允许导入课程精讲。")
        return ws
    ws_override = request.app.dependency_overrides.get(get_workspace)
    if ws_override is not None:
        return await ws_override() if inspect.iscoroutinefunction(ws_override) else ws_override()
    principal = await require_auth(request=request, authorization=authorization, x_api_token=x_api_token)
    return await get_workspace(request=request, session=db, _auth=principal, x_workspace=x_workspace)


@router.post("/curriculum/import")
async def import_curriculum(
    payload: dict[str, Any] = Body(...),
    ws: Workspace = Depends(_resolve_curriculum_import_workspace),
    db=Depends(get_session),
):
    try:
        if "items" in payload:
            batch = CurriculumImportBatchIn.model_validate(payload)
            items = batch.items
        else:
            items = [CurriculumLessonIn.model_validate(payload)]
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    return await import_curriculum_items(db, ws, items)


@router.get("/curriculum")
async def get_curriculum(ws: Workspace = Depends(get_workspace), db=Depends(get_session)):
    return await list_curriculum_lessons(db, ws.id)


@router.get("/curriculum/progress")
async def get_curriculum_progress(ws: Workspace = Depends(get_workspace), db=Depends(get_session)):
    return await build_curriculum_progress(db, ws.id)


@router.post("/sessions/{session_id}/mastery-gate/start")
async def start_session_mastery_gate(
    session_id: int,
    body: MasteryStartArgs,
    ws: Workspace = Depends(get_workspace),
    db=Depends(get_session),
):
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式，无法启动 3 问通关。")
    try:
        result = await start_mastery_gate(
            db, ws.id, session_id, note_id=body.note_id, card_id=body.card_id
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    await db.commit()
    return result


@router.post("/sessions/{session_id}/mastery-gate/peek")
async def peek_session_mastery_gate(
    session_id: int,
    body: MasteryPeekArgs = Body(default_factory=MasteryPeekArgs),
    ws: Workspace = Depends(get_workspace),
    db=Depends(get_session),
):
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式。")
    try:
        result = await mark_mastery_peeked(db, ws.id, session_id, card_id=body.card_id)
    except ValueError as exc:
        code = 404 if "不存在" in str(exc) else 409
        raise HTTPException(code, str(exc)) from exc
    await db.commit()
    return result


@router.post("/sessions/{session_id}/mastery-gate/abort")
async def abort_session_mastery_gate(
    session_id: int,
    body: MasteryAbortArgs = Body(default_factory=MasteryAbortArgs),
    ws: Workspace = Depends(get_workspace),
    db=Depends(get_session),
):
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式。")
    try:
        result = await abort_mastery_gate(db, ws.id, session_id, reason=body.reason)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    await db.commit()
    return result


@router.get("/notes")
async def list_notes(
    q: str = "",
    ws=Depends(get_workspace),
    db=Depends(get_session),
    kind: Literal["session_note", "curriculum"] | None = None,
):
    return await notebook.list_notes(db, ws.id, q, kind=kind)


@router.get("/notes/{note_id}")
async def get_note(note_id: int, ws=Depends(get_workspace), db=Depends(get_session)):
    return await notebook.get_note(db, ws.id, note_id)


@router.get("/notes/{note_id}/explorable", response_class=HTMLResponse)
async def get_note_explorable_html(
    note_id: int,
    request: Request,
    v: int | None = Query(default=None, gt=0),
    ticket: str | None = Query(default=None, max_length=256),
    theme: str | None = Query(default=None, max_length=16),
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    db=Depends(get_session),
):
    """Serve a sandboxed HTML explorable lesson with standalone strict CSP and bridge script."""
    target_version_id: int | None = v
    if ticket is not None:
        verified = verify_explorable_frame_ticket(ticket, expected_note_id=note_id)
        if verified is None:
            raise HTTPException(403, "讲义预览票据无效或已过期，请刷新页面重试。")
        workspace_id, ticket_ver_id = verified
        if v is not None and v != ticket_ver_id:
            raise HTTPException(403, "讲义版本与票据不匹配。")
        target_version_id = ticket_ver_id
    else:
        ws_override = request.app.dependency_overrides.get(get_workspace)
        if ws_override is not None:
            ws = await ws_override() if inspect.iscoroutinefunction(ws_override) else ws_override()
        else:
            principal = await require_auth(request=request, authorization=authorization, x_api_token=x_api_token)
            ws = await get_workspace(request=request, session=db, _auth=principal, x_workspace=x_workspace)
        workspace_id = int(ws.id)

    note = await notebook.own_note(db, workspace_id, note_id)
    ver_id = target_version_id or note.current_version_id
    if not ver_id:
        raise HTTPException(404, localized_message("errors.this_note_has_no_generated_version_yet"))
    version = await notebook.own_version(db, note.id, ver_id)
    if (getattr(version, "content_format", "markdown") or "markdown") != "html_explorable":
        raise HTTPException(400, "该讲义不是原生可交互 HTML 格式。")
    rendered = render_explorable_html_document(
        version.body or "",
        initial_theme=normalize_explorable_theme(theme),
        hide_builtin_theme_toggle=True,
    )
    return HTMLResponse(
        content=rendered,
        media_type="text/html; charset=utf-8",
        headers=build_explorable_response_headers(
            request_host=request.headers.get("host"),
            client_host=request.client.host if request.client else None,
        ),
    )


@router.get("/notes/{note_id}/versions/{version_id}")
async def get_version(note_id: int, version_id: int, ws=Depends(get_workspace), db=Depends(get_session)):
    return await notebook.get_version(db, ws.id, note_id, version_id)


@router.patch("/notes/{note_id}")
async def edit_note(note_id: int, body: EditIn, ws=Depends(get_workspace), db=Depends(get_session)):
    return await notebook.edit_note(db, ws.id, note_id, body)


@router.patch("/notes/{note_id}/personal-notes")
async def patch_personal_notes(
    note_id: int,
    body: PersonalNotesPatchIn,
    ws: Workspace = Depends(get_workspace),
    db=Depends(get_session),
):
    return await update_personal_notes(db, ws, note_id, body)


def card_view(card):
    return serialize_study_card(card, now=service.utcnow())


async def own_card(db, workspace_id, card_id, *, lock=False):
    stmt = select(StudyCard).where(StudyCard.workspace_id == workspace_id, StudyCard.id == card_id,
                                  StudyCard.status != "DELETED")
    card = await db.scalar(stmt.with_for_update() if lock else stmt)
    if not card:
        raise HTTPException(404, localized_message("errors.review_card_not_found"))
    return card


async def lock_answer_exposure(db, workspace_id):
    # Practice submissions take the same lock before freezing answer exposure.
    await db.scalar(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())


@router.post("/notes/{note_id}/cards")
async def create_cards(note_id: int, body: CardGenIn, ws=Depends(get_workspace), db=Depends(get_session)):
    await notebook.own_note(db, ws.id, note_id)
    # Only generation on this immutable version waits on the bounded provider call.
    # If the request is interrupted, its transaction releases the lock for a retry.
    version = await notebook.own_version(db, note_id, body.version_id, lock=True)
    language = request_language()
    if body.note_job_id is not None:
        job = await own_job(db, ws.id, body.note_job_id)
        if job.note_id != note_id or job.version_id != version.id or job.status != "SUCCEEDED":
            raise HTTPException(404, localized_message("errors.note_generation_job_not_found"))
        language = service.note_output_language(job.snapshot)
    if not version.cards_generated:
        try:
            with using_language(language):
                generated = await service.generate_cards(version.semantic_body, billing_scope=BillingScope(ws.id, f"note_version:{version.id}:cards"))
        except service.GenerationError as exc:
            raise HTTPException(502, str(exc)) from exc
        for item in generated:
            db.add(StudyCard(workspace_id=ws.id, note_id=note_id, version_id=version.id, **item.model_dump()))
        version.cards_generated = True
        await db.commit()
    return {"items": [card_view(card) for card in await service.cards_for_version(db, version.id)]}


@router.get("/cards")
async def list_cards(status: Literal["CANDIDATE", "ACTIVE", "DUE", "SKIPPED"] | None = None,
                     ws=Depends(get_workspace), db=Depends(get_session),
                     note_id: int | None = None):
    stmt = select(StudyCard).where(StudyCard.workspace_id == ws.id, StudyCard.status != "DELETED")
    if note_id is not None:
        stmt = stmt.where(StudyCard.note_id == note_id)
    if status == "DUE":
        stmt = stmt.where(StudyCard.status == "ACTIVE", StudyCard.next_review_at <= service.utcnow())
    elif status:
        stmt = stmt.where(StudyCard.status == status)
    cards = (await db.scalars(stmt.order_by(StudyCard.next_review_at.asc().nulls_first(), StudyCard.id))).all()
    return {"items": [card_view(card) for card in cards]}


@router.post("/cards/{card_id}/reveal")
async def reveal(card_id: int, ws=Depends(get_workspace), db=Depends(get_session)):
    await lock_answer_exposure(db, ws.id)
    card = await own_card(db, ws.id, card_id, lock=True)
    db.add(StudyCardEvent(card_id=card.id, kind="REVEAL"))
    await db.commit()
    return {**card_view(card), "answer": card.answer}


@router.patch("/cards/{card_id}")
async def edit_card(card_id: int, body: CardEditIn, ws=Depends(get_workspace), db=Depends(get_session)):
    if body.answer is not None:
        await lock_answer_exposure(db, ws.id)
    card = await own_card(db, ws.id, card_id, lock=True)
    changes = body.model_dump(exclude_none=True)
    if changes.get("answer"):
        db.add(StudyCardEvent(card_id=card.id, kind="EDIT_ANSWER"))
    if changes.get("status") == "ACTIVE" and card.status != "ACTIVE":
        card.next_review_at = service.utcnow()
    if changes.get("status") == "SKIPPED":
        card.next_review_at = None
    for key, value in changes.items():
        setattr(card, key, value)
    await db.commit()
    return card_view(card)


@router.delete("/cards/{card_id}")
async def delete_card(card_id: int, ws=Depends(get_workspace), db=Depends(get_session)):
    card = await own_card(db, ws.id, card_id, lock=True)
    card.status, card.next_review_at = "DELETED", None
    await db.commit()
    return {"id": card_id, "deleted": True}


@router.post("/cards/{card_id}/review")
async def review_card(card_id: int, body: ReviewIn, ws=Depends(get_workspace), db=Depends(get_session)):
    # Acquire parent StudyNote FOR UPDATE before StudyCard FOR UPDATE (canonical lock order matching importer/mastery_gate)
    card_note_id = await db.scalar(
        select(StudyCard.note_id).where(StudyCard.id == card_id, StudyCard.workspace_id == ws.id)
    )
    if card_note_id is not None:
        await db.execute(
            select(StudyNote.id).where(StudyNote.id == card_note_id, StudyNote.workspace_id == ws.id).with_for_update()
        )
    card = await own_card(db, ws.id, card_id, lock=True)
    if card.status != "ACTIVE":
        raise HTTPException(409, localized_message("errors.add_the_card_to_review_first"))
    event = await db.scalar(select(StudyCardEvent).where(StudyCardEvent.card_id == card.id,
                                                        StudyCardEvent.request_id == body.request_id))
    if event:
        if event.rating != body.rating:
            raise HTTPException(409, localized_message("errors.this_self_assessment_request_already_contains_a_different_result"))
    else:
        now = service.utcnow()
        apply_srs_review(
            card,
            body.rating,
            now=now,
            clear_weak_tags=(body.rating == "good"),
        )
        db.add(StudyCardEvent(card_id=card.id, kind="SELF_REVIEW", rating=body.rating, request_id=body.request_id))
        await recompute_note_mastery_status(db, ws.id, card.note_id)
        await db.commit()
    return card_view(card)


@router.get("/skills")
async def list_builtin_skills(ws: Workspace = Depends(get_workspace)):
    """Return built-in Core + workspace Pack Interview Agent Skills catalog for the chat '/' launcher."""
    from app.ai.packs import resolve_pack_id_for_workspace
    from app.domains.study.builtin_skills import serialize_skill_catalog

    return {"items": serialize_skill_catalog(pack_id=resolve_pack_id_for_workspace(ws))}
