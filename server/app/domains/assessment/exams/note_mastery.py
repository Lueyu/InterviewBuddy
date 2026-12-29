"""Note-linked Pre/Post Exam Mastery Loop: skill binding, anti-collision history, Hake gain & gap extraction."""
from __future__ import annotations

from collections.abc import Mapping
import datetime as dt
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.domains.assessment.exams.schemas import InterviewExamConfig, QuestionFormat
from app.domains.assessment.expiration import can_auto_submit_expired, exam_deadline
from app.domains.assessment.report_scores import feedback_object
from app.models.exam import Exam, ExamQuestion
from app.models.study_notes import StudyNote, StudyNoteVersion

ExamPhase = Literal["pre", "post"]

HEAVY_OPEN_FORMATS: frozenset[str] = frozenset({"open", "code", "case_proposal"})
MIN_HEAVY_OPEN_COUNT = 4
MIN_HEAVY_OPEN_MINUTES = 30
BALANCED_NOTE_EXAM_MINUTES = 25
MASTERY_PASS_SCORE_PCT = 75.0
MAX_AVOID_TITLES = 24
MAX_LESSON_EXCERPT_CHARS = 1800
MAX_GAP_ITEMS = 8


def enforce_exam_timing_guardrail(
    mix: Mapping[QuestionFormat, int] | None,
    duration_minutes: int | None,
) -> tuple[int | None, bool]:
    """Protect against timing confounders (e.g., 4+ multi-part open/code/case essays squeezed under 30 min)."""
    if duration_minutes is None:
        return None, False
    if not mix:
        return duration_minutes, False
    heavy_count = sum(int(qty or 0) for fmt, qty in mix.items() if fmt in HEAVY_OPEN_FORMATS and int(qty or 0) > 0)
    if heavy_count >= MIN_HEAVY_OPEN_COUNT and duration_minutes < MIN_HEAVY_OPEN_MINUTES:
        return MIN_HEAVY_OPEN_MINUTES, True
    return duration_minutes, False


def compute_hake_gain(
    pre_score: float | None,
    post_score: float | None,
    *,
    zero_rubric_holes: int = 0,
) -> tuple[float | None, str, bool]:
    """Compute Hake normalized gain <g> = (Post - Pre) / (100 - Pre) with zero-division & negative-gain honesty."""
    if pre_score is None or post_score is None:
        return None, "pending", False
    pre_val = max(0.0, min(100.0, float(pre_score)))
    post_val = max(0.0, min(100.0, float(post_score)))
    passed = post_val >= MASTERY_PASS_SCORE_PCT and zero_rubric_holes == 0
    if pre_val >= 100.0:
        return None, "baseline_full", passed
    gain = round((post_val - pre_val) / (100.0 - pre_val), 4)
    if gain < 0.0:
        return gain, "negative", False
    return gain, ("mastered" if passed else "in_progress"), passed


def _clean_lesson_title(raw: str | None) -> str:
    txt = " ".join(str(raw or "").split()).strip()
    return txt[:120]


async def prepare_note_bound_exam_config(
    session: AsyncSession,
    workspace_id: int,
    config: InterviewExamConfig | None,
    *,
    fallback_count: int = 5,
    requested_duration: int | None = None,
) -> tuple[InterviewExamConfig | None, StudyNote | None, int | None]:
    """Validate note ownership, backfill domain skill_key/topic, and apply open-essay timing floor."""
    if config is None:
        return None, None, requested_duration
    mix = config.target_mix(fallback_count)
    raw_dur = config.duration_minutes if config.duration_minutes is not None else requested_duration
    safe_dur, dur_adjusted = enforce_exam_timing_guardrail(mix, raw_dur)
    updated_fields: dict[str, Any] = {}
    if dur_adjusted and safe_dur is not None:
        updated_fields["duration_minutes"] = safe_dur

    note: StudyNote | None = None
    if config.source_note_id is not None:
        note = await session.scalar(
            select(StudyNote).where(
                StudyNote.id == int(config.source_note_id),
                StudyNote.workspace_id == workspace_id,
            )
        )
        if note is None:
            raise HTTPException(404, "未找到关联的课程讲义或无权访问。")
        if not (config.skill_key or "").strip() and (note.domain_id or "").strip():
            updated_fields["skill_key"] = str(note.domain_id).strip()[:64]
        if not (config.topic or "").strip():
            updated_fields["topic"] = _clean_lesson_title(note.title)

    if updated_fields:
        config = config.model_copy(update=updated_fields)
    effective_duration = safe_dur if dur_adjusted else (config.duration_minutes or requested_duration)
    return config, note, effective_duration


