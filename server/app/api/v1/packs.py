"""Read-only Tier-B Domain Packs catalog API (`/api/v1/packs`)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.ai.harness.registry import get_harness_registry
from app.ai.packs import DEFAULT_PACK_ID, LoadedPack, PackRegistry
from app.platform.runtime.product_boundary import PRODUCT_CAPABILITIES, get_product_capability_matrix

router = APIRouter(prefix="/packs", tags=["packs"])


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


@router.get("/{pack_id}")
async def get_pack(pack_id: str) -> dict[str, Any]:
    packs_reg = _ensure_packs_loaded()
    pack = packs_reg.get_loaded(pack_id)
    if pack is None:
        raise HTTPException(status_code=404, detail={"code": "PACK_NOT_FOUND", "message": f"Pack {pack_id!r} not found"})
    return serialize_pack_detail(pack)
