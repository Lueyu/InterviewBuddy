"""Bedside Voice Companion domain contract, project/JD grounding, and interruption progress directives."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import JdSource, ProjectCard

VOICE_COMPANION_CHANNEL = "voice_companion"

VOICE_COMPANION_PREFIX_ZH = """<voice_companion_contract>
当前处于「手机床头语音伴学（Voice Companion）」模式：学员正在闭眼或放手机在枕边，以语音与你 1v1 深度聊天，围绕个人项目、核心概念与求职面试备战展开学习。

语音导师铁律：
1. **纯口语自然表达（零视觉残影）**：严禁输出 Markdown 表格、围栏代码块（```）、长编号提纲墙或任何默认用户正在看屏幕的说法（如“如下表所示”“看下面这段代码”“参考右侧图表”）。所有技术机制、调用链和权衡都必须用清晰、连贯、可听懂的自然口语分段讲出来，不要主动调用 `render_visual`，除非用户明确口头要求画图或看代码。
2. **深度自适应时长（不硬截断）**：根据问题复杂度自主把握篇幅——简单确认、快问快答或单点追问用 20–40 秒自然口语直给；遇到核心系统原理、复杂架构权衡或项目全链路深挖时，可以充分展开成 2–5 分钟（约 600–1600 字）有节奏的口语微讲堂，用“先给直觉 → 再拆机制 → 挂钩你自己的项目 → 点明面试怎么考”的口语段落推进，绝不为凑短字数把深度讲残。
3. **默认深度结合个人项目与求职目标**：每次拆解概念、系统设计或面试高频题时，只要上下文中的 `project_dossier_summary`、`voice_companion_project_cards`、活跃 `jd` 或长期记忆里有真实对应点，必须主动把它挂钩到学员自己的真实项目设计、取舍与目标岗位要求上；同时严守诚实边界，绝不编造未记录的指标、个人主导权或源码行号。若本机 Edge 设备离线，坦诚基于云端已沉淀的项目卡片与分析档案展开讨论。
4. **交回话筒收尾**：每一轮结束时，用 1 句自然的口语把话筒交回学员（如抛出 1 个聚焦追问、确认是否听懂某处权衡，或引导学员用自己的话试讲 1 分钟），像真人架构导师聊天，不做填鸭式单向播报。
</voice_companion_contract>"""

VOICE_COMPANION_PREFIX_EN = """<voice_companion_contract>
Active mode: Mobile Bedside Voice Companion (`voice_companion`). The learner is listening eyes-closed or hands-free on their phone to talk through their real projects, learn technical concepts deeply, and prepare for job interviews.

Spoken Tutor Rules:
1. **Pure spoken prose (zero visual artifacts)**: Never emit Markdown tables, fenced code blocks, rigid slide-style bullet walls, or visual references like "as shown in the table/code below". Explain mechanisms, call chains, and trade-offs in clear conversational spoken paragraphs. Do not invoke `render_visual` unless explicitly asked.
2. **Adaptive depth (no artificial short cap)**: Match pacing to the topic — keep quick check-ins and targeted probes crisp (20-40s), while allowing deep architectural walkthroughs or end-to-end project dissections to expand naturally up to 3-5 minutes of well-paced oral explanation with clear spoken signposts.
3. **Proactive project & JD grounding**: Whenever `project_dossier_summary`, `voice_companion_project_cards`, active `jd`, or memories contain relevant facts, connect abstract concepts directly to the learner's real projects, architectural trade-offs, and target interview role. Never fabricate unverified metrics, ownership, or source lines; if Edge WSS is offline, ground strictly in saved cloud dossiers and project cards.
4. **Hand the mic back**: Close each turn naturally with one focused follow-up question, trade-off check, or prompt inviting the learner to explain back in their own words.
</voice_companion_contract>"""


def is_voice_companion_context(
    turn: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    coach: Mapping[str, Any] | None = None,
) -> bool:
    """Return True when the active session or turn runs in Bedside Voice Companion mode."""
    if isinstance(turn, Mapping):
        if turn.get("is_voice_companion"):
            return True
        vc = turn.get("voice_context")
        if isinstance(vc, Mapping) and str(vc.get("channel") or "").strip() == VOICE_COMPANION_CHANNEL:
            return True
    if isinstance(coach, Mapping):
        vc = coach.get("voice_context")
        if isinstance(vc, Mapping) and str(vc.get("channel") or "").strip() == VOICE_COMPANION_CHANNEL:
            return True
    if isinstance(context, Mapping):
        if str(context.get("channel") or "").strip() == VOICE_COMPANION_CHANNEL:
            return True
    return False


def _compact_card_entry(card: ProjectCard) -> dict[str, Any]:
    """Extract concise, privacy-safe interview-ready highlights from a persisted ProjectCard."""
    payload = card.card_json if isinstance(card.card_json, dict) else {}
    arch = payload.get("architecture") or payload.get("architecture_overview") or payload.get("overview")
    highlights: list[str] = []
    for key in ("highlights", "key_decisions", "tradeoffs", "decisions", "tech_stack"):
        raw = payload.get(key)
        if isinstance(raw, list):
            for item in raw[:3]:
                if isinstance(item, dict):
                    txt = str(item.get("title") or item.get("summary") or item.get("decision") or item.get("name") or "").strip()
                else:
                    txt = str(item or "").strip()
                if txt:
                    highlights.append(txt[:140])
        if len(highlights) >= 5:
            break
    risks: list[str] = []
    for r in (card.risks_json or [])[:3]:
        if isinstance(r, dict):
            txt = str(r.get("title") or r.get("risk") or r.get("summary") or r.get("description") or "").strip()
        else:
            txt = str(r or "").strip()
        if txt:
            risks.append(txt[:140])
    out: dict[str, Any] = {
        "card_id": card.card_id,
        "project_id": card.project_id,
        "repo_name": card.repo_name[:120],
        "summary": str(card.summary or arch or "")[:400],
    }
    if highlights:
        out["highlights"] = highlights[:5]
    if risks:
        out["known_risks"] = risks[:3]
    return out


async def load_voice_companion_project_cards(
    session: AsyncSession,
    workspace_id: int,
    *,
    project_id: int | None = None,
    limit: int = 4,
) -> list[dict[str, Any]]:
    """Load concise persisted ProjectCards for bedside voice grounding (zero source transfer)."""
    try:
        stmt = select(ProjectCard).where(ProjectCard.workspace_id == workspace_id)
        if project_id is not None:
            stmt = stmt.where(ProjectCard.project_id == project_id)
        rows = (await session.scalars(stmt.order_by(desc(ProjectCard.updated_at), desc(ProjectCard.id)).limit(limit))).all()
        if not rows and project_id is not None:
            rows = (
                await session.scalars(
                    select(ProjectCard)
                    .where(ProjectCard.workspace_id == workspace_id)
                    .order_by(desc(ProjectCard.updated_at), desc(ProjectCard.id))
                    .limit(limit)
                )
            ).all()
        return [_compact_card_entry(r) for r in rows]
    except Exception:
        return []


async def load_active_workspace_jd(session: AsyncSession, workspace_id: int) -> JdSource | None:
    """Prefer status='active' JD, falling back to the most recent JD in the workspace."""
    active = await session.scalar(
        select(JdSource)
        .where(JdSource.workspace_id == workspace_id, JdSource.status == "active")
        .order_by(desc(JdSource.created_at), desc(JdSource.id))
        .limit(1)
    )
    if active is not None:
        return active
    return await session.scalar(
        select(JdSource)
        .where(JdSource.workspace_id == workspace_id)
        .order_by(desc(JdSource.created_at), desc(JdSource.id))
        .limit(1)
    )


def append_voice_companion_prefix_parts(
    prefix_parts: list[str],
    turn: Mapping[str, Any],
    context: Mapping[str, Any],
    language: str,
) -> None:
    """Append byte-stable voice companion contract to system prefix when session channel is voice_companion."""
    coach = turn.get("coach") if isinstance(turn.get("coach"), Mapping) else None
    if not is_voice_companion_context(turn, context, coach):
        return
    prefix_parts.append(VOICE_COMPANION_PREFIX_EN if language == "en" else VOICE_COMPANION_PREFIX_ZH)


def append_voice_companion_turn_directives(
    turn_directives: dict[str, Any],
    turn: Mapping[str, Any],
    context: Mapping[str, Any],
) -> None:
    """Inject per-turn bedside voice cues: project cards, JD grounding, and interruption breakpoint."""
    coach = turn.get("coach") if isinstance(turn.get("coach"), Mapping) else None
    if not is_voice_companion_context(turn, context, coach):
        return

    cards = turn.get("voice_companion_project_cards")
    if isinstance(cards, list) and cards:
        turn_directives["voice_companion_project_cards"] = cards[:4]

    turn_directives["voice_companion_mode"] = (
        "Spoken bedside companion turn: deliver clean conversational speech without Markdown tables or fenced code blocks; "
        "proactively tie concepts to the learner's real projects (`project_dossier_summary`, `voice_companion_project_cards`) "
        "and active JD when relevant; adapt explanation length naturally up to 3-5 minutes when depth warrants it."
    )

    vc = turn.get("voice_context")
    if not isinstance(vc, Mapping) and isinstance(coach, Mapping):
        vc = coach.get("voice_context")
    if isinstance(vc, Mapping):
        spoken_up_to = str(vc.get("spoken_up_to") or "").strip()
        if spoken_up_to:
            seg_idx = vc.get("spoken_sentence_index")
            total_segs = vc.get("total_sentences")
            progress_label = (
                f" (stopped at spoken segment {int(seg_idx) + 1}/{int(total_segs)})"
                if isinstance(seg_idx, int) and isinstance(total_segs, int) and total_segs > 0
                else ""
            )
            interrupted_mid = vc.get("interrupted_message_id")
            msg_ref = f" message #{interrupted_mid}" if interrupted_mid else ""
            turn_directives["voice_interruption_context"] = {
                "interrupted_message_id": interrupted_mid,
                "spoken_up_to": spoken_up_to[:400],
                "spoken_sentence_index": seg_idx,
                "total_sentences": total_segs,
                "guidance": (
                    f"The learner tapped to interrupt your previous spoken reply{msg_ref}{progress_label} "
                    f"immediately after hearing: 「{spoken_up_to[:320]}」. "
                    "They did NOT hear anything after that sentence yet. Address their interruption directly first, "
                    "and only revisit unheard material if it directly helps answer their follow-up."
                ),
            }


__all__ = [
    "VOICE_COMPANION_CHANNEL",
    "VOICE_COMPANION_PREFIX_EN",
    "VOICE_COMPANION_PREFIX_ZH",
    "append_voice_companion_prefix_parts",
    "append_voice_companion_turn_directives",
    "is_voice_companion_context",
    "load_active_workspace_jd",
    "load_voice_companion_project_cards",
]
