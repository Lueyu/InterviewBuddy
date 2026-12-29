"""Active plan tracker, latest-only masking pin, anti-plan-loop guard, and tail recitation."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from app.ai.harness.loop.stream_scrubber import sanitize_user_text

PLAN_TOOL_NAME = "update_plan"
MAX_CONSECUTIVE_PLAN_ONLY_ROUNDS = 1
_VALID_PLAN_STATUSES = frozenset({"pending", "in_progress", "completed", "skipped", "blocked"})


def _clean_plan_line(text: Any, max_chars: int) -> str:
    raw = " ".join(sanitize_user_text(str(text or "")).split()).strip(" ·,;:-")
    return raw if len(raw) <= max_chars else raw[: max(1, max_chars - 1)].rstrip() + "…"


def build_plan_part(round_no: int, plan: Mapping[str, Any]) -> dict[str, Any]:
    """Build a sanitized, compact Plan C `kind='plan'` part ready for live SSE and storage."""
    raw_steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    steps: list[dict[str, Any]] = []
    counts = {"total": 0, "completed": 0, "in_progress": 0, "pending": 0, "skipped": 0, "blocked": 0}
    for idx, raw in enumerate(raw_steps[:12], start=1):
        if not isinstance(raw, Mapping):
            continue
        title = _clean_plan_line(raw.get("title"), 120)
        if not title:
            continue
        st = str(raw.get("status") or "pending").strip().lower()
        if st not in _VALID_PLAN_STATUSES:
            st = "pending"
        sid = _clean_plan_line(raw.get("id"), 32) or f"s{idx}"
        item: dict[str, Any] = {"id": sid, "title": title, "status": st}
        note = _clean_plan_line(raw.get("note"), 160) if raw.get("note") else ""
        if note:
            item["note"] = note
        steps.append(item)
        counts["total"] += 1
        counts[st] += 1
    status = "blocked" if counts["blocked"] > 0 else (
        "completed" if counts["total"] > 0 and (counts["completed"] + counts["skipped"]) == counts["total"]
        else ("in_progress" if counts["in_progress"] > 0 else "pending")
    )
    entry: dict[str, Any] = {
        "id": "plan:active", "kind": "plan", "round": max(1, int(round_no or 1)),
        "status": status, "steps": steps, "counts": counts,
    }
    exp = _clean_plan_line(plan.get("explanation"), 240) if plan.get("explanation") else ""
    if exp:
        entry["explanation"] = exp
    return entry


def _find_latest_plan_tool_msg_index(working_messages: Sequence[Mapping[str, Any]]) -> int | None:
    """Locate the message index of the most recent `update_plan` tool observation in `working_messages`."""
    call_name_by_id: dict[str, str] = {}
    latest_idx: int | None = None
    for idx, msg in enumerate(working_messages):
        role = msg.get("role")
        if role == "assistant":
            raw_tcs = msg.get("tool_calls")
            if isinstance(raw_tcs, Sequence) and not isinstance(raw_tcs, (str, bytes)):
                for raw_tc in raw_tcs:
                    if not isinstance(raw_tc, Mapping):
                        continue
                    tc_id = str(raw_tc.get("id") or "")
                    fn = raw_tc.get("function")
                    tname = str(fn.get("name") or "") if isinstance(fn, Mapping) else str(raw_tc.get("name") or "")
                    if tc_id and tname:
                        call_name_by_id[tc_id] = tname
        elif role == "tool":
            tc_id = str(msg.get("tool_call_id") or "")
            tname = str(msg.get("name") or call_name_by_id.get(tc_id) or "")
            if tname == PLAN_TOOL_NAME:
                content = str(msg.get("content") or "")
                if not content.startswith("[observation_masked ") and extract_plan_from_tool_content(content) is not None:
                    latest_idx = idx
    return latest_idx


def extract_plan_from_tool_content(raw_content: Any) -> dict[str, Any] | None:
    """Best-effort extract normalized plan dict from serialized `update_plan` tool observation."""
    if not isinstance(raw_content, str) or not raw_content.strip().startswith("{"):
        return None
    try:
        parsed = json.loads(raw_content)
    except Exception:
        return None
    if isinstance(parsed, Mapping) and parsed.get("ok") is not False and isinstance(parsed.get("plan"), Mapping):
        plan = dict(parsed["plan"])
        if isinstance(plan.get("steps"), list) and len(plan["steps"]) > 0:
            return plan
    return None


@dataclass
class PlanTracker:
    """Turn-scoped tracker keeping latest plan unmasked and guarding against plan-only loops."""

    active_plan: dict[str, Any] | None = None
    latest_plan_msg_index: int | None = None
    consecutive_plan_only_rounds: int = 0
    plan_updates_count: int = 0

    @classmethod
    def from_resume(
        cls,
        resume_plan: Any,
        working_messages: Sequence[Mapping[str, Any]],
    ) -> PlanTracker:
        plan_copy = deepcopy(dict(resume_plan)) if isinstance(resume_plan, Mapping) else None
        latest_idx = _find_latest_plan_tool_msg_index(working_messages)
        if plan_copy is None and latest_idx is not None and 0 <= latest_idx < len(working_messages):
            plan_copy = extract_plan_from_tool_content(working_messages[latest_idx].get("content"))
        return cls(
            active_plan=plan_copy,
            latest_plan_msg_index=latest_idx,
            consecutive_plan_only_rounds=0,
            plan_updates_count=1 if plan_copy is not None else 0,
        )

    def record_step(self, step_rec: Any, *, msg_index: int) -> bool:
        """Record an executed `update_plan` step; return True iff the active plan changed."""
        if getattr(step_rec, "tool_name", None) != PLAN_TOOL_NAME:
            return False
        if getattr(step_rec, "status", None) != "ok" or getattr(step_rec, "error_code", None):
            return False
        new_plan = getattr(step_rec, "plan_update", None)
        if not isinstance(new_plan, Mapping) or not new_plan.get("steps"):
            return False
        normalized = deepcopy(dict(new_plan))
        changed = normalized != self.active_plan
        self.active_plan = normalized
        self.latest_plan_msg_index = int(msg_index)
        self.plan_updates_count += 1
        return changed

    def keep_indices(self, recent_reads: set[int] | None = None) -> set[int]:
        """Keep `recent_reads` plus ONLY the latest `update_plan` message index unmasked."""
        out = set(recent_reads) if recent_reads else set()
        if self.latest_plan_msg_index is not None:
            out.add(self.latest_plan_msg_index)
        return out

    def check_round_progress(
        self,
        *,
        round_new_info_count: int,
        round_plan_changed: bool,
        round_has_plan_call: bool,
        round_plan_error: bool = False,
    ) -> tuple[bool, bool]:
        """Update consecutive plan-only counter; return `(allow_continue, plan_loop_detected)`."""
        if round_new_info_count > 0:
            self.consecutive_plan_only_rounds = 0
            return True, False
        if round_has_plan_call and (round_plan_changed or round_plan_error):
            if self.consecutive_plan_only_rounds < MAX_CONSECUTIVE_PLAN_ONLY_ROUNDS:
                self.consecutive_plan_only_rounds += 1
                return True, False
            return False, True
        if round_has_plan_call:
            return False, True
        return False, False


def format_unfinished_plan_recitation(
    active_plan: Mapping[str, Any] | None,
    *,
    context: str = "budget",
) -> str:
    """Build a compact tail recitation note when unfinished plan steps remain (0 bloat if complete/empty)."""
    if not isinstance(active_plan, Mapping):
        return ""
    raw_steps = active_plan.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return ""
    done_count = sum(1 for s in raw_steps if isinstance(s, Mapping) and s.get("status") == "completed")
    unfinished = [
        s for s in raw_steps
        if isinstance(s, Mapping) and s.get("status") in ("in_progress", "pending", "blocked")
    ]
    if not unfinished:
        return ""
    brief_items = "; ".join(
        f"[{s.get('status')}] {str(s.get('title') or '').strip()}"
        for s in unfinished[:6]
        if str(s.get("title") or "").strip()
    )
    if not brief_items:
        return ""
    header = f"[ACTIVE_PLAN {done_count}/{len(raw_steps)} completed] Remaining: {brief_items}."
    if context == "hitl_resume":
        return f"{header} Continue executing the remaining plan steps and update the plan as they complete."
    return (
        f"{header} Synthesize all completed findings clearly and honestly state which remaining steps "
        "were not finished instead of fabricating unverified results."
    )


def build_budget_exhausted_guidance(base_guidance: str, active_plan: Mapping[str, Any] | None) -> str:
    note = format_unfinished_plan_recitation(active_plan, context="budget")
    return f"{base_guidance}\n{note}" if note else base_guidance


__all__ = [
    "MAX_CONSECUTIVE_PLAN_ONLY_ROUNDS",
    "PLAN_TOOL_NAME",
    "PlanTracker",
    "build_budget_exhausted_guidance",
    "build_plan_part",
    "extract_plan_from_tool_content",
    "format_unfinished_plan_recitation",
]
