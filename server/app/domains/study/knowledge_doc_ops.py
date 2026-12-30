"""Knowledge document diagnostics, retry, and delete governance ops for `STUDY_PLUGIN`."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.search_links import build_knowledge_doc_url, parse_positive_int
from app.ai.rag.knowledge_indexer import (
    delete_knowledge_document_index,
    reindex_knowledge_document,
)
from app.models import KnowledgeDocument


def _validate_doc_id(val: Any) -> int:
    parsed = parse_positive_int(val)
    if parsed is None:
        raise ValueError("document_id must be a positive integer")
    return parsed


PositiveDocId = Annotated[int, BeforeValidator(_validate_doc_id)]


class KnowledgeDocIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: PositiveDocId


def _ctx_ws(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _is_privileged(ctx: Any) -> bool:
    return bool(getattr(ctx, "is_owner", False)) or (
        str(getattr(ctx, "account_tier", "standard") or "standard").strip().lower() == "developer"
    )


async def _get_owned_doc(
    session: AsyncSession,
    workspace_id: int,
    document_id: int,
    *,
    uploaded_only: bool = False,
    for_update: bool = False,
) -> KnowledgeDocument | None:
    preds = [
        KnowledgeDocument.id == int(document_id),
        KnowledgeDocument.workspace_id == int(workspace_id),
    ]
    if uploaded_only:
        preds.append(KnowledgeDocument.source_kind == "uploaded_file")
    stmt = select(KnowledgeDocument).where(*preds)
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def get_knowledge_doc_diagnostics(
    session: AsyncSession,
    ctx: Any,
    doc_id: int,
) -> dict[str, Any] | None:
    """Return safe parsing/chunk diagnostics for any status of a workspace-owned document.

    Developer/owner callers receive extra internal debug telemetry; `standard` accounts
    only receive user-facing status, counts, and error summary.
    """
    ws_id = _ctx_ws(ctx)
    doc = await _get_owned_doc(session, ws_id, doc_id, uploaded_only=False)
    if doc is None:
        return None
    can_retry = doc.source_kind == "uploaded_file" and bool((doc.parsed_markdown or "").strip())
    is_dev = _is_privileged(ctx)
    payload: dict[str, Any] = {
        "id": int(doc.id),
        "title": doc.title,
        "file_name": doc.file_name,
        "file_suffix": doc.file_suffix,
        "source_kind": doc.source_kind,
        "mode": "diagnostics",
        "diagnostics_scope": "developer" if is_dev else "summary",
        "status": doc.status,
        "progress_pct": int(doc.progress_pct or 0),
        "page_count": int(doc.page_count or 1),
        "parent_chunk_count": int(doc.parent_chunk_count or 0),
        "child_chunk_count": int(doc.child_chunk_count or 0),
        "error_message": doc.error_message,
        "can_retry": can_retry,
        "url": build_knowledge_doc_url(doc.id),
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }
    if is_dev:
        payload["debug"] = {
            "error_code": doc.error_code,
            "active_embedding_model": doc.active_embedding_model,
            "parser_meta": dict(doc.parser_meta or {}),
            "raw_sha256": doc.raw_sha256,
            "fencing_token": doc.fencing_token,
        }
    return payload


async def retry_knowledge_doc_op(
    session: AsyncSession,
    ctx: Any,
    params: Any,
) -> dict[str, Any]:
    """Re-chunk and re-index a workspace uploaded document that already has parsed markdown."""
    args = params if isinstance(params, KnowledgeDocIdArgs) else KnowledgeDocIdArgs.model_validate(params)
    ws_id = _ctx_ws(ctx)
    doc = await _get_owned_doc(session, ws_id, args.document_id, uploaded_only=True, for_update=True)
    if doc is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "DOC_NOT_FOUND",
            "message": f"未找到可重试的知识库上传文档 #{args.document_id}。",
            "ui_navigate": "/library/materials",
        }
    if doc.status == KnowledgeDocument.STATUS_INDEXING and doc.lease_until is not None:
        lease_dt = doc.lease_until if doc.lease_until.tzinfo is not None else doc.lease_until.replace(tzinfo=timezone.utc)
        if lease_dt > datetime.now(timezone.utc):
            url = build_knowledge_doc_url(doc.id)
            return {
                "ok": False,
                "status": "error",
                "error_code": "DOC_INDEXING_IN_PROGRESS",
                "document_id": int(doc.id),
                "url": url,
                "ui_navigate": url,
                "message": f"文档《{doc.title}》正在索引中（租约未过期），请稍后再重试。",
                "suggestions": [f"可调用 get_resource('knowledge_doc', '{doc.id}?diagnostics=1') 查看进度"],
            }
    if not (doc.parsed_markdown or "").strip():
        url = build_knowledge_doc_url(doc.id)
        return {
            "ok": False,
            "status": "error",
            "error_code": "REUPLOAD_REQUIRED",
            "document_id": int(doc.id),
            "url": url,
            "ui_navigate": url,
            "message": f"文档《{doc.title}》尚未完成解析提取，请前往资料库重新上传原文件。",
            "suggestions": [url],
        }
    await reindex_knowledge_document(session, doc)
    url = build_knowledge_doc_url(doc.id)
    return {
        "ok": True,
        "id": int(doc.id),
        "title": doc.title,
        "doc_status": doc.status,
        "progress_pct": int(doc.progress_pct or 0),
        "parent_chunk_count": int(doc.parent_chunk_count or 0),
        "child_chunk_count": int(doc.child_chunk_count or 0),
        "url": url,
        "summary": f"已重跑文档《{doc.title}》切片与索引（父块 {int(doc.parent_chunk_count or 0)}，子块 {int(doc.child_chunk_count or 0)}）。",
        "client_effects": [{"type": "refresh_context"}],
    }


async def delete_knowledge_doc_op(
    session: AsyncSession,
    ctx: Any,
    params: Any,
) -> dict[str, Any]:
    """Delete an uploaded knowledge document and decrement BM25 stats inside caller transaction."""
    args = params if isinstance(params, KnowledgeDocIdArgs) else KnowledgeDocIdArgs.model_validate(params)
    ws_id = _ctx_ws(ctx)
    doc = await _get_owned_doc(session, ws_id, args.document_id, uploaded_only=True, for_update=True)
    if doc is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "DOC_NOT_FOUND",
            "message": f"未找到可删除的知识库上传文档 #{args.document_id}。",
        }
    doc_title = doc.title
    doc_id = int(doc.id)
    await delete_knowledge_document_index(session, doc)
    return {
        "ok": True,
        "deleted": True,
        "id": doc_id,
        "title": doc_title,
        "undo_supported": False,
        "target_ref": f"knowledge_doc:{doc_id}",
        "before": {"document_id": doc_id, "title": doc_title},
        "after": {"deleted": True},
        "summary": f"已删除知识库文档《{doc_title}》及其检索索引。",
        "client_effects": [{"type": "refresh_context"}],
    }


async def prepare_knowledge_doc_proposal(
    session: AsyncSession,
    ctx: Any,
    op_name: str,
    dumped_params: dict[str, Any],
) -> dict[str, Any] | None:
    """Validate ownership before creating a T2 HITL approval card for document deletion."""
    if op_name != "delete":
        return None
    ws_id = _ctx_ws(ctx)
    did = parse_positive_int(dumped_params.get("document_id"))
    if did is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "INVALID_DOCUMENT_ID",
            "message": "文档 ID 无效，未创建删除审批。",
        }
    doc = await _get_owned_doc(session, ws_id, did, uploaded_only=True)
    if doc is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "DOC_NOT_FOUND",
            "message": f"未找到可删除的知识库上传文档 #{did}，未创建删除审批。",
        }
    return {
        "title": f"确认删除知识库文档《{doc.title[:60]}》",
        "summary": "批准后将永久删除该上传文档及其所有父子切片与检索索引，操作不可撤销。",
        "diff_fields": [
            {"label": "文档标题", "before": doc.title, "after": "永久删除（不可撤销）"},
            {
                "label": "文件名 / 状态 / 切片",
                "before": f"{doc.file_name} · {doc.status} · 父块 {int(doc.parent_chunk_count or 0)} / 子块 {int(doc.child_chunk_count or 0)}",
                "after": "已移除",
            },
        ],
    }


__all__ = [
    "KnowledgeDocIdArgs",
    "delete_knowledge_doc_op",
    "get_knowledge_doc_diagnostics",
    "prepare_knowledge_doc_proposal",
    "retry_knowledge_doc_op",
]
