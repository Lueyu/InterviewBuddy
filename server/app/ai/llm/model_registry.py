"""v2 多供应商模型注册表、旧单模型配置无损升级、加解密持久化与主/轻量槽位解析。"""
from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.endpoint_config import resolve_llm_config
from app.ai.llm.presets import (
    PROVIDER_PRESETS,
    detect_preset_id,
    find_preset_price,
    model_capabilities_for,
    normalize_base_url,
    serialize_presets,
)
from app.config import get_settings
from app.platform.auth.secret_storage import SecretStorageError, open_setting, seal_setting
from app.platform.runtime.edge_llm_bridge import resolve_edge_daemon_llm
from app.platform.runtime.local_byok import resolve_local_byok_llm
from app.platform.runtime.profile import get_profile_defaults

LLM_REGISTRY_VERSION = 2
LLM_REGISTRY_SETTING_KEY = "llm_registry"
_SLUG_CLEAN_RE = re.compile(r"[^a-zA-Z0-9_.-]+")


def _legacy_ws_llm_key(workspace_id: int) -> str:
    return f"ws:{workspace_id}:llm"


def workspace_llm_registry_key(workspace_id: int) -> str:
    return f"ws:{workspace_id}:llm_registry"


def _clean_provider_id(raw: str | None, fallback: str = "custom") -> str:
    return _SLUG_CLEAN_RE.sub("-", str(raw or "").strip().lower()).strip("-.")[:64] or fallback


def make_model_entry_id(provider_id: str, model: str) -> str:
    pid, m = _clean_provider_id(provider_id), str(model or "").strip()
    return f"{pid}::{m}" if pid and m else m


def _seal_context_key(storage_key: str) -> str:
    """Map registry keys into secret_storage's authenticated `llm:*` family."""
    if storage_key == LLM_REGISTRY_SETTING_KEY:
        return "llm:registry"
    if storage_key.startswith("ws:") and storage_key.endswith(":llm_registry"):
        return f"llm:registry:ws:{storage_key.split(':')[1]}"
    return storage_key if storage_key.startswith("llm:") or storage_key == "llm" else f"llm:{storage_key}"


def _preset_lookup(provider: str, base_url: str) -> tuple[str, dict[str, dict[str, str]]]:
    preset_id = detect_preset_id(provider, base_url)
    for preset in PROVIDER_PRESETS:
        if preset.id == preset_id or (not preset.custom and preset.provider == provider.lower()):
            return preset.name, {
                m.id: {"label": m.label, "input_cny_per_million": m.input_cny_per_million, "output_cny_per_million": m.output_cny_per_million}
                for m in preset.models
            }
    return provider or "Custom", {}


def _normalize_capabilities(model: str, raw_caps: Any) -> dict[str, bool]:
    base = model_capabilities_for(model)
    if isinstance(raw_caps, Mapping):
        for key in ("vision", "native_pdf", "reasoning"):
            if isinstance(raw_caps.get(key), bool):
                base[key] = base[key] or bool(raw_caps[key])
    return base


