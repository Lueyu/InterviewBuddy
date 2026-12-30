"""Opportunity-streak state machine for Pack-driven delivery habits."""
from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy.engine import PolicyEngine, PolicyTarget
from app.ai.packs.loader import load_packs_from_dir, resolve_packs_root
from app.ai.telemetry.tracing import emit_event
from app.domains.config_control.audit import record_config_audit
from app.models import MemoryItem

STATUS_OBSERVED_ONCE = "ObservedOnce"
STATUS_PINNED_ACTIVE = "PinnedActive"
STATUS_MASTERED_RETIRED = "MasteredRetired"
DEFAULT_CLEAN_OPPORTUNITY_THRESHOLD = 3


@lru_cache(maxsize=1)
def _packs_by_id():
    return {pack.manifest.id: pack for pack in load_packs_from_dir(resolve_packs_root())}


def _load_pack_habit_spec(pack_id: str, habit_id: str):
    loaded = _packs_by_id().get(pack_id)
    if loaded is None or loaded.delivery_habits is None:
        raise ValueError(f"Pack {pack_id!r} has no delivery_habits registry loaded")
    for spec in loaded.delivery_habits.habits:
        if spec.id == habit_id:
            return spec
    raise ValueError(f"Unknown delivery habit {habit_id!r} for pack {pack_id!r}")


async def record_habit_turn_observation(
    session: AsyncSession,
    workspace_id: int,
    *,
    habit_id: str,
    session_id: int,
    scenario: str,
    hit: bool,
    user_quote: str | None = None,
    user_answer: str | None = None,
    pack_id: str = "ai-engineering",
    clean_threshold: int = DEFAULT_CLEAN_OPPORTUNITY_THRESHOLD,
) -> MemoryItem | None:
    """Advance delivery_habit state machine using Pack applies_to opportunity turns."""
    spec = _load_pack_habit_spec(pack_id, habit_id)
    slot_key = f"delivery_habit:{habit_id}"[:64]
    existing = await session.scalar(
        select(MemoryItem).where(
            MemoryItem.workspace_id == workspace_id,
            MemoryItem.mtype == "Feedback",
            MemoryItem.slot_key == slot_key,
            MemoryItem.status != MemoryItem.STATUS_DISMISSED,
        )
    )
    now = datetime.now(timezone.utc)

    if hit:
        quote = str(user_quote or "").strip()
        if not quote:
            return existing
        if user_answer is not None and quote not in user_answer:
            return existing

        if existing is None:
            meta: dict[str, Any] = {
                "category": "delivery_habit",
                "habit_id": habit_id,
                "pack_id": pack_id,
                "label": spec.title_zh,
                "title_en": spec.title_en,
                "fix_hint_zh": spec.fix_hint_zh,
                "status": STATUS_OBSERVED_ONCE,
                "occurrence_count": 1,
                "opportunity_streak_clean": 0,
                "post_retire_hits": 0,
                "evidence_quotes": [{"quote": quote[:160], "session_id": session_id, "scenario": scenario}],
                "session_ids": [session_id],
                "retired_pending_notice": False,
                "provenance": "coach_observation",
            }
            row = MemoryItem(
                workspace_id=workspace_id,
                mtype="Feedback",
                content=f"表达习惯[{spec.title_zh}]：原话「{quote[:80]}」",
                tier=MemoryItem.TIER_LONG_TERM,
                slot_key=slot_key,
                source="coach_observation",
                source_ref=f"session:{session_id}",
                status=MemoryItem.STATUS_ACTIVE,
                meta=meta,
                confirmed_at=now,
                freshness="CURRENT",
            )
            session.add(row)
            await session.flush()
            return row

        meta = dict(existing.meta or {})
        current_status = str(meta.get("status") or STATUS_OBSERVED_ONCE)
        session_ids = list(meta.get("session_ids") or [])
        quotes = list(meta.get("evidence_quotes") or [])
        if len(quotes) < 8:
            quotes.append({"quote": quote[:160], "session_id": session_id, "scenario": scenario})
        is_new_session = session_id not in session_ids
        if is_new_session:
            session_ids.append(session_id)

        if current_status == STATUS_OBSERVED_ONCE:
            if is_new_session:
                occ = int(meta.get("occurrence_count") or 1) + 1
                meta["occurrence_count"] = occ
                if occ >= 2:
                    meta["status"] = STATUS_PINNED_ACTIVE
            meta["opportunity_streak_clean"] = 0
        elif current_status == STATUS_PINNED_ACTIVE:
            if is_new_session:
                meta["occurrence_count"] = int(meta.get("occurrence_count") or 2) + 1
            meta["opportunity_streak_clean"] = 0
        elif current_status == STATUS_MASTERED_RETIRED:
            post_hits = int(meta.get("post_retire_hits") or 0) + 1
            meta["post_retire_hits"] = post_hits
            meta["opportunity_streak_clean"] = 0
            meta["retired_pending_notice"] = False
            if post_hits >= 2:
                meta["status"] = STATUS_PINNED_ACTIVE
                meta["post_retire_hits"] = 0
                meta["occurrence_count"] = int(meta.get("occurrence_count") or 2) + 1

        meta["session_ids"] = session_ids[-20:]
        meta["evidence_quotes"] = quotes[-8:]
        existing.content = f"表达习惯[{spec.title_zh}]：原话「{quote[:80]}」"
        existing.meta = meta
        existing.updated_at = now
        existing.revision = int(existing.revision or 1) + 1
        await session.flush()
        return existing

    # Clean turn (`hit=False`): ONLY advance opportunity streak when scenario applies_to this habit.
    if existing is None:
        return None
    meta = dict(existing.meta or {})
    current_status = str(meta.get("status") or STATUS_OBSERVED_ONCE)
    scenario_clean = str(scenario or "").strip()
    if current_status == STATUS_PINNED_ACTIVE and scenario_clean in spec.applies_to:
        streak = int(meta.get("opportunity_streak_clean") or 0) + 1
        meta["opportunity_streak_clean"] = streak
        if streak >= max(1, int(clean_threshold)):
            meta["status"] = STATUS_MASTERED_RETIRED
            meta["retired_pending_notice"] = True
            meta["post_retire_hits"] = 0
            existing.meta = meta
            existing.updated_at = now
            await session.flush()
            await emit_event(
                session,
                workspace_id,
                "twin.habit_retired",
                {
                    "habit_id": habit_id,
                    "label": spec.title_zh,
                    "opportunity_streak_clean": streak,
                    "session_id": session_id,
                },
                "memory",
                existing.id,
            )
            return existing
        existing.meta = meta
        existing.updated_at = now
        await session.flush()
    return existing


