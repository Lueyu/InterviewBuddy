"""版本化、带校验和与 advisory lock 互斥的单写迁移执行器 (IB-24)。

用法:
    python migrate.py            # 在 pg_advisory_lock 互斥下顺序应用未执行过的 migrations/*.sql

约定:
- `schema_migrations(filename TEXT PRIMARY KEY, sha256 TEXT NOT NULL, applied_at TIMESTAMPTZ NOT NULL)` 记录已应用的 SQL 文件与摘要；
- 已应用且 SHA-256 一致的迁移文件不再重复执行；
- 已应用的普通版本迁移若文件内容被篡改（SHA-256 不一致），fail-closed 拒绝启动并报错；
- 以 `R__` 开头的可重复修复迁移在 SHA-256 变更时会重新执行并更新记录；
- 每个文件在独立事务内执行并原子写入 `schema_migrations`；中途失败自动回滚该文件并保留先前已成功版本，修复后重跑可干净续接；
- 通过 PostgreSQL session 级 `pg_advisory_lock` 串行化并发启动，防止多实例 DDL 竞争。
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import hashlib
import sys
from pathlib import Path

import asyncpg

from app.config import get_settings

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
MIGRATION_ADVISORY_LOCK_KEY = 2026121401
REPEATABLE_PREFIX = "R__"

_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
)
"""


class MigrationError(RuntimeError):
    """Base error for versioned migration failures."""


class MigrationChecksumError(MigrationError):
    """Raised when an already-applied non-repeatable migration file has a mismatched SHA-256."""

    def __init__(self, filename: str, expected_sha256: str, actual_sha256: str) -> None:
        self.filename = filename
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256
        super().__init__(
            f"Migration checksum mismatch for {filename}: "
            f"recorded={expected_sha256}, current={actual_sha256}. "
            f"Never edit an applied versioned migration; add a new versioned file or use the '{REPEATABLE_PREFIX}' prefix."
        )


class MigrationExecutionError(MigrationError):
    """Raised when a migration file fails mid-execution (rolled back atomically)."""

    def __init__(self, filename: str, cause: Exception) -> None:
        self.filename = filename
        self.cause = cause
        super().__init__(f"Migration {filename} failed and was rolled back: {cause}")


@dataclass(frozen=True)
class MigrationSummary:
    applied: tuple[str, ...]
    skipped: tuple[str, ...]
    reapplied_repeatable: tuple[str, ...]
    total_files: int

    @property
    def executed_count(self) -> int:
        return len(self.applied) + len(self.reapplied_repeatable)


def _sync_dsn() -> str:
    """从 .env / 环境变量取 database_url, 转成 asyncpg 直连 DSN。"""
    settings = get_settings()
    settings.require_secure_personal_startup()
    url = settings.database_url
    # postgresql+asyncpg://user:pass@host:port/db -> postgresql://user:pass@host:port/db
    dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    # asyncpg 不认 sqlalchemy 风格 query 参数(如有)
    return dsn.split("?")[0]


def compute_sql_sha256(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def discover_migration_files(migrations_dir: Path | None = None) -> list[Path]:
    """Return versioned *.sql files first (sorted), followed by repeatable R__*.sql files (sorted)."""
    target_dir = migrations_dir if migrations_dir is not None else MIGRATIONS_DIR
    all_files = sorted(target_dir.glob("*.sql"), key=lambda p: p.name)
    versioned = [p for p in all_files if not p.name.startswith(REPEATABLE_PREFIX)]
    repeatable = [p for p in all_files if p.name.startswith(REPEATABLE_PREFIX)]
    return [*versioned, *repeatable]


async def apply_migrations(
    dsn: str,
    *,
    migrations_dir: Path | None = None,
    lock_key: int = MIGRATION_ADVISORY_LOCK_KEY,
    on_before_execute: Callable[[Path], Awaitable[None]] | None = None,
    verbose: bool = False,
) -> MigrationSummary:
    """Apply pending SQL migrations under a single-writer PostgreSQL advisory lock."""
    files = discover_migration_files(migrations_dir)
    conn = await asyncpg.connect(dsn)
    lock_acquired = False
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", int(lock_key))
        lock_acquired = True
        await conn.execute(_SCHEMA_MIGRATIONS_DDL)
        rows = await conn.fetch("SELECT filename, sha256 FROM schema_migrations")
        recorded: dict[str, str] = {str(r["filename"]): str(r["sha256"]) for r in rows}

        applied: list[str] = []
        skipped: list[str] = []
        reapplied_repeatable: list[str] = []

        for path in files:
            sql = path.read_text(encoding="utf-8")
            checksum = compute_sql_sha256(sql)
            is_repeatable = path.name.startswith(REPEATABLE_PREFIX)

            if path.name in recorded:
                if recorded[path.name] == checksum:
                    skipped.append(path.name)
                    continue
                if not is_repeatable:
                    raise MigrationChecksumError(path.name, recorded[path.name], checksum)
                try:
                    async with conn.transaction():
                        if on_before_execute is not None:
                            await on_before_execute(path)
                        await conn.execute(sql)
                        await conn.execute(
                            "UPDATE schema_migrations SET sha256 = $2, applied_at = NOW() WHERE filename = $1",
                            path.name,
                            checksum,
                        )
                except Exception as exc:
                    raise MigrationExecutionError(path.name, exc) from exc
                recorded[path.name] = checksum
                reapplied_repeatable.append(path.name)
                if verbose:
                    print(f"[reapplied] {path.name}")
                continue

            try:
                async with conn.transaction():
                    if on_before_execute is not None:
                        await on_before_execute(path)
                    await conn.execute(sql)
                    await conn.execute(
                        "INSERT INTO schema_migrations (filename, sha256, applied_at) VALUES ($1, $2, NOW())",
                        path.name,
                        checksum,
                    )
            except Exception as exc:
                raise MigrationExecutionError(path.name, exc) from exc
            recorded[path.name] = checksum
            applied.append(path.name)
            if verbose:
                print(f"[ok] {path.name}")

        return MigrationSummary(
            applied=tuple(applied),
            skipped=tuple(skipped),
            reapplied_repeatable=tuple(reapplied_repeatable),
            total_files=len(files),
        )
    finally:
        if lock_acquired:
            try:
                await conn.execute("SELECT pg_advisory_unlock($1)", int(lock_key))
            finally:
                await conn.close()
        else:
            await conn.close()


async def run_migration(dsn: str, path: Path) -> None:
    """Backward-compatible single-file runner delegating to transactional execution."""
    conn = await asyncpg.connect(dsn)
    try:
        sql = path.read_text(encoding="utf-8")
        async with conn.transaction():
            await conn.execute(sql)
        print(f"[ok] {path.name}")
    finally:
        await conn.close()


async def main() -> int:
    dsn = _sync_dsn()
    files = discover_migration_files(MIGRATIONS_DIR)
    if not files:
        print("no migration files found")
        return 0
    print(f"target dsn: {dsn.split('@')[-1]}")
    try:
        summary = await apply_migrations(dsn, migrations_dir=MIGRATIONS_DIR, verbose=True)
    except MigrationError as exc:
        print(f"[FAIL] {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] migration runner error: {exc}")
        return 1
    print(
        f"done: applied={len(summary.applied)}, reapplied={len(summary.reapplied_repeatable)}, "
        f"skipped={len(summary.skipped)}, total={summary.total_files}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
