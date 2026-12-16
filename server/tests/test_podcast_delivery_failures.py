"""A failure after paid work must never turn into silent paid redelivery."""
import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, update

from app.domains.podcast import jobs
from app.models.podcast import EpisodeStatus, PodcastEpisode
from test_podcast_browser_jobs import _browser
from test_podcasts import ROOT, client, import_questions, question
from test_podcasts import content as content
from test_podcasts import isolated_api_engine as isolated_api_engine

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enrolled_default_owner", "synthetic_generation_quota")]


@pytest.mark.parametrize("failure", ["put", "finish", "indeterminate"])
async def test_paid_audio_storage_failure_needs_explicit_retry(
    db_session, test_workspace, content, monkeypatch, failure
):
    item = await question(db_session, test_workspace)
    calls = []
    objects = set()
    store = jobs.get_object_store()
    put, delete, finish = store.put, store.delete, jobs._finish

    async def charge(script, *, cfg):
        calls.append(script)
        return b"ID3", 5.0

    async def upload(key, *args, **kwargs):
        if failure == "put":
            raise OSError("failed to upload")
        meta = await put(key, *args, **kwargs)
        objects.add(key)
        return meta

    async def remove(key):
        await delete(key)
        objects.discard(key)

    async def persist(claim, **values):
        if values["status"] == EpisodeStatus.READY:
            if failure == "indeterminate":
                await finish(claim, **values)
            raise ConnectionError("lost acknowledgment")
        return await finish(claim, **values)

    async with client(test_workspace) as api:
        (eid,) = await import_questions(api, item.id)
        assert await jobs.process_next()
        assert (await api.post(f"{ROOT}/episodes/{eid}/synthesize")).status_code == 200
        monkeypatch.setattr(content, "synthesize_mp3", charge)
        monkeypatch.setattr(jobs, "get_object_store", lambda: store)
        monkeypatch.setattr(store, "put", upload)
        monkeypatch.setattr(store, "delete", remove)
        monkeypatch.setattr(jobs, "_finish", persist)
        assert await jobs.process_next()
        episode = await db_session.get(PodcastEpisode, eid)
        assert not episode.lease_token and not episode.lease_until
        if failure == "indeterminate":
            assert episode.status == EpisodeStatus.READY and not episode.error
            assert objects == {episode.audio_object_key}
        else:
            assert episode.status == EpisodeStatus.AUDIO_FAILED and episode.error
            assert not objects
        assert not await jobs.process_next()
        assert len(calls) == 1


async def test_unavailable_failure_store_cannot_recharge_expired_audio(
    db_session, test_workspace, content, monkeypatch
):
    item = await question(db_session, test_workspace)
    calls = []

    async def charge(script, *, cfg):
        calls.append(script)
        raise OSError("upstream outcome unknown")

    async def unavailable(*args, **kwargs):
        raise ConnectionError("database temporarily unavailable")

    async with client(test_workspace) as api:
        (eid,) = await import_questions(api, item.id)
        assert await jobs.process_next()
        assert (await api.post(f"{ROOT}/episodes/{eid}/synthesize")).status_code == 200
        monkeypatch.setattr(content, "synthesize_mp3", charge)
        with monkeypatch.context() as patch:
            patch.setattr(jobs, "_finish", unavailable)
            assert await jobs.process_next()
        await db_session.execute(
            update(PodcastEpisode).where(PodcastEpisode.id == eid).values(lease_until=func.now() - jobs.LEASE)
        )
        await db_session.commit()
        assert not await jobs.process_next()
        episode = await db_session.get(PodcastEpisode, eid)
        assert episode.status == EpisodeStatus.AUDIO_FAILED and episode.error and not episode.lease_token
        assert len(calls) == 1


