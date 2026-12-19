"""Lease-backed podcast jobs. Content callbacks run outside claim and result transactions."""

import asyncio
import logging
import math
from contextlib import suppress
from contextvars import Context
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from importlib import import_module
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, update

from app.ai.llm.billing import BudgetPolicyError
from app.ai.telemetry.diagnostics import record_diagnostic, redact_sensitive_text
from app.db import SessionLocal
from app.domains.podcast.library import episode_topic, extend_series_playlists, lock_workspace, podcast_caption
from app.domains.podcast.preview import legacy_offline_script
from app.domains.podcast.voice import estimate_tts_metadata
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastSource
from app.models.system_diagnostic import SystemDiagnostic
from app.platform.runtime.local_byok import (
    LocalByokBundle,
    bind_local_byok,
    get_request_local_byok,
    resolve_local_byok_llm,
    resolve_local_byok_tts,
)
from app.platform.runtime.recovery_control import require_normal
from app.platform.storage import DEFAULT_PODCAST_TTL_DAYS, get_object_store, podcast_audio_object_key

logger = logging.getLogger(__name__)

LEASE = timedelta(seconds=45)
POLL_SECONDS = 1
BROWSER_WAIT_SECONDS = 30
BROWSER_BATCH_SECONDS = 600
BROWSER_CLEANUP_SECONDS = 5
UNCONFIRMED = "上次制作结果未确认，可能已产生费用。请先核对后再手动重试。"
MAX_AUDIO_BYTES = 64 * 1024 * 1024
_browser_slots = asyncio.Semaphore(2)
INTERRUPTED = "本次制作使用的浏览器授权已中断，请在配置模型的浏览器里重试。"

FAILURES = {
    EpisodeStatus.GENERATING: (EpisodeStatus.SCRIPT_FAILED, "讲稿生成失败。请检查已配置的模型后重试。"),
    EpisodeStatus.SYNTHESIZING: (EpisodeStatus.AUDIO_FAILED, "音频合成失败。请检查云端语音合成配置后重试。"),
}


@dataclass(frozen=True)
class Claim:
    episode_id: int
    workspace_id: int
    status: EpisodeStatus
    token: UUID

    def condition(self):
        return (
            (PodcastEpisode.id == self.episode_id)
            & (PodcastEpisode.workspace_id == self.workspace_id)
            & (PodcastEpisode.status == self.status)
            & (PodcastEpisode.lease_token == self.token)
            & (PodcastEpisode.lease_until > func.clock_timestamp())
        )


@dataclass
class _BatchLease:
    first: Claim
    generation: str
    cleaning: bool = False


_active: dict[asyncio.Task, _BatchLease] = {}


