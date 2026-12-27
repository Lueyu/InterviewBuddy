"""Native multimodal direct passthrough for in-chat attachments (Option B).

Routes everyday chat image/document uploads directly into the active turn's LLM
context without forcing interview-question extraction (`ImportSession`/`ImportItem`)
or double Vision LLM latency.
"""
from __future__ import annotations

import asyncio
import base64
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import get_workspace_llm_config, model_supports_vision
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.domains.study.chat.ephemeral_media import register_ephemeral_image_parts
from app.domains.study.import_extract import MAX_CHAT_IMPORT_FILES, prepare_vision_images
from app.domains.study.import_staging_helpers import (
    build_source_label,
    decode_plain_text_fast,
    partition_import_raw_items,
)
from app.models import StudySession, Workspace
from app.platform.documents.policy import KNOWLEDGE_POLICY
from app.platform.documents.text_extract import extract_many_async

MAX_DIRECT_VISION_PARTS = 10
MAX_DIRECT_DOC_CHARS = 12_000
MAX_DIRECT_TOTAL_DOC_CHARS = 24_000

_INTERVIEW_EXTRACT_INTENT_RE = re.compile(
    r"面经|面试题|抽题|入题库|入库|题干清单|导入题库|整理题目|提取题目|"
    r"\b(?:extract\s+questions?|import\s+questions?|interview\s+questions?\s+list)\b",
    re.I,
)


class VisionModelRequiredError(HTTPException):
    """Raised when images are uploaded on a turn whose active model lacks Vision capability."""

    def __init__(self, detail: str, *, model_name: str | None = None) -> None:
        super().__init__(status_code=422, detail=detail)
        self.error_kind = "vision_model_required"
        self.model_name = model_name


def should_use_interview_extract(
    *,
    import_mode: str = "auto",
    grill_intent: bool = False,
    active_skills: list[str] | tuple[str, ...] = (),
    instruction: str = "",
    pasted_text: str = "",
) -> bool:
    """Decide whether an upload should run structured interview-question staging vs native chat passthrough."""
    mode = (import_mode or "auto").strip().lower()
    if mode == "interview_extract":
        return True
    if mode == "chat":
        return False
    if grill_intent:
        return True
    skills_low = {str(s or "").strip().lower() for s in (active_skills or ())}
    if "mianjing" in skills_low or "grill" in skills_low:
        return True
    if _INTERVIEW_EXTRACT_INTENT_RE.search(instruction or ""):
        return True
    if (pasted_text or "").strip() and not (instruction or "").strip():
        return True
    return False


def _is_callable_cfg(cfg: dict[str, Any] | None) -> bool:
    return bool(isinstance(cfg, dict) and cfg.get("api_key") and cfg.get("model"))


async def _resolve_active_chat_llm_cfg(
    session: AsyncSession,
    ws: Workspace,
    study_session: StudySession,
    *,
    model_id: str | None = None,
    is_owner: bool = True,
) -> dict[str, Any] | None:
    """Resolve the exact primary chat model that `generate_reply` will execute for this turn."""
    override = (model_id or "").strip() or str((study_session.context or {}).get("active_model_id") or "").strip() or None
    try:
        resolved = await resolve_effective_llm_config(
            ws.id,
            slot="primary",
            override_model_id=override,
            is_owner=is_owner,
            session=session,
        )
        if _is_callable_cfg(resolved):
            return resolved
    except Exception:
        pass
    try:
        fallback = await get_workspace_llm_config(ws.id, is_owner=is_owner, session=session)
        if _is_callable_cfg(fallback):
            return fallback
    except Exception:
        pass
    return None


