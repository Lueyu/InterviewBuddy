"""Developer/Owner real LLM prompt debug snapshot builder (Pack 2 · Prompt Inspector 2.0).

Captures the ACTUAL messages, tool schemas, token breakdown, headroom/pruning decisions,
memory retrieval hits/filters, and ReAct tool trajectory dispatched to the LLM — strictly
redacted and hard-capped to <= 120 KB UTF-8 JSON. Never exposed to standard/demo users.
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER

PROMPT_DEBUG_VERSION = "prompt_debug_v2"
MAX_PROMPT_DEBUG_BYTES = 122_880  # 120 KiB hard ceiling

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{12,}"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(
            r"(?i)((?:api_key|api_token|secret_key|password|access_token|refresh_token|authorization)\s*[:=]\s*[\"']?)([^\"'\s,;}\]]{6,})"
        ),
        r"\1[REDACTED]",
    ),
)


def redact_prompt_debug_text(text: str | None) -> str:
    if not text:
        return ""
    out = str(text)
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _toolset_fingerprint(active_tools_list: list[dict[str, Any]]) -> str:
    from app.ai.harness.tools.toolset import ToolsetComposer

    return ToolsetComposer.toolset_fingerprint(active_tools_list)


def _count_tokens(text: str, *, provider: str | None = None, model: str | None = None) -> int:
    if not text:
        return 0
    return int(DEFAULT_TOKEN_COUNTER.count_text(text, provider=provider, model=model).tokens)


def _message_text(msg: dict[str, Any]) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                if isinstance(part.get("text"), str):
                    parts.append(part["text"])
                elif part.get("type") == "image_url":
                    parts.append("[image]")
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return "" if content is None else json.dumps(content, ensure_ascii=False, default=str)


def _extract_memory_items(turn: dict[str, Any], sources: list[dict[str, Any]]) -> dict[str, Any]:
    injected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for m in turn.get("core_memories") or []:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("memory_id") or m.get("id") or "")
        if mid and mid in seen_ids:
            continue
        if mid:
            seen_ids.add(mid)
        injected.append({
            "memory_id": m.get("memory_id") or m.get("id"),
            "mtype": str(m.get("mtype") or m.get("type") or "Memory"),
            "tier": str(m.get("tier") or "core"),
            "score": m.get("relevance_score") if isinstance(m.get("relevance_score"), (int, float)) else None,
            "content": redact_prompt_debug_text(str(m.get("content") or ""))[:320],
            "provenance": str(m.get("provenance") or "user_statement"),
        })
    for s in sources or []:
        if not isinstance(s, dict) or str(s.get("kind") or "") != "user_memory":
            continue
        raw_text = str(s.get("text") or "")
        parsed: dict[str, Any] = {}
        try:
            obj = json.loads(raw_text)
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            parsed = {}
        mid = str(parsed.get("memory_id") or s.get("id") or "")
        if mid and mid in seen_ids:
            continue
        if mid:
            seen_ids.add(mid)
        score = parsed.get("relevance_score")
        injected.append({
            "memory_id": parsed.get("memory_id") or s.get("id"),
            "mtype": str(parsed.get("type") or parsed.get("mtype") or "Memory"),
            "tier": str(parsed.get("tier") or "long_term"),
            "score": round(float(score), 4) if isinstance(score, (int, float)) else None,
            "content": redact_prompt_debug_text(str(parsed.get("content") or raw_text))[:320],
            "provenance": str(parsed.get("provenance") or s.get("provenance") or "user_statement"),
        })
    retrieval_meta = turn.get("memory_retrieval_meta") if isinstance(turn.get("memory_retrieval_meta"), dict) else {}
    filtered_samples = [
        {
            "memory_id": item.get("memory_id"),
            "mtype": str(item.get("mtype") or "Memory"),
            "score": round(float(item["score"]), 4) if isinstance(item.get("score"), (int, float)) else None,
            "reason": str(item.get("reason") or "below_threshold"),
            "content": redact_prompt_debug_text(str(item.get("content") or ""))[:160],
        }
        for item in (retrieval_meta.get("filtered_samples") or [])[:12]
        if isinstance(item, dict)
    ]
    return {
        "injected_count": len(injected),
        "injected": injected[:16],
        "filtered_out_count": int(retrieval_meta.get("filtered_out_count") or 0),
        "filtered_threshold": retrieval_meta.get("threshold"),
        "filtered_samples": filtered_samples,
    }


def _extract_react_steps(trace: dict[str, Any], react_outcome: Any) -> list[dict[str, Any]]:
    raw_trace = trace.get("agent_react") if isinstance(trace.get("agent_react"), dict) else {}
    if not raw_trace and isinstance(trace.get("react_loop"), dict):
        raw_trace = trace["react_loop"]
    raw_steps = raw_trace.get("steps") if isinstance(raw_trace.get("steps"), list) else []
    if not raw_steps and react_outcome is not None:
        raw_steps = getattr(react_outcome, "steps", None) or []
    out: list[dict[str, Any]] = []
    for idx, st in enumerate(raw_steps[:16]):
        if isinstance(st, dict):
            tool_name = str(st.get("tool") or st.get("tool_name") or st.get("name") or "tool")
            status = str(st.get("status") or ("ok" if st.get("ok", True) else "error"))
            dur = st.get("duration_ms") if st.get("duration_ms") is not None else st.get("elapsed_ms")
            args_p = st.get("args_preview") or st.get("arguments_preview") or st.get("arguments") or ""
            res_p = st.get("result_preview") or st.get("summary") or st.get("error_code") or ""
            step_no = int(st.get("step") or st.get("round") or idx + 1)
        elif hasattr(st, "tool_name"):
            tool_name = str(getattr(st, "tool_name", "tool") or "tool")
            status = str(getattr(st, "status", "ok") or "ok")
            dur = getattr(st, "elapsed_ms", None)
            args_p = getattr(st, "arguments_preview", "") or ""
            res_p = getattr(st, "result_preview", "") or getattr(st, "error_code", "") or ""
            step_no = int(getattr(st, "round_no", idx + 1) or idx + 1)
        else:
            continue
        out.append({
            "step": step_no,
            "tool_name": tool_name,
            "status": status,
            "duration_ms": dur,
            "args_preview": redact_prompt_debug_text(str(args_p))[:220],
            "result_preview": redact_prompt_debug_text(str(res_p))[:260],
        })
    return out


def _enforce_byte_cap(payload: dict[str, Any], max_bytes: int = MAX_PROMPT_DEBUG_BYTES) -> dict[str, Any]:
    def _size(obj: dict[str, Any]) -> int:
        return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    size = _size(payload)
    if size <= max_bytes:
        payload["payload_bytes"] = size
        payload["budget_bytes"] = max_bytes
        payload["truncated"] = False
        return payload

    payload["truncated"] = True
    for m in payload.get("raw_messages") or []:
        if isinstance(m, dict) and isinstance(m.get("content"), str) and len(m["content"]) > 600:
            m["content"] = m["content"][:600] + "\n…[truncated]"
            m["truncated"] = True
    if _size(payload) > max_bytes and isinstance(payload.get("raw_messages"), list):
        payload["raw_messages"] = payload["raw_messages"][:6]
        for m in payload["raw_messages"]:
            if isinstance(m, dict) and isinstance(m.get("content"), str) and len(m["content"]) > 300:
                m["content"] = m["content"][:300] + "…"

    sys_obj = payload.get("system_prompt")
    if _size(payload) > max_bytes and isinstance(sys_obj, dict) and isinstance(sys_obj.get("text"), str):
        for cap in (8000, 4000, 1500):
            if _size(payload) <= max_bytes:
                break
            if len(sys_obj["text"]) > cap:
                sys_obj["text"] = sys_obj["text"][:cap] + "\n…[truncated to fit 120KB budget]"
                sys_obj["truncated"] = True

    if _size(payload) > max_bytes:
        payload["raw_messages"] = []
    if _size(payload) > max_bytes and isinstance(payload.get("attachments"), list):
        payload["attachments"] = payload["attachments"][:5]
        for a in payload["attachments"]:
            if isinstance(a, dict) and isinstance(a.get("preview"), str):
                a["preview"] = a["preview"][:120]
    if _size(payload) > max_bytes and isinstance(payload.get("tools"), dict):
        payload["tools"]["schemas_preview"] = (payload["tools"].get("schemas_preview") or [])[:8]

    payload["payload_bytes"] = _size(payload)
    payload["budget_bytes"] = max_bytes
    return payload


def build_prompt_debug_payload(
    *,
    messages: list[dict[str, Any]],
    active_tools: list[dict[str, Any]] | None,
    selected: Any,
    call: dict[str, Any],
    turn: dict[str, Any],
    trace: dict[str, Any],
    allowance: int,
    total_available_tools: int = 0,
    tools_pruned_reason: str | None = None,
    headroom_guard_triggered: bool = False,
    tools_tokens_est: int = 0,
    saved_tool_tokens_est: int = 0,
    react_outcome: Any = None,
) -> dict[str, Any]:
    """Assemble the real, redacted, <=120KB Prompt Inspector 2.0 payload."""
    cfg = getattr(selected, "config", None) or {}
    provider, model = cfg.get("provider"), cfg.get("model")
    context_window = int(getattr(selected, "context", 0) or 0)

    sys_texts: list[str] = []
    non_sys_msgs: list[dict[str, Any]] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role, txt = str(m.get("role") or ""), _message_text(m)
        if role == "system":
            sys_texts.append(txt)
        else:
            non_sys_msgs.append({"role": role, "text": txt})

    full_system_raw = "\n\n".join(sys_texts)
    full_system_redacted = redact_prompt_debug_text(full_system_raw)
    system_tokens = _count_tokens(full_system_raw, provider=provider, model=model)

    request_data = turn.get("request_data") if isinstance(turn.get("request_data"), dict) else {}
    sources = turn.get("sources") if isinstance(turn.get("sources"), list) else []

    mem_blob_parts: list[str] = []
    if request_data.get("session_memory"):
        mem_blob_parts.append(json.dumps(request_data["session_memory"], ensure_ascii=False, default=str))
    for s in sources:
        if isinstance(s, dict) and str(s.get("kind") or "") == "user_memory":
            mem_blob_parts.append(str(s.get("text") or ""))
    memory_tokens = _count_tokens("\n".join(mem_blob_parts), provider=provider, model=model)

    attachments_list: list[dict[str, Any]] = []
    att_tokens = 0
    for s in sources:
        if not isinstance(s, dict) or str(s.get("kind") or "") == "user_memory":
            continue
        stxt = str(s.get("text") or "")
        stok = _count_tokens(stxt, provider=provider, model=model)
        att_tokens += stok
        attachments_list.append({
            "kind": str(s.get("kind") or "source"),
            "label": str(s.get("label") or s.get("kind") or "source")[:120],
            "chars": len(stxt),
            "tokens": stok,
            "preview": redact_prompt_debug_text(stxt)[:240],
        })
    for ec in (request_data.get("explicit_contexts") or [])[:10]:
        if isinstance(ec, dict):
            ec_str = json.dumps(ec, ensure_ascii=False, default=str)
            ec_tok = _count_tokens(ec_str, provider=provider, model=model)
            att_tokens += ec_tok
            attachments_list.append({
                "kind": str(ec.get("type") or "attachment"),
                "label": str(ec.get("name") or ec.get("label") or "附件上下文")[:120],
                "chars": len(ec_str),
                "tokens": ec_tok,
                "preview": redact_prompt_debug_text(str(ec.get("content_preview") or ec_str))[:240],
            })

    active_tools_list = [t for t in (active_tools or []) if isinstance(t, dict)]
    if not active_tools_list:
        tools_tokens = 0
    else:
        if tools_tokens_est <= 0:
            tools_tokens_est = _count_tokens(
                json.dumps(active_tools_list, ensure_ascii=False), provider=provider, model=model,
            )
        tools_tokens = max(0, int(tools_tokens_est))

    raw_non_sys_tokens = sum(_count_tokens(m["text"], provider=provider, model=model) for m in non_sys_msgs)
    history_tokens = max(0, raw_non_sys_tokens - memory_tokens - att_tokens)
    est_total = system_tokens + memory_tokens + history_tokens + tools_tokens + att_tokens

    usage = call.get("usage") if isinstance(call.get("usage"), dict) else {}
    actual_prompt = usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else None
    actual_completion = usage.get("completion_tokens") if isinstance(usage.get("completion_tokens"), int) else None
    cached_tokens = call.get("cached_tokens")
    if cached_tokens is None and isinstance(usage.get("cached_tokens"), int):
        cached_tokens = usage["cached_tokens"]
    cache_hit_rate = call.get("cache_hit_rate")

    denom = max(1, est_total)
    segments = [
        {"key": "system", "label_zh": "System 指令", "label_en": "System", "tokens": system_tokens, "pct": round(system_tokens * 100.0 / denom, 1)},
        {"key": "memory", "label_zh": "记忆注入", "label_en": "Memory", "tokens": memory_tokens, "pct": round(memory_tokens * 100.0 / denom, 1)},
        {"key": "history", "label_zh": "历史对话", "label_en": "History", "tokens": history_tokens, "pct": round(history_tokens * 100.0 / denom, 1)},
        {"key": "tools", "label_zh": "工具 Schemas", "label_en": "Tools", "tokens": tools_tokens, "pct": round(tools_tokens * 100.0 / denom, 1)},
        {"key": "attachments", "label_zh": "资料与附件", "label_en": "Attachments", "tokens": att_tokens, "pct": round(att_tokens * 100.0 / denom, 1)},
    ]

    active_names: list[str] = []
    schemas_preview: list[dict[str, Any]] = []
    for t in active_tools_list:
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        active_names.append(name)
        params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
        props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
        schemas_preview.append({
            "name": name,
            "description": str(fn.get("description") or "")[:140],
            "param_count": len(props),
        })
    total_avail = max(int(total_available_tools or 0), len(active_names))
    skipped_count = max(0, total_avail - len(active_names))

    turns_data = request_data.get("turns") if isinstance(request_data.get("turns"), list) else []
    history_previews = [
        {
            "role": str(t.get("speaker") or t.get("role") or "user"),
            "chars": len(str(t.get("text") or t.get("content") or "")),
            "preview": redact_prompt_debug_text(str(t.get("text") or t.get("content") or ""))[:200],
        }
        for t in turns_data[-12:]
        if isinstance(t, dict)
    ]

    raw_messages = []
    for idx, m in enumerate(messages or []):
        if not isinstance(m, dict):
            continue
        raw_txt = redact_prompt_debug_text(_message_text(m))
        cap = 8000 if idx == 0 else 2500
        raw_messages.append({
            "role": str(m.get("role") or "user"),
            "chars": len(raw_txt),
            "content": raw_txt[:cap] + ("\n…[truncated]" if len(raw_txt) > cap else ""),
            "truncated": len(raw_txt) > cap,
        })

    ttft_ms = call.get("first_visible_body_ms")
    if ttft_ms is None:
        ttft_ms = call.get("first_token_ms")

    sys_cap = 20_000
    coach = turn.get("coach") if isinstance(turn.get("coach"), dict) else {}
    active_skills = list(trace.get("active_skills") or [])
    if not active_skills and coach.get("active_skill"):
        active_skills = [str(coach["active_skill"])]

    effective_total = actual_prompt if isinstance(actual_prompt, int) and actual_prompt > 0 else est_total
    payload: dict[str, Any] = {
        "version": PROMPT_DEBUG_VERSION,
        "call_summary": {
            "provider": call.get("provider") or provider,
            "requested_model": call.get("requested_model") or model,
            "reported_model": call.get("reported_model"),
            "tier": call.get("tier") or getattr(selected, "tier", None),
            "thinking_mode": call.get("thinking_mode"),
            "context_window": context_window,
            "output_limit": int(allowance),
            "prompt_tokens_est": est_total,
            "prompt_tokens_actual": actual_prompt,
            "completion_tokens_actual": actual_completion,
            "cached_tokens": cached_tokens,
            "cache_hit_rate": cache_hit_rate,
            "elapsed_ms": call.get("elapsed_ms"),
            "ttft_ms": ttft_ms,
            "finish_reason": call.get("finish_reason"),
            "outcome": call.get("outcome"),
            "headroom_guard_triggered": bool(headroom_guard_triggered),
            "tools_pruned_reason": tools_pruned_reason,
        },
        "token_breakdown": {
            "total_tokens": effective_total,
            "estimated_total_tokens": est_total,
            "context_window": context_window,
            "utilization_pct": round((effective_total * 100.0 / context_window), 1) if context_window > 0 else None,
            "segments": segments,
        },
        "system_prompt": {
            "text": full_system_redacted[:sys_cap],
            "tokens": system_tokens,
            "full_chars": len(full_system_redacted),
            "truncated": len(full_system_redacted) > sys_cap,
            "active_skills": active_skills,
            "role": trace.get("agent_role") or trace.get("role"),
        },
        "memories": _extract_memory_items(turn, sources),
        "history": {
            "turn_count": len(turns_data),
            "collapsed_earlier_count": len(request_data.get("earlier_excerpts") or []),
            "pinned_facts_count": len(request_data.get("pinned_facts") or []),
            "has_rolling_summary": bool(request_data.get("rolling_summary")),
            "turns": history_previews,
        },
        "tools": {
            "active_count": len(active_names),
            "total_available_count": total_avail,
            "active_names": active_names,
            "tools_signature": _toolset_fingerprint(active_tools_list) if active_tools_list else None,
            "skipped_count": skipped_count,
            "skipped_reason": tools_pruned_reason,
            "tokens": tools_tokens,
            "saved_tokens_est": max(0, int(saved_tool_tokens_est)),
            "schemas_preview": schemas_preview[:24],
        },
        "attachments": attachments_list[:16],
        "react_steps": _extract_react_steps(trace, react_outcome),
        "raw_messages": raw_messages,
    }
    return _enforce_byte_cap(payload)


__all__ = [
    "MAX_PROMPT_DEBUG_BYTES",
    "PROMPT_DEBUG_VERSION",
    "build_prompt_debug_payload",
    "redact_prompt_debug_text",
]
