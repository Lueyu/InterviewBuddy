"""Codekit source redaction and skeleton helpers bridge for project domain."""
from __future__ import annotations

from pathlib import Path
import sys


def _ensure_codekit() -> None:
    try:
        import codekit  # noqa: F401
    except ImportError:
        pkg_dir = Path(__file__).resolve().parents[4] / "packages" / "codekit"
        if pkg_dir.is_dir() and str(pkg_dir) not in sys.path:
            sys.path.insert(0, str(pkg_dir))


_ensure_codekit()
from codekit.sources import (  # noqa: E402
    EphemeralUploadProvider,
    extract_generic_skeleton,
    extract_python_skeleton,
    is_safe_source_path,
    redact_source,
    redact_value,
)

__all__ = [
    "EphemeralUploadProvider",
    "_ensure_codekit",
    "extract_generic_skeleton",
    "extract_python_skeleton",
    "is_safe_source_path",
    "redact_source",
    "redact_value",
]
