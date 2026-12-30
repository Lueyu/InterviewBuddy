"""Provider Dialect layer for OpenAI-compatible Chat Completions gateways (B7).

Isolates vendor-specific request fields (thinking / enable_thinking / reasoning_effort /
json_schema strict decoding capabilities) so private extensions never leak to providers
that reject unknown top-level parameters with HTTP 400.
"""
from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse


def _non_neg_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _omits_custom_temperature(
    model: Any,
    *,
    payload: Mapping[str, Any] | None = None,
    dialect_name: str = "",
) -> bool:
    """Models/modes that reject non-default `temperature` (e.g. `temperature=0.2` -> HTTP 400)."""
    bare = str(model or "").strip().lower()
    if "/" in bare:
        bare = bare.rsplit("/", 1)[1].strip()
    base_name = bare.split(":", 1)[0].strip()
    if base_name.startswith(("kimi-k3", "kimi-k2.5")):
        return True
    if base_name in {"o1", "o3", "o4", "gpt-5", "deepseek-reasoner", "deepseek-r1"} or base_name.startswith(
        ("o1-", "o3-", "o4-", "gpt-5-", "gpt-5.", "deepseek-r1-", "deepseek-reasoner-")
    ):
        if base_name.startswith("gpt-5.") and isinstance(payload, Mapping) and payload.get("reasoning_effort") == "none":
            return False
        return True
    if dialect_name == "anthropic" and isinstance(payload, Mapping):
        thinking_obj = payload.get("thinking")
        if isinstance(thinking_obj, Mapping) and thinking_obj.get("type") == "enabled":
            return True
    return False


def extract_usage_metrics(raw_usage: Mapping[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, int] | None, dict[str, Any]]:
    """Normalize OpenAI / DeepSeek / Qwen / Gemini / Anthropic usage payloads including cache counters.

    Returns `(billing_usage, validated_usage, cache_info)`. Preserves exact key set when no
    cache metrics were reported so existing strict equality tests stay unchanged.
    """
    empty_cache = {
        "cached_tokens": 0,
        "cache_creation_tokens": 0,
        "cache_hit_rate": None,
        "cache_reported": False,
        "reasoning_tokens": None,
    }
    if not isinstance(raw_usage, Mapping):
        return None, None, empty_cache

    comp_details = raw_usage.get("completion_tokens_details")
    if not isinstance(comp_details, Mapping):
        comp_details = raw_usage.get("output_tokens_details")
    reasoning_candidates = [
        _non_neg_int(comp_details.get("reasoning_tokens")) if isinstance(comp_details, Mapping) else None,
        _non_neg_int(raw_usage.get("reasoning_tokens")),
        _non_neg_int(raw_usage.get("thoughts_token_count")),
    ]
    valid_reasoning = [v for v in reasoning_candidates if v is not None]
    reasoning_tokens = max(valid_reasoning) if valid_reasoning else None

    details = raw_usage.get("prompt_tokens_details")
    if not isinstance(details, Mapping):
        details = raw_usage.get("input_tokens_details")
    openai_cached = _non_neg_int(details.get("cached_tokens")) if isinstance(details, Mapping) else None
    deepseek_cached = _non_neg_int(raw_usage.get("prompt_cache_hit_tokens"))
    anthropic_cached = _non_neg_int(raw_usage.get("cache_read_input_tokens"))
    anthropic_created = _non_neg_int(raw_usage.get("cache_creation_input_tokens"))

    cache_reported = any(
        val is not None for val in (openai_cached, deepseek_cached, anthropic_cached, anthropic_created)
    )
    cached_candidates = [v for v in (openai_cached, deepseek_cached, anthropic_cached) if v is not None]
    cached_tokens = max(cached_candidates) if cached_candidates else 0
    cache_creation_tokens = anthropic_created or 0

    has_openai_tokens = "prompt_tokens" in raw_usage or "completion_tokens" in raw_usage
    if has_openai_tokens:
        billing_usage: dict[str, Any] = {
            k: raw_usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens") if k in raw_usage
        }
        safe_usage: dict[str, int] = {
            k: raw_usage[k]
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            if _non_neg_int(raw_usage.get(k)) is not None
        }
        prompt_val = safe_usage.get("prompt_tokens")
        if prompt_val is not None:
            cached_tokens = min(cached_tokens, prompt_val)
        if cache_reported:
            billing_usage["cached_tokens"] = cached_tokens
            safe_usage["cached_tokens"] = cached_tokens
            if anthropic_created is not None:
                billing_usage["cache_creation_tokens"] = cache_creation_tokens
                safe_usage["cache_creation_tokens"] = cache_creation_tokens
    elif "input_tokens" in raw_usage or "output_tokens" in raw_usage:
        raw_in = _non_neg_int(raw_usage.get("input_tokens"))
        raw_out = _non_neg_int(raw_usage.get("output_tokens"))
        if raw_in is not None and raw_out is not None:
            total_in = raw_in + cached_tokens + cache_creation_tokens
            total_all = total_in + raw_out
            billing_usage = {
                "prompt_tokens": total_in,
                "completion_tokens": raw_out,
                "total_tokens": total_all,
            }
            if cache_reported:
                billing_usage["cached_tokens"] = cached_tokens
                billing_usage["cache_creation_tokens"] = cache_creation_tokens
            safe_usage = dict(billing_usage)
        else:
            billing_usage = {}
            safe_usage = {}
    else:
        billing_usage = {}
        safe_usage = {}

    effective_prompt = safe_usage.get("prompt_tokens") or 0
    hit_rate = (
        round(min(1.0, cached_tokens / effective_prompt), 4)
        if effective_prompt > 0 and (cache_reported or cached_tokens > 0)
        else (0.0 if effective_prompt > 0 else None)
    )
    cache_info = {
        "cached_tokens": cached_tokens,
        "cache_creation_tokens": cache_creation_tokens,
        "cache_hit_rate": hit_rate,
        "cache_reported": cache_reported,
        "reasoning_tokens": reasoning_tokens,
    }
    return (billing_usage or None), (safe_usage or None), cache_info


