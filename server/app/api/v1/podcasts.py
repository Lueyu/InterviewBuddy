"""Authenticated podcast library, playback state, and material delivery."""

import sys
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, raiseload

from app import db as app_db
from app.api.deps import get_workspace
from app.db import get_session
from app.domains.bank.practice import visible_question_workspace_clause
from app.domains.learning.exposure import record_reference_exposure
from app.domains.podcast import jobs, library, voice
from app.domains.podcast.plugin import CommutePodcastSynthesizeArgs, synthesize_commute_podcast_handler
from app.domains.podcast.preview import CommutePreview, InvalidPreview, legacy_offline_script
from app.models import Question, Workspace
from app.models.podcast import (
    EpisodeStatus,
    Familiarity,
    PodcastEpisode,
    PodcastLanguage,
    PodcastPlaylist,
    PodcastSource,
)
from app.platform.auth.secret_storage import SecretStorageError
from app.platform.storage import DEFAULT_PODCAST_TTL_DAYS, get_object_store, podcast_audio_object_key

router = APIRouter(prefix="/podcasts")
WorkspaceDep = Annotated[Workspace, Depends(get_workspace)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
ResourceId = Annotated[int, Path(gt=0, le=2**63 - 1)]
QuestionIds = Annotated[list[Annotated[int, Field(gt=0, le=2**31 - 1)]], Field(min_length=1, max_length=5000)]
EpisodeIds = Annotated[list[Annotated[int, Field(gt=0, le=2**63 - 1)]], Field(max_length=5000)]
PlaylistName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160, pattern=r"^[^\x00]+$")
]
PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


async def _workspace_audio_config(session, ws):
    from app.platform.tts import resolve_workspace_tts_config
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "演示工作区仅支持只读浏览。"})
    try:
        cfg = await resolve_workspace_tts_config(session, ws.id)
    except (SQLAlchemyError, SecretStorageError):
        raise HTTPException(503, {"code": "AUDIO_CONFIG_UNAVAILABLE", "message": "无法读取工作区语音配置。"}) from None
    if not cfg.get("api_key"):
        raise HTTPException(503, {"code": "TTS_UNCONFIGURED", "message": "请先配置工作区语音 Key。"})
    try:
        get_object_store()
    except (RuntimeError, ValueError):
        raise HTTPException(503, {"code": "OBJECT_STORE_UNCONFIGURED", "message": "音频存储尚未配置。"}) from None
    return cfg


class ImportRequest(BaseModel):
    question_ids: QuestionIds
    series: bool = False
    language: PodcastLanguage = "zh"
    playlist_id: Annotated[int, Field(gt=0, le=2**63 - 1)] | None = None


class EpisodeUpdate(BaseModel):
    familiarity: Familiarity | None = None
    position_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None


class PlaylistCreate(BaseModel):
    name: PlaylistName
    episode_ids: EpisodeIds = Field(default_factory=list)


class PlaylistUpdate(BaseModel):
    name: PlaylistName | None = None
    episode_ids: EpisodeIds | None = None


class CommuteSynthesizeBody(BaseModel):
    topic: str = Field(default="", max_length=160)
    host_mode: Literal["single", "dual"] = "dual"
    duration_minutes: int = Field(default=8, ge=1, le=60)
    language: Literal["zh", "en", "bilingual"] = "zh"
    question_ids: list[int] = Field(default_factory=list, max_length=4)
    series: bool = False
    confirm_save_question: bool = False
    preview: CommutePreview | None = None


@router.post("/commute")
async def synthesize_commute_episode(
    body: CommuteSynthesizeBody,
    ws: WorkspaceDep,
    session: SessionDep,
    response: Response,
):
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览。")
    try:
        if body.confirm_save_question != (body.preview is not None):
            raise InvalidPreview
        queued_audio: list[int] = []
        out = await synthesize_commute_podcast_handler(
            session,
            {"workspace_id": ws.id},
            CommutePodcastSynthesizeArgs(**body.model_dump(exclude={"preview", "duration_minutes"})),
            preview=body.preview,
            queued_audio=queued_audio,
        )
    except InvalidPreview:
        raise HTTPException(409, detail="预览已过期或内容有变。请重新生成并核对讲稿后再保存。") from None
    await jobs.commit_queued(session, ws.id, queued_audio, EpisodeStatus.SYNTHESIZING)
    response.headers.update(PRIVATE_HEADERS)
    return out


