"""Database lifecycle, retention, and maintenance primitives for platform layer."""
from __future__ import annotations

from app.platform.db.observability_retention import (
    DEFAULT_RETENTION_BATCH_SIZE,
    DEFAULT_RETENTION_DAYS,
    DEFAULT_RETENTION_MAX_BATCHES,
    OBSERVABILITY_TABLES,
    ObservabilityRetentionResult,
    TablePruneReport,
    default_retention_days,
    prune_observability_tables,
)

__all__ = [
    "DEFAULT_RETENTION_BATCH_SIZE",
    "DEFAULT_RETENTION_DAYS",
    "DEFAULT_RETENTION_MAX_BATCHES",
    "OBSERVABILITY_TABLES",
    "ObservabilityRetentionResult",
    "TablePruneReport",
    "default_retention_days",
    "prune_observability_tables",
]