async def prepare_direct_multimodal_turn(
    session: AsyncSession,
    ws: Workspace,
    study_session: StudySession,
    *,
    reply_id: int,
    attempt: int,
    raw_items: list[tuple[str, bytes]],
    pasted_text: str = "",
    company: str | None = None,
    level: str | None = None,
    model_id: str | None = None,
    is_owner: bool = True,
) -> dict[str, Any]:
    """Prepare native image_url parts + extracted doc contexts without creating ImportSession rows."""
    if len(raw_items) > MAX_CHAT_IMPORT_FILES:
        raise HTTPException(400, f"单次最多上传 {MAX_CHAT_IMPORT_FILES} 个附件")

    clean_paste = (pasted_text or "").strip()
    if not raw_items and not clean_paste:
        raise HTTPException(400, "请上传图片/文档或粘贴文本内容")

    image_items, fast_text_items, doc_items = partition_import_raw_items(raw_items)
    attachments_meta: list[dict[str, Any]] = []
    context_attachments: list[dict[str, Any]] = []
    image_parts: list[dict[str, Any]] = []
    parse_modes: set[str] = set()
    total_doc_chars = 0

    if image_items:
        active_cfg = await _resolve_active_chat_llm_cfg(
            session, ws, study_session, model_id=model_id, is_owner=is_owner
        )
        if not model_supports_vision(active_cfg):
            active_name = str((active_cfg or {}).get("model") or "当前模型")
            raise VisionModelRequiredError(
                f"当前对话模型（{active_name}）暂不支持图片视觉理解。请在输入框左下角切换到支持视觉的模型，"
                "或前往「设置 → 模型」启用视觉能力后点击重试（原附件已保留）。",
                model_name=active_name,
            )

        parse_modes.add("vision_direct")
        valid_image_names: list[str] = []
        for name, raw in image_items:
            ok, chunks, dims, err = await asyncio.to_thread(prepare_vision_images, name, raw)
            if not ok or not chunks:
                attachments_meta.append(
                    {
                        "name": name,
                        "kind": "image",
                        "mode": "vision_skipped",
                        "size_bytes": len(raw),
                        "error": err or "invalid_image",
                    }
                )
                continue
            remaining_slots = MAX_DIRECT_VISION_PARTS - len(image_parts)
            if remaining_slots <= 0:
                attachments_meta.append(
                    {
                        "name": name,
                        "kind": "image",
                        "mode": "vision_skipped",
                        "size_bytes": len(raw),
                        "dimensions": f"{dims[0]}×{dims[1]}" if dims else None,
                        "error": f"单轮直传最多支持 {MAX_DIRECT_VISION_PARTS} 个视觉切片，请分批发送。",
                    }
                )
                continue
            kept_chunks = chunks[:remaining_slots]
            for chunk_bytes, mime in kept_chunks:
                b64 = base64.b64encode(chunk_bytes).decode("ascii")
                image_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "auto"},
                    }
                )
            valid_image_names.append(name)
            attachments_meta.append(
                {
                    "name": name,
                    "kind": "image",
                    "mode": "vision_direct" if len(kept_chunks) == len(chunks) else "vision_partial",
                    "size_bytes": len(raw),
                    "dimensions": f"{dims[0]}×{dims[1]}" if dims else None,
                    "tiles": len(kept_chunks),
                    "error": None if len(kept_chunks) == len(chunks) else "部分超长切片已截断，建议分批发送。",
                }
            )

        if not image_parts and not fast_text_items and not doc_items and not clean_paste:
            err_bits = [f"{a['name']}: {a['error']}" for a in attachments_meta if a.get("error")]
            raise HTTPException(422, "；".join(err_bits) if err_bits else "未能读取有效图片，请确认图片格式后重试。")

        if image_parts:
            register_ephemeral_image_parts(reply_id, attempt, image_parts)
            names_preview = "、".join(valid_image_names[:4]) + (
                f" 等 {len(valid_image_names)} 张" if len(valid_image_names) > 4 else ""
            )
            context_attachments.append(
                {
                    "kind": "image_attachment",
                    "label": names_preview or "上传图片",
                    "untrusted": True,
                    "content_preview": (
                        f"本轮用户直接附带了 {len(valid_image_names)} 张图片（已自动优化为 {len(image_parts)} 个高清视觉切片并随当前消息原图直传给多模态模型："
                        f"{names_preview}）。请直接基于图片中的真实内容回答用户问题，不要把图片内容强行改写成面试题列表。"
                    ),
                }
            )

    def _append_doc_context(label: str, text: str) -> None:
        nonlocal total_doc_chars
        clean = (text or "").strip()
        if not clean or total_doc_chars >= MAX_DIRECT_TOTAL_DOC_CHARS:
            return
        budget = min(MAX_DIRECT_DOC_CHARS, MAX_DIRECT_TOTAL_DOC_CHARS - total_doc_chars)
        clipped = clean[:budget]
        total_doc_chars += len(clipped)
        context_attachments.append(
            {
                "kind": "document",
                "label": label[:120],
                "untrusted": True,
                "content_preview": clipped,
            }
        )

    for fname, data in fast_text_items:
        decoded = decode_plain_text_fast(data).strip()
        parse_modes.add("text_direct")
        attachments_meta.append(
            {
                "name": fname,
                "kind": "document",
                "mode": "text_direct",
                "chars": len(decoded),
                "error": None if decoded else "文件内容为空",
            }
        )
        _append_doc_context(fname, decoded)

    if doc_items:
        doc_batch = await extract_many_async(doc_items, policy=KNOWLEDGE_POLICY)
        parse_modes.add("doc_direct")
        for f in doc_batch.files:
            attachments_meta.append(
                {
                    "name": f.name,
                    "kind": "document",
                    "mode": "doc_direct",
                    "chars": f.chars,
                    "error": f.error or None,
                }
            )
        for f in doc_batch.ok_files:
            _append_doc_context(f.name, f.text)

    if clean_paste:
        parse_modes.add("text_direct")
        _append_doc_context("粘贴文本", clean_paste)

    if not image_parts and not context_attachments:
        err_bits = [f"{a['name']}: {a['error']}" for a in attachments_meta if a.get("error")]
        raise HTTPException(422, "；".join(err_bits) if err_bits else "未能从上传附件中读取有效内容。")

    source_label = build_source_label(attachments_meta, company, level)
    primary_mode = "vision_direct" if "vision_direct" in parse_modes else (next(iter(parse_modes), "doc_direct"))
    return {
        "direct_multimodal": True,
        "parse_mode": primary_mode,
        "source_label": source_label,
        "attachments": attachments_meta,
        "context_attachments": context_attachments,
        "vision_tiles": len(image_parts),
        "has_images": bool(image_parts),
    }


__all__ = [
    "MAX_DIRECT_VISION_PARTS",
    "VisionModelRequiredError",
    "prepare_direct_multimodal_turn",
    "should_use_interview_extract",
]
