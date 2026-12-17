"""回合画像分类、工具适配元信息、工具门控与技能索引装配（Zero-ORM）。"""
from __future__ import annotations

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


__all__ = [
    "LAYER2_PULL_TOOL_NAMES",
    "_classify_turn_profile",
    "classify_turn_profile",
    "new_fit_meta",
]
