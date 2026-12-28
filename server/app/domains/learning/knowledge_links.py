"""Typed KnowledgeLink helpers for bidirectional entity graph linking and 1-hop recall."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    KnowledgeDocument,
    KnowledgeLink,
    MemoryItem,
    Project,
    ProjectCard,
    Question,
    Skill,
    StudyNote,
    StudyNoteVersion,
)
from app.models.knowledge_link import VALID_KNOWLEDGE_LINK_RELATIONS


def _norm_id(value: str | int) -> str:
    text = str(value).strip()
    if not text:
        raise ValueError("Entity id cannot be empty")
    return text


async def link_entities(
    session: AsyncSession,
    workspace_id: int,
    src_kind: str,
    src_id: str | int,
    dst_kind: str,
    dst_id: str | int,
    relation: str,
    *,
    provenance: str = "system",
    confidence: float = 1.0,
    meta: dict[str, Any] | None = None,
    commit: bool = False,
) -> KnowledgeLink:
    """Create or idempotently update a directed KnowledgeLink edge inside workspace_id."""
    if relation not in VALID_KNOWLEDGE_LINK_RELATIONS:
        raise ValueError(
            f"Unsupported knowledge link relation {relation!r}; expected one of {VALID_KNOWLEDGE_LINK_RELATIONS}"
        )
    s_kind = str(src_kind).strip()
    d_kind = str(dst_kind).strip()
    s_id = _norm_id(src_id)
    d_id = _norm_id(dst_id)
    if not s_kind or not d_kind:
        raise ValueError("src_kind and dst_kind must be non-empty")

    existing = await session.scalar(
        select(KnowledgeLink).where(
            KnowledgeLink.workspace_id == workspace_id,
            KnowledgeLink.src_kind == s_kind,
            KnowledgeLink.src_id == s_id,
            KnowledgeLink.dst_kind == d_kind,
            KnowledgeLink.dst_id == d_id,
            KnowledgeLink.relation == relation,
        )
    )
    clamped_conf = max(0.0, min(1.0, float(confidence)))
    if existing is not None:
        merged_meta = dict(existing.meta or {})
        if meta:
            merged_meta.update(meta)
        existing.meta = merged_meta
        existing.provenance = provenance or existing.provenance
        existing.confidence = max(float(existing.confidence or 0.0), clamped_conf)
        row = existing
    else:
        row = KnowledgeLink(
            workspace_id=workspace_id,
            src_kind=s_kind,
            src_id=s_id,
            dst_kind=d_kind,
            dst_id=d_id,
            relation=relation,
            provenance=provenance or "system",
            confidence=clamped_conf,
            meta=dict(meta or {}),
        )
        session.add(row)

    if commit:
        await session.commit()
        await session.refresh(row)
    else:
        await session.flush()
    return row


async def list_links(
    session: AsyncSession,
    workspace_id: int,
    *,
    src_kind: str | None = None,
    src_id: str | int | None = None,
    dst_kind: str | None = None,
    dst_id: str | int | None = None,
    relation: str | None = None,
    direction: str = "out",
    limit: int = 50,
) -> list[KnowledgeLink]:
    """List KnowledgeLink rows scoped strictly to workspace_id."""
    if relation is not None and relation not in VALID_KNOWLEDGE_LINK_RELATIONS:
        raise ValueError(f"Unsupported relation {relation!r}")

    stmt = select(KnowledgeLink).where(KnowledgeLink.workspace_id == workspace_id)
    if relation is not None:
        stmt = stmt.where(KnowledgeLink.relation == relation)

    if direction == "both" and src_kind is not None and src_id is not None and dst_kind is None and dst_id is None:
        nid = _norm_id(src_id)
        stmt = stmt.where(
            or_(
                and_(KnowledgeLink.src_kind == src_kind, KnowledgeLink.src_id == nid),
                and_(KnowledgeLink.dst_kind == src_kind, KnowledgeLink.dst_id == nid),
            )
        )
    else:
        if src_kind is not None:
            stmt = stmt.where(KnowledgeLink.src_kind == src_kind)
        if src_id is not None:
            stmt = stmt.where(KnowledgeLink.src_id == _norm_id(src_id))
        if dst_kind is not None:
            stmt = stmt.where(KnowledgeLink.dst_kind == dst_kind)
        if dst_id is not None:
            stmt = stmt.where(KnowledgeLink.dst_id == _norm_id(dst_id))

    stmt = stmt.order_by(KnowledgeLink.confidence.desc(), KnowledgeLink.id.desc()).limit(max(1, min(int(limit), 200)))
    return list((await session.scalars(stmt)).all())


async def _hydrate_entity_summaries(
    session: AsyncSession,
    workspace_id: int,
    targets: set[tuple[str, str]],
) -> dict[tuple[str, str], str]:
    by_kind: dict[str, list[int]] = {}
    for kind, eid in targets:
        if eid.isdigit():
            by_kind.setdefault(kind, []).append(int(eid))

    summaries: dict[tuple[str, str], str] = {}
    if ids := by_kind.get("memory"):
        rows = (
            await session.scalars(
                select(MemoryItem).where(
                    MemoryItem.workspace_id == workspace_id,
                    MemoryItem.id.in_(ids),
                    MemoryItem.status != MemoryItem.STATUS_DISMISSED,
                )
            )
        ).all()
        for row in rows:
            summaries[("memory", str(row.id))] = str(row.content or "")[:240]

    if ids := by_kind.get("project"):
        rows = (
            await session.execute(
                select(Project.id, Project.name).where(Project.workspace_id == workspace_id, Project.id.in_(ids))
            )
        ).all()
        for pid, name in rows:
            summaries[("project", str(pid))] = str(name or "")

    if ids := by_kind.get("project_card"):
        rows = (
            await session.execute(
                select(ProjectCard.id, ProjectCard.repo_name, ProjectCard.summary).where(
                    ProjectCard.workspace_id == workspace_id, ProjectCard.id.in_(ids)
                )
            )
        ).all()
        for cid, repo, summary in rows:
            summaries[("project_card", str(cid))] = f"{repo}: {str(summary or '')[:200]}"

    if ids := by_kind.get("question"):
        rows = (
            await session.execute(
                select(Question.id, Question.title).where(
                    or_(Question.workspace_id == workspace_id, Question.workspace_id.is_(None)),
                    Question.id.in_(ids),
                )
            )
        ).all()
        for qid, title in rows:
            summaries[("question", str(qid))] = str(title or "")[:220]

    if ids := by_kind.get("study_note"):
        rows = (
            await session.execute(
                select(StudyNote.id, StudyNote.title, func.coalesce(StudyNoteVersion.plain_text, StudyNoteVersion.body))
                .outerjoin(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
                .where(StudyNote.workspace_id == workspace_id, StudyNote.id.in_(ids))
            )
        ).all()
        for nid, title, body in rows:
            snippet = str(body or "")[:180].strip()
            summaries[("study_note", str(nid))] = f"{title}: {snippet}" if snippet else str(title or "")

    if ids := by_kind.get("knowledge_doc"):
        rows = (
            await session.execute(
                select(KnowledgeDocument.id, KnowledgeDocument.title).where(
                    or_(KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.workspace_id.is_(None)),
                    KnowledgeDocument.id.in_(ids),
                )
            )
        ).all()
        for did, title in rows:
            summaries[("knowledge_doc", str(did))] = str(title or "")[:220]

    if ids := by_kind.get("skill"):
        rows = (await session.execute(select(Skill.id, Skill.name).where(Skill.id.in_(ids)))).all()
        for sid, name in rows:
            summaries[("skill", str(sid))] = str(name or "")

    return summaries


async def expand_linked_entities(
    session: AsyncSession,
    workspace_id: int,
    seeds: Sequence[tuple[str, str | int]],
    *,
    relations: Sequence[str] | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Expand 1-hop neighbors around seed (kind, id) pairs via KnowledgeLink."""
    norm_seeds = [(str(k).strip(), _norm_id(i)) for k, i in seeds if str(k).strip() and str(i).strip()]
    if not norm_seeds:
        return []
    if relations is not None:
        invalid = [r for r in relations if r not in VALID_KNOWLEDGE_LINK_RELATIONS]
        if invalid:
            raise ValueError(f"Unsupported relations: {invalid}")

    seed_set = set(norm_seeds)
    predicates = [
        or_(
            and_(KnowledgeLink.src_kind == k, KnowledgeLink.src_id == i),
            and_(KnowledgeLink.dst_kind == k, KnowledgeLink.dst_id == i),
        )
        for k, i in seed_set
    ]
    stmt = select(KnowledgeLink).where(
        KnowledgeLink.workspace_id == workspace_id,
        or_(*predicates),
    )
    if relations is not None:
        stmt = stmt.where(KnowledgeLink.relation.in_(list(relations)))
    stmt = stmt.order_by(KnowledgeLink.confidence.desc(), KnowledgeLink.id.desc()).limit(max(1, min(int(limit) * 2, 200)))
    links = list((await session.scalars(stmt)).all())

    raw_items: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()
    targets_to_hydrate: set[tuple[str, str]] = set()
    for link in links:
        src_pair = (link.src_kind, link.src_id)
        dst_pair = (link.dst_kind, link.dst_id)
        if src_pair in seed_set:
            direction = "out"
            s_kind, s_id = src_pair
            t_kind, t_id = dst_pair
            edge_key = (t_kind, t_id, link.relation, direction)
            if edge_key not in seen_edges:
                seen_edges.add(edge_key)
                targets_to_hydrate.add((t_kind, t_id))
                raw_items.append(
                    {
                        "link_id": link.id,
                        "seed_kind": s_kind,
                        "seed_id": s_id,
                        "entity_kind": t_kind,
                        "entity_id": t_id,
                        "relation": link.relation,
                        "direction": direction,
                        "provenance": link.provenance,
                        "confidence": float(link.confidence or 1.0),
                        "meta": dict(link.meta or {}),
                    }
                )
        if dst_pair in seed_set and len(raw_items) < limit:
            direction = "in"
            s_kind, s_id = dst_pair
            t_kind, t_id = src_pair
            edge_key = (t_kind, t_id, link.relation, direction)
            if edge_key not in seen_edges:
                seen_edges.add(edge_key)
                targets_to_hydrate.add((t_kind, t_id))
                raw_items.append(
                    {
                        "link_id": link.id,
                        "seed_kind": s_kind,
                        "seed_id": s_id,
                        "entity_kind": t_kind,
                        "entity_id": t_id,
                        "relation": link.relation,
                        "direction": direction,
                        "provenance": link.provenance,
                        "confidence": float(link.confidence or 1.0),
                        "meta": dict(link.meta or {}),
                    }
                )
        if len(raw_items) >= limit:
            break

    summaries = await _hydrate_entity_summaries(session, workspace_id, targets_to_hydrate)
    for item in raw_items:
        item["summary"] = summaries.get((item["entity_kind"], item["entity_id"])) or item["meta"].get("summary") or ""
    return raw_items[:limit]


__all__ = [
    "VALID_KNOWLEDGE_LINK_RELATIONS",
    "expand_linked_entities",
    "link_entities",
    "list_links",
]
