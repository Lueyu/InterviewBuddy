"""Study note job orchestration, unified compiler execution, and SRS card generation."""
from __future__ import annotations

import asyncio
import json
import logging
from contextvars import Context
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.llm.adapter import AgentAdapter, get_llm_config, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.memory.short_term.pinned_facts import load_pinned_facts
from app.domains.study.note_compiler import (
    ExistingNoteContext,
    NoteCompileError,
    build_snapshot_entries,
    compile_session_note,
)
from app.domains.study.note_store import create_note, own_note, own_version, utcnow
from app.domains.study.note_synthesis import (
    synthesize_session_note_draft as _synthesize_session_note_draft_impl,
)
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyCard, StudyNote, StudyNoteJob, StudyNoteVersion
from app.platform.i18n.core import Locale, request_language, using_language
from app.platform.i18n.core import message as localized_message
from app.platform.runtime.failure_signals import FailureCode, record_failure
from app.platform.runtime.lease_execution import ConfirmedLease, LostLease, run_with_lease
from app.platform.runtime.local_byok import LocalByokBundle, bind_local_byok, resolve_local_byok_llm
from app.platform.runtime.recovery_control import require_normal
from app.platform.security.outbound import OutboundPolicyError

log = logging.getLogger(__name__)
_ORIG_GET_LLM_CONFIG = get_llm_config
NOTE_LEASE_SECONDS = 120
NOTE_HEARTBEAT_SECONDS = 20
_MAX_SNAPSHOT_BYTES = 1_500_000
_local_jobs: dict[asyncio.Task, tuple] = {}
_job_stages: dict[int, str] = {}


class CardOutput(BaseModel):
    question: str = Field(min_length=1, max_length=3000)
    answer: str = Field(min_length=1, max_length=5000)
    knowledge_point: str = Field(min_length=1, max_length=180)


class CardBatch(BaseModel):
    cards: list[CardOutput] = Field(min_length=1, max_length=3)


class GenerationError(ValueError):
    pass


def job_stage(job_id: int) -> str | None:
    """Return live in-process compilation stage for a running job (best-effort UI telemetry)."""
    return _job_stages.get(job_id)


async def _resolve_note_llm_config(billing_scope=None, *, session=None) -> dict:
    if get_llm_config is not _ORIG_GET_LLM_CONFIG:
        return await get_llm_config()
    ws_id = getattr(billing_scope, "workspace_id", None)
    if ws_id is not None:
        return await AgentAdapter()._effective_for_workspace(ws_id, session=session)
    return await get_llm_config()


async def read_json(system, payload, schema, *, config=None, billing_scope=None, repair_shots: int = 0):
    cfg = await _resolve_note_llm_config(billing_scope) if config is None else config
    if not cfg.get("provider") or not cfg.get("api_key"):
        raise GenerationError(localized_message("errors.no_model_is_configured_for_this_study_tier_check"))
    adapter = AgentAdapter()
    try:
        structured = await asyncio.wait_for(
            adapter.complete_structured(
                prompt_messages(system, json.dumps(payload, ensure_ascii=False)),
                schema,
                cfg=cfg,
                repair_shots=repair_shots,
                timeout=180,
                stream=True,
                total_timeout=210,
                billing_scope=billing_scope,
            ),
            timeout=220,
        )
        if not structured.ok or structured.parsed is None:
            if getattr(getattr(structured, "last_result", None), "finish_reason", None) == "length":
                raise GenerationError(localized_message("note.limit"))
            raise GenerationError(localized_message("errors.the_model_returned_incomplete_content_try_again"))
        value = structured.parsed
    except (TimeoutError, KeyError, TypeError, ValidationError) as exc:
        raise GenerationError(localized_message("errors.the_model_timed_out_or_returned_an_incomplete_response")) from exc
    return value, cfg.get("model")


