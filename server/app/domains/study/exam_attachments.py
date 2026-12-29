"""Turn-scoped exam context attachment parsing, ambient pointer loading, and voice-mock resource lookup."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Exam, ExamQuestion, StudySession


def _positive_int(raw: Any) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        val = int(str(raw).strip())
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def merge_context_attachments(
    existing_pinned: Sequence[Mapping[str, Any]] | None,
    incoming: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(next_pinned_contexts, merged_turn_contexts)`` applying pin/unpin transitions deterministically."""
    pinned_list = [dict(c) for c in (existing_pinned or []) if isinstance(c, Mapping)]
    incoming_list = [dict(c) for c in (incoming or []) if isinstance(c, Mapping)]
    if incoming_list:
        pinned_map = {f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}": c for c in pinned_list}
        for c in incoming_list:
            ck = f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}"
            if c.get("unpin"):
                pinned_map.pop(ck, None)
            elif c.get("pinned"):
                pinned_map[ck] = c
        pinned_list = list(pinned_map.values())[:12]

    merged: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for c in [*pinned_list, *incoming_list]:
        if c.get("unpin"):
            continue
        ck = f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}"
        if ck not in seen_keys:
            seen_keys.add(ck)
            merged.append(c)
    return pinned_list, merged[:16]


def extract_all_exam_ids_from_attachments(
    attachments: Sequence[Mapping[str, Any]] | None,
) -> set[int]:
    """Return every exam_id referenced by non-unpin exam attachments (uncapped, checks both meta and ref_id)."""
    ids: set[int] = set()
    for raw in attachments or []:
        if not isinstance(raw, Mapping) or raw.get("unpin"):
            continue
        kind = str(raw.get("kind") or "").strip().lower()
        if kind not in ("exam", "exam_question"):
            continue
        meta = raw.get("meta") if isinstance(raw.get("meta"), Mapping) else {}
        meta_eid = _positive_int(meta.get("exam_id"))
        if meta_eid is not None:
            ids.add(meta_eid)
        ref_str = str(raw.get("ref_id") or "").strip()
        if ref_str:
            ref_head = ref_str.split(":", 1)[0] if ":" in ref_str else ref_str
            ref_eid = _positive_int(ref_head)
            if ref_eid is not None:
                ids.add(ref_eid)
    return ids


