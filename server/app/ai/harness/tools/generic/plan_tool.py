"""Zero-side-effect Plan-as-a-Tool (`update_plan`) for multi-step ReAct task tracking."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.platform.security.chat_secret_guard import scrub_chat_secrets

PlanStepStatus = Literal["pending", "in_progress", "completed", "skipped", "blocked"]
VALID_PLAN_STEP_STATUSES: frozenset[str] = frozenset({"pending", "in_progress", "completed", "skipped", "blocked"})
MAX_PLAN_STEPS = 12


class PlanStepInput(StrictToolArgs):
    id: str | None = Field(
        default=None,
        max_length=32,
        description="Optional short step identifier (auto-assigned s1..sN if omitted).",
    )
    title: str = Field(
        min_length=1,
        max_length=120,
        description="Concise plain-language step title (no raw internal tool names or IDs).",
    )
    status: PlanStepStatus = Field(
        default="pending",
        description="Current step status: pending | in_progress | completed | skipped | blocked.",
    )
    note: str | None = Field(
        default=None,
        max_length=160,
        description="Optional brief progress note or blocker explanation.",
    )


class UpdatePlanArgs(StrictToolArgs):
    steps: list[PlanStepInput] = Field(
        min_length=1,
        max_length=MAX_PLAN_STEPS,
        description="Ordered checklist (1-12 steps) replacing the current active plan.",
    )
    explanation: str | None = Field(
        default=None,
        max_length=240,
        description="Optional brief rationale when creating or revising the plan.",
    )


def _scrub_text(raw: str | None, max_len: int) -> str:
    cleaned = " ".join(scrub_chat_secrets(str(raw or "")).scrubbed_text.split()).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(1, max_len - 1)].rstrip() + "…"


def normalize_plan_payload(
    steps_raw: list[dict[str, Any]],
    *,
    explanation: str | None = None,
) -> dict[str, Any]:
    """Normalize and scrub a structured plan checklist with deterministic IDs and counts."""
    normalized_steps: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    counts = {"total": 0, "completed": 0, "in_progress": 0, "pending": 0, "skipped": 0, "blocked": 0}
    for idx, item in enumerate(steps_raw[:MAX_PLAN_STEPS], start=1):
        title = _scrub_text(item.get("title"), 120)
        if not title:
            continue
        raw_status = str(item.get("status") or "pending").strip().lower()
        status = raw_status if raw_status in VALID_PLAN_STEP_STATUSES else "pending"
        raw_id = _scrub_text(item.get("id"), 32) if item.get("id") else ""
        step_id = raw_id if (raw_id and raw_id not in used_ids) else f"s{idx}"
        while step_id in used_ids:
            step_id = f"{step_id}_{idx}"
        used_ids.add(step_id)
        note_clean = _scrub_text(item.get("note"), 160) if item.get("note") else None
        step_obj: dict[str, Any] = {"id": step_id, "title": title, "status": status}
        if note_clean:
            step_obj["note"] = note_clean
        normalized_steps.append(step_obj)
        counts["total"] += 1
        counts[status] += 1

    if counts["blocked"] > 0:
        plan_status = "blocked"
    elif counts["total"] > 0 and (counts["completed"] + counts["skipped"]) == counts["total"]:
        plan_status = "completed"
    elif counts["in_progress"] > 0:
        plan_status = "in_progress"
    else:
        plan_status = "pending"

    out: dict[str, Any] = {
        "status": plan_status,
        "steps": normalized_steps,
        "counts": counts,
    }
    exp_clean = _scrub_text(explanation, 240) if explanation else ""
    if exp_clean:
        out["explanation"] = exp_clean
    return out


def summarize_plan_state(plan: dict[str, Any]) -> str:
    counts = plan.get("counts") or {}
    total = int(counts.get("total") or 0)
    done = int(counts.get("completed") or 0)
    steps = plan.get("steps") or []
    active = next((s.get("title") for s in steps if s.get("status") == "in_progress"), None)
    blocked = next((s.get("title") for s in steps if s.get("status") == "blocked"), None)
    if blocked:
        return f"计划已更新（{done}/{total} 完成 · 阻塞：{blocked}）"
    if active:
        return f"计划已更新（{done}/{total} 完成 · 当前：{active}）"
    if total > 0 and done + int(counts.get("skipped") or 0) == total:
        return f"计划全部完成（{done}/{total}）"
    return f"计划已更新（{done}/{total} 完成）"


async def update_plan_tool(
    _session: AsyncSession,
    _ctx: AgentToolContext,
    args: UpdatePlanArgs,
) -> dict[str, Any]:
    """Maintain an explicit multi-step checklist in-memory with zero side effects."""
    plan = normalize_plan_payload(
        [s.model_dump(mode="json") for s in args.steps],
        explanation=args.explanation,
    )
    if not plan["steps"]:
        return {
            "ok": False,
            "status": "error",
            "error_code": "invalid_tool_arguments",
            "message": "At least one step with a non-empty title is required.",
            "suggestions": ["Provide 1-12 steps with concise non-empty titles."],
        }
    remaining = [
        {"id": s["id"], "title": s["title"], "status": s["status"]}
        for s in plan["steps"]
        if s["status"] in ("in_progress", "pending", "blocked")
    ]
    summary = summarize_plan_state(plan)
    return {
        "ok": True,
        "status": "ok",
        "summary": summary,
        "plan": plan,
        "remaining_steps": remaining,
        "_plan_update": plan,
    }


UPDATE_PLAN_SPEC = AgentToolSpec(
    name="update_plan",
    description=(
        "Create or update a concise structured checklist (3-8 steps) ONLY for complex multi-step "
        "tasks (>=3 subgoals, cross-source verification, or staged workflows). Skip for simple "
        "1-2 step questions or conceptual answers. Call in parallel with initial read-only tools "
        "to avoid extra rounds, and update step statuses (pending/in_progress/completed/skipped/blocked) as work progresses."
    ),
    args_model=UpdatePlanArgs,
    side_effect_level="READ_ONLY",
    handler=update_plan_tool,
)

__all__ = [
    "MAX_PLAN_STEPS",
    "PlanStepInput",
    "PlanStepStatus",
    "UPDATE_PLAN_SPEC",
    "UpdatePlanArgs",
    "VALID_PLAN_STEP_STATUSES",
    "normalize_plan_payload",
    "summarize_plan_state",
    "update_plan_tool",
]
