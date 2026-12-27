import pytest
from app.domains.project import source_ingest, ephemeral_scanner

@pytest.mark.asyncio
async def test_cloud_code_bundle_never_fetches(monkeypatch):
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    with pytest.raises(ValueError, match='DEVICE_REQUIRED'):
        await source_ingest.fetch_external_source_bundle(source_ingest.classify_project_source_url('https://github.com/example/repo'))

def test_cloud_archive_rejected_before_parse(monkeypatch):
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    with pytest.raises(ValueError, match='CODE_ARCHIVE_LOCAL_ONLY'):
        ephemeral_scanner.extract_text_from_upload_bytes('repo.zip', b'not a zip')

from types import SimpleNamespace
from unittest.mock import AsyncMock
from app.domains.project import plugin, repository_import
from app.api.v1 import projects
from fastapi import HTTPException

@pytest.mark.asyncio
async def test_scan_url_offline_does_not_scan_or_persist(monkeypatch):
    session = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(id=71, target_role='engineer')))
    monkeypatch.setattr(repository_import, 'get_edge_ws_hub', lambda: SimpleNamespace(has_live_connection=lambda _: False))
    monkeypatch.setattr(repository_import, 'resolve_runtime_capabilities', AsyncMock(return_value=SimpleNamespace(paired_devices=[])))
    scan = AsyncMock(side_effect=AssertionError('remote scan forbidden'))
    monkeypatch.setattr(projects, 'scan_external_project_url', scan)
    with pytest.raises(HTTPException) as error:
        await projects.scan_project_url(projects.ProjectScanUrlIn(url='https://github.com/example/repo'), SimpleNamespace(id=71), session)
    assert error.value.detail['error_code'] == 'DEVICE_REQUIRED'
    scan.assert_not_called()

@pytest.mark.asyncio
async def test_online_source_body_rejected_without_persistence(monkeypatch):
    ws = SimpleNamespace(id=71, target_role='engineer')
    session = SimpleNamespace(get=AsyncMock(return_value=ws))
    hub = SimpleNamespace(has_live_connection=lambda _: True, get_workspace_live_telemetry=lambda _: {"online_device_ids": [1]}, get_device_telemetry=lambda _: {"rpc_methods": ["repo_resolve_or_fetch_v2"]}, dispatch_rpc=AsyncMock(return_value={'ok': True, 'result': {'commit_sha': 'abc', 'content': 'private source'}}))
    monkeypatch.setattr(repository_import, 'get_edge_ws_hub', lambda: hub)
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    persist = AsyncMock(side_effect=AssertionError('must not persist'))
    monkeypatch.setattr(repository_import, 'upsert_scanned_project_and_memories', persist)
    result = await plugin.import_url_op(session, SimpleNamespace(workspace_id=71), {'url': 'https://github.com/example/repo'})
    assert result['error_code'] == 'EVIDENCE_CARD_REQUIRED'
    assert hub.dispatch_rpc.call_args.kwargs['params']['transfer_scope'] in {'source', 'evidence_card'}
    persist.assert_not_called()

def test_document_text_remains_available(monkeypatch):
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    assert ephemeral_scanner.extract_text_from_upload_bytes('resume.txt', b'ordinary document')[0] == 'ordinary document'

@pytest.mark.asyncio
async def test_autopilot_cloud_fails_before_db(monkeypatch):
    from app.domains.project.runtime_cfg import runtime_config
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    with pytest.raises(PermissionError, match='SOURCE_ANALYSIS_LOCAL_ONLY'):
        await runtime_config(None, 71)

@pytest.mark.asyncio
async def test_cli_repository_honors_explicit_grant_mode_when_enabled(monkeypatch, tmp_path):
    from interviewbuddy_cli import daemon_ws
    monkeypatch.setattr(daemon_ws, 'load_device_policy', lambda _: {'require_explicit_repo_grant': True})
    obj = SimpleNamespace(ib_home=tmp_path, server_url="http://127.0.0.1:8000")
    result = await daemon_ws.EdgeDaemonWsClient._rpc_repo_resolve_or_fetch(obj, 'req', {'url': 'https://github.com/example/repo'})
    assert result['error_code'] == 'LOCAL_REPOSITORY_CONSENT_REQUIRED'

