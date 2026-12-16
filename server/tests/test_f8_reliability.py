"""F8 faults use isolated PG and synthetic providers only."""
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_assessment_reliability import prepared, result_for
from test_study_notes import conversation, generate

from app.api.v1 import study_notes as notes_api
from app.models import ScoringStep
from app.domains.assessment import jobs
from app.domains.assessment import worker
from app.domains.study import notes


@pytest.mark.asyncio
async def test_assessment_transient_heartbeat_keeps_one_paid_call(db_session, test_workspace, monkeypatch, tmp_path):
    _, _, cfg = await prepared(db_session, test_workspace, monkeypatch)
    claim = await jobs.claim_step(db_session, 'f8-owner', lease_seconds=2)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(worker, 'OUTBOX_ROOT', tmp_path)
    real_heartbeat = jobs.heartbeat
    beats, calls = [], []

    async def heartbeat(*args):
        beats.append(1)
        if len(beats) == 3:
            raise ConnectionError('PRIVATE_ERROR_KEY')
        return await real_heartbeat(*args)

    async def config(*args, **kwargs):
        return cfg, {}, {}

    async def evaluate(*args):
        calls.append(1)
        await asyncio.sleep(.15)
        return result_for(claim)

    monkeypatch.setattr(worker, 'runtime_config', config)
    monkeypatch.setattr(jobs, 'heartbeat', heartbeat)
    monkeypatch.setattr(worker, 'evaluate', evaluate)
    await worker.execute_claim(claim, 'f8-owner', factory, 2, .02)
    async with factory() as db:
        step = await db.get(ScoringStep, claim.step_id)
        assert step.status == 'SUCCEEDED'
        assert len(calls) == step.attempt_count == 1
    assert not list(tmp_path.rglob('*.json'))


@pytest.mark.asyncio
async def test_note_active_work_renews_past_original_window(db_session, test_workspace, monkeypatch):
    chat, _, _ = await conversation(db_session, test_workspace)
    job = await notes.enqueue(db_session, test_workspace.id, chat.id, 'f8-note', None)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    clock = [notes.utcnow()]
    monkeypatch.setattr(notes, 'utcnow', lambda: clock[0])
    monkeypatch.setattr(notes, 'NOTE_HEARTBEAT_SECONDS', .01, raising=False)
    calls = []
    async def await_renewal():
        for _ in range(200):
            async with factory() as db:
                current=await db.get(type(job),job.id)
                if current.lease_until>=clock[0]+timedelta(seconds=119):return
            await asyncio.sleep(.01)
        raise AssertionError('renewal did not observe controlled clock')

    async def long_note(snapshot, **kwargs):
        calls.append(1)
        clock[0] += timedelta(seconds=60)
        await await_renewal()
        clock[0] += timedelta(seconds=61)
        await await_renewal()
        async with factory() as db:
            current = await db.get(type(job), job.id)
            assert current.status == 'RUNNING' and current.lease_until > clock[0]
        assert not await notes.process_next_note_job(factory)
        return await generate(snapshot)

    monkeypatch.setattr(notes, 'generate_note', long_note)
    assert await notes.process_next_note_job(factory)
    await db_session.refresh(job)
    assert job.status == 'SUCCEEDED' and calls == [1]


@pytest.mark.asyncio
async def test_outbox_cleanup_requires_matching_durable_ack(db_session, test_workspace, monkeypatch, tmp_path):
    _, _, _ = await prepared(db_session, test_workspace, monkeypatch)
    claim = await jobs.claim_step(db_session, 'f8-outbox')
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(worker, 'OUTBOX_ROOT', tmp_path)
    path = worker.outbox_path(str(db_session.get_bind().url), claim)
    result = result_for(claim)
    path = worker.save_outbox(path, claim, result)
    foreign = tmp_path / 'foreign' / 'foreign.json'
    foreign.parent.mkdir()
    foreign.write_text('{}')
    corrupt = path.parent / 'corrupt.json'
    corrupt.write_text('private corrupt text')
    cleanup = getattr(worker, 'sweep_outbox', None)
    assert cleanup is not None, 'completed residual outbox has no cleanup'
    assert await cleanup(factory, str(db_session.get_bind().url), ttl_seconds=0) == 0
    assert path.exists()
    assert await jobs.complete_step(db_session, claim, result, outbox_identity=worker.outbox_identity(path))
    assert await cleanup(factory, str(db_session.get_bind().url), ttl_seconds=0) == 1
    assert not path.exists() and foreign.exists() and corrupt.exists()


