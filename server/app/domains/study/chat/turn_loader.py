"""伴学回合上下文加载、三级混合意图路由协同与四路并行证据收集（E4）。"""
from __future__ import annotations
import sys
import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import get_settings
from app.platform.i18n.core import message as localized_message
from app.models.jd import JdSource
from app.models.study_chat import StudyMessage, StudySession
from app.models.workspace import Workspace
from app.ai.llm.billing import BillingScope
from app.domains.study.chat.channels import PROJECT_EVIDENCE_TIMEOUT_SECONDS, branch_history, teaching_action
from app.domains.study.chat.grill_turn import apply_persisted_grill_skill, resolve_turn_grill_state
from app.domains.study.chat.nl_context_resolver import (
    fetch_inline_url_sources,
    match_project_by_natural_language,
    resolve_turn_skills,
)

def _pkg():
    return sys.modules[__package__]

async def _load_turn(session, message_id, attempt, coach, trace):
    """Load the live reply and its conversation branch. None means no live turn."""
    reply = await session.scalar(select(StudyMessage).where(StudyMessage.id == message_id,
        StudyMessage.status == "generating", StudyMessage.attempt == attempt,
        StudyMessage.expires_at > func.clock_timestamp()))
    if reply is None:
        return None
    coach.update(reply.coach or {})
    previous_trace = coach.get("trace") or {}
    trace["calls"] = previous_trace.get("calls", [])[-20:]
    for key in ("admission", "lifecycle", "request_id", "workspace_id", "correlation_id", "trace_id"):
        if key in previous_trace:
            trace[key] = previous_trace[key]
    for key in ("library_retrieval", "rag_diagnostics", "document_parse", "workflow_semantic_eval", "memory_nli"):
        if key in previous_trace:
            trace[key] = previous_trace[key]
    coach["trace"] = trace
    row = await session.get(StudySession, reply.session_id)
    ws_row = await session.get(Workspace, row.workspace_id)
    from app.domains.study.authorized_folder import live_session_context

    sess_ctx = live_session_context(row)
    from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
    from app.ai.packs import resolve_pack_contract as _resolve_pack_contract, resolve_pack_id_for_workspace
    from app.domains.authoring.plugin import _hydrate_workspace_overlays, resolve_workspace_authored_pack_contract

    ensure_plugins_bootstrapped()
    await _hydrate_workspace_overlays(session, ws_row.id)
    pinned_pack = sess_ctx.get("pinned_pack_id")
    pack_id = str(pinned_pack) if isinstance(pinned_pack, str) and pinned_pack else resolve_pack_id_for_workspace(ws_row)
    pinned_pack_id_to_save = None if isinstance(pinned_pack, str) and pinned_pack else pack_id
    pack_contract = (
        get_harness_registry().packs.get_exact(pack_id)
        or resolve_workspace_authored_pack_contract(int(ws_row.id), pack_id)
        or _resolve_pack_contract(pack_id, industry_key=getattr(ws_row, "industry_key", None))
    )
    history = await branch_history(session, reply)
    question = history[0].content
    active_skill_ids, fast_skill_decision = resolve_turn_skills(coach, question, pack_id=pack_id)
    existing_grill = sess_ctx.get("grill_state")
    active_skill_ids, explicit_grill_invoked = apply_persisted_grill_skill(active_skill_ids, coach, existing_grill, question)
    if fast_skill_decision is not None:
        hybrid_decision = fast_skill_decision
        action = reply.action if reply.action != "explain" else fast_skill_decision.action
        effective_role = coach.get("agent_role") or fast_skill_decision.role
    else:
        from app.ai.harness.routing import align_decision_with_effective_turn, route_hybrid_intent

        hybrid_decision = await route_hybrid_intent(
            question, explicit_action=reply.action, selected_role=coach.get("agent_role"), workflow_active=bool(coach.get("workflow")),
        )
        action = teaching_action(reply.action, question)
        if action == "explain" and hybrid_decision.action != "explain" and not coach.get("workflow"):
            action = hybrid_decision.action
        from app.ai.harness.workflow import is_explicit_mode_exit

        session_mode = getattr(row, "active_mode", None) or "free"
        if (
            reply.action == "explain"
            and action == "explain"
            and not coach.get("workflow")
            and not is_explicit_mode_exit(question)
        ):
            if session_mode == "interview" and hybrid_decision.panel_intent is None:
                action = "interview"
            elif session_mode == "project" and hybrid_decision.panel_intent is None:
                action = "project"
        pinned_role = coach.get("agent_role")
        if pinned_role not in (None, "coach"):
            effective_role = pinned_role
        elif action == "interview":
            effective_role = "interviewer"
        elif not hybrid_decision.needs_clarification and hybrid_decision.confidence >= 0.60:
            effective_role = hybrid_decision.role
        else:
            effective_role = pinned_role or "coach"
        hybrid_decision = align_decision_with_effective_turn(
            hybrid_decision,
            effective_role=effective_role,
            effective_action=action,
        )
    prior = next((m for m in history[1:] if m.role == "assistant"), None)
    trace["hybrid_router"] = {
        "tier_used": hybrid_decision.tier_used,
        "route_mode": getattr(hybrid_decision, "route_mode", None),
        "cache_hit": bool(getattr(hybrid_decision, "cache_hit", False)),
        "confidence": hybrid_decision.confidence,
        "role": hybrid_decision.role,
        "action": hybrid_decision.action,
        "panel_intent": hybrid_decision.panel_intent,
        "needs_clarification": hybrid_decision.needs_clarification,
        "clarification_options": list(hybrid_decision.clarification_options),
        "matched_rule_id": hybrid_decision.matched_rule_id,
        "decision_record_id": None,
    }
    sources = [
        s
        for s in reply.sources or []
        if not (
            s["kind"].startswith("project_")
            or s["kind"].startswith("exam_")
            or s["kind"] in ("scope_gap", "jd", "user_memory")
        )
    ]
    report_evidence = []
    scope = coach.get("workflow")
    if scope and scope["purpose"] == "mock_report":
        saved = (await session.scalars(select(StudyMessage).where(
            StudyMessage.session_id == row.id, StudyMessage.status == "completed",
            StudyMessage.coach["workflow"]["run_id"].as_string() == scope["run_id"]
        ).order_by(StudyMessage.id))).all()
        by_id = {message.id: message for message in saved}
        from app.domains.study.interview_workflow import normalize_workflow
        run = normalize_workflow(row.context.get("interview_workflow")) or {}
        for accepted in run.get("accepted_answers", []) if run.get("run_id") == scope["run_id"] else []:
            answer = by_id.get(accepted["answer_message_id"])
            feedback = by_id.get(accepted["feedback_message_id"])
            if not answer or not feedback or answer.role != "user" or feedback.role != "assistant":
                continue
            if answer.request_id != feedback.request_id or any(
                (message.coach or {}).get("workflow", {}).get(key) != accepted[key]
                for message in (answer, feedback) for key in ("run_id", "step", "step_revision", "purpose")
            ):
                continue
            report_evidence.append({"step": accepted["step"], "answer_message_id": answer.id,
                "feedback_message_id": feedback.id, "answer": answer.content, "feedback": feedback.content})
    resolved_project_id = reply.project_id
    skip_repo_urls: set[str] = set()
    nl_bound_project_id: int | None = None
    nl_bound_project_name: str | None = None
    nl_ambiguous_projects: list[str] = []
    disable_nl_bind = bool(coach.get("disable_nl_project_bind"))
    if resolved_project_id is None and not disable_nl_bind:
        nl_res = await match_project_by_natural_language(session, row.workspace_id, question)
        skip_repo_urls = set(nl_res.repo_urls)
        if nl_res.project_id is not None:
            resolved_project_id = nl_res.project_id
            nl_bound_project_id = nl_res.project_id
            nl_bound_project_name = nl_res.project_name
            trace["nl_bound_project_id"] = nl_res.project_id
            trace["nl_bound_project_name"] = nl_res.project_name
            coach["nl_bound_project"] = {"id": nl_res.project_id, "name": nl_res.project_name}
        elif nl_res.ambiguous_names:
            nl_ambiguous_projects = list(nl_res.ambiguous_names)
            trace["nl_ambiguous_projects"] = nl_ambiguous_projects
    from app.domains.study.chat.nl_context_resolver import extract_inline_urls

    explicit_import_intent = bool(
        "profile" in active_skill_ids
        or "repo" in active_skill_ids
        or re.search(
            r"(?:导入|添加|录入|同步|扫描).{0,10}(?:我的)?(?:新)?(?:项目|仓库|简历|经历)|"
            r"(?:项目|仓库|简历).{0,8}(?:导入|录入|入库)|\bimport[_\s]+project\b",
            question,
            re.I,
        )
    )
    inline_urls_found = extract_inline_urls(question)
    new_external_url_for_import = False
    if inline_urls_found and resolved_project_id is not None:
        from app.models.project import Project as _Proj

        bound_proj = await session.get(_Proj, resolved_project_id)
        bound_repo_norm = (getattr(bound_proj, "repo_url", "") or "").rstrip("/").lower()
        if any(u.rstrip("/").lower() != bound_repo_norm for u in inline_urls_found):
            new_external_url_for_import = True
    elif inline_urls_found:
        new_external_url_for_import = True

    is_project_import_turn = bool(
        explicit_import_intent
        or (
            new_external_url_for_import
            and any(
                re.search(
                    r"github\.com|gitee\.com|gitlab\.com|gitcode\.com|bitbucket\.org|"
                    r"linkedin\.com|zhipin\.com|liepin\.com|maimai\.cn|lagou\.com|zhaopin\.com|51job\.com|nowcoder\.com",
                    u,
                    re.I,
                )
                for u in inline_urls_found
            )
        )
    )
    if is_project_import_turn and new_external_url_for_import and nl_bound_project_id is None:
        resolved_project_id = None

    has_bound_project = resolved_project_id is not None
    has_unarchived_projects = False
    if not disable_nl_bind:
        from app.models.project import Project

        try:
            proj_rows = (
                await session.scalars(
                    select(Project.id)
                    .where(Project.workspace_id == row.workspace_id, Project.archived_at.is_(None))
                    .limit(2)
                )
            ).all()
            has_unarchived_projects = len(proj_rows) > 0
        except Exception:
            has_unarchived_projects = has_bound_project
    else:
        has_unarchived_projects = has_bound_project

    import_staging_ctx = (row.context or {}).get("interview_import") if isinstance(row.context, dict) else None
    active_import_title = ""
    if (
        isinstance(import_staging_ctx, dict)
        and (import_staging_ctx.get("items") or [])
        and not import_staging_ctx.get("committed_at")
    ):
        st_items = import_staging_ctx.get("items") or []
        try:
            st_idx = max(0, min(len(st_items) - 1, int(import_staging_ctx.get("active_index", 0))))
            active_import_title = str((st_items[st_idx] or {}).get("title") or "")
        except Exception:
            active_import_title = ""
    proj_probe = f"{question}\n{active_import_title}"
    project_relevant = bool(
        has_bound_project
        or action in ("project", "improve")
        or getattr(row, "active_mode", None) == "project"
        or any(s in ("grill", "mianjing", "review", "repo", "sysdesign", "project", "star", "postmortem", "resume") for s in active_skill_ids)
        or (
            has_unarchived_projects
            and not nl_ambiguous_projects
            and re.search(
                r"项目|经历|简历|深挖|拷打|我的架构|项目架构|源码|仓库|项目模块|我负责|我主导|"
                r"\b(?:star|my\s+project|project\s+experience|project\s+architecture|resume|repo(?:sitory)?|dossier)\b",
                proj_probe,
                re.I,
            )
        )
    )
    exam_review = coach.get("exam_review") if isinstance(coach.get("exam_review"), dict) else None
    if not exam_review:
        ctx_exam_id = (row.context or {}).get("active_exam_id")
        if isinstance(ctx_exam_id, int) and ctx_exam_id > 0:
            exam_review = {
                "exam_id": ctx_exam_id,
                "order_no": (row.context or {}).get("active_question_order"),
                "review_mode": "direct",
                "rubric_criterion": None,
            }
    if not exam_review:
        from app.domains.study.exam_context import resolve_fallback_exam_review_id

        linked_exam_id = await resolve_fallback_exam_review_id(session, row.workspace_id, row.id, question)
        if linked_exam_id is not None:
            exam_review = {"exam_id": linked_exam_id, "order_no": None, "review_mode": "direct", "rubric_criterion": None}
    if exam_review and has_unarchived_projects and not nl_ambiguous_projects:
        project_relevant = True
    grill_state = await resolve_turn_grill_state(
        session, row=row, coach=coach, question=question, existing_grill=existing_grill,
        explicit_grill_invoked=explicit_grill_invoked, resolved_project_id=resolved_project_id,
        nl_bound_project_name=nl_bound_project_name, pack_id=pack_id,
    )
    if grill_state and grill_state.get("active"):
        from app.ai.harness.routing import align_decision_with_effective_turn

        action = "interview"
        effective_role = "interviewer"
        hybrid_decision = align_decision_with_effective_turn(
            hybrid_decision,
            effective_role=effective_role,
            effective_action=action,
        )
        if isinstance(trace.get("hybrid_router"), dict):
            trace["hybrid_router"]["role"] = hybrid_decision.role
            trace["hybrid_router"]["action"] = hybrid_decision.action
    from app.domains.study.coach_contract import load_twin_session_pins

    twin_pins = await load_twin_session_pins(
        session, row, sess_ctx, pack_id=pack_id, response_language=coach.get("response_language"),
        trace=trace, question=question, trusted_user_expand=bool(coach.get("trusted_user_expand") is True),
    )
    rt_settings = get_settings()
    web_search_enabled = bool(
        getattr(rt_settings, "tavily_api_key", "")
        or getattr(rt_settings, "bocha_api_key", "")
        or getattr(rt_settings, "brave_search_api_key", "")
        or getattr(rt_settings, "searxng_base_url", "")
        or sess_ctx.get("web_search_enabled")
    )
    from app.domains.devices.service import load_turn_device_context

    has_ephemeral_code_upload = bool(sess_ctx.get("ephemeral_code_upload") or sess_ctx.get("authorized_folder"))
    session_write_mode = "readonly" if (sess_ctx.get("write_mode") == "readonly" or sess_ctx.get("session_write_mode") == "readonly") else "normal"
    ws_prefs = ws_row.preferences if ws_row is not None and isinstance(ws_row.preferences, dict) else {}
    mem_prefs = ws_prefs.get("memory") if isinstance(ws_prefs.get("memory"), dict) else {}
    is_demo_ws = bool((ws_row.is_demo if ws_row is not None else False) or sess_ctx.get("is_demo", False))
    principal_meta = coach.get("_principal") if isinstance(coach.get("_principal"), dict) else {}
    dev_ctx = await load_turn_device_context(
        session, workspace_id=row.workspace_id, account_id=principal_meta.get("account_id"), is_demo=is_demo_ws, sess_ctx=sess_ctx
    )
    from app.domains.study.plugin import resolve_voice_daily_mock_policy

    voice_policy = await resolve_voice_daily_mock_policy(session, row.workspace_id, ws=ws_row)
    settings_values = {
        "memory.edit_approval": str(mem_prefs.get("edit_approval") or "required").strip().lower(),
        "session.write_mode": session_write_mode,
        "session.coach_feedback": str(twin_pins.get("coach_feedback") or "on"),
        "voice.platform_hard_limit": voice_policy["platform_hard_limit"],
        "voice.personal_daily_mock_limit": voice_policy["personal_limit"],
        "voice.effective_daily_mock_limit": voice_policy["effective_limit"],
        **({"voice.daily_mock_limit": voice_policy["effective_limit"]} if voice_policy["effective_limit"] is not None else {}),
    }
    return {"message_id": message_id, "attempt": attempt, "reply": reply, "row": row,
            "history": history, "question": question, "action": action, "prior": prior,
            "project_id": resolved_project_id, "has_bound_project": has_bound_project,
            "has_unarchived_projects": has_unarchived_projects, "project_relevant": project_relevant,
            "is_project_import_turn": is_project_import_turn, "inline_urls": inline_urls_found,
            "nl_bound_project_id": nl_bound_project_id, "nl_bound_project_name": nl_bound_project_name,
            "nl_ambiguous_projects": nl_ambiguous_projects, "skip_repo_urls": skip_repo_urls,
            "active_skills": active_skill_ids, "grill_state": grill_state, "exam_review": exam_review,
            "sources": sources, "coach": coach, "report_evidence": report_evidence,
            "hybrid_decision": hybrid_decision, "effective_agent_role": effective_role,
            "pack_id": pack_id, "pack_contract": pack_contract, "pinned_pack_id_to_save": pinned_pack_id_to_save,
            **twin_pins,
            "web_search_enabled": web_search_enabled, "has_ephemeral_code_upload": has_ephemeral_code_upload,
            "session_write_mode": session_write_mode, "settings_values": settings_values, "is_demo": is_demo_ws, **dev_ctx}


