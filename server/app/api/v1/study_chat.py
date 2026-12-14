"""Workspace-owned tutoring sessions. A committed turn survives a lost browser connection."""
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import resolve_pack_id_for_workspace
from app.platform.runtime.product_boundary import require_new_pack
from app.ai.llm.billing import BillingScope
from app.ai.memory.long_term import build_memory_context
from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
from app.api.deps import get_workspace, get_workspace_principal
from app.db import SessionLocal, get_session
from app.domains.learning.exposure import record_reference_exposure
from app.domains.study import mock_interview
from app.domains.study.answer_guides import example_for
from app.domains.study.answer_guides import for_question as teaching_guide_for
from app.domains.study.chat import (
    expire_generations,
    generate_reply,
    interrupt_content,
    lease_deadline,
    message_stream,
    notify_stream,
    teaching_action,
)
from app.domains.study.chat.capacity import admit_generation, generation_event, interrupted_coach
from app.domains.study.context_snapshot import (
    current_skill_sources,
    entry_context,
    excerpt,
    inventory_reply,
    is_library_inventory,
    library_sources,
    project_sources,
    topic_skills,
    visible_question,
)
from app.domains.study.conversation_questions import InterviewQuestionResult, generate_question, saved_result
from app.domains.study.interview_workflow import AgentRole, WorkflowChange, change_workflow, normalize_workflow
from app.models import Exam, Workspace
from app.models.project import Project
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import negotiated_language, request_language

__all__ = ["router", "project_sources", "build_memory_context"]

router = APIRouter(prefix="/study/sessions", tags=["学习聊天"])
Db = Annotated[AsyncSession, Depends(get_session)]
Owner = Annotated[Workspace, Depends(get_workspace)]
PositiveId = Annotated[int, Field(gt=0)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Mode = Literal["auto", "flash", "strong"]


class StartSession(Input):
    project_id: PositiveId | None = None
    mode: Mode = "auto"
    source_type: Literal["free", "task", "question", "exam_question"] = "free"
    source_id: PositiveId | None = None
    topic: str = Field(default="", max_length=8000)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    skill_id: PositiveId | None = None
    active_exam_id: PositiveId | None = None
    active_question_order: PositiveId | None = None
    import_id: PositiveId | None = None


class EditSession(Input):
    project_id: PositiveId | None = None
    mode: Mode | None = None
    active_mode: Literal["free", "interview", "mock", "project", "voice_mock"] | None = None
    coach_feedback: Literal["on", "off"] | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)
    status: Literal["active", "ended"] | None = None
    active_exam_id: PositiveId | None = None
    active_question_order: PositiveId | None = None


class InterviewQuestionRequest(Input):
    pass


ReviewMode = Literal["direct", "socratic", "interviewer"]


class NewMessage(Input):
    purpose: Literal["mock_question", "mock_answer", "mock_report"] | None = None
    workflow_run_id: str | None = Field(default=None, min_length=1, max_length=80)
    workflow_step: int | None = Field(default=None, ge=0)
    workflow_revision: int | None = Field(default=None, ge=0)
    agent_role: AgentRole | None = None
    agent_question_id: PositiveId | None = None
    mode: Mode | None = None
    parent_message_id: PositiveId | None = None
    revision_of: PositiveId | None = None
    request_id: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=8000)
    action: Literal["explain", "simplify", "example", "project", "mechanism", "why", "diagram", "demo", "interview", "critique", "jd", "improve"] = "explain"
    project_id: PositiveId | None = None
    exam_id: PositiveId | None = None
    exam_order_no: PositiveId | None = None
    review_mode: ReviewMode | None = None
    rubric_criterion: str | None = Field(default=None, max_length=200)
    model_id: str | None = Field(default=None, max_length=160)
    active_skill: str | None = Field(default=None, max_length=64)
    active_skills: list[str] | None = None
    skill_params: dict | None = None
    skill_params_map: dict[str, dict] | None = None
    context_attachments: list[dict] | None = None
    authorized_folder: dict | None = None
    disable_nl_project_bind: bool = False


class AuthorizedFolderFileIn(Input):
    path: str = Field(min_length=1, max_length=320)
    content: str = Field(max_length=250000)


class AuthorizedFolderIn(Input):
    folder_name: str = Field(min_length=1, max_length=120)
    files: list[AuthorizedFolderFileIn] = Field(min_length=1, max_length=250)


FeedbackReasonTag = Literal[
    "inaccurate",
    "off_topic",
    "too_slow",
    "bad_format",
    "context_lost",
    "ux_friction",
    "clear_explanation",
    "accurate_review",
    "great_visual",
    "practical_script",
]


class MessageFeedbackInput(Input):
    rating: Literal["up", "down"]
    reason_tag: FeedbackReasonTag | None = None
    note: str | None = Field(default=None, max_length=1000)
    trace_id: str | None = Field(default=None, max_length=128)
    route: str | None = Field(default=None, max_length=255)
    viewport: str | None = Field(default=None, max_length=32)
    context_summary: dict[str, Any] | None = None


def _is_developer_principal(principal: AuthenticatedPrincipal | None, ws: Workspace) -> bool:
    if isinstance(principal, AuthenticatedPrincipal):
        if getattr(ws, "is_demo", False):
            return False
        return bool(principal.can_view_developer_diagnostics(ws.id))
    return not getattr(ws, "is_demo", False)


async def _resolve_mock_signal_llm(ws_id: int, *, is_owner: bool = True) -> tuple[object | None, dict | None]:
    """Fetch fast LLM config for mock semantic signal extraction, returning (None, None) when unconfigured."""
    try:
        from app.ai.llm.adapter import AgentAdapter, get_workspace_llm_config

        cfg = await get_workspace_llm_config(ws_id, is_owner=is_owner)
        if not (isinstance(cfg, dict) and cfg.get("api_key") and cfg.get("base_url") and cfg.get("model")):
            return None, None
        return AgentAdapter(), dict(cfg)
    except Exception:
        return None, None


def session_item(row, *, is_developer: bool = True):
    from app.ai.harness.workflow import sanitize_conditional_state_for_audience

    ctx = dict(row.context or {})
    ctx.pop("voice_mock_checkpoint", None)
    if "voice_mock" in ctx:
        ctx["voice_mock"] = {k: ctx["voice_mock"].get(k) for k in ("status", "version", "duration_minutes")}
    if "interview_workflow" in ctx:
        wf = normalize_workflow(ctx.get("interview_workflow"))
        if wf is None:
            ctx.pop("interview_workflow", None)
        else:
            wf_copy = dict(wf)
            if isinstance(wf_copy.get("conditional_state"), dict):
                wf_copy["conditional_state"] = sanitize_conditional_state_for_audience(
                    wf_copy["conditional_state"],
                    is_developer=is_developer,
                )
            ctx["interview_workflow"] = wf_copy
    if isinstance(ctx.get("project_subagent_state"), dict):
        ctx["project_subagent_state"] = sanitize_conditional_state_for_audience(
            ctx["project_subagent_state"],
            is_developer=is_developer,
        )
    return dict(id=row.id, title=row.title, status=row.status,
                active_mode=getattr(row, "active_mode", None) or "free",
                context=ctx, mode=ctx.get("mode", "auto"),
                project_id=ctx.get("project_id"),
                grill_state=ctx.get("grill_state"),
                created_at=row.created_at, updated_at=row.updated_at)


_INTERNAL_SOURCE_DEBUG_KEYS = frozenset({
    "_debug",
    "relevance_score",
    "ce_prob",
    "ce_score",
    "dense_score",
    "dense_sim",
    "bm25_score",
    "rrf_rank",
})


def _sanitize_sources_for_audience(sources, *, is_developer: bool):
    if is_developer or not isinstance(sources, list):
        return sources
    cleaned = []
    for src in sources:
        if not isinstance(src, dict):
            cleaned.append(src)
            continue
        item = {k: v for k, v in src.items() if k not in _INTERNAL_SOURCE_DEBUG_KEYS and not str(k).startswith("_")}
        raw_text = item.get("text")
        if isinstance(raw_text, str) and raw_text.lstrip().startswith("{"):
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict):
                    sanitized = {
                        k: v
                        for k, v in parsed.items()
                        if k not in _INTERNAL_SOURCE_DEBUG_KEYS and not str(k).startswith("_")
                    }
                    item["text"] = json.dumps(sanitized, ensure_ascii=False)
            except Exception:
                pass
        cleaned.append(item)
    return cleaned


def message_item(
    row,
    live_invocations: dict[int, dict] | None = None,
    feedback_by_msg_id: dict[int, dict] | None = None,
    *,
    is_developer: bool = True,
):
    from app.ai.harness.workflow import sanitize_conditional_state_for_audience

    item = {name: getattr(row, name) for name in (
        "id", "request_id", "role", "content", "status", "action", "sources",
        "created_at", "attempt", "error", "model", "project_id")}
    item["sources"] = _sanitize_sources_for_audience(item.get("sources"), is_developer=is_developer)
    allowed_coach_keys = (
        "blocks", "tool_proposals", "memory_events", "attachments", "revision_of",
        "parent_message_id", "mode", "agent_role", "library_inventory", "workflow",
        "error_detail", "exam_review", "pressure_control", "active_skill", "active_skills",
        "model_id", "context_attachments", "nl_bound_project", "project_import",
        "config_cards", "client_effects", "secret_redacted",
    )
    coach_data = row.coach or {}
    item.update({k: v for k, v in coach_data.items() if k in allowed_coach_keys})
    if row.role == "assistant" and str(row.request_id).startswith("voice:"):
        item["voice_generation"] = (coach_data.get("voice_receipt") or {}).get("generation_mode", "agenda")
    if is_developer:
        if "trace" in coach_data:
            item["trace"] = coach_data["trace"]
    elif getattr(row, "status", None) == "generating":
        raw_trace = coach_data.get("trace")
        if isinstance(raw_trace, dict) and isinstance(raw_trace.get("stage"), str):
            item["trace"] = {"stage": raw_trace["stage"]}
    if isinstance(item.get("workflow"), dict) and isinstance(item["workflow"].get("conditional_state"), dict):
        item["workflow"] = {
            **item["workflow"],
            "conditional_state": sanitize_conditional_state_for_audience(
                item["workflow"]["conditional_state"],
                is_developer=is_developer,
            ),
        }
    if live_invocations is not None and isinstance(item.get("tool_proposals"), list):
        hydrated = []
        for p in item["tool_proposals"]:
            inv_id = p.get("invocation_id") if isinstance(p, dict) else None
            if isinstance(inv_id, int) and inv_id in live_invocations:
                hydrated.append(live_invocations[inv_id])
            elif isinstance(p, dict):
                hydrated.append(p)
        item["tool_proposals"] = hydrated
    if feedback_by_msg_id is not None and row.id in feedback_by_msg_id:
        item["feedback"] = feedback_by_msg_id[row.id]
    return item


