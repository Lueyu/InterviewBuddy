"""Per-turn tail Auto-Recall retrieving memories, 1-hop KnowledgeLinks, and mid-session deltas."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Any

from sqlalchemy import and_, desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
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

_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{1,32}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]{2,8}")


def _query_tokens(query: str) -> list[str]:
    text = str(query or "").strip()
    if not text:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for m in _LATIN_RE.findall(text):
        low = m.lower()
        if low not in seen:
            seen.add(low)
            tokens.append(low)
    for seg in _CJK_RE.findall(text):
        for n in (2, 3):
            if len(seg) >= n:
                for i in range(0, len(seg) - n + 1):
                    g = seg[i : i + n]
                    if g not in seen:
                        seen.add(g)
                        tokens.append(g)
                    if len(tokens) >= 24:
                        return tokens
    return tokens[:24]


def _score_text(text: str, tokens: list[str]) -> float:
    if not tokens:
        return 0.5
    low = str(text or "").lower()
    hits = sum(1 for tok in tokens if tok in low)
    return hits / max(1, len(tokens))


@dataclass
class AutoRecallResult:
    memories: list[dict[str, Any]] = field(default_factory=list)
    linked_items: list[dict[str, Any]] = field(default_factory=list)
    mid_session_updates: list[dict[str, Any]] = field(default_factory=list)
    token_count: int = 0
    rendered_text: str = ""

    def to_directive_text(self) -> str:
        return self.rendered_text


_RECALL_COPY: dict[str, tuple[str, str, str, str]] = {
    "zh-CN": ("[按题召回事实与决策]", "[1-hop 关联证据/题目]", "[本会话内最新纠偏与新增暴露点]", "新暴露独立失分"),
    "en": ("[Turn-Matched Facts & Decisions]", "[1-Hop Linked Evidence / Questions]", "[In-Session Updates & Exposure]", "New independent miss"),
}


def _render_recall_directive(
    memories: list[dict[str, Any]],
    linked_items: list[dict[str, Any]],
    mid_session_updates: list[dict[str, Any]],
    *,
    max_tokens: int,
    language: str = "zh-CN",
) -> tuple[str, int]:
    hdr_m, hdr_l, hdr_d, _ = _RECALL_COPY["en" if language == "en" else "zh-CN"]

    def _build(mems: list[dict[str, Any]], links: list[dict[str, Any]], deltas: list[dict[str, Any]]) -> str:
        if not mems and not links and not deltas:
            return ""
        lines = ["<turn_auto_recall>"]
        if mems:
            lines.append(hdr_m)
            for m in mems:
                lines.append(f"- [{m['provenance']}] ({m['mtype']}) {m['content']}")
        if links:
            lines.append(hdr_l)
            for l in links:
                lines.append(
                    f"- [{l['relation']} | {l['provenance']}] {l['entity_kind']}:{l['entity_id']} {l['summary']}"
                )
        if deltas:
            lines.append(hdr_d)
            for d in deltas:
                lines.append(f"- [{d.get('provenance') or 'session_delta'}] {d['content']}")
        lines.append("</turn_auto_recall>")
        return "\n".join(lines)

    cur_m = [dict(x) for x in memories]
    cur_l = [dict(x) for x in linked_items]
    cur_d = [dict(x) for x in mid_session_updates]
    text = _build(cur_m, cur_l, cur_d)
    tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens if text else 0
    while text and tokens > max_tokens:
        if len(cur_l) > 1:
            cur_l.pop()
        elif len(cur_m) > 2:
            cur_m.pop()
        elif len(cur_d) > 1:
            cur_d.pop()
        else:
            for coll in (cur_m, cur_l, cur_d):
                for item in coll:
                    for field_key in ("content", "summary"):
                        if field_key in item and len(str(item[field_key])) > 40:
                            item[field_key] = str(item[field_key])[: max(32, len(str(item[field_key])) // 2)]
            text = _build(cur_m, cur_l, cur_d)
            tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens
            if tokens > max_tokens:
                cur_l.clear()
                text = _build(cur_m, cur_l, cur_d)
                tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens if text else 0
                if tokens > max_tokens:
                    text = text[: max(120, len(text) // 2)]
                    tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens
                break
        text = _build(cur_m, cur_l, cur_d)
        tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens if text else 0
    return text, tokens


async def _expand_one_hop_orm(
    session: AsyncSession,
    workspace_id: int,
    memory_ids: list[int],
    *,
    limit: int = 4,
) -> list[dict[str, Any]]:
    if not memory_ids:
        return []
    str_ids = [str(mid) for mid in memory_ids]
    links = (
        await session.scalars(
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
            await session.execute(
                select(Question.id, Question.title).where(
                    or_(Question.workspace_id == workspace_id, Question.workspace_id.is_(None)),
                    Question.id.in_(ids),
                )
            )
        ).all():
            summaries[("question", str(qid))] = str(title or "")[:180]
    if ids := hydrate.get("project"):
        for pid, name in (
            await session.execute(select(Project.id, Project.name).where(Project.workspace_id == workspace_id, Project.id.in_(ids)))
        ).all():
            summaries[("project", str(pid))] = str(name or "")
    if ids := hydrate.get("project_card"):
        for cid, repo, psum in (
            await session.execute(
                select(ProjectCard.id, ProjectCard.repo_name, ProjectCard.summary).where(
                    ProjectCard.workspace_id == workspace_id, ProjectCard.id.in_(ids)
                )
            )
        ).all():
            summaries[("project_card", str(cid))] = f"{repo}: {str(psum or '')[:160]}"
    if ids := hydrate.get("memory"):
        for m in (
            await session.scalars(
                select(MemoryItem).where(
                    MemoryItem.workspace_id == workspace_id,
                    MemoryItem.id.in_(ids),
                    MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                )
            )
        ).all():
            summaries[("memory", str(m.id))] = str(m.content or "")[:180]
    if ids := hydrate.get("study_note"):
        for nid, title in (
            await session.execute(select(StudyNote.id, StudyNote.title).where(StudyNote.workspace_id == workspace_id, StudyNote.id.in_(ids)))
        ).all():
            summaries[("study_note", str(nid))] = str(title or "")[:160]
    if ids := hydrate.get("knowledge_doc"):
        for did, title in (
            await session.execute(
                select(KnowledgeDocument.id, KnowledgeDocument.title).where(
                    or_(KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.workspace_id.is_(None)),
                    KnowledgeDocument.id.in_(ids),
                )
            )
        ).all():
            summaries[("knowledge_doc", str(did))] = str(title or "")[:160]
    if ids := hydrate.get("skill"):
        for sid, name in (await session.execute(select(Skill.id, Skill.name).where(Skill.id.in_(ids)))).all():
            summaries[("skill", str(sid))] = str(name or "")

    for item in out:
        text = summaries.get((item["entity_kind"], item["entity_id"]))
        if text:
            item["summary"] = text
    return out


async def build_turn_auto_recall(
    session: AsyncSession,
    workspace_id: int,
    query: str,
    *,
    session_created_at: datetime | None = None,
    limit_memories: int = 5,
    max_tokens: int = 600,
    language: str = "zh-CN",
) -> AutoRecallResult:
    """Retrieve 3-5 relevant memories, 1-hop KnowledgeLinks, and mid-session deltas for tail directives."""
    tokens = _query_tokens(query)
    active_mems = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.slot_key.is_distinct_from("twin:friction_signals"),
            )
            .order_by(desc(MemoryItem.importance), desc(MemoryItem.updated_at), desc(MemoryItem.id))
            .limit(80)
        )
    ).all()

    scored: list[tuple[float, float, MemoryItem]] = []
    mid_session_updates: list[dict[str, Any]] = []
    for mem in active_mems:
        meta = mem.meta if isinstance(mem.meta, dict) else {}
        prov = str(meta.get("provenance") or mem.source or "memory")
        mem_ts = mem.updated_at or mem.created_at
        if session_created_at is not None and mem_ts is not None and mem_ts >= session_created_at:
            if (
                meta.get("corrected")
                or mem.source in ("user_statement", "voice_mock_report")
                or mem.supersedes_id is not None
                or (mem.tier == MemoryItem.TIER_CORE and mem.source in ("AI_AUTO", "USER", "CHAT_AUTO"))
            ):
                mid_session_updates.append(
                    {
                        "id": mem.id,
                        "kind": "voice_mock_sync" if mem.source == "voice_mock_report" else "memory_update",
                        "provenance": prov,
                        "content": str(mem.content or "")[:200],
                    }
                )
        lex = _score_text(str(mem.content or ""), tokens)
        imp = float(mem.importance or 0.7)
        bonus = 0.15 if prov == "user_statement" else (0.12 if prov == "voice_mock_report" else 0.0)
        scored.append((lex, lex * 2.0 + imp * 0.4 + bonus, mem))

    scored.sort(key=lambda pair: (pair[1], pair[2].id), reverse=True)
    top_n = max(1, min(int(limit_memories), 5))
    selected_mems = (
        [m for lex, score, m in scored if (lex > 0.0 and score > 0.35)][:top_n]
        if tokens
        else [m for _, _, m in scored[: min(top_n, 3)]]
    )

    memories_out = [
        {
            "id": m.id,
            "mtype": m.mtype,
            "content": str(m.content or "")[:220],
            "provenance": str((m.meta or {}).get("provenance") or m.source or "memory"),
            "source": m.source,
        }
        for m in selected_mems
    ]

    linked_items = await _expand_one_hop_orm(session, workspace_id, [m.id for m in selected_mems], limit=4)

    # Also surface mid-session independent exam misses occurring since session_created_at
    if session_created_at is not None:
        miss_rows = (
            await session.execute(
                select(Exam.interview_config, Question.title, ExamAnswer.verdict)
                .join(ExamQuestion, ExamQuestion.exam_id == Exam.id)
                .join(ExamAnswer, ExamAnswer.exam_question_id == ExamQuestion.id)
                .join(Question, Question.id == ExamQuestion.question_id)
                .where(
                    Exam.workspace_id == workspace_id,
                    ExamAnswer.verdict.in_(("WRONG", "PARTIAL")),
                    ExamAnswer.updated_at >= session_created_at,
                )
                .order_by(desc(ExamAnswer.updated_at))
                .limit(3)
            )
        ).all()
        miss_prefix = _RECALL_COPY["en" if language == "en" else "zh-CN"][3]
        for cfg, title, verdict in miss_rows:
            if isinstance(cfg, dict) and (cfg.get("assistance") == "ASSISTED" or cfg.get("assisted")):
                continue
            mid_session_updates.append(
                {
                    "kind": "exam_miss",
                    "provenance": "independent_exam",
                    "content": f"{miss_prefix}({verdict})：{str(title or '')[:120]}" if language != "en" else f"{miss_prefix} ({verdict}): {str(title or '')[:120]}",
                }
            )

    rendered, tok_count = _render_recall_directive(
        memories_out,
        linked_items,
        mid_session_updates[:4],
        max_tokens=max_tokens,
        language=language,
    )
    return AutoRecallResult(
        memories=memories_out,
        linked_items=linked_items,
        mid_session_updates=mid_session_updates[:4],
        token_count=tok_count,
        rendered_text=rendered,
    )


__all__ = [
    "AutoRecallResult",
    "build_turn_auto_recall",
]
