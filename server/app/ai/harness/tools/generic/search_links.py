"""Canonical internal URL builder & legacy `short_code` backfill for `search_knowledge` hits."""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Question
from app.platform.workspace.visibility import visible_question_workspace_clause


_MAX_PG_BIGINT = (1 << 63) - 1


def parse_positive_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val if 1 <= val <= _MAX_PG_BIGINT else None
    if isinstance(val, str):
        s = val.strip()
        if s.isascii() and s.isdigit():
            parsed = int(s)
            return parsed if 1 <= parsed <= _MAX_PG_BIGINT else None
    return None


def _positive_int(val: Any) -> int | None:
    return parse_positive_int(val)


def build_srs_card_url(note_id: Any, *, srs_filter: str = "due") -> str | None:
    """Return authoritative relative route for reviewing a note's SRS cards in chat split pane."""
    nid = _positive_int(note_id)
    if not nid:
        return None
    flt = str(srs_filter or "due").strip().lower()
    if flt not in ("lesson", "due", "weak"):
        flt = "due"
    return f"/chat?study_note={nid}&tab=srs&srs_filter={flt}"


def build_exam_url(exam_id: Any) -> str | None:
    """Return authoritative relative route for opening an exam or retest session."""
    eid = _positive_int(exam_id)
    return f"/exam/{eid}" if eid else None


def build_podcast_url(episode_id: Any) -> str:
    """Return authoritative relative route for a commute podcast episode."""
    eid = _positive_int(episode_id)
    return f"/library/podcasts?episode={eid}" if eid else "/library/podcasts"


def build_knowledge_doc_url(document_id: Any) -> str:
    """Return authoritative relative route for an uploaded knowledge document."""
    did = _positive_int(document_id)
    return f"/library/materials?doc={did}" if did else "/library/materials"


def build_voice_companion_url(
    topic: str | None = None,
    *,
    from_session_id: Any = None,
) -> str:
    """Return authoritative relative route for launching the bedside voice companion."""
    parts: list[str] = []
    clean_topic = str(topic or "").strip()[:120]
    if clean_topic:
        parts.append(f"topic={quote(clean_topic, safe='')}")
    sid = _positive_int(from_session_id)
    if sid:
        parts.append(f"from={quote(f'/chat/{sid}', safe='/')}")
    return f"/voice?{'&'.join(parts)}" if parts else "/voice"


def build_voice_mock_report_url(session_id: Any) -> str:
    """Return authoritative relative route for reviewing a voice mock session."""
    sid = _positive_int(session_id)
    return f"/chat/{sid}" if sid else "/twin"


def build_plan_item_url(
    kind: str,
    *,
    key: str = "",
    task_id: Any = None,
    note_id: Any = None,
) -> str:
    """Return authoritative relative route for a daily plan item, retest, or curriculum lesson."""
    clean_kind = str(kind or "").strip().lower()
    tid = _positive_int(task_id)
    nid = _positive_int(note_id)
    safe_key = quote(str(key or "").strip(), safe="-_.:")
    if clean_kind == "retest":
        return f"/chat?skill=exam&retest_task_id={tid}" if tid else "/chat?skill=exam"
    if clean_kind in ("lesson", "curriculum") and nid:
        return f"/chat?study_note={nid}&tab=read"
    if clean_kind in ("mock", "sprint"):
        return f"/chat?skill=mock&item={safe_key}" if safe_key else "/chat?skill=mock"
    if clean_kind == "review":
        return f"/chat?skill=feynman&item={safe_key}" if safe_key else "/chat?skill=feynman"
    return f"/chat?skill=drill&item={safe_key}" if safe_key else "/chat?skill=drill"


def build_knowledge_hit_url(
    kind: str,
    *,
    source_id: Any = None,
    document_id: Any = None,
    short_code: str | None = None,
) -> str | None:
    """Return authoritative relative in-app route for a RAG/bank hit, or None when unresolvable."""
    clean_kind = str(kind or "").strip()
    if clean_kind == "library_question":
        code = str(short_code or "").strip()
        return f"/library/questions?code={quote(code, safe='-_.')}" if code else None
    if clean_kind == "library_note":
        nid = _positive_int(source_id)
        return f"/chat?study_note={nid}&tab=read" if nid else None
    if clean_kind == "knowledge_doc":
        did = _positive_int(document_id) or _positive_int(source_id)
        return f"/library/materials?doc={did}" if did else None
    if clean_kind == "project_dossier":
        return "/library/projects"
    if clean_kind == "jd_source":
        return "/library/materials?tab=jds"
    return None


async def enrich_knowledge_hits(
    session: AsyncSession | None,
    workspace_id: int,
    hits: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Backfill `short_code` for legacy mirrored question chunks and attach canonical `url` to all hits."""
    missing_qids: set[int] = set()
    for hit in hits:
        if hit.get("kind") != "library_question":
            continue
        asset_meta = hit.get("asset_meta") if isinstance(hit.get("asset_meta"), dict) else {}
        code = str(hit.get("short_code") or asset_meta.get("short_code") or "").strip()
        if code:
            hit["short_code"] = code
            continue
        qid = _positive_int(hit.get("source_id")) or _positive_int(asset_meta.get("id"))
        if qid is not None:
            missing_qids.add(qid)

    code_by_id: dict[int, str] = {}
    if missing_qids and session is not None:
        rows = (
            await session.execute(
                select(Question.id, Question.short_code).where(
                    Question.id.in_(sorted(missing_qids)),
                    visible_question_workspace_clause(workspace_id),
                )
            )
        ).all()
        for qid, short_code in rows:
            if short_code:
                code_by_id[int(qid)] = str(short_code).strip()

    for hit in hits:
        kind = str(hit.get("kind") or "")
        asset_meta = hit.get("asset_meta") if isinstance(hit.get("asset_meta"), dict) else {}
        short_code = str(hit.get("short_code") or asset_meta.get("short_code") or "").strip() or None
        if kind == "library_question" and not short_code:
            qid = _positive_int(hit.get("source_id")) or _positive_int(asset_meta.get("id"))
            if qid is not None and qid in code_by_id:
                short_code = code_by_id[qid]
                hit["short_code"] = short_code
        url = build_knowledge_hit_url(
            kind,
            source_id=hit.get("source_id"),
            document_id=hit.get("document_id"),
            short_code=short_code,
        )
        if url:
            hit["url"] = url
    return hits


__all__ = [
    "build_exam_url",
    "parse_positive_int",
    "build_knowledge_doc_url",
    "build_knowledge_hit_url",
    "build_plan_item_url",
    "build_podcast_url",
    "build_srs_card_url",
    "build_voice_companion_url",
    "build_voice_mock_report_url",
    "enrich_knowledge_hits",
]
