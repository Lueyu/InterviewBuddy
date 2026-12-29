"""Streaming SSE parser for OpenAI-compatible local BYOK completions."""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from interviewbuddy_cli.privacy_guard import scrub_outbound_payload


def read_openai_sse_stream(
    resp: httpx.Response,
    default_model: str,
    *,
    wall_deadline: float | None = None,
    on_heartbeat: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Consume an OpenAI-compatible SSE stream and return normalized response fields."""
    content_parts: list[str] = []
    content_chars = 0
    reasoning_chars = 0
    finish_reason: str | None = None
    tokens = 0
    model_seen = default_model
    tc_acc: dict[int, dict[str, str]] = {}
    last_hb = time.monotonic()

    for raw_line in resp.iter_lines():
        if wall_deadline is not None and time.monotonic() > wall_deadline:
            return {
                "ok": False,
                "content": "".join(content_parts),
                "tool_calls": (),
                "tokens_used": max(0, tokens),
                "model": model_seen,
                "finish_reason": finish_reason,
                "reasoning_chars": reasoning_chars,
                "error": "外层墙钟熔断超时，已中止本次本地精讲调用。",
            }
        line = str(raw_line or "").strip()
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            chunk = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(chunk, Mapping):
            continue
        err_obj = chunk.get("error")
        if err_obj is not None:
            raw_err = (
                str(err_obj.get("message") or err_obj)
                if isinstance(err_obj, Mapping)
                else str(err_obj)
            )
            return {
                "ok": False,
                "content": "".join(content_parts),
                "tool_calls": (),
                "tokens_used": max(0, tokens),
                "model": model_seen,
                "finish_reason": finish_reason,
                "reasoning_chars": reasoning_chars,
                "error": f"上游流式接口返回错误：{scrub_outbound_payload(raw_err[:260])}",
            }
        if isinstance(chunk.get("model"), str) and chunk["model"]:
            model_seen = chunk["model"]
        usage = chunk.get("usage")
        if isinstance(usage, Mapping):
            t = int(usage.get("total_tokens") or 0)
            if t <= 0:
                t = int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
            if t > 0:
                tokens = t
        choices = chunk.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
            ch0 = choices[0]
            fr = str(ch0.get("finish_reason") or "").strip()
            if fr:
                finish_reason = fr
            delta = ch0.get("delta") if isinstance(ch0.get("delta"), Mapping) else {}
            dc = delta.get("content")
            if isinstance(dc, str) and dc:
                content_parts.append(dc)
                content_chars += len(dc)
            dr = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(dr, str) and dr:
                reasoning_chars += len(dr)
            raw_tcs = delta.get("tool_calls")
            if isinstance(raw_tcs, list):
                for item in raw_tcs:
                    if not isinstance(item, Mapping):
                        continue
                    idx = int(item.get("index") or 0)
                    slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if item.get("id"):
                        slot["id"] = str(item["id"])
                    fn = item.get("function") if isinstance(item.get("function"), Mapping) else {}
                    if fn.get("name"):
                        slot["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        slot["arguments"] += str(fn["arguments"])
        now = time.monotonic()
        if on_heartbeat is not None and (now - last_hb) >= 8.0:
            last_hb = now
            try:
                on_heartbeat(content_chars, reasoning_chars)
            except Exception:
                pass

    parsed_tcs: list[dict[str, Any]] = []
    for idx in sorted(tc_acc):
        slot = tc_acc[idx]
        name = slot["name"].strip()
        if not name:
            continue
        args_dict: dict[str, Any] = {}
        if slot["arguments"].strip():
            try:
                loaded = json.loads(slot["arguments"])
                if isinstance(loaded, dict):
                    args_dict = loaded
            except ValueError:
                args_dict = {}
        parsed_tcs.append(
            {
                "id": slot["id"] or f"call_{idx}_{int(time.time() * 1000)}",
                "name": name,
                "arguments": args_dict,
            }
        )
    content = "".join(content_parts)
    if not content.strip() and not parsed_tcs:
        is_reasoning_exhausted = finish_reason == "length" or reasoning_chars > 0
        return {
            "ok": False,
            "content": "",
            "tool_calls": (),
            "tokens_used": max(0, tokens),
            "model": model_seen,
            "finish_reason": finish_reason,
            "reasoning_chars": reasoning_chars,
            "error": (
                "模型深度思考耗尽了单次输出上限，未产出有效正文。"
                if is_reasoning_exhausted
                else "上游流式接口未返回任何有效正文或工具调用（空流或非 SSE 响应）。"
            ),
        }
    return {
        "ok": True,
        "content": content,
        "tool_calls": parsed_tcs,
        "tokens_used": max(0, tokens),
        "model": model_seen,
        "finish_reason": finish_reason,
        "reasoning_chars": reasoning_chars,
        "error": None,
    }


__all__ = ["read_openai_sse_stream"]
