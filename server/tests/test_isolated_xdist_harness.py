"""Unit tests for pytest-xdist per-worker database isolation harness (no-DB)."""
from __future__ import annotations

import inspect
from pathlib import Path
import sys

import pytest

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import run_isolated_tests  # noqa: E402


@pytest.mark.parametrize(
    ("args", "cpu_count", "expected"),
    [
        (["tests", "-q"], 4, 0),
        (["tests", "-n", "0"], 4, 0),
        (["tests", "-n", "auto", "--dist", "loadfile"], 4, 4),
        (["tests", "-nauto"], 6, 6),
        (["tests", "-n", "3"], 8, 3),
        (["tests", "-n4"], 2, 4),
        (["tests", "--numprocesses=2"], 8, 2),
        (["tests", "--numprocesses", "logical", "--maxprocesses", "3"], 8, 3),
        (["tests", "-n", "auto", "--maxprocesses=2"], 4, 2),
    ],
)
def test_resolve_xdist_workers(args: list[str], cpu_count: int, expected: int) -> None:
    assert run_isolated_tests.resolve_xdist_workers(args, cpu_count=cpu_count) == expected


def test_worker_db_name_preserves_test_suffix_and_pg_length_budget() -> None:
    base = "interviewbuddy_suite_20261224_224500_a1b2c3_test"
    derived = run_isolated_tests.worker_db_name(base, "gw0")
    assert derived == "interviewbuddy_suite_20261224_224500_a1b2c3_gw0_test"
    assert derived.endswith("_test")
    assert len(derived) <= 63

    with pytest.raises(ValueError):
        run_isolated_tests.worker_db_name("interviewbuddy_prod", "gw0")
    with pytest.raises(ValueError):
        run_isolated_tests.worker_db_name('bad"name_test', "gw0")
    with pytest.raises(ValueError):
        run_isolated_tests.worker_db_name(base, "gw0; DROP DATABASE postgres")
    with pytest.raises(ValueError):
        run_isolated_tests.worker_db_name(base, "gw0\n")
    with pytest.raises(ValueError, match="63-byte"):
        run_isolated_tests.worker_db_name(base, "worker_name_16ch")


def test_template_seed_leaves_recovery_control_for_per_worker_provisioning() -> None:
    """Cloned worker DBs must record their own current_database() in recovery_control."""
    seed_src = inspect.getsource(run_isolated_tests._seed_template_database)
    provision_src = inspect.getsource(run_isolated_tests._provision_worker_database)
    assert "provision_known_installation" not in seed_src
    assert "os.environ" not in seed_src
    assert "provision_known_installation" in provision_src


def test_conftest_worker_url_resolution_is_idempotent_and_detects_asyncpg_deadlock() -> None:
    """Re-importing conftest must never produce *_gw1_gw1_test, must cap 63B, and must match 40P01 DBAPIError."""
    import re
    from urllib.parse import urlparse

    from sqlalchemy.exc import DBAPIError, OperationalError

    conftest_path = Path(__file__).resolve().parent / "conftest.py"
    source = conftest_path.read_text(encoding="utf-8")
    ns: dict[str, object] = {"re": re, "urlparse": urlparse, "DBAPIError": DBAPIError}
    start = source.index("_XDIST_WORKER_RE = ")
    end = source.index("\ndef pytest_make_parametrize_id")
    exec(source[start:end], ns)
    resolve = ns["_resolve_worker_test_db_url"]
    is_deadlock = ns["_is_pg_deadlock_error"]

    base = "postgresql+asyncpg://u:p@localhost:5432/interviewbuddy_suite_20261224_a1b2c3_test"
    once = resolve(base, "gw1")
    twice = resolve(once, "gw1")
    assert once == "postgresql+asyncpg://u:p@localhost:5432/interviewbuddy_suite_20261224_a1b2c3_gw1_test"
    assert twice == once
    assert resolve(base, "") == base
    assert resolve(base, "master") == base

    too_long = "postgresql+asyncpg://u:p@localhost:5432/" + ("a" * 55) + "_test"
    with pytest.raises(RuntimeError, match="63 bytes"):
        resolve(too_long, "gw0")

    class _FakeAsyncpgDeadlock(Exception):
        sqlstate = "40P01"

    wrapped_deadlock = DBAPIError("DELETE FROM workspaces", {}, _FakeAsyncpgDeadlock("deadlock detected"))
    assert not isinstance(wrapped_deadlock, OperationalError)
    assert is_deadlock(wrapped_deadlock) is True

    class _FakeOtherError(Exception):
        sqlstate = "23505"

    wrapped_unique = DBAPIError("INSERT", {}, _FakeOtherError("duplicate key"))
    assert is_deadlock(wrapped_unique) is False