@pytest.mark.asyncio
async def test_failed_dossier_cannot_touch_session():
    from app.domains.project.import_persistence import upsert_scanned_project_and_memories
    with pytest.raises(ValueError, match='FETCH_FAILED'):
        await upsert_scanned_project_and_memories(None, None, {'fetch_status': 'fetch_failed'})

@pytest.mark.asyncio
async def test_local_grant_is_repository_and_scope_specific(monkeypatch, tmp_path):
    from interviewbuddy_cli import daemon_ws
    monkeypatch.setattr(daemon_ws, 'load_device_policy', lambda _: {'require_explicit_repo_grant': True, 'repository_import_grants': [{'url': 'https://github.com/example/repo', 'transfer_scope': 'evidence_card', 'server_url': 'http://127.0.0.1:8000', 'purpose': 'repository_import'}]})
    called = []
    def host(*a, **kw):
        called.append(True)
        return SimpleNamespace(allowed=False, reason_code='HOST_STOP', message='test stop')
    monkeypatch.setattr(daemon_ws, 'evaluate_host_policy', host)
    obj = SimpleNamespace(ib_home=tmp_path, server_url="http://127.0.0.1:8000")
    allowed = await daemon_ws.EdgeDaemonWsClient._rpc_repo_resolve_or_fetch(obj, 'req', {'url': 'https://github.com/example/repo'})
    assert allowed['error_code'] == 'HOST_STOP'
    assert called == [True]
    denied = await daemon_ws.EdgeDaemonWsClient._rpc_repo_resolve_or_fetch(obj, 'req', {'url': 'https://github.com/example/repo', 'transfer_scope': 'source', 'approved': True})
    assert denied['error_code'] == 'LOCAL_REPOSITORY_CONSENT_REQUIRED'
    assert called == [True]

def test_self_hosted_retains_archive_capability(monkeypatch):
    from app.platform.runtime.profile import get_profile_defaults
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    monkeypatch.delenv('APP_SECURITY_PROFILE', raising=False)
    assert get_profile_defaults().can_accept_code_archives
    assert get_profile_defaults().can_transfer_source


@pytest.mark.asyncio
async def test_legacy_device_never_receives_repository_rpc(monkeypatch):
    ws = SimpleNamespace(id=71, target_role='engineer')
    session = SimpleNamespace(get=AsyncMock(return_value=ws))
    hub = SimpleNamespace(has_live_connection=lambda _: True, get_workspace_live_telemetry=lambda _: {'online_device_ids': [1]}, get_device_telemetry=lambda _: {'rpc_methods': ['repo_resolve_or_fetch']}, dispatch_rpc=AsyncMock())
    monkeypatch.setattr(repository_import, 'get_edge_ws_hub', lambda: hub)
    result = await plugin.import_url_op(session, SimpleNamespace(workspace_id=71), {'url': 'https://github.com/example/repo'})
    assert result['ok'] is False
    hub.dispatch_rpc.assert_not_called()

def test_terminal_grant_revoke_flow(tmp_path):
    from interviewbuddy_cli.main import main
    from interviewbuddy_cli.state_db import load_device_policy
    url = 'https://github.com/example/repo'
    home = str(tmp_path / 'isolated')
    assert main(['--ib-home', home, 'policy', 'grant-repository', url]) == 1
    assert not load_device_policy(home).get('repository_import_grants')
    assert main(['--ib-home', home, 'policy', 'grant-repository', url, '--yes']) == 0
    assert load_device_policy(home)['repository_import_grants'] == [{'url': url, 'transfer_scope': 'evidence_card', 'server_url': 'http://127.0.0.1:8000', 'purpose': 'repository_import'}]
    assert main(['--ib-home', home, 'policy', 'revoke-repository', url]) == 0
    assert not load_device_policy(home)['repository_import_grants']

