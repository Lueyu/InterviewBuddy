"""Browser-only lifecycle, using real PostgreSQL sessions and no provider calls."""
import asyncio
from contextvars import ContextVar
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.ai.eval.rubric_contract import AssessmentJudgeError
from app.domains.assessment import jobs, local_runner
from app.domains.study import notes
from app.models import ScoringStep
from app.platform.runtime.local_byok import LocalByokBundle, bind_local_byok, get_request_local_byok
from test_assessment_reliability import prepared, result_for
from test_study_notes import conversation


async def local_run(session, ws, monkeypatch, count=1):
    exam, run, cfg = await prepared(session, ws, monkeypatch, count=count)
    run.meta = {**run.meta, "ephemeral_local_byok": True}
    await session.commit()
    return exam, run, cfg


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["shutdown", "exception"])
async def test_local_grading_one_runner_no_inherited_session_and_interruption(
    db_session, test_workspace, monkeypatch, failure,
):
    exam, run, _ = await local_run(db_session, test_workspace, monkeypatch, count=2)
    started, release = asyncio.Event(), asyncio.Event()
    context = ContextVar("unrelated_request", default=None)
    seen = []
    bundle = LocalByokBundle(llm={"model": "fixture"})

    async def execute(claim, owner, factory):
        seen.append((owner, context.get(), get_request_local_byok(), claim))
        started.set()
        await release.wait()
        raise RuntimeError("private upstream body")

    monkeypatch.setattr(local_runner, "execute_claim", execute)
    context.set("unrelated request")
    try:
        with bind_local_byok(bundle):
            assert local_runner.schedule_ephemeral_local_grading(run.id, run.meta)
            assert not local_runner.schedule_ephemeral_local_grading(run.id, run.meta)
        await asyncio.wait_for(started.wait(), 5)
        assert seen[0][1:3] == (None, bundle)
        assert seen[0][0] != f"local-byok-{run.id}"
        async with db.SessionLocal() as other:
            assert not await jobs.claim_step(other, "another-process", only_run_id=run.id, local_epoch="")
        if failure == "exception":
            release.set()
            await asyncio.wait_for(local_runner._active[run.id].task, 8)
    finally:
        await local_runner.shutdown_local_grading()
    assert len(seen) == 1 and run.id not in local_runner._active
    for item in (exam, run):
        await db_session.refresh(item)
    rows = (await db_session.scalars(select(ScoringStep).where(
        ScoringStep.run_id == run.id).order_by(ScoringStep.order_no).execution_options(populate_existing=True))).all()
    assert run.status == "FAILED" and exam.status == "SCORING_FAILED"
    assert rows[0].attempts[-1]["outcome"] == "OUTCOME_UNKNOWN"
    assert all(x.status == "FAILED" and not x.lease_owner and not x.lease_expires_at for x in rows)
    assert "private upstream body" not in str(run.error)
    assert not await jobs.complete_step(db_session, seen[0][-1], result_for(seen[0][-1]))


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("to_browser", [True, False])
async def test_resume_switches_executor_only_for_identical_judge(db_session, test_workspace, monkeypatch, active, to_browser):
    exam, run, config = await prepared(db_session, test_workspace, monkeypatch)
    run.meta = {**run.meta, "ephemeral_local_byok": not to_browser, "local_grading_epoch": "old"}
    step = await db_session.scalar(select(ScoringStep).where(ScoringStep.run_id == run.id))
    if not active:
        step.status = run.status = "FAILED"
        exam.status = "SCORING_FAILED"
    await db_session.commit()
    config["source"] = "local_byok" if to_browser else "byok"
    with bind_local_byok(LocalByokBundle() if to_browser else None):
        config["model"] = "wrong-judge"
        with pytest.raises(ValueError):
            await jobs.resume(db_session, test_workspace, exam)
        config["model"] = "assessment-fixture"
        await jobs.resume(db_session, test_workspace, exam)
        await db_session.commit()
    await db_session.refresh(run)
    assert run.meta["ephemeral_local_byok"] is to_browser
    assert not await jobs.claim_step(db_session, "stale", only_run_id=run.id, local_epoch="old")
    if to_browser:
        assert run.meta["local_grading_epoch"] and run.meta["local_grading_epoch"] != "old"
        assert run.meta["local_grading_owner"] == jobs.browser_owner(run.meta["local_grading_epoch"])
        assert await jobs.claim_step(db_session, run.meta["local_grading_owner"], only_run_id=run.id,
                                     local_epoch=run.meta["local_grading_epoch"])
    else:
        assert await jobs.claim_step(db_session, "durable")


