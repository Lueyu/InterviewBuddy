"""全局与多工作空间（BYOK / 共享池）LLM 供应商配置解析器。"""
from __future__ import annotations

from app.platform.runtime.failure_signals import FailureCode, record_failure
import sys
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.model_registry import (
    LLM_REGISTRY_SETTING_KEY,
    _extract_slot_tuple,
    _seal_context_key,
    get_llm_registry,
    mask_llm_registry_for_api,
    normalize_llm_registry_payload,
    resolve_effective_llm_config,
    save_llm_registry,
    workspace_llm_registry_key,
)
from app.platform.auth.secret_storage import SecretStorageError, open_setting
from app.platform.runtime.edge_llm_bridge import resolve_edge_daemon_llm
from app.platform.runtime.local_byok import resolve_local_byok_llm
from app.platform.runtime.profile import get_profile_defaults

def _pkg():
    return sys.modules[__package__]

async def _read_setting_row(session: AsyncSession | None, key: str):
    from app.models import AppSetting

    if session is not None:
        return (await session.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
    from app.db import SessionLocal

    async with SessionLocal() as owned:
        return (await owned.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()


async def get_llm_config(*, session: AsyncSession | None = None, slot: Literal["primary", "fast"] = "primary") -> dict[str, Any]:
    """返回 {provider, api_key, base_url, model, source}; 优先请求级本机 BYOK，其次仅在 self_hosted 读库，否则读部署 .env。"""
    local_hit = resolve_local_byok_llm(slot=slot)
    if local_hit is not None:
        from app.ai.llm.model_registry import enrich_local_byok_capabilities

        return enrich_local_byok_capabilities(local_hit)
    cfg = _pkg().get_settings()
    merged = _pkg().resolve_llm_config(cfg)
    if not get_profile_defaults().allows_cloud_byok_persistence:
        from app.db import SessionLocal
        from app.platform.runtime.recovery_control import require_normal

        if session is not None:
            await require_normal(session)
        else:
            async with SessionLocal() as owned:
                await require_normal(owned)
        set_llm_config_cache(merged)
        return merged
    try:
        from app.db import SessionLocal
        from app.models import AppSetting
        from app.platform.runtime.recovery_control import require_normal

        if session is not None:
            await require_normal(session)
            row = await _read_setting_row(session, "llm")
            reg_row = await _read_setting_row(session, LLM_REGISTRY_SETTING_KEY) if row is None else None
        else:
            async with SessionLocal() as owned:
                await require_normal(owned)
                row = (await owned.execute(select(AppSetting).where(AppSetting.key == "llm"))).scalar_one_or_none()
                reg_row = (
                    (
                        await owned.execute(select(AppSetting).where(AppSetting.key == LLM_REGISTRY_SETTING_KEY))
                    ).scalar_one_or_none()
                    if row is None
                    else None
                )

        if row is not None:
            if isinstance(row.value, dict):
                merged = _pkg().resolve_llm_config(cfg, open_setting("llm", row.value))
            else:
                raise SecretStorageError()
        elif reg_row is not None and getattr(reg_row, "key", LLM_REGISTRY_SETTING_KEY) == LLM_REGISTRY_SETTING_KEY:
            if not isinstance(reg_row.value, dict):
                raise SecretStorageError()
            norm_reg = normalize_llm_registry_payload(
                open_setting(_seal_context_key(LLM_REGISTRY_SETTING_KEY), reg_row.value)
            )
            hit = _extract_slot_tuple(norm_reg, slot=slot, require_api_key=True)
            if hit is not None:
                prov, m_entry = hit
                merged = {
                    "provider": prov["provider"],
                    "base_url": prov["base_url"],
                    "model": m_entry["model"],
                    "model_id": m_entry["id"],
                    "api_key": prov["api_key"],
                    "source": "db",
                }
    except SecretStorageError:
        set_llm_config_cache({})
        record_failure(FailureCode.CONFIG_DENIED)
        raise
    except Exception:
        set_llm_config_cache({})
        record_failure(FailureCode.CONFIG_READ)
        raise SecretStorageError() from None
    set_llm_config_cache(merged)
    return merged


def set_llm_config_cache(value: dict[str, Any] | None) -> None:
    """Keep only boolean synchronous readiness hints, never a credential/config cache."""
    _pkg()._CACHE = None if value is None else {"provider": bool(value.get("provider")), "api_key": bool(value.get("api_key"))}


LLM_SHARING_SETTING_KEY = "llm_sharing"


def workspace_llm_setting_key(workspace_id: int) -> str:
    return f"ws:{workspace_id}:llm"


async def get_llm_sharing_config(*, session: AsyncSession | None = None) -> dict[str, Any]:
    """Return owner-controlled sharing policy for non-owner registered workspaces (no monetary caps)."""
    default = {"enabled": False}
    try:
        row = await _read_setting_row(session, LLM_SHARING_SETTING_KEY)
        if row and isinstance(row.value, dict):
            return {"enabled": bool(row.value.get("enabled", False))}
    except Exception:
        return default
    return default


async def get_workspace_llm_config(
    workspace_id: int | None,
    *,
    is_owner: bool = True,
    session: AsyncSession | None = None,
    slot: Literal["primary", "fast"] = "primary",
) -> dict[str, Any]:
    """Resolve effective LLM config: Browser-Local BYOK -> Edge Daemon Local Keychain -> (self_hosted DB) -> Owner/Shared .env -> none."""
    local_hit = resolve_local_byok_llm(slot=slot)
    if local_hit is not None:
        from app.ai.llm.model_registry import enrich_local_byok_capabilities

        return enrich_local_byok_capabilities(local_hit)
    edge_hit = resolve_edge_daemon_llm(workspace_id, slot=slot)
    if edge_hit is not None:
        return edge_hit
    allow_db_byok = get_profile_defaults().allows_cloud_byok_persistence
    if not allow_db_byok and workspace_id is not None:
        from app.ai.llm.model_registry import _is_eval_workspace

        if session is not None:
            allow_db_byok = await _is_eval_workspace(session, workspace_id)
        else:
            from app.db import SessionLocal

            async with SessionLocal() as owned:
                allow_db_byok = await _is_eval_workspace(owned, workspace_id)
    if workspace_id is not None and allow_db_byok:
        reg_key = workspace_llm_registry_key(workspace_id)
        try:
            reg_row = await _read_setting_row(session, reg_key)
            if reg_row is not None and not isinstance(reg_row.value, dict):
                raise SecretStorageError()
            if reg_row and isinstance(reg_row.value, dict):
                norm_reg = normalize_llm_registry_payload(
                    open_setting(_seal_context_key(reg_key), reg_row.value)
                )
                hit = _extract_slot_tuple(norm_reg, slot=slot, require_api_key=True)
                if hit is not None:
                    prov, m_entry = hit
                    return {
                        "provider": prov["provider"],
                        "base_url": prov["base_url"],
                        "model": m_entry["model"],
                        "model_id": m_entry["id"],
                        "api_key": prov["api_key"],
                        "source": "byok",
                    }
                if norm_reg.get("providers"):
                    raise SecretStorageError()
        except SecretStorageError:
            raise
        except Exception:
            raise SecretStorageError() from None

        key = workspace_llm_setting_key(workspace_id)
        try:
            row = await _read_setting_row(session, key)
            if row is not None and not isinstance(row.value, dict):
                raise SecretStorageError()
            if row and isinstance(row.value, dict):
                opened = open_setting(key, row.value)
                if opened.get("provider") and opened.get("api_key"):
                    return {
                        "provider": opened.get("provider", ""),
                        "base_url": opened.get("base_url", ""),
                        "model": opened.get("model", ""),
                        "api_key": opened.get("api_key", ""),
                        "source": "byok",
                    }
                raise SecretStorageError()
        except SecretStorageError:
            raise
        except Exception:
            raise SecretStorageError() from None

    try:
        global_cfg = await _pkg().get_llm_config(session=session, slot=slot)
    except TypeError:
        global_cfg = await _pkg().get_llm_config()
    has_global = bool(global_cfg.get("provider") and global_cfg.get("api_key"))
    if has_global:
        if is_owner:
            return {**global_cfg, "source": "owner_default"}
        sharing = await get_llm_sharing_config(session=session)
        if sharing["enabled"]:
            return {
                **global_cfg,
                "source": "shared",
            }

    return {"provider": "", "base_url": "", "model": "", "api_key": "", "source": "none"}


async def resolve_model_for_slot(
    slot: str = "primary",
    override_model_id: str | None = None,
    *,
    workspace_id: int | None = None,
    is_owner: bool = True,
) -> dict[str, Any]:
    """Convenience wrapper resolving a workspace/global model for `primary` or `fast` slot."""
    norm_slot = "fast" if slot == "fast" else "primary"
    return await resolve_effective_llm_config(
        workspace_id=workspace_id,
        slot=norm_slot,
        override_model_id=override_model_id,
        is_owner=is_owner,
    )


