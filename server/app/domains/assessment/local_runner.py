"""In-process ephemeral grading runner for browser-local BYOK scoring runs."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.domains.assessment import jobs
from app.domains.assessment.worker import execute_claim, reconcile
from app.models import ScoringStep
from app.platform.runtime.local_byok import bind_local_byok, get_request_local_byok


def schedule_ephemeral_local_grading(run_id: int | None, run_meta: dict[str, Any] | None) -> bool:
    """Spawn an in-process task bound to the caller's ephemeral browser-local BYOK ContextVar."""
    if not run_id or not (run_meta or {}).get("ephemeral_local_byok"):
        return False
    captured_bundle = get_request_local_byok()
    if captured_bundle is None:
        return False

    from app.db import SessionLocal as eval_session_factory

    owner = f"local-byok-{run_id}"

    async def _run() -> None:
        retry_waits = 0
        with bind_local_byok(captured_bundle):
            for _ in range(64):
                async with eval_session_factory() as cs:
                    claim = await jobs.claim_step(cs, owner, only_run_id=run_id)
                if claim is not None:
                    await execute_claim(claim, owner, eval_session_factory)
                    continue
                # Check if any step is briefly waiting for RETRY_WAIT backoff before breaking.
                if retry_waits < 3:
                    async with eval_session_factory() as cs:
                        next_at = await cs.scalar(
                            select(ScoringStep.next_retry_at)
                            .where(
                                ScoringStep.run_id == run_id,
                                ScoringStep.status == "RETRY_WAIT",
                                ScoringStep.next_retry_at.is_not(None),
                            )
                            .order_by(ScoringStep.next_retry_at.asc())
                            .limit(1)
                        )
                    if next_at is not None:
                        now_utc = datetime.now(timezone.utc)
                        if next_at.tzinfo is None:
                            next_at = next_at.replace(tzinfo=timezone.utc)
                        delay = max(0.2, min((next_at - now_utc).total_seconds() + 0.25, 8.0))
                        retry_waits += 1
                        await asyncio.sleep(delay)
                        continue
                break
            await reconcile(eval_session_factory)

    asyncio.create_task(_run())
    return True
