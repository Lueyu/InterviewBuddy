"""Estimate only from independent assessed questions; retain UNKNOWN below three.

Uses difficulty-weighted IRT/Elo ability estimation with relative recency decay
for persisted SkillState estimates, paired with read-time FSRS forgetting decay.
Repeated attempts update latest performance, while claims and materials remain
visible without mastery credit.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import math
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Evidence, JobStandard, JobStandardTarget, Question, Skill, SkillState

COMPETENCY_MODEL_VERSION = "irt-elo-decay-v1"
MIN_INDEPENDENT_OBSERVATIONS = 3
DEFAULT_QUESTION_DIFFICULTY = 3.0
DIFFICULTY_LEVEL_SLOPE = 0.50
DIFFICULTY_WEIGHT_SLOPE = 0.20
RECENCY_HALF_LIFE_DAYS = 45.0
_FSRS_FACTOR = 19.0 / 81.0
_FSRS_DECAY = -0.5
ASSISTANCE_CONFLICT_KEYS: tuple[str, ...] = (
    "hint_used",
    "reference_viewed",
    "reference_disclosed",
    "feedback_seen",
    "ai_declared",
    "prior_attempt",
    "assisted",
)
CALIBRATED_STATUSES: frozenset[str] = frozenset({"CALIBRATED", "HUMAN_CALIBRATED"})


def has_assistance_conflict(meta: Mapping[str, Any] | None) -> bool:
    """Return True when evidence metadata records any assistance, reference exposure, or assisted mode."""
    if not isinstance(meta, Mapping):
        return False
    if meta.get("assisted") is True:
        return True
    assistance = meta.get("assistance")
    if isinstance(assistance, str):
        return assistance.strip().upper() == "ASSISTED"
    if isinstance(assistance, Mapping):
        if str(assistance.get("mode") or "").strip().upper() == "ASSISTED":
            return True
        if assistance.get("independent") is False:
            return True
        if any(bool(assistance.get(k)) for k in ASSISTANCE_CONFLICT_KEYS):
            return True
    return False


def is_independent_evidence(meta: Mapping[str, Any] | None) -> bool:
    """Require explicit truthy independence (`independent is True`) AND zero assistance conflict."""
    if not isinstance(meta, Mapping):
        return False
    if meta.get("independent") is not True:
        return False
    return not has_assistance_conflict(meta)


def is_skill_estimate_calibrated(evidences: list[Evidence]) -> bool:
    """Return True only when >= MIN_INDEPENDENT_OBSERVATIONS independent observations are explicitly calibrated."""
    indep = assessed_observations(evidences, include_assisted=False)
    if len(indep) < MIN_INDEPENDENT_OBSERVATIONS:
        return False
    calibrated = [
        ev
        for ev in indep
        if isinstance(ev.meta, Mapping)
        and ev.meta.get("calibration_status") in CALIBRATED_STATUSES
        and ev.grade != "OBSERVED_UNCALIBRATED"
    ]
    return len(calibrated) >= MIN_INDEPENDENT_OBSERVATIONS


def calibration_label(calibrated: bool, language: str = "zh-CN") -> str:
    """Honest user-facing label separating calibrated verified mastery from uncalibrated estimates."""
    if language == "en":
        return "Verified strengths" if calibrated else "Recent estimate (uncalibrated)"
    return "已验证强项" if calibrated else "近期估计"


def assessed_observations(evidences: list[Evidence], *, include_assisted: bool = False) -> list[Evidence]:
    """Keep the latest assessed attempt per canonical question.

    Old claims/imports/projects remain inspectable evidence, but do not establish
    mastery. The threshold and confidence below are conservative heuristics,
    not a calibrated psychometric model. Learning may inspect valid assisted
    observations with include_assisted=True; competency always uses the default.
    """
    valid: list[Evidence] = []
    parents: dict[int, int] = {}

    def root(question_id: int) -> int:
        parents.setdefault(question_id, question_id)
        while parents[question_id] != question_id:
            parents[question_id] = parents[parents[question_id]]
            question_id = parents[question_id]
        return question_id

    for ev in evidences:
        m = ev.meta if isinstance(ev.meta, dict) else {}
        if ev.kind != "EXAM_ANSWER" or not m.get("assessed"):
            continue
        if m.get('assessment_mode') == 'PRACTICE':
            continue
        if not include_assisted and not is_independent_evidence(m):
            continue
        if not all(m.get(k) for k in ("question_id", "canonical_question_id", "exam_id", "exam_question_id")):
            continue
        if m.get("judge_version") not in ("judge-v1", "rule-v1", "judge-v2", "rule-v2", "rule-semantic-v2"):
            continue
        if m.get("judge_version") in ("judge-v2", "rule-v2", "rule-semantic-v2") and m.get("validation_status") != "VALID":
            continue
        if (
            m.get("judge_version") in ("rule-v1", "rule-v2", "rule-semantic-v2")
            and m.get("qtype") not in ("mcq", "single_choice", "multi_choice", "fill_blank", "spot_bug")
            and not m.get("blank_answer")
        ):
            continue
        try:
            score, maximum = float(m["score"]), float(m["max_points"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(score) or not math.isfinite(maximum) or maximum <= 0 or not 0 <= score <= maximum:
            continue
        valid.append(ev)
        # Canonical IDs can change after bank merges. Historical links are
        # equivalences, so connect both IDs before selecting independent groups.
        parents[root(m["question_id"])] = root(m["canonical_question_id"])

    latest: dict[int, Evidence] = {}
    def rank(e):
        return ((e.occurred_at or e.created_at).timestamp(), e.id or 0)
    for ev in valid:
        key = root(ev.meta["question_id"])
        previous = latest.get(key)
        if previous is None or rank(ev) > rank(previous):
            latest[key] = ev
    return list(latest.values())


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def clamp_question_difficulty(raw: Any) -> float:
    if isinstance(raw, bool) or raw is None:
        return DEFAULT_QUESTION_DIFFICULTY
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_QUESTION_DIFFICULTY
    if not math.isfinite(val):
        return DEFAULT_QUESTION_DIFFICULTY
    return max(1.0, min(5.0, val))


_clamp_difficulty = clamp_question_difficulty


def _valid_int_id(raw: Any) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def estimate_skill_level_irt_elo(
    evs: list[Evidence],
    *,
    difficulty_by_question: Mapping[int, float] | None = None,
) -> float:
    """Difficulty-weighted IRT/Elo ability estimate on [0, 5] with relative recency decay.

    - Item effective level `L_i = clamp(5*y_i + 0.50*(d_i - 3)*y_i, 0, 5)` prevents trivial
      difficulty=1 items from inflating mastery to L5 and credits harder difficulty=4..5 items,
      while preserving exact `5*y_i` identity at standard difficulty=3 and exact `0.0` at y=0.
    - Item information weight `w_diff = 1 + 0.20*(d_i - 3)` weights L5 questions 2.33x above L1.
    - Relative recency weight `w_time = 2^(-delta_days / 45)` decays older observations relative
      to the skill's latest observation timestamp without wall-clock drift.
    """
    if not evs:
        return 0.0
    timestamps = [_as_utc(e.occurred_at or e.created_at) for e in evs]
    valid_ts = [ts for ts in timestamps if ts is not None]
    latest_ts = max(valid_ts) if valid_ts else None

    weighted_sum = 0.0
    total_weight = 0.0
    for ev, ts in zip(evs, timestamps):
        m = ev.meta if isinstance(ev.meta, Mapping) else {}
        ratio = float(m["score"]) / float(m["max_points"])
        raw_diff = m.get("difficulty")
        if raw_diff is None and difficulty_by_question:
            qid = _valid_int_id(m.get("question_id"))
            cqid = _valid_int_id(m.get("canonical_question_id"))
            if qid is not None and qid in difficulty_by_question:
                raw_diff = difficulty_by_question[qid]
            elif cqid is not None and cqid in difficulty_by_question:
                raw_diff = difficulty_by_question[cqid]
        diff = _clamp_difficulty(raw_diff)
        eff_level = max(0.0, min(5.0, 5.0 * ratio + DIFFICULTY_LEVEL_SLOPE * (diff - DEFAULT_QUESTION_DIFFICULTY) * ratio))
        w_diff = 1.0 + DIFFICULTY_WEIGHT_SLOPE * (diff - DEFAULT_QUESTION_DIFFICULTY)
        if latest_ts is not None and ts is not None:
            delta_days = max(0.0, (latest_ts - ts).total_seconds() / 86400.0)
            w_time = 2.0 ** (-delta_days / RECENCY_HALF_LIFE_DAYS)
        else:
            w_time = 1.0
        w = w_diff * w_time
        weighted_sum += w * eff_level
        total_weight += w
    if total_weight <= 0.0:
        return 0.0
    return round(max(0.0, min(5.0, weighted_sum / total_weight)), 2)


def compute_skill_retrievability(
    last_assessed_at: datetime | None,
    *,
    estimated_level: float | None,
    evidence_coverage: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-time FSRS-4.5 forgetting curve projection for a persisted SkillState."""
    if estimated_level is None or last_assessed_at is None:
        return {
            "retrievability": None,
            "effective_level": estimated_level,
            "days_since_assessed": None,
            "stability_days": None,
            "needs_refresh": False,
        }
    ref_now = _as_utc(now) or datetime.now(timezone.utc)
    last_ts = _as_utc(last_assessed_at)
    assert last_ts is not None
    days = max(0.0, (ref_now - last_ts).total_seconds() / 86400.0)
    cov = max(1, min(10, int(evidence_coverage or 1)))
    stability = max(7.0, 10.0 + 4.0 * cov + 3.0 * max(0.0, float(estimated_level) - 2.0))
    retrievability = (1.0 + _FSRS_FACTOR * days / stability) ** _FSRS_DECAY
    r_out = round(max(0.05, min(1.0, retrievability)), 4)
    eff_level = round(max(0.0, min(5.0, float(estimated_level) * r_out)), 2)
    return {
        "retrievability": r_out,
        "effective_level": eff_level,
        "days_since_assessed": round(days, 1),
        "stability_days": round(stability, 1),
        "needs_refresh": r_out < 0.85,
    }


