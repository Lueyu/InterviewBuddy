"""Global LLM connection, billing override, readiness, and connectivity test endpoints."""
from __future__ import annotations

import sys
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import (
    LLM_CONNECTIVITY_SETTING_KEY,
    adapter,
    clear_llm_connectivity_cache,
    get_llm_config,
    llm_config_fingerprint,
    record_llm_connectivity_result,
    set_llm_config_cache,
)
from app.ai.llm.billing import BILLING_SETTING_KEY, BillingOverride, BillingScope, money
from app.ai.llm.endpoint_config import endpoint, resolve_llm_config
from app.ai.llm.presets import detect_preset_id, normalize_base_url, serialize_presets
from app.ai.telemetry.http_middleware import current_correlation_id
from app.api.deps import get_workspace, require_auth, require_local_owner
from app.api.error_catalog import StructuredHttpError, build_error_object, classify_llm_error
from app.config import get_settings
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


class LlmBillingInput(BaseModel):
    daily_budget_cny: str | None = None
    billing_mode: Literal["metered", "token_only"] | None = None
    input_cny_per_million: str | None = None
    output_cny_per_million: str | None = None
    clear_model_override: bool = False


class LlmUpdate(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    billing: LlmBillingInput | None = None


class LlmTest(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    save_on_success: bool = False
    billing: LlmBillingInput | None = None


def _endpoint_key_error(previous: dict, proposed: dict, new_key: str) -> tuple[str, str] | None:
    if endpoint(previous) != endpoint(proposed) and not new_key:
        return ("LLM_ENDPOINT_KEY_REQUIRED", "更改模型服务商或接口地址时，请重新填写新端点对应的 API 密钥。")
    if new_key and not all(proposed[field].strip() for field in ("provider", "base_url")):
        return ("LLM_NOT_CONFIGURED", "请填写模型服务商和接口地址，再配置对应的 API 密钥。")
    return None


def _hint(key: str) -> str | None:
    return f"****{key[-4:]}" if key else None


def _llm_configured(config: dict) -> bool:
    return all((config.get(field) or "").strip() for field in ("provider", "api_key", "base_url", "model"))


def _validate_decimal_money(raw: str | None, *, positive: bool = False) -> str | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    amount = money(text)
    if positive and amount <= 0:
        raise StructuredHttpError("DAILY_BUDGET_REQUIRED", status_code=422)
    return text


def _build_billing_override(billing_in: LlmBillingInput | None) -> BillingOverride | None:
    if billing_in is None:
        return None
    daily = _validate_decimal_money(billing_in.daily_budget_cny, positive=True)
    if billing_in.billing_mode == "token_only":
        return BillingOverride(billing_mode="token_only", daily_budget_cny=daily)
    inp = _validate_decimal_money(billing_in.input_cny_per_million, positive=False)
    out = _validate_decimal_money(billing_in.output_cny_per_million, positive=False)
    if (inp is None) != (out is None):
        raise StructuredHttpError(
            "BILLING_CONFIGURATION",
            status_code=422,
            message="请同时填写输入单价与输出单价，或同时留空使用默认参考价。",
        )
    if daily is None and inp is None and out is None and billing_in.billing_mode is None:
        return None
    return BillingOverride(
        billing_mode=billing_in.billing_mode,
        input_cny_per_million=inp,
        output_cny_per_million=out,
        daily_budget_cny=daily,
    )


def _merge_billing_setting(
    existing: dict | None,
    billing_in: LlmBillingInput,
    *,
    provider: str,
    base_url: str,
    model: str,
) -> dict:
    updated = dict(existing) if isinstance(existing, dict) else {}
    models_raw = updated.get("models")
    models: list[dict] = [dict(m) for m in models_raw if isinstance(m, dict)] if isinstance(models_raw, list) else []

    if billing_in.daily_budget_cny is not None:
        daily = _validate_decimal_money(billing_in.daily_budget_cny, positive=True)
        if daily is not None:
            updated["daily_budget_cny"] = daily
        else:
            updated.pop("daily_budget_cny", None)

    norm_url = normalize_base_url(base_url)
    target_key = (provider.strip(), norm_url, model.strip())
    has_target = all(target_key)

    if billing_in.clear_model_override and has_target:
        models = [
            m
            for m in models
            if (
                str(m.get("provider") or "").strip(),
                normalize_base_url(m.get("base_url")),
                str(m.get("model") or "").strip(),
            )
            != target_key
        ]
    elif has_target and (
        billing_in.billing_mode is not None
        or billing_in.input_cny_per_million is not None
        or billing_in.output_cny_per_million is not None
    ):
        models = [
            m
            for m in models
            if (
                str(m.get("provider") or "").strip(),
                normalize_base_url(m.get("base_url")),
                str(m.get("model") or "").strip(),
            )
            != target_key
        ]
        if billing_in.billing_mode == "token_only":
            models.append(
                {
                    "provider": target_key[0],
                    "base_url": target_key[1],
                    "model": target_key[2],
                    "billing_mode": "token_only",
                }
            )
        else:
            inp = _validate_decimal_money(billing_in.input_cny_per_million, positive=False)
            out = _validate_decimal_money(billing_in.output_cny_per_million, positive=False)
            if (inp is None) != (out is None):
                raise StructuredHttpError(
                    "BILLING_CONFIGURATION",
                    status_code=422,
                    message="请同时填写输入单价与输出单价，或同时留空使用默认参考价。",
                )
            if inp is not None and out is not None:
                models.append(
                    {
                        "provider": target_key[0],
                        "base_url": target_key[1],
                        "model": target_key[2],
                        "billing_mode": "metered",
                        "input_cny_per_million": inp,
                        "output_cny_per_million": out,
                    }
                )

    updated["models"] = models
    return updated


class LlmReadiness(BaseModel):
    configured: bool
    source: str = "none"


@router.get("/settings/llm/readiness")
async def get_llm_readiness(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
) -> LlmReadiness | None:
    if ws.is_demo:
        return None
    from app.ai.llm.adapter import get_workspace_llm_config

    cfgv = await get_workspace_llm_config(ws.id, is_owner=scope.is_owner)
    return LlmReadiness(
        configured=_parent_attr("_llm_configured", _llm_configured)(cfgv),
        source=str(cfgv.get("source", "none")),
    )


async def _llm_payload() -> dict:
    from app.platform.runtime.profile import get_profile_defaults

    cfgv = await _parent_attr("get_llm_config", get_llm_config)()
    return {
        "active": _parent_attr("_llm_configured", _llm_configured)(cfgv),
        "provider": cfgv.get("provider") or None,
        "base_url": cfgv.get("base_url") or None,
        "model": cfgv.get("model") or None,
        "api_key_set": bool(cfgv.get("api_key")),
        "source": cfgv.get("source", "none"),
        "storage": cfgv.get("storage") or cfgv.get("source", "none"),
        "local_byok_only": not get_profile_defaults().allows_cloud_byok_persistence,
        "preset_id": detect_preset_id(cfgv.get("provider"), cfgv.get("base_url")),
        "presets": serialize_presets(),
    }


async def _persist_llm_and_billing(
    session: AsyncSession,
    *,
    conn_data: dict,
    billing_in: LlmBillingInput | None,
) -> None:
    env = _parent_attr("get_settings", get_settings)()
    statement = select(AppSetting).where(AppSetting.key == "llm").with_for_update()
    row = (await session.execute(statement)).scalar_one_or_none()
    existing = open_setting("llm", row.value) if row else {}
    new_key = conn_data.pop("api_key", "").strip()
    if conn_data or new_key:
        updated = {k: v for k, v in {**existing, **conn_data}.items() if v}
        proposed = resolve_llm_config(env, updated)
        err = _parent_attr("_endpoint_key_error", _endpoint_key_error)(resolve_llm_config(env, existing), proposed, new_key)
        if err:
            err_code, err_msg = err
            raise StructuredHttpError(
                err_code,
                status_code=422,
                context={"provider": proposed.get("provider"), "base_url": proposed.get("base_url")},
                message=err_msg,
            )
        if new_key:
            updated.update(api_key=new_key, provider=proposed["provider"], base_url=proposed["base_url"])
        if proposed["base_url"]:
            await _parent_attr("validate_model_url", validate_model_url)(proposed["base_url"])
        if row:
            row.value = seal_setting("llm", updated)
        else:
            session.add(AppSetting(key="llm", value=seal_setting("llm", updated)))
    else:
        proposed = resolve_llm_config(env, existing)

    if billing_in is not None:
        billing_row = (
            await session.execute(select(AppSetting).where(AppSetting.key == BILLING_SETTING_KEY).with_for_update())
        ).scalar_one_or_none()
        existing_billing = billing_row.value if billing_row and isinstance(billing_row.value, dict) else {}
        merged_billing = _parent_attr("_merge_billing_setting", _merge_billing_setting)(
            existing_billing,
            billing_in,
            provider=proposed.get("provider") or "",
            base_url=proposed.get("base_url") or "",
            model=proposed.get("model") or "",
        )
        if billing_row:
            billing_row.value = merged_billing
        else:
            session.add(AppSetting(key=BILLING_SETTING_KEY, value=merged_billing))

    await session.commit()
    _parent_attr("set_llm_config_cache", set_llm_config_cache)(None)  # 立即重新解析(下次 get_llm_config 查库)


@router.get("/settings/llm", dependencies=[Depends(require_local_owner)])
async def get_llm():
    return await _parent_attr("_llm_payload", _llm_payload)()


@router.put("/settings/llm", dependencies=[Depends(require_local_owner)])
async def update_llm(
    body: LlmUpdate,
    session: AsyncSession = Depends(get_session),
):
    from app.platform.runtime.profile import get_profile_defaults

    if not get_profile_defaults().allows_cloud_byok_persistence:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CLOUD_BYOK_STORAGE_DISABLED",
                "message": "云端不存储个人 API Key，请在本机浏览器或本机守护进程中配置模型。",
            },
        )
    raw = body.model_dump(exclude_none=True)
    raw.pop("billing", None)
    if not raw:
        raise HTTPException(status_code=422, detail=localized_message("errors.there_are_no_fields_to_update"))
    await _parent_attr("_persist_llm_and_billing", _persist_llm_and_billing)(session, conn_data=raw, billing_in=None)
    return await _parent_attr("_llm_payload", _llm_payload)()


