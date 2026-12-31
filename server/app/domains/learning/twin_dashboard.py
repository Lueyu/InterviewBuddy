"""Dynamic pack-driven competency domains, due retests, and sprint timeline builders for /twin & /daily-plan."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.registry import get_harness_registry
from app.ai.packs import LoadedPack, load_pack_dir, resolve_pack_id_for_workspace, resolve_packs_root
from app.domains.assessment.competency import (
    MIN_INDEPENDENT_OBSERVATIONS,
    assessed_observations,
    has_assistance_conflict,
    is_skill_estimate_calibrated,
)
from app.domains.bank.taxonomy import target_level_float
from app.domains.learning.daily_plan import DEFAULT_CAPACITY, PREFERENCE_KEY
from app.domains.learning.personal_daily_plan import DEFAULT_DEADLINE
from app.domains.learning.profile_card import is_independent_question_miss
from app.models import (
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    LearningSubmission,
    LearningTask,
    Question,
    Skill,
    Workspace,
)

LOCAL_TZ = timezone(timedelta(hours=8))

# Legacy seed Skill keys map cleanly to ai-engineering pack domains ONLY when those pack keys are active.
_LEGACY_SEED_SKILL_TO_PACK_DOMAIN: dict[str, str] = {
    "rag": "rag_retrieval",
    "agent": "agent_orchestration",
    "tools": "agent_orchestration",
    "memory": "memory_long_context",
    "eval": "eval_observability",
    "deploy": "eval_observability",
    "backend": "system_architecture",
    "code_implementation": "system_architecture",
    "reliability": "reliability_troubleshooting",
}


def _resolve_active_loaded_pack(ws: Workspace) -> LoadedPack | None:
    """Resolve the workspace's active LoadedPack (Official Base + Workspace Sparse Overlay)."""
    from app.ai.packs.overlay import resolve_effective_loaded_pack

    pack_id = resolve_pack_id_for_workspace(ws)
    packs_reg = get_harness_registry().packs
    if not packs_reg.all():
        try:
            packs_reg.load_default_packs()
        except Exception:
            pass
    loaded = resolve_effective_loaded_pack(pack_id, workspace_id=getattr(ws, "id", None), registry=packs_reg) or packs_reg.get_loaded(pack_id)
    if loaded is not None:
        return loaded
    pack_dir = resolve_packs_root() / pack_id
    if pack_dir.is_dir():
        try:
            return load_pack_dir(pack_dir)
        except Exception:
            pass
    return packs_reg.find_by_industry(getattr(ws, "industry_key", None)) or packs_reg.get_default()


