"""HTTP endpoints for upward ProjectCard v1 import and read access."""
from __future__ import annotations

import inspect
import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace, require_auth
from app.db import get_session
from app.domains.devices.service import authenticate_device_token, is_device_token
from app.domains.project.card_import import import_project_card
from app.domains.project.card_schema import CardPayloadTooLargeError, validate_card_payload_bytes
from app.models import ProjectCard, Workspace

router = APIRouter(tags=["project-cards"])


def _card_summary_view(row: ProjectCard) -> dict[str, Any]:
    return {
        "id": row.id,
        "card_id": row.card_id,
        "project_id": row.project_id,
        "schema_version": row.schema_version,
        "phase": row.phase,
        "commit_sha": row.commit_sha,
        "repo_name": row.repo_name,
        "summary": row.summary,
        "answerability_score": row.answerability_score,
        "coverage": row.coverage_json,
        "authorship": row.authorship_json,
        "risks": row.risks_json,
        "redaction_report": row.redaction_report,
        "source": row.source,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _resolve_card_import_target(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_token: str | None = Header(default=None),
    x_workspace: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> tuple[Workspace, int | None]:
    bearer = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
    if is_device_token(bearer):
        device = await authenticate_device_token(session, bearer, required_scope="cards:write")
        ws = await session.get(Workspace, device.workspace_id)
        if ws is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        if ws.is_demo or ws.slug == "demo":
            raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览。")
        return ws, device.id
    ws_override = request.app.dependency_overrides.get(get_workspace)
    if ws_override is not None:
        ws = await ws_override() if inspect.iscoroutinefunction(ws_override) else ws_override()
        return ws, None
    principal = await require_auth(request=request, authorization=authorization, x_api_token=x_api_token)
    ws = await get_workspace(request=request, session=session, _auth=principal, x_workspace=x_workspace)
    return ws, None


@router.post("/project-cards/import")
async def import_project_card_endpoint(
    request: Request,
    target: tuple[Workspace, int | None] = Depends(_resolve_card_import_target),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ws, device_id = target
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览。")
    require_pack_capability(ws, "repo_scan")

    raw_bytes = await request.body()
    try:
        validate_card_payload_bytes(raw_bytes)
    except CardPayloadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="无效的 JSON 请求体") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="ProjectCard 必须是 JSON 对象")

    try:
        return await import_project_card(session, ws, payload, device_id=device_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CardPayloadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/project-cards")
async def list_project_cards(
    project_id: int | None = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    require_pack_capability(ws, "repo_scan")
    stmt = select(ProjectCard).where(ProjectCard.workspace_id == ws.id)
    if project_id is not None:
        stmt = stmt.where(ProjectCard.project_id == project_id)
    rows = (await session.scalars(stmt.order_by(ProjectCard.updated_at.desc(), ProjectCard.id.desc()).limit(100))).all()
    return {"items": [_card_summary_view(r) for r in rows]}


@router.get("/project-cards/{card_pk}")
async def get_project_card(
    card_pk: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    require_pack_capability(ws, "repo_scan")
    row = await session.scalar(
        select(ProjectCard).where(ProjectCard.id == card_pk, ProjectCard.workspace_id == ws.id)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="project card not found")
    return {**_card_summary_view(row), "card": row.card_json}
