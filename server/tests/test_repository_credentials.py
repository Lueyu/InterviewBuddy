from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import get_settings
from app.domains.project.runtime_cfg import CONSENT_VERSION, runtime_config
from app.models import AppSetting, Workspace
from app.platform.auth.secret_storage import seal_setting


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
