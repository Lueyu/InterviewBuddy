"""Dependency-inverted runtime bridge allowing `ai/llm` to inspect and invoke Edge Daemon local models via WSS."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

EdgeListModelsFn = Callable[[int], list[dict[str, Any]]]
EdgeStreamCompleteFn = Callable[..., Awaitable[dict[str, Any]]]

_LIST_MODELS_FN: EdgeListModelsFn | None = None
_STREAM_COMPLETE_FN: EdgeStreamCompleteFn | None = None


def register_edge_llm_provider(
    *,
    list_models: EdgeListModelsFn,
    stream_complete: EdgeStreamCompleteFn,
) -> None:
    global _LIST_MODELS_FN, _STREAM_COMPLETE_FN
    _LIST_MODELS_FN = list_models
    _STREAM_COMPLETE_FN = stream_complete


def clear_edge_llm_provider() -> None:
    global _LIST_MODELS_FN, _STREAM_COMPLETE_FN
    _LIST_MODELS_FN = None
    _STREAM_COMPLETE_FN = None


def get_edge_daemon_models(workspace_id: int | None) -> list[dict[str, Any]]:
    if workspace_id is None or _LIST_MODELS_FN is None:
        return []
    try:
        items = _LIST_MODELS_FN(int(workspace_id))
        return list(items) if isinstance(items, list) else []
    except Exception:
        return []


def resolve_edge_daemon_llm(
    workspace_id: int | None,
    *,
    slot: str = "primary",
    override_model_id: str | None = None,
) -> dict[str, Any] | None:
    models = get_edge_daemon_models(workspace_id)
    if not models:
        return None
    chosen: dict[str, Any] | None = None
    clean_override = (override_model_id or "").strip()
    if clean_override:
        bare = clean_override.split("::")[-1].strip()
        for item in models:
            if item.get("id") == clean_override or item.get("model") == clean_override:
                chosen = item
                break
        if chosen is None and bare:
            for item in models:
                if item.get("model") == bare:
                    chosen = item
                    break
        if chosen is None and clean_override.startswith("edge::"):
            return None
    if chosen is None and slot == "fast":
        chosen = next((m for m in models if m.get("is_fast")), None)
    if chosen is None:
        chosen = next((m for m in models if m.get("is_default")), None) or models[0]
    caps = chosen.get("capabilities") if isinstance(chosen.get("capabilities"), dict) else {}
    norm_caps = {
        "vision": bool(caps.get("vision", False)),
        "native_pdf": bool(caps.get("native_pdf", False)),
        "reasoning": bool(caps.get("reasoning", False)),
    }
    return {
        "provider": str(chosen.get("provider") or "openai_compatible"),
        "provider_id": str(chosen.get("provider_id") or chosen.get("provider") or "edge"),
        "base_url": str(chosen.get("base_url_host") or "edge://local-daemon"),
        "model": str(chosen.get("model") or ""),
        "model_id": str(chosen.get("id") or ""),
        "label": str(chosen.get("label") or chosen.get("model") or ""),
        "api_key": "__edge_daemon_local_keychain__",
        "capabilities": norm_caps,
        "vision": norm_caps["vision"],
        "native_pdf": norm_caps["native_pdf"],
        "reasoning": norm_caps["reasoning"],
        "slot": slot,
        "source": "edge_daemon",
        "storage": "local_keychain",
        "transport": "edge_daemon",
        "device_id": chosen.get("device_id"),
        "device_name": str(chosen.get("device_name") or ""),
        "workspace_id": int(workspace_id),
    }


async def dispatch_edge_llm_complete(
    *,
    workspace_id: int,
    device_id: int | None = None,
    provider: str,
    model: str,
    payload: dict[str, Any],
    stream: bool = False,
    timeout: float = 120.0,
    on_content: Callable[[str], Awaitable[None] | None] | None = None,
    on_reasoning: Callable[[str], Awaitable[None] | None] | None = None,
) -> dict[str, Any]:
    if _STREAM_COMPLETE_FN is None:
        return {
            "ok": False,
            "error_code": "DEVICE_OFFLINE",
            "message": "本机守护进程未在线，请先在终端运行 `interviewbuddy daemon start`。",
        }
    return await _STREAM_COMPLETE_FN(
        workspace_id=workspace_id,
        device_id=device_id,
        provider=provider,
        model=model,
        payload=payload,
        stream=stream,
        timeout=timeout,
        on_content=on_content,
        on_reasoning=on_reasoning,
    )


__all__ = [
    "clear_edge_llm_provider",
    "dispatch_edge_llm_complete",
    "get_edge_daemon_models",
    "register_edge_llm_provider",
    "resolve_edge_daemon_llm",
]
