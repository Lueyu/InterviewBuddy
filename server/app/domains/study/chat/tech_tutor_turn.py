"""Lightweight multi-turn session persistence for `/tech-tutor` (Plan 1B)."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.domains.study.builtin_skills import resolve_skill_alias

_EXIT_TUTOR_RE = re.compile(
    r"(?:结束|退出|停止|关闭).{0,6}(?:辅导|精讲|导师|tech[-_\s]?tutor|五阶段)|"
    r"(?:切回|回到|换回).{0,4}(?:普通|自由|常规)(?:聊天|模式)|"
    r"^/coach(?:\s|$)|"
    r"\b(?:exit|stop|end|quit)\s+(?:tech[-_\s]?tutor|tutoring|mastery\s+loop)\b",
    re.IGNORECASE,
)

_OVERRIDE_SKILLS = frozenset({
    "grill", "mock", "exam", "mianjing", "plan", "sysdesign", "repo", "review", "case", "pei", "learn", "writing-skills",
})
_VALID_STAGES = frozenset({"full", "gap", "html", "patch"})
_VALID_DEPTHS = frozenset({"standard", "deep"})


def is_tech_tutor_exit_request(text: str | None) -> bool:
    raw = (text or "").strip()
    return bool(raw and _EXIT_TUTOR_RE.search(raw))


def _extract_tech_tutor_params(coach: Mapping[str, Any]) -> dict[str, str]:
    params: dict[str, str] = {}
    pmap = coach.get("skill_params_map")
    raw = pmap.get("tech-tutor") if isinstance(pmap, Mapping) else None
    if not isinstance(raw, Mapping):
        raw = coach.get("skill_params") if coach.get("active_skill") == "tech-tutor" else None
    if isinstance(raw, Mapping):
        st = str(raw.get("stage") or "").strip().lower()
        dp = str(raw.get("depth") or "").strip().lower()
        if st in _VALID_STAGES:
            params["stage"] = st
        if dp in _VALID_DEPTHS:
            params["depth"] = dp
    return params


def apply_persisted_tech_tutor_skill(
    active_skill_ids: list[str],
    coach: dict[str, Any],
    existing_state: Mapping[str, Any] | None,
    question: str,
    *,
    pack_id: str | None = None,
) -> tuple[list[str], bool]:
    """Keep `/tech-tutor` active across follow-up turns until exited or switched to another skill."""
    explicit_invoked = "tech-tutor" in active_skill_ids
    if explicit_invoked:
        return active_skill_ids, True
    if not (isinstance(existing_state, Mapping) and existing_state.get("active")):
        return active_skill_ids, False
    if coach.get("workflow") or is_tech_tutor_exit_request(question):
        return active_skill_ids, False
    if any(s in _OVERRIDE_SKILLS for s in active_skill_ids):
        return active_skill_ids, False
    resolved, _ = resolve_skill_alias("tech-tutor", pack_id=pack_id)
    if resolved != "tech-tutor":
        return active_skill_ids, False

    next_ids = ["tech-tutor", *active_skill_ids]
    coach["active_skill"] = "tech-tutor"
    coach["active_skills"] = list(next_ids)
    saved_stage = str(existing_state.get("stage") or "full").strip().lower()
    saved_depth = str(existing_state.get("depth") or "standard").strip().lower()
    saved_params = {
        "stage": saved_stage if saved_stage in _VALID_STAGES else "full",
        "depth": saved_depth if saved_depth in _VALID_DEPTHS else "standard",
    }
    pmap = dict(coach.get("skill_params_map") or {}) if isinstance(coach.get("skill_params_map"), Mapping) else {}
    cur_tt = dict(pmap.get("tech-tutor") or {}) if isinstance(pmap.get("tech-tutor"), Mapping) else {}
    merged = {**saved_params, **cur_tt}
    pmap["tech-tutor"] = merged
    coach["skill_params_map"] = pmap
    if not isinstance(coach.get("skill_params"), Mapping):
        coach["skill_params"] = dict(merged)
    return next_ids, False


def advance_tech_tutor_session_state(
    existing_state: Mapping[str, Any] | None,
    *,
    explicit_invoked: bool,
    active_skill_ids: list[str],
    coach: Mapping[str, Any],
    user_text: str,
    study_note_id: int | None = None,
) -> dict[str, Any] | None:
    """Compute the next persisted `session.context['tech_tutor_state']` (None if never active)."""
    was_active = isinstance(existing_state, Mapping) and bool(existing_state.get("active"))
    if not explicit_invoked and not was_active:
        return None

    prev_stage = str((existing_state or {}).get("stage") or "full").strip().lower()
    prev_depth = str((existing_state or {}).get("depth") or "standard").strip().lower()
    prev_note_id = (existing_state or {}).get("note_id")
    prev_turns = int((existing_state or {}).get("turns") or 0) if was_active else 0

    if not explicit_invoked and (
        "tech-tutor" not in active_skill_ids
        or is_tech_tutor_exit_request(user_text)
        or bool(coach.get("workflow"))
    ):
        return {
            "active": False,
            "stage": prev_stage if prev_stage in _VALID_STAGES else "full",
            "depth": prev_depth if prev_depth in _VALID_DEPTHS else "standard",
            "note_id": prev_note_id if isinstance(prev_note_id, int) else None,
            "turns": prev_turns,
        }

    req_params = _extract_tech_tutor_params(coach)
    stage = req_params.get("stage") or (prev_stage if prev_stage in _VALID_STAGES else "full")
    depth = req_params.get("depth") or (prev_depth if prev_depth in _VALID_DEPTHS else "standard")
    eff_note_id = (
        int(study_note_id)
        if isinstance(study_note_id, int) and study_note_id > 0
        else (int(prev_note_id) if isinstance(prev_note_id, int) and prev_note_id > 0 else None)
    )
    switched_note = bool(eff_note_id and prev_note_id and eff_note_id != prev_note_id)
    next_turns = 1 if (not was_active or switched_note) else (prev_turns + 1)
    return {
        "active": True,
        "stage": stage,
        "depth": depth,
        "note_id": eff_note_id,
        "turns": next_turns,
    }


__all__ = [
    "advance_tech_tutor_session_state",
    "apply_persisted_tech_tutor_skill",
    "is_tech_tutor_exit_request",
]
