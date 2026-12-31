"""Multi-user LLM sharing and workspace BYOK endpoints for Settings API."""
from __future__ import annotations

import sys
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import adapter
from app.ai.llm.billing import BillingScope
from app.ai.llm.presets import detect_preset_id, serialize_presets
from app.ai.telemetry.http_middleware import current_correlation_id
from app.api.deps import get_workspace, require_auth, require_local_owner
from app.api.error_catalog import build_error_object, classify_llm_error
from app.api.v1.settings_llm import _endpoint_key_error, _llm_configured
from app.db import get_session
from app.models import AppSetting, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.auth.secret_storage import open_setting, seal_setting
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import negotiated_language
from app.platform.security.outbound import validate_model_url

router = APIRouter()


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.settings")
    return getattr(parent, name, default) if parent is not None else default


# --------------------------------------------------------------------------
# 多用户双轨模型配置: 工作区专属 BYOK + Owner 共享默认模型开关 (v4.7)
# --------------------------------------------------------------------------
class LlmSharingUpdate(BaseModel):
    enabled: bool
    per_workspace_daily_limit_cny: str | None = None


class WorkspaceLlmUpdate(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class WorkspaceLlmTest(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    save_on_success: bool = False


async def _workspace_llm_payload(ws: Workspace, *, is_owner: bool) -> dict:
    from app.ai.llm.adapter import get_llm_sharing_config, get_workspace_llm_config, workspace_llm_setting_key
    from app.platform.runtime.profile import get_profile_defaults

    effective = await get_workspace_llm_config(ws.id, is_owner=is_owner)
    sharing = await get_llm_sharing_config()
    local_only = not get_profile_defaults().allows_cloud_byok_persistence
    has_byok = effective.get("source") in ("local_byok", "edge_daemon", "byok")
    if not has_byok and not local_only:
        key = workspace_llm_setting_key(ws.id)
        try:
            from app.db import SessionLocal

            async with SessionLocal() as s:
                row = (await s.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
            has_byok = bool(row and isinstance(row.value, dict) and open_setting(key, row.value).get("api_key"))
        except Exception:
            has_byok = False

    return {
        "active": _parent_attr("_llm_configured", _llm_configured)(effective),
        "source": effective.get("source", "none"),
        "storage": effective.get("storage") or effective.get("source", "none"),
        "local_byok_only": local_only,
        "has_byok": has_byok,
        "provider": effective.get("provider") or None,
        "base_url": effective.get("base_url") or None,
        "model": effective.get("model") or None,
        "api_key_set": bool(effective.get("api_key")),
        "preset_id": detect_preset_id(effective.get("provider"), effective.get("base_url")),
        "presets": serialize_presets(),
        "sharing_enabled": bool(sharing["enabled"]),
    }


@router.get("/settings/llm-sharing", dependencies=[Depends(require_local_owner)])
async def get_llm_sharing():
    from app.ai.llm.adapter import get_llm_sharing_config

    return await get_llm_sharing_config()


@router.put("/settings/llm-sharing", dependencies=[Depends(require_local_owner)])
async def update_llm_sharing(
    body: LlmSharingUpdate,
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import LLM_SHARING_SETTING_KEY

    payload = {"enabled": bool(body.enabled)}
    row = (
        await session.execute(select(AppSetting).where(AppSetting.key == LLM_SHARING_SETTING_KEY).with_for_update())
    ).scalar_one_or_none()
    if row:
        row.value = payload
    else:
        session.add(AppSetting(key=LLM_SHARING_SETTING_KEY, value=payload))
    await session.commit()
    return payload


@router.get("/settings/workspace-llm")
async def get_workspace_llm(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
):
    return await _parent_attr("_workspace_llm_payload", _workspace_llm_payload)(ws, is_owner=scope.is_owner)


@router.put("/settings/workspace-llm")
async def update_workspace_llm(
    body: WorkspaceLlmUpdate,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import workspace_llm_setting_key
    from app.platform.runtime.profile import get_profile_defaults

    if ws.is_demo:
        raise HTTPException(status_code=403, detail="演示工作区不支持写入模型密钥。")
    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人 API Key，请在本机浏览器或本机守护进程中配置模型。",
            },
        )
    key = workspace_llm_setting_key(ws.id)
    row = (await session.execute(select(AppSetting).where(AppSetting.key == key).with_for_update())).scalar_one_or_none()
    existing = open_setting(key, row.value) if row and isinstance(row.value, dict) else {}

    raw = {k: v.strip() for k, v in body.model_dump(exclude_none=True).items() if isinstance(v, str) and v.strip()}
    if not raw:
        raise HTTPException(status_code=422, detail=localized_message("errors.there_are_no_fields_to_update"))

    merged = {**existing, **raw}
    if not (merged.get("provider") and merged.get("base_url") and merged.get("model") and merged.get("api_key")):
        raise HTTPException(status_code=422, detail="请完整填写服务商、接口地址、模型名称与 API Key。")

    await _parent_attr("validate_model_url", validate_model_url)(merged["base_url"])
    sealed = seal_setting(key, merged)
    if row:
        row.value = sealed
    else:
        session.add(AppSetting(key=key, value=sealed))
    await session.commit()
    return await _parent_attr("_workspace_llm_payload", _workspace_llm_payload)(ws, is_owner=scope.is_owner)


@router.delete("/settings/workspace-llm")
async def delete_workspace_llm(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import workspace_llm_setting_key

    key = workspace_llm_setting_key(ws.id)
    await session.execute(delete(AppSetting).where(AppSetting.key == key))
    await session.commit()
    return await _parent_attr("_workspace_llm_payload", _workspace_llm_payload)(ws, is_owner=scope.is_owner)


@router.post("/settings/workspace-llm/test")
async def test_workspace_llm(
    body: WorkspaceLlmTest,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    request: Request = None,
    session: AsyncSession = Depends(get_session),
):
    from app.ai.llm.adapter import get_workspace_llm_config, prompt_messages, workspace_llm_setting_key

    lang = negotiated_language(request.headers.get("accept-language", "")) if isinstance(request, Request) else "zh-CN"
    req_id = getattr(getattr(request, "state", None), "request_id", None) or current_correlation_id()

    current = await get_workspace_llm_config(ws.id, is_owner=scope.is_owner)
    base_current = {
        "provider": str(current.get("provider") or ""),
        "base_url": str(current.get("base_url") or ""),
        "model": str(current.get("model") or ""),
        "api_key": str(current.get("api_key") or ""),
        "source": str(current.get("source") or "none"),
    }
    raw = {
        k: v.strip()
        for k, v in body.model_dump(exclude_none=True, exclude={"save_on_success"}).items()
        if isinstance(v, str) and v.strip()
    }
    new_key = raw.pop("api_key", "").strip()
    can_reuse_key = bool(scope.is_owner or base_current["source"] == "byok")
    cfgv = {**current, **base_current, **raw}
    err = _parent_attr("_endpoint_key_error", _endpoint_key_error)(base_current, cfgv, new_key)
    cfgv["api_key"] = new_key if new_key else (base_current["api_key"] if can_reuse_key else "")
    cfgv["source"] = "byok" if new_key else base_current["source"]
    if not err and not cfgv["api_key"]:
        err = ("LLM_NOT_CONFIGURED", "请为当前模型服务商和接口地址填写对应的 API 密钥，再测试连接。")
    if not err and not (cfgv.get("provider") and cfgv.get("base_url") and cfgv.get("model")):
        err = ("LLM_NOT_CONFIGURED", "请完整填写服务商、接口地址与模型名称后再测试连接。")
    if err:
        err_code, err_msg = err
        err_obj = build_error_object(
            err_code,
            lang=lang,
            context={"provider": cfgv.get("provider"), "base_url": cfgv.get("base_url"), "model": cfgv.get("model")},
            request_id=req_id,
            message_override=err_msg if lang != "en" else None,
            status=422,
        )
        return {
            "ok": False,
            "saved": False,
            "latency_ms": 0,
            "model": cfgv.get("model"),
            "error": err_obj["message"],
            "error_detail": err_obj,
        }

    await _parent_attr("validate_model_url", validate_model_url)(cfgv["base_url"])
    t0 = time.monotonic()
    result = await _parent_attr("adapter", adapter).complete(
        prompt_messages("你是连接测试助手。", "请只回复两个字符: OK"),
        cfg=cfgv,
        timeout=30.0,
        billing_scope=BillingScope(ws.id, "settings:workspace_llm_test"),
        prompt_bundle="settings.llm_probe",
    )
    latency_ms = int((time.monotonic() - t0) * 1000)
    ws_probe_scope = f"ws:{ws.id}"
    from app.ai.llm.adapter import llm_config_fingerprint, record_llm_connectivity_result

    matches_saved_ws = bool(
        base_current.get("source") == "byok"
        and llm_config_fingerprint(cfgv, scope=ws_probe_scope)
        and llm_config_fingerprint(cfgv, scope=ws_probe_scope) == llm_config_fingerprint(base_current, scope=ws_probe_scope)
    )
    if not result.ok:
        err_code, err_ctx, err_retry = classify_llm_error(
            result.error,
            cfg=cfgv,
            upstream_error=result.upstream_error,
            stream_error=(result.meta or {}).get("stream_error"),
        )
        err_obj = build_error_object(err_code, lang=lang, context=err_ctx, retry_after=err_retry, request_id=req_id)
        if scope.is_owner and matches_saved_ws:
            await record_llm_connectivity_result(
                cfgv,
                ok=False,
                scope=ws_probe_scope,
                persist_db=True,
                latency_ms=latency_ms,
                error_code=err_code,
                session=session if isinstance(session, AsyncSession) else None,
            )
        return {
            "ok": False,
            "saved": False,
            "latency_ms": latency_ms,
            "model": cfgv.get("model"),
            "error": err_obj["message"],
            "error_detail": err_obj,
        }

    saved = False
    from app.platform.runtime.profile import get_profile_defaults

    can_save = bool(new_key or base_current["source"] == "byok")
    if body.save_on_success and can_save and not ws.is_demo and get_profile_defaults().allows_cloud_byok_persistence:
        key = workspace_llm_setting_key(ws.id)
        to_save = {
            "provider": cfgv["provider"],
            "base_url": cfgv["base_url"],
            "model": cfgv["model"],
            "api_key": cfgv["api_key"],
        }
        row = (await session.execute(select(AppSetting).where(AppSetting.key == key).with_for_update())).scalar_one_or_none()
        sealed = seal_setting(key, to_save)
        if row:
            row.value = sealed
        else:
            session.add(AppSetting(key=key, value=sealed))
        await session.commit()
        saved = True

    if scope.is_owner and (saved or matches_saved_ws):
        await record_llm_connectivity_result(
            cfgv,
            ok=True,
            scope=ws_probe_scope,
            persist_db=True,
            latency_ms=latency_ms,
            session=session if isinstance(session, AsyncSession) else None,
        )

    return {
        "ok": True,
        "saved": saved,
        "latency_ms": latency_ms,
        "model": cfgv.get("model"),
        "config": await _parent_attr("_workspace_llm_payload", _workspace_llm_payload)(ws, is_owner=scope.is_owner),
    }