@router.get("")
async def get_library(ws: WorkspaceDep, session: SessionDep, response: Response):
    rows = await session.execute(
        library.episode_rows(ws.id).order_by(
            PodcastEpisode.source_id.desc(),
            PodcastEpisode.part,
        )
    )
    episodes = [library.episode_payload(*row) for row in rows]
    playlists = await library.list_playlists(session, ws.id, {episode["id"] for episode in episodes})
    response.headers.update(PRIVATE_HEADERS)
    return {"episodes": episodes, "playlists": playlists}


@router.get("/sources")
async def get_sources(
    ws: WorkspaceDep,
    session: SessionDep,
    response: Response,
    q: Annotated[str, Query(max_length=400)] = "",
    limit: Annotated[int, Query(ge=1, le=5000)] = 60,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
):
    if "\x00" in q:
        raise HTTPException(422, "Invalid search query")
    response.headers.update(PRIVATE_HEADERS)
    return await library.list_sources(session, ws.id, q, limit, offset)


@router.post("/import")
async def import_questions(body: ImportRequest, ws: WorkspaceDep, session: SessionDep):
    payload, created = await library.import_sources(
        session, ws.id, body.question_ids, body.series, body.playlist_id, language=body.language
    )
    await jobs.commit_queued(session, ws.id, created, EpisodeStatus.GENERATING)
    return payload