async def build_due_retests(
    session: AsyncSession,
    workspace_id: int,
    *,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Return structured open RETEST learning tasks ordered by due_date."""
    ref_today = today or datetime.now(LOCAL_TZ).date()
    rows = (
        await session.scalars(
            select(LearningTask)
            .where(
                LearningTask.workspace_id == workspace_id,
                LearningTask.kind == LearningTask.KIND_RETEST,
                LearningTask.status != LearningTask.STATUS_DONE,
            )
            .order_by(LearningTask.due_date.asc().nullslast(), LearningTask.id.asc())
        )
    ).all()
    items: list[dict[str, Any]] = []
    for task in rows:
        content = task.content if isinstance(task.content, dict) else {}
        obs = content.get("observation") if isinstance(content.get("observation"), dict) else {}
        domain_key = (task.skill.key if task.skill else None) or content.get("domain_key")
        due_iso = task.due_date.isoformat() if task.due_date else None
        is_due = bool(task.due_date is None or task.due_date <= ref_today)
        items.append(
            {
                "task_id": task.id,
                "title": task.title,
                "due_at": due_iso,
                "is_due": is_due,
                "skill_id": task.skill_id,
                "domain_key": domain_key,
                "source_exam_id": task.source_exam_id,
                "source_question_id": obs.get("question_id"),
                "status": task.status,
            }
        )
    return items


def build_sprint_timeline(
    ws: Workspace,
    *,
    today: date | None = None,
    plan: dict[str, Any] | None = None,
    due_retests: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build structured sprint timeline / target date / cadence / milestone summary."""
    ref_today = today or datetime.now(LOCAL_TZ).date()
    prefs = ws.preferences if isinstance(ws.preferences, dict) else {}
    saved = prefs.get(PREFERENCE_KEY) if isinstance(prefs.get(PREFERENCE_KEY), dict) else {}
    start_iso = str((plan or {}).get("start_date") or saved.get("start_date") or ref_today.isoformat())
    target_iso = str(
        (plan or {}).get("deadline")
        or saved.get("deadline")
        or max(ref_today, DEFAULT_DEADLINE).isoformat()
    )
    try:
        days_remaining = max(0, (date.fromisoformat(target_iso) - ref_today).days)
    except ValueError:
        days_remaining = 0
    daily_minutes = int((plan or {}).get("daily_minutes") or saved.get("daily_minutes") or DEFAULT_CAPACITY)
    schedule_profile = (plan or {}).get("schedule_profile") or saved.get("schedule_profile")
    sprint_start_date = (plan or {}).get("sprint_start_date") or saved.get("sprint_start_date")

    progress = (plan or {}).get("progress") if isinstance((plan or {}).get("progress"), dict) else {}
    pace_status = str(progress.get("status") or "unavailable")
    completed_count = int(progress.get("completed") if progress.get("completed") is not None else (plan or {}).get("completed_count", 0))
    total_count = int(progress.get("total") or 0)
    overdue_count = int((plan or {}).get("overdue_count") or 0)
    retests = list(due_retests or [])

    milestones: list[dict[str, Any]] = []
    if plan and isinstance(plan.get("days"), list):
        today_iso = ref_today.isoformat()
        seen_stages: set[str] = set()
        for day in plan["days"]:
            d_iso = str(day.get("date") or "")
            if d_iso < today_iso:
                continue
            for item in day.get("items") or []:
                if item.get("status") == "completed":
                    continue
                stage = str(item.get("stage") or item.get("source") or "学习任务")
                if stage in seen_stages and len(milestones) >= 4:
                    continue
                seen_stages.add(stage)
                milestones.append(
                    {
                        "date": d_iso,
                        "stage": stage,
                        "title": str(item.get("title") or "")[:120],
                        "kind": str(item.get("source") or "task"),
                        "status": str(item.get("status") or "scheduled"),
                    }
                )
                if len(milestones) >= 6:
                    break
            if len(milestones) >= 6:
                break
    elif retests:
        for item in retests[:6]:
            milestones.append(
                {
                    "date": item.get("due_at"),
                    "stage": "延迟复测",
                    "title": item["title"],
                    "kind": "retest",
                    "status": "due" if item["is_due"] else "scheduled",
                }
            )

    return {
        "start_date": start_iso,
        "target_date": target_iso,
        "days_remaining": days_remaining,
        "daily_minutes": daily_minutes,
        "schedule_profile": schedule_profile,
        "sprint_start_date": sprint_start_date,
        "pace_status": pace_status,
        "completed_count": completed_count,
        "total_count": total_count,
        "overdue_count": overdue_count,
        "due_retest_count": sum(1 for r in retests if r["is_due"]),
        "upcoming_retest_count": sum(1 for r in retests if not r["is_due"]),
        "milestones": milestones,
    }


async def build_competency_domains_and_pack_meta(
    session: AsyncSession,
    ws: Workspace,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Load pack_meta & competency_domains dynamically from the workspace's active pack and real independent evidence."""
    from app.domains.authoring.plugin import _hydrate_workspace_overlays

    await _hydrate_workspace_overlays(session, ws.id)
    loaded = _resolve_active_loaded_pack(ws)
    if loaded is None:
        return {
            "pack_id": resolve_pack_id_for_workspace(ws),
            "name_zh": "",
            "name_en": "",
            "domain_count": 0,
            "custom_relaxed_rubric": False,
        }, []

    pack_domains = [d for d in loaded.competencies.domains if not bool(getattr(d, "archived", False))] or list(loaded.competencies.domains)
    pack_meta = {
        "pack_id": loaded.manifest.id,
        "name_zh": loaded.manifest.name_zh,
        "name_en": loaded.manifest.name_en,
        "domain_count": len(pack_domains),
        "overlay_version": int(getattr(loaded, "overlay_version", 0) or 0),
        "overlay_summary": list(getattr(loaded, "overlay_summary", ())),
        "custom_relaxed_rubric": bool(getattr(loaded, "custom_relaxed_rubric", False)),
        "relaxed_rubric_reasons": list(getattr(loaded, "relaxed_rubric_reasons", ())),
    }

    domain_keys_lower: dict[str, str] = {}
    domain_names_lower: dict[str, str] = {}
    for dom in pack_domains:
        key = str(dom.key or dom.id or "").strip()
        domain_keys_lower[key.lower()] = key
        for nm in (dom.name_zh, dom.name_en, dom.name):
            clean_nm = str(nm or "").strip().lower()
            if clean_nm:
                domain_names_lower[clean_nm] = key

    all_skills = (await session.scalars(select(Skill))).all()
    skill_id_to_domain: dict[int, str] = {}
    for sk in all_skills:
        sk_key_low = str(sk.key or "").strip().lower()
        sk_name_low = str(sk.name or "").strip().lower()
        if sk_key_low in domain_keys_lower:
            skill_id_to_domain[sk.id] = domain_keys_lower[sk_key_low]
        elif sk_name_low in domain_names_lower:
            skill_id_to_domain[sk.id] = domain_names_lower[sk_name_low]
        else:
            legacy_target = _LEGACY_SEED_SKILL_TO_PACK_DOMAIN.get(sk_key_low)
            if legacy_target and legacy_target.lower() in domain_keys_lower:
                skill_id_to_domain[sk.id] = domain_keys_lower[legacy_target.lower()]

    ev_rows = (
        await session.scalars(
            select(Evidence).where(
                Evidence.workspace_id == ws.id,
                Evidence.skill_id.is_not(None),
                Evidence.kind == "EXAM_ANSWER",
            )
        )
    ).all()
    evs_by_domain: dict[str, list[Evidence]] = {}
    ev_by_eq: dict[int, dict[str, Any]] = {}
    for ev in ev_rows:
        dom_key = skill_id_to_domain.get(ev.skill_id) if ev.skill_id is not None else None
        if dom_key:
            evs_by_domain.setdefault(dom_key, []).append(ev)
        if isinstance(ev.meta, dict) and isinstance(ev.meta.get("exam_question_id"), int):
            ev_by_eq.setdefault(int(ev.meta["exam_question_id"]), ev.meta)

    sub_rows = (
        await session.execute(
            select(LearningSubmission.exam_id, LearningSubmission.assistance).where(
                LearningSubmission.workspace_id == ws.id,
                LearningSubmission.exam_id.is_not(None),
            )
        )
    ).all()
    assisted_exam_ids: set[int] = set()
    for eid, assoc in sub_rows:
        if eid is None:
            continue
        if isinstance(assoc, str) and assoc.upper() == "ASSISTED":
            assisted_exam_ids.add(eid)
        elif isinstance(assoc, dict) and has_assistance_conflict({"assistance": assoc}):
            assisted_exam_ids.add(eid)

    miss_rows = (
        await session.execute(
            select(
                Exam.id,
                Exam.kind,
                Exam.interview_config,
                ExamQuestion.id,
                ExamQuestion.frozen_snapshot,
                ExamQuestion.creation_snapshot,
                Question.skill_id,
                Question.title,
                ExamAnswer.verdict,
            )
            .join(ExamQuestion, ExamQuestion.exam_id == Exam.id)
            .join(ExamAnswer, ExamAnswer.exam_question_id == ExamQuestion.id)
            .join(Question, Question.id == ExamQuestion.question_id)
            .where(
                Exam.workspace_id == ws.id,
                ExamAnswer.verdict.in_(("WRONG", "PARTIAL")),
            )
            .order_by(desc(ExamAnswer.updated_at), desc(ExamAnswer.id))
            .limit(60)
        )
    ).all()
    misses_by_domain: dict[str, list[str]] = {}
    for exam_id, exam_kind, cfg, eq_id, frozen_snap, created_snap, q_skill_id, q_title, verdict in miss_rows:
        dom_key = skill_id_to_domain.get(q_skill_id) if q_skill_id is not None else None
        if not dom_key:
            continue
        if not is_independent_question_miss(
            exam_kind=exam_kind,
            exam_config=cfg,
            exam_id=exam_id,
            assisted_exam_ids=assisted_exam_ids,
            frozen_snapshot=frozen_snap,
            creation_snapshot=created_snap,
            evidence_meta=ev_by_eq.get(eq_id),
        ):
            continue
        bucket = misses_by_domain.setdefault(dom_key, [])
        if len(bucket) < 3:
            bucket.append(f"{str(q_title or '')[:60]}({verdict})")

    fallback_target = target_level_float(getattr(ws, "target_level", None))
    default_weight = round(100 / max(1, len(pack_domains)))
    domains_out: list[dict[str, Any]] = []
    for dom in pack_domains:
        key = str(dom.key or dom.id or "").strip()
        matched_evs = evs_by_domain.get(key, [])
        indep_evs = assessed_observations(matched_evs, include_assisted=False)
        independent_count = len(indep_evs)
        calibrated = is_skill_estimate_calibrated(matched_evs)
        target_lvl = round(float(dom.target_level if dom.target_level is not None else fallback_target), 2)
        if independent_count >= MIN_INDEPENDENT_OBSERVATIONS:
            score_est: float | None = round(
                5.0 * sum(float(e.meta["score"]) / float(e.meta["max_points"]) for e in indep_evs) / len(indep_evs),
                2,
            )
        else:
            score_est = None

        if score_est is None or independent_count < MIN_INDEPENDENT_OBSERVATIONS:
            status = "unknown"
        elif score_est + 0.25 <= target_lvl:
            status = "weak"
        elif calibrated:
            status = "verified"
        else:
            status = "estimated"

        weight_val = (
            dom.weight_pct
            if dom.weight_pct is not None
            else (dom.default_weight_pct if dom.default_weight_pct is not None else default_weight)
        )
        domains_out.append(
            {
                "key": key,
                "name_zh": dom.name_zh or dom.name or key,
                "name_en": dom.name_en or dom.name or key,
                "weight_pct": int(weight_val),
                "target_level": target_lvl,
                "status": status,
                "independent_count": independent_count,
                "score_estimate": score_est,
                "calibrated": calibrated,
                "recent_misses": misses_by_domain.get(key, []),
                "dimensions": list(dom.dimensions),
            }
        )
    return pack_meta, domains_out


__all__ = [
    "build_competency_domains_and_pack_meta",
    "build_due_retests",
    "build_sprint_timeline",
]
