"""Structured LLM semantic JD-vs-Twin battleground builder with lexical degraded fallback."""
from __future__ import annotations

from collections.abc import Mapping
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter.types import prompt_messages
from app.ai.llm.workspace_resolver import (
    build_generation_provenance,
    extract_usage_total_tokens,
    resolve_workspace_llm_adapter,
)
from app.models import JdSource, MemoryItem, ProjectCard, Skill, SkillState


class _JdZoneClassificationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement_index: int = Field(ge=0, le=32)
    zone: Literal["green_home", "yellow_defense", "red_danger"]
    cited_evidence_refs: list[str] = Field(default_factory=list, max_length=16)
    evidence_summary: str = Field(default="", max_length=1200)
    defense_talking_point: str = Field(min_length=4, max_length=1200)


class _JdBattlegroundEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classifications: list[_JdZoneClassificationDraft] = Field(min_length=1, max_length=32)


def _tokenize(text: str) -> set[str]:
    words = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9_.-]{1,24}", str(text or ""))}
    for seg in re.findall(r"[\u4e00-\u9fff]{2,8}", str(text or "")):
        words.add(seg)
        for i in range(max(0, len(seg) - 1)):
            words.add(seg[i : i + 2])
    return words


def _extract_jd_requirements(jd: JdSource) -> list[tuple[str, str]]:
    parsed = jd.parsed if isinstance(jd.parsed, dict) else {}
    raw_reqs = parsed.get("requirements") or parsed.get("must_have") or []
    reqs: list[tuple[str, str]] = []
    for item in raw_reqs:
        if isinstance(item, dict):
            txt = str(item.get("text") or item.get("title") or "").strip()
            topic = str(item.get("topic") or "").strip()
            if txt:
                reqs.append((txt, topic))
        else:
            txt = str(item or "").strip()
            if txt:
                reqs.append((txt, ""))
    if not reqs and jd.raw_text:
        for line in str(jd.raw_text).splitlines()[:8]:
            clean = line.strip("- *•\t ")
            if clean:
                reqs.append((clean[:180], ""))
    return reqs[:12]


def _collect_battleground_evidence(
    cards: list[ProjectCard],
    mems: list[MemoryItem],
    skill_rows: list[Any],
) -> tuple[dict[str, str], list[tuple[str, set[str]]], list[tuple[str, str, set[str]]]]:
    catalog: dict[str, str] = {}
    evidence_blobs: list[tuple[str, set[str]]] = []
    for c in cards:
        ref = f"ProjectCard:{c.repo_name or c.card_id}"
        cjson = c.card_json if isinstance(c.card_json, dict) else {}
        parts = [str(c.summary or "")]
        for mod in cjson.get("modules") or ():
            if isinstance(mod, Mapping):
                parts.append(f"{mod.get('name', '')}: {mod.get('purpose', '')}")
        for dec in cjson.get("decisions") or ():
            if isinstance(dec, Mapping):
                parts.append(f"{dec.get('title', '')}: {dec.get('rationale', '')} ({dec.get('tradeoff', '')})")
        parts.extend(str(x) for x in (cjson.get("highlights") or ()))
        parts.extend(str(x) for x in (cjson.get("tradeoffs") or ()))
        fact_txt = " | ".join(p.strip() for p in parts if p.strip())[:520]
        catalog[ref] = fact_txt or str(c.repo_name or c.card_id)
        evidence_blobs.append((ref, _tokenize(f"{c.repo_name} {fact_txt}")))

    for m in mems:
        txt = str(m.content or "").strip()
        if not txt:
            continue
        ref = f"Memory:{m.id}"
        catalog[ref] = txt[:260]
        evidence_blobs.append((ref, _tokenize(txt)))

    skill_blobs: list[tuple[str, str, set[str]]] = []
    for name, status, lvl in skill_rows:
        lvl_str = f"L{lvl}" if lvl is not None else "UNKNOWN"
        ref = f"Skill:{name}({lvl_str})"
        catalog[ref] = f"技能 {name}: 状态={status}, 水平={lvl_str}"
        skill_blobs.append((ref, str(status or ""), _tokenize(str(name or ""))))

    return catalog, evidence_blobs, skill_blobs


