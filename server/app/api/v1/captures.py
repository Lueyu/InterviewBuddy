"""Browser extension & multi-screenshot capture API (`/api/v1/captures`)."""
from __future__ import annotations

from collections import OrderedDict
import time
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace, require_auth
from app.db import get_session
from app.domains.devices.pairing import (
    CAPTURE_WRITE_SCOPE,
    DEVICE_TOKEN_PREFIX,
    authenticate_device_token,
)
from app.domains.ingest.capture_extract import extract_capture_preview, scrub_text_track
from app.domains.ingest.screenshot_extract import (
    MAX_SCREENSHOT_BYTES,
    MAX_SCREENSHOT_IMAGES,
    ValidatedImage,
    extract_screenshots_preview,
    validate_screenshot_bytes,
)
from app.models import JdSource, MemoryItem, Workspace
from app.models.device import Device
from app.platform.auth.local_credentials import AuthenticatedPrincipal

router = APIRouter(tags=["captures"])

MAX_CAPTURE_PAYLOAD_BYTES = 512 * 1024
_STAGED_TTL_SECONDS = 3600
_STAGED_MAX_ENTRIES = 512
_STAGED_CAPTURES: OrderedDict[tuple[int, str], dict[str, Any]] = OrderedDict()


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _ensure_not_demo(ws: Workspace) -> None:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"},
        )


def _extract_bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def _validate_optional_http_url(raw: str | None) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if len(val) > 2048 or any(ord(c) <= 32 or ord(c) == 127 for c in val):
        raise HTTPException(status_code=422, detail={"code": "INVALID_CAPTURE_URL", "message": "无效的抓取链接。"})
    parsed = urlsplit(val)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise HTTPException(
            status_code=422,
            detail={"code": "UNSUPPORTED_URL_SCHEME", "message": "仅支持 http:// 或 https:// 页面链接。"},
        )
    return val


