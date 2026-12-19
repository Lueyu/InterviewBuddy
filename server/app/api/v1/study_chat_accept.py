"""Three-phase short-transaction study chat acceptance (IB-15 / IB-38).

Phase 1 (`accept_turn_short_tx`):
  Short DB transaction that validates ownership/permissions, checks/enforces idempotency
  by `(workspace_id, session_id, request_id)`, enforces generation capacity, persists the
  accepted `(user, reply)` ticket with `accept_version=1`, and COMMITS to release all
  PostgreSQL workspace/session row locks BEFORE any slow material fetch or external LLM call.

Phase 2 (`prepare_turn_materials`):
  Runs slow material retrieval (`library_sources`, skill/topic enrichment) and optional
  mock semantic signal LLM extraction strictly OUTSIDE any DB row locks.

Phase 3 (`finalize_turn_materials_tx`):
  Short guarded writeback transaction that locks the reply row and checks
  `(attempt, accept_version, status == "generating", not cancelled, lease not expired)`
  so late or stale writes can never overwrite newer attempts, completed replies, or
  interrupted/cancelled turns.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
from app.api.v1.study_chat_accept_prep import (
    PreparedTurnMaterials,
    _build_reply_coach_and_update_context,
    fail_turn_on_prep_error_tx,
    finalize_turn_materials_tx,
    prepare_turn_materials,
)
from app.domains.learning.exposure import record_reference_exposure
from app.domains.study import mock_interview
from app.domains.study.chat import expire_generations, lease_deadline, teaching_action
from app.domains.study.chat.capacity import admit_generation
from app.domains.study.context_snapshot import excerpt, is_library_inventory, visible_question
from app.domains.study.interview_workflow import normalize_workflow
from app.models.project import Project
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import request_language


@dataclass(frozen=True)
class AcceptedTurnPlan:
    ws_id: int
    ws_is_eval: bool
    session_id: int
    user_id: int
    reply_id: int
    attempt: int
    accept_version: int
    request_id: str
    content: str
    action: str
    agent_role: str | None
    agent_question_id: int | None
    purpose: str | None
    submitted_at: float
    corr_id: str | None
    trace_hdr: str | None
    accept_language: str | None
    language: str
    is_owner_caller: bool
    is_inventory_candidate: bool
    admission: dict[str, Any] | None
    base_sources: tuple[dict[str, Any], ...]
    session_skill_ids: tuple[int, ...]
    session_topic_empty: bool
    active_wf: dict[str, Any] | None
    workflow_binding: dict[str, Any] | None
    prior_cs: dict[str, Any] | None
    prior_texts: tuple[str, ...]
    stage_question: str


def is_writeback_fenced(
    reply: StudyMessage | None,
    *,
    expected_attempt: int,
    expected_version: int,
    checked_at: datetime,
) -> bool:
    """Return True if reply was cancelled, superseded by a newer attempt/version, completed, or expired."""
    if reply is None:
        return True
    coach = reply.coach if isinstance(reply.coach, dict) else {}
    if reply.attempt != expected_attempt:
        return True
    if reply.status != "generating":
        return True
    if bool(coach.get("cancelled")):
        return True
    if int(coach.get("accept_version") or 0) != expected_version:
        return True
    if reply.expires_at is not None and reply.expires_at <= checked_at:
        return True
    return False


async def accept_turn_short_tx(
    session: AsyncSession,
    ws: Any,
    session_id: int,
    body: Any,
    *,
    submitted_at: float,
    accept_language: str | None,
    principal: AuthenticatedPrincipal | None,
    scrub_res: Any,
    owned_fn: Callable[..., Awaitable[StudySession]],
    workspace_lock_fn: Callable[..., Awaitable[None]],
    guard_voice_fn: Callable[[StudySession], None],
    check_project_fn: Callable[..., Awaitable[None]],
    check_exam_fn: Callable[..., Awaitable[None]],
    mark_help_fn: Callable[..., Awaitable[dict[str, Any] | None]],
    ticket_fn: Callable[[int, StudyMessage], dict[str, Any]],
) -> tuple[dict[str, Any] | None, AcceptedTurnPlan | None]:
    """Phase 1: validate, deduplicate, admit capacity, insert ticket, and COMMIT to release row locks."""
    await workspace_lock_fn(session, ws)
    row = await owned_fn(session, ws.id, session_id, lock=True)
    guard_voice_fn(row)
    await expire_generations(session, row.id)

    messages = select(StudyMessage).where(StudyMessage.session_id == row.id)
    existing = (
        await session.scalars(messages.where(StudyMessage.request_id == body.request_id).order_by(StudyMessage.id))
    ).all()
    if existing:
        if len(existing) != 2 or body.request_id.startswith("voice:"):
            raise HTTPException(409, "请使用新的消息编号。")
        user, reply = existing
        signature = (user.coach or {}).get("request")
        same = (
            signature == body.replay_signature()
            if signature
            else ((user.content, user.action, user.project_id) == (body.content, body.action, body.project_id))
        )
        if not same:
            raise HTTPException(409, localized_message("errors.this_request_id_was_used_for_another_message"))
        await session.commit()
        return ticket_fn(user.id, reply), None

    if row.status != "active":
        raise HTTPException(409, localized_message("errors.resume_the_study_session_before_continuing"))
    if await session.scalar(messages.where(StudyMessage.status == "generating").limit(1)):
        raise HTTPException(409, localized_message("errors.a_reply_is_still_being_generated_wait_for_it"))

    try:
        active_wf = normalize_workflow(row.context.get("interview_workflow"))
        all_messages = (
            await session.scalars(messages.order_by(StudyMessage.id).execution_options(populate_existing=True))
        ).all()
        workflow_binding = mock_interview.validate_turn(active_wf, body, all_messages)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    from app.ai.harness.workflow import resolve_session_mode_on_send

    inferred_action = teaching_action(body.action, body.content)
    prior_cs: dict[str, Any] | None = None
    prior_texts: tuple[str, ...] = ()
    stage_question = ""
    if workflow_binding and body.purpose == "mock_answer" and active_wf:
        prior_cs = mock_interview.live_conditional_state(active_wf, all_messages)
        prior_texts = tuple(mock_interview.stage_prior_substantive_answers(active_wf, all_messages))
        step_idx = int(active_wf["current"])
        stage_question = next(
            (
                m.content
                for m in reversed(all_messages)
                if m.id > active_wf.get("boundary_message_id", 0)
                and m.role == "assistant"
                and ((m.coach or {}).get("workflow") or {}).get("purpose") == "mock_question"
                and ((m.coach or {}).get("workflow") or {}).get("step") == step_idx
            ),
            "",
        )

    listing = (
        workflow_binding is None
        and body.agent_role is not None
        and body.action == "explain"
        and body.agent_question_id is None
    )
    is_inventory_candidate = bool(listing and is_library_inventory(body.content))
    ws_is_eval = bool(getattr(ws, "is_eval", False))
    admission = (
        await admit_generation(session, ws.id, is_eval=ws_is_eval)
        if not is_inventory_candidate
        else None
    )

    project_id = body.project_id if body.project_id is not None else row.context.get("project_id")
    if not project_id and inferred_action in ("project", "improve"):
        available = (
            await session.execute(
                select(Project.id, Project.name).where(
                    Project.workspace_id == ws.id, Project.archived_at.is_(None)
                )
            )
        ).all()
        named = [p.id for p in available if p.name.casefold() in body.content.casefold()]
        project_id = named[0] if len(named) == 1 else available[0].id if len(available) == 1 else None
        if project_id:
            row.context = {**row.context, "project_id": project_id}
    await check_project_fn(session, ws.id, project_id)
    if body.exam_id is not None:
        await check_exam_fn(session, ws.id, body.exam_id)
    bound_exam_id = body.exam_id if body.exam_id is not None else row.context.get("active_exam_id")
    if body.exam_id is not None or body.exam_order_no is not None:
        bound_order_no = body.exam_order_no
        row.context = {
            **row.context,
            "active_exam_id": bound_exam_id,
            "active_question_order": bound_order_no,
        }
    else:
        bound_order_no = row.context.get("active_question_order")
    exam_review_binding = (
        {
            "exam_id": bound_exam_id,
            "order_no": bound_order_no,
            "review_mode": body.review_mode or "direct",
            "rubric_criterion": body.rubric_criterion,
        }
        if bound_exam_id is not None
        else None
    )

    parent = await session.scalar(
        messages.where(
            StudyMessage.status == "completed",
            StudyMessage.project_id.is_not_distinct_from(project_id),
        )
        .order_by(StudyMessage.id.desc())
        .limit(1)
    )
    for identifier in (body.parent_message_id, body.revision_of):
        if identifier:
            parent = await session.scalar(messages.where(StudyMessage.id == identifier))
            if parent is None or parent.project_id != project_id or parent.status != "completed":
                raise HTTPException(
                    404, localized_message("errors.this_message_does_not_belong_to_the_current_conversation")
                )
    if body.revision_of:
        original_user = await session.scalar(
            messages.where(StudyMessage.request_id == parent.request_id, StudyMessage.role == "user")
        )
        if not original_user:
            raise HTTPException(409, localized_message("errors.the_original_question_for_this_version_is_missing"))
        anchor = (original_user.coach or {}).get("parent_message_id")
        if body.parent_message_id and body.parent_message_id not in (anchor, original_user.id):
            raise HTTPException(
                409, localized_message("errors.the_selected_parent_message_does_not_match_this_revision")
            )
        if "parent_message_id" not in (original_user.coach or {}):
            anchor = await session.scalar(
                select(StudyMessage.id)
                .where(
                    StudyMessage.session_id == row.id,
                    StudyMessage.id < original_user.id,
                    StudyMessage.project_id.is_not_distinct_from(project_id),
                    StudyMessage.status == "completed",
                )
                .order_by(StudyMessage.id.desc())
                .limit(1)
            )
    else:
        anchor = parent.id if parent else None

    mode = body.mode or row.context.get("mode", "auto")
    guide_source = None if workflow_binding else await mark_help_fn(session, ws, row, body.content)
    base_sources: list[dict[str, Any]] = [*(row.context.get("sources") or ())]
    if body.agent_question_id is not None:
        question = await visible_question(session, ws.id, body.agent_question_id)
        if question is None:
            raise HTTPException(404, localized_message("errors.question_not_found_362"))
        await record_reference_exposure(session, ws, question, source="study_chat_explanation")
        base_sources.append(
            excerpt(
                "question",
                question.id,
                "题库原题与评分依据",
                {
                    "题目": question.title,
                    "选项": question.options,
                    "参考答案": question.answer_html,
                    "评分标准": question.rubric,
                },
                "question_material",
            )
        )
    if guide_source:
        base_sources.append(guide_source)

    session_topic_empty = not bool(row.context.get("topic"))
    session_skill_ids = tuple(int(s) for s in (row.context.get("skill_ids") or ()) if s is not None)
    if session_topic_empty:
        row.context = {**row.context, "topic": body.content, "skill_ids": list(session_skill_ids)}
        if row.title in {localized_message("session.new", "zh-CN"), localized_message("session.new", "en")}:
            row.title = body.content[:80]

    has_running_mock = bool(active_wf and active_wf.get("status") == "running")
    row.active_mode = resolve_session_mode_on_send(
        getattr(row, "active_mode", "free"),
        explicit_action=body.action,
        agent_role=body.agent_role,
        project_id=project_id,
        has_running_mock_workflow=has_running_mock,
        content=body.content,
        inferred_teaching_action=inferred_action,
    )
    row.updated_at = datetime.now(timezone.utc)

    user = StudyMessage(
        session_id=row.id,
        role="user",
        action=body.action,
        content=body.content,
        project_id=project_id,
        request_id=body.request_id,
        status="completed",
        coach={
            "mode": mode,
            "agent_role": body.agent_role,
            "revision_of": body.revision_of,
            "parent_message_id": anchor,
            "request": body.replay_signature(),
        },
    )
    if workflow_binding:
        user.coach = {**user.coach, "workflow": workflow_binding}
    session.add(user)
    await session.flush()

    language = request_language()
    corr_id = current_correlation_id()
    trace_hdr = current_trace_id()
    accept_version = 1
    coach = await _build_reply_coach_and_update_context(
        session,
        ws,
        row,
        user.id,
        body,
        mode=mode,
        language=language,
        corr_id=corr_id,
        trace_hdr=trace_hdr,
        accept_version=accept_version,
        principal=principal,
        scrub_res=scrub_res,
        admission=admission,
        workflow_binding=workflow_binding,
        exam_review_binding=exam_review_binding,
    )

    reply = StudyMessage(
        session_id=row.id,
        role="assistant",
        action=body.action,
        content="",
        sources=base_sources,
        project_id=project_id,
        request_id=body.request_id,
        status="generating",
        expires_at=lease_deadline(await session.scalar(select(func.clock_timestamp()))),
        coach=coach,
    )
    session.add(reply)
    await session.flush()

    plan = AcceptedTurnPlan(
        ws_id=int(ws.id),
        ws_is_eval=ws_is_eval,
        session_id=int(row.id),
        user_id=int(user.id),
        reply_id=int(reply.id),
        attempt=int(reply.attempt),
        accept_version=accept_version,
        request_id=body.request_id,
        content=body.content,
        action=body.action,
        agent_role=body.agent_role,
        agent_question_id=body.agent_question_id,
        purpose=body.purpose,
        submitted_at=submitted_at,
        corr_id=corr_id or None,
        trace_hdr=trace_hdr or None,
        accept_language=accept_language,
        language=language,
        is_owner_caller=principal.is_owner if isinstance(principal, AuthenticatedPrincipal) else True,
        is_inventory_candidate=is_inventory_candidate,
        admission=admission,
        base_sources=tuple(base_sources),
        session_skill_ids=session_skill_ids,
        session_topic_empty=session_topic_empty,
        active_wf=dict(active_wf) if active_wf else None,
        workflow_binding=dict(workflow_binding) if workflow_binding else None,
        prior_cs=dict(prior_cs) if prior_cs else None,
        prior_texts=prior_texts,
        stage_question=stage_question,
    )
    # Commit Phase 1 immediately so ALL workspace & session row locks are released
    # BEFORE slow external LLM calls or library material retrieval begin.
    await session.commit()
    return None, plan


__all__ = [
    "AcceptedTurnPlan",
    "PreparedTurnMaterials",
    "accept_turn_short_tx",
    "fail_turn_on_prep_error_tx",
    "finalize_turn_materials_tx",
    "is_writeback_fenced",
    "prepare_turn_materials",
]
