"""FSRS-4.5 dynamic spaced repetition scheduler & curriculum progress aggregator."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.models.study_notes import StudyCard, StudyNote

ReviewRating = Literal["again", "hard", "good", "easy"]

# Legacy stage-index reference kept for backwards compatibility; active scheduling uses FSRS-4.5.
STAGE_GOOD_INTERVAL_DAYS: tuple[int, ...] = (1, 3, 7, 14, 30)
MAX_SRS_STAGE: int = 4
AGAIN_REVIEW_DELAY = timedelta(minutes=10)

FSRS_SCHEDULER_VERSION = "fsrs-4.5"
FSRS_FACTOR: float = 19.0 / 81.0
FSRS_DECAY: float = -0.5
FSRS_DESIRED_RETENTION: float = 0.90
FSRS_W8: float = 1.54
FSRS_W9: float = 0.14
FSRS_W10: float = 1.01
FSRS_EASY_BONUS: float = 1.3
MAX_FSRS_INTERVAL_DAYS: int = 180


def fsrs_retrievability(elapsed_days: float, stability_days: float) -> float:
    """FSRS-4.5 power-law forgetting curve R(t, S) = (1 + (19/81) * t / S)^(-0.5)."""
    s = max(0.5, float(stability_days))
    t = max(0.0, float(elapsed_days))
    return max(0.01, min(1.0, (1.0 + FSRS_FACTOR * t / s) ** FSRS_DECAY))


def fsrs_difficulty(*, lapses: int, streak: int) -> float:
    """Estimate card difficulty D in [1.0, 10.0] from lapse & recall streak history."""
    raw = 5.0 + 1.15 * max(0, int(lapses or 0)) - 0.35 * max(0, int(streak or 0))
    return round(max(1.0, min(10.0, raw)), 2)


def fsrs_next_interval_days(stability_days: float, desired_retention: float = FSRS_DESIRED_RETENTION) -> int:
    """Exact inverse of FSRS forgetting curve for target retention R_target."""
    r_target = max(0.70, min(0.97, float(desired_retention)))
    raw = (max(0.5, float(stability_days)) / FSRS_FACTOR) * (r_target ** (1.0 / FSRS_DECAY) - 1.0)
    return max(1, min(MAX_FSRS_INTERVAL_DAYS, int(round(raw))))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class SrsTransition:
    stage: int
    interval_days: int
    streak: int
    lapses: int
    next_review_at: datetime
    delay_minutes: int


def compute_next_srs_state(
    *,
    stage: int,
    interval_days: int,
    streak: int,
    lapses: int,
    rating: ReviewRating,
    now: datetime | None = None,
    last_reviewed_at: datetime | None = None,
    desired_retention: float = FSRS_DESIRED_RETENTION,
) -> SrsTransition:
    """Compute the next FSRS-4.5 dynamic spaced-repetition state for a review rating."""
    ts = _as_aware_utc(now) or utcnow()
    prev_ts = _as_aware_utc(last_reviewed_at)
    cur_stage = max(0, min(MAX_SRS_STAGE, int(stage or 0)))
    cur_interval = max(0, int(interval_days or 0))
    cur_streak = max(0, int(streak or 0))
    cur_lapses = max(0, int(lapses or 0))
    difficulty = fsrs_difficulty(lapses=cur_lapses, streak=cur_streak)

    if rating in ("good", "easy"):
        nxt_stage = min(MAX_SRS_STAGE, cur_stage + 1)
        if cur_stage == 0 or cur_interval <= 0:
            days = 4 if rating == "easy" else 1
        else:
            stability = float(cur_interval)
            elapsed_days = (
                max(0.0, (ts - prev_ts).total_seconds() / 86400.0)
                if prev_ts is not None
                else stability
            )
            # Clamp extreme early-review R to 0.965 so back-to-back reviews advance modestly
            # while still giving substantially less stability gain than on-time or overdue recall.
            eff_r = min(fsrs_retrievability(elapsed_days, stability), 0.965)
            gain = (
                math.exp(FSRS_W8)
                * (11.0 - difficulty)
                * (stability ** (-FSRS_W9))
                * (math.exp(FSRS_W10 * (1.0 - eff_r)) - 1.0)
            )
            new_stability = stability * (1.0 + max(0.05, gain))
            raw_days = fsrs_next_interval_days(new_stability, desired_retention=desired_retention)
            good_days = max(cur_interval + 1, raw_days) if cur_interval < MAX_FSRS_INTERVAL_DAYS else MAX_FSRS_INTERVAL_DAYS
            if rating == "easy":
                easy_raw_days = fsrs_next_interval_days(
                    new_stability * FSRS_EASY_BONUS,
                    desired_retention=desired_retention,
                )
                days = min(MAX_FSRS_INTERVAL_DAYS, max(good_days + 1, easy_raw_days)) if good_days < MAX_FSRS_INTERVAL_DAYS else MAX_FSRS_INTERVAL_DAYS
            else:
                days = good_days
        return SrsTransition(
            stage=nxt_stage,
            interval_days=days,
            streak=cur_streak + 1,
            lapses=cur_lapses,
            next_review_at=ts + timedelta(days=days),
            delay_minutes=days * 1440,
        )

    if rating == "hard":
        if cur_interval <= 1:
            days = 1
        else:
            compress = max(0.45, 0.72 - 0.03 * max(0.0, difficulty - 5.0))
            days = max(1, min(MAX_FSRS_INTERVAL_DAYS, cur_interval - 1, int(round(cur_interval * compress))))
        return SrsTransition(
            stage=cur_stage,
            interval_days=days,
            streak=0,
            lapses=cur_lapses,
            next_review_at=ts + timedelta(days=days),
            delay_minutes=days * 1440,
        )

    # rating == "again"
    return SrsTransition(
        stage=0,
        interval_days=0,
        streak=0,
        lapses=cur_lapses + 1,
        next_review_at=ts + AGAIN_REVIEW_DELAY,
        delay_minutes=int(AGAIN_REVIEW_DELAY.total_seconds() // 60),
    )


def preview_rating_intervals(
    card: StudyCard,
    *,
    now: datetime | None = None,
    include_easy: bool = False,
) -> dict[str, dict[str, int]]:
    """Return exact next-stage and delay preview for rating buttons."""
    ts = _as_aware_utc(now) or utcnow()
    ratings: tuple[ReviewRating, ...] = ("again", "hard", "good", "easy") if include_easy else ("again", "hard", "good")
    out: dict[str, dict[str, int]] = {}
    for rating in ratings:
        tr = compute_next_srs_state(
            stage=int(card.stage or 0),
            interval_days=int(card.interval_days or 0),
            streak=int(card.streak or 0),
            lapses=int(card.lapses or 0),
            rating=rating,
            now=ts,
            last_reviewed_at=card.last_reviewed_at,
        )
        out[rating] = {
            "next_stage": tr.stage,
            "interval_days": tr.interval_days,
            "delay_minutes": tr.delay_minutes,
        }
    return out


def apply_srs_review(
    card: StudyCard,
    rating: ReviewRating,
    *,
    now: datetime | None = None,
    add_weak_tags: list[str] | tuple[str, ...] = (),
    clear_weak_tags: bool = False,
) -> SrsTransition:
    """Apply an FSRS-4.5 transition in-place on a StudyCard row."""
    ts = _as_aware_utc(now) or utcnow()
    tr = compute_next_srs_state(
        stage=int(card.stage or 0),
        interval_days=int(card.interval_days or 0),
        streak=int(card.streak or 0),
        lapses=int(card.lapses or 0),
        rating=rating,
        now=ts,
        last_reviewed_at=card.last_reviewed_at,
    )
    card.stage = tr.stage
    card.interval_days = tr.interval_days
    card.streak = tr.streak
    card.lapses = tr.lapses
    card.last_reviewed_at = ts
    card.next_review_at = tr.next_review_at

    existing_tags = [str(t).strip() for t in (card.weak_tags or []) if str(t).strip()]
    if clear_weak_tags:
        existing_tags = []
    for tag in add_weak_tags:
        clean = str(tag).strip()[:64]
        if clean and clean not in existing_tags:
            existing_tags.append(clean)
    card.weak_tags = existing_tags[:12]
    return tr


def is_card_due(card: StudyCard, *, now: datetime | None = None) -> bool:
    if card.status != "ACTIVE" or card.next_review_at is None:
        return False
    ts = _as_aware_utc(now) or utcnow()
    due_at = _as_aware_utc(card.next_review_at)
    return due_at is not None and due_at <= ts


def serialize_study_card(card: StudyCard, *, now: datetime | None = None) -> dict[str, Any]:
    """Serialize StudyCard while remaining 100% backwards-compatible with legacy callers."""
    ts = _as_aware_utc(now) or utcnow()
    stage = max(0, min(MAX_SRS_STAGE, int(card.stage or 0)))
    cur_interval = max(0, int(card.interval_days or 0))
    prev_ts = _as_aware_utc(card.last_reviewed_at)
    cur_retrievability = (
        round(fsrs_retrievability((ts - prev_ts).total_seconds() / 86400.0, float(cur_interval)), 4)
        if prev_ts is not None and cur_interval > 0
        else None
    )
    return {
        "id": card.id,
        "note_id": card.note_id,
        "version_id": card.version_id,
        "external_card_key": card.external_card_key,
        "topic_id": card.topic_id,
        "card_kind": card.card_kind or "concept",
        "question": card.question,
        "knowledge_point": card.knowledge_point,
        "status": card.status,
        "stage": stage,
        "interval_days": cur_interval,
        "lapses": int(card.lapses or 0),
        "streak": int(card.streak or 0),
        "requires_dimensions": list(card.requires_dimensions or []),
        "weak_tags": list(card.weak_tags or []),
        "last_reviewed_at": card.last_reviewed_at,
        "next_review_at": card.next_review_at,
        "is_due": is_card_due(card, now=ts),
        "is_mastered": stage >= MAX_SRS_STAGE,
        "retrievability": cur_retrievability,
        "fsrs_difficulty": fsrs_difficulty(lapses=int(card.lapses or 0), streak=int(card.streak or 0)),
        "scheduler_version": FSRS_SCHEDULER_VERSION,
        "next_intervals": preview_rating_intervals(card, now=ts),
    }


async def recompute_note_mastery_status(
    db: AsyncSession,
    workspace_id: int,
    note_id: int,
) -> str | None:
    """Recalculate curriculum StudyNote.mastery_status from its active cards.

    Rule:
    - If a curriculum note has >=1 active cards and ALL active cards have
      `stage >= 1`, `streak >= 1`, and zero unresolved `weak_tags` -> `MASTERED`.
    - If any card has been reviewed or lapsed (`stage == 0` / `weak_tags`) or
      a study session was linked -> `IN_PROGRESS`.
    - Otherwise keep `UNSTARTED`.
    """
    # Flush pending in-session StudyCard mutations (SessionLocal uses autoflush=False)
    # BEFORE reloading cards with populate_existing=True so dirty edits are not clobbered.
    await db.flush()
    note = await db.scalar(
        select(StudyNote)
        .where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if note is None or note.kind != "curriculum":
        return note.mastery_status if note is not None else None

    active_cards = (
        await db.scalars(
            select(StudyCard)
            .where(
                StudyCard.workspace_id == workspace_id,
                StudyCard.note_id == note_id,
                StudyCard.status == "ACTIVE",
            )
            .order_by(StudyCard.id.asc())
            .execution_options(populate_existing=True)
        )
    ).all()

    if not active_cards:
        return note.mastery_status

    all_passed = all(
        int(c.stage or 0) >= 1
        and int(c.streak or 0) >= 1
        and not [t for t in (c.weak_tags or []) if str(t).strip()]
        for c in active_cards
    )
    any_touched = any(
        c.last_reviewed_at is not None or int(c.stage or 0) > 0 or int(c.lapses or 0) > 0
        for c in active_cards
    )

    if all_passed:
        note.mastery_status = "MASTERED"
    elif any_touched or note.last_study_session_id is not None or note.mastery_status == "MASTERED":
        note.mastery_status = "IN_PROGRESS"
    return note.mastery_status


async def build_curriculum_progress(db: AsyncSession, workspace_id: int) -> dict[str, Any]:
    """Build global curriculum mastery & weak-tag progress report for `/study/curriculum/progress`."""
    now = utcnow()
    notes = (
        await db.execute(
            select(
                StudyNote.id,
                StudyNote.external_key,
                StudyNote.title,
                StudyNote.domain_id,
                StudyNote.topic_id,
                StudyNote.order_no,
                StudyNote.mastery_status,
                StudyNote.last_study_session_id,
            )
            .where(
                StudyNote.workspace_id == workspace_id,
                StudyNote.kind == "curriculum",
                StudyNote.current_version_id.is_not(None),
            )
            .order_by(StudyNote.order_no.asc().nulls_last(), StudyNote.id.asc())
            .limit(500)
        )
    ).all()

    note_ids = [note.id for note in notes]
    note_title_map = {note.id: note.title for note in notes}

    # Single ACTIVE StudyCard scan (deferring large answer blobs) for both lesson and global SRS stats.
    all_active_cards = list(
        (
            await db.scalars(
                select(StudyCard)
                .options(defer(StudyCard.answer))
                .where(StudyCard.workspace_id == workspace_id, StudyCard.status == "ACTIVE")
                .order_by(StudyCard.next_review_at.asc().nulls_first(), StudyCard.id.asc())
                .limit(2000)
            )
        ).all()
    )

    cards_by_note: dict[int, list[StudyCard]] = {nid: [] for nid in note_ids}
    for card in all_active_cards:
        if card.note_id in cards_by_note:
            cards_by_note[card.note_id].append(card)

    lesson_items: list[dict[str, Any]] = []
    mastered_lessons = 0
    in_progress_lessons = 0
    unstarted_lessons = 0

    for note in notes:
        active_ncards = cards_by_note.get(note.id, [])
        due_cnt = sum(1 for c in active_ncards if is_card_due(c, now=now))
        mastered_cnt = sum(1 for c in active_ncards if int(c.stage or 0) >= MAX_SRS_STAGE)
        last_rev_candidates = [c.last_reviewed_at for c in active_ncards if c.last_reviewed_at is not None]
        last_reviewed_at = max(last_rev_candidates) if last_rev_candidates else None
        note_weak_tags: list[str] = []
        for c in active_ncards:
            for t in (c.weak_tags or []):
                clean = str(t).strip()
                if clean and clean not in note_weak_tags:
                    note_weak_tags.append(clean)

        if note.mastery_status == "MASTERED":
            mastered_lessons += 1
        elif note.mastery_status == "IN_PROGRESS":
            in_progress_lessons += 1
        else:
            unstarted_lessons += 1

        lesson_items.append(
            {
                "note_id": note.id,
                "external_key": note.external_key,
                "title": note.title,
                "domain_id": note.domain_id,
                "topic_id": note.topic_id,
                "order_no": note.order_no,
                "mastery_status": note.mastery_status,
                "last_study_session_id": note.last_study_session_id,
                "total_cards_count": len(active_ncards),
                "due_cards_count": due_cnt,
                "mastered_cards_count": mastered_cnt,
                "last_reviewed_at": last_reviewed_at.isoformat() if last_reviewed_at else None,
                "weak_tags": note_weak_tags,
            }
        )

    tag_counter: Counter[str] = Counter()
    tag_card_ids: dict[str, list[int]] = {}
    tag_note_ids: dict[str, list[int]] = {}
    weak_cards_raw: list[StudyCard] = []

    for card in all_active_cards:
        ctags = [str(t).strip() for t in (card.weak_tags or []) if str(t).strip()]
        for tag in ctags:
            tag_counter[tag] += 1
            tag_card_ids.setdefault(tag, []).append(card.id)
            if card.note_id not in tag_note_ids.setdefault(tag, []):
                tag_note_ids[tag].append(card.note_id)
        if ctags or int(card.lapses or 0) > 0:
            weak_cards_raw.append(card)

    weak_cards_raw.sort(
        key=lambda c: (
            -int(c.lapses or 0),
            -len(c.weak_tags or []),
            0 if is_card_due(c, now=now) else 1,
            c.id,
        )
    )

    weak_tags_ranked = [
        {
            "tag": tag,
            "count": count,
            "card_ids": tag_card_ids.get(tag, []),
            "note_ids": tag_note_ids.get(tag, []),
        }
        for tag, count in tag_counter.most_common(30)
    ]

    weak_cards_out = [
        {
            **serialize_study_card(c, now=now),
            "note_title": note_title_map.get(c.note_id),
        }
        for c in weak_cards_raw[:30]
    ]

    total_lessons = len(notes)
    total_active_cards = len(all_active_cards)
    due_cards = sum(1 for c in all_active_cards if is_card_due(c, now=now))
    mastered_cards = sum(1 for c in all_active_cards if int(c.stage or 0) >= MAX_SRS_STAGE)

    return {
        "summary": {
            "total_lessons": total_lessons,
            "mastered_lessons": mastered_lessons,
            "in_progress_lessons": in_progress_lessons,
            "unstarted_lessons": unstarted_lessons,
            "completion_rate": round(mastered_lessons / total_lessons, 4) if total_lessons else 0.0,
            "total_cards": total_active_cards,
            "active_cards": total_active_cards,
            "due_cards": due_cards,
            "mastered_cards": mastered_cards,
            "weak_cards_count": len(weak_cards_raw),
        },
        "lessons": lesson_items,
        "weak_tags": weak_tags_ranked,
        "weak_cards": weak_cards_out,
    }
