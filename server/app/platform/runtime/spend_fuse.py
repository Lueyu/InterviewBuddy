"""PG-backed site-wide daily spend fuse (¥40/day cloud default) and Plan B 1-repo/day relay cap."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import math
import os
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.app_setting import AppSetting
from app.models.private_model import PrivateModelCall
from app.platform.runtime.profile import get_profile_defaults

CHINA_TZ = timezone(timedelta(hours=8))
NANO_CNY = 1_000_000_000
SPEND_FUSE_SETTING_KEY = "spend_fuse"
_UNSET: Any = object()


class SpendFuseTrippedError(RuntimeError):
    """Raised when daily site-wide spend exceeds the configured spend fuse."""

    code = "DAILY_BUDGET_EXHAUSTED"
    status_code = 429

    def __init__(self, status: SpendFuseStatus, *, operation: str = "operation") -> None:
        self.status = status
        self.operation = operation
        self.message = (
            f"今日平台消费熔断已触发（已用 ¥{status.spent_cny:.2f}"
            + (f" / 上限 ¥{status.daily_limit_cny:.2f}" if status.daily_limit_cny is not None else "")
            + "），已暂停非核心高耗费能力，请明日北京时间 00:00 后重试。"
        )
        super().__init__(self.message)

    def to_detail(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "operation": self.operation,
            "spent_cny": self.status.spent_cny,
            "daily_limit_cny": self.status.daily_limit_cny,
            "day": self.status.day,
        }


class PlanBRepoLimitError(RuntimeError):
    """Raised when a user exceeds the cloud Plan B relay daily repo limit."""

    code = "PLAN_B_DAILY_REPO_LIMIT_EXCEEDED"
    status_code = 429

    def __init__(self, status: PlanBRelayStatus) -> None:
        self.status = status
        self.message = (
            f"云端代码片段中转（方案 B）每日上限为 {status.daily_limit} 个仓库，"
            "今日额度已用完；请在本地设备配置自己的模型 Key（方案 A/C）以解除限制。"
        )
        super().__init__(self.message)

    def to_detail(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "used_repos": self.status.used_repos,
            "daily_limit": self.status.daily_limit,
            "day": self.status.day,
        }


@dataclass(frozen=True)
class SpendFuseStatus:
    tripped: bool
    spent_cny: float
    daily_limit_cny: float | None
    day: str
    reason: str | None = None
    degraded_features: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "tripped": self.tripped,
            "spent_cny": self.spent_cny,
            "daily_limit_cny": self.daily_limit_cny,
            "day": self.day,
            "reason": self.reason,
            "degraded_features": list(self.degraded_features),
        }


@dataclass(frozen=True)
class PlanBRelayStatus:
    allowed: bool
    used_repos: int
    daily_limit: int | None
    repos: tuple[str, ...]
    day: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "used_repos": self.used_repos,
            "daily_limit": self.daily_limit,
            "repos": list(self.repos),
            "day": self.day,
        }


def _today_china(now: datetime | None = None) -> str:
    ref = now or datetime.now(CHINA_TZ)
    return ref.astimezone(CHINA_TZ).date().isoformat()


def _parse_optional_limit(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.0
    return val if math.isfinite(val) and val >= 0 else 0.0


def spend_total_cny(raw_nano: object) -> float | None:
    """PostgreSQL SUM(bigint) returns Decimal. Only whole, nonnegative nano-CNY are valid."""
    if isinstance(raw_nano, bool) or not isinstance(raw_nano, (Decimal, int, float)):
        return None
    try:
        if not math.isfinite(raw_nano) or raw_nano < 0 or raw_nano != int(raw_nano):
            return None
        return round(int(raw_nano) / NANO_CNY, 6)
    except (OverflowError, ValueError):
        return None


async def get_spend_fuse_status(
    session: AsyncSession | None,
    *,
    daily_limit_cny: float | None = _UNSET,
    now: datetime | None = None,
) -> SpendFuseStatus:
    """Billing & monetary spend fuse are disabled — always return an untripped status."""
    ref_dt = (now or datetime.now(CHINA_TZ)).astimezone(CHINA_TZ)
    day_str = ref_dt.date().isoformat()
    return SpendFuseStatus(
        tripped=False,
        spent_cny=0.0,
        daily_limit_cny=None,
        day=day_str,
        reason=None,
        degraded_features=(),
    )


async def is_spend_fuse_tripped(session: AsyncSession | None) -> bool:
    status = await get_spend_fuse_status(session)
    return status.tripped


async def require_spend_fuse_clear(session: AsyncSession | None, *, operation: str = "tts") -> SpendFuseStatus:
    status = await get_spend_fuse_status(session)
    if status.tripped:
        raise SpendFuseTrippedError(status, operation=operation)
    return status


def _plan_b_setting_key(account_id: int | None, workspace_id: int, day_str: str) -> str:
    subject = f"a{account_id}" if account_id is not None else f"w{workspace_id}"
    return f"plan_b:{subject}:{day_str}"[:64]


async def get_plan_b_relay_status(
    session: AsyncSession,
    *,
    account_id: int | None,
    workspace_id: int,
    now: datetime | None = None,
) -> PlanBRelayStatus:
    day_str = _today_china(now)
    limit = get_profile_defaults().device_relay_repo_daily_limit
    key = _plan_b_setting_key(account_id, workspace_id, day_str)
    row = await session.get(AppSetting, key)
    repos = tuple(str(r) for r in (row.value.get("repos") or []) if r) if row and isinstance(row.value, dict) else ()
    fuse = await get_spend_fuse_status(session, now=now)
    allowed = (not fuse.tripped) and (limit is None or len(repos) < limit)
    return PlanBRelayStatus(allowed=allowed, used_repos=len(repos), daily_limit=limit, repos=repos, day=day_str)


async def consume_plan_b_relay_quota(
    session: AsyncSession,
    *,
    account_id: int | None,
    workspace_id: int,
    repo_key: str,
    now: datetime | None = None,
) -> PlanBRelayStatus:
    """Enforce and record Plan B daily distinct-repo relay allowance (1 repo/day in cloud)."""
    fuse = await require_spend_fuse_clear(session, operation="plan_b_relay")
    del fuse
    day_str = _today_china(now)
    norm_repo = repo_key.strip().lower()[:300]
    if not norm_repo:
        raise ValueError("repo_key must not be empty")

    limit = get_profile_defaults().device_relay_repo_daily_limit
    key = _plan_b_setting_key(account_id, workspace_id, day_str)
    lock_id = int.from_bytes(hashlib.blake2b(key.encode("utf-8"), digest_size=8).digest(), signed=True)
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_id})

    row = await session.get(AppSetting, key)
    repos: list[str] = (
        [str(r) for r in (row.value.get("repos") or []) if r]
        if row is not None and isinstance(row.value, dict)
        else []
    )
    if norm_repo not in repos:
        if limit is not None and len(repos) >= limit:
            status = PlanBRelayStatus(
                allowed=False, used_repos=len(repos), daily_limit=limit, repos=tuple(repos), day=day_str
            )
            raise PlanBRepoLimitError(status)
        repos.append(norm_repo)
        if row is None:
            session.add(AppSetting(key=key, value={"day": day_str, "repos": repos}))
        else:
            row.value = {"day": day_str, "repos": repos}
        await session.flush()

    return PlanBRelayStatus(
        allowed=True,
        used_repos=len(repos),
        daily_limit=limit,
        repos=tuple(repos),
        day=day_str,
    )


__all__ = [
    "CHINA_TZ",
    "PlanBRelayStatus",
    "PlanBRepoLimitError",
    "SPEND_FUSE_SETTING_KEY",
    "SpendFuseStatus",
    "SpendFuseTrippedError",
    "consume_plan_b_relay_quota",
    "get_plan_b_relay_status",
    "get_spend_fuse_status",
    "is_spend_fuse_tripped",
    "require_spend_fuse_clear",
]
