"""私有模型调用计费模式、单价目录匹配、前缀缓存折扣与保守 Token 上界估算（E2）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from fastapi import HTTPException

from app.ai.llm.presets import find_preset_price, normalize_base_url
from app.platform.errors import build_error_object

NANO_CNY = 1_000_000_000
CHINA = timezone(timedelta(hours=8))
BILLING_SETTING_KEY = "llm_billing"


class BudgetPolicyError(HTTPException):
    """A local policy refusal must never trigger provider fallback or repair."""

    def __init__(
        self,
        code: str,
        *,
        retry_after: int = 60,
        status: int = 429,
        phase: Literal["admission", "settlement"] = "admission",
        call_id: str | None = None,
        context: Mapping[str, Any] | None = None,
    ):
        self.code = self.category = code
        self.phase, self.billing_call_id = phase, call_id
        self.safe_for_user = True
        self.retry_after = retry_after
        ctx: dict[str, Any] = dict(context or {})
        ctx["phase"] = phase
        if call_id:
            ctx["billing_call_id"] = call_id
        self.error_context = ctx
        rendered = build_error_object(
            code,
            lang="zh-CN",
            context=ctx,
            retry_after=retry_after if status == 429 else None,
            status=status,
        )
        self._user_message = rendered["message"]
        from app.platform.runtime.runtime_probes import record_security_event

        record_security_event("budget_blocked")
        super().__init__(
            status,
            {"code": code, "phase": phase, "message": self._user_message},
            headers={"Retry-After": str(retry_after)},
        )

    def __str__(self):
        return f"{self._user_message}（{self.code}）"


@dataclass(frozen=True)
class BillingScope:
    """Construct only from authenticated workspace or a persisted owned job/trace."""
    workspace_id: int
    operation: str
    account_id: int | None = None


@dataclass(frozen=True)
class BillingOverride:
    """Draft billing settings supplied only by authenticated owner connectivity probes."""
    billing_mode: Literal["metered", "token_only"] | None = None
    input_cny_per_million: str | None = None
    output_cny_per_million: str | None = None
    daily_budget_cny: str | None = None


@dataclass(frozen=True)
class ResolvedModelBilling:
    billing_mode: Literal["metered", "token_only"]
    price_source: Literal["draft", "ui", "env", "preset", "auto_token_only", "missing"]
    input_cny_per_million: str | None
    output_cny_per_million: str | None
    daily_budget_cny: str


@dataclass(frozen=True)
class Charge:
    call_id: str
    state: str
    actual_nano_cny: int | None
    charged_nano_cny: int
    billing_mode: str = "metered"
    cache_savings_nano_cny: int = 0


def now() -> datetime:
    return datetime.now(CHINA)


def money(value) -> int:
    # Decimal strings are operator declarations, never inferred provider prices.
    try:
        if isinstance(value, (bool, float)) or value is None:
            raise ValueError
        amount = Decimal(value) * NANO_CNY
        if not amount.is_finite() or amount < 0 or amount > 10**15 or amount != amount.to_integral_value():
            raise ValueError
        return int(amount)
    except (InvalidOperation, TypeError, ValueError):
        raise BudgetPolicyError("BILLING_CONFIGURATION", status=503) from None


def cost(prompt: int, completion: int, input_price: int, output_price: int) -> int:
    return (prompt * input_price + completion * output_price + 999_999) // 1_000_000


def cost_with_cache(
    prompt: int,
    completion: int,
    input_price: int,
    output_price: int,
    *,
    cached_tokens: int = 0,
    cache_creation_tokens: int = 0,
    provider: str | None = None,
    model: str | None = None,
) -> tuple[int, int]:
    """Compute `(actual_nano_cny, cache_savings_nano_cny)` factoring provider prefix cache discounts."""
    baseline = cost(prompt, completion, input_price, output_price)
    if cached_tokens <= 0 and cache_creation_tokens <= 0:
        return baseline, 0
    from app.ai.llm.dialect import resolve_dialect

    dialect = resolve_dialect(provider, model)
    cached_tokens = max(0, min(cached_tokens, prompt))
    cache_creation_tokens = max(0, min(cache_creation_tokens, max(0, prompt - cached_tokens)))
    uncached_input = max(0, prompt - cached_tokens - cache_creation_tokens)
    cached_price = round(input_price * dialect.cached_input_price_ratio)
    creation_price = round(input_price * dialect.cache_creation_price_ratio)
    actual = (
        uncached_input * input_price
        + cached_tokens * cached_price
        + cache_creation_tokens * creation_price
        + completion * output_price
        + 999_999
    ) // 1_000_000
    savings = max(0, baseline - actual)
    return actual, savings


def usage_tokens(usage, *, has_output: bool = True) -> tuple[int, int] | None:
    if not isinstance(usage, dict):
        return None
    values = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if any(type(v) is not int or not 0 <= v <= 100_000_000 for v in values):
        return None
    if values[0] == 0 or (has_output and values[1] == 0):
        return None
    total = usage.get("total_tokens")
    if total is not None and (type(total) is not int or total != sum(values)):
        return None
    return values


def _validate_multimodal_content(parts: list[Any]) -> None:
    if not 1 <= len(parts) <= 12:
        raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)
    for part in parts:
        if not isinstance(part, Mapping):
            raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)
        ptype = part.get("type")
        if ptype == "text":
            if not isinstance(part.get("text"), str):
                raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)
        elif ptype == "image_url":
            img = part.get("image_url")
            url = img.get("url") if isinstance(img, Mapping) else None
            if not isinstance(url, str) or not url.strip():
                raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)
        else:
            raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)


def messages_input_ceiling(
    messages: Sequence[Mapping[str, Any]],
    *,
    tools: Sequence[Mapping[str, Any]] | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> int:
    """Compute a conservative token ceiling across a native messages list (C1 + ADR 0008)."""
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)) or not 1 <= len(messages) <= 512:
        raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)
    if tools is not None and (not isinstance(tools, Sequence) or isinstance(tools, (str, bytes))):
        raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)
    for item in messages:
        if not isinstance(item, Mapping) or not isinstance(item.get("role"), str):
            raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)
        content = item.get("content")
        if content is None or isinstance(content, str):
            continue
        if isinstance(content, list):
            _validate_multimodal_content(content)
        else:
            raise BudgetPolicyError("BILLING_CONFIGURATION", status=503)
    from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER

    try:
        return DEFAULT_TOKEN_COUNTER.billing_ceiling(messages, tools=tools, provider=provider, model=model)
    except (TypeError, ValueError):
        raise BudgetPolicyError("BILLING_CONFIGURATION", status=503) from None


def _match_price_entries(entries: Any, provider: str, endpoint: str, model: str) -> list[dict]:
    if not isinstance(entries, list):
        return []
    return [
        p
        for p in entries
        if isinstance(p, dict)
        and (
            str(p.get("provider") or "").strip(),
            normalize_base_url(p.get("base_url")),
            str(p.get("model") or "").strip(),
        )
        == (provider, endpoint, model)
    ]


def resolve_model_billing(
    cfg: Mapping[str, Any],
    settings,
    *,
    ui_billing: Mapping[str, Any] | None = None,
    override: BillingOverride | None = None,
) -> ResolvedModelBilling:
    """Resolve effective billing mode, prices, and daily budget using 5-layer precedence:
    1. Owner probe draft override (settings/llm/test only)
    2. UI explicit override (AppSetting 'llm_billing')
    3. Operator .env declaration (PRIVATE_LLM_PRICES / PRIVATE_LLM_DAILY_BUDGET_CNY)
    4. Built-in official preset reference catalog (llm_presets.py)
    5. Smooth fallback to token_only (tracks real token usage without blocking unpriced/relay models)
    """
    provider = str(cfg.get("provider") or "").strip()
    endpoint = normalize_base_url(cfg.get("base_url"))
    model = str(cfg.get("model") or "").strip()

    ui_daily = ui_billing.get("daily_budget_cny") if isinstance(ui_billing, Mapping) else None
    daily_budget_cny = str(getattr(settings, "private_llm_daily_budget_cny", "100"))
    if isinstance(ui_daily, str) and ui_daily.strip():
        daily_budget_cny = ui_daily.strip()
    if override and isinstance(override.daily_budget_cny, str) and override.daily_budget_cny.strip():
        daily_budget_cny = override.daily_budget_cny.strip()

    # Layer 1: authenticated owner probe draft
    if override is not None:
        if override.billing_mode == "token_only":
            return ResolvedModelBilling("token_only", "draft", None, None, daily_budget_cny)
        if override.input_cny_per_million is not None or override.output_cny_per_million is not None:
            return ResolvedModelBilling(
                "metered",
                "draft",
                override.input_cny_per_million,
                override.output_cny_per_million,
                daily_budget_cny,
            )

    # Layer 2: UI AppSetting('llm_billing')
    ui_models = ui_billing.get("models") if isinstance(ui_billing, Mapping) else None
    ui_matches = _match_price_entries(ui_models, provider, endpoint, model)
    if len(ui_matches) == 1:
        entry = ui_matches[0]
        if entry.get("billing_mode") == "token_only":
            return ResolvedModelBilling("token_only", "ui", None, None, daily_budget_cny)
        return ResolvedModelBilling(
            "metered",
            "ui",
            entry.get("input_cny_per_million"),
            entry.get("output_cny_per_million"),
            daily_budget_cny,
        )

    # Layer 3: .env PRIVATE_LLM_PRICES
    env_matches = _match_price_entries(getattr(settings, "private_llm_prices", []), provider, endpoint, model)
    if len(env_matches) == 1:
        entry = env_matches[0]
        return ResolvedModelBilling(
            "metered",
            "env",
            entry.get("input_cny_per_million"),
            entry.get("output_cny_per_million"),
            daily_budget_cny,
        )
    if len(env_matches) > 1:
        return ResolvedModelBilling("metered", "missing", None, None, daily_budget_cny)

    # Layer 4: Built-in official provider preset catalog
    preset_price = find_preset_price(provider, endpoint, model)
    if preset_price is not None:
        return ResolvedModelBilling(
            "metered",
            "preset",
            preset_price["input_cny_per_million"],
            preset_price["output_cny_per_million"],
            daily_budget_cny,
        )

    # Layer 5: Smooth token-only fallback so new models / custom relays are never blocked by missing pricing
    return ResolvedModelBilling("token_only", "auto_token_only", None, None, daily_budget_cny)

