"""回合画像分类、工具适配元信息、工具门控与技能索引装配（Zero-ORM）。"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from app.platform.i18n.core import Locale

_CHINA_TZ = timezone(timedelta(hours=8))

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


def classify_turn_profile(
    *,
    route_role: str,
    route_action: str,
    panel_intent: str | None,
    active_skill: str | None,
    project_relevant: bool,
    has_explicit_attachments: bool,
) -> str:
    """Classify the current turn into a coarse prompt-assembly profile."""
    skill = str(active_skill or "").strip().lower()
    panel = str(panel_intent or "").strip().lower()
    action = str(route_action or "").strip().lower()
    role = str(route_role or "").strip().lower()
    if skill in ("plan", "benchmark", "jd") or panel in ("plan", "benchmark"):
        return "planning"
    if skill in ("grill", "mock", "case", "pei") or role == "interviewer" or action == "interview":
        return "interview_grill"
    if (
        skill in ("project", "star", "sysdesign", "postmortem", "resume", "review", "repo", "mianjing")
        or project_relevant
        or role == "resume"
        or action in ("project", "improve")
    ):
        return "project_deep_dive"
    if has_explicit_attachments or action in ("explain", "why", "how", "example", "simplify"):
        return "single_question"
    return "general_coaching"


_classify_turn_profile = classify_turn_profile


def new_fit_meta() -> dict[str, object]:
    """Create initial tool/budget fitting telemetry dictionary."""
    return {
        "total_available_tools": 0,
        "tools_pruned_reason": None,
        "headroom_guard_triggered": False,
        "tools_tokens_est": 0,
        "saved_tool_tokens_est": 0,
    }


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
    allow_native_tools = not bool(coach.get("workflow"))
    return False, is_grill_active, allow_native_tools


def compact_skill_index_prompt(
    language: Locale,
    *,
    pack_id: str | None = None,
    workspace_id: int | None = None,
    overlay_skills_fn: Callable[..., list[Any]] | None = None,
    builtin_skill_lookup_fn: Callable[[str], Any] | None = None,
    fallback_specs: Sequence[Any] = (),
) -> str:
    """Return compact skill index (command + short description only, never full bodies)."""
    from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry

    ensure_plugins_bootstrapped()
    reg = get_harness_registry()
    reg_skills = list(
        reg.skills.merged_entries(pack_id=pack_id, pack_registry=getattr(reg, "packs", None))
        if hasattr(reg.skills, "merged_entries")
        else reg.skills.all()
    )
    if workspace_id is not None and overlay_skills_fn is not None:
        reg_skills = overlay_skills_fn(reg_skills, int(workspace_id), pack_id=pack_id)
    is_en = language == "en"
    entries: list[tuple[str, str]] = []
    for sk in reg_skills:
        raw_cmd = (sk.command or sk.name or "").strip()
        cmd = raw_cmd if raw_cmd.startswith("/") else f"/{raw_cmd}"
        raw_desc = (sk.description or sk.title or "").strip().replace("\n", " ")
        explicit_en = str(getattr(sk, "description_en", "") or "").strip().replace("\n", " ")
        is_authored = str(getattr(sk, "plugin_id", "") or "").startswith("authored:")
        builtin_sp = None if (is_authored or builtin_skill_lookup_fn is None) else builtin_skill_lookup_fn(sk.name)
        if is_en:
            en_fallback = explicit_en or (builtin_sp.description_en.strip().replace("\n", " ") if builtin_sp else "")
            desc = en_fallback or (
                f"Specialized coaching skill {cmd}."
                if any("\u4e00" <= c <= "\u9fff" for c in raw_desc)
                else raw_desc
            )
        elif builtin_sp is not None and raw_desc.startswith("["):
            desc = builtin_sp.description_zh.strip().replace("\n", " ")
        else:
            desc = raw_desc
        if raw_cmd and desc:
            entries.append((cmd, desc[:140]))
    if not entries and fallback_specs:
        entries = [
            (sp.command, (sp.description_en if is_en else sp.description_zh).strip().replace("\n", " ")[:140])
            for sp in fallback_specs
        ]
    if not entries:
        return ""
    header = (
        "[Skill Index] Call `load_skill(name)` when specialized guidance applies:"
        if is_en
        else "[可用专项技能索引] 需要专项教学流程时调用 `load_skill(name)` 展开详细指令："
    )
    return "\n".join([header, *[f"- {cmd}: {desc}" for cmd, desc in entries]])


def build_study_mastery_gate_directive(mastery_gate: dict[str, Any], *, pack_allows_code: bool) -> dict[str, Any]:
    req_dims = [
        f"{d.get('key')}({d.get('label_zh') or d.get('key')})"
        for d in (mastery_gate.get("required_dimensions") or [])
        if isinstance(d, dict)
    ]
    cur_round = int(mastery_gate.get("current_round") or 1)
    total_q = int(mastery_gate.get("questions_per_gate") or 3)
    peeked_flag = bool(mastery_gate.get("peeked"))
    dim_sequence = " -> ".join(req_dims) if req_dims else "the pack's required dimensions"
    repo_hint_clause = (
        " If the user makes concrete claims about their local repo and online source access is available, "
        "you may verify via `code_read_slices`."
        if pack_allows_code
        else ""
    )
    return {
        "active": True,
        "run_id": mastery_gate.get("run_id"),
        "note_id": mastery_gate.get("note_id"),
        "note_title": mastery_gate.get("note_title"),
        "current_round": cur_round,
        "questions_per_gate": total_q,
        "peeked": peeked_flag,
        "required_dimensions": mastery_gate.get("required_dimensions") or [],
        "card_prompts": (mastery_gate.get("card_prompts") or [])[:3],
        "completed_rounds": len(mastery_gate.get("turns") or []),
        "guidance": (
            f"Active closed-book {total_q}-question mastery gate on lesson #{mastery_gate.get('note_id')} "
            f"(round {min(cur_round, total_q)}/{total_q}; required dimensions: {', '.join(req_dims)}; "
            f"peeked={peeked_flag}). Do NOT leak reference answers while probing. "
            "When the user answers a round, call `run_workflow(workflow='study_mastery', action='record_turn', "
            "params={'round_no': <1..N>, 'question_text': '<your question>', 'user_answer': '<user answer>', "
            "'probe_focus': '<dimension_key>'})` (exact keys only; extra keys are rejected) and either probe "
            f"the next uncovered dimension in order ({dim_sequence}) or, once all rounds are answered, call "
            "`run_workflow(workflow='study_mastery', action='evaluate', params={})` to run structured grading "
            f"and persist SRS updates.{repo_hint_clause}"
        ),
    }


def build_question_peek_directive(qpeek: dict[str, Any]) -> dict[str, Any]:
    qcode = str(qpeek["short_code"]).strip()[:64]
    return {
        "short_code": qcode,
        "title": str(qpeek.get("title") or "")[:160],
        "guidance": (
            f"The user currently has question `{qcode}` open in the right-side split pane. "
            f"Fetch full options/rubric/reference/mistake history via `get_resource(kind='question', id='{qcode}')` "
            "when answering follow-ups about it."
        ),
    }


_compact_skill_index_prompt = compact_skill_index_prompt

def apply_turn_runtime_directives(
    request_data: Mapping[str, Any] | None,
    *,
    effective_thinking: str | None,
    language: Locale,
    active_model: str | None = None,
) -> dict[str, Any]:
    """Attach Z4 per-turn runtime context (date/model) and fast-reply guidance without mutating Z1 static prefix."""
    updated = dict(request_data or {})
    today = str(updated.get("current_date") or "").strip() or datetime.now(_CHINA_TZ).date().isoformat()
    updated["current_date"] = today

    raw_td = updated.get("turn_directives")
    td = dict(raw_td) if isinstance(raw_td, Mapping) else {}
    model_str = str(active_model or "").strip()
    is_en = language == "en"
    if model_str:
        td["runtime_context"] = (
            f"Today is {today} (UTC+8); active chat model serving this turn: `{model_str}`."
            if is_en
            else f"当前日期：{today}（UTC+8）；本轮实际运行的对话模型：`{model_str}`。"
        )
    else:
        td["runtime_context"] = (
            f"Today is {today} (UTC+8)." if is_en else f"当前日期：{today}（UTC+8）。"
        )

    if effective_thinking == "disabled":
        td["fast_reply_mode"] = (
            "Thinking mode is OFF (reduces hidden reasoning latency and unnecessary tool rounds ONLY—"
            "do NOT compress reply length, skip reasoning steps, or settle for a terse outline): "
            "teach thoroughly with clear causal steps, concrete examples, and key edge cases until the learner truly understands. "
            "Answer directly with 0 tool calls when no lookup is needed; when verification is required, "
            "jump straight to the most relevant tool (1-2 targeted calls max) and wrap up without sprawling exploration."
            if is_en
            else "当前已关闭深度思考（仅减少隐藏推理耗时与多余工具翻查，不限制回答篇幅、不压缩教学深度）："
            "直接聚焦把底层因果、关键边界与具体例子一步步讲透直至教会，禁止为了求快而跳步或敷衍给几行提纲。"
            "仅靠已有知识即可讲透的问题 0 次调工具直接作答；确需查证时直奔最对口工具做 1–2 次精准查询后立刻进入讲解，禁止多轮发散式翻查。"
        )
    else:
        td.pop("fast_reply_mode", None)
    updated["turn_directives"] = td
    return updated


__all__ = [
    "LAYER2_PULL_TOOL_NAMES",
    "_classify_turn_profile",
    "_compact_skill_index_prompt",
    "apply_turn_runtime_directives",
    "build_question_peek_directive",
    "build_study_mastery_gate_directive",
    "classify_turn_profile",
    "compact_skill_index_prompt",
    "new_fit_meta",
    "resolve_turn_tool_gating",
]
