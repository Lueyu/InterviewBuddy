"""Only final confirmed answers may contribute to practice reports or memory."""
import json
from types import SimpleNamespace

import pytest

from app.domains.study import voice_mock_report as reports


def _turn(text, **kwargs):
    return {"title": "同名练习", "question": "同名练习", "transcript": text, **kwargs}


def _cal(order, text, **kwargs):
    return {"order_no": order, "title": "同名练习", "transcript": text, **kwargs}


def test_edits_replace_all_superseded_probes_by_stable_order_without_rewriting_logs():
    logs = [_turn("旧的结论", order_no=1), _turn("旧的追问", order_no=1, question="为什么说旧的结论？"),
            _turn("另一个答案", order_no=2, question="你提到旧的追问。\n同名练习"),
            _turn("独立问题", order_no=None, assisted=True)]
    vm = {"turn_logs": logs}
    original = json.dumps(vm, ensure_ascii=False)
    final = [_cal(1, "最终核对", edited=True), _cal(2, "另一个答案")]
    questions = reports._collect_answered_turns(vm, final)
    assert [q["transcript"] for q in questions] == ["最终核对", "另一个答案", "独立问题"]
    assert [q["assisted"] for q in questions] == [True, False, True]
    assert "旧的" not in json.dumps(questions, ensure_ascii=False)
    assert json.dumps(vm, ensure_ascii=False) == original


def test_legacy_turns_match_by_title_once_and_blank_confirmation_drops_its_entire_history():
    vm = {"turn_logs": [_turn("旧稿"), _turn("另一句")]}
    assert reports._collect_answered_turns(vm, [_cal(1, "", edited=True)]) == []
    merged = reports._collect_answered_turns(vm, [_cal(1, "新稿", edited=True)])
    assert len(merged) == 1 and merged[0]["transcript"] == "新稿"
    assert "旧稿" not in str(merged)
    ambiguous = reports._collect_answered_turns(vm, [_cal(1, "甲"), _cal(2, "乙")])
    assert [q["transcript"] for q in ambiguous] == ["甲", "乙"]


def test_no_repeated_transcript_for_unchanged_probes_or_dropped_late_answers():
    vm = {"turn_logs": [_turn(f"答案{i}", order_no=1) for i in range(15)]}
    joined = "\n".join(t["transcript"] for t in vm["turn_logs"])
    rows = reports._collect_answered_turns(vm, [_cal(1, joined, assisted=True)])
    assert len(rows) == 15 and all(r["assisted"] for r in rows)
    assert all("confirmed_transcript" not in t for t in rows)
    assert [r["turn_index"] for r in rows] == list(range(1, 16))


def test_confirmed_scope_limits_habit_evidence_to_its_own_turn():
    logs = [_turn("已修订", order_no=1), _turn("没改的口头语", order_no=2)]
    hits = [{"habit_id": "old", "quote": "已修订", "turn": 1},
            {"habit_id": "ok", "quote": "口头语", "turn": 2},
            {"habit_id": "mismatch", "quote": "口头语", "turn": 1}]
    vm = {"turn_logs": logs, "habit_hits": hits}
    rows = reports._collect_answered_turns(vm, [_cal(1, "", edited=True), _cal(2, "没改的口头语")])
    assert reports.confirmed_habits(vm, rows) == [hits[1]]


@pytest.mark.parametrize("failure", ["quote", "skill", "feedback", "index", "duplicate", "missing"])
def test_report_rejects_hallucinated_evidence_and_duplicate_review(failure):
    report = SimpleNamespace(
        dimension_scores=[SimpleNamespace(evidence_quote="真实")],
        skill_assessments=[SimpleNamespace(evidence_quote="作答")],
        delivery_feedback=[SimpleNamespace(quote="真实作答")],
        question_reviews=[SimpleNamespace(turn_index=1, question="改写的题目")],
    )
    rows = reports._collect_answered_turns({"turn_logs": [_turn("真实作答")]}, [])
    assert reports.validate_report_evidence(report, rows)
    assert report.question_reviews[0].question == "同名练习"
    if failure == "quote":
        report.dimension_scores[0].evidence_quote = "没说过"
    elif failure == "skill":
        report.skill_assessments[0].evidence_quote = "同名练习"
    elif failure == "feedback":
        report.delivery_feedback[0].quote = "换个说法"
    elif failure == "index":
        report.question_reviews[0].turn_index = 3
    elif failure == "duplicate":
        report.question_reviews *= 2
    else:
        report.dimension_scores[0].evidence_quote = " "
    assert not reports.validate_report_evidence(report, rows)
