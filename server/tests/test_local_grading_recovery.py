"""Real PostgreSQL locks, browser-key lifetime and recovery boundaries. No provider requests."""
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import db
from app.domains.assessment import jobs, local_runner, worker
from app.models import ScoringStep, Workspace
from app.platform.runtime.local_byok import LocalByokBundle, bind_local_byok, get_request_local_byok
from test_assessment_reliability import prepared, result_for


@pytest.mark.asyncio
async def test_busy_workspace_does_not_end_browser_grading(db_session, test_workspace, monkeypatch):
    _, run, _ = await prepared(db_session, test_workspace, monkeypatch)
    run.meta = {**run.meta, "ephemeral_local_byok": True}
    await db_session.commit()
    busy, finished = asyncio.Event(), asyncio.Event()
    seen = []
    original = jobs.claim_step
    credentials = LocalByokBundle()

    async def observe(*args, **kwargs):
        claim = await original(*args, **kwargs)
        if claim is None:
            busy.set()
        return claim

    async def evaluate(claim, owner, factory):
        assert get_request_local_byok() is credentials
        async with factory() as writer:
            assert await jobs.complete_step(writer, claim, result_for(claim))
        seen.append(claim.step_id)

    async def finish(_factory):
        finished.set()

    monkeypatch.setattr(jobs, "claim_step", observe)
    monkeypatch.setattr(local_runner, "execute_claim", evaluate)
    monkeypatch.setattr(local_runner, "reconcile", finish)
    async with db.SessionLocal() as other:
        await other.scalar(select(Workspace.id).where(Workspace.id == test_workspace.id).with_for_update())
        with bind_local_byok(credentials):
            assert local_runner.schedule_ephemeral_local_grading(run.id, run.meta)
        await asyncio.wait_for(busy.wait(), 5)
        await other.rollback()
    await asyncio.wait_for(finished.wait(), 8)
    assert len(seen) == 1, "a skipped lock is not an empty queue"
    assert get_request_local_byok() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_lease", [False, True])
async def test_abandoned_ephemeral_step_is_retryable_and_keeps_prior_results(
    db_session, test_workspace, monkeypatch, lost_lease,
):
    exam, run, _ = await prepared(db_session, test_workspace, monkeypatch, count=2)
    run.meta = {**run.meta, "ephemeral_local_byok": True}
    await db_session.commit()
    first = await jobs.claim_step(db_session, "first", only_run_id=run.id)
    assert await jobs.complete_step(db_session, first, result_for(first))
    old = None
    if lost_lease:
        old = await jobs.claim_step(db_session, "lost", only_run_id=run.id)
    rows = list(await db_session.scalars(select(ScoringStep).where(
        ScoringStep.run_id == run.id).order_by(ScoringStep.order_no)))
    past = jobs.now() - timedelta(minutes=10)
    run.updated_at = past
    for step in rows:
        step.updated_at = past
    if lost_lease:
        rows[-1].lease_expires_at = past
    await db_session.commit()
    await worker.reconcile(db.SessionLocal)
    for r in [run, exam, *rows]:
        await db_session.refresh(r)
    assert exam.status == "SCORING_FAILED" and run.status == "FAILED"
    assert (await jobs.view(db_session, run.id))["can_retry"] is True
    assert rows[0].status == "SUCCEEDED" and rows[-1].status == "FAILED"
    if old:
        assert rows[-1].attempts[-1]["outcome"] == "OUTCOME_UNKNOWN"
        assert "计费" in run.error
        assert not await jobs.complete_step(db_session, old, result_for(old))
    await jobs.resume(db_session, test_workspace, exam)
    await db_session.commit()
    resumed = await jobs.view(db_session, run.id)
    assert resumed["questions"][-1]["error"] is None
    await worker.reconcile(db.SessionLocal)
    retry = await jobs.claim_step(db_session, "retry", only_run_id=run.id)
    assert retry and retry.step_id == rows[-1].id
    assert await jobs.complete_step(db_session, retry, result_for(retry))


@pytest.mark.asyncio
@pytest.mark.parametrize("condition", ["remote", "fresh", "leased", "backoff"])
async def test_recovery_respects_live_or_scheduled_work(db_session, test_workspace, monkeypatch, condition):
    exam, run, _ = await prepared(db_session, test_workspace, monkeypatch)
    run.meta = {**run.meta, "ephemeral_local_byok": condition != "remote"}
    step = await db_session.scalar(select(ScoringStep).where(ScoringStep.run_id == run.id))
    if condition != "fresh":
        run.updated_at = step.updated_at = jobs.now() - timedelta(minutes=10)
    if condition == "leased":
        step.status, step.lease_expires_at = "RUNNING", jobs.now() + timedelta(seconds=30)
    if condition == "backoff":
        step.status, step.next_retry_at = "RETRY_WAIT", jobs.now() + timedelta(seconds=30)
    await db_session.commit()
    await worker.reconcile(db.SessionLocal)
    await db_session.refresh(run)
    await db_session.refresh(step)
    assert run.status in jobs.ACTIVE and step.status in jobs.ACTIVE


@pytest.mark.asyncio
async def test_backoff_budget_is_not_shared_across_questions(db_session, test_workspace, monkeypatch):
    from app.ai.eval.rubric_contract import AssessmentJudgeError

    _, run, _ = await prepared(db_session, test_workspace, monkeypatch, count=4)
    run.meta = {**run.meta, "ephemeral_local_byok": True}
    await db_session.commit()
    calls = []

    async def once_per_question(claim, owner, factory):
        async with factory() as writer:
            calls.append(claim.step_id)
            if calls.count(claim.step_id) == 1:
                await jobs.fail_step(writer, claim, AssessmentJudgeError("NETWORK_TRANSIENT", "fixture"))
                step = await writer.get(ScoringStep, claim.step_id)
                step.next_retry_at = jobs.now() + timedelta(seconds=0.2)
                await writer.commit()
            else:
                assert await jobs.complete_step(writer, claim, result_for(claim))

    async def publication_not_under_test(_factory):
        pass

    monkeypatch.setattr(local_runner, "execute_claim", once_per_question)
    monkeypatch.setattr(local_runner, "reconcile", publication_not_under_test)
    await asyncio.wait_for(local_runner._grade(run.id, db.SessionLocal), timeout=15)
    assert len(set(calls)) == 4
    assert all(calls.count(step_id) == 2 for step_id in set(calls))
