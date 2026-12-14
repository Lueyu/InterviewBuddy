"""Bind practice feedback to the candidate's final, confirmed words."""
from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .voice_mock_report import VoiceReportEval


def collect_answered_turns(vm: dict[str, Any], confirmations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Preserve individual probes unless a confirmed transcript replaces the whole question."""
    by_order = {c["order_no"]: c for c in confirmations}
    by_title: dict[str, list[int]] = defaultdict(list)
    for order, item in by_order.items():
        by_title[item["title"]].append(order)
    logs = vm.get("turn_logs") or []
    turns: list[dict[str, Any]] = []
    seen: set[int] = set()
    previous = None

    for index, row in enumerate(logs, 1):
        title = str(row.get("title") or row.get("question") or "")
        order = row.get("order_no")
        if "order_no" not in row and title in by_title:
            # Older logs only stored titles. Prefer the confirmed answers on ambiguity.
            if len(by_title[title]) != 1:
                continue
            order = by_title[title][0]
        cal = by_order.get(order)
        answer = str(row.get("transcript") or "").strip()
        question = row.get("question") if previous == (order, title) else title
        previous = (order, title)
        if cal:
            confirmed = cal["transcript"].strip()
            if cal.get("edited") or not confirmed:
                if order in seen:
                    continue
                answer, question = confirmed, title
            seen.add(order)
        if answer:
            turns.append({
                "turn_index": index, "block_id": row.get("block_id") or "general", "title": title[:160],
                "question": str(question or title)[:320], "transcript": answer,
                "assisted": bool(row.get("assisted") or (cal and (cal.get("assisted") or cal.get("edited")))),
            })

    # Directly confirmed text has no matching live turn. Never claim independent evidence for it.
    for order, cal in by_order.items():
        if order not in seen and cal["transcript"].strip():
            title = cal["title"]
            turns.append({
                "turn_index": len(logs) + order, "block_id": "jd_calibration", "title": title[:160],
                "question": title[:320], "transcript": cal["transcript"].strip(), "assisted": True,
            })

    # Bound the model payload without dropping all late turns after a long sequence of probes.
    limit = min(1800, 14400 // max(1, len(turns)))
    for turn in turns:
        if len(turn["transcript"]) > limit:
            turn["transcript"] = turn["transcript"][:limit]
            turn["excerpt"] = True
    return turns


def confirmed_habits(vm: dict[str, Any], turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    text = {t["turn_index"]: t["transcript"] for t in turns}
    return [
        hit for hit in vm.get("habit_hits") or []
        if hit.get("quote") and hit["quote"] in text.get(hit.get("turn"), "")
    ]


def validate_report_evidence(report: VoiceReportEval, turns: list[dict[str, Any]]) -> bool:
    """Reject unverifiable quotations and invalid review references before syncing any assessment."""
    by_index = {t["turn_index"]: t for t in turns}
    quotes = [s.evidence_quote for s in (*report.dimension_scores, *report.skill_assessments)]
    quotes.extend(feedback.quote for feedback in report.delivery_feedback)
    for quote in quotes:
        if not quote.strip() or not any(quote in turn["transcript"] for turn in turns):
            return False
    ids = [review.turn_index for review in report.question_reviews]
    if not ids or len(ids) != len(set(ids)) or not set(ids) <= by_index.keys():
        return False
    for review in report.question_reviews:
        review.question = by_index[review.turn_index]["question"]
    return True
