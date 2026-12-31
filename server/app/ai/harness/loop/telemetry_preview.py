"""Bounded, secret-redacted telemetry previews for ReAct tool steps (leaf helper, no UI coupling)."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from app.platform.security.chat_secret_guard import SECRET_ERROR_CODES, redact_telemetry_text

MAX_TELEMETRY_ARGS_CHARS = 180
MAX_TELEMETRY_RESULT_CHARS = 1500

_CODE_TOOL_NAMES = frozenset({"code_read_slices", "code_read_skeletons"})
_CODE_BODY_KEYS = frozenset({"content", "code", "text", "body", "raw_content", "raw_json", "html"})
_OK_NOISY_KEYS = frozenset({"source_authority", "ui_navigate", "allowed_tools", "hint", "raw_json", "raw_content", "html"})
_ERR_NOISY_KEYS = frozenset({"source_authority", "ui_navigate", "allowed_tools", "raw_json", "raw_content", "html"})
_PRIORITY_KEYS = (
    "ok", "status", "error_code", "kind", "id", "exam_id", "title", "name", "path", "value",
    "score", "gained_points", "total_points", "points", "max_points", "verdict", "order_no",
    "qtype", "question", "options", "rubric", "answer_summary", "answer", "correct_answer",
    "explanation", "reference", "keywords", "date", "is_today", "day", "due_retests", "due_srs",
    "due_count", "criteria", "recommended_lessons", "by_topic", "total", "item", "items",
    "slices", "skeletons", "results", "hits", "matches", "files", "entries", "documents",
    "questions", "summary", "reasoning", "excerpt", "message", "reason", "recovery_hint",
)
_PRIORITY_RANK = {k: i for i, k in enumerate(_PRIORITY_KEYS)}


def _is_secret_error(error_code: str | None) -> bool:
    return bool(error_code and str(error_code).strip().upper() in SECRET_ERROR_CODES)


def _compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _redact_with_truncation(text: str, *, max_len: int) -> tuple[str, bool]:
    if max_len <= 0:
        return "", bool(text)
    cleaned = redact_telemetry_text(text, max_len=max_len + 1)
    if len(cleaned) > max_len:
        return (cleaned[: max(1, max_len - 1)] + "…"), True
    return cleaned, False


def _summarize_code_entry(entry: Mapping[str, Any], *, trunc_flag: list[bool] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in ("path", "start_line", "end_line", "line", "truncated", "symbol", "name", "summary"):
        v = entry.get(k)
        if v is not None:
            if isinstance(v, str):
                text, cut = _redact_with_truncation(v, max_len=120)
                if cut and trunc_flag is not None:
                    trunc_flag.append(True)
                out[k] = text
            else:
                out[k] = v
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
    trunc_flag: list[bool] | None = None,
) -> Any:
    if node is None or isinstance(node, (bool, int, float)):
        return node
    if isinstance(node, str):
        text, cut = _redact_with_truncation(node, max_len=max_str)
        if cut and trunc_flag is not None:
            trunc_flag.append(True)
        return text
    if depth <= 0:
        raw_leaf = _compact_json(node) if isinstance(node, (Mapping, list, tuple)) else str(node)
        text, cut = _redact_with_truncation(raw_leaf, max_len=min(max_str, 80))
        if cut and trunc_flag is not None:
            trunc_flag.append(True)
        return text
    if isinstance(node, Mapping):
        keys = [k for k in node.keys() if not str(k).startswith("_") and str(k) not in noisy_keys]
        keys.sort(key=lambda k: (_PRIORITY_RANK.get(str(k), len(_PRIORITY_RANK)), 0))
        if len(keys) > max_items * 2 and trunc_flag is not None:
            trunc_flag.append(True)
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
                if len(val) > max_items and trunc_flag is not None:
                    trunc_flag.append(True)
                entries: list[Any] = []
                for it in val[:max_items]:
                    if isinstance(it, Mapping):
                        entries.append(_summarize_code_entry(it, trunc_flag=trunc_flag))
                    else:
                        text, cut = _redact_with_truncation(str(it), max_len=80)
                        if cut and trunc_flag is not None:
                            trunc_flag.append(True)
                        entries.append(text)
                out[ks] = entries
            else:
                out[ks] = _compact_node(
                    val,
                    depth=depth - 1,
                    max_items=max_items,
                    max_str=max_str,
                    noisy_keys=noisy_keys,
                    strip_code_bodies=strip_code_bodies,
                    trunc_flag=trunc_flag,
                )
        return out
    if isinstance(node, (list, tuple)):
        if len(node) > max_items and trunc_flag is not None:
            trunc_flag.append(True)
        return [
            _compact_node(
                item,
                depth=depth - 1,
                max_items=max_items,
                max_str=max_str,
                noisy_keys=noisy_keys,
                strip_code_bodies=strip_code_bodies,
                trunc_flag=trunc_flag,
            )
            for item in list(node)[:max_items]
        ]
    text, cut = _redact_with_truncation(str(node), max_len=max_str)
    if cut and trunc_flag is not None:
        trunc_flag.append(True)
    return text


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


def format_tool_result_telemetry_with_truncation(
    tool_name: str,
    raw_out: Any,
    *,
    status: str,
    error_code: str | None = None,
    max_len: int = MAX_TELEMETRY_RESULT_CHARS,
) -> tuple[str, bool]:
    """Format compact, secret-redacted tool output preview and report whether any content was truncated."""
    if _is_secret_error(error_code) or raw_out is None:
        return "", False
    if isinstance(raw_out, str):
        return _redact_with_truncation(raw_out, max_len=max_len)
    is_err = str(status or "").lower() in ("error", "failed", "rejected") or bool(error_code)
    trunc_flag: list[bool] = []
    compacted = _compact_node(
        raw_out,
        depth=5,
        max_items=6,
        max_str=260,
        noisy_keys=_ERR_NOISY_KEYS if is_err else _OK_NOISY_KEYS,
        strip_code_bodies=str(tool_name or "") in _CODE_TOOL_NAMES,
        trunc_flag=trunc_flag,
    )
    node_truncated = bool(trunc_flag)
    if node_truncated and isinstance(compacted, dict):
        compacted["_preview_truncated"] = True
    out, final_truncated = _redact_with_truncation(_compact_json(compacted), max_len=max_len)
    if node_truncated and not final_truncated and isinstance(compacted, list):
        out = (out[: max(1, max_len - 1)] + "…") if len(out) >= max_len else (out + "…")
    return out, (node_truncated or final_truncated)


def format_tool_result_telemetry(
    tool_name: str,
    raw_out: Any,
    *,
    status: str,
    error_code: str | None = None,
    max_len: int = MAX_TELEMETRY_RESULT_CHARS,
) -> str:
    """Format compact, secret-redacted tool outputs without UI placeholders or raw code dumps."""
    preview, _ = format_tool_result_telemetry_with_truncation(
        tool_name,
        raw_out,
        status=status,
        error_code=error_code,
        max_len=max_len,
    )
    return preview


__all__ = [
    "MAX_TELEMETRY_ARGS_CHARS",
    "MAX_TELEMETRY_RESULT_CHARS",
    "format_tool_args_telemetry",
    "format_tool_result_telemetry",
    "format_tool_result_telemetry_with_truncation",
]
