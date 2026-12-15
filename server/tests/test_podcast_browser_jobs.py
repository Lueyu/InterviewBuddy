"""The import response must not strand a request-only credential in a durable queue."""
import asyncio
import base64
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from test_podcasts import ROOT, client, import_questions, library, question
from test_podcasts import content as content
from test_podcasts import isolated_api_engine as isolated_api_engine

from app.domains.podcast import jobs
from app.models.podcast import PodcastEpisode
from app.platform.runtime.local_byok import LOCAL_BYOK_HEADER, get_request_local_byok
from app.platform.tts import resolve_workspace_tts_config

pytestmark = pytest.mark.usefixtures("enrolled_default_owner", "synthetic_generation_quota")


def _browser(api, key):
    payload = {
        "llm": {"api_key": key, "provider": "custom", "model": "a", "base_url": "https://fixture.invalid/v1"},
        "tts": {"api_key": "speech-only", "provider": "custom"},
    }
    api.headers[LOCAL_BYOK_HEADER.decode()] = base64.b64encode(json.dumps(payload).encode()).decode()


@pytest.mark.asyncio
async def test_preclaim_batch_filter_secrets_retry_and_reuse(db_session, test_workspace, content, monkeypatch):
    one = await question(db_session, test_workspace, title="One")
    two = await question(db_session, test_workspace, title="Two")
    key = str(uuid4())
    entered, resume = asyncio.Event(), asyncio.Event()
    seen = []

    async def generate(session, workspace_id, *, title, **kwargs):
        bundle = get_request_local_byok()
        seen.append((workspace_id, title, bundle.llm["api_key"] == key, bundle.tts is None))
        entered.set()
        await resume.wait()
        if len(seen) == 1:
            raise RuntimeError("interrupted")
        return [{"title": title, "script": "Generated in this browser scope"}]

    monkeypatch.setattr(content, "make_scripts", generate)
    async with client(test_workspace) as api:
        _browser(api, key)
        ids = await import_questions(api, one.id, two.id)
        try:
            await asyncio.wait_for(entered.wait(), 3)
            assert get_request_local_byok() is None
            running = await library(api)
            assert len(running["episodes"]) == 2 and all(not ep["error"] for ep in running["episodes"])
            assert await import_questions(api, one.id, two.id) == ids
            assert not await jobs.process_next()
            stored = await db_session.scalars(select(func.row_to_json(PodcastEpisode.__table__.table_valued())).where(
                PodcastEpisode.id.in_(ids)))
            assert all(key not in json.dumps(row) and "speech-only" not in json.dumps(row) for row in stored)
        finally:
            resume.set()
        await asyncio.wait_for(asyncio.gather(*jobs._active), 10)
        episodes = (await library(api))["episodes"]
        assert sorted(ep["status"] for ep in episodes) == ["draft", "script_failed"]
        failed = next(ep["id"] for ep in episodes if ep["status"] == "script_failed")
        key = str(uuid4())
        _browser(api, key)
        reply = await api.post(f"{ROOT}/episodes/{failed}/retry")
        assert reply.status_code == 200
        await asyncio.wait_for(asyncio.gather(*jobs._active), 10)
        assert {ep["status"] for ep in (await library(api))["episodes"]} == {"draft"}
    assert len(seen) == 3 and {v[1] for v in seen} == {"One", "Two"}
    assert all(w == test_workspace.id and correct and scoped for w, _, correct, scoped in seen)


@pytest.mark.asyncio
async def test_expiry_never_reassigns_caller_paid_work(db_session, test_workspace, content, monkeypatch):
    item = await question(db_session, test_workspace)
    started, release = asyncio.Event(), asyncio.Event()
    attempts = []

    async def delayed(*args, **kwargs):
        attempts.append(get_request_local_byok() is not None)
        started.set()
        if len(attempts) == 1:
            await release.wait()
        return [{"title": "Late result", "script": "Should never be published"}]

    monkeypatch.setattr(content, "make_scripts", delayed)
    async with client(test_workspace) as api:
        _browser(api, str(uuid4()))
        (eid,) = await import_questions(api, item.id)
        try:
            await asyncio.wait_for(started.wait(), 3)
            await db_session.execute(update(PodcastEpisode).where(PodcastEpisode.id == eid)
                                     .values(lease_until=func.now() - jobs.LEASE))
            await db_session.commit()
            await jobs.process_next()
        finally:
            release.set()
        await asyncio.wait_for(asyncio.gather(*jobs._active), 10)
        ep = (await library(api))["episodes"][0]
        assert ep["status"] == "script_failed" and "重试" in ep["error"]
        assert attempts == [True] and ep["title"] != "Late result"


@pytest.mark.asyncio
async def test_browser_synthesis_gets_only_tts_and_is_idempotent(db_session, test_workspace, content, monkeypatch):
    from app.platform import tts

    monkeypatch.setattr(tts, "resolve_workspace_tts_config", resolve_workspace_tts_config)
    item = await question(db_session, test_workspace)
    configured = []

    async def synthesize(script, *, cfg):
        bundle = get_request_local_byok()
        configured.append((bundle.llm is None, cfg["source"], cfg["api_key"] == "speech-only"))
        return b"ID3", 5.0

    monkeypatch.setattr(content, "synthesize_mp3", synthesize)
    async with client(test_workspace) as api:
        _browser(api, str(uuid4()))
        (eid,) = await import_questions(api, item.id)
        await asyncio.wait_for(asyncio.gather(*jobs._active), 10)
        for _ in range(2):
            r = await api.post(f"{ROOT}/episodes/{eid}/synthesize")
            assert r.status_code == 200
            await asyncio.wait_for(asyncio.gather(*jobs._active), 10)
        ep = (await library(api))["episodes"][0]
        assert ep["status"] == "ready" and not ep["error"]
        assert "speech-only" not in json.dumps(ep)
        assert configured == [(True, "local_byok", True)]


@pytest.mark.asyncio
async def test_shutdown_cancels_but_does_not_release_browser_lease(db_session, test_workspace, content, monkeypatch):
    item = await question(db_session, test_workspace)
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def delayed(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(content, "make_scripts", delayed)
    async with client(test_workspace) as api:
        _browser(api, str(uuid4()))
        (eid,) = await import_questions(api, item.id)
        await asyncio.wait_for(started.wait(), 3)
        await asyncio.wait_for(jobs.shutdown_browser_batches(), 3)
        assert cancelled.is_set() and not jobs._active
        assert not await jobs.process_next()
        ep = await db_session.get(PodcastEpisode, eid)
        assert ep.lease_token and ep.error and ep.status == "generating"