async def owned(session, workspace_id, session_id, *, lock=False):
    query = select(StudySession).where(StudySession.id == session_id, StudySession.workspace_id == workspace_id)
    if lock:
        query = query.with_for_update()
    row = await session.scalar(query)
    if row is None or row.hidden_at:
        raise HTTPException(404, localized_message("errors.study_session_not_found"))
    return row


def _guard_voice_session(row: StudySession) -> None:
    if ((row.context or {}).get("voice_mock") or {}).get("status") in ("active", "paused", "finishing", "SUBMITTED"):
        raise HTTPException(409, "请在口述练习里作答或先结束练习。")


async def workspace_lock(session, ws):
    from sqlalchemy import text

    await session.execute(text("SELECT id FROM workspaces WHERE id = :ws_id FOR NO KEY UPDATE"), {"ws_id": ws.id})


async def check_project(session, workspace_id, project_id):
    if project_id is not None and not await session.scalar(select(Project.id).where(
        Project.id == project_id, Project.workspace_id == workspace_id, Project.archived_at.is_(None)
    )):
        raise HTTPException(404, localized_message("errors.project_not_found"))


async def check_exam(session, workspace_id, exam_id):
    if exam_id is not None and not await session.scalar(select(Exam.id).where(
        Exam.id == exam_id, Exam.workspace_id == workspace_id
    )):
        raise HTTPException(404, localized_message("errors.exam_not_found"))


@router.post("", status_code=201)
async def create(body: StartSession, session: Db, ws: Owner):
    require_new_pack(resolve_pack_id_for_workspace(ws))
    if body.source_type != "free" and body.source_id is None:
        raise HTTPException(422, localized_message("errors.select_a_source_for_this_study_session"))
    await workspace_lock(session, ws)
    context = await entry_context(session, ws, body)
    await check_project(session, ws.id, body.project_id)
    if body.active_exam_id is not None:
        await check_exam(session, ws.id, body.active_exam_id)
    context.update(mode=body.mode, project_id=body.project_id)
    if body.active_exam_id is not None:
        context["active_exam_id"] = body.active_exam_id
        context["active_question_order"] = body.active_question_order
    if body.import_id is not None:
        from app.models.question import ImportItem, ImportSession

        imp_row = await session.scalar(
            select(ImportSession).where(ImportSession.id == body.import_id, ImportSession.workspace_id == ws.id)
        )
        if imp_row is not None:
            imp_items = (
                await session.scalars(
                    select(ImportItem)
                    .where(ImportItem.session_id == imp_row.id)
                    .order_by(ImportItem.id.asc())
                )
            ).all()
            if imp_items:
                imp_meta = imp_row.meta if isinstance(imp_row.meta, dict) else {}
                context["interview_import"] = {
                    "import_id": imp_row.id,
                    "short_code": imp_row.short_code,
                    "source_label": imp_row.filename or f"面经 #{imp_row.id}",
                    "parse_mode": str(imp_meta.get("parse_mode") or "text"),
                    "active_index": 0,
                    "show_commit_card": False,
                    "committed_at": None,
                    "interview_notes": list(imp_meta.get("interview_notes") or []),
                    "items": [
                        {
                            "item_id": it.id,
                            "order_no": idx + 1,
                            "title": it.title,
                            "suggested_skill_key": it.suggested_skill_key,
                            "is_duplicate_of": None,
                            "teach_status": "pending",
                            "selected_to_save": True,
                            "db_status": it.status,
                        }
                        for idx, it in enumerate(imp_items)
                    ],
                }
                if not context.get("topic"):
                    context["topic"] = f"面经刷题：{imp_row.filename or imp_row.id}"
    row = StudySession(workspace_id=ws.id, title=body.title or context["topic"][:80] or localized_message("session.new"),
                       context=context)
    session.add(row)
    await session.commit()
    return {**session_item(row), "messages": []}


@router.get("")
async def history(session: Db, ws: Owner, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200), q: str = ""):
    query = select(StudySession).where(StudySession.workspace_id == ws.id, StudySession.hidden_at.is_(None))
    if q.strip():
        query = query.where(StudySession.title.icontains(q.strip()[:160], autoescape=True))
    rows = (await session.scalars(query
            .order_by(StudySession.updated_at.desc(), StudySession.id.desc()).offset(offset).limit(limit))).all()
    return {"items": [{key: value for key, value in session_item(row).items() if key != "context"} for row in rows]}


@router.get("/question/{question_id}")
async def interview_question_topic(question_id: int, session: Db, ws: Owner):
    question = await visible_question(session, ws.id, question_id)
    if question is None:
        raise HTTPException(404, localized_message("errors.question_not_found_362"))
    return {"id": question.id, "title": question.title}