async def own_session(db, workspace_id, session_id, *, lock=False):
    stmt = select(StudySession).where(StudySession.id == session_id, StudySession.workspace_id == workspace_id)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise HTTPException(404, localized_message("errors.study_session_not_found"))
    return row


def note_output_language(snapshot: list[dict]) -> Locale:
    return "en" if snapshot and snapshot[0].get("output_language") == "en" else "zh-CN"


def interrupted_note_error(job: StudyNoteJob) -> str:
    return job.error or localized_message("note.interrupted", note_output_language(job.snapshot))


async def enqueue(
    db,
    workspace_id,
    session_id,
    request_id,
    requested_note,
    focus_message_id=None,
    *,
    force_full: bool = False,
):
    chat = await own_session(db, workspace_id, session_id, lock=True)
    reused = await db.scalar(
        select(StudyNoteJob).where(
            StudyNoteJob.workspace_id == workspace_id,
            StudyNoteJob.session_id == session_id,
            or_(StudyNoteJob.request_id == request_id, StudyNoteJob.request_aliases.contains([request_id])),
        )
    )
    if reused:
        previous_focus = next((item["id"] for item in reused.snapshot if item.get("study_focus")), None)
        if previous_focus != focus_message_id:
            raise HTTPException(409, localized_message("errors.this_request_id_has_already_been_used_for_another_study_message"))
        if requested_note is not None and reused.note_id != requested_note:
            raise HTTPException(409, localized_message("errors.this_request_id_has_already_been_used_for_another_note"))
        previous_force_full = bool(reused.snapshot and reused.snapshot[0].get("force_full"))
        if previous_force_full != force_full:
            raise HTTPException(409, localized_message("errors.this_request_id_has_already_been_used_for_another_note"))
        return reused

    if requested_note:
        note = await own_note(db, workspace_id, requested_note, lock=True)
    else:
        note = await db.scalar(
            select(StudyNote)
            .where(StudyNote.origin_session_id == session_id, StudyNote.workspace_id == workspace_id)
            .with_for_update()
        )
    if not note:
        note = await create_note(db, workspace_id, session_id, chat.title)

    base = await own_version(db, note.id, note.current_version_id) if note.current_version_id else None
    if base and getattr(base, "content_format", "markdown") == "html_explorable":
        raise HTTPException(409, "可交互 HTML 讲义不支持用会话笔记整理覆盖，请新建独立笔记或使用精讲更新任务。")
    session_ids = sorted(set([session_id, *(base.session_ids if base else [])]))
    messages = (
        await db.scalars(
            select(StudyMessage)
            .join(StudySession, StudySession.id == StudyMessage.session_id)
            .where(
                StudySession.workspace_id == workspace_id,
                StudyMessage.session_id.in_(session_ids),
                StudyMessage.status == "completed",
            )
            .order_by(StudyMessage.id)
        )
    ).all()

    snapshot = build_snapshot_entries(
        messages,
        include_interrupted=False,
        focus_message_id=focus_message_id,
        output_language=request_language(),
    )
    if focus_message_id:
        focus = next((item for item in snapshot if item["session_id"] == session_id and item["id"] == focus_message_id), None)
        if not focus:
            raise HTTPException(404, localized_message("errors.the_saved_study_message_could_not_be_found_in"))
    if not snapshot:
        raise HTTPException(409, localized_message("errors.this_session_has_no_complete_messages_to_organize_yet"))
    if force_full:
        snapshot[0]["force_full"] = True
    if len(json.dumps(snapshot, ensure_ascii=False)) > _MAX_SNAPSHOT_BYTES:
        raise HTTPException(422, localized_message("errors.these_messages_are_too_long_to_organize_together_start"))

    prior = await db.scalar(
        select(StudyNoteJob)
        .where(StudyNoteJob.note_id == note.id, StudyNoteJob.session_id == session_id)
        .order_by(StudyNoteJob.id.desc())
        .limit(1)
        .with_for_update()
    )
    if (
        prior
        and (prior.status in ("QUEUED", "RUNNING") if force_full else prior.status != "FAILED")
        and prior.snapshot == snapshot
        and (prior.base_version_id == note.current_version_id or prior.version_id == note.current_version_id)
    ):
        prior.request_aliases = [*prior.request_aliases, request_id]
        await db.commit()
        return prior

    job = StudyNoteJob(
        workspace_id=workspace_id,
        note_id=note.id,
        session_id=chat.id,
        base_version_id=note.current_version_id,
        request_id=request_id,
        snapshot=snapshot,
    )
    db.add(job)
    await dispatch(db, job)
    return job


