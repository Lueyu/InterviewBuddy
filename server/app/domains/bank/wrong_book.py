"""Workspace wrong-book aggregation over completed ExamAnswer history (zero new tables)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, raiseload

from app.ai.eval.answer_gaps import criterion_observation, missed_criteria
from app.models import Exam, ExamAnswer, ExamQuestion, Question, Skill

_SCORED_VERDICTS: tuple[str, ...] = ("WRONG", "PARTIAL", "CORRECT")
_WRONG_VERDICTS: frozenset[str] = frozenset({"WRONG", "PARTIAL"})
_MAX_HISTORY_ROWS = 2000


def _clip(text: str, limit: int = 160) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    end = max(clean.rfind(mark, 0, limit) for mark in ("。", "！", "？", ". "))
    return clean[: end + 1] if end >= 24 else clean[: limit - 1] + "…"


def _extract_gap_summary(eq: ExamQuestion, question: Question, answer: ExamAnswer) -> str | None:
    feedback = answer.feedback if isinstance(answer.feedback, dict) else {}
    snapshot = eq.frozen_snapshot if isinstance(eq.frozen_snapshot, dict) else {}
    rubric = snapshot.get("rubric") or question.rubric
    if isinstance(rubric, dict):
        missed = missed_criteria(rubric, feedback)
        if missed:
            _, reason = criterion_observation(missed[0], feedback)
            if reason and reason != "本题评分项尚未满足。":
                return _clip(reason)
            first_title = missed[0].get("title") if isinstance(missed[0], dict) else missed[0]
            if isinstance(first_title, str) and first_title.strip():
                return _clip(f"未覆盖评分要点：{first_title.strip()}")
    for key in ("advice", "judge_reasoning", "summary", "reason"):
        val = feedback.get(key)
        if isinstance(val, str) and val.strip():
            return _clip(val)
    raw_missed = feedback.get("missed_points")
    if isinstance(raw_missed, list):
        pts = [str(p).strip() for p in raw_missed if isinstance(p, str) and p.strip()]
        if pts:
            return _clip("未覆盖要点：" + "；".join(pts[:2]))
    return None


def _attempt_timestamp(exam: Exam, answer: ExamAnswer) -> datetime | None:
    return answer.updated_at or exam.completed_at or exam.created_at


async def _load_wrong_book_entries(
    session: AsyncSession,
    workspace_id: int,
) -> list[dict[str, Any]]:
    stmt = (
        select(ExamAnswer, ExamQuestion, Exam, Question)
        .join(ExamQuestion, ExamQuestion.id == ExamAnswer.exam_question_id)
        .join(Exam, Exam.id == ExamQuestion.exam_id)
        .join(Question, Question.id == ExamQuestion.question_id)
        .options(
            raiseload(Exam.questions),
            raiseload(ExamQuestion.exam),
            raiseload(ExamQuestion.question),
            raiseload(ExamQuestion.answer),
            raiseload(ExamAnswer.exam_question),
            raiseload(Question.canonical),
            raiseload(Question.variants),
            joinedload(Question.skill),
        )
        .where(
            Exam.workspace_id == workspace_id,
            Exam.status == Exam.STATUS_COMPLETED,
            ExamAnswer.verdict.in_(_SCORED_VERDICTS),
        )
        .order_by(
            desc(ExamAnswer.updated_at),
            desc(Exam.completed_at),
            desc(ExamAnswer.id),
        )
        .limit(_MAX_HISTORY_ROWS)
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        return []

    grouped: dict[int, list[tuple[ExamAnswer, ExamQuestion, Exam, Question]]] = {}
    for ans, eq, exam, question in rows:
        canonical_key = int(question.canonical_question_id or question.id)
        grouped.setdefault(canonical_key, []).append((ans, eq, exam, question))

    entries: list[dict[str, Any]] = []
    for attempts in grouped.values():
        wrong_attempts = [row for row in attempts if row[0].verdict in _WRONG_VERDICTS]
        if not wrong_attempts:
            continue
        latest_ans = attempts[0][0]
        resolution_status = "resolved" if latest_ans.verdict == "CORRECT" else "unresolved"
        ref_ans, ref_eq, ref_exam, ref_q = wrong_attempts[0]
        latest_ts = _attempt_timestamp(attempts[0][2], latest_ans)
        wrong_ts = _attempt_timestamp(ref_exam, ref_ans)
        entries.append(
            {
                "question": ref_q,
                "verdict": str(ref_ans.verdict),
                "resolution_status": resolution_status,
                "points": ref_ans.points,
                "max_points": ref_ans.max_points,
                "gap_summary": _extract_gap_summary(ref_eq, ref_q, ref_ans),
                "exam_id": ref_exam.id,
                "exam_title": ref_exam.title,
                "exam_kind": ref_exam.kind,
                "order_no": ref_eq.order_no,
                "attempted_at": (wrong_ts or latest_ts).isoformat() if (wrong_ts or latest_ts) else None,
                "sort_ts": (latest_ts or wrong_ts).timestamp() if (latest_ts or wrong_ts) else 0.0,
                "wrong_attempts": len(wrong_attempts),
            }
        )

    entries.sort(key=lambda item: (item["sort_ts"], item["exam_id"], item["question"].id), reverse=True)
    return entries


async def count_unresolved_wrong_questions(session: AsyncSession, workspace_id: int) -> int:
    """Count distinct questions whose latest completed exam verdict is WRONG/PARTIAL.

    Uses a lightweight scalar-column projection (zero ORM hydration / JSONB blobs)
    so GET /api/v1/library/summary stays fast and memory-bounded on 2vCPU/2GB ECS.
    """
    stmt = (
        select(
            ExamAnswer.verdict,
            Question.id,
            Question.canonical_question_id,
        )
        .join(ExamQuestion, ExamQuestion.id == ExamAnswer.exam_question_id)
        .join(Exam, Exam.id == ExamQuestion.exam_id)
        .join(Question, Question.id == ExamQuestion.question_id)
        .where(
            Exam.workspace_id == workspace_id,
            Exam.status == Exam.STATUS_COMPLETED,
            ExamAnswer.verdict.in_(_SCORED_VERDICTS),
        )
        .order_by(
            desc(ExamAnswer.updated_at),
            desc(Exam.completed_at),
            desc(ExamAnswer.id),
        )
        .limit(_MAX_HISTORY_ROWS)
    )
    rows = (await session.execute(stmt)).all()
    seen: set[int] = set()
    unresolved = 0
    for verdict, question_id, canonical_question_id in rows:
        canonical_key = int(canonical_question_id or question_id)
        if canonical_key in seen:
            continue
        seen.add(canonical_key)
        if verdict in _WRONG_VERDICTS:
            unresolved += 1
    return unresolved


async def list_wrong_book(
    session: AsyncSession,
    workspace_id: int,
    *,
    wrong_status: str = "unresolved",
    skill_key: str | None = None,
    topic: str | None = None,
    topics: list[str] | None = None,
    tags: list[str] | None = None,
    tag_mode: str = "all",
    qtype: str | None = None,
    difficulty: int | None = None,
    min_difficulty: int | None = None,
    max_difficulty: int | None = None,
    company: str | None = None,
    q: str | None = None,
    limit: int = 60,
    offset: int = 0,
) -> dict[str, Any]:
    """Return paginated wrong-book entries + resolution counts and facet summaries."""
    from app.domains.bank.tag_facets import PILLAR_SET

    entries = await _load_wrong_book_entries(session, workspace_id)
    unresolved_count = sum(1 for item in entries if item["resolution_status"] == "unresolved")
    resolved_count = sum(1 for item in entries if item["resolution_status"] == "resolved")

    norm_status = (wrong_status or "unresolved").strip().lower()
    if norm_status not in {"unresolved", "resolved", "all"}:
        norm_status = "unresolved"

    scoped = [
        item for item in entries
        if norm_status == "all" or item["resolution_status"] == norm_status
    ]

    topic_set_lower = {t.strip().lower() for t in (topics or ([topic] if topic else [])) if t and t.strip()}
    selected_tags = [t.strip() for t in (tags or []) if t and t.strip()]
    use_any_tag = str(tag_mode or "all").strip().lower() == "any"
    qtype_filter = (qtype or "").strip().lower()
    company_filter = (company or "").strip().lower()
    needle = (q or "").strip().lower()
    skill_filter = (skill_key or "").strip().lower()

    def _matches_tag(question: Question, target: str) -> bool:
        q_tags = {str(t).strip() for t in (question.tags or []) if isinstance(t, str)}
        if target in PILLAR_SET:
            return (question.topic or "") == target or target in q_tags
        return target in q_tags

    filtered: list[dict[str, Any]] = []
    for item in scoped:
        question: Question = item["question"]
        q_skill_key = (question.skill.key if question.skill else "") or ""
        if skill_filter and q_skill_key.lower() != skill_filter:
            continue
        if topic_set_lower and (question.topic or "").strip().lower() not in topic_set_lower:
            continue
        if selected_tags:
            matched_tag = (
                any(_matches_tag(question, t) for t in selected_tags)
                if use_any_tag
                else all(_matches_tag(question, t) for t in selected_tags)
            )
            if not matched_tag:
                continue
        if qtype_filter and (question.qtype or "").strip().lower() != qtype_filter:
            continue
        if difficulty is not None and question.difficulty != int(difficulty):
            continue
        if min_difficulty is not None and (question.difficulty or 0) < int(min_difficulty):
            continue
        if max_difficulty is not None and (question.difficulty or 0) > int(max_difficulty):
            continue
        if company_filter and company_filter not in (question.company or "").lower():
            continue
        if needle:
            kw_text = " ".join(str(k) for k in (question.keywords or [])) if isinstance(question.keywords, list) else str(question.keywords or "")
            tag_text = " ".join(str(t) for t in (question.tags or [])) if isinstance(question.tags, list) else ""
            haystack = " ".join(
                part for part in (
                    question.title,
                    item["gap_summary"] or "",
                    question.topic or "",
                    question.skill.name if question.skill else "",
                    tag_text,
                    kw_text,
                )
                if part
            ).lower()
            if needle not in haystack:
                continue
        filtered.append(item)

    topic_counts = Counter(
        item["question"].topic for item in scoped if item["question"].topic
    )
    skill_counts: dict[str, dict[str, Any]] = {}
    for item in scoped:
        sk: Skill | None = item["question"].skill
        if sk:
            bucket = skill_counts.setdefault(sk.key, {"key": sk.key, "name": sk.name, "count": 0})
            bucket["count"] += 1

    company_counts = Counter(
        item["question"].company for item in scoped if item["question"].company
    )
    source_counts = Counter(
        item["question"].bank_source for item in scoped if item["question"].bank_source
    )

    page_items = filtered[offset : offset + limit]
    return {
        "total": len(filtered),
        "wrong_counts": {
            "unresolved": unresolved_count,
            "resolved": resolved_count,
            "all": unresolved_count + resolved_count,
        },
        "items": [
            {
                "id": item["question"].id,
                "short_code": item["question"].short_code,
                "title": item["question"].title,
                "qtype": item["question"].qtype,
                "topic": item["question"].topic,
                "skill": item["question"].skill.name if item["question"].skill else None,
                "skill_key": item["question"].skill.key if item["question"].skill else None,
                "difficulty": item["question"].difficulty,
                "company": item["question"].company,
                "source_type": item["question"].bank_source,
                "review_only": item["question"].is_study_chat_review,
                "study_session_id": None,
                "tags": item["question"].bank_tags,
                "occurred_on": item["question"].occurred_on.isoformat() if item["question"].occurred_on else None,
                "mistake": {
                    "verdict": item["verdict"],
                    "resolution_status": item["resolution_status"],
                    "points": item["points"],
                    "max_points": item["max_points"],
                    "gap_summary": item["gap_summary"],
                    "exam_id": item["exam_id"],
                    "exam_title": item["exam_title"],
                    "exam_kind": item["exam_kind"],
                    "order_no": item["order_no"],
                    "attempted_at": item["attempted_at"],
                    "wrong_attempts": item["wrong_attempts"],
                },
            }
            for item in page_items
        ],
        "facets": {
            "companies": [{"name": c, "count": n} for c, n in company_counts.most_common()],
            "topics": [{"name": t, "count": n} for t, n in sorted(topic_counts.items())],
            "sources": [{"name": s, "count": n} for s, n in sorted(source_counts.items())],
            "skills": sorted(skill_counts.values(), key=lambda x: (-x["count"], x["name"])),
        },
    }


async def get_latest_wrong_entry_for_question(
    session: AsyncSession,
    workspace_id: int,
    question: Question,
) -> dict[str, Any] | None:
    """Return latest wrong-book summary for a single question (or None if never missed)."""
    canonical_key = int(question.canonical_question_id or question.id)
    entries = await _load_wrong_book_entries(session, workspace_id)
    for item in entries:
        eq_q: Question = item["question"]
        if int(eq_q.canonical_question_id or eq_q.id) == canonical_key:
            return {
                "verdict": item["verdict"],
                "resolution_status": item["resolution_status"],
                "points": item["points"],
                "max_points": item["max_points"],
                "gap_summary": item["gap_summary"],
                "exam_id": item["exam_id"],
                "exam_title": item["exam_title"],
                "exam_kind": item["exam_kind"],
                "order_no": item["order_no"],
                "attempted_at": item["attempted_at"],
                "wrong_attempts": item["wrong_attempts"],
            }
    return None