from app.domains.study.chat.turn_memory import (
    _fetch_turn_memory,
    _load_project_dossier_summary,
    _readonly_gather_session,
    _resolve_turn_hybrid_routing,
)


async def _gather_sources(session, turn, timeout, save):
    """Collect project code evidence, active memories, and optional JD concurrently using isolated sessions."""
    from app.domains.study.project_evidence import collect_project_evidence

    gather_started = time.perf_counter()
    question = turn["question"]
    action = turn["action"]
    project_id = turn["project_id"]
    row = turn["row"]
    history = turn["history"]
    prior = turn["prior"]
    sources = turn["sources"]
    project_task = (
        not bool(turn.get("is_project_import_turn"))
        and (
            action in ("project", "improve")
            or getattr(row, "active_mode", None) == "project"
            or bool(turn.get("nl_bound_project_id"))
            or (
                project_id
                and (
                    action in ("mechanism", "diagram", "why", "interview")
                    or any(s in ("grill", "mianjing", "review", "repo", "sysdesign", "project", "star", "postmortem") for s in (turn.get("active_skills") or ()))
                    or re.search(r"项目|代码|文件|调用链|project|source code|file|call chain", question, re.I)
                )
            )
        )
    )
    need_project_fetch = bool(project_task and project_id)
    need_dossier_fetch = bool(
        turn.get("project_relevant")
        and turn.get("has_unarchived_projects")
        and not turn.get("nl_ambiguous_projects")
    )
    need_jd_fetch = action == "jd"
    exam_review = turn.get("exam_review") if isinstance(turn.get("exam_review"), dict) else None
    need_exam_fetch = bool(exam_review and isinstance(exam_review.get("exam_id"), int))
    concurrent_branches = 1 + int(need_project_fetch) + int(need_dossier_fetch) + int(need_jd_fetch) + int(need_exam_fetch)
    use_parallel = concurrent_branches > 1

    if project_task:
        await save("retrieving")
        subject = question
        if len(question) < 24:
            previous_questions = [m.content[:200] for m in history[1:5] if m.role == "user"]
            subject = " ".join([question, *previous_questions[:2]])

    skill_ids = row.context.get("skill_ids", [])

    async def _fetch_project():
        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            return await asyncio.wait_for(
                collect_project_evidence(sub, row.workspace_id, skill_ids, project_id, subject),
                timeout=min(PROJECT_EVIDENCE_TIMEOUT_SECONDS, timeout),
            )

    async def _fetch_memory():
        return await _fetch_turn_memory(session, turn, use_parallel=use_parallel)

    async def _fetch_dossier():
        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            return await _load_project_dossier_summary(sub, row.workspace_id, project_id=project_id)

    async def _fetch_jd():
        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            stmt = select(JdSource).where(JdSource.workspace_id == row.workspace_id)
            return await sub.scalar(stmt.order_by(JdSource.created_at.desc(), JdSource.id.desc()).limit(1))

    async def _fetch_exam():
        from app.domains.study.exam_context import load_exam_review_sources

        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            return await load_exam_review_sources(
                sub,
                row.workspace_id,
                int(exam_review["exam_id"]),
                order_no=exam_review.get("order_no"),
                rubric_criterion=exam_review.get("rubric_criterion"),
            )

    async def _fetch_twin_tail():
        from app.domains.study.coach_contract import load_twin_turn_tail_context

        async with _readonly_gather_session(session, force_independent=True) as sub:
            return await load_twin_turn_tail_context(sub, row, question)

    branch_timings: dict[str, float] = {}

    async def _timed_branch(branch_key: str, coro):
        t0 = time.perf_counter()
        try:
            return await coro
        finally:
            branch_timings[branch_key] = round((time.perf_counter() - t0) * 1000, 2)

    tasks: dict[str, Any] = {
        "memory": _timed_branch("memory", _fetch_memory()),
        "twin_tail": _timed_branch("twin_tail", _fetch_twin_tail()),
    }
    if need_project_fetch:
        tasks["project"] = _timed_branch("project", _fetch_project())
    if need_dossier_fetch:
        tasks["dossier"] = _timed_branch("dossier", _fetch_dossier())
    if need_jd_fetch:
        tasks["jd"] = _timed_branch("jd", _fetch_jd())
    if need_exam_fetch:
        tasks["exam"] = _timed_branch("exam", _fetch_exam())
    if "http://" in question.lower() or "https://" in question.lower():
        tasks["inline_urls"] = _timed_branch("inline_urls", fetch_inline_url_sources(question, skip_repo_urls=turn.get("skip_repo_urls")))

    keys = list(tasks)
    if len(keys) == 1:
        results = {keys[0]: await tasks[keys[0]]}
    else:
        raw_results = await asyncio.gather(*(tasks[k] for k in keys))
        results = dict(zip(keys, raw_results))

    if project_task:
        if need_project_fetch:
            found = results["project"]
            turn["sources"] = [s for s in sources if not s["kind"].startswith("project_")] + found[:16]
        else:
            sources.append({"kind": "project_gap", "id": 0, "label": localized_message("project.missing_label"),
                            "text": localized_message("project.select"), "provenance": "scope"})
        from app.ai.harness.workflow import evaluate_project_subagent_signals

        prior_proj_state = (row.context or {}).get("project_subagent_state") or {}
        proj_eval, persisted_proj_state = evaluate_project_subagent_signals(
            project_id=project_id, sources=turn["sources"], question=question,
            action=action, prior_revision=int(prior_proj_state.get("revision", 0)),
        )
        turn["project_conditional_eval"] = proj_eval
        turn["project_conditional_state"] = persisted_proj_state
    elif prior:
        # Carry the exact previous citations when continuing in the same project.
        sources.extend(s for s in prior.sources or [] if (s["kind"].startswith("project_") or s["kind"] == "scope_gap") and
                       project_id and s not in sources)

    sources = turn["sources"]
    memory_layered = results["memory"] or {}
    core_memories = memory_layered.get("core_memories") or []
    memory_excerpts = memory_layered.get("recalled_excerpts") or []
    if memory_layered.get("retrieval_meta"):
        turn["memory_retrieval_meta"] = memory_layered["retrieval_meta"]
    if core_memories:
        turn["core_memories"] = core_memories
    if memory_excerpts:
        sources.extend(memory_excerpts)
    all_mem_ids = memory_layered.get("all_memory_ids") or [m["id"] for m in memory_excerpts if m.get("id")]
    trace_obj = turn["coach"].setdefault("trace", {})
    trace_obj["memory_context"] = {
        "injected_count": len(core_memories) + len(memory_excerpts),
        "core_count": len(core_memories),
        "core_tokens": int(memory_layered.get("core_tokens") or 0),
        "core_ids": list(memory_layered.get("core_ids") or []),
        "recalled_ids": list(memory_layered.get("recalled_ids") or []),
        "memory_ids": all_mem_ids,
    }
    if need_jd_fetch:
        jd = results["jd"]
        if jd:
            sources.append({"kind": "jd", "id": jd.id, "label": jd.title, "text": jd.raw_text[:3500],
                            "date": jd.created_at.isoformat(), "provenance": "imported_jd"})
    if need_exam_fetch:
        exam_excerpts = results.get("exam") or []
        if exam_excerpts:
            sources.extend(exam_excerpts)
        trace_obj["exam_context"] = {
            "exam_id": exam_review.get("exam_id"), "order_no": exam_review.get("order_no"),
            "review_mode": exam_review.get("review_mode", "direct"), "injected_count": len(exam_excerpts),
        }
    if "dossier" in results and results["dossier"]:
        turn["project_dossier_summary"] = results["dossier"]
    if "inline_urls" in results and results["inline_urls"]:
        sources.extend(results["inline_urls"])
    if isinstance(results.get("twin_tail"), dict):
        turn.update(results["twin_tail"])
    gather_ms = round((time.perf_counter() - gather_started) * 1000, 2)
    trace_obj.setdefault("latency", {})["gather_sources_ms"] = gather_ms
    trace_obj["gather_mode"] = "parallel" if use_parallel else "single"
    trace_obj["gather_branches"] = branch_timings

