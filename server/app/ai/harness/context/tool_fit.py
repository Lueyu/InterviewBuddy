"""Prompt fitting with native-tool headroom guard and Prompt Inspector 2.0 assembly snapshot."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from app.ai.harness.context.debug_snapshot import _message_text, build_prompt_debug_payload
from app.ai.primitives.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.harness.context.tool_gating import LAYER2_PULL_TOOL_NAMES, classify_turn_profile
from app.ai.primitives.untrusted_envelope import source_json
from app.ai.harness.contracts.specs import RuntimeCapabilities
from app.platform.i18n.core import Locale
from app.platform.i18n.generation import generation_message


def messages_tokens(
    messages: list[dict[str, Any]], *, tools: Any = None, provider: str | None = None, model: str | None = None,
) -> int:
    """Count exact token budget for wire messages + optional tool schemas."""
    return int(DEFAULT_TOKEN_COUNTER.count_messages(messages, tools=tools, provider=provider, model=model).tokens)


def fit_context_messages(
    data: Mapping[str, Any], question: str, instruction: str, capacity: int, *,
    tools: Any = None, language: Locale = "zh-CN", provider: str | None = None,
    model: str | None = None, shrink_ratio: float | None = None, target_prompt_limit: int | None = None,
) -> list[dict[str, Any]]:
    """Keep Pinned Facts intact, compact older history via Rolling Summary, and fit C3 prefix cache layout."""
    tail = f"{generation_message('study_chat.current_turn', language)}\n{question}"
    material = dict(data)
    stable_session_memory = material.pop("session_memory", None)
    system_content = instruction
    if stable_session_memory:
        normalized_mem = (
            sorted(stable_session_memory, key=lambda item: (str(item.get("id", "")) if isinstance(item, dict) else str(item)))
            if isinstance(stable_session_memory, list)
            else stable_session_memory
        )
        stable_block = (
            "[Verified Global Core Memory — Honor Standing Communication Rules & User Identity; "
            "Career/Role/Schedule Background Is Optional Context Only and MUST Yield Whenever "
            "the User's Current Query Is in Another Domain or Explicitly Overrides It]\n"
            f"<session_memory>\n{source_json(normalized_mem, sort_keys=True)}\n</session_memory>"
        )
        if "\n\n" in system_content:
            head, sep, tail_lang = system_content.rpartition("\n\n")
            system_content = f"{head}\n{stable_block}{sep}{tail_lang}"
        else:
            system_content = f"{system_content}\n{stable_block}"
    inst_tokens = DEFAULT_TOKEN_COUNTER.count_text(system_content, provider=provider, model=model).tokens
    tools_tokens = messages_tokens([], tools=tools, provider=provider, model=model) if tools else 0
    from app.ai.memory.short_term import fit_c2_messages

    return fit_c2_messages(
        material, question, system_content, capacity, tools=tools, language=language,
        provider=provider, model=model, token_counter=messages_tokens,
        inst_tokens=inst_tokens, tools_tokens=tools_tokens, tail=tail,
        shrink_ratio=shrink_ratio, target_prompt_limit=target_prompt_limit,
    )


def _count_tok(text: str, *, provider: str | None = None, model: str | None = None) -> int:
    clean = str(text or "").strip()
    return int(DEFAULT_TOKEN_COUNTER.count_text(clean, provider=provider, model=model).tokens) if clean else 0


def filter_media_profiles(
    profiles: list[Any], skipped: dict[str, str], turn: Mapping[str, Any]
) -> list[Any]:
    """Require vision-capable candidates when the current turn carries ephemeral multimodal images."""
    if not turn.get("ephemeral_image_parts"):
        return profiles
    from app.ai.llm.presets import _VISION_HEURISTICS, model_capabilities_for

    compatible: list[Any] = []
    for candidate in profiles:
        cfg = getattr(candidate, "config", None)
        explicit = cfg.get("vision") if isinstance(cfg, Mapping) else None
        if isinstance(explicit, bool):
            supports = explicit
        else:
            model_name = str((cfg or {}).get("model") or "").strip().lower() if isinstance(cfg, Mapping) else ""
            supports = bool(model_name) and (
                model_capabilities_for(model_name)["vision"]
                or any(pat in model_name for pat in _VISION_HEURISTICS)
            )
        if supports:
            compatible.append(candidate)
        else:
            skipped[candidate.tier] = "capability"
    return compatible


def _attach_multimodal_images(
    msgs: list[dict[str, Any]], image_parts: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Attach ephemeral `image_url` parts to the final user message without mutating caller lists."""
    if not image_parts or not msgs:
        return msgs
    out = [dict(m) for m in msgs]
    for idx in range(len(out) - 1, -1, -1):
        if out[idx].get("role") != "user":
            continue
        raw_content = out[idx].get("content")
        if isinstance(raw_content, list):
            parts = [dict(p) if isinstance(p, Mapping) else p for p in raw_content]
            if not any(isinstance(p, Mapping) and p.get("type") == "image_url" for p in parts):
                parts.extend(dict(p) for p in image_parts[:10])
            out[idx] = {**out[idx], "content": parts}
        else:
            text_val = str(raw_content or "")
            out[idx] = {
                **out[idx],
                "content": [{"type": "text", "text": text_val}, *(dict(p) for p in image_parts[:10])],
            }
        break
    return out


