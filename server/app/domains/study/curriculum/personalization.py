"""4-Layer "Know Me" Learner Personalization Packet & Bidirectional T2 Stale-Memory Loop.

Layers:
1. UnifiedTwinContext (`ProfileCard` 4 blocks + neutralized `agent.md` instructions)
2. Topic-scoped `ACTIVE` long-term memories (ranked by topic overlap + importance)
3. Empirical weakness & SRS signals (`SkillState`, negative `Evidence`, high-`lapses` `StudyCard`,
   and read-only `personal_notes_md` reference — never overwritten)
4. Reverse Correction Loop: source-code contradictions emit T2 `ToolInvocation` (`PENDING_APPROVAL`)
   for `propose_resource_change(kind='memory', op='update')` — never silently mutating memories.
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.long_term import AUTONOMOUS_WRITABLE_TYPES, SYSTEM_PROTECTED_TYPES
from app.domains.learning.twin_context import load_unified_twin_context
from app.models.evidence import Evidence
from app.models.memory import MemoryItem
from app.models.skill import SkillState
from app.models.study_notes import StudyCard, StudyNote
from app.models.tool_invocation import ToolInvocation

_TOPIC_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")
logger = logging.getLogger(__name__)
_RELEVANT_MTYPES = (
    "Identity",
    "CareerGoal",
    "StandingRule",
    "LearningPreference",
    "ProjectDecision",
    "ProjectUnderstanding",
    "ProjectIssue",
    "KnowledgeGapSignal",
    "Feedback",
    "WorkingFocus",
)


def _topic_tokens(*texts: str | None) -> set[str]:
    out: set[str] = set()
    for t in texts:
        if not t:
            continue
        for tok in _TOPIC_TOKEN_RE.findall(t.lower()):
            out.add(tok)
    return out


def _score_memory_relevance(mem: MemoryItem, query_tokens: set[str]) -> tuple[float, float]:
    content_l = f"{mem.mtype} {mem.slot_key or ''} {mem.content or ''}".lower()
    overlap = sum(1 for tok in query_tokens if tok in content_l)
    core_bonus = 1.5 if mem.tier == MemoryItem.TIER_CORE else (0.5 if mem.mtype in {"ProjectDecision", "KnowledgeGapSignal", "Feedback"} else 0.0)
    return (overlap * 2.0 + core_bonus + float(mem.importance or 0.5), float(mem.id))


async def build_learner_personalization_packet(
    db: AsyncSession,
    workspace_id: int,
    *,
    topic: str,
    external_key: str | None = None,
    domain_id: str | None = None,
    note_id: int | None = None,
    pack_id: str | None = None,
) -> dict[str, Any]:
    """Assemble the 4-layer Learner Personalization Packet for Curriculum Authoring."""
    # Layer 1: Unified Digital Twin Context (ProfileCard + agent.md)
    twin = await load_unified_twin_context(db, workspace_id, pack_id=pack_id)
    twin_brief = twin.to_brief_dict(max_item_chars=240, max_agent_md_chars=1200)

    # Layer 2: Topic-scoped ACTIVE long-term memories
    q_tokens = _topic_tokens(topic, external_key, domain_id)
    mem_rows = list(
        (
            await db.scalars(
                select(MemoryItem)
                .where(
                    MemoryItem.workspace_id == workspace_id,
                    MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                    MemoryItem.mtype.in_(_RELEVANT_MTYPES),
                )
                .order_by(desc(MemoryItem.importance), desc(MemoryItem.updated_at))
                .limit(60)
            )
        ).all()
    )
    ranked_mems = sorted(mem_rows, key=lambda m: _score_memory_relevance(m, q_tokens), reverse=True)[:14]
    topic_memories = [
        {
            "memory_id": int(m.id),
            "mtype": m.mtype,
            "tier": m.tier,
            "slot_key": m.slot_key,
            "source": m.source,
            "content": str(m.content or "")[:360],
        }
        for m in ranked_mems
    ]

    # Layer 3: Empirical weakness & SRS signals
    skill_rows = list(
        (
            await db.scalars(
                select(SkillState)
                .where(SkillState.workspace_id == workspace_id)
                .order_by(SkillState.estimated_level.asc().nullsfirst())
                .limit(12)
            )
        ).all()
    )
    weak_skills = [
        {
            "skill_key": st.skill.key if st.skill else str(st.skill_id),
            "skill_name": st.skill.name if st.skill else "",
            "estimated_level": st.estimated_level,
            "status": st.status,
            "confidence": round(float(st.confidence or 0.0), 2),
        }
        for st in skill_rows
        if st.status in {SkillState.STATUS_BELOW_TARGET, SkillState.STATUS_NEEDS_VALIDATION}
        or (st.estimated_level is not None and st.estimated_level < 3.5)
    ][:6]

    ev_rows = list(
        (
            await db.scalars(
                select(Evidence)
                .where(Evidence.workspace_id == workspace_id, Evidence.support < 0.0)
                .order_by(desc(Evidence.created_at))
                .limit(8)
            )
        ).all()
    )
    low_score_evidence = [
        {
            "short_code": ev.short_code,
            "kind": ev.kind,
            "title": str(ev.title or "")[:140],
            "detail": str(ev.detail or "")[:240],
            "support": round(float(ev.support), 2),
        }
        for ev in ev_rows
    ]

    card_stmt = select(StudyCard).where(
        StudyCard.workspace_id == workspace_id,
        StudyCard.status == "ACTIVE",
    )
    if note_id is not None:
        card_stmt = card_stmt.where(StudyCard.note_id == note_id)
    card_rows = list(
        (await db.scalars(card_stmt.order_by(desc(StudyCard.lapses), StudyCard.stage.asc()).limit(10))).all()
    )
    weak_cards = [
        {
            "external_card_key": c.external_card_key,
            "knowledge_point": c.knowledge_point,
            "card_kind": c.card_kind,
            "lapses": int(c.lapses or 0),
            "stage": int(c.stage or 0),
            "weak_tags": list(c.weak_tags or [])[:6],
        }
        for c in card_rows
        if int(c.lapses or 0) > 0 or bool(c.weak_tags)
    ][:6]

    personal_notes_excerpt = ""
    note_exam_gaps: list[dict[str, Any]] = []
    if note_id is not None:
        note_row = await db.scalar(
            select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id)
        )
        if note_row and (note_row.personal_notes_md or "").strip():
            personal_notes_excerpt = str(note_row.personal_notes_md).strip()[:2000]
        try:
            from app.domains.assessment.exams.note_mastery import build_note_mastery_loop_summary

            loop_sum = await build_note_mastery_loop_summary(db, workspace_id, note_id)
            for g in (loop_sum.get("latest_gaps") or [])[:5]:
                note_exam_gaps.append({
                    "exam_id": g["exam_id"],
                    "phase": g["phase"],
                    "order_no": g["order_no"],
                    "question": str(g.get("question_title") or "")[:140],
                    "missed_points": list(g.get("missed_points") or [])[:4],
                    "zero_criteria": list(g.get("zero_criteria") or [])[:3],
                    "critical_errors": list(g.get("critical_errors") or [])[:3],
                })
        except Exception as exc:
            logger.warning("Failed to load note_exam_gaps for note=%s: %s", note_id, type(exc).__name__)
            note_exam_gaps = []

    target_focus = twin_brief.get("target_focus") or []
    pinned_habits = twin_brief.get("pinned_habits") or []

    return {
        "authority_hierarchy": "SOURCE_CODE > EMPIRICAL_EXAM > USER_MEMORY",
        "pack_id": twin.pack_id,
        "target_role": target_focus[0] if target_focus else "",
        "twin_profile": twin_brief,
        "pinned_habits": pinned_habits,
        "topic_memories": topic_memories,
        "weakness_signals": {
            "weak_skills": weak_skills,
            "low_score_evidence": low_score_evidence,
            "high_lapse_cards": weak_cards,
            **({"note_exam_gaps": note_exam_gaps} if note_exam_gaps else {}),
        },
        "personal_notes_readonly_excerpt": personal_notes_excerpt,
        "personal_notes_policy": "READ_ONLY_NEVER_OVERWRITE",
    }


async def create_stale_memory_proposals(
    db: AsyncSession,
    workspace_id: int,
    *,
    task_id: int,
    proposals: list[dict[str, Any]],
    session_id: int | None = None,
) -> list[dict[str, Any]]:
    """Convert verified code-vs-memory contradictions into T2 `ToolInvocation` (`PENDING_APPROVAL`) proposals."""
    created: list[dict[str, Any]] = []
    seen_mem_ids: set[int] = set()

    for raw in (proposals or [])[:8]:
        if not isinstance(raw, dict):
            continue
        mid = raw.get("memory_id")
        if not isinstance(mid, int) or mid <= 0 or mid in seen_mem_ids:
            continue
        suggested = str(raw.get("suggested_content") or raw.get("verified_code_fact") or "").strip()
        if not suggested or len(suggested) > 2000:
            continue
        row = await db.scalar(
            select(MemoryItem).where(
                MemoryItem.id == mid,
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
            )
        )
        if row is None or row.mtype in SYSTEM_PROTECTED_TYPES or row.mtype not in AUTONOMOUS_WRITABLE_TYPES:
            continue
        if suggested == (row.content or "").strip():
            continue
        seen_mem_ids.add(mid)

        code_ref = str(raw.get("code_ref") or "").strip()[:160]
        old_claim = str(raw.get("old_claim") or row.content or "").strip()[:260]
        verified_fact = str(raw.get("verified_code_fact") or suggested).strip()[:260]
        digest = hashlib.sha256(f"curriculum_stale_mem:{workspace_id}:{task_id}:{mid}".encode("utf-8")).hexdigest()[:40]
        idem_key = f"cur_stale_mem:{digest}"

        existing_inv = await db.scalar(
            select(ToolInvocation).where(
                ToolInvocation.workspace_id == workspace_id,
                ToolInvocation.idempotency_key == idem_key,
            )
        )
        if existing_inv is not None:
            created.append({"invocation_id": existing_inv.id, "memory_id": mid, "status": existing_inv.status})
            continue

        reason = f"精讲任务 #{task_id} 源码核对发现记忆已过期（证据：{code_ref or '磁盘源码'}）"
        inv = ToolInvocation(
            workspace_id=workspace_id,
            session_id=session_id,
            tool_call_id=f"curriculum_stale_mem:{task_id}:{mid}",
            tool_name="propose_resource_change",
            side_effect_level="PROPOSAL_WRITE",
            idempotency_key=idem_key,
            status=ToolInvocation.STATUS_PENDING,
            arguments_json={
                "kind": "memory",
                "op": "update",
                "params": {
                    "memory_id": mid,
                    "content": suggested,
                    "reason": reason,
                },
            },
            summary_json={
                "title": f"更新过期记忆 #{mid}（以最新源码为准）",
                "summary": f"旧记忆：{old_claim[:100]} -> 源码实证：{verified_fact[:120]}",
                "resource_kind": "memory",
                "resource_op": "update",
                "memory_id": mid,
                "old_content": row.content,
                "suggested_content": suggested,
                "code_ref": code_ref,
                "source_task_id": task_id,
                "risk_tier": "T2",
                "requires_approval": True,
            },
        )
        db.add(inv)
        await db.flush()
        created.append({
            "invocation_id": inv.id,
            "memory_id": mid,
            "status": inv.status,
            "code_ref": code_ref,
            "old_claim": old_claim,
            "suggested_content": suggested,
        })

    return created


__all__ = [
    "build_learner_personalization_packet",
    "create_stale_memory_proposals",
]
