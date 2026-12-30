"""Voice mock `report` (T0) and `retest_batch` (T1 practice-only / fail-closed) workflow actions."""
from __future__ import annotations

from datetime import date, timedelta
import hashlib
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.search_links import build_voice_mock_report_url, parse_positive_int
from app.domains.bank.taxonomy import ensure_workspace_skills
from app.domains.study import voice_mock_workflow as _vmw
from app.models import Exam, LearningTask, StudySession, Workspace


async def _find_voice_mock_session_and_exam(
    session: AsyncSession,
    workspace_id: int,
    session_id: int | None,
    *,
    for_update: bool = False,
) -> tuple[StudySession, Exam] | None:
    if session_id is not None:
        stmt = select(StudySession).where(
            StudySession.id == int(session_id),
            StudySession.workspace_id == workspace_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        sess_row = await session.scalar(stmt)
        if sess_row is None:
            return None
        vm = (sess_row.context or {}).get("voice_mock") or {}
        exam_id = parse_positive_int(vm.get("exam_id"))
        if exam_id is None:
            return None
        exam_row = await session.get(Exam, exam_id)
        if exam_row is None or exam_row.workspace_id != workspace_id:
            return None
        return sess_row, exam_row

    candidates = (
        await session.scalars(
            select(StudySession)
            .where(
                StudySession.workspace_id == workspace_id,
                StudySession.context["voice_mock"]["exam_id"].is_not(None),
            )
            .order_by(StudySession.id.desc())
            .limit(12)
        )
    ).all()
    if not candidates:
        return None
    picked = next(
        (
            s
            for s in candidates
            if ((s.context or {}).get("voice_mock") or {}).get("status") == Exam.STATUS_COMPLETED
        ),
        candidates[0],
    )
    if for_update:
        locked = await session.scalar(
            select(StudySession)
            .where(StudySession.id == picked.id, StudySession.workspace_id == workspace_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked is None:
            return None
        picked = locked
    vm = (picked.context or {}).get("voice_mock") or {}
    exam_id = parse_positive_int(vm.get("exam_id"))
    if exam_id is None:
        return None
    exam_row = await session.get(Exam, exam_id)
    if exam_row is None or exam_row.workspace_id != workspace_id:
        return None
    return picked, exam_row


async def voice_mock_report_wf(
    session: AsyncSession,
    ctx: Any,
    params: Any = None,
) -> dict[str, Any]:
    """Read the full battle report for a specific or the most recent voice mock session."""
    args = params if isinstance(params, _vmw.VoiceMockActionArgs) else _vmw.VoiceMockActionArgs.model_validate(params or {})
    ws_id = int(ctx.workspace_id)
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        return {"ok": False, "status": "error", "error_code": "WORKSPACE_NOT_FOUND", "message": "工作区不存在。"}
    found = await _find_voice_mock_session_and_exam(session, ws_id, args.session_id)
    if found is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "VOICE_MOCK_NOT_FOUND",
            "message": "当前工作区暂无可用的语音模拟面试记录。",
            "ui_navigate": "/voice",
        }
    sess_row, exam_row = found
    vm = (sess_row.context or {}).get("voice_mock") or {}
    report = await _vmw.build_voice_mock_battle_report(session, ws, sess_row, exam_row)
    url = build_voice_mock_report_url(sess_row.id)
    return {
        "ok": True,
        "session_id": int(sess_row.id),
        "exam_id": int(exam_row.id),
        "title": exam_row.title,
        "mock_status": str(vm.get("status") or ""),
        "battle_report": report,
        "url": url,
        "twin_url": "/twin",
        "ui_navigate": "/twin",
    }


async def voice_mock_retest_batch_wf(
    session: AsyncSession,
    ctx: Any,
    params: Any = None,
) -> dict[str, Any]:
    """Create idempotent practice drill tasks from a real-LLM voice mock report.

    Preserves the evidence boundary: unscored/degraded/PRACTICE sessions fail closed
    without creating formal RETEST tasks or fake Evidence.
    """
    args = params if isinstance(params, _vmw.VoiceMockActionArgs) else _vmw.VoiceMockActionArgs.model_validate(params or {})
    ws_id = int(ctx.workspace_id)
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        return {"ok": False, "status": "error", "error_code": "WORKSPACE_NOT_FOUND", "message": "工作区不存在。"}
    found = await _find_voice_mock_session_and_exam(session, ws_id, args.session_id, for_update=True)
    if found is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "VOICE_MOCK_NOT_FOUND",
            "message": "当前工作区暂无可用的语音模拟面试记录。",
            "ui_navigate": "/voice",
        }
    sess_row, exam_row = found
    report = await _vmw.build_voice_mock_battle_report(session, ws, sess_row, exam_row)
    is_llm = report.get("generation_mode") == "llm" and not bool(report.get("degraded"))
    if not is_llm or report.get("assessment_mode") == "PRACTICE":
        return {
            "ok": False,
            "status": "error",
            "error_code": "VOICE_MOCK_FORMAL_RETEST_FROZEN",
            "session_id": int(sess_row.id),
            "exam_id": int(exam_row.id),
            "message": (
                "本场语音模拟为练习模式或尚未完成真实 LLM 评估，未发布正式独立评分，"
                "按证据边界暂不能生成正式复测计划。可基于要点创建普通练习任务，或前往 /exam 发起正式测评。"
            ),
            "ui_navigate": "/exam",
            "suggestions": ["使用 plan_task.create 创建针对性练习任务", "/exam"],
        }

    weak_skills = [
        sa
        for sa in (report.get("skill_assessments") or [])
        if isinstance(sa, dict) and str(sa.get("verdict") or "").upper() in ("WEAK", "PARTIAL")
    ]
    if not weak_skills:
        return {
            "ok": False,
            "status": "error",
            "error_code": "NO_VOICE_MOCK_GAPS",
            "session_id": int(sess_row.id),
            "exam_id": int(exam_row.id),
            "message": "本场语音模拟报告未检出薄弱技能项，无需批量生成定向练习任务。",
        }

    ws_skills = await ensure_workspace_skills(session, ws)
    skill_by_key = {r.key: r for r in ws_skills}
    created_ids: list[int] = []
    reused_ids: list[int] = []
    due = date.today() + timedelta(days=1)

    for sa in weak_skills[:5]:
        skey = str(sa.get("skill_key") or "").strip()
        sname = str(sa.get("skill_name") or skey or "薄弱项").strip()
        gaps = [str(g).strip() for g in (sa.get("gaps") or []) if str(g).strip()]
        raw_suffix = skey or sname
        prefix = f"vm_drill:{sess_row.id}:"
        if len(prefix) + len(raw_suffix) <= 64:
            why_ref = f"{prefix}{raw_suffix}"
        else:
            digest = hashlib.sha256(raw_suffix.encode("utf-8")).hexdigest()[:12]
            head_budget = max(0, 64 - len(prefix) - 13)
            why_ref = f"{prefix}{raw_suffix[:head_budget]}:{digest}" if head_budget > 0 else f"{prefix}{digest}"[:64]
        existing = await session.scalar(
            select(LearningTask).where(
                LearningTask.workspace_id == ws_id,
                LearningTask.source_exam_id == exam_row.id,
                LearningTask.why_ref == why_ref,
            )
        )
        if existing is not None:
            reused_ids.append(int(existing.id))
            continue
        sk = skill_by_key.get(skey)
        task = LearningTask(
            workspace_id=ws_id,
            skill_id=sk.skill_id if sk else None,
            title=f"语音复盘巩固：{sname}"[:140],
            kind=LearningTask.KIND_PRACTICE,
            why=("；".join(gaps[:2]) or "来自语音模拟面试报告中标记的薄弱项。")[:400],
            why_ref=why_ref,
            source_exam_id=exam_row.id,
            gap_type="voice_mock_retest_practice",
            content={
                "source": "voice_mock_retest_batch",
                "formal_retest": False,
                "session_id": int(sess_row.id),
                "exam_id": int(exam_row.id),
                "skill_key": skey,
            },
            est_minutes=20,
            acceptance="能用 90 秒讲清核心机制、真实量化依据与边界取舍。",
            due_date=due,
            status=LearningTask.STATUS_PENDING,
        )
        session.add(task)
        await session.flush()
        created_ids.append(int(task.id))

    return {
        "ok": True,
        "session_id": int(sess_row.id),
        "exam_id": int(exam_row.id),
        "formal_retest": False,
        "assessment_mode": "PRACTICE",
        "created_task_ids": created_ids,
        "reused_task_ids": reused_ids,
        "target_ref": f"voice_mock:{sess_row.id}",
        "before": {"created_task_ids": created_ids},
        "after": {"created_task_ids": created_ids, "reused_task_ids": reused_ids},
        "undo_supported": bool(created_ids),
        "url": "/twin",
        "summary": f"已基于语音模拟报告创建 {len(created_ids)} 条巩固练习任务（复用 {len(reused_ids)} 条；未伪造正式独立复测证据）。",
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_voice_mock_retest_batch_wf(
    session: AsyncSession,
    ctx: Any,
    before: dict[str, Any],
) -> dict[str, Any]:
    ws_id = int(ctx.workspace_id)
    ids = [int(i) for i in (before.get("created_task_ids") or []) if i]
    if ids:
        await session.execute(
            delete(LearningTask).where(
                LearningTask.workspace_id == ws_id,
                LearningTask.id.in_(ids),
                LearningTask.status == LearningTask.STATUS_PENDING,
            )
        )
        await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


__all__ = [
    "undo_voice_mock_retest_batch_wf",
    "voice_mock_report_wf",
    "voice_mock_retest_batch_wf",
]
