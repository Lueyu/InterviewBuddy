"""G3 behavior on owned PostgreSQL rows and controlled SMTP only."""
import asyncio
import functools
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from app.models import AgentMetric, AnalysisStep, Base, Project, ProjectAnalysis, WorkerHeartbeat, Workspace
from app.models.private_model import PrivateModelCall
from app.ai.telemetry.alerts import observers
from app.ai.telemetry.alerts import incidents as alerts
from app.ai.telemetry.alerts.config import AlertConfig
from app.ai.telemetry.alerts.observers import MONITORS, Observation, ObservationState
from app.platform.runtime.recovery_control import provision_known_installation

_ALERT_SCHEMA_CACHE: dict[str, tuple[str, list[str]]] = {}
_ALERT_LOG = logging.getLogger(__name__)


def _drop_alert_schema_sync(url: str, schema: str) -> None:
    assert schema.startswith('g3_') and len(schema) == 35

    async def _drop() -> None:
        admin = create_async_engine(url, poolclass=NullPool)
        try:
            async with admin.begin() as db:
                await db.execute(DropSchema(schema, cascade=True, if_exists=True))
        finally:
            await admin.dispose()

    try:
        asyncio.run(_drop())
    except Exception as exc:
        _ALERT_LOG.warning("failed to drop ephemeral alert test schema %s: %s", schema, exc)
    _ALERT_SCHEMA_CACHE.pop(url, None)


@pytest_asyncio.fixture
async def alert_db(request):
    url = os.environ['DATABASE_URL']
    assert '_test' in url
    cached = _ALERT_SCHEMA_CACHE.get(url)
    if cached is None:
        schema = 'g3_' + uuid4().hex
        admin = create_async_engine(url, poolclass=NullPool)
        setup_engine = create_async_engine(url, poolclass=NullPool, connect_args={'server_settings': {'search_path': schema}})
        schema_created = False
        try:
            try:
                async with admin.begin() as db:
                    await db.execute(CreateSchema(schema))
            except asyncpg.InvalidCatalogNameError:
                import conftest as test_conftest

                await test_conftest._ensure_xdist_worker_database()
                async with admin.begin() as db:
                    await db.execute(CreateSchema(schema))
            schema_created = True
            async with setup_engine.begin() as db:
                await db.run_sync(Base.metadata.create_all)
                await db.exec_driver_sql((Path(__file__).resolve().parents[1] /
                                         'migrations/20261128_recovery_control.sql').read_text(encoding='utf-8'))
                tables = list((await db.scalars(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = :schema ORDER BY tablename"),
                    {'schema': schema},
                )).all())
        except Exception:
            await setup_engine.dispose()
            if schema_created:
                try:
                    async with admin.begin() as db:
                        await db.execute(DropSchema(schema, cascade=True, if_exists=True))
                except Exception as drop_exc:
                    _ALERT_LOG.warning("cleanup drop failed for alert schema %s: %s", schema, drop_exc)
            await admin.dispose()
            raise
        await setup_engine.dispose()
        await admin.dispose()
        _ALERT_SCHEMA_CACHE[url] = (schema, tables)
        request.config.add_cleanup(functools.partial(_drop_alert_schema_sync, url, schema))
    else:
        schema, tables = cached

    engine = create_async_engine(
        url,
        pool_size=4,
        max_overflow=10,
        connect_args={'server_settings': {'search_path': schema}},
    )
    try:
        if tables:
            quoted_schema = schema.replace('"', '""')
            quoted = ', '.join(f'"{quoted_schema}"."{tbl.replace(chr(34), chr(34) * 2)}"' for tbl in tables)
            async with engine.begin() as db:
                await db.exec_driver_sql(f'TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE')
        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        async with factory.begin() as db:
            await provision_known_installation(db)
        yield factory
    finally:
        await engine.dispose()


def clock():
    return datetime.now(timezone.utc)


def observation(state='ALERT', at=None):
    return Observation('heartbeat', ObservationState(state), at or clock(), 'heartbeat_age', {'age_seconds': 999})


def bill(day, state='SETTLED', amount=1000000000, **kw):
    return PrivateModelCall(id=str(uuid4()), workspace_id=1, operation='synthetic', day=day, provider='synthetic',
        endpoint='https://synthetic.invalid', model='synthetic', input_price_nano_per_million=1,
        output_price_nano_per_million=1, daily_limit_nano_cny=1000000000000, input_ceiling=1, max_tokens=1,
        reserved_nano_cny=amount, charged_nano_cny=amount,
        actual_nano_cny=amount if state == 'SETTLED' else None, state=state, **kw)