async def generate_note(
    snapshot: list[dict[str, Any]],
    *,
    billing_scope=None,
    existing_note: ExistingNoteContext | None = None,
    pinned_facts: list[dict[str, Any]] | None = None,
    fallback_title: str = "学习笔记",
    force_full: bool = False,
    on_stage=None,
):
    cfg = await _resolve_note_llm_config(billing_scope)
    language = note_output_language(snapshot)
    focus_id = next((int(item["id"]) for item in snapshot if item.get("study_focus") and isinstance(item.get("id"), int)), None)
    effective_force_full = bool(force_full or (snapshot and snapshot[0].get("force_full")))
    try:
        compiled = await compile_session_note(
            snapshot,
            profile="session",
            language=language,
            cfg=cfg,
            billing_scope=billing_scope,
            fallback_title=fallback_title,
            existing_note=existing_note,
            pinned_facts=pinned_facts,
            force_full=effective_force_full,
            focus_message_id=focus_id,
            on_stage=on_stage,
        )
    except NoteCompileError as exc:
        raise GenerationError(exc.message) from exc
    return {
        "title": compiled.title,
        "body": compiled.body,
        "sources": compiled.sources,
        "model": compiled.model,
    }


_ORIG_GENERATE_NOTE = generate_note


async def synthesize_session_note_draft(
    db,
    workspace_id: int,
    session_id: int,
    *,
    focus_message_id: int | None = None,
    note_id: int | None = None,
    language: Locale = "zh-CN",
) -> dict:
    return await _synthesize_session_note_draft_impl(
        db,
        workspace_id,
        session_id,
        focus_message_id=focus_message_id,
        note_id=note_id,
        language=language,
        own_session_fn=own_session,
        resolve_llm_config_fn=_resolve_note_llm_config,
        generation_error_cls=GenerationError,
    )


