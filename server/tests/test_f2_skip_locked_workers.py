"""Real PostgreSQL 18 multi-worker concurrency, SKIP LOCKED, and fencing-token tests (KNOWN_ISSUES F2)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_assessment_reliability import prepared as prepare_assessment
from test_assessment_reliability import result_for as assessment_result_for

from app.config import get_settings
from app.domains.assessment import jobs as assessment_jobs
from app.domains.podcast import jobs as podcast_jobs
from app.domains.project import jobs as project_jobs
from app.models import (
    AnalysisStep,
    Exam,
    Project,
    Question,
    ScoringStep,
    Workspace,
)
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastSource
from app.platform.runtime import job_queue as jq


async def _create_workspace(session) -> Workspace:
    ws = Workspace(slug="f2-" + uuid4().hex[:12], name="F2 concurrency ws", is_demo=False)
    session.add(ws)
    await session.commit()
    return ws


async def _create_ready_project_steps(
    session,
    ws_id: int,
    count: int,
    *,
    uses_model: bool = False,
) -> tuple[int, int, list[int]]:
    project = Project(
        workspace_id=ws_id,
        name=f"F2 Project {uuid4().hex[:6]}",
        owner="f2",
        repo=f"repo-{uuid4().hex[:6]}",
        branch="main",
        repo_url="https://github.com/f2/repo",
        meta={"kind": "github"},
    )
    session.add(project)
    await session.commit()
    run = await project_jobs.enqueue(session, project, request_key=f"f2-{uuid4().hex}")
    await session.flush()
    await session.execute(
        update(AnalysisStep)
        .where(AnalysisStep.run_id == run.id, AnalysisStep.step_key == "resolve")
        .values(status="SUCCEEDED", output_json={"revision": "a" * 40})
    )
    specs = [
        {
            "key": f"parallel:{idx}",
            "stage": "analyze_module" if uses_model else "resolve",
            "requires": ["resolve"],
            "uses_model": uses_model,
            "payload": {"idx": idx},
        }
        for idx in range(count)
    ]
    await project_jobs.ensure_steps(session, run, specs)
    await session.commit()
    project_id, run_id = project.id, run.id
    step_ids = list(
        (
            await session.scalars(
                select(AnalysisStep.id)
                .where(AnalysisStep.run_id == run_id, AnalysisStep.step_key.like("parallel:%"))
                .order_by(AnalysisStep.id)
            )
        ).all()
    )
    return project_id, run_id, step_ids


@pytest.mark.asyncio
async def test_f2_concurrent_assessment_workers_skip_locked_zero_duplicates_and_exact_once(
    db_session, test_workspace, monkeypatch
):
    """4 concurrent async workers competing on real PG18 assessment steps: 0 duplicates, exact-once."""
    ws2 = await _create_workspace(db_session)
    ws2_id = ws2.id
    expected_step_ids: set[int] = set()
    try:
        for ws in (test_workspace, ws2):
            _exam, run, _ = await prepare_assessment(db_session, ws, monkeypatch, count=6)
            ids = (
                await db_session.scalars(select(ScoringStep.id).where(ScoringStep.run_id == run.id))
            ).all()
            expected_step_ids.update(ids)
        assert len(expected_step_ids) == 12

        factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
        claimed_sequence: list[tuple[str, int]] = []
        active = 0
        peak_active = 0
        barrier = asyncio.Barrier(4)

        async def worker_loop(worker_idx: int) -> None:
            nonlocal active, peak_active
            owner = f"f2-assess-w{worker_idx}"
            await barrier.wait()
            while True:
                async with factory() as session:
                    claim = await assessment_jobs.claim_step(session, owner, lease_seconds=30, max_concurrency=4)
                if claim is None:
                    async with factory() as check_session:
                        remaining = (
                            await check_session.scalars(
                                select(ScoringStep.id).where(
                                    ScoringStep.id.in_(expected_step_ids),
                                    ScoringStep.status.in_(("QUEUED", "RETRY_WAIT")),
                                )
                            )
                        ).all()
                    if not remaining:
                        return
                    await asyncio.sleep(0.01)
                    continue
                claimed_sequence.append((owner, claim.step_id))
                active += 1
                peak_active = max(peak_active, active)
                decremented = False
                try:
                    await asyncio.sleep(0.04)
                    async with factory() as hb_session:
                        db_live = int(
                            (
                                await hb_session.scalar(
                                    select(func.count()).where(
                                        ScoringStep.status == "RUNNING",
                                        ScoringStep.lease_expires_at.is_not(None),
                                        ScoringStep.lease_expires_at > func.clock_timestamp(),
                                    )
                                )
                            )
                            or 0
                        )
                        assert db_live <= 4, f"DB live assessment leases exceeded cap 4: {db_live}"
                        assert await assessment_jobs.heartbeat(hb_session, claim, lease_seconds=30) is True
                    active -= 1
                    decremented = True
                    async with factory() as done_session:
                        assert await assessment_jobs.complete_step(done_session, claim, assessment_result_for(claim)) is True
                finally:
                    if not decremented:
                        active -= 1

        await asyncio.gather(*(worker_loop(i) for i in range(4)))

        claimed_ids = [sid for _, sid in claimed_sequence]
        assert len(claimed_ids) == 12, f"Expected 12 claims, got {len(claimed_ids)}"
        assert set(claimed_ids) == expected_step_ids, "Duplicate or missed claim detected!"
        assert 2 <= peak_active <= 4, f"Expected true parallelism within cap 4, got peak_active={peak_active}"

        db_session.expire_all()
        rows = (await db_session.scalars(select(ScoringStep).where(ScoringStep.id.in_(expected_step_ids)))).all()
        assert all(r.status == "SUCCEEDED" and r.attempt_count == 1 and r.lease_owner is None for r in rows)
    finally:
        await db_session.rollback()
        await db_session.execute(Exam.__table__.delete().where(Exam.workspace_id == ws2_id))
        await db_session.execute(Workspace.__table__.delete().where(Workspace.id == ws2_id))
        await db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("max_concurrency", [1, 3])
async def test_f2_concurrent_project_workers_respect_cap_and_zero_duplicates(
    db_session, test_workspace, max_concurrency
):
    """4 concurrent async workers competing on real PG18 project steps respect peak_active <= max_concurrency."""
    ws1_id = test_workspace.id
    ws2 = await _create_workspace(db_session)
    ws2_id = ws2.id
    try:
        _, _, ids1 = await _create_ready_project_steps(db_session, ws1_id, count=5, uses_model=False)
        _, _, ids2 = await _create_ready_project_steps(db_session, ws2_id, count=4, uses_model=False)
        expected_ids = set(ids1) | set(ids2)
        assert len(expected_ids) == 9

        factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
        claimed_ids: list[int] = []
        active = 0
        peak_active = 0
        barrier = asyncio.Barrier(4)

        async def worker_loop(worker_idx: int) -> None:
            nonlocal active, peak_active
            owner = f"f2-proj-w{worker_idx}"
            await barrier.wait()
            while True:
                async with factory() as session:
                    claim = await project_jobs.claim_step(
                        session, owner, lease_seconds=30, max_concurrency=max_concurrency
                    )
                if claim is None:
                    async with factory() as check_session:
                        remaining = (
                            await check_session.scalars(
                                select(AnalysisStep.id).where(
                                    AnalysisStep.id.in_(expected_ids),
                                    AnalysisStep.status.in_(("QUEUED", "RETRY_WAIT")),
                                )
                            )
                        ).all()
                    if not remaining:
                        return
                    await asyncio.sleep(0.01)
                    continue
                claimed_ids.append(claim.step_id)
                active += 1
                peak_active = max(peak_active, active)
                decremented = False
                try:
                    await asyncio.sleep(0.04)
                    async with factory() as hb_session:
                        db_live = int(
                            (
                                await hb_session.scalar(
                                    select(func.count()).where(
                                        AnalysisStep.status == "RUNNING",
                                        AnalysisStep.lease_expires_at.is_not(None),
                                        AnalysisStep.lease_expires_at > func.clock_timestamp(),
                                    )
                                )
                            )
                            or 0
                        )
                        assert db_live <= max_concurrency, f"DB live leases {db_live} > cap {max_concurrency}"
                        assert await project_jobs.heartbeat(hb_session, claim, lease_seconds=30) is True
                    active -= 1
                    decremented = True
                    async with factory() as done_session:
                        assert await project_jobs.complete_step(done_session, claim, {"ok": claim.step_key}) is True
                finally:
                    if not decremented:
                        active -= 1

        await asyncio.gather(*(worker_loop(i) for i in range(4)))

        assert len(claimed_ids) == 9
        assert set(claimed_ids) == expected_ids
        assert peak_active <= max_concurrency, f"Concurrency cap violated: peak={peak_active} > {max_concurrency}"
        if max_concurrency == 1:
            assert peak_active == 1
        else:
            assert peak_active >= 2, f"Expected real parallelism for cap={max_concurrency}, got peak={peak_active}"

        db_session.expire_all()
        rows = (await db_session.scalars(select(AnalysisStep).where(AnalysisStep.id.in_(expected_ids)))).all()
        assert all(r.status == "SUCCEEDED" and r.attempt_count == 1 and r.lease_owner is None for r in rows)
    finally:
        await db_session.rollback()
        await db_session.execute(Workspace.__table__.delete().where(Workspace.id == ws2_id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_f2_per_workspace_concurrency_cap_isolates_noisy_neighbor(db_session, test_workspace):
    """workspace_max_concurrency=1 with max_concurrency=4 allows 2 workspaces in parallel but <=1 per workspace."""
    ws1_id = test_workspace.id
    ws2 = await _create_workspace(db_session)
    ws2_id = ws2.id
    try:
        _, _, ids1 = await _create_ready_project_steps(db_session, ws1_id, count=4, uses_model=False)
        _, _, ids2 = await _create_ready_project_steps(db_session, ws2_id, count=4, uses_model=False)
        expected_ids = set(ids1) | set(ids2)

        factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
        ws_active: dict[int, int] = {ws1_id: 0, ws2_id: 0}
        ws_peak: dict[int, int] = {ws1_id: 0, ws2_id: 0}
        total_active = 0
        total_peak = 0
        barrier = asyncio.Barrier(4)

        async def worker_loop(worker_idx: int) -> None:
            nonlocal total_active, total_peak
            owner = f"f2-ws-w{worker_idx}"
            await barrier.wait()
            while True:
                async with factory() as session:
                    claim = await project_jobs.claim_step(
                        session, owner, lease_seconds=30, max_concurrency=4, workspace_max_concurrency=1
                    )
                if claim is None:
                    async with factory() as check_session:
                        remaining = (
                            await check_session.scalars(
                                select(AnalysisStep.id).where(
                                    AnalysisStep.id.in_(expected_ids),
                                    AnalysisStep.status.in_(("QUEUED", "RETRY_WAIT")),
                                )
                            )
                        ).all()
                    if not remaining:
                        return
                    await asyncio.sleep(0.01)
                    continue
                ws_active[claim.workspace_id] += 1
                ws_peak[claim.workspace_id] = max(ws_peak[claim.workspace_id], ws_active[claim.workspace_id])
                total_active += 1
                total_peak = max(total_peak, total_active)
                decremented = False
                try:
                    await asyncio.sleep(0.04)
                    async with factory() as probe_session:
                        db_ws_live = int(
                            (
                                await probe_session.scalar(
                                    select(func.count()).where(
                                        AnalysisStep.workspace_id == claim.workspace_id,
                                        AnalysisStep.status == "RUNNING",
                                        AnalysisStep.lease_expires_at.is_not(None),
                                        AnalysisStep.lease_expires_at > func.clock_timestamp(),
                                    )
                                )
                            )
                            or 0
                        )
                        assert db_ws_live <= 1, f"Workspace {claim.workspace_id} exceeded DB cap 1: {db_ws_live}"
                    ws_active[claim.workspace_id] -= 1
                    total_active -= 1
                    decremented = True
                    async with factory() as done_session:
                        assert await project_jobs.complete_step(done_session, claim, {"ws": claim.workspace_id}) is True
                finally:
                    if not decremented:
                        ws_active[claim.workspace_id] -= 1
                        total_active -= 1

        await asyncio.gather(*(worker_loop(i) for i in range(4)))
        assert ws_peak[ws1_id] == 1
        assert ws_peak[ws2_id] == 1
        assert total_peak == 2, f"Expected both workspaces active in parallel, got total_peak={total_peak}"
    finally:
        await db_session.rollback()
        await db_session.execute(Workspace.__table__.delete().where(Workspace.id == ws2_id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_f2_concurrent_podcast_workers_skip_locked_zero_duplicates_and_fencing(
    db_session, test_workspace, monkeypatch
):
    """4 concurrent podcast workers via SKIP LOCKED: 0 duplicates, cap respected, and stale token fenced."""
    ws1_id = test_workspace.id
    ws2 = await _create_workspace(db_session)
    ws2_id = ws2.id
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(podcast_jobs, "SessionLocal", factory)
    episode_ids: set[int] = set()
    try:
        for ws_idx, ws_id in enumerate((ws1_id, ws2_id)):
            for i in range(4):
                q = Question(
                    workspace_id=ws_id,
                    short_code=f"F2P{ws_idx}{i}{uuid4().hex[:5]}",
                    title=f"Podcast Q {ws_idx}-{i}",
                    qtype="open",
                    topic="pg",
                    difficulty=3,
                    tags=["pg"],
                    answer_html="Skip locked avoids row lock contention.",
                )
                db_session.add(q)
                await db_session.flush()
                src = PodcastSource(
                    workspace_id=ws_id,
                    question_id=q.id,
                    question_code=q.short_code,
                    title=q.title,
                    topic="pg",
                    source_type="question",
                    answer="Skip locked avoids row lock contention.",
                    version=f"v-{uuid4().hex[:8]}",
                    series=False,
                    language="zh",
                )
                db_session.add(src)
                await db_session.flush()
                ep = PodcastEpisode(
                    workspace_id=ws_id,
                    source_id=src.id,
                    part=1,
                    title=q.title,
                    status=EpisodeStatus.GENERATING,
                )
                db_session.add(ep)
                await db_session.flush()
                episode_ids.add(ep.id)
        await db_session.commit()

        claimed: list[int] = []
        active = 0
        peak_active = 0
        barrier = asyncio.Barrier(4)

        async def worker_loop() -> None:
            nonlocal active, peak_active
            await barrier.wait()
            while True:
                claim = await podcast_jobs._claim_next(max_concurrency=4)
                if claim is None:
                    async with factory() as check_session:
                        remaining = (
                            await check_session.scalars(
                                select(PodcastEpisode.id).where(
                                    PodcastEpisode.id.in_(episode_ids),
                                    PodcastEpisode.status == EpisodeStatus.GENERATING,
                                    PodcastEpisode.lease_token.is_(None),
                                )
                            )
                        ).all()
                    if not remaining:
                        return
                    await asyncio.sleep(0.01)
                    continue
                claimed.append(claim.episode_id)
                active += 1
                peak_active = max(peak_active, active)
                try:
                    await asyncio.sleep(0.04)
                    async with factory.begin() as hb_session:
                        renewed = await jq.renew_token_lease(
                            hb_session,
                            PodcastEpisode,
                            workspace_id=claim.workspace_id,
                            expected_status=claim.status,
                            token=claim.token,
                            lease_seconds=podcast_jobs.LEASE,
                        )
                        assert renewed == 1
                    assert await podcast_jobs._finish(
                        claim,
                        status=EpisodeStatus.DRAFT,
                        script=f"Script for {claim.episode_id}",
                        error=None,
                    )
                finally:
                    active -= 1

        await asyncio.gather(*(worker_loop() for _ in range(4)))

        assert len(claimed) == 8
        assert set(claimed) == episode_ids
        assert 2 <= peak_active <= 4

        # Verify stale-lease reclaim + UUID fencing token protection on podcast queue:
        target_id = next(iter(episode_ids))
        await db_session.execute(
            update(PodcastEpisode)
            .where(PodcastEpisode.id == target_id)
            .values(status=EpisodeStatus.GENERATING, lease_token=None, lease_until=None, error=None)
        )
        await db_session.commit()

        t0 = datetime.now(timezone.utc)
        stale_claim = await podcast_jobs._claim_next(max_concurrency=4, at=t0)
        assert stale_claim is not None and stale_claim.episode_id == target_id

        # Simulate crash / lease expiry; successor reclaims cleanly (no paid-attempt error marker yet).
        fresh_claim = await podcast_jobs._claim_next(max_concurrency=4, at=t0 + podcast_jobs.LEASE + timedelta(seconds=5))
        assert fresh_claim is not None and fresh_claim.episode_id == target_id
        assert fresh_claim.token != stale_claim.token

        # Stale worker waking up MUST be strictly rejected on heartbeat and finish!
        async with factory.begin() as s:
            assert await jq.renew_token_lease(
                s, PodcastEpisode, workspace_id=stale_claim.workspace_id,
                expected_status=stale_claim.status, token=stale_claim.token,
                lease_seconds=podcast_jobs.LEASE, at=t0 + podcast_jobs.LEASE + timedelta(seconds=6),
            ) == 0
        assert await podcast_jobs._finish(stale_claim, status=EpisodeStatus.DRAFT, script="POISON", error=None) is False

        # Authoritative successor finishes cleanly; DB holds ONLY successor's script!
        assert await podcast_jobs._finish(fresh_claim, status=EpisodeStatus.DRAFT, script="AUTHORITATIVE", error=None) is True
        ep_status, ep_script, ep_token = (
            await db_session.execute(
                select(PodcastEpisode.status, PodcastEpisode.script, PodcastEpisode.lease_token).where(
                    PodcastEpisode.id == target_id
                )
            )
        ).one()
        assert ep_status == EpisodeStatus.DRAFT
        assert ep_script == "AUTHORITATIVE"
        assert ep_token is None
    finally:
        await db_session.rollback()
        await db_session.execute(Workspace.__table__.delete().where(Workspace.id == ws2_id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_f2_fencing_token_and_stale_lease_crash_recovery_assessment_and_project(
    db_session, test_workspace, monkeypatch
):
    """Expired RUNNING lease is reclaimed with higher fencing_token; stale worker mutations are strictly rejected."""
    ws_id = test_workspace.id
    # 1. Assessment queue stale-lease crash recovery + fencing rejection
    _exam, _run, _ = await prepare_assessment(db_session, test_workspace, monkeypatch, count=1)
    t0 = datetime.now(timezone.utc)
    stale_a = await assessment_jobs.claim_step(db_session, "worker-crashed", lease_seconds=5, at=t0, max_concurrency=4)
    assert stale_a is not None and stale_a.fencing_token == 1

    t_expired = t0 + timedelta(seconds=10)
    fresh_a = await assessment_jobs.claim_step(db_session, "worker-reclaimer", lease_seconds=30, at=t_expired, max_concurrency=4)
    assert fresh_a is not None
    assert fresh_a.step_id == stale_a.step_id
    assert fresh_a.fencing_token > stale_a.fencing_token

    # Stale worker attempts heartbeat, release, fail, complete -> ALL strictly rejected!
    assert await assessment_jobs.heartbeat(db_session, stale_a, lease_seconds=30, at=t_expired) is False
    assert await assessment_jobs.release_step(db_session, stale_a, at=t_expired) is False
    assert await assessment_jobs.complete_step(db_session, stale_a, assessment_result_for(stale_a, points=0)) is False
    assert await assessment_jobs.fail_step(db_session, stale_a, RuntimeError("stale boom")) is False

    # Newer worker's state is completely untouched and completes authoritatively.
    db_session.expire_all()
    step_mid = await db_session.get(ScoringStep, fresh_a.step_id)
    assert step_mid.status == "RUNNING"
    assert step_mid.lease_owner == "worker-reclaimer"
    assert step_mid.fencing_token == fresh_a.fencing_token
    assert await assessment_jobs.heartbeat(db_session, fresh_a, lease_seconds=30, at=t_expired + timedelta(seconds=1)) is True
    assert await assessment_jobs.complete_step(db_session, fresh_a, assessment_result_for(fresh_a, points=10)) is True
    db_session.expire_all()
    step_done = await db_session.get(ScoringStep, fresh_a.step_id)
    assert step_done.status == "SUCCEEDED"
    assert step_done.result_json["points"] == 10
    assert step_done.attempts[0]["outcome"] == "OUTCOME_UNKNOWN"

    # 2. Project queue stale-lease crash recovery (non-model auto-reclaim) + fencing rejection
    _, _, proj_step_ids = await _create_ready_project_steps(db_session, ws_id, count=1, uses_model=False)
    stale_p = await project_jobs.claim_step(db_session, "proj-crashed", lease_seconds=5, now=t0, max_concurrency=4)
    assert stale_p is not None and stale_p.step_id == proj_step_ids[0]

    fresh_p = await project_jobs.claim_step(db_session, "proj-reclaimer", lease_seconds=30, now=t_expired, max_concurrency=4)
    assert fresh_p is not None and fresh_p.step_id == stale_p.step_id
    assert fresh_p.fencing_token > stale_p.fencing_token

    assert await project_jobs.heartbeat(db_session, stale_p, lease_seconds=30, now=t_expired) is False
    assert await project_jobs.release_step(db_session, stale_p, now=t_expired) is False
    assert await project_jobs.fail_step(db_session, stale_p, "INTERNAL_ERROR", "stale err", now=t_expired) is False
    assert await project_jobs.complete_step(db_session, stale_p, {"poison": True}, now=t_expired) is False

    db_session.expire_all()
    p_mid = await db_session.get(AnalysisStep, fresh_p.step_id)
    assert p_mid.status == "RUNNING" and p_mid.lease_owner == "proj-reclaimer" and p_mid.fencing_token == fresh_p.fencing_token
    assert await project_jobs.complete_step(db_session, fresh_p, {"clean": True}, now=t_expired + timedelta(seconds=1)) is True
    db_session.expire_all()
    p_done = await db_session.get(AnalysisStep, fresh_p.step_id)
    assert p_done.status == "SUCCEEDED" and p_done.output_json == {"clean": True}


@pytest.mark.asyncio
async def test_f2_shared_llm_pool_honors_configured_worker_max_concurrency(
    db_session, test_workspace, monkeypatch
):
    """Settings.worker_max_concurrency defaults to 1 (2C2G safety) and scales cleanly when raised to N > 1."""
    settings = get_settings()
    assert settings.worker_max_concurrency == 1
    ws_id = test_workspace.id

    await prepare_assessment(db_session, test_workspace, monkeypatch, count=2)
    await _create_ready_project_steps(db_session, ws_id, count=2, uses_model=False)

    # With default worker_max_concurrency=1: assessment claims slot 1 -> project blocked!
    c1 = await assessment_jobs.claim_step(db_session, "pool-w1")
    assert c1 is not None
    assert await project_jobs.claim_step(db_session, "pool-w2") is None

    # Raise worker_max_concurrency=2: project now claims slot 2, while slot 3 is strictly blocked!
    monkeypatch.setattr(settings, "worker_max_concurrency", 2)
    c2 = await project_jobs.claim_step(db_session, "pool-w2")
    assert c2 is not None
    assert await assessment_jobs.claim_step(db_session, "pool-w3") is None
    assert await project_jobs.claim_step(db_session, "pool-w3") is None

    # Completing c1 frees a slot immediately.
    assert await assessment_jobs.complete_step(db_session, c1, assessment_result_for(c1)) is True
    c3 = await assessment_jobs.claim_step(db_session, "pool-w3")
    assert c3 is not None and c3.step_id != c1.step_id
