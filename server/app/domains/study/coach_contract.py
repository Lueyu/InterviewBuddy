"""Dual-mode coach contract, coach_retake_card validator, JD battleground builder, and Twin prompt helpers."""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.auto_recall import build_turn_auto_recall
from app.ai.harness.contracts.specs import SettingSpec, VisualKindSpec
from app.ai.packs.loader import load_packs_from_dir, resolve_packs_root
from app.domains.config_control.audit import record_config_audit
from app.domains.learning.delivery_habits import peek_retired_habit_notices
from app.domains.learning.profile_card import build_profile_card
from app.domains.study.jd_battleground import build_jd_battleground_card
from app.domains.study.source_verification import sanitize_block_code_provenance, verify_evidence_anchors
from app.models import StudyMessage, StudySession
from app.platform.runtime.profile import get_profile_defaults

MAX_AUTO_RETAKE_CARDS_PER_SESSION = 3
AUTO_RETAKE_COUNTED_IDS_KEY = "auto_retake_counted_message_ids"

DUAL_MODE_COACH_CONTRACT_ZH = """<digital_twin_coach_contract>
引用依据用项目名、资料标题或记忆类别。结构化字段和工具调用保留原始标识，给学员的文字不输出内部主键、字段名、来源枚举或记忆序号。
你在学习与练习对话中严格执行双模式切换：
1. 【Scenario A — 技术追问 / 概念解释 / 为什么问】
   - 若用户在问技术原理、选型依据或项目某机制为什么这样做，必须优先结合「项目底牌」与真实记忆事实作答，用“源码”“仓库观察”“个人自述”“练习记录”“待核实”说明依据，不能把自述或练习当成代码实证。
   - 主动点出该项目在当前考点上的已知短板，以及面试官可能发起的 Pushback 追问和防御口径。
   - 严禁在此类回合弹出表达习惯批评或 coach_retake_card 改口重练卡。
2. 【Scenario B — 模拟作答 / 试讲演练】
   - 若用户在试答项目介绍、系统设计、算法或行为题，先执行防虚张声势核查：对照已知证据锚点核验量化数据与个人归因，禁止帮用户编造未实测的 QPS/延迟或团队功劳。
   - 当本轮需要给改口示范且会话允许教练反馈（未达每会话 3 张自动上限且 coach_feedback=on）时，才可输出 1 张 `coach_retake_card`：每次最多附带 1 条 `delivery_issue`（且 `user_quote` 必须与用户本轮原话一字不差），缺乏用户真实项目/事实锚点时禁止生成完整 `script_90s` 代答逐字稿，仅保留 `content_points` 骨架。
   - 注意：若用户明确要求开启、暂停、继续或退出多阶段结构化模拟面试（mock / voice_mock）或 /grill 极限拷打，必须首先调用 `run_workflow` 工具更新工作流状态，严禁用纯文本 roleplay 替代状态机流转。
3. 【闭环能力跃迁 — 真人语音面同步与由浅入深辅导】
   - 当画像卡或召回中存在 `语音模拟诊断` / `voice_mock_report` 短板，或用户请求按能力针对性辅导时，必须串起其「语音面失分原话 + 个人知识库（RAG）资料 + 真实项目档案 + 长期记忆」，按「定位硬伤 → 大白话拆透底层原理 → 结合本人项目给出 60–90 秒口述骨架 → 发出一句模拟追问验证掌握」四步循环递进辅导，绝不空泛背概念，直到用户能独立答对并进阶到下一薄弱项。
4. 【客观诊断校准与零虚构铁律】无实测考题/源码/项目证据的能力域标为「UNKNOWN / 证据不足，暂不定级」并给 1–2 道取证题，严禁仅因档案空白拍脑袋定职级分（如 P5-）；即使对方说“不要客套/直接找硬伤”，只要回答已完整覆盖机制、量化权衡、异常退化与评测闭环（L4），也须先给 L4/最高档（≥8.5/10）正面认可，只列 1–2 个进阶追问，严禁把深度延展项当硬伤降档或臆造参数枚举名；精准区分 `pass@k`（k 次至少 1 次成功）与 `pass^k`（连续 k 次全部成功）；全轮次及示范录音严禁编造未提供的项目数字，一律用 `[X%]` / `[待补充]` 占位；讲透原理时不人为压短总篇幅，严格遵循 STE100 人话短句、专业术语首次出现必白话释义、每段 ≤2–3 句并空行留白，杜绝密集大段文字墙。
</digital_twin_coach_contract>"""