async def _resolve_capture_workspace(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> tuple[Workspace, AuthenticatedPrincipal | None, Device | None]:
    bearer = _extract_bearer(authorization)
    if bearer and bearer.startswith(DEVICE_TOKEN_PREFIX):
        dev = await authenticate_device_token(session, bearer, required_scope=CAPTURE_WRITE_SCOPE)
        ws = await session.get(Workspace, dev.workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        return ws, None, dev

    principal = await require_auth(request=request, authorization=authorization, x_api_token=x_api_token)
    ws = await get_workspace(request=request, session=session, _auth=principal, x_workspace=x_workspace)
    return ws, principal, None


async def _reject_device_token(authorization: str | None = Header(default=None)) -> None:
    bearer = _extract_bearer(authorization)
    if bearer and bearer.startswith(DEVICE_TOKEN_PREFIX):
        raise HTTPException(
            status_code=403,
            detail={"code": "WEB_AUTH_REQUIRED", "message": "预览确认与写入仅支持 Web 登录会话操作。"},
        )


async def _ensure_non_demo_header(
    _guard: None = Depends(_reject_device_token),
    _principal: AuthenticatedPrincipal = Depends(require_auth),
    x_workspace: str | None = Header(default=None),
) -> None:
    if (x_workspace or "").strip().lower() == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"},
        )


def _prune_staged(now: float) -> None:
    expired = [k for k, v in _STAGED_CAPTURES.items() if float(v.get("expires_at", 0.0)) <= now]
    for k in expired:
        _STAGED_CAPTURES.pop(k, None)
    while len(_STAGED_CAPTURES) > _STAGED_MAX_ENTRIES:
        _STAGED_CAPTURES.popitem(last=False)


def _stage_capture(workspace_id: int, capture_id: str, payload: dict[str, Any]) -> None:
    now = time.monotonic()
    _prune_staged(now)
    key = (workspace_id, capture_id)
    _STAGED_CAPTURES[key] = {**payload, "expires_at": now + _STAGED_TTL_SECONDS}
    _STAGED_CAPTURES.move_to_end(key)


def _get_staged_capture(workspace_id: int, capture_id: str) -> dict[str, Any] | None:
    now = time.monotonic()
    _prune_staged(now)
    item = _STAGED_CAPTURES.get((workspace_id, capture_id))
    if item is None:
        return None
    return {k: v for k, v in item.items() if k != "expires_at"}


class CaptureSectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    heading: str = Field(default="", max_length=200)
    content: str = Field(default="", max_length=32_000)
    kind: str = Field(default="other", max_length=32)


class CaptureCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: str | None = Field(default=None, max_length=128)
    url: str = Field(default="", max_length=2048)
    title: str = Field(default="", max_length=500)
    text: str = Field(default="", max_length=512_000)
    sections: list[CaptureSectionInput] = Field(default_factory=list, max_length=100)
    provider_hint: str = Field(default="", max_length=64)
    target_kind: Literal["auto", "profile_experience", "jd"] = "auto"


class CaptureCommitBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: str | None = Field(default=None, max_length=128)
    target_kind: Literal["profile_experience", "jd"]
    title: str = Field(default="", max_length=255)
    organization: str = Field(default="", max_length=160)
    role: str = Field(default="", max_length=160)
    period: str = Field(default="", max_length=120)
    highlights: list[str] = Field(default_factory=list, max_length=50)
    summary: str = Field(default="", max_length=4000)
    raw_text: str = Field(default="", max_length=200_000)
    url: str = Field(default="", max_length=2048)
    provider: str = Field(default="capture", max_length=64)


@router.post("/captures")
async def create_capture_preview(
    request: Request,
    response: Response,
    auth_ctx: tuple[Workspace, AuthenticatedPrincipal | None, Device | None] = Depends(_resolve_capture_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)
    ws, _principal, dev = auth_ctx

    raw_len_hdr = request.headers.get("content-length")
    if raw_len_hdr and raw_len_hdr.isdigit() and int(raw_len_hdr) > MAX_CAPTURE_PAYLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"code": "PAYLOAD_TOO_LARGE", "message": "抓取内容不能超过 512 KB。"},
        )

    raw_body = await request.body()
    if len(raw_body) > MAX_CAPTURE_PAYLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"code": "PAYLOAD_TOO_LARGE", "message": "抓取内容不能超过 512 KB。"},
        )

    try:
        body = CaptureCreateBody.model_validate_json(raw_body)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    except ValueError as exc:
        raise RequestValidationError([{"type": "json_invalid", "loc": ("body",), "msg": "Invalid JSON"}]) from exc

    cap_id = (body.capture_id or "").strip() if body.capture_id is not None else ""
    if body.capture_id is not None and not cap_id:
        raise HTTPException(status_code=422, detail={"code": "CAPTURE_ID_REQUIRED", "message": "capture_id 不能为空。"})
    if dev is not None and not cap_id:
        raise HTTPException(status_code=422, detail={"code": "CAPTURE_ID_REQUIRED", "message": "插件请求必须提供 capture_id。"})
    if not cap_id:
        cap_id = f"cap_{uuid4().hex[:16]}"

    clean_url = _validate_optional_http_url(body.url)
    sections_dicts = [s.model_dump() for s in body.sections]
    if not body.text.strip() and not body.title.strip() and not sections_dicts:
        raise HTTPException(status_code=422, detail={"code": "EMPTY_CAPTURE_CONTENT", "message": "抓取正文不能为空。"})

    extracted = await extract_capture_preview(
        session=session,
        workspace_id=ws.id,
        url=clean_url,
        title=body.title,
        text=body.text,
        sections=sections_dicts,
        provider_hint=body.provider_hint,
        target_kind=body.target_kind,
    )
    if dev is not None:
        await session.commit()

    result_payload: dict[str, Any] = {
        "ok": True,
        "status": "preview_ready",
        "capture_id": cap_id,
        "secrets_redacted": extracted.secrets_redacted,
        "detected_secret_kinds": list(extracted.detected_secret_kinds),
        "preview": extracted.preview.model_dump(),
    }
    _stage_capture(ws.id, cap_id, result_payload)
    return result_payload