@router.get("/{session_id}")
async def detail(
    session_id: int,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    row = await owned(session, ws.id, session_id, lock=True)
    expired = await expire_generations(session, session_id)
    if expired.rowcount:
        await session.commit()
    messages = (await session.scalars(select(StudyMessage).where(StudyMessage.session_id == row.id)
                            .order_by(StudyMessage.id).execution_options(populate_existing=True))).all()
    run = normalize_workflow(row.context.get("interview_workflow"))
    if run and run["id"] == "mock" and not run.get("run_id"):
        run = mock_interview.initialize(run, messages[-1].id if messages else 0)
        row.context = {**row.context, "interview_workflow": run}
        row.updated_at = datetime.now(timezone.utc)
        await session.commit()
    reports = await session.scalars(
        select(Exam.id)
        .where(
            Exam.workspace_id == ws.id,
            Exam.status == Exam.STATUS_COMPLETED,
            Exam.interview_config["origin_session_id"].as_integer() == row.id,
        )
        .order_by(Exam.id.desc())
        .limit(3)
    )
    from app.ai.harness.tools import serialize_invocation
    from app.models.tool_invocation import ToolInvocation

    inv_rows = (
        await session.scalars(
            select(ToolInvocation)
            .where(ToolInvocation.workspace_id == ws.id, ToolInvocation.session_id == row.id)
            .order_by(ToolInvocation.id.asc())
        )
    ).all()
    live_by_inv_id: dict[int, dict] = {}
    for inv in inv_rows:
        card = serialize_invocation(inv)
        card["type"] = "tool_proposal"
        live_by_inv_id[inv.id] = card
    cond_wf = None
    eff_mode = getattr(row, "active_mode", None) or "free"
    if eff_mode == "mock" and run and run.get("status") == "running":
        cond_wf = mock_interview.live_conditional_state(run, messages)
    elif eff_mode == "project" and (row.context or {}).get("project_subagent_state"):
        cond_wf = row.context.get("project_subagent_state")
    elif run and run.get("status") == "running":
        cond_wf = mock_interview.live_conditional_state(run, messages)
    from app.models.rsi import MessageFeedback

    fb_rows = (
        await session.scalars(
            select(MessageFeedback)
            .where(MessageFeedback.workspace_id == ws.id, MessageFeedback.session_id == row.id)
        )
    ).all()
    feedback_by_msg_id = {
        int(fb.message_id): {
            "rating": fb.rating,
            "reason_tag": fb.reason_tag,
            "note": fb.note,
            "updated_at": fb.updated_at.isoformat() if fb.updated_at else None,
        }
        for fb in fb_rows
    }
    from app.ai.harness.workflow import sanitize_conditional_state_for_audience
    from app.domains.study.import_staging import hydrate_import_staging

    is_dev = _is_developer_principal(principal, ws)
    safe_cond_wf = sanitize_conditional_state_for_audience(cond_wf, is_developer=is_dev)
    hydrated_import = await hydrate_import_staging(session, ws.id, row)
    payload = {
        **session_item(row, is_developer=is_dev),
        "conditional_workflow": safe_cond_wf,
        "messages": [message_item(m, live_by_inv_id, feedback_by_msg_id, is_developer=is_dev) for m in messages],
        "exam_reports": list(reports),
    }
    if hydrated_import is not None:
        payload["context"] = {**(payload.get("context") or {}), "interview_import": hydrated_import}
    return payload


@router.patch("/{session_id}")
async def edit(
    session_id: int,
    body: EditSession,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    row = await owned(session, ws.id, session_id, lock=True)
    if "project_id" in body.model_fields_set:
        await check_project(session, ws.id, body.project_id)
        row.context = {**row.context, "project_id": body.project_id}
    if "active_exam_id" in body.model_fields_set:
        await check_exam(session, ws.id, body.active_exam_id)
        next_ctx = {**row.context, "active_exam_id": body.active_exam_id}
        if body.active_exam_id is None:
            next_ctx["active_question_order"] = None
        row.context = next_ctx
    if "active_question_order" in body.model_fields_set:
        row.context = {**row.context, "active_question_order": body.active_question_order}
    if body.mode:
        row.context = {**row.context, "mode": body.mode}
    if body.active_mode == "voice_mock":
        raise HTTPException(409, "请从口述练习入口开始。")
    if body.active_mode is not None or body.status is not None:
        _guard_voice_session(row)
    if body.active_mode is not None:
        wf = normalize_workflow((row.context or {}).get("interview_workflow"))
        if body.active_mode == "mock" and not (wf and wf.get("status") == "running"):
            raise HTTPException(409, "请先通过模拟面试工作流启动或恢复面试。")
        row.active_mode = body.active_mode
        if body.active_mode == "free":
            if wf and wf.get("status") == "running":
                row.context = {
                    **row.context,
                    "interview_workflow": {
                        **wf,
                        "status": "paused",
                        "revision": int(wf.get("revision", 0)) + 1,
                    },
                }
    if body.title is not None:
        row.title = body.title
    if body.status is not None:
        row.status = body.status
    if body.coach_feedback is not None:
        from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
        from app.ai.harness.policy import PolicyEngine, PolicyTarget
        from app.domains.config_control.audit import record_config_audit

        raw_tier = str(getattr(principal, "account_tier", "standard") or "standard")
        pp = PolicyPrincipal(
            is_owner=bool(getattr(principal, "is_owner", False)),
            is_demo=bool(ws.is_demo or ws.slug == "demo"),
            channel="web",
            account_id=getattr(principal, "account_id", None),
            workspace_id=ws.id,
            auth_method=str(getattr(principal, "auth_method", "pat") or "pat"),
            account_tier="developer" if raw_tier == "developer" else "standard",
        )
        decision = PolicyEngine().decide(
            pp,
            RuntimeCapabilities(),
            None,
            PolicyTarget(name="session.coach_feedback", risk="T1", undo_supported=True, target_kind="setting"),
        )
        if decision.kind != "allow":
            raise HTTPException(status_code=403, detail=decision.message)
        prev_fb = str((row.context or {}).get("coach_feedback") or "on")
        row.context = {**row.context, "coach_feedback": body.coach_feedback}
        await record_config_audit(
            session,
            workspace_id=ws.id,
            session_id=row.id,
            domain="study",
            action="session.coach_feedback",
            summary=f"切换会话实时教练点评开关 ({prev_fb} -> {body.coach_feedback})",
            risk_tier="T1",
            target_ref=f"study_session:{row.id}",
            before={"coach_feedback": prev_fb},
            after={"coach_feedback": body.coach_feedback},
            undo_supported=True,
            actor_account_id=getattr(principal, "account_id", None),
        )
    row.updated_at = datetime.now(timezone.utc)
    await session.commit()
    return session_item(row, is_developer=_is_developer_principal(principal, ws))


@router.patch("/{session_id}/interview-workflow")
async def edit_interview_workflow(
    session_id: int,
    body: WorkflowChange,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    row = await owned(session, ws.id, session_id, lock=True)
    _guard_voice_session(row)
    await expire_generations(session, row.id)
    if row.status != "active":
        raise HTTPException(409, localized_message("errors.resume_the_study_session_before_continuing"))
    try:
        current = normalize_workflow(row.context.get("interview_workflow"))
        messages = (await session.scalars(select(StudyMessage).where(StudyMessage.session_id == row.id)
                    .order_by(StudyMessage.id).execution_options(populate_existing=True))).all()
        is_mock = current and current["id"] == "mock"
        if is_mock:
            current = mock_interview.initialize(current, messages[-1].id if messages else 0)
        if (is_mock or body.workflow == "mock") and body.operation not in ("pause", "resume"):
            if any(m.status == "generating" for m in messages):
                mock_interview.reject("请等待当前回复结束，或先停止生成。", "Wait for the current reply or stop generation first.")
        ready = False
        can_conv = False
        accepted = None
        if is_mock and body.operation in ("advance", "converge"):
            accepted = mock_interview.validate_advance(current, messages)
            ready = True
            can_conv = mock_interview.live_conditional_state(current, messages).get("transition") == "CONVERGE_TO_REPORT"
        run = change_workflow(current, body, answer_ready=ready, can_converge=can_conv)
        if accepted and accepted["answer_message_id"] is not None:
            stage_entries = mock_interview.stage_accepted_pairs(current, messages)
            run["accepted_answers"] = [*current.get("accepted_answers", []), *stage_entries]
        if run["id"] == "mock" and (body.operation in ("start", "skip", "advance", "converge") or
                (body.operation == "change" and (body.step is None or body.step == run["current"]))):
            from app.ai.harness.workflow import default_mock_conditional_state

            run = {
                **run,
                "step_revision": run["revision"],
                "boundary_message_id": messages[-1].id if messages else 0,
            }
            if run["status"] != "completed":
                run["conditional_state"] = default_mock_conditional_state(run)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    row.context = {**row.context, "interview_workflow": run}
    row.active_mode = "mock" if run.get("status") == "running" else "free"
    row.updated_at = datetime.now(timezone.utc)
    await session.commit()
    from app.ai.harness.workflow import sanitize_conditional_state_for_audience

    is_dev = _is_developer_principal(principal, ws)
    if isinstance(run.get("conditional_state"), dict):
        return {
            **run,
            "conditional_state": sanitize_conditional_state_for_audience(
                run["conditional_state"],
                is_developer=is_dev,
            ),
        }
    return run


@router.get("/{session_id}/interview-question")
async def get_interview_question(session_id: int, session: Db, ws: Owner) -> InterviewQuestionResult | None:
    await owned(session, ws.id, session_id)
    return await saved_result(session, ws.id, session_id)


@router.post("/{session_id}/interview-question")
async def create_interview_question(
    session_id: int, session: Db, ws: Owner, body: InterviewQuestionRequest | None = None,
) -> InterviewQuestionResult:
    row = await owned(session, ws.id, session_id)
    return await generate_question(session, ws.id, session_id, session_mode=row.context.get("mode", "auto"))


@router.delete("/{session_id}")
async def archive(session_id: int, session: Db, ws: Owner):
    from app.domains.study.authorized_folder import delete_authorized_folder

    row = await owned(session, ws.id, session_id, lock=True)
    row.hidden_at = datetime.now(timezone.utc)
    row.status = "ended"
    delete_authorized_folder(ws.id, row.id)
    await session.execute(update(StudyMessage).where(StudyMessage.session_id == row.id,
        StudyMessage.status == "generating").values(status="interrupted", expires_at=None, error="会话已移除",
                                                   coach=interrupted_coach("cancelled")))
    await session.commit()
    return {"id": row.id}


@router.post("/{session_id}/authorized-folder")
async def authorize_session_folder(session_id: int, body: AuthorizedFolderIn, session: Db, ws: Owner):
    from app.domains.study.authorized_folder import save_authorized_folder

    row = await owned(session, ws.id, session_id, lock=True)
    try:
        meta = save_authorized_folder(
            ws.id,
            row.id,
            body.folder_name,
            [{"path": f.path, "content": f.content} for f in body.files],
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    row.context = {**(row.context or {}), "authorized_folder": meta}
    await session.commit()
    return {"session_id": row.id, "authorized_folder": meta}


@router.delete("/{session_id}/authorized-folder")
async def revoke_session_folder(session_id: int, session: Db, ws: Owner):
    from app.domains.study.authorized_folder import delete_authorized_folder

    row = await owned(session, ws.id, session_id, lock=True)
    delete_authorized_folder(ws.id, row.id)
    next_ctx = dict(row.context or {})
    next_ctx.pop("authorized_folder", None)
    row.context = next_ctx
    await session.commit()
    return {"session_id": row.id, "revoked": True}


def ticket(user_id, reply):
    return {"user_message_id": user_id, "assistant_message_id": reply.id, "status": reply.status,
            "attempt": reply.attempt}


async def mark_help(session, ws, row, question_text):
    from app.domains.study.practice import mark_chat_help
    await mark_chat_help(session, ws.id, row.id, question_text=question_text)
    if row.context.get("question_id"):
        question = await visible_question(session, ws.id, row.context["question_id"])
        if question:
            await record_reference_exposure(session, ws, question, source="study_chat_explanation")
            guide = teaching_guide_for(question)
            example = example_for(question)
            if guide:
                return excerpt("teaching_guide", question.id, "本题导读与教学示例", {
                    "白话": guide.plain, "流程": guide.flow, "例子": guide.example,
                    "比方": example or guide.analogy,
                    "提议的项目练习": guide.project.model_dump(),
                }, "teaching_material")
            if example:
                return excerpt("teaching_guide", question.id, "本题的入门例子", example, "teaching_material")


def library_retrieval_trace(sources, started_ms, finished_ms):
    fields = {
        "questions": ("library_question", "题库命中"),
        "interview_sets": ("library_interview_set", "面经套题命中"),
        "notes": ("library_note", "学习资料命中"),
    }
    kinds = [source.get("kind") for source in sources]
    summary = {}
    if "library_summary" in kinds:
        try:
            summary = json.loads(sources[kinds.index("library_summary")]["text"])
        except (ValueError, TypeError, KeyError):
            pass
        if not isinstance(summary, dict):
            summary = {}
    hits = {key: summary.get(label) for key, (_, label) in fields.items()}
    returned = {key: kinds.count(kind) for key, (kind, _) in fields.items()}
    state = "searched" if sources else "not_requested"
    questions_shown = summary.get("题库展示")
    if type(questions_shown) is int and questions_shown >= 0:
        state = "question_inventory"
        returned = dict.fromkeys(fields)
        returned["questions"] = questions_shown
    return {
        "state": state,
        "started_ms": started_ms,
        "finished_ms": finished_ms,
        "hits": {key: count if type(count) is int and count >= 0 else None for key, count in hits.items()},
        "returned": returned,
    }


@router.post("/{session_id}/messages", status_code=202)
async def send(session_id: int, body: NewMessage, tasks: BackgroundTasks, session: Db, ws: Owner,
               accept_language: Annotated[str | None, Header()] = None,
               principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal)):
    principal = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    from app.platform.security.chat_secret_guard import scrub_chat_secrets

    scrub_res = scrub_chat_secrets(body.content)
    if scrub_res.redacted:
        body = body.model_copy(update={"content": scrub_res.scrubbed_text})
    submitted_at = time.monotonic()
    await workspace_lock(session, ws)
    row = await owned(session, ws.id, session_id, lock=True)
    _guard_voice_session(row)
    await expire_generations(session, row.id)
    messages = select(StudyMessage).where(StudyMessage.session_id == row.id)
    existing = (await session.scalars(messages.where(StudyMessage.request_id == body.request_id)
                                      .order_by(StudyMessage.id))).all()
    if existing:
        if len(existing) != 2 or body.request_id.startswith("voice:"):
            raise HTTPException(409, "请使用新的消息编号。")
        user, reply = existing
        signature = (user.coach or {}).get("request")
        same = signature == body.model_dump(exclude_none=True) if signature else (
            (user.content, user.action, user.project_id) == (body.content, body.action, body.project_id))
        if not same:
            raise HTTPException(409, localized_message("errors.this_request_id_was_used_for_another_message"))
        await session.commit()
        return ticket(user.id, reply)
    if row.status != "active":
        raise HTTPException(409, localized_message("errors.resume_the_study_session_before_continuing"))
    if await session.scalar(messages.where(StudyMessage.status == "generating").limit(1)):
        raise HTTPException(409, localized_message("errors.a_reply_is_still_being_generated_wait_for_it"))

    try:
        active_wf = normalize_workflow(row.context.get("interview_workflow"))
        all_messages = (
            await session.scalars(messages.order_by(StudyMessage.id).execution_options(populate_existing=True))
        ).all()
        workflow_binding = mock_interview.validate_turn(
            active_wf,
            body,
            all_messages,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    from app.ai.harness.workflow import (
        evaluate_mock_turn_signals,
        extract_mock_semantic_signals,
        resolve_session_mode_on_send,
    )

    inferred_action = teaching_action(body.action, body.content)
    if workflow_binding and body.purpose == "mock_answer" and active_wf:
        prior_cs = mock_interview.live_conditional_state(active_wf, all_messages)
        prior_texts = mock_interview.stage_prior_substantive_answers(active_wf, all_messages)
        step_idx = int(active_wf["current"])
        step_label = active_wf["steps"][step_idx]
        stage_question = next(
            (
                m.content
                for m in reversed(all_messages)
                if m.id > active_wf.get("boundary_message_id", 0)
                and m.role == "assistant"
                and ((m.coach or {}).get("workflow") or {}).get("purpose") == "mock_question"
                and ((m.coach or {}).get("workflow") or {}).get("step") == step_idx
            ),
            "",
        )
        is_owner_caller = principal.is_owner if isinstance(principal, AuthenticatedPrincipal) else True
        sig_adapter, sig_cfg = await _resolve_mock_signal_llm(ws.id, is_owner=is_owner_caller)
        sem_signals, sig_source = await extract_mock_semantic_signals(
            body.content,
            step_index=step_idx,
            step_name=step_label,
            question_context=stage_question,
            prior_stage_answers=prior_texts,
            adapter=sig_adapter,  # type: ignore[arg-type]
            llm_config=sig_cfg,
            billing_scope=BillingScope(ws.id, f"study_chat:{row.id}:mock_signals"),
        )
        ev = evaluate_mock_turn_signals(
            body.content,
            step_index=step_idx,
            step_name=step_label,
            completed_steps_count=len(active_wf.get("completed_steps", [])),
            followup_count=int(prior_cs.get("followup_count", 0)) if prior_cs.get("step") == step_idx else 0,
            hints_given=int(prior_cs.get("hints_given", 0)) if prior_cs.get("step") == step_idx else 0,
            clarify_count=int(prior_cs.get("clarify_count", 0)) if prior_cs.get("step") == step_idx else 0,
            prior_stage_answers=prior_texts,
            semantic_signals=sem_signals,
            signal_source=sig_source,
        )
        next_cs = {
            "mode": "mock_adaptive",
            "step": step_idx,
            "transition": ev.transition,
            "badge_code": ev.badge_code,
            "signal_source": ev.signal_source,
            "title_zh": ev.title_zh,
            "title_en": ev.title_en,
            "reason_zh": ev.reason_zh,
            "reason_en": ev.reason_en,
            "coach_title_zh": ev.coach_title_zh,
            "coach_title_en": ev.coach_title_en,
            "coach_reason_zh": ev.coach_reason_zh,
            "coach_reason_en": ev.coach_reason_en,
            "followup_count": ev.followup_count,
            "hints_given": ev.hints_given,
            "clarify_count": ev.clarify_count,
            "allow_same_stage_reanswer": ev.allow_same_stage_reanswer,
            "can_converge": ev.transition == "CONVERGE_TO_REPORT",
            "signals": ev.signals,
            "prompt_directive": ev.prompt_directive,
        }
        workflow_binding = {**workflow_binding, "conditional_state": next_cs}

    skills = row.context["skill_ids"]
    if not row.context["topic"] and not skills:
        skills = await topic_skills(session, body.content)
    sources = [*row.context["sources"], *await current_skill_sources(session, ws.id, skills)]
    listing = workflow_binding is None and body.agent_role is not None and body.action == "explain" and body.agent_question_id is None
    library_started_ms = round((time.monotonic() - submitted_at) * 1000, 2)
    library = await library_sources(
        session, ws.id, body.content, inventory=listing and is_library_inventory(body.content),
        response_language=negotiated_language(accept_language) if accept_language else None,
    )
    library_finished_ms = round((time.monotonic() - submitted_at) * 1000, 2)
    sources.extend(library["sources"])
    library_trace = library_retrieval_trace(library["sources"], library_started_ms, library_finished_ms)
    inventory = library["inventory"]
    admission = await admit_generation(session, ws.id, is_eval=bool(getattr(ws, "is_eval", False))) if inventory is None else None
    project_id = body.project_id if body.project_id is not None else row.context.get("project_id")
    if not project_id and teaching_action(body.action, body.content) in ("project", "improve"):
        available = (await session.execute(select(Project.id, Project.name).where(
            Project.workspace_id == ws.id, Project.archived_at.is_(None)))).all()
        named = [p.id for p in available if p.name.casefold() in body.content.casefold()]
        project_id = named[0] if len(named) == 1 else available[0].id if len(available) == 1 else None
        if project_id:
            row.context = {**row.context, "project_id": project_id}
    await check_project(session, ws.id, project_id)
    if body.exam_id is not None:
        await check_exam(session, ws.id, body.exam_id)
    bound_exam_id = body.exam_id if body.exam_id is not None else row.context.get("active_exam_id")
    if body.exam_id is not None or body.exam_order_no is not None:
        bound_order_no = body.exam_order_no
        row.context = {
            **row.context,
            "active_exam_id": bound_exam_id,
            "active_question_order": bound_order_no,
        }
    else:
        bound_order_no = row.context.get("active_question_order")
    exam_review_binding = (
        {
            "exam_id": bound_exam_id,
            "order_no": bound_order_no,
            "review_mode": body.review_mode or "direct",
            "rubric_criterion": body.rubric_criterion,
        }
        if bound_exam_id is not None
        else None
    )
    parent = await session.scalar(messages.where(StudyMessage.status == "completed",
        StudyMessage.project_id.is_not_distinct_from(project_id)).order_by(StudyMessage.id.desc()).limit(1))
    for identifier in (body.parent_message_id, body.revision_of):
        if identifier:
            parent = await session.scalar(messages.where(StudyMessage.id == identifier))
            if parent is None or parent.project_id != project_id or parent.status != "completed":
                raise HTTPException(404, localized_message("errors.this_message_does_not_belong_to_the_current_conversation"))
    if body.revision_of:
        original_user = await session.scalar(messages.where(StudyMessage.request_id == parent.request_id,
            StudyMessage.role == "user"))
        if not original_user:
            raise HTTPException(409, localized_message("errors.the_original_question_for_this_version_is_missing"))
        anchor = (original_user.coach or {}).get("parent_message_id")
        if body.parent_message_id and body.parent_message_id not in (anchor, original_user.id):
            raise HTTPException(409, localized_message("errors.the_selected_parent_message_does_not_match_this_revision"))
        if "parent_message_id" not in (original_user.coach or {}):
            anchor = await session.scalar(select(StudyMessage.id).where(StudyMessage.session_id == row.id,
                StudyMessage.id < original_user.id, StudyMessage.project_id.is_not_distinct_from(project_id),
                StudyMessage.status == "completed").order_by(StudyMessage.id.desc()).limit(1))
    else:
        anchor = parent.id if parent else None
    mode = body.mode or row.context.get("mode", "auto")
    guide_source = None if workflow_binding else await mark_help(session, ws, row, body.content)
    if body.agent_question_id is not None:
        question = await visible_question(session, ws.id, body.agent_question_id)
        if question is None:
            raise HTTPException(404, localized_message("errors.question_not_found_362"))
        await record_reference_exposure(session, ws, question, source="study_chat_explanation")
        sources.append(excerpt("question", question.id, "题库原题与评分依据", {
            "题目": question.title, "选项": question.options, "参考答案": question.answer_html,
            "评分标准": question.rubric,
        }, "question_material"))
    if guide_source:
        sources.append(guide_source)
    if not row.context["topic"]:
        row.context = {**row.context, "topic": body.content, "skill_ids": skills}
        if row.title in {localized_message("session.new", "zh-CN"), localized_message("session.new", "en")}:
            row.title = body.content[:80]
    has_running_mock = bool(active_wf and active_wf.get("status") == "running")
    row.active_mode = resolve_session_mode_on_send(
        getattr(row, "active_mode", "free"),
        explicit_action=body.action,
        agent_role=body.agent_role,
        project_id=project_id,
        has_running_mock_workflow=has_running_mock,
        content=body.content,
        inferred_teaching_action=inferred_action,
    )
    row.updated_at = datetime.now(timezone.utc)
    user = StudyMessage(session_id=row.id, role="user", action=body.action, content=body.content,
                        project_id=project_id, request_id=body.request_id, status="completed",
                        coach={"mode": mode, "agent_role": body.agent_role, "revision_of": body.revision_of, "parent_message_id": anchor,
                               "request": body.model_dump(exclude_none=True)})
    if workflow_binding:
        user.coach = {**user.coach, "workflow": workflow_binding}
    session.add(user)
    await session.flush()
    language = inventory["language"] if inventory is not None else request_language()
    corr_id = current_correlation_id()
    trace_hdr = current_trace_id()
    coach = {
        "mode": mode, "agent_role": body.agent_role, "response_language": language,
        "parent_message_id": user.id, "revision_of": body.revision_of,
        "trace": {"stage": "queued", "calls": [], "library_retrieval": library_trace,
                  "request_id": body.request_id, "workspace_id": ws.id},
        "_principal": {
            "is_owner": bool(principal.is_owner) if isinstance(principal, AuthenticatedPrincipal) else False,
            "account_id": principal.account_id if isinstance(principal, AuthenticatedPrincipal) else None,
            "account_tier": str(getattr(principal, "account_tier", "standard") or "standard") if isinstance(principal, AuthenticatedPrincipal) else "standard",
            "auth_method": str(getattr(principal, "auth_method", "pat") or "pat") if isinstance(principal, AuthenticatedPrincipal) else "pat",
        },
    }
    if scrub_res.redacted:
        coach["secret_redacted"] = {
            "detected_kinds": list(scrub_res.detected_kinds),
            "suggested_card_kind": scrub_res.suggested_card_kind,
        }
    if corr_id:
        coach["trace"]["correlation_id"] = corr_id
    if trace_hdr:
        coach["trace"]["trace_id"] = trace_hdr
    if isinstance(library.get("rag_diagnostics"), dict):
        coach["trace"]["rag_diagnostics"] = library["rag_diagnostics"]
    if admission is not None:
        coach["trace"]["admission"] = admission
        generation_event(coach["trace"], "accepted", 1)
    if workflow_binding:
        coach["workflow"] = workflow_binding
    if exam_review_binding:
        coach["exam_review"] = exam_review_binding
    clean_body_model_id = (body.model_id or "").strip() or None
    effective_model_id = clean_body_model_id or str((row.context or {}).get("active_model_id") or "").strip() or None
    if effective_model_id:
        coach["model_id"] = effective_model_id
    if clean_body_model_id:
        row.context = {**(row.context or {}), "active_model_id": clean_body_model_id}
    cur_import = (row.context or {}).get("interview_import")
    if isinstance(cur_import, dict) and cur_import.get("just_imported"):
        row.context = {**(row.context or {}), "interview_import": {**cur_import, "just_imported": False}}
    if body.disable_nl_project_bind:
        coach["disable_nl_project_bind"] = True
    from app.domains.study.builtin_skills import normalize_compatible_skills, parse_inline_slash_skills

    merged_skills, dropped_skills = normalize_compatible_skills(
        [*(body.active_skills or []), *([body.active_skill] if body.active_skill else []), *parse_inline_slash_skills(body.content)[0]]
    )
    if dropped_skills:
        coach["trace"]["dropped_incompatible_skills"] = dropped_skills
    if merged_skills:
        coach["active_skills"] = merged_skills
        coach["active_skill"] = merged_skills[0]
    if isinstance(body.skill_params, dict) and body.skill_params:
        coach["skill_params"] = dict(body.skill_params)
    if isinstance(body.skill_params_map, dict) and body.skill_params_map:
        coach["skill_params_map"] = {str(k): dict(v) for k, v in body.skill_params_map.items() if isinstance(v, dict)}
    if isinstance(body.authorized_folder, dict) and isinstance(body.authorized_folder.get("files"), list):
        from app.domains.study.authorized_folder import save_authorized_folder

        try:
            folder_meta = save_authorized_folder(
                ws.id,
                row.id,
                str(body.authorized_folder.get("folder_name") or "local-folder"),
                body.authorized_folder["files"],
            )
            row.context = {**(row.context or {}), "authorized_folder": folder_meta}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    existing_pinned_ctx = [dict(c) for c in (row.context.get("pinned_contexts") or []) if isinstance(c, dict)]
    incoming_ctx = [dict(c) for c in (body.context_attachments or []) if isinstance(c, dict)]
    if incoming_ctx:
        pinned_map = {f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}": c for c in existing_pinned_ctx}
        for c in incoming_ctx:
            ck = f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}"
            if c.get("pinned"):
                pinned_map[ck] = c
            elif c.get("unpin"):
                pinned_map.pop(ck, None)
        existing_pinned_ctx = list(pinned_map.values())[:12]
        row.context = {**row.context, "pinned_contexts": existing_pinned_ctx}
    merged_ctx: list[dict] = []
    seen_ctx_keys: set[str] = set()
    for c in [*existing_pinned_ctx, *incoming_ctx]:
        if c.get("unpin"):
            continue
        ck = f"{c.get('kind')}:{c.get('ref_id') or c.get('label')}"
        if ck not in seen_ctx_keys:
            seen_ctx_keys.add(ck)
            merged_ctx.append(c)
    if merged_ctx:
        coach["context_attachments"] = merged_ctx[:16]
    from app.domains.study.builtin_skills import match_pressure_control_intent
    pressure_match = match_pressure_control_intent(body.content)
    if pressure_match is not None:
        coach["pressure_control"] = pressure_match
    reply = StudyMessage(session_id=row.id, role="assistant", action=body.action, content="", sources=sources,
                         project_id=project_id, request_id=body.request_id, status="generating", expires_at=lease_deadline())
    if inventory is not None:
        coach["library_inventory"] = inventory
        coach["trace"].update(
            stage="completed",
            terminal_write_at=datetime.now(timezone.utc).isoformat(),
            latency={"origin": "message_request", "finalizing_ms": round((time.monotonic() - submitted_at) * 1000, 2)},
        )
        reply.content = inventory_reply(inventory, language)
        reply.status, reply.expires_at = "completed", None
    reply.coach = coach
    session.add(reply)
    await session.flush()
    if reply.status == "generating":
        tasks.add_task(
            generate_reply,
            reply.id,
            reply.attempt,
            submitted_at=submitted_at,
            accepted_at=time.monotonic(),
            correlation_id=corr_id or None,
            trace_id=trace_hdr or None,
        )
    await session.commit()
    return ticket(user.id, reply)


async def owned_reply(session, row, message_id):
    reply = await session.scalar(select(StudyMessage).where(StudyMessage.id == message_id,
        StudyMessage.session_id == row.id, StudyMessage.role == "assistant").with_for_update()
        .execution_options(populate_existing=True))
    if reply is None:
        raise HTTPException(404, localized_message("errors.reply_not_found"))
    user_id = await session.scalar(select(StudyMessage.id).where(StudyMessage.session_id == row.id,
        StudyMessage.role == "user", StudyMessage.request_id == reply.request_id))
    return user_id, reply


@router.post("/{session_id}/messages/{message_id}/interrupt")
async def interrupt(session_id: int, message_id: int, session: Db, ws: Owner,
                    expected_attempt: Annotated[int | None, Query(ge=1)] = None):
    row = await owned(session, ws.id, session_id, lock=True)
    user_id, reply = await owned_reply(session, row, message_id)
    if expected_attempt is not None and expected_attempt != reply.attempt:
        await session.commit()
        return ticket(user_id, reply)
    if reply.status == "generating":
        reply.content = interrupt_content(reply)
        reply.coach = {**reply.coach, "trace": {**reply.coach.get("trace", {}), "stage": "interrupted", "error_kind": "cancelled"}}
        generation_event(reply.coach["trace"], "cancelled", reply.attempt)
        reply.status, reply.expires_at, reply.error = "interrupted", None, localized_message("study.paused", (reply.coach or {}).get("response_language", "zh-CN"))
    await session.commit()
    notify_stream(reply)
    return ticket(user_id, reply)


class RetryMessage(Input):
    model_id: str | None = Field(default=None, max_length=160)


@router.post("/{session_id}/messages/{message_id}/retry", status_code=202)
async def retry(
    session_id: int,
    message_id: int,
    tasks: BackgroundTasks,
    session: Db,
    ws: Owner,
    body: RetryMessage | None = Body(default=None),
):
    submitted_at = time.monotonic()
    await workspace_lock(session, ws)
    row = await owned(session, ws.id, session_id, lock=True)
    _guard_voice_session(row)
    await expire_generations(session, row.id)
    user_id, reply = await owned_reply(session, row, message_id)
    if reply.status in ("completed", "generating"):
        await session.commit()
        return ticket(user_id, reply)
    if row.status != "active":
        raise HTTPException(409, localized_message("errors.resume_the_study_session_before_continuing"))
    try:
        mock_interview.validate_retry(normalize_workflow(row.context.get("interview_workflow")), reply)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if await session.scalar(select(StudyMessage.id).where(
            StudyMessage.session_id == row.id, StudyMessage.id > reply.id).limit(1)):
        raise HTTPException(409, localized_message("errors.the_conversation_has_moved_on_send_a_new_message"))
    admission = await admit_generation(session, ws.id, is_eval=bool(getattr(ws, "is_eval", False)))
    # A practice attempt could have started since the interrupted generation.
    question_text = await session.scalar(select(StudyMessage.content).where(StudyMessage.id == user_id))
    if not (reply.coach or {}).get("workflow"):
        await mark_help(session, ws, row, question_text)
    previous_trace = dict(reply.coach.get("trace", {}))
    calls = list(previous_trace.get("calls", []))
    if calls and calls[-1].get("attempt") == reply.attempt and reply.content:
        calls[-1] = {**calls[-1], "saved_output": reply.content[:16000]}
    previous_trace.pop("latency", None)
    previous_trace.pop("terminal_write_at", None)
    retry_coach = {k: v for k, v in (reply.coach or {}).items() if k != "error_detail"}
    clean_retry_mid = ((body.model_id if isinstance(body, RetryMessage) else None) or "").strip() or None
    if clean_retry_mid:
        retry_coach["model_id"] = clean_retry_mid
        row.context = {**(row.context or {}), "active_model_id": clean_retry_mid}
    else:
        active_mid = str((row.context or {}).get("active_model_id") or "").strip()
        if active_mid and not retry_coach.get("model_id"):
            retry_coach["model_id"] = active_mid
    reply.coach = {**retry_coach, "trace": {**previous_trace, "calls": calls, "stage": "queued", "error_kind": None}}
    reply.attempt += 1
    corr_id = current_correlation_id()
    trace_hdr = current_trace_id()
    reply.coach["trace"].update(admission=admission, request_id=reply.request_id, workspace_id=ws.id)
    if corr_id:
        reply.coach["trace"]["correlation_id"] = corr_id
    if trace_hdr:
        reply.coach["trace"]["trace_id"] = trace_hdr
    generation_event(reply.coach["trace"], "retry", reply.attempt)
    generation_event(reply.coach["trace"], "accepted", reply.attempt)
    reply.status, reply.content, reply.error, reply.model = "generating", "", None, None
    reply.expires_at = lease_deadline()
    row.updated_at = datetime.now(timezone.utc)
    tasks.add_task(
        generate_reply,
        reply.id,
        reply.attempt,
        submitted_at=submitted_at,
        accepted_at=time.monotonic(),
        correlation_id=reply.coach["trace"].get("correlation_id") or None,
        trace_id=reply.coach["trace"].get("trace_id") or None,
    )
    await session.commit()
    notify_stream(reply)
    return ticket(user_id, reply)


@router.get("/{session_id}/messages/{message_id}/stream")
async def stream(session_id: int, message_id: int, session: Db, ws: Owner):
    """Server-sent events of one assistant reply until it reaches a terminal state.

    Ownership is checked up front. Each connection reads current durable state
    on arrival and follows newer live snapshots from the background task.
    """
    row = await owned(session, ws.id, session_id)
    reply = await session.scalar(select(StudyMessage.id).where(StudyMessage.id == message_id,
        StudyMessage.session_id == row.id, StudyMessage.role == "assistant"))
    if reply is None:
        raise HTTPException(404, localized_message("errors.reply_not_found"))
    # 流式期间逐帧使用独立短会话(message_stream 内部 SessionLocal),
    # 这里提前归还请求会话, 避免一条长流(最长约 30 分钟)长期占用连接池。
    await session.close()
    return StreamingResponse(message_stream(message_id), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive",
    })


@router.post("/{session_id}/messages/{message_id}/feedback")
async def submit_message_feedback(
    session_id: int,
    message_id: int,
    body: MessageFeedbackInput,
    session: Db,
    ws: Owner,
):
    """Record or update explicit user thumbs-up/down feedback for an assistant message."""
    row = await owned(session, ws.id, session_id)
    reply = await session.scalar(
        select(StudyMessage).where(
            StudyMessage.id == message_id,
            StudyMessage.session_id == row.id,
            StudyMessage.role == "assistant",
        )
    )
    if reply is None:
        raise HTTPException(404, localized_message("errors.reply_not_found"))

    from app.ai.rsi.context import current_rsi_attribution
    from app.models.rsi import MessageFeedback

    reason_tag = body.reason_tag
    note = (body.note or "").strip()[:1000] or None
    now_utc = datetime.now(timezone.utc)
    rsi_attr = current_rsi_attribution()
    coach_meta = reply.coach if isinstance(reply.coach, dict) else {}
    trace_meta = coach_meta.get("trace") if isinstance(coach_meta.get("trace"), dict) else {}
    rsi_trace = trace_meta.get("rsi") if isinstance(trace_meta.get("rsi"), dict) else {}
    fb_release_sha = rsi_trace.get("release_sha") or rsi_attr.release_sha
    fb_experiment_id = (
        rsi_trace.get("experiment_id")
        if rsi_trace.get("experiment_id") is not None
        else rsi_attr.experiment_id
    )
    fb_variant = rsi_trace.get("variant") or rsi_attr.variant
    if fb_experiment_id is None:
        from app.models.rsi import RsiEvalJob

        eval_job = await session.scalar(
            select(RsiEvalJob).where(
                RsiEvalJob.target_kind == "study_chat",
                RsiEvalJob.target_id == f"msg:{reply.id}",
            )
        )
        if eval_job is not None:
            fb_release_sha = fb_release_sha or eval_job.release_sha
            fb_experiment_id = eval_job.experiment_id
            fb_variant = eval_job.variant

    ws_is_eval = bool(getattr(ws, "is_eval", False))
    existing = await session.scalar(
        select(MessageFeedback).where(MessageFeedback.message_id == reply.id)
    )
    if existing is None:
        fb = MessageFeedback(
            workspace_id=ws.id,
            session_id=row.id,
            message_id=reply.id,
            rating=body.rating,
            reason_tag=reason_tag,
            note=note,
            release_sha=fb_release_sha,
            experiment_id=fb_experiment_id,
            variant=fb_variant,
            is_eval=ws_is_eval,
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(fb)
    else:
        existing.rating = body.rating
        existing.reason_tag = reason_tag
        existing.note = note
        existing.is_eval = ws_is_eval
        existing.updated_at = now_utc
        fb = existing
    await session.commit()

    if body.rating == "down" or any(
        v is not None for v in (body.trace_id, body.route, body.viewport, body.context_summary)
    ):
        try:
            from app.api.v1.feedback_snapshot import FeedbackSnapshotInput, persist_feedback_snapshot

            resolved_trace = (
                (body.trace_id or "").strip()
                or str(trace_meta.get("otel_trace_id") or trace_meta.get("trace_id") or trace_meta.get("correlation_id") or "").strip()
                or None
            )
            snap_ctx: dict[str, Any] = {
                "session_id": row.id,
                "message_id": reply.id,
                "rating": body.rating,
                "action": reply.action,
                "mode": coach_meta.get("mode"),
                "model": reply.model or coach_meta.get("model_id"),
            }
            if isinstance(body.context_summary, dict):
                snap_ctx.update(body.context_summary)
            await persist_feedback_snapshot(
                session,
                workspace=ws,
                payload=FeedbackSnapshotInput(
                    source_kind="chat_dislike" if body.rating == "down" else "chat_like",
                    session_id=row.id,
                    message_id=reply.id,
                    trace_id=resolved_trace,
                    route=(body.route or f"/chat/{row.id}")[:255],
                    viewport=(body.viewport or "1440x900")[:32],
                    reason_tag=reason_tag,
                    note=note,
                    context_summary=snap_ctx,
                ),
                commit=True,
            )
            if body.rating == "up":
                from app.models.eval import EvalFeedbackSnapshot

                await session.execute(
                    update(EvalFeedbackSnapshot)
                    .where(
                        EvalFeedbackSnapshot.workspace_id == ws.id,
                        EvalFeedbackSnapshot.source_kind == "chat_dislike",
                        EvalFeedbackSnapshot.message_id == reply.id,
                        EvalFeedbackSnapshot.status.in_(("NEW", "TRIAGED")),
                    )
                    .values(
                        status="DISMISSED",
                        resolved_note="user_switched_to_thumbs_up",
                        resolved_at=now_utc,
                    )
                )
                await session.commit()
        except Exception:
            await session.rollback()

    try:
        from app.ai.telemetry.diagnostics import record_diagnostic
        from app.models.system_diagnostic import SystemDiagnostic

        # Always supersede any previous active down-feedback diagnostic for this message so
        # the user's final choice (changed to 'up' or updated 'down' reason/note) is authoritative.
        await session.execute(
            update(SystemDiagnostic)
            .where(
                SystemDiagnostic.category == SystemDiagnostic.CATEGORY_STUDY_CHAT,
                SystemDiagnostic.source_task_id == f"study_msg:{reply.id}",
                SystemDiagnostic.workspace_id == ws.id,
                SystemDiagnostic.outcome == SystemDiagnostic.OUTCOME_FAILED,
            )
            .values(
                outcome=SystemDiagnostic.OUTCOME_SUPERSEDED,
                user_action="feedback_changed",
                user_action_at=now_utc,
            )
        )
        await session.commit()

        if body.rating == "down":
            coach_data = reply.coach if isinstance(reply.coach, dict) else {}
            trace_data = coach_data.get("trace") if isinstance(coach_data.get("trace"), dict) else {}
            user_prompt = await session.scalar(
                select(StudyMessage.content)
                .where(
                    StudyMessage.session_id == row.id,
                    StudyMessage.role == "user",
                    StudyMessage.id < reply.id,
                )
                .order_by(StudyMessage.id.desc())
                .limit(1)
            )
            await record_diagnostic(
                category=SystemDiagnostic.CATEGORY_STUDY_CHAT,
                outcome=SystemDiagnostic.OUTCOME_FAILED,
                severity="warning",
                correlation_id=trace_data.get("correlation_id"),
                workspace_id=ws.id,
                source_task_id=f"study_msg:{reply.id}",
                error_code=f"USER_FEEDBACK_{(reason_tag or 'DOWN').upper()}"[:64],
                model=reply.model,
                summary={
                    "session_id": row.id,
                    "message_id": reply.id,
                    "rating": body.rating,
                    "reason_tag": reason_tag,
                    "note": note,
                    "action": reply.action,
                    "mode": coach_data.get("mode"),
                },
                repro_payload={
                    "input": {
                        "question": str(user_prompt or "")[:600],
                        "action": reply.action,
                    },
                    "raw_output": {"assistant_reply": str(reply.content or "")[:4000]},
                    "context": {
                        "sources_count": len(reply.sources or []),
                        "hybrid_router": trace_data.get("hybrid_router"),
                        "agent_react": trace_data.get("agent_react"),
                    },
                },
            )
    except Exception:
        pass

    return {
        "message_id": reply.id,
        "rating": fb.rating,
        "reason_tag": fb.reason_tag,
        "note": fb.note,
        "updated_at": fb.updated_at.isoformat() if fb.updated_at else now_utc.isoformat(),
    }


@router.delete("/{session_id}/messages/{message_id}/feedback")
async def delete_message_feedback(
    session_id: int,
    message_id: int,
    session: Db,
    ws: Owner,
):
    """Revoke explicit feedback on a message and supersede any linked down-feedback diagnostic."""
    row = await owned(session, ws.id, session_id)
    reply = await session.scalar(
        select(StudyMessage).where(
            StudyMessage.id == message_id,
            StudyMessage.session_id == row.id,
            StudyMessage.role == "assistant",
        )
    )
    if reply is None:
        raise HTTPException(404, localized_message("errors.reply_not_found"))

    from app.models.rsi import MessageFeedback
    from app.models.system_diagnostic import SystemDiagnostic

    existing = await session.scalar(
        select(MessageFeedback).where(
            MessageFeedback.message_id == reply.id,
            MessageFeedback.workspace_id == ws.id,
        )
    )
    deleted = False
    if existing is not None:
        await session.delete(existing)
        deleted = True

    now_utc = datetime.now(timezone.utc)
    await session.execute(
        update(SystemDiagnostic)
        .where(
            SystemDiagnostic.category == SystemDiagnostic.CATEGORY_STUDY_CHAT,
            SystemDiagnostic.source_task_id == f"study_msg:{reply.id}",
            SystemDiagnostic.workspace_id == ws.id,
            SystemDiagnostic.outcome == SystemDiagnostic.OUTCOME_FAILED,
        )
        .values(
            outcome=SystemDiagnostic.OUTCOME_SUPERSEDED,
            user_action="feedback_revoked",
            user_action_at=now_utc,
        )
    )
    await session.commit()
    return {"deleted": deleted, "message_id": reply.id}


# ---------------- Sub-project A: Immersive In-Chat Interview Import & Guided Staging ----------------


class ImportStagingPatchReq(Input):
    active_index: int | None = Field(default=None, ge=0, le=50)
    mark_covered_index: int | None = Field(default=None, ge=0, le=50)
    toggle_item_id: PositiveId | None = None
    selected_to_save: bool | None = None
    select_all_new: bool | None = None
    skip_duplicates: bool | None = None
    show_commit_card: bool | None = None
    edits: dict[int, dict[str, str]] | None = None


class ImportStagingCommitReq(Input):
    item_ids: list[PositiveId] = Field(min_length=1, max_length=50)
    edits: dict[int, dict[str, str]] | None = None


_GRILL_INTENT_RE = re.compile(r"(?<![A-Za-z])grill(?![A-Za-z])|拷打|压力追问|追问式", re.I)


def _detect_import_grill_intent(
    row: StudySession,
    active_skills: list[str],
    instruction: str,
    prior_user_texts: list[str],
) -> bool:
    if "grill" in active_skills:
        return True
    if getattr(row, "active_mode", None) == "interview":
        return True
    if _GRILL_INTENT_RE.search(instruction or ""):
        return True
    if _GRILL_INTENT_RE.search(row.title or ""):
        return True
    return any(_GRILL_INTENT_RE.search(t or "") for t in prior_user_texts[:4])


async def _process_chat_import_and_reply(
    *,
    ws_id: int,
    is_owner_ws: bool,
    session_id: int,
    user_msg_id: int,
    reply_id: int,
    attempt: int,
    raw_items: list[tuple[str, bytes]],
    pasted_text: str,
    instruction: str,
    company: str | None,
    level: str | None,
    model_id: str | None,
    grill_intent: bool,
    submitted_at: float,
    accepted_at: float,
    correlation_id: str | None,
    trace_id: str | None,
) -> None:
    """Background pipeline: parse attachments -> extract questions -> persist staging -> generate_reply."""
    import asyncio
    from contextlib import suppress

    from app.domains.study import chat as chat_worker
    from app.domains.study import import_staging as staging_mod
    from app.platform.errors import build_error_object

    async def _publish_stage(stage: str) -> None:
        try:
            async with SessionLocal() as stage_db:
                rmsg = await stage_db.scalar(select(StudyMessage).where(StudyMessage.id == reply_id))
                if rmsg is None or rmsg.status != "generating":
                    return
                coach = dict(rmsg.coach or {})
                tr = dict(coach.get("trace") or {})
                tr["stage"] = stage
                coach["trace"] = tr
            await chat_worker.publish(reply_id, attempt, coach=coach)
        except Exception:
            pass

    async def _fail_import(error_kind: str, full_err_text: str, *, status_code: int) -> None:
        short_err = full_err_text if len(full_err_text) <= 120 else (full_err_text[:119].rstrip() + "…")
        try:
            async with SessionLocal() as err_db:
                umsg = await err_db.scalar(select(StudyMessage).where(StudyMessage.id == user_msg_id))
                if umsg is not None and isinstance(umsg.coach, dict) and umsg.coach.get("import_pending"):
                    umsg.coach = {**umsg.coach, "import_pending": False}
                rmsg = await err_db.scalar(select(StudyMessage).where(StudyMessage.id == reply_id))
                coach = dict((rmsg.coach if rmsg else None) or {})
                lang = str(coach.get("response_language") or "zh-CN")
                tr = dict(coach.get("trace") or {})
                tr["stage"] = "failed"
                tr["error_kind"] = error_kind
                coach["trace"] = tr
                err_obj = build_error_object(
                    "HTTP_ERROR",
                    lang="en" if lang == "en" else "zh-CN",
                    message_override=full_err_text[:1200],
                    status=status_code,
                )
                err_obj["retryable"] = False
                err_obj["hint"] = (
                    "Uploaded files stay in memory only and are not stored on disk. Please re-attach the images/files or paste text to try again."
                    if lang == "en"
                    else "上传附件仅在内存中解析、未落盘；请重新选择图片或改用文字粘贴后发送。"
                )
                coach["error_detail"] = err_obj
                await err_db.commit()
            await chat_worker.publish(
                reply_id,
                attempt,
                status="failed",
                error=short_err,
                expires_at=None,
                coach=coach,
            )
        except Exception:
            with suppress(Exception):
                await chat_worker.publish(
                    reply_id,
                    attempt,
                    status="failed",
                    error=short_err[:120] or "附件解析失败，请重新选择图片或粘贴文本。",
                    expires_at=None,
                )

    lease_heartbeat = asyncio.create_task(
        chat_worker._keep_generation_lease(reply_id, attempt, time.monotonic() + 300.0)
    )
    try:
        try:
            parse_started_at = time.monotonic()
            await _publish_stage("parsing_attachments")
            async with SessionLocal() as bg_db:
                ws = await bg_db.scalar(select(Workspace).where(Workspace.id == ws_id))
                row = await bg_db.scalar(
                    select(StudySession).where(StudySession.id == session_id, StudySession.workspace_id == ws_id)
                )
                if ws is None or row is None:
                    return
                staging = await staging_mod.parse_and_stage_chat_materials(
                    bg_db,
                    ws,
                    row,
                    raw_items=raw_items,
                    pasted_text=pasted_text,
                    company=company,
                    level=level,
                    model_id=model_id,
                    is_owner=is_owner_ws,
                    on_stage=_publish_stage,
                )
                import_parse_ms = round((time.monotonic() - parse_started_at) * 1000, 2)
                staging = {**staging, "just_imported": True}

                q_count = len(staging.get("items") or [])
                notes = staging.get("interview_notes") or []
                notes_hint = f"（另已归类 {len(notes)} 条面试备注/元信息）" if notes else ""
                if (instruction or "").strip():
                    final_user_text = instruction.strip()
                elif grill_intent:
                    final_user_text = (
                        f"我上传了面经资料（{staging['source_label']}，共识别 {q_count} 道可练面试题{notes_hint}）。"
                        "请先列出 1..N 题干清单与提取摘要，并确认我将如何开始 Grill 深度追问（如从第 1 题开问或指定题号）。"
                    )
                else:
                    final_user_text = (
                        f"我上传了面经资料（{staging['source_label']}，共识别 {q_count} 题{notes_hint}）。"
                        "请先列出 1..N 题干清单与面经要点摘要，再询问我希望如何继续（如逐题精讲第 1 题、/grill 深度追问、模拟面试或挑选入库）。"
                    )

                if row.title in {localized_message("session.new", "zh-CN"), localized_message("session.new", "en")}:
                    prefix = "面经拷打" if grill_intent else "面经精讲"
                    row.title = f"{prefix} · {staging['source_label']}"[:80]
                ctx = dict(row.context or {})
                ctx["topic"] = ctx.get("topic") or staging["source_label"]
                ctx["interview_import"] = staging
                if model_id:
                    ctx["active_model_id"] = model_id
                row.context = ctx
                row.updated_at = datetime.now(timezone.utc)

                umsg = await bg_db.scalar(select(StudyMessage).where(StudyMessage.id == user_msg_id))
                if umsg is not None:
                    umsg.content = final_user_text[:8000]
                    umsg.coach = {
                        **(umsg.coach or {}),
                        "attachments": staging.get("attachments") or [],
                        "import_id": staging["import_id"],
                        "import_parse_ms": import_parse_ms,
                        "import_pending": False,
                    }
                rmsg = await bg_db.scalar(select(StudyMessage).where(StudyMessage.id == reply_id))
                if rmsg is not None:
                    rcoach = dict(rmsg.coach or {})
                    rtrace = dict(rcoach.get("trace") or {})
                    rtrace["import_parse_ms"] = import_parse_ms
                    rtrace["document_parse"] = {
                        "import_parse_ms": import_parse_ms,
                        "duration_ms": import_parse_ms,
                        "latency_ms": import_parse_ms,
                        "parse_mode": staging.get("parse_mode"),
                        "attachments": len(staging.get("attachments") or []),
                        "questions_extracted": q_count,
                        "parser_engine": staging.get("parse_mode") or "import",
                        "status": "OK",
                    }
                    rcoach["import_parse_ms"] = import_parse_ms
                    rcoach["trace"] = rtrace
                    rmsg.coach = rcoach
                await bg_db.commit()
        finally:
            lease_heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await lease_heartbeat

        post_parse_at = time.monotonic()
        await _publish_stage("starting")
        await generate_reply(
            reply_id,
            attempt,
            submitted_at=post_parse_at,
            accepted_at=post_parse_at,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
    except HTTPException as exc:
        err_text = str(exc.detail or "面经资料解析失败，请检查文件格式或补充文字。")
        await _fail_import("import_parse_failed", err_text, status_code=exc.status_code)
    except Exception as exc:
        err_text = f"解析上传资料时遇到异常（{type(exc).__name__}），请重新上传或直接粘贴文本。"
        await _fail_import("import_parse_error", err_text, status_code=500)


@router.post("/{session_id}/import-materials", status_code=202)
async def import_chat_materials(
    session_id: int,
    tasks: BackgroundTasks,
    session: Db,
    ws: Owner,
    files: list[UploadFile] = File(default=[]),
    pasted_text: str = Form(default=""),
    instruction: str = Form(default=""),
    company: str = Form(default=""),
    level: str = Form(default=""),
    request_id: str = Form(default=""),
    model_id: str = Form(default=""),
    active_skill: str = Form(default=""),
    active_skills: str = Form(default=""),
    skill_params: str = Form(default=""),
    accept_language: Annotated[str | None, Header()] = None,
):
    """Upload images/PDF/DOCX/MD/TXT or pasted interview text directly inside `/chat/:id`.

    Returns HTTP 202 immediately (<500ms) after persisting the user turn and generating placeholder,
    then runs parsing + LLM/rule question extraction + first AI reply asynchronously in BackgroundTasks.
    """
    from uuid import uuid4

    from app.domains.study.import_staging import MAX_CHAT_IMPORT_FILES
    from app.platform.documents.policy import IMAGE_SUFFIXES

    submitted_at = time.monotonic()
    if len(files) > MAX_CHAT_IMPORT_FILES:
        raise HTTPException(400, f"单次最多上传 {MAX_CHAT_IMPORT_FILES} 个附件")

    raw_items: list[tuple[str, bytes]] = []
    for f in files:
        data = await f.read()
        if not data:
            continue
        if len(data) > 50 * 1024 * 1024:
            raise HTTPException(413, f"文件 {f.filename} 超过大小限制")
        raw_items.append((f.filename or "upload", data))

    def _form_str(val: object) -> str:
        return val.strip() if isinstance(val, str) else ""

    clean_paste = _form_str(pasted_text)
    clean_instruction = _form_str(instruction)
    clean_company = _form_str(company)
    clean_level = _form_str(level)
    clean_request_id = _form_str(request_id)
    clean_model_id = _form_str(model_id)
    clean_active_skill = _form_str(active_skill)
    clean_active_skills = _form_str(active_skills)
    clean_skill_params = _form_str(skill_params)

    if not raw_items and not clean_paste:
        raise HTTPException(400, "请上传图片/文档或粘贴面经文本")

    parsed_skills: list[str] = []
    if clean_active_skill:
        parsed_skills.append(clean_active_skill)
    if clean_active_skills:
        try:
            loaded_skills = json.loads(clean_active_skills)
            if isinstance(loaded_skills, list):
                for sk in loaded_skills:
                    s = str(sk or "").strip()
                    if s and s not in parsed_skills:
                        parsed_skills.append(s)
        except Exception:
            for sk in clean_active_skills.split(","):
                s = sk.strip()
                if s and s not in parsed_skills:
                    parsed_skills.append(s)

    parsed_skill_params: dict = {}
    if clean_skill_params:
        try:
            loaded_params = json.loads(clean_skill_params)
            if isinstance(loaded_params, dict):
                parsed_skill_params = loaded_params
        except Exception:
            parsed_skill_params = {}

    row = await owned(session, ws.id, session_id, lock=True)
    _guard_voice_session(row)
    await expire_generations(session, row.id)
    if row.status != "active":
        raise HTTPException(409, localized_message("errors.resume_the_study_session_before_continuing"))
    if await session.scalar(
        select(StudyMessage.id).where(StudyMessage.session_id == row.id, StudyMessage.status == "generating").limit(1)
    ):
        raise HTTPException(409, localized_message("errors.a_reply_is_still_being_generated_wait_for_it"))

    prior_user_rows = (
        await session.scalars(
            select(StudyMessage.content)
            .where(StudyMessage.session_id == row.id, StudyMessage.role == "user")
            .order_by(StudyMessage.id.asc())
            .limit(4)
        )
    ).all()
    grill_intent = _detect_import_grill_intent(row, parsed_skills, clean_instruction, list(prior_user_rows))

    req_id = clean_request_id or f"chat-import-{uuid4().hex[:16]}"
    pending_attachments = [
        {
            "name": fname,
            "kind": "image" if Path(fname).suffix.lower() in IMAGE_SUFFIXES else "document",
            "mode": "pending",
            "chars": 0,
            "error": None,
        }
        for fname, _ in raw_items
    ]
    label_names = " + ".join([a["name"] for a in pending_attachments[:2]]) + (
        f" 等 {len(pending_attachments)} 份" if len(pending_attachments) > 2 else ""
    )
    source_hint = label_names or (clean_company or "粘贴面经")
    initial_user_text = clean_instruction or (
        f"我上传了面经资料（{source_hint}），正在解析识别面试题…"
    )
    effective_model_id = clean_model_id or str((row.context or {}).get("active_model_id") or "").strip() or None
    if effective_model_id:
        row.context = {**(row.context or {}), "active_model_id": effective_model_id}
    row.updated_at = datetime.now(timezone.utc)

    parent = await session.scalar(
        select(StudyMessage)
        .where(StudyMessage.session_id == row.id, StudyMessage.status == "completed")
        .order_by(StudyMessage.id.desc())
        .limit(1)
    )
    mode = (row.context or {}).get("mode", "auto")
    action_name = "interview" if grill_intent else "explain"
    user_coach: dict = {
        "mode": mode,
        "parent_message_id": parent.id if parent else None,
        "attachments": pending_attachments,
        "import_pending": True,
    }
    if effective_model_id:
        user_coach["model_id"] = effective_model_id
    if grill_intent:
        user_coach["active_skill"] = "grill"
        user_coach["agent_role"] = "interviewer"
        if "grill" not in parsed_skills:
            parsed_skills.insert(0, "grill")
    if parsed_skills:
        user_coach["active_skills"] = parsed_skills
        user_coach.setdefault("active_skill", parsed_skills[0])
    if parsed_skill_params:
        user_coach["skill_params"] = parsed_skill_params

    user_msg = StudyMessage(
        session_id=row.id,
        role="user",
        action=action_name,
        content=initial_user_text[:8000],
        project_id=(row.context or {}).get("project_id"),
        request_id=req_id,
        status="completed",
        coach=user_coach,
    )
    session.add(user_msg)
    await session.flush()

    language = negotiated_language(accept_language) if accept_language else request_language()
    corr_id = current_correlation_id()
    trace_hdr = current_trace_id()
    admission = await admit_generation(session, ws.id, is_eval=bool(getattr(ws, "is_eval", False)))
    coach: dict = {
        "mode": mode,
        "response_language": language,
        "parent_message_id": user_msg.id,
        "trace": {
            "stage": "parsing_attachments",
            "calls": [],
            "request_id": req_id,
            "workspace_id": ws.id,
            "admission": admission,
        },
    }
    if effective_model_id:
        coach["model_id"] = effective_model_id
    if grill_intent:
        coach["active_skill"] = "grill"
        coach["agent_role"] = "interviewer"
    if parsed_skills:
        coach["active_skills"] = parsed_skills
        coach.setdefault("active_skill", parsed_skills[0])
    if parsed_skill_params:
        coach["skill_params"] = parsed_skill_params
    if corr_id:
        coach["trace"]["correlation_id"] = corr_id
    if trace_hdr:
        coach["trace"]["trace_id"] = trace_hdr
    generation_event(coach["trace"], "accepted", 1)

    reply = StudyMessage(
        session_id=row.id,
        role="assistant",
        action=action_name,
        content="",
        sources=[],
        project_id=(row.context or {}).get("project_id"),
        request_id=req_id,
        status="generating",
        expires_at=lease_deadline(),
        coach=coach,
    )
    session.add(reply)
    await session.flush()

    from app.config import get_settings
    from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner

    principal = getattr(ws, "_auth_principal", None)
    if isinstance(principal, AuthenticatedPrincipal):
        is_owner_ws = bool(principal.is_owner)
    else:
        is_owner_ws = await resolve_workspace_is_owner(session, ws.id, get_settings())
    tasks.add_task(
        _process_chat_import_and_reply,
        ws_id=ws.id,
        is_owner_ws=is_owner_ws,
        session_id=row.id,
        user_msg_id=user_msg.id,
        reply_id=reply.id,
        attempt=reply.attempt,
        raw_items=raw_items,
        pasted_text=clean_paste,
        instruction=clean_instruction,
        company=clean_company or None,
        level=clean_level or None,
        model_id=effective_model_id,
        grill_intent=grill_intent,
        submitted_at=submitted_at,
        accepted_at=time.monotonic(),
        correlation_id=corr_id or None,
        trace_id=trace_hdr or None,
    )
    await session.commit()
    return {
        **ticket(user_msg.id, reply),
        "session_id": row.id,
        "import_staging": None,
        "import_pending": True,
    }


@router.get("/{session_id}/import-staging")
async def get_chat_import_staging(session_id: int, session: Db, ws: Owner):
    from app.domains.study.import_staging import hydrate_import_staging

    row = await owned(session, ws.id, session_id)
    staging = await hydrate_import_staging(session, ws.id, row)
    return {"staging": staging}


@router.patch("/{session_id}/import-staging")
async def patch_chat_import_staging(
    session_id: int,
    body: ImportStagingPatchReq,
    session: Db,
    ws: Owner,
):
    from app.domains.study.import_staging import update_import_staging

    row = await owned(session, ws.id, session_id, lock=True)
    staging = await update_import_staging(
        session,
        ws.id,
        row,
        active_index=body.active_index,
        mark_covered_index=body.mark_covered_index,
        toggle_item_id=body.toggle_item_id,
        selected_to_save=body.selected_to_save,
        select_all_new=body.select_all_new,
        skip_duplicates=body.skip_duplicates,
        show_commit_card=body.show_commit_card,
        edits=body.edits,
    )
    await session.commit()
    return {"staging": staging}


@router.post("/{session_id}/import-staging/commit")
async def commit_chat_import_staging(
    session_id: int,
    body: ImportStagingCommitReq,
    session: Db,
    ws: Owner,
):
    from app.domains.study.import_staging import commit_import_staging

    row = await owned(session, ws.id, session_id, lock=True)
    return await commit_import_staging(
        session,
        ws,
        row,
        item_ids=body.item_ids,
        edits=body.edits,
    )


@router.get("/study/skills")
async def list_builtin_skills(ws: Workspace = Depends(get_workspace)):
    """Return built-in Core + workspace Pack Interview Agent Skills catalog for the chat '/' launcher."""
    from app.domains.study.builtin_skills import serialize_skill_catalog

    return {"items": serialize_skill_catalog(pack_id=resolve_pack_id_for_workspace(ws))}