def parse_exam_attachments(
    attachments: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Extract normalized turn-scoped ``exam`` and ``exam_question`` bindings from context attachments."""
    items: list[dict[str, Any]] = []
    seen: set[tuple[int, int | None]] = set()
    for raw in attachments or []:
        if not isinstance(raw, Mapping) or raw.get("unpin"):
            continue
        kind = str(raw.get("kind") or "").strip().lower()
        if kind not in ("exam", "exam_question"):
            continue
        meta = raw.get("meta") if isinstance(raw.get("meta"), Mapping) else {}
        ref_str = str(raw.get("ref_id") or "").strip()
        exam_id: int | None = None
        order_no: int | None = None

        if kind == "exam_question":
            exam_id = _positive_int(meta.get("exam_id"))
            order_no = _positive_int(meta.get("order_no"))
            if (exam_id is None or order_no is None) and ":" in ref_str:
                eid_part, ord_part = ref_str.split(":", 1)
                exam_id = exam_id or _positive_int(eid_part)
                order_no = order_no or _positive_int(ord_part)
        else:
            exam_id = _positive_int(meta.get("exam_id")) or _positive_int(ref_str)
            if exam_id is None and ":" in ref_str:
                eid_part, ord_part = ref_str.split(":", 1)
                exam_id = _positive_int(eid_part)
                order_no = _positive_int(ord_part)

        if exam_id is None:
            continue
        key = (exam_id, order_no)
        if key in seen:
            continue
        seen.add(key)
        rubric = str(meta.get("rubric_criterion") or "").strip()[:200] or None
        items.append(
            {
                "exam_id": exam_id,
                "order_no": order_no,
                "rubric_criterion": rubric,
                "pinned": bool(raw.get("pinned")),
            }
        )
        if len(items) >= 4:
            break
    return items


def build_turn_exam_review_binding(
    merged_attachments: Sequence[Mapping[str, Any]] | None,
    *,
    explicit_exam_id: int | None = None,
    explicit_order_no: int | None = None,
    review_mode: str | None = None,
    rubric_criterion: str | None = None,
) -> dict[str, Any] | None:
    """Resolve turn-scoped exam review binding strictly from this turn's explicit attachments or params."""
    parsed = parse_exam_attachments(merged_attachments)
    if explicit_exam_id is not None:
        key = (int(explicit_exam_id), int(explicit_order_no) if explicit_order_no else None)
        if not any((it["exam_id"], it["order_no"]) == key for it in parsed):
            parsed.insert(
                0,
                {
                    "exam_id": key[0],
                    "order_no": key[1],
                    "rubric_criterion": rubric_criterion,
                    "pinned": False,
                },
            )
    if not parsed:
        return None
    primary = parsed[0]
    binding: dict[str, Any] = {
        "exam_id": primary["exam_id"],
        "order_no": primary["order_no"],
        "review_mode": review_mode or "direct",
        "rubric_criterion": primary.get("rubric_criterion") or rubric_criterion,
    }
    if len(parsed) > 1:
        binding["items"] = [
            {
                "exam_id": it["exam_id"],
                "order_no": it["order_no"],
                "rubric_criterion": it.get("rubric_criterion"),
            }
            for it in parsed[:4]
        ]
    return binding


async def load_ambient_exam_handle(
    session: AsyncSession,
    workspace_id: int,
    exam_id: int,
    *,
    source: str,
) -> dict[str, Any] | None:
    """Load a tiny (~40-token) read-only pointer to a visible or recently referenced exam."""
    row = (
        await session.execute(
            select(Exam.id, Exam.title, Exam.kind, Exam.status, Exam.score).where(
                Exam.id == exam_id,
                Exam.workspace_id == workspace_id,
            )
        )
    ).first()
    if row is None:
        return None
    q_count = int(
        (
            await session.scalar(
                select(func.count(ExamQuestion.id)).where(ExamQuestion.exam_id == exam_id)
            )
        )
        or 0
    )
    return {
        "exam_id": int(row.id),
        "title": str(row.title or "")[:120],
        "kind": str(row.kind or ""),
        "status": str(row.status or ""),
        "score": row.score,
        "question_count": q_count,
        "source": source,
    }


async def load_voice_mock_resource_dict(
    session: AsyncSession,
    workspace_id: int,
    exam: Exam,
) -> dict[str, Any] | None:
    """Return structured voice battle report fields for ``get_resource(kind='exam', id=...)``."""
    summary = exam.summary if isinstance(exam.summary, dict) else {}
    report = summary.get("voice_battle_report") if isinstance(summary.get("voice_battle_report"), dict) else None
    if report is None:
        cfg = exam.interview_config if isinstance(exam.interview_config, dict) else {}
        sid_int = _positive_int(cfg.get("voice_session_id") or summary.get("session_id"))
        if sid_int is not None:
            srow = await session.get(StudySession, sid_int)
            if srow is not None and srow.workspace_id == workspace_id:
                vm = (srow.context or {}).get("voice_mock") or {}
                if isinstance(vm.get("battle_report"), dict):
                    report = vm["battle_report"]
    if not isinstance(report, dict):
        return None
    return {
        "exam_id": exam.id,
        "title": exam.title,
        "kind": exam.kind,
        "status": exam.status,
        "score": exam.score if exam.score is not None else report.get("overall_score"),
        "generation_mode": report.get("generation_mode"),
        "readiness_level": report.get("readiness_level"),
        "executive_summary": report.get("executive_summary"),
        "dimension_scores": (report.get("dimension_scores") or [])[:6],
        "skill_assessments": (report.get("skill_assessments") or [])[:8],
        "question_reviews": (report.get("question_reviews") or [])[:8],
        "jd_match": report.get("jd_match"),
        "delivery_feedback": (report.get("delivery_feedback") or [])[:4],
        "coaching_plan": (report.get("coaching_plan") or [])[:5],
        "completed_at": exam.completed_at.isoformat() if exam.completed_at else None,
        "user_answer_provenance": "user_statement",
    }
