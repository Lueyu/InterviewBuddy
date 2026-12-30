"""Bounded, secret-redacted telemetry previews for ReAct tool steps (leaf helper, no UI coupling)."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from app.platform.security.chat_secret_guard import SECRET_ERROR_CODES, redact_telemetry_text

MAX_TELEMETRY_ARGS_CHARS = 180
MAX_TELEMETRY_RESULT_CHARS = 700

_CODE_TOOL_NAMES = frozenset({"code_read_slices", "code_read_skeletons"})
_CODE_BODY_KEYS = frozenset({"content", "code", "text", "body", "raw_content", "raw_json", "html"})
_OK_NOISY_KEYS = frozenset({"source_authority", "ui_navigate", "allowed_tools", "hint", "raw_json", "raw_content", "html"})
_ERR_NOISY_KEYS = frozenset({"source_authority", "ui_navigate", "allowed_tools", "raw_json", "raw_content", "html"})
_PRIORITY_KEYS = (
    "ok", "status", "error_code", "kind", "id", "exam_id", "title", "name", "path", "value",
    "score", "gained_points", "total_points", "points", "max_points", "verdict", "order_no",
    "qtype", "question", "item", "items", "slices", "skeletons", "results", "hits", "matches",
    "files", "entries", "documents", "questions", "summary", "reasoning", "excerpt",
    "message", "reason", "recovery_hint",
)
_PRIORITY_RANK = {k: i for i, k in enumerate(_PRIORITY_KEYS)}


def _is_secret_error(error_code: str | None) -> bool:
    return bool(error_code and str(error_code).strip().upper() in SECRET_ERROR_CODES)


def _compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _summarize_code_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in ("path", "start_line", "end_line", "line", "truncated", "symbol", "name", "summary"):
        v = entry.get(k)
        if v is not None:
            out[k] = redact_telemetry_text(v, max_len=120) if isinstance(v, str) else v
    for body_key in ("content", "code", "text"):
        raw = entry.get(body_key)
        if isinstance(raw, str):
            out["lines"] = len(raw.splitlines()) if raw else 0
            out["chars"] = len(raw)
            break
    return out


def _compact_node(
    node: Any,
    *,
    depth: int,
    max_items: int,
    max_str: int,
    noisy_keys: frozenset[str],
    strip_code_bodies: bool = False,
) -> Any:
    if node is None or isinstance(node, (bool, int, float)):
        return node
    if isinstance(node, str):
        return redact_telemetry_text(node, max_len=max_str)
    if depth <= 0:
        return redact_telemetry_text(_compact_json(node) if isinstance(node, (Mapping, list, tuple)) else str(node), max_len=min(max_str, 80))
    if isinstance(node, Mapping):
        keys = [k for k in node.keys() if not str(k).startswith("_") and str(k) not in noisy_keys]
        keys.sort(key=lambda k: (_PRIORITY_RANK.get(str(k), len(_PRIORITY_RANK)), 0))
        out: dict[str, Any] = {}
        for k in keys[:max_items * 2]:
            ks = str(k)
            if strip_code_bodies and ks in _CODE_BODY_KEYS and isinstance(node[k], str):
                raw_s = node[k]
                out["lines"] = len(raw_s.splitlines()) if raw_s else 0
                out["chars"] = len(raw_s)
                continue
            val = node[k]
            if ks in ("slices", "skeletons") and isinstance(val, list):
                out[ks] = [
                    _summarize_code_entry(it) if isinstance(it, Mapping) else redact_telemetry_text(it, max_len=80)
                    for it in val[:max_items]
                ]
            else:
                out[ks] = _compact_node(
                    val,
                    depth=depth - 1,
                    max_items=max_items,
                    max_str=max_str,
                    noisy_keys=noisy_keys,
                    strip_code_bodies=strip_code_bodies,
                )
        return out
    if isinstance(node, (list, tuple)):
        return [
            _compact_node(
                item,
                depth=depth - 1,
                max_items=max_items,
                max_str=max_str,
                noisy_keys=noisy_keys,
                strip_code_bodies=strip_code_bodies,
            )
            for item in list(node)[:max_items]
        ]
    return redact_telemetry_text(str(node), max_len=max_str)


def format_tool_args_telemetry(
    raw_args: Any,
    *,
    error_code: str | None = None,
    max_len: int = MAX_TELEMETRY_ARGS_CHARS,
) -> str:
    """Format compact, secret-redacted tool arguments for traces and Online Judge."""
    if _is_secret_error(error_code):
        return ""
    parsed: Any = raw_args
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if stripped[:1] in ("{", "["):
            try:
                parsed = json.loads(stripped)
            except Exception:
                return redact_telemetry_text(stripped, max_len=max_len)
        else:
            return redact_telemetry_text(stripped, max_len=max_len)
    if parsed is None:
        return ""
    if isinstance(parsed, (Mapping, list, tuple)):
        compacted = _compact_node(parsed, depth=3, max_items=6, max_str=120, noisy_keys=frozenset())
        return redact_telemetry_text(_compact_json(compacted), max_len=max_len)
    return redact_telemetry_text(str(parsed), max_len=max_len)


def format_tool_result_telemetry(
    tool_name: str,
    raw_out: Any,
    *,
    status: str,
    error_code: str | None = None,
    max_len: int = MAX_TELEMETRY_RESULT_CHARS,
) -> str:
    """Format compact, secret-redacted tool outputs without UI placeholders or raw code dumps."""
    if _is_secret_error(error_code):
        return ""
    if raw_out is None:
        return ""
    if isinstance(raw_out, str):
        return redact_telemetry_text(raw_out, max_len=max_len)
    is_err = str(status or "").lower() in ("error", "failed", "rejected") or bool(error_code)
    compacted = _compact_node(
        raw_out,
        depth=4,
        max_items=6,
        max_str=160,
        noisy_keys=_ERR_NOISY_KEYS if is_err else _OK_NOISY_KEYS,
        strip_code_bodies=str(tool_name or "") in _CODE_TOOL_NAMES,
    )
    return redact_telemetry_text(_compact_json(compacted), max_len=max_len)


__all__ = [
    "MAX_TELEMETRY_ARGS_CHARS",
    "MAX_TELEMETRY_RESULT_CHARS",
    "format_tool_args_telemetry",
    "format_tool_result_telemetry",
]
