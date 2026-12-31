"""Ephemeral local BYOK connectivity testing and legacy cloud BYOK cleanup endpoints."""
from __future__ import annotations

import sys
import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import adapter, set_llm_config_cache
from app.ai.llm.billing import BILLING_SETTING_KEY, BillingScope
from app.ai.telemetry.http_middleware import current_correlation_id
from app.api.deps import get_workspace, require_auth
from app.api.error_catalog import build_error_object, classify_llm_error
from app.db import get_session
from app.models import AppSetting, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import negotiated_language
from app.platform.security.outbound import validate_model_url

router = APIRouter()


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.settings")
    return getattr(parent, name, default) if parent is not None else default


class LocalByokTestBody(BaseModel):
    kind: Literal["llm", "tts", "asr"] = "llm"
    transport: Literal["browser_local", "edge_daemon"] = "browser_local"
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    model_id: str | None = None
    api_key: str | None = None
    voice: str | None = None
    voice_secondary: str | None = None
    instructions: str | None = None
    sample_text: str | None = None


_OVERSEAS_HOSTS = ("api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com", "openrouter.ai")


def _friendly_connectivity_hint(err_code: str, base_url: str, transport: str, lang: str = "zh-CN") -> str:
    if err_code == "LLM_INVALID_RESPONSE":
        if lang == "en":
            return "If reasoning used the output budget before a reply appeared, try a model with shorter reasoning."
        return "如果模型在输出正文前就达到输出上限，可换用推理较短的模型再测。"
    low_url = (base_url or "").lower()
    is_overseas = any(h in low_url for h in _OVERSEAS_HOSTS)
    if err_code == "LLM_AUTH_INVALID":
        if lang == "en":
            return "Check that the API key is current and has access to this model."
        return "请检查 API Key 是否完整、是否已过期，以及能否访问此模型。"
    if err_code in ("LLM_MODEL_NOT_FOUND", "NOT_FOUND"):
        return "服务商提示找不到该模型名称，请检查模型 ID 拼写或切换预设列表中的模型。"
    if err_code in ("LLM_RATE_LIMITED", "LLM_INSUFFICIENT_BALANCE"):
        return "模型服务商账户余额不足或触发限流，请前往对应服务商控制台检查额度。"
    if transport == "edge_daemon":
        return "本机守护进程未在线或本地模型调用失败，请确认终端已运行 `interviewbuddy daemon start`。"
    if is_overseas:
        return "国内云端服务器直连海外模型接口容易超时。推荐换用国内直连模型（DeepSeek / 通义千问 / 智谱 / 硅基流动），或切换「本机守护进程」走你电脑的网络直连。"
    return "连接模型接口失败，请检查接口地址（Base URL）是否完整有效，或稍后重试。"


