"""Edge WSS streaming LLM proxy dispatch and non-secret local model discovery."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
import inspect
import time
from typing import Any
from uuid import uuid4

from app.domains.devices.task_kinds import scrub_payload_secrets
from app.domains.devices.ws_protocol import EdgeWsConnection, PendingRpc, offline_error
from app.platform.runtime.edge_llm_bridge import register_edge_llm_provider

_FORBIDDEN_MODEL_SECRET_KEYS = frozenset({"api_key", "key", "secret", "token", "password", "authorization"})


def sanitize_edge_local_models(
    raw_models: Sequence[Mapping[str, Any]] | None,
    *,
    device_id: int,
    device_name: str,
) -> list[dict[str, Any]]:
    """Strip any secret keys and normalize local model descriptors announced by Edge Daemon."""
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in (raw_models or ())[:32]:
        if not isinstance(raw, Mapping):
            continue
        provider = str(raw.get("provider") or "openai_compatible").strip().lower()[:64]
        model = str(raw.get("model") or "").strip()[:160]
        if not provider or not model:
            continue
        entry_id = f"edge::{device_id}::{provider}::{model}"
        if entry_id in seen:
            continue
        seen.add(entry_id)
        caps = raw.get("capabilities") if isinstance(raw.get("capabilities"), Mapping) else {}
        cleaned.append(
            {
                "id": entry_id,
                "provider": provider,
                "provider_id": f"edge-{provider}",
                "provider_name": str(raw.get("provider_name") or provider)[:80],
                "model": model,
                "label": str(raw.get("label") or f"{provider} / {model}")[:160],
                "base_url_host": str(raw.get("base_url_host") or "")[:200],
                "enabled": True,
                "has_key": True,
                "is_default": bool(raw.get("is_default", False)),
                "is_fast": bool(raw.get("is_fast", False)),
                "capabilities": {
                    "vision": bool(caps.get("vision", False)),
                    "native_pdf": bool(caps.get("native_pdf", False)),
                    "reasoning": bool(caps.get("reasoning", False)),
                },
                "storage": "local_keychain",
                "transport": "edge_daemon",
                "device_id": device_id,
                "device_name": device_name,
            }
        )
    if cleaned and not any(m["is_default"] for m in cleaned):
        cleaned[0]["is_default"] = True
    return cleaned


def list_workspace_edge_models(hub: Any, workspace_id: int) -> list[dict[str, Any]]:
    conns: list[EdgeWsConnection] = sorted(
        (c for c in hub._connections.values() if c.workspace_id == workspace_id),
        key=lambda c: c.last_seen_at,
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    for conn in conns:
        if conn.rpc_methods and "llm_complete" not in conn.rpc_methods:
            continue
        out.extend(list(conn.local_models))
    return out


async def dispatch_edge_llm_via_hub(
    hub: Any,
    *,
    workspace_id: int,
    device_id: int | None = None,
    provider: str,
    model: str,
    payload: Mapping[str, Any],
    stream: bool = False,
    timeout: float = 120.0,
    on_content: Callable[[str], Awaitable[None] | None] | None = None,
    on_reasoning: Callable[[str], Awaitable[None] | None] | None = None,
) -> dict[str, Any]:
    conn: EdgeWsConnection | None = hub._select_online_connection(
        workspace_id=workspace_id,
        device_id=device_id,
    )
    if conn is None:
        return offline_error("本机守护进程未在线，请先在终端运行 `interviewbuddy daemon start`。")
    if conn.rpc_methods and "llm_complete" not in conn.rpc_methods:
        return {
            "ok": False,
            "error_code": "DAEMON_UPGRADE_REQUIRED",
            "message": "当前本机守护进程版本较旧，不支持本地模型代理，请升级并重启：`interviewbuddy daemon upgrade`。",
        }

    eff_ms = max(5_000, int(min(timeout, 300.0) * 1000))
    request_id = f"rpc_{uuid4().hex[:16]}"
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[dict[str, Any]] = loop.create_future()
    delta_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def _on_stream(delta: dict[str, Any]) -> None:
        try:
            delta_queue.put_nowait(delta)
        except Exception:
            pass

    hub._pending_rpcs[request_id] = PendingRpc(
        request_id=request_id,
        conn_token=conn.conn_token,
        device_id=conn.device_id,
        future=fut,
        connection_epoch=conn.connection_epoch,
        on_stream=_on_stream,
    )

    first_content_ms: int | None = None
    first_reasoning_ms: int | None = None
    streamed_reasoning: list[str] = []
    started = time.perf_counter()

    async def _drain_deltas() -> None:
        nonlocal first_content_ms, first_reasoning_ms
        while True:
            item = await delta_queue.get()
            if item is None:
                return
            content_chunk = item.get("content")
            reasoning_chunk = item.get("reasoning")
            if isinstance(content_chunk, str) and content_chunk:
                if first_content_ms is None:
                    first_content_ms = max(1, int((time.perf_counter() - started) * 1000))
                if on_content is not None:
                    res = on_content(content_chunk)
                    if inspect.isawaitable(res):
                        await res
            if isinstance(reasoning_chunk, str) and reasoning_chunk:
                if first_reasoning_ms is None:
                    first_reasoning_ms = max(1, int((time.perf_counter() - started) * 1000))
                streamed_reasoning.append(reasoning_chunk)
                if on_reasoning is not None:
                    res = on_reasoning(reasoning_chunk)
                    if inspect.isawaitable(res):
                        await res

    drain_task = asyncio.create_task(_drain_deltas())
    rpc_params = {
        "provider": provider,
        "model": model,
        "payload": dict(payload),
        "stream": bool(stream),
    }
    cancelled = False
    try:
        try:
            await conn.send_json(
                {
                    "type": "rpc_request",
                    "request_id": request_id,
                    "method": "llm_complete",
                    "params": rpc_params,
                    "timeout_ms": eff_ms,
                    "connection_epoch": conn.connection_epoch,
                }
            )
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception:
            hub.unregister_connection(conn.device_id, conn.conn_token)
            return offline_error("本机守护进程连接已中断，请确认 `interviewbuddy daemon status`。")

        try:
            outcome = await asyncio.wait_for(fut, timeout=eff_ms / 1000.0)
        except asyncio.CancelledError:
            cancelled = True
            with suppress(Exception, asyncio.CancelledError):
                await conn.send_json({"type": "rpc_cancel", "request_id": request_id})
            raise
        except asyncio.TimeoutError:
            with suppress(Exception):
                await conn.send_json({"type": "rpc_cancel", "request_id": request_id})
            from app.domains.devices.ws_telemetry import schedule_edge_diagnostic

            schedule_edge_diagnostic(
                workspace_id=workspace_id,
                device_id=conn.device_id,
                method="llm_complete",
                error_code="EDGE_RPC_TIMEOUT",
                message=f"llm_complete({model}) 超时 >{int(timeout)}s",
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )
            return {
                "ok": False,
                "status": "error",
                "error_code": "EDGE_RPC_TIMEOUT",
                "message": f"本机守护进程调用模型超时（>{int(timeout)}s），请检查本机网络或模型代理设置。",
            }
    finally:
        hub._pending_rpcs.pop(request_id, None)
        with suppress(Exception):
            delta_queue.put_nowait(None)
        if cancelled:
            drain_task.cancel()
        with suppress(Exception, asyncio.CancelledError):
            await drain_task

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    if not outcome.get("ok"):
        from app.domains.devices.ws_telemetry import schedule_edge_diagnostic

        err_code = str(outcome.get("error_code") or "EDGE_LLM_ERROR")
        err_msg = str(outcome.get("message") or "本机守护进程模型调用失败。")
        schedule_edge_diagnostic(
            workspace_id=workspace_id,
            device_id=conn.device_id,
            method="llm_complete",
            error_code=err_code,
            message=err_msg,
            elapsed_ms=elapsed_ms,
        )
        return {
            "ok": False,
            "error_code": err_code,
            "message": err_msg,
            "elapsed_ms": elapsed_ms,
        }
    res = outcome.get("result") if isinstance(outcome.get("result"), dict) else {}
    raw_tcs = res.get("tool_calls") or []
    raw_rc = res.get("reasoning_content")
    reasoning_content = (
        raw_rc
        if isinstance(raw_rc, str) and raw_rc
        else (scrub_payload_secrets("".join(streamed_reasoning)) if streamed_reasoning else None)
    )
    return {
        "ok": True,
        "content": str(res.get("content") or ""),
        "tool_calls": raw_tcs,
        "usage": res.get("usage"),
        "finish_reason": res.get("finish_reason") or ("tool_calls" if raw_tcs else "stop"),
        **({"reasoning_content": reasoning_content} if reasoning_content else {}),
        **({"first_reasoning_ms": first_reasoning_ms} if first_reasoning_ms is not None else {}),
        "first_content_ms": first_content_ms if first_content_ms is not None else elapsed_ms,
        "elapsed_ms": elapsed_ms,
    }


def register_hub_with_llm_bridge(hub: Any) -> None:
    register_edge_llm_provider(
        list_models=lambda ws_id: list_workspace_edge_models(hub, ws_id),
        stream_complete=lambda **kwargs: dispatch_edge_llm_via_hub(hub, **kwargs),
    )


__all__ = [
    "dispatch_edge_llm_via_hub",
    "list_workspace_edge_models",
    "register_hub_with_llm_bridge",
    "sanitize_edge_local_models",
]
