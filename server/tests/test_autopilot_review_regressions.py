"""Independent review regressions; explicit fixtures, never model acceptance."""
from copy import deepcopy
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from test_project_candidates import prepared, proposal
from test_project_jobs import setup_run

from app.models import MemoryItem, ProjectAnalysis
from app.domains.project.memory import active_project_memories, issue_targets


@pytest.mark.asyncio
async def test_unchanged_pending_fact_is_still_reviewable_after_new_report(db_session, test_workspace):
    service, project, first = await prepared(db_session, test_workspace)
    await service.publish_candidates(db_session, first, [proposal()])
    await db_session.commit()
    newer = ProjectAnalysis(project_id=project.id, workspace_id=test_workspace.id,
        request_key='newer-same-evidence', pipeline_version='autopilot-v1', status='COMPLETED',
        report_status='VALID', coverage_status='COMPLETE', source_revision='b' * 40,
        report=deepcopy(first.report), snapshot=deepcopy(first.snapshot))
    db_session.add(newer)
    await db_session.flush()
    project.latest_valid_analysis_id = newer.id
    await service.publish_candidates(db_session, newer, [proposal()])
    await db_session.commit()
    pending = list(await db_session.scalars(select(MemoryItem).where(
        MemoryItem.workspace_id == test_workspace.id, MemoryItem.status == 'PENDING_REVIEW')))
    assert pending, 'A newer identical report must leave a reviewable candidate'
    reviewed = await service.review_candidates(db_session, test_workspace.id, [
        {'candidate_id': row.id, 'expected_revision': row.revision, 'action': 'confirm'} for row in pending])
    assert any(row['status'] == 'CONFIRMED' for row in reviewed), 'Unchanged pending facts became permanently conflicting'
    assert await active_project_memories(db_session, test_workspace.id, project.id)


@pytest.mark.asyncio
async def test_confirmed_completed_report_issue_can_feed_existing_question_generation(db_session, test_workspace):
    service, project, run = await prepared(db_session, test_workspace)
    rows = await service.publish_candidates(db_session, run, [proposal()])
    await db_session.commit()
    reviewed = await service.review_candidates(db_session, test_workspace.id,
        [{'candidate_id': rows[0].id, 'expected_revision': 1, 'action': 'confirm'}])
    assert reviewed[0]['status'] == 'CONFIRMED'
    targets = await issue_targets(db_session, test_workspace.id, [project.id], run.id, ['i1'])
    assert len(targets) == 1 and targets[0]['memory_id'] == rows[0].id


@pytest.mark.asyncio
async def test_real_candidate_model_stage_respects_call_budget(db_session, test_workspace):
    jobs, project, run = await setup_run(db_session, test_workspace, budget={'max_model_calls': 0})
    resolve = await jobs.claim_step(db_session, 'fixture-budget-review')
    assert resolve and resolve.stage == 'resolve'
    await jobs.complete_step(db_session, resolve, {'revision': 'fixture'})
    await jobs.ensure_steps(db_session, run, [{'key': 'candidate-part:0', 'stage': 'extract_candidates',
        'requires': ['resolve'], 'payload': {'claim_ids': ['fixture']}}])
    await db_session.commit()
    assert await jobs.claim_step(db_session, 'fixture-budget-review') is None, 'Candidate model calls bypassed the explicit zero-call budget'
    await db_session.refresh(run)
    assert run.status == 'PAUSED_BUDGET'


@pytest.mark.asyncio
async def test_editing_invalidated_memory_does_not_revalidate_old_source(db_session, test_workspace):
    from app.api.v1.memory import CorrectReq, correct_memory

    service, project, run = await prepared(db_session, test_workspace)
    rows = await service.publish_candidates(db_session, run, [proposal()])
    await db_session.commit()
    await service.review_candidates(db_session, test_workspace.id,
        [{'candidate_id': rows[0].id, 'expected_revision': 1, 'action': 'confirm'}])
    await service.invalidate_changed_sources(db_session, project, {'app.py'}, 'b' * 40)
    await db_session.commit()
    try:
        result = await correct_memory(rows[0].id, CorrectReq(content='User wording correction'), ws=test_workspace, session=db_session)
    except HTTPException as exc:
        assert exc.status_code == 409
    else:
        corrected = await db_session.get(MemoryItem, result['id'])
        assert corrected.freshness == 'NEEDS_REVIEW', 'Text editing must not certify invalidated repository evidence'
    assert not await active_project_memories(db_session, test_workspace.id, project.id)


