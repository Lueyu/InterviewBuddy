"""Coach assembly and deterministic SQL question-bank inventory completion for study chat."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domains.study.chat import lease_deadline
from app.domains.study.chat.capacity import admit_generation, generation_event
from app.domains.study.context_snapshot import inventory_reply
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import negotiated_language


@dataclass(frozen=True)
class InventoryTurnPlan:
    ws_id: int
    ws_is_eval: bool
    session_id: int
    user_id: int
    reply_id: int
    attempt: int
    request_id: str
    content: str
    submitted_at: float
    corr_id: str | None
    trace_hdr: str | None
    accept_language: str | None
    language: str
    base_sources: tuple[dict[str, Any], ...]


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
    pending_mock_prep: dict[str, Any] | None = None,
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
            "stage": "queued",
            "calls": [],
            "request_id": body.request_id,
            "workspace_id": ws.id,
            "library_retrieval": {
                "state": "not_requested",
                "started_ms": None,
                "finished_ms": None,
                "hits": {"questions": 0, "interview_sets": 0, "notes": 0},
                "returned": {"questions": 0, "interview_sets": 0, "notes": 0},
            },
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
    if pending_mock_prep:
        coach["_pending_mock_prep"] = pending_mock_prep
    if exam_review_binding:
        coach["exam_review"] = exam_review_binding
    req_viewport_exam_id = getattr(body, "viewport_exam_id", None)
    if req_viewport_exam_id is not None:
        coach["viewport_exam_id"] = int(req_viewport_exam_id)
    req_review_mode = getattr(body, "review_mode", None)
    if req_review_mode in ("direct", "socratic", "interviewer"):
        coach["review_mode"] = req_review_mode

    if body.study_context is not None:
        from app.models.study_notes import StudyNote

        sc = body.study_context
        note_row = await session.scalar(
            select(StudyNote).where(StudyNote.id == int(sc.note_id), StudyNote.workspace_id == ws.id)
        )
        if note_row is not None:
            cur_ctx = dict(row.context or {})
            bound_note_id = cur_ctx.get("bound_study_note_id")
            if bound_note_id in (None, note_row.id):
                note_row.last_study_session_id = row.id
                if bound_note_id is None:
                    cur_ctx["bound_study_note_id"] = note_row.id
                    row.context = cur_ctx
            prior_msg_cnt = await session.scalar(
                select(func.count(StudyMessage.id)).where(
                    StudyMessage.session_id == row.id,
                    StudyMessage.id < user_id,
                )
            )
            if int(prior_msg_cnt or 0) == 0 and note_row.title:
                row.title = note_row.title[:160]
            if note_row.mastery_status == "UNSTARTED":
                note_row.mastery_status = "IN_PROGRESS"
            content_format: str | None = None
            if note_row.current_version_id is not None:
                from app.models.study_notes import StudyNoteVersion

                ver_fmt = await session.scalar(
                    select(StudyNoteVersion.content_format).where(
                        StudyNoteVersion.id == note_row.current_version_id
                    )
                )
                if isinstance(ver_fmt, str) and ver_fmt.strip():
                    content_format = ver_fmt.strip()
            coach["study_context"] = {
                "note_id": note_row.id,
                "note_title": note_row.title,
                "topic_id": note_row.topic_id,
                "external_key": note_row.external_key,
                "content_format": content_format,
                "source_repo": note_row.source_repo,
                "active_section_id": sc.active_section_id,
                "toc_outline": [{"id": t.id, "title": t.title} for t in sc.toc_outline[:24]],
                "selected_excerpt": sc.selected_excerpt,
                "code_ref": sc.code_ref.model_dump(exclude_none=True) if sc.code_ref is not None else None,
                "action": sc.action,
            }

    qpeek_in = getattr(body, "question_peek_context", None)
    if qpeek_in is not None:
        from app.models import Question
        from app.platform.workspace.visibility import visible_question_workspace_clause

        clean_code = str(qpeek_in.short_code or "").strip()
        if clean_code:
            q_row = (
                await session.execute(
                    select(Question.short_code, Question.title).where(
                        Question.short_code == clean_code,
                        visible_question_workspace_clause(ws.id),
                    )
                )
            ).one_or_none()
            if q_row is not None:
                coach["question_peek_context"] = {
                    "short_code": str(q_row.short_code),
                    "title": str(q_row.title or "")[:160],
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

    from app.ai.harness.registry import ensure_plugins_bootstrapped
    from app.ai.packs import resolve_pack_id_for_workspace
    from app.domains.authoring.plugin import _hydrate_workspace_overlays
    from app.domains.study.builtin_skills import (
        match_pressure_control_intent,
        normalize_compatible_skills,
        parse_inline_slash_skills,
    )

    ensure_plugins_bootstrapped()
    await _hydrate_workspace_overlays(session, ws.id)
    sess_pinned_pack = (row.context or {}).get("pinned_pack_id") if isinstance(row.context, dict) else None
    accept_pack_id = (
        str(sess_pinned_pack).strip()
        if isinstance(sess_pinned_pack, str) and sess_pinned_pack.strip()
        else resolve_pack_id_for_workspace(ws)
    )
    merged_skills, dropped_skills = normalize_compatible_skills(
        [
            *(body.active_skills or []),
            *([body.active_skill] if body.active_skill else []),
            *parse_inline_slash_skills(body.content, pack_id=accept_pack_id, workspace_id=ws.id)[0],
        ],
        pack_id=accept_pack_id,
        workspace_id=ws.id,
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

    from app.domains.study.exam_attachments import merge_context_attachments

    next_pinned_ctx, merged_ctx = merge_context_attachments(
        row.context.get("pinned_contexts"), body.context_attachments
    )
    if body.context_attachments:
        row.context = {**row.context, "pinned_contexts": next_pinned_ctx}
    if merged_ctx:
        coach["context_attachments"] = merged_ctx

    pressure_match = match_pressure_control_intent(body.content)
    if pressure_match is not None:
        coach["pressure_control"] = pressure_match
    return coach


async def _fail_inventory_reply_tx(session: AsyncSession, plan: InventoryTurnPlan, reason: str) -> None:
    """Ensure a failed/cancelled inventory fetch never leaves the accepted reply wedged in generating."""
    try:
        # Release any FOR UPDATE locks held by the caller session before opening a fresh cleanup connection.
        await session.rollback()
    except Exception:
        pass
    try:
        bind = session.bind
        factory = async_sessionmaker(bind, expire_on_commit=False, autoflush=False)
        async with factory() as cleanup_sess:
            reply = await cleanup_sess.scalar(
                select(StudyMessage)
                .where(
                    StudyMessage.id == plan.reply_id,
                    StudyMessage.session_id == plan.session_id,
                    StudyMessage.role == "assistant",
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                reply is None
                or reply.attempt != plan.attempt
                or reply.status != "generating"
                or bool((reply.coach or {}).get("cancelled"))
            ):
                await cleanup_sess.commit()
                return
            coach = dict(reply.coach or {})
            trace = dict(coach.get("trace") or {})
            trace.update(
                stage="failed",
                error_kind=reason,
                terminal_write_at=datetime.now(timezone.utc).isoformat(),
            )
            coach["trace"] = trace
            reply.coach = coach
            reply.status = "failed"
            reply.expires_at = None
            reply.error = (
                localized_message("study.error.interrupted", plan.language)
                if reason == "cancelled"
                else reason
            )
            await cleanup_sess.commit()
    except Exception:
        logging.getLogger(__name__).warning(
            "inventory cleanup failed for reply %s (%s)", plan.reply_id, reason, exc_info=True
        )


async def complete_inventory_turn_tx(
    session: AsyncSession,
    plan: InventoryTurnPlan,
    tasks: BackgroundTasks,
    *,
    library_sources_fn: Callable[..., Awaitable[dict[str, Any]]],
    library_retrieval_trace_fn: Callable[[list[dict[str, Any]], float, float], dict[str, Any]],
    generate_reply_fn: Callable[..., Awaitable[Any]],
    ticket_fn: Callable[[int, StudyMessage], dict[str, Any]],
) -> dict[str, Any]:
    """Run deterministic SQL question-bank inventory listing (zero embeddings/RAG/LLM) and finalize."""
    try:
        lib_started_ms = round((time.monotonic() - plan.submitted_at) * 1000, 2)
        library = await library_sources_fn(
            session,
            plan.ws_id,
            plan.content,
            inventory=True,
            response_language=negotiated_language(plan.accept_language) if plan.accept_language else None,
        )
        lib_finished_ms = round((time.monotonic() - plan.submitted_at) * 1000, 2)
        lib_trace = library_retrieval_trace_fn(library["sources"], lib_started_ms, lib_finished_ms)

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
        if reply is None:
            raise HTTPException(404, localized_message("errors.reply_not_found"))

        # Fence stale writeback if the reply was interrupted or superseded by a newer retry while fetching.
        if (
            reply.attempt != plan.attempt
            or reply.status != "generating"
            or bool((reply.coach or {}).get("cancelled"))
        ):
            await session.commit()
            return ticket_fn(plan.user_id, reply)

        coach = dict(reply.coach or {})
        trace = dict(coach.get("trace") or {})
        trace["library_retrieval"] = lib_trace
        reply.sources = [*plan.base_sources, *library["sources"]]
        inventory = library.get("inventory")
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

        # Rare fallback: inventory candidate yielded no inventory; enforce admission excluding self.
        admission = await admit_generation(
            session, plan.ws_id, is_eval=plan.ws_is_eval, exclude_message_id=plan.reply_id
        )
        checked_at = await session.scalar(select(func.clock_timestamp()))
        trace["admission"] = {**admission, "deferred_from_inventory_candidate": True}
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
    except asyncio.CancelledError:
        await asyncio.shield(_fail_inventory_reply_tx(session, plan, "cancelled"))
        raise
    except Exception:
        await _fail_inventory_reply_tx(session, plan, "inventory_failed")
        raise


__all__ = [
    "InventoryTurnPlan",
    "_build_reply_coach_and_update_context",
    "complete_inventory_turn_tx",
]