async def load_note_exam_generation_context(
    session: AsyncSession,
    workspace_id: int,
    note_id: int | None,
    *,
    exam_phase: str | None = None,
) -> dict[str, Any] | None:
    """Load note semantic anchor & all historical question stems for this note to block Pre/Post collisions."""
    if note_id is None:
        return None
    note = await session.scalar(
        select(StudyNote).where(StudyNote.id == int(note_id), StudyNote.workspace_id == workspace_id)
    )
    if note is None:
        return None
    excerpt = ""
    if note.current_version_id:
        ver = await session.get(StudyNoteVersion, note.current_version_id)
        if ver is not None:
            excerpt = " ".join((ver.semantic_body or "").split())[:MAX_LESSON_EXCERPT_CHARS]

    hist_rows = (
        await session.execute(
            select(ExamQuestion.creation_snapshot, ExamQuestion.frozen_snapshot, Exam.id)
            .join(Exam, Exam.id == ExamQuestion.exam_id)
            .where(Exam.workspace_id == workspace_id, Exam.source_note_id == note.id)
            .order_by(Exam.id.desc(), ExamQuestion.order_no.asc())
            .limit(48)
        )
    ).all()
    avoid_titles: list[str] = []
    seen_norm: set[str] = set()
    for c_snap, f_snap, _eid in hist_rows:
        snap = f_snap if isinstance(f_snap, dict) else (c_snap if isinstance(c_snap, dict) else {})
        title = " ".join(str(snap.get("title") or "").split()).strip()
        if not title:
            continue
        key = title.casefold()
        if key not in seen_norm:
            seen_norm.add(key)
            avoid_titles.append(title[:220])
        if len(avoid_titles) >= MAX_AVOID_TITLES:
            break

    return {
        "note_id": int(note.id),
        "note_title": _clean_lesson_title(note.title),
        "domain_id": (note.domain_id or "").strip() or None,
        "exam_phase": exam_phase if exam_phase in ("pre", "post") else None,
        "lesson_excerpt": excerpt,
        "avoid_titles": avoid_titles,
    }


def build_note_phase_prompt_directive(note_ctx: Mapping[str, Any] | None) -> str:
    """Build authoritative prompt instructions for note-anchored pre-tests and unseen-domain post-tests."""
    if not note_ctx:
        return ""
    title = str(note_ctx.get("note_title") or "").strip()
    phase = str(note_ctx.get("exam_phase") or "").strip().lower()
    lines = [
        f"LESSON MASTERY ANCHOR (NOTE #{note_ctx.get('note_id')} · {title}):",
        "- Ground every question strictly in the core mechanism and architectural trade-offs of `lesson_anchor`.",
        "- Do NOT ask candidates to recall private source filenames, line numbers, or internal variable names; test mechanisms, boundaries, quantitative formulas, and layered troubleshooting.",
    ]
    if note_ctx.get("avoid_titles"):
        lines.append(
            "- STRICT ANTI-COLLISION: Never reuse, paraphrase, or mirror any stem or concrete scenario in `avoid_duplicate_titles`."
        )
    if phase == "post":
        lines.extend([
            "- POST-TEST UNSEEN DOMAIN TRANSFER (MANDATORY): This is a closed-book mastery transfer verification.",
            "  Every scenario, spot_bug, and open question MUST switch to a fresh, unfamiliar business domain "
            "(e.g., e-commerce peak traffic, financial risk control, clinical RAG retrieval, multi-tenant support routing, IoT telemetry) "
            "distinct from both `lesson_anchor` examples and `avoid_duplicate_titles`, while testing the exact same underlying mechanism.",
            "- Open-question `rubric_points` MUST cover: (1) core mechanism & failure boundary, (2) trade-off/cost or quantitative formula, and (3) observability/guardrail.",
        ])
    elif phase == "pre":
        lines.append(
            "- PRE-TEST DIAGNOSTIC BASELINE: Probe genuine mechanistic understanding and common misconceptions; "
            "open-question `rubric_points` should cleanly separate core mechanism, trade-off boundaries, and observability."
        )
    return "\n".join(lines)


