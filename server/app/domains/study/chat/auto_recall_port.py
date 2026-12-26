"""Study ORM adapter for `AutoRecallStorePort` — isolates `ai/harness/context/auto_recall.py` from SQLAlchemy."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from sqlalchemy import and_, desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.long_term.conflict import _default_rank_memories
from app.ai.memory.long_term.taxonomy import CHAT_MEMORY_TYPES, CORE_DEFAULT_TYPES, eligible
from app.models import (
    Exam,
    ExamAnswer,
    ExamQuestion,
    KnowledgeDocument,
    KnowledgeLink,
    MemoryItem,
    Project,
    ProjectCard,
    Question,
    Skill,
    StudyNote,
)


def _as_utc(value: datetime) -> datetime:
    """Normalize naive datetimes to UTC so asyncpg TIMESTAMPTZ filters never raise DataError."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _snapshot_memory_for_ranking(mem: MemoryItem) -> Any:
    """Create a detached read-only snapshot so worker-thread ranking never mutates ORM instances."""
    return SimpleNamespace(
        id=mem.id,
        workspace_id=mem.workspace_id,
        mtype=mem.mtype,
        content=str(mem.content or ""),
        source=mem.source,
        tier=getattr(mem, "tier", MemoryItem.TIER_LONG_TERM),
        importance=getattr(mem, "importance", None),
        extract_confidence=getattr(mem, "extract_confidence", None),
        confirmed_at=getattr(mem, "confirmed_at", None),
        created_at=getattr(mem, "created_at", None),
        updated_at=getattr(mem, "updated_at", None),
        embedding_model=str(getattr(mem, "embedding_model", "") or ""),
        embedding_json=list(mem.embedding_json) if isinstance(mem.embedding_json, list) else None,
        meta=dict(mem.meta) if isinstance(mem.meta, dict) else {},
    )