async def peek_retired_habit_notices(session: AsyncSession, workspace_id: int) -> list[dict[str, Any]]:
    """Read pending habit-retirement notifications without mutating the session."""
    rows = (
        await session.scalars(
            select(MemoryItem).where(
                MemoryItem.workspace_id == workspace_id, MemoryItem.mtype == "Feedback",
                MemoryItem.slot_key.like("delivery_habit:%"), MemoryItem.status == MemoryItem.STATUS_ACTIVE,
            )
        )
    ).all()
    notices: list[dict[str, Any]] = []
    for row in rows:
        meta = dict(row.meta or {})
        if meta.get("status") == STATUS_MASTERED_RETIRED and meta.get("retired_pending_notice"):
            hid = str(meta.get("habit_id") or "")
            label = str(meta.get("label") or hid)
            notices.append({
                "memory_id": row.id, "habit_id": hid, "label": label,
                "message": f"习惯已改进毕业[{label}]：连续 {meta.get('opportunity_streak_clean', 3)} 次真实作答保持清晰表达，后续不再反复提醒。",
            })
    return notices


async def ack_retired_habit_notices(session: AsyncSession, workspace_id: int, memory_ids: Sequence[int]) -> int:
    """Clear `retired_pending_notice` flag for acknowledged delivery-habit memories."""
    clean_ids = [int(mid) for mid in memory_ids if mid]
    if not clean_ids:
        return 0
    rows = (await session.scalars(select(MemoryItem).where(MemoryItem.workspace_id == workspace_id, MemoryItem.id.in_(clean_ids)))).all()
    now, acked = datetime.now(timezone.utc), 0
    for row in rows:
        meta = dict(row.meta or {})
        if meta.get("retired_pending_notice"):
            meta["retired_pending_notice"] = False
            row.meta, row.updated_at = meta, now
            acked += 1
    if acked:
        await session.flush()
    return acked


async def pop_retired_habit_notices(session: AsyncSession, workspace_id: int) -> list[dict[str, Any]]:
    """Consume pending habit-retirement notifications so they appear once on next turn."""
    notices = await peek_retired_habit_notices(session, workspace_id)
    if notices:
        await ack_retired_habit_notices(session, workspace_id, [int(n["memory_id"]) for n in notices if n.get("memory_id")])
    return notices


