"""Safe, batched, idempotent TTL retention for observability tables (KNOWN_ISSUES G7).

Prunes aged rows from `agent_metrics`, `trace_spans`, `traces`, and `events` in
small primary-key batches to avoid full-table locks, long vacuum spikes, or
foreign-key violations (`decision_records.trace_id` is nulled before deleting a
trace batch; `trace_spans` are pruned in bounded sub-batches before parent traces).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import os
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.metric import AgentMetric
from app.models.rsi import RsiEvalJob
from app.models.system_diagnostic import SystemDiagnostic
from app.models.telemetry import TelemetryEvent
from app.models.trace import DecisionRecord, Event, Trace, TraceSpan
from app.models.trajectory import AgentTrajectory

DEFAULT_RETENTION_DAYS = 90
DEFAULT_RETENTION_BATCH_SIZE = 500
DEFAULT_RETENTION_MAX_BATCHES = 200
OBSERVABILITY_TABLES: tuple[str, ...] = (
    "agent_metrics",
    "trace_spans",
    "traces",
    "events",
    "agent_trajectories",
    "telemetry_events",
    "rsi_eval_jobs",
    "system_diagnostics",
)
OBSERVABILITY_STAT_TABLES: tuple[str, ...] = (
    *OBSERVABILITY_TABLES,
    "agent_trajectory_steps",
    "rsi_online_evals",
)
_TERMINAL_RSI_JOB_STATUSES: tuple[str, ...] = (
    RsiEvalJob.STATUS_COMPLETED,
    RsiEvalJob.STATUS_FAILED,
    RsiEvalJob.STATUS_SKIPPED_FUSE,
    RsiEvalJob.STATUS_SKIPPED_NO_KEY,
)


def default_retention_days() -> int:
    """Resolve retention horizon in days from `OBSERVABILITY_RETENTION_DAYS` (default 90, >= 1)."""
    raw = os.environ.get("OBSERVABILITY_RETENTION_DAYS", "").strip()
    if not raw:
        return DEFAULT_RETENTION_DAYS
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_RETENTION_DAYS
    return max(1, parsed)


@dataclass(slots=True)
class TablePruneReport:
    table: str
    eligible: int = 0
    deleted: int = 0
    batches: int = 0
    truncated: bool = False
    unlinked_decisions: int = 0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "table": self.table,
            "eligible": self.eligible,
            "deleted": self.deleted,
            "batches": self.batches,
            "truncated": self.truncated,
        }
        if self.unlinked_decisions:
            out["unlinked_decisions"] = self.unlinked_decisions
        return out


@dataclass(slots=True)
class ObservabilityRetentionResult:
    cutoff: datetime
    retention_days: int
    batch_size: int
    dry_run: bool
    tables: dict[str, TablePruneReport] = field(default_factory=dict)

    @property
    def total_deleted(self) -> int:
        return sum(r.deleted for r in self.tables.values())

    @property
    def total_eligible(self) -> int:
        return sum(r.eligible for r in self.tables.values())

    @property
    def any_truncated(self) -> bool:
        return any(r.truncated for r in self.tables.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "cutoff": self.cutoff.isoformat(),
            "retention_days": self.retention_days,
            "batch_size": self.batch_size,
            "dry_run": self.dry_run,
            "total_eligible": self.total_eligible,
            "total_deleted": self.total_deleted,
            "any_truncated": self.any_truncated,
            "tables": {k: v.to_dict() for k, v in self.tables.items()},
        }


def _trace_age_predicate(cutoff: datetime):
    return func.coalesce(Trace.finished_at, Trace.started_at) < cutoff


def _effective_rowcount(res: Any, fallback: int) -> int:
    return int(res.rowcount) if res.rowcount is not None and res.rowcount >= 0 else fallback


async def _prune_simple_table(
    session: AsyncSession,
    *,
    table_name: str,
    model: type[Any],
    predicate: Any,
    batch_size: int,
    max_batches: int | None,
    dry_run: bool,
    commit_each_batch: bool,
) -> TablePruneReport:
    report = TablePruneReport(table=table_name)
    eligible = int((await session.scalar(select(func.count(model.id)).where(predicate))) or 0)
    report.eligible = eligible
    if dry_run or eligible == 0:
        return report

    while max_batches is None or report.batches < max_batches:
        ids = list(
            (
                await session.scalars(
                    select(model.id).where(predicate).order_by(model.id.asc()).limit(batch_size)
                )
            ).all()
        )
        if not ids:
            break
        res = await session.execute(delete(model).where(model.id.in_(ids)))
        report.deleted += _effective_rowcount(res, len(ids))
        report.batches += 1
        if commit_each_batch:
            await session.commit()
        else:
            await session.flush()
        if len(ids) < batch_size:
            break

    if max_batches is not None and report.batches >= max_batches:
        remaining = await session.scalar(select(model.id).where(predicate).limit(1))
        report.truncated = remaining is not None
    return report


async def _prune_trace_spans_for_aged_traces(
    session: AsyncSession,
    *,
    cutoff: datetime,
    batch_size: int,
    max_batches: int | None,
    dry_run: bool,
    commit_each_batch: bool,
) -> TablePruneReport:
    report = TablePruneReport(table="trace_spans")
    aged_trace_ids = select(Trace.id).where(_trace_age_predicate(cutoff))
    predicate = TraceSpan.trace_id.in_(aged_trace_ids)
    eligible = int((await session.scalar(select(func.count(TraceSpan.id)).where(predicate))) or 0)
    report.eligible = eligible
    if dry_run or eligible == 0:
        return report

    while max_batches is None or report.batches < max_batches:
        ids = list(
            (
                await session.scalars(
                    select(TraceSpan.id)
                    .join(Trace, Trace.id == TraceSpan.trace_id)
                    .where(_trace_age_predicate(cutoff))
                    .order_by(TraceSpan.id.asc())
                    .limit(batch_size)
                )
            ).all()
        )
        if not ids:
            break
        res = await session.execute(delete(TraceSpan).where(TraceSpan.id.in_(ids)))
        report.deleted += _effective_rowcount(res, len(ids))
        report.batches += 1
        if commit_each_batch:
            await session.commit()
        else:
            await session.flush()
        if len(ids) < batch_size:
            break

    if max_batches is not None and report.batches >= max_batches:
        remaining = await session.scalar(
            select(TraceSpan.id).join(Trace, Trace.id == TraceSpan.trace_id).where(_trace_age_predicate(cutoff)).limit(1)
        )
        report.truncated = remaining is not None
    return report


async def _prune_traces(
    session: AsyncSession,
    *,
    cutoff: datetime,
    batch_size: int,
    max_batches: int | None,
    dry_run: bool,
    commit_each_batch: bool,
    span_report: TablePruneReport | None,
) -> TablePruneReport:
    report = TablePruneReport(table="traces")
    predicate = _trace_age_predicate(cutoff)
    eligible = int((await session.scalar(select(func.count(Trace.id)).where(predicate))) or 0)
    report.eligible = eligible
    if dry_run or eligible == 0:
        return report

    while max_batches is None or report.batches < max_batches:
        ids = list(
            (
                await session.scalars(
                    select(Trace.id).where(predicate).order_by(Trace.id.asc()).limit(batch_size)
                )
            ).all()
        )
        if not ids:
            break
        # Delete any residual child spans in bounded sub-batches before deleting parent traces.
        while True:
            span_ids = list(
                (
                    await session.scalars(
                        select(TraceSpan.id)
                        .where(TraceSpan.trace_id.in_(ids))
                        .order_by(TraceSpan.id.asc())
                        .limit(batch_size)
                    )
                ).all()
            )
            if not span_ids:
                break
            s_res = await session.execute(delete(TraceSpan).where(TraceSpan.id.in_(span_ids)))
            if span_report is not None:
                span_report.deleted += _effective_rowcount(s_res, len(span_ids))
            if len(span_ids) < batch_size:
                break
        # `decision_records.trace_id` has no ON DELETE SET NULL; detach cleanly to preserve audit records.
        dec_res = await session.execute(
            update(DecisionRecord).where(DecisionRecord.trace_id.in_(ids)).values(trace_id=None)
        )
        report.unlinked_decisions += _effective_rowcount(dec_res, 0)
        res = await session.execute(delete(Trace).where(Trace.id.in_(ids)))
        report.deleted += _effective_rowcount(res, len(ids))
        report.batches += 1
        if commit_each_batch:
            await session.commit()
        else:
            await session.flush()
        if len(ids) < batch_size:
            break

    if max_batches is not None and report.batches >= max_batches:
        remaining = await session.scalar(select(Trace.id).where(predicate).limit(1))
        report.truncated = remaining is not None
    return report


async def prune_observability_tables(
    session: AsyncSession,
    *,
    retention_days: int | None = None,
    batch_size: int = DEFAULT_RETENTION_BATCH_SIZE,
    max_batches: int | None = DEFAULT_RETENTION_MAX_BATCHES,
    dry_run: bool = False,
    now: datetime | None = None,
    tables: Sequence[str] | None = None,
    commit_each_batch: bool = True,
) -> ObservabilityRetentionResult:
    """Prune aged observability records in bounded primary-key batches.

    Validates `retention_days >= 1` and `1 <= batch_size <= 5000` so callers cannot
    accidentally truncate live rows or acquire large multi-million-row locks.
    """
    eff_days = default_retention_days() if retention_days is None else int(retention_days)
    if eff_days < 1:
        raise ValueError("retention_days must be >= 1")
    eff_batch = int(batch_size)
    if eff_batch < 1 or eff_batch > 5000:
        raise ValueError("batch_size must be between 1 and 5000")
    if max_batches is not None and int(max_batches) < 1:
        raise ValueError("max_batches must be >= 1 or None")

    selected = tuple(tables) if tables is not None else OBSERVABILITY_TABLES
    unknown = [t for t in selected if t not in OBSERVABILITY_TABLES]
    if unknown:
        raise ValueError(f"Unknown observability tables: {', '.join(unknown)}")

    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    cutoff = ref_now - timedelta(days=eff_days)

    result = ObservabilityRetentionResult(
        cutoff=cutoff,
        retention_days=eff_days,
        batch_size=eff_batch,
        dry_run=bool(dry_run),
    )

    if "agent_metrics" in selected:
        result.tables["agent_metrics"] = await _prune_simple_table(
            session,
            table_name="agent_metrics",
            model=AgentMetric,
            predicate=AgentMetric.created_at < cutoff,
            batch_size=eff_batch,
            max_batches=max_batches,
            dry_run=dry_run,
            commit_each_batch=commit_each_batch,
        )

    span_report: TablePruneReport | None = None
    if "trace_spans" in selected:
        span_report = await _prune_trace_spans_for_aged_traces(
            session,
            cutoff=cutoff,
            batch_size=eff_batch,
            max_batches=max_batches,
            dry_run=dry_run,
            commit_each_batch=commit_each_batch,
        )
        result.tables["trace_spans"] = span_report

    if "traces" in selected:
        result.tables["traces"] = await _prune_traces(
            session,
            cutoff=cutoff,
            batch_size=eff_batch,
            max_batches=max_batches,
            dry_run=dry_run,
            commit_each_batch=commit_each_batch,
            span_report=span_report,
        )

    if "events" in selected:
        result.tables["events"] = await _prune_simple_table(
            session,
            table_name="events",
            model=Event,
            predicate=Event.created_at < cutoff,
            batch_size=eff_batch,
            max_batches=max_batches,
            dry_run=dry_run,
            commit_each_batch=commit_each_batch,
        )

    if "agent_trajectories" in selected:
        result.tables["agent_trajectories"] = await _prune_simple_table(
            session,
            table_name="agent_trajectories",
            model=AgentTrajectory,
            predicate=AgentTrajectory.created_at < cutoff,
            batch_size=eff_batch,
            max_batches=max_batches,
            dry_run=dry_run,
            commit_each_batch=commit_each_batch,
        )

    if "telemetry_events" in selected:
        result.tables["telemetry_events"] = await _prune_simple_table(
            session,
            table_name="telemetry_events",
            model=TelemetryEvent,
            predicate=TelemetryEvent.created_at < cutoff,
            batch_size=eff_batch,
            max_batches=max_batches,
            dry_run=dry_run,
            commit_each_batch=commit_each_batch,
        )

    if "rsi_eval_jobs" in selected:
        result.tables["rsi_eval_jobs"] = await _prune_simple_table(
            session,
            table_name="rsi_eval_jobs",
            model=RsiEvalJob,
            predicate=(RsiEvalJob.created_at < cutoff) & RsiEvalJob.status.in_(_TERMINAL_RSI_JOB_STATUSES),
            batch_size=eff_batch,
            max_batches=max_batches,
            dry_run=dry_run,
            commit_each_batch=commit_each_batch,
        )

    if "system_diagnostics" in selected:
        result.tables["system_diagnostics"] = await _prune_simple_table(
            session,
            table_name="system_diagnostics",
            model=SystemDiagnostic,
            predicate=SystemDiagnostic.created_at < cutoff,
            batch_size=eff_batch,
            max_batches=max_batches,
            dry_run=dry_run,
            commit_each_batch=commit_each_batch,
        )

    return result


async def collect_observability_table_stats(session: AsyncSession) -> dict[str, Any]:
    """Read lightweight PostgreSQL table row estimates and on-disk relation size (MB) with lock_timeout."""
    tables_out: dict[str, dict[str, Any]] = {}
    total_mb = 0.0
    try:
        async with session.begin_nested():
            await session.execute(text("SET LOCAL lock_timeout = '1s'"))
            rows = (
                await session.execute(
                    text(
                        "SELECT relname, COALESCE(n_live_tup, 0)::bigint, "
                        "COALESCE(pg_total_relation_size(relid), 0)::bigint "
                        "FROM pg_stat_user_tables "
                        "WHERE relname = ANY(:names)"
                    ),
                    {"names": list(OBSERVABILITY_STAT_TABLES)},
                )
            ).all()
            for name, live_tup, total_bytes in rows:
                mb = round(max(0, int(total_bytes or 0)) / (1024.0 * 1024.0), 3)
                tables_out[str(name)] = {
                    "rows_est": max(0, int(live_tup or 0)),
                    "total_mb": mb,
                }
                total_mb += mb
    except Exception:
        tables_out = {}
    for name in OBSERVABILITY_STAT_TABLES:
        tables_out.setdefault(name, {"rows_est": 0, "total_mb": 0.0})
    return {
        "retention_days": default_retention_days(),
        "total_mb": round(total_mb, 3),
        "tables": tables_out,
    }
