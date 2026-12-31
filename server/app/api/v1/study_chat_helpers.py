"""Shared serialization, ownership, locking, and compatibility helpers for study chat routes."""
import json
import sys
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from app.domains.learning.exposure import record_reference_exposure
from app.domains.study.answer_guides import example_for
from app.domains.study.answer_guides import for_question as teaching_guide_for
from app.domains.study.context_snapshot import excerpt, visible_question
from app.domains.study.interview_workflow import normalize_workflow
from app.models import Exam, Workspace
from app.models.project import Project
from app.models.study_chat import StudyMessage, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.i18n.core import message as localized_message


def _parent_attr(name: str, default: Any) -> Any:
    """Resolve an attribute on ``app.api.v1.study_chat`` at call time so monkeypatches propagate."""
    mod = sys.modules.get("app.api.v1.study_chat")
    return getattr(mod, name, default) if mod is not None else default


def _is_developer_principal(principal: AuthenticatedPrincipal | None, ws: Workspace) -> bool:
    if isinstance(principal, AuthenticatedPrincipal):
        if getattr(ws, "is_demo", False):
            return False
        return bool(principal.can_view_developer_diagnostics(ws.id))
    return False


def session_item(row, *, is_developer: bool = False):
    from app.ai.harness.workflow import normalize_active_mode, sanitize_conditional_state_for_audience
    from app.domains.study.authorized_folder import live_session_context

    norm_wf = _parent_attr("normalize_workflow", normalize_workflow)
    ctx = live_session_context(row)
    ctx.pop("voice_mock_checkpoint", None)
    ctx.pop("project_subagent_state", None)
    if "voice_mock" in ctx:
        ctx["voice_mock"] = {k: ctx["voice_mock"].get(k) for k in ("status", "version", "duration_minutes")}
    if "interview_workflow" in ctx:
        wf = norm_wf(ctx.get("interview_workflow"))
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
    return dict(
        id=row.id,
        parent_session_id=getattr(row, "parent_session_id", None),
        title=row.title,
        status=row.status,
        active_mode=normalize_active_mode(getattr(row, "active_mode", None)),
        context=ctx,
        mode=ctx.get("mode", "auto"),
        project_id=ctx.get("project_id"),
        grill_state=ctx.get("grill_state"),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def extract_study_quote(study_ctx: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract compact user-visible quote metadata when a turn cites a lesson excerpt."""
    if not isinstance(study_ctx, dict):
        return None
    raw_excerpt = str(study_ctx.get("selected_excerpt") or "").strip()
    if not raw_excerpt:
        return None
    note_id = study_ctx.get("note_id")
    active_sec = str(study_ctx.get("active_section_id") or "").strip() or None
    section_title = str(study_ctx.get("section_title") or "").strip() or None
    if not section_title and active_sec and isinstance(study_ctx.get("toc_outline"), list):
        for entry in study_ctx["toc_outline"]:
            if isinstance(entry, dict) and str(entry.get("id") or "").strip() == active_sec:
                section_title = str(entry.get("title") or "").strip() or None
                break
    raw_code_ref = study_ctx.get("code_ref")
    code_ref = dict(raw_code_ref) if isinstance(raw_code_ref, dict) and raw_code_ref.get("path") else None
    action = str(study_ctx.get("action") or "").strip() or None
    out: dict[str, Any] = {
        "note_id": int(note_id) if isinstance(note_id, int) and not isinstance(note_id, bool) else None,
        "note_title": str(study_ctx.get("note_title") or "").strip()[:160] or None,
        "active_section_id": active_sec,
        "section_title": section_title[:120] if section_title else None,
        "selected_excerpt": raw_excerpt[:1200],
        "code_ref": code_ref,
        "action": action,
    }
    return {k: v for k, v in out.items() if v is not None}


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
    is_developer: bool = False,
):
    from app.ai.harness.workflow import sanitize_conditional_state_for_audience

    sanitize_sources = _parent_attr("_sanitize_sources_for_audience", _sanitize_sources_for_audience)
    item = {name: getattr(row, name) for name in (
        "id", "request_id", "role", "content", "status", "action", "sources",
        "created_at", "attempt", "error", "model", "project_id")}
    item["sources"] = sanitize_sources(item.get("sources"), is_developer=is_developer)
    allowed_coach_keys = (
        "blocks", "tool_proposals", "memory_events", "attachments", "revision_of",
        "parent_message_id", "mode", "agent_role", "library_inventory", "workflow",
        "error_detail", "exam_review", "pressure_control", "active_skill", "active_skills",
        "skill_params", "skill_params_map",
        "model_id", "thinking_mode", "context_attachments", "nl_bound_project", "project_import",
        "config_cards", "client_effects", "secret_redacted", "study_quote",
        "parts", "parts_meta", "process_timeline", "process_meta",
    )
    coach_data = row.coach or {}
    item.update({k: v for k, v in coach_data.items() if k in allowed_coach_keys})
    if isinstance(item.get("parts"), list) or isinstance(item.get("process_timeline"), list):
        from app.ai.harness.loop.part_stream import sanitize_parts_for_audience

        if isinstance(item.get("parts"), list):
            item["parts"] = sanitize_parts_for_audience(item["parts"], is_developer=is_developer)
            if "process_timeline" not in item:
                activity = [p for p in item["parts"] if p.get("kind") in ("thought", "tool")]
                if activity:
                    item["process_timeline"] = activity
                    if "process_meta" not in item and isinstance(item.get("parts_meta"), dict):
                        item["process_meta"] = item["parts_meta"]
        if isinstance(item.get("process_timeline"), list):
            item["process_timeline"] = sanitize_parts_for_audience(item["process_timeline"], is_developer=is_developer)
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


async def owned_reply(session, row, message_id):
    reply = await session.scalar(select(StudyMessage).where(
        StudyMessage.id == message_id,
        StudyMessage.session_id == row.id,
        StudyMessage.role == "assistant",
    ).with_for_update().execution_options(populate_existing=True))
    if reply is None:
        raise HTTPException(404, localized_message("errors.reply_not_found"))
    user_id = await session.scalar(select(StudyMessage.id).where(
        StudyMessage.session_id == row.id,
        StudyMessage.role == "user",
        StudyMessage.request_id == reply.request_id,
    ))
    return user_id, reply


def ticket(user_id, reply):
    return {
        "user_message_id": user_id,
        "assistant_message_id": reply.id,
        "status": reply.status,
        "attempt": reply.attempt,
    }


async def mark_help(session, ws, row, question_text):
    from app.domains.study.practice import mark_chat_help

    await mark_chat_help(session, ws.id, row.id, question_text=question_text)
    if row.context.get("question_id"):
        question = await _parent_attr("visible_question", visible_question)(session, ws.id, row.context["question_id"])
        if question:
            await _parent_attr("record_reference_exposure", record_reference_exposure)(
                session, ws, question, source="study_chat_explanation",
            )
            guide = _parent_attr("teaching_guide_for", teaching_guide_for)(question)
            example = _parent_attr("example_for", example_for)(question)
            excerpt_fn = _parent_attr("excerpt", excerpt)
            if guide:
                return excerpt_fn("teaching_guide", question.id, "本题导读与教学示例", {
                    "白话": guide.plain, "流程": guide.flow, "例子": guide.example,
                    "比方": example or guide.analogy,
                    "提议的项目练习": guide.project.model_dump(),
                }, "teaching_material")
            if example:
                return excerpt_fn("teaching_guide", question.id, "本题的入门例子", example, "teaching_material")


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
