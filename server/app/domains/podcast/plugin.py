"""Declarative Tier-A CapabilityPlugin registration for Commute Single/Dual-Host Podcasts (`PODCAST_PLUGIN`)."""
from __future__ import annotations

import hashlib
import json
from html import escape
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, WorkflowSpec
from app.ai.harness.tools.generic import resource_tools as _resource_tools
from app.domains.podcast.library import episode_payload, episode_rows, lock_workspace
from app.domains.podcast.plugin_ops import (
    CommutePodcastEpisodeIdArgs,
    CommutePodcastStatusArgs,
    delete_commute_podcast_handler,
    play_commute_podcast_handler,
    prepare_podcast_proposal,
    status_commute_podcast_handler,
)
from app.domains.podcast.preview import (
    CommutePodcastSynthesizeArgs,
    CommutePreview,
    generate_script,
    issue_receipt,
)
from app.models import Evidence, LearningTask, MemoryItem, ProjectCard, Question
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastLanguage, PodcastSource
from app.models.question import SOURCE_PRIVATE
from app.platform.auth.secret_storage import SecretStorageError


class CommutePodcastItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    title: str
    topic: str = ""
    host_mode: Literal["single", "dual"] = "dual"
    language: str = "zh"
    status: str = "draft"
    duration_seconds: float = 0.0


class CommutePodcastListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=10, ge=1, le=50)
    status: str | None = Field(default=None, max_length=24)


def _ws_id(ctx: Any) -> int:
    if isinstance(ctx, dict):
        return int(ctx["workspace_id"])
    return int(ctx.workspace_id)


async def _collect_workspace_evidence(
    session: AsyncSession,
    workspace_id: int,
) -> tuple[list[str], list[Evidence]]:
    """Collect workspace negative evidences, active memories, and project cards for grounding."""
    evidence_facts: list[str] = []
    neg_evs = list(
        (
            await session.scalars(
                select(Evidence)
                .where(Evidence.workspace_id == workspace_id, Evidence.support < 0)
                .order_by(Evidence.id.desc())
                .limit(4)
            )
        ).all()
    )
    for ev in neg_evs:
        evidence_facts.append(f"{ev.title}: {ev.detail or ''}".strip(": "))

    gap_mems = (
        await session.scalars(
            select(MemoryItem)
            .where(MemoryItem.workspace_id == workspace_id, MemoryItem.status == MemoryItem.STATUS_ACTIVE)
            .order_by(MemoryItem.id.desc())
            .limit(8)
        )
    ).all()
    for m in gap_mems:
        if m.content:
            evidence_facts.append(str(m.content)[:220])

    cards = (
        await session.scalars(
            select(ProjectCard).where(ProjectCard.workspace_id == workspace_id).order_by(ProjectCard.id.desc()).limit(2)
        )
    ).all()
    for c in cards:
        if c.summary:
            evidence_facts.append(f"[{c.repo_name or c.card_id}] {c.summary[:220]}")
    return evidence_facts, neg_evs


async def _find_existing_question(
    session: AsyncSession,
    workspace_id: int,
    *,
    topic_hint: str,
    question_ids: list[int],
    short_code_hint: str,
) -> Question | None:
    """Locate an existing workspace Question without inserting any synthetic private Question."""
    if question_ids:
        q_row = await session.scalar(
            select(Question).where(Question.workspace_id == workspace_id, Question.id.in_(question_ids)).limit(1)
        )
        if q_row is not None and (q_row.answer_html or "").strip():
            return q_row

    clean_topic = topic_hint.strip()
    q_stmt = select(Question).where(Question.workspace_id == workspace_id).order_by(Question.id.desc())
    ws_questions = list((await session.scalars(q_stmt.limit(20))).all())
    for q_cand in ws_questions:
        if not (q_cand.answer_html or "").strip():
            continue
        if (
            not clean_topic
            or clean_topic.lower() in (q_cand.title or "").lower()
            or clean_topic.lower() in (q_cand.topic or "").lower()
        ):
            return q_cand

    return await session.scalar(
        select(Question).where(Question.workspace_id == workspace_id, Question.short_code == short_code_hint)
    )


async def _create_private_commute_question(
    session: AsyncSession,
    workspace_id: int,
    *,
    short_code: str,
    clean_topic: str,
    eff_topic: str,
    evidence_facts: list[str],
) -> Question:
    facts = evidence_facts[:4] or [f"围绕「{eff_topic}」拆解核心机制、失效边界与量化取舍。"]
    grounded_html = "<p>" + escape("；".join(facts)) + "</p>"
    created_q = Question(
        workspace_id=workspace_id,
        short_code=short_code,
        title=eff_topic[:240],
        qtype="open",
        topic=(clean_topic or "commute_review")[:64],
        source_type=SOURCE_PRIVATE,
        answer_html=grounded_html,
        rubric={"points": [{"title": "机制与边界", "detail": eff_topic[:160]}]},
        generation_meta={"source": "commute_podcast_nl"},
    )
    session.add(created_q)
    await session.flush()
    return created_q


