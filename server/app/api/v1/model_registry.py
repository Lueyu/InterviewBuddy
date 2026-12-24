"""v5 多供应商模型池与全局路由设置 API（零明文密钥回显）。"""
from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter.config_store import get_llm_sharing_config
from app.ai.llm.model_registry import (
    _seal_context_key,
    get_llm_registry,
    make_model_entry_id,
    mask_llm_registry_for_api,
    normalize_llm_registry_payload,
    save_llm_registry,
    workspace_llm_registry_key,
)
from app.ai.llm.presets import normalize_base_url
from app.api.deps import get_workspace, require_auth
from app.db import get_session
from app.models import AppSetting, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.auth.secret_storage import open_setting
from app.platform.runtime.edge_llm_bridge import get_edge_daemon_models
from app.platform.runtime.local_byok import get_request_local_byok, list_local_byok_models_masked
from app.platform.runtime.profile import get_profile_defaults
from app.platform.security.outbound import validate_model_url

router = APIRouter()
_PID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")


class ModelCapabilitiesIn(BaseModel):
    vision: bool | None = None
    native_pdf: bool | None = None
    reasoning: bool | None = None


class ProviderModelIn(BaseModel):
    id: str | None = None
    model: str = Field(min_length=1, max_length=160)
    label: str | None = Field(default=None, max_length=160)
    enabled: bool = True
    capabilities: ModelCapabilitiesIn | None = None
    input_cny_per_million: str | None = Field(default=None, max_length=32)
    output_cny_per_million: str | None = Field(default=None, max_length=32)


class ProviderUpsertIn(BaseModel):
    provider: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=120)
    label: str | None = Field(default=None, max_length=120)
    base_url: str = Field(default="", max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    models: list[ProviderModelIn] = Field(default_factory=list, max_length=64)


class ModelRoutingIn(BaseModel):
    default_model_id: str | None = Field(default=None, max_length=240)
    fast_model_id: str | None = Field(default=None, max_length=240)


def _validate_provider_id(provider_id: str) -> str:
    cleaned = provider_id.strip().lower()
    if not _PID_RE.match(cleaned):
        raise HTTPException(status_code=422, detail="无效的供应商标识 provider_id。")
    return cleaned


def _target_scope_id(ws: Workspace, scope: AuthenticatedPrincipal) -> int | None:
    if getattr(ws, "is_eval", False):
        return ws.id
    return None if scope.is_owner else ws.id


def _assert_db_byok_allowed(ws: Workspace) -> None:
    if getattr(ws, "is_eval", False):
        return
    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人 API Key，请在本机浏览器或本机守护进程（interviewbuddy model setup）中配置模型。",
            },
        )


async def _has_legacy_cloud_byok_keys(session: AsyncSession, ws_id: int, *, is_owner: bool) -> bool:
    if get_profile_defaults().allows_cloud_byok_persistence:
        return False
    keys = [f"ws:{ws_id}:llm", f"ws:{ws_id}:llm_registry", f"asr:{ws_id}", f"tts:{ws_id}"]
    if is_owner:
        keys.extend(["llm", "llm_registry", "llm_billing"])
    row = await session.scalar(select(AppSetting.key).where(AppSetting.key.in_(keys)).limit(1))
    return row is not None


async def _has_usable_cloud_byok(
    session: AsyncSession,
    ws_id: int,
    *,
    is_owner: bool,
    is_eval: bool = False,
) -> bool:
    """Return True only when a persisted DB BYOK row holds a usable credential (never `.env`)."""
    ws_reg_key = workspace_llm_registry_key(ws_id)
    candidates: list[tuple[str, str, bool]] = [
        (ws_reg_key, _seal_context_key(ws_reg_key), True),
        (f"ws:{ws_id}:llm", f"ws:{ws_id}:llm", False),
    ]
    if is_owner and not is_eval:
        candidates.extend([("llm_registry", _seal_context_key("llm_registry"), True), ("llm", "llm", False)])

    for db_key, seal_ctx, is_reg in candidates:
        row = await session.get(AppSetting, db_key)
        if row is None or not isinstance(row.value, dict):
            continue
        try:
            opened = open_setting(seal_ctx, row.value)
        except Exception:
            continue
        if not isinstance(opened, dict):
            continue
        if is_reg:
            norm = normalize_llm_registry_payload(opened)
            for prov in norm.get("providers") or ():
                if not str(prov.get("api_key") or "").strip() or not str(prov.get("base_url") or "").strip():
                    continue
                if any(m.get("enabled") and str(m.get("model") or "").strip() for m in prov.get("models") or ()):
                    return True
        elif (
            str(opened.get("api_key") or "").strip()
            and str(opened.get("base_url") or "").strip()
            and str(opened.get("model") or "").strip()
        ):
            return True
    return False


