"""私有模型预算预留（reserve）与幂等原子结算（settle）账本（E2）。"""
from __future__ import annotations

from app.ai.llm.presets import find_eval_reference_price, normalize_base_url
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
import os
import sys
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.ai.llm.billing.pricing import (
    BILLING_SETTING_KEY,
    CHINA,
    BillingOverride,
    BillingScope,
    BudgetPolicyError,
    Charge,
    cost,
    cost_with_cache,
    messages_input_ceiling,
    money,
    resolve_model_billing,
    usage_tokens,
)
from app.models.app_setting import AppSetting
from app.models.private_model import PrivateModelCall
from app.platform.runtime.recovery_control import RecoveryBlocked, require_normal

def _pkg():
    return sys.modules[__package__]

async def _load_ui_billing(db) -> dict[str, Any] | None:
    row = await db.get(AppSetting, BILLING_SETTING_KEY)
    return row.value if row and isinstance(row.value, dict) else None


async def billing_today_spent_cny(db) -> float:
    from app.platform.runtime.spend_fuse import spend_total_cny

    day = _pkg().now().astimezone(CHINA).date()
    spent = await db.scalar(
        select(func.coalesce(func.sum(PrivateModelCall.charged_nano_cny), 0)).where(
            PrivateModelCall.day == day,
            PrivateModelCall.is_eval.is_(False),
        )
    )
    total = spend_total_cny(spent)
    if total is None:
        raise BudgetPolicyError("BILLING_UNAVAILABLE", status=503)
    return total


async def _lock(db):
    await db.execute(text("SELECT pg_advisory_xact_lock(2026112802)"))


