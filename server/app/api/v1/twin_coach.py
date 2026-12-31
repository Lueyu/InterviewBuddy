"""Digital Twin coaching, cold-start, JD battleground, retake, and project narratives routes."""
from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.tracing import emit_event
from app.api.deps import get_session, get_workspace
from app.domains.project.intake_workflow import IntakeAnswerItem, run_cold_start_flow
from app.domains.project.narratives import generate_followup_bank_30, generate_project_narratives
from app.domains.study.coach_contract import build_jd_battleground_card, validate_coach_retake_card
from app.models import Event, JdSource, StudyMessage, StudySession, Workspace
from app.platform.workspace.authored_store import AuthoredSecretRejectedError, ensure_no_authored_secrets

router = APIRouter()


def _parent_attr(name: str, default: Any) -> Any:
    """Resolve an attribute on ``app.api.v1.twin`` at call time so monkeypatches propagate."""
    mod = sys.modules.get("app.api.v1.twin")
    return getattr(mod, name, default) if mod is not None else default


async def _upsert_cache(session: AsyncSession, key: str, payload: dict[str, Any]) -> None:
    fn = _parent_attr("_upsert_workspace_twin_cache", None)
    if fn is None:
        from app.api.v1.twin import _upsert_workspace_twin_cache as fn
    await fn(session, key, payload)


class ColdStartBody(BaseModel):
    project_id: int | None = None
    answers: list[IntakeAnswerItem] = Field(default_factory=list, max_length=12)
    explain_style_preference: str | None = Field(default=None, max_length=240)


class JdBattlegroundBody(BaseModel):
    jd_id: int | None = None
    jd_text: str | None = Field(default=None, max_length=12000)
    title: str | None = Field(default=None, max_length=200)
    company: str | None = Field(default=None, max_length=160)
    duration_minutes: Literal[15, 30, 45] = 30


class RetakeBody(BaseModel):
    session_id: int | None = None
    question: str = Field(default="", max_length=600)
    user_answer: str = Field(..., min_length=1, max_length=4000)
    covered_mode: bool = False
    force_retake: bool = True
    evidence_anchors: list[str] = Field(default_factory=list, max_length=8)
    content_points: list[str] = Field(default_factory=list, max_length=6)
    habit_id: str | None = Field(default=None, max_length=64)
    user_quote: str | None = Field(default=None, max_length=240)
    client_submission_key: str | None = Field(default=None, max_length=128)


