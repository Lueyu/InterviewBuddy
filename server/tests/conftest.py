"""All database tests are isolated; never default to a personal database."""
import asyncio
import hashlib
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_XDIST_WORKER_RE = re.compile(r"\A[a-zA-Z0-9_-]{1,16}\Z")
_SAFE_DB_NAME_RE = re.compile(r"\A[a-zA-Z0-9_-]{1,63}\Z")
_PG_MAX_IDENT_BYTES = 63


def _resolve_worker_test_db_url(raw_url: str, worker_id: str) -> str:
    parsed = urlparse(raw_url)
    if not parsed.path.endswith("_test"):
        raise RuntimeError("Tests require an explicitly isolated database ending in _test")
    if not worker_id or worker_id == "master":
        return raw_url
    if not _XDIST_WORKER_RE.fullmatch(worker_id):
        raise RuntimeError(f"Unsupported pytest-xdist worker id: {worker_id!r}")
    worker_suffix = f"_{worker_id}_test"
    if parsed.path.endswith(worker_suffix):
        db_name = parsed.path.lstrip("/")
        if len(db_name.encode("utf-8")) > _PG_MAX_IDENT_BYTES:
            raise RuntimeError(f"Worker test database name exceeds {_PG_MAX_IDENT_BYTES} bytes: {db_name!r}")
        return raw_url
    worker_path = f"{parsed.path[:-5]}{worker_suffix}"
    db_name = worker_path.lstrip("/")
    if len(db_name.encode("utf-8")) > _PG_MAX_IDENT_BYTES:
        raise RuntimeError(f"Worker test database name exceeds {_PG_MAX_IDENT_BYTES} bytes: {db_name!r}")
    return parsed._replace(path=worker_path).geturl()


def _is_pg_deadlock_error(exc: DBAPIError) -> bool:
    """Detect PostgreSQL deadlock (SQLSTATE 40P01) across asyncpg DBAPIError / OperationalError."""
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return sqlstate == "40P01" or "deadlock detected" in str(exc).lower()


def pytest_make_parametrize_id(config, val, argname):
    if isinstance(val, (bytes, bytearray)) and len(val) > 128:
        return f"bytes[{len(val)}]"
    return None


_RAW_TEST_DATABASE_URL = (
    os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL")
    or os.environ.get("CAREERPILOT_TEST_DATABASE_URL")
    or "postgresql+asyncpg://careerpilot:careerpilot_dev@127.0.0.1:5432/interviewbuddy_core_test"
)
_XDIST_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "").strip()
_PRECREATED_WORKERS = {
    item.strip()
    for item in os.environ.get("INTERVIEWBUDDY_PRECREATED_WORKERS", "").split(",")
    if item.strip()
}
TEST_DATABASE_URL = _resolve_worker_test_db_url(_RAW_TEST_DATABASE_URL, _XDIST_WORKER)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["INTERVIEWBUDDY_TEST_DATABASE_URL"] = TEST_DATABASE_URL
os.environ["CAREERPILOT_TEST_DATABASE_URL"] = TEST_DATABASE_URL
# Guard against double-import (`tests.conftest` + `import conftest`) rotating API_TOKEN mid-worker.
if os.environ.get("_IB_TEST_CONFTEST_PID") != str(os.getpid()):
    os.environ["_IB_TEST_CONFTEST_PID"] = str(os.getpid())
    os.environ["API_TOKEN"] = secrets.token_urlsafe(32)
os.environ["LLM_PROVIDER"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["STUDY_STRONG_API_KEY"] = ""
os.environ["GITCODE_TOKEN"] = ""
for key in tuple(os.environ):
    if key.startswith("FEEDBACK_") or key.endswith("_API_KEY"):
        os.environ[key] = ""
os.environ["GITHUB_TOKEN"] = ""
os.environ["PORTAL_AUTO_MERGE"] = "false"
os.environ.setdefault("LOG_FILE", "")

from app.entrypoints.runtime_assembly import register_runtime_hooks  # noqa: E402
from app.models import Base, Exam, ImportSession, Question, Workspace  # noqa: E402
from app.platform.auth import security as _auth_security  # noqa: E402

register_runtime_hooks()

# Speed up test-only password hashing (real salted scrypt, lower work factor) without touching production code.
# Production parameters (n=2**16, r=8, p=2) are explicitly verified in test_unified_auth.py.
_PROD_SCRYPT_HEX = getattr(_auth_security, "_PROD_SCRYPT_HEX", _auth_security._scrypt_hex)
_auth_security._PROD_SCRYPT_HEX = _PROD_SCRYPT_HEX


def _test_fast_scrypt_hex(password: str, salt: bytes) -> str:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**10,
        r=8,
        p=1,
        maxmem=16 * 1024 * 1024,
        dklen=32,
    ).hex()