def test_five_explicit_monitors_and_unknown_contract():
    assert set(MONITORS) == {'heartbeat', 'queue', 'daily_cost', 'model_errors', 'backup'}
    assert ObservationState.UNKNOWN != ObservationState.OK
    assert AlertConfig().heartbeat_max_seconds == 120
    assert Observation.__dataclass_params__.frozen


@pytest.mark.parametrize('kwargs', [{'interval_seconds': float('nan')}, {'error_percent': 0},
    {'daily_cap_cny': '0'}, {'daily_cap_cny': 'NaN'}, {'max_attempts': 4}, {'scope': '../x'},
    {'backup_receipt': 'relative.json'}, {'expected_role': 'invented'}, {'smtp_timeout_seconds': 99}])
def test_invalid_operator_configuration_fails_closed(kwargs):
    from app.ai.llm.billing import BudgetPolicyError
    with pytest.raises((ValidationError, BudgetPolicyError)):
        AlertConfig(**kwargs)


@pytest.mark.asyncio
async def test_heartbeat_missing_threshold_replacement_and_deployment(alert_db):
    cfg, at = AlertConfig(deployment='test'), clock()
    async with alert_db.begin() as db:
        assert (await observers.heartbeat(db, cfg, at)).state == 'UNKNOWN'
        db.add_all([WorkerHeartbeat(worker_id='old', pid=1, role='project_worker', deployment='test',
                                    last_seen_at=at - timedelta(seconds=120)),
                    WorkerHeartbeat(worker_id='other', pid=2, role='project_worker', deployment='other', last_seen_at=at),
                    WorkerHeartbeat(worker_id='wrong-role', pid=3, role='legacy', deployment='test', last_seen_at=at)])
    async with alert_db.begin() as db:
        assert (await observers.heartbeat(db, cfg, at)).state == 'ALERT'
        db.add(WorkerHeartbeat(worker_id='replacement', pid=4, role='project_worker', deployment='test', last_seen_at=at))
    async with alert_db.begin() as db:
        assert (await observers.heartbeat(db, cfg, at)).state == 'OK'
        row = await db.get(WorkerHeartbeat, 'replacement')
        row.last_seen_at = at + timedelta(seconds=5)
    async with alert_db() as db:
        assert (await observers.heartbeat(db, cfg, at)).state == 'UNKNOWN'


@pytest.mark.asyncio
async def test_queue_counts_oldest_and_excludes_paused_obsolete_archived(alert_db):
    cfg, at = AlertConfig(queue_count=3), clock()
    async with alert_db.begin() as db:
        assert (await observers.queue(db, cfg, at)).facts['count'] == 0
        ws = Workspace(slug='g3', name='synthetic')
        db.add(ws)
        await db.flush()
        project = Project(workspace_id=ws.id, name='synthetic', repo_url='https://synthetic.invalid',
                          owner='synthetic', repo='synthetic', generation=2)
        db.add(project)
        await db.flush()
        for number, (status, generation, age) in enumerate([('RUNNING', 2, 300), ('PAUSED_USER', 2, 999),
                                                         ('RUNNING', 1, 999)]):
            run = ProjectAnalysis(project_id=project.id, workspace_id=ws.id, request_key=str(number),
                                  status=status, generation=generation)
            db.add(run)
            await db.flush()
            db.add(AnalysisStep(run_id=run.id, project_id=project.id, workspace_id=ws.id, step_key=str(number),
                stage='resolve', input_hash='a'*64, status='QUEUED', updated_at=at - timedelta(seconds=age)))
    async with alert_db.begin() as db:
        result = await observers.queue(db, cfg, at)
        assert result.state == 'ALERT' and result.facts['count'] == 1 and result.facts['oldest_seconds'] == 300
        rows = (await db.scalars(select(AnalysisStep))).all()
        for row in rows:
            row.updated_at = at
    async with alert_db.begin() as db:
        assert (await observers.queue(db, cfg, at)).state == 'OK'
        row = await db.scalar(select(AnalysisStep).order_by(AnalysisStep.id))
        row.updated_at = at + timedelta(seconds=1)
    async with alert_db() as db:
        assert (await observers.queue(db, cfg, at)).state == 'UNKNOWN'
    async with alert_db.begin() as db:
        project = await db.scalar(select(Project))
        project.archived_at = at
    async with alert_db() as db:
        assert (await observers.queue(db, cfg, at)).facts['count'] == 0


