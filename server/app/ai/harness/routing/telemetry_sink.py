"""意图路由决策独立事务审计日志落库（B2）。"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from uuid import uuid4
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from app.ai.harness.routing.spec_loader import INTENT_ROUTER_VERSION, HybridRouteDecision, load_shared_intent_spec
from app.db import SessionLocal
from app.models import DecisionRecord

logger = logging.getLogger(__name__)

async def record_routing_decision(
    session: Any,
    *,
    workspace_id: int,
    message_id: int | None,
    attempt: int = 1,
    question: str,
    decision: HybridRouteDecision,
) -> int | None:
    """Idempotently persist an Observatory-compatible `DecisionRecord` using `ON CONFLICT DO NOTHING`."""
    if not isinstance(session, AsyncSession):
        return None
    _, shared_sha = load_shared_intent_spec()
    short_code = (
        f"RT-{message_id}-{attempt}"
        if message_id is not None
        else f"RT-{uuid4().hex[:10].upper()}"
    )[:32]
    chosen = f"{decision.role}:{decision.action}" + (
        f":{decision.panel_intent}" if decision.panel_intent else ""
    )
    evidence_refs = [
        f"tier:{decision.tier_used}",
        f"route_mode:{decision.route_mode}",
        f"cache_hit:{'true' if decision.cache_hit else 'false'}",
        f"confidence:{decision.confidence:.2f}",
        f"rule:{decision.matched_rule_id or 'none'}",
        f"spec:{shared_sha[:12]}",
    ]
    if decision.needs_clarification:
        evidence_refs.append("gate:clarify")

    stmt = (
        pg_insert(DecisionRecord)
        .values(
            short_code=short_code,
            workspace_id=workspace_id,
            trace_id=None,
            question=(question or "")[:500],
            chosen=chosen[:300],
            alternatives=list(getattr(decision, "alternatives", ()) or ()),
            evidence_refs=evidence_refs,
            rationale=str(getattr(decision, "rationale", "") or ""),
        )
        .on_conflict_do_nothing(index_elements=["short_code"])
        .returning(DecisionRecord.id)
    )
    inserted_id = await session.scalar(stmt)
    if inserted_id is not None:
        return int(inserted_id)
    existing = await session.scalar(
        select(DecisionRecord.id).where(DecisionRecord.short_code == short_code)
    )
    return int(existing) if existing is not None else None


async def record_routing_decision_isolated(
    *,
    workspace_id: int,
    message_id: int | None,
    attempt: int = 1,
    question: str,
    decision: HybridRouteDecision,
    session_factory: Any = None,
) -> int | None:
    """Persist `DecisionRecord` in a dedicated short-lived session so `_load_turn` stays 100% read-only."""
    if session_factory is None:
        from app.db import SessionLocal as default_factory

        session_factory = default_factory

    try:
        from sqlalchemy import text

        async with session_factory() as audit_session:
            await audit_session.execute(text("SET LOCAL lock_timeout = '1s'"))
            rec_id = await record_routing_decision(
                audit_session,
                workspace_id=workspace_id,
                message_id=message_id,
                attempt=attempt,
                question=question,
                decision=decision,
            )
            await audit_session.commit()
            return rec_id
    except Exception as exc:
        logger.warning("routing DecisionRecord persistence skipped (%s)", type(exc).__name__)
        return None