@router.get("/captures/{capture_id}")
async def get_staged_capture_preview(
    capture_id: str,
    response: Response,
    _guard: None = Depends(_reject_device_token),
    _principal: AuthenticatedPrincipal = Depends(require_auth),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    _no_store(response)
    staged = _get_staged_capture(ws.id, capture_id.strip())
    if staged is None:
        raise HTTPException(status_code=404, detail={"code": "CAPTURE_NOT_FOUND", "message": "抓取预览不存在或已过期。"})
    return staged


@router.post("/captures/screenshots")
async def upload_capture_screenshots(
    response: Response,
    files: list[UploadFile] = File(...),
    url: str = Form(default=""),
    title: str = Form(default=""),
    provider_hint: str = Form(default=""),
    target_kind: Literal["auto", "profile_experience", "jd"] = Form(default="auto"),
    capture_id: str | None = Form(default=None),
    auth_ctx: tuple[Workspace, AuthenticatedPrincipal | None, Device | None] = Depends(_resolve_capture_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)
    ws, _principal, dev = auth_ctx

    if not files:
        raise HTTPException(status_code=422, detail={"code": "SCREENSHOT_REQUIRED", "message": "请至少选择 1 张截图。"})
    if len(files) > MAX_SCREENSHOT_IMAGES:
        raise HTTPException(
            status_code=422,
            detail={"code": "TOO_MANY_SCREENSHOTS", "message": f"单次最多上传 {MAX_SCREENSHOT_IMAGES} 张截图。"},
        )

    clean_url = _validate_optional_http_url(url)
    cap_id = (capture_id or "").strip() or f"cap_shot_{uuid4().hex[:14]}"

    validated_images: list[ValidatedImage] = []
    for idx, upload in enumerate(files):
        raw = await upload.read(MAX_SCREENSHOT_BYTES + 1)
        if not raw:
            raise HTTPException(status_code=422, detail={"code": "EMPTY_IMAGE", "message": f"第 {idx + 1} 张图片为空。"})
        if len(raw) > MAX_SCREENSHOT_BYTES:
            raise HTTPException(
                status_code=413,
                detail={"code": "IMAGE_TOO_LARGE", "message": f"单张截图不能超过 {MAX_SCREENSHOT_BYTES // (1024 * 1024)} MiB。"},
            )
        ok, mime, dims, err_code = validate_screenshot_bytes(raw)
        if not ok or dims is None:
            raise HTTPException(
                status_code=422,
                detail={"code": "INVALID_IMAGE", "message": f"第 {idx + 1} 个文件不是有效的图片（{err_code}）。"},
            )
        validated_images.append(
            ValidatedImage(
                name=(upload.filename or f"screenshot_{idx + 1}.png")[:120],
                raw_bytes=raw,
                mime=mime,
                dimensions=dims,
            )
        )

    extracted = await extract_screenshots_preview(
        session=session,
        workspace_id=ws.id,
        images=validated_images,
        url=clean_url,
        title=title,
        provider_hint=provider_hint,
        target_kind=target_kind,
    )
    validated_images.clear()
    if dev is not None:
        await session.commit()

    payload: dict[str, Any] = {
        "ok": True,
        "status": "preview_ready",
        "capture_id": cap_id,
        "image_count": extracted.image_count,
        "dimensions": extracted.dimensions,
        "merged_lines": extracted.merged_lines,
        "secrets_redacted": extracted.secrets_redacted,
        "detected_secret_kinds": list(extracted.detected_secret_kinds),
        "preview": extracted.preview.model_dump(),
    }
    _stage_capture(ws.id, cap_id, payload)
    return payload


@router.post("/captures/commit")
async def commit_capture_preview(
    body: CaptureCommitBody,
    response: Response,
    _guard: None = Depends(_ensure_non_demo_header),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _no_store(response)
    _ensure_not_demo(ws)

    detected: list[str] = []
    clean_url = scrub_text_track(_validate_optional_http_url(body.url), detected)[:2048]
    clean_title = scrub_text_track(body.title, detected).strip()[:255]
    clean_org = scrub_text_track(body.organization, detected).strip()[:160]
    clean_role = scrub_text_track(body.role, detected).strip()[:160]
    clean_period = scrub_text_track(body.period, detected).strip()[:120]
    clean_summary = scrub_text_track(body.summary, detected).strip()[:4000]
    clean_raw_text = scrub_text_track(body.raw_text, detected).strip()[:200_000]
    clean_provider = scrub_text_track(body.provider or "capture", detected).strip()[:64] or "capture"
    clean_highlights = [
        scrub_text_track(item, detected).strip()[:500]
        for item in body.highlights
        if str(item or "").strip()
    ][:50]

    if not any([clean_title, clean_org, clean_role, clean_summary, clean_raw_text, clean_highlights]):
        raise HTTPException(
            status_code=422,
            detail={"code": "EMPTY_COMMIT_PAYLOAD", "message": "请至少保留标题、摘要或一条要点后再保存。"},
        )

    cap_id = (body.capture_id or "").strip() or f"cap_{uuid4().hex[:16]}"

    if body.target_kind == "jd":
        blocks = [
            b
            for b in [
                clean_title,
                f"公司：{clean_org}" if clean_org else "",
                f"岗位：{clean_role}" if clean_role else "",
                clean_summary,
                "\n".join(f"- {h}" for h in clean_highlights) if clean_highlights else "",
                clean_raw_text,
            ]
            if b
        ]
        jd_raw = "\n\n".join(blocks)[:200_000]
        jd_row = JdSource(
            workspace_id=ws.id,
            title=clean_title or clean_role or clean_org or "抓取岗位 JD",
            company=clean_org or None,
            role=(clean_role or ws.target_role or "")[:160] or None,
            level=ws.target_level,
            source_type="url" if clean_url else "paste",
            raw_text=jd_raw,
            parsed={
                "url": clean_url or None,
                "provider": clean_provider,
                "capture_id": cap_id,
                "requirements": clean_highlights,
                "summary": clean_summary,
                "period": clean_period,
            },
            status="RAW",
        )
        session.add(jd_row)
        await session.flush()
        res_id = jd_row.id
    else:
        header = " · ".join(p for p in [clean_org, clean_role, clean_period] if p)
        body_lines = [
            clean_title if clean_title and clean_title not in header else "",
            header,
            clean_summary,
            "\n".join(f"- {h}" for h in clean_highlights) if clean_highlights else "",
            clean_raw_text if not clean_highlights and not clean_summary else "",
        ]
        mem_content = "\n".join(line for line in body_lines if line).strip()[:4000]
        mem = MemoryItem(
            workspace_id=ws.id,
            mtype="EpisodicNote",
            content=mem_content,
            tier=MemoryItem.TIER_LONG_TERM,
            source="USER",
            source_ref=(clean_url or f"capture:{cap_id}")[:255],
            status=MemoryItem.STATUS_ACTIVE,
            meta={
                "resource_kind": "profile_experience",
                "title": clean_title or header or "个人经历",
                "organization": clean_org,
                "role": clean_role,
                "period": clean_period,
                "highlights": clean_highlights,
                "summary": clean_summary,
                "source_url": clean_url,
                "provider": clean_provider,
                "capture_id": cap_id,
                "provenance": "user_statement",
            },
        )
        session.add(mem)
        await session.flush()
        res_id = mem.id

    await session.commit()
    _STAGED_CAPTURES.pop((ws.id, cap_id), None)
    if body.target_kind in ("jd", "project"):
        from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync

        schedule_workspace_asset_sync(ws.id)
    return {
        "ok": True,
        "status": "committed",
        "capture_id": cap_id,
        "resource_kind": body.target_kind,
        "resource_id": res_id,
        "secrets_redacted": bool(detected),
        "detected_secret_kinds": detected,
        "client_effects": [{"type": "refresh_context"}],
    }


__all__ = ["MAX_CAPTURE_PAYLOAD_BYTES", "router"]
