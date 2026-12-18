"""Local authored profile document listing under `<IB_HOME>/profile`."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from interviewbuddy_cli.state_db import ensure_ib_layout

ALLOWED_EXTENSIONS = frozenset({".md", ".yaml", ".yml", ".json", ".txt"})


def _load_versions(profile_dir: Path) -> dict[str, int]:
    vf = profile_dir / ".versions.json"
    if not vf.is_file():
        return {}
    try:
        raw = json.loads(vf.read_text(encoding="utf-8"))
        return {str(k): int(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def list_local_profile_docs(ib_home: Path | str | None) -> list[dict[str, Any]]:
    root = ensure_ib_layout(ib_home)
    profile_dir = root / "profile"
    versions = _load_versions(profile_dir)
    docs: list[dict[str, Any]] = []
    for item in sorted(profile_dir.rglob("*")):
        if not item.is_file() or item.name == ".versions.json":
            continue
        rel = item.relative_to(profile_dir).as_posix()
        if item.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        docs.append({"path": rel, "base_version": versions.get(rel, 0), "content": item.read_text(encoding="utf-8")})
    return docs


__all__ = ["ALLOWED_EXTENSIONS", "list_local_profile_docs"]