@pytest.mark.asyncio
async def test_scheduled_backoff_does_not_count_as_idle_and_excessive_wait_fails_closed(
    db_session, test_workspace, monkeypatch,
):
    _, run, _ = await local_run(db_session, test_workspace, monkeypatch)
    initial = jobs.now()
    elapsed = 0.0
    calls = []

    async def advance(seconds):
        nonlocal elapsed
        elapsed += seconds
        assert elapsed < 160

    async def execute(claim, owner, factory):
        calls.append(elapsed)
        wait = 135 if len(calls) == 1 else 86400
        async with factory() as writer:
            assert await jobs.fail_step(writer, claim, AssessmentJudgeError(
                "RATE_LIMITED", "throttled", request_meta={"retry_after": wait}
            ))

    monkeypatch.setattr(local_runner, "execute_claim", execute)
    monkeypatch.setattr(jobs, "now", lambda: initial + timedelta(seconds=elapsed))
    monkeypatch.setattr(local_runner, "asyncio", SimpleNamespace(
        get_running_loop=lambda: SimpleNamespace(time=lambda: elapsed), sleep=advance,
    ))
    await local_runner._grade(run.id, db.SessionLocal)
    await db_session.refresh(run)
    assert len(calls) == 2 and calls[0] == 0 and calls[1] >= 135
    assert run.status == "FAILED" and run.error_category == "RATE_LIMITED"
    assert (await jobs.view(db_session, run.id))["can_retry"]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [True, False])
async def test_local_notes_bind_only_selected_model_and_drain_on_shutdown(db_session, test_workspace, monkeypatch, start):
    chat, _, message = await conversation(db_session, test_workspace)
    context = ContextVar("unrelated_note_context", default=None)
    context.set("must stay outside")
    entered = asyncio.Event()
    observed = []

    async def generate(*args, **kwargs):
        observed.append((context.get(), get_request_local_byok()))
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(notes, "generate_note", generate)
    try:
        with bind_local_byok(LocalByokBundle(llm={"model": "primary"}, tts={"model": "speech"})):
            job = await notes.enqueue(db_session, test_workspace.id, chat.id, "local-drain", None, message.id)
        if start:
            await asyncio.wait_for(entered.wait(), 5)
            assert observed[0][0] is None and observed[0][1].llm["model"] == "primary"
            assert observed[0][1].tts is None
    finally:
        await notes.shutdown_local_notes()
    await db_session.refresh(job)
    assert job.status == "FAILED" and job.error and not job.lease_until and not notes._local_jobs
    assert not await notes.finish_job(db_session, job.id, job.generation, error="late")


@pytest.mark.asyncio
async def test_grading_shutdown_before_first_turn_cannot_strand_a_run(db_session, test_workspace, monkeypatch):
    exam, run, _ = await local_run(db_session, test_workspace, monkeypatch)
    with bind_local_byok(LocalByokBundle(llm={"model": "primary"})):
        assert local_runner.schedule_ephemeral_local_grading(run.id, run.meta)
    await local_runner.shutdown_local_grading()
    assert not local_runner._active
    for item in (run, exam):
        await db_session.refresh(item)
    assert run.status == "FAILED" and exam.status == "SCORING_FAILED"
    step = await db_session.scalar(select(ScoringStep).where(ScoringStep.run_id == run.id))
    assert step.status == "FAILED" and not step.attempts and not step.lease_owner