async def reserve(
    scope: BillingScope | None,
    cfg: dict,
    messages: Sequence[Mapping[str, Any]],
    max_tokens: int,
    *,
    tools: Sequence[Mapping[str, Any]] | None = None,
    billing_override: BillingOverride | None = None,
) -> str:
    # Check before config errors too; recheck under the admission lock for workers.
    try:
        await require_normal()
    except RecoveryBlocked:
        raise BudgetPolicyError("RECOVERY_QUARANTINED", status=503) from None
    endpoint = normalize_base_url(cfg.get("base_url"))
    model_ctx = {
        "provider": str(cfg.get("provider") or "").strip() or None,
        "base_url": endpoint or None,
        "model": str(cfg.get("model") or "").strip() or None,
    }
    if (
        not isinstance(scope, BillingScope)
        or type(scope.workspace_id) is not int
        or not 0 < scope.workspace_id < 2**31
        or not isinstance(scope.operation, str)
        or not 0 < len(scope.operation) <= 160
    ):
        raise BudgetPolicyError("BILLING_SCOPE_REQUIRED", status=503, context=model_ctx)
    if type(max_tokens) is not int or not 0 < max_tokens <= 32000:
        raise BudgetPolicyError("OUTPUT_LIMIT_REQUIRED", status=503, context=model_ctx)
    input_ceiling = messages_input_ceiling(
        messages,
        tools=tools,
        provider=cfg.get("provider"),
        model=cfg.get("model"),
    )
    settings = _pkg().get_settings()
    clock = _pkg().now()
    day = clock.astimezone(CHINA).date()
    call_id = str(uuid4())
    try:
        async with _pkg().SessionLocal.begin() as db:
            await _lock(db)
            try:
                await require_normal(db)
            except RecoveryBlocked:
                raise BudgetPolicyError("RECOVERY_QUARANTINED", status=503, context=model_ctx) from None

            ui_billing = await _load_ui_billing(db)
            resolved = resolve_model_billing(cfg, settings, ui_billing=ui_billing, override=billing_override)

            from app.models.auth import AuthAccount
            from app.models.workspace import Workspace

            ws_row = (
                await db.execute(
                    select(Workspace.owner_account_id, Workspace.is_eval).where(Workspace.id == scope.workspace_id)
                )
            ).one_or_none()
            ws_is_eval = bool(ws_row[1]) if ws_row is not None else False
            ws_owner_account_id = ws_row[0] if ws_row is not None else None

            effective_billing_mode = resolved.billing_mode
            effective_input_price = resolved.input_cny_per_million
            effective_output_price = resolved.output_cny_per_million
            effective_daily_budget_cny = resolved.daily_budget_cny

            if cfg.get("source") == "byok":
                effective_billing_mode = "token_only"
            elif ws_is_eval:
                eval_budget = (os.environ.get("EVAL_DAILY_BUDGET_CNY") or "300").strip() or "300"
                if not (billing_override and isinstance(billing_override.daily_budget_cny, str) and billing_override.daily_budget_cny.strip()):
                    effective_daily_budget_cny = eval_budget
                if resolved.price_source in {"missing", "auto_token_only"}:
                    eval_ref = find_eval_reference_price(cfg.get("model"), fallback=True)
                    effective_billing_mode = "metered"
                    effective_input_price = eval_ref["input_cny_per_million"]
                    effective_output_price = eval_ref["output_cny_per_million"]
            elif resolved.price_source == "missing" or effective_billing_mode == "token_only":
                raise BudgetPolicyError("MODEL_PRICE_REQUIRED", status=503, context=model_ctx)

            eff_account_id: int | None = (
                scope.account_id
                if type(scope.account_id) is int
                else (cfg.get("account_id") if type(cfg.get("account_id")) is int else None)
            )
            if eff_account_id is None:
                eff_account_id = ws_owner_account_id
                if eff_account_id is None:
                    eff_account_id = await db.scalar(
                        select(AuthAccount.id).where(AuthAccount.workspace_id == scope.workspace_id)
                    )

            if effective_billing_mode == "token_only":
                db.add(
                    PrivateModelCall(
                        id=call_id,
                        workspace_id=scope.workspace_id,
                        account_id=eff_account_id,
                        operation=scope.operation,
                        day=day,
                        provider=cfg["provider"],
                        endpoint=endpoint,
                        model=cfg["model"],
                        input_price_nano_per_million=0,
                        output_price_nano_per_million=0,
                        daily_limit_nano_cny=0,
                        input_ceiling=input_ceiling,
                        max_tokens=max_tokens,
                        reserved_nano_cny=0,
                        charged_nano_cny=0,
                        state="RESERVED",
                        billing_mode="token_only",
                        is_eval=ws_is_eval,
                    )
                )
                return call_id

            input_price = money(effective_input_price)
            output_price = money(effective_output_price)
            daily_limit = money(effective_daily_budget_cny)
            if daily_limit <= 0:
                raise BudgetPolicyError("DAILY_BUDGET_REQUIRED", status=503, context=model_ctx)
            reserved = cost(input_ceiling, max_tokens, input_price, output_price)

            reset = datetime.combine(day + timedelta(days=1), datetime.min.time(), CHINA)
            retry_after = max(1, int((reset - clock).total_seconds()) + 1)
            spent = await db.scalar(
                select(func.coalesce(func.sum(PrivateModelCall.charged_nano_cny), 0)).where(
                    PrivateModelCall.day == day,
                    PrivateModelCall.is_eval.is_(ws_is_eval),
                )
            )
            if not ws_is_eval:
                from app.platform.runtime.spend_fuse import get_spend_fuse_status
                fuse = await get_spend_fuse_status(db)
                if fuse.reason == "billing_unavailable":
                    raise BudgetPolicyError("BILLING_UNAVAILABLE", status=503, context=model_ctx)
                if fuse.tripped or (fuse.daily_limit_cny is not None and
                        spent + reserved > money(str(fuse.daily_limit_cny))):
                    raise BudgetPolicyError("DAILY_BUDGET_EXHAUSTED", retry_after=retry_after, context=model_ctx)
            if spent + reserved > daily_limit:
                raise BudgetPolicyError(
                    "DAILY_BUDGET_EXHAUSTED",
                    retry_after=retry_after,
                    context={**model_ctx, "daily_budget_cny": effective_daily_budget_cny},
                )
            if cfg.get("source") == "shared" and cfg.get("daily_limit_cny"):
                ws_daily_limit = money(str(cfg["daily_limit_cny"]))
                if ws_daily_limit <= 0:
                    raise BudgetPolicyError("DAILY_BUDGET_REQUIRED", status=503, context=model_ctx)
                tenant_scope_clause = (
                    PrivateModelCall.account_id == eff_account_id
                    if eff_account_id is not None
                    else PrivateModelCall.workspace_id == scope.workspace_id
                )
                ws_spent = await db.scalar(
                    select(func.coalesce(func.sum(PrivateModelCall.charged_nano_cny), 0)).where(
                        PrivateModelCall.day == day,
                        PrivateModelCall.is_eval.is_(ws_is_eval),
                        tenant_scope_clause,
                    )
                )
                if ws_spent + reserved > ws_daily_limit:
                    raise BudgetPolicyError(
                        "DAILY_BUDGET_EXHAUSTED",
                        retry_after=retry_after,
                        context={**model_ctx, "daily_budget_cny": str(cfg["daily_limit_cny"])},
                    )
            db.add(
                PrivateModelCall(
                    id=call_id,
                    workspace_id=scope.workspace_id,
                    account_id=eff_account_id,
                    operation=scope.operation,
                    day=day,
                    provider=cfg["provider"],
                    endpoint=endpoint,
                    model=cfg["model"],
                    input_price_nano_per_million=input_price,
                    output_price_nano_per_million=output_price,
                    daily_limit_nano_cny=daily_limit,
                    input_ceiling=input_ceiling,
                    max_tokens=max_tokens,
                    reserved_nano_cny=reserved,
                    charged_nano_cny=reserved,
                    state="RESERVED",
                    billing_mode="metered",
                    is_eval=ws_is_eval,
                )
            )
    except SQLAlchemyError:
        raise BudgetPolicyError("BILLING_UNAVAILABLE", status=503, context=model_ctx) from None
    return call_id


