"""Prompt fitting with native-tool headroom guard and Prompt Inspector 2.0 debug attachment."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from typing import Any, Callable

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.harness.contracts.specs import RuntimeCapabilities
from app.ai.harness.tools import ToolsetComposer
from app.domains.study.chat.channels import _messages_tokens, fit_messages
from app.platform.i18n.core import Locale

LAYER2_PULL_TOOL_NAMES: tuple[str, ...] = (
    "describe_capabilities",
    "get_settings",
    "query_resources",
    "get_resource",
    "search_knowledge",
    "web_search",
    "code_list_tree",
    "code_read_skeletons",
    "code_read_slices",
    "code_search_text",
    "load_skill",
)


def _count_tok(text: str, *, provider: str | None = None, model: str | None = None) -> int:
    clean = str(text or "").strip()
    if not clean:
        return 0
    return int(DEFAULT_TOKEN_COUNTER.count_text(clean, provider=provider, model=model).tokens)


def _classify_turn_profile(
    *,
    route_role: str,
    route_action: str,
    panel_intent: str | None,
    active_skill: str | None,
    project_relevant: bool,
    has_explicit_attachments: bool,
) -> str:
    skill = str(active_skill or "").strip().lower()
    panel = str(panel_intent or "").strip().lower()
    action = str(route_action or "").strip().lower()
    role = str(route_role or "").strip().lower()
    if skill in ("plan", "benchmark", "jd") or panel in ("plan", "benchmark"):
        return "planning"
    if skill in ("grill", "mock", "case", "pei") or role == "interviewer" or action == "interview":
        return "interview_grill"
    if skill in ("project", "star", "sysdesign", "postmortem", "resume", "review", "repo", "mianjing") or project_relevant or role == "resume" or action in ("project", "improve"):
        return "project_deep_dive"
    if has_explicit_attachments or action in ("explain", "why", "how", "example", "simplify"):
        return "single_question"
    return "general_coaching"


def new_fit_meta() -> dict[str, object]:
    return {
        "total_available_tools": 0,
        "tools_pruned_reason": None,
        "headroom_guard_triggered": False,
        "tools_tokens_est": 0,
        "saved_tool_tokens_est": 0,
    }


def fit_candidate_with_tools(
    candidate: Any,
    system: str,
    remaining_budget: int,
    *,
    turn: dict[str, Any],
    request_data: dict[str, Any],
    question: str,
    coach: dict[str, Any],
    artifact: Any,
    proactive_diagram: bool,
    text_only_request: bool,
    language: Locale,
    use_tools: bool,
    fit_meta: dict[str, object],
    shrink_ratio: float | None = None,
    target_prompt_limit: int | None = None,
    tool_filter: Callable[[list[dict[str, Any]] | None], list[dict[str, Any]] | None] | None = None,
    tool_filter_reason: str | None = None,
    fit_messages_fn: Callable[..., Any] = fit_messages,
    messages_tokens_fn: Callable[..., int] = _messages_tokens,
):
    """Fit prompt messages and pinned constant session toolset with headroom protection."""
    del proactive_diagram
    provider = candidate.config.get("provider")
    model = candidate.config.get("model")

    def _try(active_tools):
        data = dict(request_data)
        if "earlier_excerpts" in data:
            data["earlier_excerpts"] = list(data["earlier_excerpts"])
        msgs = fit_messages_fn(
            data,
            question,
            system, candidate.context, tools=active_tools, language=language,
            provider=provider, model=model, shrink_ratio=shrink_ratio, target_prompt_limit=target_prompt_limit,
        )
        prompt_tokens = messages_tokens_fn(msgs, tools=active_tools, provider=provider, model=model)
        available = candidate.context - prompt_tokens - 64
        return msgs, min(remaining_budget, available, candidate.output_tokens), active_tools, prompt_tokens

    if use_tools:
        row = turn.get("row")
        row_ctx = getattr(row, "context", None) if row is not None else None
        sess_ctx = dict(row_ctx) if isinstance(row_ctx, dict) else {}
        online_raw = turn.get("online_devices")
        runtime = RuntimeCapabilities(
            web_search_enabled=bool(turn.get("web_search_enabled")),
            has_ephemeral_code_upload=bool(turn.get("has_ephemeral_code_upload")),
            bound_project_id=turn.get("project_id"),
            paired_devices=tuple(turn.get("paired_devices") or ()),
            online_devices=tuple(online_raw) if online_raw is not None else None,
            device_capabilities=frozenset(turn.get("device_capabilities") or ()),
            session_write_mode="readonly" if turn.get("session_write_mode") == "readonly" else "normal",
            spend_fuse_tripped=bool(turn.get("spend_fuse_tripped")),
            settings_values=dict(turn.get("settings_values") or {}),
        )
        pack_contract = turn.get("pack_contract")
        if pack_contract is None:
            from app.ai.harness.registry import get_harness_registry
            from app.ai.packs import resolve_pack_contract
            from app.domains.authoring.plugin import resolve_workspace_authored_pack_contract

            ws_id = getattr(row, "workspace_id", None) or turn.get("workspace_id")
            pack_id = str(turn.get("pack_id") or sess_ctx.get("pinned_pack_id") or "ai-engineering")
            authored_pack = resolve_workspace_authored_pack_contract(int(ws_id), pack_id) if ws_id is not None else None
            pack_contract = get_harness_registry().packs.get_exact(pack_id) or authored_pack or resolve_pack_contract(pack_id)
        raw_full_tools, fp = ToolsetComposer().pin_session_toolset(sess_ctx, runtime, pack=pack_contract)
        turn["toolset_fingerprint"] = fp
        if row is not None and isinstance(getattr(row, "context", None), dict):
            if row.context.get("toolset_fingerprint") != fp or "toolset_pinned_flags" not in row.context:
                turn["toolset_pins_to_save"] = (sess_ctx["toolset_pinned_flags"], fp)
        if tool_filter is None and text_only_request:
            from app.domains.study.chat.visual_dedup import filter_non_visual_tools
            tool_filter, tool_filter_reason = filter_non_visual_tools, "text_only_visual_suppressed"
        full_tools = tool_filter(raw_full_tools) if tool_filter is not None else raw_full_tools
        fit_meta["total_available_tools"], fit_meta["tools_pruned_reason"] = len(full_tools or []), tool_filter_reason
        msgs, allow, active_tools, _full_tok = _try(full_tools)
        probe_msg = [{"role": "user", "content": "x"}]
        probe_with = messages_tokens_fn(probe_msg, tools=full_tools, provider=provider, model=model)
        probe_without = messages_tokens_fn(probe_msg, tools=None, provider=provider, model=model)
        full_tools_tok = max(0, probe_with - probe_without)
        fit_meta["tools_tokens_est"] = full_tools_tok
        fit_meta["headroom_guard_triggered"] = False
        fit_meta["saved_tool_tokens_est"] = 0
        # Hard headroom floor: never dispatch a reply starved to ~300 output tokens by tool schemas
        safe_floor = min(remaining_budget, candidate.output_tokens, 1024)
        if allow >= safe_floor:
            return msgs, allow, active_tools
        fit_meta["headroom_guard_triggered"] = True
        fit_meta["tools_pruned_reason"] = "headroom_below_1024_dropped_tools"
        fit_meta["tools_tokens_est"] = 0
        fit_meta["saved_tool_tokens_est"] = full_tools_tok
    else:
        fit_meta["tools_tokens_est"] = 0
        fit_meta["tools_pruned_reason"] = (
            "action_disabled_tools" if turn["action"] in ("interview", "interview_question", "notes")
            else "workflow_active" if coach.get("workflow")
            else "tools_disabled"
        )
    msgs, allow, active_tools, _ = _try(None)
    return msgs, allow, active_tools


def _extract_msg_text(msg: Mapping[str, Any]) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return "" if content is None else json.dumps(content, ensure_ascii=False, default=str)


def _extract_semantic_memories_from_sources(sources: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for src in sources or []:
        if not isinstance(src, Mapping) or str(src.get("kind") or "") != "user_memory":
            continue
        raw_text = str(src.get("text") or "")
        parsed: dict[str, Any] = {}
        try:
            obj = json.loads(raw_text)
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            parsed = {}
        content = str(parsed.get("content") or raw_text).strip()
        if not content:
            continue
        out.append(
            {
                "id": parsed.get("memory_id") or src.get("id"),
                "mtype": str(parsed.get("type") or parsed.get("mtype") or "Memory"),
                "tier": str(parsed.get("tier") or "long_term"),
                "score": parsed.get("relevance_score"),
                "content": content,
                "label": str(src.get("label") or "").strip() or None,
            }
        )
    return out


def refresh_prompt_assembly_snapshot(
    trace: dict[str, Any],
    *,
    messages: list[dict[str, Any]],
    call_tools: list[dict[str, Any]] | None,
    selected: Any,
    turn: dict[str, Any],
    fit_meta: dict[str, object] | None = None,
    react_outcome: Any = None,
) -> dict[str, Any] | None:
    """Compute an honest `prompt_assembly_snapshot` directly from the real fitted wire messages & tools."""
    cfg = getattr(selected, "config", None) or {}
    provider = cfg.get("provider")
    model = cfg.get("model")

    sys_texts = [_extract_msg_text(m) for m in (messages or []) if isinstance(m, Mapping) and m.get("role") == "system"]
    full_system_raw = "\n\n".join(t for t in sys_texts if t)

    sources = turn.get("sources") if isinstance(turn.get("sources"), list) else []
    semantic_memories = _extract_semantic_memories_from_sources(sources)

    coach = turn.get("coach") if isinstance(turn.get("coach"), dict) else {}
    row = turn.get("row")
    ctx = getattr(row, "context", None) if row is not None else turn.get("context")
    ctx = ctx if isinstance(ctx, dict) else {}
    request_data = turn.get("request_data") if isinstance(turn.get("request_data"), dict) else {}
    turn_directives = request_data.get("turn_directives") if isinstance(request_data.get("turn_directives"), dict) else {}
    hd_obj = turn.get("hybrid_decision")

    active_tools_list = [t for t in (call_tools or []) if isinstance(t, Mapping)]
    active_tool_names: list[str] = []
    for t in active_tools_list:
        fn = t.get("function") if isinstance(t.get("function"), Mapping) else t
        tname = str(fn.get("name") or "").strip()
        if tname:
            active_tool_names.append(tname)
    active_tool_name_set = set(active_tool_names)
    tools_signature = json.dumps(active_tools_list, ensure_ascii=False, sort_keys=True, default=str) if active_tools_list else ""

    raw_steps = []
    if react_outcome is not None and getattr(react_outcome, "steps", None):
        raw_steps = list(react_outcome.steps)
    elif isinstance(trace.get("agent_react"), dict) and isinstance(trace["agent_react"].get("steps"), list):
        raw_steps = list(trace["agent_react"]["steps"])
    layer2_pulls: list[dict[str, Any]] = []
    for st in raw_steps[:16]:
        if isinstance(st, Mapping):
            layer2_pulls.append(
                {
                    "tool": st.get("tool") or st.get("tool_name"),
                    "status": st.get("status"),
                    "round": st.get("round"),
                    "elapsed_ms": st.get("elapsed_ms"),
                }
            )
        else:
            layer2_pulls.append(
                {
                    "tool": getattr(st, "tool_name", None),
                    "status": getattr(st, "status", None),
                    "round": getattr(st, "round_no", None),
                    "elapsed_ms": getattr(st, "elapsed_ms", None),
                }
            )

    proj_relevant = bool(
        turn.get("project_relevant")
        or turn.get("project_id") is not None
        or turn.get("nl_bound_project_id") is not None
    )
    att_list = coach.get("context_attachments")
    safe_attachments = att_list if isinstance(att_list, (list, tuple)) else ()

    system_tokens = _count_tok(full_system_raw, provider=provider, model=model)
    if not active_tools_list:
        tools_tokens = 0
    else:
        tools_tokens = int((fit_meta or {}).get("tools_tokens_est") or 0)
        if tools_tokens <= 0:
            try:
                probe_msg = [{"role": "user", "content": "x"}]
                with_tools = int(_messages_tokens(probe_msg, tools=active_tools_list, provider=provider, model=model))
                without_tools = int(_messages_tokens(probe_msg, tools=None, provider=provider, model=model))
                tools_tokens = max(0, with_tools - without_tools)
            except Exception:
                tools_tokens = 0
            if tools_tokens <= 0:
                tools_tokens = _count_tok(tools_signature, provider=provider, model=model)

    try:
        real_prompt_tokens = int(_messages_tokens(messages or [], tools=active_tools_list or None, provider=provider, model=model))
    except Exception:
        real_prompt_tokens = system_tokens + tools_tokens
    if real_prompt_tokens < system_tokens + tools_tokens:
        real_prompt_tokens = system_tokens + tools_tokens
    history_tokens = max(0, real_prompt_tokens - system_tokens - tools_tokens)

    # Layer 0 blocks derived strictly from the real system prompt and active tool schemas
    layer0_blocks: list[dict[str, Any]] = []
    if full_system_raw:
        mem_marker = "<session_memory>"
        if mem_marker in full_system_raw:
            base_part, _, mem_rest = full_system_raw.partition(mem_marker)
            mem_tok = min(system_tokens, _count_tok(mem_marker + mem_rest, provider=provider, model=model))
            base_tok = max(0, system_tokens - mem_tok)
            if base_tok > 0 or base_part.strip():
                layer0_blocks.append(
                    {
                        "kind": "base_system_prompt",
                        "label": "核心系统角色与安全契约",
                        "tokens": base_tok,
                        "cache_stable": True,
                    }
                )
            layer0_blocks.append(
                {
                    "kind": "core_identity_rules",
                    "label": "核心身份与常驻规则",
                    "tokens": mem_tok,
                    "cache_stable": True,
                }
            )
        else:
            layer0_blocks.append(
                {
                    "kind": "base_system_prompt",
                    "label": "核心系统角色与安全契约",
                    "tokens": system_tokens,
                    "cache_stable": True,
                }
            )
    if active_tools_list:
        layer0_blocks.append(
            {
                "kind": "tool_schemas",
                "label": "工具协议契约",
                "tokens": tools_tokens,
                "tool_count": len(active_tools_list),
                "cache_stable": True,
            }
        )

    # Layer 1 injected items reflecting what was actually passed in request_data / sources / directives
    layer1_injected: list[dict[str, Any]] = []
    for idx, att in enumerate(safe_attachments[:8]):
        if not isinstance(att, Mapping):
            continue
        att_text = str(att.get("content") or att.get("summary") or att.get("label") or "")
        if not att_text.strip():
            continue
        layer1_injected.append(
            {
                "kind": "explicit_context",
                "label": str(att.get("label") or att.get("kind") or f"显式上下文 #{idx + 1}"),
                "attachment_kind": str(att.get("kind") or "attachment"),
                "source_id": str(att.get("ref_id") or att.get("id") or "") or None,
                "tokens": _count_tok(att_text, provider=provider, model=model),
                "pinned": True,
            }
        )
    skill_directive = str(turn_directives.get("active_skill_directive") or "").strip()
    if skill_directive:
        layer1_injected.append(
            {
                "kind": "active_skill_directive",
                "label": f"技能指令 ({coach.get('active_skill') or 'active'})",
                "tokens": _count_tok(skill_directive, provider=provider, model=model),
                "pinned": True,
            }
        )
    pressure_dir = str(turn_directives.get("pressure_directive") or coach.get("pressure_directive") or "").strip()
    if pressure_dir:
        layer1_injected.append(
            {
                "kind": "pressure_directive",
                "label": "面试官压力档位指令",
                "tokens": _count_tok(pressure_dir, provider=provider, model=model),
                "pinned": True,
            }
        )
    for mem in semantic_memories[:8]:
        content = str(mem.get("content") or "").strip()
        if not content:
            continue
        layer1_injected.append(
            {
                "kind": "semantic_memory",
                "label": str(mem.get("mtype") or "长期记忆"),
                "mtype": str(mem.get("mtype") or "EpisodicNote"),
                "tier": str(mem.get("tier") or "long_term"),
                "score": mem.get("score"),
                "source_id": str(mem.get("id") or "") or None,
                "tokens": _count_tok(content, provider=provider, model=model),
            }
        )
    if request_data.get("project_dossier_summary"):
        dossier_txt = json.dumps(request_data["project_dossier_summary"], ensure_ascii=False, default=str)
        layer1_injected.append(
            {
                "kind": "project_dossier",
                "label": "当前项目档案摘要",
                "tokens": _count_tok(dossier_txt, provider=provider, model=model),
            }
        )
    if request_data.get("study_plan_snapshot"):
        plan_txt = json.dumps(request_data["study_plan_snapshot"], ensure_ascii=False, default=str)
        layer1_injected.append(
            {
                "kind": "study_plan_snapshot",
                "label": "学习计划快照",
                "tokens": _count_tok(plan_txt, provider=provider, model=model),
            }
        )

    # Skipped blocks derived strictly from real omitted context or pruned tools
    skipped_blocks: list[dict[str, Any]] = []
    saved_tool_tokens = int((fit_meta or {}).get("saved_tool_tokens_est") or 0)
    if saved_tool_tokens > 0:
        skipped_blocks.append(
            {
                "kind": "pruned_tools",
                "label": "受上下文余量裁剪的工具协议",
                "reason": str((fit_meta or {}).get("tools_pruned_reason") or "headroom_guard"),
                "saved_tokens": saved_tool_tokens,
            }
        )
    if ctx.get("study_plan_snapshot") and not request_data.get("study_plan_snapshot"):
        plan_saved = _count_tok(json.dumps(ctx["study_plan_snapshot"], ensure_ascii=False, default=str), provider=provider, model=model)
        if plan_saved > 0:
            skipped_blocks.append(
                {
                    "kind": "study_plan",
                    "label": "学习计划（按需通过工具拉取）",
                    "reason": "on_demand_layer2_tool",
                    "saved_tokens": plan_saved,
                }
            )
    if ctx.get("project_dossier_summary") and not request_data.get("project_dossier_summary"):
        dossier_saved = _count_tok(json.dumps(ctx["project_dossier_summary"], ensure_ascii=False, default=str), provider=provider, model=model)
        if dossier_saved > 0:
            skipped_blocks.append(
                {
                    "kind": "project_dossier",
                    "label": "项目档案摘要（本轮未绑定注入）",
                    "reason": "not_bound_this_turn",
                    "saved_tokens": dossier_saved,
                }
            )

    prefix_sha256 = hashlib.sha256(
        f"{full_system_raw}\n--TOOLS--\n{tools_signature}".encode("utf-8")
    ).hexdigest()[:16]
    route_role = str(getattr(hd_obj, "role", None) or trace.get("agent_role") or trace.get("role") or "coach")
    route_action = str(getattr(hd_obj, "action", None) or turn.get("action") or "explain")
    turn_profile = _classify_turn_profile(
        route_role=route_role,
        route_action=route_action,
        panel_intent=str(getattr(hd_obj, "panel_intent", None) or "") or None,
        active_skill=str(coach.get("active_skill") or "") or None,
        project_relevant=proj_relevant,
        has_explicit_attachments=bool(safe_attachments),
    )

    snap: dict[str, Any] = {
        "total_tokens": real_prompt_tokens,
        "prefix_cache_tokens": system_tokens + tools_tokens,
        "prefix_sha256": prefix_sha256,
        "turn_profile": turn_profile,
        "system_tokens": system_tokens,
        "tool_schemas_tokens": tools_tokens,
        "tool_schema_tokens": tools_tokens,
        "history_tokens": history_tokens,
        "active_tool_count": len(active_tools_list),
        "layer0_blocks": layer0_blocks,
        "layer1_injected": layer1_injected,
        "layer2_available_tools": [name for name in LAYER2_PULL_TOOL_NAMES if name in active_tool_name_set],
        "layer2_tool_pulls": layer2_pulls,
        "skipped_blocks": skipped_blocks,
    }
    trace["prompt_assembly_snapshot"] = snap
    return snap


def attach_prompt_debug(
    trace: dict[str, Any],
    *,
    messages: list[dict[str, Any]],
    call_tools: list[dict[str, Any]] | None,
    selected: Any,
    call: dict[str, Any],
    turn: dict[str, Any],
    allowance: int,
    fit_meta: dict[str, object],
    tools_fallback_used: bool,
    react_outcome: Any = None,
) -> None:
    """Exclude temporary source material from the prompt inspector."""
    if turn.get("has_ephemeral_code_upload"):
        trace.pop("prompt_debug", None)
        return
    try:
        refresh_prompt_assembly_snapshot(
            trace, messages=messages, call_tools=call_tools, selected=selected,
            turn=turn, fit_meta=fit_meta, react_outcome=react_outcome,
        )
    except Exception:
        pass
    try:
        from app.domains.study.chat.prompt_debug import build_prompt_debug_payload

        trace["prompt_debug"] = build_prompt_debug_payload(
            messages=messages,
            active_tools=call_tools,
            selected=selected,
            call=call,
            turn=turn,
            trace=trace,
            allowance=allowance,
            total_available_tools=int(fit_meta.get("total_available_tools") or 0),
            tools_pruned_reason=(
                "provider_rejected_tools" if tools_fallback_used else fit_meta.get("tools_pruned_reason")
            ),
            headroom_guard_triggered=bool(fit_meta.get("headroom_guard_triggered")),
            tools_tokens_est=int(fit_meta.get("tools_tokens_est") or 0),
            saved_tool_tokens_est=int(fit_meta.get("saved_tool_tokens_est") or 0),
            react_outcome=react_outcome,
        )
    except Exception:
        pass