@router.post("/cold-start")
async def post_twin_cold_start(
    body: ColdStartBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    run_flow = _parent_attr("run_cold_start_flow", run_cold_start_flow)
    try:
        res = await run_flow(
            session,
            ws.id,
            project_id=body.project_id,
            intake_answers=[a.model_dump() for a in body.answers],
            explain_style_preference=body.explain_style_preference,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()
    return res


@router.post("/jd-battleground")
async def post_jd_battleground(
    body: JdBattlegroundBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    check_secrets = _parent_attr("ensure_no_authored_secrets", ensure_no_authored_secrets)
    build_card = _parent_attr("build_jd_battleground_card", build_jd_battleground_card)
    target_jd_id = body.jd_id
    raw_jd = (body.jd_text or "").strip()
    if raw_jd:
        if ws.is_demo or ws.slug == "demo":
            raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览。")
        try:
            check_secrets(raw_jd)
        except (AuthoredSecretRejectedError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        first_line = next((ln.strip("-*•#\t ") for ln in raw_jd.splitlines() if ln.strip()), "")
        derived_title = (body.title or first_line or "目标岗位 JD").strip()[:200]
        jd_row = JdSource(
            workspace_id=ws.id,
            title=derived_title,
            company=(body.company or "").strip()[:160],
            status="active",
            raw_text=raw_jd,
            parsed={},
        )
        session.add(jd_row)
        await session.flush()
        target_jd_id = jd_row.id

    try:
        card = await build_card(
            session,
            ws.id,
            jd_id=target_jd_id,
            duration_minutes=body.duration_minutes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not (ws.is_demo or ws.slug == "demo"):
        await _upsert_cache(session, f"ws:{ws.id}:twin_latest_battleground", card)
        await session.commit()
        if raw_jd:
            from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync

            schedule_workspace_asset_sync(ws.id)
    return card


def _retake_request_id(submission_key: str | None) -> str:
    if not submission_key:
        return f"retake-{uuid4().hex[:12]}"
    candidate = f"retake:{submission_key}"
    if len(candidate) <= 120:
        return candidate
    return f"retake:{hashlib.sha256(submission_key.encode('utf-8')).hexdigest()[:32]}"


@router.post("/retake")
async def post_coach_retake(
    body: RetakeBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    """Handle coach retake practice ('遮住重说' / '改口重练'); ALWAYS ASSISTED, idempotent, zero SkillState mutation."""
    from app.ai.packs import resolve_pack_id_for_workspace

    retake_req_id = _parent_attr("_retake_request_id", _retake_request_id)
    validate_card = _parent_attr("validate_coach_retake_card", validate_coach_retake_card)
    emit_ev = _parent_attr("emit_event", emit_event)

    # IB-05: Coach retake submissions are ALWAYS assisted; covered_mode is purely a presentation preference.
    assistance = "ASSISTED"
    pack_id = resolve_pack_id_for_workspace(ws)
    submission_key = (body.client_submission_key or "").strip() or None
    request_id = retake_req_id(submission_key)

    # Lock workspace first to serialize atomic deduplication checks before any write/event.
    await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())

    # IB-05: Validate explicit session_id BEFORE persisting any event or message.
    sess: StudySession | None = None
    session_sources: list[dict[str, Any]] = []
    if body.session_id is not None:
        sess = await session.scalar(
            select(StudySession)
            .where(StudySession.id == body.session_id, StudySession.workspace_id == ws.id)
            .with_for_update()
        )
        if sess is None:
            raise HTTPException(
                status_code=404,
                detail=f"学习会话 {body.session_id} 不存在或不属于当前工作区。",
            )
        recent_msgs = (
            await session.scalars(
                select(StudyMessage)
                .where(StudyMessage.session_id == sess.id)
                .order_by(StudyMessage.id.desc())
                .limit(6)
            )
        ).all()
        for msg in recent_msgs:
            if isinstance(msg.sources, list):
                session_sources.extend(s for s in msg.sources if isinstance(s, dict))

    # IB-07: Atomic idempotency replay via client_submission_key.
    if submission_key:
        existing_event = await session.scalar(
            select(Event)
            .where(
                Event.workspace_id == ws.id,
                Event.kind == "twin.retake_submitted",
                Event.payload["client_submission_key"].astext == submission_key,
            )
            .order_by(Event.id.asc())
            .limit(1)
        )
        if existing_event is not None:
            ev_payload = existing_event.payload if isinstance(existing_event.payload, dict) else {}
            return {
                "assistance": "ASSISTED",
                "independent": False,
                "covered_mode": bool(ev_payload.get("covered_mode", body.covered_mode)),
                "skill_state_mutated": False,
                "deduplicated": True,
                "client_submission_key": submission_key,
                "message_id": ev_payload.get("message_id"),
                "event_id": existing_event.id,
                "card": ev_payload.get("card"),
            }
        if sess is not None:
            existing_msg = await session.scalar(
                select(StudyMessage).where(
                    StudyMessage.session_id == sess.id,
                    StudyMessage.request_id == request_id,
                    StudyMessage.role == "user",
                )
            )
            if existing_msg is not None:
                return {
                    "assistance": "ASSISTED",
                    "independent": False,
                    "covered_mode": body.covered_mode,
                    "skill_state_mutated": False,
                    "deduplicated": True,
                    "client_submission_key": submission_key,
                    "message_id": existing_msg.id,
                    "event_id": None,
                    "card": None,
                }

    points = body.content_points or ["先给出核心结论与量化依据，再展开关键取舍与边界条件"]
    delivery_issue = None
    if body.habit_id and body.user_quote:
        delivery_issue = {
            "habit_id": body.habit_id,
            "user_quote": body.user_quote,
            "coach_tip": "请对照上文提示直接复述优化后的结构化表达。",
        }

    from app.domains.authoring.plugin import _hydrate_workspace_overlays
    await _hydrate_workspace_overlays(session, ws.id)
    card, err = validate_card(
        {
            "content_points": points,
            "script_90s": body.user_answer if body.evidence_anchors else None,
            "evidence_anchors": body.evidence_anchors,
            "delivery_issue": delivery_issue,
            "force_retake": body.force_retake,
        },
        user_answer=body.user_answer,
        pack_id=pack_id,
        coach_feedback="on",
        auto_retake_count=0,
        force_retake=True,
        sources=session_sources,
        workspace_id=ws.id,
    )
    if err:
        raise HTTPException(status_code=400, detail=err)

    created_message_id: int | None = None
    if sess is not None:
        ctx = dict(sess.context or {})
        entries = list(ctx.get("retake_attempts") or [])
        entries.append(
            {
                "question": body.question[:200],
                "user_answer": body.user_answer[:600],
                "assistance": assistance,
                "independent": False,
                "covered_mode": body.covered_mode,
                "client_submission_key": submission_key,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )
        ctx["retake_attempts"] = entries[-20:]
        sess.context = ctx
        retake_msg = StudyMessage(
            session_id=sess.id,
            request_id=request_id,
            role="user",
            content=body.user_answer,
            status="completed",
            action="retake",
            sources=[
                {
                    "kind": "retake_practice",
                    "assistance": assistance,
                    "independent": False,
                    "covered_mode": body.covered_mode,
                }
            ],
        )
        session.add(retake_msg)
        await session.flush()
        created_message_id = retake_msg.id

    ev = await emit_ev(
        session,
        ws.id,
        "twin.retake_submitted",
        {
            "session_id": body.session_id,
            "message_id": created_message_id,
            "assistance": assistance,
            "independent": False,
            "covered_mode": body.covered_mode,
            "skill_state_mutated": False,
            "client_submission_key": submission_key,
            "card": card,
        },
        "study_session",
        body.session_id,
    )
    await session.commit()
    return {
        "assistance": assistance,
        "independent": False,
        "covered_mode": body.covered_mode,
        "skill_state_mutated": False,
        "deduplicated": False,
        "client_submission_key": submission_key,
        "message_id": created_message_id,
        "event_id": ev.id,
        "card": card,
    }


@router.get("/projects/{project_id}/narratives")
async def get_project_twin_narratives(
    project_id: int,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    gen_narratives = _parent_attr("generate_project_narratives", generate_project_narratives)
    gen_bank = _parent_attr("generate_followup_bank_30", generate_followup_bank_30)
    try:
        narratives = await gen_narratives(session, ws.id, project_id)
        bank = await gen_bank(session, ws.id, project_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    one_m = narratives.get("one_min") if isinstance(narratives.get("one_min"), dict) else {}
    three_m = narratives.get("three_min") if isinstance(narratives.get("three_min"), dict) else {}
    ten_m = narratives.get("ten_min") if isinstance(narratives.get("ten_min"), dict) else {}
    combined_refs = list(
        dict.fromkeys(
            [
                *(one_m.get("evidence_refs") or []),
                *(three_m.get("evidence_refs") or []),
                *(ten_m.get("evidence_refs") or []),
            ]
        )
    )
    payload = {
        **narratives,
        "pitch_1m": one_m.get("script") or "",
        "narrative_3m": three_m.get("script") or "",
        "deep_dive_10m": ten_m.get("script") or "",
        "evidence_refs": combined_refs,
        "followup_bank_30": bank,
    }
    if not (ws.is_demo or ws.slug == "demo"):
        await _upsert_cache(session, f"ws:{ws.id}:twin_latest_narratives", payload)
        await session.commit()
    return payload