@pytest.mark.asyncio
async def test_queue_scoring_current_generation_and_note_jobs_count_threshold(alert_db):
    from app.models import Exam, ExamQuestion, Question, ScoringRun, ScoringStep, StudyNote, StudyNoteJob, StudySession
    at, cfg = clock(), AlertConfig(queue_count=2)
    async with alert_db.begin() as db:
        ws = Workspace(slug='queue', name='synthetic')
        db.add(ws)
        await db.flush()
        exam = Exam(workspace_id=ws.id, title='synthetic', kind='diagnosis', status='SCORING', scoring_generation=1)
        question = Question(workspace_id=ws.id, short_code='G3-Q', title='synthetic', qtype='open', topic='synthetic')
        study = StudySession(workspace_id=ws.id, title='synthetic')
        db.add_all([exam, question, study])
        await db.flush()
        eq = ExamQuestion(exam_id=exam.id, question_id=question.id, order_no=1)
        run = ScoringRun(exam_id=exam.id, workspace_id=ws.id, generation=1, judge_version='synthetic',
                         model_fingerprint='synthetic', input_hash='a'*64, status='QUEUED')
        note = StudyNote(workspace_id=ws.id, origin_session_id=study.id, title='synthetic')
        db.add_all([eq, run, note])
        await db.flush()
        exam.active_scoring_run_id = run.id
        db.add(ScoringStep(run_id=run.id, exam_question_id=eq.id, order_no=1, input_hash='b'*64, input_json={},
                           status='RETRY_WAIT', created_at=at))
        db.add(StudyNoteJob(workspace_id=ws.id, session_id=study.id, note_id=note.id,
                            request_id='synthetic', snapshot=[], created_at=at, status='QUEUED'))
    async with alert_db.begin() as db:
        result = await observers.queue(db, cfg, at)
        assert result.state == 'ALERT' and result.facts['count'] == 2 and result.facts['oldest_seconds'] == 0
        assert result.facts['scoring_steps'] == 1 and result.facts['note_jobs'] == 1
        exam = await db.scalar(select(Exam))
        exam.scoring_generation = 2
    async with alert_db() as db:
        result = await observers.queue(db, cfg, at)
        assert result.state == 'OK' and result.facts['count'] == 1


@pytest.mark.asyncio
async def test_cost_e2_day_known_estimated_reserved_unknown_no_mirror_double_count(alert_db):
    at = datetime(2026, 11, 29, 16, 0, 1, tzinfo=timezone.utc)  # +08 Nov30, not UTC Nov29
    day = at.astimezone(observers.CHINA).date()
    cfg = AlertConfig(daily_cap_cny='10')
    async with alert_db.begin() as db:
        prior = bill(day - timedelta(days=1), amount=2_000_000_000, settled_at=at)
        known = bill(day, amount=3_000_000_000)
        db.add_all([prior, known, bill(day, 'RESERVED', 4_000_000_000), bill(day, 'UNKNOWN', 5_000_000_000)])
        db.add_all([AgentMetric(provider='synthetic', cost_basis='configured_price', cost_cny=3,
                               billing_call_id=known.id, created_at=at - timedelta(microseconds=1)),
                    AgentMetric(provider='synthetic', cost_basis='configured_price', cost_cny=1,
                                created_at=at - timedelta(microseconds=1)),
                    AgentMetric(provider='fixture', cost_basis='configured_price', cost_cny=999,
                                created_at=at - timedelta(microseconds=1))])
    async with alert_db() as db:
        result = await observers.daily_cost(db, cfg, at)
        assert result.state == 'ALERT'
        assert result.facts['exposure_nano_cny'] == 13_000_000_000
        assert result.facts['today']['known_nano_cny'] == 3_000_000_000
        assert result.facts['today']['estimated_nano_cny'] == 1_000_000_000
        assert result.facts['ratio_percent'] is None
        assert result.facts['previous_day']['known_nano_cny'] == 2_000_000_000


@pytest.mark.asyncio
@pytest.mark.parametrize('prior,current,expected,ratio', [(0, 1, 'UNKNOWN', None), (1, 2, 'ALERT', 200),
                                                     (2, 1, 'OK', 50), (0, 0, 'UNKNOWN', None)])
async def test_cost_ratio_threshold_zero_and_missing_denominator(alert_db, prior, current, expected, ratio):
    at, cfg = clock(), AlertConfig()
    day = at.astimezone(observers.CHINA).date()
    async with alert_db.begin() as db:
        if prior:
            db.add(bill(day-timedelta(days=1), amount=prior*10**9))
        if current:
            db.add(bill(day, amount=current*10**9))
    async with alert_db() as db:
        result = await observers.daily_cost(db, cfg, at)
        assert result.state == expected and result.facts['ratio_percent'] == ratio