def _normalize_str_list(values: Any, *, max_items: int = 6, max_len: int = 200) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for item in values:
        if isinstance(item, dict):
            text = str(
                item.get("title")
                or item.get("detail")
                or item.get("reasoning_summary")
                or item.get("error_id")
                or ""
            ).strip()
        else:
            text = str(item).strip()
        if text and text not in out:
            out.append(text[:max_len])
        if len(out) >= max_items:
            break
    return out


def extract_exam_gap_items(exam: Exam, *, max_items: int = MAX_GAP_ITEMS) -> tuple[list[dict[str, Any]], int]:
    """Extract structured missed points and count strict zero-score rubric holes from a completed Exam."""
    gaps: list[dict[str, Any]] = []
    zero_rubric_holes = 0
    ordered_qs = sorted(list(exam.questions or []), key=lambda eq: eq.order_no)
    for eq in ordered_qs:
        ans = eq.answer
        if ans is None:
            continue
        snap = eq.frozen_snapshot if isinstance(eq.frozen_snapshot, dict) else (eq.creation_snapshot or {})
        q_title = str(snap.get("title") or (eq.question.title if eq.question else "") or "").strip()[:220]
        fb = feedback_object(ans.feedback)
        missed = _normalize_str_list(fb.get("missed_points") or [])
        crit_errors = _normalize_str_list(fb.get("critical_errors") or [], max_items=4)
        zero_criteria: list[str] = []
        raw_cscores = fb.get("criterion_scores")
        if isinstance(raw_cscores, list):
            rubric_criteria = {
                str(c.get("criterion_id")): str(c.get("title") or c.get("criterion_id"))
                for c in ((snap.get("rubric") or {}).get("criteria") or [])
                if isinstance(c, dict) and c.get("criterion_id") is not None
            }
            for row in raw_cscores:
                if not isinstance(row, dict):
                    continue
                score_val = row.get("score")
                if isinstance(score_val, (int, float)) and not isinstance(score_val, bool) and float(score_val) <= 0.0:
                    cid = str(row.get("criterion_id") or "")
                    cname = str(row.get("title") or rubric_criteria.get(cid) or cid or "未命名维度").strip()[:120]
                    zero_criteria.append(cname)
        verdict = str(ans.verdict or "").upper()
        pts = float(ans.points) if ans.points is not None else 0.0
        max_pts = float(ans.max_points) if ans.max_points and ans.max_points > 0 else 5.0
        if zero_criteria:
            zero_rubric_holes += len(zero_criteria)
        elif verdict == "WRONG" and pts <= 0.0:
            zero_rubric_holes += 1

        if (verdict in ("WRONG", "PARTIAL") or missed or zero_criteria or crit_errors) and len(gaps) < max_items:
            advice = str(fb.get("advice") or fb.get("judge_reasoning") or "").strip()[:260]
            gaps.append({
                "exam_id": int(exam.id),
                "phase": exam.exam_phase,
                "order_no": int(eq.order_no),
                "question_title": q_title,
                "verdict": verdict or "PARTIAL",
                "points": round(pts, 2),
                "max_points": round(max_pts, 2),
                "missed_points": missed,
                "zero_criteria": zero_criteria,
                "critical_errors": crit_errors,
                "advice": advice,
            })
    return gaps, zero_rubric_holes


def _effective_exam_status(exam: Exam, *, now: dt.datetime) -> str:
    if exam.status == Exam.STATUS_ACTIVE and exam.kind != Exam.KIND_VOICE_MOCK:
        dl = exam_deadline(exam)
        if dl is not None and now >= dl:
            return Exam.STATUS_SCORING if can_auto_submit_expired(exam) else Exam.STATUS_EXPIRED
    return exam.status


_IN_PROGRESS_STATUSES: frozenset[str] = frozenset({
    Exam.STATUS_CREATED,
    Exam.STATUS_ACTIVE,
    Exam.STATUS_SUBMITTED,
    Exam.STATUS_TRANSCRIPT_CONFIRMED,
    Exam.STATUS_FROZEN,
    Exam.STATUS_SCORING,
    Exam.STATUS_SCORING_RETRY_WAIT,
})