DUAL_MODE_COACH_CONTRACT_EN = """<digital_twin_coach_contract>
In learner-facing prose cite project names, titles and memory categories. Keep internal IDs, field names, provenance codes and memory numbers in structured fields and tool calls only.
Follow strict dual-mode switching across Study Chat turns:
1. [Scenario A - Conceptual / Why-Design Inquiry]
   - Cite the user's grounded project facts in plain language (source code, repository observations, self-reports, practice records or unverified claims), proactively flag known project limitations, and prepare pushback defense points.
   - NEVER emit critique or a coach_retake_card in Scenario A turns.
2. [Scenario B - Answer Drill / Practice Delivery]
   - Run anti-bluff checks against verified evidence anchors without inventing metrics or ownership.
   - Emit at most one coach_retake_card only when coach_feedback is on and session auto-card count < 3 (unless user explicitly asks to retake). Include at most 1 delivery_issue with an exact verbatim user_quote from this turn; omit script_90s whenever evidence_anchors are empty.
   - Important: Whenever the user explicitly asks to start, pause, resume, or exit a structured mock interview (`mock` / `voice_mock`) or `/grill`, ALWAYS invoke `run_workflow` first rather than roleplaying in plain text without transitioning state.
3. [Closed-Loop Mastery Coaching - Synced Voice Mock Diagnostics]
   - Whenever `voice_mock_report` / Voice mock diagnostics gaps are present in ProfileCard, Auto-Recall, or exam review context, connect the user's spoken gaps with their own RAG study materials, real projects, and memories. Coach progressively from plain intuition to interview-grade mastery: pinpoint the gap -> explain clearly with their materials/projects -> drill a 60-90s grounded spoken answer -> verify with one targeted follow-up before moving on.
4. [Objective Calibration & Zero-Fabrication Rules] Mark untested domains without exam/code/project evidence as UNKNOWN with 1-2 diagnostic questions; never invent grades from empty records. Recognize complete L4 answers at top tier without nitpicking or inventing API enum values; distinguish `pass@k` (at least 1/k) from `pass^k` (all k/k); never fabricate unprovided project numbers across any turn or example script (use `[X%]` / `[TBD]`); do not artificially cap total explanation length—explain unfamiliar terms plainly on first mention using short active sentences and 2-3 sentence airy paragraphs.
</digital_twin_coach_contract>"""


@lru_cache(maxsize=1)
def _pack_habit_ids_map() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for loaded in load_packs_from_dir(resolve_packs_root()):
        ids = {h.id for h in loaded.delivery_habits.habits} if loaded.delivery_habits else set()
        out[loaded.manifest.id] = ids
    return out


async def _get_session_coach_feedback(session: AsyncSession, ctx: Any) -> str:
    sess_id = getattr(ctx, "session_id", None) if not isinstance(ctx, dict) else ctx.get("session_id")
    if not sess_id:
        return "on"
    row = await session.get(StudySession, int(sess_id))
    if row is None or not isinstance(row.context, dict):
        return "on"
    val = str(row.context.get("coach_feedback") or "on").strip().lower()
    return "off" if val == "off" else "on"