async def settle(
    call_id: str,
    usage,
    *,
    has_output: bool = True,
    rejected_before_execution: bool = False,
) -> Charge:
    """The first settlement wins. Ambiguous missing/invalid usage retains the reserve;
    explicit pre-execution schema parameter rejection settles at zero actual tokens."""
    overrun_event: dict[str, Any] | None = None
    try:
        async with _pkg().SessionLocal.begin() as db:
            call = await db.get(PrivateModelCall, call_id)
            if call is not None:
                await _lock(db)
                call = await db.get(PrivateModelCall, call_id, with_for_update=True, populate_existing=True)
            if call is None:
                raise BudgetPolicyError("BILLING_CALL_MISSING", status=503, phase="settlement", call_id=call_id)
            mode = getattr(call, "billing_mode", "metered") or "metered"
            savings_nano = 0
            if call.state == "RESERVED":
                tokens = usage_tokens(usage, has_output=has_output)
                if mode == "token_only":
                    if tokens is not None:
                        call.prompt_tokens, call.completion_tokens = tokens
                        call.state = "SETTLED"
                    elif rejected_before_execution and not has_output and usage is None:
                        call.prompt_tokens, call.completion_tokens = 0, 0
                        call.state = "SETTLED"
                    else:
                        call.state = "UNKNOWN"
                    call.actual_nano_cny = None
                    call.charged_nano_cny = 0
                elif tokens is not None:
                    call.prompt_tokens, call.completion_tokens = tokens
                    cached_tok = usage.get("cached_tokens", 0) if isinstance(usage, dict) else 0
                    created_tok = usage.get("cache_creation_tokens", 0) if isinstance(usage, dict) else 0
                    if type(cached_tok) is not int or cached_tok < 0:
                        cached_tok = 0
                    if type(created_tok) is not int or created_tok < 0:
                        created_tok = 0
                    actual_cost, savings_nano = cost_with_cache(
                        *tokens,
                        call.input_price_nano_per_million,
                        call.output_price_nano_per_million,
                        cached_tokens=cached_tok,
                        cache_creation_tokens=created_tok,
                        provider=call.provider,
                        model=call.model,
                    )
                    call.actual_nano_cny = actual_cost
                    call.charged_nano_cny = actual_cost
                    call.state = "SETTLED"
                    if call.actual_nano_cny > call.reserved_nano_cny:
                        ratio = (
                            round(call.actual_nano_cny / call.reserved_nano_cny, 3)
                            if call.reserved_nano_cny > 0
                            else None
                        )
                        overrun_event = {
                            "workspace_id": call.workspace_id,
                            "call_id": call.id,
                            "operation": call.operation,
                            "provider": call.provider,
                            "base_url": call.endpoint,
                            "model": call.model,
                            "input_ceiling": call.input_ceiling,
                            "max_tokens": call.max_tokens,
                            "prompt_tokens": tokens[0],
                            "completion_tokens": tokens[1],
                            "reserved_nano_cny": call.reserved_nano_cny,
                            "actual_nano_cny": call.actual_nano_cny,
                            "overrun_ratio": ratio,
                        }
                elif rejected_before_execution and not has_output and usage is None:
                    call.prompt_tokens, call.completion_tokens = 0, 0
                    call.actual_nano_cny = 0
                    call.charged_nano_cny = 0
                    call.state = "SETTLED"
                else:
                    call.state = "UNKNOWN"
                call.settled_at = _pkg().now()
            result_charge = Charge(
                call.id,
                call.state,
                call.actual_nano_cny,
                call.charged_nano_cny,
                billing_mode=mode,
                cache_savings_nano_cny=savings_nano,
            )
    except SQLAlchemyError:
        # The committed reservation survives even if settlement is unavailable.
        raise BudgetPolicyError("BILLING_UNAVAILABLE", status=503, phase="settlement", call_id=call_id) from None

    if overrun_event is not None:
        try:
            from app.ai.telemetry.http_middleware import current_correlation_id
            from app.ai.telemetry.diagnostics import record_diagnostic

            await record_diagnostic(
                category="billing_overrun",
                outcome="overrun",
                severity="warning",
                correlation_id=current_correlation_id(),
                workspace_id=overrun_event["workspace_id"],
                source_task_id=overrun_event["call_id"],
                error_code="BILLING_OVERRUN",
                provider=overrun_event["provider"],
                model=overrun_event["model"],
                base_url=overrun_event["base_url"],
                summary={
                    "operation": overrun_event["operation"],
                    "reserved_nano_cny": overrun_event["reserved_nano_cny"],
                    "actual_nano_cny": overrun_event["actual_nano_cny"],
                    "overrun_ratio": overrun_event["overrun_ratio"],
                    "prompt_tokens": overrun_event["prompt_tokens"],
                    "completion_tokens": overrun_event["completion_tokens"],
                    "input_ceiling": overrun_event["input_ceiling"],
                    "max_tokens": overrun_event["max_tokens"],
                },
                repro_payload={"billing_overrun": overrun_event},
            )
        except Exception:
            pass
    return result_charge
