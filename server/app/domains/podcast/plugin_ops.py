"""Commute podcast `status`, `play`, and `delete` operations for `PODCAST_PLUGIN`."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict
from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.search_links import build_podcast_url, parse_positive_int
from app.db import SessionLocal
from app.domains.podcast.library import (
    episode_payload,
    episode_rows,
    is_episode_audio_expired,
    lock_workspace,
)
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastSource
from app.platform.storage import get_object_store

_STATUS_LABELS: dict[str, str] = {
    EpisodeStatus.GENERATING: "正在生成讲稿",
    EpisodeStatus.DRAFT: "讲稿已就绪，待合成音频",
    EpisodeStatus.SYNTHESIZING: "正在合成音频",
    EpisodeStatus.READY: "音频已就绪，可直接播放",
    EpisodeStatus.SCRIPT_FAILED: "讲稿生成失败",
    EpisodeStatus.AUDIO_FAILED: "音频合成失败",
}


def _validate_positive_id(val: Any) -> int:
    parsed = parse_positive_int(val)
    if parsed is None:
        raise ValueError("episode_id must be a positive integer")
    return parsed


PositiveEpisodeId = Annotated[int, BeforeValidator(_validate_positive_id)]


class CommutePodcastStatusArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_id: PositiveEpisodeId | None = None


class CommutePodcastEpisodeIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_id: PositiveEpisodeId


def _ws_id(ctx: Any) -> int:
    if isinstance(ctx, dict):
        return int(ctx["workspace_id"])
    return int(ctx.workspace_id)


async def _fetch_episode_row(session: AsyncSession, ws_id: int, episode_id: int | None):
    stmt = episode_rows(ws_id)
    if episode_id is not None:
        stmt = stmt.where(PodcastEpisode.id == int(episode_id))
    else:
        stmt = stmt.order_by(PodcastEpisode.id.desc()).limit(1)
    return (await session.execute(stmt)).one_or_none()


async def _cleanup_unreferenced_audio_key(audio_key: str) -> None:
    """Re-verify in a fresh session that no row still references `audio_key` before deleting blob."""
    if not audio_key:
        return
    with suppress(Exception):
        async with SessionLocal() as check_session:
            still_used = await check_session.scalar(
                select(PodcastEpisode.id).where(PodcastEpisode.audio_object_key == audio_key).limit(1)
            )
            if still_used is not None:
                return
        await get_object_store().delete(audio_key)


def _schedule_audio_cleanup(audio_key: str) -> None:
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_cleanup_unreferenced_audio_key(audio_key))
    except RuntimeError:
        pass


async def status_commute_podcast_handler(
    session: AsyncSession,
    ctx: Any,
    params: CommutePodcastStatusArgs | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect synthesis status and audio readiness for one or the latest workspace episode."""
    args = params if isinstance(params, CommutePodcastStatusArgs) else CommutePodcastStatusArgs.model_validate(params or {})
    ws_id = _ws_id(ctx)
    row = await _fetch_episode_row(session, ws_id, args.episode_id)
    if row is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "EPISODE_NOT_FOUND",
            "message": (
                f"未找到播客期数 #{args.episode_id} 或不属于当前工作区。"
                if args.episode_id
                else "当前工作区暂无通勤播客节目。"
            ),
            "ui_navigate": "/library/podcasts",
            "suggestions": ["先调用 commute_podcast.list 查询可用期数"],
        }

    ep, qid, qcode, topic, title, lang = row
    payload = episode_payload(ep, qid, qcode, topic, title, lang)
    expired = bool(payload.get("audio_expired"))
    audio_ready = ep.status == EpisodeStatus.READY and not expired
    url = build_podcast_url(ep.id)
    progress_label = "音频已过期（需重新合成）" if (ep.status == EpisodeStatus.READY and expired) else _STATUS_LABELS.get(str(ep.status), str(ep.status))
    return {
        "ok": True,
        "episode_id": int(ep.id),
        "title": payload["title"],
        "topic": payload["topic"],
        "episode_status": ep.status,
        "status": ep.status,
        "progress_label": progress_label,
        "in_progress": ep.status in (EpisodeStatus.GENERATING, EpisodeStatus.SYNTHESIZING),
        "audio_ready": audio_ready,
        "audio_expired": expired,
        "duration_seconds": float(ep.duration_seconds or 0.0),
        "position_seconds": float(ep.position_seconds or 0.0),
        "error": payload.get("error"),
        "url": url,
        "ui_navigate": url,
    }


