"""Deterministic Replay Transport for LLM adapter (R1)."""
from __future__ import annotations

import hashlib
import inspect
import json
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar, Token
from typing import Any, Literal

from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem

ReplayMode = Literal["frozen_recorded", "frozen_tools"]
ToolReplayPolicy = Literal["frozen_only", "frozen_or_readonly"]
ReplayLLMResponder = Callable[
    [list[dict[str, Any]], Sequence[Mapping[str, Any]] | None, Any, int],
    LLMCallResult | Mapping[str, Any] | Awaitable[LLMCallResult | Mapping[str, Any]],
]

_ACTIVE_REPLAY_TRANSPORT: ContextVar["ReplayTransport | None"] = ContextVar(
    "cp_active_replay_transport",
    default=None,
)


def current_replay_transport() -> "ReplayTransport | None":
    return _ACTIVE_REPLAY_TRANSPORT.get()


class _ReplayTransportScope:
    def __init__(self, transport: "ReplayTransport") -> None:
        self._transport = transport
        self._token: Token["ReplayTransport | None"] | None = None

    def __enter__(self) -> "ReplayTransport":
        self._token = _ACTIVE_REPLAY_TRANSPORT.set(self._transport)
        return self._transport

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._token is not None:
            _ACTIVE_REPLAY_TRANSPORT.reset(self._token)
            self._token = None

    async def __aenter__(self) -> "ReplayTransport":
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)


def use_replay_transport(transport: "ReplayTransport") -> _ReplayTransportScope:
    """Install a request-scoped `ReplayTransport` via ContextVar (sync or async `with`)."""
    return _ReplayTransportScope(transport)


def canonical_json(value: Any) -> str:
    """Serialize dicts/JSON strings deterministically with sorted keys and stripped whitespace."""
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return ""
        try:
            parsed = json.loads(stripped)
            return json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except Exception:
            return stripped
    payload = dict(value) if isinstance(value, Mapping) else value
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _canonicalize_message_for_hash(msg: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"role": str(msg.get("role") or ""), "content": msg.get("content")}
    if msg.get("role") == "assistant" and msg.get("tool_calls"):
        norm_tcs: list[dict[str, Any]] = []
        for tc in msg.get("tool_calls") or []:
            if isinstance(tc, ToolCallItem):
                norm_tcs.append(tc.to_wire())
            elif isinstance(tc, Mapping):
                fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
                tc_id = str(tc.get("id") or "").strip()
                tc_name = str(tc.get("name") or fn.get("name") or "").strip()
                tc_args = tc.get("arguments") if "arguments" in tc else fn.get("arguments", "")
                norm_tcs.append(
                    {"id": tc_id, "type": "function", "function": {"name": tc_name, "arguments": str(tc_args)}}
                )
        if norm_tcs:
            out["tool_calls"] = norm_tcs
    if msg.get("role") == "tool" and msg.get("tool_call_id") is not None:
        out["tool_call_id"] = str(msg.get("tool_call_id")).strip()
    if msg.get("name") is not None:
        out["name"] = str(msg.get("name")).strip()
    return out


def canonical_messages_digest(messages: Sequence[Mapping[str, Any]]) -> str:
    canonical = [_canonicalize_message_for_hash(m) for m in messages]
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _extract_step_dict(step: Any) -> dict[str, Any]:
    getter = step.get if isinstance(step, Mapping) else lambda k, d=None: getattr(step, k, d)
    step_idx = int(getter("step_index", 0) or 0)
    raw_tools = getter("tools")
    raw_usage = getter("usage")
    return {
        "id": getter("id"),
        "step_index": step_idx,
        "round_no": int(getter("round_no") or (step_idx + 1)),
        "messages": list(getter("messages") or []),
        "tools": list(raw_tools) if raw_tools is not None else None,
        "tool_choice": getter("tool_choice"),
        "model": getter("model"),
        "prompt_version": getter("prompt_version"),
        "prompt_sha256": getter("prompt_sha256"),
        "assistant_content": getter("assistant_content"),
        "tool_calls": list(getter("tool_calls") or []),
        "tool_observations": list(getter("tool_observations") or []),
        "finish_reason": getter("finish_reason"),
        "usage": dict(raw_usage) if isinstance(raw_usage, Mapping) else None,
        "replayed_from_step_id": getter("replayed_from_step_id"),
    }


def _to_tool_call_items(raw_calls: Sequence[Any] | None) -> tuple[ToolCallItem, ...]:
    items: list[ToolCallItem] = []
    for raw in raw_calls or ():
        if isinstance(raw, ToolCallItem):
            items.append(raw)
        elif isinstance(raw, Mapping):
            fn = raw.get("function") if isinstance(raw.get("function"), Mapping) else {}
            tc_id = str(raw.get("id") or "").strip()
            tc_name = str(raw.get("name") or fn.get("name") or "").strip()
            raw_args = raw.get("arguments") if "arguments" in raw else fn.get("arguments", "")
            tc_args = raw_args if isinstance(raw_args, str) else canonical_json(raw_args)
            if tc_id and tc_name:
                items.append(ToolCallItem(id=tc_id, name=tc_name, arguments=tc_args, type="function"))
    return tuple(items)