async def finish_job(db, job_id, generation, result=None, error=None):
    # Lock the note before the job: enqueue takes the same lock order.
    note_id = await db.scalar(select(StudyNoteJob.note_id).where(StudyNoteJob.id == job_id))
    if not note_id:
        return False
    note = await db.scalar(select(StudyNote).where(StudyNote.id == note_id).with_for_update())
    job = await db.scalar(
        select(StudyNoteJob)
        .where(StudyNoteJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not job or job.status != "RUNNING" or job.generation != generation or not job.lease_until or job.lease_until <= utcnow():
        return False
    job.lease_until = None
    _job_stages.pop(job_id, None)
    if error:
        job.status, job.error = "FAILED", error
    else:
        # Automatic watermark merge already preserves prior user edits when no concurrent race happened;
        # only a true concurrent edit during in-flight generation triggers conflict protection.
        conflict = note.current_version_id != job.base_version_id
        version = StudyNoteVersion(
            note_id=note.id,
            base_version_id=job.base_version_id,
            author="MODEL",
            conflict=conflict,
            coverage=[m["id"] for m in job.snapshot],
            session_ids=sorted({m["session_id"] for m in job.snapshot}),
            **result,
        )
        db.add(version)
        await db.flush()
        job.status, job.version_id, job.conflict = "SUCCEEDED", version.id, conflict
        if not conflict:
            note.title, note.current_version_id, note.updated_at = version.title, version.id, utcnow()
    await db.commit()
    if not error and not job.conflict:
        from app.ai.rag.knowledge_indexer import schedule_study_note_index

        Context().run(schedule_study_note_index, note.workspace_id, note.id)
    return True


async def renew_note_job(factory, job_id, generation):
    async with factory() as db:
        note_id = await db.scalar(select(StudyNoteJob.note_id).where(StudyNoteJob.id == job_id))
        if note_id is None:
            return False
        await db.scalar(select(StudyNote.id).where(StudyNote.id == note_id).with_for_update())
        job = await db.scalar(
            select(StudyNoteJob)
            .where(StudyNoteJob.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        at = utcnow()
        if not job or job.status != "RUNNING" or job.generation != generation or not job.lease_until or job.lease_until <= at:
            return False
        job.lease_until = at + timedelta(seconds=NOTE_LEASE_SECONDS)
        await db.commit()
        return True


def _claim(job):
    lease = ConfirmedLease.before_rpc(NOTE_LEASE_SECONDS)
    job.status, job.generation = "RUNNING", job.generation + 1
    job.lease_until = utcnow() + timedelta(seconds=NOTE_LEASE_SECONDS)
    return lease


async def dispatch(db, job):
    """Claim before commit so a separate worker cannot race the browser's credentials."""
    llm = resolve_local_byok_llm()
    if llm is None:
        await db.commit()
        return
    await require_normal(db)
    await db.flush()
    lease = _claim(job)
    await db.commit()
    factory = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    job_id, generation, workspace_id, snapshot = job.id, job.generation, job.workspace_id, job.snapshot

    async def run():
        with bind_local_byok(LocalByokBundle(llm=llm)):
            await _execute_job(factory, lease, job_id, generation, workspace_id, snapshot)

    def done(task):
        _local_jobs.pop(task, None)
        _job_stages.pop(job_id, None)
        if not task.cancelled() and task.exception() is not None:
            record_failure(FailureCode.NOTE_FAILED)

    task = asyncio.create_task(run(), context=Context())
    _local_jobs[task] = (factory, job_id, generation, note_output_language(snapshot))
    task.add_done_callback(done, context=Context())


async def _stop_note(factory, job_id, generation, language):
    _job_stages.pop(job_id, None)
    try:
        async with asyncio.timeout(2):
            async with factory() as db:
                await finish_job(db, job_id, generation, error=localized_message("note.interrupted", language))
    except Exception:
        record_failure(FailureCode.NOTE_FAILED)


async def shutdown_local_notes():
    entries = dict(_local_jobs)
    for task in entries:
        task.cancel()
    await asyncio.gather(*entries, return_exceptions=True)
    await asyncio.gather(*(_stop_note(*data) for task, data in entries.items() if task.cancelled()))


async def process_next_note_job(factory):
    async with factory() as db:
        await require_normal(db)
        job = await db.scalar(
            select(StudyNoteJob)
            .where(
                or_(
                    StudyNoteJob.status == "QUEUED",
                    (StudyNoteJob.status == "RUNNING") & (StudyNoteJob.lease_until < utcnow()),
                )
            )
            .order_by(StudyNoteJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if not job:
            return False
        if job.status == "RUNNING":
            if job.lease_until and job.lease_until > utcnow():
                return False
            job.status, job.error, job.lease_until = "FAILED", interrupted_note_error(job), None
            await db.commit()
            return True
        lease = _claim(job)
        await db.commit()
    return await _execute_job(factory, lease, job.id, job.generation, job.workspace_id, job.snapshot)


async def _load_compile_context(
    factory, job_id: int
) -> tuple[ExistingNoteContext | None, list[dict[str, Any]], str]:
    """Read prior note version and session pinned facts in a short unlocked read before LLM calls."""
    async with factory() as db:
        job = await db.get(StudyNoteJob, job_id)
        if job is None:
            return None, [], "学习笔记"
        sess = await db.scalar(
            select(StudySession).where(StudySession.id == job.session_id, StudySession.workspace_id == job.workspace_id)
        )
        fallback_title = (sess.title if sess and sess.title else "学习笔记")
        pinned = load_pinned_facts(sess.context if sess else None)
        existing_ctx: ExistingNoteContext | None = None
        if job.base_version_id:
            base = await db.scalar(
                select(StudyNoteVersion).where(
                    StudyNoteVersion.id == job.base_version_id, StudyNoteVersion.note_id == job.note_id
                )
            )
            if base is not None and base.semantic_body.strip():
                snap_sids = sorted({int(x["session_id"]) for x in (job.snapshot or []) if isinstance(x.get("session_id"), int)})
                all_ids = (
                    await db.scalars(
                        select(StudyMessage.id)
                        .join(StudySession, StudySession.id == StudyMessage.session_id)
                        .where(StudySession.workspace_id == job.workspace_id, StudyMessage.session_id.in_(snap_sids or [job.session_id]))
                    )
                ).all()
                covered = tuple(int(x) for x in (base.coverage or []) if isinstance(x, int))
                sources = tuple(dict(s) for s in (base.sources or []) if isinstance(s, dict))
                existing_ctx = ExistingNoteContext(
                    title=base.title or fallback_title,
                    body=base.semantic_body,
                    covered_message_ids=covered,
                    sources=sources,
                    is_user_edited=(base.author == "USER"),
                    session_all_message_ids=tuple(int(mid) for mid in all_ids),
                )
        return existing_ctx, pinned, fallback_title


async def _execute_job(factory, lease, job_id, generation, workspace_id, snapshot):
    billing_scope = BillingScope(workspace_id, f"note_job:{job_id}")
    language = note_output_language(snapshot)

    def _on_stage(stage: str) -> None:
        _job_stages[job_id] = stage

    async def generate_and_publish():
        error, result = None, None
        try:
            if generate_note is _ORIG_GENERATE_NOTE:
                existing_ctx, pinned_facts, fallback_title = await _load_compile_context(factory, job_id)
                result = await generate_note(
                    snapshot,
                    billing_scope=billing_scope,
                    existing_note=existing_ctx,
                    pinned_facts=pinned_facts,
                    fallback_title=fallback_title,
                    on_stage=_on_stage,
                )
            else:
                result = await generate_note(snapshot, billing_scope=billing_scope)
        except (BudgetPolicyError, OutboundPolicyError, GenerationError) as exc:
            error = str(exc)
        except Exception:
            record_failure(FailureCode.NOTE_FAILED)
            error = localized_message("note.failed", language)
        finally:
            _job_stages.pop(job_id, None)
        if lease.remaining() <= 0:
            raise LostLease
        lease.publishing = True
        async with factory() as db:
            lease.applied = await finish_job(db, job_id, generation, result, error)

    try:
        with using_language(language):
            await run_with_lease(
                generate_and_publish(),
                lambda: renew_note_job(factory, job_id, generation),
                lease,
                NOTE_HEARTBEAT_SECONDS,
            )
    except LostLease:
        return True
    except asyncio.CancelledError:
        await _stop_note(factory, job_id, generation, language)
        raise
    except Exception:
        record_failure(FailureCode.NOTE_FAILED)
        error = localized_message("note.failed", language)
        async with factory() as db:
            await finish_job(db, job_id, generation, error=error)
    return True


async def generate_cards(body, *, billing_scope=None):
    prompt = localized_message("note.cards") + "\n" + localized_message("language")
    cfg = await _resolve_note_llm_config(billing_scope)
    cfg = {**cfg, "output_limit": 4000, "thinking": "disabled"}
    result, _model = await read_json(prompt, body, CardBatch, config=cfg, billing_scope=billing_scope)
    return result.cards


async def cards_for_version(db, version_id):
    return list(
        (
            await db.scalars(
                select(StudyCard)
                .where(StudyCard.version_id == version_id, StudyCard.status != "DELETED")
                .order_by(StudyCard.id)
            )
        ).all()
    )
