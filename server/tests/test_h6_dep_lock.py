"""Tests for H6 reproducible Python dependency lockfiles and check_dep_lock.py."""
from __future__ import annotations

from pathlib import Path
import sys

SERVER_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SERVER_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_dep_lock


def test_h6_committed_lockfiles_are_strictly_pinned_and_consistent():
    errors = check_dep_lock.verify_lockfiles()
    assert errors == [], f"Unexpected lockfile errors: {errors}"


def test_h6_verifier_rejects_unpinned_missing_and_mismatched_entries(tmp_path: Path):
    prod_in = tmp_path / "requirements.txt"
    dev_in = tmp_path / "requirements-dev.txt"
    prod_lock = tmp_path / "requirements.lock"
    dev_lock = tmp_path / "requirements-dev.lock"

    prod_in.write_text("fastapi>=0.115\nhttpx>=0.28.1,<0.29\n", encoding="utf-8")
    dev_in.write_text("pytest>=8.3\n", encoding="utf-8")

    # 1. Unpinned range rejected
    prod_lock.write_text("fastapi>=0.115\nhttpx==0.28.1\n", encoding="utf-8")
    dev_lock.write_text("-r requirements.lock\npytest==9.2.0\n", encoding="utf-8")
    errs = check_dep_lock.verify_lockfiles(
        prod_in=prod_in, dev_in=dev_in, prod_lock=prod_lock, dev_lock=dev_lock
    )
    assert any("strictly pinned" in e for e in errs)

    # 2. Version violating specifier + missing dev dep rejected
    prod_lock.write_text("fastapi==0.100.0\nhttpx==0.28.1\n", encoding="utf-8")
    dev_lock.write_text("-r requirements.lock\n", encoding="utf-8")
    errs2 = check_dep_lock.verify_lockfiles(
        prod_in=prod_in, dev_in=dev_in, prod_lock=prod_lock, dev_lock=dev_lock
    )
    assert any("violates declared specifier" in e for e in errs2)
    assert any("missing from lockfile" in e for e in errs2)

    # 3. Valid exact pins pass cleanly
    prod_lock.write_text("fastapi==0.168.3\nhttpx==0.28.1\n", encoding="utf-8")
    dev_lock.write_text("-r requirements.lock\npytest==9.2.0\n", encoding="utf-8")
    assert (
        check_dep_lock.verify_lockfiles(
            prod_in=prod_in, dev_in=dev_in, prod_lock=prod_lock, dev_lock=dev_lock
        )
        == []
    )
