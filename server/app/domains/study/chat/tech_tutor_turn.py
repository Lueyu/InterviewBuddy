"""Lightweight multi-turn session persistence for `/tech-tutor` (Plan 1B)."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.domains.study.builtin_skills import resolve_skill_alias

_EXIT_TUTOR_RE = re.compile(
    r"(?:结束|退出|停止|关闭).{0,6}(?:辅导|精讲|导师|tech[-_\s]?tutor|case[-_\s]?tutor|五阶段)|"
    r"(?:切回|回到|换回).{0,4}(?:普通|自由|常规)(?:聊天|模式)|"
    r"^/coach(?:\s|$)|"
    r"\b(?:exit|stop|end|quit)\s+(?:tech[-_\s]?tutor|case[-_\s]?tutor|tutoring|mastery\s+loop)\b",
    re.IGNORECASE,
)

_TUTOR_SKILLS = ("tech-tutor", "case-tutor")
_OVERRIDE_SKILLS = frozenset({
    "grill", "mock", "exam", "mianjing", "plan", "sysdesign", "repo", "review", "case", "pei", "learn", "writing-skills",
})
_VALID_STAGES = frozenset({"full", "gap", "html", "patch"})
_VALID_DEPTHS = frozenset({"standard", "deep"})
_VALID_FOCUSES = frozenset({"metric_card", "valuation", "framework"})


def is_tech_tutor_exit_request(text: str | None) -> bool:
    raw = (text or "").strip()
    return bool(raw and _EXIT_TUTOR_RE.search(raw))


def _active_tutor_skill_in(active_skill_ids: list[str]) -> str | None:
    for sk in _TUTOR_SKILLS:
        if sk in active_skill_ids:
            return sk
    return None


def _extract_tech_tutor_params(coach: Mapping[str, Any], skill_id: str = "tech-tutor") -> dict[str, str]:
    params: dict[str, str] = {}
    pmap = coach.get("skill_params_map")
    raw = pmap.get(skill_id) if isinstance(pmap, Mapping) else None
    if not isinstance(raw, Mapping):
        raw = coach.get("skill_params") if coach.get("active_skill") == skill_id else None
    if isinstance(raw, Mapping):
        st = str(raw.get("stage") or "").strip().lower()
        dp = str(raw.get("depth") or "").strip().lower()
        fc = str(raw.get("focus") or "").strip().lower()
        if st in _VALID_STAGES:
            params["stage"] = st
        if dp in _VALID_DEPTHS:
            params["depth"] = dp
        if fc in _VALID_FOCUSES:
            params["focus"] = fc
    return params


def apply_persisted_tech_tutor_skill(
    active_skill_ids: list[str],
    coach: dict[str, Any],
    existing_state: Mapping[str, Any] | None,
    question: str,
    *,
    pack_id: str | None = None,
) -> tuple[list[str], bool]:
    """Keep `/tech-tutor` or `/case-tutor` active across follow-up turns until exited or switched."""
    explicit_skill = _active_tutor_skill_in(active_skill_ids)
    if explicit_skill is not None:
        return active_skill_ids, True
    if not (isinstance(existing_state, Mapping) and existing_state.get("active")):
        return active_skill_ids, False
    if coach.get("workflow") or is_tech_tutor_exit_request(question):
        return active_skill_ids, False
    if any(s in _OVERRIDE_SKILLS for s in active_skill_ids):
        return active_skill_ids, False
    saved_skill = str(existing_state.get("skill_id") or "tech-tutor").strip().lower()
    if saved_skill not in _TUTOR_SKILLS:
        saved_skill = "tech-tutor"
    resolved, _ = resolve_skill_alias(saved_skill, pack_id=pack_id)
    if resolved != saved_skill:
        return active_skill_ids, False

    next_ids = [saved_skill, *active_skill_ids]
    coach["active_skill"] = saved_skill
    coach["active_skills"] = list(next_ids)
    saved_stage = str(existing_state.get("stage") or "full").strip().lower()
    saved_params: dict[str, str] = {"stage": saved_stage if saved_stage in _VALID_STAGES else "full"}
    if saved_skill == "case-tutor":
        saved_focus = str(existing_state.get("focus") or "metric_card").strip().lower()
        saved_params["focus"] = saved_focus if saved_focus in _VALID_FOCUSES else "metric_card"
    else:
        saved_depth = str(existing_state.get("depth") or "standard").strip().lower()
        saved_params["depth"] = saved_depth if saved_depth in _VALID_DEPTHS else "standard"
    pmap = dict(coach.get("skill_params_map") or {}) if isinstance(coach.get("skill_params_map"), Mapping) else {}
    cur_tt = dict(pmap.get(saved_skill) or {}) if isinstance(pmap.get(saved_skill), Mapping) else {}
    merged = {**saved_params, **cur_tt}
    pmap[saved_skill] = merged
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
    """Compute the next persisted `session.context['tech_tutor_state']` (supports `/tech-tutor` & `/case-tutor`)."""
    was_active = isinstance(existing_state, Mapping) and bool(existing_state.get("active"))
    if not explicit_invoked and not was_active:
        return None

    prev_skill = str((existing_state or {}).get("skill_id") or "tech-tutor").strip().lower()
    if prev_skill not in _TUTOR_SKILLS:
        prev_skill = "tech-tutor"
    active_tutor = _active_tutor_skill_in(active_skill_ids)
    eff_skill = active_tutor or prev_skill
    prev_stage = str((existing_state or {}).get("stage") or "full").strip().lower()
    prev_depth = str((existing_state or {}).get("depth") or "standard").strip().lower()
    prev_focus = str((existing_state or {}).get("focus") or "metric_card").strip().lower()
    prev_note_id = (existing_state or {}).get("note_id")
    prev_turns = int((existing_state or {}).get("turns") or 0) if was_active else 0

    if not explicit_invoked and (
        active_tutor is None
        or is_tech_tutor_exit_request(user_text)
        or bool(coach.get("workflow"))
    ):
        out_off: dict[str, Any] = {
            "active": False,
            "stage": prev_stage if prev_stage in _VALID_STAGES else "full",
            "depth": prev_depth if prev_depth in _VALID_DEPTHS else "standard",
            "note_id": prev_note_id if isinstance(prev_note_id, int) else None,
            "turns": prev_turns,
        }
        if prev_skill != "tech-tutor":
            out_off["skill_id"] = prev_skill
            out_off["focus"] = prev_focus if prev_focus in _VALID_FOCUSES else "metric_card"
        return out_off

    req_params = _extract_tech_tutor_params(coach, skill_id=eff_skill)
    stage = req_params.get("stage") or (prev_stage if prev_stage in _VALID_STAGES else "full")
    depth = req_params.get("depth") or (prev_depth if prev_depth in _VALID_DEPTHS else "standard")
    focus = req_params.get("focus") or (prev_focus if prev_focus in _VALID_FOCUSES else "metric_card")
    eff_note_id = (
        int(study_note_id)
        if isinstance(study_note_id, int) and study_note_id > 0
        else (int(prev_note_id) if isinstance(prev_note_id, int) and prev_note_id > 0 else None)
    )
    switched_note = bool(eff_note_id and prev_note_id and eff_note_id != prev_note_id)
    next_turns = 1 if (not was_active or switched_note or eff_skill != prev_skill) else (prev_turns + 1)
    out_on: dict[str, Any] = {
        "active": True,
        "stage": stage,
        "depth": depth,
        "note_id": eff_note_id,
        "turns": next_turns,
    }
    if eff_skill != "tech-tutor":
        out_on["skill_id"] = eff_skill
        out_on["focus"] = focus
    return out_on


__all__ = [
    "advance_tech_tutor_session_state",
    "apply_persisted_tech_tutor_skill",
    "is_tech_tutor_exit_request",
]
