"""Memory import/export and dialog extraction sub-router."""
from __future__ import annotations

import io
import sys
import zipfile
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.untrusted_envelope import source_json
from app.ai.llm.adapter import AgentAdapter, get_workspace_llm_config, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.memory.long_term import persist_extracted_candidates
from app.api.deps import get_workspace, get_workspace_principal
from app.api.v1.memory_schemas import (
    MEMORY_EXTRACT_SYSTEM,
    ImportDialogReq,
    _ExtractedMemoryEnvelope,
    _include_memory_debug,
    _memory_debug_payload,
    _scrub_memory_meta,
)
from app.db import get_session
from app.domains.learning.memory_export import (
    MEMORY_TIERS,
    execute_memory_import_diff,
    export_memory_bundle,
)
from app.models import MemoryItem, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.generation import with_output_language
from app.platform.security.outbound import OutboundPolicyError
from app.platform.workspace.authored_store import get_authored_store

router = APIRouter()

MAX_IMPORT_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_IMPORT_ZIP_ENTRIES = 16
MAX_IMPORT_UNCOMPRESSED_BYTES = 4 * 1024 * 1024


def _parent_attr(name: str, default: Any) -> Any:
    """Resolve an attribute on ``app.api.v1.memory`` at call time so monkeypatches propagate."""
    mod = sys.modules.get("app.api.v1.memory")
    return getattr(mod, name, default) if mod is not None else default


@router.get("/memory/export")
async def export_memory(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    store = _parent_attr("get_authored_store", get_authored_store)(session)
    zip_bytes, _files = await export_memory_bundle(session, ws, authored_store=store)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="workspace-{ws.id}-memory.zip"'},
    )


def _tier_from_filename(name: str, default_tier: str) -> str:
    clean = str(name or "").replace("\\", "/").lower()
    for tier in MEMORY_TIERS:
        if clean.endswith(f"{tier}.md"):
            return tier
    return default_tier if default_tier in MEMORY_TIERS else "long_term"


