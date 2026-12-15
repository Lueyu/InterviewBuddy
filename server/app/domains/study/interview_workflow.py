"""Workspace-owned conversational workflows stored in the existing study session context."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

WorkflowId = Literal["mock"]
AgentRole = Literal["interviewer", "exam", "coach", "analyst", "resume", "collect"]

STEPS: dict[WorkflowId, tuple[str, ...]] = {
    "mock": ("面试准备", "自我介绍", "技术问答", "系统设计", "行为问题", "复盘报告"),
}

ROLE_INSTRUCTIONS: dict[AgentRole, str] = {
    "interviewer": "Behave as a technical interviewer. When conducting a mock interview, ask one question at a time. When evaluating, cite the answer and explain the gap before suggesting a follow-up.",
    "exam": "Behave as an examiner. Explain the purpose, coverage, difficulty and timing of a proposed exam. Never claim an exam was generated or started by your reply. Keep solutions hidden if the user is taking a test.",
    "coach": (
        "Behave as a study coach. Carry forward the learner's constraints across follow-ups. "
        "Keep conditions essential to correctness, and do not assume stronger guarantees. "
        "For a maximum length, aim for about two thirds of the limit. For exact formats, give only the requested output. "
        "Add examples or independent practice only when useful and within those limits."
    ),
    "analyst": "Behave as an evidence analyst. Separate observations, targets and unknowns. Use actual scores or metrics only when they are in supplied sources; explain the reasoning and its limits.",
    "resume": "Behave as a resume adviser. Use STAR and distinguish user-confirmed experience from code or job description evidence. Never invent responsibilities, numbers, impact or personal experience.",
    "collect": "Behave as a materials curator. Explain what the supplied material supports and what review is needed. Never claim records were imported or saved by your reply.",
}


def normalize_workflow(raw: object) -> dict | None:
    """Only state-verified workflows ('mock') remain active; legacy shell IDs degrade safely to None."""
    if isinstance(raw, dict) and raw.get("id") in STEPS:
        return raw
    return None


class WorkflowChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    operation: Literal["start", "pause", "resume", "skip", "advance", "change", "converge"]
    expected_revision: int = Field(ge=0)
    workflow: WorkflowId | None = None
    step: int | None = Field(default=None, ge=0)
    label: str | None = Field(default=None, min_length=1, max_length=120)


def change_workflow(
    current: dict | None,
    command: WorkflowChange,
    *,
    answer_ready: bool = False,
    can_converge: bool = False,
) -> dict:
    from app.ai.harness.workflow import default_mock_conditional_state

    current = normalize_workflow(current)
    if command.expected_revision != (current or {}).get("revision", 0):
        raise ValueError("技能进度已在其他窗口更新，请刷新后重试。")
    revision = command.expected_revision + 1
    op = command.operation
    if op == "start":
        if command.workflow is None:
            raise ValueError("请选择要启动的技能。")
        result = dict(id=command.workflow, revision=revision, current=0, status="running",
                      steps=list(STEPS[command.workflow]), skipped=[])
        if command.workflow == "mock":
            from app.domains.study.mock_interview import initialize
            result = initialize(result, 0)
            result["completed_steps"] = []
        return result
    if not current or current["status"] == "completed":
        raise ValueError("请先启动一项技能。")
    result = {**current, "revision": revision}
    if op in ("pause", "resume"):
        result["status"] = "paused" if op == "pause" else "running"
        return result
    if op == "change":
        step = current["current"] if command.step is None else command.step
        if step < current["current"] or step >= len(current["steps"]) or command.label is None:
            raise ValueError("请选择当前或后续步骤并填写新名称。")
        steps = list(current["steps"])
        steps[step] = command.label
        result["steps"] = steps
        if step == current["current"] and current["id"] == "mock":
            result["conditional_state"] = default_mock_conditional_state(result)
        return result
    if current["status"] == "paused":
        raise ValueError("请先继续技能，再推进步骤。")
    if current["id"] == "mock":
        from app.domains.study.mock_interview import reject
        if op in ("advance", "converge") and not answer_ready:
            reject("请先提交本环节回答并等待点评完成。", "Submit your answer and wait for completed feedback.")
        if op == "converge":
            cs = current.get("conditional_state") or {}
            if not can_converge and cs.get("transition") != "CONVERGE_TO_REPORT" and current["current"] < len(current["steps"]) - 2:
                reject("当前环节尚未满足提前收敛复盘条件。", "Current stage has not met convergence criteria yet.")
        if op == "skip" and current["current"] == len(current["steps"]) - 1:
            reject("请等待复盘报告完成后再结束面试。", "Wait for the final report before finishing.")
        result["step_revision"] = revision
        if op in ("advance", "converge"):
            result["completed_steps"] = [*current.get("completed_steps", []), current["current"]]
    if op == "skip":
        result["skipped"] = [*current["skipped"], current["current"]]
    if op == "converge":
        result["current"] = len(result["steps"]) - 1
    else:
        result["current"] = current["current"] + 1
    if result["current"] >= len(result["steps"]):
        result["current"] = len(result["steps"])
        result["status"] = "completed"
    elif result["id"] == "mock":
        result["conditional_state"] = default_mock_conditional_state(result)
    return result
