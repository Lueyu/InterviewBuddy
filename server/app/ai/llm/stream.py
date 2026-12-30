"""Bounded Chat Completions SSE reader with opt-in streaming tool_calls assembly (B7).

No partial result or reasoning retention on failure. Unsolicited tool_calls in non-tool
requests fail closed (`unsupported_delta` / `unsupported_finish`).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.ai.llm.dsml import DsmlStreamFilter, _MULTI_BLANK_LINE_RE, strip_dsml_markup
from app.platform.security.redaction import safe_request_id

__all__ = [
    "ChatCompletionStream",
    "DEFAULT_LIMITS",
    "DsmlStreamFilter",
    "StreamFailure",
    "StreamLimits",
    "strip_dsml_markup",
]


@dataclass(frozen=True)
class StreamLimits:
    events: int = 100_000
    wire_bytes: int = 16 * 1024 * 1024
    content_bytes: int = 1024 * 1024
    event_bytes: int = 256 * 1024
    max_tool_calls: int = 64
    max_tool_identifier_chars: int = 256


DEFAULT_LIMITS = StreamLimits()


class StreamFailure(ValueError):
    """Only fixed local codes, never provider data, are exposed to diagnostics."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.kind = (
            "network"
            if code in {"missing_done", "incomplete_event"}
            else "timeout"
            if code in {"first_content_timeout", "stream_idle_timeout"}
            else "invalid_response"
        )