async def synthesize_commute_podcast_handler(
    session: AsyncSession,
    ctx: Any,
    params: CommutePodcastSynthesizeArgs,
    *,
    preview: CommutePreview | None = None,
    queued_audio: list[int] | None = None,
) -> dict[str, Any]:
    """Synthesize a single-host or dual-host commute podcast episode from weak topics or missed questions."""
    ws_id = _ws_id(ctx)
    lang: PodcastLanguage = params.language
    clean_topic = params.topic.strip()
    evidence_facts, neg_evs = await _collect_workspace_evidence(session, ws_id)

    retest_task = await session.scalar(
        select(LearningTask)
        .where(LearningTask.workspace_id == ws_id, LearningTask.kind == LearningTask.KIND_RETEST)
        .order_by(LearningTask.id.desc())
        .limit(1)
    )
    eff_topic = clean_topic or (retest_task.title if retest_task else "") or (neg_evs[0].title if neg_evs else "核心项目薄弱点通勤复盘")
    digest = hashlib.sha256(f"{ws_id}:{eff_topic}".encode("utf-8")).hexdigest()[:8]
    short_code = f"POD-{ws_id}-{digest}"[:32]

    context = [ws_id, params.model_dump(exclude={"confirm_save_question"}), eff_topic, evidence_facts[:6]]
    if preview is not None:
        prov = preview.verify(context)
        ep_title, script_text = preview.title, preview.script
        # Serialize retries only during the save. Never hold the lock across model generation.
        await lock_workspace(session, ws_id)
        q_row = await session.scalar(
            select(Question).where(Question.workspace_id == ws_id, Question.short_code == short_code)
        )
    else:
        q_row = await _find_existing_question(
            session, ws_id, topic_hint=clean_topic, question_ids=params.question_ids, short_code_hint=short_code
        )
        ep_title, script_text, prov = await generate_script(
            session, ctx, params, ws_id, eff_topic, q_row, evidence_facts,
        )

    if prov["degraded"] or prov["generation_mode"] != "llm" or not script_text.strip():
        # Neither a matching question nor explicit confirmation authorizes a fallback.
        return {
            "ok": False, "error_code": "PODCAST_SCRIPT_UNVERIFIED",
            "message": "未能核实讲稿生成结果。请检查模型配置和用量返回后重试。未写入题库或合成音频。",
            "saved_to_bank": False, "requires_bank_confirmation": False,
            "episode_id": None, "source_id": None, "question_id": None,
            "status": EpisodeStatus.SCRIPT_FAILED, "audio_status": "generation_blocked",
            "offline_cached": False, "client_effects": [], **prov,
        }

    tts_configured = False
    audio_status = "tts_unconfigured"
    try:
        from app.platform.runtime.local_byok import resolve_local_byok_tts
        from app.platform.storage import get_object_store
        from app.platform.tts import resolve_workspace_tts_config

        tts_cfg = await resolve_workspace_tts_config(session, ws_id)
        tts_configured = bool(str(tts_cfg.get("api_key") or "").strip())
        if tts_configured:
            get_object_store()
            # A durable worker cannot recover browser credentials once the request ends.
            if tts_cfg.get("source") == "local_byok" and (queued_audio is None or not resolve_local_byok_tts()):
                audio_status = "manual_synthesis_required"
            else:
                audio_status = "synthesizing"
    except (RuntimeError, ValueError, SecretStorageError):
        audio_status = "audio_config_unavailable"

    can_auto_synthesize = audio_status == "synthesizing"
    if q_row is None and not params.confirm_save_question:
        return {
            "ok": True,
            "saved_to_bank": False,
            "requires_bank_confirmation": True,
            "draft_receipt": issue_receipt(context, ep_title, script_text, prov),
            "episode_id": None,
            "source_id": None,
            "question_id": None,
            "title": ep_title,
            "topic": (clean_topic or eff_topic or "commute_review")[:64],
            "host_mode": params.host_mode,
            "language": lang,
            "status": EpisodeStatus.DRAFT,
            "tts_configured": tts_configured,
            "audio_status": "draft_preview" if can_auto_synthesize else audio_status,
            "offline_cached": False,
            "script_preview": script_text[:360],
            "script": script_text,
            "ui_navigate": "/library",
            "client_effects": [],
            **prov,
        }

    if q_row is None:
        q_row = await _create_private_commute_question(
            session,
            ws_id,
            short_code=short_code,
            clean_topic=clean_topic,
            eff_topic=eff_topic,
            evidence_facts=evidence_facts,
        )

    ver_seed = json.dumps(
        [q_row.short_code, ep_title, params.host_mode, lang, script_text], ensure_ascii=False
    )
    version = hashlib.sha256(ver_seed.encode("utf-8")).hexdigest()

    existing_src = await session.scalar(
        select(PodcastSource).where(
            PodcastSource.workspace_id == ws_id,
            PodcastSource.question_id == q_row.id,
            PodcastSource.version == version,
            PodcastSource.series.is_(params.series),
        )
    )
    if existing_src is None:
        src = PodcastSource(
            workspace_id=ws_id,
            question_id=q_row.id,
            question_code=q_row.short_code[:32],
            title=ep_title,
            topic=(q_row.topic or "commute_review")[:64],
            source_type=(q_row.source_type or SOURCE_PRIVATE)[:32],
            answer=q_row.answer_html or script_text,
            version=version,
            series=params.series,
            language=lang,
        )
        session.add(src)
        await session.flush()
    else:
        src = existing_src

    existing_ep = await session.scalar(
        select(PodcastEpisode).where(PodcastEpisode.source_id == src.id, PodcastEpisode.part == 1)
    )
    next_status = EpisodeStatus.SYNTHESIZING if can_auto_synthesize else EpisodeStatus.DRAFT

    tts_meta = {
        "host_mode": params.host_mode,
        "generation_mode": prov["generation_mode"],
        "synthesized_via": "commute_podcast_workflow",
        "audio_status": audio_status,
    }
    if existing_ep is None:
        ep = PodcastEpisode(
            source_id=src.id,
            workspace_id=ws_id,
            part=1,
            title=ep_title,
            status=next_status,
            script=script_text,
            tts_params_json=tts_meta,
        )
        session.add(ep)
        await session.flush()
        if can_auto_synthesize and queued_audio is not None:
            queued_audio.append(ep.id)
    else:
        ep = existing_ep
        if ep.status == EpisodeStatus.DRAFT and can_auto_synthesize:
            ep.status = EpisodeStatus.SYNTHESIZING
            if queued_audio is not None:
                queued_audio.append(ep.id)
        if ep.status == EpisodeStatus.READY:
            audio_status = "playable"
        elif ep.status == EpisodeStatus.AUDIO_FAILED:
            audio_status = "audio_failed"
        elif ep.status == EpisodeStatus.SYNTHESIZING:
            audio_status = "synthesizing"
        tts_meta["audio_status"] = audio_status
        ep.tts_params_json = {**(ep.tts_params_json or {}), **tts_meta}
        await session.flush()

    return {
        "ok": True,
        "saved_to_bank": True,
        "requires_bank_confirmation": False,
        "episode_id": ep.id,
        "source_id": src.id,
        "question_id": q_row.id,
        "title": ep.title,
        "topic": src.topic,
        "host_mode": params.host_mode,
        "language": lang,
        "status": ep.status,
        "tts_configured": tts_configured,
        "audio_status": audio_status,
        "offline_cached": False,
        "script_preview": script_text[:360],
        "script": script_text,
        "ui_navigate": "/library",
        "client_effects": [{"type": "refresh_podcasts"}],
        **prov,
    }


