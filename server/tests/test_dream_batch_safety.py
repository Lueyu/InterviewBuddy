"""Memory consolidation, delayed approval and whole-batch reversal against isolated PG."""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.ai.harness.tools.registry import AgentToolContext
from app.ai.memory.long_term import dreaming
from app.domains.config_control.audit import undo_config_audit
from app.models import ConfigAuditLog, LearningTask, MemoryItem


async def _pair(db, ws):
    rows = [MemoryItem(workspace_id=ws.id, mtype="CareerGoal", source="USER", content=content,
                       slot_key="career_target_role", status="ACTIVE", freshness="CURRENT")
            for content in ("我目前在找上海的项目管理岗。", "我希望新的面试安排在周五。")]
    db.add_all(rows)
    await db.flush()
    return rows


async def _plan(db, ws):
    proposals, *_ = await dreaming._phase1_consolidate_and_link(
        db, ws, now=datetime.now(timezone.utc), adapter=None, llm_config=None,
        tracker=dreaming.DreamBudgetTracker(budget=10000),
    )
    return proposals


async def _apply(db, ws, proposals):
    return await dreaming._apply_batch_and_audit(
        db, AgentToolContext(workspace_id=ws.id, is_owner=True), proposals,
        risk_tier="T2", summary="Batch", target_ref="batch", run_id="dream-run",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["ADD", "NOOP", "SUPERSEDE"])
async def test_conflicts_need_an_explicit_match_to_the_reviewed_row(db_session, test_workspace, monkeypatch, decision):
    older, newer = await _pair(db_session, test_workspace)
    resolve = AsyncMock(return_value={"mode": "llm_schema", "decision": decision, "confidence": .98,
                                      "target_memory_id": newer.id if decision == "SUPERSEDE" else older.id})
    monkeypatch.setattr(dreaming, "resolve_memory_conflict_nli", resolve)
    proposals, count, linked = await dreaming._phase1_consolidate_and_link(
        db_session, test_workspace, now=datetime.now(timezone.utc), adapter=object(), llm_config={"model": "test"},
        tracker=dreaming.DreamBudgetTracker(budget=1000),
    )
    resolve.assert_awaited_once()
    assert proposals == [] and count == linked == 0
    assert older.status == newer.status == "ACTIVE"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["prior", "replacement", "removed", "different_target"])
async def test_pending_maintenance_cannot_retire_changed_or_unrelated_rows(db_session, test_workspace, change):
    prior, newer = await _pair(db_session, test_workspace)
    plan = await _plan(db_session, test_workspace)
    assert len(plan) == 1
    if change == "different_target":
        plan[0]["new_id"] = prior.id
    elif change == "removed":
        prior.status = "DISMISSED"
    else:
        (prior if change == "prior" else newer).revision += 1
    await db_session.flush()
    with pytest.raises(HTTPException) as error:
        await _apply(db_session, test_workspace, plan)
    assert error.value.status_code == 409
    assert prior.status == ("DISMISSED" if change == "removed" else "ACTIVE")
    assert newer.status == "ACTIVE"


def _observation():
    return {"kind": "memory_candidate", "action": "create_memory", "mtype": "KnowledgeGapSignal",
            "content": "薄弱信号：索引缺少离线重建时的版本校验依据"}


def _retest():
    return {"kind": "plan_task", "action": "create_retest_task", "task_kind": "RETEST",
            "title": "复测：版本校验", "due_date": (date.today() + timedelta(days=1)).isoformat(),
            "est_minutes": 15, "why_ref": "fixture-gap"}


