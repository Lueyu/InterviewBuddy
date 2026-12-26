"""能力画像 API。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace
from app.db import get_session
from app.models import Evidence, Workspace
from app.domains.assessment.competency import compute_skill_retrievability, recompute_skill_states
from app.domains.bank.taxonomy import ensure_workspace_skills

router = APIRouter()


@router.get("/profile")
async def profile(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    ws_skills = [] if not isinstance(session, AsyncSession) else await ensure_workspace_skills(session, ws)
    ws_name_by_sk = {r.skill_id: (r.key, r.name) for r in ws_skills}
    states = await recompute_skill_states(session, ws.id)
    if ws_skills:
        order_idx = {r.skill_id: idx for idx, r in enumerate(ws_skills)}
        states = [s for s in states if s.skill_id in order_idx]
        states.sort(key=lambda s: order_idx.get(s.skill_id, 999))
    evidence = (
        await session.execute(
            select(Evidence).where(Evidence.workspace_id == ws.id).order_by(Evidence.id.desc()).limit(30)
        )
    ).scalars().all()
    voice_by_skill: dict[int, dict] = {}
    for ev in evidence:
        ev_sid = getattr(ev, "skill_id", None)
        if getattr(ev, "kind", None) == "VOICE_MOCK_ASSESSMENT" and ev_sid and ev_sid not in voice_by_skill:
            m = ev.meta if isinstance(ev.meta, dict) else {}
            voice_by_skill[ev_sid] = {
                "observed_level": m.get("observed_level"),
                "verdict": m.get("verdict"),
                "gaps": list(m.get("gaps") or [])[:3],
                "exam_id": m.get("exam_id"),
                "session_id": m.get("session_id"),
                "assessed_at": (ev.occurred_at or ev.created_at).isoformat(),
            }

    # 整体估计: 证据加权平均(展示用), 找证据最多的域做焦点
    focus = max(states, key=lambda s: s.evidence_coverage, default=None)
    total_ev = sum(s.evidence_coverage for s in states)
    estimated = [s for s in states if s.estimated_level is not None]
    estimated_coverage = sum(s.evidence_coverage for s in estimated)
    overall = (round(sum(s.estimated_level * s.evidence_coverage for s in estimated) / estimated_coverage, 1)
               if estimated_coverage else None)
    overall_conf = round(sum(s.confidence for s in states) / max(1, len(states)), 2)

    focus_key, focus_name = (
        ws_name_by_sk.get(getattr(focus, "skill_id", None), (focus.skill.key, focus.skill.name))
        if focus
        else (None, None)
    )
    return {
        "overall": {"level": overall, "confidence": overall_conf, "evidence_total": total_ev},
        "focus": {"key": focus_key, "name": focus_name, "level": focus.estimated_level} if focus else None,
        "domains": [
            {
                "key": ws_name_by_sk.get(getattr(s, "skill_id", None), (s.skill.key, s.skill.name))[0],
                "name": ws_name_by_sk.get(getattr(s, "skill_id", None), (s.skill.key, s.skill.name))[1],
                "level": s.estimated_level,
                "status": s.status,
                "confidence": s.confidence,
                "evidence": s.evidence_coverage,
                "dimension_scores": s.dimension_scores,
                "voice_signal": voice_by_skill.get(getattr(s, "skill_id", None)),
                "last_assessed_at": s.last_assessed_at.isoformat() if s.last_assessed_at else None,
                **compute_skill_retrievability(
                    s.last_assessed_at,
                    estimated_level=s.estimated_level,
                    evidence_coverage=s.evidence_coverage,
                ),
            }
            for s in states
        ],
        "evidence": [
            {
                "short_code": e.short_code,
                "title": e.title,
                "kind": e.kind,
                "grade": e.grade,
                "detail": e.detail,
                "source_ref": e.source_ref,
                "observation": e.meta if isinstance(e.meta, dict) else None,
                "skill": ws_name_by_sk.get(getattr(e, "skill_id", None), (None, e.skill.name if e.skill else None))[1],
                "created_at": e.created_at.isoformat(),
            }
            for e in evidence
        ],
    }


@router.get("/profile/{skill_key}")
async def skill_detail(
    skill_key: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    states = await recompute_skill_states(session, ws.id)
    state = next((s for s in states if s.skill.key == skill_key), None)
    if state is None:
        raise HTTPException(status_code=404, detail=f"skill '{skill_key}' not found")

    evidence = (
        await session.execute(
            select(Evidence)
            .where(Evidence.workspace_id == ws.id, Evidence.skill_id == state.skill_id)
            .order_by(Evidence.id.desc())
        )
    ).scalars().all()

    return {
        "skill": {"key": state.skill.key, "name": state.skill.name, "description": state.skill.description},
        "state": {
            "level": state.estimated_level,
            "confidence": state.confidence,
            "status": state.status,
            "evidence_coverage": state.evidence_coverage,
            "dimension_scores": state.dimension_scores,
            "model_version": state.model_version,
            "last_assessed_at": state.last_assessed_at.isoformat() if state.last_assessed_at else None,
            **compute_skill_retrievability(
                state.last_assessed_at,
                estimated_level=state.estimated_level,
                evidence_coverage=state.evidence_coverage,
            ),
        },
        "evidence": [
            {
                "short_code": e.short_code,
                "title": e.title,
                "kind": e.kind,
                "grade": e.grade,
                "detail": e.detail,
                "source_ref": e.source_ref,
                "observation": e.meta if isinstance(e.meta, dict) else None,
                "created_at": e.created_at.isoformat(),
            }
            for e in evidence
        ],
    }