_auth_security._scrypt_hex = _test_fast_scrypt_hex

_schema_ready = bool(_XDIST_WORKER and _XDIST_WORKER in _PRECREATED_WORKERS)


async def _ensure_xdist_worker_database() -> None:
    """Create missing *_<worker>_test database on demand (e.g., direct pytest -n or worker respawn)."""
    if not _XDIST_WORKER or _XDIST_WORKER == "master":
        return
    parsed = urlparse(TEST_DATABASE_URL)
    db_name = parsed.path.lstrip("/")
    if not _SAFE_DB_NAME_RE.fullmatch(db_name) or not db_name.endswith(f"_{_XDIST_WORKER}_test"):
        raise RuntimeError(f"Refusing to create unexpected worker database: {db_name!r}")
    admin_url = parsed._replace(path="/postgres").geturl().replace("+asyncpg", "")
    admin = await asyncpg.connect(admin_url)
    try:
        exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", db_name)
        if not exists:
            await admin.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await admin.close()


async def prepare_schema():
    global _schema_ready
    if _schema_ready:
        return
    dsn = TEST_DATABASE_URL.replace("+asyncpg", "")
    try:
        connection = await asyncpg.connect(dsn)
    except asyncpg.InvalidCatalogNameError:
        if not _XDIST_WORKER or _XDIST_WORKER == "master":
            raise
        await _ensure_xdist_worker_database()
        connection = await asyncpg.connect(dsn)
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    try:
        await connection.execute("SELECT pg_advisory_lock(2026111601)")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        for path in sorted((Path(__file__).resolve().parents[1] / "migrations").glob("*.sql")):
            await connection.execute(path.read_text(encoding="utf-8"))
        # Explicitly owned fresh *_test installation; never a runtime auto-NORMAL.
        from app.platform.runtime.recovery_control import provision_known_installation
        async with async_sessionmaker(engine).begin() as session:
            await provision_known_installation(session)
        _schema_ready = True
    finally:
        await connection.execute("SELECT pg_advisory_unlock(2026111601)")
        await connection.close()
        await engine.dispose()


async def _drain_background_diag_tasks() -> None:
    """Wait for in-flight diagnostic and RAG asset-sync DB writes on the current loop before teardown."""
    from app.ai.rag.knowledge_indexer.tokenizer import _ACTIVE_BG_TASKS
    from app.ai.telemetry.diagnostics import _BACKGROUND_DIAG_TASKS

    loop = asyncio.get_running_loop()
    writes = [
        task
        for pool in (_BACKGROUND_DIAG_TASKS, _ACTIVE_BG_TASKS)
        for task in list(pool)
        if task.get_loop() is loop and not task.done()
    ]
    if writes:
        async with asyncio.timeout(10):
            await asyncio.gather(*writes, return_exceptions=True)


@pytest_asyncio.fixture(autouse=True)
async def dispose_default_pool():
    """Background services may use the process-wide engine outside db_session."""
    from app.db import engine

    yield
    # HTTP errors spawn independent diagnostic writes. Let this loop finish
    # their transactions before closing its pool and cancelling pending tasks.
    try:
        await _drain_background_diag_tasks()
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(monkeypatch):
    await prepare_schema()
    # Reuse connections within a single test's event loop to avoid per-transaction TCP+SCRAM overhead;
    # the engine is still disposed before the test loop exits so connections never leak across loops.
    engine = create_async_engine(TEST_DATABASE_URL, pool_size=4, max_overflow=16)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    # Middleware admission owns independent transactions on this test's engine/loop.
    from app import db
    from app.api import rate_limits
    from app.ai.llm import billing as private_model_billing

    monkeypatch.setattr(rate_limits, "SessionLocal", factory)
    # Middleware/credential guards own independent transactions on this same loop.
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(private_model_billing, "SessionLocal", factory)
    try:
        async with factory() as session:
            from app.models import LocalAuthFailure
            from app.models.auth import AuthThrottle
            # Each test owns its failure & IP throttle allowance; HTTP/peer checks within it share durable state.
            await session.execute(delete(LocalAuthFailure))
            await session.execute(delete(AuthThrottle))
            await session.commit()
            yield session
            await session.rollback()
    finally:
        try:
            await _drain_background_diag_tasks()
        finally:
            await engine.dispose()


