"""Pre-interview grounding loader for voice mock: Projects, JD, Skills, Memories & RAG."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.bank.taxonomy import ensure_workspace_skills
from app.models import (
    JdSource,
    KnowledgeDocument,
    MemoryItem,
    Project,
    ProjectCard,
    SkillState,
    Workspace,
)


@dataclass
class VoiceGroundingBundle:
    target_role: str = ""
    target_level: str = ""
    jd_title: str = ""
    jd_company: str = ""
    jd_requirements: list[str] = field(default_factory=list)
    projects: list[dict[str, Any]] = field(default_factory=list)
    weak_skill_keys: list[str] = field(default_factory=list)
    weak_skill_names: list[str] = field(default_factory=list)
    known_gaps: list[str] = field(default_factory=list)
    rag_doc_titles: list[str] = field(default_factory=list)
    rag_doc_ids: list[int] = field(default_factory=list)
    combat_power_summary: list[str] = field(default_factory=list)
    pinned_habits_summary: list[str] = field(default_factory=list)
    interview_rubric_hint: str = ""

    def to_interviewer_context(self) -> dict[str, Any]:
        """Return a compact, sanitized, non-duplicated candidate brief safe for per-turn interviewer prompts."""
        out: dict[str, Any] = {}
        if self.target_role or self.target_level:
            out["target_role"] = " / ".join(filter(None, (self.target_role, self.target_level)))[:96]
        if self.jd_requirements:
            out["jd_focus"] = [r[:80] for r in self.jd_requirements[:3]]
        if self.projects:
            out["projects"] = [
                {
                    "name": str(p.get("name") or "")[:48],
                    "summary": str(p.get("summary") or "")[:120],
                    "weak_point": str(p.get("weak_point") or "")[:100],
                }
                for p in self.projects[:2]
            ]
        if self.weak_skill_names:
            out["weak_skills"] = [s[:40] for s in self.weak_skill_names[:4]]
        if self.known_gaps:
            out["recent_gaps"] = [g[:96] for g in self.known_gaps[:3]]
        if self.rag_doc_titles:
            out["study_materials"] = [t[:64] for t in self.rag_doc_titles[:3]]
        if self.combat_power_summary:
            out["combat_power"] = [item[:120] for item in self.combat_power_summary[:3]]
        if self.pinned_habits_summary:
            out["pinned_habits"] = [item[:100] for item in self.pinned_habits_summary[:2]]
        if self.interview_rubric_hint:
            out["interview_rubric_hint"] = self.interview_rubric_hint[:300]
        return out

    def to_snapshot(self) -> dict[str, Any]:
        """Compact metadata persisted in session state for report & UI transparency."""
        return {
            "target_role": self.target_role,
            "target_level": self.target_level,
            "jd_title": self.jd_title,
            "jd_company": self.jd_company,
            "project_ids": [int(p["id"]) for p in self.projects if p.get("id")],
            "project_names": [str(p.get("name") or "") for p in self.projects if p.get("name")],
            "weak_skill_keys": list(self.weak_skill_keys[:5]),
            "weak_skill_names": list(self.weak_skill_names[:5]),
            "rag_doc_ids": list(self.rag_doc_ids[:5]),
            "rag_doc_titles": list(self.rag_doc_titles[:5]),
            "has_twin_profile": bool(self.combat_power_summary or self.pinned_habits_summary),
            "has_agent_md": bool(self.interview_rubric_hint),
        }


def _extract_jd_requirements(jd: JdSource) -> list[str]:
    parsed = jd.parsed if isinstance(jd.parsed, dict) else {}
    raw_reqs = parsed.get("requirements") or parsed.get("must_have") or []
    reqs: list[str] = []
    for item in raw_reqs:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("title") or item.get("summary") or "").strip()
        else:
            text = str(item or "").strip()
        if text:
            reqs.append(text[:96])
        if len(reqs) >= 5:
            break
    if not reqs and jd.raw_text:
        for line in str(jd.raw_text).splitlines():
            clean = line.strip(" -•*\t")
            if len(clean) >= 6:
                reqs.append(clean[:96])
            if len(reqs) >= 3:
                break
    return reqs


async def load_voice_grounding_bundle(
    session: AsyncSession,
    ws: Workspace,
    *,
    include_twin_context: bool = True,
    language: str = "zh-CN",
) -> VoiceGroundingBundle:
    """Collect workspace Projects, Active JD, Weak Skills, Gap Memories, and Knowledge Base titles."""
    bundle = VoiceGroundingBundle(
        target_role=str(getattr(ws, "target_role", "") or "").strip(),
        target_level=str(getattr(ws, "target_level", "") or "").strip(),
    )

    # 1. Active JD
    jd = await session.scalar(
        select(JdSource)
        .where(JdSource.workspace_id == ws.id, JdSource.status == "active")
        .order_by(JdSource.id.desc())
        .limit(1)
    )
    if jd is None:
        jd = await session.scalar(
            select(JdSource)
            .where(JdSource.workspace_id == ws.id)
            .order_by(JdSource.id.desc())
            .limit(1)
        )
    if jd is not None:
        bundle.jd_title = str(jd.title or "").strip()[:120]
        bundle.jd_company = str(jd.company or "").strip()[:80]
        if not bundle.target_role and jd.role:
            bundle.target_role = str(jd.role).strip()
        if not bundle.target_level and jd.level:
            bundle.target_level = str(jd.level).strip()
        bundle.jd_requirements = _extract_jd_requirements(jd)

    # 2. Projects & latest ProjectCard highlights / weak points
    projects = (
        await session.scalars(
            select(Project)
            .where(Project.workspace_id == ws.id, Project.archived_at.is_(None))
            .order_by(Project.id.desc())
            .limit(4)
        )
    ).all()
    if projects:
        proj_ids = [p.id for p in projects]
        cards = (
            await session.scalars(
                select(ProjectCard)
                .where(ProjectCard.workspace_id == ws.id, ProjectCard.project_id.in_(proj_ids))
                .order_by(ProjectCard.updated_at.desc(), ProjectCard.id.desc())
            )
        ).all()
        latest_card: dict[int, ProjectCard] = {}
        for card in cards:
            latest_card.setdefault(card.project_id, card)
        for proj in projects[:3]:
            card = latest_card.get(proj.id)
            cjson = card.card_json if (card and isinstance(card.card_json, dict)) else {}
            weak_pts = cjson.get("weak_points") or []
            risks = (card.risks_json or []) if card else []
            decs = cjson.get("decisions") or []
            weak_text = ""
            if weak_pts and isinstance(weak_pts[0], dict):
                weak_text = str(weak_pts[0].get("claim") or weak_pts[0].get("summary") or "")
            elif risks and isinstance(risks[0], dict):
                weak_text = str(risks[0].get("summary") or "")
            dec_titles = [str(d.get("title") or "")[:48] for d in decs[:3] if isinstance(d, dict) and d.get("title")]
            summary = (
                str(card.summary or "")[:180]
                if card and card.summary
                else str((proj.meta or {}).get("description") or "")[:180]
            )
            bundle.projects.append(
                {
                    "id": proj.id,
                    "name": str(proj.name or "")[:80],
                    "summary": summary,
                    "decisions": dec_titles,
                    "weak_point": weak_text[:140],
                }
            )

    # 3. Weak & unassessed skills (prioritized for calibration selection & probing)
    ws_skills = await ensure_workspace_skills(session, ws)
    skill_by_id = {r.skill_id: (r.key, r.name) for r in ws_skills if r.skill_id}
    states = (
        await session.scalars(
            select(SkillState).where(SkillState.workspace_id == ws.id)
        )
    ).all()
    state_by_sid = {s.skill_id: s for s in states}
    ranked_skills: list[tuple[int, float, str, str]] = []
    for ws_sk in ws_skills:
        st = state_by_sid.get(ws_sk.skill_id)
        if st is None or st.status == SkillState.STATUS_UNKNOWN:
            prio, lvl = 1, 0.0
        elif st.status == SkillState.STATUS_BELOW_TARGET:
            prio, lvl = 0, float(st.estimated_level or 0.0)
        elif st.status == SkillState.STATUS_NEEDS_VALIDATION:
            prio, lvl = 1, float(st.estimated_level or 1.0)
        else:
            prio, lvl = 2, float(st.estimated_level or 4.0)
        ranked_skills.append((prio, lvl, ws_sk.key, ws_sk.name))
    ranked_skills.sort(key=lambda row: (row[0], row[1]))
    for prio, _lvl, key, name in ranked_skills:
        if prio <= 1 or len(bundle.weak_skill_keys) < 3:
            bundle.weak_skill_keys.append(key)
            bundle.weak_skill_names.append(name)
        if len(bundle.weak_skill_keys) >= 5:
            break

    # 4. Recent knowledge gap memories (including prior voice mock gaps!)
    gap_mems = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == ws.id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.mtype.in_(("KnowledgeGapSignal", "ProjectIssue")),
            )
            .order_by(desc(MemoryItem.importance), desc(MemoryItem.updated_at), desc(MemoryItem.id))
            .limit(4)
        )
    ).all()
    for mem in gap_mems:
        text = str(mem.content or "").strip()
        if text:
            bundle.known_gaps.append(text[:140])
        meta = mem.meta if isinstance(mem.meta, dict) else {}
        skey = str(meta.get("skill_key") or "").strip()
        if skey and skey not in bundle.weak_skill_keys:
            bundle.weak_skill_keys.insert(0, skey)
            sname = next((nm for k, nm in skill_by_id.values() if k == skey), skey)
            if sname not in bundle.weak_skill_names:
                bundle.weak_skill_names.insert(0, sname)

    # 5. User Knowledge Base documents (RAG materials)
    docs = (
        await session.scalars(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.workspace_id == ws.id,
                KnowledgeDocument.status.in_((KnowledgeDocument.STATUS_READY, "ready")),
            )
            .order_by(desc(KnowledgeDocument.updated_at), desc(KnowledgeDocument.id))
            .limit(5)
        )
    ).all()
    for doc in docs:
        if doc.title:
            bundle.rag_doc_ids.append(int(doc.id))
            bundle.rag_doc_titles.append(str(doc.title)[:80])

    # 6. Incremental non-overlapping Digital Twin combat power, habits & external exam rubric hint
    if include_twin_context:
        from app.domains.learning.twin_context import load_unified_twin_context

        twin_ctx = await load_unified_twin_context(session, ws.id, language=language, max_agent_md_chars=1200)
        if not twin_ctx.is_empty:
            bundle.combat_power_summary = [str(v)[:120] for v in (twin_ctx.blocks.get("combat_power") or [])[:3]]
            bundle.pinned_habits_summary = [str(v)[:100] for v in (twin_ctx.blocks.get("pinned_habits") or [])[:2]]
            bundle.interview_rubric_hint = twin_ctx.exam_rubric_hint(max_chars=300)

    return bundle


def personalize_agenda_prompt(block_id: str, default_prompt: str, grounding: VoiceGroundingBundle | None) -> str:
    """Personalize agenda prompts with the user's real project, JD, or recent weak points."""
    if grounding is None:
        return default_prompt
    if block_id == "project_deep_dive" and grounding.projects:
        proj = grounding.projects[0]
        name = str(proj.get("name") or "").strip()
        weak = str(proj.get("weak_point") or "").strip()
        if name and weak:
            return f"先聊聊你的项目「{name}」：你个人主导了哪块核心实现？特别是针对「{weak[:42]}」这个难点，你是如何权衡并验证效果的？"
        if name:
            return f"先聊聊你的项目「{name}」：请用 90 秒讲清业务目标、你个人负责的核心架构，以及最硬核的一次性能或稳定性验证。"
    if block_id == "jd_calibration":
        if grounding.jd_requirements:
            req = grounding.jd_requirements[0][:44]
            role_label = grounding.target_role or "目标岗位"
            return f"结合你在投的「{role_label}」要求（比如「{req}」），请用一个真实技术决策说明你的方案选型与量化收益。"
        if grounding.weak_skill_names:
            return f"你近期重点补强的方向是「{grounding.weak_skill_names[0]}」。请结合真实落地场景，讲讲核心原理和线上最容易踩的坑。"
    if block_id == "tradeoff_failure" and grounding.known_gaps:
        gap_hint = grounding.known_gaps[0].replace("语音模拟短板", "").strip(" ：:[]【】")[:38]
        if gap_hint:
            return f"针对你之前暴露的薄弱点（{gap_hint}），如果线上出现异常或超时雪崩，你会怎样定位、止损并做架构取舍？"
    return default_prompt
