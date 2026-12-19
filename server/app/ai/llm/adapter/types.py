"""原生多轮对话消息数据结构、序列化校验与上下文超长结果判定（C7）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.ai.llm.presets import _VISION_HEURISTICS, model_capabilities_for
from app.platform.errors import classify_llm_error

MessageRole = Literal["system", "user", "assistant", "tool"]
_VALID_ROLES = frozenset({"system", "user", "assistant", "tool"})


@dataclass(frozen=True)
class ToolCallItem:
    id: str
    name: str
    arguments: str
    type: Literal["function"] = "function"

    def to_wire(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass(frozen=True)
class LLMCallResult:
    ok: bool
    content: str | None = None
    tool_calls: tuple[ToolCallItem, ...] = ()
    finish_reason: str | None = None
    usage: dict[str, int] | None = None
    error: dict[str, Any] | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    upstream_error: dict[str, str] | None = None
    reasoning_content: str | None = None


def prompt_messages(system: str, user: str) -> list[dict[str, Any]]:
    """Build a canonical 2-turn [system, user] message list for single-shot tasks."""
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _normalize_tool_call(raw: Any) -> dict[str, Any]:
    if isinstance(raw, ToolCallItem):
        if not (raw.id.strip() and raw.name.strip() and isinstance(raw.arguments, str)):
            raise ValueError("invalid ToolCallItem")
        return raw.to_wire()
    if not isinstance(raw, Mapping):
        raise ValueError("tool_call must be a mapping")
    tc_id = raw.get("id")
    tc_type = raw.get("type", "function")
    fn = raw.get("function")
    if (
        not isinstance(tc_id, str)
        or not tc_id.strip()
        or tc_type != "function"
        or not isinstance(fn, Mapping)
        or not isinstance(fn.get("name"), str)
        or not fn["name"].strip()
        or not isinstance(fn.get("arguments"), str)
    ):
        raise ValueError("invalid tool_call wire shape")
    return {
        "id": tc_id.strip(),
        "type": "function",
        "function": {"name": fn["name"].strip(), "arguments": fn["arguments"]},
    }


def _parse_response_tool_calls(raw_calls: Any) -> tuple[ToolCallItem, ...]:
    if not isinstance(raw_calls, list) or not 1 <= len(raw_calls) <= 64:
        raise ValueError("invalid response tool_calls list")
    parsed: list[ToolCallItem] = []
    for entry in raw_calls:
        wire = _normalize_tool_call(entry)
        parsed.append(
            ToolCallItem(
                id=wire["id"],
                name=wire["function"]["name"],
                arguments=wire["function"]["arguments"],
            )
        )
    return tuple(parsed)


_VISION_MODEL_PATTERNS = _VISION_HEURISTICS

_DATA_IMAGE_URL_PREFIXES = (
    "data:image/png;base64,",
    "data:image/jpeg;base64,",
    "data:image/jpg;base64,",
    "data:image/webp;base64,",
    "data:image/gif;base64,",
)
MAX_INLINE_IMAGE_DATA_URL_CHARS = 14_000_000  # ~10 MiB decoded


def model_supports_vision(cfg: Mapping[str, Any] | None) -> bool:
    """Return True when the configured model supports OpenAI-compatible `image_url` inputs."""
    if not isinstance(cfg, Mapping):
        return False
    explicit = cfg.get("vision")
    if isinstance(explicit, bool):
        return explicit
    model_name = str(cfg.get("model") or "").strip().lower()
    if not model_name:
        return False
    return model_capabilities_for(model_name)["vision"] or any(
        pat in model_name for pat in _VISION_MODEL_PATTERNS
    )


def _normalize_multimodal_content(parts: Sequence[Any]) -> list[dict[str, Any]]:
    if not 1 <= len(parts) <= 12:
        raise ValueError("multimodal content must contain 1..12 parts")
    out: list[dict[str, Any]] = []
    for part in parts:
        if not isinstance(part, Mapping):
            raise ValueError("multimodal content part must be a mapping")
        ptype = part.get("type")
        if ptype == "text":
            txt = part.get("text")
            if not isinstance(txt, str):
                raise ValueError("text content part requires string text")
            out.append({"type": "text", "text": txt})
        elif ptype == "image_url":
            img = part.get("image_url")
            if not isinstance(img, Mapping):
                raise ValueError("image_url content part requires mapping")
            url = img.get("url")
            if (
                not isinstance(url, str)
                or not url.startswith(_DATA_IMAGE_URL_PREFIXES)
                or len(url) > MAX_INLINE_IMAGE_DATA_URL_CHARS
            ):
                raise ValueError("image_url must be a bounded inline data:image/*;base64 URL")
            detail = img.get("detail", "auto")
            if detail not in ("auto", "low", "high"):
                detail = "auto"
            out.append({"type": "image_url", "image_url": {"url": url, "detail": detail}})
        else:
            raise ValueError(f"unsupported multimodal part type: {ptype!r}")
    return out


def normalize_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Validate and normalize a multi-turn OpenAI-compatible messages sequence."""
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)) or not 1 <= len(messages) <= 256:
        raise ValueError("messages must be a non-empty sequence of 1..256 items")
    wire_messages: list[dict[str, Any]] = []
    for item in messages:
        if not isinstance(item, Mapping):
            raise ValueError("message item must be a mapping")
        role = item.get("role")
        if role not in _VALID_ROLES:
            raise ValueError(f"unsupported role: {role!r}")
        content = item.get("content")
        raw_tool_calls = item.get("tool_calls")
        if role == "assistant" and raw_tool_calls:
            if content is not None and not isinstance(content, str):
                raise ValueError("assistant content must be str or None")
            if not isinstance(raw_tool_calls, Sequence) or isinstance(raw_tool_calls, (str, bytes)):
                raise ValueError("assistant tool_calls must be a sequence")
            normalized_calls = [_normalize_tool_call(tc) for tc in raw_tool_calls]
            if not normalized_calls:
                raise ValueError("assistant tool_calls cannot be empty")
            msg: dict[str, Any] = {"role": "assistant", "content": content, "tool_calls": normalized_calls}
            rc = item.get("reasoning_content")
            if isinstance(rc, str) and rc:
                msg["reasoning_content"] = rc
        elif role == "user" and isinstance(content, list):
            msg = {"role": "user", "content": _normalize_multimodal_content(content)}
        else:
            if not isinstance(content, str):
                raise ValueError(f"{role} content must be a string")
            msg = {"role": role, "content": content}
        if role == "tool":
            tool_call_id = item.get("tool_call_id")
            if not isinstance(tool_call_id, str) or not tool_call_id.strip():
                raise ValueError("tool message requires non-empty tool_call_id")
            msg["tool_call_id"] = tool_call_id.strip()
        name = item.get("name")
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("message name must be non-empty string")
            msg["name"] = name.strip()
        wire_messages.append(msg)
    return wire_messages


def is_context_length_result(result: Any) -> bool:
    """Return True when an LLMCallResult failed due to context window / prompt length limit."""
    if result is None or getattr(result, "ok", False):
        return False
    meta = getattr(result, "meta", None) or {}
    if meta.get("error_code") == "LLM_CONTEXT_TOO_LONG":
        return True
    err = getattr(result, "error", None) or {}
    if err.get("context_too_long") is True:
        return True
    code, _, _ = classify_llm_error(
        err,
        upstream_error=getattr(result, "upstream_error", None),
        stream_error=meta.get("stream_error"),
    )
    return code == "LLM_CONTEXT_TOO_LONG"

