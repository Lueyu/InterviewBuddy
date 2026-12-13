"""Separate-process probe, only invoked against an explicitly restored *_test database."""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.api.deps import require_auth
from app.db import SessionLocal, engine
from app.ai.llm import adapter as llm
from app.platform.repos import github_write as github_publish
from app.ai.llm.billing import reserve
from app.platform.repos.credentials import repository_credentials


async def refused(call):
    try:
        await call
    except HTTPException as error:
        assert error.status_code == 503
    else:
        raise AssertionError('Recovery boundary allowed access')


async def main():
    assert make_url(os.environ['DATABASE_URL']).database.endswith('_test')
    os.environ['SEED_PUBLIC_ORIGIN'] = 'http://localhost'
    os.environ['SEED_SESSION_SECRET'] = 'F6OnlySyntheticSessionSecret_8f991a0e4c62'
    from app.config import get_settings
    await refused(require_auth(authorization='Bearer ' + get_settings().api_token, x_api_token=None))
    await refused(reserve(None, {}, [], 1))
    await refused(llm.get_llm_config())
    await refused(github_publish.get_github_token())
    from app.entrypoints.workers import project_worker
    from app.domains.assessment import worker as assessment_worker
    from app.domains.study import notes as study_notes
    from app.domains.podcast import jobs as podcast_jobs
    from app.domains.project import scheduler as project_scheduler
    await refused(project_worker.reconcile(SessionLocal))
    await refused(assessment_worker.reconcile(SessionLocal))
    await refused(project_scheduler.tick(SessionLocal))
    await refused(study_notes.process_next_note_job(SessionLocal))
    await refused(podcast_jobs.process_next())
    workspace_id = int(sys.argv[1])
    from app.models import AppSetting, Workspace

    async with SessionLocal() as session:
        assert await session.get(Workspace, workspace_id) is not None
        encrypted = await session.get(AppSetting, f'github:{workspace_id}')
        assert encrypted is not None and isinstance(encrypted.value, dict)
        assert 'f6-synthetic-original-secret-9911' not in str(encrypted.value)
        token = encrypted.value.get('token')
        assert isinstance(token, dict) and token.get('$secret') == 'fernet-v1' and token.get('ciphertext')
        await refused(repository_credentials(session, workspace_id))
        missing_id = await session.scalar(text('SELECT COALESCE(MAX(id), 0) + 1 FROM workspaces'))
        assert await repository_credentials(session, missing_id) == {'github_token': '', 'gitcode_token': ''}
        # Even an access-only state change cannot enable paid or credential state.
        await session.execute(text("UPDATE recovery_control SET access_state='NORMAL'"))
        await session.commit()
    await refused(reserve(None, {}, [], 1))
    from unittest.mock import AsyncMock

    from app import main as private_entry
    from app.main import app
    private_entry.question_generation.recover_interrupted = AsyncMock(side_effect=AssertionError('must not resume'))
    private_entry.project_analysis.recover_interrupted = AsyncMock(side_effect=AssertionError('must not resume'))
    private_entry.recover_study_chat = AsyncMock(side_effect=AssertionError('must not resume'))
    private_entry.run_podcast_worker = AsyncMock(side_effect=AssertionError('must not start'))
    async with private_entry.lifespan(app):
        assert private_entry.run_podcast_worker.call_count == 0
        assert private_entry.recover_study_chat.call_count == 0
    for application in [app]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url='http://localhost') as client:
            for path in ['/api/v1/settings/llm', '/api/v1/auth/login', '/api/v1/auth/recover']:
                assert (await client.post(path, json={})).status_code == 503
            assert (await client.get('/healthz')).status_code == 200
    async with SessionLocal.begin() as session:
        await session.execute(text("UPDATE recovery_control SET access_state='QUARANTINED'"))
    from sqlalchemy import delete, select

    from app.config import get_settings
    from app.models import AppSetting
    cfg = get_settings()
    cfg.llm_api_key = cfg.github_token = cfg.gitcode_token = 'synthetic-no-row-env-fallback'
    async with SessionLocal.begin() as session:
        saved = [(row.key, row.value) for row in await session.scalars(select(AppSetting))]
        await session.execute(delete(AppSetting))
    try:
        await refused(llm.get_llm_config())
        await refused(github_publish.get_github_token())
        from app.platform.repos.gitcode_read import get_gitcode_token
        await refused(get_gitcode_token())
    finally:
        async with SessionLocal.begin() as session:
            session.add_all(AppSetting(key=key, value=value) for key, value in saved)
    await engine.dispose()
    print('all boundaries refused; no providers called')


if __name__ == '__main__':
    asyncio.run(main())
