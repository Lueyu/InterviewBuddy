"""Derive skill scores from one scoring generation, without changing evidence."""
from __future__ import annotations

from collections import Counter
from math import isfinite
from typing import NamedTuple


class Mark(NamedTuple):
    points: float | None
    limit: float
    verdict: str | None


def _number(value: object) -> bool:
    return type(value) in (int, float) and isfinite(value)


def score_totals(marks: list[Mark]) -> dict:
    verdicts = {"CORRECT": 0, "PARTIAL": 0, "WRONG": 0}
    earned, maximum = 0.0, 0.0
    for points, limit, verdict in marks:
        if not _number(limit) or limit <= 0:
            continue
        maximum += limit
        if verdict in verdicts and _number(points) and 0 <= points <= limit:
            verdicts[verdict] += 1
            earned += points
    complete = bool(marks) and sum(verdicts.values()) == len(marks)
    return {
        "verdicts": verdicts,
        "scoring_complete": complete,
        "earned": earned if complete else None,
        "max": maximum,
        "ratio": earned / maximum if complete else None,
        # Same presentation precision as the worker's overall exam score.
        "percentage": round(100 * earned / maximum, 1) if complete else None,
    }


def successful_orders(task: dict | None) -> set[int]:
    return {step["order_no"] for step in (task or {}).get("questions", []) if step["status"] == "SUCCEEDED"}


def sort_scores(groups: list[dict]) -> None:
    groups.sort(key=lambda group: group["ratio"] if group["ratio"] is not None else -1)


def _recalculate_groups(report: dict) -> bool:
    """Correct legacy double rounding in a detached copy using only that report's questions."""
    groups = report.get("skill_breakdown") or []
    rows = report.get("questions") or []
    if not rows or not groups or all("percentage" in group for group in groups):
        return False
    by_order = {row["order_no"]: row for row in rows}
    orders = [n for group in groups for n in group.get("order_nos", [])]
    if len(by_order) != len(rows) or Counter(orders) != Counter(by_order.keys()):
        return False  # Older formats without a verifiable link to individual marks.
    task = report.get("scoring_task")
    succeeded = successful_orders(task) if task else set(by_order)
    for group in groups:
        marks = []
        for number in group["order_nos"]:
            row = by_order[number]
            answer = row.get("answer") or {}
            verified = (number in succeeded and (row.get("skill_key") or "") == group["skill_key"]
                        and not (answer.get("feedback") or {}).get("error"))
            marks.append(Mark(answer.get("points") if verified else None,
                              answer.get("max_points"), answer.get("verdict")))
        group.update(score_totals(marks))
    sort_scores(groups)
    return True


def score_diagnosis(
    breakdown: list[dict], estimates: dict[str, tuple[float | None, str]], *, has_tasks: bool
) -> dict:
    """确定性诊断结论(无 LLM 也成立): 覆盖域/强项/薄弱/优先行动。"""
    assessed = [g for g in breakdown if g["ratio"] is not None and g.get("skill_key")]
    strong = [g for g in assessed if g["ratio"] >= 0.8]
    mid = [g for g in assessed if 0.6 <= g["ratio"] < 0.8]
    weak = [g for g in assessed if g["ratio"] < 0.6]
    weakest = weak[0] if weak else (mid[0] if mid else (assessed[0] if assessed else None))

    parts: list[str] = []
    if assessed:
        parts.append(f"本次诊断覆盖了 {len(assessed)} 个能力域：{'、'.join(g['skill_name'] for g in assessed)}。")
    if any(not g.get("skill_key") for g in breakdown):
        parts.append("未归属能力域的题目只保留得分，不据此判断单项能力。")
    if strong:
        parts.append(f"本次题目中，{'、'.join(g['skill_name'] for g in strong)} 得分率较高。")
    if mid:
        parts.append(f"本次题目中，{'、'.join(g['skill_name'] for g in mid)} 仍有缺失评分项。")
    if weak:
        parts.append(f"本次题目中，{'、'.join(g['skill_name'] for g in weak)} 得分率较低，需针对缺失评分项练习。")
    else:
        parts.append("这些结果仅描述本次作答；整体能力需要多道独立题目的有效证据。")
    if any(estimates.get(g["skill_key"], (None, ""))[0] is None for g in assessed):
        parts.append("独立证据不足，暂不能判断整体能力水平。")

    priority: dict | None = None
    if weakest is not None:
        percentage = weakest.get("percentage", round(100 * weakest["ratio"], 1))
        cur, status = estimates.get(weakest["skill_key"], (None, "UNKNOWN"))
        priority = {
            "skill_key": weakest["skill_key"],
            "skill_name": weakest["skill_name"],
            "ratio": weakest["ratio"],
            "current_level": cur,
            "status": status,
            "advice": (
                (f"优先补「{weakest['skill_name']}」：" if weakest['ratio'] < 1 else
                 f"继续验证「{weakest['skill_name']}」：本次没有记录缺失评分项。")
                + f"本次得分率 {percentage:g}%，"
                + (f"当前能力估计为 {cur:.1f}/5。" if cur is not None else "整体能力仍未知；当前观察已记录，需更多独立题目验证。")
                + (" 已关联本次缺失评分项的学习任务。" if has_tasks else "")
            ),
        }

    return {
        "conclusion": "".join(parts),
        "strong": [g["skill_name"] for g in strong],
        "mid": [g["skill_name"] for g in mid],
        "weak": [g["skill_name"] for g in weak],
        "priority": priority,
    }


def restore_report_scores(report: dict) -> None:
    """Refresh derived fields only. Never read today's questions or profile into a past report."""
    if not _recalculate_groups(report) or not report.get("overall"):
        return
    overall = report["overall"]
    prior = overall.get("priority") or {}
    estimates = {}
    if prior.get("skill_key"):
        estimates[prior["skill_key"]] = (prior.get("current_level"), prior.get("status", "UNKNOWN"))
    updated = score_diagnosis(report["skill_breakdown"], estimates, has_tasks=bool(report.get("learning_tasks")))
    if any(overall.get(k) != updated[k] for k in ("strong", "mid", "weak")):
        for k in ("strong", "mid", "weak", "conclusion"):
            overall[k] = updated[k]
    priority = updated["priority"]
    if (priority and prior.get("skill_key") == priority["skill_key"] and prior.get("ratio") is not None
            and (prior["ratio"] == 1) == (priority["ratio"] == 1)):
        percentage = next(g["percentage"] for g in report["skill_breakdown"] if g["skill_key"] == prior["skill_key"])
        prior["advice"] = (prior.get("advice") or "").replace(
            f"本次得分率 {int(prior['ratio'] * 100)}%", f"本次得分率 {percentage:g}%"
        )
        prior["ratio"] = priority["ratio"]
    else:
        overall["priority"] = priority