@pytest.mark.asyncio
async def test_already_present_memory_is_not_reclassified_as_a_reversible_creation(db_session, test_workspace):
    existing = MemoryItem(workspace_id=test_workspace.id, mtype="KnowledgeGapSignal", source="USER",
                          content=_observation()["content"], status="ACTIVE", freshness="CURRENT")
    db_session.add(existing)
    await db_session.flush()
    audit_id, count = await _apply(db_session, test_workspace, [_observation(), _retest()])
    assert count == 1
    await undo_config_audit(db_session, test_workspace, audit_id, is_owner=True)
    await db_session.refresh(existing)
    assert existing.status == "ACTIVE" and existing.mention_count == 1
    assert not await db_session.scalar(select(LearningTask).where(LearningTask.workspace_id == test_workspace.id))


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [None, "task", "memory"])
async def test_undo_all_changes_or_none_when_any_result_has_changed(db_session, test_workspace, edited):
    audit_id, count = await _apply(db_session, test_workspace, [_observation(), _retest()])
    assert count == 2
    query = select(LearningTask).where(LearningTask.workspace_id == test_workspace.id)
    mem_query = select(MemoryItem).where(MemoryItem.workspace_id == test_workspace.id)
    task = await db_session.scalar(query)
    memory = await db_session.scalar(mem_query)
    assert memory.status == "ACTIVE" and task.status == "PENDING"
    if edited:
        if edited == "task":
            task.title = "Edited after review"
        else:
            memory.revision += 1
        await db_session.flush()
        with pytest.raises(HTTPException) as error:
            await undo_config_audit(db_session, test_workspace, audit_id, is_owner=True)
        assert error.value.status_code == 409
        assert (await db_session.get(ConfigAuditLog, audit_id)).undone_at is None
        assert (await db_session.scalar(mem_query)).status == "ACTIVE"
        assert await db_session.scalar(query)
    else:
        assert (await undo_config_audit(db_session, test_workspace, audit_id, is_owner=True))["ok"]
        assert (await db_session.scalar(mem_query)).status == "DISMISSED"
        assert not await db_session.scalar(query)
        assert (await undo_config_audit(db_session, test_workspace, audit_id, is_owner=True))["already_undone"]


@pytest.mark.asyncio
async def test_distinct_observations_survive_together_and_repeated_batch_is_a_noop(db_session, test_workspace):
    other = {**_observation(), "content": _observation()["content"] + "及批次校验依据"}
    plan = [_observation(), other, _retest()]
    first, n = await _apply(db_session, test_workspace, plan)
    assert n == 3
    second, n = await _apply(db_session, test_workspace, plan)
    assert n == 0 and not (await db_session.get(ConfigAuditLog, second)).undo_supported
    query = select(MemoryItem).where(MemoryItem.workspace_id == test_workspace.id, MemoryItem.status == "ACTIVE")
    assert len(list(await db_session.scalars(query))) == 2
    assert (await undo_config_audit(db_session, test_workspace, first, is_owner=True))["ok"]
    assert not await db_session.scalar(query)
    assert not await db_session.scalar(select(LearningTask).where(LearningTask.workspace_id == test_workspace.id))


@pytest.mark.asyncio
async def test_dream_card_reports_persisted_undo_and_keeps_user_pair_for_review(db_session, test_workspace):
    from app.ai.harness.tools import approve_tool_invocation
    from app.domains.learning.dream_report import get_latest_dream_report

    prior, replacement = await _pair(db_session, test_workspace)
    test_workspace.preferences = {"memory": {"edit_approval": "auto"}}
    report = await dreaming.run_workspace_dream(db_session, test_workspace, force=True)
    assert report["tool_invocation_id"] and prior.status == "ACTIVE"
    assert report["tool_proposal"]["diff_fields"] == [
        {"label": "更新记忆", "before": prior.content, "after": replacement.content},
    ]
    await approve_tool_invocation(db_session, test_workspace.id, report["tool_invocation_id"], channel="web")
    current = (await get_latest_dream_report(db_session, test_workspace))["tool_proposal"]
    assert not current["undone"] and current["undo_supported"]
    assert prior.status == "SUPERSEDED" and prior.superseded_by == replacement.id
    await undo_config_audit(db_session, test_workspace, current["audit_id"], is_owner=True)
    current = (await get_latest_dream_report(db_session, test_workspace))["tool_proposal"]
    assert current["undone"] and not current["undo_supported"]
    assert prior.status == "ACTIVE" and prior.superseded_by is None

    from app.models import ToolInvocation

    proposal = await db_session.get(ToolInvocation, report["tool_invocation_id"])
    proposal.arguments_json = {**proposal.arguments_json, "run_id": "other"}
    await db_session.flush()
    assert (await get_latest_dream_report(db_session, test_workspace))["tool_proposal"] is None


def test_approval_preview_includes_every_pending_change():
    changes = [_observation() for _ in range(9)] + [_retest()]
    fields = dreaming._review_fields(changes)
    assert len(fields) == len(changes)
    assert fields[-1] == {"label": "复测任务", "before": "—", "after": changes[-1]["title"]}
