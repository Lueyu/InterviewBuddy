"""Inject note-bound Pre/Post exam gaps & tech-tutor v3 gap-targeted derivation strategy into StudySplitPane turns."""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.assessment.exams.note_mastery import build_note_mastery_loop_summary


async def load_study_pane_mastery_context(
    session: AsyncSession,
    workspace_id: int,
    note_id: int | None,
    *,
    pack_id: str | None = None,
) -> dict[str, Any] | None:
    """Load compact Pre/Post Hake snapshot and exact missed_points for the active study_note turn."""
    if not isinstance(note_id, int) or note_id <= 0:
        return None
    summary = await build_note_mastery_loop_summary(session, workspace_id, note_id)
    if summary["completed_count"] <= 0 and not summary["latest_gaps"]:
        return None

    pre = summary.get("pre_exam")
    post = summary.get("post_exam")
    latest = summary.get("latest_completed_exam")
    compact_gaps: list[dict[str, Any]] = []
    for g in (summary.get("latest_gaps") or [])[:5]:
        compact_gaps.append({
            "order_no": g["order_no"],
            "question": g["question_title"][:140],
            "verdict": g["verdict"],
            "score": f"{g['points']}/{g['max_points']}",
            "missed_points": g["missed_points"][:4],
            "zero_criteria": g["zero_criteria"][:3],
            **({"advice": g["advice"][:160]} if g.get("advice") else {}),
        })

    hake_val = summary.get("hake_gain")
    hake_str = (
        f"{hake_val * 100:.1f}%"
        if isinstance(hake_val, (int, float))
        else ("N/A (baseline 100%)" if summary.get("hake_status") == "baseline_full" else "pending")
    )

    is_consulting = str(pack_id or "").strip().lower() == "management-consulting"
    directive = (
        "CASE-TUTOR GAP-TARGETED DERIVATION (ACTIVE FOR THIS BUSINESS LESSON): "
        "The learner has completed closed-book assessment(s) on this lesson; exact missed_points and zero-score rubric holes are attached in `mastery_loop.latest_gaps`. "
        "1) Skip concepts the learner already answered accurately and spend 100% of effort closing the exact gaps listed. "
        "2) Lead with crisp commercial intuition and the core equation (unit economics, valuation, or North Star tree) before details; ask ONLY ONE crisp decision or math hook per turn. "
        "3) If a gap scored 0/full, first lay out the two competing commercial frameworks before asking the learner to reason—never force blind guessing. "
        "4) Immediately honor a user request like '直讲' / 'just explain' with a crystal-clear direct derivation (do NOT suggest skipping post-test verification). "
        "5) Drill the 3-block Pyramid executive skeleton to eliminate 0-point omitted sections: "
        "(1) Conclusion-First recommendation -> (2) 2-3 quantified pillars & formula sanity checks -> (3) Top execution risk & 90-day pilot mitigation. "
        "6) Strictly stay in business/consulting terminology—zero software engineering, code, or CI jargon."
        if is_consulting
        else (
            "TECH-TUTOR V3 GAP-TARGETED DERIVATION (ACTIVE FOR THIS LESSON): "
            "The learner has completed closed-book assessment(s) on this lesson; exact missed_points and zero-score rubric holes are attached in `mastery_loop.latest_gaps`. "
            "1) Skip concepts the learner already answered accurately and spend 100% of effort closing the exact gaps listed. "
            "2) Lead with a crisp everyday analogy + underlying engine/physical invariant before application layers; ask ONLY ONE crisp trade-off hook per turn. "
            "3) If a gap scored 0/full (blank or fundamental misconception), first present a clean 2-camp mental model before asking the learner to reason—never force blind guessing. "
            "4) Immediately honor a user request like '直讲' / 'just explain' by giving a crystal-clear direct derivation (do NOT suggest skipping post-test verification). "
            "5) Drill the 4-block interview answer skeleton to eliminate 0-point omitted sections: "
            "(1) Conclusion / stop-the-bleeding first -> (2) Core mechanism / layered attribution -> (3) Boundaries, auth & quantitative formula -> (4) Observability & CI regression guard. "
            "6) Keep main explanations free of raw multi-line source dumps, internal filenames, or private variable names unless the learner explicitly asks to inspect live source."
        )
    )

    return {
        "note_id": int(note_id),
        "pre_score": pre["score"] if pre else None,
        "post_score": post["score"] if post else None,
        "hake_gain": hake_val,
        "hake_label": hake_str,
        "passed": bool(summary.get("passed")),
        "zero_rubric_holes": int(summary.get("zero_rubric_holes") or 0),
        "latest_exam_id": latest["exam_id"] if latest else None,
        "latest_phase": latest["phase"] if latest else None,
        "latest_gaps": compact_gaps,
        "recommended_action": summary.get("recommended_action"),
        "directive": directive,
    }


__all__ = ["load_study_pane_mastery_context"]