async def play_commute_podcast_handler(
    session: AsyncSession,
    ctx: Any,
    params: CommutePodcastEpisodeIdArgs | dict[str, Any],
) -> dict[str, Any]:
    """Validate ownership/readiness and emit an in-place `play_podcast` client effect."""
    args = params if isinstance(params, CommutePodcastEpisodeIdArgs) else CommutePodcastEpisodeIdArgs.model_validate(params)
    ws_id = _ws_id(ctx)
    row = await _fetch_episode_row(session, ws_id, args.episode_id)
    if row is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "EPISODE_NOT_FOUND",
            "message": f"未找到播客期数 #{args.episode_id} 或不属于当前工作区。",
            "ui_navigate": "/library/podcasts",
            "suggestions": ["先调用 commute_podcast.list 查询可用期数"],
        }

    ep, qid, qcode, topic, title, lang = row
    payload = episode_payload(ep, qid, qcode, topic, title, lang)
    url = build_podcast_url(ep.id)

    if ep.status != EpisodeStatus.READY:
        label = _STATUS_LABELS.get(str(ep.status), str(ep.status))
        return {
            "ok": False,
            "status": "error",
            "error_code": "PODCAST_NOT_READY",
            "episode_id": int(ep.id),
            "episode_status": ep.status,
            "title": payload["title"],
            "url": url,
            "ui_navigate": url,
            "message": f"播客《{payload['title']}》当前状态为「{label}」，暂不可直接播放。",
            "suggestions": [f"可调用 commute_podcast.status(episode_id={ep.id}) 查看进度", f"或前往 {url} 处理"],
        }

    if is_episode_audio_expired(ep):
        return {
            "ok": False,
            "status": "error",
            "error_code": "PODCAST_AUDIO_EXPIRED",
            "episode_id": int(ep.id),
            "episode_status": ep.status,
            "title": payload["title"],
            "url": url,
            "ui_navigate": url,
            "message": f"播客《{payload['title']}》音频已过期或不存在，请前往播客库重新生成音频后再播放。",
            "suggestions": [url],
        }

    return {
        "ok": True,
        "episode_id": int(ep.id),
        "title": payload["title"],
        "topic": payload["topic"],
        "episode_status": ep.status,
        "duration_seconds": float(ep.duration_seconds or 0.0),
        "position_seconds": float(ep.position_seconds or 0.0),
        "audio_ready": True,
        "url": url,
        "ui_navigate": url,
        "summary": f"已在底部播放器唤起播客《{payload['title']}》。",
        "_client_effects": [{"type": "play_podcast", "episode_id": int(ep.id)}],
    }


