"""HTTP upload consent boundary: configured providers never imply material-sharing consent."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('multiple', [False, True])
@pytest.mark.parametrize('grant', [None, 'false', 'true'])
async def test_upload_external_model_requires_explicit_per_request_grant(monkeypatch, multiple, grant):
    from app.api.v1 import projects
    from app.api.deps import get_workspace
    from app.db import get_session
    from app.config import get_settings

    # Deliberately present but synthetic: no adapter, paid key or network is used.
    monkeypatch.setattr(get_settings(), 'llm_api_key', 'synthetic-provider-present-not-a-real-key')
    monkeypatch.setattr(get_settings(), 'llm_provider', 'openai')
    one = {'name': 'Confirmed project', 'summary': 'Reviewed material', 'key_highlights': [], 'file_tree_sample': []}
    two = [{**one, 'name': 'Project A'}, {**one, 'name': 'Project B'}]
    monkeypatch.setattr(projects, 'extract_text_from_upload_bytes', lambda *_a, **_kw: ('Reviewed text ' * 20, [], 'text'))
    monkeypatch.setattr(projects, 'scan_ephemeral_upload_bytes', lambda *_a, **_kw: dict(one))
    monkeypatch.setattr(projects, 'extract_projects_from_text', lambda *_a, **_kw: two if multiple else [one])
    async def identity_single(dossier, *_a, **_kw): return dossier
    async def identity_multi(_text, dossiers, **_kw): return dossiers
    single = AsyncMock(side_effect=identity_single)
    multi = AsyncMock(side_effect=identity_multi)
    monkeypatch.setattr(projects, 'enrich_dossier_with_llm', single)
    monkeypatch.setattr(projects, 'enrich_multi_projects_with_llm', multi)
    saved = []
    async def persist(_session, _ws, dossier, **_kw):
        saved.append(dossier)
        return SimpleNamespace(id=len(saved)), []
    monkeypatch.setattr(projects, '_upsert_scanned_project_and_memories', persist)
    monkeypatch.setattr(projects, '_project_view', lambda project: {'id': project.id})
    app = FastAPI()
    app.include_router(projects.router)
    app.dependency_overrides[get_workspace] = lambda: SimpleNamespace(id=1, target_role='AI engineer')
    async def session(): yield None
    app.dependency_overrides[get_session] = session
    data = {} if grant is None else {'allow_external_model': grant}
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/projects/scan-ephemeral-upload', data=data, files={'file': ('confirmed.txt', b'Reviewed material', 'text/plain')})
    assert response.status_code == 200, response.text
    assert response.json()['imported'] is True
    assert response.json()['external_model_allowed'] is (grant == 'true')
    assert len(saved) == (2 if multiple else 1)
    assert single.await_count == (1 if grant == 'true' and not multiple else 0)
    assert multi.await_count == (1 if grant == 'true' and multiple else 0)

@pytest.mark.asyncio
@pytest.mark.parametrize('multiple', [False, True])
@pytest.mark.parametrize('grant', [None, False, True])
async def test_text_import_models_require_explicit_request_grant(monkeypatch, multiple, grant):
    from app.api.v1 import projects
    from app.api.deps import get_workspace
    from app.db import get_session
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), 'llm_api_key', 'synthetic-provider-present-not-a-real-key')
    monkeypatch.setattr(get_settings(), 'llm_provider', 'openai')
    dossiers = [{'name': 'Reviewed project A', 'provider': 'pasted_text'}]
    if multiple: dossiers.append({'name': 'Reviewed project B', 'provider': 'pasted_text'})
    monkeypatch.setattr(projects, 'extract_projects_from_text', lambda *_a, **_kw: dossiers)
    async def identity(_text, parsed, **_kw): return parsed
    enhance = AsyncMock(side_effect=identity)
    monkeypatch.setattr(projects, 'enrich_multi_projects_with_llm', enhance)
    saved = []
    async def persist(_session, _ws, dossier, **_kw):
        saved.append(dossier)
        return SimpleNamespace(id=len(saved)), []
    monkeypatch.setattr(projects, '_upsert_scanned_project_and_memories', persist)
    monkeypatch.setattr(projects, '_project_view', lambda project: {'id': project.id})
    app = FastAPI()
    app.include_router(projects.router)
    app.dependency_overrides[get_workspace] = lambda: SimpleNamespace(id=1, target_role='AI engineer')
    async def session(): yield None
    app.dependency_overrides[get_session] = session
    body = {'text': 'Reviewed AI engineering material with no real personal data.'}
    if grant is not None: body['allow_external_model'] = grant
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/projects/import-text', json=body)
        assert response.status_code == 200, response.text
        assert response.json()['external_model_allowed'] is (grant is True)
        assert len(saved) == len(dossiers)
        assert enhance.await_count == (1 if grant is True else 0)
        invalid = await client.post('/projects/import-text', json={**body, 'allow_external_model': 'true'})
        assert invalid.status_code == 422
