"""Tier-B Domain Packs catalog & Workspace Sparse Overlay API (`/api/v1/packs`)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.registry import get_harness_registry
from app.ai.packs import DEFAULT_PACK_ID, LoadedPack, PackRegistry
from app.api.deps import get_session, get_workspace, get_workspace_principal
from app.domains.authoring.pack_overlay_ops import (
    apply_workspace_pack_overlay_patch,
    reset_workspace_pack_overlay,
    serialize_workspace_pack_overlay,
)
from app.domains.authoring.validators import AuthoringValidationError
from app.domains.config_control.audit import record_config_audit
from app.models import Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.runtime.product_boundary import PRODUCT_CAPABILITIES, get_product_capability_matrix
from app.platform.workspace.authored_store import AuthoredVersionConflictError

router = APIRouter(prefix="/packs", tags=["packs"])


class PackOverlayImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patch: dict[str, Any] = Field(default_factory=dict)
    replace: bool = Field(default=True)
    expected_version: int | None = Field(default=None, ge=0)
    summary: str = Field(default="通过设置页导入/更新 /pack 自定义补丁", max_length=200)


class PackOverlayResetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sections: list[str] | None = Field(default=None, max_length=24)
    expected_version: int | None = Field(default=None, ge=0)


def _ensure_packs_loaded() -> PackRegistry:
    reg = get_harness_registry()
    if not reg.packs.all():
        reg.packs.load_default_packs()
    return reg.packs


def _pack_capability_status(pack_id: str) -> str:
    for entry in PRODUCT_CAPABILITIES.values():
        if entry.get("pack_id") == pack_id:
            return str(entry.get("status") or "frozen")
    return "active_new" if pack_id == DEFAULT_PACK_ID else "historical_readonly"


def serialize_pack_summary(pack: LoadedPack) -> dict[str, Any]:
    m = pack.manifest
    cap_status = _pack_capability_status(m.id)
    creation_enabled = cap_status == "active_new"
    return {
        "id": m.id,
        "creation_enabled": creation_enabled,
        "lifecycle": "active" if creation_enabled else "historical",
        "capability_status": cap_status,
        "version": m.version,
        "name_zh": m.name_zh,
        "name_en": m.name_en,
        "description_zh": m.description_zh,
        "description_en": m.description_en,
        "industry_key": m.industry_key,
        "legacy_industry_aliases": list(m.legacy_industry_aliases),
        "default_practical_format": m.default_practical_format,
        "is_default": m.is_default,
        "tracks": [t.model_dump() for t in m.tracks],
        "allowed_tools": list(m.allowed_tools),
        "workflows": list(m.workflows),
        "pack_skills": list(m.pack_skills),
        "skills": [
            {
                "name": sk.name,
                "title": sk.title,
                "description": sk.description,
                "command": sk.command or f"/{sk.name}",
                "tags": list(sk.tags),
                "pack_id": m.id,
            }
            for sk in pack.skills.values()
        ],
        "ui_capabilities": m.ui_capabilities.model_dump(),
        "project_dimensions": list(m.project_dimensions),
        "settings_defaults": dict(m.settings_defaults),
    }


def serialize_pack_detail(pack: LoadedPack) -> dict[str, Any]:
    base = serialize_pack_summary(pack)
    base["competencies"] = [d.model_dump() for d in pack.competencies.domains]
    base["rubrics"] = [r.model_dump() for r in pack.rubrics]
    base["grill_trees"] = [t.model_dump() for t in pack.grill_trees]
    base["starter_question_count"] = len(pack.starter_bank.questions)
    return base


@router.get("")
async def list_packs() -> dict[str, Any]:
    packs_reg = _ensure_packs_loaded()
    all_packs = packs_reg.all()
    default_pack = packs_reg.get_default()
    return {
        "default_pack_id": default_pack.manifest.id if default_pack is not None else DEFAULT_PACK_ID,
        "packs": [serialize_pack_summary(p) for p in all_packs],
        "capabilities": get_product_capability_matrix(),
    }


@router.get("/overlay/active")
async def get_active_pack_overlay(
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    try:
        return await serialize_workspace_pack_overlay(session, ws.id)
    except AuthoringValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.to_error_dict()) from exc


@router.put("/overlay/active")
async def put_active_pack_overlay(
    body: PackOverlayImportBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READONLY", "message": "演示工作区不支持修改职业包自定义补丁。"},
        )
    if not body.patch:
        raise HTTPException(
            status_code=422,
            detail={"code": "PACK_OVERLAY_EMPTY_PATCH", "message": "导入的补丁 JSON 不能为空。"},
        )
    try:
        result = await apply_workspace_pack_overlay_patch(
            session, ws.id, patch=body.patch, replace=body.replace,
            expected_version=body.expected_version, summary=body.summary,
        )
    except AuthoredVersionConflictError as exc:
        raise HTTPException(status_code=409, detail={"code": "AUTHORED_VERSION_CONFLICT", "message": str(exc)}) from exc
    except AuthoringValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.to_error_dict()) from exc
    await record_config_audit(
        session,
        workspace_id=ws.id,
        domain="authoring",
        action="pack_overlay.import" if body.replace else "pack_overlay.patch",
        summary=str(result.get("summary") or body.summary)[:160],
        risk_tier="T2",
        target_ref=str(result.get("target_ref") or f"pack_overlay:{result.get('pack_id')}"),
        before={
            "_undo_kind": "resource_op",
            "_resource_kind": "pack_overlay",
            "_undo_op": "patch",
            "op": "patch",
            "before": result.get("before") or {},
        },
        after=result.get("after"),
        undo_supported=True,
        actor_account_id=getattr(principal, "account_id", None),
    )
    await session.commit()
    return await serialize_workspace_pack_overlay(session, ws.id)


@router.post("/overlay/reset")
async def post_reset_active_pack_overlay(
    body: PackOverlayResetBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READONLY", "message": "演示工作区不支持重置职业包自定义补丁。"},
        )
    try:
        result = await reset_workspace_pack_overlay(
            session, ws.id, sections=body.sections, expected_version=body.expected_version,
        )
    except AuthoredVersionConflictError as exc:
        raise HTTPException(status_code=409, detail={"code": "AUTHORED_VERSION_CONFLICT", "message": str(exc)}) from exc
    except AuthoringValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.to_error_dict()) from exc
    await record_config_audit(
        session,
        workspace_id=ws.id,
        domain="authoring",
        action="pack_overlay.reset",
        summary=str(result.get("summary") or "重置职业包自定义补丁")[:160],
        risk_tier="T2",
        target_ref=str(result.get("target_ref") or f"pack_overlay:{result.get('pack_id')}"),
        before={
            "_undo_kind": "resource_op",
            "_resource_kind": "pack_overlay",
            "_undo_op": "reset",
            "op": "reset",
            "before": result.get("before") or {},
        },
        after=result.get("after"),
        undo_supported=True,
        actor_account_id=getattr(principal, "account_id", None),
    )
    await session.commit()
    return await serialize_workspace_pack_overlay(session, ws.id)


@router.get("/{pack_id}")
async def get_pack(pack_id: str) -> dict[str, Any]:
    packs_reg = _ensure_packs_loaded()
    pack = packs_reg.get_loaded(pack_id)
    if pack is None:
        raise HTTPException(status_code=404, detail={"code": "PACK_NOT_FOUND", "message": f"Pack {pack_id!r} not found"})
    return serialize_pack_detail(pack)
