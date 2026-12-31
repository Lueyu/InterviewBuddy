"""Workspace-owned tutoring sessions. A committed turn survives a lost browser connection."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select

from app.ai.memory.long_term import build_memory_context
from app.ai.packs import resolve_pack_id_for_workspace
from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
from app.api.deps import get_workspace, get_workspace_principal
from app.api.v1.study_chat_helpers import (
    _INTERNAL_SOURCE_DEBUG_KEYS,
    _guard_voice_session,
    _is_developer_principal,
    _sanitize_sources_for_audience,
    check_exam,
    check_project,
    library_retrieval_trace,
    mark_help,
    message_item,
    owned,
    owned_reply,
    session_item,
    ticket,
    workspace_lock,
)
from app.api.v1.study_chat_import_worker import (
    _GRILL_INTENT_RE,
    _detect_import_grill_intent,
    _process_chat_import_and_reply,
)
from app.api.v1.study_chat_imports import (
    commit_chat_import_staging,
    get_chat_import_staging,
    import_chat_materials,
    patch_chat_import_staging,
)
from app.api.v1.study_chat_imports import router as _imports_router
from app.api.v1.study_chat_messages import (
    delete_message_feedback,
    interrupt,
    retry,
    send,
    stream,
    submit_message_feedback,
    tool_call_output,
)
from app.api.v1.study_chat_messages import router as _messages_router
from app.api.v1.study_chat_schemas import (
    AuthorizedFolderFileIn,
    AuthorizedFolderIn,
    Db,
    EditSession,
    FeedbackReasonTag,
    ImportStagingCommitReq,
    ImportStagingPatchReq,
    Input,
    InterviewQuestionRequest,
    MessageFeedbackInput,
    Mode,
    NewMessage,
    Owner,
    PositiveId,
    RetryMessage,
    ReviewMode,
    StartSession,
    StudyCodeRefIn,
    StudyContextIn,
    StudyTocItemIn,
)
from app.api.v1.study_chat_sessions import (
    archive,
    authorize_session_folder,
    clear_session_messages,
    create_interview_question,
    detail,
    edit,
    edit_interview_workflow,
    get_interview_question,
    interview_question_topic,
    revoke_session_folder,
)
from app.api.v1.study_chat_sessions import router as _sessions_router
from app.api.v1.study_chat_side_threads import router as _side_threads_router
from app.db import SessionLocal, get_session
from app.domains.learning.exposure import record_reference_exposure
from app.domains.study import message_feedback, mock_interview
from app.domains.study.answer_guides import example_for
from app.domains.study.answer_guides import for_question as teaching_guide_for
from app.domains.study.chat import (
    expire_generations,
    generate_reply,
    interrupt_content,
    lease_deadline,
    message_stream,
    notify_stream,
)
from app.domains.study.chat.capacity import admit_generation, generation_event, interrupted_coach
from app.domains.study.context_snapshot import (
    entry_context,
    excerpt,
    library_sources,
    project_sources,
    visible_question,
)
from app.domains.study.conversation_questions import InterviewQuestionResult, generate_question, saved_result
from app.domains.study.interview_workflow import AgentRole, WorkflowChange, change_workflow, normalize_workflow
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import negotiated_language, request_language
from app.platform.runtime.product_boundary import require_new_pack

__all__ = [
    "AgentRole",
    "AuthenticatedPrincipal",
    "AuthorizedFolderFileIn",
    "AuthorizedFolderIn",
    "Db",
    "EditSession",
    "FeedbackReasonTag",
    "ImportStagingCommitReq",
    "ImportStagingPatchReq",
    "Input",
    "InterviewQuestionRequest",
    "InterviewQuestionResult",
    "MessageFeedbackInput",
    "Mode",
    "NewMessage",
    "Owner",
    "PositiveId",
    "RetryMessage",
    "ReviewMode",
    "SessionLocal",
    "StartSession",
    "StudyCodeRefIn",
    "StudyContextIn",
    "StudyMessage",
    "StudySession",
    "StudyTocItemIn",
    "WorkflowChange",
    "_GRILL_INTENT_RE",
    "_INTERNAL_SOURCE_DEBUG_KEYS",
    "_detect_import_grill_intent",
    "_guard_voice_session",
    "_is_developer_principal",
    "_process_chat_import_and_reply",
    "_sanitize_sources_for_audience",
    "admit_generation",
    "archive",
    "authorize_session_folder",
    "build_memory_context",
    "change_workflow",
    "check_exam",
    "check_project",
    "clear_session_messages",
    "commit_chat_import_staging",
    "create",
    "create_interview_question",
    "current_correlation_id",
    "current_trace_id",
    "delete_message_feedback",
    "detail",
    "edit",
    "edit_interview_workflow",
    "entry_context",
    "example_for",
    "excerpt",
    "expire_generations",
    "generate_question",
    "generate_reply",
    "generation_event",
    "get_chat_import_staging",
    "get_interview_question",
    "get_session",
    "get_workspace",
    "get_workspace_principal",
    "history",
    "import_chat_materials",
    "interrupt",
    "interrupt_content",
    "interrupted_coach",
    "interview_question_topic",
    "lease_deadline",
    "library_retrieval_trace",
    "library_sources",
    "localized_message",
    "mark_help",
    "message_feedback",
    "message_item",
    "message_stream",
    "mock_interview",
    "negotiated_language",
    "normalize_workflow",
    "notify_stream",
    "owned",
    "owned_reply",
    "patch_chat_import_staging",
    "project_sources",
    "record_reference_exposure",
    "request_language",
    "require_new_pack",
    "resolve_pack_id_for_workspace",
    "retry",
    "revoke_session_folder",
    "router",
    "saved_result",
    "send",
    "session_item",
    "stream",
    "submit_message_feedback",
    "teaching_guide_for",
    "ticket",
    "tool_call_output",
    "visible_question",
    "workspace_lock",
]

router = APIRouter(prefix="/study/sessions", tags=["学习聊天"])


@router.post("", status_code=201)
async def create(
    body: StartSession,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    require_new_pack(resolve_pack_id_for_workspace(ws))
    if body.source_type != "free" and body.source_id is None:
        raise HTTPException(422, localized_message("errors.select_a_source_for_this_study_session"))
    await workspace_lock(session, ws)
    context = await entry_context(session, ws, body)
    await check_project(session, ws.id, body.project_id)
    if body.active_exam_id is not None:
        await check_exam(session, ws.id, body.active_exam_id)
    context.update(mode=body.mode, project_id=body.project_id)
    if body.active_exam_id is not None:
        context["active_exam_id"] = body.active_exam_id
        context["active_question_order"] = body.active_question_order
    if body.import_id is not None:
        from app.models.question import ImportItem, ImportSession

        imp_row = await session.scalar(
            select(ImportSession).where(ImportSession.id == body.import_id, ImportSession.workspace_id == ws.id)
        )
        if imp_row is not None:
            imp_items = (
                await session.scalars(
                    select(ImportItem)
                    .where(ImportItem.session_id == imp_row.id)
                    .order_by(ImportItem.id.asc())
                )
            ).all()
            if imp_items:
                imp_meta = imp_row.meta if isinstance(imp_row.meta, dict) else {}
                context["interview_import"] = {
                    "import_id": imp_row.id,
                    "short_code": imp_row.short_code,
                    "source_label": imp_row.filename or f"面经 #{imp_row.id}",
                    "parse_mode": str(imp_meta.get("parse_mode") or "text"),
                    "active_index": 0,
                    "show_commit_card": False,
                    "committed_at": None,
                    "interview_notes": list(imp_meta.get("interview_notes") or []),
                    "items": [
                        {
                            "item_id": it.id,
                            "order_no": idx + 1,
                            "title": it.title,
                            "suggested_skill_key": it.suggested_skill_key,
                            "is_duplicate_of": None,
                            "teach_status": "pending",
                            "selected_to_save": True,
                            "db_status": it.status,
                        }
                        for idx, it in enumerate(imp_items)
                    ],
                }
                if not context.get("topic"):
                    context["topic"] = f"面经刷题：{imp_row.filename or imp_row.id}"
    row = StudySession(
        workspace_id=ws.id,
        title=body.title or context["topic"][:80] or localized_message("session.new"),
        context=context,
    )
    session.add(row)
    await session.commit()
    return {**session_item(row, is_developer=_is_developer_principal(principal, ws)), "messages": []}


@router.get("")
async def history(
    session: Db,
    ws: Owner,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    q: str = "",
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    query = select(StudySession).where(
        StudySession.workspace_id == ws.id,
        StudySession.hidden_at.is_(None),
        StudySession.parent_session_id.is_(None),
    )
    if q.strip():
        query = query.where(StudySession.title.icontains(q.strip()[:160], autoescape=True))
    rows = (
        await session.scalars(
            query.order_by(StudySession.updated_at.desc(), StudySession.id.desc()).offset(offset).limit(limit)
        )
    ).all()
    is_dev = _is_developer_principal(principal, ws)
    active_by_sid: dict[int, str | None] = {}
    if rows:
        sids = [r.id for r in rows]
        gen_rows = (
            await session.execute(
                select(StudyMessage.session_id, StudyMessage.coach)
                .where(
                    StudyMessage.session_id.in_(sids),
                    StudyMessage.role == "assistant",
                    StudyMessage.status == "generating",
                    StudyMessage.expires_at > func.now(),
                )
            )
        ).all()
        for sid, coach_blob in gen_rows:
            stage = ((coach_blob or {}).get("trace") or {}).get("stage") if isinstance(coach_blob, dict) else None
            active_by_sid[int(sid)] = str(stage) if isinstance(stage, str) and stage else "generating"
    return {
        "items": [
            {
                **{key: value for key, value in session_item(row, is_developer=is_dev).items() if key != "context"},
                "is_generating": row.id in active_by_sid,
                "generating_stage": active_by_sid.get(row.id),
            }
            for row in rows
        ]
    }


router.include_router(_sessions_router)
router.include_router(_side_threads_router)
router.include_router(_messages_router)
router.include_router(_imports_router)
