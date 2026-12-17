"""Multi-Format Knowledge Base & Role-Split Developer RAG Diagnostics API (`/api/v1/knowledge/*`)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace, require_auth, require_developer_workspace
from app.db import get_session
from app.models import KnowledgeDocument, KnowledgeParentChunk, SearchChunk, Workspace
from app.ai.rag import RetrievalMode, retrieve_knowledge_v2
from app.ai.rag.knowledge_indexer import (
    create_pending_knowledge_document,
    delete_knowledge_document_index,
    ingest_knowledge_document_bytes,
    reindex_knowledge_document,
    spawn_knowledge_ingest_task,
)
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.documents.markdown import extract_outline_from_markdown, strip_internal_locators
from app.platform.documents.policy import KNOWLEDGE_POLICY, KNOWLEDGE_SUFFIXES
from app.platform.runtime.storage_quota import StorageQuotaExceededError, enforce_storage_quota

router = APIRouter(prefix="/knowledge", tags=["knowledge"])

MAX_FILES_PER_UPLOAD = 12


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _human_format_label(suffix: str) -> str:
    s = (suffix or "").lower()
    if s == ".pdf":
        return "PDF 文档"
    if s in {".pptx", ".ppt"}:
        return "演示文稿"
    if s in {".docx", ".doc"}:
        return "Word 文档"
    if s in {".xlsx", ".xls", ".csv", ".tsv"}:
        return "数据表格"
    if s in {".md", ".markdown", ".txt", ".rst"}:
        return "技术笔记"
    if s in {".html", ".htm", ".epub"}:
        return "网页/电子书"
    if s == ".ipynb":
        return "Jupyter Notebook"
    if s == ".zip":
        return "压缩资料包"
    if s in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}:
        return "图片扫描件"
    return "源码与配置"


def _serialize_document_row(doc: KnowledgeDocument, *, include_debug: bool) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": doc.id,
        "title": doc.title,
        "file_name": doc.file_name,
        "file_suffix": doc.file_suffix,
        "format_label": _human_format_label(doc.file_suffix),
        "file_size_bytes": doc.file_size_bytes,
        "page_count": doc.page_count,
        "status": doc.status,
        "progress_pct": doc.progress_pct,
        "error_message": doc.error_message,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }
    if include_debug:
        item["_debug"] = {
            "raw_sha256": doc.raw_sha256,
            "error_code": doc.error_code,
            "parser_meta": doc.parser_meta or {},
            "active_embedding_model": doc.active_embedding_model,
            "parent_chunk_count": doc.parent_chunk_count,
            "child_chunk_count": doc.child_chunk_count,
            "fencing_token": doc.fencing_token,
        }
    return item


class ConversationTurnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"] = "user"
    content: str = Field(min_length=1, max_length=2000)


class SandboxQueryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=600)
    history: list[ConversationTurnIn] = Field(default_factory=list, max_length=8)
    document_id: int | None = Field(default=None, gt=0)
    mode: RetrievalMode = "hybrid_rrf_rerank"
    top_k: int = Field(default=6, ge=1, le=20)


@router.get("/documents")
async def list_knowledge_documents(
    response: Response,
    q: str = Query(default="", max_length=200),
    suffix: str = Query(default="", max_length=24),
    status: str = Query(default="", max_length=24),
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)
    include_debug = principal.can_view_developer_diagnostics(ws.id)
    stmt = (
        select(KnowledgeDocument)
        .where(
            KnowledgeDocument.workspace_id == ws.id,
            KnowledgeDocument.source_kind == "uploaded_file",
        )
        .order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id.desc())
    )
    if q.strip():
        term = q.strip()
        stmt = stmt.where(
            or_(
                KnowledgeDocument.title.icontains(term, autoescape=True),
                KnowledgeDocument.file_name.icontains(term, autoescape=True),
            )
        )
    if suffix.strip():
        norm_ext = suffix.strip().lower()
        if not norm_ext.startswith("."):
            norm_ext = "." + norm_ext
        stmt = stmt.where(KnowledgeDocument.file_suffix == norm_ext)
    if status.strip():
        stmt = stmt.where(KnowledgeDocument.status == status.strip().upper())

    rows = (await session.scalars(stmt.limit(200))).all()
    count_rows = (
        await session.execute(
            select(KnowledgeDocument.source_kind, func.count(KnowledgeDocument.id))
            .where(
                KnowledgeDocument.workspace_id == ws.id,
                KnowledgeDocument.status == KnowledgeDocument.STATUS_READY,
            )
            .group_by(KnowledgeDocument.source_kind)
        )
    ).all()
    counts_by_kind = {str(sk): int(cnt or 0) for sk, cnt in count_rows}
    return {
        "items": [_serialize_document_row(r, include_debug=include_debug) for r in rows],
        "indexed_counts_by_kind": {
            "uploaded_file": counts_by_kind.get("uploaded_file", 0),
            "library_note": counts_by_kind.get("library_note", 0),
            "library_question": counts_by_kind.get("library_question", 0),
            "library_interview_set": counts_by_kind.get("library_interview_set", 0),
            "project_dossier": counts_by_kind.get("project_dossier", 0),
            "jd_source": counts_by_kind.get("jd_source", 0),
        },
        "supported_suffixes": sorted(s for s in KNOWLEDGE_SUFFIXES if s),
        "max_file_bytes": KNOWLEDGE_POLICY.input_bytes,
    }


@router.get("/summary")
async def get_knowledge_index_summary(
    response: Response,
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)
    _ = principal
    count_rows = (
        await session.execute(
            select(KnowledgeDocument.source_kind, func.count(KnowledgeDocument.id))
            .where(
                KnowledgeDocument.workspace_id == ws.id,
                KnowledgeDocument.status == KnowledgeDocument.STATUS_READY,
            )
            .group_by(KnowledgeDocument.source_kind)
        )
    ).all()
    raw = {str(sk): int(cnt or 0) for sk, cnt in count_rows}
    by_kind = {
        "uploaded_file": raw.get("uploaded_file", 0),
        "library_note": raw.get("library_note", 0),
        "library_question": raw.get("library_question", 0),
        "library_interview_set": raw.get("library_interview_set", 0),
        "project_dossier": raw.get("project_dossier", 0),
        "jd_source": raw.get("jd_source", 0),
    }
    return {"counts_by_kind": by_kind, "total_ready": sum(by_kind.values())}


@router.post("/documents", status_code=201)
async def upload_knowledge_documents(
    response: Response,
    files: list[UploadFile] = File(...),
    sync: bool = Query(default=False),
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)

    if not files:
        raise HTTPException(status_code=422, detail="请至少选择一个要导入的文件。")
    if len(files) > MAX_FILES_PER_UPLOAD:
        raise HTTPException(status_code=422, detail=f"单次最多同时导入 {MAX_FILES_PER_UPLOAD} 个文件。")

    include_debug = principal.can_view_developer_diagnostics(ws.id)
    buffered_files: list[tuple[str, bytes]] = []
    for upload in files:
        fname = Path(upload.filename or "document.md").name
        ext = Path(fname).suffix.lower() or ".md"
        if ext not in KNOWLEDGE_SUFFIXES:
            raise HTTPException(status_code=422, detail=f"暂不支持的文件格式：{ext}")
        raw = await upload.read(KNOWLEDGE_POLICY.input_bytes + 1)
        if not raw:
            raise HTTPException(status_code=422, detail=f"文件 {fname} 内容为空。")
        if len(raw) > KNOWLEDGE_POLICY.input_bytes:
            raise HTTPException(status_code=413, detail=f"文件 {fname} 超过 50 MB 大小上限。")
        buffered_files.append((fname, raw))

    total_incoming_bytes = sum(len(raw) for _, raw in buffered_files)
    try:
        await enforce_storage_quota(session, ws.id, incoming_bytes=total_incoming_bytes)
    except StorageQuotaExceededError as exc:
        raise HTTPException(status_code=413, detail=exc.to_detail()) from None

    created_rows: list[KnowledgeDocument] = []
    pending_jobs: list[tuple[int, bytes, int]] = []

    for fname, raw in buffered_files:
        if sync:
            doc = await ingest_knowledge_document_bytes(
                session,
                workspace_id=ws.id,
                file_name=fname,
                raw_bytes=raw,
            )
            created_rows.append(doc)
        else:
            doc = await create_pending_knowledge_document(
                session,
                workspace_id=ws.id,
                file_name=fname,
                raw_bytes=raw,
            )
            created_rows.append(doc)
            pending_jobs.append((doc.id, raw, doc.fencing_token))

    if pending_jobs:
        await session.commit()
        for d in created_rows:
            await session.refresh(d)
        for doc_id, raw, f_tok in pending_jobs:
            spawn_knowledge_ingest_task(doc_id, raw, f_tok)

    return {"items": [_serialize_document_row(d, include_debug=include_debug) for d in created_rows]}


async def _get_owned_uploaded_doc(session: AsyncSession, workspace_id: int, document_id: int) -> KnowledgeDocument:
    doc = await session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.workspace_id == workspace_id,
            KnowledgeDocument.source_kind == "uploaded_file",
        )
    )
    if doc is None:
        raise HTTPException(status_code=404, detail="未找到该知识库文档。")
    return doc


@router.get("/documents/{document_id}")
async def get_knowledge_document_detail(
    document_id: int,
    response: Response,
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)
    include_debug = principal.can_view_developer_diagnostics(ws.id)
    doc = await _get_owned_uploaded_doc(session, ws.id, document_id)
    outline = doc.outline_json if isinstance(doc.outline_json, list) and doc.outline_json else extract_outline_from_markdown(doc.parsed_markdown)
    payload = _serialize_document_row(doc, include_debug=include_debug)
    payload["outline"] = outline
    payload["clean_markdown"] = strip_internal_locators(doc.parsed_markdown or "")
    return payload


@router.post("/documents/{document_id}/retry")
async def retry_knowledge_document_index(
    document_id: int,
    response: Response,
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)
    include_debug = principal.can_view_developer_diagnostics(ws.id)
    doc = await _get_owned_uploaded_doc(session, ws.id, document_id)
    if not (doc.parsed_markdown or "").strip():
        raise HTTPException(status_code=409, detail="该文档尚未完成解析提取，请重新上传原文件。")
    await reindex_knowledge_document(session, doc)
    await session.commit()
    await session.refresh(doc)
    return _serialize_document_row(doc, include_debug=include_debug)


@router.delete("/documents/{document_id}")
async def remove_knowledge_document(
    document_id: int,
    response: Response,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)
    doc = await _get_owned_uploaded_doc(session, ws.id, document_id)
    await delete_knowledge_document_index(session, doc)
    await session.commit()
    return {"deleted": True, "id": document_id}


@router.get("/documents/{document_id}/diagnostics")
async def get_knowledge_document_diagnostics(
    document_id: int,
    response: Response,
    ws: Workspace = Depends(require_developer_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Developer-only Small-to-Big chunk & parser telemetry inspector."""
    _no_store(response)
    doc = await _get_owned_uploaded_doc(session, ws.id, document_id)
    parents = (
        await session.scalars(
            select(KnowledgeParentChunk)
            .where(KnowledgeParentChunk.document_id == doc.id)
            .order_by(KnowledgeParentChunk.parent_index.asc())
        )
    ).all()
    children = (
        await session.scalars(
            select(SearchChunk)
            .where(SearchChunk.document_id == doc.id)
            .order_by(SearchChunk.chunk_index.asc())
        )
    ).all()
    return {
        "document": _serialize_document_row(doc, include_debug=True),
        "parent_chunks": [
            {
                "id": p.id,
                "parent_index": p.parent_index,
                "section_path": p.section_path,
                "locator_label": p.locator_label,
                "char_count": p.char_count,
                "body_markdown": strip_internal_locators(p.body_markdown),
            }
            for p in parents
        ],
        "child_chunks": [
            {
                "id": c.id,
                "chunk_index": c.chunk_index,
                "parent_chunk_id": c.parent_chunk_id,
                "parent_index": (c.meta or {}).get("parent_index"),
                "locator_label": c.locator_label,
                "contextual_header": c.contextual_header,
                "doc_len": c.doc_len,
                "unique_terms": len(c.token_freq or {}),
                "embedding_model": c.embedding_model,
                "chunk_text": strip_internal_locators(c.chunk_text),
            }
            for c in children
        ],
    }


@router.post("/sandbox-query")
async def post_developer_rag_sandbox_query(
    body: SandboxQueryBody,
    response: Response,
    ws: Workspace = Depends(require_developer_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Developer-only live 4-stage RAG debugger returning full BM25 IDF, HNSW cosine, RRF & CE telemetry."""
    _no_store(response)
    if body.document_id is not None:
        await _get_owned_uploaded_doc(session, ws.id, body.document_id)
    return await retrieve_knowledge_v2(
        session,
        workspace_id=ws.id,
        query=body.query,
        prior_turns=[t.model_dump() for t in body.history],
        include_public=False,
        include_debug=True,
        document_id=body.document_id,
        mode=body.mode,
        top_k_docs=body.top_k,
    )
