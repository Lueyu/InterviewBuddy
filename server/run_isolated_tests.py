"""Run one pytest invocation in a fresh PostgreSQL *_test database.

Supports both single-process runs and pytest-xdist parallel runs (`-n auto` / `-n N`).
When pytest-xdist workers are requested, initializes the schema once in the freshly
created suite database and clones per-worker `*_gw{i}_test` databases via PostgreSQL
`CREATE DATABASE ... TEMPLATE ...` so parallel workers never contend on shared rows
or locks. Never drops or reuses a personal database.

Usage from server/:
  python run_isolated_tests.py tests -q --tb=short
  python run_isolated_tests.py tests -n auto --dist loadfile -q --tb=short
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

import asyncpg
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings

SERVER_DIR = Path(__file__).resolve().parent
_WORKER_ID_RE = re.compile(r"\A[a-zA-Z0-9_-]{1,16}\Z")
_SAFE_DB_NAME_RE = re.compile(r"\A[a-zA-Z0-9_-]{1,63}\Z")
_PG_MAX_IDENT_BYTES = 63


def worker_db_name(base_name: str, worker_id: str) -> str:
    """Derive a per-worker *_test database name from a base *_test database name."""
    if not base_name.endswith("_test") or not _SAFE_DB_NAME_RE.fullmatch(base_name):
        raise ValueError(f"Base test database name must be a safe *_test identifier: {base_name!r}")
    if not _WORKER_ID_RE.fullmatch(worker_id):
        raise ValueError(f"Invalid xdist worker id: {worker_id!r}")
    derived = f"{base_name[:-5]}_{worker_id}_test"
    if len(derived.encode("utf-8")) > _PG_MAX_IDENT_BYTES:
        raise ValueError(
            f"Derived worker database name exceeds PostgreSQL {_PG_MAX_IDENT_BYTES}-byte limit: {derived!r}"
        )
    return derived


def resolve_xdist_workers(args: list[str], *, cpu_count: int | None = None) -> int:
    """Return requested pytest-xdist worker count (0 when running single-process)."""
    raw_n: str | None = None
    max_procs: int | None = None
    i = 0
    while i < len(args):
        token = args[i]
        if token in ("-n", "--numprocesses") and i + 1 < len(args):
            raw_n = args[i + 1]
            i += 2
            continue
        if token.startswith("-n") and len(token) > 2:
            raw_n = token[2:].lstrip("=")
            i += 1
            continue
        if token.startswith("--numprocesses="):
            raw_n = token.split("=", 1)[1]
            i += 1
            continue
        if token == "--maxprocesses" and i + 1 < len(args):
            if args[i + 1].isdigit():
                max_procs = int(args[i + 1])
            i += 2
            continue
        if token.startswith("--maxprocesses="):
            val = token.split("=", 1)[1]
            if val.isdigit():
                max_procs = int(val)
            i += 1
            continue
        i += 1

    if not raw_n:
        return 0
    lowered = raw_n.strip().lower()
    if lowered in ("0", "none"):
        return 0
    if lowered in ("auto", "logical"):
        workers = max(1, (cpu_count if cpu_count is not None else os.cpu_count()) or 1)
    elif lowered.isdigit():
        workers = int(lowered)
    else:
        return 0
    if max_procs is not None and max_procs > 0:
        workers = min(workers, max_procs)
    return workers


async def _seed_template_database(template_url: str) -> None:
    """Create schema and apply SQL migrations once on template DB (leave recovery_control empty)."""
    from app.models import Base

    connection = await asyncpg.connect(template_url.replace("+asyncpg", ""))
    engine = create_async_engine(template_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        for path in sorted((SERVER_DIR / "migrations").glob("*.sql")):
            await connection.execute(path.read_text(encoding="utf-8"))
    finally:
        try:
            await connection.close()
        finally:
            await engine.dispose()


async def _provision_worker_database(worker_url: str) -> None:
    """Record KNOWN_INSTALLATION inside each cloned worker DB so target_database == current_database()."""
    from app.platform.runtime.recovery_control import provision_known_installation

    engine = create_async_engine(worker_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine).begin() as session:
            await provision_known_installation(session)
    finally:
        await engine.dispose()


async def main() -> int:
    pytest_args = sys.argv[1:] or ["tests", "-q", "--tb=short"]
    source = make_url(get_settings().database_url)
    name = "interviewbuddy_suite_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:6] + "_test"
    admin_url = source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    test_url = source.set(database=name).render_as_string(hide_password=False)

    connection = await asyncpg.connect(admin_url)
    try:
        await connection.execute(f'CREATE DATABASE "{name}"')
    finally:
        await connection.close()

    workers = resolve_xdist_workers(pytest_args)
    precreated_workers: list[str] = []
    if workers > 0:
        await _seed_template_database(test_url)
        worker_urls: list[tuple[str, str]] = []
        connection = await asyncpg.connect(admin_url)
        try:
            await connection.execute(
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                "WHERE datname = $1 AND pid <> pg_backend_pid()",
                name,
            )
            for idx in range(workers):
                wid = f"gw{idx}"
                wdb = worker_db_name(name, wid)
                await connection.execute(f'CREATE DATABASE "{wdb}" TEMPLATE "{name}"')
                worker_urls.append((wid, source.set(database=wdb).render_as_string(hide_password=False)))
        finally:
            await connection.close()
        await asyncio.gather(*(_provision_worker_database(wurl) for _, wurl in worker_urls))
        precreated_workers = [wid for wid, _ in worker_urls]

    env = os.environ.copy()
    env["INTERVIEWBUDDY_TEST_DATABASE_URL"] = test_url
    env["CAREERPILOT_TEST_DATABASE_URL"] = test_url
    env["PYTHONIOENCODING"] = "utf-8"
    if precreated_workers:
        env["INTERVIEWBUDDY_PRECREATED_WORKERS"] = ",".join(precreated_workers)
        env["INTERVIEWBUDDY_TEMPLATE_DB"] = name
        print(
            f"Isolated test template database: {name} (cloned {len(precreated_workers)} worker DBs: "
            f"{precreated_workers[0]}..{precreated_workers[-1]})",
            flush=True,
        )
    else:
        env.pop("INTERVIEWBUDDY_PRECREATED_WORKERS", None)
        env.pop("INTERVIEWBUDDY_TEMPLATE_DB", None)
        print("Isolated test database: " + name, flush=True)

    return subprocess.call(
        [sys.executable, "-m", "pytest", *pytest_args],
        cwd=SERVER_DIR,
        env=env,
    )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