def _serialize_phase_exam(
    exam: Exam | None,
    *,
    zero_holes: int | None = None,
    effective_status: str | None = None,
) -> dict[str, Any] | None:
    if exam is None:
        return None
    return {
        "exam_id": int(exam.id),
        "title": exam.title,
        "phase": exam.exam_phase,
        "status": effective_status or exam.status,
        "score": round(float(exam.score), 1) if exam.score is not None else None,
        "question_count": len(exam.questions or []),
        "completed_at": exam.completed_at.isoformat() if exam.completed_at else None,
        "started_at": exam.started_at.isoformat() if exam.started_at else None,
        **({"zero_rubric_holes": int(zero_holes)} if zero_holes is not None else {}),
    }


async def build_note_mastery_loop_summary(
    session: AsyncSession,
    workspace_id: int,
    note_id: int,
) -> dict[str, Any]:
    """Aggregate Pre -> Post scores, Hake normalized gain, active attempt, and latest missed points for one StudyNote."""
    rows = list(
        (
            await session.scalars(
                select(Exam)
                .where(
                    Exam.workspace_id == workspace_id,
                    Exam.source_note_id == int(note_id),
                    Exam.kind != "practice",
                    Exam.status.not_in((Exam.STATUS_ABORTED, Exam.STATUS_EXPIRED)),
                )
                .options(
                    selectinload(Exam.questions).selectinload(ExamQuestion.answer),
                    selectinload(Exam.questions).selectinload(ExamQuestion.question),
                )
                .order_by(Exam.id.desc())
                .limit(20)
            )
        ).all()
    )
    now = dt.datetime.now(dt.timezone.utc)
    live_rows: list[tuple[Exam, str]] = []
    for e in rows:
        eff_st = _effective_exam_status(e, now=now)
        if eff_st == Exam.STATUS_EXPIRED:
            continue
        live_rows.append((e, eff_st))

    active_pair = next(((e, st) for e, st in live_rows if st in _IN_PROGRESS_STATUSES), None)
    active_exam = active_pair[0] if active_pair else None
    active_status = active_pair[1] if active_pair else None
    completed = [e for e, st in live_rows if st == Exam.STATUS_COMPLETED and e.score is not None]
    pre_exam = next((e for e in completed if e.exam_phase == "pre"), None)
    post_exam = next((e for e in completed if e.exam_phase == "post"), None)
    latest_completed = completed[0] if completed else None

    post_gaps, post_zero_holes = extract_exam_gap_items(post_exam) if post_exam is not None else ([], 0)
    latest_gaps, latest_zero_holes = (
        (post_gaps, post_zero_holes)
        if (latest_completed is not None and post_exam is not None and latest_completed.id == post_exam.id)
        else (extract_exam_gap_items(latest_completed) if latest_completed is not None else ([], 0))
    )

    hake_gain, hake_status, passed = compute_hake_gain(
        pre_exam.score if pre_exam is not None else None,
        post_exam.score if post_exam is not None else None,
        zero_rubric_holes=post_zero_holes,
    )

    if active_exam is not None:
        recommended_action = "resume_exam"
    elif pre_exam is None and post_exam is None:
        recommended_action = "start_pre"
    elif post_exam is None:
        recommended_action = "tutor_gaps" if latest_gaps else "start_post"
    elif passed:
        recommended_action = "mastered"
    else:
        recommended_action = "patch_and_retest"

    return {
        "note_id": int(note_id),
        "attempt_count": len(live_rows),
        "completed_count": len(completed),
        "active_exam": _serialize_phase_exam(active_exam, effective_status=active_status),
        "pre_exam": _serialize_phase_exam(pre_exam),
        "post_exam": _serialize_phase_exam(post_exam, zero_holes=post_zero_holes) if post_exam is not None else None,
        "latest_completed_exam": _serialize_phase_exam(latest_completed, zero_holes=latest_zero_holes),
        "hake_gain": hake_gain,
        "hake_status": hake_status,
        "passed": passed,
        "zero_rubric_holes": post_zero_holes if post_exam is not None else latest_zero_holes,
        "latest_gaps": latest_gaps,
        "recommended_action": recommended_action,
    }


__all__ = [
    "BALANCED_NOTE_EXAM_MINUTES",
    "HEAVY_OPEN_FORMATS",
    "MASTERY_PASS_SCORE_PCT",
    "MIN_HEAVY_OPEN_COUNT",
    "MIN_HEAVY_OPEN_MINUTES",
    "build_note_mastery_loop_summary",
    "build_note_phase_prompt_directive",
    "compute_hake_gain",
    "enforce_exam_timing_guardrail",
    "extract_exam_gap_items",
    "load_note_exam_generation_context",
    "prepare_note_bound_exam_config",
]
