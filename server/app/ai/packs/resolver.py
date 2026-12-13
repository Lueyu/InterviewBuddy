"""Workspace -> Domain Pack ID and PackContract resolution helpers (ai layer)."""
from __future__ import annotations

from typing import Any

from app.ai.harness.contracts.specs import PackContract
from app.ai.packs.registry import PackRegistry

DEFAULT_PACK_ID = "ai-engineering"
CONSULTING_PACK_ID = "management-consulting"

_LEGACY_INDUSTRY_TO_PACK: dict[str, str] = {
    "tech_ai": DEFAULT_PACK_ID,
    "general": DEFAULT_PACK_ID,
    "ai-engineering": DEFAULT_PACK_ID,
    "management_consulting": CONSULTING_PACK_ID,
    "management-consulting": CONSULTING_PACK_ID,
    "finance_consulting": CONSULTING_PACK_ID,
    "finance": CONSULTING_PACK_ID,
    "consulting": CONSULTING_PACK_ID,
    "product_design": CONSULTING_PACK_ID,
    "product": CONSULTING_PACK_ID,
    "marketing_sales": CONSULTING_PACK_ID,
    "public_education": CONSULTING_PACK_ID,
    "healthcare_bio": CONSULTING_PACK_ID,
    "medical": CONSULTING_PACK_ID,
    "hardware_supply": CONSULTING_PACK_ID,
    "corporate_functions": CONSULTING_PACK_ID,
    "law": CONSULTING_PACK_ID,
    "design": CONSULTING_PACK_ID,
}

_FALLBACK_PACK_TO_INDUSTRY: dict[str, str] = {
    DEFAULT_PACK_ID: "tech_ai",
    CONSULTING_PACK_ID: "management_consulting",
}


def _active_pack_registry(registry: PackRegistry | None = None) -> PackRegistry:
    if registry is not None:
        return registry
    from app.ai.harness.registry import get_harness_registry

    return get_harness_registry().packs


def pack_id_for_industry(
    industry_key: str | None,
    *,
    registry: PackRegistry | None = None,
) -> str:
    reg = _active_pack_registry(registry)
    loaded = reg.find_by_industry(industry_key)
    if loaded is not None:
        return loaded.manifest.id
    clean = (industry_key or "").strip().lower()
    if clean in _LEGACY_INDUSTRY_TO_PACK:
        return _LEGACY_INDUSTRY_TO_PACK[clean]
    default_pack = reg.get_default()
    if default_pack is not None:
        return default_pack.manifest.id
    return DEFAULT_PACK_ID


def industry_key_for_pack(
    pack_id: str | None,
    *,
    registry: PackRegistry | None = None,
) -> str:
    reg = _active_pack_registry(registry)
    loaded = reg.get_loaded(pack_id)
    if loaded is not None:
        return loaded.manifest.industry_key
    clean = (pack_id or "").strip().lower()
    return _FALLBACK_PACK_TO_INDUSTRY.get(clean, "tech_ai")


def resolve_pack_id_for_workspace(
    ws: Any,
    *,
    industry_key: str | None = None,
    registry: PackRegistry | None = None,
) -> str:
    reg = _active_pack_registry(registry)
    if isinstance(ws, str):
        # A supplied pack ID is an explicit binding, not a legacy workspace
        # whose schema supplied the AI default while retaining its old industry.
        return ws.strip() or pack_id_for_industry(industry_key, registry=reg)

    raw_pack = str(getattr(ws, "pack_id", "") or "").strip()
    raw_ind = industry_key if industry_key is not None else getattr(ws, "industry_key", None)
    if raw_pack:
        if raw_pack == DEFAULT_PACK_ID:
            # The existing pack migration uses this same legacy mapping. Resolve
            # it before registry lookup so warming/clearing a cache cannot change
            # a workspace's product boundary. Explicit AI selection already
            # synchronizes industry_key to tech_ai in settings/onboarding.
            legacy = _LEGACY_INDUSTRY_TO_PACK.get(str(raw_ind or "").strip().lower())
            if legacy is not None:
                return legacy
        return raw_pack
    return pack_id_for_industry(str(raw_ind or ""), registry=reg)


def resolve_pack_contract(
    pack_id: str | None = None,
    *,
    industry_key: str | None = None,
    registry: PackRegistry | None = None,
) -> PackContract | None:
    reg = _active_pack_registry(registry)
    if pack_id:
        contract = reg.get(pack_id)
        if contract is not None:
            return contract
    if industry_key:
        loaded = reg.find_by_industry(industry_key)
        if loaded is not None:
            return loaded.contract
    return None


__all__ = [
    "CONSULTING_PACK_ID",
    "DEFAULT_PACK_ID",
    "industry_key_for_pack",
    "pack_id_for_industry",
    "resolve_pack_contract",
    "resolve_pack_id_for_workspace",
]