async def _read_bounded_upload(upload: Any, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(min(65536, max_bytes + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"导入文件体积超过上限（最大 {max_bytes} 字节）。",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _extract_bounded_zip_markdown(raw_bytes: bytes, default_tier: str) -> dict[str, str]:
    import zlib

    zf_mod = _parent_attr("zipfile", zipfile)
    bad_zip_exc = getattr(zf_mod, "BadZipFile", zipfile.BadZipFile)
    docs: dict[str, str] = {}
    try:
        with zf_mod.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_IMPORT_ZIP_ENTRIES:
                raise HTTPException(
                    status_code=413,
                    detail=f"ZIP 压缩包条目数超过上限（最多 {MAX_IMPORT_ZIP_ENTRIES} 项）。",
                )
            total_uncompressed = 0
            for info in sorted(infos, key=lambda i: i.filename):
                if info.file_size < 0 or total_uncompressed + info.file_size > MAX_IMPORT_UNCOMPRESSED_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"ZIP 解压后总大小超过上限（最大 {MAX_IMPORT_UNCOMPRESSED_BYTES} 字节）。",
                    )
                if info.is_dir() or not info.filename.lower().endswith(".md"):
                    continue
                remaining = MAX_IMPORT_UNCOMPRESSED_BYTES - total_uncompressed
                with zf.open(info, "r") as entry_fp:
                    entry_chunks: list[bytes] = []
                    entry_read = 0
                    while True:
                        piece = entry_fp.read(min(65536, remaining + 1 - entry_read))
                        if not piece:
                            break
                        entry_read += len(piece)
                        if entry_read > remaining:
                            raise HTTPException(
                                status_code=413,
                                detail=f"ZIP 解压后实际数据超过上限（最大 {MAX_IMPORT_UNCOMPRESSED_BYTES} 字节）。",
                            )
                        entry_chunks.append(piece)
                    entry_bytes = b"".join(entry_chunks)
                total_uncompressed += len(entry_bytes)
                docs[_tier_from_filename(info.filename, default_tier)] = entry_bytes.decode("utf-8")
    except HTTPException:
        raise
    except (bad_zip_exc, zipfile.BadZipFile, zlib.error) as exc:
        raise HTTPException(status_code=400, detail="无效或已损坏的 ZIP 压缩包。") from exc
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="导入文件须为有效的 UTF-8 编码文本。") from exc
    return docs


@router.post("/memory/import-diff")
async def import_memory_diff(
    request: Request,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    ct = (request.headers.get("content-type") or "").lower()
    docs_by_tier: dict[str, str] = {}
    if "multipart/form-data" in ct:
        form = await request.form()
        default_tier = str(form.get("tier") or "long_term").strip()
        if isinstance(form.get("markdown"), str):
            docs_by_tier[_tier_from_filename("", default_tier)] = str(form["markdown"])
        upload = form.get("file")
        if upload is not None and hasattr(upload, "read"):
            raw_bytes = await _read_bounded_upload(upload, MAX_IMPORT_UPLOAD_BYTES)
            fname = str(getattr(upload, "filename", "") or "")
            if fname.lower().endswith(".zip"):
                docs_by_tier.update(_extract_bounded_zip_markdown(raw_bytes, default_tier))
            else:
                try:
                    docs_by_tier[_tier_from_filename(fname, default_tier)] = raw_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise HTTPException(status_code=400, detail="导入文件须为有效的 UTF-8 编码文本。") from exc
    else:
        try:
            payload = await request.json()
        except (ValueError, RecursionError) as exc:
            raise HTTPException(status_code=422, detail="请求体须为有效的 JSON。") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="请求体须为 JSON 对象。")
        default_tier = str(payload.get("tier") or "long_term").strip()
        if isinstance(payload.get("files"), dict):
            if len(payload["files"]) > MAX_IMPORT_ZIP_ENTRIES:
                raise HTTPException(status_code=413, detail=f"导入文件条目数超过上限（最多 {MAX_IMPORT_ZIP_ENTRIES} 项）。")
            for fname, md_text in payload["files"].items():
                if isinstance(md_text, str):
                    docs_by_tier[_tier_from_filename(str(fname), default_tier)] = md_text
        elif isinstance(payload.get("markdown"), str):
            docs_by_tier[_tier_from_filename("", default_tier)] = payload["markdown"]

    try:
        total = sum(len(value.encode("utf-8")) for value in docs_by_tier.values())
    except UnicodeEncodeError as exc:
        raise HTTPException(status_code=422, detail="导入文本须为有效的 UTF-8 编码。") from exc
    if total > MAX_IMPORT_UNCOMPRESSED_BYTES:
        raise HTTPException(status_code=413, detail=f"导入文本总大小超过上限（最大 {MAX_IMPORT_UNCOMPRESSED_BYTES} 字节）。")
    if not docs_by_tier:
        raise HTTPException(status_code=400, detail="请提供待导入的 Markdown 内容或文件。")
    return await execute_memory_import_diff(session, ws, docs_by_tier=docs_by_tier)


@router.post("/memory/import-dialog")
async def import_dialog(
    req: ImportDialogReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    """导入对话 → 提取候选记忆(存为 CANDIDATE, 用户确认后转 ACTIVE)。"""
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text required")

    effective_principal = (
        principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    )
    include_debug = _include_memory_debug(effective_principal, ws.id)
    extract_fn = _parent_attr("_extract_memories", _extract_memories)
    candidates = await extract_fn(text, billing_scope=BillingScope(ws.id, "memory:extract"))
    nli_adapter: AgentAdapter | None = None
    nli_cfg: dict | None = None
    probe_adapter = _parent_attr("AgentAdapter", AgentAdapter)()
    try:
        if effective_principal is not None:
            cfg = await _parent_attr("get_workspace_llm_config", get_workspace_llm_config)(
                ws.id, is_owner=effective_principal.is_owner, session=session
            )
        else:
            cfg = await probe_adapter._effective_for_workspace(ws.id, session=session)
        if isinstance(cfg, dict) and cfg.get("provider") and cfg.get("api_key") and cfg.get("model"):
            nli_adapter = probe_adapter
            nli_cfg = {**cfg, "thinking": "disabled"}
    except Exception:
        nli_adapter = None
        nli_cfg = None
    persist_fn = _parent_attr("persist_extracted_candidates", persist_extracted_candidates)
    await persist_fn(
        session,
        ws.id,
        candidates,
        source="DIALOG_IMPORT",
        adapter=nli_adapter,
        llm_config=nli_cfg,
        billing_scope=BillingScope(ws.id, "memory:nli:import"),
    )
    await session.commit()

    items = (
        await session.execute(
            select(MemoryItem).where(
                MemoryItem.workspace_id == ws.id, MemoryItem.status == "CANDIDATE"
            ).order_by(MemoryItem.id.desc())
        )
    ).scalars().all()
    out_candidates = []
    for m in items:
        row = {
            "id": m.id,
            "mtype": m.mtype,
            "content": m.content,
            "extract_confidence": m.extract_confidence if include_debug else None,
            "status": m.status,
            "supersedes_id": m.supersedes_id or (m.meta or {}).get("supersedes_id"),
            "meta": _scrub_memory_meta(m.meta, include_debug=include_debug),
        }
        if include_debug:
            row["_debug"] = _memory_debug_payload(m)
        out_candidates.append(row)
    return {"candidates": out_candidates}


async def _extract_memories(text: str, *, billing_scope=None) -> list[dict]:
    adapter = _parent_attr("AgentAdapter", AgentAdapter)()
    if not adapter.active:
        return []
    try:
        extract_system = _parent_attr("MEMORY_EXTRACT_SYSTEM", MEMORY_EXTRACT_SYSTEM)
        out = await adapter.complete_structured(
            prompt_messages(with_output_language(extract_system), source_json({"dialogue": text[:8000]})),
            _ExtractedMemoryEnvelope,
            billing_scope=billing_scope,
        )
        if out.ok and out.parsed is not None:
            return [
                item.model_dump()
                for item in out.parsed.memories
                if item.content and item.content.strip()
            ][:8]
    except (BudgetPolicyError, OutboundPolicyError):
        raise
    except Exception:
        return []
    return []
