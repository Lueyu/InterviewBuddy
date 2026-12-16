"""伴学系统指令组装：会话级 Byte-Stable Prefix + 动态 Tail Directives（W2-B 无正交门控/零体注入）。"""
from __future__ import annotations

import json
import sys
from typing import Any

from app.domains.study.chat.channels import render_conversation
from app.domains.study.coach_contract import (
    append_twin_prefix_parts,
    append_twin_turn_directives,
    apply_device_status_context,
)
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.generation import generation_message
from app.ai.memory.short_term import (
    extract_pinned_facts_from_turns,
    load_pinned_facts,
    select_branch_checkpoint,
)


def _pkg():
    return sys.modules[__package__]


def _compact_skill_index_prompt(
    language: Locale,
    *,
    pack_id: str | None = None,
    workspace_id: int | None = None,
) -> str:
    """Return compact skill index (command + short description only, never full bodies)."""
    from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
    from app.domains.study.builtin_skills import SKILL_SPECS, get_skill_spec

    ensure_plugins_bootstrapped()
    reg = get_harness_registry()
    reg_skills = list(
        reg.skills.merged_entries(pack_id=pack_id, pack_registry=getattr(reg, "packs", None))
        if hasattr(reg.skills, "merged_entries")
        else reg.skills.all()
    )
    if workspace_id is not None:
        from app.domains.authoring.plugin import overlay_workspace_skills

        reg_skills = overlay_workspace_skills(reg_skills, int(workspace_id), pack_id=pack_id)
    is_en = language == "en"
    entries: list[tuple[str, str]] = []
    for sk in reg_skills:
        raw_cmd = (sk.command or sk.name or "").strip()
        cmd = raw_cmd if raw_cmd.startswith("/") else f"/{raw_cmd}"
        raw_desc = (sk.description or sk.title or "").strip().replace("\n", " ")
        explicit_en = str(getattr(sk, "description_en", "") or "").strip().replace("\n", " ")
        builtin_sp = None if str(getattr(sk, "plugin_id", "") or "").startswith("authored:") else get_skill_spec(sk.name)
        if is_en:
            en_fallback = explicit_en or (builtin_sp.description_en.strip().replace("\n", " ") if builtin_sp else "")
            desc = en_fallback or (f"Specialized coaching skill {cmd}." if any("\u4e00" <= c <= "\u9fff" for c in raw_desc) else raw_desc)
        elif builtin_sp is not None and raw_desc.startswith("["):
            desc = builtin_sp.description_zh.strip().replace("\n", " ")
        else:
            desc = raw_desc
        if raw_cmd and desc:
            entries.append((cmd, desc[:140]))
    if not entries:
        entries = [(sp.command, (sp.description_en if is_en else sp.description_zh).strip().replace("\n", " ")[:140]) for sp in SKILL_SPECS]
    if not entries:
        return ""
    header = "[Skill Index] Call `load_skill(name)` when specialized guidance applies:" if is_en else "[可用专项技能索引] 需要专项教学流程时调用 `load_skill(name)` 展开详细指令："
    return "\n".join([header, *[f"- {cmd}: {desc}" for cmd, desc in entries]])