@pytest.mark.asyncio
async def test_model_error_minimum_population_and_fixture_exclusion(alert_db):
    cfg, at = AlertConfig(), clock()
    async with alert_db.begin() as db:
        assert (await observers.model_errors(db, cfg, at)).state == 'UNKNOWN'
        db.add_all([AgentMetric(provider='synthetic', ok=i >= 4, created_at=at) for i in range(19)])
        db.add_all([AgentMetric(provider='fixture', ok=False, created_at=at) for _ in range(50)])
    async with alert_db.begin() as db:
        assert (await observers.model_errors(db, cfg, at)).state == 'UNKNOWN'
        db.add(AgentMetric(provider='synthetic', ok=True, created_at=at))
    async with alert_db.begin() as db:
        result = await observers.model_errors(db, cfg, at)
        assert result.state == 'ALERT' and result.facts['recorded_model_calls'] == 20
        row = await db.scalar(select(AgentMetric).where(AgentMetric.provider == 'synthetic', AgentMetric.ok.is_(False)))
        row.ok = True
    async with alert_db() as db:
        assert (await observers.model_errors(db, cfg, at)).state == 'OK'
        assert (await observers.model_errors(db, cfg, at+timedelta(seconds=901))).state == 'UNKNOWN'


def receipt(at):
    return {'owner': 'careerpilot-encrypted-backup-v1', 'owner_id': 'a'*32, 'version': 1,
        'backup_id': 'b'*32, 'source_database': 'synthetic_test', 'status': 'ENCRYPTED_LOCAL_VERIFIED',
        'manifest_sha256': 'c'*64, 'created_at': at.isoformat(), 'completed_at': at.isoformat(),
        'files': {name: {'sha256': 'd'*64, 'bytes': 123} for name in ('database.dump.age', 'metadata.age')}}


@pytest.mark.parametrize('mutation,expected', [({}, 'OK'), ({'age': 93600}, 'ALERT'),
    ({'age': -1}, 'UNKNOWN'), ({'status': 'FAILED'}, 'UNKNOWN'), ({'owner_id': 'e'*32}, 'UNKNOWN'),
    ({'source_database': 'wrong'}, 'UNKNOWN'), ({'created_at': '2026-01-01T00:00:00'}, 'UNKNOWN'),
    ({'manifest_sha256': None}, 'UNKNOWN'), ({'files': {}}, 'UNKNOWN'), ({'version': True}, 'UNKNOWN')])
def test_backup_bound_success_receipt_validation(tmp_path, mutation, expected):
    at = clock()
    cfg = AlertConfig(backup_receipt=str(tmp_path/'receipt.json'), backup_database='synthetic_test', backup_owner_id='a'*32)
    value = receipt(at-timedelta(seconds=mutation.get('age', 0)))
    value.update({key: val for key, val in mutation.items() if key != 'age'})
    Path(cfg.backup_receipt).write_text(json.dumps(value), encoding='utf-8')
    result = observers.backup_receipt(cfg, at)
    assert result.state == expected
    assert 'synthetic_test' not in str(result.facts) and str(tmp_path) not in str(result.facts)


def test_backup_missing_malformed_old_f6_manifest_is_unknown(tmp_path):
    cfg = AlertConfig(backup_receipt=str(tmp_path/'receipt.json'), backup_database='synthetic_test', backup_owner_id='a'*32)
    assert observers.backup_receipt(cfg, clock()).state == 'UNKNOWN'
    for raw in ('{', json.dumps({'version': 1, 'status': 'confirmed_sha256'}), json.dumps({'owner': 'careerpilot-encrypted-backup-v1'})):
        Path(cfg.backup_receipt).write_text(raw)
        assert observers.backup_receipt(cfg, clock()).state == 'UNKNOWN'


@pytest.mark.asyncio
async def test_concurrent_dedup_late_result_unknown_and_recovery_gating(alert_db):
    from app.models.alert import AlertCondition, AlertDelivery
    cfg, at = AlertConfig(), clock()
    await asyncio.gather(*(alerts.persist(alert_db, cfg, observation(at=at)) for _ in range(6)))
    assert not await alerts.persist(alert_db, cfg, observation('OK', at-timedelta(seconds=1)))
    await alerts.persist(alert_db, cfg, observation('UNKNOWN', at+timedelta(milliseconds=1)))
    async with alert_db.begin() as db:
        row = await db.get(AlertCondition, (cfg.scope, 'heartbeat'))
        assert row.incident_state == 'ACTIVE' and row.observation == 'UNKNOWN' and row.incident_no == 1
        deliveries = (await db.scalars(select(AlertDelivery))).all()
        assert len(deliveries) == 1
        deliveries[0].status = 'UNCERTAIN'
    await alerts.persist(alert_db, cfg, observation('OK', at+timedelta(milliseconds=2)))
    async with alert_db.begin() as db:
        assert len((await db.scalars(select(AlertDelivery))).all()) == 1  # uncertain initial never gets recovery
    with pytest.raises(ValueError, match='policy mismatch'):
        await alerts.persist(alert_db, AlertConfig(heartbeat_max_seconds=99), observation(at=at+timedelta(seconds=1)))