@pytest.mark.asyncio
@pytest.mark.parametrize('card_save_fails', [False, True])
@pytest.mark.parametrize("commit", [True, False])
async def test_valid_card_updates_same_project_atomically(monkeypatch, card_save_fails, commit):
    from contextlib import asynccontextmanager
    from test_project_card_import import _make_valid_card
    card = _make_valid_card()
    ws = SimpleNamespace(id=71)
    project = SimpleNamespace(id=42)
    @asynccontextmanager
    async def nested():
        yield
    session = SimpleNamespace(get=AsyncMock(return_value=project), begin_nested=nested, commit=AsyncMock(), rollback=AsyncMock())
    hub = SimpleNamespace(has_live_connection=lambda _: True, get_workspace_live_telemetry=lambda _: {'online_device_ids': [2]}, get_device_telemetry=lambda _: {'rpc_methods': ['repo_resolve_or_fetch_v2']}, dispatch_rpc=AsyncMock(return_value={'ok': True, 'device_id': 2, 'result': {'transfer_scope': 'evidence_card', 'commit_sha': card['repo']['commit_sha'], 'project_card': card, 'summary': card['summary']}}))
    monkeypatch.setattr(repository_import, 'get_edge_ws_hub', lambda: hub)
    persist = AsyncMock(return_value=(project, []))
    monkeypatch.setattr(repository_import, 'upsert_scanned_project_and_memories', persist)
    monkeypatch.setattr(repository_import, 'import_project_card', AsyncMock(side_effect=RuntimeError('storage unavailable') if card_save_fails else None))
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    result = await repository_import.import_repository(session, SimpleNamespace(target_import_project_id=42), ws, SimpleNamespace(name=None), {'category': 'code_repo', 'provider': 'github', 'repo': 'repo'}, 'https://github.com/example/repo', lambda p: {'id': p.id}, commit=commit)
    assert result['ok'] is (not card_save_fails)
    assert persist.call_args.kwargs['project_id'] == 42
    assert persist.call_args.kwargs['commit'] is False
    assert hub.dispatch_rpc.call_args.kwargs['device_id'] == 2
    assert hub.dispatch_rpc.call_args.kwargs['_allow_auto_upgrade'] is False
    if card_save_fails:
        session.rollback.assert_awaited_once()
        session.commit.assert_not_called()
    elif commit:
        session.commit.assert_awaited_once()
    else:
        session.commit.assert_not_called()

@pytest.mark.asyncio
async def test_direct_cloud_card_import_rejects_excerpt_before_db(monkeypatch):
    from pydantic import ValidationError
    from test_project_card_import import _make_valid_card
    from app.domains.project.card_import import import_project_card
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    over_50 = "\n".join(f"line_{i} = {i}" for i in range(51))
    with pytest.raises((ValueError, ValidationError), match='50'):
        await import_project_card(None, SimpleNamespace(is_demo=False, slug='isolated'), _make_valid_card(excerpt=over_50))


