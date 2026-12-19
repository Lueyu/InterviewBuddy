"""D1A regressions: deny old grants before effects and retain historical contracts."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.platform.runtime.product_boundary import require_new_pack
from app.ai.harness.mcp.gateway import effective_mcp_scopes, authorize_harness_mcp_call
from app.ai.memory.long_term.dreaming import workspace_dreaming_config
from app.entrypoints.workers.dream_jobs import process_next_dream_job
from app.domains.authoring.plugin import create_pack_op, update_pack_op
from app.ai.harness.tools.generic.local_plugin_tool import call_local_plugin_tool
from app.api.v1.packs import get_pack


def test_new_pack_boundary():
    require_new_pack('ai-engineering')
    require_new_pack('management-consulting')
    for pack in ('custom.test', 'unknown-industry'):
        with pytest.raises(HTTPException) as exc:
            require_new_pack(pack)
        assert exc.value.status_code == 409
        assert exc.value.detail['code'] == 'PACK_CREATION_FROZEN'


def test_old_mcp_write_and_coach_tokens_cannot_bypass_freeze():
    ctx = SimpleNamespace(workspace_id=1, mcp_scopes={'mcp:read', 'mcp:propose', 'mcp:coach'})
    assert effective_mcp_scopes(ctx) == {'mcp:read'}
    for tool in ('ask_coach', 'propose_resource_change', 'run_workflow', 'call_local_plugin'):
        assert authorize_harness_mcp_call(ctx, tool)['error_code'] == 'MCP_SCOPE_DENIED'
    assert authorize_harness_mcp_call(ctx, 'get_resource') is None
    assert authorize_harness_mcp_call(ctx, 'get_resource', {'workspace_id': 2})['error_code'] == 'CROSS_WORKSPACE_DENIED'


@pytest.mark.asyncio
async def test_frozen_operations_never_reach_database_or_plugin_gateway():
    session = AsyncMock()
    for operation in (create_pack_op, update_pack_op, call_local_plugin_tool):
        with pytest.raises(HTTPException) as exc:
            await operation(session, None, None)
        assert exc.value.detail['code'] == 'FEATURE_FROZEN'
    assert not session.mock_calls


@pytest.mark.asyncio
async def test_historical_consulting_contract_remains_readable():
    result = await get_pack('management-consulting')
    assert result['creation_enabled'] is True
    assert result['lifecycle'] == 'active'
    assert result['capability_status'] == 'active_new'
    assert result['ui_capabilities']['repo_scan'] is False
    assert result['ui_capabilities']['case_exhibit'] is True
    assert result['competencies']


@pytest.mark.asyncio
async def test_automatic_dreaming_never_opens_database():
    factory = AsyncMock(side_effect=AssertionError('must not read workspaces'))
    assert await process_next_dream_job(factory, 'regression') is False
    factory.assert_not_called()
    ws = SimpleNamespace(preferences={'dreaming': {'enabled': True}})
    assert workspace_dreaming_config(ws)['enabled'] is False


@pytest.mark.asyncio
async def test_direct_creation_endpoints_reject_historical_workspace_before_database():
    from app.api.v1.study_chat import create
    from app.api.v1.exams import issue_exam
    from app.api.v1.settings import _sync_workspace_pack_and_industry
    from app.api.v1.devices import CompletePairBody, pair_complete_endpoint
    ws = SimpleNamespace(pack_id='custom.frozen', industry_key='custom_frozen')
    for operation in (lambda: create(None, None, ws), lambda: issue_exam(None, ws, None)):
        with pytest.raises(HTTPException) as exc:
            await operation()
        assert exc.value.detail['code'] == 'PACK_CREATION_FROZEN'
    with pytest.raises(HTTPException):
        _sync_workspace_pack_and_industry(pack_id='custom.frozen', industry_key=None)
    assert _sync_workspace_pack_and_industry(pack_id=None, industry_key='finance_consulting') == (
        'management-consulting',
        'management_consulting',
    )
    with pytest.raises(HTTPException) as exc:
        await pair_complete_endpoint(None, CompletePairBody(code='123456', client_type='extension'), None)
    assert exc.value.detail['feature'] == 'mv3_installation'


@pytest.mark.asyncio
async def test_tier_c_cli_host_rejects_before_loading_registry(tmp_path):
    from interviewbuddy_cli.plugin_host import LocalPluginHost, LocalPluginError
    host = LocalPluginHost(tmp_path)
    with pytest.raises(LocalPluginError, match='frozen'):
        await host.execute_plugin_tool('historical', 'run', {})
    assert not (tmp_path / 'plugins.json').exists()


@pytest.mark.asyncio
async def test_direct_wss_tier_c_rpc_is_frozen_even_without_connection():
    from app.domains.devices.ws_hub import EdgeWsHub
    hub = EdgeWsHub()
    result = await hub.dispatch_rpc(workspace_id=1, method='call_local_plugin')
    assert result['error_code'] == 'FEATURE_FROZEN'


@pytest.mark.asyncio
async def test_new_mcp_write_token_rejected_before_credential_lookup():
    from app.api.v1.mcp_http import McpTokenCreateRequest, create_mcp_token_endpoint
    with pytest.raises(HTTPException) as exc:
        await create_mcp_token_endpoint(McpTokenCreateRequest(scopes=['mcp:propose']), None, None, None)
    assert exc.value.detail['code'] == 'FEATURE_FROZEN'


@pytest.mark.asyncio
async def test_profile_document_cannot_bypass_pack_freeze():
    from app.domains.authoring.plugin import create_profile_doc_op
    session = AsyncMock()
    with pytest.raises(HTTPException) as exc:
        await create_profile_doc_op(session, SimpleNamespace(workspace_id=1), {'file_path': 'packs/custom.demo/pack.json', 'content': '{}'})
    assert exc.value.detail['feature'] == 'custom_pack'
    assert not session.mock_calls


@pytest.mark.asyncio
async def test_historical_starter_generation_cannot_bypass_consulting_freeze():
    from app.api.v1.onboarding import post_generate_starter_pack
    with pytest.raises(HTTPException) as exc:
        await post_generate_starter_pack(None, SimpleNamespace(pack_id='custom.frozen', industry_key='custom_frozen'), None, None)
    assert exc.value.detail['code'] == 'PACK_CREATION_FROZEN'
