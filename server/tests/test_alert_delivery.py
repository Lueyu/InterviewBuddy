"""Actual aiosmtpd STARTTLS/AUTH/DATA and owned durable state."""
import asyncio
import contextlib
import ipaddress
import json
import os
import ssl
import sys
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest
import pytest_asyncio
from aiosmtpd.smtp import SMTP, AuthResult
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from test_alerts import alert_db as alert_db
from test_alerts import observation

from app.models import WorkerHeartbeat
from app.models.alert import AlertDelivery
from app.ai.telemetry.alerts import transport as alert_transport
from app.ai.telemetry.alerts import incidents as alerts
from app.ai.telemetry.alerts.config import AlertConfig


@pytest.fixture(scope='module')
def _smtp_tls_cert(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('smtp-tls')
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, '127.0.0.1')])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(datetime.now(timezone.utc)-timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc)+timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
    certfile, keyfile = tmp_path/'cert.pem', tmp_path/'key.pem'
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    return certfile, keyfile


@pytest.fixture
def smtp_capture(_smtp_tls_cert, monkeypatch):
    certfile, keyfile = _smtp_tls_cert
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile, keyfile)
    monkeypatch.setenv('SSL_CERT_FILE', str(certfile))
    for name, value in {'HOST': '127.0.0.1', 'TLS': 'starttls', 'USERNAME': 'synthetic', 'PASSWORD': 'synthetic',
                        'FROM': 'alerts@example.invalid'}.items():
        monkeypatch.setenv('FEEDBACK_SMTP_' + name, value)
    monkeypatch.setenv('FEEDBACK_TO', 'capture@example.invalid')

    class Capture:
        def __init__(self, scenario):
            self.scenario, self.messages, self.auth = scenario, [], 0
            self.entered = asyncio.Event()
            self.release = asyncio.Event()

        async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
            assert session.ssl
            if self.scenario == 'before':
                return '550 Synthetic rejection'
            envelope.rcpt_tos.append(address)
            return '250 OK'

        async def handle_DATA(self, server, session, envelope):
            assert session.ssl
            self.messages.append(envelope.original_content)
            self.entered.set()
            if self.scenario == 'lost':
                server.transport.close()
            if self.scenario == 'stall':
                await self.release.wait()
            return '250 Captured'

    @contextlib.asynccontextmanager
    async def run(scenario='accepted'):
        capture = Capture(scenario)
        protocols = []
        def authenticator(server, session, envelope, mechanism, auth_data):
            assert session.ssl
            capture.auth += 1
            return AuthResult(success=auth_data.login == b'synthetic' and auth_data.password == b'synthetic', handled=True)
        def protocol():
            smtp = SMTP(capture, hostname='capture.invalid', tls_context=context, require_starttls=True, auth_required=True,
                        auth_require_tls=True, authenticator=authenticator)
            protocols.append(smtp)
            return smtp
        server = await asyncio.get_running_loop().create_server(protocol, '127.0.0.1', 0)
        monkeypatch.setenv('FEEDBACK_SMTP_PORT', str(server.sockets[0].getsockname()[1]))
        try:
            yield capture
        finally:
            capture.release.set()
            server.close()
            for smtp in protocols:
                if smtp.transport:
                    smtp.transport.close()
            await asyncio.wait_for(server.wait_closed(), 5)
    return run


@pytest.mark.asyncio
async def test_smtp_only_settings_actual_transport_without_model(smtp_capture):
    from app.platform.security.feedback_delivery import _send, smtp_settings
    async with smtp_capture() as sink:
        await asyncio.wait_for(asyncio.to_thread(_send, smtp_settings(), 'synthetic transport'), 15)
        assert len(sink.messages) == 1 and sink.auth == 1


async def delivery_rows(factory):
    async with factory() as db:
        return (await db.scalars(select(AlertDelivery).order_by(AlertDelivery.incident_no, AlertDelivery.kind))).all()


@pytest.mark.asyncio
async def test_actual_tls_accept_concurrent_dedup_restart_and_one_recovery(alert_db, smtp_capture):
    cfg = AlertConfig()
    async with smtp_capture() as sink:
        await asyncio.wait_for(alerts.persist(alert_db, cfg, observation()), 5)
        await asyncio.wait_for(asyncio.gather(*(alerts.deliver(alert_db, cfg, 'heartbeat') for _ in range(5))), 25)
        assert len(sink.messages) == 1 and sink.auth == 1
        rows = await delivery_rows(alert_db)
        assert rows[0].status == 'DELIVERED' and rows[0].attempts == 1
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 1
        await alerts.persist(alert_db, cfg, observation('OK'))
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        await alerts.persist(alert_db, cfg, observation('OK'))
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 2
        mails = [BytesParser(policy=policy.default).parsebytes(raw) for raw in sink.messages]
        assert [str(mail['Subject']) for mail in mails] == ['InterviewBuddy ALERT heartbeat', 'InterviewBuddy RECOVERY heartbeat']
        assert all(mail['To'] == 'capture@example.invalid' and mail['Message-ID'] for mail in mails)
        assert 'smtp_password' not in ''.join(mail.get_content() for mail in mails)


