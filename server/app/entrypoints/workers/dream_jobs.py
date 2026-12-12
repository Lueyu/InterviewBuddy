"""Automatic Dreaming is frozen by D1A; retain the worker callable contract."""
from datetime import datetime
from typing import Any
from app.ai.memory.long_term.dreaming import DreamingHooks


async def process_next_dream_job(
    factory: Any, worker_id: str, *, now: datetime | None = None,
    hooks: DreamingHooks | None = None,
) -> bool:
    """Never inspect workspaces or schedule generation, including historical opt-ins."""
    return False
