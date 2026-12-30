"""Query and detail helpers for `BANK_PLUGIN` (`question` resource, wrong book, multi-tag filters)."""
from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.domains.bank.experienced_pack import owned_question_clause
from app.domains.bank.practice import (
    allow_shared_public_bank_clause,
    bank_list_question_clause,
    private_library_question_clause,
    study_review_question_clause,
    visible_question_workspace_clause,
)
from app.domains.bank.tag_facets import (
    build_tag_filter_clauses,
    lookup_related_lesson,
    normalize_selected_tags,
)
from app.domains.bank.wrong_book import get_latest_wrong_entry_for_question, list_wrong_book
from app.domains.study.answer_guides import current_reference
from app.models import Event, Question, Skill, Workspace

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def question_url(short_code: str | None) -> str | None:
    code = str(short_code or "").strip()
    return f"/library/questions?code={quote(code, safe='-_.')}" if code else None


def _strip_html_summary(raw_html: str | None, *, limit: int = 600) -> str | None:
    if not raw_html:
        return None
    text = _WS_RE.sub(" ", html.unescape(_HTML_TAG_RE.sub(" ", str(raw_html)))).strip()
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _parse_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _parse_tags(filters: dict[str, Any]) -> list[str]:
    raw_tags = filters.get("tags")
    tag_list: list[str] = []
    if isinstance(raw_tags, str):
        tag_list = [tok.strip() for tok in re.split(r"[,，;/]+", raw_tags) if tok.strip()]
    elif isinstance(raw_tags, (list, tuple, set)):
        tag_list = [str(tok).strip() for tok in raw_tags if str(tok or "").strip()]
    pillar = filters.get("pillar")
    if isinstance(pillar, str) and pillar.strip():
        tag_list.append(pillar.strip())
    single_tag = filters.get("tag")
    return normalize_selected_tags(single_tag if isinstance(single_tag, str) else None, tag_list)


def serialize_question(q: Question, *, mistake: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": q.id,
        "short_code": q.short_code,
        "url": question_url(q.short_code),
        "workspace_id": q.workspace_id,
        "title": q.title,
        "qtype": q.qtype,
        "topic": q.topic,
        "skill_key": q.skill.key if q.skill else None,
        "difficulty": q.difficulty,
        "company": q.company,
        "source_type": q.source_type,
        "tags": list(q.tags or []),
        "canonical_question_id": q.canonical_question_id,
    }
    if mistake is not None:
        out["mistake"] = mistake
    return out


async def query_bank_questions(
    session: AsyncSession,
    ws_id: int,
    filters: dict[str, Any] | None = None,
    *,
    default_limit: int = 30,
) -> dict[str, Any]:
    f = dict(filters or {})
    scope = str(f.get("scope") or "all").strip().lower()
    if scope not in {"all", "mine", "wrong"}:
        scope = "all"
    limit = max(1, min(_parse_int(f.get("limit")) or default_limit, 100))
    offset = max(0, _parse_int(f.get("offset")) or 0)
    selected_tags = _parse_tags(f)
    tag_mode = "any" if str(f.get("tag_mode") or "all").strip().lower() == "any" else "all"
    skill_key = str(f.get("skill_key") or f.get("skill") or "").strip().lower() or None
    topic = str(f.get("topic") or "").strip() or None
    qtype = str(f.get("qtype") or "").strip().lower() or None
    company = str(f.get("company") or "").strip() or None
    difficulty = _parse_int(f.get("difficulty"))
    min_diff = _parse_int(f.get("min_difficulty"))
    max_diff = _parse_int(f.get("max_difficulty"))
    search_term = str(f.get("query") or f.get("q") or "").strip() or None

    if scope == "wrong":
        wrong_status = str(f.get("wrong_status") or "unresolved").strip().lower()
        res = await list_wrong_book(
            session,
            ws_id,
            wrong_status=wrong_status,
            skill_key=skill_key,
            topic=topic,
            tags=selected_tags,
            tag_mode=tag_mode,
            qtype=qtype,
            difficulty=difficulty,
            min_difficulty=min_diff,
            max_difficulty=max_diff,
            company=company,
            q=search_term,
            limit=limit,
            offset=offset,
        )
        items = [
            {
                **it,
                "url": question_url(it.get("short_code")),
            }
            for it in (res.get("items") or [])
        ]
        return {
            "items": items,
            "total": int(res.get("total") or 0),
            "wrong_counts": res.get("wrong_counts"),
        }

    stmt = select(Question).options(joinedload(Question.skill)).where(
        bank_list_question_clause(ws_id, mine=(scope == "mine"))
    )
    if topic:
        stmt = stmt.where(func.lower(Question.topic) == topic.lower())
    if skill_key:
        sk_id = await session.scalar(select(Skill.id).where(func.lower(Skill.key) == skill_key).limit(1))
        if sk_id is None:
            return {"items": [], "total": 0}
        stmt = stmt.where(Question.skill_id == sk_id)
    if qtype:
        stmt = stmt.where(func.lower(Question.qtype) == qtype)
    if company:
        stmt = stmt.where(Question.company.icontains(company, autoescape=True))
    if difficulty is not None:
        stmt = stmt.where(Question.difficulty == difficulty)
    if min_diff is not None:
        stmt = stmt.where(Question.difficulty >= min_diff)
    if max_diff is not None:
        stmt = stmt.where(Question.difficulty <= max_diff)

    dialect_name = session.bind.dialect.name if session.bind is not None else "postgresql"
    if selected_tags:
        clauses = build_tag_filter_clauses(selected_tags, dialect_name=dialect_name)
        stmt = stmt.where(or_(*clauses) if tag_mode == "any" else clauses[0])
        if tag_mode != "any":
            for clause in clauses[1:]:
                stmt = stmt.where(clause)

    if search_term:
        term_lc = search_term.lower()
        escaped = term_lc.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like_pat = f"%{escaped}%"
        tags_text = func.lower(cast(Question.tags, String))
        kw_text = func.lower(cast(Question.keywords, String))
        stmt = stmt.where(
            or_(
                Question.title.icontains(search_term, autoescape=True),
                func.lower(func.coalesce(Question.topic, "")).like(like_pat, escape="\\"),
                tags_text.like(like_pat, escape="\\"),
                kw_text.like(like_pat, escape="\\"),
            )
        )

    total = int((await session.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))).scalar() or 0)
    rows = (
        await session.scalars(stmt.order_by(Question.id.desc()).offset(offset).limit(limit))
    ).all()
    return {
        "items": [serialize_question(q) for q in rows],
        "total": total,
    }


