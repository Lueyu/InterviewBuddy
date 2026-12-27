"""Immersive in-chat interview material import and guided staging routes."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Form, Header, HTTPException, UploadFile
from sqlalchemy import func, select

from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
from app.api.v1.study_chat_helpers import _guard_voice_session, _parent_attr, owned, ticket
from app.api.v1.study_chat_import_worker import _detect_import_grill_intent, _process_chat_import_and_reply
from app.api.v1.study_chat_schemas import Db, ImportStagingCommitReq, ImportStagingPatchReq, Owner
from app.domains.study.chat import expire_generations, lease_deadline
from app.domains.study.chat.capacity import admit_generation, generation_event
from app.models.study_chat import StudyMessage
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import negotiated_language, request_language

router = APIRouter()


@router.post("/{session_id}/import-materials", status_code=202)
async def import_chat_materials(
    session_id: int,
    tasks: BackgroundTasks,
    session: Db,
    ws: Owner,
    files: list[UploadFile] = File(default=[]),
    pasted_text: str = Form(default=""),
    instruction: str = Form(default=""),
    company: str = Form(default=""),
    level: str = Form(default=""),
    request_id: str = Form(default=""),
    model_id: str = Form(default=""),
    active_skill: str = Form(default=""),
    active_skills: str = Form(default=""),
    skill_params: str = Form(default=""),
    import_mode: str = Form(default="auto"),
    accept_language: Annotated[str | None, Header()] = None,
):
    """Upload images/PDF/DOCX/MD/TXT or pasted interview text directly inside `/chat/:id`.

    Returns HTTP 202 immediately (<500ms) after persisting the user turn and generating placeholder,
    then runs parsing + LLM/rule question extraction + first AI reply asynchronously in BackgroundTasks.
    """
    from uuid import uuid4

    from app.domains.study.import_staging import MAX_CHAT_IMPORT_FILES
    from app.platform.documents.policy import IMAGE_SUFFIXES

    owned_fn = _parent_attr("owned", owned)
    guard_voice_fn = _parent_attr("_guard_voice_session", _guard_voice_session)
    expire_fn = _parent_attr("expire_generations", expire_generations)
    detect_grill_fn = _parent_attr("_detect_import_grill_intent", _detect_import_grill_intent)
    admit_fn = _parent_attr("admit_generation", admit_generation)
    gen_event_fn = _parent_attr("generation_event", generation_event)
    lease_fn = _parent_attr("lease_deadline", lease_deadline)
    worker_fn = _parent_attr("_process_chat_import_and_reply", _process_chat_import_and_reply)
    ticket_fn = _parent_attr("ticket", ticket)

    submitted_at = time.monotonic()
    if len(files) > MAX_CHAT_IMPORT_FILES:
        raise HTTPException(400, f"单次最多上传 {MAX_CHAT_IMPORT_FILES} 个附件")

    # Verify session ownership BEFORE reading any upload stream bytes into memory.
    await owned_fn(session, ws.id, session_id)

    max_file_bytes = 50 * 1024 * 1024
    max_batch_bytes = 80 * 1024 * 1024
    total_bytes = 0
    raw_items: list[tuple[str, bytes]] = []
    for f in files:
        remaining = max(0, max_batch_bytes - total_bytes)
        read_limit = min(max_file_bytes, remaining)
        data = await f.read(read_limit + 1)
        if not data:
            continue
        if len(data) > max_file_bytes:
            raise HTTPException(413, f"文件 {f.filename} 超过大小限制")
        if total_bytes + len(data) > max_batch_bytes:
            raise HTTPException(413, "单次上传附件总大小超过限制")
        total_bytes += len(data)
        raw_items.append((f.filename or "upload", data))

    def _form_str(val: object) -> str:
        return val.strip() if isinstance(val, str) else ""

    clean_paste = _form_str(pasted_text)
    clean_instruction = _form_str(instruction)
    clean_company = _form_str(company)
    clean_level = _form_str(level)
    clean_request_id = _form_str(request_id)
    clean_model_id = _form_str(model_id)
    clean_active_skill = _form_str(active_skill)
    clean_active_skills = _form_str(active_skills)
    clean_skill_params = _form_str(skill_params)
    clean_import_mode = _form_str(import_mode) or "auto"

    if not raw_items and not clean_paste:
        raise HTTPException(400, "请上传图片/文档或粘贴文本内容")

    parsed_skills: list[str] = []
    if clean_active_skill:
        parsed_skills.append(clean_active_skill)
    if clean_active_skills:
        try:
            loaded_skills = json.loads(clean_active_skills)
            if isinstance(loaded_skills, list):
                for sk in loaded_skills:
                    s = str(sk or "").strip()
                    if s and s not in parsed_skills:
                        parsed_skills.append(s)
        except Exception:
            for sk in clean_active_skills.split(","):
                s = sk.strip()
                if s and s not in parsed_skills:
                    parsed_skills.append(s)

    parsed_skill_params: dict = {}
    if clean_skill_params:
        try:
            loaded_params = json.loads(clean_skill_params)
            if isinstance(loaded_params, dict):
                parsed_skill_params = loaded_params
        except Exception:
            parsed_skill_params = {}

    row = await owned_fn(session, ws.id, session_id, lock=True)
    guard_voice_fn(row)
    await expire_fn(session, row.id)
    if row.status != "active":
        raise HTTPException(409, localized_message("errors.resume_the_study_session_before_continuing"))
    if await session.scalar(
        select(StudyMessage.id).where(StudyMessage.session_id == row.id, StudyMessage.status == "generating").limit(1)
    ):
        raise HTTPException(409, localized_message("errors.a_reply_is_still_being_generated_wait_for_it"))

    prior_user_rows = (
        await session.scalars(
            select(StudyMessage.content)
            .where(StudyMessage.session_id == row.id, StudyMessage.role == "user")
            .order_by(StudyMessage.id.asc())
            .limit(4)
        )
    ).all()
    grill_intent = detect_grill_fn(row, parsed_skills, clean_instruction, list(prior_user_rows))
    from app.domains.study.chat.multimodal_intake import should_use_interview_extract

    use_interview_extract = should_use_interview_extract(
        import_mode=clean_import_mode,
        grill_intent=grill_intent,
        active_skills=parsed_skills,
        instruction=clean_instruction,
        pasted_text=clean_paste,
    )

    req_id = clean_request_id or f"chat-import-{uuid4().hex[:16]}"
    pending_attachments = [
        {
            "name": fname,
            "kind": "image" if Path(fname).suffix.lower() in IMAGE_SUFFIXES else "document",
            "mode": "pending",
            "chars": 0,
            "error": None,
        }
        for fname, _ in raw_items
    ]
    label_names = " + ".join([a["name"] for a in pending_attachments[:2]]) + (
        f" 等 {len(pending_attachments)} 份" if len(pending_attachments) > 2 else ""
    )
    source_hint = label_names or (clean_company or "粘贴内容")
    initial_user_text = clean_instruction or (
        f"我上传了面经资料（{source_hint}），正在解析识别面试题…"
        if use_interview_extract
        else f"我上传了附件（{source_hint}），请帮我查看并分析。"
    )
    effective_model_id = clean_model_id or str((row.context or {}).get("active_model_id") or "").strip() or None
    if effective_model_id:
        row.context = {**(row.context or {}), "active_model_id": effective_model_id}
    row.updated_at = datetime.now(timezone.utc)

    parent = await session.scalar(
        select(StudyMessage)
        .where(StudyMessage.session_id == row.id, StudyMessage.status == "completed")
        .order_by(StudyMessage.id.desc())
        .limit(1)
    )
    mode = (row.context or {}).get("mode", "auto")
    action_name = "interview" if grill_intent else "explain"
    user_coach: dict = {
        "mode": mode,
        "parent_message_id": parent.id if parent else None,
        "attachments": pending_attachments,
        "import_pending": True,
    }
    if effective_model_id:
        user_coach["model_id"] = effective_model_id
    if grill_intent:
        user_coach["active_skill"] = "grill"
        user_coach["agent_role"] = "interviewer"
        if "grill" not in parsed_skills:
            parsed_skills.insert(0, "grill")
    if parsed_skills:
        user_coach["active_skills"] = parsed_skills
        user_coach.setdefault("active_skill", parsed_skills[0])
    if parsed_skill_params:
        user_coach["skill_params"] = parsed_skill_params

    user_msg = StudyMessage(
        session_id=row.id,
        role="user",
        action=action_name,
        content=initial_user_text[:8000],
        project_id=(row.context or {}).get("project_id"),
        request_id=req_id,
        status="completed",
        coach=user_coach,
    )
    session.add(user_msg)
    await session.flush()

    language = negotiated_language(accept_language) if accept_language else request_language()
    corr_id = current_correlation_id()
    trace_hdr = current_trace_id()
    admission = await admit_fn(session, ws.id, is_eval=bool(getattr(ws, "is_eval", False)))
    coach: dict = {
        "mode": mode,
        "response_language": language,
        "parent_message_id": user_msg.id,
        "trace": {
            "stage": "parsing_attachments",
            "calls": [],
            "request_id": req_id,
            "workspace_id": ws.id,
            "admission": admission,
        },
    }
    if effective_model_id:
        coach["model_id"] = effective_model_id
    if grill_intent:
        coach["active_skill"] = "grill"
        coach["agent_role"] = "interviewer"
    if parsed_skills:
        coach["active_skills"] = parsed_skills
        coach.setdefault("active_skill", parsed_skills[0])
    if parsed_skill_params:
        coach["skill_params"] = parsed_skill_params
    if corr_id:
        coach["trace"]["correlation_id"] = corr_id
    if trace_hdr:
        coach["trace"]["trace_id"] = trace_hdr
    gen_event_fn(coach["trace"], "accepted", 1)

    reply = StudyMessage(
        session_id=row.id,
        role="assistant",
        action=action_name,
        content="",
        sources=[],
        project_id=(row.context or {}).get("project_id"),
        request_id=req_id,
        status="generating",
        expires_at=lease_fn(await session.scalar(select(func.clock_timestamp()))),
        coach=coach,
    )
    session.add(reply)
    await session.flush()

    from app.config import get_settings
    from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner

    principal = getattr(ws, "_auth_principal", None)
    if isinstance(principal, AuthenticatedPrincipal):
        is_owner_ws = bool(principal.is_owner)
    else:
        is_owner_ws = await resolve_workspace_is_owner(session, ws.id, get_settings())
    tasks.add_task(
        worker_fn,
        ws_id=ws.id,
        is_owner_ws=is_owner_ws,
        session_id=row.id,
        user_msg_id=user_msg.id,
        reply_id=reply.id,
        attempt=reply.attempt,
        raw_items=raw_items,
        pasted_text=clean_paste,
        instruction=clean_instruction,
        company=clean_company or None,
        level=clean_level or None,
        model_id=effective_model_id,
        grill_intent=grill_intent,
        import_mode=clean_import_mode,
        active_skills=parsed_skills,
        submitted_at=submitted_at,
        accepted_at=time.monotonic(),
        correlation_id=corr_id or None,
        trace_id=trace_hdr or None,
    )
    await session.commit()
    return {
        **ticket_fn(user_msg.id, reply),
        "session_id": row.id,
        "import_staging": None,
        "import_pending": True,
    }


@router.get("/{session_id}/import-staging")
async def get_chat_import_staging(session_id: int, session: Db, ws: Owner):
    from app.domains.study.import_staging import hydrate_import_staging

    row = await _parent_attr("owned", owned)(session, ws.id, session_id)
    staging = await hydrate_import_staging(session, ws.id, row)
    return {"staging": staging}


@router.patch("/{session_id}/import-staging")
async def patch_chat_import_staging(
    session_id: int,
    body: ImportStagingPatchReq,
    session: Db,
    ws: Owner,
):
    from app.domains.study.import_staging import update_import_staging

    row = await _parent_attr("owned", owned)(session, ws.id, session_id, lock=True)
    staging = await update_import_staging(
        session,
        ws.id,
        row,
        active_index=body.active_index,
        mark_covered_index=body.mark_covered_index,
        toggle_item_id=body.toggle_item_id,
        selected_to_save=body.selected_to_save,
        select_all_new=body.select_all_new,
        skip_duplicates=body.skip_duplicates,
        show_commit_card=body.show_commit_card,
        edits=body.edits,
    )
    await session.commit()
    return {"staging": staging}


@router.post("/{session_id}/import-staging/commit")
async def commit_chat_import_staging(
    session_id: int,
    body: ImportStagingCommitReq,
    session: Db,
    ws: Owner,
):
    from app.domains.study.import_staging import commit_import_staging

    row = await _parent_attr("owned", owned)(session, ws.id, session_id, lock=True)
    return await commit_import_staging(
        session,
        ws,
        row,
        item_ids=body.item_ids,
        edits=body.edits,
    )