class SqlAlchemyAutoRecallStore:
    """ORM-backed implementation of `AutoRecallStorePort` using unified long-term memory ranking."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def load_active_memories(
        self,
        workspace_id: int,
        *,
        query: str = "",
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(int(limit), 200))
        active_mems = (
            await self._session.scalars(
                select(MemoryItem)
                .where(
                    MemoryItem.workspace_id == workspace_id,
                    MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                    MemoryItem.slot_key.is_distinct_from("twin:friction_signals"),
                )
                .order_by(desc(MemoryItem.importance), desc(MemoryItem.updated_at), desc(MemoryItem.id))
                .limit(bounded_limit)
            )
        ).all()
        if not active_mems:
            return []

        semantic_scores: dict[int, float] = {}
        clean_q = str(query or "").strip()
        if clean_q:
            # Exclude already prefix-pinned Core anchors (`Identity`, `StandingRule`) from semantic
            # ranking so their unconditional anchor floor never floods off-topic tail auto-recall.
            rankable_mems = [
                mem
                for mem in active_mems
                if not (
                    getattr(mem, "tier", None) == MemoryItem.TIER_CORE
                    and mem.mtype in CORE_DEFAULT_TYPES
                )
            ]
            if rankable_mems:
                snapshots = [_snapshot_memory_for_ranking(mem) for mem in rankable_mems]
                try:
                    ranked = await asyncio.to_thread(_default_rank_memories, snapshots, clean_q)
                    for snap, score in ranked:
                        if snap.id is not None:
                            semantic_scores[int(snap.id)] = float(score)
                except Exception:
                    semantic_scores = {}

        records: list[dict[str, Any]] = []
        for mem in active_mems:
            meta = dict(mem.meta) if isinstance(mem.meta, dict) else {}
            records.append(
                {
                    "id": mem.id,
                    "mtype": mem.mtype,
                    "content": str(mem.content or ""),
                    "source": mem.source,
                    "tier": getattr(mem, "tier", MemoryItem.TIER_LONG_TERM),
                    "importance": float(mem.importance or 0.7),
                    "meta": meta,
                    "supersedes_id": mem.supersedes_id,
                    "updated_at": mem.updated_at,
                    "created_at": mem.created_at,
                    "semantic_score": semantic_scores.get(int(mem.id)) if mem.id is not None else None,
                }
            )
        return records

    async def load_mid_session_memory_updates(
        self,
        workspace_id: int,
        *,
        since: datetime,
        limit: int = 32,
    ) -> list[dict[str, Any]]:
        since_utc = _as_utc(since)
        now_utc = datetime.now(timezone.utc)
        bounded_limit = max(1, min(int(limit), 64))
        rows = (
            await self._session.scalars(
                select(MemoryItem)
                .where(
                    MemoryItem.workspace_id == workspace_id,
                    MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                    MemoryItem.freshness == "CURRENT",
                    MemoryItem.mtype.in_(CHAT_MEMORY_TYPES),
                    MemoryItem.slot_key.is_distinct_from("twin:friction_signals"),
                    or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now_utc),
                    or_(MemoryItem.updated_at >= since_utc, MemoryItem.created_at >= since_utc),
                    or_(
                        MemoryItem.source.in_(("user_statement", "voice_mock_report")),
                        MemoryItem.supersedes_id.is_not(None),
                        and_(
                            MemoryItem.tier == MemoryItem.TIER_CORE,
                            MemoryItem.source.in_(("AI_AUTO", "USER", "CHAT_AUTO")),
                        ),
                        MemoryItem.meta["corrected"].astext == "true",
                    ),
                )
                .order_by(desc(MemoryItem.updated_at), desc(MemoryItem.id))
                .limit(bounded_limit)
            )
        ).all()
        return [
            {
                "id": mem.id,
                "mtype": mem.mtype,
                "content": str(mem.content or ""),
                "source": mem.source,
                "tier": getattr(mem, "tier", MemoryItem.TIER_LONG_TERM),
                "importance": float(mem.importance or 0.7),
                "meta": dict(mem.meta) if isinstance(mem.meta, dict) else {},
                "supersedes_id": mem.supersedes_id,
                "updated_at": mem.updated_at,
                "created_at": mem.created_at,
            }
            for mem in rows
            if eligible(mem, now=now_utc)
        ]

    async def expand_one_hop_links(
        self,
        workspace_id: int,
        memory_ids: list[int],
        *,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        if not memory_ids or limit <= 0:
            return []
        str_ids = [str(mid) for mid in memory_ids]
        links = (
            await self._session.scalars(
                select(KnowledgeLink)
                .where(
                    KnowledgeLink.workspace_id == workspace_id,
                    or_(
                        and_(KnowledgeLink.src_kind == "memory", KnowledgeLink.src_id.in_(str_ids)),
                        and_(KnowledgeLink.dst_kind == "memory", KnowledgeLink.dst_id.in_(str_ids)),
                    ),
                )
                .order_by(KnowledgeLink.confidence.desc(), KnowledgeLink.id.desc())
                .limit(limit * 2)
            )
        ).all()
        if not links:
            return []

        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        hydrate: dict[str, list[int]] = {}
        for link in links:
            if link.src_kind == "memory" and link.src_id in str_ids:
                t_kind, t_id, direction = link.dst_kind, link.dst_id, "out"
            else:
                t_kind, t_id, direction = link.src_kind, link.src_id, "in"
            key = (t_kind, t_id, link.relation)
            if key in seen:
                continue
            seen.add(key)
            if t_id.isdigit():
                hydrate.setdefault(t_kind, []).append(int(t_id))
            out.append(
                {
                    "entity_kind": t_kind,
                    "entity_id": t_id,
                    "relation": link.relation,
                    "direction": direction,
                    "provenance": link.provenance,
                    "confidence": float(link.confidence or 1.0),
                    "summary": str((link.meta or {}).get("summary") or ""),
                }
            )
            if len(out) >= limit:
                break

        summaries: dict[tuple[str, str], str] = {}
        if ids := hydrate.get("question"):
            for qid, title in (
                await self._session.execute(
                    select(Question.id, Question.title).where(
                        or_(Question.workspace_id == workspace_id, Question.workspace_id.is_(None)),
                        Question.id.in_(ids),
                    )
                )
            ).all():
                summaries[("question", str(qid))] = str(title or "")[:180]
        if ids := hydrate.get("project"):
            for pid, name in (
                await self._session.execute(
                    select(Project.id, Project.name).where(Project.workspace_id == workspace_id, Project.id.in_(ids))
                )
            ).all():
                summaries[("project", str(pid))] = str(name or "")
        if ids := hydrate.get("project_card"):
            for cid, repo, psum in (
                await self._session.execute(
                    select(ProjectCard.id, ProjectCard.repo_name, ProjectCard.summary).where(
                        ProjectCard.workspace_id == workspace_id, ProjectCard.id.in_(ids)
                    )
                )
            ).all():
                summaries[("project_card", str(cid))] = f"{repo}: {str(psum or '')[:160]}"
        if ids := hydrate.get("memory"):
            for mem in (
                await self._session.scalars(
                    select(MemoryItem).where(
                        MemoryItem.workspace_id == workspace_id,
                        MemoryItem.id.in_(ids),
                        MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                    )
                )
            ).all():
                summaries[("memory", str(mem.id))] = str(mem.content or "")[:180]
        if ids := hydrate.get("study_note"):
            for nid, title in (
                await self._session.execute(
                    select(StudyNote.id, StudyNote.title).where(
                        StudyNote.workspace_id == workspace_id, StudyNote.id.in_(ids)
                    )
                )
            ).all():
                summaries[("study_note", str(nid))] = str(title or "")[:160]
        if ids := hydrate.get("knowledge_doc"):
            for did, title in (
                await self._session.execute(
                    select(KnowledgeDocument.id, KnowledgeDocument.title).where(
                        or_(KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.workspace_id.is_(None)),
                        KnowledgeDocument.id.in_(ids),
                    )
                )
            ).all():
                summaries[("knowledge_doc", str(did))] = str(title or "")[:160]
        if ids := hydrate.get("skill"):
            for sid, name in (await self._session.execute(select(Skill.id, Skill.name).where(Skill.id.in_(ids)))).all():
                summaries[("skill", str(sid))] = str(name or "")

        for item in out:
            text_summary = summaries.get((item["entity_kind"], item["entity_id"]))
            if text_summary:
                item["summary"] = text_summary
        return out

    async def load_recent_exam_misses(
        self,
        workspace_id: int,
        *,
        since: datetime,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        since_utc = _as_utc(since)
        miss_rows = (
            await self._session.execute(
                select(Exam.interview_config, Question.title, ExamAnswer.verdict)
                .join(ExamQuestion, ExamQuestion.exam_id == Exam.id)
                .join(ExamAnswer, ExamAnswer.exam_question_id == ExamQuestion.id)
                .join(Question, Question.id == ExamQuestion.question_id)
                .where(
                    Exam.workspace_id == workspace_id,
                    ExamAnswer.verdict.in_(("WRONG", "PARTIAL")),
                    ExamAnswer.updated_at >= since_utc,
                )
                .order_by(desc(ExamAnswer.updated_at))
                .limit(limit)
            )
        ).all()
        misses: list[dict[str, Any]] = []
        for cfg, title, verdict in miss_rows:
            if isinstance(cfg, dict) and (cfg.get("assistance") == "ASSISTED" or cfg.get("assisted")):
                continue
            misses.append({"title": str(title or "")[:120], "verdict": str(verdict or "")})
        return misses


__all__ = ["SqlAlchemyAutoRecallStore"]