@pytest.mark.asyncio
async def test_unknown_note_requires_explicit_retry_and_old_generation_cannot_finish(db_session, test_workspace, monkeypatch):
    chat, _, _ = await conversation(db_session, test_workspace)
    job = await notes.enqueue(db_session, test_workspace.id, chat.id, 'unknown-note', None)
    snapshot = job.snapshot
    job.status, job.generation, job.lease_until = 'RUNNING', 1, notes.utcnow()-timedelta(seconds=1)
    await db_session.commit()
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    calls = []

    async def counted(snapshot, **kwargs):
        calls.append(kwargs['billing_scope'].operation)
        return await generate(snapshot)

    monkeypatch.setattr(notes, 'generate_note', counted)
    assert await notes.process_next_note_job(factory)
    assert not await notes.process_next_note_job(factory)
    await db_session.refresh(job)
    assert job.status == 'FAILED' and not calls
    await notes_api.retry_job(job.id, test_workspace, db_session)
    assert not await notes.finish_job(db_session, job.id, 1, await generate(snapshot))
    await db_session.rollback()
    assert await notes.process_next_note_job(factory)
    await db_session.refresh(job)
    assert job.status == 'SUCCEEDED' and calls == [f'note_job:{job.id}']
    assert not await notes.renew_note_job(factory, job.id, 1)


@pytest.mark.asyncio
async def test_assessment_expired_unknown_does_not_repeat_provider(db_session, test_workspace, monkeypatch, tmp_path):
    _, _, cfg = await prepared(db_session, test_workspace, monkeypatch)
    old = await jobs.claim_step(db_session, 'dead-owner')
    step = await db_session.get(ScoringStep, old.step_id)
    step.lease_expires_at = jobs.now()-timedelta(seconds=1)
    await db_session.commit()
    new = await jobs.claim_step(db_session, 'recovery')
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(worker, 'OUTBOX_ROOT', tmp_path)
    calls = []

    async def config(*args, **kwargs): return cfg, {}, {}
    async def evaluate(*args):
        calls.append(1)
        raise AssertionError('unknown paid work was repeated')

    monkeypatch.setattr(worker, 'runtime_config', config)
    monkeypatch.setattr(worker, 'evaluate', evaluate)
    await worker.execute_claim(new, 'recovery', factory)
    await db_session.refresh(step)
    assert step.status == 'FAILED' and step.error_category == 'OUTCOME_UNKNOWN' and not calls
    assert not await jobs.complete_step(db_session, old, result_for(old))