@pytest.mark.asyncio
async def test_definite_failure_bounded_retry_persists_and_cancels_on_ok(alert_db, smtp_capture):
    cfg = AlertConfig(retry_seconds=0.05)
    async with smtp_capture('before') as sink:
        await alerts.persist(alert_db, cfg, observation())
        for _ in range(5):
            await alerts.deliver(alert_db, cfg, 'heartbeat')
            await asyncio.sleep(0.06)
        rows = await delivery_rows(alert_db)
        assert rows[0].status == 'FAILED' and rows[0].attempts == 3
        assert sink.messages == [] and sink.auth == 3
        await alerts.persist(alert_db, cfg, observation('OK'))
        assert (await delivery_rows(alert_db))[0].status == 'CANCELLED'
        assert len(await delivery_rows(alert_db)) == 1


@pytest.mark.asyncio
async def test_data_ack_loss_is_uncertain_no_retry_or_recovery(alert_db, smtp_capture):
    cfg = AlertConfig(retry_seconds=0.05)
    async with smtp_capture('lost') as sink:
        await alerts.persist(alert_db, cfg, observation())
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 1
        assert (await delivery_rows(alert_db))[0].status == 'UNCERTAIN'
        await asyncio.sleep(0.06)
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        await alerts.persist(alert_db, cfg, observation('OK'))
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 1 and len(await delivery_rows(alert_db)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('commit_before_loss', [False, True])
async def test_smtp_accepted_database_ack_lost_is_uncertain(alert_db, smtp_capture, monkeypatch, commit_before_loss):
    cfg = AlertConfig()
    original, armed = AsyncSession.commit, True
    async def lose_ack(db):
        nonlocal armed
        if armed and any(isinstance(row, AlertDelivery) and row.status == 'DELIVERED' for row in db.identity_map.values()):
            armed = False
            if commit_before_loss:
                await original(db)
            raise SQLAlchemyError('synthetic lost DB acknowledgement')
        return await original(db)
    monkeypatch.setattr(AsyncSession, 'commit', lose_ack)
    async with smtp_capture() as sink:
        await alerts.persist(alert_db, cfg, observation())
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 1
        assert (await delivery_rows(alert_db))[0].status == 'UNCERTAIN'
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 1


@pytest.mark.asyncio
async def test_restart_leftover_claim_and_unknown_hold_recovery(alert_db, smtp_capture):
    cfg = AlertConfig()
    async with smtp_capture() as sink:
        await alerts.persist(alert_db, cfg, observation())
        async with alert_db.begin() as db:
            row = await db.scalar(select(AlertDelivery))
            row.status, row.attempts = 'SENDING', 1
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert (await delivery_rows(alert_db))[0].status == 'UNCERTAIN' and sink.messages == []
        await alerts.persist(alert_db, cfg, observation('OK'))
        await alerts.persist(alert_db, cfg, observation('ALERT'))
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        await alerts.persist(alert_db, cfg, observation('OK'))
        await alerts.persist(alert_db, cfg, observation('UNKNOWN'))
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 1
        await alerts.persist(alert_db, cfg, observation('OK'))
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [False, True])
async def test_total_deadline_and_cancellation_reap_sender_before_unlock(alert_db, smtp_capture, cancel, monkeypatch):
    cfg = AlertConfig()
    children = []
    spawn = asyncio.create_subprocess_exec

    async def tracked_spawn(*args, **kwargs):
        child = await spawn(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(alert_transport.asyncio, 'create_subprocess_exec', tracked_spawn)
    async with smtp_capture('stall') as sink:
        await alerts.persist(alert_db, cfg, observation())
        task = asyncio.create_task(alerts.deliver(alert_db, cfg, 'heartbeat'))
        await asyncio.wait_for(sink.entered.wait(), 15)
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 1
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        else:
            await asyncio.wait_for(task, cfg.smtp_timeout_seconds + 5)
        assert len(children) == 1 and children[0].returncode is not None
        assert (await delivery_rows(alert_db))[0].status == 'UNCERTAIN'
        await alerts.deliver(alert_db, cfg, 'heartbeat')
        assert len(sink.messages) == 1


@pytest.mark.asyncio
async def test_short_total_deadline_reaps_child_before_smtp_start(monkeypatch):
    spawn = asyncio.create_subprocess_exec
    children = []

    async def stalled_child(*args, **kwargs):
        child = await spawn(sys.executable, '-c', 'import sys,time;sys.stdin.buffer.read();time.sleep(60)', **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(alert_transport.asyncio, 'create_subprocess_exec', stalled_child)
    result = await asyncio.wait_for(alert_transport.send_mail(
        'synthetic', 'synthetic', 'synthetic-deadline', AlertConfig(smtp_timeout_seconds=2)), 7)
    assert result == ('UNCERTAIN', 'smtp_total_timeout')
    assert len(children) == 1 and children[0].returncode is not None


@pytest.mark.asyncio
async def test_missing_smtp_is_visible_failure_not_silent_disable(alert_db, monkeypatch):
    monkeypatch.delenv('FEEDBACK_SMTP_HOST', raising=False)
    cfg = AlertConfig()
    await alerts.persist(alert_db, cfg, observation())
    await alerts.deliver(alert_db, cfg, 'heartbeat')
    assert (await delivery_rows(alert_db))[0].status == 'FAILED'
    async with alert_db() as db:
        status = await alerts.snapshot(db, cfg.scope)
    assert status['delivery_problem'] and status['health'] != 'OK'


@pytest.mark.asyncio
async def test_actual_periodic_cli_ticks_restart_and_signal_shutdown(cli_db, smtp_capture, tmp_path):
    db_session = cli_db
    cfg = AlertConfig(scope='cli', deployment='cli', interval_seconds=0.1)
    path = tmp_path/'config.json'
    path.write_text(cfg.model_dump_json(), encoding='utf-8')
    db_session.add(WorkerHeartbeat(worker_id='cli-owned', pid=1, role='project_worker', deployment='cli',
                                  last_seen_at=datetime.now(timezone.utc)-timedelta(seconds=999)))
    await db_session.commit()
    root = Path(__file__).resolve().parents[1]
    async with smtp_capture() as sink:
        async def launch(*args):
            process = await asyncio.create_subprocess_exec(sys.executable, '-m', 'app.entrypoints.workers.alert_worker', '--config', str(path),
                *args, cwd=root, env=os.environ.copy(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            return process
        for ticks in ('3', '2'):
            process = await launch('--ticks', ticks)
            stdout, stderr = await asyncio.wait_for(process.communicate(), 30)
            assert process.returncode == 2, stderr.decode()
            results = [json.loads(line) for line in stdout.decode().splitlines()]
            assert len(results) == int(ticks) and all(result['exit_code'] == 2 for result in results)
        assert len(sink.messages) == 1
        # Exercise the loop stop event. Linux SIGTERM is the parent's image probe;
        # Windows TerminateProcess is not a graceful signal.
        from app.entrypoints.workers.alert_worker import serve
        stop = asyncio.Event()
        task = asyncio.create_task(serve(cfg, alerts_factory(db_session), stop=stop))
        await asyncio.sleep(0.2)
        stop.set()
        assert await asyncio.wait_for(task, 5) == 2


@pytest_asyncio.fixture
async def cli_db(monkeypatch):
    import re
    from uuid import uuid4

    import asyncpg
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models import Base
    from app.platform.runtime.recovery_control import provision_known_installation

    source = make_url(os.environ['DATABASE_URL'])
    assert source.database and source.database.endswith('_test')
    cli_db_name = f'g3_cli_{uuid4().hex[:12]}_test'
    admin_dsn = source.set(database='postgres').render_as_string(hide_password=False).replace('+asyncpg', '')
    cli_url = source.set(database=cli_db_name).render_as_string(hide_password=False)
    template_db = os.environ.get('INTERVIEWBUDDY_TEMPLATE_DB', '').strip()
    valid_template = bool(template_db and template_db.endswith('_test') and re.fullmatch(r'\A[a-zA-Z0-9_-]{1,63}\Z', template_db))
    cloned_from_template = False

    admin = await asyncpg.connect(admin_dsn)
    try:
        if valid_template:
            await admin.execute('SELECT pg_advisory_lock(2026122501)')
            try:
                await admin.execute(f'CREATE DATABASE "{cli_db_name}" TEMPLATE "{template_db}"')
                cloned_from_template = True
            except asyncpg.PostgresError:
                await admin.execute(f'CREATE DATABASE "{cli_db_name}"')
            finally:
                await admin.execute('SELECT pg_advisory_unlock(2026122501)')
        else:
            await admin.execute(f'CREATE DATABASE "{cli_db_name}"')
    finally:
        await admin.close()

    engine = create_async_engine(cli_url, pool_size=4, max_overflow=8)
    try:
        if not cloned_from_template:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            conn = await asyncpg.connect(cli_url.replace('+asyncpg', ''))
            try:
                for path in sorted((Path(__file__).resolve().parents[1] / 'migrations').glob('*.sql')):
                    await conn.execute(path.read_text(encoding='utf-8'))
            finally:
                await conn.close()
        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        async with factory.begin() as session:
            await provision_known_installation(session)
        monkeypatch.setenv('DATABASE_URL', cli_url)
        async with factory() as session:
            yield session
            await session.rollback()
    finally:
        await engine.dispose()
        admin = await asyncpg.connect(admin_dsn)
        try:
            await admin.execute(
                'SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity '
                'WHERE datname = $1 AND pid <> pg_backend_pid()',
                cli_db_name,
            )
            await admin.execute(f'DROP DATABASE IF EXISTS "{cli_db_name}" WITH (FORCE)')
        finally:
            await admin.close()


def alerts_factory(db):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    return async_sessionmaker(db.bind, expire_on_commit=False)