@dataclass(frozen=True)
class ProviderDialect:
    name: str
    supports_json_schema: bool = False
    supports_stream_usage: bool = True
    supports_prefix_cache: bool = False
    cached_input_price_ratio: float = 1.0
    cache_creation_price_ratio: float = 1.0

    def apply_request_options(
        self,
        payload: dict[str, Any],
        *,
        cfg: Mapping[str, Any],
        stream: bool,
        json_mode: bool,
        response_format: Mapping[str, Any] | None,
        tools: Sequence[Mapping[str, Any]] | None,
        tool_choice: str | Mapping[str, Any] | None,
        reasoning_effort: str | None,
        cache_prefix: bool = True,
        prompt_cache_key: str | None = None,
    ) -> dict[str, Any]:
        thinking = cfg.get("thinking") if "thinking" in cfg else cfg.get("thinking_mode")
        thinking_mode = thinking if thinking in ("enabled", "disabled") else None
        self._apply_thinking_and_reasoning(
            payload,
            model=str(cfg.get("model") or ""),
            thinking_mode=thinking_mode,
            reasoning_effort=reasoning_effort,
        )
        if stream and self.supports_stream_usage:
            payload["stream_options"] = {"include_usage": True}
        if response_format is not None:
            payload["response_format"] = dict(response_format)
        elif json_mode:
            payload["response_format"] = {"type": "json_object"}
        if tools:
            payload["tools"] = [copy.deepcopy(dict(t)) for t in tools]
            if tool_choice is not None:
                payload["tool_choice"] = dict(tool_choice) if isinstance(tool_choice, Mapping) else tool_choice
        if stream:
            payload["stream"] = True
        if _omits_custom_temperature(
            cfg.get("model") or payload.get("model"),
            payload=payload,
            dialect_name=self.name,
        ):
            payload.pop("temperature", None)
        self._sanitize_messages(payload, cfg=cfg)
        if cache_prefix and self.supports_prefix_cache:
            return self._apply_prefix_cache_options(payload, cfg=cfg, prompt_cache_key=prompt_cache_key)
        return {"cache_control_applied": False}

    def _sanitize_messages(self, payload: dict[str, Any], *, cfg: Mapping[str, Any]) -> None:
        return None

    def _apply_prefix_cache_options(
        self,
        payload: dict[str, Any],
        *,
        cfg: Mapping[str, Any],
        prompt_cache_key: str | None = None,
    ) -> dict[str, Any]:
        return {"cache_control_applied": False}

    def _apply_thinking_and_reasoning(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        thinking_mode: str | None,
        reasoning_effort: str | None,
    ) -> None:
        if thinking_mode is not None:
            payload["thinking"] = {"type": thinking_mode}
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort


