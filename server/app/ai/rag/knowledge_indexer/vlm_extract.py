"""Remote Vision LLM fallback for scanned PDFs and image uploads in the Knowledge Base.

Strict topology & privacy contract:
- Zero local OCR/ONNX models (2C2G ECS safe).
- Uses only the workspace's tenant-isolated Vision-capable remote LLM via `AgentAdapter` + `BillingScope`.
- Enforces strict pixel/edge/scale guards before rasterizing so huge PDFs/images cannot OOM 2C2G ECS.
- Fails closed (returns original `ErrorKind.OCR` ParseResult) when no vision model or API key is available.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import threading
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import AgentAdapter, model_supports_vision
from app.ai.llm.adapter.config_store import get_llm_sharing_config
from app.ai.llm.adapter.types import MAX_INLINE_IMAGE_DATA_URL_CHARS
from app.ai.llm.billing import BillingScope
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.ai.llm.workspace_resolver import resolve_workspace_owner_context
from app.db import SessionLocal
from app.platform.documents.policy import IMAGE_SUFFIXES, ErrorKind, ParseResult

log = logging.getLogger(__name__)

MAX_VLM_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VLM_IMAGE_PIXELS = 12_000_000
MAX_VLM_RAW_EDGE = 12_000
MAX_VLM_IMAGE_EDGE = 2048
MAX_VLM_PDF_PAGES = 12
VLM_PAGE_CONCURRENCY = 2
VLM_PAGE_TIMEOUT_SECONDS = 45.0

_VLM_SYSTEM_PROMPT = (
    "You are a precise technical document transcriber. Convert the attached page or image into clean Markdown.\n"
    "Rules:\n"
    "1. Preserve headings (#/##), bullet lists, code blocks, and Markdown tables faithfully.\n"
    "2. Transcribe mathematical formulas using standard LaTeX ($...$ inline, $$...$$ display).\n"
    "3. For architecture diagrams, flowcharts, or screenshots, describe components, labels, and arrows accurately in concise Markdown.\n"
    "4. Output ONLY the extracted Markdown content. Never fabricate unreadable text; mark illegible parts as [illegible]."
)


_PIL_LIMIT_LOCK = threading.Lock()


def _normalize_image_to_data_url(raw_bytes: bytes) -> str | None:
    """Validate pixel/edge bounds via Pillow and normalize to a bounded JPEG inline data URL."""
    if not raw_bytes or len(raw_bytes) > MAX_VLM_IMAGE_BYTES:
        return None
    from PIL import Image

    with _PIL_LIMIT_LOCK:
        prev_limit = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = MAX_VLM_IMAGE_PIXELS
        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                w, h = img.size
                if w <= 0 or h <= 0 or (w * h) > MAX_VLM_IMAGE_PIXELS or max(w, h) > MAX_VLM_RAW_EDGE:
                    return None
                if max(w, h) > MAX_VLM_IMAGE_EDGE:
                    img.thumbnail((MAX_VLM_IMAGE_EDGE, MAX_VLM_IMAGE_EDGE))
                buf = io.BytesIO()
                if img.mode in ("RGBA", "LA", "P"):
                    rgba = img.convert("RGBA")
                    try:
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        try:
                            bg.paste(rgba, mask=rgba.split()[-1])
                            bg.save(buf, format="JPEG", quality=86, optimize=True)
                        finally:
                            bg.close()
                    finally:
                        rgba.close()
                else:
                    rgb = img.convert("RGB")
                    try:
                        rgb.save(buf, format="JPEG", quality=86, optimize=True)
                    finally:
                        rgb.close()
                data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
                return data_url if len(data_url) <= MAX_INLINE_IMAGE_DATA_URL_CHARS else None
        finally:
            Image.MAX_IMAGE_PIXELS = prev_limit


def _render_pdf_pages_to_data_urls(
    raw_bytes: bytes, *, max_pages: int = MAX_VLM_PDF_PAGES
) -> tuple[list[tuple[int, str]], int]:
    """Render up to `max_pages` PDF pages with pre-render scale capping to prevent 2C2G OOM."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(raw_bytes)
    try:
        total_pages = len(doc)
        limit = min(total_pages, max(1, int(max_pages)))
        rendered: list[tuple[int, str]] = []
        for idx in range(limit):
            page = doc[idx]
            try:
                pw, ph = page.get_size()
                if pw <= 0 or ph <= 0:
                    continue
                # Cap render scale BEFORE allocating bitmap so giant /MediaBox PDFs never exceed ~16 MB.
                eff_scale = min(1.5, MAX_VLM_IMAGE_EDGE / max(float(pw), float(ph), 1.0))
                if eff_scale <= 0.0:
                    continue
                bitmap = page.render(scale=eff_scale)
                try:
                    pil_img = bitmap.to_pil()
                    try:
                        if max(pil_img.size) > MAX_VLM_IMAGE_EDGE:
                            pil_img.thumbnail((MAX_VLM_IMAGE_EDGE, MAX_VLM_IMAGE_EDGE))
                        buf = io.BytesIO()
                        rgb = pil_img.convert("RGB")
                        try:
                            rgb.save(buf, format="JPEG", quality=85, optimize=True)
                        finally:
                            rgb.close()
                        data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
                        if len(data_url) <= MAX_INLINE_IMAGE_DATA_URL_CHARS:
                            rendered.append((idx + 1, data_url))
                    finally:
                        pil_img.close()
                finally:
                    bitmap.close()
            finally:
                page.close()
        return rendered, total_pages
    finally:
        doc.close()


