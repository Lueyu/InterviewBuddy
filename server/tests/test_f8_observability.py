"""Failure signals are bounded, safe and scoped to the current process."""
from types import SimpleNamespace

import httpx
import pytest
from test_ops import _setup
from test_private_model_billing import CONFIG, response
from test_private_model_billing import metered as metered

from app.api.v1 import ops
from app.main import app
from app.platform.runtime import failure_signals as signals
from app.ai.telemetry import tracing
from app.ai.llm import adapter as llm
from app.platform.auth.secret_storage import SecretStorageError


@pytest.mark.asyncio
async def test_all_ops_fallback_paths_warn_without_exception_text(caplog):
    class Broken:
        async def execute(self, *args): raise RuntimeError('PRIVATE_USER_KEY_EXCEPTION')

    before=signals.failure_snapshot()['counts']
    db=Broken()
    assert (await ops._telemetry_block(db))['events_total'] == 0
    assert (await ops._agent_block(db))['calls'] == 0
    assert (await ops._quality_block(db))['messages'] == 0
    assert (await ops._engine_block(db))['traces'] == 0
    assert await ops._trend_block(db) == []
    after=signals.failure_snapshot()['counts']
    for code in [signals.FailureCode.OPS_TELEMETRY, signals.FailureCode.OPS_AGENT,
                 signals.FailureCode.OPS_QUALITY, signals.FailureCode.OPS_ENGINE, signals.FailureCode.OPS_TREND]:
        assert after[code]==before[code]+1
        assert code in caplog.text
    assert 'PRIVATE_USER_KEY_EXCEPTION' not in caplog.text


@pytest.mark.asyncio
async def test_span_and_metric_failure_preserve_response_and_charge(metered, monkeypatch, caplog):
    async def broken_metric(*args, **kwargs): raise RuntimeError('PRIVATE_METRIC_KEY')
    def broken_span(*args, **kwargs): raise RuntimeError('PRIVATE_SPAN_TEXT')
    monkeypatch.setattr(llm.AgentAdapter,'_record_metric',broken_metric)
    monkeypatch.setattr(tracing,'add_span',broken_span)
    metered.transport(lambda request:response({'prompt_tokens':3,'completion_tokens':2}))
    result=await llm.AgentAdapter().complete(
        llm.prompt_messages('private user question','private answer'),
        cfg=CONFIG,billing_scope=metered.scope,trace=SimpleNamespace(id=1),session=object())
    assert result.ok and result.content=='ok' and len(metered.calls)==1
    records=await metered.rows()
    assert len(records)==1 and records[0].state=='SETTLED'
    assert 'llm_span_write' in caplog.text and 'llm_metric_write' in caplog.text
    assert not any(value in caplog.text for value in ['PRIVATE_METRIC_KEY','PRIVATE_SPAN_TEXT','private user question'])


@pytest.mark.asyncio
@pytest.mark.parametrize('storage_error',[True,False])
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_config_failure_denies_env_fallback(monkeypatch, caplog, storage_error):
    from app import db

    class Broken:
        async def __aenter__(self):
            if storage_error: raise SecretStorageError()
            raise ConnectionError('PRIVATE_DB_KEY')
        async def __aexit__(self,*args): pass

    monkeypatch.setattr(db,'SessionLocal',Broken)
    monkeypatch.setattr(llm,'resolve_llm_config',lambda *args:{'api_key':'PRIVATE_ENV_KEY'})
    with pytest.raises(SecretStorageError):await llm.get_llm_config()
    assert not any(llm._CACHE.values())
    assert ('llm_config_denied' if storage_error else 'llm_config_read') in caplog.text
    assert 'PRIVATE_ENV_KEY' not in caplog.text and 'PRIVATE_DB_KEY' not in caplog.text


@pytest.mark.asyncio
async def test_owner_diagnostics_expose_current_process_counts(db_session,test_workspace,monkeypatch):
    _,cfg,_=await _setup(db_session,monkeypatch)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://fixture/api/v1') as client:
            response=await client.get('/ops/metrics/summary',headers={'X-Api-Token':cfg.api_token})
            assert response.status_code==200
            counts=response.json()['failure_signals']
            assert counts['scope']=='current_process_since_start'
            assert counts['process_id']>0 and len(counts['counts'])==len(signals.FailureCode)
            assert (await client.get('/ops/metrics/summary')).status_code==401
    finally:app.dependency_overrides.clear()