@pytest.mark.asyncio
async def test_collector_failure_is_unknown_and_stale_status_never_ok(alert_db, monkeypatch):
    async def broken(*args):
        raise RuntimeError('private exception must not leak')
    monkeypatch.setitem(MONITORS, 'queue', broken)
    cfg = AlertConfig()
    result = await alerts.tick(alert_db, cfg)
    queue = next(item for item in result['monitors'] if item['monitor'] == 'queue')
    assert result['exit_code'] == 2 and queue['observation'] == 'UNKNOWN'
    assert 'private exception' not in str(result)
    async with alert_db() as db:
        result = await alerts.snapshot(db, cfg.scope, clock()+timedelta(days=1))
    assert all(item['observation'] == 'UNKNOWN' for item in result['monitors'])


@pytest.mark.asyncio
async def test_presence_ticker_covers_long_scoring_and_notes(alert_db, monkeypatch):
    from app.entrypoints.workers import project_worker
    from app.domains.assessment import jobs as assessment_jobs
    from app.domains.assessment import worker as assessment_worker
    from app.domains.study import notes as study_notes
    monkeypatch.setenv('CAREERPILOT_DEPLOYMENT', 'test')
    monkeypatch.setattr(project_worker, 'SessionLocal', alert_db)
    async def noop(*args, **kwargs):
        return None
    async def claimed(*args, **kwargs):
        return object()
    phases = []
    async def long_work(*args, **kwargs):
        start = clock()
        await asyncio.sleep(0.24)
        async with alert_db() as db:
            seen = await db.scalar(select(WorkerHeartbeat.last_seen_at).order_by(WorkerHeartbeat.last_seen_at.desc()))
            assert seen > start + timedelta(seconds=0.1)
        phases.append('long-work')
        if len(phases) == 2:
            raise asyncio.CancelledError
        return True
    monkeypatch.setattr(assessment_worker, 'reconcile', noop)
    monkeypatch.setattr(assessment_worker, 'sweep_outbox', noop)
    monkeypatch.setattr(assessment_jobs, 'claim_step', claimed)
    monkeypatch.setattr(assessment_worker, 'execute_claim', long_work)
    monkeypatch.setattr(study_notes, 'process_next_note_job', long_work)
    with pytest.raises(asyncio.CancelledError):
        await project_worker.serve(factory=alert_db, heartbeat_seconds=0.03)
    assert len(phases) == 2
    async with alert_db.begin() as db:
        row = await db.scalar(select(WorkerHeartbeat))
        row.current_step_id = 123
        worker_id = row.worker_id
    await project_worker.worker_heartbeat(alert_db, worker_id, presence_only=True)
    async with alert_db() as db:
        assert (await db.get(WorkerHeartbeat, worker_id)).current_step_id == 123


@pytest.mark.asyncio
async def test_all_observations_ok_missing_channel_stays_unknown_without_test_mail(alert_db, monkeypatch):
    monkeypatch.delenv('FEEDBACK_SMTP_HOST', raising=False)
    def collector(key):
        async def collect(db, cfg, at):
            return Observation(key, ObservationState.OK, at, 'synthetic_good', {})
        return collect
    for key in MONITORS:
        monkeypatch.setitem(MONITORS, key, collector(key))
    cfg = AlertConfig()
    result = await alerts.tick(alert_db, cfg)
    assert all(item['observation'] == 'OK' for item in result['monitors'])
    assert result['notification_readiness'] == 'UNKNOWN' and result['health'] == 'UNKNOWN' and result['exit_code'] == 2
    assert result['deliveries'] == []
    for key, value in {'HOST': 'synthetic.invalid', 'USERNAME': 'synthetic', 'PASSWORD': 'synthetic',
                       'FROM': 'synthetic@example.invalid', 'TLS': 'ssl'}.items():
        monkeypatch.setenv('FEEDBACK_SMTP_' + key, value)
    monkeypatch.setenv('FEEDBACK_TO', 'synthetic@example.invalid')
    result = await alerts.tick(alert_db, cfg)
    assert result['health'] == 'OK' and result['notification_readiness'] == 'READY'
    assert result['notification_reason'] == 'smtp_declared_connectivity_unverified' and result['deliveries'] == []