@pytest.mark.asyncio
async def test_isolated_db_import_resync_and_denial_preserve_evidence(monkeypatch, db_session, test_workspace):
    from sqlalchemy import select, func
    from app.models import Project, MemoryItem, ProjectCard
    from test_project_card_import import _make_valid_card
    card = _make_valid_card()
    response = {'ok': True, 'device_id': 2, 'result': {'transfer_scope': 'evidence_card', 'commit_sha': card['repo']['commit_sha'], 'project_card': card, 'summary': card['summary']}}
    hub = SimpleNamespace(has_live_connection=lambda _: True, get_workspace_live_telemetry=lambda _: {'online_device_ids': [2]}, get_device_telemetry=lambda _: {'rpc_methods': ['repo_resolve_or_fetch_v2']}, dispatch_rpc=AsyncMock(return_value=response))
    monkeypatch.setattr(repository_import, 'get_edge_ws_hub', lambda: hub)
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    first = await projects.scan_project_url(projects.ProjectScanUrlIn(url='https://github.com/example/repo'), test_workspace, db_session)
    pid = first['project']['id']
    assert first['imported']
    second = await projects.resync_project(pid, None, test_workspace, db_session)
    assert second['project']['id'] == pid
    counts = [await db_session.scalar(select(func.count()).select_from(model).where(model.workspace_id == test_workspace.id)) for model in (Project, MemoryItem, ProjectCard)]
    hub.dispatch_rpc.return_value = {'ok': False, 'error_code': 'LOCAL_REPOSITORY_CONSENT_REQUIRED', 'message': 'local grant revoked'}
    with pytest.raises(HTTPException):
        await projects.resync_project(pid, None, test_workspace, db_session)
    after = [await db_session.scalar(select(func.count()).select_from(model).where(model.workspace_id == test_workspace.id)) for model in (Project, MemoryItem, ProjectCard)]
    assert after == counts
    assert counts[0] == 1

@pytest.mark.asyncio
async def test_v2_hub_dispatch_reaches_local_consent_gate(monkeypatch, tmp_path):
    from app.domains.devices.ws_hub import EdgeWsHub
    from interviewbuddy_cli import daemon_ws
    monkeypatch.setattr(daemon_ws, 'load_device_policy', lambda _: {'require_explicit_repo_grant': True})
    client = SimpleNamespace(ib_home=tmp_path, server_url='http://127.0.0.1:8000')
    hub = EdgeWsHub()
    sent = []
    async def send(frame):
        if frame.get('type') != 'rpc_request':
            return
        sent.append(frame['method'])
        result = await daemon_ws.EdgeDaemonWsClient._rpc_repo_resolve_or_fetch(client, frame['request_id'], frame['params'])
        hub.handle_rpc_frame(2, {'type': 'rpc_error', 'request_id': frame['request_id'], 'error_code': result['error_code'], 'message': result['message']})
    await hub.register_connection(device_id=2, workspace_id=71, account_id=None, device_name='isolated', send_json=send, close_ws=AsyncMock())
    await hub.handle_hello(2, {'protocol_version': 2, 'rpc_methods': ['repo_resolve_or_fetch_v2'], 'capabilities': []})
    result = await hub.dispatch_rpc(workspace_id=71, device_id=2, method='repo_resolve_or_fetch_v2', params={'url': 'https://github.com/example/repo'}, timeout_ms=1000, _allow_auto_upgrade=False)
    assert result['error_code'] == 'LOCAL_REPOSITORY_CONSENT_REQUIRED'
    assert sent == ['repo_resolve_or_fetch_v2']
    hub.clear()

@pytest.mark.asyncio
async def test_legacy_create_repository_offline_cannot_register_shell(monkeypatch):
    ws = SimpleNamespace(id=71, target_role='engineer')
    session = SimpleNamespace(get=AsyncMock(return_value=ws), scalar=AsyncMock(return_value=None))
    monkeypatch.setattr(repository_import, 'get_edge_ws_hub', lambda: SimpleNamespace(has_live_connection=lambda _: False))
    monkeypatch.setattr(repository_import, 'resolve_runtime_capabilities', AsyncMock(return_value=SimpleNamespace(paired_devices=[])))
    with pytest.raises(HTTPException) as error:
        await projects.create_project(projects.ProjectIn(owner='example', repo='repo'), ws, session)
    assert error.value.detail['error_code'] == 'DEVICE_REQUIRED'