_LEDGER_MAX_OUTPUT_TOKENS = 32000


def effective_candidate_output_limit(candidate: Any) -> int:
    """Resolve safe per-call output ceiling honoring model `output_limit` and 32K ledger cap."""
    base_limit = min(int(getattr(candidate, "output_tokens", _LEDGER_MAX_OUTPUT_TOKENS)), _LEDGER_MAX_OUTPUT_TOKENS)
    cfg = getattr(candidate, "config", None)
    raw_model_limit = cfg.get("output_limit") if isinstance(cfg, Mapping) else None
    if isinstance(raw_model_limit, int) and not isinstance(raw_model_limit, bool) and raw_model_limit > 0:
        return min(int(raw_model_limit), base_limit)
    return base_limit


def fit_candidate_with_tools(
    candidate: Any, system: str, remaining_budget: int, *,
    turn: dict[str, Any], request_data: dict[str, Any], question: str, coach: dict[str, Any],
    artifact: Any, proactive_diagram: bool, text_only_request: bool, language: Locale,
    use_tools: bool, fit_meta: dict[str, object], shrink_ratio: float | None = None,
    target_prompt_limit: int | None = None,
    tool_filter: Callable[[list[dict[str, Any]] | None], list[dict[str, Any]] | None] | None = None,
    tool_filter_reason: str | None = None,
    fit_messages_fn: Callable[..., Any] | None = None,
    messages_tokens_fn: Callable[..., int] | None = None,
    resolve_authored_pack_fn: Callable[[int, str], Any] | None = None,
):
    """Fit prompt messages and pinned constant session toolset with headroom protection."""
    del proactive_diagram
    fit_fn, tok_fn = fit_messages_fn or fit_context_messages, messages_tokens_fn or messages_tokens
    provider, model = candidate.config.get("provider"), candidate.config.get("model")
    effective_cand_output = effective_candidate_output_limit(candidate)
    raw_ephemeral_images = turn.get("ephemeral_image_parts")
    ephemeral_images = [dict(p) for p in raw_ephemeral_images if isinstance(p, Mapping)] if isinstance(raw_ephemeral_images, list) else []

    def _try(active_tools):
        data = dict(request_data)
        if "earlier_excerpts" in data:
            data["earlier_excerpts"] = list(data["earlier_excerpts"])
        msgs = fit_fn(
            data, question, system, candidate.context, tools=active_tools, language=language,
            provider=provider, model=model, shrink_ratio=shrink_ratio, target_prompt_limit=target_prompt_limit,
        )
        if ephemeral_images:
            msgs = _attach_multimodal_images(msgs, ephemeral_images)
        prompt_tokens = tok_fn(msgs, tools=active_tools, provider=provider, model=model)
        return msgs, min(remaining_budget, candidate.context - prompt_tokens - 64, effective_cand_output), active_tools, prompt_tokens

    if use_tools:
        from app.ai.harness.tools.toolset import ToolsetComposer

        row = turn.get("row")
        row_ctx = getattr(row, "context", None) if row is not None else None
        sess_ctx = dict(row_ctx) if isinstance(row_ctx, dict) else {}
        online_raw = turn.get("online_devices")
        runtime = RuntimeCapabilities(
            web_search_enabled=bool(turn.get("web_search_toolset_available", turn.get("web_search_enabled"))),
            has_ephemeral_code_upload=bool(turn.get("has_ephemeral_code_upload")),
            bound_project_id=turn.get("project_id"),
            paired_devices=tuple(turn.get("paired_devices") or ()),
            online_devices=tuple(online_raw) if online_raw is not None else None,
            device_capabilities=frozenset(turn.get("device_capabilities") or ()),
            session_write_mode="readonly" if turn.get("session_write_mode") == "readonly" else "normal",
            spend_fuse_tripped=bool(turn.get("spend_fuse_tripped")),
            cloud_source_transfer_enabled=bool(turn.get("cloud_source_transfer_enabled")),
            settings_values=dict(turn.get("settings_values") or {}),
        )
        pack_contract = turn.get("pack_contract")
        if pack_contract is None:
            from app.ai.harness.registry import get_harness_registry
            from app.ai.packs import resolve_effective_pack_contract, resolve_pack_contract

            ws_id = getattr(row, "workspace_id", None) or turn.get("workspace_id")
            pack_id = str(turn.get("pack_id") or sess_ctx.get("pinned_pack_id") or "ai-engineering")
            authored_pack = resolve_authored_pack_fn(int(ws_id), pack_id) if (resolve_authored_pack_fn and ws_id is not None) else None
            pack_contract = (
                resolve_effective_pack_contract(pack_id, workspace_id=int(ws_id) if ws_id is not None else None)
                or authored_pack
                or get_harness_registry().packs.get_exact(pack_id)
                or resolve_pack_contract(pack_id)
            )
        raw_full_tools, fp = ToolsetComposer().pin_session_toolset(sess_ctx, runtime, pack=pack_contract)
        turn["toolset_fingerprint"] = fp
        if row is not None and isinstance(getattr(row, "context", None), dict):
            if row.context.get("toolset_fingerprint") != fp or "toolset_pinned_flags" not in row.context:
                turn["toolset_pins_to_save"] = (sess_ctx["toolset_pinned_flags"], fp)
        full_tools = tool_filter(raw_full_tools) if tool_filter is not None else raw_full_tools
        fit_meta["total_available_tools"], fit_meta["tools_pruned_reason"] = len(full_tools or []), tool_filter_reason
        msgs, allow, active_tools, _full_tok = _try(full_tools)
        probe_msg = [{"role": "user", "content": "x"}]
        full_tools_tok = max(0, tok_fn(probe_msg, tools=full_tools, provider=provider, model=model) - tok_fn(probe_msg, tools=None, provider=provider, model=model))
        fit_meta.update(tools_tokens_est=full_tools_tok, headroom_guard_triggered=False, saved_tool_tokens_est=0)
        if allow >= min(remaining_budget, effective_cand_output, 1024):
            return msgs, allow, active_tools
        fit_meta.update(headroom_guard_triggered=True, tools_pruned_reason="headroom_below_1024_dropped_tools", tools_tokens_est=0, saved_tool_tokens_est=full_tools_tok)
    else:
        fit_meta["tools_tokens_est"] = 0
        fit_meta["tools_pruned_reason"] = (
            "action_disabled_tools" if turn["action"] in ("interview", "interview_question", "notes")
            else "workflow_active" if coach.get("workflow") else "tools_disabled"
        )
    msgs, allow, active_tools, _ = _try(None)
    return msgs, allow, active_tools