async def list_commute_podcasts_handler(
    session: AsyncSession,
    ctx: Any,
    params: CommutePodcastListArgs,
) -> dict[str, Any]:
    """List workspace commute podcast episodes."""
    ws_id = _ws_id(ctx)
    stmt = episode_rows(ws_id).order_by(PodcastEpisode.id.desc()).limit(params.limit)
    rows = (await session.execute(stmt)).all()
    items: list[dict[str, Any]] = []
    for ep, qid, qcode, topic, title, lang in rows:
        if params.status and ep.status != params.status:
            continue
        payload = episode_payload(ep, qid, qcode, topic, title, lang)
        tmeta = ep.tts_params_json if isinstance(ep.tts_params_json, dict) else {}
        payload["host_mode"] = tmeta.get("host_mode", "single")
        items.append(payload)
    return {
        "ok": True,
        "items": items,
        "total_count": len(items),
    }


async def _list_podcast_resource(
    session: AsyncSession,
    ctx: Any,
    filters: dict[str, Any] | None = None,
    **_kw: Any,
) -> list[dict[str, Any]]:
    f = filters or {}
    limit = int(f.get("limit") or 10)
    status = str(f["status"]) if f.get("status") else None
    res = await list_commute_podcasts_handler(
        session, ctx, CommutePodcastListArgs(limit=max(1, min(limit, 50)), status=status)
    )
    return res["items"]