async def delete_commute_podcast_handler(
    session: AsyncSession,
    ctx: Any,
    params: CommutePodcastEpisodeIdArgs | dict[str, Any],
) -> dict[str, Any]:
    """Delete one workspace podcast episode (and orphaned source) inside caller's transaction."""
    args = params if isinstance(params, CommutePodcastEpisodeIdArgs) else CommutePodcastEpisodeIdArgs.model_validate(params)
    ws_id = _ws_id(ctx)
    await lock_workspace(session, ws_id)
    meta_row = await _fetch_episode_row(session, ws_id, args.episode_id)
    if meta_row is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "EPISODE_NOT_FOUND",
            "message": f"未找到播客期数 #{args.episode_id} 或不属于当前工作区。",
        }
    ep_obj = meta_row[0]
    ep_title = str(meta_row[4] or ep_obj.title)

    row = (
        await session.execute(
            delete(PodcastEpisode)
            .where(
                PodcastEpisode.id == args.episode_id,
                PodcastEpisode.workspace_id == ws_id,
            )
            .returning(PodcastEpisode.source_id, PodcastEpisode.audio_object_key)
        )
    ).one_or_none()
    if row is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "EPISODE_NOT_FOUND",
            "message": f"播客期数 #{args.episode_id} 已被删除或不存在。",
        }
    source_id, audio_key = row
    await session.execute(
        delete(PodcastSource).where(
            PodcastSource.id == source_id,
            PodcastSource.workspace_id == ws_id,
            ~select(PodcastEpisode.id)
            .where(
                PodcastEpisode.source_id == source_id,
                PodcastEpisode.workspace_id == ws_id,
            )
            .exists(),
        )
    )
    await session.flush()

    if audio_key:
        key_str = str(audio_key)
        pending: set[str] = session.sync_session.info.setdefault("_pending_podcast_audio_deletes", set())
        pending.add(key_str)
        if not session.sync_session.info.get("_podcast_audio_cleanup_registered"):
            session.sync_session.info["_podcast_audio_cleanup_registered"] = True

            def _on_commit(sync_session: Any) -> None:
                sync_session.info.pop("_podcast_audio_cleanup_registered", None)
                keys = list(sync_session.info.pop("_pending_podcast_audio_deletes", ()))
                for k in keys:
                    _schedule_audio_cleanup(k)

            def _on_rollback(sync_session: Any) -> None:
                if not sync_session.in_transaction():
                    sync_session.info.pop("_podcast_audio_cleanup_registered", None)
                    sync_session.info.pop("_pending_podcast_audio_deletes", None)

            event.listen(session.sync_session, "after_commit", _on_commit, once=True)
            event.listen(session.sync_session, "after_rollback", _on_rollback, once=True)

    return {
        "ok": True,
        "deleted": True,
        "episode_id": int(args.episode_id),
        "title": ep_title,
        "undo_supported": False,
        "summary": f"已删除通勤播客《{ep_title}》。",
        "target_ref": f"commute_podcast:{args.episode_id}",
        "before": {"episode_id": int(args.episode_id), "title": ep_title},
        "after": {"deleted": True},
        "client_effects": [{"type": "refresh_podcasts"}],
    }


async def prepare_podcast_proposal(
    session: AsyncSession,
    ctx: Any,
    op_name: str,
    dumped_params: dict[str, Any],
) -> dict[str, Any] | None:
    """Validate ownership and build clear HITL diff preview before approving podcast deletion."""
    if op_name != "delete":
        return None
    ws_id = _ws_id(ctx)
    eid = parse_positive_int(dumped_params.get("episode_id"))
    if eid is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "INVALID_EPISODE_ID",
            "message": "播客期数 ID 无效，未创建删除审批。",
        }
    row = await _fetch_episode_row(session, ws_id, eid)
    if row is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "EPISODE_NOT_FOUND",
            "message": f"未找到播客期数 #{eid} 或不属于当前工作区，未创建删除审批。",
        }
    ep, _qid, _qcode, topic, title, _lang = row
    status_label = _STATUS_LABELS.get(str(ep.status), str(ep.status))
    return {
        "title": f"确认删除通勤播客《{str(title)[:60]}》",
        "summary": "批准后将永久删除该期播客及对应音频文件，操作不可撤销。",
        "diff_fields": [
            {"label": "播客标题", "before": str(title), "after": "永久删除（不可撤销）"},
            {"label": "专题 / 状态", "before": f"{topic or '面试练习'} · {status_label}", "after": "已移除"},
        ],
    }


__all__ = [
    "CommutePodcastEpisodeIdArgs",
    "CommutePodcastStatusArgs",
    "delete_commute_podcast_handler",
    "play_commute_podcast_handler",
    "prepare_podcast_proposal",
    "status_commute_podcast_handler",
]