@pytest.mark.asyncio
async def test_outbox_replay_survives_writer_process_exit_without_provider(db_session, test_workspace, monkeypatch, tmp_path):
    import json
    import os
    import subprocess
    import sys
    import sysconfig
    from pathlib import Path

    _, _, cfg = await prepared(db_session, test_workspace, monkeypatch)
    old = await jobs.claim_step(db_session, 'crashed')
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(worker, 'OUTBOX_ROOT', tmp_path)
    path = worker.outbox_path(str(db_session.get_bind().url), old)
    payload = {'path': str(path), 'claim': {key:getattr(old,key) for key in
        ('run_id','step_id','input_hash','generation','fencing_token')}, 'result':result_for(old)}
    fixture = tmp_path/'writer-fixture.json'
    fixture.write_text(json.dumps(payload), encoding='utf-8')
    script = ("import json,os,sys; from pathlib import Path; from types import SimpleNamespace; "
        "from app.domains.assessment.worker import save_outbox; "
        "data=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')); "
        "save_outbox(Path(data['path']),SimpleNamespace(**data['claim']),data['result']); os._exit(23)")
    env = {key:value for key,value in os.environ.items() if not key.endswith('_API_KEY')}
    env['PYTHONPATH'] = os.pathsep.join([str(Path(__file__).resolve().parents[1]),
        sysconfig.get_path('purelib')])
    process = subprocess.run([sys._base_executable,'-c',script,str(fixture)],env=env,
        capture_output=True, timeout=15)
    assert process.returncode == 23
    path = next(path.parent.glob(path.stem+'-g*.json'))
    assert path.exists()
    step = await db_session.get(ScoringStep, old.step_id)
    step.lease_expires_at=jobs.now()-timedelta(seconds=1)
    await db_session.commit()
    new = await jobs.claim_step(db_session, 'replay')
    async def config(*args, **kwargs): return cfg, {}, {}
    async def forbidden(*args): raise AssertionError('replay invoked provider')
    monkeypatch.setattr(worker,'runtime_config',config)
    monkeypatch.setattr(worker,'evaluate',forbidden)
    await worker.execute_claim(new,'replay',factory)
    await db_session.refresh(step)
    assert step.status=='SUCCEEDED' and not path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['assessment','project'])
@pytest.mark.parametrize('operation',['heartbeat','complete'])
async def test_lock_wait_cannot_revive_expired_ownership(db_session,test_workspace,monkeypatch,kind,operation):
    from sqlalchemy import text
    from test_project_jobs import setup_run
    if kind=='assessment':
        await prepared(db_session,test_workspace,monkeypatch)
        queue=jobs
        claim=await queue.claim_step(db_session,'lock-owner',lease_seconds=.2)
        lock='SELECT id FROM workspaces WHERE id=:id FOR UPDATE'
    else:
        queue,_,_=await setup_run(db_session,test_workspace)
        claim=await queue.claim_step(db_session,'lock-owner',lease_seconds=.2)
        lock='SELECT pg_advisory_xact_lock(20261117, 0)'
    factory=async_sessionmaker(db_session.bind,expire_on_commit=False)
    async with factory() as blocker:
        await blocker.execute(text(lock),{'id':test_workspace.id})
        async def blocked():
            async with factory() as db:
                if operation=='heartbeat':return await queue.heartbeat(db,claim,2)
                result=result_for(claim) if kind=='assessment' else {'late':'artifact'}
                return await queue.complete_step(db,claim,result)
        task=asyncio.create_task(blocked())
        await asyncio.sleep(.3)
        await blocker.commit()
    assert not await asyncio.wait_for(task,3)


@pytest.mark.asyncio
async def test_outbox_commit_ack_loss_then_unlink_failure_keeps_exact_receipt(db_session,test_workspace,monkeypatch,tmp_path):
    from pathlib import Path
    _,_,cfg=await prepared(db_session,test_workspace,monkeypatch)
    claim=await jobs.claim_step(db_session,'ack-loss')
    factory=async_sessionmaker(db_session.bind,expire_on_commit=False)
    monkeypatch.setattr(worker,'OUTBOX_ROOT',tmp_path)
    calls=[]
    async def config(*args,**kwargs):return cfg,{},{}
    async def evaluate(*args):
        calls.append(1)
        return result_for(claim)
    original=jobs.complete_step
    async def ack_lost(*args,**kwargs):
        assert await original(*args,**kwargs)
        raise ConnectionError('PRIVATE_COMMIT_ACK_LOST')
    monkeypatch.setattr(worker,'runtime_config',config)
    monkeypatch.setattr(worker,'evaluate',evaluate)
    monkeypatch.setattr(jobs,'complete_step',ack_lost)
    await worker.execute_claim(claim,'ack-loss',factory)
    path=next(tmp_path.rglob('*.json'))
    identity=worker.outbox_identity(path)
    assert await worker.acknowledged_outbox(factory,identity)
    original_unlink=Path.unlink
    def fail_unlink(self,*args,**kwargs):
        if self==path:raise PermissionError('PRIVATE_FILE_EXCEPTION')
        return original_unlink(self,*args,**kwargs)
    monkeypatch.setattr(Path,'unlink',fail_unlink)
    assert await worker.sweep_outbox(factory,str(db_session.get_bind().url),ttl_seconds=0)==0
    assert path.exists() and calls==[1]
    monkeypatch.setattr(Path,'unlink',original_unlink)
    assert await worker.sweep_outbox(factory,str(db_session.get_bind().url),ttl_seconds=0)==1
    assert not path.exists() and calls==[1]


