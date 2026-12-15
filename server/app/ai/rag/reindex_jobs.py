"""Non-blocking workspace background reindex coordinator for local RAG embedding model updates."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import threading
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as _db_mod
from app.ai.rag.knowledge_indexer.chunk_builder import build_small_to_big_chunks
from app.ai.rag.knowledge_indexer.store import reindex_knowledge_document
from app.ai.rag.knowledge_indexer.tokenizer import _ACTIVE_BG_TASKS
from app.ai.rag.providers.registry import get_optional_embedding_provider
from app.models import KnowledgeDocument

log = logging.getLogger(__name__)

_MAX_CONSECUTIVE_REINDEX_FAILURES = 3

_REINDEX_LOCK = threading.Lock()
_REINDEX_STATUS: dict[int, dict[str, Any]] = {}
_REINDEX_TASKS: dict[int, asyncio.Task[Any]] = {}
_REINDEX_GENERATION: dict[int, int] = {}


def idle_reindex_status() -> dict[str, Any]:
    return {
        "running": False,
        "total": 0,
        "done": 0,
        "failed": 0,
        "target_model": None,
        "error": None,
        "started_at": None,
        "finished_at": None,
    }


def get_reindex_status(workspace_id: int) -> dict[str, Any]:
    with _REINDEX_LOCK:
        cur = _REINDEX_STATUS.get(workspace_id)
        return dict(cur) if cur is not None else idle_reindex_status()


def cancel_workspace_reindex(workspace_id: int, *, clear_status: bool = False) -> None:
    with _REINDEX_LOCK:
        _REINDEX_GENERATION[workspace_id] = _REINDEX_GENERATION.get(workspace_id, 0) + 1
        task = _REINDEX_TASKS.pop(workspace_id, None)
        if clear_status:
            _REINDEX_STATUS.pop(workspace_id, None)
        else:
            cur = _REINDEX_STATUS.get(workspace_id)
            if cur is not None and cur.get("running"):
                cur["running"] = False
                cur["finished_at"] = datetime.now(timezone.utc).isoformat()
    if task is not None and not task.done():
        task.cancel()


async def workspace_doc_counts(
    session: AsyncSession, workspace_id: int, target_embed_model: str | None
) -> tuple[int, list[int]]:
    ws_filter = or_(
        KnowledgeDocument.workspace_id == workspace_id,
        KnowledgeDocument.workspace_id.is_(None),
    )
    rows = (
        await session.execute(
            select(
                KnowledgeDocument.id,
                KnowledgeDocument.active_embedding_model,
                KnowledgeDocument.parsed_markdown,
            )
            .where(
                ws_filter,
                KnowledgeDocument.status == KnowledgeDocument.STATUS_READY,
            )
            .order_by(KnowledgeDocument.id.asc())
        )
    ).all()
    total_ready = 0
    stale_ids: list[int] = []
    for doc_id, active_model, markdown in rows:
        if not (markdown or "").strip():
            continue
        total_ready += 1
        if target_embed_model and (active_model or "") != target_embed_model:
            stale_ids.append(int(doc_id))
    return total_ready, stale_ids


async def _run_workspace_reindex(
    workspace_id: int,
    generation: int,
    target_model: str,
    doc_ids: list[int],
) -> None:
    consecutive_failures = 0
    try:
        for doc_id in doc_ids:
            with _REINDEX_LOCK:
                if _REINDEX_GENERATION.get(workspace_id) != generation:
                    return
            embedder = get_optional_embedding_provider()
            if embedder is None or embedder.model_id != target_model:
                with _REINDEX_LOCK:
                    cur = _REINDEX_STATUS.get(workspace_id)
                    if cur is not None and _REINDEX_GENERATION.get(workspace_id) == generation:
                        cur["running"] = False
                        cur["finished_at"] = datetime.now(timezone.utc).isoformat()
                return

            async with _db_mod.SessionLocal() as read_session:
                doc = await read_session.get(KnowledgeDocument, int(doc_id))
                if (
                    doc is None
                    or doc.status != KnowledgeDocument.STATUS_READY
                    or not (doc.parsed_markdown or "").strip()
                    or (doc.active_embedding_model or "") == target_model
                ):
                    with _REINDEX_LOCK:
                        cur = _REINDEX_STATUS.get(workspace_id)
                        if cur is not None and _REINDEX_GENERATION.get(workspace_id) == generation:
                            cur["done"] = int(cur.get("done", 0)) + 1
                    continue
                doc_title = doc.title
                doc_markdown = doc.parsed_markdown

            try:
                parents, children = build_small_to_big_chunks(
                    doc_title=doc_title,
                    markdown_text=doc_markdown,
                )
                vectors = (
                    await embedder.embed_documents([c.chunk_text for c in children])
                    if children
                    else []
                )
                async with _db_mod.SessionLocal() as write_session:
                    fresh = await write_session.get(KnowledgeDocument, int(doc_id))
                    if fresh is not None and fresh.status == KnowledgeDocument.STATUS_READY:
                        await reindex_knowledge_document(
                            write_session,
                            fresh,
                            precomputed_chunks=(parents, children),
                            precomputed_vectors=vectors,
                            precomputed_model_id=target_model,
                        )
                        await write_session.commit()
                consecutive_failures = 0
                with _REINDEX_LOCK:
                    cur = _REINDEX_STATUS.get(workspace_id)
                    if cur is not None and _REINDEX_GENERATION.get(workspace_id) == generation:
                        cur["done"] = int(cur.get("done", 0)) + 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                consecutive_failures += 1
                log.warning("rag_bg_reindex_doc_failed doc_id=%s err=%s", doc_id, type(exc).__name__)
                with _REINDEX_LOCK:
                    cur = _REINDEX_STATUS.get(workspace_id)
                    if cur is not None and _REINDEX_GENERATION.get(workspace_id) == generation:
                        cur["failed"] = int(cur.get("failed", 0)) + 1
                        cur["error"] = "部分资料后台整理未完成，请检查密钥余额或网络后重试。"
                if consecutive_failures >= _MAX_CONSECUTIVE_REINDEX_FAILURES:
                    break
    except asyncio.CancelledError:
        return
    finally:
        with _REINDEX_LOCK:
            if _REINDEX_GENERATION.get(workspace_id) == generation:
                cur = _REINDEX_STATUS.get(workspace_id)
                if cur is not None:
                    cur["running"] = False
                    cur["finished_at"] = datetime.now(timezone.utc).isoformat()
                _REINDEX_TASKS.pop(workspace_id, None)


def spawn_workspace_reindex(
    workspace_id: int,
    target_model: str,
    doc_ids: list[int],
) -> dict[str, Any]:
    cancel_workspace_reindex(workspace_id)
    if not doc_ids:
        return get_reindex_status(workspace_id)
    now_iso = datetime.now(timezone.utc).isoformat()
    with _REINDEX_LOCK:
        gen = _REINDEX_GENERATION.get(workspace_id, 0) + 1
        _REINDEX_GENERATION[workspace_id] = gen
        status = {
            "running": True,
            "total": len(doc_ids),
            "done": 0,
            "failed": 0,
            "target_model": target_model,
            "error": None,
            "started_at": now_iso,
            "finished_at": None,
        }
        _REINDEX_STATUS[workspace_id] = status
    task = asyncio.create_task(_run_workspace_reindex(workspace_id, gen, target_model, list(doc_ids)))
    _ACTIVE_BG_TASKS.add(task)
    task.add_done_callback(_ACTIVE_BG_TASKS.discard)
    with _REINDEX_LOCK:
        _REINDEX_TASKS[workspace_id] = task
        return dict(_REINDEX_STATUS[workspace_id])
