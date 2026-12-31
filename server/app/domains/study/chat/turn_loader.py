"""伴学回合上下文加载与本轮路由所需的会话状态。"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select

from app.domains.study.chat.channels import branch_history, teaching_action
from app.domains.study.chat.ephemeral_media import peek_ephemeral_image_parts
from app.domains.study.chat.grill_turn import apply_persisted_grill_skill, resolve_turn_grill_state
from app.domains.study.chat.nl_context_resolver import (
    match_project_by_natural_language,
    match_project_by_repo_name,
    resolve_turn_skills,
)
from app.domains.study.chat.tech_tutor_turn import (
    advance_tech_tutor_session_state,
    apply_persisted_tech_tutor_skill,
)
from app.domains.study.chat.turn_memory import _readonly_gather_session as _readonly_gather_session
from app.domains.study.chat.turn_memory import _resolve_turn_hybrid_routing as _resolve_turn_hybrid_routing
from app.domains.study.chat.turn_sources import _gather_sources as _gather_sources
from app.models.study_chat import StudyMessage, StudySession
from app.models.workspace import Workspace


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
    from app.ai.harness.registry import ensure_plugins_bootstrapped
    from app.ai.packs import resolve_effective_pack_contract as _resolve_effective_pack_contract
    from app.ai.packs import resolve_pack_id_for_workspace
    from app.domains.authoring.pack_overlay_ops import sync_and_diff_live_pack_overlay
    from app.domains.authoring.plugin import _hydrate_workspace_overlays, resolve_workspace_authored_pack_contract

    ensure_plugins_bootstrapped()
    await _hydrate_workspace_overlays(session, ws_row.id)
    pinned_pack = sess_ctx.get("pinned_pack_id")
    pack_id = str(pinned_pack) if isinstance(pinned_pack, str) and pinned_pack else resolve_pack_id_for_workspace(ws_row)
    pinned_pack_id_to_save = None if isinstance(pinned_pack, str) and pinned_pack else pack_id
    pinned_pack_overlay_sha_to_save, pack_overlay_notice = await sync_and_diff_live_pack_overlay(
        session, int(ws_row.id), pack_id, sess_ctx,
    )
    pack_contract = (
        _resolve_effective_pack_contract(
            pack_id, workspace_id=int(ws_row.id), industry_key=getattr(ws_row, "industry_key", None),
        )
        or resolve_workspace_authored_pack_contract(int(ws_row.id), pack_id)
    )
    is_side_question = bool(getattr(row, "parent_session_id", None) is not None or isinstance(sess_ctx.get("side_question"), dict))
    history = await branch_history(session, reply)
    question = history[0].content
    active_skill_ids, fast_skill_decision = (
        ([], None)
        if is_side_question
        else resolve_turn_skills(coach, question, pack_id=pack_id, workspace_id=row.workspace_id)
    )
    existing_grill = None if is_side_question else sess_ctx.get("grill_state")
    active_skill_ids, explicit_grill_invoked = (
        (active_skill_ids, False)
        if is_side_question
        else apply_persisted_grill_skill(active_skill_ids, coach, existing_grill, question)
    )
    existing_tech_tutor = None if is_side_question else sess_ctx.get("tech_tutor_state")
    active_skill_ids, explicit_tech_tutor_invoked = (
        (active_skill_ids, False)
        if is_side_question
        else apply_persisted_tech_tutor_skill(active_skill_ids, coach, existing_tech_tutor, question, pack_id=pack_id)
    )
    if fast_skill_decision is not None:
        hybrid_decision = fast_skill_decision
        action = reply.action if reply.action != "explain" else fast_skill_decision.action
        effective_role = coach.get("agent_role") or fast_skill_decision.role
    else:
        from app.ai.harness.routing import align_decision_with_effective_turn, route_hybrid_intent

        mastery_wf_active = bool(isinstance(sess_ctx.get("study_mastery"), dict) and sess_ctx["study_mastery"].get("active"))
        has_active_workflow = bool(coach.get("workflow") or mastery_wf_active)
        hybrid_decision = await route_hybrid_intent(
            question, explicit_action=reply.action, selected_role=coach.get("agent_role"), workflow_active=has_active_workflow,
        )
        action = teaching_action(reply.action, question)
        if action == "explain" and hybrid_decision.action != "explain" and not has_active_workflow:
            action = hybrid_decision.action
        from app.ai.harness.workflow import is_explicit_mode_exit, normalize_active_mode

        session_mode = normalize_active_mode(getattr(row, "active_mode", None))
        if (
            reply.action == "explain"
            and action == "explain"
            and not has_active_workflow
            and not is_explicit_mode_exit(question)
        ):
            if session_mode == "interview" and hybrid_decision.panel_intent is None:
                action = "interview"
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
    disable_nl_bind = bool(coach.get("disable_nl_project_bind") or is_side_question)
    if resolved_project_id is None and not disable_nl_bind:
        nl_res = await match_project_by_natural_language(session, row.workspace_id, question)
        skip_repo_urls = set(nl_res.repo_urls)
        if nl_res.project_id is None and not nl_res.ambiguous_names:
            study_repo = str((coach.get("study_context") or {}).get("source_repo") or "").strip()
            if study_repo:
                nl_res = await match_project_by_repo_name(session, row.workspace_id, study_repo)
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
    from app.domains.study.chat.nl_context_resolver import NEW_PROJECT_IMPORT_VERB_RE, extract_inline_urls

    explicit_new_import_verb = bool(
        "profile" in active_skill_ids or NEW_PROJECT_IMPORT_VERB_RE.search(question)
    )
    explicit_import_intent = bool(
        explicit_new_import_verb
        or "repo" in active_skill_ids
        or re.search(r"(?:同步|扫描).{0,10}(?:我的)?(?:新)?(?:项目|仓库|简历|经历)", question, re.I)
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
        not is_side_question
        and (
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
    )
    isolate_new_project_import = bool(
        is_project_import_turn
        and nl_bound_project_id is None
        and (new_external_url_for_import or explicit_new_import_verb)
    )
    if isolate_new_project_import:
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
    ambient_exam_ref: dict | None = None
    if not exam_review:
        from app.domains.study.exam_attachments import load_ambient_exam_handle

        vp_eid = coach.get("viewport_exam_id")
        last_eid = (row.context or {}).get("last_referenced_exam_id")
        legacy_eid = (row.context or {}).get("active_exam_id")
        cand_eid, cand_src = (
            (vp_eid, "split_pane_open")
            if isinstance(vp_eid, int) and vp_eid > 0
            else (last_eid, "recent_session_attachment")
            if isinstance(last_eid, int) and last_eid > 0
            else (legacy_eid, "legacy_session_view")
            if isinstance(legacy_eid, int) and legacy_eid > 0
            else (None, "")
        )
        if cand_eid is None:
            from app.models import Exam as _Exam

            orig_eid = await session.scalar(
                select(_Exam.id)
                .where(
                    _Exam.workspace_id == row.workspace_id,
                    _Exam.status == _Exam.STATUS_COMPLETED,
                    _Exam.interview_config["origin_session_id"].as_integer() == row.id,
                )
                .order_by(_Exam.completed_at.desc(), _Exam.id.desc())
                .limit(1)
            )
            if orig_eid is not None:
                cand_eid, cand_src = int(orig_eid), "session_origin_exam"
        if cand_eid is not None:
            ambient_exam_ref = await load_ambient_exam_handle(
                session, row.workspace_id, int(cand_eid), source=cand_src
            )
    if exam_review and has_unarchived_projects and not nl_ambiguous_projects:
        project_relevant = True
    from app.domains.study.voice.companion import is_voice_companion_context

    voice_context = coach.get("voice_context") if isinstance(coach.get("voice_context"), dict) else None
    is_voice_companion = is_voice_companion_context(None, sess_ctx, coach)
    if is_voice_companion and has_unarchived_projects and not nl_ambiguous_projects:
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
    recent_authored_updates: dict[str, Any] | None = None
    try:
        from app.domains.authoring.plugin import list_workspace_authored_skill_entries_sync
        from app.platform.workspace.authored_store import get_authored_store

        live_doc = await get_authored_store(session).get(row.workspace_id, "agent.md")
        live_md = (live_doc.content or "").strip() if live_doc is not None else ""
        pinned_md = str(twin_pins.get("authored_agent_md") or "").strip()
        agent_md_changed = bool(twin_pins.get("authored_agent_md_to_pin") is None and live_md != pinned_md)
        pinned_idx_map = sess_ctx.get("pinned_skill_index")
        pinned_idx_blob = (
            "\n".join(str(v) for v in pinned_idx_map.values())
            if isinstance(pinned_idx_map, dict)
            else ""
        )
        new_ws_skills: list[dict[str, str]] = []
        if pinned_idx_blob:
            for sk in list_workspace_authored_skill_entries_sync(row.workspace_id, pack_id=pack_id):
                cmd_tok = sk.command or f"/{sk.name}"
                if f"- {cmd_tok}:" not in pinned_idx_blob and f" {cmd_tok}:" not in pinned_idx_blob:
                    new_ws_skills.append({"name": sk.name, "command": cmd_tok, "description": sk.description[:140]})
        if agent_md_changed or new_ws_skills or pack_overlay_notice:
            recent_authored_updates = {
                "agent_md_updated": agent_md_changed,
                **({"agent_md": live_md} if agent_md_changed else {}),
                **({"new_skills": new_ws_skills[:8]} if new_ws_skills else {}),
                **({"pack_overlay_updated": True, "pack_overlay_notice": pack_overlay_notice} if pack_overlay_notice else {}),
            }
    except Exception:
        recent_authored_updates = None
    from app.domains.devices.service import load_turn_device_context
    from app.platform.runtime.capabilities import (
        detect_active_web_search_provider,
        get_workspace_web_search_enabled,
    )

    has_ephemeral_code_upload = bool(sess_ctx.get("ephemeral_code_upload") or sess_ctx.get("authorized_folder"))
    session_write_mode = "readonly" if (sess_ctx.get("write_mode") == "readonly" or sess_ctx.get("session_write_mode") == "readonly") else "normal"
    ws_prefs = ws_row.preferences if ws_row is not None and isinstance(ws_row.preferences, dict) else {}
    mem_prefs = ws_prefs.get("memory") if isinstance(ws_prefs.get("memory"), dict) else {}
    is_demo_ws = bool((ws_row.is_demo if ws_row is not None else False) or sess_ctx.get("is_demo", False))
    web_search_provider_configured = bool(detect_active_web_search_provider() or sess_ctx.get("web_search_enabled"))
    web_search_user_enabled = (not is_demo_ws) and get_workspace_web_search_enabled(ws_row)
    if sess_ctx.get("web_search_enabled") is False:
        web_search_user_enabled = False
    web_search_toolset_available = bool(web_search_provider_configured and not is_demo_ws)
    web_search_enabled = bool(web_search_toolset_available and web_search_user_enabled)
    principal_meta = coach.get("_principal") if isinstance(coach.get("_principal"), dict) else {}
    dev_ctx = await load_turn_device_context(
        session, workspace_id=row.workspace_id, account_id=principal_meta.get("account_id"), is_demo=is_demo_ws, sess_ctx=sess_ctx
    )
    from app.domains.study.plugin import resolve_voice_daily_mock_policy

    voice_policy = await resolve_voice_daily_mock_policy(session, row.workspace_id, ws=ws_row)
    curriculum_summary: dict | None = None
    try:
        from sqlalchemy import func as _sa_func

        from app.models.study_notes import StudyCard as _StudyCard
        from app.models.study_notes import StudyNote as _StudyNote

        c_rows = [] if is_side_question else (
            await session.execute(
                select(_StudyNote.id, _StudyNote.title, _StudyNote.order_no, _StudyNote.mastery_status)
                .where(
                    _StudyNote.workspace_id == row.workspace_id,
                    _StudyNote.kind == "curriculum",
                    _StudyNote.current_version_id.is_not(None),
                )
                .order_by(_StudyNote.order_no.asc().nullslast(), _StudyNote.id.asc())
            )
        ).all()
        if c_rows:
            total_l = len(c_rows)
            mastered_l = sum(1 for r in c_rows if r.mastery_status == "MASTERED")
            next_row = next((r for r in c_rows if r.mastery_status == "IN_PROGRESS"), None) or next(
                (r for r in c_rows if r.mastery_status != "MASTERED"), c_rows[0]
            )
            c_note_ids = [r.id for r in c_rows]
            due_c = int(
                (
                    await session.scalar(
                        select(_sa_func.count(_StudyCard.id)).where(
                            _StudyCard.workspace_id == row.workspace_id,
                            _StudyCard.note_id.in_(c_note_ids),
                            _StudyCard.status == "ACTIVE",
                            _StudyCard.next_review_at.is_not(None),
                            _StudyCard.next_review_at <= _sa_func.now(),
                        )
                    )
                )
                or 0
            )
            curriculum_summary = {
                "total_lessons": total_l,
                "mastered_lessons": mastered_l,
                "due_cards": due_c,
                "next_lesson_id": int(next_row.id),
                "next_lesson_title": str(next_row.title or "")[:120],
                "next_lesson_order_no": next_row.order_no,
            }
    except Exception:
        curriculum_summary = None
    settings_values = {
        "memory.edit_approval": str(mem_prefs.get("edit_approval") or "required").strip().lower(),
        "session.write_mode": session_write_mode,
        "session.coach_feedback": str(twin_pins.get("coach_feedback") or "on"),
        "web_search.enabled": web_search_user_enabled,
        "voice.platform_hard_limit": voice_policy["platform_hard_limit"],
        "voice.personal_daily_mock_limit": voice_policy["personal_limit"],
        "voice.effective_daily_mock_limit": voice_policy["effective_limit"],
        **({"voice.daily_mock_limit": voice_policy["effective_limit"]} if voice_policy["effective_limit"] is not None else {}),
    }
    study_context_raw = coach.get("study_context") if isinstance(coach.get("study_context"), dict) else None
    active_study_note_id = (
        int(study_context_raw["note_id"])
        if study_context_raw and study_context_raw.get("note_id")
        else (int(sess_ctx["bound_study_note_id"]) if isinstance(sess_ctx.get("bound_study_note_id"), int) else None)
    )
    tech_tutor_state = advance_tech_tutor_session_state(
        existing_tech_tutor,
        explicit_invoked=explicit_tech_tutor_invoked,
        active_skill_ids=active_skill_ids,
        coach=coach,
        user_text=question,
        study_note_id=active_study_note_id,
    )
    study_mastery_loop = None
    mastery_note_id = (
        int(study_context_raw["note_id"])
        if study_context_raw and study_context_raw.get("note_id")
        else (
            int(tech_tutor_state["note_id"])
            if isinstance(tech_tutor_state, dict) and tech_tutor_state.get("active") and tech_tutor_state.get("note_id")
            else None
        )
    )
    if mastery_note_id:
        try:
            from app.domains.study.mastery_tutor_context import load_study_pane_mastery_context

            study_mastery_loop = await load_study_pane_mastery_context(
                session, row.workspace_id, mastery_note_id, pack_id=pack_id,
            )
        except Exception:
            study_mastery_loop = None
    recent_study_anchor: dict | None = None
    recent_study_anchor_hint: str | None = None
    if not is_side_question:
        try:
            from app.domains.study.chat.recent_anchor import format_recent_study_anchor_hint, load_recent_study_anchor

            recent_study_anchor = await load_recent_study_anchor(session, row.workspace_id, exclude_note_id=active_study_note_id)
            if recent_study_anchor:
                recent_study_anchor_hint = format_recent_study_anchor_hint(recent_study_anchor)
        except Exception:
            recent_study_anchor = recent_study_anchor_hint = None
    return {"message_id": message_id, "attempt": attempt, "reply": reply, "row": row,
            "session_id": row.id, "is_side_question": is_side_question, "curriculum_summary": curriculum_summary,
            "recent_study_anchor": recent_study_anchor, "recent_study_anchor_hint": recent_study_anchor_hint,
            "history": history, "question": question, "action": action, "prior": prior,
            "project_id": resolved_project_id, "has_bound_project": has_bound_project,
            "has_unarchived_projects": has_unarchived_projects, "project_relevant": project_relevant,
            "is_project_import_turn": is_project_import_turn,
            "isolate_new_project_import": isolate_new_project_import,
            "inline_urls": inline_urls_found,
            "nl_bound_project_id": nl_bound_project_id, "nl_bound_project_name": nl_bound_project_name,
            "nl_ambiguous_projects": nl_ambiguous_projects, "skip_repo_urls": skip_repo_urls,
            "active_skills": active_skill_ids, "grill_state": grill_state,
            "tech_tutor_state": tech_tutor_state,
            "exam_review": exam_review, "ambient_exam_ref": ambient_exam_ref,
            "review_mode": coach.get("review_mode"),
            "study_context": study_context_raw,
            "question_peek_context": coach.get("question_peek_context") if isinstance(coach.get("question_peek_context"), dict) else None,
            "study_mastery_loop": study_mastery_loop,
            "voice_context": voice_context, "is_voice_companion": is_voice_companion,
            "sources": sources, "coach": coach, "report_evidence": report_evidence,
            "hybrid_decision": hybrid_decision, "effective_agent_role": effective_role,
            "pack_id": pack_id, "pack_contract": pack_contract, "pinned_pack_id_to_save": pinned_pack_id_to_save,
            "pinned_pack_overlay_sha_to_save": pinned_pack_overlay_sha_to_save,
            **twin_pins,
            "recent_authored_updates": recent_authored_updates,
            "web_search_enabled": web_search_enabled,
            "web_search_toolset_available": web_search_toolset_available,
            "has_ephemeral_code_upload": has_ephemeral_code_upload,
            "ephemeral_image_parts": peek_ephemeral_image_parts(message_id, attempt),
            "session_write_mode": session_write_mode, "settings_values": settings_values, "is_demo": is_demo_ws, **dev_ctx}