def _compose_request(turn: dict[str, Any], trace: dict[str, Any], language: Locale) -> None:
    """Assemble byte-stable session system prefix + dynamic per-turn `request_data['turn_directives']`."""
    from app.ai.harness.routing import format_router_tail_hint
    from app.domains.study.blocks import TEXT_ONLY, block_prompt, wants_teaching_diagram
    from app.domains.study.interview_workflow import ROLE_INSTRUCTIONS, normalize_workflow
    from app.domains.study.teaching_strategy import teaching_prompt

    action = turn["action"]
    question = turn["question"]
    history = turn["history"]
    project_id = turn["project_id"]
    sources = turn["sources"]
    coach = turn["coach"]
    reply = turn["reply"]
    row = turn["row"]
    mode = coach.get("mode", "auto")
    from app.domains.study.authorized_folder import live_session_context

    context = live_session_context(row)
    if (
        (reply.project_id is not None and not any(m.role == "assistant" for m in history))
        or reply.project_id != context.get("project_id")
        or any(m.project_id != reply.project_id for m in history)
    ):
        context["topic"] = question

    # Branch-safe Epoch Append-Only window: never double-bill compacted turns and never shift
    # historical messages left at Round 13 (`history[:24]` sliding cliff eliminated).
    ancestor_ids = {int(m.id) for m in history if isinstance(getattr(m, "id", None), int)}
    active_ckpt = select_branch_checkpoint(context, ancestor_ids=ancestor_ids)
    covered_until = int(active_ckpt["covered_until_message_id"]) if active_ckpt else 0
    chronological = list(reversed(history))
    uncompacted = [m for m in chronological if m.id > covered_until] if covered_until > 0 else chronological
    if not uncompacted and chronological:
        uncompacted = [chronological[-1]]
    recent = uncompacted[-64:]
    request_data = json.loads(render_conversation(context, recent, sources))
    request_data["turns"] = request_data["turns"][:-1]
    existing_pinned = (
        list(active_ckpt.get("pinned_facts") or [])
        if active_ckpt is not None
        else (load_pinned_facts(context) if not context.get("context_checkpoints") and not context.get("rolling_summary") else [])
    )
    updated_pinned, _ = extract_pinned_facts_from_turns(
        [*request_data["turns"], {"id": getattr(reply, "id", None), "speaker": "user", "text": question}],
        existing_pinned,
    )
    if updated_pinned:
        request_data["pinned_facts"] = updated_pinned
    if active_ckpt is not None and active_ckpt.get("rolling_summary") is not None:
        request_data["rolling_summary"] = active_ckpt["rolling_summary"]

    # Freeze session-level core_memories on Turn 1 so mid-session core writes never bust messages[0]
    # (mid-session core deltas take effect immediately via tail `mid_session_updates`).
    if "pinned_core_memories" in context and isinstance(context.get("pinned_core_memories"), list):
        core_memories = context["pinned_core_memories"]
    else:
        core_memories = list(turn.get("core_memories") or [])
        turn["pinned_core_memories_to_save"] = core_memories
    if core_memories:
        request_data["session_memory"] = core_memories

    # Resolve session-pinned prefix toggles so `messages[0]` is 100% byte-identical across turns.
    pinned_action = context.get("pinned_prompt_action")
    if not isinstance(pinned_action, str) or not pinned_action:
        pinned_action = action
        turn["pinned_prompt_action_to_save"] = pinned_action

    from app.ai.harness.registry import get_harness_registry
    from app.ai.packs import resolve_pack_contract as _resolve_pack_contract
    from app.domains.authoring.plugin import resolve_workspace_authored_pack_contract

    workspace_id = getattr(row, "workspace_id", None) or turn.get("workspace_id")
    pack_id = str(turn.get("pack_id") or context.get("pinned_pack_id") or "ai-engineering")
    pack_contract = (
        turn.get("pack_contract")
        or get_harness_registry().packs.get_exact(pack_id)
        or (resolve_workspace_authored_pack_contract(int(workspace_id), pack_id) if workspace_id is not None else None)
        or _resolve_pack_contract(pack_id)
    )
    trace["pack_id"] = pack_id
    pack_allows_code = (
        True
        if pack_contract is None
        else (
            bool(pack_contract.ui_capabilities["repo_scan"])
            if "repo_scan" in (pack_contract.ui_capabilities or {})
            else pack_contract.allows_capability("repo_scan")
        )
    )

    pinned_flags = context.get("toolset_pinned_flags")
    if isinstance(pinned_flags, dict) and "web" in pinned_flags:
        web_pinned = bool(pinned_flags["web"])
    else:
        web_pinned = bool(turn.get("web_search_enabled"))
    has_code_pinned = pack_allows_code

    base_tools_prompt = block_prompt(
        pinned_action, "", sources, language=language,
        include_visual_tools=True, include_project_tools=has_code_pinned,
        include_web_search_tools=web_pinned, omit_fence_instructions=True,
    )
    prefix_parts = [teaching_prompt(pinned_action, language), generation_message("study_chat.context_contract", language), base_tools_prompt]
    pack_sys = (pack_contract.system_prompt_en if language == "en" else pack_contract.system_prompt_zh) if pack_contract is not None else ""
    if pack_sys and pack_sys.strip():
        prefix_parts.append(f'<domain_pack id="{pack_id}">\n{pack_sys.strip()}\n</domain_pack>')
    authored_agent_md = str(turn.get("authored_agent_md") or context.get("authored_agent_md") or "").strip()
    if authored_agent_md:
        prefix_parts.append(f"<workspace_agent_instructions>\n{authored_agent_md}\n</workspace_agent_instructions>")
    pinned_skill_map = context.get("pinned_skill_index")
    lang_key = "en" if language == "en" else "zh-CN"
    if isinstance(pinned_skill_map, dict) and lang_key in pinned_skill_map:
        skill_index = str(pinned_skill_map.get(lang_key) or "")
    else:
        skill_index = _compact_skill_index_prompt(language, pack_id=pack_id, workspace_id=workspace_id)
        turn["pinned_skill_index_to_save"] = {**(pinned_skill_map if isinstance(pinned_skill_map, dict) else {}), lang_key: skill_index}
    if skill_index:
        prefix_parts.append(skill_index)
    append_twin_prefix_parts(prefix_parts, turn, context, language)
    instruction = "\n".join(p for p in prefix_parts if p)

    try:
        from app.ai.llm.prompts.registry import resolve_effective_prompt

        instruction = resolve_effective_prompt(
            "study_chat_system",
            instruction,
            workspace_id=getattr(row, "workspace_id", None),
        )
    except Exception:
        pass

    # All per-turn/dynamic instructions go cleanly into `request_data["turn_directives"]` tail.
    turn_directives: dict[str, Any] = {}
    append_twin_turn_directives(turn_directives, turn, context)
    if action and action != pinned_action:
        action_inst = teaching_prompt(action, language)
        if action_inst and action_inst != teaching_prompt(pinned_action, language):
            turn_directives["action_directive"] = action_inst
    if TEXT_ONLY.search(question):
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
    if agent_role in ROLE_INSTRUCTIONS:
        fence_rule = (
            "Reserve code fences for actual code only."
            if TEXT_ONLY.search(question)
            else "Reserve code fences for actual code only (never emit study-blocks JSON; use `render_visual` instead)."
        )
        turn_directives["role_directive"] = (
            f"{ROLE_INSTRUCTIONS[agent_role]}\n"
            f"Put each table row on its own line with matching columns. {fence_rule}"
        )
        trace["agent_role"] = agent_role
        workflow = normalize_workflow(context.get("interview_workflow"))
        if workflow and workflow["status"] != "completed":
            request_data["interview_workflow"] = {
                "status": workflow["status"],
                "current_step": workflow["steps"][workflow["current"]],
                "remaining_steps": workflow["steps"][workflow["current"] + 1 :],
            }
            turn_directives["workflow_pause_notice"] = (
                "If a workflow is paused, do not move it forward. Never claim that chat text changed workflow state."
            )
    if turn.get("session_write_mode") == "readonly":
        request_data["session_write_mode"] = "readonly"

    scope = coach.get("workflow")
    if scope:
        workflow = context["interview_workflow"]
        stage_goals = (
            "Ask which role and experience the candidate wants to practise. Explain the six stages briefly.",
            "Ask for a concise self introduction based on the candidate's actual experience.",
            "Ask one technical question appropriate for the role and prior answer.",
            "Ask one concrete system design question appropriate for the candidate.",
            "Ask one behavioral question about a real situation and personal contribution.",
            "Ask the candidate to reflect on the interview and identify one improvement to practise.",
        )
        request_data["mock_interview_turn"] = {
            **scope,
            "stage": workflow["steps"][scope["step"]],
            "completed_steps": workflow.get("completed_steps", []),
            "skipped_steps": workflow["skipped"],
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
            wf_lines.append("Ask exactly ONE question, with brief task instructions. Do not answer it. " + stage_goals[scope["step"]])
        else:
            cs = scope.get("conditional_state") or workflow.get("conditional_state") or {}
            trace["conditional_workflow"] = {
                "mode": "mock_adaptive",
                "step": scope["step"],
                "transition": cs.get("transition", "READY_NEXT_STAGE"),
                "badge_code": cs.get("badge_code", "PASS -> ADVANCE"),
                "followup_count": cs.get("followup_count", 0),
                "hints_given": cs.get("hints_given", 0),
                "signals": cs.get("signals", {}),
            }
            if cs.get("prompt_directive"):
                wf_lines.append(str(cs["prompt_directive"]))
            else:
                wf_lines.append(
                    "The latest user message is the candidate's genuine answer. Give clear feedback citing "
                    "their words: what is supported, what is missing, and one concrete improvement. "
                    "Do not ask the next question. Tell them to use the next-stage button when ready."
                )
        turn_directives["workflow_directive"] = "\n".join(wf_lines)
    elif turn.get("project_conditional_eval") is not None:
        proj_eval = turn["project_conditional_eval"]
        proj_state = turn["project_conditional_state"]
        trace["conditional_workflow"] = {
            "mode": "project_subagent",
            "revision": proj_state["revision"],
            "transition": proj_eval.transition,
            "badge_code": proj_eval.badge_code,
            "signals": proj_eval.signals,
        }
        turn_directives["project_conditional_directive"] = proj_eval.prompt_directive

    proactive_diagram = wants_teaching_diagram(action, question)
    if proactive_diagram:
        turn_directives["proactive_diagram"] = localized_message("blocks.proactive_tools", language)

    import_staging = context.get("interview_import")
    if isinstance(import_staging, dict) and (import_staging.get("items") or []):
        staged_items = import_staging.get("items") or []
        active_idx = max(0, min(len(staged_items) - 1, int(import_staging.get("active_index", 0))))
        active_q = staged_items[active_idx]
        import_notes = [str(n) for n in (import_staging.get("interview_notes") or [])[:12] if str(n).strip()]
        just_imported = bool(import_staging.get("just_imported"))
        request_data["interview_import_staging"] = {
            "source_label": import_staging.get("source_label"),
            "parse_mode": import_staging.get("parse_mode"),
            "just_imported": just_imported,
            "interview_notes": import_notes,
            "total": len(staged_items),
            "active_question_number": active_idx + 1,
            "active_question": {
                "order_no": active_q.get("order_no", active_idx + 1),
                "title": active_q.get("title"),
                "skill_key": active_q.get("suggested_skill_key"),
                "is_duplicate": active_q.get("is_duplicate_of") is not None,
                "teach_status": active_q.get("teach_status"),
            },
            "checklist": [
                {
                    "n": it.get("order_no", i + 1),
                    "title": str(it.get("title") or "")[:120],
                    "status": it.get("teach_status", "pending"),
                    "duplicate": it.get("is_duplicate_of") is not None,
                    "selected": bool(it.get("selected_to_save")),
                }
                for i, it in enumerate(staged_items[:20])
            ],
        }
        if not import_staging.get("committed_at"):
            if just_imported:
                turn_directives["interview_import_coach"] = (
                    f"The user just imported an interview checklist ({len(staged_items)} questions) in this chat. "
                    "Present the numbered extracted questions 1..N cleanly (noting duplicates) and ask how they want to proceed. "
                    "Use `run_workflow(workflow='import', action='advance', ...)` when advancing questions or opening the commit card."
                )
            else:
                turn_directives["interview_import_coach"] = (
                    f"Active extracted checklist ({len(staged_items)} questions), focused on #{active_idx + 1}: {active_q.get('title')!r}. "
                    "Walk through ONLY this question in depth; use `render_visual(kind, spec)` when diagrams or comparisons help, "
                    "and `run_workflow(workflow='import', action='advance', ...)` when moving questions or saving to bank."
                )

    exam_review = turn.get("exam_review") if isinstance(turn.get("exam_review"), dict) else None
    if exam_review and exam_review.get("exam_id") and not coach.get("workflow"):
        rmode = str(exam_review.get("review_mode") or "direct")
        q_order = exam_review.get("order_no")
        rubric_focus = exam_review.get("rubric_criterion")
        focus_note = (
            f"Review question {q_order} of the linked exam"
            + (f" (rubric criterion: {rubric_focus})" if rubric_focus else "")
            if q_order
            else "Review the linked exam report as a whole"
        )
        mode_guidance = (
            "Use Socratic review mode: ask a targeted guiding question before revealing the full fix. "
            if rmode.lower() == "socratic"
            else ""
        )
        turn_directives["exam_review_directive"] = (
            f"{focus_note} (review_mode={rmode}). {mode_guidance}Frozen exam evidence is attached in sources; "
            "never fabricate unrecorded answers and respect `NOT_EXECUTED` boundaries; use `render_visual` when helpful."
        )

    active_skills_list: list[str] = [
        str(s).strip().lstrip("/").lower()
        for s in (coach.get("active_skills") or [])
        if isinstance(s, str) and s.strip()
    ]
    if coach.get("active_skill"):
        single_sid = str(coach.get("active_skill")).strip().lstrip("/").lower()
        if single_sid and single_sid not in active_skills_list:
            active_skills_list.insert(0, single_sid)
    apply_device_status_context(turn, request_data, turn_directives)
    source_allowed = pack_allows_code and request_data["device_status"]["source_transfer_allowed"]
    grill_state = turn.get("grill_state") if isinstance(turn.get("grill_state"), dict) else None
    if active_skills_list:
        from app.domains.study.builtin_skills import build_multi_skill_directive

        non_grill_skills = (
            [s for s in active_skills_list if s != "grill"]
            if (grill_state and grill_state.get("active"))
            else active_skills_list
        )
        skill_parts: list[str] = []
        if grill_state and grill_state.get("active"):
            from app.domains.study.grill_engine import build_grill_turn_directive

            skill_parts.append(build_grill_turn_directive(
                grill_state, has_project_evidence=bool(project_id or turn.get("has_bound_project")),
                import_staging=import_staging if isinstance(import_staging, dict) else None,
                language=language, allow_code_tools=source_allowed and bool(turn.get("online_wss")),
            ))
            request_data["grill_state"] = {
                "target": grill_state.get("target"), "intensity": grill_state.get("intensity"),
                "rubric_pack_id": grill_state.get("rubric_pack_id"), "current_stage_index": grill_state.get("current_stage_index"),
                "round_in_stage": grill_state.get("round_in_stage"), "stalled_this_turn": grill_state.get("stalled_this_turn"),
                "project_name": grill_state.get("project_name"),
            }
            trace["grill_state"] = grill_state
        if non_grill_skills:
            extra_dir = build_multi_skill_directive(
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
            trace["active_skills"] = active_skills_list
            trace["active_skill"] = active_skills_list[0]

    auth_folder = context.get("authorized_folder")
    if source_allowed and isinstance(auth_folder, dict) and auth_folder.get("file_count"):
        request_data["authorized_local_folder"] = {
            "folder_name": auth_folder.get("folder_name"),
            "file_count": auth_folder.get("file_count"),
            "sample_paths": (auth_folder.get("sample_paths") or [])[:40],
            "note": "Read-only local folder granted; inspect via `code_list_tree`, `code_search_text`, and `code_read_slices`.",
        }
    if isinstance(coach.get("context_attachments"), list) and coach["context_attachments"]:
        request_data["explicit_contexts"] = coach["context_attachments"][:16]

    nl_pid = turn.get("nl_bound_project_id")
    nl_pname = turn.get("nl_bound_project_name")
    if nl_pid and nl_pname:
        turn_directives["nl_project_attribution"] = (
            f"Project '{nl_pname}' (project_id={nl_pid}) was matched from context. Ground claims in retrieved evidence."
        )
    ambiguous_names = turn.get("nl_ambiguous_projects") or []
    dossier_summary = turn.get("project_dossier_summary") or context.get("project_dossier_summary")
    if dossier_summary and not ambiguous_names:
        request_data["project_dossier_summary"] = dossier_summary
        if project_id is None and turn.get("project_relevant"):
            turn_directives["project_context_cue"] = (
                "Workspace project summary (`project_dossier_summary`) and memories are attached. "
                "Use `query_resources`/`get_resource` for extra dossier or memory evidence; never invent bound source lines."
            )
    if ambiguous_names:
        joined = ", ".join(str(n) for n in ambiguous_names[:5])
        turn_directives["project_disambiguation_gate"] = (
            f"Multiple workspace projects ({joined}) were mentioned, so no single repo was auto-bound. Answer neutrally or confirm target."
        )
    if turn.get("is_project_import_turn"):
        turn_directives["project_import_mode"] = (
            "The user wants to import a project or provided a repo/profile URL or pasted experience text. "
            "Invoke `propose_resource_change(kind='project', op='import_url', params=...)` or `propose_resource_change(kind='project', op='import_text', params=...)` when source content is present, "
            "or guide them to share a URL, pasted text, or upload in `/library/projects`."
        )

    if turn_directives:
        request_data["turn_directives"] = turn_directives

    from app.domains.study.routing_policy import POLICY_VERSION, STREAM_CAPABILITIES, tutoring_intent

    artifact = action if action in ("diagram", "demo") and not TEXT_ONLY.search(question) else None
    canonical_role = str(
        trace.get("agent_role")
        or getattr(hd, "role", None)
        or agent_role
        or "coach"
    )
    intent = tutoring_intent(
        action,
        question,
        turn["prior"],
        sources,
        artifact,
        proactive_diagram,
        project_id,
        canonical_role=canonical_role,
    )

    trace.update(
        policy_version=POLICY_VERSION,
        action=action,
        mode=mode,
        project_id=project_id,
        message_ids=[m.id for m in recent],
        preferred_tier=intent.preferred_tier if mode == "auto" else mode,
        role=canonical_role,
        agent_role=canonical_role,
        project_turn=intent.project_turn,
        reason_codes=[code for code, _ in intent.reasons],
        reason=localized_message("route.separator").join(reason for _, reason in intent.reasons)
        if mode == "auto"
        else localized_message("route.manual"),
        evidence={"status": intent.evidence, "code_files": intent.code_files},
        required_capabilities=sorted(STREAM_CAPABILITIES),
        preferred_capabilities=sorted(intent.specialties),
        max_calls=0,
    )
    trace["diagram_intent"] = "proactive" if proactive_diagram else "explicit" if artifact == "diagram" else None
    turn.update(
        mode=mode,
        intent=intent,
        artifact=artifact,
        request_data=request_data,
        instruction=instruction,
        proactive_diagram=proactive_diagram,
    )


def resolve_turn_tool_gating(turn: dict, question: str) -> tuple[bool, bool, bool]:
    """Return `(clarification_active=False, is_grill_active, allow_native_tools)` without cue/text-only tool wipe."""
    del question
    coach = turn.get("coach") if isinstance(turn.get("coach"), dict) else {}
    active_skill_set = {
        str(s).strip().lstrip("/").lower()
        for s in [*(coach.get("active_skills") or []), coach.get("active_skill") or "", *(turn.get("active_skills") or [])]
        if str(s).strip()
    }
    is_grill_active = bool((turn.get("grill_state") or {}).get("active")) or ("grill" in active_skill_set)
    # IB-13: Pure-text / no-visual requests suppress only visual tools (`render_*`), never retrieval/code/memory tools.
    allow_native_tools = not bool(coach.get("workflow"))
    return False, is_grill_active, allow_native_tools


from app.domains.study.chat.turn_model_config import attempt_deadline, resolve_turn_llm_config  # noqa: E402,F401
