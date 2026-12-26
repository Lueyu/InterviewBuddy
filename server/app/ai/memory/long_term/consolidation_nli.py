"""Savepoint-safe HNSW + NLI helpers for post-turn autonomous memory consolidation (Slice 1A)."""
from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.memory.long_term.nli_resolver import (
    _verdict_dict,
    find_similar_active_memories_pgvector,
    resolve_memory_conflict_nli,
)
from app.ai.memory.long_term.taxonomy import eligible
from app.models import MemoryItem
from app.platform.security.outbound import OutboundPolicyError

_log = logging.getLogger(__name__)

IMPLICIT_AUTO_ACTIVE_MIN_CONFIDENCE = 0.75


class ConsolidationOp(BaseModel):
    action: Literal["ADD", "UPDATE", "MERGE", "FORGET", "NOOP"] = "NOOP"
    mtype: Literal[
        "Identity", "StandingRule", "WorkingFocus", "EpisodicNote", "CareerGoal",
        "Preference", "LearningPreference", "ProjectDecision", "KnowledgeGapSignal", "Feedback",
    ] = "EpisodicNote"
    tier: Literal["core", "long_term", "short_term"] = "long_term"
    content: str = Field(default="", max_length=600)
    slot_key: str | None = Field(default=None, max_length=64)
    target_memory_id: int | None = Field(default=None, gt=0)
    ttl_days: int | None = Field(default=None, ge=1, le=90)
    importance: float = Field(default=0.82, ge=0.1, le=1.0)
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=200)


class ConsolidationBatch(BaseModel):
    operations: list[ConsolidationOp] = Field(default_factory=list, max_length=5)


MEMORY_CONSOLIDATOR_SYSTEM = (
    "You are InterviewBuddy's Memory 2.0 curator. Save high-value, cross-session user facts automatically:\n"
    "1. Capability & Blindspot Evolution (`KnowledgeGapSignal`, `Feedback`): concrete technical blindspots or mastery upgrades.\n"
    "2. Project Ownership & Trade-offs (`ProjectDecision`): what the user personally designed/decided and real metrics.\n"
    "3. Core Profile & Constraints (`Identity`, `CareerGoal` -> `tier=core` for Identity/StandingRule): target role, seniority, timeline.\n"
    "4. Working Focus & Coaching Rules (`WorkingFocus` [short_term, ttl_days=14], `StandingRule`, `LearningPreference`, `Preference`).\n\n"
    "ANTI-POLLUTION & CALIBRATION RULES (return {\"operations\": []} when no durable user fact exists):\n"
    "- Set `confidence` honestly in [0.0, 1.0]: >= 0.80 for clear self-stated facts/goals/decisions/preferences/weaknesses; "
    "< 0.70 for vague speculation or tentative chatter.\n"
    "- NEVER store pure greetings, slash commands, raw questions, README marketing copy, empty placeholders, or raw `[Grill 场景 ...]` headers.\n"
    "- NEVER emit `FORGET` unless `turn_intent` is `explicit_correction`.\n"
    "- When a new statement updates or contradicts an item in `existing_active_memories`, prefer `UPDATE` with `target_memory_id`.\n"
    "- Write concise third-person Chinese (or user's language) statements (<= 160 chars). Return ONLY valid JSON {\"operations\": [...]}.\n"
    + SOURCE_AUTHORITY_CONTRACT
)


