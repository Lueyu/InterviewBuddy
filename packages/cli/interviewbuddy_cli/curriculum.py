"""CLI curriculum lesson importer (`interviewbuddy curriculum import <file-or-dir>`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx


def load_curriculum_items_from_path(target: Path) -> list[dict[str, Any]]:
    """Load one JSON file or a sorted directory of JSON curriculum files into a flat lesson list."""
    resolved = target.expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Path not found: {resolved}")

    files = sorted(resolved.glob("*.json")) if resolved.is_dir() else [resolved]
    if not files:
        raise ValueError(f"No .json curriculum files found in {resolved}")

    items: list[dict[str, Any]] = []
    for path in files:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            for entry in raw["items"]:
                if not isinstance(entry, dict):
                    raise ValueError(f"Invalid item inside {path.name}: expected JSON object")
                items.append(entry)
        elif isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, dict):
                    raise ValueError(f"Invalid item inside {path.name}: expected JSON object")
                items.append(entry)
        elif isinstance(raw, dict):
            items.append(raw)
        else:
            raise ValueError(f"Invalid curriculum JSON in {path.name}: expected object or array")
    if not items:
        raise ValueError("Curriculum JSON contains zero lesson items.")
    return items


def push_curriculum_items(
    items: list[dict[str, Any]],
    *,
    server_url: str,
    auth_token: str | None = None,
    workspace_slug: str | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """POST curriculum items in bounded batches (<=50) to `/api/v1/study/curriculum/import`."""
    base = server_url.rstrip("/")
    url = f"{base}/api/v1/study/curriculum/import"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    if workspace_slug:
        headers["X-Workspace"] = workspace_slug

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=30.0)
    totals = {"imported": 0, "updated": 0, "unchanged": 0, "items": []}
    try:
        for i in range(0, len(items), 50):
            batch = items[i : i + 50]
            resp = client.post(url, json={"items": batch}, headers=headers)
            if resp.status_code >= 400:
                detail = resp.text[:400]
                raise RuntimeError(f"HTTP {resp.status_code}: {detail}")
            data = resp.json()
            totals["imported"] += int(data.get("imported", 0))
            totals["updated"] += int(data.get("updated", 0))
            totals["unchanged"] += int(data.get("unchanged", 0))
            totals["items"].extend(data.get("items") or [])
    finally:
        if own_client:
            client.close()
    return totals
