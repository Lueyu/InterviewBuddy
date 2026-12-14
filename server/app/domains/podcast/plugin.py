"""Declarative Tier-A CapabilityPlugin registration for Commute Single/Dual-Host Podcasts (`PODCAST_PLUGIN`)."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, WorkflowSpec
from app.ai.llm.adapter.types import prompt_messages
from app.ai.llm.workspace_resolver import (
    build_generation_provenance,
    extract_usage_total_tokens,
    resolve_workspace_llm_adapter,
)
from app.domains.podcast.library import episode_payload, episode_rows
from app.models import Evidence, LearningTask, MemoryItem, ProjectCard, Question
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastLanguage, PodcastSource
from app.models.question import SOURCE_PRIVATE


class CommutePodcastItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    title: str
    topic: str = ""
    host_mode: Literal["single", "dual"] = "dual"
    language: str = "zh"
    status: str = "draft"
    duration_seconds: float = 0.0


class CommutePodcastSynthesizeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(default="", max_length=160)
    host_mode: Literal["single", "dual"] = "dual"
    question_ids: list[int] = Field(default_factory=list, max_length=4)
    series: bool = False
    language: Literal["zh", "en", "bilingual"] = "zh"
    confirm_save_question: bool = False


class CommutePodcastListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=10, ge=1, le=50)
    status: str | None = Field(default=None, max_length=24)


class _CommuteDialogueTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speaker: str = Field(min_length=1, max_length=64)
    line: str = Field(min_length=4, max_length=2400)


class _CommutePodcastDraftEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_title: str = Field(min_length=2, max_length=240)
    turns: list[_CommuteDialogueTurn] = Field(min_length=2, max_length=28)
    closing_interview_answer: str = Field(min_length=10, max_length=3200)


def _ws_id(ctx: Any) -> int:
    if isinstance(ctx, dict):
        return int(ctx["workspace_id"])
    return int(getattr(ctx, "workspace_id"))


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
    grounded_html = "<p>" + "；".join(evidence_facts[:4] or [f"围绕「{eff_topic}」拆解核心机制、失效边界与量化取舍。"]) + "</p>"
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


def _render_degraded_podcast_script(title: str, host_mode: str, facts: list[str]) -> str:
    fact_line = "；".join(facts[:3]) or f"围绕「{title}」梳理架构链路、边界条件与取舍代价"
    if host_mode == "dual":
        return (
            f"面试官老陈：通勤路上我们来快速复盘一下「{title}」。如果当场追问核心边界，最容易漏掉哪一点？\n\n"
            f"架构教练小林：[离线降级讲稿] 结合当前工作区证据（{fact_line}），作答时要先抛结论，再交代异常窗口与兜底策略。\n\n"
            f"面试示范回答：在我的工程实践里，针对「{title}」，核心结论是围绕真实证据控制延迟与一致性代价，并用监控与降级锁死故障半径。"
        )
    return (
        f"[离线降级单人讲稿] 今天通勤我们聚焦「{title}」。核心复盘依据：{fact_line}。"
        f"面试作答时请坚持结论先行，讲清关键模块职责、性能指标口径与失效兜底。"
    )


async def synthesize_commute_podcast_handler(
    session: AsyncSession,
    ctx: Any,
    params: CommutePodcastSynthesizeArgs,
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

    q_row = await _find_existing_question(
        session, ws_id, topic_hint=clean_topic, question_ids=params.question_ids, short_code_hint=short_code
    )
    resolved_llm = await resolve_workspace_llm_adapter(
        session,
        ws_id,
        llm_adapter=getattr(ctx, "llm_adapter", None),
        llm_config=getattr(ctx, "llm_config", None),
    )

    ep_title = clean_topic or (q_row.title if q_row is not None else eff_topic)
    script_text: str | None = None
    tokens_used = 0
    degraded_reason = resolved_llm.degraded_reason

    if resolved_llm.active and resolved_llm.adapter is not None:
        mode_desc = (
            "双人对谈模式（speaker 交替使用「面试官老陈」与「架构教练小林」，在追问与拆解中把薄弱点讲透）"
            if params.host_mode == "dual"
            else "单人深度伴学口播模式（speaker 统一为「架构教练小林」，分段循序渐进讲清因果）"
        )
        sys_prompt = (
            f"你是 InterviewBuddy 通勤播客总编。请基于候选人的薄弱专题与真实项目/错题证据，创作一期自然口语化的通勤播客讲稿：{mode_desc}。\n"
            "铁律：口播严禁包含 Markdown 代码块或表格，把机制与取舍讲成耳朵一听就懂的口语，并在 closing_interview_answer 给出一段第一人称考场满分示范回答。"
            "只输出符合 Schema 的 JSON。"
        )
        u_payload = {
            "topic": ep_title,
            "host_mode": params.host_mode,
            "language": lang,
            "question_title": q_row.title if q_row is not None else eff_topic,
            "reference_answer": ((q_row.answer_html if q_row is not None else "") or "")[:1600],
            "workspace_weak_evidence": evidence_facts[:6],
        }
        res = await resolved_llm.adapter.complete_structured(
            prompt_messages(sys_prompt, json.dumps(u_payload, ensure_ascii=False, indent=2)),
            _CommutePodcastDraftEnvelope,
            repair_shots=1,
            max_tokens=3072,
            span_name="podcast:commute_synthesize",
            session=session,
        )
        if res.ok and res.parsed is not None:
            ep_title = (res.parsed.episode_title.strip() or ep_title)[:180]
            lines = [f"{t.speaker.strip()}：{t.line.strip()}" for t in res.parsed.turns if t.line.strip()]
            lines.append(f"考场示范回答：{res.parsed.closing_interview_answer.strip()}")
            script_text = "\n\n".join(lines)
            tokens_used = extract_usage_total_tokens(res.usage, fallback_if_ok=1)
        else:
            degraded_reason = "LLM_UPSTREAM_UNAVAILABLE"

    used_llm = script_text is not None and tokens_used > 0
    if not script_text:
        script_text = _render_degraded_podcast_script(ep_title, params.host_mode, evidence_facts)

    prov = build_generation_provenance(
        active=used_llm,
        tokens_used=tokens_used,
        model_id=resolved_llm.model_id,
        degraded_reason=None if used_llm else degraded_reason,
    )

    tts_configured = False
    store_available = False
    try:
        from app.platform.storage import get_object_store
        from app.platform.tts import resolve_workspace_tts_config

        tts_cfg = await resolve_workspace_tts_config(session, ws_id)
        tts_configured = bool(str(tts_cfg.get("api_key") or "").strip())
        if tts_configured:
            get_object_store()
            store_available = True
    except Exception:
        store_available = False

    can_auto_synthesize = tts_configured and store_available
    if q_row is None and not params.confirm_save_question:
        return {
            "ok": True,
            "saved_to_bank": False,
            "requires_bank_confirmation": True,
            "episode_id": None,
            "source_id": None,
            "question_id": None,
            "title": ep_title,
            "topic": (clean_topic or eff_topic or "commute_review")[:64],
            "host_mode": params.host_mode,
            "language": lang,
            "status": EpisodeStatus.DRAFT,
            "tts_configured": tts_configured,
            "audio_status": "draft_preview" if can_auto_synthesize else "tts_unconfigured",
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
        [q_row.short_code, ep_title, params.host_mode, lang, script_text[:240]], ensure_ascii=False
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
    audio_status = "synthesizing" if can_auto_synthesize else "tts_unconfigured"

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
    else:
        ep = existing_ep
        ep.title = ep_title
        ep.script = script_text
        if ep.status != EpisodeStatus.READY and can_auto_synthesize:
            ep.status = EpisodeStatus.SYNTHESIZING
        if ep.status == EpisodeStatus.READY:
            audio_status = "playable"
        elif ep.status == EpisodeStatus.AUDIO_FAILED:
            audio_status = "audio_failed"
        elif ep.status == EpisodeStatus.SYNTHESIZING:
            audio_status = "synthesizing"
        tts_meta["audio_status"] = audio_status
        ep.tts_params_json = tts_meta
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
    },
)

COMMUTE_PODCAST_WORKFLOW_SPEC = WorkflowSpec(
    name="commute_podcast",
    description="通勤单人/双人对谈播客工作流：支持按薄弱专题或错题自然语言一键生成通勤复盘播客并查询节目列表。",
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