def _extract_semantic_memories_from_sources(sources: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for src in sources or []:
        if not isinstance(src, Mapping) or str(src.get("kind") or "") != "user_memory":
            continue
        raw_text, parsed = str(src.get("text") or ""), {}
        try:
            obj = json.loads(raw_text)
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            parsed = {}
        content = str(parsed.get("content") or raw_text).strip()
        if content:
            out.append({
                "id": parsed.get("memory_id") or src.get("id"),
                "mtype": str(parsed.get("type") or parsed.get("mtype") or "Memory"),
                "tier": str(parsed.get("tier") or "long_term"),
                "score": parsed.get("relevance_score"),
                "content": content,
                "label": str(src.get("label") or "").strip() or None,
            })
    return out


def _collect_layer0_and_layer1_blocks(
    *,
    full_system_raw: str, system_tokens: int, tools_tokens: int, active_tools_list: list[Mapping[str, Any]],
    safe_attachments: Any, turn_directives: dict[str, Any], coach: dict[str, Any],
    semantic_memories: list[dict[str, Any]], request_data: dict[str, Any], ctx: dict[str, Any],
    fit_meta: dict[str, object] | None, provider: str | None, model: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    layer0: list[dict[str, Any]] = []
    if full_system_raw:
        mem_marker = "<session_memory>"
        if mem_marker in full_system_raw:
            base_part, _, mem_rest = full_system_raw.partition(mem_marker)
            mem_tok = min(system_tokens, _count_tok(mem_marker + mem_rest, provider=provider, model=model))
            base_tok = max(0, system_tokens - mem_tok)
            if base_tok > 0 or base_part.strip():
                layer0.append({"kind": "base_system_prompt", "label": "核心系统角色与安全契约", "tokens": base_tok, "cache_stable": True})
            layer0.append({"kind": "core_identity_rules", "label": "核心身份与常驻规则", "tokens": mem_tok, "cache_stable": True})
        else:
            layer0.append({"kind": "base_system_prompt", "label": "核心系统角色与安全契约", "tokens": system_tokens, "cache_stable": True})
    if active_tools_list:
        layer0.append({"kind": "tool_schemas", "label": "工具协议契约", "tokens": tools_tokens, "tool_count": len(active_tools_list), "cache_stable": True})

    layer1: list[dict[str, Any]] = []
    for idx, att in enumerate(safe_attachments[:8]):
        if not isinstance(att, Mapping):
            continue
        att_text = str(att.get("content") or att.get("summary") or att.get("label") or "")
        if att_text.strip():
            layer1.append({
                "kind": "explicit_context", "label": str(att.get("label") or att.get("kind") or f"显式上下文 #{idx + 1}"),
                "attachment_kind": str(att.get("kind") or "attachment"), "source_id": str(att.get("ref_id") or att.get("id") or "") or None,
                "tokens": _count_tok(att_text, provider=provider, model=model), "pinned": True,
            })
    skill_dir = str(turn_directives.get("active_skill_directive") or "").strip()
    if skill_dir:
        layer1.append({"kind": "active_skill_directive", "label": f"技能指令 ({coach.get('active_skill') or 'active'})", "tokens": _count_tok(skill_dir, provider=provider, model=model), "pinned": True})
    pressure_dir = str(turn_directives.get("pressure_directive") or coach.get("pressure_directive") or "").strip()
    if pressure_dir:
        layer1.append({"kind": "pressure_directive", "label": "面试官压力档位指令", "tokens": _count_tok(pressure_dir, provider=provider, model=model), "pinned": True})
    for mem in semantic_memories[:8]:
        content = str(mem.get("content") or "").strip()
        if content:
            layer1.append({
                "kind": "semantic_memory", "label": str(mem.get("mtype") or "长期记忆"), "mtype": str(mem.get("mtype") or "EpisodicNote"),
                "tier": str(mem.get("tier") or "long_term"), "score": mem.get("score"), "source_id": str(mem.get("id") or "") or None,
                "tokens": _count_tok(content, provider=provider, model=model),
            })
    if request_data.get("project_dossier_summary"):
        layer1.append({"kind": "project_dossier", "label": "当前项目档案摘要", "tokens": _count_tok(json.dumps(request_data["project_dossier_summary"], ensure_ascii=False, default=str), provider=provider, model=model)})
    if request_data.get("study_plan_snapshot"):
        layer1.append({"kind": "study_plan_snapshot", "label": "学习计划快照", "tokens": _count_tok(json.dumps(request_data["study_plan_snapshot"], ensure_ascii=False, default=str), provider=provider, model=model)})

    skipped: list[dict[str, Any]] = []
    saved_tool_tokens = int((fit_meta or {}).get("saved_tool_tokens_est") or 0)
    if saved_tool_tokens > 0:
        skipped.append({"kind": "pruned_tools", "label": "受上下文余量裁剪的工具协议", "reason": str((fit_meta or {}).get("tools_pruned_reason") or "headroom_guard"), "saved_tokens": saved_tool_tokens})
    if ctx.get("study_plan_snapshot") and not request_data.get("study_plan_snapshot"):
        plan_saved = _count_tok(json.dumps(ctx["study_plan_snapshot"], ensure_ascii=False, default=str), provider=provider, model=model)
        if plan_saved > 0:
            skipped.append({"kind": "study_plan", "label": "学习计划（按需通过工具拉取）", "reason": "on_demand_layer2_tool", "saved_tokens": plan_saved})
    if ctx.get("project_dossier_summary") and not request_data.get("project_dossier_summary"):
        dossier_saved = _count_tok(json.dumps(ctx["project_dossier_summary"], ensure_ascii=False, default=str), provider=provider, model=model)
        if dossier_saved > 0:
            skipped.append({"kind": "project_dossier", "label": "项目档案摘要（本轮未绑定注入）", "reason": "not_bound_this_turn", "saved_tokens": dossier_saved})
    return layer0, layer1, skipped


def refresh_prompt_assembly_snapshot(
    trace: dict[str, Any], *, messages: list[dict[str, Any]], call_tools: list[dict[str, Any]] | None,
    selected: Any, turn: dict[str, Any], fit_meta: dict[str, object] | None = None,
    react_outcome: Any = None, messages_tokens_fn: Callable[..., int] | None = None,
) -> dict[str, Any] | None:
    """Compute an honest `prompt_assembly_snapshot` directly from the real fitted wire messages & tools."""
    tok_fn = messages_tokens_fn or messages_tokens
    cfg = getattr(selected, "config", None) or {}
    provider, model = cfg.get("provider"), cfg.get("model")

    sys_texts = [_message_text(dict(m)) for m in (messages or []) if isinstance(m, Mapping) and m.get("role") == "system"]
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
    active_tool_names = [
        str((t.get("function") if isinstance(t.get("function"), Mapping) else t).get("name") or "").strip()
        for t in active_tools_list
    ]
    active_tool_names = [n for n in active_tool_names if n]
    active_tool_name_set = set(active_tool_names)
    tools_signature = json.dumps(active_tools_list, ensure_ascii=False, sort_keys=True, default=str) if active_tools_list else ""

    raw_steps = (
        list(react_outcome.steps) if (react_outcome is not None and getattr(react_outcome, "steps", None))
        else (list(trace["agent_react"]["steps"]) if isinstance(trace.get("agent_react"), dict) and isinstance(trace["agent_react"].get("steps"), list) else [])
    )
    layer2_pulls = [
        {"tool": st.get("tool") or st.get("tool_name"), "status": st.get("status"), "round": st.get("round"), "elapsed_ms": st.get("elapsed_ms")}
        if isinstance(st, Mapping)
        else {"tool": getattr(st, "tool_name", None), "status": getattr(st, "status", None), "round": getattr(st, "round_no", None), "elapsed_ms": getattr(st, "elapsed_ms", None)}
        for st in raw_steps[:16]
    ]

    proj_relevant = bool(turn.get("project_relevant") or turn.get("project_id") is not None or turn.get("nl_bound_project_id") is not None)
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
                tools_tokens = max(0, int(tok_fn(probe_msg, tools=active_tools_list, provider=provider, model=model)) - int(tok_fn(probe_msg, tools=None, provider=provider, model=model)))
            except Exception:
                tools_tokens = 0
            if tools_tokens <= 0:
                tools_tokens = _count_tok(tools_signature, provider=provider, model=model)

    try:
        real_prompt_tokens = int(tok_fn(messages or [], tools=active_tools_list or None, provider=provider, model=model))
    except Exception:
        real_prompt_tokens = system_tokens + tools_tokens
    real_prompt_tokens = max(real_prompt_tokens, system_tokens + tools_tokens)
    history_tokens = max(0, real_prompt_tokens - system_tokens - tools_tokens)

    layer0_blocks, layer1_injected, skipped_blocks = _collect_layer0_and_layer1_blocks(
        full_system_raw=full_system_raw, system_tokens=system_tokens, tools_tokens=tools_tokens,
        active_tools_list=active_tools_list, safe_attachments=safe_attachments,
        turn_directives=turn_directives, coach=coach, semantic_memories=semantic_memories,
        request_data=request_data, ctx=ctx, fit_meta=fit_meta, provider=provider, model=model,
    )
    prefix_sha256 = hashlib.sha256(f"{full_system_raw}\n--TOOLS--\n{tools_signature}".encode("utf-8")).hexdigest()[:16]
    turn_profile = classify_turn_profile(
        route_role=str(getattr(hd_obj, "role", None) or trace.get("agent_role") or trace.get("role") or "coach"),
        route_action=str(getattr(hd_obj, "action", None) or turn.get("action") or "explain"),
        panel_intent=str(getattr(hd_obj, "panel_intent", None) or "") or None,
        active_skill=str(coach.get("active_skill") or "") or None,
        project_relevant=proj_relevant, has_explicit_attachments=bool(safe_attachments),
    )
    snap: dict[str, Any] = {
        "total_tokens": real_prompt_tokens, "prefix_cache_tokens": system_tokens + tools_tokens,
        "prefix_sha256": prefix_sha256, "turn_profile": turn_profile, "system_tokens": system_tokens,
        "tool_schemas_tokens": tools_tokens, "tool_schema_tokens": tools_tokens, "history_tokens": history_tokens,
        "active_tool_count": len(active_tools_list), "layer0_blocks": layer0_blocks, "layer1_injected": layer1_injected,
        "layer2_available_tools": [name for name in LAYER2_PULL_TOOL_NAMES if name in active_tool_name_set],
        "layer2_tool_pulls": layer2_pulls, "skipped_blocks": skipped_blocks,
    }
    trace["prompt_assembly_snapshot"] = snap
    return snap


def attach_prompt_debug(
    trace: dict[str, Any], *, messages: list[dict[str, Any]], call_tools: list[dict[str, Any]] | None,
    selected: Any, call: dict[str, Any], turn: dict[str, Any], allowance: int, fit_meta: dict[str, object],
    tools_fallback_used: bool, react_outcome: Any = None,
    messages_tokens_fn: Callable[..., int] | None = None,
    build_debug_payload_fn: Callable[..., dict[str, Any]] | None = None,
) -> None:
    """Exclude temporary source material from the prompt inspector."""
    if turn.get("has_ephemeral_code_upload"):
        trace.pop("prompt_debug", None)
        return
    try:
        refresh_prompt_assembly_snapshot(
            trace, messages=messages, call_tools=call_tools, selected=selected,
            turn=turn, fit_meta=fit_meta, react_outcome=react_outcome, messages_tokens_fn=messages_tokens_fn,
        )
    except Exception:
        pass
    try:
        builder = build_debug_payload_fn or build_prompt_debug_payload
        trace["prompt_debug"] = builder(
            messages=messages, active_tools=call_tools, selected=selected, call=call, turn=turn, trace=trace,
            allowance=allowance, total_available_tools=int(fit_meta.get("total_available_tools") or 0),
            tools_pruned_reason=("provider_rejected_tools" if tools_fallback_used else fit_meta.get("tools_pruned_reason")),
            headroom_guard_triggered=bool(fit_meta.get("headroom_guard_triggered")),
            tools_tokens_est=int(fit_meta.get("tools_tokens_est") or 0),
            saved_tool_tokens_est=int(fit_meta.get("saved_tool_tokens_est") or 0),
            react_outcome=react_outcome,
        )
    except Exception:
        pass


__all__ = ["attach_prompt_debug", "effective_candidate_output_limit", "filter_media_profiles", "fit_candidate_with_tools", "fit_context_messages", "messages_tokens", "refresh_prompt_assembly_snapshot"]
