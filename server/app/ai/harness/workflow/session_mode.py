"""显式会话模式治理、退出意图检测与常量定义（B4）。"""
from __future__ import annotations

import re
from typing import Literal

SessionActiveMode = Literal["free", "interview", "mock", "project", "voice_mock"]
VALID_ACTIVE_MODES: frozenset[str] = frozenset({"free", "interview", "mock", "project", "voice_mock"})

MockTransition = Literal[
    "HOLD_FOR_CLARIFICATION",
    "GIVE_SCAFFOLD_HINT",
    "PROBE_DEEP_FOLLOWUP",
    "CONVERGE_TO_REPORT",
    "READY_NEXT_STAGE",
    "STAGE_CAP_REACHED",
]

ProjectTransition = Literal[
    "REQUIRE_PROJECT_BINDING",
    "LOCATE_ENTRY_SYMBOLS",
    "TRACE_CALL_CHAIN",
    "PROPOSE_GAP_REMEDIATION",
    "SYNTHESIZE_STAR_DEFENSE",
]

MAX_STAGE_FOLLOWUPS = 4
MAX_STAGE_HINTS = 2
MAX_STAGE_CLARIFICATIONS = 2

_EN_STAGE_MAP: dict[str, str] = {
    "面试准备": "Preparation",
    "自我介绍": "Introduction",
    "技术问答": "Technical",
    "系统设计": "System Design",
    "行为问题": "Behavioral",
    "复盘报告": "Review",
}

# Explicit mode-exit command (`/coach` prefix OR whole-utterance exit intent)
EXPLICIT_MODE_EXIT_RE = re.compile(
    r"^(?:/coach(?:\s[\s\S]*|$)|"
    r"(?:请|先|帮我)?(?:结束|退出|停止|关闭)(?:当前|本次|这场)?(?:模拟面试|面试模式|面试训练|面试态|项目深挖|项目模式|当前模式)[。！？!?.\s]*|"
    r"(?:切回|回到|返回|切换(?:到|回))(?:自由(?:对话|教练|提问)|普通(?:对话|模式)|教练模式)[。！？!?.\s]*|"
    r"不练面试了[，,。\s]*(?:直接讲|回到自由对话)?[。！？!?.\s]*|"
    r"(?:exit|quit|end|leave)\s+(?:the\s+)?(?:mock\s+)?(?:interview|project)\s*(?:mode)?[。！？!?.\s]*)$",
    re.I,
)

_CALL_CHAIN_QUERY_RE = re.compile(
    r"(?:调用链|执行流|链路|上下游|怎么串起来|call\s+chain|execution\s+path|data\s+flow|control\s+flow)",
    re.I,
)


def english_stage_name(step_name: str, step_index: int) -> str:
    if step_name in _EN_STAGE_MAP:
        return _EN_STAGE_MAP[step_name]
    defaults = ("Preparation", "Introduction", "Technical", "System Design", "Behavioral", "Review")
    if re.search(r"[\u4e00-\u9fff]", step_name or ""):
        return defaults[min(max(step_index, 0), len(defaults) - 1)]
    return step_name


def is_explicit_mode_exit(text: str) -> bool:
    return bool(EXPLICIT_MODE_EXIT_RE.match((text or "").strip()))


def resolve_session_mode_on_send(
    current_mode: str | None,
    *,
    explicit_action: str,
    agent_role: str | None,
    project_id: int | None,
    has_running_mock_workflow: bool,
    content: str,
    inferred_teaching_action: str,
) -> SessionActiveMode:
    """Deterministically compute the next `StudySession.active_mode` on user turn submission."""
    norm_cur: SessionActiveMode = (
        current_mode if current_mode in VALID_ACTIVE_MODES else "free"  # type: ignore[assignment]
    )

    if has_running_mock_workflow:
        return "mock"

    if is_explicit_mode_exit(content):
        return "free"

    if explicit_action == "interview" or agent_role == "interviewer" or inferred_teaching_action == "interview":
        return "interview"

    if explicit_action in ("project", "improve") or inferred_teaching_action in ("project", "improve"):
        return "project"

    if project_id is not None and agent_role == "resume":
        return "project"

    if agent_role in ("exam", "analyst", "collect"):
        return "free"

    if norm_cur in ("interview", "project"):
        return norm_cur

    return "free"