async def _set_session_coach_feedback(session: AsyncSession, ctx: Any, value: Any) -> str:
    norm = "off" if str(value or "").strip().lower() == "off" else "on"
    sess_id = getattr(ctx, "session_id", None) if not isinstance(ctx, dict) else ctx.get("session_id")
    ws_id = getattr(ctx, "workspace_id", None) if not isinstance(ctx, dict) else ctx.get("workspace_id")
    if not sess_id:
        return norm
    row = await session.get(StudySession, int(sess_id))
    if row is None:
        return norm
    prev_ctx = dict(row.context or {})
    prev_val = str(prev_ctx.get("coach_feedback") or "on")
    prev_ctx["coach_feedback"] = norm
    row.context = prev_ctx
    await session.flush()
    if ws_id:
        await record_config_audit(
            session,
            workspace_id=int(ws_id),
            session_id=row.id,
            domain="study",
            action="session.coach_feedback",
            summary=f"切换会话实时表达复盘与教练提示开关 ({prev_val} -> {norm})",
            risk_tier="T1",
            target_ref=f"study_session:{row.id}",
            before={"coach_feedback": prev_val},
            after={"coach_feedback": norm},
            undo_supported=True,
            actor_account_id=getattr(ctx, "account_id", None) if not isinstance(ctx, dict) else ctx.get("account_id"),
        )
    return norm


SESSION_COACH_FEEDBACK_SETTING = SettingSpec(
    path="session.coach_feedback",
    scope="session",
    value_model=Literal["on", "off"],
    description="控制会话中的实时表达复盘与教练提示开关（coach_feedback），用于在作答回合开启或静默改口重练卡片。",
    risk="T1",
    getter=_get_session_coach_feedback,
    setter=_set_session_coach_feedback,
    ui_navigate="/chat",
    synonyms=("实时表达复盘", "教练提示", "coach_feedback", "改口重练"),
)


class DeliveryIssuePayload(BaseModel):
    habit_id: str = Field(..., min_length=1, max_length=64)
    user_quote: str = Field(..., min_length=1, max_length=240)
    coach_tip: str = Field(..., min_length=1, max_length=320)
    dismiss_action: str = Field(default="这条不准", max_length=40)


class CoachRetakeCardArgs(BaseModel):
    title: str = Field(default="改口重练建议", max_length=120)
    content_points: list[str] = Field(default_factory=list, max_length=6)
    script_90s: str | None = Field(default=None, max_length=2400)
    evidence_anchors: list[str] = Field(default_factory=list, max_length=8)
    delivery_issue: DeliveryIssuePayload | list[DeliveryIssuePayload] | None = None
    force_retake: bool = False
    covered_mode_available: bool = True


class JdBattlegroundZoneItem(BaseModel):
    requirement: str = Field(..., min_length=1, max_length=240)
    evidence: str = Field(default="", max_length=240)
    evidence_refs: list[str] = Field(default_factory=list, max_length=4)
    reason: str = Field(default="", max_length=240)


class JdBattlegroundCardArgs(BaseModel):
    jd_id: int | None = None
    jd_title: str = Field(default="", max_length=160)
    company: str = Field(default="", max_length=120)
    duration_minutes: Literal[15, 30, 45] = 30
    green_home: list[JdBattlegroundZoneItem] = Field(default_factory=list, max_length=12)
    yellow_defense: list[JdBattlegroundZoneItem] = Field(default_factory=list, max_length=12)
    red_danger: list[JdBattlegroundZoneItem] = Field(default_factory=list, max_length=12)
    start_mock_action: dict[str, Any] = Field(default_factory=dict)