async def dismiss_habit_observation(
    session: AsyncSession,
    workspace_id: int,
    memory_id: int,
    *,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    pack_id: str = "ai-engineering",
    record_audit: bool = True,
) -> dict[str, Any]:
    """Handle '这条不准' dismissal through PolicyEngine (T1) and ConfigAuditLog."""
    decision = PolicyEngine().decide(
        principal,
        runtime,
        None,
        PolicyTarget(name="twin.habit.dismiss", risk="T1", undo_supported=True, target_kind="resource_op"),
    )
    if decision.kind != "allow":
        raise PermissionError(f"Policy denied dismissing habit observation: {decision.message}")

    row = await session.scalar(
        select(MemoryItem)
        .where(
            MemoryItem.id == memory_id,
            MemoryItem.workspace_id == workspace_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or (row.meta or {}).get("category") != "delivery_habit":
        raise ValueError(f"Delivery habit memory {memory_id} not found in workspace {workspace_id}")

    meta = dict(row.meta or {})
    prev_status = row.status
    prev_habit_status = str(meta.get("status") or STATUS_OBSERVED_ONCE)
    before_snapshot = {"status": prev_status, "meta": dict(meta)}

    if prev_habit_status == STATUS_PINNED_ACTIVE:
        meta["status"] = STATUS_OBSERVED_ONCE
        meta["occurrence_count"] = 1
        meta["opportunity_streak_clean"] = 0
        row.meta = meta
        next_status = MemoryItem.STATUS_ACTIVE
        next_habit_status = STATUS_OBSERVED_ONCE
    else:
        meta["status"] = MemoryItem.STATUS_DISMISSED
        row.meta = meta
        row.status = MemoryItem.STATUS_DISMISSED
        next_status = MemoryItem.STATUS_DISMISSED
        next_habit_status = MemoryItem.STATUS_DISMISSED

    row.updated_at = datetime.now(timezone.utc)
    row.revision = int(row.revision or 1) + 1
    await session.flush()

    if record_audit:
        await record_config_audit(
            session,
            workspace_id=workspace_id,
            domain="twin",
            action="twin.habit.dismiss",
            summary=f"标记表达习惯观察「{meta.get('label') or meta.get('habit_id')}」不准确 ({prev_habit_status} -> {next_habit_status})",
            risk_tier="T1",
            target_ref=f"memory:{row.id}",
            before=before_snapshot,
            after={"status": next_status, "meta": dict(meta)},
            undo_supported=True,
            actor_account_id=principal.account_id,
        )
    return {
        "memory_id": row.id,
        "habit_id": meta.get("habit_id"),
        "status": next_status,
        "habit_status": next_habit_status,
    }


async def list_delivery_habits(
    session: AsyncSession,
    workspace_id: int,
    *,
    include_dismissed: bool = False,
) -> list[dict[str, Any]]:
    """Return active or all recorded delivery habit rows for TwinProfile & ProfileCard."""
    stmt = select(MemoryItem).where(
        MemoryItem.workspace_id == workspace_id,
        MemoryItem.mtype == "Feedback",
        MemoryItem.slot_key.like("delivery_habit:%"),
    )
    if not include_dismissed:
        stmt = stmt.where(MemoryItem.status != MemoryItem.STATUS_DISMISSED)
    rows = (await session.scalars(stmt.order_by(MemoryItem.updated_at.desc(), MemoryItem.id.desc()))).all()
    out: list[dict[str, Any]] = []
    for row in rows:
        meta = dict(row.meta or {})
        quotes = meta.get("evidence_quotes") or []
        latest_quote = quotes[-1]["quote"] if quotes and isinstance(quotes[-1], dict) else ""
        out.append(
            {
                "memory_id": row.id,
                "habit_id": str(meta.get("habit_id") or ""),
                "label": str(meta.get("label") or meta.get("habit_id") or ""),
                "status": str(meta.get("status") or STATUS_OBSERVED_ONCE),
                "occurrence_count": int(meta.get("occurrence_count") or 1),
                "opportunity_streak_clean": int(meta.get("opportunity_streak_clean") or 0),
                "quote": latest_quote,
                "quotes": quotes,
                "memory_status": row.status,
            }
        )
    return out


__all__ = [
    "DEFAULT_CLEAN_OPPORTUNITY_THRESHOLD",
    "STATUS_MASTERED_RETIRED",
    "STATUS_OBSERVED_ONCE",
    "STATUS_PINNED_ACTIVE",
    "dismiss_habit_observation",
    "list_delivery_habits",
    "pop_retired_habit_notices",
    "record_habit_turn_observation",
]
