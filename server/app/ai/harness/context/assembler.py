"""4-Zone 上下文装配编排器（Zero-ORM）：会话级 Byte-Stable Prefix + 动态 Tail Directives。"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.ai.harness.context.side_question import build_side_question_directive, is_side_question_context
from app.ai.harness.context.tool_gating import (
    build_question_peek_directive,
    build_study_mastery_gate_directive,
    compact_skill_index_prompt,
)
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.generation import generation_message

_DEFAULT_TEXT_ONLY_RE = re.compile(
    r"(?:不要|不用|无需|别).{0,8}(?:图解|画图|图表|图示|配图)|(?:只要|只用|仅用|仅需|纯)\s*(?:文字|文本)|no diagrams?|text only|only (?:text|prose)",
    re.I,
)
_STAGE_GOALS = (
    "Ask which role and experience the candidate wants to practise. Explain the six stages briefly.",
    "Ask for a concise self introduction based on the candidate's actual experience.",
    "Ask one technical question appropriate for the role and prior answer.",
    "Ask one concrete system design question appropriate for the candidate.",
    "Ask one behavioral question about a real situation and personal contribution.",
    "Ask the candidate to reflect on the interview and identify one improvement to practise.",
)


@dataclass(frozen=True)
class ContextDomainHooks:
    """Optional domain callbacks injected by the caller layer so `ai/harness/context` stays domain-free."""

    live_session_context_fn: Callable[[Any], dict[str, Any]] | None = None
    render_conversation_fn: Callable[[dict[str, Any], list[Any], list[Any]], str] | None = None
    resolve_authored_pack_fn: Callable[[int, str], Any] | None = None
    overlay_workspace_skills_fn: Callable[..., list[Any]] | None = None
    builtin_skill_lookup_fn: Callable[[str], Any] | None = None
    fallback_skill_specs: Sequence[Any] = ()
    text_only_pattern: re.Pattern[str] = _DEFAULT_TEXT_ONLY_RE
    wants_teaching_diagram_fn: Callable[[str, str], bool] | None = None
    block_prompt_fn: Callable[..., str] | None = None
    teaching_prompt_fn: Callable[[str, Locale | None], str] | None = None
    role_instructions: Mapping[str, str] | None = None
    normalize_workflow_fn: Callable[[Any], dict[str, Any] | None] | None = None
    append_twin_prefix_parts_fn: Callable[[list[str], dict[str, Any], dict[str, Any], str], None] | None = None
    append_twin_turn_directives_fn: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], None] | None = None
    apply_device_status_context_fn: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], None] | None = None
    build_multi_skill_directive_fn: Callable[..., str] | None = None
    build_grill_turn_directive_fn: Callable[..., str] | None = None
    tutoring_intent_fn: Callable[..., Any] | None = None
    policy_version: str = "context-v1"
    stream_capabilities: Collection[str] = ("text", "stream")


def render_conversation_json(context: dict[str, Any], messages: list[Any], sources: list[Any]) -> str:
    """Serialize session topic, materials, and recent chronological turns into JSON."""
    return json.dumps({
        "topic": context.get("topic", ""), "target_role": context.get("target_role"), "materials": sources,
        "turns": [{"id": row.id, "speaker": row.role, "text": row.content[:8000]} for row in messages],
    }, ensure_ascii=False)


def _apply_workflow_and_eval_directives(
    *, coach: dict[str, Any], context: dict[str, Any], turn: dict[str, Any],
    request_data: dict[str, Any], turn_directives: dict[str, Any], trace: dict[str, Any],
) -> None:
    scope = coach.get("workflow")
    if scope:
        workflow = context["interview_workflow"]
        request_data["mock_interview_turn"] = {
            **scope, "stage": workflow["steps"][scope["step"]],
            "completed_steps": workflow.get("completed_steps", []), "skipped_steps": workflow["skipped"],
        }
        wf_lines = [
            "This is a guided mock interview. The current turn purpose and stage are authoritative. "
            "Never advance the stage or ask a question for another stage. Never invent answers, "
            "scores, competency evidence or personal experience. This is formative practice, not a scored exam."
        ]
        if scope["purpose"] == "mock_report":
            request_data["turns"] = []
            request_data.pop("earlier_excerpts", None)
            request_data["mock_interview_turn"]["saved_answers"] = turn.get("report_evidence", [])
            wf_lines.append(
                "Generate the final interview report now. Do not ask another question or require another answer. "
                "Ground the report in mock_interview_turn.saved_answers from this run only. Summarize strengths, "
                "gaps and a practice plan. Explicitly acknowledge skipped stages and unknowns. "
                "Do not assign a score or claim the competency profile was updated."
            )
        elif scope["purpose"] == "mock_question":
            wf_lines.append("Ask exactly ONE question, with brief task instructions. Do not answer it. " + _STAGE_GOALS[scope["step"]])
        else:
            cs = scope.get("conditional_state") or workflow.get("conditional_state") or {}
            trace["conditional_workflow"] = {
                "mode": "mock_adaptive", "step": scope["step"],
                "transition": cs.get("transition", "READY_NEXT_STAGE"), "badge_code": cs.get("badge_code", "PASS -> ADVANCE"),
                "followup_count": cs.get("followup_count", 0), "hints_given": cs.get("hints_given", 0), "signals": cs.get("signals", {}),
            }
            wf_lines.append(
                str(cs["prompt_directive"]) if cs.get("prompt_directive")
                else "The latest user message is the candidate's genuine answer. Give clear feedback citing their words: what is supported, what is missing, and one concrete improvement. Do not ask the next question. Tell them to use the next-stage button when ready."
            )
        turn_directives["workflow_directive"] = "\n".join(wf_lines)


def _apply_staging_and_exam_directives(
    *, context: dict[str, Any], turn: dict[str, Any], coach: dict[str, Any],
    request_data: dict[str, Any], turn_directives: dict[str, Any],
    pack_allows_code: bool = True,
) -> dict[str, Any] | None:
    import_staging = context.get("interview_import")
    if isinstance(import_staging, dict) and (import_staging.get("items") or []):
        staged_items = import_staging.get("items") or []
        active_idx = max(0, min(len(staged_items) - 1, int(import_staging.get("active_index", 0))))
        active_q = staged_items[active_idx]
        import_notes = [str(n) for n in (import_staging.get("interview_notes") or [])[:12] if str(n).strip()]
        just_imported = bool(import_staging.get("just_imported"))
        request_data["interview_import_staging"] = {
            "source_label": import_staging.get("source_label"), "parse_mode": import_staging.get("parse_mode"),
            "just_imported": just_imported, "interview_notes": import_notes, "total": len(staged_items),
            "active_question_number": active_idx + 1,
            "active_question": {
                "order_no": active_q.get("order_no", active_idx + 1), "title": active_q.get("title"),
                "skill_key": active_q.get("suggested_skill_key"),
                "is_duplicate": active_q.get("is_duplicate_of") is not None, "teach_status": active_q.get("teach_status"),
            },
            "checklist": [
                {
                    "n": it.get("order_no", i + 1), "title": str(it.get("title") or "")[:120],
                    "status": it.get("teach_status", "pending"),
                    "duplicate": it.get("is_duplicate_of") is not None, "selected": bool(it.get("selected_to_save")),
                }
                for i, it in enumerate(staged_items[:20])
            ],
        }
        if not import_staging.get("committed_at"):
            turn_directives["interview_import_coach"] = (
                (
                    f"The user just imported an interview checklist ({len(staged_items)} questions) in this chat. "
                    "Present the numbered extracted questions 1..N cleanly (noting duplicates) and ask how they want to proceed. "
                    "Use `run_workflow(workflow='import', action='advance', ...)` when advancing questions or opening the commit card."
                )
                if just_imported
                else (
                    f"Active extracted checklist ({len(staged_items)} questions), focused on #{active_idx + 1}: {active_q.get('title')!r}. "
                    "Walk through ONLY this question in depth; use `render_visual(kind, spec)` when diagrams or comparisons help, "
                    "and `run_workflow(workflow='import', action='advance', ...)` when moving questions or saving to bank."
                )
            )
    exam_review = turn.get("exam_review") if isinstance(turn.get("exam_review"), dict) else None
    ambient_exam = turn.get("ambient_exam_ref") if isinstance(turn.get("ambient_exam_ref"), dict) else None
    if exam_review and exam_review.get("exam_id") and not coach.get("workflow"):
        rmode, q_order, rubric_focus = str(exam_review.get("review_mode") or "direct"), exam_review.get("order_no"), exam_review.get("rubric_criterion")
        focus_note = (f"Review question {q_order} of the linked exam" + (f" (rubric criterion: {rubric_focus})" if rubric_focus else "")) if q_order else "Review the linked exam report as a whole"
        mode_guidance = "Use Socratic review mode: ask a targeted guiding question before revealing the full fix. " if rmode.lower() == "socratic" else ("Use Interviewer follow-up mode: probe edge cases and production trade-offs like a senior interviewer. " if rmode.lower() == "interviewer" else "")
        eid = exam_review["exam_id"]
        turn_directives["exam_review_directive"] = (
            f"{focus_note} (review_mode={rmode}). {mode_guidance}Frozen exam evidence is attached in sources; "
            f"the overview omits full per-question answers by design—fetch any question's full user answer, reference answer, and rubric scores on demand (in parallel for multiple questions) via `get_resource(kind='exam', id='{eid}:<order_no>')` before stating an answer is missing; "
            "never fabricate unrecorded answers and respect `NOT_EXECUTED` boundaries; use `render_visual` when helpful."
        )
    elif ambient_exam and ambient_exam.get("exam_id") and not coach.get("workflow"):
        eid, rmode = ambient_exam["exam_id"], str(turn.get("review_mode") or "").lower()
        style_hint = " Prefer Socratic guiding questions if discussing this exam." if rmode == "socratic" else (" Prefer senior-interviewer follow-up probing if discussing this exam." if rmode == "interviewer" else "")
        request_data["ambient_exam_ref"] = ambient_exam
        turn_directives["ambient_exam_directive"] = (
            f"Lightweight exam pointer only (exam_id={eid}, source={ambient_exam.get('source')}): NOT eagerly attached to this turn. "
            f"Ignore completely if the user's message is on another topic; ONLY if the user refers to this exam or a question from it, fetch on demand via `get_resource(kind='exam', id='{eid}')` or `get_resource(kind='exam', id='{eid}:<order_no>')`.{style_hint}"
        )
    study_ctx = turn.get("study_context") if isinstance(turn.get("study_context"), dict) else None
    turn_sid = turn.get("session_id")
    chat_base = f"/chat/{turn_sid}" if isinstance(turn_sid, int) and turn_sid > 0 else "/chat"
    if study_ctx and study_ctx.get("note_id"):
        nid, ntitle = study_ctx.get("note_id"), str(study_ctx.get("note_title") or "")[:160]
        active_sec, action_kind = str(study_ctx.get("active_section_id") or ""), str(study_ctx.get("action") or "")
        code_ref = study_ctx.get("code_ref") if isinstance(study_ctx.get("code_ref"), dict) else None
        payload: dict[str, Any] = {"note_id": nid, "title": ntitle, "active_section_id": active_sec or None, "toc": list(study_ctx.get("toc_outline") or [])[:24]}
        if study_ctx.get("external_key"):
            payload["external_key"] = str(study_ctx["external_key"])[:120]
        if study_ctx.get("content_format"):
            payload["content_format"] = str(study_ctx["content_format"])[:24]
        note_source_repo = str(study_ctx.get("source_repo") or "").strip()
        if note_source_repo:
            payload["source_repo"] = note_source_repo[:200]
        if study_ctx.get("selected_excerpt"):
            payload["selected_excerpt"] = str(study_ctx["selected_excerpt"])[:1200]
        if code_ref:
            payload["code_ref"] = code_ref
        repo_runner_note = (
            f"; this lesson has `source_repo={note_source_repo!r}`, so do NOT use `runner_type='cloud_concept'` for updates (pick `builtin`, `cli_adapter`, `mcp_pull`, or `task_pack`)."
            if note_source_repo
            else "."
        )
        guidance = (
            "The user has the interactive curriculum split pane open on this lesson. "
            f"Do NOT assume unread sections; fetch any needed section on demand via `get_resource(kind='note', id='{nid}#<section_id>')`. "
            f"To scroll/highlight another section on the right pane, call `ui_navigate(target='{chat_base}?study_note={nid}&section=<section_id>&tab=read', highlight='<section_id>')`. "
            f"When asked to edit, update, or beautify this open lesson, target `note_id={nid}` (`topic={ntitle!r}`) in `run_workflow(workflow='curriculum_author', action='update', ...)`{repo_runner_note}"
        )
        if action_kind == "explain_with_live_source" and code_ref:
            sym = code_ref.get("symbol")
            path = code_ref.get("path")
            repo_hint = code_ref.get("repo") or study_ctx.get("source_repo")
            guidance += (
                f" The user explicitly asked to verify live local source for `{path}`"
                + (f" (symbol `{sym}`)" if sym else "")
                + ". Call `code_read_slices` with the path, line range, and `symbol` (for drift self-healing)"
                + (f" on repo `{repo_hint}`" if repo_hint else "")
                + ". If source access is offline or unauthorized, explain honestly from the lesson excerpt without fabricating live code."
            )
        pane_directive: dict[str, Any] = {"lesson": payload, "guidance": guidance}
        mloop = turn.get("study_mastery_loop") if isinstance(turn.get("study_mastery_loop"), dict) else None
        if mloop and mloop.get("note_id") is not None and int(mloop["note_id"]) == int(nid):
            pane_directive["mastery_loop"] = {k: v for k, v in mloop.items() if k != "directive"}
            if mloop.get("directive"):
                pane_directive["guidance"] = f"{guidance} {mloop['directive']}"
        turn_directives["study_pane_context"] = pane_directive
    else:
        curr_summary = turn.get("curriculum_summary") if isinstance(turn.get("curriculum_summary"), dict) else None
        if pack_allows_code and curr_summary and int(curr_summary.get("total_lessons") or 0) > 0:
            request_data["curriculum_available"] = curr_summary
            nid_next = curr_summary.get("next_lesson_id")
            turn_directives["curriculum_summon_hint"] = (
                f"Workspace has {curr_summary['total_lessons']} imported curriculum lessons "
                f"({curr_summary.get('mastered_lessons', 0)} mastered, {curr_summary.get('due_cards', 0)} due SRS cards; "
                f"next lesson id={nid_next}). When the user asks to open/read a curriculum lesson, continue studying, "
                "or start due SRS review, resolve the target lesson via `query_resources(kind='note', filters={'kind': 'curriculum'})` "
                f"(or use note_id={nid_next} to resume) and call `ui_navigate(target='{chat_base}?study_note=<note_id>&tab=read')` "
                f"(or `target='{chat_base}?study_note={nid_next}&tab=srs&srs_filter=due'` for due SRS review) "
                "to slide open the right-side study split pane in place without leaving this chat."
            )
    mastery_gate = context.get("study_mastery")
    if isinstance(mastery_gate, dict) and mastery_gate.get("active"):
        turn_directives["study_mastery_gate"] = build_study_mastery_gate_directive(
            mastery_gate, pack_allows_code=pack_allows_code
        )
    qpeek = turn.get("question_peek_context") if isinstance(turn.get("question_peek_context"), dict) else None
    if qpeek and qpeek.get("short_code"):
        turn_directives["question_peek_context"] = build_question_peek_directive(qpeek)
    recent_anchor = turn.get("recent_study_anchor")
    if isinstance(recent_anchor, dict) and (recent_anchor.get("lessons") or recent_anchor.get("exams")):
        request_data["recent_study_anchor"] = recent_anchor
        if turn.get("recent_study_anchor_hint"):
            turn_directives["recent_study_anchor_hint"] = str(turn["recent_study_anchor_hint"])
    return import_staging if isinstance(import_staging, dict) else None


def compose_context_request(
    turn: dict[str, Any], trace: dict[str, Any], language: Locale = "zh-CN", *, hooks: ContextDomainHooks | None = None,
) -> None:
    """Assemble byte-stable session system prefix + dynamic per-turn `request_data['turn_directives']`."""
    from app.ai.harness.registry import get_harness_registry
    from app.ai.harness.routing import format_router_tail_hint
    from app.ai.memory.short_term import extract_pinned_facts_from_turns, load_pinned_facts, select_branch_checkpoint
    from app.ai.packs import resolve_pack_contract as _resolve_pack_contract

    h = hooks or ContextDomainHooks()
    action, question, history = turn["action"], turn["question"], turn["history"]
    project_id, sources, coach = turn.get("project_id"), turn.get("sources") or [], turn.get("coach") or {}
    reply, row, mode = turn.get("reply"), turn.get("row"), coach.get("mode", "auto")
    context = (
        h.live_session_context_fn(row)
        if h.live_session_context_fn is not None and row is not None
        else dict(getattr(row, "context", None) or turn.get("session_context") or {})
    )
    reply_pid = getattr(reply, "project_id", None) if reply is not None else None
    if reply is not None and (
        (reply_pid is not None and not any(m.role == "assistant" for m in history))
        or reply_pid != context.get("project_id")
        or any(getattr(m, "project_id", None) != reply_pid for m in history)
    ):
        context["topic"] = question

    ancestor_ids = {int(m.id) for m in history if isinstance(getattr(m, "id", None), int)}
    active_ckpt = select_branch_checkpoint(context, ancestor_ids=ancestor_ids)
    covered_until = int(active_ckpt["covered_until_message_id"]) if active_ckpt else 0
    chronological = list(reversed(history))
    uncompacted = [m for m in chronological if m.id > covered_until] if covered_until > 0 else chronological
    if not uncompacted and chronological:
        uncompacted = [chronological[-1]]
    recent = uncompacted[-64:]
    request_data = json.loads((h.render_conversation_fn or render_conversation_json)(context, recent, sources))
    request_data["turns"] = request_data["turns"][:-1]
    existing_pinned = (
        list(active_ckpt.get("pinned_facts") or [])
        if active_ckpt is not None
        else (load_pinned_facts(context) if not context.get("context_checkpoints") and not context.get("rolling_summary") else [])
    )
    updated_pinned, _ = extract_pinned_facts_from_turns(
        [*request_data["turns"], {"id": getattr(reply, "id", None), "speaker": "user", "text": question}], existing_pinned,
    )
    if updated_pinned:
        request_data["pinned_facts"] = updated_pinned
    if active_ckpt is not None and active_ckpt.get("rolling_summary") is not None:
        request_data["rolling_summary"] = active_ckpt["rolling_summary"]

    if "pinned_core_memories" in context and isinstance(context.get("pinned_core_memories"), list):
        core_memories = context["pinned_core_memories"]
    else:
        core_memories = list(turn.get("core_memories") or [])
        turn["pinned_core_memories_to_save"] = core_memories
    if core_memories:
        request_data["session_memory"] = core_memories

    pinned_action = context.get("pinned_prompt_action")
    if not isinstance(pinned_action, str) or not pinned_action:
        pinned_action = action
        turn["pinned_prompt_action_to_save"] = pinned_action

    from app.ai.packs import resolve_effective_pack_contract as _resolve_effective_pack_contract

    workspace_id = getattr(row, "workspace_id", None) or turn.get("workspace_id")
    pack_id = str(turn.get("pack_id") or context.get("pinned_pack_id") or "ai-engineering")
    pack_contract = (
        turn.get("pack_contract")
        or _resolve_effective_pack_contract(pack_id, workspace_id=int(workspace_id) if workspace_id is not None else None)
        or (h.resolve_authored_pack_fn(int(workspace_id), pack_id) if (h.resolve_authored_pack_fn and workspace_id is not None) else None)
        or _resolve_pack_contract(pack_id)
    )
    trace["pack_id"] = pack_id
    pack_allows_code = (
        True if pack_contract is None
        else (bool(pack_contract.ui_capabilities["repo_scan"]) if "repo_scan" in (pack_contract.ui_capabilities or {}) else pack_contract.allows_capability("repo_scan"))
    )

    pinned_flags = context.get("toolset_pinned_flags")
    web_pinned = bool(pinned_flags["web"]) if (isinstance(pinned_flags, dict) and "web" in pinned_flags) else bool(turn.get("web_search_toolset_available", turn.get("web_search_enabled")))
    code_pinned = bool(pinned_flags["code"]) if (isinstance(pinned_flags, dict) and "code" in pinned_flags) else pack_allows_code
    base_tools_prompt = (
        h.block_prompt_fn(
            pinned_action, "", sources, language=language, include_visual_tools=True,
            include_project_tools=code_pinned, include_web_search_tools=web_pinned, omit_fence_instructions=True,
        )
        if h.block_prompt_fn is not None else ""
    )
    teach_pinned = h.teaching_prompt_fn(pinned_action, language) if h.teaching_prompt_fn is not None else ""
    prefix_parts = [teach_pinned, generation_message("study_chat.context_contract", language), base_tools_prompt]
    lang_key = "en" if language == "en" else "zh-CN"
    pinned_pack_sys_map = context.get("pinned_pack_system_prompt")
    if isinstance(pinned_pack_sys_map, dict) and lang_key in pinned_pack_sys_map:
        pack_sys = str(pinned_pack_sys_map.get(lang_key) or "")
    else:
        pack_sys = (pack_contract.system_prompt_en if language == "en" else pack_contract.system_prompt_zh) if pack_contract is not None else ""
        turn["pinned_pack_system_prompt_to_save"] = {**(pinned_pack_sys_map if isinstance(pinned_pack_sys_map, dict) else {}), lang_key: pack_sys}
    if pack_sys and pack_sys.strip():
        prefix_parts.append(f'<domain_pack id="{pack_id}">\n{pack_sys.strip()}\n</domain_pack>')
    authored_agent_md = str(turn.get("authored_agent_md") or context.get("authored_agent_md") or "").strip()
    if authored_agent_md:
        prefix_parts.append(f"<workspace_agent_instructions>\n{authored_agent_md}\n</workspace_agent_instructions>")
    pinned_skill_map = context.get("pinned_skill_index")
    if isinstance(pinned_skill_map, dict) and lang_key in pinned_skill_map:
        skill_index = str(pinned_skill_map.get(lang_key) or "")
    else:
        skill_index = compact_skill_index_prompt(
            language, pack_id=pack_id, workspace_id=workspace_id,
            overlay_skills_fn=h.overlay_workspace_skills_fn, builtin_skill_lookup_fn=h.builtin_skill_lookup_fn, fallback_specs=h.fallback_skill_specs,
        )
        turn["pinned_skill_index_to_save"] = {**(pinned_skill_map if isinstance(pinned_skill_map, dict) else {}), lang_key: skill_index}
    if skill_index:
        prefix_parts.append(skill_index)
    if h.append_twin_prefix_parts_fn is not None:
        h.append_twin_prefix_parts_fn(prefix_parts, turn, context, language)
    instruction = "\n".join(p for p in prefix_parts if p)
    try:
        from app.ai.llm.prompts.registry import resolve_effective_prompt

        instruction = resolve_effective_prompt(
            "study_chat_system",
            instruction,
            workspace_id=workspace_id,
            session_key=getattr(row, "id", None) or turn.get("session_id"),
        )
    except Exception:
        pass

    turn_directives: dict[str, Any] = {}
    if h.append_twin_turn_directives_fn is not None:
        h.append_twin_turn_directives_fn(turn_directives, turn, context)
    if action and action != pinned_action and h.teaching_prompt_fn is not None:
        action_inst = h.teaching_prompt_fn(action, language)
        if action_inst and action_inst != teach_pinned:
            turn_directives["action_directive"] = action_inst
    is_text_only = bool(h.text_only_pattern.search(question))
    if is_text_only:
        turn_directives["text_only_request"] = localized_message("blocks.text_only", language)
    if isinstance(coach.get("secret_redacted"), dict):
        sec_info = coach["secret_redacted"]
        turn_directives["secret_redacted_notice"] = (
            "The user accidentally pasted a raw secret/token into chat; the server scrubbed it BEFORE saving "
            f"(kinds={sec_info.get('detected_kinds')}). "
            "Inform the user their raw key was automatically redacted for safety (and advise rotating if needed), "
            "and guide them to configure API keys or tokens safely in the Settings GUI (/settings)."
        )
    hd = turn.get("hybrid_decision")
    router_hint = format_router_tail_hint(hd)
    if router_hint:
        turn_directives["router_hint"] = router_hint

    agent_role = turn.get("effective_agent_role") or coach.get("agent_role")
    role_map = h.role_instructions or {}
    if agent_role in role_map:
        fence_rule = (
            "Reserve code fences for actual code only." if is_text_only
            else "Reserve code fences for actual code only (never emit study-blocks JSON; use `render_visual` instead)."
        )
        turn_directives["role_directive"] = f"{role_map[agent_role]}\nPut each table row on its own line with matching columns. {fence_rule}"
        trace["agent_role"] = agent_role
        workflow = h.normalize_workflow_fn(context.get("interview_workflow")) if h.normalize_workflow_fn else None
        if workflow and workflow["status"] != "completed":
            request_data["interview_workflow"] = {
                "status": workflow["status"], "current_step": workflow["steps"][workflow["current"]],
                "remaining_steps": workflow["steps"][workflow["current"] + 1 :],
            }
            turn_directives["workflow_pause_notice"] = "If a workflow is paused, do not move it forward. Never claim that chat text changed workflow state."
    if turn.get("session_write_mode") == "readonly":
        request_data["session_write_mode"] = "readonly"
    if web_pinned and turn.get("web_search_enabled") is False:
        turn_directives["web_search_policy"] = "Web search is currently disabled in workspace settings; do NOT call `web_search`. Answer from model knowledge, `search_knowledge`, and authorized `code_*`."
    if is_side_question_context(context):
        sq_dir = build_side_question_directive(context.get("side_question"))
        if sq_dir is not None:
            turn_directives["side_question_context"] = sq_dir
        import_staging = None
    else:
        _apply_workflow_and_eval_directives(coach=coach, context=context, turn=turn, request_data=request_data, turn_directives=turn_directives, trace=trace)
        import_staging = _apply_staging_and_exam_directives(context=context, turn=turn, coach=coach, request_data=request_data, turn_directives=turn_directives, pack_allows_code=pack_allows_code)
    proactive_diagram = bool(h.wants_teaching_diagram_fn(action, question)) if h.wants_teaching_diagram_fn else False
    if proactive_diagram:
        turn_directives["proactive_diagram"] = localized_message("blocks.proactive_tools", language)

    active_skills_list = [str(s).strip().lstrip("/").lower() for s in (coach.get("active_skills") or []) if isinstance(s, str) and s.strip()]
    if coach.get("active_skill"):
        single_sid = str(coach.get("active_skill")).strip().lstrip("/").lower()
        if single_sid and single_sid not in active_skills_list:
            active_skills_list.insert(0, single_sid)
    if h.apply_device_status_context_fn is not None:
        h.apply_device_status_context_fn(turn, request_data, turn_directives)
    source_allowed = pack_allows_code and bool((request_data.get("device_status") or {}).get("source_transfer_allowed", False))
    grill_state = turn.get("grill_state") if isinstance(turn.get("grill_state"), dict) else None
    if active_skills_list:
        non_grill_skills = [s for s in active_skills_list if s != "grill"] if (grill_state and grill_state.get("active")) else active_skills_list
        skill_parts: list[str] = []
        if grill_state and grill_state.get("active") and h.build_grill_turn_directive_fn is not None:
            skill_parts.append(h.build_grill_turn_directive_fn(
                grill_state, has_project_evidence=bool(project_id or turn.get("has_bound_project")),
                import_staging=import_staging, language=language, allow_code_tools=source_allowed and bool(turn.get("online_wss")),
            ))
            request_data["grill_state"] = {
                "target": grill_state.get("target"), "intensity": grill_state.get("intensity"),
                "rubric_pack_id": grill_state.get("rubric_pack_id"), "current_stage_index": grill_state.get("current_stage_index"),
                "round_in_stage": grill_state.get("round_in_stage"), "stalled_this_turn": grill_state.get("stalled_this_turn"),
                "project_name": grill_state.get("project_name"),
            }
            trace["grill_state"] = grill_state
        if non_grill_skills and h.build_multi_skill_directive_fn is not None:
            extra_dir = h.build_multi_skill_directive_fn(
                non_grill_skills,
                coach.get("skill_params_map") if isinstance(coach.get("skill_params_map"), dict) else None,
                coach.get("skill_params") if isinstance(coach.get("skill_params"), dict) else None,
                language, pack_id=pack_id,
            )
            if extra_dir:
                skill_parts.append(extra_dir)
        skill_dir = "\n\n".join(p for p in skill_parts if p)
        if skill_dir:
            turn_directives["active_skill_directive"] = skill_dir
            trace["active_skills"], trace["active_skill"] = active_skills_list, active_skills_list[0]
        tt_state = turn.get("tech_tutor_state")
        if isinstance(tt_state, dict) and tt_state.get("active"):
            request_data["tech_tutor_state"] = tt_state
            trace["tech_tutor_state"] = tt_state
            mloop = turn.get("study_mastery_loop")
            if "study_pane_context" not in turn_directives and isinstance(mloop, dict):
                turn_directives["tech_tutor_mastery_loop"] = mloop

    auth_folder = context.get("authorized_folder")
    if source_allowed and isinstance(auth_folder, dict) and auth_folder.get("file_count"):
        request_data["authorized_local_folder"] = {
            "folder_name": auth_folder.get("folder_name"), "file_count": auth_folder.get("file_count"),
            "sample_paths": (auth_folder.get("sample_paths") or [])[:40],
            "note": "Read-only local folder granted; inspect via `code_list_tree`, `code_search_text`, and `code_read_slices`.",
        }
    if isinstance(coach.get("context_attachments"), list) and coach["context_attachments"]:
        explicit_ctxs = coach["context_attachments"][:16]
        request_data["explicit_contexts"] = explicit_ctxs
        local_folders = [c for c in explicit_ctxs if isinstance(c, dict) and c.get("kind") == "local_folder" and (c.get("ref_id") or c.get("label"))]
        if local_folders and source_allowed:
            folder_refs = ", ".join(f"{str(c.get('label') or c.get('ref_id'))[:60]} ({str(c.get('ref_id') or '')[:140]})" for c in local_folders[:6])
            turn_directives["attached_local_folders"] = (
                f"User explicitly attached local computer folder(s): {folder_refs}. "
                "Inspect them on demand via `code_list_tree`, `code_read_skeletons`, `code_search_text`, and `code_read_slices` over Edge WSS. "
                "If the device is offline or the folder is unauthorized, report that honestly without inventing code."
            )

    nl_pid, nl_pname = turn.get("nl_bound_project_id"), turn.get("nl_bound_project_name")
    if nl_pid and nl_pname:
        turn_directives["nl_project_attribution"] = f"Project '{nl_pname}' (project_id={nl_pid}) was matched from context. Ground claims in retrieved evidence."
    ambiguous_names = turn.get("nl_ambiguous_projects") or []
    dossier_summary = turn.get("project_dossier_summary") or context.get("project_dossier_summary")
    if dossier_summary and not ambiguous_names and not turn.get("isolate_new_project_import"):
        request_data["project_dossier_summary"] = dossier_summary
        if project_id is None and turn.get("project_relevant"):
            turn_directives["project_context_cue"] = "Workspace project summary (`project_dossier_summary`) and memories are attached. Use `query_resources`/`get_resource` for extra dossier or memory evidence; never invent bound source lines."
    if ambiguous_names:
        turn_directives["project_disambiguation_gate"] = f"Multiple workspace projects ({', '.join(str(n) for n in ambiguous_names[:5])}) were mentioned, so no single repo was auto-bound. Answer neutrally or confirm target."
    if turn.get("is_project_import_turn"):
        iso_note = " Ignore unrelated existing projects in `<profile_card>` or earlier turns unless the user explicitly asks to compare." if turn.get("isolate_new_project_import") else ""
        turn_directives["project_import_mode"] = (
            "The user wants to import a project or provided a repo/profile URL or pasted experience text. "
            "Invoke `propose_resource_change(kind='project', op='import_url', params=...)` or `propose_resource_change(kind='project', op='import_text', params=...)` when source content is present, "
            "or guide them to share a URL, pasted text, or upload in `/library/projects`." + iso_note
        )
    if turn_directives:
        request_data["turn_directives"] = turn_directives

    artifact = action if action in ("diagram", "demo") and not is_text_only else None
    canonical_role = str(trace.get("agent_role") or getattr(hd, "role", None) or agent_role or "coach")
    if h.tutoring_intent_fn is not None:
        intent = h.tutoring_intent_fn(action, question, turn.get("prior"), sources, artifact, proactive_diagram, project_id, canonical_role=canonical_role)
        trace.update(
            policy_version=h.policy_version, action=action, mode=mode, project_id=project_id,
            message_ids=[m.id for m in recent], preferred_tier=intent.preferred_tier if mode == "auto" else mode,
            role=canonical_role, agent_role=canonical_role, project_turn=intent.project_turn,
            reason_codes=[code for code, _ in intent.reasons],
            reason=localized_message("route.separator").join(reason for _, reason in intent.reasons) if mode == "auto" else localized_message("route.manual"),
            evidence={"status": intent.evidence, "code_files": intent.code_files},
            required_capabilities=sorted(h.stream_capabilities), preferred_capabilities=sorted(intent.specialties), max_calls=0,
        )
        turn["intent"] = intent
    trace["diagram_intent"] = "proactive" if proactive_diagram else "explicit" if artifact == "diagram" else None
    turn.update(mode=mode, artifact=artifact, request_data=request_data, instruction=instruction, proactive_diagram=proactive_diagram)


__all__ = ["ContextDomainHooks", "compose_context_request", "render_conversation_json"]
