"""Local-only Edge Daemon LLM proxy (`llm_complete` RPC) — API keys never leave OS Keychain."""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from interviewbuddy_cli.byok_sync import LOCAL_BYOK_KEY, _default_base_url, _default_model, _load_json_secret
from interviewbuddy_cli.keychain import KeychainStore

_PROVIDER_LABELS: dict[str, str] = {
    "deepseek": "DeepSeek",
    "qwen": "通义千问",
    "zhipu": "智谱 GLM",
    "siliconflow": "硅基流动",
    "kimi": "Kimi (Moonshot)",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Google Gemini",
    "openrouter": "OpenRouter",
    "ollama": "Ollama 本机",
    "custom": "自定义兼容",
}


def _host_of(url: str) -> str:
    try:
        parsed = urlsplit(url.strip())
        return parsed.netloc or parsed.path or url
    except Exception:
        return ""


def _infer_caps(model: str) -> dict[str, bool]:
    low = model.lower()
    vision = any(tok in low for tok in ("gpt-4o", "gpt-4.1", "gpt-5", "claude-3", "claude-4", "claude-sonnet", "claude-opus", "gemini-", "qwen-vl", "glm-4v", "kimi-k2.5"))
    native_pdf = any(tok in low for tok in ("gemini-", "claude-3", "claude-4", "claude-sonnet", "claude-opus", "gpt-4.1", "gpt-5"))
    reasoning = any(tok in low for tok in ("reasoner", "-r1", "qwq", "thinking", "o1", "o3", "o4", "claude-sonnet-4", "claude-opus-4", "gemini-2.5-pro", "gpt-5"))
    return {"vision": vision, "native_pdf": native_pdf, "reasoning": reasoning}


def list_local_model_descriptors(keychain: KeychainStore) -> list[dict[str, Any]]:
    """Return strictly non-secret descriptors for all models configured in OS Keychain."""
    local_map = _load_json_secret(keychain, LOCAL_BYOK_KEY)
    out: list[dict[str, Any]] = []
    for idx, (key, entry) in enumerate(local_map.items()):
        if not isinstance(entry, Mapping):
            continue
        api_key = str(entry.get("api_key") or "").strip()
        provider = str(entry.get("provider") or key).strip().lower()
        base_url = str(entry.get("base_url") or _default_base_url(provider)).strip()
        model = str(entry.get("model") or _default_model(provider)).strip()
        if not (api_key and provider and model):
            continue
        out.append(
            {
                "provider": provider,
                "provider_name": _PROVIDER_LABELS.get(provider, provider),
                "model": model,
                "label": str(entry.get("label") or f"{_PROVIDER_LABELS.get(provider, provider)} · {model}"),
                "base_url_host": _host_of(base_url),
                "is_default": bool(entry.get("is_default")) or idx == 0,
                "is_fast": bool(entry.get("is_fast", False)),
                "capabilities": _infer_caps(model),
            }
        )
    if out and not any(m["is_default"] for m in out):
        out[0]["is_default"] = True
    return out


def _resolve_local_entry(keychain: KeychainStore, *, provider: str, model: str) -> dict[str, str] | None:
    """Resolve real local base_url & api_key strictly from OS Keychain (never trusts cloud URLs)."""
    local_map = _load_json_secret(keychain, LOCAL_BYOK_KEY)
    want_prov = provider.strip().lower()
    want_model = model.strip()
    for key, entry in local_map.items():
        if not isinstance(entry, Mapping):
            continue
        e_prov = str(entry.get("provider") or key).strip().lower()
        e_model = str(entry.get("model") or "").strip()
        e_key = str(entry.get("api_key") or "").strip()
        e_url = str(entry.get("base_url") or _default_base_url(e_prov)).strip().rstrip("/")
        if e_key and e_prov == want_prov and (not want_model or e_model == want_model):
            return {"provider": e_prov, "model": want_model or e_model, "base_url": e_url, "api_key": e_key}
    for key, entry in local_map.items():
        if not isinstance(entry, Mapping):
            continue
        e_prov = str(entry.get("provider") or key).strip().lower()
        e_key = str(entry.get("api_key") or "").strip()
        e_url = str(entry.get("base_url") or _default_base_url(e_prov)).strip().rstrip("/")
        if e_key and (not want_prov or e_prov == want_prov):
            return {"provider": e_prov, "model": want_model or str(entry.get("model") or _default_model(e_prov)), "base_url": e_url, "api_key": e_key}
    return None


