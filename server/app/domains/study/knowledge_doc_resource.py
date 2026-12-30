"""Agentic document exploration ResourceKind (`knowledge_doc`) for STUDY_PLUGIN.

Provides progressive disclosure over uploaded Knowledge Base documents (PDF, DOCX, PPTX,
XLSX, Markdown, VLM-extracted scans) through the existing constant `query_resources` and
`get_resource` tools without expanding Tier-A tool schemas:
- `query_resources(kind="knowledge_doc", filters={"query": ..., "grep": ...})`
- `get_resource(kind="knowledge_doc", id="<doc_id>")` -> outline TOC + parent section index
- `get_resource(kind="knowledge_doc", id="<doc_id>#p0" | "<doc_id>#p1-p3" | "<doc_id>#<section>")` -> bounded section read
- `get_resource(kind="knowledge_doc", id="<doc_id>?grep=<keyword>")` -> in-document grep with snippets
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs

from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeDocument, KnowledgeParentChunk
from app.platform.documents.markdown import strip_internal_locators
from app.platform.workspace.visibility import is_shared_public_bank_allowed

MAX_PARENTS_PER_READ = 3
MAX_SECTION_BODY_CHARS = 8_000
MAX_GREP_MATCHES = 12
_INT64_MAX = (1 << 63) - 1
_MAX_PARENT_INDEX = 100_000
_PARENT_RANGE_RE = re.compile(r"^p(\d+)(?:\s*[-:]\s*p?(\d+))?$", re.IGNORECASE)


class KnowledgeDocItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    file_name: str
    file_suffix: str
    source_kind: str
    page_count: int
    parent_chunk_count: int
    status: str
    outline_preview: list[str] = []
    updated_at: str | None = None


def _ctx_ws(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _doc_visibility_pred(workspace_id: int, *, include_public: bool = False) -> Any:
    if include_public:
        return or_(KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.workspace_id.is_(None))
    return KnowledgeDocument.workspace_id == workspace_id


def _parse_positive_int64(raw: Any) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if s.isascii() and s.isdigit():
            val = int(s)
        else:
            return None
    else:
        return None
    return val if 1 <= val <= _INT64_MAX else None


def _outline_preview(outline_json: Any, limit: int = 8) -> list[str]:
    if not isinstance(outline_json, list):
        return []
    out: list[str] = []
    for entry in outline_json:
        if isinstance(entry, dict):
            title = str(entry.get("title") or entry.get("heading") or "").strip()
            loc = str(entry.get("locator_label") or "").strip()
            if title:
                out.append(f"{title} ({loc})" if loc else title)
        elif isinstance(entry, str) and entry.strip():
            out.append(entry.strip())
        if len(out) >= limit:
            break
    return out


def _extract_snippet(text: str, needle: str, *, radius: int = 120) -> str:
    clean = strip_internal_locators(text)
    idx = clean.casefold().find(needle.casefold())
    if idx < 0:
        return clean[: radius * 2]
    start = max(0, idx - radius)
    end = min(len(clean), idx + len(needle) + radius)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(clean) else ""
    return f"{prefix}{clean[start:end].strip()}{suffix}"


async def list_knowledge_docs_res(
    session: AsyncSession,
    ctx: Any,
    filters: dict[str, Any] | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """List workspace knowledge documents or run bounded literal grep across documents."""
    ws_id = _ctx_ws(ctx)
    f = filters or {}
    want_public = bool(f.get("include_public"))
    include_public = want_public and await is_shared_public_bank_allowed(session, ws_id)
    capped_limit = max(1, min(50, int(limit or 20)))

    grep_term = str(f.get("grep") or "").strip()[:120]
    if grep_term:
        doc_id_raw = f.get("document_id")
        doc_id_val: int | None = None
        if doc_id_raw is not None:
            doc_id_val = _parse_positive_int64(doc_id_raw)
            if doc_id_val is None:
                return []
        stmt = (
            select(KnowledgeParentChunk, KnowledgeDocument.title, KnowledgeDocument.file_name)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeParentChunk.document_id)
            .where(
                _doc_visibility_pred(ws_id, include_public=include_public),
                KnowledgeDocument.status == KnowledgeDocument.STATUS_READY,
                or_(
                    KnowledgeParentChunk.body_markdown.icontains(grep_term, autoescape=True),
                    KnowledgeParentChunk.section_path.icontains(grep_term, autoescape=True),
                ),
            )
            .order_by(KnowledgeParentChunk.document_id.desc(), KnowledgeParentChunk.parent_index.asc())
            .limit(min(MAX_GREP_MATCHES, capped_limit))
        )
        if doc_id_val is not None:
            stmt = stmt.where(KnowledgeDocument.id == doc_id_val)
        rows = (await session.execute(stmt)).all()
        return [
            {
                "document_id": int(chunk.document_id),
                "title": doc_title,
                "file_name": file_name,
                "parent_index": int(chunk.parent_index),
                "section_ref": f"{int(chunk.document_id)}#p{int(chunk.parent_index)}",
                "locator_label": chunk.locator_label or "",
                "section_path": chunk.section_path or "",
                "snippet": _extract_snippet(chunk.body_markdown or "", grep_term),
            }
            for chunk, doc_title, file_name in rows
        ]

    stmt = (
        select(KnowledgeDocument)
        .where(_doc_visibility_pred(ws_id, include_public=include_public))
        .order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id.desc())
    )
    raw_status = str(f.get("status") or KnowledgeDocument.STATUS_READY).strip().upper()
    if raw_status and raw_status != "ALL":
        stmt = stmt.where(KnowledgeDocument.status == raw_status)
    src_kind = str(f.get("source_kind") or "").strip()
    if src_kind:
        stmt = stmt.where(KnowledgeDocument.source_kind == src_kind)
    suffix = str(f.get("file_suffix") or f.get("suffix") or "").strip().lower()
    if suffix:
        if not suffix.startswith("."):
            suffix = "." + suffix
        stmt = stmt.where(KnowledgeDocument.file_suffix == suffix)
    q = str(f.get("query") or f.get("q") or "").strip()[:120]
    if q:
        stmt = stmt.where(
            or_(
                KnowledgeDocument.title.icontains(q, autoescape=True),
                KnowledgeDocument.file_name.icontains(q, autoescape=True),
            )
        )

    docs = (await session.scalars(stmt.limit(capped_limit))).all()
    return [
        {
            "id": int(d.id),
            "title": d.title,
            "file_name": d.file_name,
            "file_suffix": d.file_suffix,
            "source_kind": d.source_kind,
            "page_count": int(d.page_count or 1),
            "parent_chunk_count": int(d.parent_chunk_count or 0),
            "status": d.status,
            "outline_preview": _outline_preview(d.outline_json),
            "updated_at": d.updated_at.isoformat() if d.updated_at else None,
        }
        for d in docs
    ]


def _parse_doc_resource_id(resource_id: Any) -> tuple[int | None, str | None, str | None, bool]:
    """Parse `<doc_id>`, `<doc_id>#<selector>`, `<doc_id>?grep=<term>`, or `<doc_id>?diagnostics=1`."""
    if isinstance(resource_id, bool):
        return None, None, None, False
    raw = str(resource_id or "").strip()
    if not raw:
        return None, None, None, False
    grep_term: str | None = None
    selector: str | None = None
    want_diagnostics = False
    q_pos = raw.find("?")
    h_pos = raw.find("#")
    # If `#` appears before `?` (e.g. `42#Why? Because`), treat the whole fragment as selector.
    if h_pos != -1 and (q_pos == -1 or h_pos < q_pos):
        raw, sec = raw.split("#", 1)
        selector = sec.strip()[:120] or None
    elif q_pos != -1:
        raw, qs = raw.split("?", 1)
        parsed = parse_qs(qs, keep_blank_values=False)
        vals = parsed.get("grep") or parsed.get("q") or []
        if vals and vals[0].strip():
            grep_term = vals[0].strip()[:120]
        diag_vals = parsed.get("diagnostics") or []
        if diag_vals and diag_vals[0].strip().lower() in ("1", "true", "yes"):
            want_diagnostics = True
    doc_id = _parse_positive_int64(raw.strip())
    return doc_id, selector, grep_term, want_diagnostics


async def get_knowledge_doc_res(
    session: AsyncSession,
    ctx: Any,
    resource_id: Any,
) -> dict[str, Any] | None:
    """Progressive document reader: outline TOC, bounded section/parent range, in-doc grep, or diagnostics."""
    doc_id, selector, grep_term, want_diagnostics = _parse_doc_resource_id(resource_id)
    if doc_id is None:
        return None
    if want_diagnostics:
        from app.domains.study.knowledge_doc_ops import get_knowledge_doc_diagnostics

        return await get_knowledge_doc_diagnostics(session, ctx, doc_id)
    ws_id = _ctx_ws(ctx)
    allow_public = await is_shared_public_bank_allowed(session, ws_id)
    doc = await session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == doc_id,
            _doc_visibility_pred(ws_id, include_public=allow_public),
            KnowledgeDocument.status == KnowledgeDocument.STATUS_READY,
        )
    )
    if doc is None:
        return None

    # Mode 1: In-document grep (`<doc_id>?grep=<keyword>`)
    if grep_term:
        hits = (
            await session.scalars(
                select(KnowledgeParentChunk)
                .where(
                    KnowledgeParentChunk.document_id == doc.id,
                    or_(
                        KnowledgeParentChunk.body_markdown.icontains(grep_term, autoescape=True),
                        KnowledgeParentChunk.section_path.icontains(grep_term, autoescape=True),
                    ),
                )
                .order_by(KnowledgeParentChunk.parent_index.asc())
                .limit(MAX_GREP_MATCHES)
            )
        ).all()
        return {
            "id": int(doc.id),
            "title": doc.title,
            "file_name": doc.file_name,
            "mode": "grep",
            "grep": grep_term,
            "match_count": len(hits),
            "matches": [
                {
                    "parent_index": int(h.parent_index),
                    "section_ref": f"{int(doc.id)}#p{int(h.parent_index)}",
                    "locator_label": h.locator_label or "",
                    "section_path": h.section_path or "",
                    "snippet": _extract_snippet(h.body_markdown or "", grep_term),
                }
                for h in hits
            ],
            "hint": f"可用 get_resource(kind='knowledge_doc', id='{int(doc.id)}#p<idx>') 精读命中章节完整内容。",
        }

    # Mode 2: Bounded parent/section read (`<doc_id>#p0`, `#p1-p3`, or `#<section_keyword>`)
    if selector:
        m = _PARENT_RANGE_RE.match(selector)
        chunks: list[KnowledgeParentChunk] = []
        if m:
            start_idx = int(m.group(1))
            end_idx = int(m.group(2)) if m.group(2) is not None else start_idx
            if end_idx < start_idx:
                start_idx, end_idx = end_idx, start_idx
            if start_idx <= _MAX_PARENT_INDEX:
                end_idx = min(end_idx, start_idx + MAX_PARENTS_PER_READ - 1, _MAX_PARENT_INDEX)
                chunks = list(
                    (
                        await session.scalars(
                            select(KnowledgeParentChunk)
                            .where(
                                KnowledgeParentChunk.document_id == doc.id,
                                KnowledgeParentChunk.parent_index >= start_idx,
                                KnowledgeParentChunk.parent_index <= end_idx,
                            )
                            .order_by(KnowledgeParentChunk.parent_index.asc())
                            .limit(MAX_PARENTS_PER_READ)
                        )
                    ).all()
                )
        else:
            chunks = list(
                (
                    await session.scalars(
                        select(KnowledgeParentChunk)
                        .where(
                            KnowledgeParentChunk.document_id == doc.id,
                            or_(
                                KnowledgeParentChunk.section_path.icontains(selector, autoescape=True),
                                KnowledgeParentChunk.locator_label.icontains(selector, autoescape=True),
                            ),
                        )
                        .order_by(KnowledgeParentChunk.parent_index.asc())
                        .limit(MAX_PARENTS_PER_READ)
                    )
                ).all()
            )

        if not chunks:
            toc = (
                await session.execute(
                    select(
                        KnowledgeParentChunk.parent_index,
                        KnowledgeParentChunk.locator_label,
                        KnowledgeParentChunk.section_path,
                    )
                    .where(KnowledgeParentChunk.document_id == doc.id)
                    .order_by(KnowledgeParentChunk.parent_index.asc())
                    .limit(40)
                )
            ).all()
            return {
                "id": int(doc.id),
                "title": doc.title,
                "mode": "section",
                "section_not_found": selector,
                "sections": [
                    {"parent_index": int(pi), "section_ref": f"{int(doc.id)}#p{int(pi)}", "locator_label": loc or "", "section_path": sp or ""}
                    for pi, loc, sp in toc
                ],
            }

        parts: list[str] = []
        total_chars = 0
        truncated = False
        used_indices: list[int] = []
        for ch in chunks:
            body = strip_internal_locators(ch.body_markdown or "").strip()
            header = f"### [p{int(ch.parent_index)}] {ch.section_path or ch.locator_label or ''}".strip()
            block = f"{header}\n{body}" if body else header
            if total_chars + len(block) > MAX_SECTION_BODY_CHARS:
                remain = max(0, MAX_SECTION_BODY_CHARS - total_chars)
                if remain > 120:
                    parts.append(block[:remain] + "\n...[truncated]")
                    used_indices.append(int(ch.parent_index))
                truncated = True
                break
            parts.append(block)
            used_indices.append(int(ch.parent_index))
            total_chars += len(block)

        first_idx = used_indices[0] if used_indices else int(chunks[0].parent_index)
        last_idx = used_indices[-1] if used_indices else int(chunks[-1].parent_index)
        total_parents = int(doc.parent_chunk_count or 0)
        return {
            "id": int(doc.id),
            "title": doc.title,
            "file_name": doc.file_name,
            "mode": "section",
            "parent_indices": used_indices,
            "locator_labels": [c.locator_label or "" for c in chunks if int(c.parent_index) in used_indices],
            "section_paths": [c.section_path or "" for c in chunks if int(c.parent_index) in used_indices],
            "body": "\n\n---\n\n".join(parts),
            "truncated": truncated,
            "prev_section_ref": f"{int(doc.id)}#p{first_idx - 1}" if first_idx > 0 else None,
            "next_section_ref": f"{int(doc.id)}#p{last_idx + 1}" if (last_idx + 1) < total_parents else None,
        }

    # Mode 3: Default Outline & Parent Index view (`<doc_id>`)
    toc_rows = (
        await session.execute(
            select(
                KnowledgeParentChunk.parent_index,
                KnowledgeParentChunk.locator_label,
                KnowledgeParentChunk.section_path,
                KnowledgeParentChunk.char_count,
            )
            .where(KnowledgeParentChunk.document_id == doc.id)
            .order_by(KnowledgeParentChunk.parent_index.asc())
            .limit(60)
        )
    ).all()
    clean_head = strip_internal_locators((doc.parsed_markdown or "")[:4000])[:1200]
    return {
        "id": int(doc.id),
        "title": doc.title,
        "file_name": doc.file_name,
        "file_suffix": doc.file_suffix,
        "source_kind": doc.source_kind,
        "page_count": int(doc.page_count or 1),
        "parent_chunk_count": int(doc.parent_chunk_count or len(toc_rows)),
        "status": doc.status,
        "parser": (doc.parser_meta or {}).get("parser"),
        "outline": list(doc.outline_json or [])[:48],
        "sections": [
            {
                "parent_index": int(pi),
                "section_ref": f"{int(doc.id)}#p{int(pi)}",
                "locator_label": loc or "",
                "section_path": sp or "",
                "char_count": int(cc or 0),
            }
            for pi, loc, sp, cc in toc_rows
        ],
        "excerpt_head": clean_head,
        "hint": (
            f"按需渐进精读：传 id='{int(doc.id)}#p0' 或 '{int(doc.id)}#p0-p2' 读取指定章节，"
            f"或传 id='{int(doc.id)}?grep=关键词' 在本文档内精确检索。"
        ),
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }


__all__ = [
    "KnowledgeDocItemModel",
    "get_knowledge_doc_res",
    "list_knowledge_docs_res",
]