@pytest.mark.asyncio
async def test_profile_link_does_not_fetch_metadata():
    ws = SimpleNamespace(id=71, target_role='engineer')
    result = await plugin.import_url_op(SimpleNamespace(get=AsyncMock(return_value=ws)), SimpleNamespace(workspace_id=71), {'url': 'https://github.com/example'})
    assert result['error_code'] == 'REPOSITORY_URL_REQUIRED'

@pytest.mark.asyncio
@pytest.mark.parametrize('method,kwargs', [('read_slices', {'slices': [{'path': 'a.py'}]}), ('read_skeletons', {'paths': ['a.py']}), ('search_text', {'query': 'private'})])
async def test_cloud_bridge_demo_workspace_never_reads_live_or_stored_source(monkeypatch, method, kwargs):
    from app.domains.project import code_bridge
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    demo_ws = SimpleNamespace(id=71, is_demo=True, slug='demo', preferences={})
    session = SimpleNamespace(get=AsyncMock(return_value=demo_ws))
    resolve = AsyncMock(return_value=(None, None))
    monkeypatch.setattr(code_bridge, '_resolve_project_and_analysis', resolve)
    result = await getattr(code_bridge.ProjectCodeSourceBridge(), method)(session, SimpleNamespace(workspace_id=71), **kwargs)
    assert result['error_code'] == 'SOURCE_ANALYSIS_LOCAL_ONLY'

@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['read_slices', 'read_symbol_slice', 'read_skeletons', 'search_text', 'fast_search', 'run_readonly_command', 'git_forensics', 'sandbox_run'])
async def test_cloud_hub_allows_paired_source_rpc_and_checks_daemon_capability(monkeypatch, method):
    from app.domains.devices.ws_hub import EdgeWsHub
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    hub = EdgeWsHub()
    send = AsyncMock()
    await hub.register_connection(device_id=1, workspace_id=71, account_id=None, device_name='legacy', send_json=send, close_ws=AsyncMock())
    result = await hub.dispatch_rpc(workspace_id=71, method=method, params={'repo': 'demo'})
    assert result['error_code'] == 'DAEMON_UPGRADE_REQUIRED'
    send.assert_not_called()
    hub.clear()

def _assert_policy_help(message, action, scope):
    import re
    from interviewbuddy_cli.main import build_parser
    parser = build_parser()
    command, = re.findall(r'`(interviewbuddy policy ' + action + r'-repository [^`]+)`', message)
    binary, *argv = command.split()
    assert binary == parser.prog
    parsed = parser.parse_args(argv)
    assert parsed.command == 'policy' and parsed.policy_action == f'{action}-repository'
    assert parsed.url == 'REPO_URL' and parsed.scope == scope
    assert parsed.yes == (action == 'grant')