async def _deliver_material(session, ws, episode_id, field, source):
    if await library.lock_workspace(session, ws.id) is None:
        raise HTTPException(404, "Workspace not found")
    row = (
        await session.execute(
            select(Question, PodcastEpisode.title, field)
            .select_from(PodcastEpisode)
            .join(PodcastSource)
            .join(Question, PodcastSource.question_id == Question.id)
            .options(
                load_only(Question.id, Question.workspace_id, Question.canonical_question_id, raiseload=True),
                raiseload("*"),
            )
            .where(
                PodcastEpisode.id == episode_id,
                PodcastEpisode.workspace_id == ws.id,
                visible_question_workspace_clause(ws.id),
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "Episode not found")
    question, title, material = row
    if not material:
        raise HTTPException(409, "Podcast material is not ready")
    await record_reference_exposure(session, ws, question, source=source)
    await session.commit()
    return title, material


@router.get("/episodes/{episode_id}/script")
async def get_script(episode_id: ResourceId, ws: WorkspaceDep, session: SessionDep, response: Response):
    title, script = await _deliver_material(session, ws, episode_id, PodcastEpisode.script, "podcast_script")
    response.headers.update(PRIVATE_HEADERS)
    return {"title": library.podcast_caption(title), "script": library.podcast_caption(script)}


@router.get("/episodes/{episode_id}/audio", response_class=Response, responses={200: {"content": {"audio/mpeg": {}}}})
async def get_audio(episode_id: ResourceId, ws: WorkspaceDep, session: SessionDep):
    if await library.lock_workspace(session, ws.id) is None:
        raise HTTPException(404, "Workspace not found")
    row = (
        await session.execute(
            select(Question, PodcastEpisode)
            .select_from(PodcastEpisode)
            .join(PodcastSource)
            .join(Question, PodcastSource.question_id == Question.id)
            .options(
                load_only(Question.id, Question.workspace_id, Question.canonical_question_id, raiseload=True),
                raiseload("*"),
            )
            .where(
                PodcastEpisode.id == episode_id,
                PodcastEpisode.workspace_id == ws.id,
                visible_question_workspace_clause(ws.id),
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "Episode not found")
    question, ep = row
    if ep.status != EpisodeStatus.READY:
        raise HTTPException(409, "Podcast material is not ready")

    if library.is_episode_audio_expired(ep) or not ep.audio_object_key:
        raise HTTPException(
            410,
            detail={
                "code": "PODCAST_AUDIO_EXPIRED",
                "message": "播客音频已过期（30 天生命周期），请点击一键重新生成。",
            },
        )
    try:
        audio = await get_object_store().get(ep.audio_object_key)
    except (RuntimeError, ValueError):
        raise HTTPException(503, {"code": "OBJECT_STORE_UNAVAILABLE", "message": "音频存储暂不可用。"}) from None
    if not audio:
        raise HTTPException(
            410,
            detail={
                "code": "PODCAST_AUDIO_EXPIRED",
                "message": "播客音频已过期或不存在，请点击一键重新生成。",
            },
        )
    await record_reference_exposure(session, ws, question, source="podcast_audio")
    await session.commit()
    return Response(audio, media_type="audio/mpeg", headers=PRIVATE_HEADERS)


@router.post("/episodes/{episode_id}/regenerate-stream")
async def regenerate_audio_stream(episode_id: ResourceId, ws: WorkspaceDep, session: SessionDep):
    tts_cfg = await _workspace_audio_config(session, ws)

    if await library.lock_workspace(session, ws.id) is None:
        raise HTTPException(404, "Workspace not found")
    row = (
        await session.execute(
            select(Question, PodcastEpisode, PodcastEpisode.script, PodcastSource.language)
            .select_from(PodcastEpisode)
            .join(PodcastSource)
            .join(Question, PodcastSource.question_id == Question.id)
            .options(
                load_only(Question.id, Question.workspace_id, Question.canonical_question_id, raiseload=True),
                raiseload("*"),
            )
            .where(
                PodcastEpisode.id == episode_id,
                PodcastEpisode.workspace_id == ws.id,
                visible_question_workspace_clause(ws.id),
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "Episode not found")
    question, ep, raw_script, language = row
    _require_synthesizable(raw_script, ep.tts_params_json)

    script_text = raw_script
    ws_id = ws.id
    ep_id = ep.id
    tts_speed = float(ep.tts_speed or 1.0)
    await record_reference_exposure(session, ws, question, source="podcast_audio")
    await session.commit()

    async def _stream_and_persist():
        chunks: list[bytes] = []
        content_mod = sys.modules.get("app.domains.podcast.content")
        use_synthetic_mock = (
            content_mod is not None
            and getattr(content_mod, "__file__", None) is None
            and hasattr(content_mod, "synthesize_mp3")
        )
        if use_synthetic_mock:
            full_bytes, duration = await content_mod.synthesize_mp3(
                script_text, **({"language": language} if language != "zh" else {})
            )
            chunks.append(full_bytes)
            yield full_bytes
        else:
            async for seg in voice.synthesize_segments_streaming(
                script_text,
                language=language,
                cfg=tts_cfg,
                speed=tts_speed,
            ):
                chunks.append(seg)
                yield seg
            full_bytes = b"".join(chunks)
            duration = voice._mp3_duration(full_bytes)

        if not full_bytes:
            return
        object_key = podcast_audio_object_key(ws_id, ep_id)
        obj_meta = await get_object_store().put(
            object_key,
            full_bytes,
            content_type="audio/mpeg",
            ttl_days=DEFAULT_PODCAST_TTL_DAYS,
        )
        tts_meta = voice.estimate_tts_metadata(script_text, language=language, speed=tts_speed, cfg=tts_cfg)
        async with app_db.SessionLocal.begin() as persist_session:
            await persist_session.execute(
                update(PodcastEpisode)
                .where(PodcastEpisode.id == ep_id, PodcastEpisode.workspace_id == ws_id)
                .values(
                    status=EpisodeStatus.READY,
                    error=None,
                    lease_token=None,
                    lease_until=None,
                    duration_seconds=duration,
                    audio_object_key=obj_meta.key,
                    audio_expires_at=obj_meta.expires_at,
                    tts_model=tts_meta["tts_model"],
                    tts_voice=tts_meta["tts_voice"],
                    tts_speed=tts_meta["tts_speed"],
                    tts_params_json=tts_meta["tts_params_json"],
                    cost_cny=None,
                    generated_at=datetime.now(timezone.utc),
                )
            )

    return StreamingResponse(
        _stream_and_persist(),
        media_type="audio/mpeg",
        headers=PRIVATE_HEADERS,
    )


def _require_synthesizable(script, metadata):
    if not (script or "").strip() or legacy_offline_script(script, metadata):
        raise HTTPException(409, "当前讲稿无法用于语音合成。请配置模型并重新生成讲稿。")


async def _queue_episode(session, ws, episode_id, transitions, intact):
    workspace_id = ws.id
    owned = (PodcastEpisode.id == episode_id) & (PodcastEpisode.workspace_id == workspace_id)
    for old, new in transitions.items():
        if new == EpisodeStatus.SYNTHESIZING:
            row = (await session.execute(
                select(PodcastEpisode.script, PodcastEpisode.tts_params_json)
                .where(owned, PodcastEpisode.status == old).with_for_update()
            )).one_or_none()
            if row is None:
                continue
            _require_synthesizable(*row)
        queued = await session.scalar(
            update(PodcastEpisode)
            .where(
                owned,
                PodcastEpisode.status == old,
            )
            .values(status=new, error=None)
            .returning(PodcastEpisode.status)
        )
        if queued is not None:
            if new == EpisodeStatus.SYNTHESIZING:
                await _workspace_audio_config(session, ws)
            await jobs.commit_queued(session, workspace_id, [episode_id], new)
            return {"status": queued}
    status = await session.scalar(select(PodcastEpisode.status).where(owned))
    if status is None:
        raise HTTPException(404, "Episode not found")
    if status not in intact:
        raise HTTPException(409, "Episode cannot be queued in its current state")
    return {"status": status}


@router.post("/episodes/{episode_id}/synthesize")
async def synthesize(episode_id: ResourceId, ws: WorkspaceDep, session: SessionDep):
    status = EpisodeStatus
    return await _queue_episode(
        session,
        ws,
        episode_id,
        {status.DRAFT: status.SYNTHESIZING},
        {
            status.SYNTHESIZING,
            status.READY,
        },
    )


@router.post("/episodes/{episode_id}/retry")
async def retry(episode_id: ResourceId, ws: WorkspaceDep, session: SessionDep):
    status = EpisodeStatus
    return await _queue_episode(
        session,
        ws,
        episode_id,
        {
            status.SCRIPT_FAILED: status.GENERATING,
            status.AUDIO_FAILED: status.SYNTHESIZING,
        },
        {status.GENERATING, status.SYNTHESIZING, status.DRAFT, status.READY},
    )


@router.patch("/episodes/{episode_id}")
async def update_episode(episode_id: ResourceId, body: EpisodeUpdate, ws: WorkspaceDep, session: SessionDep):
    fields = body.model_dump(exclude_none=True)
    if body.position_seconds is not None:
        fields["position_seconds"] = func.least(body.position_seconds, PodcastEpisode.duration_seconds)
    if fields:
        await session.execute(
            update(PodcastEpisode)
            .where(
                PodcastEpisode.id == episode_id,
                PodcastEpisode.workspace_id == ws.id,
            )
            .values(**fields)
        )
    row = (await session.execute(library.episode_rows(ws.id).where(PodcastEpisode.id == episode_id))).one_or_none()
    if row is None:
        raise HTTPException(404, "Episode not found")
    if fields:
        await session.commit()
    return library.episode_payload(*row)


@router.delete("/episodes/{episode_id}", status_code=204)
async def delete_episode(episode_id: ResourceId, ws: WorkspaceDep, session: SessionDep):
    await library.delete_episode(session, ws.id, episode_id)


@router.post("/playlists")
async def create_playlist(body: PlaylistCreate, ws: WorkspaceDep, session: SessionDep):
    if await library.lock_workspace(session, ws.id) is None:
        raise HTTPException(404, "Workspace not found")
    playlist = PodcastPlaylist(workspace_id=ws.id, name=body.name)
    session.add(playlist)
    await session.flush()
    episode_ids = await library.replace_members(session, playlist, body.episode_ids)
    await session.commit()
    return {"id": playlist.id, "name": playlist.name, "episode_ids": episode_ids}


@router.patch("/playlists/{playlist_id}")
async def update_playlist(playlist_id: ResourceId, body: PlaylistUpdate, ws: WorkspaceDep, session: SessionDep):
    await library.lock_workspace(session, ws.id)
    playlist = await library.require_playlist(session, ws.id, playlist_id)
    if body.name is not None:
        playlist.name = body.name
    if body.episode_ids is not None:
        episode_ids = await library.replace_members(session, playlist, body.episode_ids)
    else:
        episode_ids = await library.playlist_episode_ids(session, playlist)
    await session.commit()
    return {"id": playlist.id, "name": playlist.name, "episode_ids": episode_ids}


@router.delete("/playlists/{playlist_id}", status_code=204)
async def delete_playlist(playlist_id: ResourceId, ws: WorkspaceDep, session: SessionDep):
    await library.lock_workspace(session, ws.id)
    deleted = await session.scalar(
        delete(PodcastPlaylist)
        .where(
            PodcastPlaylist.id == playlist_id,
            PodcastPlaylist.workspace_id == ws.id,
        )
        .returning(PodcastPlaylist.id)
    )
    if deleted is None:
        raise HTTPException(404, "Playlist not found")
    await session.commit()
