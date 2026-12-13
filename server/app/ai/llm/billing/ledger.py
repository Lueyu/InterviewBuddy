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

            from app.models.auth import AuthAccount
            from app.models.workspace import Workspace

            ws_row = (
                await db.execute(
                    select(Workspace.owner_account_id, Workspace.is_eval).where(Workspace.id == scope.workspace_id)
                )
            ).one_or_none()
            ws_is_eval = bool(ws_row[1]) if ws_row is not None else False
            ws_owner_account_id = ws_row[0] if ws_row is not None else None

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

            # Monetary billing & daily price/budget enforcement are disabled: record pure token usage only.
            db.add(
                PrivateModelCall(
                    id=call_id,
                    workspace_id=scope.workspace_id,
                    account_id=eff_account_id,
                    operation=scope.operation,
                    day=day,
                    provider=str(cfg.get("provider") or "custom"),
                    endpoint=endpoint or str(cfg.get("base_url") or ""),
                    model=str(cfg.get("model") or ""),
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
    except SQLAlchemyError:
        raise BudgetPolicyError("BILLING_UNAVAILABLE", status=503, context=model_ctx) from None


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
                call.settled_at = _pkg().now()
            result_charge = Charge(
                call.id,
                call.state,
                None,
                0,
                billing_mode="token_only",
                cache_savings_nano_cny=0,
            )
    except SQLAlchemyError:
        raise BudgetPolicyError("BILLING_UNAVAILABLE", status=503, phase="settlement", call_id=call_id) from None
    return result_charge
