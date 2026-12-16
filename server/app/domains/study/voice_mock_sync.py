"""Atomic, idempotent 6-way sync from a real-LLM Voice Mock report into the Agent brain."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.bank.taxonomy import ensure_workspace_skills
from app.domains.learning.delivery_habits import record_habit_turn_observation
from app.domains.learning.knowledge_links import link_entities
from app.domains.learning.memory import invalidate_memory_dependents
from app.domains.study.voice_mock_grounding import VoiceGroundingBundle
from app.models import (
    Evidence,
    Exam,
    LearningTask,
    MemoryItem,
    StudySession,
    Workspace,
)

_log = logging.getLogger(__name__)

VOICE_EVIDENCE_KIND = "VOICE_MOCK_ASSESSMENT"
VOICE_MEMORY_SOURCE = "voice_mock_report"


async def _upsert_memory_by_slot(
    session: AsyncSession,
    workspace_id: int,
    *,
    slot_key: str,
    mtype: str,
    content: str,
    importance: float,
    source_ref: str,
    meta: dict[str, Any],
) -> MemoryItem:
    now = datetime.now(timezone.utc)
    clean_slot = slot_key[:64]
    existing = await session.scalar(
        select(MemoryItem).where(
            MemoryItem.workspace_id == workspace_id,
            MemoryItem.slot_key == clean_slot,
            MemoryItem.status != MemoryItem.STATUS_DISMISSED,
        )
    )
    if existing is not None:
        existing.mtype = mtype
        existing.content = content[:1800]
        existing.tier = MemoryItem.TIER_LONG_TERM
        existing.importance = max(0.4, min(1.0, float(importance)))
        existing.source = VOICE_MEMORY_SOURCE
        existing.source_ref = source_ref
        existing.status = MemoryItem.STATUS_ACTIVE
        existing.freshness = "CURRENT"
        existing.meta = {**(existing.meta if isinstance(existing.meta, dict) else {}), **meta}
        existing.mention_count = int(existing.mention_count or 1) + 1
        existing.revision = int(existing.revision or 1) + 1
        existing.updated_at = now
        await session.flush()
        return existing

    row = MemoryItem(
        workspace_id=workspace_id,
        mtype=mtype,
        content=content[:1800],
        tier=MemoryItem.TIER_LONG_TERM,
        slot_key=clean_slot,
        importance=max(0.4, min(1.0, float(importance))),
        source=VOICE_MEMORY_SOURCE,
        source_ref=source_ref,
        status=MemoryItem.STATUS_ACTIVE,
        meta=meta,
        confirmed_at=now,
        freshness="CURRENT",
    )
    session.add(row)
    await session.flush()
    return row


async def _upsert_voice_evidence(
    session: AsyncSession,
    workspace_id: int,
    *,
    exam_id: int,
    session_id: int,
    skill_id: int,
    skill_key: str,
    skill_name: str,
    observed_level: float,
    verdict: str,
    gaps: list[str],
    strengths: list[str],
    evidence_quote: str,
) -> Evidence:
    now = datetime.now(timezone.utc)
    short_code = f"VM-{exam_id}-{skill_id}"[:32]
    support = round(max(-1.0, min(1.0, (float(observed_level) - 2.5) / 2.5)), 2)
    title = f"真人语音面诊断 · {skill_name} ({observed_level:.1f}/5.0)"
    detail = "；".join(gaps[:3]) if gaps else ("；".join(strengths[:2]) if strengths else evidence_quote)
    meta = {
        "assessment_mode": "VOICE_MOCK",
        "generation_mode": "llm",
        "independent": False,
        "exam_id": exam_id,
        "session_id": session_id,
        "skill_key": skill_key,
        "skill_name": skill_name,
        "observed_level": round(float(observed_level), 2),
        "verdict": verdict,
        "gaps": gaps[:4],
        "strengths": strengths[:3],
        "evidence_quote": evidence_quote[:180],
    }
    existing = await session.scalar(
        select(Evidence).where(
            Evidence.workspace_id == workspace_id,
            Evidence.short_code == short_code,
        )
    )
    if existing is not None:
        existing.title = title
        existing.detail = detail[:500]
        existing.support = support
        existing.meta = meta
        existing.occurred_at = now
        await session.flush()
        return existing

    ev = Evidence(
        short_code=short_code,
        workspace_id=workspace_id,
        skill_id=skill_id,
        kind=VOICE_EVIDENCE_KIND,
        title=title,
        detail=detail[:500],
        grade="MEDIUM",
        support=support,
        source_ref=f"voice_mock:{session_id}:exam:{exam_id}",
        meta=meta,
        occurred_at=now,
    )
    session.add(ev)
    await session.flush()
    return ev


async def _upsert_voice_learning_task(
    session: AsyncSession,
    workspace_id: int,
    *,
    exam_id: int,
    session_id: int,
    skill_id: int | None,
    evidence_id: int | None,
    plan_item: dict[str, Any],
    rag_doc_ids: list[int],
) -> LearningTask:
    title = str(plan_item.get("title") or "语音面短板专项演练")[:140]
    why = str(plan_item.get("why") or "来自最近一次真人语音模拟面试暴露的薄弱项。")[:400]
    why_ref = f"voice_mock:{session_id}:p{plan_item.get('priority', 1)}"[:64]
    existing = await session.scalar(
        select(LearningTask).where(
            LearningTask.workspace_id == workspace_id,
            LearningTask.source_exam_id == exam_id,
            LearningTask.why_ref == why_ref,
        )
    )
    content = {
        "source": "voice_mock_report",
        "session_id": session_id,
        "exam_id": exam_id,
        "action_type": plan_item.get("action_type") or "chat_drill",
        "suggested_chat_prompt": plan_item.get("suggested_chat_prompt") or "",
        "linked_doc_titles": list(plan_item.get("linked_doc_titles") or [])[:3],
        "rag_doc_ids": rag_doc_ids[:3],
    }
    if existing is not None:
        existing.title = title
        existing.why = why
        existing.skill_id = skill_id
        existing.source_evidence_id = evidence_id
        existing.content = content
        await session.flush()
        return existing

    task = LearningTask(
        workspace_id=workspace_id,
        skill_id=skill_id,
        title=title,
        kind=LearningTask.KIND_PRACTICE,
        why=why,
        why_ref=why_ref,
        source_exam_id=exam_id,
        source_evidence_id=evidence_id,
        gap_type="voice_mock_gap",
        content=content,
        est_minutes=20,
        acceptance="能脱离提词器在 90 秒内讲清核心原理、真实量化数据与边界取舍，并通过 Agent 追问验证。",
        due_date=date.today() + timedelta(days=1),
        status=LearningTask.STATUS_PENDING,
    )
    session.add(task)
    await session.flush()
    return task


async def sync_voice_mock_to_agent(
    session: AsyncSession,
    ws: Workspace,
    sess_row: StudySession,
    exam_row: Exam,
    report: dict[str, Any],
    *,
    grounding: VoiceGroundingBundle,
    rag_matches: list[dict[str, Any]],
) -> dict[str, Any]:
    """Synchronize a real-LLM voice mock report into Evidence, Memory, KnowledgeLink, Habits & Tasks."""
    if report.get("generation_mode") != "llm" or int(report.get("valid_answer_count") or 0) <= 0:
        return {
            "synced": False,
            "reason": str(report.get("degraded_reason") or "not_llm_evaluated"),
            "memories_synced": 0,
            "skills_evaluated": 0,
            "rag_docs_linked": 0,
            "projects_linked": 0,
            "tasks_created": 0,
            "habits_recorded": 0,
        }

    ws_skills = await ensure_workspace_skills(session, ws)
    skill_by_key = {r.key: r for r in ws_skills}
    skill_by_name = {r.name.lower(): r for r in ws_skills}
    project_by_name = {str(p.get("name") or "").lower(): int(p["id"]) for p in grounding.projects if p.get("id")}
    rag_doc_ids = [int(m["doc_id"]) for m in rag_matches if str(m.get("doc_id") or "").isdigit()]
    project_ids = [int(p["id"]) for p in grounding.projects if p.get("id")]
    source_ref = f"voice_mock:{sess_row.id}:exam:{exam_row.id}"

    evidence_by_skill_key: dict[str, int] = {}
    synced_memory_ids: list[int] = []
    linked_rag_ids: set[int] = set()
    linked_project_ids: set[int] = set()
    skills_evaluated = 0
    habits_recorded = 0
    tasks_created = 0

    # 1. Per-skill VOICE_MOCK_ASSESSMENT evidence + MemoryItems + KnowledgeLinks
    for sa in report.get("skill_assessments") or []:
        raw_key = str(sa.get("skill_key") or "").strip()
        raw_name = str(sa.get("skill_name") or raw_key).strip()
        sk = skill_by_key.get(raw_key) or skill_by_name.get(raw_name.lower())
        obs_lvl = float(sa.get("observed_level") or 2.5)
        verdict = str(sa.get("verdict") or "PARTIAL")
        gaps = [str(g).strip() for g in (sa.get("gaps") or []) if str(g).strip()]
        strengths = [str(s).strip() for s in (sa.get("strengths") or []) if str(s).strip()]
        quote = str(sa.get("evidence_quote") or "").strip()
        skills_evaluated += 1

        ev_id: int | None = None
        if sk is not None:
            ev = await _upsert_voice_evidence(
                session,
                ws.id,
                exam_id=exam_row.id,
                session_id=sess_row.id,
                skill_id=sk.skill_id,
                skill_key=sk.key,
                skill_name=sk.name,
                observed_level=obs_lvl,
                verdict=verdict,
                gaps=gaps,
                strengths=strengths,
                evidence_quote=quote,
            )
            ev_id = ev.id
            evidence_by_skill_key[sk.key] = ev.id

        is_gap = verdict in ("WEAK", "PARTIAL") or bool(gaps)
        slot = f"voice_{'gap' if is_gap else 'strength'}:{sk.key if sk else raw_key}"
        mtype = "KnowledgeGapSignal" if is_gap else "LearningObservation"
        summary_bits = "；".join(gaps[:2]) if is_gap and gaps else ("；".join(strengths[:2]) if strengths else f"观测水平 {obs_lvl:.1f}/5.0")
        content = (
            f"语音模拟{'短板' if is_gap else '亮点'}[{sk.name if sk else raw_name} {obs_lvl:.1f}/5.0]：{summary_bits}"
        )
        mem = await _upsert_memory_by_slot(
            session,
            ws.id,
            slot_key=slot,
            mtype=mtype,
            content=content,
            importance=0.92 if verdict == "WEAK" else 0.84,
            source_ref=source_ref,
            meta={
                "provenance": VOICE_MEMORY_SOURCE,
                "exam_id": exam_row.id,
                "session_id": sess_row.id,
                "skill_id": sk.skill_id if sk else None,
                "skill_key": sk.key if sk else raw_key,
                "skill_name": sk.name if sk else raw_name,
                "observed_level": round(obs_lvl, 2),
                "verdict": verdict,
                "gaps": gaps[:3],
                "rag_doc_ids": rag_doc_ids[:3],
                "project_ids": project_ids[:2],
            },
        )
        synced_memory_ids.append(mem.id)

        if sk is not None:
            await link_entities(
                session, ws.id, "memory", mem.id, "skill", sk.skill_id, "tests_skill",
                provenance=VOICE_MEMORY_SOURCE, confidence=0.9,
                meta={"summary": f"{sk.name} ({obs_lvl:.1f}/5.0)", "exam_id": exam_row.id},
            )
        for did in rag_doc_ids[:3]:
            await link_entities(
                session, ws.id, "memory", mem.id, "knowledge_doc", did, "derived_from",
                provenance=VOICE_MEMORY_SOURCE, confidence=0.85,
                meta={"exam_id": exam_row.id},
            )
            linked_rag_ids.add(did)
        for pid in project_ids[:2]:
            await link_entities(
                session, ws.id, "memory", mem.id, "project", pid, "about_project",
                provenance=VOICE_MEMORY_SOURCE, confidence=0.85,
                meta={"exam_id": exam_row.id},
            )
            linked_project_ids.add(pid)

    # 2. Overall voice readiness memory + extra LLM memory signals (e.g. ProjectIssue)
    overall_score = report.get("overall_score")
    readiness = str(report.get("readiness_level") or "")
    exec_sum = str(report.get("executive_summary") or "").strip()
    readiness_mem = await _upsert_memory_by_slot(
        session,
        ws.id,
        slot_key="voice_readiness:latest",
        mtype="LearningObservation",
        content=f"最近一次真人语音面综合得分 {overall_score}/100：{exec_sum[:220]}",
        importance=0.94,
        source_ref=source_ref,
        meta={
            "provenance": VOICE_MEMORY_SOURCE,
            "exam_id": exam_row.id,
            "session_id": sess_row.id,
            "overall_score": overall_score,
            "readiness_level": readiness,
            "rag_doc_ids": rag_doc_ids[:3],
            "project_ids": project_ids[:2],
        },
    )
    synced_memory_ids.append(readiness_mem.id)

    for idx, sig in enumerate((report.get("memory_signals") or [])[:4], start=1):
        sig_mtype = str(sig.get("mtype") or "LearningObservation")
        sig_content = str(sig.get("content") or "").strip()
        if not sig_content:
            continue
        sig_skey = str(sig.get("skill_key") or "").strip()
        sig_pname = str(sig.get("project_name") or "").strip()
        pid = project_by_name.get(sig_pname.lower()) if sig_pname else (project_ids[0] if sig_mtype == "ProjectIssue" and project_ids else None)
        slot = (
            f"voice_proj:{pid}:{idx}"
            if sig_mtype == "ProjectIssue" and pid
            else f"voice_sig:{exam_row.id}:{idx}"
        )
        mem = await _upsert_memory_by_slot(
            session,
            ws.id,
            slot_key=slot,
            mtype=sig_mtype,
            content=sig_content,
            importance=float(sig.get("importance") or 0.86),
            source_ref=source_ref,
            meta={
                "provenance": VOICE_MEMORY_SOURCE,
                "exam_id": exam_row.id,
                "session_id": sess_row.id,
                "skill_key": sig_skey or None,
                "project_id": pid,
            },
        )
        synced_memory_ids.append(mem.id)
        if pid is not None:
            await link_entities(
                session, ws.id, "memory", mem.id, "project", pid, "about_project",
                provenance=VOICE_MEMORY_SOURCE, confidence=0.88, meta={"exam_id": exam_row.id},
            )
            linked_project_ids.add(pid)
        if sig_skey and sig_skey in skill_by_key:
            await link_entities(
                session, ws.id, "memory", mem.id, "skill", skill_by_key[sig_skey].skill_id, "tests_skill",
                provenance=VOICE_MEMORY_SOURCE, confidence=0.85, meta={"exam_id": exam_row.id},
            )

    # 3. Link missed calibration questions to readiness memory
    for cal in report.get("calibration_results") or []:
        qid = cal.get("question_id")
        if isinstance(qid, int) and qid > 0:
            await link_entities(
                session, ws.id, "memory", readiness_mem.id, "question", qid, "asked_in",
                provenance=VOICE_MEMORY_SOURCE, confidence=0.9, meta={"exam_id": exam_row.id},
            )

    # 4. Sync verified delivery habits detected during turns
    vm = (sess_row.context or {}).get("voice_mock") or {}
    pack_id = str(vm.get("pack_id") or "ai-engineering")
    for hit in (report.get("habit_hits") or [])[:4]:
        hid = str(hit.get("habit_id") or "").strip()
        quote = str(hit.get("quote") or "").strip()
        if not hid or not quote:
            continue
        try:
            recorded = await record_habit_turn_observation(
                session, ws.id, habit_id=hid, session_id=sess_row.id,
                scenario="voice_mock", hit=True, user_quote=quote, pack_id=pack_id,
            )
            if recorded is not None:
                habits_recorded += 1
        except Exception as exc:
            _log.debug("voice_mock habit sync skipped for %s (%s)", hid, type(exc).__name__)

    # 5. Upsert top 3 targeted coaching tasks into LearningTask queue
    for plan_item in (report.get("coaching_plan") or [])[:3]:
        skey = str(plan_item.get("skill_key") or "").strip()
        sk = skill_by_key.get(skey)
        await _upsert_voice_learning_task(
            session,
            ws.id,
            exam_id=exam_row.id,
            session_id=sess_row.id,
            skill_id=sk.skill_id if sk else None,
            evidence_id=evidence_by_skill_key.get(sk.key) if sk else None,
            plan_item=plan_item,
            rag_doc_ids=rag_doc_ids,
        )
        tasks_created += 1

    # 6. Invalidate dependent memory caches so next ProfileCard / Agent turn reflects immediately
    try:
        await invalidate_memory_dependents(session, ws.id)
    except Exception:
        pass

    return {
        "synced": True,
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "memories_synced": len(synced_memory_ids),
        "memory_ids": synced_memory_ids[:10],
        "skills_evaluated": skills_evaluated,
        "rag_docs_linked": len(linked_rag_ids),
        "projects_linked": len(linked_project_ids),
        "tasks_created": tasks_created,
        "habits_recorded": habits_recorded,
    }
