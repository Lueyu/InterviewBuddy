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
import time
from typing import Any

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.llm.billing import BillingScope
from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id, get_logger
from app.domains.learning.exposure import record_reference_exposure
from app.domains.study import mock_interview
from app.domains.study.chat import expire_generations, lease_deadline, teaching_action
from app.domains.study.chat.capacity import admit_generation, generation_event
from app.domains.study.context_snapshot import (
    current_skill_sources,
    excerpt,
    inventory_reply,
    is_library_inventory,
    topic_skills,
    visible_question,
)
from app.domains.study.interview_workflow import normalize_workflow
from app.models.project import Project
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import negotiated_language, request_language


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


@dataclass(frozen=True)
class PreparedTurnMaterials:
    sources: list[dict[str, Any]]
    skills: list[int]
    library: dict[str, Any]
    library_trace: dict[str, Any]
    enriched_workflow_binding: dict[str, Any] | None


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
    coach: dict[str, Any] = {
        "mode": mode,
        "agent_role": body.agent_role,
        "response_language": language,
        "parent_message_id": user.id,
        "revision_of": body.revision_of,
        "accept_version": accept_version,
        "cancelled": False,
        "trace": {
            "stage": "preparing",
            "calls": [],
            "request_id": body.request_id,
            "workspace_id": ws.id,
        },
        "_principal": {
            "is_owner": bool(principal.is_owner) if isinstance(principal, AuthenticatedPrincipal) else False,
            "account_id": principal.account_id if isinstance(principal, AuthenticatedPrincipal) else None,
            "account_tier": (
                str(getattr(principal, "account_tier", "standard") or "standard")
                if isinstance(principal, AuthenticatedPrincipal)
                else "standard"
            ),
            "auth_method": (
                str(getattr(principal, "auth_method", "pat") or "pat")
                if isinstance(principal, AuthenticatedPrincipal)
                else "pat"
            ),
        },
    }
    if scrub_res.redacted:
        coach["secret_redacted"] = {
            "detected_kinds": list(scrub_res.detected_kinds),
            "suggested_card_kind": scrub_res.suggested_card_kind,
        }
    if corr_id:
        coach["trace"]["correlation_id"] = corr_id
    if trace_hdr:
        coach["trace"]["trace_id"] = trace_hdr
    if admission is not None:
        coach["trace"]["admission"] = admission
        generation_event(coach["trace"], "accepted", 1)
    if workflow_binding:
        coach["workflow"] = workflow_binding
    if exam_review_binding:
        coach["exam_review"] = exam_review_binding

    if body.study_context is not None:
        from app.models.study_notes import StudyNote

        sc = body.study_context
        note_row = await session.scalar(
            select(StudyNote).where(StudyNote.id == int(sc.note_id), StudyNote.workspace_id == ws.id)
        )
        if note_row is not None:
            note_row.last_study_session_id = row.id
            if note_row.mastery_status == "UNSTARTED":
                note_row.mastery_status = "IN_PROGRESS"
            coach["study_context"] = {
                "note_id": note_row.id,
                "note_title": note_row.title,
                "topic_id": note_row.topic_id,
                "source_repo": note_row.source_repo,
                "active_section_id": sc.active_section_id,
                "toc_outline": [{"id": t.id, "title": t.title} for t in sc.toc_outline[:24]],
                "selected_excerpt": sc.selected_excerpt,
                "code_ref": sc.code_ref.model_dump(exclude_none=True) if sc.code_ref is not None else None,
                "action": sc.action,
            }

    clean_body_model_id = (body.model_id or "").strip() or None
    effective_model_id = clean_body_model_id or str((row.context or {}).get("active_model_id") or "").strip() or None
    if effective_model_id:
        coach["model_id"] = effective_model_id
    if clean_body_model_id:
        row.context = {**(row.context or {}), "active_model_id": clean_body_model_id}
    req_thinking = getattr(body, "thinking_mode", None)
    if req_thinking in ("auto", "enabled", "disabled"):
        coach["thinking_mode"] = req_thinking
        cur_rt = dict((row.context or {}).get("llm_runtime") or {})
        cur_rt["thinking_mode"] = req_thinking
        row.context = {**(row.context or {}), "llm_runtime": cur_rt}
    cur_import = (row.context or {}).get("interview_import")
    if isinstance(cur_import, dict) and cur_import.get("just_imported"):
        row.context = {**(row.context or {}), "interview_import": {**cur_import, "just_imported": False}}
    if body.disable_nl_project_bind:
        coach["disable_nl_project_bind"] = True

    from app.domains.study.builtin_skills import (
        match_pressure_control_intent,
        normalize_compatible_skills,
        parse_inline_slash_skills,
    )

    merged_skills, dropped_skills = normalize_compatible_skills(
        [
            *(body.active_skills or []),
            *([body.active_skill] if body.active_skill else []),
            *parse_inline_slash_skills(body.content)[0],
        ]
    )
    if dropped_skills:
        coach["trace"]["dropped_incompatible_skills"] = dropped_skills
    if merged_skills:
        coach["active_skills"] = merged_skills
        coach["active_skill"] = merged_skills[0]
    if isinstance(body.skill_params, dict) and body.skill_params:
        coach["skill_params"] = dict(body.skill_params)
    if isinstance(body.skill_params_map, dict) and body.skill_params_map:
        coach["skill_params_map"] = {str(k): dict(v) for k, v in body.skill_params_map.items() if isinstance(v, dict)}
    if body.authorized_folder is not None:
        folder_meta = body.authorized_folder.mount(ws.id, row.id)
        row.context = {**(row.context or {}), "authorized_folder": folder_meta}

    existing_pinned_ctx = [dict(c) for c in (row.context.get("pinned_contexts") or []) if isinstance(c, dict)]
    incoming_ctx = [dict(c) for c in (body.context_attachments or []) if isinstance(c, dict)]
    if incoming_ctx:
        pinned_map = {f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}": c for c in existing_pinned_ctx}
        for c in incoming_ctx:
            ck = f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}"
            if c.get("pinned"):
                pinned_map[ck] = c
            elif c.get("unpin"):
                pinned_map.pop(ck, None)
        existing_pinned_ctx = list(pinned_map.values())[:12]
        row.context = {**row.context, "pinned_contexts": existing_pinned_ctx}
    merged_ctx: list[dict[str, Any]] = []
    seen_ctx_keys: set[str] = set()
    for c in [*existing_pinned_ctx, *incoming_ctx]:
        if c.get("unpin"):
            continue
        ck = f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}"
        if ck not in seen_ctx_keys:
            seen_ctx_keys.add(ck)
            merged_ctx.append(c)
    if merged_ctx:
        coach["context_attachments"] = merged_ctx[:16]

    pressure_match = match_pressure_control_intent(body.content)
    if pressure_match is not None:
        coach["pressure_control"] = pressure_match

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


