"""Bootstrap isolated sys.path and safe placeholder DATABASE_URL for offline eval unit tests.

Ensures `python -m pytest scripts/eval/tests -q` runs cleanly in any fresh checkout or CI
environment without requiring a local `.env` file or live PostgreSQL connection.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
for _candidate in (
    REPO_ROOT,
    REPO_ROOT / "server",
    REPO_ROOT / "packages" / "codekit",
):
    if _candidate.is_dir():
        _s = str(_candidate)
        if _s not in sys.path:
            sys.path.insert(0, _s)

# None of the offline unit tests under scripts/eval/tests connect to a database,
# but importing app.ai.* transitively initializes SQLAlchemy engine config from settings.
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://eval:eval@127.0.0.1:5432/eval_unused",
)
