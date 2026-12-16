"""Evidence retained by old reports, import lock order and full-batch deadlines."""
from copy import deepcopy

import pytest
from sqlalchemy import text

from app import db
from app.domains.assessment.report_scores import restore_report_scores, score_diagnosis
from app.domains.bank import autonomous_curation as curation
from app.domains.learning.memory_changes import apply_memory_import_diff


@pytest.mark.parametrize("missing", [False, True])
def test_historical_group_reclassification_does_not_reinterpret_missing_snapshots(missing):
    groups = [{"skill_key": key, "skill_name": key.upper(), "ratio": ratio, "order_nos": [i]}
              for i, (key, ratio) in enumerate([("a", 0.6), ("b", 0.8)], 1)]
    historical = score_diagnosis(groups, {"a": (3.5, "KNOWN"), "b": (None if missing else 4, "OBSERVED")}, has_tasks=False)
    rows = [{"order_no": i, "skill_key": key, "answer": {
        "points": points, "max_points": 5, "verdict": "PARTIAL",
    }} for i, key, points in ((1, "a", 2.975), (2, "b", 3.975))]
    report = {"questions": deepcopy(rows), "overall": historical, "skill_breakdown": groups}
    restore_report_scores(report)
    assert report["questions"] == rows
    assert historical["mid"] == ["B"] and historical["weak"] == ["A"]
    assert ("独立证据不足" in historical["conclusion"]) is missing
    assert historical["priority"]["current_level"] == 3.5
    assert "59.5%" in historical["priority"]["advice"]
    saved = deepcopy(report)
    restore_report_scores(report)
    assert report == saved


@pytest.mark.asyncio
async def test_import_takes_workspace_memory_lock_until_commit(db_session, test_workspace):
    workspace_id = test_workspace.id
    await db_session.commit()
    async with db.SessionLocal() as other:
        query = text("SELECT pg_try_advisory_xact_lock(20261116, :ws)")
        args = {"ws": workspace_id}
        assert await other.scalar(query, args)
        await other.commit()
        result = await apply_memory_import_diff(db_session, workspace_id, {
            "added": [{"mtype": "Preference", "tier": "long_term", "content": "导入后按原始证据逐条验证。"}]
        })
        assert result["counts"]["added"] == 1
        assert not await other.scalar(query, args)
        await db_session.commit()
        assert await other.scalar(query, args)


def test_import_deadline_covers_all_eight_review_batches_and_image_preprocessing():
    plain = curation.curation_timeout([])
    assert plain > 8 * 75
    assert curation.curation_timeout([("notes.pdf", bytearray())]) == plain
    assert curation.curation_timeout([("image.PNG", bytearray())] * 12) >= plain + 4 * 120


@pytest.mark.asyncio
async def test_import_budget_covers_provider_schema_rejection_and_repair(monkeypatch):
    import json
    from types import SimpleNamespace
    from app.ai.llm import structured_output

    calls = []
    # The endpoint capability cache can expire or evict between batches.
    monkeypatch.setattr(structured_output, "_is_endpoint_schema_unsupported", lambda _: False)
    monkeypatch.setattr(structured_output, "_mark_endpoint_schema_unsupported", lambda _: None)
    monkeypatch.setattr(structured_output, "resolve_dialect", lambda *_: SimpleNamespace(supports_json_schema=True))

    async def complete(messages, **kwargs):
        calls.append(kwargs["total_timeout"])
        if "response_format" in kwargs:
            return SimpleNamespace(ok=False, error={"kind": "http", "status": 400, "schema_rejected": True})
        assert kwargs["json_mode"]
        valid = {"decisions": [
            {"index": i, "ai_action": "SKIP", "confidence": 0.8, "rationale": "duplicate",
             "skill_key": next(iter(curation.SKILL_TOPIC))} for i in range(1, 6)
        ]}
        content = json.dumps(valid) if messages[-2]["role"] == "assistant" else "{}"
        return SimpleNamespace(ok=True, content=content, finish_reason="stop", error=None)

    monkeypatch.setattr(curation.default_llm_adapter, "complete", complete)
    decisions = await curation.evaluate_question_for_curation(
        [{"title": f"question {i}", "answer": ""} for i in range(40)],
        projects=[], memories=[], target_jd={}, existing_titles=[], cfg={"model": "fixture"},
        workspace_id=1, task_id="coverage",
    )
    assert len(decisions) == 40 and calls == [75] * 24
    assert curation.curation_timeout([]) >= sum(calls) + 180