def test_failure_code_cardinality_and_counts_are_bounded(monkeypatch, caplog):
    code=signals.FailureCode.METRIC_WRITE
    monkeypatch.setitem(signals._counts,code,signals.MAX_COUNT)
    signals.record_failure(code)
    assert signals.failure_snapshot()['counts'][code]==signals.MAX_COUNT
    with pytest.raises(TypeError):signals.record_failure('PRIVATE_ARBITRARY_KEY')
    assert 'PRIVATE_ARBITRARY_KEY' not in caplog.text


@pytest.mark.asyncio
async def test_actual_pg_failed_read_does_not_poison_next_block(db_session, monkeypatch, caplog):
    from sqlalchemy import text
    real_execute=db_session.execute
    seen=[]
    async def execute(*args,**kwargs):
        if not seen:
            seen.append(1)
            return await real_execute(text('SELECT nonexistent_f8_fixture_column'))
        return await real_execute(*args,**kwargs)
    monkeypatch.setattr(db_session,'execute',execute)
    assert (await ops._telemetry_block(db_session))['events_total']==0
    await ops._agent_block(db_session)
    assert await db_session.scalar(text('SELECT 1'))==1
    assert 'ops_telemetry_read' in caplog.text
    assert 'nonexistent_f8_fixture_column' not in caplog.text


@pytest.mark.asyncio
async def test_remaining_ops_health_and_user_trend_catches(monkeypatch, caplog):
    from contextlib import asynccontextmanager
    from datetime import datetime, timezone
    @asynccontextmanager
    async def nested():yield
    class Broken:
        begin_nested=staticmethod(nested)
        async def execute(self,*args):raise RuntimeError('PRIVATE_HEALTH')
    async def config():raise RuntimeError('PRIVATE_CONFIG')
    monkeypatch.setattr(llm,'get_llm_config',config)
    health=await ops.ops_health(Broken(),None)
    assert not health['database'] and not health['worker']['alive'] and not health['llm']['configured']
    class Users(Broken):
        calls=0
        async def execute(self,*args):
            self.calls+=1
            if self.calls>1:raise RuntimeError('PRIVATE_TREND')
            return SimpleNamespace(all=lambda:[(datetime.now(timezone.utc),1,0,0)])
    assert len(await ops._trend_block(Users()))==1
    for code in ['ops_database_read','ops_worker_read','ops_config_read','ops_trend_users_read']:
        assert code in caplog.text
    assert 'PRIVATE_' not in caplog.text


@pytest.mark.asyncio
async def test_unclassified_adapter_failure_is_observable(metered,caplog):
    metered.transport(lambda request:httpx.Response(200,json={'choices':[{}]}))
    res=await llm.AgentAdapter().complete(llm.prompt_messages('s','u'),cfg=CONFIG,billing_scope=metered.scope)
    assert not res.ok and res.content is None
    assert 'llm_adapter_failed' in caplog.text


@pytest.mark.asyncio
async def test_lease_exhaustion_keeps_one_unknown_budget_reservation(metered):
    import time

    from test_private_model_billing import Body

    from app.platform.runtime.lease_execution import ConfirmedLease, LostLease, run_with_lease
    body=Body(stall=True)
    metered.transport(lambda request:httpx.Response(200,headers={'content-type':'text/event-stream'},stream=body))
    lease=ConfirmedLease.before_rpc(10)
    async def renew():
        await body.started.wait()  # Fault after actual dispatch, independently of admission latency.
        lease.confirmed_until=min(lease.confirmed_until,time.monotonic()+.05)
        raise ConnectionError('PRIVATE_DB_DISCONNECT')
    with pytest.raises(LostLease):
        await run_with_lease(llm.AgentAdapter().complete(llm.prompt_messages('s','u'),cfg=CONFIG,stream=True,billing_scope=metered.scope),
            renew,lease,.02)
    rows=await metered.rows()
    assert len(rows)==len(metered.calls)==1
    assert rows[0].state=='UNKNOWN' and rows[0].charged_nano_cny==rows[0].reserved_nano_cny
