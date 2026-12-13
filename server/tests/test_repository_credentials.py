from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.config import get_settings
from app.models import AppSetting, Workspace
from app.domains.project.runtime_cfg import CONSENT_VERSION, runtime_config
from app.platform.auth.secret_storage import seal_setting

REVISION = 'd' * 40


@pytest.fixture
def repository_settings(monkeypatch, secrets_key):
    from app.platform.runtime import recovery_control
    monkeypatch.setattr(recovery_control, 'require_normal', AsyncMock(return_value='a' * 32))
    settings = get_settings()
    monkeypatch.setattr(settings, 'default_workspace_slug', 'personal')
    monkeypatch.setattr(settings, 'workspace_token_hashes', {'scoped': 'a' * 64, 'other': 'b' * 64})
    monkeypatch.setattr(settings, 'github_token', 'fixture-installation-github')
    monkeypatch.setattr(settings, 'gitcode_token', 'fixture-installation-gitcode')
    return {
        'github': {'token': 'fixture-owner-github'},
        'github:22': {'token': 'fixture-other-github'},
        'gitcode:22': {'token': 'fixture-other-gitcode'},
    }


class SettingsSession:
    def __init__(self, slug, rows):
        self.slug = slug
        self.rows = rows

    async def scalar(self, query):
        column = query.column_descriptions[0]['expr']
        if column is Workspace.slug:
            return self.slug
        assert column is Workspace.id
        return 11 if self.slug in self.rows.get('_tenant_boundaries', {'scoped', 'other'}) else None

    async def get(self, model, key):
        assert model is AppSetting
        value = self.rows.get(key)
        return SimpleNamespace(value=seal_setting(key, value)) if value is not None else None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize('require_consent', [True, False])
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_scoped_runtime_credentials_default_to_anonymous(repository_settings, require_consent):
    repository_settings['project-autopilot:11'] = {'enabled': True, 'consent_version': CONSENT_VERSION}
    session = SettingsSession('scoped', repository_settings)
    _, credentials, _ = await runtime_config(session, 11, require_consent=require_consent)
    assert not any(credentials.values())


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_scoped_runtime_uses_only_its_own_token(repository_settings):
    repository_settings['github:11'] = {'token': 'fixture-scoped-github'}
    repository_settings['gitcode:11'] = {'token': '   '}
    session = SettingsSession('scoped', repository_settings)
    _, credentials, _ = await runtime_config(session, 11, require_consent=False)
    assert credentials['github_token'] == 'fixture-scoped-github'
    assert not credentials['gitcode_token']


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_personal_runtime_keeps_database_and_installation_fallbacks(repository_settings):
    session = SettingsSession('personal', repository_settings)
    _, credentials, _ = await runtime_config(session, 11, require_consent=False)
    assert credentials == {
        'github_token': 'fixture-owner-github',
        'gitcode_token': 'fixture-installation-gitcode',
    }


@pytest.mark.asyncio
@pytest.mark.parametrize('slug', [None, 'other-local-workspace', 'personal'])
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_runtime_requires_an_unscoped_personal_workspace_for_fallback(repository_settings, slug, monkeypatch):
    if slug == 'personal':
        repository_settings['_tenant_boundaries'] = {'personal'}
    session = SettingsSession(slug, repository_settings)
    _, credentials, _ = await runtime_config(session, 11, require_consent=False)
    assert not any(credentials.values())


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', ['github', 'gitcode'])
@pytest.mark.parametrize('configured', [False, True])
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_worker_repository_requests_use_workspace_credentials(
    repository_settings, monkeypatch, provider, configured, normal_recovery_for_session_double,
):
    from app.entrypoints.workers import project_worker as worker

    normal_recovery_for_session_double(worker)

    own_token = f'fixture-scoped-{provider}' if configured else None
    if configured:
        repository_settings[f'{provider}:11'] = {'token': own_token}
    claim = SimpleNamespace(workspace_id=11, project_id=2, run_id=3, step_id=4, stage='resolve', payload={})
    run = SimpleNamespace(result_meta={'source_transfer_consent': CONSENT_VERSION}, model_config_fingerprint='', budget={})
    project = {'kind': provider, 'owner': 'example', 'repo': 'fixture'}
    records = {
        (worker.ProjectAnalysis, 3): run,
        (worker.Project, 2): SimpleNamespace(id=2),
        (worker.AnalysisStep, 4): SimpleNamespace(),
    }

    class Session(SettingsSession):
        async def get(self, model, key):
            if model is AppSetting:
                return await super().get(model, key)
            return records[model, key]

    completed = AsyncMock()
    failed = AsyncMock()
    monkeypatch.setattr(worker.jobs, 'heartbeat', AsyncMock(return_value=True))
    monkeypatch.setattr(worker.jobs, 'complete_step', completed)
    monkeypatch.setattr(worker.jobs, 'fail_step', failed)
    monkeypatch.setattr(worker, 'context_for', AsyncMock(return_value=({'project': project}, {})))
    monkeypatch.setattr(worker, 'assert_compatible', lambda *_: None)
    requests = []

    async def send(transport, request):
        requests.append((request.headers.get('Authorization'), request.headers.get('PRIVATE-TOKEN')))
        if request.url.path.endswith('/commits/main'):
            return httpx.Response(200, json={'sha': REVISION})
        return httpx.Response(200, json={'id': 10, 'default_branch': 'main'})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', send)
    await worker.execute_claim(claim, 'fixture-worker', factory=lambda: Session('scoped', repository_settings))
    expected = (f'Bearer {own_token}', None) if provider == 'github' and own_token else (None, own_token)
    assert requests == [expected, expected]
    failed.assert_not_awaited()
    assert completed.await_args.args[2]['target_sha'] == REVISION