async def _resolve_vision_cfg(
    session: AsyncSession | None, workspace_id: int | None
) -> tuple[dict[str, Any] | None, int | None]:
    """Resolve tenant-isolated Vision-capable LLM config and `(cfg, account_id)`."""
    if workspace_id is None:
        return None, None
    if session is None:
        async with SessionLocal() as short_session:
            return await _resolve_vision_cfg(short_session, workspace_id)

    is_owner, account_id = await resolve_workspace_owner_context(session, workspace_id)
    sharing_allowed: bool | None = None
    for slot in ("primary", "fast"):
        try:
            cfg = await resolve_effective_llm_config(
                workspace_id, slot=slot, is_owner=is_owner, session=session
            )
        except Exception:
            continue
        if not isinstance(cfg, dict):
            continue
        if not is_owner and str(cfg.get("source") or "") in ("owner_default", "env_default", "env", "db", "global", "shared"):
            if sharing_allowed is None:
                try:
                    sharing_allowed = bool((await get_llm_sharing_config(session=session)).get("enabled"))
                except Exception:
                    sharing_allowed = False
            if not sharing_allowed:
                continue
        has_cred = bool(str(cfg.get("api_key") or "").strip()) or str(cfg.get("transport") or "") == "edge_daemon"
        if has_cred and model_supports_vision(cfg):
            return cfg, account_id
    return None, account_id


