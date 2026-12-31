"""Single-transaction fast study chat acceptance (instant 202, zero blocking RAG/LLM in HTTP POST)."""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
from app.api.v1.study_chat_accept_prep import (
    InventoryTurnPlan,
    _build_reply_coach_and_update_context,
    complete_inventory_turn_tx,
)
from app.domains.learning.exposure import record_reference_exposure
from app.domains.study import mock_interview
from app.domains.study.chat import expire_generations, lease_deadline, teaching_action
from app.domains.study.chat.capacity import admit_generation
from app.domains.study.context_snapshot import (
    current_skill_sources,
    excerpt,
    is_library_inventory,
    topic_skills,
    visible_question,
)
from app.domains.study.interview_workflow import normalize_workflow
from app.models.project import Project
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import request_language


async def accept_turn_short_tx(
    session: AsyncSession,
    ws: Any,
    session_id: int,
    body: Any,
    tasks: BackgroundTasks,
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
    generate_reply_fn: Callable[..., Awaitable[Any]],
    ticket_fn: Callable[[int, StudyMessage], dict[str, Any]],
) -> tuple[dict[str, Any] | None, InventoryTurnPlan | None]:
    """Validate, dedupe, admit capacity, persist `(user, reply)`, schedule background reply, and commit."""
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
    pending_mock_prep: dict[str, Any] | None = None
    if workflow_binding and body.purpose == "mock_answer" and active_wf:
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
        pending_mock_prep = {
            "step_idx": step_idx,
            "step_label": active_wf["steps"][step_idx],
            "completed_steps_count": len(active_wf.get("completed_steps", [])),
            "prior_cs": mock_interview.live_conditional_state(active_wf, all_messages),
            "prior_texts": list(mock_interview.stage_prior_substantive_answers(active_wf, all_messages)),
            "stage_question": stage_question,
            "is_owner_caller": principal.is_owner if isinstance(principal, AuthenticatedPrincipal) else True,
        }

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
        from app.domains.study.chat.nl_context_resolver import NEW_PROJECT_IMPORT_VERB_RE

        looks_like_new_import = bool(NEW_PROJECT_IMPORT_VERB_RE.search(body.content or ""))
        project_id = (
            named[0]
            if len(named) == 1
            else (available[0].id if len(available) == 1 and not looks_like_new_import else None)
        )
        if project_id:
            row.context = {**row.context, "project_id": project_id}
    await check_project_fn(session, ws.id, project_id)
    from app.domains.study.exam_attachments import (
        build_turn_exam_review_binding,
        extract_all_exam_ids_from_attachments,
        merge_context_attachments,
    )

    next_pinned_ctx, preview_merged_ctx = merge_context_attachments(
        row.context.get("pinned_contexts"), body.context_attachments
    )
    exam_ids_to_check: set[int] = set()
    if body.exam_id is not None:
        exam_ids_to_check.add(int(body.exam_id))
    if body.viewport_exam_id is not None:
        exam_ids_to_check.add(int(body.viewport_exam_id))
    exam_ids_to_check.update(
        extract_all_exam_ids_from_attachments(
            [*next_pinned_ctx, *preview_merged_ctx, *(body.context_attachments or [])]
        )
    )
    for eid in sorted(exam_ids_to_check):
        await check_exam_fn(session, ws.id, eid)

    exam_review_binding = build_turn_exam_review_binding(
        preview_merged_ctx,
        explicit_exam_id=body.exam_id,
        explicit_order_no=body.exam_order_no,
        review_mode=body.review_mode,
        rubric_criterion=body.rubric_criterion,
    )
    if exam_review_binding is not None:
        row.context = {**row.context, "last_referenced_exam_id": int(exam_review_binding["exam_id"])}
    elif body.viewport_exam_id is not None:
        row.context = {**row.context, "last_referenced_exam_id": int(body.viewport_exam_id)}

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
    session_skill_ids = [int(s) for s in (row.context.get("skill_ids") or ()) if s is not None]
    if session_topic_empty and not session_skill_ids:
        session_skill_ids = await topic_skills(session, body.content)
    if session_topic_empty:
        row.context = {**row.context, "topic": body.content, "skill_ids": list(session_skill_ids)}
        if row.title in {localized_message("session.new", "zh-CN"), localized_message("session.new", "en")}:
            row.title = body.content[:80]
    skill_sources = await current_skill_sources(session, ws.id, session_skill_ids)
    all_initial_sources = [*base_sources, *skill_sources]

    has_running_mock = bool(active_wf and active_wf.get("status") == "running")
    is_side_thread = getattr(row, "parent_session_id", None) is not None
    row.active_mode = (
        "free"
        if is_side_thread
        else resolve_session_mode_on_send(
            getattr(row, "active_mode", "free"),
            explicit_action=body.action,
            agent_role=body.agent_role,
            has_running_mock_workflow=has_running_mock,
            content=body.content,
            inferred_teaching_action=inferred_action,
        )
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
        pending_mock_prep=pending_mock_prep,
    )

    from app.api.v1.study_chat_helpers import extract_study_quote

    study_quote = extract_study_quote(coach.get("study_context"))
    if study_quote is not None:
        user.coach = {**(user.coach or {}), "study_quote": study_quote}
    user_ctx_atts = (
        list(coach["context_attachments"])
        if isinstance(coach.get("context_attachments"), list)
        else []
    )
    if exam_review_binding is not None and not any(
        isinstance(c, dict) and str(c.get("kind") or "") in ("exam", "exam_question")
        for c in user_ctx_atts
    ):
        eid = int(exam_review_binding["exam_id"])
        ord_no = exam_review_binding.get("order_no")
        synth_att = (
            {
                "id": f"exam-q:{eid}:{ord_no}",
                "kind": "exam_question",
                "ref_id": f"{eid}:{ord_no}",
                "label": f"第 {ord_no} 题",
                "meta": {
                    "exam_id": eid,
                    "order_no": ord_no,
                    **({"rubric_criterion": exam_review_binding["rubric_criterion"]} if exam_review_binding.get("rubric_criterion") else {}),
                },
                "pinned": False,
            }
            if ord_no
            else {
                "id": f"exam:{eid}",
                "kind": "exam",
                "ref_id": eid,
                "label": "考试报告",
                "meta": {"exam_id": eid},
                "pinned": False,
            }
        )
        user_ctx_atts.append(synth_att)
    if user_ctx_atts:
        user.coach = {**(user.coach or {}), "context_attachments": user_ctx_atts}
    user_skill_updates: dict[str, Any] = {}
    if isinstance(coach.get("active_skill"), str) and coach["active_skill"].strip():
        user_skill_updates["active_skill"] = coach["active_skill"].strip()
    if isinstance(coach.get("active_skills"), list) and coach["active_skills"]:
        user_skill_updates["active_skills"] = [
            str(s).strip() for s in coach["active_skills"] if isinstance(s, str) and s.strip()
        ]
    if isinstance(coach.get("skill_params"), dict) and coach["skill_params"]:
        user_skill_updates["skill_params"] = dict(coach["skill_params"])
    if isinstance(coach.get("skill_params_map"), dict) and coach["skill_params_map"]:
        user_skill_updates["skill_params_map"] = dict(coach["skill_params_map"])
    if user_skill_updates:
        user.coach = {**(user.coach or {}), **user_skill_updates}

    reply = StudyMessage(
        session_id=row.id,
        role="assistant",
        action=body.action,
        content="",
        sources=all_initial_sources,
        project_id=project_id,
        request_id=body.request_id,
        status="generating",
        expires_at=lease_deadline(await session.scalar(select(func.clock_timestamp()))),
        coach=coach,
    )
    session.add(reply)
    await session.flush()

    if is_inventory_candidate:
        inv_plan = InventoryTurnPlan(
            ws_id=int(ws.id),
            ws_is_eval=ws_is_eval,
            session_id=int(row.id),
            user_id=int(user.id),
            reply_id=int(reply.id),
            attempt=int(reply.attempt),
            request_id=body.request_id,
            content=body.content,
            submitted_at=submitted_at,
            corr_id=corr_id or None,
            trace_hdr=trace_hdr or None,
            accept_language=accept_language,
            language=language,
            base_sources=tuple(all_initial_sources),
        )
        await session.commit()
        return None, inv_plan

    try:
        tasks.add_task(
            generate_reply_fn,
            reply.id,
            reply.attempt,
            submitted_at=submitted_at,
            accepted_at=time.monotonic(),
            correlation_id=corr_id or None,
            trace_id=trace_hdr or None,
        )
    except Exception:
        await session.execute(
            delete(StudyMessage).where(
                StudyMessage.session_id == row.id,
                StudyMessage.id.in_((user.id, reply.id)),
            )
        )
        await session.commit()
        raise
    await session.commit()
    return ticket_fn(user.id, reply), None


__all__ = [
    "InventoryTurnPlan",
    "accept_turn_short_tx",
    "complete_inventory_turn_tx",
]