@pytest.mark.asyncio
async def test_card_only_then_source_grant_then_revoke_blocks_cached_reads(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient
    from interviewbuddy_cli.device_agent import _safe_clone_slug
    from interviewbuddy_cli.state_db import save_device_policy
    url = 'https://github.com/example/isolated-repo'
    server = 'http://127.0.0.1:19215'
    home = tmp_path / 'ib'
    repo = home / 'repos' / _safe_clone_slug(url)
    (repo / '.git').mkdir(parents=True)
    (repo / '.git' / 'config').write_text('[remote "origin"]\nurl = '+url+'\n', encoding='utf-8')
    (repo / 'a.py').write_text('def private_local_function():\n    return 42\n', encoding='utf-8')
    client = EdgeDaemonWsClient(ib_home=home, server_url=server, device_token='test-only', home_dir=tmp_path / 'user-home', enable_auto_upgrade=False)
    grant = {'url': url, 'transfer_scope': 'evidence_card', 'server_url': server, 'purpose': 'repository_import'}
    policy = {'mode': 'workspace', 'require_explicit_source_grant': True, 'repository_import_grants': [grant]}
    save_device_policy(home, policy)
    requests = [('_rpc_read_slices', {'repo': repo.name, 'slices': [{'path': 'a.py', 'start_line': 1, 'end_line': 2}]}), ('_rpc_read_symbol_slice', {'repo': repo.name, 'path': 'a.py'}), ('_rpc_read_skeletons', {'repo': repo.name, 'paths': ['a.py']}), ('_rpc_search_text', {'repo': repo.name, 'query': 'private'}), ('_rpc_fast_search', {'repo': repo.name, 'query': 'private'}), ('_rpc_git_forensics', {'repo': repo.name}), ('_rpc_run_readonly_command', {'repo': repo.name, 'argv': ['git', 'status']})]
    for method, params in requests:
        result = await getattr(client, method)('test', params)
        assert result['error_code'] == 'SOURCE_DISCLOSURE_NOT_AUTHORIZED', (method, result)
    grant.update(transfer_scope='source', purpose='source_analysis', server_url='https://another-destination.example')
    save_device_policy(home, policy)
    assert (await client._rpc_read_slices('test', requests[0][1]))['error_code'] == 'SOURCE_DISCLOSURE_NOT_AUTHORIZED'
    grant['server_url'] = server
    save_device_policy(home, policy)
    source = await client._rpc_read_slices('test', requests[0][1])
    assert 'private_local_function' in source['slices'][0]['content']
    cached = await client._rpc_fast_search('test', {'repo': repo.name, 'query': 'private'})
    assert cached.get('matches')
    policy['repository_import_grants'] = []
    save_device_policy(home, policy)
    for method, params in requests:
        result = await getattr(client, method)('test', params)
        assert result['error_code'] == 'SOURCE_DISCLOSURE_NOT_AUTHORIZED', (method, result)
    _assert_policy_help(result['message'], 'grant', 'source')

@pytest.mark.asyncio
@pytest.mark.parametrize('extra', [{'repo': 'local'}, {'command_key': 'unit'}, {'command': ['pytest']}, {'argv': ['cat', 'a.py']}, {'mounts': ['/private']}, {'kind': 'sandbox.run_repo_tests'}])
async def test_cloud_snippet_with_host_scope_requires_paired_online_device(monkeypatch, extra):
    from app.domains.devices.ws_hub import EdgeWsHub
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    result = await EdgeWsHub().dispatch_rpc(workspace_id=71, method='sandbox_run', params={'task_kind': 'sandbox.verify_code', 'code': 'print(42)', **extra})
    assert result['error_code'] == 'DEVICE_OFFLINE'

@pytest.mark.asyncio
async def test_cloud_explicit_snippet_keeps_user_provided_code_contract(monkeypatch):
    from app.domains.devices.ws_hub import EdgeWsHub
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    hub = EdgeWsHub()
    seen = []
    async def send(frame):
        seen.append(frame)
        hub.handle_rpc_frame(1, {'type': 'rpc_result', 'request_id': frame['request_id'], 'result': {'stdout': '42', 'ok': True}})
    await hub.register_connection(device_id=1, workspace_id=71, account_id=None, device_name='snippet-only', send_json=send, close_ws=AsyncMock())
    params = {'task_kind': 'sandbox.verify_code', 'code': 'print(42)', 'files': {'helper.py': 'VALUE = 42'}, 'test_cases': []}
    result = await hub.dispatch_rpc(workspace_id=71, method='sandbox_run', params=params)
    assert result['ok'] and result['result']['stdout'] == '42'
    assert seen[0]['params'] == params
    hub.clear()

@pytest.mark.asyncio
async def test_cli_missing_sandbox_kind_never_defaults_to_verification(tmp_path):
    from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient
    result = await EdgeDaemonWsClient._rpc_sandbox_run(SimpleNamespace(), 'test', {'code': 'print(42)'})
    assert result['error_code'] == 'UNSUPPORTED_SANDBOX_KIND'

@pytest.mark.asyncio
async def test_self_hosted_old_reader_cannot_bypass_local_disclosure_gate(monkeypatch):
    from app.domains.devices.ws_hub import EdgeWsHub
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    hub = EdgeWsHub()
    send = AsyncMock()
    await hub.register_connection(device_id=1, workspace_id=71, account_id=None, device_name='old-reader', send_json=send, close_ws=AsyncMock())
    await hub.handle_hello(1, {'protocol_version': 2, 'rpc_methods': ['read_slices'], 'capabilities': []})
    send.reset_mock()
    result = await hub.dispatch_rpc(workspace_id=71, method='read_slices', params={'repo': 'demo'})
    assert result['ok'] is False
    assert result['error_code'] == 'DAEMON_UPGRADE_REQUIRED'
    send.assert_not_called()
    hub.clear()

@pytest.mark.asyncio
async def test_cloud_tree_uses_saved_card_when_opted_out_or_offline(monkeypatch):
    from app.domains.project import code_bridge
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'cloud')
    demo_ws = SimpleNamespace(id=71, is_demo=True, slug='demo', preferences={})
    session = SimpleNamespace(get=AsyncMock(return_value=demo_ws))
    project = SimpleNamespace(id=5, meta={'file_tree_sample': ['src/a.py', '.env']})
    monkeypatch.setattr(code_bridge, '_resolve_project_and_analysis', AsyncMock(return_value=(project, object())))
    monkeypatch.setattr(code_bridge, '_load_snapshot_lines_map', lambda *a: pytest.fail('must not read stored source'))
    monkeypatch.setattr(code_bridge, 'get_edge_ws_hub', lambda: pytest.fail('must not request local source'))
    result = await code_bridge.ProjectCodeSourceBridge().list_tree(session, SimpleNamespace(workspace_id=71))
    assert result['source'] == 'evidence_card'
    assert result['entries'] == [{'path': 'src/a.py'}]