@router.delete("/settings/llm", dependencies=[Depends(require_local_owner)])
async def reset_llm(session: AsyncSession = Depends(get_session)):
    """清除 DB 覆盖（含计费自定义覆盖）, 回落到 env 默认配置。"""
    await session.execute(
        delete(AppSetting).where(AppSetting.key.in_(["llm", BILLING_SETTING_KEY, LLM_CONNECTIVITY_SETTING_KEY]))
    )
    await session.commit()
    clear_llm_connectivity_cache()
    _parent_attr("set_llm_config_cache", set_llm_config_cache)(None)
    return {"reset": True}


@router.post("/settings/llm/test", dependencies=[Depends(require_local_owner)])
async def test_llm(
    body: LlmTest,
    ws: Workspace = Depends(get_workspace),
    request: Request = None,
    session: AsyncSession = Depends(get_session),
):
    """用「生效配置 + 请求覆盖」真实调用一次 chat, 验证连通性；可选测通后原子保存。"""
    lang = negotiated_language(request.headers.get("accept-language", "")) if isinstance(request, Request) else "zh-CN"
    req_id = getattr(getattr(request, "state", None), "request_id", None) or current_correlation_id()

    current = await _parent_attr("get_llm_config", get_llm_config)()
    raw_fields = {
        k: v
        for k, v in body.model_dump(exclude_none=True, exclude={"save_on_success", "billing"}).items()
        if isinstance(v, str) and v.strip()
    }
    save_fields = dict(raw_fields)
    new_key = raw_fields.pop("api_key", "").strip()
    cfgv = {**current, **raw_fields}
    err = _parent_attr("_endpoint_key_error", _endpoint_key_error)(current, cfgv, new_key)
    cfgv["api_key"] = new_key or current["api_key"]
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

    billing_override = _parent_attr("_build_billing_override", _build_billing_override)(body.billing)
    from app.ai.llm.adapter import prompt_messages

    t0 = time.monotonic()
    complete_kwargs: dict = {
        "cfg": cfgv,
        "timeout": 30.0,
        "billing_scope": BillingScope(ws.id, "settings:llm_test"),
        "prompt_bundle": "settings.llm_probe",
    }
    if billing_override is not None:
        complete_kwargs["billing_override"] = billing_override
    result = await _parent_attr("adapter", adapter).complete(
        prompt_messages("你是连接测试助手。", "请只回复两个字符: OK"),
        **complete_kwargs,
    )
    latency_ms = int((time.monotonic() - t0) * 1000)
    matches_saved_global = bool(
        llm_config_fingerprint(cfgv, scope="global")
        and llm_config_fingerprint(cfgv, scope="global") == llm_config_fingerprint(current, scope="global")
    )
    if not result.ok:
        err_code, err_ctx, err_retry = classify_llm_error(
            result.error,
            cfg=cfgv,
            upstream_error=result.upstream_error,
            stream_error=(result.meta or {}).get("stream_error"),
        )
        err_obj = build_error_object(
            err_code,
            lang=lang,
            context=err_ctx,
            retry_after=err_retry,
            request_id=req_id,
        )
        if matches_saved_global:
            await record_llm_connectivity_result(
                cfgv,
                ok=False,
                scope="global",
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
    config_payload = None
    from app.platform.runtime.profile import get_profile_defaults

    if body.save_on_success and get_profile_defaults().allows_cloud_byok_persistence:
        persist_fn = _parent_attr("_persist_llm_and_billing", _persist_llm_and_billing)
        if isinstance(session, AsyncSession):
            await persist_fn(session, conn_data=save_fields, billing_in=None)
        else:
            from app.db import SessionLocal

            async with SessionLocal() as own_session:
                await persist_fn(own_session, conn_data=save_fields, billing_in=None)
        saved = True
        config_payload = await _parent_attr("_llm_payload", _llm_payload)()

    if saved or matches_saved_global:
        await record_llm_connectivity_result(
            cfgv,
            ok=True,
            scope="global",
            persist_db=True,
            latency_ms=latency_ms,
            session=session if isinstance(session, AsyncSession) else None,
        )

    response_data: dict = {
        "ok": True,
        "saved": saved,
        "latency_ms": latency_ms,
        "model": cfgv.get("model"),
    }
    if config_payload is not None:
        response_data["config"] = config_payload
    return response_data
