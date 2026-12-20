"""Unified PostgreSQL FOR UPDATE SKIP LOCKED durable job queue and fencing primitives (F2).

Layer contract: belongs strictly to ``app.platform.runtime`` and never imports
``app.ai``, ``app.domains``, ``app.api``, or ``app.entrypoints``.

Design summary:
- Row claiming uses ``SELECT ... FOR UPDATE SKIP LOCKED`` so concurrent workers
  never block on or double-claim the same row.
- Cross-process concurrency caps (``worker_max_concurrency``, default 1 for 2C2G
  cost safety, configurable to N > 1 for multi-worker parallelism; plus optional
  ``worker_workspace_max_concurrency``) are enforced via a sub-millisecond
  transaction-scoped admission check during claim ONLY — never during provider
  execution, heartbeat, completion, failure, release, or run control.
- Monotonic integer ``fencing_token`` (+ ``lease_owner`` + ``lease_expires_at``)
  and opaque UUID ``lease_token`` (+ ``lease_until``) leases share unified
  expiry, ownership CAS, heartbeat renewal, voluntary release, and revocation
  semantics across assessment, project, and podcast queues.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings

# Dedicated advisory lock namespace for claim admission (strictly disjoint from
# project_jobs.enqueue's per-project `(20261117, project.id)` lock namespace).
ADMISSION_LOCK_NAMESPACE = 20261220
POOL_KEY_LLM_WORKERS = 0
POOL_KEY_PODCAST_WORKERS = 1


def utcnow() -> datetime:
    """Canonical UTC timestamp for durable lease calculations."""
    return datetime.now(timezone.utc)


def to_timedelta(lease_seconds: float | timedelta) -> timedelta:
    """Normalize a lease duration expressed in seconds or timedelta."""
    delta = lease_seconds if isinstance(lease_seconds, timedelta) else timedelta(seconds=float(lease_seconds))
    if delta.total_seconds() <= 0:
        raise ValueError("lease_seconds must be positive")
    return delta


def compute_lease_expiry(at: datetime, lease_seconds: float | timedelta) -> datetime:
    """Compute lease expiration timestamp from a reference clock and duration."""
    return at + to_timedelta(lease_seconds)


@dataclass(frozen=True)
class PoolSlotSpec:
    """Declarative descriptor for one table participating in a shared concurrency pool."""

    status_col: Any
    active_statuses: tuple[Any, ...]
    lease_expires_col: Any
    workspace_col: Any | None = None
    lease_owner_col: Any | None = None
    join_target: Any | None = None
    join_on: Any | None = None


@dataclass(frozen=True)
class ConcurrencyPolicy:
    """Effective global and per-workspace concurrency caps for a claim transaction."""

    max_concurrency: int = 1
    workspace_max_concurrency: int = 0
    admission_lock_namespace: int = ADMISSION_LOCK_NAMESPACE
    admission_lock_key: int = POOL_KEY_LLM_WORKERS


@dataclass(frozen=True)
class AdmissionDecision:
    """Result of the short transaction-scoped concurrency admission check."""

    admitted: bool
    active_count: int
    saturated_workspaces: frozenset[int] = frozenset()


def resolve_concurrency_policy(
    *,
    max_concurrency: int | None = None,
    workspace_max_concurrency: int | None = None,
    pool_key: int = POOL_KEY_LLM_WORKERS,
) -> ConcurrencyPolicy:
    """Resolve effective concurrency policy from runtime settings with optional explicit override."""
    settings = get_settings()
    resolved_max = settings.worker_max_concurrency if max_concurrency is None else int(max_concurrency)
    resolved_ws = (
        settings.worker_workspace_max_concurrency
        if workspace_max_concurrency is None
        else int(workspace_max_concurrency)
    )
    if resolved_max < 1:
        raise ValueError("max_concurrency must be >= 1")
    if resolved_ws < 0:
        raise ValueError("workspace_max_concurrency must be >= 0")
    return ConcurrencyPolicy(
        max_concurrency=resolved_max,
        workspace_max_concurrency=resolved_ws,
        admission_lock_key=pool_key,
    )


def _live_lease_predicate(spec: PoolSlotSpec, now_expr: Any) -> Any:
    clauses = [
        spec.status_col.in_(spec.active_statuses),
        spec.lease_expires_col.is_not(None),
        spec.lease_expires_col > now_expr,
    ]
    if spec.lease_owner_col is not None:
        clauses.append(spec.lease_owner_col.is_not(None))
    return and_(*clauses)


async def acquire_claim_admission(
    session: AsyncSession,
    pool: Sequence[PoolSlotSpec],
    *,
    at: datetime | None = None,
    policy: ConcurrencyPolicy | None = None,
) -> AdmissionDecision:
    """Atomically verify global & per-workspace live lease capacity inside a short claim tx.

    Takes a brief transaction-scoped advisory mutex ONLY for the sub-millisecond
    admission + ``FOR UPDATE SKIP LOCKED`` claim transaction so concurrent workers
    cannot race past ``max_concurrency`` under MVCC ``READ COMMITTED``. Heartbeats,
    completions, failures, and provider RPCs never hold this lock.
    """
    eff_policy = policy or resolve_concurrency_policy()
    now_expr = func.clock_timestamp() if at is None else at

    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :key)"),
        {"ns": eff_policy.admission_lock_namespace, "key": eff_policy.admission_lock_key},
    )

    total_active = 0
    for spec in pool:
        stmt = select(func.count()).where(_live_lease_predicate(spec, now_expr))
        total_active += int((await session.scalar(stmt)) or 0)
        if total_active >= eff_policy.max_concurrency:
            return AdmissionDecision(admitted=False, active_count=total_active)

    if eff_policy.workspace_max_concurrency <= 0:
        return AdmissionDecision(admitted=True, active_count=total_active)

    ws_counts: dict[int, int] = {}
    for spec in pool:
        if spec.workspace_col is None:
            continue
        stmt = (
            select(spec.workspace_col, func.count())
            .select_from(spec.status_col.class_)
            .where(_live_lease_predicate(spec, now_expr))
        )
        if spec.join_target is not None:
            stmt = stmt.join(spec.join_target, spec.join_on) if spec.join_on is not None else stmt.join(spec.join_target)
        rows = (await session.execute(stmt.group_by(spec.workspace_col))).all()
        for ws_id, cnt in rows:
            if ws_id is not None:
                ws_counts[int(ws_id)] = ws_counts.get(int(ws_id), 0) + int(cnt)

    saturated = frozenset(
        ws_id for ws_id, cnt in ws_counts.items() if cnt >= eff_policy.workspace_max_concurrency
    )
    return AdmissionDecision(admitted=True, active_count=total_active, saturated_workspaces=saturated)


def skip_locked_candidates(stmt: Any, *lock_targets: Any) -> Any:
    """Attach PostgreSQL ``FOR UPDATE [OF ...] SKIP LOCKED`` to a candidate query."""
    if lock_targets:
        return stmt.with_for_update(of=lock_targets, skip_locked=True)
    return stmt.with_for_update(skip_locked=True)


def claimable_step_predicate(
    status_col: Any,
    next_retry_col: Any,
    lease_expires_col: Any,
    *,
    at: datetime,
    queued_status: str = "QUEUED",
    retry_wait_status: str = "RETRY_WAIT",
    running_status: str = "RUNNING",
) -> Any:
    """SQL predicate selecting only immediately claimable queued, due-retry, or stale-running rows."""
    return or_(
        status_col == queued_status,
        and_(
            status_col == retry_wait_status,
            or_(next_retry_col.is_(None), next_retry_col <= at),
        ),
        and_(
            status_col == running_status,
            or_(lease_expires_col.is_(None), lease_expires_col <= at),
        ),
    )


def is_lease_expired(lease_expires_at: datetime | None, at: datetime) -> bool:
    """Return True when a lease is absent or expired at ``at``."""
    return lease_expires_at is None or lease_expires_at <= at


def is_fenced_lease_owned(
    row: Any,
    *,
    owner: str,
    fencing_token: int,
    at: datetime,
    running_status: str = "RUNNING",
) -> bool:
    """Verify live ownership using (status, lease_owner, monotonic fencing_token, lease_expires_at)."""
    return bool(
        row is not None
        and row.status == running_status
        and row.lease_owner == owner
        and row.fencing_token == fencing_token
        and not is_lease_expired(row.lease_expires_at, at)
    )


def grant_fenced_lease(
    row: Any,
    *,
    owner: str,
    lease_seconds: float | timedelta,
    at: datetime,
    running_status: str = "RUNNING",
) -> int:
    """Grant a fresh fenced lease, monotonically incrementing attempt_count and fencing_token."""
    row.attempt_count = int(row.attempt_count or 0) + 1
    row.fencing_token = int(row.fencing_token or 0) + 1
    row.status = running_status
    row.lease_owner = owner
    row.lease_expires_at = compute_lease_expiry(at, lease_seconds)
    row.next_retry_at = None
    row.updated_at = at
    return row.fencing_token


def renew_fenced_lease(
    row: Any,
    *,
    owner: str,
    fencing_token: int,
    lease_seconds: float | timedelta,
    at: datetime,
    running_status: str = "RUNNING",
) -> bool:
    """Renew an owned fenced lease without bumping updated_at (liveness != progress)."""
    if not is_fenced_lease_owned(
        row, owner=owner, fencing_token=fencing_token, at=at, running_status=running_status
    ):
        return False
    row.lease_expires_at = compute_lease_expiry(at, lease_seconds)
    return True


def release_fenced_lease(
    row: Any,
    *,
    owner: str,
    fencing_token: int,
    at: datetime,
    queued_status: str = "QUEUED",
    running_status: str = "RUNNING",
) -> bool:
    """Voluntarily release a pre-dispatch lease back to QUEUED and fence the old token."""
    if not is_fenced_lease_owned(
        row, owner=owner, fencing_token=fencing_token, at=at, running_status=running_status
    ):
        return False
    row.status = queued_status
    row.lease_owner = None
    row.lease_expires_at = None
    row.next_retry_at = None
    row.attempt_count = max(0, int(row.attempt_count or 0) - 1)
    row.fencing_token = int(row.fencing_token or 0) + 1
    row.updated_at = at
    return True


def revoke_fenced_lease(
    row: Any,
    *,
    status: str,
    at: datetime,
    bump_fencing: bool = True,
    clear_next_retry: bool = True,
) -> int:
    """Transition a row out of active leasing (cancel/pause/resume/stale-block) and fence stale owners."""
    row.status = status
    row.lease_owner = None
    row.lease_expires_at = None
    if clear_next_retry:
        row.next_retry_at = None
    if bump_fencing:
        row.fencing_token = int(row.fencing_token or 0) + 1
    row.updated_at = at
    return int(row.fencing_token or 0)


def clear_fenced_lease(row: Any, *, status: str, at: datetime) -> None:
    """Clear lease ownership on verified terminal completion/failure under row lock."""
    row.status = status
    row.lease_owner = None
    row.lease_expires_at = None
    row.updated_at = at


# ---------------------------------------------------------------------------
# Opaque-token SQL CAS lease helpers (shared by UUID-fenced queues e.g. podcast)
# ---------------------------------------------------------------------------


def token_lease_predicate(
    model: Any,
    *,
    row_id: int,
    workspace_id: int,
    expected_status: Any,
    token: UUID,
    at: datetime | None = None,
) -> Any:
    """SQLAlchemy WHERE predicate verifying live ownership of a UUID-token lease."""
    now_expr = func.clock_timestamp() if at is None else at
    return (
        (model.id == row_id)
        & (model.workspace_id == workspace_id)
        & (model.status == expected_status)
        & (model.lease_token == token)
        & (model.lease_until > now_expr)
    )


async def claim_token_lease(
    session: AsyncSession,
    model: Any,
    *,
    row_id: int,
    token: UUID,
    lease_seconds: float | timedelta,
    at: datetime | None = None,
) -> None:
    """Persist a fresh UUID fencing token and lease expiration on an already-locked row."""
    delta = to_timedelta(lease_seconds)
    expiry = (func.clock_timestamp() + delta) if at is None else (at + delta)
    await session.execute(
        update(model)
        .where(model.id == row_id)
        .values(lease_token=token, lease_until=expiry)
    )


async def renew_token_lease(
    session: AsyncSession,
    model: Any,
    *,
    workspace_id: int,
    expected_status: Any,
    token: UUID,
    lease_seconds: float | timedelta,
    at: datetime | None = None,
) -> int:
    """Atomically extend all rows owned by a live UUID batch/single lease token."""
    delta = to_timedelta(lease_seconds)
    now_expr = func.clock_timestamp() if at is None else at
    expiry = (func.clock_timestamp() + delta) if at is None else (at + delta)
    result = await session.execute(
        update(model)
        .where(
            model.workspace_id == workspace_id,
            model.status == expected_status,
            model.lease_token == token,
            model.lease_until > now_expr,
        )
        .values(lease_until=expiry)
    )
    return int(result.rowcount or 0)


async def cas_finish_token_lease(
    session: AsyncSession,
    model: Any,
    *,
    predicate: Any,
    values: dict[str, Any],
    returning_col: Any | None = None,
) -> Any:
    """Atomically apply terminal state and clear lease token only while fencing predicate holds."""
    stmt = (
        update(model)
        .where(predicate)
        .values(lease_token=None, lease_until=None, **values)
    )
    if returning_col is not None:
        return await session.scalar(stmt.returning(returning_col))
    result = await session.execute(stmt)
    return int(result.rowcount or 0)


async def release_token_lease(
    session: AsyncSession,
    model: Any,
    *,
    row_id: int,
    token: UUID,
) -> int:
    """Voluntarily release a UUID-token lease if still held by ``token``."""
    result = await session.execute(
        update(model)
        .where(model.id == row_id, model.lease_token == token)
        .values(lease_token=None, lease_until=None)
    )
    return int(result.rowcount or 0)