def enrich_local_byok_capabilities(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Merge canonical model capability heuristics onto ephemeral browser-local BYOK entries."""
    caps = _normalize_capabilities(str(entry.get("model") or ""), entry.get("capabilities"))
    return {
        **entry,
        "capabilities": caps,
        "vision": caps["vision"],
        "native_pdf": caps["native_pdf"],
        "reasoning": caps["reasoning"],
    }


def _normalize_model_entry(
    provider_id: str, provider: str, base_url: str, raw_model: Mapping[str, Any], preset_models: Mapping[str, dict[str, str]]
) -> dict[str, Any] | None:
    model_name = str(raw_model.get("model") or raw_model.get("id") or "").strip()
    if "::" in model_name:
        model_name = model_name.split("::", 1)[1].strip()
    if not model_name:
        return None
    pinfo = preset_models.get(model_name, {})
    return {
        "id": make_model_entry_id(provider_id, model_name),
        "model": model_name,
        "label": str(raw_model.get("label") or pinfo.get("label") or model_name).strip(),
        "enabled": bool(raw_model.get("enabled", True)),
        "capabilities": _normalize_capabilities(model_name, raw_model.get("capabilities")),
    }


def normalize_llm_registry_payload(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Losslessly normalize a v2 multi-provider registry or upgrade a legacy `{provider, base_url, model, api_key}` dict."""
    empty: dict[str, Any] = {"version": LLM_REGISTRY_VERSION, "default_model_id": None, "fast_model_id": None, "providers": []}
    if not isinstance(raw, Mapping) or not raw:
        return empty

    if isinstance(raw.get("providers"), list):
        providers_out: list[dict[str, Any]] = []
        seen_pids: set[str] = set()
        enabled_ids: list[str] = []
        enabled_with_key: list[str] = []
        for entry in raw.get("providers") or ():
            if not isinstance(entry, Mapping):
                continue
            ptype = str(entry.get("provider") or entry.get("id") or "custom").strip().lower()
            pid = _clean_provider_id(entry.get("id") or ptype)
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
            base_url, api_key = normalize_base_url(entry.get("base_url")), str(entry.get("api_key") or "").strip()
            pname, pmodels = _preset_lookup(ptype, base_url)
            models_out: list[dict[str, Any]] = []
            seen_mids: set[str] = set()
            for raw_m in entry.get("models") or ():
                if not isinstance(raw_m, Mapping):
                    continue
                norm_m = _normalize_model_entry(pid, ptype, base_url, raw_m, pmodels)
                if norm_m is None or norm_m["id"] in seen_mids:
                    continue
                seen_mids.add(norm_m["id"])
                models_out.append(norm_m)
                if norm_m["enabled"]:
                    enabled_ids.append(norm_m["id"])
                    if api_key:
                        enabled_with_key.append(norm_m["id"])
            providers_out.append({
                "id": pid, "provider": ptype, "name": str(entry.get("name") or entry.get("label") or pname).strip(),
                "base_url": base_url, "api_key": api_key, "models": models_out,
            })
        valid = set(enabled_ids)
        default_id = str(raw.get("default_model_id") or "").strip() or None
        if default_id not in valid:
            default_id = enabled_with_key[0] if enabled_with_key else (enabled_ids[0] if enabled_ids else None)
        fast_id = str(raw.get("fast_model_id") or "").strip() or None
        return {"version": LLM_REGISTRY_VERSION, "default_model_id": default_id, "fast_model_id": fast_id if fast_id in valid else None, "providers": providers_out}

    ptype, base_url = str(raw.get("provider") or "").strip().lower(), normalize_base_url(raw.get("base_url"))
    model_name, api_key = str(raw.get("model") or "").strip(), str(raw.get("api_key") or "").strip()
    if not (ptype or model_name or api_key):
        return empty
    pid = _clean_provider_id(ptype or detect_preset_id(ptype, base_url))
    ptype = ptype or pid
    pname, pmodels = _preset_lookup(ptype, base_url)
    norm_m = _normalize_model_entry(pid, ptype, base_url, {"model": model_name, "enabled": True}, pmodels) if model_name else None
    return {
        "version": LLM_REGISTRY_VERSION, "default_model_id": norm_m["id"] if norm_m else None, "fast_model_id": None,
        "providers": [{"id": pid, "provider": ptype, "name": pname, "base_url": base_url, "api_key": api_key, "models": [norm_m] if norm_m else []}],
    }


def _find_entry(
    registry: Mapping[str, Any],
    target_id: str | None,
    *,
    require_api_key: bool = True,
    allow_bare_fallback: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    target = str(target_id or "").strip()
    if not target:
        return None
    for prov in registry.get("providers") or ():
        if require_api_key and not prov.get("api_key"):
            continue
        for m in prov.get("models") or ():
            if m.get("enabled") and (m.get("id") == target or m.get("model") == target):
                return prov, m
    if allow_bare_fallback and "::" in target:
        bare = target.split("::", 1)[1].strip()
        if bare:
            matches = [
                (prov, m)
                for prov in registry.get("providers") or ()
                if (not require_api_key or prov.get("api_key"))
                for m in prov.get("models") or ()
                if m.get("enabled") and m.get("model") == bare
            ]
            if len(matches) == 1:
                return matches[0]
    return None


def _extract_slot_tuple(
    registry: Mapping[str, Any], *, slot: Literal["primary", "fast"] = "primary", override_model_id: str | None = None, require_api_key: bool = True
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    for candidate in (override_model_id, registry.get("fast_model_id") if slot == "fast" else None, registry.get("default_model_id")):
        if (hit := _find_entry(registry, candidate, require_api_key=require_api_key)) is not None:
            return hit
    for prov in registry.get("providers") or ():
        if require_api_key and not prov.get("api_key"):
            continue
        for m in prov.get("models") or ():
            if m.get("enabled"):
                return prov, m
    return None


async def _is_eval_workspace(session: AsyncSession, workspace_id: int | None) -> bool:
    if workspace_id is None:
        return False
    from app.models.workspace import Workspace

    val = await session.scalar(select(Workspace.is_eval).where(Workspace.id == workspace_id))
    return bool(val)


async def _load_registry_from_session_with_origin(
    session: AsyncSession, workspace_id: int | None
) -> tuple[dict[str, Any], Literal["registry", "legacy", "env", "empty"]]:
    from app.models import AppSetting

    if not get_profile_defaults().allows_cloud_byok_persistence and not await _is_eval_workspace(session, workspace_id):
        if workspace_id is None:
            env_cfg = resolve_llm_config(get_settings())
            if env_cfg.get("provider") and (env_cfg.get("api_key") or env_cfg.get("model")):
                return normalize_llm_registry_payload(env_cfg), "env"
        return normalize_llm_registry_payload(None), "empty"

    storage_key = LLM_REGISTRY_SETTING_KEY if workspace_id is None else workspace_llm_registry_key(workspace_id)
    row = (await session.execute(select(AppSetting).where(AppSetting.key == storage_key))).scalar_one_or_none()
    if row is not None:
        if not isinstance(row.value, dict):
            raise SecretStorageError()
        return normalize_llm_registry_payload(open_setting(_seal_context_key(storage_key), row.value)), "registry"

    legacy_key = "llm" if workspace_id is None else _legacy_ws_llm_key(workspace_id)
    legacy_row = (await session.execute(select(AppSetting).where(AppSetting.key == legacy_key))).scalar_one_or_none()
    if legacy_row is not None:
        if not isinstance(legacy_row.value, dict):
            raise SecretStorageError()
        opened_legacy = open_setting(legacy_key, legacy_row.value)
        if workspace_id is None:
            opened_legacy = resolve_llm_config(get_settings(), opened_legacy)
        return normalize_llm_registry_payload(opened_legacy), "legacy"

    if workspace_id is None:
        env_cfg = resolve_llm_config(get_settings())
        if env_cfg.get("provider") and (env_cfg.get("api_key") or env_cfg.get("model")):
            return normalize_llm_registry_payload(env_cfg), "env"
    return normalize_llm_registry_payload(None), "empty"


async def _load_registry_from_session(session: AsyncSession, workspace_id: int | None) -> dict[str, Any]:
    reg, _ = await _load_registry_from_session_with_origin(session, workspace_id)
    return reg


async def get_llm_registry(workspace_id: int | None = None, *, session: AsyncSession | None = None) -> dict[str, Any]:
    """Load the normalized v2 registry for global (`workspace_id=None`) or workspace BYOK scope."""
    if session is not None:
        return await _load_registry_from_session(session, workspace_id)
    from app.db import SessionLocal

    async with SessionLocal() as owned:
        return await _load_registry_from_session(owned, workspace_id)


async def _persist_registry_with_session(session: AsyncSession, normalized: dict[str, Any], *, workspace_id: int | None) -> None:
    from app.models import AppSetting

    if not get_profile_defaults().allows_cloud_byok_persistence and not await _is_eval_workspace(session, workspace_id):
        return

    storage_key = LLM_REGISTRY_SETTING_KEY if workspace_id is None else workspace_llm_registry_key(workspace_id)
    sealed_reg = seal_setting(_seal_context_key(storage_key), normalized)
    row = (await session.execute(select(AppSetting).where(AppSetting.key == storage_key).with_for_update())).scalar_one_or_none()
    if row is not None:
        row.value = sealed_reg
    else:
        session.add(AppSetting(key=storage_key, value=sealed_reg))

    legacy_key = "llm" if workspace_id is None else _legacy_ws_llm_key(workspace_id)
    primary = _extract_slot_tuple(normalized, slot="primary", require_api_key=True)
    if primary is not None:
        prov, model_entry = primary
        sealed_legacy = seal_setting(legacy_key, {"provider": prov["provider"], "base_url": prov["base_url"], "model": model_entry["model"], "api_key": prov["api_key"]})
        legacy_row = (await session.execute(select(AppSetting).where(AppSetting.key == legacy_key).with_for_update())).scalar_one_or_none()
        if legacy_row is not None:
            legacy_row.value = sealed_legacy
        else:
            session.add(AppSetting(key=legacy_key, value=sealed_legacy))
    elif not normalized["providers"]:
        await session.execute(delete(AppSetting).where(AppSetting.key == legacy_key))


async def save_llm_registry(
    payload: Mapping[str, Any], *, workspace_id: int | None = None, session: AsyncSession | None = None, commit: bool = True
) -> dict[str, Any]:
    """Encrypt and save the v2 registry (`llm_registry`), syncing the primary slot back to legacy `llm`."""
    normalized = normalize_llm_registry_payload(payload)
    if session is not None:
        await _persist_registry_with_session(session, normalized, workspace_id=workspace_id)
        await (session.commit() if commit else session.flush())
    else:
        from app.db import SessionLocal

        async with SessionLocal() as owned:
            await _persist_registry_with_session(owned, normalized, workspace_id=workspace_id)
            await owned.commit()
    if workspace_id is None:
        from app.ai.llm.adapter.config_store import set_llm_config_cache

        set_llm_config_cache(None)
    return normalized


def _format_effective_config(
    prov: Mapping[str, Any], model_entry: Mapping[str, Any], *, slot: str, source: str, extra: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    caps = _normalize_capabilities(model_entry["model"], model_entry.get("capabilities"))
    out: dict[str, Any] = {
        "provider": prov["provider"], "provider_id": prov["id"], "base_url": prov["base_url"],
        "model": model_entry["model"], "model_id": model_entry["id"], "label": model_entry["label"],
        "api_key": prov["api_key"], "capabilities": caps, "vision": caps["vision"], "native_pdf": caps["native_pdf"],
        "reasoning": caps["reasoning"], "slot": slot, "source": source,
    }
    if extra:
        out.update(extra)
    return out


async def resolve_effective_llm_config(
    workspace_id: int | None = None, *, slot: Literal["primary", "fast"] = "primary", override_model_id: str | None = None, is_owner: bool = True, session: AsyncSession | None = None
) -> dict[str, Any]:
    """Resolve effective LLM credentials + capabilities for primary/fast slot or per-turn override."""
    clean_override = str(override_model_id or "").strip() or None
    if clean_override and clean_override.startswith("edge::"):
        edge_explicit = resolve_edge_daemon_llm(workspace_id, slot=slot, override_model_id=clean_override)
        if edge_explicit is not None:
            return edge_explicit
    if clean_override and clean_override.startswith("local::"):
        local_explicit = resolve_local_byok_llm(slot=slot, override_model_id=clean_override)
        if local_explicit is not None:
            return enrich_local_byok_capabilities(local_explicit)
    if (local_hit := resolve_local_byok_llm(slot=slot, override_model_id=clean_override)) is not None:
        return enrich_local_byok_capabilities(local_hit)
    if (edge_hit := resolve_edge_daemon_llm(workspace_id, slot=slot, override_model_id=clean_override)) is not None:
        return edge_hit

    ws_reg: dict[str, Any] | None = None
    ws_origin: Literal["registry", "legacy", "env", "empty"] = "empty"
    if workspace_id is not None:
        if session is not None:
            ws_reg, ws_origin = await _load_registry_from_session_with_origin(session, workspace_id)
        else:
            from app.db import SessionLocal

            async with SessionLocal() as owned:
                ws_reg, ws_origin = await _load_registry_from_session_with_origin(owned, workspace_id)

    global_reg: dict[str, Any] | None = None
    global_origin: Literal["registry", "legacy", "env", "empty"] = "empty"
    global_source: str | None = None
    global_extra: dict[str, Any] | None = None

    async def _ensure_global() -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
        nonlocal global_reg, global_origin, global_source, global_extra
        if global_reg is not None or global_source == "denied":
            return (None if global_source == "denied" else global_reg), global_source, global_extra
        if workspace_id is None or is_owner:
            if session is not None:
                global_reg, global_origin = await _load_registry_from_session_with_origin(session, None)
            else:
                from app.db import SessionLocal

                async with SessionLocal() as owned:
                    global_reg, global_origin = await _load_registry_from_session_with_origin(owned, None)
            global_source = "db" if workspace_id is None else "owner_default"
            return global_reg, global_source, None
        from app.ai.llm.adapter.config_store import get_llm_sharing_config

        sharing = await get_llm_sharing_config()
        if not sharing["enabled"]:
            global_source = "denied"
            return None, "denied", None
        if session is not None:
            global_reg, global_origin = await _load_registry_from_session_with_origin(session, None)
        else:
            from app.db import SessionLocal

            async with SessionLocal() as owned:
                global_reg, global_origin = await _load_registry_from_session_with_origin(owned, None)
        global_source = "shared"
        global_extra = None
        return global_reg, global_source, global_extra

    def _unavailable() -> dict[str, Any]:
        return {
            "provider": "", "provider_id": "", "base_url": "", "model": "", "model_id": None, "label": "", "api_key": "",
            "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
            "vision": False, "native_pdf": False, "reasoning": False, "slot": slot, "source": "none",
        }

    configured_byok = bool(ws_origin == "registry" and ws_reg and ws_reg.get("providers"))
    clean_override = str(override_model_id or "").strip() or None
    if clean_override:
        if ws_reg is not None:
            if (hit := _find_entry(ws_reg, clean_override, require_api_key=True)) is not None:
                return _format_effective_config(hit[0], hit[1], slot=slot, source="byok")
            if configured_byok:
                # Selecting a model never grants permission to switch billing accounts.
                if "::" in clean_override and _find_entry(ws_reg, clean_override, require_api_key=False) is None:
                    hit = _find_entry(ws_reg, clean_override, require_api_key=True, allow_bare_fallback=True)
                    if hit is not None:
                        return _format_effective_config(hit[0], hit[1], slot=slot, source="byok")
                return _unavailable()
        g_reg, g_src, g_extra = await _ensure_global()
        if g_reg is not None and g_src not in (None, "denied"):
            if (hit := _find_entry(g_reg, clean_override, require_api_key=True)) is not None:
                return _format_effective_config(hit[0], hit[1], slot=slot, source=g_src, extra=g_extra)

        if "::" in clean_override:
            exists_unkeyed = (ws_reg is not None and _find_entry(ws_reg, clean_override, require_api_key=False) is not None) or (
                g_reg is not None and _find_entry(g_reg, clean_override, require_api_key=False) is not None
            )
            if not exists_unkeyed:
                if ws_reg is not None:
                    if (hit := _find_entry(ws_reg, clean_override, require_api_key=True, allow_bare_fallback=True)) is not None:
                        return _format_effective_config(hit[0], hit[1], slot=slot, source="byok")
                if g_reg is not None and g_src not in (None, "denied"):
                    if (hit := _find_entry(g_reg, clean_override, require_api_key=True, allow_bare_fallback=True)) is not None:
                        return _format_effective_config(hit[0], hit[1], slot=slot, source=g_src, extra=g_extra)

    # Owner's v5 Settings UI writes to global `llm_registry`; do not let a stale
    # pre-v5 `ws:<owner_ws>:llm` row shadow the Owner's explicit global `llm_registry`.
    if is_owner and workspace_id is not None and ws_origin == "legacy":
        g_reg, g_src, g_extra = await _ensure_global()
        if g_reg is not None and global_origin == "registry" and g_src not in (None, "denied"):
            if (hit := _extract_slot_tuple(g_reg, slot=slot, override_model_id=None, require_api_key=True)) is not None:
                return _format_effective_config(hit[0], hit[1], slot=slot, source=g_src, extra=g_extra)

    if ws_reg is not None:
        if (hit := _extract_slot_tuple(ws_reg, slot=slot, override_model_id=None, require_api_key=True)) is not None:
            return _format_effective_config(hit[0], hit[1], slot=slot, source="byok")

    # A configured BYOK registry with no usable credential is not permission
    # to spend the platform key. Empty registries may use the sharing policy.
    if configured_byok:
        return _unavailable()

    g_reg, g_src, g_extra = await _ensure_global()
    if g_reg is not None and g_src not in (None, "denied"):
        if (hit := _extract_slot_tuple(g_reg, slot=slot, override_model_id=None, require_api_key=True)) is not None:
            return _format_effective_config(hit[0], hit[1], slot=slot, source=g_src, extra=g_extra)

    return {
        "provider": "", "provider_id": "", "base_url": "", "model": "", "model_id": None, "label": "", "api_key": "",
        "capabilities": {"vision": False, "native_pdf": False, "reasoning": False},
        "vision": False, "native_pdf": False, "reasoning": False, "slot": slot, "source": "none",
    }


def mask_llm_registry_for_api(registry: Mapping[str, Any]) -> dict[str, Any]:
    """Serialize registry safely for HTTP responses — never exposes plaintext API keys."""
    norm = normalize_llm_registry_payload(registry)
    masked_providers, enabled_models = [], []
    for prov in norm["providers"]:
        raw_key = str(prov.get("api_key") or "")
        has_key = bool(raw_key)
        hint = f"...{raw_key[-4:]}" if len(raw_key) >= 4 else ("***" if has_key else "")
        masked_providers.append({
            "id": prov["id"], "provider": prov["provider"], "name": prov["name"],
            "base_url": prov["base_url"], "has_key": has_key, "key_hint": hint, "models": [dict(m) for m in prov["models"]],
        })
        for m in prov["models"]:
            if m["enabled"]:
                enabled_models.append({**m, "provider_id": prov["id"], "provider": prov["provider"], "provider_name": prov["name"], "has_key": has_key})
    return {
        "version": norm["version"], "default_model_id": norm["default_model_id"], "fast_model_id": norm["fast_model_id"],
        "models": enabled_models, "providers": masked_providers, "presets": serialize_presets(),
    }