async def load_consolidation_active_context(
    session: AsyncSession,
    *,
    workspace_id: int,
    user_text: str,
    writable_types: Sequence[str] | frozenset[str],
    now: Any,
    recent_limit: int = 12,
    semantic_limit: int = 8,
    max_total: int = 16,
) -> list[MemoryItem]:
    """Combine semantic pgvector neighbors with recent writable active memories inside a savepoint."""
    writable_tuple = tuple(sorted(set(writable_types)))
    if not writable_tuple:
        return []
    writable_set = set(writable_tuple)
    merged: list[MemoryItem] = []
    seen_ids: set[int] = set()

    try:
        async with session.begin_nested():
            semantic_pairs = await find_similar_active_memories_pgvector(
                session,
                workspace_id=workspace_id,
                content=user_text,
                mtype=None,
                limit=semantic_limit,
            )
            for row, _ in semantic_pairs:
                if row.id is not None and row.id not in seen_ids and row.mtype in writable_set and eligible(row, now=now):
                    seen_ids.add(row.id)
                    merged.append(row)
    except Exception as exc:
        _log.warning("Semantic consolidation context lookup fell back to recency (%s)", type(exc).__name__)

    recent_rows = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.freshness == "CURRENT",
                MemoryItem.mtype.in_(writable_tuple),
                or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now),
            )
            .order_by(MemoryItem.confirmed_at.desc().nullslast(), MemoryItem.id.desc())
            .limit(max(recent_limit, 20))
        )
    ).all()
    for row in recent_rows:
        if row.id is not None and row.id not in seen_ids and eligible(row, now=now):
            seen_ids.add(row.id)
            merged.append(row)
            if len(merged) >= max_total:
                break
    return merged[:max_total]


async def resolve_consolidation_op_nli(
    session: AsyncSession,
    *,
    workspace_id: int,
    mtype: str,
    content: str,
    slot_key: str,
    is_correction: bool,
    protected_types: Sequence[str] | frozenset[str],
    adapter: AgentAdapter | None = None,
    llm_config: Mapping[str, Any] | None = None,
    billing_scope: BillingScope | None = None,
    sim_threshold: float = 0.55,
    exclude_ids: Collection[int] = (),
) -> dict[str, Any]:
    """Run pgvector HNSW neighbor lookup + NLI verdict for one consolidated op without silent auto-supersede."""
    try:
        async with session.begin_nested():
            neighbors = await find_similar_active_memories_pgvector(
                session,
                workspace_id=workspace_id,
                content=content,
                mtype=None,
                limit=5,
                exclude_ids=exclude_ids,
            )
    except Exception as exc:
        _log.warning("NLI neighbor lookup failed; degrading safely without auto-supersede (%s)", type(exc).__name__)
        return {**_verdict_dict("ADD", None, "neighbor_lookup_failed", 0.5, 0.0, "degraded_nli_error"), "degraded": True}

    if not neighbors:
        return {**_verdict_dict("ADD", None, "no_active_neighbors", 0.95, 0.0, "empty_neighbors"), "degraded": False}

    trace = (getattr(session, "info", None) or {}).get("last_memory_neighbor_trace") or {}
    backend = str(trace.get("backend") or "")
    eff_threshold = min(sim_threshold, 0.10) if backend.startswith("lexical_fallback") else sim_threshold

    try:
        verdict = await resolve_memory_conflict_nli(
            {
                "mtype": mtype,
                "content": content,
                "semantic_topic": slot_key,
                "is_correction": is_correction,
            },
            neighbors,
            adapter=adapter,
            llm_config=llm_config,
            billing_scope=billing_scope,
            sim_threshold=eff_threshold,
            allow_offline_supersede=False,
        )
    except (BudgetPolicyError, OutboundPolicyError):
        raise
    except Exception as exc:
        _log.warning("NLI conflict resolution failed; degrading safely without auto-supersede (%s)", type(exc).__name__)
        return {**_verdict_dict("ADD", None, "nli_call_failed", 0.5, 0.0, "degraded_nli_error"), "degraded": True}

    degraded = str(verdict.get("mode") or "").startswith("degraded_")
    target_id = verdict.get("target_memory_id")
    if verdict["decision"] == "SUPERSEDE" and isinstance(target_id, int):
        matched = next((item for item, _ in neighbors if item.id == target_id), None)
        if matched is None or matched.mtype in protected_types:
            return {
                **_verdict_dict("ADD", None, "protected_nli_target_skipped", verdict["confidence"], verdict["cosine_similarity"], "guarded"),
                "degraded": degraded,
            }
    return {**verdict, "degraded": degraded}


__all__ = ["load_consolidation_active_context", "resolve_consolidation_op_nli"]