@pytest.mark.asyncio
async def test_old_pending_candidate_cannot_become_current_after_source_changed(db_session, test_workspace):
    service, project, run = await prepared(db_session, test_workspace)
    rows = await service.publish_candidates(db_session, run, [proposal()])
    await db_session.commit()
    expected_revision = rows[0].revision
    # A newer manifest is known, while the previous report is still the latest
    # valid one (the new model analysis can subsequently fail).
    await service.invalidate_changed_sources(db_session, project, {'app.py'}, 'b' * 40)
    await db_session.commit()
    await service.review_candidates(db_session, test_workspace.id,
        [{'candidate_id': rows[0].id, 'expected_revision': expected_revision, 'action': 'confirm'}])
    assert not await active_project_memories(db_session, test_workspace.id, project.id), (
        'Confirming an old pending candidate must not restore known-invalidated source facts')


@pytest.mark.asyncio
async def test_repeated_expired_source_leases_eventually_require_user_recovery(db_session, test_workspace):
    jobs, project, run = await setup_run(db_session, test_workspace)
    start = jobs.utcnow()
    stopped = False
    for attempt in range(12):
        claim = await jobs.claim_step(db_session, f'dead-worker-{attempt}', lease_seconds=1,
            now=start + timedelta(seconds=attempt * 2))
        if claim is None:
            stopped = True
            break
        assert claim.stage == 'resolve'
    assert stopped, 'A non-model source stage with repeatedly unknown outcomes must not auto-retry forever'
    await db_session.refresh(run)
    assert run.status in ('BLOCKED', 'PAUSED_BUDGET', 'FAILED_FINAL')


@pytest.mark.asyncio
async def test_unchanged_confirmed_issue_remains_usable_in_new_report_without_rewriting_history(db_session, test_workspace):
    service, project, first = await prepared(db_session, test_workspace)
    rows = await service.publish_candidates(db_session, first, [proposal()])
    await db_session.commit()
    await service.review_candidates(db_session, test_workspace.id, [{'candidate_id': rows[0].id,
        'expected_revision': 1, 'action': 'confirm', 'edited_content': 'User maintained confirmed explanation'}])
    newer_report = deepcopy(first.report)
    newer_report['issues'][0]['id'] = 'i2'
    newer = ProjectAnalysis(project_id=project.id, workspace_id=test_workspace.id,
        request_key='newer-unchanged-confirmed', pipeline_version='autopilot-v1', status='COMPLETED',
        report_status='VALID', coverage_status='COMPLETE', source_revision='b' * 40,
        report=newer_report, snapshot=deepcopy(first.snapshot))
    db_session.add(newer)
    await db_session.flush()
    project.latest_valid_analysis_id = newer.id
    await service.invalidate_changed_sources(db_session, project, {'unrelated.py'}, newer.source_revision)
    created = await service.publish_candidates(db_session, newer, [{**proposal(), 'issue_id': 'i2'}])
    await db_session.commit()
    assert not created, 'Unchanged confirmed evidence should not require redundant approval'
    targets = await issue_targets(db_session, test_workspace.id, [project.id], newer.id, ['i2'])
    assert len(targets) == 1 and targets[0]['memory_id'] == rows[0].id
    assert targets[0]['content'] == 'User maintained confirmed explanation'
    await db_session.refresh(rows[0])
    assert rows[0].meta['analysis_id'] == first.id and rows[0].meta['source_revision'] == first.source_revision


@pytest.mark.asyncio
async def test_claim_loop_does_not_resurrect_blocked_run_with_another_ready_step(db_session, test_workspace):
    jobs, project, run = await setup_run(db_session, test_workspace)
    await jobs.ensure_steps(db_session, run, [{'key': 'independent-ready', 'stage': 'read_source',
        'requires': [], 'payload': {'path': 'fixture.py'}}])
    await db_session.commit()
    start = jobs.utcnow()
    for attempt in range(3):
        claim = await jobs.claim_step(db_session, f'lost-{attempt}', lease_seconds=1,
            now=start + timedelta(seconds=attempt * 2))
        assert claim and claim.step_key == 'resolve'
    next_claim = await jobs.claim_step(db_session, 'after-limit', lease_seconds=1, now=start + timedelta(seconds=6))
    assert next_claim is None, 'Another ready step must not revive a run blocked earlier in this claim loop'
    await db_session.refresh(run)
    assert run.status == 'BLOCKED'
