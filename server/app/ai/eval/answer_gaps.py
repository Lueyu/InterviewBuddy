"""Read criterion-level observations without changing the grade or frozen rubric."""
from __future__ import annotations

import re


def point_title(value) -> str:
    text = value.get("title") if isinstance(value, dict) else value
    return re.sub(r"^(?:要点|评分项)\s*[:：]\s*", "", text.strip()) if isinstance(text, str) else ""


def missed_criteria(rubric: dict, feedback: dict) -> list:
    missed = feedback.get("missed_points")
    if not isinstance(missed, list) or not isinstance(rubric, dict):
        return []
    rows = rubric.get("criteria") or rubric.get("points") or []
    if not isinstance(rows, list):
        return []
    by_key = {point_title(row).casefold(): row for row in rows if point_title(row)}
    return [by_key[key] for item in missed if (key := point_title(item).casefold()) in by_key]


def criterion_observation(criterion, feedback: dict) -> tuple[dict | None, str]:
    cid = criterion.get("criterion_id") if isinstance(criterion, dict) else None
    scores = feedback.get("criterion_scores") or []
    if not isinstance(scores, list):
        return None, "本题评分项尚未满足。"
    result = next((r for r in scores if isinstance(r, dict) and cid and r.get("criterion_id") == cid), None)
    if result:
        reasons = [result.get("why_not_higher"), result.get("reasoning_summary")]
        missing = result.get("missing_points")
        if isinstance(missing, list):
            reasons.extend(missing)
    elif not scores and len(feedback.get("missed_points") or []) == 1:
        reasons = [feedback.get("judge_reasoning"), feedback.get("advice")]
    else:
        reasons = []
    for value in reasons:
        if isinstance(value, str) and value.strip():
            return result, value.strip()
    return result, "本题评分项尚未满足。"