@pytest.mark.asyncio
async def test_grading_drops_unrelated_credentials_and_failed_bundle_before_cleanup(monkeypatch):
    import gc
    import weakref

    selected, released = [], []

    async def fail(run_id, factory, runner, bundle):
        selected.append((weakref.ref(bundle), bundle.tts is None and not bundle.models, bundle.llm["model"]))
        raise OSError("lease error")

    async def cleanup(*args):
        gc.collect()
        released.append(selected[0][0]() is None)

    monkeypatch.setattr(local_runner, "_grade", fail)
    monkeypatch.setattr(local_runner, "_interrupt", cleanup)
    with bind_local_byok(LocalByokBundle(llm={"model": "primary"}, models=({"model": "other"},), tts={"model": "tts"})):
        assert local_runner.schedule_ephemeral_local_grading(23, {"ephemeral_local_byok": True})
    await local_runner._active[23].task
    assert selected[0][1:] == (True, "primary")
    assert released == [True]
    assert not local_runner._active


@pytest.mark.asyncio
async def test_wall_clock_skew_cannot_renew_an_idle_browser_grant_forever(monkeypatch):
    elapsed = 0.0

    async def advance(seconds):
        nonlocal elapsed
        elapsed += seconds
        assert elapsed <= 721

    async def pending(*args):
        return 135

    async def busy(*args, **kwargs):
        return None

    monkeypatch.setattr(local_runner, "_pending_delay", pending)
    monkeypatch.setattr(jobs, "claim_step", busy)
    monkeypatch.setattr(local_runner, "asyncio", SimpleNamespace(
        get_running_loop=lambda: SimpleNamespace(time=lambda: elapsed), sleep=advance,
    ))
    with pytest.raises(TimeoutError):
        await local_runner._grade(42, db.SessionLocal)
    assert 135 <= elapsed <= 720


@pytest.mark.asyncio
@pytest.mark.parametrize("between", ["backoff", "queued"])
async def test_duplicate_process_cannot_interrupt_or_take_over_between_calls(
    db_session, test_workspace, monkeypatch, between,
):
    _, run, _ = await local_run(db_session, test_workspace, monkeypatch, count=2 if between == "queued" else 1)
    claim = await jobs.claim_step(db_session, "first", only_run_id=run.id, local_epoch="")
    if between == "backoff":
        assert await jobs.fail_step(db_session, claim, AssessmentJudgeError(
            "RATE_LIMITED", "throttled", request_meta={"retry_after": 135},
        ))
    else:
        assert await jobs.complete_step(db_session, claim, result_for(claim))
    # A second process may still have the original, pre-claim run metadata.
    observer = local_runner._Runner("duplicate", "")
    await local_runner._interrupt(run.id, observer, db.SessionLocal)
    await db_session.refresh(run)
    assert run.status in jobs.ACTIVE
    at = jobs.now() + timedelta(seconds=136)
    assert not await jobs.claim_step(db_session, observer.owner, only_run_id=run.id, local_epoch="", at=at)
    resumed = await jobs.claim_step(db_session, "first", only_run_id=run.id, local_epoch="", at=at)
    assert resumed and resumed.owner == "first"
    assert await jobs.complete_step(db_session, resumed, result_for(resumed))


@pytest.mark.asyncio
async def test_new_browser_grant_rejects_other_process_even_before_first_claim(
    db_session, test_workspace, monkeypatch,
):
    _, run, _ = await local_run(db_session, test_workspace, monkeypatch)
    with bind_local_byok(LocalByokBundle(llm={"model": "fixture"})):
        run.meta = {**run.meta, **jobs._execution_meta({"source": "local_byok"})}
        await db_session.commit()
        epoch = run.meta["local_grading_epoch"]
        with monkeypatch.context() as other:
            other.setattr(jobs, "browser_owner", lambda _: "other-process")
            assert not local_runner.schedule_ephemeral_local_grading(run.id, run.meta)
        await local_runner._interrupt(run.id, local_runner._Runner("other-process", epoch), db.SessionLocal)
        await db_session.refresh(run)
        assert run.status in jobs.ACTIVE
        assert not await jobs.claim_step(db_session, "other-process", only_run_id=run.id, local_epoch=epoch)
        assert await jobs.claim_step(db_session, run.meta["local_grading_owner"], only_run_id=run.id, local_epoch=epoch)
