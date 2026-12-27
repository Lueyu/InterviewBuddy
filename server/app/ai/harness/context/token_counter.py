"""Model-aware TokenCounter for context-window fitting and billing admission ceilings (C1).

Replaces the bootstrap UTF-8 byte heuristic (ADR 0004) with two distinct, honest contracts:
1. `count_text` / `count_messages`: accurate BPE token counting (`tiktoken` `o200k_base` /
   `cl100k_base` when genuine OpenAI models are used and the BPE rank file is already cached
   on local disk; BPE + cross-vocabulary margin for DeepSeek/Qwen/Gemini/Claude; and zero-network
   offline CJK/ASCII/symbol subword fallback whenever local BPE cache files are absent — never
   issuing runtime HTTP downloads from inside the `asyncio` event loop).
2. `billing_ceiling`: conservative upper bound for pre-network financial reservation (`ADR 0008`),
   taking `max(ceil(estimated_tokens * 1.15) + 64, utf8_wire_ceiling)` so neither multi-turn
   framing nor dense code/symbol BPE splits can under-reserve.
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

_ASCII_RUN = re.compile(r"[A-Za-z0-9_]+")
IMAGE_PART_FIXED_TOKENS = 1200

# SHA-1 cache filenames used by tiktoken's read_file_cached for its blob URLs.
_ENCODING_CACHE_SHA1: dict[str, str] = {
    "cl100k_base": "9b5ad71b2ce5302211f9c61530b329a4922fc6a4",
    "o200k_base": "fb374d419588a4632f3f557e76b4b70aebbca790",
}


@dataclass(frozen=True)
class TokenEstimate:
    tokens: int
    method: str
    exact: bool
    utf8_bytes: int


def _has_local_tiktoken_cache(encoding_name: str) -> bool:
    """Verify the BPE rank file exists on local disk so tiktoken never makes an outbound HTTP call."""
    sha1_key = _ENCODING_CACHE_SHA1.get(encoding_name)
    if not sha1_key:
        return False
    if "TIKTOKEN_CACHE_DIR" in os.environ:
        cache_dir = os.environ["TIKTOKEN_CACHE_DIR"]
        if not cache_dir:
            return False
        dirs = [cache_dir]
    elif "DATA_GYM_CACHE_DIR" in os.environ:
        dirs = [os.environ["DATA_GYM_CACHE_DIR"]]
    else:
        dirs = [os.path.join(tempfile.gettempdir(), "data-gym-cache")]
    for directory in dirs:
        if not directory:
            continue
        candidate = os.path.join(directory, sha1_key)
        try:
            if os.path.isfile(candidate) and os.path.getsize(candidate) >= 100_000:
                return True
        except OSError:
            continue
    return False


@lru_cache(maxsize=4)
def _load_tiktoken_encoding(encoding_name: str):
    if not _has_local_tiktoken_cache(encoding_name):
        return None
    try:
        import tiktoken

        return tiktoken.get_encoding(encoding_name)
    except Exception:
        return None


def _normalize_tool_calls_for_json(tool_calls: Any) -> list[Any]:
    out: list[Any] = []
    for item in tool_calls:
        if hasattr(item, "to_wire") and callable(item.to_wire):
            out.append(item.to_wire())
        elif dataclasses.is_dataclass(item) and not isinstance(item, type):
            out.append(dataclasses.asdict(item))
        else:
            out.append(item)
    return out


def _resolve_encoding_spec(provider: str | None, model: str | None) -> tuple[str, float, bool, str]:
    """Return `(encoding_name, safety_multiplier, exact, method_label)`.

    `exact=True` is claimed ONLY when `model` genuinely belongs to an OpenAI model family
    (not when `provider="openai"` is merely used as a generic relay label for DeepSeek/Qwen/Claude).
    """
    p = (provider or "").strip().lower()
    m = (model or "").strip().lower()

    if p not in {"fixture", "synthetic"}:
        if m.startswith(("gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "o1-", "o3-", "o4-", "chatgpt-")) or m in {
            "o1",
            "o3",
            "o4",
        }:
            return "o200k_base", 1.0, True, "tiktoken:o200k_base"
        if m.startswith(("gpt-3.5", "gpt-4-")) or m == "gpt-4":
            return "cl100k_base", 1.0, True, "tiktoken:cl100k_base"

    if p in {
        "openai",
        "azure_openai",
        "azure-openai",
        "deepseek",
        "qwen",
        "dashscope",
        "aliyun",
        "tongyi",
        "gemini",
        "google",
        "anthropic",
        "claude",
        "zhipu",
        "glm",
    } or m.startswith(("deepseek-", "qwen", "qwq", "gemini-", "claude-", "glm-")):
        return "o200k_base", 1.08, False, "bpe_proxy:o200k_base_x1.08_not_actual_tokens"

    return "o200k_base", 1.12, False, "bpe_proxy:o200k_base_x1.12_not_actual_tokens"


def _subword_heuristic_raw(text: str) -> int:
    """Deterministic zero-network fallback when local tiktoken BPE cache is absent.

    Unlike `len(text.encode('utf-8'))`, CJK characters are weighted ~0.62 token/char
    (matching Qwen/DeepSeek subword density with ~10% headroom after 1.15x scaling),
    while every standalone punctuation/operator/symbol counts as 1 full token so dense
    code never under-counts.
    """
    if not text:
        return 0
    cjk_chars = 0
    ascii_alnum_tokens = 0
    symbol_or_other = 0
    pos = 0
    n = len(text)
    while pos < n:
        match = _ASCII_RUN.match(text, pos)
        if match:
            span = match.end() - pos
            ascii_alnum_tokens += max(1, (span + 3) // 4)
            pos = match.end()
            continue
        ch = text[pos]
        cp = ord(ch)
        if 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF:
            cjk_chars += 1
        elif ch in (" ", "\t"):
            run_end = pos + 1
            while run_end < n and text[run_end] == ch:
                run_end += 1
            symbol_or_other += max(0, (run_end - pos) // 4)
            pos = run_end
            continue
        else:
            symbol_or_other += 1
        pos += 1
    return math.ceil(cjk_chars * 0.62) + ascii_alnum_tokens + symbol_or_other


class TokenCounter:
    """Unified model-aware token estimator and billing reservation ceiling calculator."""

    def count_text(
        self,
        text: str,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> TokenEstimate:
        enc_name, multiplier, exact, method = _resolve_encoding_spec(provider, model)
        enc = _load_tiktoken_encoding(enc_name)
        if not text:
            if enc is None:
                return TokenEstimate(0, "calibrated_subword_x1.15_not_actual_tokens", False, 0)
            return TokenEstimate(0, method, exact, 0)

        utf8_bytes = len(text.encode("utf-8"))
        if enc is not None:
            raw_count = len(enc.encode(text, disallowed_special=()))
            scaled = raw_count if exact else math.ceil(raw_count * multiplier)
            return TokenEstimate(tokens=scaled, method=method, exact=exact, utf8_bytes=utf8_bytes)

        raw_heuristic = _subword_heuristic_raw(text)
        return TokenEstimate(
            tokens=math.ceil(raw_heuristic * 1.15),
            method="calibrated_subword_x1.15_not_actual_tokens",
            exact=False,
            utf8_bytes=utf8_bytes,
        )

    def count_messages(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> TokenEstimate:
        """Count tokens across a multi-turn OpenAI-compatible `messages` sequence + `tools`."""
        enc_name, multiplier, exact, method = _resolve_encoding_spec(provider, model)
        enc = _load_tiktoken_encoding(enc_name)
        use_tiktoken = enc is not None
        if not use_tiktoken:
            method = "calibrated_subword_x1.15_not_actual_tokens"
            exact = False
            multiplier = 1.15

        def raw_tokens(s: str) -> int:
            if not s:
                return 0
            return len(enc.encode(s, disallowed_special=())) if use_tiktoken else _subword_heuristic_raw(s)

        raw_total = 3  # Assistant reply priming (<|start|>assistant<|message|>)
        image_tokens_total = 0
        utf8_total = 0
        for msg in messages:
            raw_total += 4  # Per-message role/delimiter framing (<|start|>{role}\n...\n<|end|>)
            content = msg.get("content")
            if isinstance(content, str) and content:
                utf8_total += len(content.encode("utf-8"))
                raw_total += raw_tokens(content)
            elif isinstance(content, list):
                for part in content:
                    if not isinstance(part, Mapping):
                        continue
                    ptype = part.get("type")
                    if ptype == "text":
                        ptxt = part.get("text")
                        if isinstance(ptxt, str) and ptxt:
                            utf8_total += len(ptxt.encode("utf-8"))
                            raw_total += raw_tokens(ptxt)
                    elif ptype == "image_url":
                        image_tokens_total += IMAGE_PART_FIXED_TOKENS
                        utf8_total += IMAGE_PART_FIXED_TOKENS
            for field_name, extra_framing in (("name", 2), ("tool_call_id", 3)):
                val = msg.get(field_name)
                if isinstance(val, str) and val:
                    utf8_total += len(val.encode("utf-8"))
                    raw_total += extra_framing + raw_tokens(val)
            tool_calls = msg.get("tool_calls")
            if tool_calls:
                wire_calls = _normalize_tool_calls_for_json(tool_calls)
                serialized_calls = json.dumps(wire_calls, ensure_ascii=False, separators=(",", ":"))
                utf8_total += len(serialized_calls.encode("utf-8"))
                raw_total += 8 * len(wire_calls) + raw_tokens(serialized_calls)

        if tools:
            serialized_tools = json.dumps(list(tools), ensure_ascii=False, separators=(",", ":"))
            utf8_total += len(serialized_tools.encode("utf-8"))
            raw_total += 16 + raw_tokens(serialized_tools)

        final_tokens = (raw_total if exact else math.ceil(raw_total * multiplier)) + image_tokens_total
        return TokenEstimate(tokens=final_tokens, method=method, exact=exact, utf8_bytes=utf8_total)

    def billing_ceiling(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> int:
        """Conservative token ceiling for pre-network billing admission (`private_model_billing`)."""
        body_bytes = 0
        for item in messages:
            content = item.get("content")
            if isinstance(content, str):
                body_bytes += len(content.encode("utf-8"))
            elif isinstance(content, list):
                for part in content:
                    if not isinstance(part, Mapping):
                        continue
                    if part.get("type") == "text" and isinstance(part.get("text"), str):
                        body_bytes += len(part["text"].encode("utf-8"))
                    elif part.get("type") == "image_url":
                        body_bytes += IMAGE_PART_FIXED_TOKENS
            for key in ("name", "tool_call_id"):
                val = item.get(key)
                if isinstance(val, str):
                    body_bytes += len(val.encode("utf-8"))
            if item.get("tool_calls"):
                wire_calls = _normalize_tool_calls_for_json(item["tool_calls"])
                body_bytes += len(json.dumps(wire_calls, ensure_ascii=False).encode("utf-8"))
        extra_framing = 16 * max(0, len(messages) - 2)
        tool_bytes = (len(json.dumps(list(tools), ensure_ascii=False).encode("utf-8")) + 128) if tools else 0
        utf8_wire_ceiling = body_bytes + 384 + extra_framing + tool_bytes

        est = self.count_messages(messages, tools=tools, provider=provider, model=model)
        bpe_safety_ceiling = math.ceil(est.tokens * 1.15) + 64
        return max(bpe_safety_ceiling, utf8_wire_ceiling)


DEFAULT_TOKEN_COUNTER = TokenCounter()
