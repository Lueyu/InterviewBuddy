"""Phase 2/3 helpers for study chat turn acceptance: material prep, guarded writeback, and coach assembly."""
from __future__ import annotations

import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.llm.billing import BillingScope
from app.ai.telemetry.http_middleware import get_logger
from app.domains.study.chat import lease_deadline
from app.domains.study.chat.capacity import generation_event
from app.domains.study.context_snapshot import (
    current_skill_sources,
    inventory_reply,
    topic_skills,
)
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import negotiated_language

if TYPE_CHECKING:
    from app.api.v1.study_chat_accept import AcceptedTurnPlan


def _parent_attr(name: str, default: Any) -> Any:
    """Resolve an attribute on ``app.api.v1.study_chat_accept`` at call time so monkeypatches propagate."""
    mod = sys.modules.get("app.api.v1.study_chat_accept")
    return getattr(mod, name, default) if mod is not None else default


def _is_writeback_fenced_fn() -> Callable[..., bool]:
    fn = _parent_attr("is_writeback_fenced", None)
    if fn is not None:
        return fn
    from app.api.v1.study_chat_accept import is_writeback_fenced

    return is_writeback_fenced


@dataclass(frozen=True)
class PreparedTurnMaterials:
    sources: list[dict[str, Any]]
    skills: list[int]
    library: dict[str, Any]
    library_trace: dict[str, Any]
    enriched_workflow_binding: dict[str, Any] | None


async def _build_reply_coach_and_update_context(
    session: AsyncSession,
    ws: Any,
    row: StudySession,
    user_id: int,
    body: Any,
    *,
    mode: str,
    language: str,
    corr_id: str | None,
    trace_hdr: str | None,
    accept_version: int,
    principal: AuthenticatedPrincipal | None,
    scrub_res: Any,
    admission: dict[str, Any] | None,
    workflow_binding: dict[str, Any] | None,
    exam_review_binding: dict[str, Any] | None,
) -> dict[str, Any]:
    """Assemble the initial assistant reply coach payload and persist turn-scoped session context updates."""
    coach: dict[str, Any] = {
        "mode": mode,
        "agent_role": body.agent_role,
        "response_language": language,
        "parent_message_id": user_id,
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

    vc_in = getattr(body, "voice_context", None)
    if vc_in is not None:
        vc_payload = vc_in.model_dump(exclude_none=True)
        coach["voice_context"] = vc_payload
        if vc_payload.get("channel") == "voice_companion" and (row.context or {}).get("channel") != "voice_companion":
            row.context = {**(row.context or {}), "channel": "voice_companion"}
    elif (row.context or {}).get("channel") == "voice_companion":
        coach["voice_context"] = {"channel": "voice_companion"}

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
    return coach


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
    dt_cls = _parent_attr("datetime", datetime)
    writeback_fenced = _is_writeback_fenced_fn()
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
    if writeback_fenced(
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
            terminal_write_at=dt_cls.now(timezone.utc).isoformat(),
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
    "PreparedTurnMaterials",
    "_build_reply_coach_and_update_context",
    "fail_turn_on_prep_error_tx",
    "finalize_turn_materials_tx",
    "prepare_turn_materials",
]
