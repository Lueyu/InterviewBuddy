"""Message send, interrupt, retry, SSE stream, and feedback routes for study chat."""
import time
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select

from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
from app.api.deps import get_workspace_principal
from app.api.v1.study_chat_helpers import (
    _guard_voice_session,
    _is_developer_principal,
    _parent_attr,
    check_exam,
    check_project,
    library_retrieval_trace,
    mark_help,
    owned,
    owned_reply,
    ticket,
    workspace_lock,
)
from app.api.v1.study_chat_schemas import Db, MessageFeedbackInput, NewMessage, Owner, RetryMessage
from app.domains.study import message_feedback, mock_interview
from app.domains.study.chat import (
    expire_generations,
    generate_reply,
    interrupt_content,
    lease_deadline,
    message_stream,
    notify_stream,
)
from app.domains.study.chat.capacity import admit_generation, generation_event
from app.domains.study.context_snapshot import library_sources
from app.domains.study.interview_workflow import normalize_workflow
from app.models.study_chat import StudyMessage
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message

router = APIRouter()


@router.post("/{session_id}/messages", status_code=202)
async def send(
    session_id: int,
    body: NewMessage,
    tasks: BackgroundTasks,
    session: Db,
    ws: Owner,
    accept_language: Annotated[str | None, Header()] = None,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    from app.api.v1.study_chat_accept import accept_turn_short_tx, complete_inventory_turn_tx
    from app.platform.security.chat_secret_guard import scrub_chat_secrets

    if body.authorized_folder is not None:
        from app.ai.packs import require_pack_capability
        from app.api.v1.project_autopilot import require_source_analysis

        require_pack_capability(ws, "repo_scan")
        require_source_analysis()
    scrub_res = scrub_chat_secrets(body.content)
    if scrub_res.redacted:
        body = body.model_copy(update={"content": scrub_res.scrubbed_text})
    submitted_at = time.monotonic()

    ticket_fn = _parent_attr("ticket", ticket)
    gen_reply_fn = _parent_attr("generate_reply", generate_reply)

    # Single short transaction: validate, dedupe, admit capacity, persist `(user, reply)`,
    # schedule background generation (with lease heartbeat + TurnFuse), and return 202 immediately.
    accepted_ticket, inv_plan = await accept_turn_short_tx(
        session,
        ws,
        session_id,
        body,
        tasks,
        submitted_at=submitted_at,
        accept_language=accept_language,
        principal=principal,
        scrub_res=scrub_res,
        owned_fn=_parent_attr("owned", owned),
        workspace_lock_fn=_parent_attr("workspace_lock", workspace_lock),
        guard_voice_fn=_parent_attr("_guard_voice_session", _guard_voice_session),
        check_project_fn=_parent_attr("check_project", check_project),
        check_exam_fn=_parent_attr("check_exam", check_exam),
        mark_help_fn=_parent_attr("mark_help", mark_help),
        generate_reply_fn=gen_reply_fn,
        ticket_fn=ticket_fn,
    )
    if accepted_ticket is not None:
        return accepted_ticket
    assert inv_plan is not None
    return await complete_inventory_turn_tx(
        session,
        inv_plan,
        tasks,
        library_sources_fn=_parent_attr("library_sources", library_sources),
        library_retrieval_trace_fn=_parent_attr("library_retrieval_trace", library_retrieval_trace),
        generate_reply_fn=gen_reply_fn,
        ticket_fn=ticket_fn,
    )


@router.post("/{session_id}/messages/{message_id}/interrupt")
async def interrupt(
    session_id: int,
    message_id: int,
    session: Db,
    ws: Owner,
    expected_attempt: Annotated[int | None, Query(ge=1)] = None,
):
    owned_fn = _parent_attr("owned", owned)
    owned_reply_fn = _parent_attr("owned_reply", owned_reply)
    ticket_fn = _parent_attr("ticket", ticket)
    interrupt_fn = _parent_attr("interrupt_content", interrupt_content)
    gen_event_fn = _parent_attr("generation_event", generation_event)
    notify_fn = _parent_attr("notify_stream", notify_stream)

    row = await owned_fn(session, ws.id, session_id, lock=True)
    user_id, reply = await owned_reply_fn(session, row, message_id)
    if expected_attempt is not None and expected_attempt != reply.attempt:
        await session.commit()
        return ticket_fn(user_id, reply)
    if reply.status == "generating":
        prev_coach = dict(reply.coach or {})
        next_ver = int(prev_coach.get("accept_version") or 0) + 1
        reply.content = interrupt_fn(reply)
        reply.coach = {
            **prev_coach,
            "accept_version": next_ver,
            "cancelled": True,
            "trace": {**prev_coach.get("trace", {}), "stage": "interrupted", "error_kind": "cancelled"},
        }
        gen_event_fn(reply.coach["trace"], "cancelled", reply.attempt)
        reply.status = "interrupted"
        reply.expires_at = None
        reply.error = localized_message("study.paused", prev_coach.get("response_language", "zh-CN"))
    await session.commit()
    notify_fn(reply)
    return ticket_fn(user_id, reply)


@router.post("/{session_id}/messages/{message_id}/retry", status_code=202)
async def retry(
    session_id: int,
    message_id: int,
    tasks: BackgroundTasks,
    session: Db,
    ws: Owner,
    body: RetryMessage | None = Body(default=None),
):
    ws_lock_fn = _parent_attr("workspace_lock", workspace_lock)
    owned_fn = _parent_attr("owned", owned)
    guard_voice_fn = _parent_attr("_guard_voice_session", _guard_voice_session)
    expire_fn = _parent_attr("expire_generations", expire_generations)
    owned_reply_fn = _parent_attr("owned_reply", owned_reply)
    ticket_fn = _parent_attr("ticket", ticket)
    norm_wf = _parent_attr("normalize_workflow", normalize_workflow)
    mock_mod = _parent_attr("mock_interview", mock_interview)
    admit_fn = _parent_attr("admit_generation", admit_generation)
    mark_help_fn = _parent_attr("mark_help", mark_help)
    gen_event_fn = _parent_attr("generation_event", generation_event)
    lease_fn = _parent_attr("lease_deadline", lease_deadline)
    gen_reply_fn = _parent_attr("generate_reply", generate_reply)
    notify_fn = _parent_attr("notify_stream", notify_stream)

    submitted_at = time.monotonic()
    await ws_lock_fn(session, ws)
    row = await owned_fn(session, ws.id, session_id, lock=True)
    guard_voice_fn(row)
    await expire_fn(session, row.id)
    user_id, reply = await owned_reply_fn(session, row, message_id)
    if reply.status in ("completed", "generating"):
        await session.commit()
        return ticket_fn(user_id, reply)
    if row.status != "active":
        raise HTTPException(409, localized_message("errors.resume_the_study_session_before_continuing"))
    try:
        mock_mod.validate_retry(norm_wf(row.context.get("interview_workflow")), reply)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if await session.scalar(select(StudyMessage.id).where(
        StudyMessage.session_id == row.id, StudyMessage.id > reply.id
    ).limit(1)):
        raise HTTPException(409, localized_message("errors.the_conversation_has_moved_on_send_a_new_message"))
    admission = await admit_fn(session, ws.id, is_eval=bool(getattr(ws, "is_eval", False)))
    # A practice attempt could have started since the interrupted generation.
    question_text = await session.scalar(select(StudyMessage.content).where(StudyMessage.id == user_id))
    if not (reply.coach or {}).get("workflow"):
        await mark_help_fn(session, ws, row, question_text)
    previous_trace = dict(reply.coach.get("trace", {}))
    calls = list(previous_trace.get("calls", []))
    if calls and calls[-1].get("attempt") == reply.attempt and reply.content:
        calls[-1] = {**calls[-1], "saved_output": reply.content[:16000]}
    previous_trace.pop("latency", None)
    previous_trace.pop("terminal_write_at", None)
    retry_coach = {
        k: v
        for k, v in (reply.coach or {}).items()
        if k not in {"error_detail", "parts", "parts_meta", "process_timeline", "process_meta"}
    }
    clean_retry_mid = ((body.model_id if isinstance(body, RetryMessage) else None) or "").strip() or None
    if clean_retry_mid:
        retry_coach["model_id"] = clean_retry_mid
        row.context = {**(row.context or {}), "active_model_id": clean_retry_mid}
    else:
        active_mid = str((row.context or {}).get("active_model_id") or "").strip()
        if active_mid and not retry_coach.get("model_id"):
            retry_coach["model_id"] = active_mid
    retry_tm = body.thinking_mode if isinstance(body, RetryMessage) else None
    if retry_tm in ("auto", "enabled", "disabled"):
        retry_coach["thinking_mode"] = retry_tm
        cur_rt = dict((row.context or {}).get("llm_runtime") or {})
        cur_rt["thinking_mode"] = retry_tm
        row.context = {**(row.context or {}), "llm_runtime": cur_rt}
    next_accept_ver = int((reply.coach or {}).get("accept_version") or 0) + 1
    reply.coach = {
        **retry_coach,
        "accept_version": next_accept_ver,
        "cancelled": False,
        "trace": {**previous_trace, "calls": calls, "stage": "queued", "error_kind": None},
    }
    reply.attempt += 1
    corr_id = current_correlation_id()
    trace_hdr = current_trace_id()
    reply.coach["trace"].update(admission=admission, request_id=reply.request_id, workspace_id=ws.id)
    if corr_id:
        reply.coach["trace"]["correlation_id"] = corr_id
    if trace_hdr:
        reply.coach["trace"]["trace_id"] = trace_hdr
    gen_event_fn(reply.coach["trace"], "retry", reply.attempt)
    gen_event_fn(reply.coach["trace"], "accepted", reply.attempt)
    reply.status, reply.content, reply.error, reply.model = "generating", "", None, None
    reply.expires_at = lease_fn(await session.scalar(select(func.clock_timestamp())))
    row.updated_at = datetime.now(timezone.utc)
    tasks.add_task(
        gen_reply_fn,
        reply.id,
        reply.attempt,
        submitted_at=submitted_at,
        accepted_at=time.monotonic(),
        correlation_id=reply.coach["trace"].get("correlation_id") or None,
        trace_id=reply.coach["trace"].get("trace_id") or None,
    )
    await session.commit()
    notify_fn(reply)
    return ticket_fn(user_id, reply)


@router.get("/{session_id}/messages/{message_id}/stream")
async def stream(
    session_id: int,
    message_id: int,
    session: Db,
    ws: Owner,
    last_event_id: int | None = Query(default=None, ge=0),
    last_event_id_hdr: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    """Server-sent events of one assistant reply until it reaches a terminal state.

    Supports lossless incremental delta resume via `Last-Event-ID` header or `last_event_id` query.
    """
    row = await _parent_attr("owned", owned)(session, ws.id, session_id)
    reply = await session.scalar(select(StudyMessage.id).where(
        StudyMessage.id == message_id,
        StudyMessage.session_id == row.id,
        StudyMessage.role == "assistant",
    ))
    if reply is None:
        raise HTTPException(404, localized_message("errors.reply_not_found"))
    resume_seq: int | None = last_event_id if isinstance(last_event_id, int) else None
    if resume_seq is None and isinstance(last_event_id_hdr, str) and last_event_id_hdr.strip().isdigit():
        resume_seq = int(last_event_id_hdr.strip())
    is_dev = _parent_attr("_is_developer_principal", _is_developer_principal)(principal, ws)
    # 流式期间逐帧使用独立短会话(message_stream 内部 SessionLocal),
    # 这里提前归还请求会话, 避免一条长流(最长约 30 分钟)长期占用连接池。
    await session.close()
    stream_fn = _parent_attr("message_stream", message_stream)
    stream_kwargs: dict[str, object] = {"is_developer": is_dev}
    if resume_seq is not None:
        stream_kwargs["last_event_id"] = resume_seq
    stream_iter = stream_fn(message_id, **stream_kwargs)
    return StreamingResponse(stream_iter, media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive",
    })


@router.get("/{session_id}/messages/{message_id}/tool-calls/{tool_call_id}/output")
async def tool_call_output(
    session_id: int,
    message_id: int,
    tool_call_id: str,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    """Return redacted, audience-filtered full tool observation detail from persisted trajectory."""
    from sqlalchemy.orm import selectinload

    from app.ai.harness.loop.part_stream import build_tool_output_detail
    from app.models.trajectory import AgentTrajectory

    clean_tc_id = (tool_call_id or "").strip()
    if not clean_tc_id or len(clean_tc_id) > 160:
        raise HTTPException(404, localized_message("errors.reply_not_found"))
    row = await _parent_attr("owned", owned)(session, ws.id, session_id)
    reply_exists = await session.scalar(select(StudyMessage.id).where(
        StudyMessage.id == message_id,
        StudyMessage.session_id == row.id,
        StudyMessage.role == "assistant",
    ))
    if reply_exists is None:
        raise HTTPException(404, localized_message("errors.reply_not_found"))

    trajectories = (
        await session.scalars(
            select(AgentTrajectory)
            .options(selectinload(AgentTrajectory.steps))
            .where(
                AgentTrajectory.workspace_id == ws.id,
                AgentTrajectory.message_id == message_id,
            )
            .order_by(AgentTrajectory.id.desc())
            .limit(3)
        )
    ).all()
    eff_principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    is_dev = _is_developer_principal(eff_principal, ws)
    for traj in trajectories:
        for step in traj.steps or ():
            for obs in step.tool_observations or ():
                if isinstance(obs, dict) and str(obs.get("tool_call_id") or "") == clean_tc_id:
                    return build_tool_output_detail(obs, is_developer=is_dev)
    raise HTTPException(404, "未找到该工具调用的完整观察记录。")


@router.post("/{session_id}/messages/{message_id}/feedback")
async def submit_message_feedback(
    session_id: int,
    message_id: int,
    body: MessageFeedbackInput,
    session: Db,
    ws: Owner,
):
    """Record or update explicit user thumbs-up/down feedback for an assistant message."""
    fb_mod = _parent_attr("message_feedback", message_feedback)
    row = await _parent_attr("owned", owned)(session, ws.id, session_id)
    user_id, reply = await _parent_attr("owned_reply", owned_reply)(session, row, message_id)
    now_utc = datetime.now(timezone.utc)
    reason_tag = body.reason_tag
    note = (body.note or "").strip()[:1000] or None
    fb = await fb_mod.save_choice(
        session, ws, reply, rating=body.rating, reason_tag=reason_tag, note=note, now=now_utc,
    )
    if body.rating == "down" or any(
        v is not None for v in (body.trace_id, body.route, body.viewport, body.context_summary)
    ):
        from app.api.product_feedback import FeedbackSnapshotInput, persist_feedback_snapshot

        await persist_feedback_snapshot(
            session,
            workspace=ws,
            payload=FeedbackSnapshotInput(
                source_kind="chat_dislike" if body.rating == "down" else "chat_like",
                session_id=row.id,
                message_id=reply.id,
                route=(body.route or f"/chat/{row.id}")[:255],
                viewport=body.viewport if body.viewport and len(body.viewport) >= 3 else "unknown",
                reason_tag=reason_tag,
                note=note,
                context_summary=body.context_summary or {},
            ),
            commit=False,
        )
    await session.commit()

    try:
        from app.ai.telemetry.diagnostics import record_diagnostic
        from app.models.system_diagnostic import SystemDiagnostic

        if body.rating == "down":
            coach_data = reply.coach if isinstance(reply.coach, dict) else {}
            trace_data = coach_data.get("trace") if isinstance(coach_data.get("trace"), dict) else {}
            user_prompt = await session.scalar(select(StudyMessage.content).where(
                StudyMessage.session_id == row.id, StudyMessage.id == user_id,
            ))
            await record_diagnostic(
                category=SystemDiagnostic.CATEGORY_STUDY_CHAT,
                outcome=SystemDiagnostic.OUTCOME_FAILED,
                severity="warning",
                correlation_id=trace_data.get("correlation_id"),
                workspace_id=ws.id,
                source_task_id=f"study_msg:{reply.id}",
                error_code=f"USER_FEEDBACK_{(reason_tag or 'DOWN').upper()}"[:64],
                model=reply.model,
                summary={
                    "session_id": row.id,
                    "message_id": reply.id,
                    "rating": body.rating,
                    "reason_tag": reason_tag,
                    "note": note,
                    "action": reply.action,
                    "mode": coach_data.get("mode"),
                },
                repro_payload={
                    "input": {
                        "question": str(user_prompt or "")[:600],
                        "action": reply.action,
                    },
                    "raw_output": {"assistant_reply": str(reply.content or "")[:4000]},
                    "context": {
                        "sources_count": len(reply.sources or []),
                        "hybrid_router": trace_data.get("hybrid_router"),
                        "agent_react": trace_data.get("agent_react"),
                    },
                },
            )
    except Exception:
        from app.platform.runtime.failure_signals import FailureCode, record_failure

        record_failure(FailureCode.DIAGNOSTIC_WRITE)

    return {
        "message_id": reply.id,
        "rating": fb.rating,
        "reason_tag": fb.reason_tag,
        "note": fb.note,
        "updated_at": fb.updated_at.isoformat() if fb.updated_at else now_utc.isoformat(),
    }


@router.delete("/{session_id}/messages/{message_id}/feedback")
async def delete_message_feedback(
    session_id: int,
    message_id: int,
    session: Db,
    ws: Owner,
):
    """Revoke explicit feedback on a message and supersede any linked down-feedback diagnostic."""
    fb_mod = _parent_attr("message_feedback", message_feedback)
    row = await _parent_attr("owned", owned)(session, ws.id, session_id)
    _, reply = await _parent_attr("owned_reply", owned_reply)(session, row, message_id)
    deleted = await fb_mod.revoke_choice(session, ws.id, reply.id, datetime.now(timezone.utc))
    await session.commit()
    return {"deleted": deleted, "message_id": reply.id}