async def recompute_skill_states(session: AsyncSession, workspace_id: int, *, standard: JobStandard | None = None) -> list[SkillState]:
    """重算工作空间全部技能状态; 优先按本空间 `workspace_skills` 对标计算，返回最新状态列表。"""
    from app.models import Workspace
    from app.domains.bank.taxonomy import ensure_workspace_skills

    targets: dict[int, float] = {}
    skills: list[Skill] = []
    if standard is not None:
        skills = list((await session.execute(select(Skill).order_by(Skill.id))).scalars().all())
        rows = (
            await session.execute(select(JobStandardTarget).where(JobStandardTarget.standard_id == standard.id))
        ).scalars().all()
        targets = {t.skill_id: t.target_level for t in rows}
    else:
        ws = await session.get(Workspace, workspace_id) if isinstance(session, AsyncSession) else None
        if ws is not None:
            ws_skills = await ensure_workspace_skills(session, ws)
            if ws_skills:
                skills = [ws_sk.skill for ws_sk in ws_skills if ws_sk.skill is not None]
                targets = {ws_sk.skill_id: ws_sk.target_level for ws_sk in ws_skills}
        if not skills:
            skills = list((await session.execute(select(Skill).order_by(Skill.id))).scalars().all())
            std = (
                await session.execute(
                    select(JobStandard)
                    .where(JobStandard.role == "AI Agent 应用开发工程师", JobStandard.is_seed.is_(True))
                    .order_by(JobStandard.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if std:
                rows = (
                    await session.execute(select(JobStandardTarget).where(JobStandardTarget.standard_id == std.id))
                ).scalars().all()
                targets = {t.skill_id: t.target_level for t in rows}

    evidences = (
        await session.execute(
            select(Evidence).where(Evidence.workspace_id == workspace_id, Evidence.skill_id.is_not(None))
        )
    ).scalars().all()

    by_skill: dict[int, list[Evidence]] = {}
    missing_diff_qids: set[int] = set()
    for ev in evidences:
        by_skill.setdefault(ev.skill_id, []).append(ev)
        if isinstance(ev.meta, Mapping) and ev.meta.get("difficulty") is None:
            for key in ("question_id", "canonical_question_id"):
                qid = _valid_int_id(ev.meta.get(key))
                if qid is not None:
                    missing_diff_qids.add(qid)

    difficulty_by_question: dict[int, float] = {}
    if missing_diff_qids and isinstance(session, AsyncSession):
        q_rows = (
            await session.execute(
                select(Question.id, Question.difficulty).where(
                    Question.id.in_(missing_diff_qids),
                    or_(Question.workspace_id.is_(None), Question.workspace_id == workspace_id),
                )
            )
        ).all()
        difficulty_by_question = {int(qid): _clamp_difficulty(diff) for qid, diff in q_rows}

    states: dict[int, SkillState] = {
        s.skill_id: s
        for s in (
            await session.execute(select(SkillState).where(SkillState.workspace_id == workspace_id))
        ).scalars().all()
    }


    result: list[SkillState] = []
    for skill in skills:
        evs = assessed_observations(by_skill.get(skill.id, []))
        state = states.get(skill.id)
        if state is None:
            # New states have no loaded relationship even though skill_id is set.
            # Retain the already-loaded Skill for async API serialization.
            state = SkillState(workspace_id=workspace_id, skill_id=skill.id, skill=skill)
            session.add(state)

        if len(evs) < MIN_INDEPENDENT_OBSERVATIONS:
            state.estimated_level = None
            state.confidence = round(0.15 * len(evs), 2)
            state.evidence_coverage = len(evs)
            state.status = SkillState.STATUS_UNKNOWN
            state.dimension_scores = None
            state.last_assessed_at = max((e.occurred_at or e.created_at for e in evs), default=None)
        else:
            level = estimate_skill_level_irt_elo(evs, difficulty_by_question=difficulty_by_question)
            conf = min(0.7, 0.15 * len(evs))
            target = targets.get(skill.id, 3.0)
            state.estimated_level = level
            state.confidence = round(conf, 2)
            state.evidence_coverage = len(evs)
            if level + 0.25 <= target:
                state.status = SkillState.STATUS_BELOW_TARGET
            elif level - 0.25 > target:
                state.status = SkillState.STATUS_ABOVE_TARGET
            else:
                state.status = SkillState.STATUS_MEETS_TARGET
            state.dimension_scores = None
            state.last_assessed_at = max(e.occurred_at or e.created_at for e in evs)
        state.model_version = COMPETENCY_MODEL_VERSION
        result.append(state)

    await session.flush()
    return result
