"""Stateless OpenAI-compatible HTTPx adapter and transport policy types for codekit autopilot."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass(frozen=True)
class BillingScope:
    workspace_id: int
    purpose: str = ""


class BudgetPolicyError(ValueError):
    def __init__(self, code: str, message: str, *, phase: str = "preflight", retry_after=None, usage=None, request_meta=None):
        super().__init__(message)
        self.code = code
        self.phase = phase
        self.retry_after = retry_after
        self.usage = usage
        self.request_meta = request_meta


class OutboundPolicyError(ValueError):
    def __init__(self, code: str, message: str, *, request_meta=None):
        super().__init__(message)
        self.code = code
        self.request_meta = request_meta


@dataclass(frozen=True)
class LLMCallResult:
    ok: bool
    content: str | None = None
    tool_calls: tuple[Any, ...] = ()
    finish_reason: str | None = None
    usage: dict[str, int] | None = None
    error: dict[str, Any] | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    upstream_error: dict[str, str] | None = None
    reasoning_content: str | None = None


def prompt_messages(system: str, user: str) -> list[dict[str, Any]]:
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _estimate_tokens(messages: Sequence[Mapping[str, Any]]) -> tuple[int, str]:
    chars = sum(len(str(m.get("role") or "")) + len(str(m.get("content") or "")) + 8 for m in messages)
    return max(1, math.ceil(chars / 3)), "approx_chars_not_actual_tokens"


class AgentAdapter:
    """Zero-server stateless OpenAI-compatible HTTPx adapter for local device autopilot."""

    async def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        cfg: dict[str, Any] | None = None,
        json_mode: bool = False,
        billing_scope: BillingScope | None = None,
        timeout: float = 180.0,
        meta_sink: dict[str, Any] | None = None,
        stream: bool = False,
        total_timeout: float | None = None,
        **_extra: Any,
    ) -> LLMCallResult:
        _ = billing_scope, total_timeout
        conf = dict(cfg or {})
        base_url = str(conf.get("base_url") or "").rstrip("/")
        api_key = str(conf.get("api_key") or "")
        model = str(conf.get("model") or "")
        if not (base_url and api_key and model):
            return LLMCallResult(ok=False, error={"kind": "configuration", "message": "Missing model credentials"})

        body: dict[str, Any] = {
            "model": model,
            "messages": [dict(m) for m in messages],
            "stream": bool(stream),
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if isinstance(conf.get("output_limit"), int) and conf["output_limit"] > 0:
            body["max_tokens"] = int(conf["output_limit"])
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        req_timeout = httpx.Timeout(timeout)
        meta: dict[str, Any] = {"provider": conf.get("provider"), "model": model}
        try:
            async with httpx.AsyncClient(timeout=req_timeout) as client:
                if not stream:
                    resp = await client.post(url, headers=headers, json=body)
                    req_id = resp.headers.get("x-request-id")
                    if req_id:
                        meta["request_id"] = req_id
                    if resp.status_code != 200:
                        ra = resp.headers.get("retry-after")
                        retry_after = int(ra) if ra and ra.isdigit() else None
                        if meta_sink is not None:
                            meta_sink.update(meta)
                        return LLMCallResult(
                            ok=False,
                            error={"status": resp.status_code, "request_id": req_id, "retry_after": retry_after},
                            meta=meta,
                        )
                    payload = resp.json()
                    if not req_id and isinstance(payload, dict) and isinstance(payload.get("id"), str):
                        req_id = payload["id"]
                        meta["request_id"] = req_id
                    choice = (payload.get("choices") or [{}])[0]
                    msg = choice.get("message") or {}
                    finish = choice.get("finish_reason")
                    if finish:
                        meta["finish_reason"] = finish
                    usage = payload.get("usage")
                    if meta_sink is not None:
                        meta_sink.update(meta)
                    return LLMCallResult(
                        ok=True,
                        content=msg.get("content"),
                        finish_reason=finish,
                        usage=usage if isinstance(usage, dict) else None,
                        meta=meta,
                        reasoning_content=msg.get("reasoning_content"),
                    )

                content_parts: list[str] = []
                reasoning_chars = 0
                finish_reason: str | None = None
                usage_obj: dict[str, int] | None = None
                meta["stream_done"] = False
                async with client.stream("POST", url, headers=headers, json=body) as resp:
                    req_id = resp.headers.get("x-request-id")
                    if req_id:
                        meta["request_id"] = req_id
                    if resp.status_code != 200:
                        ra = resp.headers.get("retry-after")
                        retry_after = int(ra) if ra and ra.isdigit() else None
                        if meta_sink is not None:
                            meta_sink.update(meta)
                        return LLMCallResult(
                            ok=False,
                            error={"status": resp.status_code, "request_id": req_id, "retry_after": retry_after},
                            meta=meta,
                        )
                    async for raw_line in resp.aiter_lines():
                        line = raw_line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            meta["stream_done"] = True
                            break
                        try:
                            chunk = json.loads(data_str)
                        except ValueError:
                            continue
                        if isinstance(chunk.get("usage"), dict):
                            usage_obj = chunk["usage"]
                        for ch in chunk.get("choices") or []:
                            if ch.get("finish_reason"):
                                finish_reason = ch["finish_reason"]
                            delta = ch.get("delta") or {}
                            if isinstance(delta.get("content"), str):
                                content_parts.append(delta["content"])
                            if isinstance(delta.get("reasoning_content"), str):
                                reasoning_chars += len(delta["reasoning_content"])
                    else:
                        meta["stream_done"] = True
                if finish_reason:
                    meta["finish_reason"] = finish_reason
                meta["reasoning_chars"] = reasoning_chars
                text = "".join(content_parts)
                if not text and reasoning_chars > 0:
                    meta["stream_error"] = "empty_content"
                if meta_sink is not None:
                    meta_sink.update(meta)
                return LLMCallResult(
                    ok=bool(text),
                    content=text if text else None,
                    finish_reason=finish_reason,
                    usage=usage_obj,
                    meta=meta,
                )
        except httpx.TimeoutException:
            if meta_sink is not None:
                meta_sink.update(meta)
            return LLMCallResult(ok=False, error={"kind": "timeout"}, meta=meta)
        except httpx.HTTPError:
            if meta_sink is not None:
                meta_sink.update(meta)
            return LLMCallResult(ok=False, error={"kind": "network"}, meta=meta)


__all__ = [
    "AgentAdapter",
    "BillingScope",
    "BudgetPolicyError",
    "LLMCallResult",
    "OutboundPolicyError",
    "_estimate_tokens",
    "prompt_messages",
]