@pytest_asyncio.fixture
async def track_public_question(db_session):
    """Clean up only public question rows explicitly created by the caller."""
    short_codes = []

    def track(question):
        assert question.workspace_id is None
        short_codes.append(question.short_code)
        return question

    yield track
    await db_session.rollback()
    await db_session.execute(delete(Question).where(
        Question.workspace_id.is_(None), Question.short_code.in_(short_codes),
    ))
    await db_session.commit()


@pytest_asyncio.fixture
async def test_workspace(db_session):
    workspace = Workspace(slug="test-" + uuid4().hex, name="Fixture workspace", is_demo=False)
    db_session.add(workspace)
    await db_session.commit()
    workspace_id = workspace.id
    yield workspace
    await db_session.rollback()
    await _drain_background_diag_tasks()
    for attempt in range(3):
        await db_session.rollback()
        try:
            await db_session.execute(delete(Exam).where(Exam.workspace_id == workspace_id))
            # ImportItem -> Question uses RESTRICT; clear fixture imports before the
            # workspace cascades its private questions. Never apply this to personal DBs.
            await db_session.execute(delete(ImportSession).where(ImportSession.workspace_id == workspace_id))
            await db_session.execute(delete(Workspace).where(Workspace.id == workspace_id))
            await db_session.commit()
            return
        except DBAPIError as exc:
            await db_session.rollback()
            if not _is_pg_deadlock_error(exc) or attempt == 2:
                raise
            await asyncio.sleep(0.05 * (attempt + 1))


@pytest.fixture
def secrets_key(monkeypatch):
    """Explicit synthetic deployment key for credential-storage consumers only."""
    from cryptography.fernet import Fernet

    monkeypatch.delenv("CAREERPILOT_SECRETS_KEY", raising=False)
    monkeypatch.setenv("INTERVIEWBUDDY_SECRETS_KEY", Fernet.generate_key().decode())


@pytest_asyncio.fixture
async def enrolled_default_owner(db_session, monkeypatch):
    """Opt-in fixture for HTTP contracts that need an explicitly enrolled owner."""
    from credential_fixtures import enroll_token

    from app.config import get_settings
    token = secrets.token_urlsafe(32)
    monkeypatch.setattr(get_settings(), "api_token", token)
    await enroll_token(db_session, token)
    return token


@pytest.fixture
def synthetic_generation_quota(monkeypatch):
    """Long transport/content scenarios use explicit synthetic, still-enforced quotas."""
    from app.config import ApiRatePolicy, get_settings

    cfg = get_settings()
    policy = cfg.api_rate_limits.model_dump()
    policy["llm"] = {"burst": 100, "per_minute": 10000, "daily": 1000}
    monkeypatch.setattr(cfg, "api_rate_limits", ApiRatePolicy.model_validate(policy))


@pytest.fixture
def mock_private_billing(monkeypatch):
    """Explicit transport-test boundary. Ledger tests must not use this fixture."""
    from app.ai.llm import adapter as llm
    from app.ai.llm.billing import Charge

    async def reserve(*args, **kwargs):
        return "transport-test-call"

    async def settle(*args, **kwargs):
        return Charge("transport-test-call", "UNKNOWN", None, 0)

    async def metric(self, **kwargs):
        pass

    monkeypatch.setattr(llm.AgentAdapter, "_record_metric", metric)
    monkeypatch.setattr(llm, "reserve", reserve)
    monkeypatch.setattr(llm, "settle", settle)


@pytest.fixture
def synthetic_model_dns(monkeypatch):
    """Opt-in settings tests resolve only synthetic names, without external DNS."""
    from app.platform.security import outbound as model_outbound

    async def resolve(host, port, timeout):
        assert host.endswith((".invalid", ".example", ".test"))
        return ("93.184.216.34",)

    monkeypatch.setattr(model_outbound, "_resolve", resolve)


@pytest.fixture
def normal_recovery_for_session_double(monkeypatch):
    """Opt-in NORMAL seam for focused doubles; real quarantine tests do not use it."""
    from unittest.mock import AsyncMock

    def allow(module):
        guard = AsyncMock(return_value=None)
        monkeypatch.setattr(module, "require_normal", guard)
        return guard

    return allow


@pytest.fixture
def self_hosted_source_runtime(monkeypatch):
    """Opt in only for tests exercising private source/credential processing."""
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