async def _get_podcast_resource(session: AsyncSession, ctx: Any, item_id: str | int) -> dict[str, Any] | None:
    ws_id = _ws_id(ctx)
    try:
        eid = int(item_id)
    except (TypeError, ValueError):
        return None
    row = (await session.execute(episode_rows(ws_id).where(PodcastEpisode.id == eid))).one_or_none()
    if row is None:
        return None
    ep, qid, qcode, topic, title, lang = row
    out = episode_payload(ep, qid, qcode, topic, title, lang)
    tmeta = ep.tts_params_json if isinstance(ep.tts_params_json, dict) else {}
    out["host_mode"] = tmeta.get("host_mode", "single")
    return out


_resource_tools.register_resource_proposal_preparer("commute_podcast", prepare_podcast_proposal)

_PODCAST_READ_OPS: dict[str, OpSpec] = {
    "status": OpSpec(
        name="status",
        args_model=CommutePodcastStatusArgs,
        risk="T0",
        readonly=True,
        handler=status_commute_podcast_handler,
        ui_navigate="/library/podcasts",
        description="查询通勤播客异步合成进度、音频就绪/过期状态与播放链接。",
    ),
    "play": OpSpec(
        name="play",
        args_model=CommutePodcastEpisodeIdArgs,
        risk="T0",
        readonly=True,
        handler=play_commute_podcast_handler,
        ui_navigate="/library/podcasts",
        description="校验播客音频已就绪后，在当前聊天页底部全局播放器原地直放指定期数。",
    ),
}

_PODCAST_DELETE_OP = OpSpec(
    name="delete",
    args_model=CommutePodcastEpisodeIdArgs,
    risk="T2",
    handler=delete_commute_podcast_handler,
    ui_navigate="/library/podcasts",
    description="永久删除指定通勤播客期数及音频（T2 审批确认，不可撤销）。",
)

COMMUTE_PODCAST_RESOURCE = ResourceKind(
    kind="commute_podcast",
    item_model=CommutePodcastItemModel,
    description="通勤单人/双人对谈复盘播客节目目录与讲稿生成资源。",
    list_handler=_list_podcast_resource,
    get_handler=_get_podcast_resource,
    ops={
        "synthesize": OpSpec(
            name="synthesize",
            args_model=CommutePodcastSynthesizeArgs,
            risk="T1",
            handler=synthesize_commute_podcast_handler,
            ui_navigate="/library",
            description="基于薄弱知识点或错题生成单人/双人通勤复盘播客讲稿并刷新播客列表。",
        ),
        **_PODCAST_READ_OPS,
        "delete": _PODCAST_DELETE_OP,
    },
)

COMMUTE_PODCAST_WORKFLOW_SPEC = WorkflowSpec(
    name="commute_podcast",
    description="通勤单人/双人对谈播客工作流：支持合成讲稿、查询进度/节目单与聊天原地直放（删除请走资源审批 propose_resource_change）。",
    actions={
        "synthesize": OpSpec(
            name="synthesize",
            args_model=CommutePodcastSynthesizeArgs,
            risk="T1",
            handler=synthesize_commute_podcast_handler,
            ui_navigate="/library",
            description="基于工作区薄弱点或指定题目合成单人/双人对谈通勤播客讲稿。",
        ),
        "list": OpSpec(
            name="list",
            args_model=CommutePodcastListArgs,
            risk="T0",
            readonly=True,
            handler=list_commute_podcasts_handler,
            ui_navigate="/library",
            description="列出当前工作区已生成的通勤播客节目单。",
        ),
        **_PODCAST_READ_OPS,
    },
)

PODCAST_PLUGIN = CapabilityPlugin(
    id="podcast",
    description="Commute single/dual-host review podcast synthesis and episode catalog workflow.",
    resources=(COMMUTE_PODCAST_RESOURCE,),
    workflows=(COMMUTE_PODCAST_WORKFLOW_SPEC,),
)

__all__ = [
    "COMMUTE_PODCAST_RESOURCE",
    "COMMUTE_PODCAST_WORKFLOW_SPEC",
    "CommutePodcastItemModel",
    "CommutePodcastListArgs",
    "CommutePodcastSynthesizeArgs",
    "PODCAST_PLUGIN",
    "list_commute_podcasts_handler",
    "synthesize_commute_podcast_handler",
]