async def prepare_turn_materials(
    session: AsyncSession,
    plan: AcceptedTurnPlan,
    *,
    library_sources_fn: Callable[..., Awaitable[dict[str, Any]]],
    library_retrieval_trace_fn: Callable[[list[dict[str, Any]], float, float], dict[str, Any]],
    resolve_mock_signal_llm_fn: Callable[..., Awaitable[tuple[object | None, dict[str, Any] | None]]],
) -> PreparedTurnMaterials:
    """Phase 2: run slow external waits and read-only material retrieval with ZERO DB row locks held."""
    enriched_workflow_binding: dict[str, Any] | None = None
    if plan.workflow_binding and plan.purpose == "mock_answer" and plan.active_wf:
        from app.ai.harness.workflow import evaluate_mock_turn_signals, extract_mock_semantic_signals

        step_idx = int(plan.active_wf["current"])
        step_label = plan.active_wf["steps"][step_idx]
        sig_adapter, sig_cfg = await resolve_mock_signal_llm_fn(plan.ws_id, is_owner=plan.is_owner_caller)
        sem_signals, sig_source = await extract_mock_semantic_signals(
            plan.content,
            step_index=step_idx,
            step_name=step_label,
            question_context=plan.stage_question,
            prior_stage_answers=list(plan.prior_texts),
            adapter=sig_adapter,  # type: ignore[arg-type]
            llm_config=sig_cfg,
            billing_scope=BillingScope(plan.ws_id, f"study_chat:{plan.session_id}:mock_signals"),
        )
        prior_cs = plan.prior_cs or {}
        ev = evaluate_mock_turn_signals(
            plan.content,
            step_index=step_idx,
            step_name=step_label,
            completed_steps_count=len(plan.active_wf.get("completed_steps", [])),
            followup_count=int(prior_cs.get("followup_count", 0)) if prior_cs.get("step") == step_idx else 0,
            hints_given=int(prior_cs.get("hints_given", 0)) if prior_cs.get("step") == step_idx else 0,
            clarify_count=int(prior_cs.get("clarify_count", 0)) if prior_cs.get("step") == step_idx else 0,
            prior_stage_answers=list(plan.prior_texts),
            semantic_signals=sem_signals,
            signal_source=sig_source,
        )
        next_cs = {
            "mode": "mock_adaptive",
            "step": step_idx,
            "transition": ev.transition,
            "badge_code": ev.badge_code,
            "signal_source": ev.signal_source,
            "title_zh": ev.title_zh,
            "title_en": ev.title_en,
            "reason_zh": ev.reason_zh,
            "reason_en": ev.reason_en,
            "coach_title_zh": ev.coach_title_zh,
            "coach_title_en": ev.coach_title_en,
            "coach_reason_zh": ev.coach_reason_zh,
            "coach_reason_en": ev.coach_reason_en,
            "followup_count": ev.followup_count,
            "hints_given": ev.hints_given,
            "clarify_count": ev.clarify_count,
            "allow_same_stage_reanswer": ev.allow_same_stage_reanswer,
            "can_converge": ev.transition == "CONVERGE_TO_REPORT",
            "signals": ev.signals,
            "prompt_directive": ev.prompt_directive,
        }
        enriched_workflow_binding = {**plan.workflow_binding, "conditional_state": next_cs}

    library_started_ms = round((time.monotonic() - plan.submitted_at) * 1000, 2)
    library = await library_sources_fn(
        session,
        plan.ws_id,
        plan.content,
        inventory=plan.is_inventory_candidate,
        response_language=negotiated_language(plan.accept_language) if plan.accept_language else None,
    )
    library_finished_ms = round((time.monotonic() - plan.submitted_at) * 1000, 2)
    library_trace = library_retrieval_trace_fn(library["sources"], library_started_ms, library_finished_ms)

    skills = list(plan.session_skill_ids)
    if plan.session_topic_empty and not skills:
        skills = await topic_skills(session, plan.content)
    skill_sources = await current_skill_sources(session, plan.ws_id, skills)
    # Close read-only snapshot transaction via commit (preserves expire_on_commit=False on caller objects).
    await session.commit()

    sources = [*plan.base_sources, *skill_sources, *library["sources"]]
    return PreparedTurnMaterials(
        sources=sources,
        skills=skills,
        library=library,
        library_trace=library_trace,
        enriched_workflow_binding=enriched_workflow_binding,
    )