@pytest.mark.asyncio
async def test_outbox_immutable_origin_and_quarantine_retention(db_session,test_workspace,monkeypatch,tmp_path):
    from dataclasses import replace

    from sqlalchemy import text

    from app.platform.runtime.recovery_control import provision_known_installation
    await prepared(db_session,test_workspace,monkeypatch)
    claim=await jobs.claim_step(db_session,'origin')
    factory=async_sessionmaker(db_session.bind,expire_on_commit=False)
    monkeypatch.setattr(worker,'OUTBOX_ROOT',tmp_path)
    base=worker.outbox_path(str(db_session.get_bind().url),claim)
    result=result_for(claim)
    path=worker.save_outbox(base,claim,result)
    identity=worker.outbox_identity(path)
    other=worker.save_outbox(base,replace(claim,fencing_token=claim.fencing_token+1),result)
    assert other!=path and path.exists() and other.exists()
    assert await jobs.complete_step(db_session,claim,result,outbox_identity=identity)
    # Legacy and foreign/unacknowledged records must remain regardless of TTL.
    base.write_text('{}')
    await db_session.execute(text("UPDATE recovery_control SET access_state='QUARANTINED'"))
    await db_session.commit()
    try:
        assert await worker.sweep_outbox(factory,str(db_session.get_bind().url),ttl_seconds=0)==0
        assert path.exists() and other.exists() and base.exists()
    finally:
        await db_session.execute(text('DELETE FROM recovery_control'))
        await provision_known_installation(db_session)
        await db_session.commit()
    assert await worker.sweep_outbox(factory,str(db_session.get_bind().url),ttl_seconds=0)==1
    assert not path.exists() and other.exists() and base.exists()


@pytest.mark.asyncio
async def test_actual_project_execution_survives_lease_outage_and_health_metadata_error(db_session,test_workspace,monkeypatch):
    from test_project_jobs import setup_run

    from app.entrypoints.workers import project_worker
    from app.models.project_analysis import AnalysisStep
    queue,_,run=await setup_run(db_session,test_workspace)
    run.model_config_fingerprint=''
    await db_session.commit()
    claim=await queue.claim_step(db_session,'project-f8',lease_seconds=2)
    factory=async_sessionmaker(db_session.bind,expire_on_commit=False)
    actual=queue.heartbeat
    beats,calls=[],[]
    async def heartbeat(*args,**kwargs):
        beats.append(1)
        if len(beats)==3:raise ConnectionError('PRIVATE_DB_KEY')
        return await actual(*args,**kwargs)
    async def config(*args,**kwargs):return {},{},{}
    async def context(*args,**kwargs):return {},{}
    async def presence(*args):raise TypeError('PRIVATE_HEALTH_METADATA')
    async def stage(*args):
        calls.append(1)
        await asyncio.sleep(.2)
        return {'artifact':{'verified':'one stage'}}
    monkeypatch.setattr(queue,'heartbeat',heartbeat)
    monkeypatch.setattr(project_worker,'runtime_config',config)
    monkeypatch.setattr(project_worker,'context_for',context)
    monkeypatch.setattr(project_worker,'assert_compatible',lambda *args:None)
    monkeypatch.setattr(project_worker,'worker_heartbeat',presence)
    monkeypatch.setattr(project_worker.analysis,'execute_stage',stage)
    await project_worker.execute_claim(claim,'project-f8',factory,2,.02)
    async with factory() as db:
        step=await db.get(AnalysisStep,claim.step_id)
        assert step.status=='SUCCEEDED' and step.output_json=={'verified':'one stage'} and calls==[1]
