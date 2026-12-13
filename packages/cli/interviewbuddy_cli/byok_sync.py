"""BYOK synchronization and precedence: Plan A (local override) > Plan C (cloud synced) > Plan B (explicit relay)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.state_db import load_config

CLOUD_BYOK_KEY = "byok_cloud_bundle"
LOCAL_BYOK_KEY = "byok_local_overrides"


class NoModelKeyError(RuntimeError):
    """Raised when neither Plan A, Plan C, nor explicit Plan B relay is configured."""


@dataclass(frozen=True)
class ModelExecutionPlan:
    plan: Literal["A", "C", "B"]
    source: str
    direct_vendor_call: bool
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    warning: str | None = None


def _load_json_secret(keychain: KeychainStore, secret_key: str) -> dict[str, Any]:
    raw = keychain.get_secret(secret_key)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def clear_cloud_byok(keychain: KeychainStore) -> None:
    keychain.delete_secret(CLOUD_BYOK_KEY)


def sync_cloud_byok(
    client: httpx.Client,
    *,
    device_token: str,
    keychain: KeychainStore,
) -> dict[str, Any]:
    """Deprecated: BYOK keys live strictly locally and are never synced from cloud."""
    clear_cloud_byok(keychain)
    return {
        "synced": False,
        "cleared": True,
        "deprecated": True,
        "message": "BYOK 密钥仅存于本机，请使用 `interviewbuddy model setup` 在本地配置。",
    }


def set_local_key(
    keychain: KeychainStore,
    *,
    provider: str,
    api_key: str,
    base_url: str = "",
    model: str = "",
) -> None:
    clean_prov = provider.strip().lower()
    if not clean_prov or not api_key.strip():
        raise ValueError("provider and api_key must be non-empty")
    current = _load_json_secret(keychain, LOCAL_BYOK_KEY)
    current[clean_prov] = {
        "provider": clean_prov,
        "api_key": api_key.strip(),
        "base_url": base_url.strip() or _default_base_url(clean_prov),
        "model": model.strip() or _default_model(clean_prov),
    }
    keychain.set_secret(LOCAL_BYOK_KEY, json.dumps(current, ensure_ascii=False))


def clear_local_key(keychain: KeychainStore, *, provider: str | None = None) -> None:
    if provider is None:
        keychain.delete_secret(LOCAL_BYOK_KEY)
        return
    current = _load_json_secret(keychain, LOCAL_BYOK_KEY)
    current.pop(provider.strip().lower(), None)
    if current:
        keychain.set_secret(LOCAL_BYOK_KEY, json.dumps(current, ensure_ascii=False))
    else:
        keychain.delete_secret(LOCAL_BYOK_KEY)


def _default_base_url(provider: str) -> str:
    return {
        "deepseek": "https://api.deepseek.com/v1",
        "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "zhipu": "https://open.bigmodel.cn/api/paas/v4",
        "siliconflow": "https://api.siliconflow.cn/v1",
        "kimi": "https://api.moonshot.cn/v1",
        "openai": "https://api.openai.com/v1",
        "openai_compatible": "https://api.openai.com/v1",
        "anthropic": "https://api.anthropic.com/v1",
        "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
        "openrouter": "https://openrouter.ai/api/v1",
        "ollama": "http://127.0.0.1:11434/v1",
    }.get(provider.lower(), "https://api.openai.com/v1")


def _default_model(provider: str) -> str:
    return {
        "deepseek": "deepseek-chat",
        "qwen": "qwen-plus",
        "zhipu": "glm-4.5-air",
        "siliconflow": "deepseek-ai/DeepSeek-V3",
        "kimi": "kimi-k2-0905-preview",
        "openai": "gpt-4.1-mini",
        "openai_compatible": "deepseek-chat",
        "anthropic": "claude-sonnet-4-6",
        "gemini": "gemini-2.5-flash",
        "openrouter": "anthropic/claude-sonnet-4",
        "ollama": "qwen2.5:14b",
    }.get(provider.lower(), "deepseek-chat")


def resolve_model_execution_plan(
    ib_home: Path | str | None,
    keychain: KeychainStore,
    *,
    preferred_provider: str | None = None,
) -> ModelExecutionPlan:
    # 1. Plan A: local CLI override takes precedence
    local_map = _load_json_secret(keychain, LOCAL_BYOK_KEY)
    if local_map:
        pick_key = (
            preferred_provider.lower()
            if preferred_provider and preferred_provider.lower() in local_map
            else next(iter(local_map))
        )
        entry = local_map[pick_key]
        if entry.get("api_key"):
            return ModelExecutionPlan(
                plan="A",
                source="local_keychain",
                direct_vendor_call=True,
                provider=str(entry.get("provider") or pick_key),
                base_url=str(entry.get("base_url") or _default_base_url(pick_key)),
                model=str(entry.get("model") or _default_model(pick_key)),
                api_key=str(entry["api_key"]),
            )

    # 2. Plan C: cloud BYOK synced to OS keychain
    cloud = _load_json_secret(keychain, CLOUD_BYOK_KEY)
    providers = [p for p in (cloud.get("providers") or []) if isinstance(p, dict) and p.get("api_key")]
    if providers:
        chosen = (
            next((p for p in providers if preferred_provider and p.get("provider") == preferred_provider.lower()), None)
            or providers[0]
        )
        models = chosen.get("models") or []
        model_name = (
            str(models[0].get("model") or "")
            if models and isinstance(models[0], dict)
            else _default_model(str(chosen.get("provider") or "openai"))
        )
        return ModelExecutionPlan(
            plan="C",
            source="cloud_byok_synced",
            direct_vendor_call=True,
            provider=str(chosen.get("provider") or chosen.get("id") or "openai"),
            base_url=str(chosen.get("base_url") or _default_base_url(str(chosen.get("provider") or "openai"))),
            model=model_name,
            api_key=str(chosen["api_key"]),
        )

    # 3. Plan B: explicit cloud relay opt-in flag
    cfg = load_config(ib_home)
    if bool(cfg.get("plan_b_cloud_relay")):
        return ModelExecutionPlan(
            plan="B",
            source="cloud_relay",
            direct_vendor_call=False,
            warning="⚠ 方案 B 已开启：代码片段会经过云端中转（每日 1 仓库上限，受全站熔断约束）。",
        )

    raise NoModelKeyError(
        "本机尚未配置模型 Key：请运行 `interviewbuddy model setup` 在本机完成配置（密钥仅存本机 OS Keychain，不上传云端）。"
    )


def call_vendor_chat(
    plan: ModelExecutionPlan,
    messages: list[dict[str, Any]],
    *,
    client: httpx.Client | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Send direct vendor completion request under Plan A / Plan C (never routing code through InterviewBuddy cloud)."""
    if not plan.direct_vendor_call or not plan.api_key or not plan.base_url:
        raise ValueError("Direct vendor call requires Plan A or Plan C with base_url and api_key")
    url = plan.base_url.rstrip("/") + "/chat/completions"
    own_client = client is None
    http = client or httpx.Client(timeout=timeout)
    try:
        resp = http.post(
            url,
            headers={"Authorization": f"Bearer {plan.api_key}", "Content-Type": "application/json"},
            json={"model": plan.model, "messages": messages, "temperature": 0.2},
        )
        resp.raise_for_status()
        return resp.json()
    finally:
        if own_client:
            http.close()


__all__ = [
    "CLOUD_BYOK_KEY",
    "LOCAL_BYOK_KEY",
    "ModelExecutionPlan",
    "NoModelKeyError",
    "call_vendor_chat",
    "clear_cloud_byok",
    "clear_local_key",
    "resolve_model_execution_plan",
    "set_local_key",
    "sync_cloud_byok",
]