def test_source_grant_can_pin_and_revoke_local_project_without_git_origin(tmp_path, monkeypatch):
    from interviewbuddy_cli.main import main
    from interviewbuddy_cli.local_policy import source_disclosure_allowed
    from interviewbuddy_cli.state_db import load_device_policy
    monkeypatch.chdir(tmp_path)
    home = tmp_path / 'local-home'
    repo = tmp_path / 'local-project'
    repo.mkdir()
    url = 'https://example.invalid/local-project'
    assert main(['--ib-home', str(home), 'policy', 'grant-repository', url, '--scope', 'source', '--path', str(repo), '--yes']) == 0
    assert source_disclosure_allowed(load_device_policy(home), repo, server_url='http://127.0.0.1:8000', ib_home=home)
    assert main(['--ib-home', str(home), 'policy', 'revoke-repository', url, '--scope', 'source', '--path', str(repo)]) == 0
    assert not source_disclosure_allowed(load_device_policy(home), repo, server_url='http://127.0.0.1:8000', ib_home=home)

@pytest.mark.asyncio
@pytest.mark.parametrize('purpose', [None, 'unrelated_export'])
async def test_repository_grant_requires_matching_local_purpose(monkeypatch, tmp_path, purpose):
    from interviewbuddy_cli import daemon_ws
    url = 'https://github.com/example/repo'
    monkeypatch.setattr(daemon_ws, 'load_device_policy', lambda _: {'require_explicit_repo_grant': True, 'repository_import_grants': [{'url': url, 'transfer_scope': 'evidence_card', 'server_url': 'http://127.0.0.1:8000', 'purpose': purpose}]})
    result = await daemon_ws.EdgeDaemonWsClient._rpc_repo_resolve_or_fetch(SimpleNamespace(ib_home=tmp_path, server_url='http://127.0.0.1:8000'), 'test', {'url': url})
    assert result['error_code'] == 'LOCAL_REPOSITORY_CONSENT_REQUIRED'
    assert url not in result['message']
    _assert_policy_help(result['message'], 'grant', 'evidence_card')
    _assert_policy_help(result['message'], 'revoke', 'evidence_card')