class OpenAIDialect(ProviderDialect):
    """OpenAI /chat/completions: rejects `thinking: {type}` with HTTP 400; uses `reasoning_effort`."""

    def __init__(self, *, supports_json_schema: bool = True) -> None:
        super().__init__(
            name="openai",
            supports_json_schema=supports_json_schema,
            supports_stream_usage=True,
            supports_prefix_cache=True,
            cached_input_price_ratio=0.5,
        )

    def _apply_prefix_cache_options(
        self,
        payload: dict[str, Any],
        *,
        cfg: Mapping[str, Any],
        prompt_cache_key: str | None = None,
    ) -> dict[str, Any]:
        # Only emit `prompt_cache_key` to official OpenAI hosts or endpoints that opt in;
        # strict OpenAI-compatible sidecars/relays (extra="forbid") reject unknown fields with 400.
        base_url = str(cfg.get("base_url") or "").strip()
        hostname = (urlparse(base_url).hostname or "").lower()
        explicit = cfg.get("supports_prompt_cache_key")
        official_openai = hostname == "api.openai.com" or hostname.endswith(".openai.azure.com")
        if not (explicit is True or (explicit is not False and official_openai)):
            return {"cache_control_applied": False}
        key = prompt_cache_key or cfg.get("prompt_cache_key")
        if isinstance(key, str) and key.strip():
            payload["prompt_cache_key"] = key.strip()[:64]
            return {"cache_control_applied": False, "prompt_cache_key": payload["prompt_cache_key"]}
        return {"cache_control_applied": False}

    def _apply_thinking_and_reasoning(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        thinking_mode: str | None,
        reasoning_effort: str | None,
    ) -> None:
        # Never send DeepSeek/Anthropic-style `thinking` object to OpenAI endpoints.
        lower = model.lower()
        is_reasoning_family = lower.startswith(("o1", "o3", "o4", "gpt-5"))
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        elif is_reasoning_family and thinking_mode == "enabled":
            payload["reasoning_effort"] = "medium"
        elif is_reasoning_family and thinking_mode == "disabled" and lower.startswith("gpt-5"):
            payload["reasoning_effort"] = "minimal"

    def _sanitize_messages(self, payload: dict[str, Any], *, cfg: Mapping[str, Any]) -> None:
        bare = str(cfg.get("model") or payload.get("model") or "").strip().lower()
        if "/" in bare:
            bare = bare.rsplit("/", 1)[1].strip()
        is_openai_model = (
            not bare
            or bare.startswith(("gpt-", "o1-", "o3-", "o4-", "chatgpt-"))
            or bare in {"o1", "o3", "o4"}
        )
        if not (self.supports_json_schema or is_openai_model):
            return
        msgs = payload.get("messages")
        if isinstance(msgs, list) and any(isinstance(m, Mapping) and "reasoning_content" in m for m in msgs):
            payload["messages"] = [
                (
                    {k: v for k, v in m.items() if k != "reasoning_content"}
                    if isinstance(m, Mapping) and "reasoning_content" in m
                    else m
                )
                for m in msgs
            ]


class DeepSeekDialect(ProviderDialect):
    """DeepSeek V3.2 / V4 / R1: uses `thinking: {"type": "enabled"|"disabled"}`."""

    def __init__(self) -> None:
        super().__init__(
            name="deepseek",
            supports_json_schema=False,
            supports_stream_usage=True,
            supports_prefix_cache=True,
            cached_input_price_ratio=0.1,
        )

    def _apply_thinking_and_reasoning(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        thinking_mode: str | None,
        reasoning_effort: str | None,
    ) -> None:
        if thinking_mode is not None:
            payload["thinking"] = {"type": thinking_mode}
        elif reasoning_effort in ("low", "medium", "high"):
            payload["thinking"] = {"type": "enabled"}
        elif reasoning_effort in ("none", "minimal"):
            payload["thinking"] = {"type": "disabled"}


class QwenDialect(ProviderDialect):
    """Alibaba DashScope / Qwen compatible mode: uses boolean `enable_thinking`."""

    def __init__(self) -> None:
        super().__init__(
            name="qwen",
            supports_json_schema=True,
            supports_stream_usage=True,
            supports_prefix_cache=True,
            cached_input_price_ratio=0.4,
        )

    def _apply_thinking_and_reasoning(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        thinking_mode: str | None,
        reasoning_effort: str | None,
    ) -> None:
        if thinking_mode is not None:
            payload["enable_thinking"] = thinking_mode == "enabled"
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort


class GeminiCompatibleDialect(ProviderDialect):
    """Google Gemini OpenAI-compatible endpoint: maps thinking to `reasoning_effort`, supports `json_schema`."""

    def __init__(self) -> None:
        super().__init__(
            name="gemini",
            supports_json_schema=True,
            supports_stream_usage=True,
            supports_prefix_cache=True,
            cached_input_price_ratio=0.25,
        )

    def _apply_thinking_and_reasoning(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        thinking_mode: str | None,
        reasoning_effort: str | None,
    ) -> None:
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        elif thinking_mode == "enabled":
            payload["reasoning_effort"] = "medium"
        elif thinking_mode == "disabled":
            payload["reasoning_effort"] = "none"