def _degraded_partition(
    reqs: list[tuple[str, str]],
    evidence_blobs: list[tuple[str, set[str]]],
    skill_blobs: list[tuple[str, str, set[str]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    green_home: list[dict[str, Any]] = []
    yellow_defense: list[dict[str, Any]] = []
    red_danger: list[dict[str, Any]] = []

    for req_text, topic_hint in reqs:
        req_toks = _tokenize(f"{req_text} {topic_hint}")
        best_ev, best_overlap = "", 0
        for label, etoks in evidence_blobs:
            overlap = len(req_toks & etoks)
            if overlap > best_overlap:
                best_overlap = overlap
                best_ev = label
        best_sk, best_sk_status, sk_overlap = "", "", 0
        for slabel, sstatus, stoks in skill_blobs:
            overlap = len(req_toks & stoks)
            if overlap > sk_overlap:
                sk_overlap = overlap
                best_sk, best_sk_status = slabel, sstatus

        chosen_ref = best_ev or best_sk
        refs = [chosen_ref] if chosen_ref else []
        if best_overlap >= 2 or (
            best_overlap >= 1 and best_sk_status in (SkillState.STATUS_ABOVE_TARGET, SkillState.STATUS_MEETS_TARGET)
        ):
            green_home.append(
                {
                    "requirement": req_text,
                    "evidence": chosen_ref,
                    "evidence_refs": refs,
                    "reason": "[离线词法降级] 已有直接项目或达标技能证据覆盖。",
                }
            )
        elif best_overlap >= 1 or (
            sk_overlap >= 1
            and best_sk_status
            in (SkillState.STATUS_MEETS_TARGET, SkillState.STATUS_NEEDS_VALIDATION, SkillState.STATUS_BELOW_TARGET)
        ):
            yellow_defense.append(
                {
                    "requirement": req_text,
                    "evidence": chosen_ref,
                    "evidence_refs": refs,
                    "reason": "[离线词法降级] 有初步邻近覆盖，需补深机制或量化边界。",
                }
            )
        else:
            red_danger.append(
                {
                    "requirement": req_text,
                    "evidence": "",
                    "evidence_refs": [],
                    "reason": "[离线词法降级] 当前缺少直接项目证据与独立测评支撑。",
                }
            )
    return green_home, yellow_defense, red_danger


async def build_jd_battleground_card(
    session: AsyncSession,
    workspace_id: int,
    *,
    jd_id: int | None = None,
    duration_minutes: int = 30,
    llm_adapter: Any = None,
    llm_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Semantically classify active JD requirements against Twin evidence into 🟢/🟡/🔴 zones via structured LLM."""
    dur = duration_minutes if duration_minutes in (15, 30, 45) else 30
    stmt = select(JdSource).where(JdSource.workspace_id == workspace_id)
    if jd_id is not None:
        stmt = stmt.where(JdSource.id == jd_id)
    else:
        stmt = stmt.where(JdSource.status == "active").order_by(JdSource.id.desc())
    jd = await session.scalar(stmt.limit(1))
    if jd is None:
        raise ValueError(f"No JD found in workspace {workspace_id}")

    reqs = _extract_jd_requirements(jd)
    cards = list((await session.scalars(select(ProjectCard).where(ProjectCard.workspace_id == workspace_id).limit(8))).all())
    mems = list(
        (
            await session.scalars(
                select(MemoryItem)
                .where(MemoryItem.workspace_id == workspace_id, MemoryItem.status == MemoryItem.STATUS_ACTIVE)
                .limit(40)
            )
        ).all()
    )
    skill_rows = list(
        (
            await session.execute(
                select(Skill.name, SkillState.status, SkillState.estimated_level)
                .join(Skill, Skill.id == SkillState.skill_id)
                .where(SkillState.workspace_id == workspace_id)
            )
        ).all()
    )

    catalog, evidence_blobs, skill_blobs = _collect_battleground_evidence(cards, mems, skill_rows)
    valid_refs = set(catalog.keys())

    resolved_llm = await resolve_workspace_llm_adapter(
        session, workspace_id, llm_adapter=llm_adapter, llm_config=llm_config
    )
    base_card = {
        "card_type": "jd_battleground_card",
        "jd_id": jd.id,
        "jd_title": jd.title,
        "company": jd.company or "",
        "duration_minutes": dur,
        "allowed_evidence_refs": sorted(valid_refs),
        "start_mock_action": {"workflow": "voice_mock", "action": "start", "duration_minutes": dur, "jd_id": jd.id},
    }

    if not resolved_llm.active or resolved_llm.adapter is None or not reqs:
        green, yellow, red = _degraded_partition(reqs, evidence_blobs, skill_blobs)
        prov = build_generation_provenance(
            active=False, degraded_reason=resolved_llm.degraded_reason or "NO_ACTIVE_LLM_CREDENTIALS"
        )
        return {**base_card, "green_home": green, "yellow_defense": yellow, "red_danger": red, **prov}

    prompt_payload = {
        "jd_title": jd.title,
        "company": jd.company or "",
        "requirements": [
            {"requirement_index": idx, "requirement": r_txt, "topic_hint": t_hint}
            for idx, (r_txt, t_hint) in enumerate(reqs)
        ],
        "candidate_evidence_catalog": [
            {"ref": ref, "fact": fact} for ref, fact in list(catalog.items())[:40]
        ],
    }
    sys_prompt = (
        "你是资深技术面试战况研判教练。请将目标岗位 JD 的每条要求（requirements）与候选人真实证据目录（candidate_evidence_catalog）做深度语义对齐，划分为三区：\n"
        "- green_home（主场优势）：候选人在真实项目或达标技能中有直接、扎实的工程落地实证。defense_talking_point 给出结合该项目具体组件与指标的主动亮剑打法。\n"
        "- yellow_defense（防守转化）：候选人有邻近机制或局部经验，但尚未完全覆盖 JD 要求的规模或技术栈。defense_talking_point 给出如何用现有项目机制桥接并诚实收口的防御口径。\n"
        "- red_danger（高危盲区）：候选人当前无直接项目证据或独立验证支撑。cited_evidence_refs 置为空数组 []，defense_talking_point 给出坦诚边界与原理级应对策略。\n"
        "铁律：\n"
        "1. 必须覆盖所有 requirement_index，严禁遗漏。\n"
        "2. cited_evidence_refs 只能精确填写 candidate_evidence_catalog 中存在的 ref 字符串，严禁自造引用！\n"
        "3. defense_talking_point 必须紧扣候选人具体项目机制与该 JD 条目的真实关系，严禁写“已有扎实项目与能力证据”这类空话模板！\n"
        "4. 只输出严格符合 Schema 的 JSON 对象。"
    )
    res = await resolved_llm.adapter.complete_structured(
        prompt_messages(sys_prompt, json.dumps(prompt_payload, ensure_ascii=False, indent=2)),
        _JdBattlegroundEnvelope,
        repair_shots=1,
        max_tokens=3072,
        span_name="study:jd_battleground",
        session=session,
    )
    tokens = extract_usage_total_tokens(getattr(res, "usage", None))
    if not res.ok or res.parsed is None or not tokens:
        green, yellow, red = _degraded_partition(reqs, evidence_blobs, skill_blobs)
        prov = build_generation_provenance(
            active=False,
            model_id=resolved_llm.model_id,
            degraded_reason="LLM_USAGE_UNAVAILABLE" if res.ok and res.parsed else "LLM_UPSTREAM_UNAVAILABLE",
        )
        prov["tokens_used"] = tokens
        return {**base_card, "green_home": green, "yellow_defense": yellow, "red_danger": red, **prov}

    by_idx = {c.requirement_index: c for c in res.parsed.classifications}
    green_home: list[dict[str, Any]] = []
    yellow_defense: list[dict[str, Any]] = []
    red_danger: list[dict[str, Any]] = []

    for idx, (req_text, topic_hint) in enumerate(reqs):
        draft = by_idx.get(idx)
        if draft is None:
            g_fb, y_fb, r_fb = _degraded_partition([(req_text, topic_hint)], evidence_blobs, skill_blobs)
            green_home.extend(g_fb)
            yellow_defense.extend(y_fb)
            red_danger.extend(r_fb)
            continue

        grounded_refs = [r for r in dict.fromkeys(str(x).strip() for x in draft.cited_evidence_refs) if r in valid_refs]
        zone = draft.zone
        if zone == "green_home" and not grounded_refs:
            zone = "yellow_defense" if valid_refs else "red_danger"
        if zone == "red_danger":
            ev_display = ""
            grounded_refs = []
        else:
            ref_tag = grounded_refs[0] if grounded_refs else ""
            summary_txt = draft.evidence_summary.strip()
            ev_display = (f"{ref_tag} · {summary_txt}" if (ref_tag and summary_txt) else (ref_tag or summary_txt))[:240]

        entry = {
            "requirement": req_text,
            "evidence": ev_display,
            "evidence_refs": grounded_refs,
            "reason": draft.defense_talking_point.strip()[:240],
        }
        if zone == "green_home":
            green_home.append(entry)
        elif zone == "yellow_defense":
            yellow_defense.append(entry)
        else:
            red_danger.append(entry)

    prov = build_generation_provenance(active=True, tokens_used=tokens, model_id=resolved_llm.model_id)
    return {
        **base_card,
        "green_home": green_home,
        "yellow_defense": yellow_defense,
        "red_danger": red_danger,
        **prov,
    }


__all__ = ["build_jd_battleground_card"]