@router.get("/settings/models")
async def get_models_registry(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    target_ws_id = _target_scope_id(ws, scope)
    registry = await get_llm_registry(workspace_id=target_ws_id, session=session)
    masked = mask_llm_registry_for_api(registry)

    if target_ws_id is not None and not masked["models"]:
        sharing = await get_llm_sharing_config()
        if sharing.get("enabled"):
            global_masked = mask_llm_registry_for_api(
                await get_llm_registry(workspace_id=None, session=session)
            )
            masked["models"] = [{**m, "shared": True} for m in global_masked["models"]]
            masked["default_model_id"] = global_masked["default_model_id"]
            masked["fast_model_id"] = global_masked["fast_model_id"]

    from app.ai.llm.model_registry import _normalize_capabilities

    browser_models = [
        {
            **m,
            "capabilities": _normalize_capabilities(str(m.get("model") or ""), m.get("capabilities")),
        }
        for m in list_local_byok_models_masked()
    ]
    edge_models = get_edge_daemon_models(ws.id)
    server_models = list(masked["models"])
    combined: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for bucket in (browser_models, edge_models, server_models):
        for item in bucket:
            mid = str(item.get("id") or "")
            if mid and mid not in seen_ids:
                seen_ids.add(mid)
                combined.append(item)

    default_id = (
        (browser_models[0]["id"] if browser_models else None)
        or (next((m["id"] for m in edge_models if m.get("is_default")), edge_models[0]["id"]) if edge_models else None)
        or masked["default_model_id"]
    )
    local = get_request_local_byok()
    if local and local.llm:
        fast_id = (local.fast_llm or local.llm)["model_id"]
    else:
        fast_id = masked["fast_model_id"] or default_id
    local_only = not get_profile_defaults().allows_cloud_byok_persistence
    has_legacy_cloud = await _has_legacy_cloud_byok_keys(session, ws.id, is_owner=scope.is_owner)
    has_cloud_byok = (not local_only) and await _has_usable_cloud_byok(
        session,
        ws.id,
        is_owner=scope.is_owner,
        is_eval=bool(getattr(ws, "is_eval", False)),
    )

    return {
        **masked,
        "default_model_id": default_id,
        "fast_model_id": fast_id,
        "models": combined,
        "browser_models": browser_models,
        "edge_models": edge_models,
        "server_models": server_models,
        "local_byok_only": local_only,
        "has_cloud_byok": has_cloud_byok,
        "has_legacy_cloud_keys": has_legacy_cloud,
        "scope": "workspace" if getattr(ws, "is_eval", False) else ("local" if local_only else ("global" if target_ws_id is None else "workspace")),
    }


@router.put("/settings/models/providers/{provider_id}")
async def upsert_model_provider(
    provider_id: str,
    body: ProviderUpsertIn,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo and not scope.is_owner:
        raise HTTPException(status_code=403, detail="演示工作区不支持修改模型配置。")
    _assert_db_byok_allowed(ws)
    pid = _validate_provider_id(provider_id)
    target_ws_id = _target_scope_id(ws, scope)

    base_url = normalize_base_url(body.base_url)
    if base_url:
        await validate_model_url(base_url)

    current = await get_llm_registry(workspace_id=target_ws_id, session=session)
    providers = [dict(p) for p in current["providers"]]
    existing = next((p for p in providers if p["id"] == pid), None)

    incoming_key = (body.api_key or "").strip()
    if incoming_key and any(not 33 <= ord(ch) <= 126 for ch in incoming_key):
        raise HTTPException(
            status_code=422,
            detail="API Key 包含无效字符（如空格、换行、省略号或中文），请粘贴完整原始密钥。",
        )
    effective_key = incoming_key if incoming_key else (existing["api_key"] if existing else "")
    effective_provider = (body.provider or (existing["provider"] if existing else pid)).strip().lower()
    effective_name = (body.name or body.label or (existing["name"] if existing else effective_provider)).strip()
    effective_base_url = base_url or (existing["base_url"] if existing else "")

    models_payload: list[dict[str, Any]] = []
    for item in body.models:
        caps_dict = item.capabilities.model_dump(exclude_none=True) if item.capabilities else None
        models_payload.append(
            {
                "id": make_model_entry_id(pid, item.model),
                "model": item.model.strip(),
                "label": item.label,
                "enabled": item.enabled,
                "capabilities": caps_dict,
            }
        )
    if not models_payload and existing:
        models_payload = list(existing["models"])

    new_entry = {
        "id": pid,
        "provider": effective_provider,
        "name": effective_name,
        "base_url": effective_base_url,
        "api_key": effective_key,
        "models": models_payload,
    }
    if existing is not None:
        providers = [new_entry if p["id"] == pid else p for p in providers]
    else:
        providers.append(new_entry)

    updated_raw = {
        "version": 2,
        "default_model_id": current.get("default_model_id"),
        "fast_model_id": current.get("fast_model_id"),
        "providers": providers,
    }
    saved = await save_llm_registry(updated_raw, workspace_id=target_ws_id, session=session, commit=True)
    return {**mask_llm_registry_for_api(saved), "scope": "global" if target_ws_id is None else "workspace"}


@router.delete("/settings/models/providers/{provider_id}")
async def delete_model_provider(
    provider_id: str,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo and not scope.is_owner:
        raise HTTPException(status_code=403, detail="演示工作区不支持修改模型配置。")
    _assert_db_byok_allowed(ws)
    pid = _validate_provider_id(provider_id)
    target_ws_id = _target_scope_id(ws, scope)

    current = await get_llm_registry(workspace_id=target_ws_id, session=session)
    remaining = [dict(p) for p in current["providers"] if p["id"] != pid]
    if len(remaining) == len(current["providers"]):
        raise HTTPException(status_code=404, detail=f"provider '{pid}' not found")

    updated_raw = {
        "version": 2,
        "default_model_id": current.get("default_model_id"),
        "fast_model_id": current.get("fast_model_id"),
        "providers": remaining,
    }
    saved = await save_llm_registry(updated_raw, workspace_id=target_ws_id, session=session, commit=True)
    return {**mask_llm_registry_for_api(saved), "scope": "global" if target_ws_id is None else "workspace"}


@router.put("/settings/models/routing")
async def update_model_routing(
    body: ModelRoutingIn,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    if ws.is_demo and not scope.is_owner:
        raise HTTPException(status_code=403, detail="演示工作区不支持修改模型配置。")
    _assert_db_byok_allowed(ws)
    target_ws_id = _target_scope_id(ws, scope)
    current = normalize_llm_registry_payload(
        await get_llm_registry(workspace_id=target_ws_id, session=session)
    )
    enabled_ids = {
        m["id"]
        for p in current["providers"]
        for m in p["models"]
        if m.get("enabled")
    }
    fields_set = body.model_fields_set
    new_default = current.get("default_model_id")
    new_fast = current.get("fast_model_id")

    if "default_model_id" in fields_set:
        if body.default_model_id is not None and body.default_model_id not in enabled_ids:
            raise HTTPException(status_code=422, detail=f"未知或未启用的主对话模型: {body.default_model_id}")
        new_default = body.default_model_id
    if "fast_model_id" in fields_set:
        if body.fast_model_id is not None and body.fast_model_id not in enabled_ids:
            raise HTTPException(status_code=422, detail=f"未知或未启用的轻量模型: {body.fast_model_id}")
        new_fast = body.fast_model_id

    updated_raw = {
        **current,
        "default_model_id": new_default,
        "fast_model_id": new_fast,
    }
    saved = await save_llm_registry(updated_raw, workspace_id=target_ws_id, session=session, commit=True)
    return {**mask_llm_registry_for_api(saved), "scope": "global" if target_ws_id is None else "workspace"}
