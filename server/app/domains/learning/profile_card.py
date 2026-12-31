"""4-block <=1200-token ProfileCard builder for static prefix pinning and /twin."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.primitives.token_counter import DEFAULT_TOKEN_COUNTER
from app.domains.assessment.competency import (
    compute_skill_retrievability,
    has_assistance_conflict,
    is_skill_estimate_calibrated,
)
from app.domains.learning.delivery_habits import STATUS_PINNED_ACTIVE, list_delivery_habits
from app.models import (
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    JdSource,
    LearningSubmission,
    LearningTask,
    MemoryItem,
    Project,
    ProjectCard,
    Question,
    Skill,
    SkillState,
    Workspace,
)

EMPTY_BLOCK_FALLBACK = "尚未了解，可在『分身眼中的你』补充"
MAX_PROFILE_CARD_TOKENS = 1200

_BLOCK_LABELS_ZH = (("target_focus", "求职靶心"), ("project_chips", "项目底牌"), ("combat_power", "真实战力"), ("pinned_habits", "盯防病灶"))
_BLOCK_LABELS_EN = (("target_focus", "Target Focus"), ("project_chips", "Project Chips"), ("combat_power", "Combat Power & Evidence"), ("pinned_habits", "Pinned Delivery Habits"))
_LOCALE_COPY: dict[str, dict[str, Any]] = {
    "zh-CN": {
        "labels": _BLOCK_LABELS_ZH, "empty": EMPTY_BLOCK_FALLBACK, "tbd": "未定",
        "target_line": "目标方向: {role} | 职级: {level} | Track: {pack}", "active_jd": "在投JD({name}): ",
        "rate": "可答率", "chip": "  底牌: ", "weak": "  短板: ",
        "strengths": "已验证强项: ", "estimated_strengths": "近期估计（未校准）: ",
        "misses": "近期独立失分: ", "retests": "到期复测: ",
        "voice_diag": "语音模拟诊断: ",
        "habit": "{label} (原话「{quote}」, 连续达标 {streak}/3)",
    },
    "en": {
        "labels": _BLOCK_LABELS_EN, "empty": "Not yet known; update in Twin Profile", "tbd": "TBD",
        "target_line": "Target Role: {role} | Level: {level} | Track: {pack}", "active_jd": "Active JD ({name}): ",
        "rate": "Answerability", "chip": "  Highlights: ", "weak": "  Weakness: ",
        "strengths": "Verified strengths: ", "estimated_strengths": "Recent estimate (uncalibrated): ",
        "misses": "Recent independent misses: ", "retests": "Due retests: ",
        "voice_diag": "Voice mock diagnostics: ",
        "habit": "{label} (quote '{quote}', clean streak {streak}/3)",
    },
}


def _copy_for(language: str) -> dict[str, Any]:
    return _LOCALE_COPY["en" if language == "en" else "zh-CN"]


def _smart_clip(value: Any, limit: int) -> str:
    s = " ".join(str(value or "").split()).strip()
    if len(s) <= limit:
        return s
    cut = s[: max(1, limit - 1)]
    floor = max(4, limit // 2)
    best = max((cut.rfind(ch) for ch in ("。", "；", "，", "、", ";", ",", ".", " ")), default=-1)
    if best >= floor:
        cut = cut[:best]
    cut = cut.rstrip(" ,.;:、，；：-*_`([（【")
    if cut.count("**") % 2 == 1:
        cut = cut[: cut.rfind("**")].rstrip()
    if cut.count("`") % 2 == 1:
        cut = cut[: cut.rfind("`")].rstrip()
    return (cut or s[: max(1, limit - 1)].rstrip()) + "…"


@dataclass
class ProfileCard:
    workspace_id: int
    pack_id: str
    blocks: dict[str, list[str]]
    empty_block_count: int
    needs_cold_start: bool
    token_count: int
    generated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    prompt_text: str = ""
    has_active_project: bool = False

    def to_prompt_text(self) -> str:
        if self.prompt_text:
            return self.prompt_text
        return _render_card_text(self.blocks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "pack_id": self.pack_id,
            "blocks": {k: list(v) for k, v in self.blocks.items()},
            "empty_block_count": self.empty_block_count,
            "needs_cold_start": self.needs_cold_start,
            "has_active_project": self.has_active_project,
            "token_count": self.token_count,
            "generated_at": self.generated_at,
            "prompt_text": self.to_prompt_text(),
        }


def _render_card_text(blocks: dict[str, list[str]], language: str = "zh-CN") -> str:
    c = _copy_for(language)
    sections: list[str] = ["<digital_twin_profile_card>"]
    for key, title in c["labels"]:
        items = blocks.get(key) or []
        sections.append(f"【{title}】" if language != "en" else f"[{title}]")
        if not items:
            sections.append(f"- {c['empty']}")
        else:
            for entry in items:
                for line in str(entry).splitlines():
                    clean = line.strip()
                    if clean:
                        sections.append(clean if clean.startswith("- ") else f"- {clean}")
    sections.append("</digital_twin_profile_card>")
    return "\n".join(sections)


def _extract_jd_reqs(jd: JdSource) -> list[str]:
    parsed = jd.parsed if isinstance(jd.parsed, dict) else {}
    raw_reqs = parsed.get("requirements") or parsed.get("must_have") or []
    reqs: list[str] = []
    for item in raw_reqs:
        if isinstance(item, dict):
            txt = str(item.get("text") or item.get("title") or item.get("summary") or "").strip()
        else:
            txt = str(item or "").strip()
        if txt:
            reqs.append(_smart_clip(txt, 72))
        if len(reqs) >= 3:
            break
    if not reqs and jd.raw_text:
        reqs.append(_smart_clip(str(jd.raw_text).strip().splitlines()[0], 72))
    return reqs


async def _load_target_focus(session: AsyncSession, workspace_id: int, pack_id: str, language: str = "zh-CN") -> list[str]:
    ws = await session.get(Workspace, workspace_id)
    jds = (
        await session.scalars(
            select(JdSource)
            .where(JdSource.workspace_id == workspace_id, JdSource.status == "active")
            .order_by(JdSource.id.desc())
            .limit(2)
        )
    ).all()
    role = str(getattr(ws, "target_role", "") or "").strip() if ws is not None else ""
    level = str(getattr(ws, "target_level", "") or "").strip() if ws is not None else ""
    if not role and jds:
        role = str(jds[0].role or "").strip()
    if not level and jds:
        level = str(jds[0].level or "").strip()
    if not role and not level and not jds:
        return []

    c = _copy_for(language)
    lines: list[str] = [c["target_line"].format(role=role or c["tbd"], level=level or c["tbd"], pack=pack_id)]
    if jds and (reqs := _extract_jd_reqs(jds[0])):
        lines.append(c["active_jd"].format(name=jds[0].company or jds[0].title) + ("; " if language == "en" else "；").join(reqs[:3]))
    from app.domains.learning.resume_commit import load_resume_focus_line
    if resume_line := await load_resume_focus_line(session, workspace_id, language):
        lines.append(resume_line)
    return lines


async def _load_project_chips(session: AsyncSession, workspace_id: int, language: str = "zh-CN") -> tuple[list[str], bool]:
    projects = (
        await session.scalars(
            select(Project)
            .where(Project.workspace_id == workspace_id, Project.archived_at.is_(None))
            .order_by(Project.id.desc())
            .limit(4)
        )
    ).all()
    if not projects:
        return [], False

    proj_ids = [p.id for p in projects]
    cards = (
        await session.scalars(
            select(ProjectCard)
            .where(ProjectCard.workspace_id == workspace_id, ProjectCard.project_id.in_(proj_ids))
            .order_by(ProjectCard.updated_at.desc(), ProjectCard.id.desc())
        )
    ).all()
    latest_card: dict[int, ProjectCard] = {}
    for card in cards:
        latest_card.setdefault(card.project_id, card)

    active_mems = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.mtype.in_(("ProjectDecision", "ProjectUnderstanding", "ProjectIssue")),
            )
            .order_by(MemoryItem.updated_at.desc(), MemoryItem.id.desc())
            .limit(24)
        )
    ).all()
    mems_by_proj: dict[int, list[MemoryItem]] = {}
    for mem in active_mems:
        pid = (mem.meta or {}).get("project_id")
        if isinstance(pid, int):
            mems_by_proj.setdefault(pid, []).append(mem)

    c = _copy_for(language)
    chips: list[str] = []
    for proj in projects[:3]:
        card = latest_card.get(proj.id)
        p_mems = mems_by_proj.get(proj.id, [])
        if card is None and not p_mems:
            continue
        lines: list[str] = []
        if card is not None:
            rate_pct = f"{round(float(card.answerability_score or 0.0) * 100)}%"
            cjson = card.card_json if isinstance(card.card_json, dict) else {}
            decs = cjson.get("decisions") or []
            chip_bits = [f"{_smart_clip(d.get('title'), 32)}[{d.get('provenance') or 'code_ast'}]" for d in decs[:2] if d.get("title")]
            lines.append(f"{_smart_clip(proj.name, 28)} ({c['rate']} {rate_pct})")
            if chip_bits:
                lines.append(c["chip"] + "; ".join(chip_bits))
            elif card.summary:
                lines.append(f"{c['chip']}{_smart_clip(card.summary, 64)} [repository_observation]")
            weak = (cjson.get("weak_points") or [])[:1]
            risks = (card.risks_json or [])[:1]
            limit_txt = (weak[0].get("claim") if weak else "") or (risks[0].get("summary") if risks else "")
            if limit_txt:
                lines.append(f"{c['weak']}{_smart_clip(limit_txt, 56)}")
        else:
            lines.append(f"{_smart_clip(proj.name, 28)}")
            for m in p_mems[:2]:
                prov = (m.meta or {}).get("provenance") or m.source or "user_statement"
                lines.append(f"  [{prov}] {_smart_clip(m.content, 58)}")
        chips.append("\n".join(lines[:3]))
    # An active project can have no verified chips yet.
    return chips, True


def is_independent_question_miss(
    *,
    exam_kind: str | None,
    exam_config: Any,
    exam_id: int,
    assisted_exam_ids: set[int],
    frozen_snapshot: Any,
    creation_snapshot: Any = None,
    evidence_meta: Any = None,
) -> bool:
    """Filter exam misses at per-question granularity using frozen independence and zero-assistance flags."""
    if str(exam_kind or "").strip().lower() in ("practice", Exam.KIND_VOICE_MOCK):
        return False
    if exam_id in assisted_exam_ids:
        return False
    cfg = exam_config if isinstance(exam_config, dict) else {}
    if (
        str(cfg.get("assistance") or "").strip().upper() == "ASSISTED"
        or cfg.get("assisted") is True
        or cfg.get("independent") is False
        or str(cfg.get("assessment_mode") or "").strip().upper() == "PRACTICE"
    ):
        return False
    frozen = frozen_snapshot if isinstance(frozen_snapshot, dict) else {}
    created = creation_snapshot if isinstance(creation_snapshot, dict) else {}
    ev_meta = evidence_meta if isinstance(evidence_meta, dict) else {}
    for snap in (frozen, created, ev_meta):
        if str(snap.get("assessment_mode") or "").strip().upper() == "PRACTICE":
            return False
        if snap.get("interview_set"):
            return False
        if has_assistance_conflict(snap):
            return False
    if ev_meta.get("independent") is False:
        return False
    ind = frozen.get("independence")
    if isinstance(ind, dict):
        return ind.get("eligible_for_independent_verification") is True
    return ev_meta.get("independent") is True


async def _load_combat_power(session: AsyncSession, workspace_id: int, language: str = "zh-CN") -> list[str]:
    c = _copy_for(language)
    lines: list[str] = []
    # Top 3 strengths: strictly distinguish calibrated verified strengths vs uncalibrated recent estimates
    strengths = (
        await session.execute(
            select(Skill.id, Skill.name, SkillState.estimated_level, SkillState.status, SkillState.last_assessed_at, SkillState.evidence_coverage)
            .join(Skill, Skill.id == SkillState.skill_id)
            .where(
                SkillState.workspace_id == workspace_id,
                SkillState.status.in_((SkillState.STATUS_ABOVE_TARGET, SkillState.STATUS_MEETS_TARGET)),
            )
            .order_by(SkillState.estimated_level.desc(), SkillState.evidence_coverage.desc())
            .limit(6)
        )
    ).all()
    if strengths:
        skill_ids = [sid for sid, _, _, _, _, _ in strengths]
        ev_rows = (
            await session.scalars(
                select(Evidence).where(
                    Evidence.workspace_id == workspace_id,
                    Evidence.skill_id.in_(skill_ids),
                    Evidence.kind == "EXAM_ANSWER",
                )
            )
        ).all()
        evs_by_skill: dict[int, list[Evidence]] = {}
        for ev in ev_rows:
            if ev.skill_id is not None:
                evs_by_skill.setdefault(ev.skill_id, []).append(ev)
        verified_items: list[str] = []
        estimated_items: list[str] = []
        for sid, name, lvl, _, last_at, cov in strengths:
            if lvl is None:
                continue
            decay = compute_skill_retrievability(last_at, estimated_level=lvl, evidence_coverage=cov or 0)
            item_label = f"{name}(L{lvl}→{decay['effective_level']})" if decay["needs_refresh"] and decay["effective_level"] is not None and decay["effective_level"] < lvl else f"{name}(L{lvl})"
            if is_skill_estimate_calibrated(evs_by_skill.get(sid, [])):
                if len(verified_items) < 3:
                    verified_items.append(item_label)
            else:
                if len(estimated_items) < 3:
                    estimated_items.append(item_label)
        if verified_items:
            lines.append(c["strengths"] + ", ".join(verified_items))
        if estimated_items:
            lines.append(c["estimated_strengths"] + ", ".join(estimated_items))

    # Latest 3 independent exam misses at per-question granularity (exclude assisted/practice/reference-disclosed)
    sub_rows = (
        await session.execute(
            select(LearningSubmission.exam_id, LearningSubmission.assistance).where(
                LearningSubmission.workspace_id == workspace_id,
                LearningSubmission.exam_id.is_not(None),
            )
        )
    ).all()
    assisted_exam_ids: set[int] = set()
    for eid, assoc in sub_rows:
        if eid is None:
            continue
        if isinstance(assoc, str) and assoc.upper() == "ASSISTED":
            assisted_exam_ids.add(eid)
        elif isinstance(assoc, dict) and has_assistance_conflict({"assistance": assoc}):
            assisted_exam_ids.add(eid)
    miss_rows = (
        await session.execute(
            select(
                Exam.id,
                Exam.kind,
                Exam.interview_config,
                ExamQuestion.id,
                ExamQuestion.frozen_snapshot,
                ExamQuestion.creation_snapshot,
                Question.title,
                ExamAnswer.verdict,
            )
            .join(ExamQuestion, ExamQuestion.exam_id == Exam.id)
            .join(ExamAnswer, ExamAnswer.exam_question_id == ExamQuestion.id)
            .join(Question, Question.id == ExamQuestion.question_id)
            .where(
                Exam.workspace_id == workspace_id,
                ExamAnswer.verdict.in_(("WRONG", "PARTIAL")),
            )
            .order_by(desc(ExamAnswer.updated_at), desc(ExamAnswer.id))
            .limit(30)
        )
    ).all()
    eq_ids = {eq_id for _, _, _, eq_id, _, _, _, _ in miss_rows}
    ev_by_eq: dict[int, dict[str, Any]] = {}
    if eq_ids:
        exam_evs = (
            await session.scalars(
                select(Evidence)
                .where(Evidence.workspace_id == workspace_id, Evidence.kind == "EXAM_ANSWER")
                .order_by(desc(Evidence.id))
                .limit(120)
            )
        ).all()
        for ev in exam_evs:
            meta = ev.meta if isinstance(ev.meta, dict) else {}
            ev_eq_id = meta.get("exam_question_id")
            if isinstance(ev_eq_id, int) and ev_eq_id in eq_ids and ev_eq_id not in ev_by_eq:
                ev_by_eq[ev_eq_id] = meta
    indep_misses: list[str] = []
    for exam_id, exam_kind, cfg, eq_id, frozen_snap, created_snap, q_title, verdict in miss_rows:
        if not is_independent_question_miss(
            exam_kind=exam_kind,
            exam_config=cfg,
            exam_id=exam_id,
            assisted_exam_ids=assisted_exam_ids,
            frozen_snapshot=frozen_snap,
            creation_snapshot=created_snap,
            evidence_meta=ev_by_eq.get(eq_id),
        ):
            continue
        indep_misses.append(f"{_smart_clip(q_title, 42)}({verdict})")
        if len(indep_misses) >= 3:
            break
    sep = "; " if language == "en" else "；"
    if indep_misses:
        lines.append(c["misses"] + sep.join(indep_misses))

    # Due RETEST tasks
    due_retests = (
        await session.scalars(
            select(LearningTask)
            .where(
                LearningTask.workspace_id == workspace_id,
                LearningTask.kind == LearningTask.KIND_RETEST,
                LearningTask.status != LearningTask.STATUS_DONE,
                LearningTask.due_date <= date.today(),
            )
            .order_by(LearningTask.due_date.asc(), LearningTask.id.asc())
            .limit(3)
        )
    ).all()
    if due_retests:
        lines.append(c["retests"] + sep.join(_smart_clip(t.title, 36) for t in due_retests))

    # Synced Voice Mock diagnostics (transparently labeled, separate from closed-book exam scores)
    voice_mems = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.source == "voice_mock_report",
            )
            .order_by(desc(MemoryItem.updated_at), desc(MemoryItem.id))
            .limit(6)
        )
    ).all()
    if voice_mems:
        readiness = next((m for m in voice_mems if m.slot_key == "voice_readiness:latest"), None)
        gaps = [m for m in voice_mems if m.mtype == "KnowledgeGapSignal"][:3]
        bits: list[str] = []
        if readiness is not None:
            sc = (readiness.meta or {}).get("overall_score") if isinstance(readiness.meta, dict) else None
            if sc is not None:
                bits.append(f"{sc}/100")
        for gm in gaps:
            gm_meta = gm.meta if isinstance(gm.meta, dict) else {}
            sname = str(gm_meta.get("skill_name") or gm_meta.get("skill_key") or "").strip()
            lvl = gm_meta.get("observed_level")
            if sname:
                bits.append(f"{sname}({lvl}/5)" if lvl is not None else sname)
            else:
                bits.append(_smart_clip(gm.content, 40))
        if bits:
            lines.append(c["voice_diag"] + sep.join(bits[:4]))
    return lines


async def _load_pinned_habits(session: AsyncSession, workspace_id: int, language: str = "zh-CN") -> list[str]:
    c = _copy_for(language)
    habits = await list_delivery_habits(session, workspace_id)
    pinned = [h for h in habits if h["status"] == STATUS_PINNED_ACTIVE][:2]
    return [c["habit"].format(label=h["label"], quote=_smart_clip(h["quote"], 32), streak=h["opportunity_streak_clean"]) for h in pinned]


def _enforce_token_budget(blocks: dict[str, list[str]], language: str = "zh-CN") -> tuple[dict[str, list[str]], str, int]:
    working = {k: list(v) for k, v in blocks.items()}
    text = _render_card_text(working, language)
    tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens
    if tokens <= MAX_PROFILE_CARD_TOKENS:
        return working, text, tokens
    if len(working["project_chips"]) > 2:
        working["project_chips"] = working["project_chips"][:2]
    for key in working:
        working[key] = ["\n".join(_smart_clip(line, 72) for line in item.splitlines()[:3]) for item in working[key]]
    text = _render_card_text(working, language)
    tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens
    if tokens <= MAX_PROFILE_CARD_TOKENS:
        return working, text, tokens
    max_per_line = 56
    while tokens > MAX_PROFILE_CARD_TOKENS and max_per_line >= 20:
        for key in working:
            working[key] = ["\n".join(_smart_clip(line, max_per_line) for line in item.splitlines()[:2]) for item in working[key][:2]]
        text = _render_card_text(working, language)
        tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens
        max_per_line -= 12

    if tokens > MAX_PROFILE_CARD_TOKENS:
        # Hard byte-safe cap fallback preserving closing tag
        lines = text.splitlines()
        while len(lines) > 4 and DEFAULT_TOKEN_COUNTER.count_text("\n".join(lines)).tokens > MAX_PROFILE_CARD_TOKENS:
            lines.pop(-2)
        text = "\n".join(lines)
        tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens
    return working, text, tokens


async def build_profile_card(
    session: AsyncSession,
    workspace_id: int,
    *,
    pack_id: str | None = None,
    language: str = "zh-CN",
) -> ProfileCard:
    """Build deterministic 4-block <=1200-token ProfileCard for messages[0] and Twin UI."""
    from app.ai.packs import resolve_pack_id_for_workspace

    ws = await session.get(Workspace, workspace_id)
    effective_pack = pack_id or (resolve_pack_id_for_workspace(ws) if ws is not None else "ai-engineering")

    target_focus = await _load_target_focus(session, workspace_id, effective_pack, language=language)
    project_chips, has_active_project = await _load_project_chips(session, workspace_id, language=language)
    combat_power = await _load_combat_power(session, workspace_id, language=language)
    pinned_habits = await _load_pinned_habits(session, workspace_id, language=language)

    raw_blocks = {"target_focus": target_focus, "project_chips": project_chips, "combat_power": combat_power, "pinned_habits": pinned_habits}
    empty_count = sum(1 for v in raw_blocks.values() if not v)
    fitted_blocks, rendered_text, token_count = _enforce_token_budget(raw_blocks, language=language)
    return ProfileCard(
        workspace_id=workspace_id, pack_id=effective_pack, blocks=fitted_blocks,
        empty_block_count=empty_count, needs_cold_start=empty_count >= 2,
        has_active_project=has_active_project, token_count=token_count, prompt_text=rendered_text,
    )


__all__ = ["EMPTY_BLOCK_FALLBACK", "MAX_PROFILE_CARD_TOKENS", "ProfileCard", "build_profile_card", "is_independent_question_miss"]