async def finalize_turn_materials_tx(
    session: AsyncSession,
    plan: AcceptedTurnPlan,
    materials: PreparedTurnMaterials,
    tasks: BackgroundTasks,
    *,
    generate_reply_fn: Callable[..., Awaitable[Any]],
    ticket_fn: Callable[[int, StudyMessage], dict[str, Any]],
) -> dict[str, Any]:
    """Phase 3: guarded writeback checking attempt, accept_version, cancellation flag, and lease."""
    reply = await session.scalar(
        select(StudyMessage)
        .where(
            StudyMessage.id == plan.reply_id,
            StudyMessage.session_id == plan.session_id,
            StudyMessage.role == "assistant",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    checked_at = await session.scalar(select(func.clock_timestamp()))
    if is_writeback_fenced(
        reply,
        expected_attempt=plan.attempt,
        expected_version=plan.accept_version,
        checked_at=checked_at,
    ):
        if (
            reply is not None
            and reply.status == "generating"
            and reply.attempt == plan.attempt
            and int((reply.coach or {}).get("accept_version") or 0) == plan.accept_version
            and not bool((reply.coach or {}).get("cancelled"))
            and reply.expires_at is not None
            and reply.expires_at <= checked_at
        ):
            coach_exp = dict(reply.coach or {})
            trace_exp = dict(coach_exp.get("trace") or {})
            trace_exp.update(stage="failed", error_kind="prep_lease_expired")
            coach_exp["accept_version"] = plan.accept_version + 1
            coach_exp["trace"] = trace_exp
            reply.coach = coach_exp
            reply.status = "failed"
            reply.expires_at = None
            reply.error = "资料准备超时，请重试"
        await session.commit()
        if reply is None:
            raise HTTPException(404, localized_message("errors.reply_not_found"))
        return ticket_fn(plan.user_id, reply)

    assert reply is not None
    coach = dict(reply.coach or {})
    trace = dict(coach.get("trace") or {})
    coach["accept_version"] = plan.accept_version + 1
    trace["library_retrieval"] = materials.library_trace
    if isinstance(materials.library.get("rag_diagnostics"), dict):
        trace["rag_diagnostics"] = materials.library["rag_diagnostics"]

    if materials.enriched_workflow_binding is not None:
        coach["workflow"] = materials.enriched_workflow_binding
        user_row = await session.scalar(
            select(StudyMessage)
            .where(StudyMessage.id == plan.user_id, StudyMessage.session_id == plan.session_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if user_row is not None:
            user_row.coach = {**(user_row.coach or {}), "workflow": materials.enriched_workflow_binding}

    if plan.session_topic_empty and materials.skills:
        ctx_expr = func.jsonb_set(
            func.coalesce(StudySession.context, literal({}, type_=JSONB)),
            array(["skill_ids"]),
            literal(materials.skills, type_=JSONB),
            True,
        )
        await session.execute(update(StudySession).where(StudySession.id == plan.session_id).values(context=ctx_expr))

    reply.sources = materials.sources
    inventory = materials.library.get("inventory")
    if inventory is not None:
        inv_lang = inventory.get("language") or plan.language
        coach["response_language"] = inv_lang
        coach["library_inventory"] = inventory
        trace.update(
            stage="completed",
            terminal_write_at=datetime.now(timezone.utc).isoformat(),
            latency={
                "origin": "message_request",
                "finalizing_ms": round((time.monotonic() - plan.submitted_at) * 1000, 2),
            },
        )
        coach["trace"] = trace
        reply.coach = coach
        reply.content = inventory_reply(inventory, inv_lang)
        reply.status = "completed"
        reply.expires_at = None
        await session.commit()
        return ticket_fn(plan.user_id, reply)

    if plan.admission is None:
        # Rare fallback: request looked like inventory in Phase 1, but Phase 2 returned no inventory.
        trace["admission"] = {
            "workspace_id": plan.ws_id,
            "deferred_from_inventory_candidate": True,
        }
        generation_event(trace, "accepted", reply.attempt)

    trace["stage"] = "queued"
    coach["trace"] = trace
    reply.coach = coach
    reply.expires_at = lease_deadline(checked_at)
    try:
        tasks.add_task(
            generate_reply_fn,
            reply.id,
            reply.attempt,
            submitted_at=plan.submitted_at,
            accepted_at=time.monotonic(),
            correlation_id=plan.corr_id or None,
            trace_id=plan.trace_hdr or None,
        )
    except Exception:
        # Background task registration failed before launch: remove the unlaunched ticket pair
        # so the session & capacity slot are not stranded.
        await session.execute(
            delete(StudyMessage).where(
                StudyMessage.session_id == plan.session_id,
                StudyMessage.id.in_((plan.user_id, plan.reply_id)),
            )
        )
        await session.commit()
        raise
    await session.commit()
    return ticket_fn(plan.user_id, reply)


async def fail_turn_on_prep_error_tx(
    session: AsyncSession,
    plan: AcceptedTurnPlan,
    exc: BaseException,
) -> None:
    """Clean up an accepted generating ticket if Phase 2 preparation raises unexpectedly."""
    try:
        cleanup_factory = async_sessionmaker(session.bind, expire_on_commit=False, autoflush=False)
        async with cleanup_factory() as cleanup_session:
            reply = await cleanup_session.scalar(
                select(StudyMessage)
                .where(
                    StudyMessage.id == plan.reply_id,
                    StudyMessage.session_id == plan.session_id,
                    StudyMessage.role == "assistant",
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            coach_cur = reply.coach if (reply is not None and isinstance(reply.coach, dict)) else {}
            still_this_prep = (
                reply is not None
                and reply.status == "generating"
                and reply.attempt == plan.attempt
                and int(coach_cur.get("accept_version") or 0) == plan.accept_version
                and not bool(coach_cur.get("cancelled"))
            )
            if still_this_prep:
                assert reply is not None
                coach = dict(reply.coach or {})
                trace = dict(coach.get("trace") or {})
                trace.update(stage="failed", error_kind="material_prep")
                coach["accept_version"] = plan.accept_version + 1
                coach["trace"] = trace
                reply.coach = coach
                reply.status = "failed"
                reply.expires_at = None
                reply.error = "资料准备失败，请重试"
                await cleanup_session.commit()
    except Exception as cleanup_exc:
        get_logger("interviewbuddy.study_chat").warning(
            "study_chat.degraded",
            stage="material_prep_cleanup",
            reason_code=type(cleanup_exc).__name__,
            cause=type(exc).__name__,
        )


__all__ = [
    "AcceptedTurnPlan",
    "PreparedTurnMaterials",
    "accept_turn_short_tx",
    "fail_turn_on_prep_error_tx",
    "finalize_turn_materials_tx",
    "is_writeback_fenced",
    "prepare_turn_materials",
]