async def execute_local_llm_rpc(
    keychain: KeychainStore,
    *,
    params: Mapping[str, Any],
    send_stream_delta: Callable[[dict[str, Any]], Awaitable[None]],
    timeout: float = 150.0,
) -> dict[str, Any]:
    """Execute `llm_complete` locally using OS Keychain credentials and stream deltas over WSS."""
    provider = str(params.get("provider") or "").strip().lower()
    model = str(params.get("model") or "").strip()
    raw_payload = params.get("payload")
    if not isinstance(raw_payload, Mapping):
        return {"_rpc_error": True, "error_code": "INVALID_PAYLOAD", "message": "Missing LLM request payload."}

    entry = _resolve_local_entry(keychain, provider=provider, model=model)
    if entry is None:
        return {
            "_rpc_error": True,
            "error_code": "LOCAL_MODEL_NOT_FOUND",
            "message": f"本机 Keychain 未找到模型 {provider}/{model}，请先运行 `interviewbuddy model setup`。",
        }

    wire_payload = dict(raw_payload)
    wire_payload["model"] = entry["model"]
    want_stream = bool(params.get("stream", False))
    wire_payload["stream"] = want_stream
    url = f"{entry['base_url']}/chat/completions"
    headers = {
        "Authorization": f"Bearer {entry['api_key']}",
        "Content-Type": "application/json",
    }

    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls_acc: dict[int, dict[str, Any]] = {}
    usage_out: dict[str, Any] | None = None
    finish_reason: str | None = None

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=20.0)) as client:
            if not want_stream:
                resp = await client.post(url, headers=headers, json=wire_payload)
                if resp.status_code >= 400:
                    return {
                        "_rpc_error": True,
                        "error_code": f"UPSTREAM_HTTP_{resp.status_code}",
                        "message": f"模型服务商返回 HTTP {resp.status_code}: {resp.text[:240]}",
                    }
                data = resp.json()
                choice = ((data.get("choices") or [{}])[0]) if isinstance(data, Mapping) else {}
                msg = choice.get("message") if isinstance(choice, Mapping) else {}
                content = str((msg or {}).get("content") or "")
                tcs = (msg or {}).get("tool_calls") or []
                usage_out = data.get("usage") if isinstance(data, Mapping) else None
                raw_fr = choice.get("finish_reason") if isinstance(choice, Mapping) else None
                resolved_fr = str(raw_fr).strip() if isinstance(raw_fr, str) and raw_fr.strip() else ("tool_calls" if tcs else "stop")
                raw_rc = (msg or {}).get("reasoning_content") or (msg or {}).get("reasoning")
                return {
                    "content": content,
                    "tool_calls": tcs,
                    "usage": usage_out,
                    "finish_reason": resolved_fr,
                    **({"reasoning_content": raw_rc} if isinstance(raw_rc, str) and raw_rc else {}),
                }

            async with client.stream("POST", url, headers=headers, json=wire_payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")[:240]
                    return {
                        "_rpc_error": True,
                        "error_code": f"UPSTREAM_HTTP_{resp.status_code}",
                        "message": f"模型服务商返回 HTTP {resp.status_code}: {body}",
                    }
                async for raw_line in resp.aiter_lines():
                    line = raw_line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    chunk_str = line[5:].strip()
                    if chunk_str == "[DONE]":
                        break
                    try:
                        evt = json.loads(chunk_str)
                    except ValueError:
                        continue
                    if not isinstance(evt, Mapping):
                        continue
                    if isinstance(evt.get("usage"), Mapping):
                        usage_out = dict(evt["usage"])
                    choices = evt.get("choices") or []
                    if not choices or not isinstance(choices[0], Mapping):
                        continue
                    raw_fr = choices[0].get("finish_reason")
                    if isinstance(raw_fr, str) and raw_fr.strip():
                        finish_reason = raw_fr.strip()
                    delta = choices[0].get("delta") or {}
                    if not isinstance(delta, Mapping):
                        continue
                    c_text = delta.get("content")
                    r_text = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(c_text, str) and c_text:
                        content_parts.append(c_text)
                    if isinstance(r_text, str) and r_text:
                        reasoning_parts.append(r_text)
                    if (isinstance(c_text, str) and c_text) or (isinstance(r_text, str) and r_text):
                        await send_stream_delta(
                            {
                                **({"content": c_text} if isinstance(c_text, str) and c_text else {}),
                                **({"reasoning": r_text} if isinstance(r_text, str) and r_text else {}),
                            }
                        )
                    for tc in delta.get("tool_calls") or ():
                        if not isinstance(tc, Mapping):
                            continue
                        idx = int(tc.get("index", 0))
                        slot = tool_calls_acc.setdefault(
                            idx,
                            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                        )
                        if tc.get("id"):
                            slot["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if isinstance(fn, Mapping):
                            if fn.get("name"):
                                slot["function"]["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += str(fn["arguments"])
    except httpx.TimeoutException:
        return {"_rpc_error": True, "error_code": "UPSTREAM_TIMEOUT", "message": "本机请求模型接口超时，请检查本机网络或代理设置。"}
    except Exception as exc:
        return {"_rpc_error": True, "error_code": "LOCAL_LLM_ERROR", "message": f"本机调用模型失败：{type(exc).__name__}: {str(exc)[:220]}"}

    tcs_out = [tool_calls_acc[i] for i in sorted(tool_calls_acc)]
    resolved_fr = finish_reason or ("tool_calls" if tcs_out else "stop")
    rc_out = "".join(reasoning_parts)
    return {
        "content": "".join(content_parts),
        "tool_calls": tcs_out,
        "usage": usage_out,
        "finish_reason": resolved_fr,
        **({"reasoning_content": rc_out} if rc_out else {}),
    }


__all__ = ["execute_local_llm_rpc", "list_local_model_descriptors"]