async def test_script_save_failure_is_contained_to_one_browser_episode(
    db_session, test_workspace, content, monkeypatch
):
    first = await question(db_session, test_workspace, title="First")
    second = await question(db_session, test_workspace, title="Second")
    save = jobs._save_scripts
    processed = []

    async def save_one(claim, parts):
        processed.append(claim.episode_id)
        if len(processed) == 1:
            raise OSError("write failed")
        await save(claim, parts)

    monkeypatch.setattr(jobs, "_save_scripts", save_one)
    async with client(test_workspace) as api:
        _browser(api, str(uuid4()))
        ids = await import_questions(api, first.id, second.id)
        await asyncio.wait_for(asyncio.gather(*jobs._active), 10)
        assert processed == ids
        episodes = [await db_session.get(PodcastEpisode, eid) for eid in ids]
        assert [e.status for e in episodes] == [EpisodeStatus.SCRIPT_FAILED, EpisodeStatus.DRAFT]
        assert all(e.lease_token is None and e.lease_until is None for e in episodes)


async def test_browser_slot_wait_has_an_upper_bound_and_releases_pending_rows(
    db_session, test_workspace, content, monkeypatch
):
    item = await question(db_session, test_workspace)
    monkeypatch.setattr(jobs, "_browser_slots", asyncio.Semaphore(0))
    monkeypatch.setattr(jobs, "BROWSER_WAIT_SECONDS", 0.05)
    async with client(test_workspace) as api:
        _browser(api, str(uuid4()))
        (eid,) = await import_questions(api, item.id)
        await asyncio.wait_for(asyncio.gather(*jobs._active), 3)
        ep = await db_session.get(PodcastEpisode, eid)
        assert ep.status == EpisodeStatus.SCRIPT_FAILED and ep.lease_token is None and ep.error
        assert not jobs._active
        assert not await jobs.process_next()


async def test_database_unavailable_after_script_generation_does_not_repeat_spend(
    db_session, test_workspace, content, monkeypatch
):
    item = await question(db_session, test_workspace)
    generated = []

    async def lost_store(*args, **kwargs):
        raise ConnectionError("commit unavailable")

    async with client(test_workspace) as api:
        (eid,) = await import_questions(api, item.id)
        with monkeypatch.context() as patch:
            async def generate(*args, **kwargs):
                generated.append(eid)
                for name in ("_mark_paid_attempt", "_finish", "_save_scripts"):
                    patch.setattr(jobs, name, lost_store)
                return [{"title": "Paid result", "script": "Completed exactly once"}]

            patch.setattr(content, "make_scripts", generate)
            assert await jobs.process_next()
        await db_session.execute(
            update(PodcastEpisode).where(PodcastEpisode.id == eid).values(lease_until=func.now() - jobs.LEASE)
        )
        await db_session.commit()
        assert not await jobs.process_next()
        episode = await db_session.get(PodcastEpisode, eid)
        assert episode.status == EpisodeStatus.SCRIPT_FAILED and not episode.lease_token
        assert episode.error and generated == [eid]


async def test_browser_cleanup_drops_batch_before_locked_row_is_released(
    db_session, test_workspace, content, monkeypatch
):
    item = await question(db_session, test_workspace)
    monkeypatch.setattr(jobs, "_browser_slots", asyncio.Semaphore(0))
    monkeypatch.setattr(jobs, "BROWSER_WAIT_SECONDS", 1)
    monkeypatch.setattr(jobs, "BROWSER_CLEANUP_SECONDS", 0.2)
    async with client(test_workspace) as api:
        _browser(api, str(uuid4()))
        (eid,) = await import_questions(api, item.id)
        async with jobs.SessionLocal.begin() as locker:
            row = await locker.get(PodcastEpisode, eid, with_for_update=True)
            assert row.lease_token and row.error == jobs.INTERRUPTED
            assert jobs._active
            await asyncio.wait_for(asyncio.gather(*jobs._active), 3)
            assert not jobs._active
            row.lease_until = func.now() - jobs.LEASE
        assert not await jobs.process_next()
        episode = await db_session.get(PodcastEpisode, eid)
        assert episode.status == EpisodeStatus.SCRIPT_FAILED and not episode.lease_token
