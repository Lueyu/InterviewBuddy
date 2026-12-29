"""Cloud background executor for pure-concept / Knowledge-Library curriculum authoring (`concept_cloud`).

Strictly handles zero-local-repo lessons backed by workspace `retrieve_library_hybrid` chunks
and `AgentAdapter` (never fetches remote Git repos on mainland ECS).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any

from codekit.curriculum_author_engine import AuthorLlmReply, author_curriculum_lesson
from codekit.curriculum_html_author import author_html_explorable_lesson
from fastapi import HTTPException
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.ai.rag.pipeline import retrieve_library_hybrid
from app import db as _app_db
from app.domains.study.curriculum.author_events import publish_author_task_event, serialize_author_task
from app.models import Workspace
from app.models.curriculum_author import CurriculumAuthorTask

logger = logging.getLogger(__name__)
_RUNNING_CLOUD_TASKS: dict[int, asyncio.Task[Any]] = {}
_PENDING_CLOUD_TASKS_KEY = "_ib_pending_cloud_author_tasks"
_CLOUD_HOOKS_INSTALLED_KEY = "_ib_cloud_author_hooks_installed"


def _on_sync_after_commit(sync_sess: Any) -> None:
    if sync_sess.in_nested_transaction():
        return
    pending = sync_sess.info.pop(_PENDING_CLOUD_TASKS_KEY, None)
    if not pending:
        return
    for item in pending:
        schedule_cloud_concept_task(
            item["task_id"],
            item["workspace_id"],
            existing_lesson=item.get("existing_lesson"),
        )


def _on_sync_after_rollback(sync_sess: Any) -> None:
    sync_sess.info.pop(_PENDING_CLOUD_TASKS_KEY, None)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _make_adapter_llm_caller(
    adapter: AgentAdapter,
    cfg: dict[str, Any],
    *,
    workspace_id: int,
    task_id: int,
) -> Any:
    cache_key = f"ib_cur_author_ws{workspace_id}_t{task_id}"

    async def _call(messages: list[dict[str, Any]], max_tokens: int) -> AuthorLlmReply:
        res = await adapter.complete(
            messages,
            cfg=cfg,
            timeout=180.0,
            max_tokens=max_tokens,
            cache_prefix=True,
            prompt_cache_key=cache_key,
            billing_scope=BillingScope(workspace_id, f"curriculum_author:{task_id}", account_id=cfg.get("account_id")),
        )
        usage = res.usage or {}
        toks = int(usage.get("total_tokens") or 0)
        if toks <= 0:
            toks = int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
        if not res.ok:
            err_txt = str((res.error or {}).get("message") or res.error or "LLM call failed")
            return AuthorLlmReply(ok=False, error=err_txt[:300], tokens_used=toks, model=str(res.meta.get("model") or cfg.get("model") or ""))
        return AuthorLlmReply(
            ok=True,
            content=str(res.content or ""),
            tokens_used=toks,
            model=str(res.meta.get("model") or cfg.get("model") or ""),
        )

    return _call


async def execute_cloud_concept_task(
    task_id: int,
    workspace_id: int,
    *,
    existing_lesson: dict[str, Any] | None = None,
    llm_config_override: dict[str, Any] | None = None,
    llm_caller_override: Any | None = None,
) -> dict[str, Any]:
    """Run one `concept_cloud` curriculum authoring task end-to-end and persist via `submit_author_artifact`."""
    from app.domains.study.curriculum.author_service import (
        record_author_progress,
        submit_author_artifact,
    )

    async with _app_db.SessionLocal() as db:
        task = await db.scalar(
            select(CurriculumAuthorTask).where(
                CurriculumAuthorTask.id == task_id,
                CurriculumAuthorTask.workspace_id == workspace_id,
            )
        )
        ws = await db.get(Workspace, workspace_id)
        if task is None or ws is None:
            return {"ok": False, "error": "TASK_NOT_FOUND"}
        if task.status == CurriculumAuthorTask.STATUS_CANCELLED:
            return {"ok": False, "error": "CANCELLED"}

        task.status = CurriculumAuthorTask.STATUS_RUNNING
        task.started_at = task.started_at or _utcnow()
        task.claimed_by = "cloud_concept"
        await db.commit()
        publish_author_task_event(task_id, "progress", serialize_author_task(task))

        # Retrieve workspace library evidence chunks via hybrid RAG (`sources` + `linked_context`)
        chunks: list[dict[str, Any]] = []
        try:
            rag_res = await retrieve_library_hybrid(
                db,
                workspace_id,
                f"{task.topic} {task.user_instructions}".strip(),
                limit=14,
            )
            raw_items = list(rag_res.get("sources") or rag_res.get("hits") or []) + list(
                rag_res.get("linked_context") or []
            )
            for hit in raw_items:
                if not isinstance(hit, dict):
                    continue
                if str(hit.get("kind") or "") == "library_summary":
                    continue
                payload_val = hit.get("payload")
                if isinstance(payload_val, dict):
                    excerpt_txt = str(
                        payload_val.get("text")
                        or payload_val.get("excerpt")
                        or payload_val.get("content")
                        or payload_val.get("summary")
                        or ""
                    )
                else:
                    excerpt_txt = str(
                        hit.get("text")
                        or hit.get("excerpt")
                        or hit.get("summary")
                        or payload_val
                        or ""
                    )
                if not excerpt_txt.strip():
                    continue
                chunks.append({
                    "title": str(hit.get("title") or hit.get("label") or hit.get("entity_kind") or "")[:160],
                    "section_path": str(
                        hit.get("section_path")
                        or hit.get("source_ref")
                        or hit.get("provenance")
                        or hit.get("relation")
                        or ""
                    )[:160],
                    "source_kind": str(hit.get("source_kind") or hit.get("kind") or hit.get("entity_kind") or ""),
                    "excerpt": excerpt_txt[:1200],
                })
                if len(chunks) >= 14:
                    break
        except Exception as exc:
            logger.warning("concept_cloud RAG retrieval failed task=%s: %s", task_id, type(exc).__name__)

        llm_caller = llm_caller_override
        if llm_caller is None:
            adapter = AgentAdapter()
            cfg = (
                dict(llm_config_override)
                if llm_config_override is not None
                else await adapter._effective_for_workspace(workspace_id, session=db)
            )
            if cfg and cfg.get("provider") and cfg.get("api_key") and cfg.get("base_url"):
                llm_caller = _make_adapter_llm_caller(adapter, cfg, workspace_id=workspace_id, task_id=task_id)

        task_snapshot = {
            "mode": "concept_cloud" if existing_lesson is None else "update",
            "content_format": getattr(task, "content_format", "markdown") or "markdown",
            "topic": task.topic,
            "external_key": task.external_key,
            "domain_id": task.domain_id,
            "topic_id": task.topic_id,
            "order_no": task.order_no,
            "source_repo": task.source_repo,
            "user_instructions": task.user_instructions,
            "personalization_packet": dict(task.personalization_snapshot_json or {}),
        }

    async def _on_progress(stage: str, msg: str, pct: int, extra: dict[str, Any]) -> None:
        async with _app_db.SessionLocal() as pdb:
            await record_author_progress(
                pdb, workspace_id, task_id, stage=stage, message=msg, progress_pct=pct, extra=extra
            )

    try:
        eff_mode = "update" if task_snapshot["mode"] == "update" else "concept_cloud"
        if task_snapshot["content_format"] == "html_explorable":
            engine_res = await author_html_explorable_lesson(
                llm_caller=llm_caller,
                mode=eff_mode,
                topic=task_snapshot["topic"],
                external_key=task_snapshot["external_key"],
                domain_id=task_snapshot["domain_id"],
                topic_id=task_snapshot["topic_id"],
                order_no=task_snapshot["order_no"],
                source_repo=task_snapshot["source_repo"],
                repo_root=None,
                library_chunks=chunks,
                personalization_packet=task_snapshot["personalization_packet"],
                existing_lesson=existing_lesson,
                user_instructions=task_snapshot["user_instructions"],
                source_disclosure_allowed=True,
                progress_cb=_on_progress,
            )
        else:
            engine_res = await author_curriculum_lesson(
                llm_caller=llm_caller,
                mode=eff_mode,
                topic=task_snapshot["topic"],
                external_key=task_snapshot["external_key"],
                domain_id=task_snapshot["domain_id"],
                topic_id=task_snapshot["topic_id"],
                order_no=task_snapshot["order_no"],
                source_repo=task_snapshot["source_repo"],
                repo_root=None,
                library_chunks=chunks,
                personalization_packet=task_snapshot["personalization_packet"],
                existing_lesson=existing_lesson,
                user_instructions=task_snapshot["user_instructions"],
                source_disclosure_allowed=True,
                progress_cb=_on_progress,
            )
    except Exception as exc:
        logger.exception("concept_cloud authoring failed task=%s", task_id)
        engine_res = {
            "ok": False,
            "generation_mode": "real_llm",
            "error": f"{type(exc).__name__}: {str(exc)[:260]}",
            "lesson": None,
            "validation": {"ok": False, "errors": [str(exc)[:260]]},
            "stale_memory_proposals": [],
            "telemetry": {},
        }

    async with _app_db.SessionLocal() as fdb:
        ws_end = await fdb.get(Workspace, workspace_id)
        if engine_res.get("ok") and isinstance(engine_res.get("lesson"), dict) and ws_end is not None:
            try:
                return await submit_author_artifact(
                    fdb,
                    ws_end,
                    task_id,
                    lesson_payload=engine_res["lesson"],
                    stale_memory_proposals=engine_res.get("stale_memory_proposals") or [],
                    telemetry={
                        **(engine_res.get("telemetry") or {}),
                        "generation_mode": engine_res.get("generation_mode", "real_llm"),
                    },
                    submitted_by="cloud_concept",
                    validation_mode="concept_lesson",
                )
            except HTTPException as exc:
                if exc.status_code == 409:
                    return {"ok": False, "error": "CANCELLED_OR_TERMINAL"}
                raise
        task_end = await fdb.scalar(
            select(CurriculumAuthorTask).where(
                CurriculumAuthorTask.id == task_id,
                CurriculumAuthorTask.workspace_id == workspace_id,
            )
        )
        if task_end is not None and task_end.status not in CurriculumAuthorTask.TERMINAL_STATUSES:
            task_end.status = CurriculumAuthorTask.STATUS_FAILED
            task_end.error_code = (
                "DEGRADED_NO_LLM" if engine_res.get("generation_mode") == "degraded_no_llm" else "AUTHOR_FAILED"
            )
            task_end.error_message = str(engine_res.get("error") or "Curriculum authoring failed")[:1000]
            task_end.validation_json = engine_res.get("validation")
            task_end.result_json = {"telemetry": engine_res.get("telemetry") or {}, "generation_mode": engine_res.get("generation_mode")}
            task_end.finished_at = _utcnow()
            await fdb.commit()
            publish_author_task_event(task_id, "failed", serialize_author_task(task_end))
        return {"ok": False, "error": engine_res.get("error"), "generation_mode": engine_res.get("generation_mode")}


def schedule_cloud_concept_task(
    task_id: int,
    workspace_id: int,
    *,
    existing_lesson: dict[str, Any] | None = None,
) -> None:
    """Spawn background asyncio task for `concept_cloud` authoring."""
    async def _runner() -> None:
        try:
            await execute_cloud_concept_task(task_id, workspace_id, existing_lesson=existing_lesson)
        finally:
            _RUNNING_CLOUD_TASKS.pop(task_id, None)

    _RUNNING_CLOUD_TASKS[task_id] = asyncio.create_task(_runner(), name=f"curriculum-cloud-{task_id}")


def schedule_cloud_concept_task_after_commit(
    db: AsyncSession,
    task_id: int,
    workspace_id: int,
    *,
    existing_lesson: dict[str, Any] | None = None,
) -> None:
    """Defer `cloud_concept` background execution until the outermost DB transaction commits.

    SQLAlchemy 2.0 fires `after_commit` on SAVEPOINT release (`in_nested_transaction() == True`);
    ignoring nested commits prevents the background worker from querying an uncommitted row.
    """
    sync_sess = getattr(db, "sync_session", None)
    if sync_sess is None or not sync_sess.in_transaction():
        schedule_cloud_concept_task(task_id, workspace_id, existing_lesson=existing_lesson)
        return
    if not sync_sess.info.get(_CLOUD_HOOKS_INSTALLED_KEY):
        event.listen(sync_sess, "after_commit", _on_sync_after_commit)
        event.listen(sync_sess, "after_rollback", _on_sync_after_rollback)
        sync_sess.info[_CLOUD_HOOKS_INSTALLED_KEY] = True
    pending = sync_sess.info.setdefault(_PENDING_CLOUD_TASKS_KEY, [])
    pending.append({
        "task_id": task_id,
        "workspace_id": workspace_id,
        "existing_lesson": existing_lesson,
    })


__all__ = [
    "execute_cloud_concept_task",
    "schedule_cloud_concept_task",
    "schedule_cloud_concept_task_after_commit",
]
