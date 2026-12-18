"""RAG retrieval enhancement settings API (`/api/v1/settings/rag`)."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.settings_store import (
    RagSettingsError,
    reset_local_rag_settings,
    save_local_rag_settings,
    serialize_rag_settings,
    test_rag_connection,
)
from app.api.deps import get_workspace, require_auth, require_local_owner
from app.db import get_session
from app.models import Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal

router = APIRouter()


class RagSettingsUpdate(BaseModel):
    api_key: str | None = None
    base_url: str | None = None
    embedding_model: str | None = None
    rerank_model: str | None = None
    embedding_dim: int | None = None


def _reject_demo(ws: Workspace) -> None:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"},
        )


@router.get("/settings/rag")
async def get_rag_settings(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    return await serialize_rag_settings(session, ws.id, is_owner=scope.is_owner)


@router.put("/settings/rag", dependencies=[Depends(require_local_owner)])
async def update_rag_settings(
    body: RagSettingsUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    _reject_demo(ws)
    try:
        return await save_local_rag_settings(
            session,
            ws.id,
            api_key=body.api_key,
            base_url=body.base_url,
            embedding_model=body.embedding_model,
            rerank_model=body.rerank_model,
            embedding_dim=body.embedding_dim,
        )
    except RagSettingsError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc


@router.delete("/settings/rag", dependencies=[Depends(require_local_owner)])
async def delete_rag_settings(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    _reject_demo(ws)
    try:
        return await reset_local_rag_settings(session, ws.id)
    except RagSettingsError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc


@router.post("/settings/rag/test", dependencies=[Depends(require_local_owner)])
async def probe_rag_settings(
    body: RagSettingsUpdate | None = Body(default=None),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    _reject_demo(ws)
    payload = body or RagSettingsUpdate()
    try:
        return await test_rag_connection(
            session,
            ws.id,
            api_key=payload.api_key,
            base_url=payload.base_url,
            embedding_model=payload.embedding_model,
            rerank_model=payload.rerank_model,
            embedding_dim=payload.embedding_dim,
        )
    except RagSettingsError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