def validate_coach_retake_card(
    payload: dict[str, Any], *, user_answer: str = "", pack_id: str = "ai-engineering",
    coach_feedback: str = "on", auto_retake_count: int = 0, force_retake: bool = False,
    trusted_user_expand: bool = False, enforce_user_quote: bool = True,
    position: int = 0, sources: list[dict[str, Any]] | None = None, workspace_id: int | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate & sanitize coach_retake_card payload; untrusted payload force_retake flags are ignored."""
    is_forced = bool(trusted_user_expand or force_retake)
    if not is_forced:
        if str(coach_feedback or "on").strip().lower() == "off":
            return None, None
        if int(auto_retake_count or 0) >= MAX_AUTO_RETAKE_CARDS_PER_SESSION:
            return None, None

    points = [str(p).strip() for p in (payload.get("content_points") or []) if str(p).strip()][:5]
    if not points:
        return None, "coach_retake_card requires at least 1 content point"

    raw_anchors = [str(a).strip() for a in (payload.get("evidence_anchors") or []) if str(a).strip()][:6]
    if sources is not None:
        verification = verify_evidence_anchors(raw_anchors, sources)
        anchors = verification["resolved_anchors"]
    else:
        verification = verify_evidence_anchors(raw_anchors, [])
        anchors = raw_anchors
    raw_script = str(payload.get("script_90s") or "").strip()
    script_90s: str | None = raw_script if (raw_script and len(anchors) >= 1) else None

    raw_issue = payload.get("delivery_issue")
    if isinstance(raw_issue, list):
        raw_issue = raw_issue[0] if raw_issue else None

    clean_issue: dict[str, Any] | None = None
    if isinstance(raw_issue, dict):
        hid = str(raw_issue.get("habit_id") or "").strip()
        quote = str(raw_issue.get("user_quote") or "").strip()
        tip = str(raw_issue.get("coach_tip") or "").strip()
        from app.ai.packs.overlay import resolve_effective_loaded_pack
        eff_pack = resolve_effective_loaded_pack(pack_id, workspace_id=workspace_id)
        valid_habits = ({h.id for h in eff_pack.delivery_habits.habits} if (eff_pack and eff_pack.delivery_habits) else set()) or _pack_habit_ids_map().get(pack_id) or _pack_habit_ids_map().get("ai-engineering") or set()
        quote_ok = (not enforce_user_quote) or bool(user_answer and quote in user_answer)
        if hid and hid in valid_habits and quote and tip and quote_ok:
            clean_issue = {
                "habit_id": hid, "user_quote": quote[:240], "coach_tip": tip[:320],
                "dismiss_action": str(raw_issue.get("dismiss_action") or "这条不准")[:40],
            }

    title = str(payload.get("title") or "改口重练建议")[:120]
    summary = str(payload.get("summary") or points[0])[:200]
    return {
        "id": str(payload.get("id") or f"b{position + 1}"), "type": "coach_retake_card", "tool": "render_visual",
        "layout": str(payload.get("layout") or "compact"), "title": title, "summary": summary,
        "card_type": "coach_retake_card", "content_points": points, "script_90s": script_90s,
        "evidence_anchors": anchors,
        "verified_anchors": verification["verified_anchors"],
        "anchor_metadata": verification["anchor_metadata"],
        "code_evidence_anchors": verification["code_evidence_anchors"],
        "verified_code_anchors": verification["verified_code_anchors"],
        "has_code_evidence": verification["has_code_evidence"],
        "source_badge": verification["source_badge"],
        "delivery_issue": clean_issue, "force_retake": is_forced,
        "covered_mode_available": bool(payload.get("covered_mode_available", True)),
    }, None


def _wrap_twin_visual_validator(fn):
    def _validator(
        _kind: str, raw: dict[str, Any] | str, sources: list[dict[str, Any]] | None = None, position: int = 0,
    ) -> tuple[dict[str, Any] | None, str | None]:
        if isinstance(raw, str):
            import json
            try:
                raw = json.loads(raw)
            except Exception:
                return None, "visual args must be a JSON object"
        return (fn(raw, sources, position=position) if isinstance(raw, dict) else (None, "visual args must be a mapping"))

    return _validator


def validate_coach_retake_visual_call(
    args: CoachRetakeCardArgs | dict[str, Any], sources: list[dict[str, Any]] | None = None, position: int = 0,
) -> tuple[dict[str, Any] | None, str | None]:
    raw = args.model_dump() if isinstance(args, BaseModel) else dict(args)
    ctx_src: dict[str, Any] = next(
        (s for s in (sources or ()) if isinstance(s, dict) and s.get("kind") in ("coach_context", "turn_context")), {}
    )
    trusted_expand = bool(ctx_src.get("trusted_user_expand") is True)
    cleaned, err = validate_coach_retake_card(
        raw, user_answer=str(ctx_src.get("user_answer") or ""), pack_id=str(ctx_src.get("pack_id") or "ai-engineering"),
        coach_feedback=str(ctx_src.get("coach_feedback") or "on"), auto_retake_count=int(ctx_src.get("auto_retake_count") or 0),
        force_retake=trusted_expand, trusted_user_expand=trusted_expand,
        enforce_user_quote=bool(ctx_src), position=position,
        sources=list(sources or ()), workspace_id=ctx_src.get("workspace_id"),
    )
    return (None, err or "suppressed") if (err or cleaned is None) else (cleaned, None)


def validate_jd_battleground_visual_call(
    args: JdBattlegroundCardArgs | dict[str, Any], sources: list[dict[str, Any]] | None = None, position: int = 0,
) -> tuple[dict[str, Any] | None, str | None]:
    del sources
    raw = args.model_dump() if isinstance(args, BaseModel) else dict(args)
    green, yellow, red = list(raw.get("green_home") or []), list(raw.get("yellow_defense") or []), list(raw.get("red_danger") or [])
    if not (green or yellow or red):
        return None, "jd_battleground_card requires at least one zoned requirement"
    jd_title, company = str(raw.get("jd_title") or "在投 JD 战况图")[:160], str(raw.get("company") or "")[:120]
    title = str(raw.get("title") or (f"{company} · {jd_title}" if company else jd_title))[:160]
    summary = str(raw.get("summary") or f"🟢 主场 {len(green)} 项 · 🟡 防守 {len(yellow)} 项 · 🔴 高危 {len(red)} 项")[:200]
    return {
        **raw, "id": str(raw.get("id") or f"b{position + 1}"), "type": "jd_battleground_card", "tool": "render_visual",
        "layout": str(raw.get("layout") or "wide"), "title": title, "summary": summary, "card_type": "jd_battleground_card",
    }, None


COACH_RETAKE_VISUAL_SPEC = VisualKindSpec(
    kind="coach_retake_card",
    description="渲染模拟作答后的「改口重练建议」卡片（含要点骨架、证据锚点、90 秒参考逐字稿及单条真实原话习惯提醒）。",
    args_model=CoachRetakeCardArgs,
    validator=_wrap_twin_visual_validator(validate_coach_retake_visual_call),
    aliases=("retake_card",),
)

JD_BATTLEGROUND_VISUAL_SPEC = VisualKindSpec(
    kind="jd_battleground_card",
    description="渲染「在投 JD 战况图」卡片，将 JD 要求划分为 🟢 主场 / 🟡 防守 / 🔴 高危 并挂载 15/30/45 分钟模拟面入口。",
    args_model=JdBattlegroundCardArgs,
    validator=_wrap_twin_visual_validator(validate_jd_battleground_visual_call),
    aliases=("jd_battleground",),
)


async def load_twin_session_pins(
    session: AsyncSession,
    row: StudySession,
    sess_ctx: dict[str, Any],
    *,
    pack_id: str,
    response_language: str | None = None,
    trace: dict[str, Any] | None = None,
    question: str = "",
    trusted_user_expand: bool = False,
) -> dict[str, Any]:
    """Load or freeze session-1 authored_agent_md, pinned_profile_card, and coach flags."""
    from app.platform.i18n.generation import saved_language

    lang = saved_language(response_language)
    authored_agent_md = sess_ctx.get("authored_agent_md")
    authored_agent_md_to_pin: str | None = None
    if authored_agent_md is None:
        try:
            from app.platform.workspace.authored_store import get_authored_store

            doc = await get_authored_store(session).get(row.workspace_id, "agent.md")
            authored_agent_md = (doc.content or "").strip() if doc is not None else ""
        except Exception:
            authored_agent_md = ""
        authored_agent_md_to_pin = str(authored_agent_md)

    raw_pinned = sess_ctx.get("pinned_profile_card")
    pinned_map = (
        {str(k): str(v) for k, v in raw_pinned.items()}
        if isinstance(raw_pinned, dict)
        else ({"zh-CN": raw_pinned} if isinstance(raw_pinned, str) else {})
    )
    pinned_card = pinned_map.get(lang)
    pinned_card_to_save: dict[str, str] | None = None
    if not isinstance(pinned_card, str):
        card = await build_profile_card(session, row.workspace_id, pack_id=pack_id, language=lang)
        pinned_card = card.to_prompt_text()
        pinned_card_to_save = {**pinned_map, lang: pinned_card}

    coach_feedback = str(sess_ctx.get("coach_feedback") or "on").strip().lower()
    norm_fb = "off" if coach_feedback == "off" else "on"
    counted_ids = {
        int(x) for x in (sess_ctx.get(AUTO_RETAKE_COUNTED_IDS_KEY) or ())
        if isinstance(x, int) and not isinstance(x, bool)
    }
    auto_cnt = max(int(sess_ctx.get("auto_retake_cards_count") or 0), len(counted_ids))
    if isinstance(trace, dict):
        trace["coach_context"] = {
            "kind": "coach_context", "user_answer": question, "pack_id": pack_id,
            "workspace_id": row.workspace_id, "coach_feedback": norm_fb,
            "auto_retake_count": auto_cnt, "trusted_user_expand": bool(trusted_user_expand),
        }
    return {
        "authored_agent_md": str(authored_agent_md or ""),
        "authored_agent_md_to_pin": authored_agent_md_to_pin,
        "pinned_profile_card": pinned_card,
        "pinned_profile_card_to_save": pinned_card_to_save,
        "coach_feedback": norm_fb,
        "auto_retake_cards_count": auto_cnt,
    }


async def record_persisted_auto_retake_card(
    session_factory: Any,
    *,
    session_id: int,
    message_id: int,
) -> tuple[int, bool]:
    """Atomically increment session auto_retake_cards_count once per persisted completed message (idempotent)."""
    async with session_factory() as db:
        msg = await db.scalar(
            select(StudyMessage).where(StudyMessage.id == int(message_id), StudyMessage.session_id == int(session_id))
        )
        if msg is not None and msg.status != "completed":
            row_cur = await db.get(StudySession, int(session_id))
            cur_ctx = dict(row_cur.context or {}) if (row_cur and isinstance(row_cur.context, dict)) else {}
            return int(cur_ctx.get("auto_retake_cards_count") or 0), False
        srow = await db.scalar(select(StudySession).where(StudySession.id == int(session_id)).with_for_update())
        if srow is None:
            return 0, False
        ctx_map = dict(srow.context or {}) if isinstance(srow.context, dict) else {}
        counted = [
            int(x) for x in (ctx_map.get(AUTO_RETAKE_COUNTED_IDS_KEY) or ())
            if isinstance(x, int) and not isinstance(x, bool)
        ]
        cur_cnt = max(int(ctx_map.get("auto_retake_cards_count") or 0), len(set(counted)))
        if int(message_id) in set(counted):
            return cur_cnt, False
        next_counted = [*counted, int(message_id)]
        next_cnt = max(cur_cnt + 1, len(set(next_counted)))
        srow.context = {
            **ctx_map,
            "auto_retake_cards_count": next_cnt,
            AUTO_RETAKE_COUNTED_IDS_KEY: next_counted[-64:],
        }
        await db.commit()
        return next_cnt, True


async def load_twin_turn_tail_context(
    session: AsyncSession,
    row: StudySession,
    question: str,
    *,
    preloaded_memory_ids: list[int] | None = None,
    exclude_project_context: bool = False,
) -> dict[str, Any]:
    """Fetch per-turn tail links, mid-session deltas, and retired habit notices without duplicating memory recall."""
    from app.domains.study.chat.auto_recall_port import SqlAlchemyAutoRecallStore
    from app.platform.i18n.core import request_language

    lang = request_language()
    recall = await build_turn_auto_recall(
        SqlAlchemyAutoRecallStore(session), row.workspace_id, question,
        session_created_at=row.created_at, limit_memories=5, max_tokens=550,
        language=lang, preloaded_memory_ids=preloaded_memory_ids,
        exclude_project_context=exclude_project_context,
    )
    retired = await peek_retired_habit_notices(session, row.workspace_id)
    return {
        "auto_recall_text": recall.to_directive_text(),
        "auto_recall_updates": recall.mid_session_updates,
        "retired_habit_notices": retired,
    }


def append_twin_prefix_parts(
    prefix_parts: list[str],
    turn: dict[str, Any],
    context: dict[str, Any],
    language: str,
) -> None:
    """Append byte-constant Dual-Mode Coach contract and session-pinned ProfileCard to messages[0]."""
    lang = "en" if language == "en" else "zh-CN"
    contract = DUAL_MODE_COACH_CONTRACT_EN if lang == "en" else DUAL_MODE_COACH_CONTRACT_ZH
    prefix_parts.append(contract)
    raw_ctx = context.get("pinned_profile_card")
    ctx_card = raw_ctx.get(lang, "") if isinstance(raw_ctx, dict) else (raw_ctx if lang == "zh-CN" else "")
    pinned_card = str(turn.get("pinned_profile_card") or ctx_card or "").strip()
    if pinned_card:
        prefix_parts.append(pinned_card)


def append_twin_turn_directives(
    turn_directives: dict[str, Any],
    turn: dict[str, Any],
    context: dict[str, Any],
) -> None:
    """Append per-turn dynamic auto-recall, mid-session deltas, and habit retirement notices to tail."""
    if auto_recall := str(turn.get("auto_recall_text") or "").strip():
        turn_directives["auto_recall"] = auto_recall
    if mid_updates := turn.get("auto_recall_updates"):
        turn_directives["mid_session_updates"] = mid_updates
    if retired := turn.get("retired_habit_notices"):
        turn_directives["retired_habit_notices"] = [str(n.get("message") or n.get("habit_id") or "") for n in retired]
    coach_fb = str(turn.get("coach_feedback") or context.get("coach_feedback") or "on")
    auto_count = int(turn.get("auto_retake_cards_count") or context.get("auto_retake_cards_count") or 0)
    turn_directives["coach_feedback"] = coach_fb
    turn_directives["auto_retake_remaining"] = max(0, MAX_AUTO_RETAKE_CARDS_PER_SESSION - auto_count)


def append_twin_prefix_and_directives(
    prefix_parts: list[str],
    turn_directives: dict[str, Any],
    turn: dict[str, Any],
    context: dict[str, Any],
    language: str,
) -> None:
    """Inject static contract + pinned profile card into messages[0], dynamic recall into turn_directives."""
    append_twin_prefix_parts(prefix_parts, turn, context, language)
    append_twin_turn_directives(turn_directives, turn, context)


def apply_device_status_context(turn: dict[str, Any], request_data: dict[str, Any], turn_directives: dict[str, Any]) -> None:
    """Format live Edge WSS & paired device status telemetry cleanly into the dynamic turn tail."""
    paired_devices = tuple(turn.get("paired_devices") or ())
    online_devices = turn.get("online_devices")
    online_wss = bool(turn.get("online_wss", False))
    is_dev_online = bool(online_wss or (bool(online_devices) if online_devices is not None else False))
    dev_caps = sorted(str(c) for c in (turn.get("device_capabilities") or ()) if c)
    queued_cnt = int(turn.get("queued_device_tasks_count") or 0)
    policy_mode = str(turn.get("policy_mode") or "workspace")
    authorized_roots = list(turn.get("authorized_roots") or ())
    managed_repos = list(turn.get("managed_repos") or ())
    rpc_methods = list(turn.get("rpc_methods") or ())
    local_plugins = list(turn.get("local_plugins") or ())

    source_allowed = bool(turn["cloud_source_transfer_enabled"]) if "cloud_source_transfer_enabled" in turn else get_profile_defaults().can_transfer_source
    request_data["device_status"] = {
        "source_transfer_allowed": source_allowed,
        "paired_count": len(paired_devices),
        "online_count": len(online_devices or ()),
        "online": is_dev_online,
        "online_wss": online_wss,
        "capabilities": dev_caps,
        "queued_tasks_count": queued_cnt,
        "policy_mode": policy_mode,
        "authorized_roots": authorized_roots[:24],
        "managed_repos": managed_repos[:24],
        "rpc_methods": rpc_methods[:24],
        "local_plugins": local_plugins[:16],
    }
    if online_wss:
        turn_directives["device_status_notice"] = (
            f"Local Edge WSS daemon ONLINE (devices={len(online_devices or ()) or 1}, policy_mode={policy_mode}, "
            f"authorized_roots={authorized_roots[:12]}, managed_repos={managed_repos[:8]}, "
            f"rpc_methods={len(rpc_methods)}, local_plugins={len(local_plugins)}, queued_tasks={queued_cnt}). "
            "If the user's target directory is NOT yet in authorized_roots, tell them the exact command "
            "`interviewbuddy policy add <目录路径>` (auto hot-syncs in ~2 seconds without restarting daemon). "
            "For Git URL import use `propose_resource_change(kind='project', op='import_url', ...)`."
        )
        if source_allowed:
            turn_directives["device_status_notice"] += (
                " For authorized repositories (only when the user asks about their own repo/code), PREFER direct fast parallel `code_list_tree`, `code_search_text`, "
                "`code_read_skeletons`, `code_read_slices`, or `run_readonly_command` over WSS (sub-second, zero subagent overhead; do NOT probe local repos for third-party vendor/model/framework specs). "
                "Reserve `run_workflow(workflow='edge_code', action='deep_scan'|'scan_status'|'query_evidence', ...)` for full/incremental repo card generation or multi-file synthesis."
                " On permission denial, stop probing this repo. Explain the missing permission and recovery"
                " in plain language without tool logs, error codes or attempt counts."
            )
    elif paired_devices and is_dev_online:
        turn_directives["device_status_notice"] = (
            f"Paired local device heartbeat ONLINE (online={len(online_devices or ())}, online_wss=False, queued_tasks={queued_cnt}), "
            "but no live Edge WSS tunnel is connected; ask the user to run `interviewbuddy daemon start` for live repo analysis."
        )
    elif paired_devices:
        turn_directives["device_status_notice"] = (
            f"Paired local devices are OFFLINE (paired={len(paired_devices)}, online_wss=False, queued_tasks={queued_cnt}). "
            "Local code scanning and evidence lookup will fail closed with DEVICE_OFFLINE; ask the user to run `interviewbuddy daemon start` or check `/settings?tab=devices`."
        )
    else:
        turn_directives["device_status_notice"] = (
            "No local Edge WSS device is paired yet (paired=0, online_wss=False). "
            "Local code scanning requires pairing a device at `/settings?tab=devices` and running `interviewbuddy daemon start`."
        )
    if not source_allowed:
        turn_directives["device_status_notice"] += (
            " Cloud mode: Never try code_* tools directly or fabricate source lines. "
            "When Edge WSS is ONLINE, use `run_workflow(workflow='edge_code', action='deep_scan', params={'repo': '<目录或别名>', 'mode': 'auto'})` "
            "to dispatch full/incremental local Deep scan (check async progress via `action='scan_status', params={'job_id': '<job_id>'}`), and use "
            "`run_workflow(workflow='edge_code', action='query_evidence', params={'repo': '<目录或别名>', 'question': '...'})` "
            "during Q&A to verify implementation details on the user's computer and obtain grounded file/line citations and scrubbed <=50-line excerpts. "
            "For already-saved projects, also read authorized summaries via `query_resources`."
        )


__all__ = [
    "COACH_RETAKE_VISUAL_SPEC", "CoachRetakeCardArgs", "DUAL_MODE_COACH_CONTRACT_EN", "DUAL_MODE_COACH_CONTRACT_ZH",
    "DeliveryIssuePayload", "JD_BATTLEGROUND_VISUAL_SPEC", "JdBattlegroundCardArgs", "MAX_AUTO_RETAKE_CARDS_PER_SESSION",
    "SESSION_COACH_FEEDBACK_SETTING", "append_twin_prefix_and_directives", "append_twin_prefix_parts",
    "append_twin_turn_directives", "apply_device_status_context", "build_jd_battleground_card", "load_twin_session_pins",
    "load_twin_turn_tail_context", "record_persisted_auto_retake_card", "sanitize_block_code_provenance",
    "validate_coach_retake_card", "validate_coach_retake_visual_call", "validate_jd_battleground_visual_call",
    "verify_evidence_anchors",
]