class ChatCompletionStream:
    def __init__(
        self,
        meta: dict[str, Any],
        started_at: float,
        first_content_timeout: float | None = None,
        *,
        allow_tools: bool = False,
        allow_length_finish: bool = False,
        stream_idle_timeout: float | None = None,
        on_activity: Any = None,
        on_tool_call_delta: Any = None,
    ) -> None:
        self.meta, self.started_at = meta, started_at
        # Activity-based idle guard: any content, reasoning, or tool_call delta resets the clock.
        self.first_content_timeout = first_content_timeout
        self.stream_idle_timeout = stream_idle_timeout
        self.allow_tools = bool(allow_tools)
        self.allow_length_finish = bool(allow_length_finish)
        self._on_activity = on_activity if callable(on_activity) else None
        self._on_tool_call_delta = on_tool_call_delta if callable(on_tool_call_delta) else None
        self.limits = DEFAULT_LIMITS
        self.usage: dict[str, int] | None = None
        self.billing_usage: dict[str, Any] | None = None
        self.cache_info: dict[str, Any] = {
            "cached_tokens": 0,
            "cache_creation_tokens": 0,
            "cache_hit_rate": None,
            "cache_reported": False,
        }
        self.reported_model: str | None = None
        self.parts: list[str] = []
        self.content_bytes = 0
        self.raw_content_bytes = 0
        self.reasoning_parts: list[str] = []
        self.reasoning_bytes = 0
        self.reasoning_chars = 0
        self._last_activity_ms: int = 0
        self._dsml_filter = DsmlStreamFilter()
        self._tool_builders: dict[int, dict[str, Any]] = {}
        self.tool_bytes = 0
        self.finish: str | None = None
        self.done = False
        self.meta.update(
            transport_mode="sse-v1",
            stream_done=False,
            sse_event_count=0,
            sse_data_event_count=0,
            sse_events_before_content=0,
            stream_wire_bytes=0,
            stream_decoded_bytes=0,
        )

    def elapsed(self) -> int:
        return int((time.perf_counter() - self.started_at) * 1000)

    def fail(self, code: str) -> None:
        self.meta["stream_error"] = code
        self.parts.clear()
        self.reasoning_parts.clear()
        self._tool_builders.clear()
        self._dsml_filter.reset()
        raise StreamFailure(code)

    def _accumulate_tool_calls(self, raw_tool_calls: Any) -> None:
        if not self.allow_tools:
            self.fail("unsupported_delta")
        if not isinstance(raw_tool_calls, list) or not raw_tool_calls:
            self.fail("invalid_delta")
        last_idx = 0
        last_name = ""
        for item in raw_tool_calls:
            if not isinstance(item, dict):
                self.fail("invalid_delta")
            idx = item.get("index")
            if type(idx) is not int or not 0 <= idx < self.limits.max_tool_calls:
                self.fail("invalid_delta")
            tc_type = item.get("type")
            if tc_type is not None and tc_type != "function":
                self.fail("unsupported_delta")
            entry = self._tool_builders.get(idx)
            if entry is None:
                if len(self._tool_builders) >= self.limits.max_tool_calls:
                    self.fail("invalid_delta")
                entry = {"id": "", "name": "", "args_parts": []}
                self._tool_builders[idx] = entry
            tc_id = item.get("id")
            if tc_id is not None:
                if not isinstance(tc_id, str):
                    self.fail("invalid_delta")
                if tc_id:
                    if not entry["id"]:
                        entry["id"] = tc_id
                    elif tc_id != entry["id"]:
                        # Support gateways that stream id fragments while bounding size.
                        entry["id"] += tc_id
                    if len(entry["id"]) > self.limits.max_tool_identifier_chars:
                        self.fail("content_limit")
            fn = item.get("function")
            if fn is not None:
                if not isinstance(fn, dict):
                    self.fail("invalid_delta")
                fn_name = fn.get("name")
                if fn_name is not None:
                    if not isinstance(fn_name, str):
                        self.fail("invalid_delta")
                    if fn_name:
                        entry["name"] += fn_name
                        if len(entry["name"]) > self.limits.max_tool_identifier_chars:
                            self.fail("content_limit")
                fn_args = fn.get("arguments")
                if fn_args is not None:
                    if not isinstance(fn_args, str):
                        self.fail("invalid_content")
                    if fn_args:
                        try:
                            encoded_size = len(fn_args.encode("utf-8"))
                        except UnicodeEncodeError:
                            self.fail("invalid_content")
                        if self.tool_bytes + encoded_size > self.limits.content_bytes:
                            self.fail("content_limit")
                        self.tool_bytes += encoded_size
                        entry["args_parts"].append(fn_args)
            last_idx, last_name = idx, entry["name"]
            now_ms = self.elapsed()
            self._last_activity_ms = now_ms
            self.meta.setdefault("first_tool_call_ms", now_ms)
            if self._on_activity is not None:
                self._on_activity()
        if self._on_tool_call_delta is not None:
            self._on_tool_call_delta(last_idx, last_name, self.tool_bytes)

    def _finalize_tool_calls(self) -> list[dict[str, Any]]:
        if not self._tool_builders:
            return []
        indices = sorted(self._tool_builders)
        if indices != list(range(len(indices))):
            self.fail("invalid_delta")
        assembled: list[dict[str, Any]] = []
        for idx in indices:
            entry = self._tool_builders[idx]
            tc_id = entry["id"].strip()
            fn_name = entry["name"].strip()
            if not tc_id or not fn_name:
                self.fail("invalid_delta")
            assembled.append(
                {
                    "id": tc_id,
                    "type": "function",
                    "function": {"name": fn_name, "arguments": "".join(entry["args_parts"])},
                }
            )
        return assembled

    def dispatch(self, lines: list[bytes], event_type: bytes | None) -> None:
        self.meta["sse_event_count"] += 1
        if self.meta["sse_event_count"] > self.limits.events:
            self.fail("event_count_limit")
        if event_type not in (None, b"", b"message"):
            self.fail("provider_error" if event_type == b"error" else "unsupported_event")
        if not lines:
            return  # SSE comments/heartbeats are bounded too, and do not reset the total deadline.
        previous_event_ms = self.meta.get("last_sse_ms")
        event_ms = self.elapsed()
        self.meta.setdefault("first_sse_ms", event_ms)
        self.meta["last_sse_ms"] = event_ms
        self.meta["sse_data_event_count"] += 1
        if "first_content_ms" not in self.meta:
            self.meta["sse_events_before_content"] = self.meta["sse_data_event_count"]
            self.meta["last_sse_before_content_ms"] = event_ms
        try:
            data = b"\n".join(lines).decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            self.fail("invalid_utf8")
        if not data:
            return
        if data == "[DONE]":
            tail = self._dsml_filter.flush()
            if self._dsml_filter.stripped:
                self.meta["dsml_stripped"] = True
            if tail:
                self.content_bytes += len(tail.encode("utf-8"))
                self.parts.append(tail)
                if "first_content_ms" not in self.meta:
                    self.meta["sse_events_before_content"] = self.meta["sse_data_event_count"] - 1
                    if previous_event_ms is None:
                        self.meta.pop("last_sse_before_content_ms", None)
                    else:
                        self.meta["last_sse_before_content_ms"] = previous_event_ms
                self.meta.setdefault("first_content_ms", self.elapsed())
                if "first_nonwhitespace_content_ms" not in self.meta and tail.strip():
                    self.meta["first_nonwhitespace_content_ms"] = event_ms
            has_tools = bool(self._tool_builders)
            allowed_finishes = list(("stop", "tool_calls") if self.allow_tools else ("stop",))
            if self.allow_length_finish and not has_tools:
                allowed_finishes.append("length")
            if self.finish not in allowed_finishes:
                self.fail("missing_finish")
            if self.finish == "tool_calls" and not has_tools:
                self.fail("invalid_delta")
            dsml_stripped = bool(self.meta.get("dsml_stripped"))
            if not has_tools and not dsml_stripped and (not self.parts or not any(part.strip() for part in self.parts)):
                self.fail("empty_content")
            self.done = True
            self.meta.update(stream_done=True, stream_done_ms=self.elapsed())
            return
        try:
            value = json.loads(data)
        except (ValueError, RecursionError):
            self.fail("invalid_json")
        # The event is transient. Never copy it, its delta, or reasoning fields to state/logs.
        if not isinstance(value, dict):
            self.fail("invalid_json")
        if value.get("error") is not None:
            self.fail("provider_error")
        if isinstance(value.get("model"), str):
            self.reported_model = value["model"][:200]
        usage = value.get("usage")
        if isinstance(usage, dict):
            from app.ai.llm.dialect import extract_usage_metrics

            b_usage, s_usage, cache_info = extract_usage_metrics(usage)
            if b_usage is not None:
                self.billing_usage = b_usage
            if s_usage is not None:
                self.usage = s_usage
            if (
                cache_info.get("cache_reported")
                or cache_info.get("cache_hit_rate") is not None
                or cache_info.get("reasoning_tokens") is not None
            ):
                prev_rt = self.cache_info.get("reasoning_tokens")
                merged_ci = {**self.cache_info, **cache_info}
                if cache_info.get("reasoning_tokens") is None and prev_rt is not None:
                    merged_ci["reasoning_tokens"] = prev_rt
                self.cache_info = merged_ci
        if not self.meta.get("request_id"):
            request_id = safe_request_id(value.get("id"))
            if request_id:
                self.meta["request_id"] = request_id
        choices = value.get("choices")
        if not isinstance(choices, list) or len(choices) > 1:
            self.fail("invalid_choice")
        if not choices:
            if isinstance(usage, dict):
                return  # Optional usage-only terminal event; no stream_options requested.
            self.fail("invalid_choice")
        choice = choices[0]
        if not isinstance(choice, dict) or type(choice.get("index")) is not int or choice["index"] != 0:
            self.fail("invalid_choice")
        if self.finish is not None:
            self.fail("content_after_finish")
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            self.fail("invalid_delta")
        if any(delta.get(k) is not None for k in ("function_call", "refusal")):
            self.fail("unsupported_delta")
        if delta.get("tool_calls") is not None:
            self._accumulate_tool_calls(delta["tool_calls"])
        content = delta.get("content")
        if content is not None and not isinstance(content, str):
            self.fail("invalid_content")
        if content:
            try:
                size = len(content.encode("utf-8"))
            except UnicodeEncodeError:
                self.fail("invalid_content")
            if self.raw_content_bytes + size > self.limits.content_bytes:
                self.fail("content_limit")
            self.raw_content_bytes += size
            now_ms = self.elapsed()
            self._last_activity_ms = now_ms
            if self._on_activity is not None:
                self._on_activity()
            filtered = self._dsml_filter.feed(content)
            if self._dsml_filter.stripped:
                self.meta["dsml_stripped"] = True
            if filtered:
                self.content_bytes += len(filtered.encode("utf-8"))
                self.parts.append(filtered)
                if "first_content_ms" not in self.meta:
                    self.meta["sse_events_before_content"] = self.meta["sse_data_event_count"] - 1
                    if previous_event_ms is None:
                        self.meta.pop("last_sse_before_content_ms", None)
                    else:
                        self.meta["last_sse_before_content_ms"] = previous_event_ms
                self.meta.setdefault("first_content_ms", now_ms)
                if "first_nonwhitespace_content_ms" not in self.meta and filtered.strip():
                    self.meta["first_nonwhitespace_content_ms"] = event_ms
        raw_rc = delta.get("reasoning_content")
        raw_r = delta.get("reasoning")
        if (raw_rc is not None and not isinstance(raw_rc, str)) or (
            raw_r is not None and not isinstance(raw_r, str)
        ):
            self.fail("invalid_content")
        reasoning = raw_rc if raw_rc else (raw_r if raw_r is not None else raw_rc)
        if reasoning:
            try:
                size = len(reasoning.encode("utf-8"))
            except UnicodeEncodeError:
                self.fail("invalid_content")
            if self.reasoning_bytes + size > self.limits.content_bytes:
                self.fail("content_limit")
            self.reasoning_bytes += size
            self.reasoning_chars += len(reasoning)
            self.reasoning_parts.append(reasoning)
            self.meta["reasoning_chars"] = self.reasoning_chars
            now_ms = self.elapsed()
            self.meta.setdefault("first_reasoning_ms", now_ms)
            self._last_activity_ms = now_ms
            if self._on_activity is not None:
                self._on_activity()
        # Reasoning content is surfaced live via on_reasoning, never persisted.
        finish = choice.get("finish_reason")
        if finish is not None:
            if finish in ("stop", "length", "content_filter", "tool_calls", "function_call"):
                self.meta["finish_reason"] = finish
            if finish == "length":
                flushed = self._dsml_filter.flush()
                if flushed:
                    self.content_bytes += len(flushed.encode("utf-8"))
                    self.parts.append(flushed)
                has_prose = any(part.strip() for part in self.parts)
                if self.allow_length_finish and not self._tool_builders and has_prose:
                    self.finish = "length"
                    self.meta["stream_finish_ms"] = self.elapsed()
                    return
                self.fail("output_truncated")
            allowed_finishes = ("stop", "tool_calls") if self.allow_tools else ("stop",)
            if finish not in allowed_finishes:
                self.fail("unsupported_finish")
            if finish == "tool_calls" and not self._tool_builders:
                self.fail("invalid_delta")
            self.finish = finish
            self.meta["stream_finish_ms"] = self.elapsed()

    async def read(self, response: httpx.Response, on_content=None, on_reasoning=None) -> dict[str, Any]:
        if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/event-stream":
            self.fail("unsupported_content_type")
        line = bytearray()
        data_lines: list[bytes] = []
        event_type = None
        event_bytes = 0
        try:
            # Decode HTTP transfer/content encodings using HTTPX, but bound bytes before
            # accumulating SSE lines. aiter_lines would buffer an unbounded provider line.
            iterator = response.aiter_bytes().__aiter__()
            while True:
                try:
                    idle_limit: float | None = None
                    idle_code = "first_content_timeout"
                    if self.stream_idle_timeout is not None:
                        idle_limit = float(self.stream_idle_timeout)
                        idle_code = "stream_idle_timeout"
                    elif (
                        self.first_content_timeout is not None
                        and "first_content_ms" not in self.meta
                        and "first_tool_call_ms" not in self.meta
                    ):
                        idle_limit = float(self.first_content_timeout)
                        idle_code = "first_content_timeout"

                    if idle_limit is not None:
                        remaining = idle_limit - max(0, self.elapsed() - self._last_activity_ms) / 1000
                        if remaining <= 0:
                            self.fail(idle_code)
                        try:
                            async with asyncio.timeout(remaining):
                                chunk = await iterator.__anext__()
                        except TimeoutError:
                            self.fail(idle_code)
                    else:
                        chunk = await iterator.__anext__()
                except StopAsyncIteration:
                    break
                self.meta["stream_wire_bytes"] = response.num_bytes_downloaded
                self.meta["stream_decoded_bytes"] += len(chunk)
                if max(self.meta["stream_wire_bytes"], self.meta["stream_decoded_bytes"]) > self.limits.wire_bytes:
                    self.fail("wire_limit")
                pos = 0
                while pos < len(chunk):
                    newline = chunk.find(b"\n", pos)
                    end = len(chunk) if newline < 0 else newline
                    size = end - pos
                    if event_bytes + len(line) + size + (newline >= 0) > self.limits.event_bytes:
                        self.fail("event_limit")
                    line.extend(chunk[pos:end])
                    pos = end + 1
                    if newline < 0:
                        break
                    part = bytes(line)
                    raw_line_bytes = len(part) + 1
                    line.clear()
                    if part.endswith(b"\r"):
                        part = part[:-1]
                    if not part:
                        previous_parts = len(self.parts)
                        previous_reasoning = len(self.reasoning_parts)
                        self.dispatch(data_lines, event_type)
                        if on_content and len(self.parts) > previous_parts:
                            await on_content(self.parts[-1])
                        if on_reasoning and len(self.reasoning_parts) > previous_reasoning:
                            await on_reasoning(self.reasoning_parts[-1])
                        data_lines.clear()
                        event_type, event_bytes = None, 0
                        if self.done:
                            content = "".join(self.parts)
                            if self.meta.get("dsml_stripped"):
                                content, _ = strip_dsml_markup(content)
                                content = _MULTI_BLANK_LINE_RE.sub("\n\n", content).strip()
                                self.content_bytes = len(content.encode("utf-8"))
                            assembled_tools = self._finalize_tool_calls()
                            self.meta.update(
                                response_body_complete=True,
                                transport_phase="stream_complete",
                                response_body_ms=self.elapsed(),
                                output_chars=len(content),
                                output_bytes=self.content_bytes,
                                output_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                            )
                            if assembled_tools:
                                self.meta["tool_call_count"] = len(assembled_tools)
                                self.meta["tool_arguments_bytes"] = self.tool_bytes
                            out: dict[str, Any] = {"content": content if (content or not assembled_tools) else None}
                            if assembled_tools:
                                out["tool_calls"] = assembled_tools
                                if self.reasoning_parts:
                                    out["reasoning_content"] = "".join(self.reasoning_parts)
                            if self.usage:
                                out["usage"] = self.usage
                            return out
                        continue
                    event_bytes += raw_line_bytes
                    if part.startswith(b"data:") or part == b"data":
                        value = part[5:]
                        data_lines.append(value[1:] if value.startswith(b" ") else value)
                    elif part.startswith(b"event:"):
                        event_type = part[6:].lstrip(b" ")
                    # Other SSE fields and comments have no effect; no automatic reconnect.
            if line or data_lines or event_bytes:
                self.fail("incomplete_event")
            self.fail("missing_done")
        finally:
            self.parts.clear()
            self.reasoning_parts.clear()
            self._tool_builders.clear()
            self._dsml_filter.reset()
