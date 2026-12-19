"""CLI trigger for bounded observability TTL retention (KNOWN_ISSUES G7).

Usage (from server/):
  python scripts/prune_observability.py --dry-run
  python scripts/prune_observability.py --days 90 --batch-size 500
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.db import SessionLocal, engine
from app.platform.db.observability_retention import (
    DEFAULT_RETENTION_BATCH_SIZE,
    DEFAULT_RETENTION_MAX_BATCHES,
    OBSERVABILITY_TABLES,
    default_retention_days,
    prune_observability_tables,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prune aged InterviewBuddy observability records in bounded batches.")
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help=f"Retention window in days (default: env OBSERVABILITY_RETENTION_DAYS or {default_retention_days()}).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_RETENTION_BATCH_SIZE,
        help=f"Max rows deleted per transaction batch (1..5000, default {DEFAULT_RETENTION_BATCH_SIZE}).",
    )
    parser.add_argument(
        "--max-batches",
        type=int,
        default=DEFAULT_RETENTION_MAX_BATCHES,
        help=f"Max batches per table per run (0 for unlimited, default {DEFAULT_RETENTION_MAX_BATCHES}).",
    )
    parser.add_argument(
        "--tables",
        nargs="+",
        choices=OBSERVABILITY_TABLES,
        default=None,
        help="Optional subset of tables to prune.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count eligible aged rows without deleting anything.",
    )
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace) -> int:
    max_batches = None if args.max_batches == 0 else args.max_batches
    try:
        async with SessionLocal() as session:
            report = await prune_observability_tables(
                session,
                retention_days=args.days,
                batch_size=args.batch_size,
                max_batches=max_batches,
                dry_run=args.dry_run,
                tables=args.tables,
                commit_each_batch=True,
            )
    finally:
        await engine.dispose()
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
