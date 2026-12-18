"""Run-specific protocol/encoding opt-ins preserve model and checkpoint identity."""
import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from app.ai.llm.adapter import AgentAdapter as ServerAgentAdapter
from app.ai.llm.adapter import LLMCallResult
from app.config import get_settings
from app.domains.project.sources import _ensure_codekit
from app.entrypoints.workers import project_worker as worker
from test_project_jobs import setup_run

_ensure_codekit()
from codekit import autopilot as api  # noqa: E402


def runtime(engine_mod):
    return engine_mod.RuntimeContext(
        1,
        2,
        {
            "provider": "fixture",
            "model": "deepseek-v4-flash",
            "base_url": "https://fixture.invalid",
            "api_key": "private-fixture",
        },
        {},
    )


@pytest.mark.asyncio
async def test_new_ai_scans_freeze_stream_deadline_and_legacy_jobs_keep_transport(db_session, test_workspace):
    _, _, current = await setup_run(db_session, test_workspace)
    await db_session.refresh(current)
    assert current.result_meta['transport_mode'] == 'sse-v1'
    assert current.result_meta['stage_timeout_seconds'] == get_settings().project_scan_stage_timeout_seconds
    _, _, earlier = await setup_run(db_session, test_workspace, request_key='earlier',
                                    prompt_bundle_version='project-autopilot-prompts-v2')
    await db_session.refresh(earlier)
    assert 'transport_mode' not in earlier.result_meta


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['json', 'sse-v1'])
async def test_project_transport_is_explicit_and_preserves_model_and_deadline(monkeypatch, mode):
    rt = runtime(api)
    rt.transport_mode = mode
    frozen = deepcopy(rt.llm_config)
    calls = []
    async def chat(self, messages, *, cfg=None, meta_sink=None, **kwargs):
        assert isinstance(meta_sink, dict)
        calls.append((deepcopy(cfg), kwargs))
        return LLMCallResult(ok=True, content=json.dumps({'observations': [], 'conflicts': [], 'unknowns': []}))
    monkeypatch.setattr(api.AgentAdapter, 'complete', chat)
    _, _, meta = await api._ask('verify_cross_module', {'claims': []}, api.CrossResponse, rt)
    assert calls[0][0] == {**frozen, "output_limit": rt.output_reserve_tokens}
    assert frozen == rt.llm_config
    assert calls[0][1]['timeout'] == 180
    assert 'reasoning_effort' not in calls[0][1]
    if mode == 'sse-v1':
        assert calls[0][1]['stream'] is True
    else:
        assert 'stream' not in calls[0][1], 'Legacy callers retain the identical adapter arguments'
    assert meta['transport_mode'] == mode


@pytest.mark.asyncio
async def test_unknown_transport_blocks_before_any_provider_request(monkeypatch):
    rt = runtime(api)
    rt.transport_mode = 'unregistered-mode'
    calls = []
    async def chat(*args, **kwargs):
        calls.append(True)
        return LLMCallResult(ok=True, content='{}')
    monkeypatch.setattr(api.AgentAdapter, 'complete', chat)
    with pytest.raises(api.StageError) as caught:
        await api._ask('verify_cross_module', {'claims': []}, api.CrossResponse, rt)
    assert caught.value.category == 'CONFIG_CHANGED' and calls == []


@pytest.mark.asyncio
async def test_project_total_timeout_keeps_stream_progress_without_accepting_partial_result(monkeypatch):
    rt = runtime(api)
    rt.transport_mode = 'sse-v1'
    rt.request_timeout = .02
    calls = []
    async def chat(self, *args, **kwargs):
        calls.append(kwargs)
        if kwargs.get('meta_sink') is not None:
            kwargs['meta_sink'].update({'response_headers_received': True, 'sse_events': 7,
                                        'response_body_complete': False})
        await asyncio.sleep(1)
        raise AssertionError('The overall deadline must cancel this incomplete response')
    monkeypatch.setattr(api.AgentAdapter, 'complete', chat)
    with pytest.raises(api.StageError) as caught:
        await api._ask('verify_cross_module', {'claims': []}, api.CrossResponse, rt)
    assert caught.value.category == 'REQUEST_TIMEOUT'
    assert caught.value.request_meta['sse_events'] == 7
    assert caught.value.request_meta['response_body_complete'] is False
    assert caught.value.usage == {'known': False}
    assert len(calls) == 1 and calls[0]['stream'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['success', 'truncated', 'missing_done', 'invalid_schema'])
async def test_actual_stream_adapter_and_project_validation_share_failure_contract(monkeypatch, outcome):
    from test_llm_stream_transport import DONE, Body, frame, install
    monkeypatch.setattr(api, 'AgentAdapter', ServerAgentAdapter)
    rt = runtime(api)
    rt.transport_mode = 'sse-v1'
    content = json.dumps({'observations': [], 'conflicts': [], 'unknowns': []})
    if outcome == 'invalid_schema': content = '{}'
    raw = frame(content) + frame(finish='length' if outcome == 'truncated' else 'stop')
    if outcome != 'missing_done': raw += DONE
    requests = install(monkeypatch, Body([raw]))
    if outcome == 'success':
        value, usage, meta = await api._ask('verify_cross_module', {'claims': []}, api.CrossResponse, rt)
        assert value['observations'] == [] and usage == {'known': False}
        assert meta['stream_done'] and meta['response_body_complete']
    else:
        with pytest.raises(api.StageError) as caught:
            await api._ask('verify_cross_module', {'claims': []}, api.CrossResponse, rt)
        assert caught.value.category == {'truncated': 'OUTPUT_TRUNCATED',
            'missing_done': 'NETWORK_TRANSIENT', 'invalid_schema': 'INVALID_SCHEMA'}[outcome]
        if outcome != 'invalid_schema':
            assert caught.value.request_meta['response_body_complete'] is False
    assert len(requests) == 1 and requests[0]['stream'] is True

pytestmark = pytest.mark.usefixtures("mock_private_billing")
