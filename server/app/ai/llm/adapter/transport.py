"""AgentAdapter 底层 HTTP/SSE 传输钩子、流式/非流式请求执行与上游 HTTP 错误分类。"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import hashlib
import math
import random
import sys
import time
from typing import Any

import httpx

from app.ai.llm.adapter.types import ToolCallItem, _parse_response_tool_calls
from app.ai.llm.dialect import extract_usage_metrics
from app.ai.llm.stream import ChatCompletionStream, StreamFailure
from app.platform.errors import CONTEXT_LENGTH_MARKERS, parse_upstream_error_body
from app.platform.runtime.failure_signals import FailureCode, record_failure
from app.platform.security.outbound import OutboundPolicyError
from app.platform.security.redaction import retry_seconds, safe_request_id

_RETRYABLE_HTTP_STATUSES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_MAX_RETRY_AFTER_SLEEP_SECONDS = 8.0
_MAX_BACKOFF_BASE_SECONDS = 4.0


def _compute_retry_delay(
    attempt: int,
    *,
    retry_after: int | float | None,
    remaining_timeout: float,
) -> float | None:
    """Compute bounded jittered backoff delay, or None when budget/Retry-After forbids sleeping."""
    if retry_after is not None:
        if isinstance(retry_after, bool):
            return None
        try:
            ra = float(retry_after)
        except (TypeError, ValueError):
            ra = 0.0
        if not math.isfinite(ra) or ra > _MAX_RETRY_AFTER_SLEEP_SECONDS:
            return None
        delay = max(0.05, ra)
    else:
        base = min(_MAX_BACKOFF_BASE_SECONDS, 0.25 * (2 ** max(0, attempt)))
        delay = random.uniform(base * 0.5, base)
    if delay + 1.5 >= remaining_timeout:
        return None
    return delay

def _pkg():
    return sys.modules[__package__]

def build_transport_hooks(call_meta: dict[str, Any], t0_ref: list[float]):
    request_kind = 'UNKNOWN'

    async def record_transport_event(event: str, info: dict[str, Any]) -> None:
        nonlocal request_kind
        t0 = t0_ref[0]
        parts = event.split(".")
        if len(parts) != 3:
            return
        protocol, operation, outcome = parts
        if protocol not in {"connection", "proxy", "http11", "http2"} or outcome not in {"started", "complete", "failed"}:
            return
        if operation not in {
            "connect_tcp", "connect_unix_socket", "start_tls", "retry",
            "send_connection_init", "send_request_headers", "send_request_body",
            "receive_response_headers", "receive_response_body", "receive_remote_settings",
            "response_closed", "close",
        }:
            return
        is_http = protocol in {"http11", "http2"}
        if is_http and outcome == "started":
            method = getattr(info.get("request"), "method", None)
            if method in (b"CONNECT", "CONNECT"):
                request_kind = "PROXY_CONNECT"
            elif method in (b"POST", "POST"):
                request_kind = "TARGET_POST"
        kind = request_kind if is_http else "UNKNOWN"
        events = call_meta["transport_events"]
        if len(events) < 256:
            events.append({"event": event, "elapsed_ms": int((time.perf_counter() - t0) * 1000), "request_kind": kind})
        else:
            call_meta["transport_events_truncated"] = True
        if operation not in {"response_closed", "close"} and not (
            call_meta.get("stream_done") and call_meta.get("response_body_complete")
        ):
            call_meta["transport_phase"] = kind.lower() + ":" + event if is_http else event


    async def record_response_headers(response: httpx.Response) -> None:
        t0 = t0_ref[0]
        call_meta.update(
            status=response.status_code,
            transport_phase="reading_response_body",
            response_headers_received=True,
            response_headers_ms=int((time.perf_counter() - t0) * 1000),
        )
        request_id = safe_request_id(response.headers.get("x-request-id") or response.headers.get("request-id"))
        if request_id:
            call_meta["request_id"] = request_id
        retry_after = retry_seconds(response.headers.get("retry-after"))
        if retry_after is not None:
            call_meta["retry_after"] = retry_after
        media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type:
            call_meta["content_type"] = media_type if media_type in {
                "application/json", "application/problem+json", "text/plain", "text/html",
                "text/event-stream", "application/octet-stream",
            } else "other"


    return record_transport_event, record_response_headers

async def execute_transport_call(
    *,
    cfg: Mapping[str, Any],
    headers: Mapping[str, str],
    payload: dict[str, Any],
    tools: Sequence[Mapping[str, Any]] | None,
    stream: bool,
    timeout: float,
    total_timeout: float | None,
    first_content_timeout: float | None,
    on_content: Any,
    on_reasoning: Any,
    call_meta: dict[str, Any],
    t0: float,
    record_transport_event: Any,
    record_response_headers: Any,
    outcome_sink: dict[str, Any] | None = None,
    max_retries: int | None = None,
) -> dict[str, Any]:
    raw_retries = max_retries if max_retries is not None else cfg.get("max_retries")
    if isinstance(raw_retries, int) and not isinstance(raw_retries, bool):
        eff_max_retries = max(0, min(3, raw_retries))
    else:
        # Streaming callers manage model/provider failover externally; non-streaming retries transient 429/5xx.
        eff_max_retries = 0 if stream else 2
    retries = 0
    outer_budget = float(total_timeout if (stream and total_timeout is not None) else timeout)
    while True:
        remaining = max(0.5, outer_budget - (time.perf_counter() - t0))
        attempt_timeout = min(timeout, remaining) if retries > 0 else timeout
        attempt_total_timeout = (
            min(total_timeout, remaining) if (retries > 0 and total_timeout is not None) else total_timeout
        )
        outcome = await _execute_transport_attempt(
            cfg=cfg,
            headers=headers,
            payload=payload,
            tools=tools,
            stream=stream,
            timeout=attempt_timeout,
            total_timeout=attempt_total_timeout,
            first_content_timeout=first_content_timeout,
            on_content=on_content,
            on_reasoning=on_reasoning,
            call_meta=call_meta,
            t0=t0,
            record_transport_event=record_transport_event,
            record_response_headers=record_response_headers,
            outcome_sink=outcome_sink,
        )
        if outcome["ok"] or retries >= eff_max_retries or str(cfg.get("transport") or "") == "edge_daemon":
            if retries > 0:
                call_meta["retries"] = retries
            outcome["retries"] = retries
            return outcome
        err = outcome.get("error_info") or {}
        status = err.get("status")
        if err.get("kind") != "http" or status not in _RETRYABLE_HTTP_STATUSES:
            if retries > 0:
                call_meta["retries"] = retries
            outcome["retries"] = retries
            return outcome
        if "first_content_ms" in call_meta or "first_tool_call_ms" in call_meta or call_meta.get("output_chars"):
            if retries > 0:
                call_meta["retries"] = retries
            outcome["retries"] = retries
            return outcome
        elapsed = time.perf_counter() - t0
        delay = _compute_retry_delay(
            retries,
            retry_after=err.get("retry_after"),
            remaining_timeout=outer_budget - elapsed,
        )
        if delay is None:
            if retries > 0:
                call_meta["retries"] = retries
            outcome["retries"] = retries
            return outcome
        await asyncio.sleep(delay)
        if outer_budget - (time.perf_counter() - t0) <= 0.5:
            if retries > 0:
                call_meta["retries"] = retries
            outcome["retries"] = retries
            return outcome
        retries += 1
        reasons = call_meta.setdefault("retry_reasons", [])
        if isinstance(reasons, list):
            reasons.append(f"http_{status}")
        for stale_key in (
            "status",
            "retry_after",
            "request_id",
            "response_headers_ms",
            "response_body_ms",
            "content_type",
        ):
            call_meta.pop(stale_key, None)
        call_meta["response_headers_received"] = False
        call_meta["response_body_complete"] = False


async def _execute_transport_attempt(
    *,
    cfg: Mapping[str, Any],
    headers: Mapping[str, str],
    payload: dict[str, Any],
    tools: Sequence[Mapping[str, Any]] | None,
    stream: bool,
    timeout: float,
    total_timeout: float | None,
    first_content_timeout: float | None,
    on_content: Any,
    on_reasoning: Any,
    call_meta: dict[str, Any],
    t0: float,
    record_transport_event: Any,
    record_response_headers: Any,
    outcome_sink: dict[str, Any] | None = None,
) -> dict[str, Any]:
    model_client = _pkg().model_client
    billing_usage: dict[str, Any] | None = None
    validated_usage: dict[str, int] | None = None
    cache_info: dict[str, Any] = {
        'cached_tokens': 0,
        'cache_creation_tokens': 0,
        'cache_hit_rate': None,
        'cache_reported': False,
    }
    error_info: dict[str, Any] | None = None
    ok = False
    content_out: str | None = None
    tool_calls_out: tuple[ToolCallItem, ...] = ()
    raw_error_body: bytes | None = None
    upstream_error_info: dict[str, str] | None = None
    outbound_reason_code: str | None = None
    try:
        if str(cfg.get("transport") or "") == "edge_daemon":
            from app.platform.runtime.edge_llm_bridge import dispatch_edge_llm_complete

            ws_id_val = cfg.get("workspace_id") or call_meta.get("workspace_id")
            edge_res = await dispatch_edge_llm_complete(
                workspace_id=int(ws_id_val) if ws_id_val is not None else 0,
                device_id=cfg.get("device_id"),
                provider=str(cfg.get("provider") or "openai_compatible"),
                model=str(cfg.get("model") or ""),
                payload=payload,
                stream=stream,
                timeout=timeout if total_timeout is None else total_timeout,
                on_content=on_content,
                on_reasoning=on_reasoning,
            )
            if edge_res.get("ok"):
                ok = True
                content_out = edge_res.get("content") or ""
                if edge_res.get("first_reasoning_ms") is not None:
                    call_meta["first_reasoning_ms"] = int(edge_res["first_reasoning_ms"])
                if edge_res.get("first_content_ms") is not None:
                    call_meta["first_content_ms"] = int(edge_res["first_content_ms"])
                    call_meta["response_headers_ms"] = int(edge_res["first_content_ms"])
                elif edge_res.get("elapsed_ms") is not None:
                    call_meta["response_headers_ms"] = int(edge_res["elapsed_ms"])
                raw_tcs = edge_res.get("tool_calls") or []
                if isinstance(raw_tcs, list) and raw_tcs:
                    tool_calls_out = tuple(
                        ToolCallItem(
                            id=str(tc.get("id") or f"call_{idx}"),
                            name=str((tc.get("function") or {}).get("name") or tc.get("name") or ""),
                            arguments=str((tc.get("function") or {}).get("arguments") or tc.get("arguments") or "{}"),
                        )
                        for idx, tc in enumerate(raw_tcs)
                        if isinstance(tc, Mapping)
                    )
                edge_finish = edge_res.get("finish_reason") or ("tool_calls" if tool_calls_out else "stop")
                call_meta["finish_reason"] = str(edge_finish)[:32]
                edge_rc = edge_res.get("reasoning_content")
                if isinstance(edge_rc, str) and edge_rc and tool_calls_out:
                    call_meta["_transient_reasoning_content"] = edge_rc
                raw_usage = edge_res.get("usage")
                if isinstance(raw_usage, Mapping):
                    b_usage, s_usage, parsed_cache = extract_usage_metrics(raw_usage)
                    billing_usage = b_usage
                    validated_usage = s_usage
                    cache_info = parsed_cache
            else:
                error_info = {
                    "kind": "edge_daemon_error",
                    "code": str(edge_res.get("error_code") or "DEVICE_OFFLINE"),
                    "message": str(edge_res.get("message") or "本机守护进程模型调用失败"),
                }
            return {
                "ok": ok,
                "content_out": content_out,
                "tool_calls_out": tool_calls_out,
                "validated_usage": validated_usage,
                "billing_usage": billing_usage,
                "cache_info": cache_info,
                "error_info": error_info,
                "upstream_error_info": upstream_error_info,
                "outbound_reason_code": outbound_reason_code,
            }
        if stream:
            raw_idle = cfg.get("stream_idle_timeout")
            stream_idle = float(raw_idle) if isinstance(raw_idle, (int, float)) and raw_idle > 0 else None
            reader = ChatCompletionStream(
                call_meta,
                t0,
                first_content_timeout=first_content_timeout,
                allow_tools=bool(tools),
                allow_length_finish=bool(cfg.get("allow_length_finish", False)),
                stream_idle_timeout=stream_idle,
                on_activity=cfg.get("_on_stream_activity"),
                on_tool_call_delta=cfg.get("_on_tool_call_delta"),
            )
            try:
                async with asyncio.timeout(timeout if total_timeout is None else total_timeout):
                    async with model_client(cfg["base_url"], timeout=timeout, event_hooks={"response": [record_response_headers]}) as client:
                        async with client.stream(
                            "POST",
                            f"{cfg['base_url'].rstrip('/')}/chat/completions",
                            headers=headers,
                            json=payload,
                            extensions={"trace": record_transport_event},
                        ) as resp:
                            if resp.status_code >= 400:
                                try:
                                    chunks = bytearray()
                                    async for chunk in resp.aiter_bytes():
                                        chunks.extend(chunk)
                                        if len(chunks) >= 8192:
                                            break
                                    raw_error_body = bytes(chunks[:8192])
                                except Exception:
                                    raw_error_body = None
                            resp.raise_for_status()
                            stream_result = (
                                await reader.read(resp, on_content, on_reasoning)
                                if (on_content or on_reasoning)
                                else await reader.read(resp)
                            )
                content_out = stream_result.get("content")
                raw_stream_tools = stream_result.get("tool_calls")
                if raw_stream_tools is not None:
                    if not isinstance(raw_stream_tools, list):
                        raise ValueError("invalid stream tool_calls")
                    if raw_stream_tools:
                        if not tools:
                            raise ValueError("unsolicited tool_calls in non-tool request")
                        tool_calls_out = _parse_response_tool_calls(raw_stream_tools)
                if call_meta.get("finish_reason") == "tool_calls" and not tool_calls_out:
                    raise ValueError("finish_reason=tool_calls without tool_calls")
                stream_rc = stream_result.get("reasoning_content")
                if isinstance(stream_rc, str) and stream_rc and (tool_calls_out or call_meta.get("finish_reason") == "tool_calls"):
                    call_meta["_transient_reasoning_content"] = stream_rc
                ok = True
            finally:
                validated_usage = reader.usage
                billing_usage = reader.billing_usage
                cache_info = dict(getattr(reader, "cache_info", cache_info))
                if getattr(reader, "reported_model", None):
                    call_meta["reported_model"] = reader.reported_model
        else:
            async with model_client(cfg["base_url"], timeout=timeout, event_hooks={"response": [record_response_headers]}) as client:
                resp = await client.post(
                    f"{cfg['base_url'].rstrip('/')}/chat/completions",
                    headers=headers,
                    json=payload,
                    extensions={"trace": record_transport_event},
                )

                call_meta.update(
                    response_body_complete=True,
                    transport_phase="response_body_received",
                    response_body_ms=int((time.perf_counter() - t0) * 1000),
                )
                resp.raise_for_status()
                data = resp.json()
                model_identity = safe_request_id(data.get("model"))
                if model_identity:
                    call_meta["reported_model"] = model_identity
                reported_usage = data.get("usage")
                b_usage, s_usage, parsed_cache = extract_usage_metrics(
                    reported_usage if isinstance(reported_usage, Mapping) else None
                )
                billing_usage = b_usage
                validated_usage = s_usage
                cache_info = parsed_cache
                if not call_meta.get("request_id"):
                    response_id = safe_request_id(data.get("id"))
                    if response_id:
                        call_meta["request_id"] = response_id
                choice = data["choices"][0]
                finish = choice.get("finish_reason")
                if finish in ("stop", "length", "content_filter", "tool_calls", "function_call"):
                    call_meta["finish_reason"] = finish
                message_obj = choice["message"]
                raw_msg_tools = message_obj.get("tool_calls")
                if raw_msg_tools is not None:
                    if not isinstance(raw_msg_tools, list):
                        raise ValueError("invalid response tool_calls")
                    if raw_msg_tools:
                        if not tools:
                            raise ValueError("unsolicited tool_calls in non-tool request")
                        tool_calls_out = _parse_response_tool_calls(raw_msg_tools)
                if finish == "tool_calls" and not tool_calls_out:
                    raise ValueError("finish_reason=tool_calls without tool_calls")
                msg_rc = message_obj.get("reasoning_content") or message_obj.get("reasoning")
                if isinstance(msg_rc, str) and msg_rc:
                    call_meta["reasoning_chars"] = len(msg_rc)
                    if tool_calls_out or finish == "tool_calls":
                        call_meta["_transient_reasoning_content"] = msg_rc
                content = message_obj.get("content")
                if isinstance(content, str):
                    call_meta.update(
                        output_chars=len(content),
                        output_bytes=len(content.encode()),
                        output_sha256=hashlib.sha256(content.encode()).hexdigest(),
                    )
                if tool_calls_out:
                    content_out = content if isinstance(content, str) else None
                    ok = True
                elif not isinstance(content, str) or not content.strip():
                    has_reasoning = isinstance(msg_rc, str) and bool(msg_rc.strip())
                    call_meta["stream_error"] = (
                        "output_truncated" if (finish == "length" or has_reasoning) else "empty_content"
                    )
                    error_info = {"kind": "invalid_response"}
                else:
                    content_out = content
                    ok = True
    except OutboundPolicyError as exc:
        outbound_reason_code = getattr(exc, "reason_code", "MODEL_OUTBOUND_POLICY")
        error_info = {"kind": "outbound_policy", "code": "MODEL_OUTBOUND_POLICY"}
        exc.request_meta = dict(call_meta)
        raise
    except (httpx.TimeoutException, TimeoutError):
        error_info = {"kind": "timeout"}
    except httpx.HTTPStatusError as exc:
        error_info = {"kind": "http", "status": exc.response.status_code}
        error_info.update({key: call_meta[key] for key in ("request_id", "retry_after") if key in call_meta})
        body_bytes = raw_error_body
        if body_bytes is None:
            try:
                body_bytes = exc.response.content[:8192]
            except Exception:
                body_bytes = None
        parsed_upstream = parse_upstream_error_body(body_bytes)
        if parsed_upstream:
            upstream_error_info = parsed_upstream
        err_body = ""
        if exc.response.status_code in (400, 413, 422):
            try:
                err_body = (body_bytes or b"")[:4096].decode("utf-8", errors="replace").lower()
            except Exception:
                err_body = ""
            if exc.response.status_code == 413 or any(tok in err_body for tok in CONTEXT_LENGTH_MARKERS):
                error_info["context_too_long"] = True
        if exc.response.status_code in (400, 422) and (
            isinstance(payload.get("response_format"), Mapping) or payload.get("tools") or payload.get("max_tokens")
        ):
            non_feature_400 = bool(error_info.get("context_too_long")) or any(
                tok in err_body
                for tok in (
                    "content_filter",
                    "content management policy",
                    "insufficient_quota",
                    "model_not_found",
                    "invalid_api_key",
                )
            )
            if (
                exc.response.status_code == 400
                and isinstance(payload.get("response_format"), Mapping)
                and payload["response_format"].get("type") == "json_schema"
            ):
                schema_markers = (
                    "response_format",
                    "json_schema",
                    "invalid_json_schema",
                    "structured outputs",
                    "strict",
                )
                if not non_feature_400 and any(tok in err_body for tok in schema_markers):
                    error_info["schema_rejected"] = True
            if payload.get("tools"):
                tool_markers = (
                    "tools",
                    "tool_choice",
                    "tool_use",
                    "function calling",
                    "function_call",
                    "not support tool",
                    "does not support tools",
                )
                if not non_feature_400 and any(tok in err_body for tok in tool_markers):
                    error_info["tools_rejected"] = True
            if payload.get("max_tokens") and not non_feature_400:
                if (
                    any(t in err_body for t in ("max_tokens", "max_output_tokens", "max_completion_tokens"))
                    and any(t in err_body for t in ("range", "exceed", "must be", "less than", "at most", "maximum", "invalid", "too large", "limit", "<=", "超出", "超过", "范围", "上限", "最大"))
                    and not any(t in err_body for t in ("not supported", "unsupported", "unknown parameter", "cannot both", "must be an integer"))
                ):
                    error_info["max_tokens_rejected"] = True
    except httpx.RequestError:
        error_info = {"kind": "network"}
    except StreamFailure as exc:
        error_info = {"kind": exc.kind}
    except asyncio.CancelledError:
        error_info = {"kind": "cancelled"}
        raise
    except Exception:
        record_failure(FailureCode.ADAPTER_FAILED)
        error_info = {"kind": "invalid_response"}
    finally:
        if outcome_sink is not None:
            outcome_sink.update(
                validated_usage=validated_usage,
                billing_usage=billing_usage,
                cache_info=cache_info,
            )
    return {
        'ok': ok,
        'content_out': content_out,
        'tool_calls_out': tool_calls_out,
        'validated_usage': validated_usage,
        'billing_usage': billing_usage,
        'cache_info': cache_info,
        'error_info': error_info,
        'upstream_error_info': upstream_error_info,
        'outbound_reason_code': outbound_reason_code,
    }