async def get_bank_question_detail(
    session: AsyncSession,
    ws_id: int,
    resource_id: Any,
) -> dict[str, Any] | None:
    stmt = (
        select(Question)
        .options(joinedload(Question.skill))
        .where(
            visible_question_workspace_clause(ws_id),
            (
                Question.generation_meta["assessment_use"].as_string().is_distinct_from("PRACTICE_ONLY")
                | (owned_question_clause() & allow_shared_public_bank_clause(ws_id))
                | study_review_question_clause(ws_id)
                | private_library_question_clause(ws_id)
            ),
        )
    )
    if isinstance(resource_id, int) or (isinstance(resource_id, str) and resource_id.isdigit()):
        stmt = stmt.where(Question.id == int(resource_id))
    else:
        stmt = stmt.where(Question.short_code == str(resource_id).strip())
    q = await session.scalar(stmt)
    if q is None:
        return None

    mistake = await get_latest_wrong_entry_for_question(session, ws_id, q)
    answer_html = current_reference(q)
    related_lesson_raw = await lookup_related_lesson(session, ws_id, q)
    related_lesson: dict[str, Any] | None = None
    if related_lesson_raw:
        nid = related_lesson_raw.get("note_id")
        sid = related_lesson_raw.get("study_session_id")
        lesson_url = f"/chat/{sid}?study_note={nid}&tab=read" if sid else f"/chat?study_note={nid}&tab=read"
        related_lesson = {**related_lesson_raw, "url": lesson_url}

    # Mirror `bank_detail` exposure boundary: fast lock-free existence check avoids serializing
    # repeat READ_ONLY calls on Workspace FOR UPDATE; when a new audit event is emitted, signal
    # `execute_single_agent_tool` via `session.info["commit_audit_events"]` so it commits durably.
    if answer_html or q.rubric:
        from app.domains.learning.exposure import EVENT_KIND, record_reference_exposure

        existing_exposure = await session.scalar(
            select(Event.id)
            .where(
                Event.workspace_id == ws_id,
                Event.kind == EVENT_KIND,
                Event.payload["question_id"].as_integer() == q.id,
            )
            .limit(1)
        )
        if existing_exposure is None:
            ws = await session.get(Workspace, ws_id)
            if ws is not None:
                await record_reference_exposure(session, ws, q, source="agent_get_question")
                sess_info = getattr(session, "info", None)
                if isinstance(sess_info, dict):
                    sess_info["commit_audit_events"] = True

    payload = serialize_question(q, mistake=mistake)
    payload.update(
        {
            "options": list(q.options) if isinstance(q.options, list) else q.options,
            "rubric": q.rubric,
            "answer_html": answer_html,
            "answer_summary": _strip_html_summary(answer_html),
            "related_lesson": related_lesson,
            "keywords": list(q.keywords or []),
            "role": q.role,
            "level": q.level,
            "occurred_on": q.occurred_on.isoformat() if q.occurred_on else None,
        }
    )
    return payload


__all__ = [
    "get_bank_question_detail",
    "query_bank_questions",
    "question_url",
    "serialize_question",
]