@router.post("/settings/local-byok/test")
async def test_local_byok_ephemeral(
    body: LocalByokTestBody,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    request: Request = None,
    session: AsyncSession = Depends(get_session),
):
    """Ephemeral live test for local BYOK (LLM / TTS / ASR). Never writes credentials to DB and skips all billing."""
    lang = negotiated_language(request.headers.get("accept-language", "")) if isinstance(request, Request) else "zh-CN"
    req_id = getattr(getattr(request, "state", None), "request_id", None) or current_correlation_id()

    if body.kind == "tts":
        from app.platform.tts import TtsError, resolve_reused_tts_key, resolve_workspace_tts_config, test_tts_connection

        base = await resolve_workspace_tts_config(session, ws.id)
        next_provider = (body.provider or base.get("provider") or "minimax").strip()
        next_url = (body.base_url or base.get("base_url") or "").strip()
        try:
            eff_key = resolve_reused_tts_key(base, provider=next_provider, base_url=next_url, supplied_key=body.api_key)
            cfg = {
                **base,
                "provider": next_provider,
                "base_url": next_url,
                "model": (body.model or base.get("model") or "").strip(),
                "voice": (body.voice or base.get("voice") or "").strip(),
                "voice_secondary": (body.voice_secondary or base.get("voice_secondary") or "").strip(),
                "instructions": body.instructions if body.instructions is not None else base.get("instructions", ""),
                "api_key": eff_key,
            }
            res = await test_tts_connection(
                cfg,
                sample_text=(body.sample_text or "你好，这是 InterviewBuddy 语音连接测试。").strip()[:120],
                voice=(body.voice or "").strip() or None,
            )
            return {**res, "saved_to_cloud": False, "storage": "browser_local"}
        except TtsError as exc:
            return {"ok": False, "saved_to_cloud": False, "error": exc.message, "code": exc.code}

    if body.kind == "asr":
        from app.platform.asr import AsrError, resolve_asr_config, resolve_reused_asr_key, test_asr_connection

        base = await resolve_asr_config(session, ws.id)
        next_provider = (body.provider or base.get("provider") or "siliconflow").strip()
        next_url = (body.base_url or base.get("base_url") or "").strip()
        try:
            eff_key = resolve_reused_asr_key(base, provider=next_provider, base_url=next_url, supplied_key=body.api_key)
            cfg = {
                **base,
                "provider": next_provider,
                "base_url": next_url,
                "model": (body.model or base.get("model") or "").strip(),
                "api_key": eff_key,
            }
            res = await test_asr_connection(cfg)
            return {**res, "saved_to_cloud": False, "storage": "browser_local"}
        except AsrError as exc:
            return {"ok": False, "saved_to_cloud": False, "error": exc.message, "code": exc.code}

    # kind == "llm"
    from app.ai.llm.adapter import prompt_messages
    from app.platform.runtime.edge_llm_bridge import resolve_edge_daemon_llm

    if body.transport == "edge_daemon":
        cfgv = resolve_edge_daemon_llm(ws.id, override_model_id=body.model_id or body.model)
        if cfgv is None:
            return {
                "ok": False,
                "saved_to_cloud": False,
                "latency_ms": 0,
                "model": body.model or body.model_id,
                "error": "未检测到在线的本机守护进程模型，请先运行 `interviewbuddy model setup` 与 `interviewbuddy daemon start`。",
                "hint": _parent_attr("_friendly_connectivity_hint", _friendly_connectivity_hint)("DEVICE_OFFLINE", "", "edge_daemon"),
            }
    else:
        provider = (body.provider or "").strip().lower()
        base_url = (body.base_url or "").strip().rstrip("/")
        model = (body.model or "").strip()
        api_key = (body.api_key or "").strip()
        if not (provider and base_url and model and api_key):
            return {
                "ok": False,
                "saved_to_cloud": False,
                "latency_ms": 0,
                "model": model or None,
                "error": "请完整填写服务商、接口地址、模型名称与 API Key。",
                "hint": "选择预设服务商会自动填好接口地址和默认模型，只需粘贴 API Key 即可。",
            }
        if any(not 33 <= ord(ch) <= 126 for ch in api_key):
            return {
                "ok": False,
                "saved_to_cloud": False,
                "latency_ms": 0,
                "model": model,
                "error": "API Key 包含无效字符（如空格、换行、省略号或中文），请粘贴完整原始密钥。",
                "hint": "请直接从服务商控制台复制完整密钥，不要包含省略号（…）或中文说明。",
            }
        await _parent_attr("validate_model_url", validate_model_url)(base_url)
        cfgv = {
            "provider": provider,
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
            "source": "local_byok",
            "storage": "browser_local",
        }

    t0 = time.monotonic()
    result = await _parent_attr("adapter", adapter).complete(
        prompt_messages("你是连接测试助手。", "请只回复两个字符: OK"),
        cfg=cfgv,
        timeout=25.0,
        # The completion budget can include hidden reasoning before the first visible token.
        max_tokens=512,
        billing_scope=BillingScope(ws.id, "settings:local_byok_test"),
        prompt_bundle="settings.llm_probe",
    )
    latency_ms = int((time.monotonic() - t0) * 1000)
    if not result.ok:
        err_code, err_ctx, err_retry = classify_llm_error(
            result.error,
            cfg=cfgv,
            upstream_error=result.upstream_error,
            stream_error=(result.meta or {}).get("stream_error"),
        )
        err_obj = build_error_object(err_code, lang=lang, context=err_ctx, retry_after=err_retry, request_id=req_id)
        return {
            "ok": False,
            "saved_to_cloud": False,
            "latency_ms": latency_ms,
            "model": cfgv.get("model"),
            "error": err_obj["message"],
            "hint": _parent_attr("_friendly_connectivity_hint", _friendly_connectivity_hint)(
                err_code, str(cfgv.get("base_url") or ""), body.transport, lang
            ),
            "error_detail": err_obj,
        }
    return {
        "ok": True,
        "saved_to_cloud": False,
        "storage": "local_keychain" if body.transport == "edge_daemon" else "browser_local",
        "latency_ms": latency_ms,
        "provider": cfgv.get("provider"),
        "model": cfgv.get("model"),
        "reply_preview": (result.content or "").strip()[:40],
    }


@router.delete("/settings/cloud-byok-cleanup")
async def cleanup_legacy_cloud_byok_keys(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
):
    """Wipe any legacy cloud-persisted BYOK / billing rows for this workspace (and owner global DB overrides)."""
    keys = [f"ws:{ws.id}:llm", f"ws:{ws.id}:llm_registry", f"asr:{ws.id}", f"tts:{ws.id}"]
    if scope.is_owner:
        keys.extend(["llm", "llm_registry", BILLING_SETTING_KEY])
    res = await session.execute(delete(AppSetting).where(AppSetting.key.in_(keys)))
    await session.commit()
    _parent_attr("set_llm_config_cache", set_llm_config_cache)(None)
    return {"cleaned_count": int(res.rowcount or 0)}
