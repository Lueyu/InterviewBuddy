"""Real Worker/API process failures, fresh PostgreSQL, explicit non-network judge."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import sysconfig
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_assessment_reliability import prepared

from app.models import Base, CompetencySnapshot, Evidence, Exam, ScoringRun, ScoringStep, Workspace
from app.domains.assessment import jobs

SERVER = Path(__file__).resolve().parents[1]
HARNESS = r'''
import asyncio,json,os,sys,time
from pathlib import Path
sys.path[:0]=json.loads(os.environ['FIXTURE_PYTHON_PATHS'])
import httpx
from app.domains.assessment import jobs, worker
from app.ai.llm.adapter import AgentAdapter
from test_assessment_reliability import result_for
folder=Path(os.environ['FIXTURE_FOLDER'])
async def forbidden(*args,**kwargs):raise AssertionError('Fixture forbids live model/source calls')
AgentAdapter.complete=forbidden
httpx.AsyncClient.request=forbidden
async def config(*args,**kwargs):return {'provider':'fixture','model':'assessment-fixture','base_url':'https://fixture.invalid','api_key':'fixture-not-a-live-key'},{},{}
jobs.runtime_config=config
worker.runtime_config=config
worker.OUTBOX_ROOT=folder/'private-outbox'
async def evaluate(claim,cfg,repair=None):
    with (folder/'model-calls.jsonl').open('a',encoding='utf-8') as f:
        f.write(json.dumps({'step_id':claim.step_id,'title':claim.payload['title'],'pid':os.getpid(),'time':time.time()})+'\n')
    if claim.payload['title'].endswith(' 2'):
        while not (folder/'release-slow').exists():await asyncio.sleep(.05)
    return result_for(claim,criterion_score=2)
worker.evaluate=evaluate
'''


@dataclass
class Fixture:
    folder: Path
    database: str
    exam_id: int
    run_id: int
    workspace_id: int
    factory: object = field(repr=False)
    env: dict = field(repr=False)
    processes: list = field(default_factory=list, repr=False)
    streams: list = field(default_factory=list, repr=False)

    @staticmethod
    def worker_script(harness, *, api_restart):
        # Short leases exercise dead-worker takeover. A live worker should keep
        # renewing the production lease while the API is being restarted.
        lease = None if api_restart else 1.2
        return harness + (
            "from app.entrypoints.workers import project_worker\n"
            f"asyncio.run(project_worker.serve(poll_seconds=.05, lease_seconds={lease!r}, heartbeat_seconds=.2))\n"
        )

    def model_calls(self):
        path = self.folder / 'model-calls.jsonl'
        return [json.loads(line) for line in path.read_text('utf-8').splitlines()] if path.exists() else []

    async def until_model_call(self, step_id):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            calls = self.model_calls()
            if any(call['step_id'] == step_id for call in calls):
                return calls
            await asyncio.sleep(.05)
        raise AssertionError('Interrupted fixture must actually enter its controlled provider')

    async def assert_renewed(self, order, start):
        # Sample after the restarted API has answered. Pre-dispatch heartbeats
        # alone cannot prove the worker is still renewing during the slow call.
        before = (await self.state())['steps'][order]
        assert before['status'] == 'RUNNING' and before['id'] == start['steps'][order]['id']
        assert before['attempts'] == start['steps'][order]['attempts'] == 1

        def renewed(state):
            step = state['steps'][order]
            assert step['id'] == before['id'] and step['status'] == 'RUNNING'
            assert step['attempts'] == 1
            return step['lease_expires_at'] > before['lease_expires_at']

        await self.until(renewed, timeout=10)

    def start(self, kind, port=None, *, api_restart=False):
        env = dict(self.env)
        env.update(FIXTURE_FOLDER=str(self.folder), FIXTURE_PYTHON_PATHS=json.dumps([
            str(SERVER), str(SERVER / 'tests'), sysconfig.get_path('purelib')]))
        script = self.folder / f'{kind}-harness.py'
        script.write_text(self.worker_script(HARNESS, api_restart=api_restart) if kind == 'worker' else
            "import sys,os,json\nsys.path[:0]=json.loads(os.environ['FIXTURE_PYTHON_PATHS'])\n"
            + f"import uvicorn\nuvicorn.run('app.main:app',host='127.0.0.1',port={port},log_level='warning')\n", encoding='utf-8')
        out = (self.folder / f'{kind}-{len(self.processes)}.out.log').open('wb')
        err = (self.folder / f'{kind}-{len(self.processes)}.err.log').open('wb')
        self.streams.extend([out, err])
        process = subprocess.Popen([sys._base_executable, str(script)], cwd=SERVER, env=env,
            stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        self.processes.append(process)
        return process

    def stop(self, process):
        if process.poll() is None:process.kill()
        process.wait(timeout=10)

    async def state(self):
        async with self.factory() as session:
            run = await session.get(ScoringRun, self.run_id)
            exam = await session.get(Exam, self.exam_id)
            steps = list(await session.scalars(select(ScoringStep).where(ScoringStep.run_id == self.run_id).order_by(ScoringStep.order_no)))
            return {'run_status': run.status, 'exam_status': exam.status,
                'steps': {s.order_no: {'id': s.id, 'status': s.status, 'attempts': s.attempt_count,
                    'lease_expires_at': s.lease_expires_at,
                    'history': s.attempts, 'input_hash': s.input_hash, 'result': s.result_json} for s in steps},
                'evidence': await session.scalar(select(func.count()).select_from(Evidence).where(Evidence.workspace_id == self.workspace_id)),
                'snapshots': await session.scalar(select(func.count()).select_from(CompetencySnapshot).where(CompetencySnapshot.workspace_id == self.workspace_id))}

    async def until(self, predicate, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = await self.state()
            if predicate(state):return state
            if self.processes and all(p.poll() is not None for p in self.processes):
                pytest.fail('All fixture processes exited; private logs retained')
            await asyncio.sleep(.08)
        pytest.fail('Durable condition timed out; private process logs and test DB retained')


@pytest_asyncio.fixture
async def assessment_process(tmp_path, monkeypatch):
    import re

    url = make_url(os.environ['INTERVIEWBUDDY_TEST_DATABASE_URL'])
    assert url.database.endswith('_test')
    database = 'interviewbuddy_assessment_process_' + uuid4().hex[:12] + '_test'
    template_db = os.environ.get('INTERVIEWBUDDY_TEMPLATE_DB', '').strip()
    valid_template = bool(template_db and template_db.endswith('_test') and re.fullmatch(r'\A[a-zA-Z0-9_-]{1,63}\Z', template_db))
    cloned_from_template = False
    options = dict(host=url.host, port=url.port or 5432, user=url.username, password=url.password)
    admin = await asyncpg.connect(database='postgres', **options)
    try:
        assert not await admin.fetchval('SELECT EXISTS(SELECT 1 FROM pg_database WHERE datname=$1)', database)
        if valid_template:
            await admin.execute('SELECT pg_advisory_lock(2026122501)')
            try:
                await admin.execute(f'CREATE DATABASE "{database}" TEMPLATE "{template_db}"')
                cloned_from_template = True
            except asyncpg.PostgresError:
                await admin.execute('CREATE DATABASE "' + database + '"')
            finally:
                await admin.execute('SELECT pg_advisory_unlock(2026122501)')
        else:
            await admin.execute('CREATE DATABASE "' + database + '"')
    finally:await admin.close()
    isolated = url.set(database=database)
    engine = create_async_engine(isolated, pool_size=4, max_overflow=8)
    fixture = None
    try:
        if not cloned_from_template:
            async with engine.begin() as conn:await conn.run_sync(Base.metadata.create_all)
            connection = await asyncpg.connect(database=database, **options)
            try:
                for migration in sorted((SERVER / 'migrations').glob('*.sql')):await connection.execute(migration.read_text('utf-8'))
            finally:await connection.close()
        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        token='assessment-process-fixture-'+uuid4().hex
        async with factory() as session:
            from credential_fixtures import enroll_token

            from app.platform.runtime.recovery_control import provision_known_installation
            await provision_known_installation(session)
            await enroll_token(session,token)
            workspace = Workspace(slug='assessment-process-fixture', name='Explicit assessment process fixture')
            session.add(workspace);await session.flush()
            exam, run, _ = await prepared(session, workspace, monkeypatch, count=2)
        env = {key: value for key, value in os.environ.items() if key.upper() in {
            'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
            'PROGRAMFILES', 'PROGRAMFILES(X86)', 'SYSTEMDRIVE', 'TEMP', 'TMP', 'PATHEXT'}}
        env.update(DATABASE_URL=isolated.render_as_string(hide_password=False), API_TOKEN=token,
            DEFAULT_WORKSPACE_SLUG=workspace.slug, LLM_PROVIDER='', LLM_MODEL='', LLM_BASE_URL='', LLM_API_KEY='',
            GITHUB_TOKEN='', GITCODE_TOKEN='', PYTHONIOENCODING='utf-8')
        fixture = Fixture(tmp_path, database, exam.id, run.id, workspace.id, factory, env)
        (tmp_path / 'fixture-identifiers.json').write_text(json.dumps({'verification': 'real_database_and_os_processes_fixture_model_no_live_provider',
            'database': database, 'exam_id': exam.id, 'run_id': run.id, 'workspace_id': workspace.id}), encoding='utf-8')
        yield fixture
    finally:
        if fixture is not None:
            for process in fixture.processes:fixture.stop(process)
            for stream in fixture.streams:stream.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_worker_kill_requires_explicit_retry_for_unknown_paid_question(assessment_process):
    f = assessment_process
    first = f.start('worker')
    interrupted = await f.until(lambda s: s['steps'][2]['status'] == 'RUNNING')
    assert interrupted['steps'][1]['status'] == 'SUCCEEDED'
    assert interrupted['evidence'] == interrupted['snapshots'] == 0
    for _ in range(100):
        if len((f.folder/'model-calls.jsonl').read_text().splitlines())==2:break
        await asyncio.sleep(.05)
    assert len((f.folder/'model-calls.jsonl').read_text().splitlines())==2
    f.stop(first)
    (f.folder / 'release-slow').touch()
    second = f.start('worker')
    unknown = await f.until(lambda s: s['run_status'] == 'FAILED')
    assert unknown['steps'][1]['attempts'] == 1
    calls = [json.loads(line) for line in (f.folder/'model-calls.jsonl').read_text().splitlines()]
    assert len(calls)==2  # One original invocation for each question, no automatic duplicate.
    async with f.factory() as session:
        ws=await session.get(Workspace,f.workspace_id)
        exam=await session.get(Exam,f.exam_id)
        await jobs.resume(session,ws,exam)
        await session.commit()
    completed = await f.until(lambda s: s['run_status'] == 'COMPLETED')
    assert second.poll() is None and completed['exam_status'] == 'COMPLETED'
    assert completed['steps'][1]['result'] == interrupted['steps'][1]['result']
    assert completed['steps'][1]['attempts'] == 1 and completed['steps'][2]['attempts'] == 3
    assert any(a['outcome'] == 'OUTCOME_UNKNOWN' for a in completed['steps'][2]['history'])
    assert completed['evidence'] == 2 and completed['snapshots'] == 1


async def ready(process, port):
    deadline = time.monotonic() + 15
    async with httpx.AsyncClient(trust_env=False) as client:
        while time.monotonic() < deadline:
            assert process.poll() is None, 'Isolated API exited; private logs retained'
            try:
                if (await client.get(f'http://127.0.0.1:{port}/healthz', timeout=.5)).status_code == 200:return
            except httpx.HTTPError:pass
            await asyncio.sleep(.1)
    pytest.fail('Isolated API did not become ready')


@pytest.mark.asyncio
async def test_http_disconnect_and_real_api_restart_leave_grading_worker_alive(assessment_process):
    f = assessment_process
    worker = f.start('worker', api_restart=True)
    started = await f.until(lambda s: s['steps'][2]['status'] == 'RUNNING')
    calls = await f.until_model_call(started['steps'][2]['id'])
    assert [call['step_id'] for call in calls] == [started['steps'][i]['id'] for i in (1, 2)]
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
    api = f.start('api', port)
    await ready(api, port)
    headers = {'X-API-Token': f.env['API_TOKEN'], 'X-Workspace': 'assessment-process-fixture'}
    async with httpx.AsyncClient(trust_env=False) as client:
        response = await client.post(f'http://127.0.0.1:{port}/api/v1/exams/{f.exam_id}/submit', headers=headers)
        assert response.status_code == 202 and response.json()['task_id'] == f.run_id
    # The real client is disconnected. API is independently killed/restarted.
    f.stop(api)
    restarted = f.start('api', port)
    await ready(restarted, port)
    assert worker.poll() is None
    async with httpx.AsyncClient(trust_env=False) as client:
        response = await client.get(f'http://127.0.0.1:{port}/api/v1/exams/{f.exam_id}/report', headers=headers)
        assert response.status_code == 200 and response.json()['score'] is None
        assert response.json()['scoring_task']['id'] == f.run_id
    await f.assert_renewed(2, started)
    (f.folder / 'release-slow').touch()
    done = await f.until(lambda s: s['run_status'] == 'COMPLETED')
    assert worker.poll() is None and done['evidence'] == 2 and done['snapshots'] == 1
    assert done['steps'][1]['attempts'] == done['steps'][2]['attempts'] == 1
    assert f.model_calls() == calls