async def _claim_next():
    async with SessionLocal.begin() as session:
        row = (
            await session.execute(
                select(
                    PodcastEpisode.id,
                    PodcastEpisode.workspace_id,
                    PodcastEpisode.status,
                    PodcastEpisode.error,
                )
                .where(
                    PodcastEpisode.status.in_(FAILURES),
                    or_(PodcastEpisode.lease_until.is_(None), PodcastEpisode.lease_until <= func.clock_timestamp()),
                )
                .order_by(PodcastEpisode.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).one_or_none()
        if row is None:
            return None

        if row.error is not None:
            # An expired browser grant or an unconfirmed paid attempt requires explicit retry.
            await session.execute(
                update(PodcastEpisode)
                .where(PodcastEpisode.id == row.id)
                .values(status=FAILURES[row.status][0], lease_token=None, lease_until=None)
            )
            return None

        claim = Claim(row.id, row.workspace_id, EpisodeStatus(row.status), uuid4())
        await session.execute(
            update(PodcastEpisode)
            .where(PodcastEpisode.id == row.id)
            .values(
                lease_token=claim.token,
                lease_until=func.clock_timestamp() + LEASE,
            )
        )
        return claim


async def _with_lease(claim, operation):
    """Renew outstanding rows in this batch, including time waiting for a browser slot."""
    work = asyncio.create_task(operation)
    try:
        while True:
            done, _ = await asyncio.wait({work}, timeout=LEASE.total_seconds() / 3)
            if done:
                return work.result()
            async with SessionLocal.begin() as session:
                renewed = await session.execute(
                    update(PodcastEpisode)
                    .where(
                        PodcastEpisode.workspace_id == claim.workspace_id,
                        PodcastEpisode.status == claim.status,
                        PodcastEpisode.lease_token == claim.token,
                        PodcastEpisode.lease_until > func.clock_timestamp(),
                    )
                    .values(lease_until=func.clock_timestamp() + LEASE)
                )
                if not renewed.rowcount:
                    return
    finally:
        if not work.done():
            work.cancel()
        await asyncio.gather(work, return_exceptions=True)


async def _browser_batch(claims, bundle, generation):
    async def generate(local_bundle):
        with bind_local_byok(local_bundle):
            for claim in claims:
                async with asyncio.timeout(BROWSER_WAIT_SECONDS):
                    await _browser_slots.acquire()
                try:
                    if await require_normal() != generation:
                        return
                    await _run_claim(claim)
                finally:
                    _browser_slots.release()

    first = claims[0]
    cancelled = False
    try:
        async with asyncio.timeout(BROWSER_BATCH_SECONDS):
            await _with_lease(first, generate(bundle))
    except asyncio.CancelledError:
        cancelled = True
    except Exception as exc:
        logger.error("Podcast browser batch interrupted (%s)", type(exc).__name__)

    # _with_lease has drained the child. Drop credentials outside the exception
    # handler, before any DB wait. Completed or reassigned rows no longer match.
    del bundle
    lease = _active.get(asyncio.current_task())
    if lease is not None:
        lease.cleaning = True
    await _close_browser_lease(first, generation)
    if cancelled:
        raise asyncio.CancelledError


async def _close_browser_lease(first, generation):
    try:
        async with asyncio.timeout(BROWSER_CLEANUP_SECONDS):
            async with SessionLocal.begin() as session:
                if await require_normal(session) == generation:
                    await session.execute(
                        update(PodcastEpisode)
                        .where(
                            PodcastEpisode.workspace_id == first.workspace_id,
                            PodcastEpisode.status == first.status,
                            PodcastEpisode.lease_token == first.token,
                        )
                        .values(status=FAILURES[first.status][0], lease_token=None, lease_until=None)
                    )
    except Exception as exc:
        # The existing interruption marker also fences a late lease recovery.
        logger.warning("Podcast cleanup deferred until lease expiry (%s)", type(exc).__name__)


async def commit_queued(session, workspace_id, episode_ids, status):
    """Publish new work atomically. Only persisted settings may use the durable worker."""
    llm = resolve_local_byok_llm() if status == EpisodeStatus.GENERATING else None
    tts = resolve_local_byok_tts() if status == EpisodeStatus.SYNTHESIZING else None
    if not episode_ids or not (llm or tts):
        await session.commit()
        return

    token = uuid4()
    generation = await require_normal(session)
    leased = await session.execute(
        update(PodcastEpisode)
        .where(
            PodcastEpisode.workspace_id == workspace_id,
            PodcastEpisode.id.in_(episode_ids),
            PodcastEpisode.status == status,
            PodcastEpisode.lease_token.is_(None),
        )
        .values(lease_token=token, lease_until=func.clock_timestamp() + LEASE, error=INTERRUPTED)
    )
    if leased.rowcount != len(episode_ids):
        raise RuntimeError("Failed to claim new podcast episodes")
    await session.commit()

    claims = [Claim(eid, workspace_id, status, token) for eid in episode_ids]
    # Do not inherit unrelated model slots, headers or request-scoped sessions.
    batch = _browser_batch(claims, LocalByokBundle(llm=llm, tts=tts), generation)
    task = asyncio.create_task(batch, context=Context())
    _active[task] = _BatchLease(claims[0], generation)
    task.add_done_callback(_active.pop, context=Context())


async def shutdown_browser_batches():
    tasks = _active.copy()
    for task, lease in tasks.items():
        if not lease.cleaning:
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    # Cancellation before the coroutine's first tick skips its cleanup entirely.
    await asyncio.gather(*(
        _close_browser_lease(lease.first, lease.generation)
        for lease in tasks.values() if not lease.cleaning
    ))


async def _release(claim):
    async with SessionLocal.begin() as session:
        await session.execute(
            update(PodcastEpisode)
            .where(
                PodcastEpisode.id == claim.episode_id,
                PodcastEpisode.lease_token == claim.token,
            )
            .values(lease_token=None, lease_until=None)
        )


async def _generate_scripts(claim, content):
    async with SessionLocal() as session:
        source = (
            await session.execute(
                select(
                    PodcastSource.title,
                    PodcastSource.answer,
                    episode_topic(claim.workspace_id),
                    PodcastSource.series,
                    PodcastSource.source_type,
                    PodcastSource.language,
                )
                .select_from(PodcastEpisode)
                .join(PodcastSource)
                .where(claim.condition())
            )
        ).one_or_none()
    if source is None:
        return None

    async with SessionLocal() as session:
        scripts = await content.make_scripts(
            session,
            claim.workspace_id,
            title=podcast_caption(source.title),
            answer=source.answer,
            topic=source.topic or "面试练习",
            series=source.series,
            source=source.source_type,
            **({"language": source.language} if source.language != "zh" else {}),
        )

    if not isinstance(scripts, list) or not scripts or (not source.series and len(scripts) != 1):
        raise ValueError("Invalid number of podcast scripts")
    parts = []
    for script in scripts:
        title, text = script["title"].strip(), script["script"].strip()
        if not title or not text or "\x00" in title or "\x00" in text:
            raise ValueError("Empty or invalid podcast script")
        parts.append((title, text))
    return parts


async def _generate_audio(claim, content):
    # Configuration may have changed after admission; reject before TTS spends.
    get_object_store()
    async with SessionLocal() as session:
        from app.platform.tts import TtsError, resolve_workspace_tts_config
        cfg = await resolve_workspace_tts_config(session, claim.workspace_id)
        if not cfg.get("api_key"):
            raise TtsError("TTS_UNCONFIGURED", "请先配置工作区语音 Key。", 503)
        episode = (
            await session.execute(
                select(PodcastEpisode.script, PodcastEpisode.tts_params_json, PodcastSource.language)
                .join(PodcastSource)
                .where(claim.condition())
            )
        ).one_or_none()
    if episode is None:
        return None
    if not (episode.script or "").strip() or legacy_offline_script(episode.script, episode.tts_params_json):
        raise ValueError("Podcast script not eligible for paid synthesis")

    audio, seconds = await content.synthesize_mp3(
        episode.script, cfg=cfg, **({"language": episode.language} if episode.language != "zh" else {})
    )
    if not isinstance(audio, bytes) or not 0 < len(audio) <= MAX_AUDIO_BYTES:
        raise ValueError("Invalid podcast audio data")
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Invalid podcast audio duration")
    tts_meta = estimate_tts_metadata(episode.script, language=episode.language, cfg=cfg)
    tts_meta["cost_cny"] = None
    tts_meta["tts_params_json"]["billing_source"] = "byok"
    return audio, seconds, tts_meta


async def _generate(claim):
    content = import_module("app.domains.podcast.content")
    if claim.status == EpisodeStatus.GENERATING:
        return await _generate_scripts(claim, content)
    return await _generate_audio(claim, content)


async def _save_scripts(claim, parts):
    async with SessionLocal.begin() as session:
        if await lock_workspace(session, claim.workspace_id) is None:
            return
        title, script = parts[0]
        source_id = await session.scalar(
            update(PodcastEpisode)
            .where(claim.condition())
            .values(
                title=title,
                script=script,
                status=EpisodeStatus.DRAFT,
                error=None,
                lease_token=None,
                lease_until=None,
            )
            .returning(PodcastEpisode.source_id)
        )
        if source_id is None or len(parts) == 1:
            return

        following = [
            PodcastEpisode(
                workspace_id=claim.workspace_id,
                source_id=source_id,
                part=part,
                title=title,
                script=script,
                status=EpisodeStatus.DRAFT,
            )
            for part, (title, script) in enumerate(parts[1:], start=2)
        ]
        session.add_all(following)
        await session.flush()
        await extend_series_playlists(session, claim.workspace_id, claim.episode_id, [row.id for row in following])


async def _finish(claim, **values) -> bool:
    async with SessionLocal.begin() as session:
        updated_id = await session.scalar(
            update(PodcastEpisode)
            .where(claim.condition())
            .values(
                lease_token=None,
                lease_until=None,
                **values,
            )
            .returning(PodcastEpisode.id)
        )
        return updated_id is not None


async def _mark_paid_attempt(claim):
    """A crash after this commit must not convert an unknown charge to an automatic retry."""
    async with SessionLocal.begin() as session:
        result = await session.execute(
            update(PodcastEpisode)
            .where(claim.condition(), or_(PodcastEpisode.error.is_(None), PodcastEpisode.error == INTERRUPTED))
            .values(error=UNCONFIRMED)
        )
        return result.rowcount == 1


async def _record_failure(claim, exc):
    logger.warning("Podcast episode %s failed in %s (%s)", claim.episode_id, claim.status, type(exc).__name__)
    status, error = FAILURES[claim.status]
    is_budget = isinstance(exc, BudgetPolicyError)
    if is_budget:
        error = str(exc)
    else:
        content_mod = import_module("app.domains.podcast.content")
        user_error_types = tuple(
            cls
            for cls in (
                getattr(content_mod, "PodcastScriptError", None),
                getattr(content_mod, "PodcastAudioError", None),
            )
            if isinstance(cls, type) and issubclass(cls, BaseException)
        )
        if user_error_types and isinstance(exc, user_error_types):
            user_msg = redact_sensitive_text(str(exc), max_bytes=400).strip()
            if user_msg:
                error = user_msg
    if not await _finish(claim, status=status, error=error):
        return False
    await record_diagnostic(
        category=SystemDiagnostic.CATEGORY_PODCAST,
        outcome=SystemDiagnostic.OUTCOME_FAILED,
        severity="warning" if is_budget else "error",
        workspace_id=claim.workspace_id,
        source_task_id=f"podcast:{claim.episode_id}",
        error_code="PODCAST_BUDGET_EXHAUSTED" if is_budget else f"PODCAST_{status.value.upper()}",
        summary={
            "episode_id": claim.episode_id,
            "stage": claim.status.value,
            "exception_type": type(exc).__name__,
            "message": error,
        },
        repro_payload={
            "input": {
                "episode_id": claim.episode_id,
                "stage": claim.status.value,
            },
            "error": {
                "exception_type": type(exc).__name__,
                "detail": error if get_request_local_byok() else redact_sensitive_text(str(exc), max_bytes=2048),
                "user_message": error,
            },
        },
    )
    return True


async def _run_claim(claim):
    object_key = None
    try:
        if not await _mark_paid_attempt(claim):
            return
        result = await _generate(claim)
        if result is None:
            return
        if claim.status == EpisodeStatus.GENERATING:
            await _save_scripts(claim, result)
            return

        audio, seconds, tts_meta = result
        store = get_object_store()
        # A stale upload must never overwrite or delete its successor's audio.
        object_key = podcast_audio_object_key(claim.workspace_id, claim.episode_id, revision=uuid4())
        obj_meta = await store.put(
            object_key,
            audio,
            content_type="audio/mpeg",
            ttl_days=DEFAULT_PODCAST_TTL_DAYS,
        )
        updated = await _finish(
            claim,
            status=EpisodeStatus.READY,
            error=None,
            duration_seconds=seconds,
            audio_object_key=obj_meta.key,
            audio_expires_at=obj_meta.expires_at,
            tts_model=tts_meta["tts_model"],
            tts_voice=tts_meta["tts_voice"],
            tts_speed=tts_meta["tts_speed"],
            tts_params_json=tts_meta["tts_params_json"],
            cost_cny=tts_meta["cost_cny"],
            generated_at=datetime.now(timezone.utc),
        )
        if updated:
            return
    except Exception as exc:
        try:
            if not await _record_failure(claim, exc):
                # The READY commit may have succeeded despite a lost acknowledgment.
                return
        except Exception as failure:
            logger.error("Podcast episode %s finalization unavailable (%s)", claim.episode_id, type(failure).__name__)
            return
    if object_key is not None:
        # Only a confirmed stale write or a fenced failure can discard this revision.
        with suppress(Exception):
            await store.delete(object_key)


async def process_next():
    await require_normal()
    claim = await _claim_next()
    if claim is None:
        return False
    try:
        await _with_lease(claim, _run_claim(claim))
    except asyncio.CancelledError:
        try:
            async with asyncio.timeout(5):
                await _release(claim)
        except Exception as exc:
            logger.warning(
                "Podcast episode %s lease will expire after shutdown (%s)", claim.episode_id, type(exc).__name__
            )
        raise
    return True


async def run_worker():
    from app.platform.runtime.recovery_control import RecoveryBlocked
    while True:
        try:
            if await process_next():
                continue
        except RecoveryBlocked:
            logger.warning('Podcast worker stopped: RECOVERY_QUARANTINED; leases unchanged')
            return
        except Exception as exc:
            logger.error("Podcast queue transaction failed (%s)", type(exc).__name__)
        await asyncio.sleep(POLL_SECONDS)