class AnthropicCompatibleDialect(ProviderDialect):
    """Anthropic Claude OpenAI-compatible gateways accepting `thinking` and `cache_control` breakpoints."""

    def __init__(self) -> None:
        super().__init__(
            name="anthropic",
            supports_json_schema=False,
            supports_stream_usage=True,
            supports_prefix_cache=True,
            cached_input_price_ratio=0.1,
            cache_creation_price_ratio=1.25,
        )

    def _apply_prefix_cache_options(
        self,
        payload: dict[str, Any],
        *,
        cfg: Mapping[str, Any],
        prompt_cache_key: str | None = None,
    ) -> dict[str, Any]:
        applied = False
        breakpoints = 0
        tools = payload.get("tools")
        if isinstance(tools, list) and tools:
            last_tool = copy.deepcopy(tools[-1])
            if isinstance(last_tool, dict):
                last_tool["cache_control"] = {"type": "ephemeral"}
                tools[-1] = last_tool
                applied = True
                breakpoints += 1
        msgs = payload.get("messages")
        if isinstance(msgs, list) and msgs:
            new_msgs = [dict(m) for m in msgs]
            if new_msgs[0].get("role") == "system" and isinstance(new_msgs[0].get("content"), str) and new_msgs[0]["content"]:
                new_msgs[0]["content"] = [
                    {"type": "text", "text": new_msgs[0]["content"], "cache_control": {"type": "ephemeral"}}
                ]
                applied = True
                breakpoints += 1
            if len(new_msgs) >= 3:
                prefix_idx = len(new_msgs) - 2
                target = new_msgs[prefix_idx]
                if isinstance(target.get("content"), str) and target["content"]:
                    target["content"] = [
                        {"type": "text", "text": target["content"], "cache_control": {"type": "ephemeral"}}
                    ]
                    applied = True
                    breakpoints += 1
            payload["messages"] = new_msgs
        return {"cache_control_applied": applied, "cache_breakpoints": breakpoints}


class ZhipuDialect(ProviderDialect):
    """Zhipu GLM OpenAI-compatible gateways accepting `thinking: {"type": ...}` without Anthropic cache_control."""

    def __init__(self) -> None:
        super().__init__(name="zhipu", supports_json_schema=False, supports_stream_usage=True, supports_prefix_cache=False)


OPENAI_DIALECT = OpenAIDialect(supports_json_schema=True)
OPENAI_RELAY_NO_SCHEMA_DIALECT = OpenAIDialect(supports_json_schema=False)
DEEPSEEK_DIALECT = DeepSeekDialect()
QWEN_DIALECT = QwenDialect()
GEMINI_DIALECT = GeminiCompatibleDialect()
ANTHROPIC_DIALECT = AnthropicCompatibleDialect()
ZHIPU_DIALECT = ZhipuDialect()
GENERIC_DIALECT = ProviderDialect(name="generic", supports_json_schema=False, supports_stream_usage=True)


def _openai_model_supports_strict_schema(model: str) -> bool:
    """Only genuine strict-schema OpenAI model families default to `json_schema` under `provider='openai'`."""
    if not model:
        return True
    if model.startswith(("gpt-4o-2024-05-13", "gpt-3.5", "gpt-4-0", "gpt-4-1106", "gpt-4-turbo")):
        return False
    return model.startswith(("gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "o1", "o3", "o4", "chatgpt-4o"))


def resolve_dialect(provider: str | None, model: str | None = None) -> ProviderDialect:
    """Resolve the wire dialect from configured provider label and model prefix."""
    p = (provider or "").strip().lower()
    m = (model or "").strip().lower()
    if p in {"openai", "azure_openai", "azure-openai"}:
        return OPENAI_DIALECT if _openai_model_supports_strict_schema(m) else OPENAI_RELAY_NO_SCHEMA_DIALECT
    if p in {"deepseek"}:
        return DEEPSEEK_DIALECT
    if p in {"qwen", "dashscope", "aliyun", "tongyi"}:
        return QWEN_DIALECT
    if p in {"gemini", "google", "vertex"}:
        return GEMINI_DIALECT
    if p in {"anthropic", "claude"}:
        return ANTHROPIC_DIALECT
    if p in {"zhipu", "glm", "bigmodel"}:
        return ZHIPU_DIALECT
    # Infer from model prefix only when provider is a generic aggregator/relay label
    # (never override synthetic/fixture test labels that rely on generic passthrough).
    if p not in {"fixture", "synthetic", ""}:
        if m.startswith(("gpt-", "o1-", "o3-", "o4-", "chatgpt-")) or m in {"o1", "o3", "o4"}:
            return OPENAI_DIALECT
        if m.startswith("deepseek-"):
            return DEEPSEEK_DIALECT
        if m.startswith(("qwen", "qwq")):
            return QWEN_DIALECT
        if m.startswith("gemini-"):
            return GEMINI_DIALECT
        if m.startswith("claude-"):
            return ANTHROPIC_DIALECT
        if m.startswith("glm-"):
            return ZHIPU_DIALECT
    return GENERIC_DIALECT
