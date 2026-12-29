"""Cloud curriculum authoring LLM config resolution, error diagnostics, and upstream cap fallback helpers."""
from __future__ import annotations

import re
from typing import Any

from app.domains.config_control.llm_runtime import MAX_RUNTIME_OUTPUT_TOKENS, get_llm_runtime_config
from app.platform.errors import build_error_object, classify_llm_error

_RANGE_CAP_RE = re.compile(r"\[\s*\d+\s*,\s*(\d+)\s*\]")
_UPPER_CAP_RE = re.compile(
    r"(?:<=|less\s+than\s+or\s+equal\s+to|maximum(?:\s+value)?(?:\s+is|\s+of)?|at\s+most|not\s+exceed|max(?:imum)?\s+(?:allowed|supported|is)?|超过|上限|最大(?:值|为)?)\s*[:=]?\s*(\d+)",
    re.IGNORECASE,
)
_UNSUPPORTED_PARAM_MARKERS = (
    "not supported",
    "unsupported",
    "unknown parameter",
    "cannot both",
    "must be an integer",
)


def is_positive_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def resolve_cloud_author_cfg(cfg: dict[str, Any], *, ws: Any, settings: Any) -> dict[str, Any]:
    """Ensure cloud curriculum authoring honors bounded workspace/server output ceiling (<= 32000)."""
    out = dict(cfg)
    raw_limit = out.get("output_limit")
    if is_positive_int(raw_limit):
        out["output_limit"] = min(int(raw_limit), MAX_RUNTIME_OUTPUT_TOKENS)
        return out
    rt = get_llm_runtime_config(ws, server_budget=getattr(settings, "study_output_budget", None))
    explicit = rt.get("max_output_tokens")
    raw_cap = int(rt.get("server_hard_cap") or getattr(settings, "private_llm_max_output_tokens", 12000) or 12000)
    hard_cap = min(max(1, raw_cap), MAX_RUNTIME_OUTPUT_TOKENS)
    out["output_limit"] = min(int(explicit), hard_cap) if is_positive_int(explicit) else hard_cap
    return out


def parse_upstream_max_tokens_cap(res: Any, current_limit: int | None) -> int | None:
    """When upstream rejects a high `max_tokens` with HTTP 400, return a safe lower ceiling to retry with."""
    err_info = res.error if isinstance(getattr(res, "error", None), dict) else None
    if not err_info or err_info.get("kind") != "http" or err_info.get("status") not in (400, 422):
        return None
    parts: list[str] = []
    for src in (getattr(res, "upstream_error", None), err_info):
        if isinstance(src, dict):
            for k in ("message", "upstream_message", "code", "upstream_code", "param"):
                v = src.get(k)
                if isinstance(v, str) and v.strip():
                    parts.append(v.strip())
    msg = " ".join(parts)
    low = msg.lower()
    if any(tok in low for tok in _UNSUPPORTED_PARAM_MARKERS):
        return None
    if not any(tok in low for tok in ("max_tokens", "max_output_tokens", "max_completion_tokens")):
        return None
    if not any(
        tok in low
        for tok in (
            "range", "exceed", "must be", "less than", "at most", "maximum",
            "invalid", "too large", "limit", "<=", "超出", "超过", "范围", "上限", "最大",
        )
    ):
        return None
    cur = int(current_limit) if is_positive_int(current_limit) else MAX_RUNTIME_OUTPUT_TOKENS
    for pattern in (_RANGE_CAP_RE, _UPPER_CAP_RE):
        for match in pattern.finditer(msg):
            try:
                val = int(match.group(1))
            except ValueError:
                continue
            if 1024 <= val < cur:
                return val
    if cur > 16384:
        return 16384
    if cur > 8192:
        return 8192
    if cur > 4096:
        return 4096
    return None


def is_reasoning_or_output_truncation(res: Any) -> bool:
    """Detect when a reasoning model exhausted its output ceiling before emitting visible content."""
    meta = getattr(res, "meta", None) or {}
    stream_err = str(meta.get("stream_error") or "").strip().lower()
    err_code = str(meta.get("error_code") or "").strip().upper()
    finish = str(getattr(res, "finish_reason", None) or meta.get("finish_reason") or "").strip().lower()
    reasoning_chars = int(meta.get("reasoning_chars") or 0)
    if err_code == "LLM_OUTPUT_TRUNCATED" or stream_err == "output_truncated":
        return True
    if finish == "length":
        return True
    if stream_err == "empty_content" and reasoning_chars > 0:
        return True
    return False


def format_author_llm_error(res: Any, cfg: dict[str, Any], *, retried_direct: bool = False) -> tuple[str, str]:
    """Turn an Adapter failure into a human-readable diagnostic (never raw dict repr)."""
    meta = getattr(res, "meta", None) or {}
    err_info = res.error if isinstance(res.error, dict) else None
    code, ctx, retry_after = classify_llm_error(
        err_info,
        cfg=cfg,
        upstream_error=getattr(res, "upstream_error", None),
        stream_error=meta.get("stream_error"),
    )
    if is_reasoning_or_output_truncation(res):
        reasoning_chars = int(meta.get("reasoning_chars") or 0)
        finish = str(getattr(res, "finish_reason", None) or meta.get("finish_reason") or "")
        retry_note = "已尝试切换直出模式但仍被截断；" if retried_direct else ""
        detail = (
            f"模型思考过程（{reasoning_chars} 字符）耗尽了单次输出上限导致正文为空（finish_reason={finish or 'length'}），"
            f"{retry_note}请拆小原子切片或在模型设置中调大最大输出上限后重试。"
            if reasoning_chars > 0
            else f"模型输出触及单次最大输出上限被截断，导致正文不完整；{retry_note}请拆小原子切片或调大模型输出上限后重试。"
        )
        return "LLM_OUTPUT_TRUNCATED", detail
    err_obj = build_error_object(code, lang="zh-CN", context=ctx, retry_after=retry_after)
    msg = str(err_obj.get("message") or "").strip() or code
    return code, msg