async def _transcribe_single_image(
    adapter: AgentAdapter,
    *,
    cfg: dict[str, Any],
    data_url: str,
    prompt_text: str,
    billing_scope: BillingScope | None,
) -> str | None:
    messages = [
        {"role": "system", "content": _VLM_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt_text},
                {"type": "image_url", "image_url": {"url": data_url, "detail": "auto"}},
            ],
        },
    ]
    try:
        res = await adapter.complete(
            messages,
            cfg=cfg,
            max_tokens=2048,
            timeout=VLM_PAGE_TIMEOUT_SECONDS,
            stream=False,
            billing_scope=billing_scope,
            prompt_bundle="kb.vlm_extract",
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("knowledge_vlm_call_failed (%s)", type(exc).__name__)
        return None
    if not res.ok:
        return None
    text = (res.content or "").strip()
    return text if text else None


async def maybe_extract_with_remote_vlm(
    session: AsyncSession | None,
    *,
    workspace_id: int | None,
    file_suffix: str,
    raw_bytes: bytes,
    file_name: str,
    parse_res: ParseResult,
) -> ParseResult:
    """When deterministic parsing hits `ErrorKind.OCR`, attempt remote Vision LLM extraction."""
    if parse_res.ok or parse_res.kind != ErrorKind.OCR:
        return parse_res
    suffix = (file_suffix or "").strip().lower()
    if suffix not in IMAGE_SUFFIXES and suffix != ".pdf":
        return parse_res

    cfg, account_id = await _resolve_vision_cfg(session, workspace_id)
    if cfg is None:
        return parse_res

    adapter = AgentAdapter()
    model_name = str(cfg.get("model") or "vision-llm")

    if suffix in IMAGE_SUFFIXES:
        try:
            data_url = await asyncio.to_thread(_normalize_image_to_data_url, raw_bytes)
        except Exception as exc:
            log.warning("knowledge_vlm_image_decode_failed (%s)", type(exc).__name__)
            return parse_res
        if not data_url:
            return parse_res
        scope = (
            BillingScope(workspace_id, f"kb_vlm:{uuid4().hex[:12]}", account_id=account_id)
            if workspace_id is not None
            else None
        )
        md = await _transcribe_single_image(
            adapter,
            cfg=cfg,
            data_url=data_url,
            prompt_text=f"Transcribe this technical image ({file_name[:120]}) into structured Markdown.",
            billing_scope=scope,
        )
        if not md:
            return parse_res
        final_text = f"<!-- cp:loc=Image 1 -->\n{md}".strip()
        return ParseResult(
            text=final_text,
            chars=len(final_text),
            meta={
                "parser": "remote_vlm",
                "vlm_model": model_name,
                "page_count": 1,
                "vlm_pages_extracted": 1,
                "truncated_pages": 0,
            },
        )

    # Scanned / image-heavy PDF
    try:
        rendered_pages, total_pages = await asyncio.to_thread(_render_pdf_pages_to_data_urls, raw_bytes)
    except Exception as exc:
        log.warning("knowledge_vlm_pdf_render_failed (%s)", type(exc).__name__)
        return parse_res
    if not rendered_pages:
        return parse_res

    sem = asyncio.Semaphore(VLM_PAGE_CONCURRENCY)

    async def _run_page(page_no: int, url: str) -> tuple[int, str | None]:
        async with sem:
            scope = (
                BillingScope(workspace_id, f"kb_vlm_p{page_no}:{uuid4().hex[:10]}", account_id=account_id)
                if workspace_id is not None
                else None
            )
            txt = await _transcribe_single_image(
                adapter,
                cfg=cfg,
                data_url=url,
                prompt_text=f"Transcribe PDF page {page_no} of {file_name[:120]} into structured Markdown.",
                billing_scope=scope,
            )
            return page_no, txt

    results = await asyncio.gather(*(_run_page(pno, url) for pno, url in rendered_pages))
    sections: list[str] = []
    for page_no, md in sorted(results, key=lambda x: x[0]):
        if md:
            sections.append(f"<!-- cp:loc=Page {page_no} -->\n## 第 {page_no} 页\n\n{md}")
    if not sections:
        return parse_res

    final_text = "\n\n".join(sections).strip()
    truncated = max(0, total_pages - len(rendered_pages))
    failed_pages = max(0, len(rendered_pages) - len(sections))
    warn_parts: list[str] = []
    if truncated > 0:
        warn_parts.append(f"PDF 共 {total_pages} 页，已使用视觉模型解析前 {len(rendered_pages)} 页。")
    if failed_pages > 0:
        warn_parts.append(f"其中 {failed_pages} 页视觉解析失败已跳过。")
    return ParseResult(
        text=final_text,
        chars=len(final_text),
        warning=" ".join(warn_parts),
        meta={
            "parser": "remote_vlm",
            "vlm_model": model_name,
            "page_count": total_pages,
            "vlm_pages_extracted": len(sections),
            "vlm_pages_failed": failed_pages,
            "truncated_pages": truncated,
        },
    )


__all__ = [
    "MAX_VLM_PDF_PAGES",
    "maybe_extract_with_remote_vlm",
]
