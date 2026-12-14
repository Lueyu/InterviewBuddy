"""Digital Twin (/api/v1/twin/*) API endpoints with PolicyEngine, ConfigAuditLog, and ASSISTED isolation."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy.engine import PolicyEngine, PolicyTarget
from app.ai.llm.workspace_resolver import resolve_workspace_llm_adapter
from app.ai.telemetry.tracing import emit_event
from app.api.deps import get_session, get_workspace, get_workspace_principal
from app.domains.config_control.audit import record_config_audit, undo_config_audit
from app.domains.learning.agent_md_sections import (
    parse_agent_md_sections,
    update_agent_md_dual_track,
)
from app.domains.learning.delivery_habits import dismiss_habit_observation, list_delivery_habits
from app.domains.learning.plugin_helpers import invalidate_memory_dependents
from app.domains.learning.profile_card import build_profile_card
from app.domains.learning.twin_dashboard import (
    build_competency_domains_and_pack_meta,
    build_due_retests,
    build_sprint_timeline,
)
from app.domains.project.intake_workflow import IntakeAnswerItem, run_cold_start_flow
from app.domains.project.narratives import generate_followup_bank_30, generate_project_narratives
from app.domains.study.coach_contract import build_jd_battleground_card, validate_coach_retake_card
from app.models import AppSetting, Event, Exam, JdSource, MemoryItem, StudyMessage, StudySession, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.workspace.authored_store import (
    AuthoredSecretRejectedError,
    ensure_no_authored_secrets,
    get_authored_store,
)

router = APIRouter(prefix="/twin", tags=["twin"])


def _to_policy_principal(ws: Workspace, auth: AuthenticatedPrincipal | None) -> PolicyPrincipal:
    """Convert request `AuthenticatedPrincipal | None` + `Workspace` into `PolicyPrincipal`."""
    raw_tier = str(getattr(auth, "account_tier", "standard") or "standard")
    tier: Literal["standard", "developer"] = "developer" if raw_tier == "developer" else "standard"
    return PolicyPrincipal(
        is_owner=bool(getattr(auth, "is_owner", False)),
        is_demo=bool(ws.is_demo or ws.slug == "demo"),
        channel="web",
        account_id=getattr(auth, "account_id", None),
        workspace_id=ws.id,
        auth_method=str(getattr(auth, "auth_method", "pat") or "pat"),
        account_tier=tier,
    )


class CorrectFactBody(BaseModel):
    memory_id: int
    corrected_content: str = Field(..., min_length=1, max_length=2000)


class UpdateAgentMdBody(BaseModel):
    explain_items: list[str] | None = None
    exam_items: list[str] | None = None
    mode: Literal["merge", "replace"] = "merge"
    summary: str = Field(default="通过分身设置页更新 agent.md", max_length=160)


class UndoAuditBody(BaseModel):
    audit_id: int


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


async def _upsert_workspace_twin_cache(session: AsyncSession, key: str, payload: dict[str, Any]) -> None:
    row = await session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=payload))
    else:
        row.value = payload
    await session.flush()


@router.get("/profile")
async def get_twin_profile(
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    card = await build_profile_card(session, ws.id)
    facts_rows = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == ws.id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.slot_key.is_distinct_from("twin:friction_signals"),
                or_(MemoryItem.slot_key.is_(None), ~MemoryItem.slot_key.like("delivery_habit:%")),
            )
            .order_by(MemoryItem.updated_at.desc(), MemoryItem.id.desc())
            .limit(40)
        )
    ).all()
    habits = await list_delivery_habits(session, ws.id)
    doc = await get_authored_store(session).get(ws.id, "agent.md")
    md_text = doc.content if doc is not None else ""
    parsed_md = parse_agent_md_sections(md_text)

    resolved_llm = await resolve_workspace_llm_adapter(session, ws.id)
    narr_row = await session.get(AppSetting, f"ws:{ws.id}:twin_latest_narratives")
    cached_narr = narr_row.value if narr_row is not None and isinstance(narr_row.value, dict) else None
    bg_row = await session.get(AppSetting, f"ws:{ws.id}:twin_latest_battleground")
    cached_bg = bg_row.value if bg_row is not None and isinstance(bg_row.value, dict) else None

    narratives_view: dict[str, Any] | None = None
    followup_gate: dict[str, Any] | None = None
    extra_provenance: dict[str, Any] = {}

    if cached_narr is not None:
        one_m = cached_narr.get("one_min") if isinstance(cached_narr.get("one_min"), dict) else {}
        three_m = cached_narr.get("three_min") if isinstance(cached_narr.get("three_min"), dict) else {}
        ten_m = cached_narr.get("ten_min") if isinstance(cached_narr.get("ten_min"), dict) else {}
        refs = list(
            dict.fromkeys(
                [
                    *(cached_narr.get("evidence_refs") or []),
                    *(one_m.get("evidence_refs") or []),
                    *(three_m.get("evidence_refs") or []),
                    *(ten_m.get("evidence_refs") or []),
                ]
            )
        )
        narr_mode = cached_narr.get("generation_mode") if resolved_llm.active else "degraded_no_llm"
        narr_deg = bool(cached_narr.get("degraded")) if resolved_llm.active else True
        narr_reason = cached_narr.get("degraded_reason") if resolved_llm.active else (resolved_llm.degraded_reason or "NO_ACTIVE_LLM_CREDENTIALS")
        narratives_view = {
            "project_id": cached_narr.get("project_id"),
            "project_name": cached_narr.get("project_name"),
            "pitch_1m": cached_narr.get("pitch_1m") or one_m.get("script") or "",
            "narrative_3m": cached_narr.get("narrative_3m") or three_m.get("script") or "",
            "deep_dive_10m": cached_narr.get("deep_dive_10m") or ten_m.get("script") or "",
            "one_min": one_m,
            "three_min": three_m,
            "ten_min": ten_m,
            "evidence_refs": refs,
            "generation_mode": narr_mode,
            "degraded": narr_deg,
            "degraded_reason": narr_reason,
            "model_id": cached_narr.get("model_id") if resolved_llm.active else None,
            "tokens_used": cached_narr.get("tokens_used") if resolved_llm.active else 0,
        }
        bank = cached_narr.get("followup_bank_30") if isinstance(cached_narr.get("followup_bank_30"), dict) else None
        if bank is not None:
            rate = bank.get("answerability_rate")
            followup_gate = {
                "total_questions": bank.get("question_count", 30),
                "answerable_count": bank.get("answerable_count", 0),
                "answerability_rate": rate,
                "gate_passed": bool(bank.get("passed")),
                "generation_mode": bank.get("generation_mode") if resolved_llm.active else "degraded_no_llm",
                "degraded": bool(bank.get("degraded")) if resolved_llm.active else True,
                "degraded_reason": bank.get("degraded_reason") if resolved_llm.active else narr_reason,
            }
            if isinstance(rate, (int, float)):
                extra_provenance["answerability_rate"] = float(rate)
        extra_provenance.update(
            {
                "generation_mode": narr_mode,
                "degraded": narr_deg,
                "degraded_reason": narr_reason,
                "model_id": narratives_view["model_id"],
                "tokens_used": narratives_view["tokens_used"],
            }
        )
    elif not (ws.is_demo or ws.slug == "demo"):
        if resolved_llm.active:
            extra_provenance.update(
                {
                    "generation_mode": "llm",
                    "degraded": False,
                    "degraded_reason": None,
                    "model_id": resolved_llm.model_id,
                }
            )
        else:
            extra_provenance.update(
                {
                    "generation_mode": "degraded_no_llm",
                    "degraded": True,
                    "degraded_reason": resolved_llm.degraded_reason or "NO_ACTIVE_LLM_CREDENTIALS",
                    "model_id": None,
                    "tokens_used": 0,
                }
            )

    latest_voice_exam = await session.scalar(
        select(Exam)
        .where(
            Exam.workspace_id == ws.id,
            Exam.kind == Exam.KIND_VOICE_MOCK,
            Exam.status == Exam.STATUS_COMPLETED,
        )
        .order_by(Exam.completed_at.desc(), Exam.id.desc())
        .limit(1)
    )
    latest_voice_report: dict[str, Any] | None = None
    if latest_voice_exam is not None and isinstance(latest_voice_exam.summary, dict):
        vbr = latest_voice_exam.summary.get("voice_battle_report")
        if isinstance(vbr, dict):
            latest_voice_report = {
                "exam_id": latest_voice_exam.id,
                "session_id": vbr.get("session_id"),
                "title": latest_voice_exam.title,
                "generation_mode": vbr.get("generation_mode"),
                "overall_score": vbr.get("overall_score"),
                "readiness_level": vbr.get("readiness_level"),
                "executive_summary": vbr.get("executive_summary"),
                "skill_assessments": list(vbr.get("skill_assessments") or [])[:6],
                "agent_sync": vbr.get("agent_sync"),
                "completed_at": latest_voice_exam.completed_at.isoformat() if latest_voice_exam.completed_at else None,
            }

    pack_meta, competency_domains = await build_competency_domains_and_pack_meta(session, ws)
    due_retests = await build_due_retests(session, ws.id)
    sprint_timeline = build_sprint_timeline(ws, due_retests=due_retests)

    return {
        **card.to_dict(),
        **extra_provenance,
        "pack_meta": pack_meta,
        "competency_domains": competency_domains,
        "due_retests": due_retests,
        "sprint_timeline": sprint_timeline,
        "narratives": narratives_view,
        "followup_gate": followup_gate,
        "jd_battleground": cached_bg,
        "latest_voice_report": latest_voice_report,
        "facts": [
            {
                "id": m.id,
                "mtype": m.mtype,
                "content": m.content,
                "source": m.source,
                "provenance": (m.meta or {}).get("provenance") or m.source,
                "updated_at": m.updated_at.isoformat() if m.updated_at else None,
            }
            for m in facts_rows
        ],
        "habits": habits,
        "agent_md": {
            "content": md_text,
            "version": doc.version if doc is not None else 0,
            **parsed_md,
        },
    }


@router.post("/facts/correct")
async def correct_twin_fact(
    body: CorrectFactBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    auth_principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    try:
        ensure_no_authored_secrets(body.corrected_content)
    except (AuthoredSecretRejectedError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    principal = _to_policy_principal(ws, auth_principal)
    decision = PolicyEngine().decide(
        principal,
        RuntimeCapabilities(),
        None,
        PolicyTarget(name="twin.facts.correct", risk="T1", undo_supported=True, target_kind="resource_op"),
    )
    if decision.kind != "allow":
        raise HTTPException(status_code=403, detail=decision.message)

    old_mem = await session.scalar(
        select(MemoryItem).where(MemoryItem.id == body.memory_id, MemoryItem.workspace_id == ws.id)
    )
    if old_mem is None:
        raise HTTPException(status_code=404, detail="Memory fact not found")

    now = datetime.now(timezone.utc)
    clean_content = body.corrected_content.strip()
    new_mem = MemoryItem(
        workspace_id=ws.id,
        mtype=old_mem.mtype,
        content=clean_content,
        tier=old_mem.tier,
        slot_key=None,
        source="user_statement",
        source_ref=f"correction:{old_mem.id}",
        status=MemoryItem.STATUS_ACTIVE,
        supersedes_id=old_mem.id,
        meta={**(old_mem.meta or {}), "provenance": "user_statement", "corrected": True},
        confirmed_at=now,
        freshness="CURRENT",
    )
    session.add(new_mem)
    await session.flush()

    prev_status = old_mem.status
    old_mem.status = MemoryItem.STATUS_SUPERSEDED
    old_mem.superseded_by = new_mem.id
    old_mem.updated_at = now
    await invalidate_memory_dependents(session, ws.id, old_mem.id, reason="user_fact_correction")

    audit = await record_config_audit(
        session,
        workspace_id=ws.id,
        domain="twin",
        action="twin.facts.correct",
        summary=f"纠正分身记忆 #{old_mem.id}",
        risk_tier="T1",
        target_ref=f"memory:{old_mem.id}",
        before={"memory_id": old_mem.id, "status": prev_status, "content": old_mem.content},
        after={"memory_id": new_mem.id, "status": new_mem.status, "content": new_mem.content},
        undo_supported=True,
        actor_account_id=principal.account_id,
    )
    await session.commit()
    return {
        "old_memory_id": old_mem.id,
        "new_memory_id": new_mem.id,
        "content": new_mem.content,
        "provenance": "user_statement",
        "audit_id": audit.id,
    }


@router.post("/habits/{memory_id}/dismiss")
async def dismiss_twin_habit(
    memory_id: int,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    auth_principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    try:
        out = await dismiss_habit_observation(
            session,
            ws.id,
            memory_id,
            principal=_to_policy_principal(ws, auth_principal),
            runtime=RuntimeCapabilities(),
            pack_id=str(getattr(ws, "pack_id", "") or "ai-engineering"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    await session.commit()
    return out


@router.put("/agent-md")
async def put_twin_agent_md(
    body: UpdateAgentMdBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    auth_principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    try:
        res = await update_agent_md_dual_track(
            session,
            ws.id,
            explain_items=body.explain_items,
            exam_items=body.exam_items,
            mode=body.mode,
            principal=_to_policy_principal(ws, auth_principal),
            runtime=RuntimeCapabilities(),
            summary=body.summary,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    await session.commit()
    return res


@router.post("/agent-md/undo")
async def undo_twin_agent_md(
    body: UndoAuditBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    res = await undo_config_audit(session, ws, body.audit_id)
    await session.commit()
    return res


@router.post("/cold-start")
async def post_twin_cold_start(
    body: ColdStartBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    try:
        res = await run_cold_start_flow(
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
    target_jd_id = body.jd_id
    raw_jd = (body.jd_text or "").strip()
    if raw_jd:
        if ws.is_demo or ws.slug == "demo":
            raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览。")
        try:
            ensure_no_authored_secrets(raw_jd)
        except (AuthoredSecretRejectedError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        first_line = next((ln.strip("- *•#\t ") for ln in raw_jd.splitlines() if ln.strip()), "")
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
        card = await build_jd_battleground_card(
            session,
            ws.id,
            jd_id=target_jd_id,
            duration_minutes=body.duration_minutes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not (ws.is_demo or ws.slug == "demo"):
        await _upsert_workspace_twin_cache(session, f"ws:{ws.id}:twin_latest_battleground", card)
        await session.commit()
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

    # IB-05: Coach retake submissions are ALWAYS assisted; covered_mode is purely a presentation preference.
    assistance = "ASSISTED"
    pack_id = resolve_pack_id_for_workspace(ws)
    submission_key = (body.client_submission_key or "").strip() or None
    request_id = _retake_request_id(submission_key)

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

    card, err = validate_coach_retake_card(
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

    ev = await emit_event(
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
    try:
        narratives = await generate_project_narratives(session, ws.id, project_id)
        bank = await generate_followup_bank_30(session, ws.id, project_id)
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
        await _upsert_workspace_twin_cache(session, f"ws:{ws.id}:twin_latest_narratives", payload)
        await session.commit()
    return payload


__all__ = ["router"]