class ReplayTransport:
    """In-memory deterministic LLM transport backed by recorded `AgentTrajectoryStep` rows or responder."""

    def __init__(
        self,
        steps: Sequence[Any] = (),
        *,
        mode: ReplayMode = "frozen_recorded",
        responder: ReplayLLMResponder | None = None,
        strict_messages: bool = True,
    ) -> None:
        self.mode: ReplayMode = mode
        self.responder = responder
        self.strict_messages = strict_messages
        self._ordered_steps: list[dict[str, Any]] = sorted(
            (_extract_step_dict(s) for s in steps),
            key=lambda s: s["step_index"],
        )
        self._by_msg_digest: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for st in self._ordered_steps:
            if st["messages"]:
                self._by_msg_digest[canonical_messages_digest(st["messages"])].append(st)
        self._hit_counts: dict[str, int] = defaultdict(int)
        self._cursor: int = 0

    @property
    def is_frozen_recorded(self) -> bool:
        return self.mode == "frozen_recorded"

    @property
    def should_short_circuit(self) -> bool:
        return self.mode == "frozen_recorded" or self.responder is not None

    async def complete_from_replay(
        self,
        wire_messages: list[dict[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: Any = None,
        call_meta: dict[str, Any],
        prompt_bundle_version: str,
        prompt_sha256: str | None,
        tool_schema_sha256: str | None,
        stream: bool = False,
        on_content: Any = None,
    ) -> LLMCallResult:
        """Resolve a recorded or responder-generated `LLMCallResult` with zero live HTTP/billing."""
        call_meta.update(
            cost_cny=0.0,
            cost_basis="replay_frozen",
            replay_mode=self.mode,
            prompt_bundle_version=prompt_bundle_version,
            prompt_sha256=prompt_sha256,
        )
        if tool_schema_sha256 is not None:
            call_meta["tool_schema_sha256"] = tool_schema_sha256

        if self.responder is not None:
            return await self._run_responder(
                wire_messages, tools=tools, tool_choice=tool_choice, call_meta=call_meta, stream=stream, on_content=on_content
            )

        digest = canonical_messages_digest(wire_messages)
        matched_step: dict[str, Any] | None = None
        candidates = self._by_msg_digest.get(digest)
        if candidates:
            hit_idx = min(self._hit_counts[digest], len(candidates) - 1)
            self._hit_counts[digest] += 1
            matched_step = candidates[hit_idx]
        elif not self.strict_messages and self._cursor < len(self._ordered_steps):
            matched_step = self._ordered_steps[self._cursor]
            self._cursor += 1

        if matched_step is None:
            call_meta["replay_hit"] = False
            return LLMCallResult(ok=False, error={"kind": "replay_miss", "code": "REPLAY_STEP_MISS"}, meta=call_meta)

        tcs = _to_tool_call_items(matched_step.get("tool_calls"))
        content = matched_step.get("assistant_content")
        finish_reason = matched_step.get("finish_reason") or ("tool_calls" if tcs else "stop")
        usage = (
            dict(matched_step["usage"])
            if isinstance(matched_step.get("usage"), Mapping)
            else {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        )
        call_meta.update(
            replay_hit=True,
            replayed_from_step_id=matched_step.get("id"),
            replayed_step_index=matched_step.get("step_index"),
            finish_reason=finish_reason,
            usage=usage,
        )
        if matched_step.get("model"):
            call_meta["reported_model"] = matched_step["model"]
        if matched_step.get("prompt_version"):
            call_meta["prompt_bundle_version"] = matched_step["prompt_version"]
        if matched_step.get("prompt_sha256"):
            call_meta["prompt_sha256"] = matched_step["prompt_sha256"]

        if stream and on_content is not None and content:
            cb_res = on_content(content)
            if inspect.isawaitable(cb_res):
                await cb_res
        return LLMCallResult(ok=True, content=content, tool_calls=tcs, finish_reason=finish_reason, usage=usage, meta=call_meta)

    async def _run_responder(
        self,
        wire_messages: list[dict[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None,
        tool_choice: Any,
        call_meta: dict[str, Any],
        stream: bool,
        on_content: Any,
    ) -> LLMCallResult:
        raw_res = self.responder(wire_messages, tools, tool_choice, self._cursor)  # type: ignore[misc]
        if inspect.isawaitable(raw_res):
            raw_res = await raw_res
        self._cursor += 1
        if isinstance(raw_res, LLMCallResult):
            call_meta.update({**call_meta, **(raw_res.meta or {}), "replay_hit": True, "cost_cny": 0.0, "cost_basis": "replay_frozen"})
            result = LLMCallResult(
                ok=raw_res.ok, content=raw_res.content, tool_calls=raw_res.tool_calls,
                finish_reason=raw_res.finish_reason, usage=raw_res.usage, error=raw_res.error,
                meta=call_meta, upstream_error=raw_res.upstream_error,
            )
        elif isinstance(raw_res, Mapping):
            tcs = _to_tool_call_items(raw_res.get("tool_calls"))
            finish_reason = raw_res.get("finish_reason") or ("tool_calls" if tcs else "stop")
            usage = dict(raw_res["usage"]) if isinstance(raw_res.get("usage"), Mapping) else {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            call_meta.update(replay_hit=True, finish_reason=finish_reason, usage=usage)
            if raw_res.get("model"):
                call_meta["reported_model"] = str(raw_res["model"])
            result = LLMCallResult(
                ok=bool(raw_res.get("ok", True)), content=raw_res.get("content"), tool_calls=tcs,
                finish_reason=finish_reason, usage=usage, error=raw_res.get("error"), meta=call_meta,
            )
        else:
            call_meta["replay_hit"] = False
            return LLMCallResult(ok=False, error={"kind": "replay_miss", "code": "INVALID_RESPONDER_OUTPUT"}, meta=call_meta)

        if result.ok and stream and on_content is not None and result.content:
            cb_res = on_content(result.content)
            if inspect.isawaitable(cb_res):
                await cb_res
        return result
