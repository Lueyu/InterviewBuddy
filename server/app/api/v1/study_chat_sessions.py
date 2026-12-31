"""Session detail, editing, workflow, interview-question, archive, and folder authorization routes."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, func, select, update

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace_principal
from app.api.v1.study_chat_helpers import (
    _guard_voice_session,
    _is_developer_principal,
    _parent_attr,
    check_exam,
    check_project,
    message_item,
    owned,
    session_item,
)
from app.api.v1.study_chat_schemas import AuthorizedFolderIn, Db, EditSession, InterviewQuestionRequest, Owner
from app.domains.study import mock_interview
from app.domains.study.chat import expire_generations, interrupt_content, notify_stream
from app.domains.study.chat.capacity import generation_event
from app.domains.study.context_snapshot import visible_question
from app.domains.study.conversation_questions import InterviewQuestionResult, generate_question, saved_result
from app.domains.study.interview_workflow import WorkflowChange, change_workflow, normalize_workflow
from app.models import Exam
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message

router = APIRouter()


@router.get("/question/{question_id}")
async def interview_question_topic(question_id: int, session: Db, ws: Owner):
    question = await _parent_attr("visible_question", visible_question)(session, ws.id, question_id)
    if question is None:
        raise HTTPException(404, localized_message("errors.question_not_found_362"))
    return {"id": question.id, "title": question.title}


@router.get("/{session_id}")
async def detail(
    session_id: int,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    owned_fn = _parent_attr("owned", owned)
    expire_fn = _parent_attr("expire_generations", expire_generations)
    norm_wf = _parent_attr("normalize_workflow", normalize_workflow)
    mock_mod = _parent_attr("mock_interview", mock_interview)
    is_dev_fn = _parent_attr("_is_developer_principal", _is_developer_principal)
    sess_item_fn = _parent_attr("session_item", session_item)
    msg_item_fn = _parent_attr("message_item", message_item)

    principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    row = await owned_fn(session, ws.id, session_id, lock=False)
    has_expired = await session.scalar(
        select(StudyMessage.id)
        .where(
            StudyMessage.session_id == row.id,
            StudyMessage.status == "generating",
            StudyMessage.expires_at <= func.now(),
        )
        .limit(1)
    )
    if has_expired is not None:
        expired = await expire_fn(session, session_id)
        if expired.rowcount:
            await session.commit()
    messages = (await session.scalars(select(StudyMessage).where(StudyMessage.session_id == row.id)
                            .order_by(StudyMessage.id).execution_options(populate_existing=True))).all()
    run = norm_wf(row.context.get("interview_workflow"))
    if run and run["id"] == "mock" and not run.get("run_id"):
        row = await owned_fn(session, ws.id, session_id, lock=True)
        run = norm_wf(row.context.get("interview_workflow"))
        if run and run["id"] == "mock" and not run.get("run_id"):
            run = mock_mod.initialize(run, messages[-1].id if messages else 0)
            row.context = {**row.context, "interview_workflow": run}
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
    reports = await session.scalars(
        select(Exam.id)
        .where(
            Exam.workspace_id == ws.id,
            Exam.status == Exam.STATUS_COMPLETED,
            Exam.interview_config["origin_session_id"].as_integer() == row.id,
        )
        .order_by(Exam.id.desc())
        .limit(3)
    )
    from app.ai.harness.tools import serialize_invocation
    from app.models.tool_invocation import ToolInvocation

    inv_rows = (
        await session.scalars(
            select(ToolInvocation)
            .where(ToolInvocation.workspace_id == ws.id, ToolInvocation.session_id == row.id)
            .order_by(ToolInvocation.id.asc())
        )
    ).all()
    live_by_inv_id: dict[int, dict] = {}
    for inv in inv_rows:
        card = serialize_invocation(inv)
        card["type"] = "tool_proposal"
        live_by_inv_id[inv.id] = card
    from app.ai.harness.workflow import sanitize_conditional_state_for_audience
    from app.api.v1.study_chat_helpers import extract_study_quote

    cond_wf = (
        mock_mod.live_conditional_state(run, messages)
        if run and run.get("status") == "running"
        else None
    )
    from app.models.rsi import MessageFeedback

    fb_rows = (
        await session.scalars(
            select(MessageFeedback)
            .where(MessageFeedback.workspace_id == ws.id, MessageFeedback.session_id == row.id)
        )
    ).all()
    feedback_by_msg_id = {
        int(fb.message_id): {
            "rating": fb.rating,
            "reason_tag": fb.reason_tag,
            "note": fb.note,
            "updated_at": fb.updated_at.isoformat() if fb.updated_at else None,
        }
        for fb in fb_rows
    }
    from app.domains.config_control.audit import hydrate_undo_state
    from app.domains.study.import_staging import hydrate_import_staging

    is_dev = is_dev_fn(principal, ws)
    safe_cond_wf = sanitize_conditional_state_for_audience(cond_wf, is_developer=is_dev)
    hydrated_import = await hydrate_import_staging(session, ws.id, row)
    fallback_quotes_by_req: dict[str, dict] = {}
    fallback_ctx_atts_by_req: dict[str, list[dict]] = {}
    for m in messages:
        if m.role == "assistant":
            mcoach = m.coach or {}
            legacy_quote = extract_study_quote(mcoach.get("study_context"))
            if legacy_quote is not None:
                fallback_quotes_by_req[m.request_id] = legacy_quote
            if isinstance(mcoach.get("context_attachments"), list) and mcoach["context_attachments"]:
                fallback_ctx_atts_by_req[m.request_id] = mcoach["context_attachments"]
    serialized_messages: list[dict] = []
    for m in messages:
        item = msg_item_fn(m, live_by_inv_id, feedback_by_msg_id, is_developer=is_dev)
        if m.role == "user" and not item.get("study_quote"):
            legacy_quote = fallback_quotes_by_req.get(m.request_id)
            if legacy_quote is not None:
                item["study_quote"] = legacy_quote
        if m.role == "user" and not item.get("context_attachments"):
            legacy_atts = fallback_ctx_atts_by_req.get(m.request_id)
            if legacy_atts:
                item["context_attachments"] = legacy_atts
        serialized_messages.append(item)
    side_thread_count = 0
    if getattr(row, "parent_session_id", None) is None:
        side_thread_count = int(
            (
                await session.scalar(
                    select(func.count(StudySession.id)).where(
                        StudySession.workspace_id == ws.id,
                        StudySession.parent_session_id == row.id,
                        StudySession.hidden_at.is_(None),
                    )
                )
            )
            or 0
        )
    payload = {
        **sess_item_fn(row, is_developer=is_dev),
        "side_thread_count": side_thread_count,
        "conditional_workflow": safe_cond_wf,
        "messages": serialized_messages,
        "exam_reports": list(reports),
    }
    await hydrate_undo_state(session, ws.id, row.id, payload["messages"])
    if hydrated_import is not None:
        payload["context"] = {**(payload.get("context") or {}), "interview_import": hydrated_import}
    return payload


@router.patch("/{session_id}")
async def edit(
    session_id: int,
    body: EditSession,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    owned_fn = _parent_attr("owned", owned)
    check_project_fn = _parent_attr("check_project", check_project)
    check_exam_fn = _parent_attr("check_exam", check_exam)
    guard_voice_fn = _parent_attr("_guard_voice_session", _guard_voice_session)
    norm_wf = _parent_attr("normalize_workflow", normalize_workflow)
    is_dev_fn = _parent_attr("_is_developer_principal", _is_developer_principal)
    sess_item_fn = _parent_attr("session_item", session_item)

    principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    row = await owned_fn(session, ws.id, session_id, lock=True)
    if "project_id" in body.model_fields_set:
        await check_project_fn(session, ws.id, body.project_id)
        row.context = {**row.context, "project_id": body.project_id}
    if "active_exam_id" in body.model_fields_set:
        await check_exam_fn(session, ws.id, body.active_exam_id)
        next_ctx = {**row.context, "active_exam_id": body.active_exam_id}
        if body.active_exam_id is None:
            next_ctx["active_question_order"] = None
        row.context = next_ctx
    if "active_question_order" in body.model_fields_set:
        row.context = {**row.context, "active_question_order": body.active_question_order}
    if body.mode:
        row.context = {**row.context, "mode": body.mode}
    if body.active_mode == "voice_mock":
        raise HTTPException(409, "请从口述练习入口开始。")
    if body.active_mode is not None or body.status is not None:
        guard_voice_fn(row)
    if body.active_mode is not None:
        wf = norm_wf((row.context or {}).get("interview_workflow"))
        if body.active_mode == "mock" and not (wf and wf.get("status") == "running"):
            raise HTTPException(409, "请先通过模拟面试工作流启动或恢复面试。")
        row.active_mode = body.active_mode
        if body.active_mode == "free":
            if wf and wf.get("status") == "running":
                row.context = {
                    **row.context,
                    "interview_workflow": {
                        **wf,
                        "status": "paused",
                        "revision": int(wf.get("revision", 0)) + 1,
                    },
                }
    if body.title is not None:
        row.title = body.title
    if body.status is not None:
        row.status = body.status
    if body.coach_feedback is not None:
        from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
        from app.ai.harness.policy import PolicyEngine, PolicyTarget
        from app.domains.config_control.audit import record_config_audit

        raw_tier = str(getattr(principal, "account_tier", "standard") or "standard")
        pp = PolicyPrincipal(
            is_owner=bool(getattr(principal, "is_owner", False)),
            is_demo=bool(ws.is_demo or ws.slug == "demo"),
            channel="web",
            account_id=getattr(principal, "account_id", None),
            workspace_id=ws.id,
            auth_method=str(getattr(principal, "auth_method", "pat") or "pat"),
            account_tier="developer" if raw_tier == "developer" else "standard",
        )
        decision = PolicyEngine().decide(
            pp,
            RuntimeCapabilities(),
            None,
            PolicyTarget(name="session.coach_feedback", risk="T1", undo_supported=True, target_kind="setting"),
        )
        if decision.kind != "allow":
            raise HTTPException(status_code=403, detail=decision.message)
        prev_fb = str((row.context or {}).get("coach_feedback") or "on")
        row.context = {**row.context, "coach_feedback": body.coach_feedback}
        await record_config_audit(
            session,
            workspace_id=ws.id,
            session_id=row.id,
            domain="study",
            action="session.coach_feedback",
            summary=f"切换会话实时教练点评开关 ({prev_fb} -> {body.coach_feedback})",
            risk_tier="T1",
            target_ref=f"study_session:{row.id}",
            before={"coach_feedback": prev_fb},
            after={"coach_feedback": body.coach_feedback},
            undo_supported=True,
            actor_account_id=getattr(principal, "account_id", None),
        )
    row.updated_at = datetime.now(timezone.utc)
    await session.commit()
    return sess_item_fn(row, is_developer=is_dev_fn(principal, ws))


@router.patch("/{session_id}/interview-workflow")
async def edit_interview_workflow(
    session_id: int,
    body: WorkflowChange,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    owned_fn = _parent_attr("owned", owned)
    guard_voice_fn = _parent_attr("_guard_voice_session", _guard_voice_session)
    expire_fn = _parent_attr("expire_generations", expire_generations)
    norm_wf = _parent_attr("normalize_workflow", normalize_workflow)
    change_wf = _parent_attr("change_workflow", change_workflow)
    mock_mod = _parent_attr("mock_interview", mock_interview)
    is_dev_fn = _parent_attr("_is_developer_principal", _is_developer_principal)

    principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    row = await owned_fn(session, ws.id, session_id, lock=True)
    guard_voice_fn(row)
    await expire_fn(session, row.id)
    if row.status != "active":
        raise HTTPException(409, localized_message("errors.resume_the_study_session_before_continuing"))
    try:
        current = norm_wf(row.context.get("interview_workflow"))
        messages = (await session.scalars(select(StudyMessage).where(StudyMessage.session_id == row.id)
                    .order_by(StudyMessage.id).execution_options(populate_existing=True))).all()
        is_mock = current and current["id"] == "mock"
        if is_mock:
            current = mock_mod.initialize(current, messages[-1].id if messages else 0)
        if (is_mock or body.workflow == "mock") and body.operation not in ("pause", "resume"):
            if any(m.status == "generating" for m in messages):
                mock_mod.reject("请等待当前回复结束，或先停止生成。", "Wait for the current reply or stop generation first.")
        ready = False
        can_conv = False
        accepted = None
        if is_mock and body.operation in ("advance", "converge"):
            accepted = mock_mod.validate_advance(current, messages)
            ready = True
            can_conv = mock_mod.live_conditional_state(current, messages).get("transition") == "CONVERGE_TO_REPORT"
        run = change_wf(current, body, answer_ready=ready, can_converge=can_conv)
        if accepted and accepted["answer_message_id"] is not None:
            stage_entries = mock_mod.stage_accepted_pairs(current, messages)
            run["accepted_answers"] = [*current.get("accepted_answers", []), *stage_entries]
        if run["id"] == "mock" and (
            body.operation in ("start", "skip", "advance", "converge")
            or (body.operation == "change" and (body.step is None or body.step == run["current"]))
        ):
            from app.ai.harness.workflow import default_mock_conditional_state

            run = {
                **run,
                "step_revision": run["revision"],
                "boundary_message_id": messages[-1].id if messages else 0,
            }
            if run["status"] != "completed":
                run["conditional_state"] = default_mock_conditional_state(run)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    row.context = {**row.context, "interview_workflow": run}
    row.active_mode = "mock" if run.get("status") == "running" else "free"
    row.updated_at = datetime.now(timezone.utc)
    await session.commit()
    from app.ai.harness.workflow import sanitize_conditional_state_for_audience

    is_dev = is_dev_fn(principal, ws)
    if isinstance(run.get("conditional_state"), dict):
        return {
            **run,
            "conditional_state": sanitize_conditional_state_for_audience(
                run["conditional_state"],
                is_developer=is_dev,
            ),
        }
    return run


@router.get("/{session_id}/interview-question")
async def get_interview_question(session_id: int, session: Db, ws: Owner) -> InterviewQuestionResult | None:
    await _parent_attr("owned", owned)(session, ws.id, session_id)
    return await _parent_attr("saved_result", saved_result)(session, ws.id, session_id)


@router.post("/{session_id}/interview-question")
async def create_interview_question(
    session_id: int, session: Db, ws: Owner, body: InterviewQuestionRequest | None = None,
) -> InterviewQuestionResult:
    row = await _parent_attr("owned", owned)(session, ws.id, session_id)
    return await _parent_attr("generate_question", generate_question)(
        session, ws.id, session_id, session_mode=row.context.get("mode", "auto"),
    )


_TRANSIENT_CHAT_CONTEXT_KEYS = (
    "archived_summary",
    "archived_message_count",
    "messages_archived_at",
    "grill_state",
    "retake_attempts",
    "study_mastery",
    "interview_workflow",
    "interview_import",
    "case_workflow",
    "project_subagent_state",
)


@router.delete("/{session_id}/messages")
async def clear_session_messages(session_id: int, session: Db, ws: Owner):
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式，无法清空对话。")
    owned_fn = _parent_attr("owned", owned)
    guard_voice_fn = _parent_attr("_guard_voice_session", _guard_voice_session)
    expire_fn = _parent_attr("expire_generations", expire_generations)

    row = await owned_fn(session, ws.id, session_id, lock=True)
    guard_voice_fn(row)
    await expire_fn(session, row.id)

    has_generating = await session.scalar(
        select(StudyMessage.id)
        .where(StudyMessage.session_id == row.id, StudyMessage.status == "generating")
        .limit(1)
    )
    if has_generating is not None:
        raise HTTPException(409, "请先停止当前正在生成的回复，再清空对话。")

    res = await session.execute(delete(StudyMessage).where(StudyMessage.session_id == row.id))
    next_ctx = dict(row.context or {})
    for key in _TRANSIENT_CHAT_CONTEXT_KEYS:
        next_ctx.pop(key, None)
    row.context = next_ctx
    if row.active_mode in ("mock", "interview", "project"):
        row.active_mode = "free"
    row.updated_at = datetime.now(timezone.utc)
    await session.commit()
    return {"session_id": row.id, "deleted_messages": int(res.rowcount or 0)}


@router.delete("/{session_id}")
async def archive(session_id: int, session: Db, ws: Owner):
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式，无法删除对话。")

    from app.domains.study.authorized_folder import delete_authorized_folder
    from app.models.study_notes import StudyNote
    from app.models.tool_invocation import ToolInvocation

    now = datetime.now(timezone.utc)
    interrupt_fn = _parent_attr("interrupt_content", interrupt_content)
    gen_event_fn = _parent_attr("generation_event", generation_event)
    notify_fn = _parent_attr("notify_stream", notify_stream)

    row = await _parent_attr("owned", owned)(session, ws.id, session_id, lock=True)
    row.hidden_at = now
    row.status = "ended"

    from app.models.study_chat import StudySession as _StudySession

    child_ids = list(
        (
            await session.scalars(
                select(_StudySession.id).where(
                    _StudySession.workspace_id == ws.id,
                    _StudySession.parent_session_id == row.id,
                    _StudySession.hidden_at.is_(None),
                )
            )
        ).all()
    )
    if child_ids:
        await session.execute(
            update(_StudySession)
            .where(_StudySession.id.in_(child_ids))
            .values(hidden_at=now, status="ended")
        )
    target_session_ids = [row.id, *child_ids]

    generating_rows = (
        await session.scalars(
            select(StudyMessage)
            .where(
                StudyMessage.session_id.in_(target_session_ids),
                StudyMessage.status == "generating",
            )
            .order_by(StudyMessage.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    for reply in generating_rows:
        prev_coach = dict(reply.coach or {})
        next_ver = int(prev_coach.get("accept_version") or 0) + 1
        reply.content = interrupt_fn(reply)
        prev_trace = prev_coach.get("trace")
        trace_dict = dict(prev_trace) if isinstance(prev_trace, dict) else {}
        reply.coach = {
            **prev_coach,
            "accept_version": next_ver,
            "cancelled": True,
            "trace": {**trace_dict, "stage": "interrupted", "error_kind": "cancelled"},
        }
        gen_event_fn(reply.coach["trace"], "cancelled", reply.attempt)
        reply.status = "interrupted"
        reply.expires_at = None
        reply.error = "会话已移除"

    await session.execute(
        update(ToolInvocation)
        .where(
            ToolInvocation.workspace_id == ws.id,
            ToolInvocation.session_id == row.id,
            ToolInvocation.status == ToolInvocation.STATUS_PENDING,
        )
        .values(
            status=ToolInvocation.STATUS_REJECTED,
            reject_reason="会话已移除",
            rejected_at=now,
            revision=ToolInvocation.revision + 1,
        )
    )
    await session.execute(
        update(StudyNote)
        .where(StudyNote.workspace_id == ws.id, StudyNote.last_study_session_id == row.id)
        .values(last_study_session_id=None)
    )
    await session.commit()
    delete_authorized_folder(ws.id, row.id)
    for reply in generating_rows:
        notify_fn(reply)
    return {"id": row.id}


@router.post("/{session_id}/authorized-folder")
async def authorize_session_folder(session_id: int, body: AuthorizedFolderIn, session: Db, ws: Owner):
    from app.api.v1.project_autopilot import require_source_analysis

    require_pack_capability(ws, "repo_scan")
    require_source_analysis()
    row = await _parent_attr("owned", owned)(session, ws.id, session_id, lock=True)
    meta = body.mount(ws.id, row.id)
    row.context = {**(row.context or {}), "authorized_folder": meta}
    await session.commit()
    return {"session_id": row.id, "authorized_folder": meta}


@router.delete("/{session_id}/authorized-folder")
async def revoke_session_folder(session_id: int, session: Db, ws: Owner):
    from app.domains.study.authorized_folder import delete_authorized_folder

    require_pack_capability(ws, "repo_scan")
    row = await _parent_attr("owned", owned)(session, ws.id, session_id, lock=True)
    delete_authorized_folder(ws.id, row.id)
    next_ctx = dict(row.context or {})
    next_ctx.pop("authorized_folder", None)
    row.context = next_ctx
    await session.commit()
    return {"session_id": row.id, "revoked": True}
