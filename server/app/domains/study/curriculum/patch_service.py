"""On-demand exam-gap patching for Curriculum StudyNotes (explicit user trigger only, never auto-burned)."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai.packs import resolve_pack_id_for_workspace
from app.domains.assessment.exams.note_mastery import (
    build_note_mastery_loop_summary,
    extract_exam_gap_items,
)
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.study.curriculum.author_service import create_author_task
from app.models import Workspace
from app.models.exam import Exam, ExamQuestion
from app.models.study_notes import StudyNote, StudyNoteVersion


def _phase_label(phase: str | None) -> str:
    if phase == "pre":
        return "学前基线测"
    if phase == "post":
        return "陌生域迁移后测"
    return "闭卷考核"


def _compose_patch_instructions(
    *,
    note_title: str,
    content_format: str,
    exam_id: int,
    exam_phase: str | None,
    exam_score: float | None,
    hake_gain: float | None,
    zero_rubric_holes: int,
    gaps: list[dict[str, Any]],
    extra_instructions: str = "",
    is_consulting: bool = False,
) -> str:
    score_txt = f"{exam_score:.1f}%" if isinstance(exam_score, (int, float)) else "未出分"
    hake_txt = f"{hake_gain * 100:.1f}%" if isinstance(hake_gain, (int, float)) else "待对比"
    if is_consulting:
        fmt_hint = (
            "请严格按管理咨询商业精讲（case-tutor）可交互 HTML 规范增量补洞（零软件/代码术语、零 border-left 左色条、零 Emoji、保留原有未漂移章节与卡片 external_card_key），"
            "针对下方每一处失分洞补强对应的行业指标卡、财务/估值敏感性沙盘或 30 秒金字塔高管口述骨架。"
            if content_format == "html_explorable"
            else "请增量修订本讲商业精讲正文与卡片（零代码术语，保留未漂移章节与原 external_card_key），针对下方每一处失分洞补强 MECE/北极星公式、定量校验与风险缓释方案。"
        )
    else:
        fmt_hint = (
            "请严格按 tech-tutor v3 可交互 HTML 规范增量补洞（零源码主视图、零 border-left 左色条、零 Emoji、保留原有未漂移章节与卡片 external_card_key），"
            "针对下方每一处失分洞补强对应的交互踩坑开关/排障层或 30 秒四块口述骨架。"
            if content_format == "html_explorable"
            else "请增量修订本讲精讲正文与卡片（保留未漂移章节与原 external_card_key），针对下方每一处失分洞补强机制辨析、边界公式与可观测防复发护栏。"
        )
    lines = [
        f"【按考试失分按需补洞】目标讲义：《{note_title}》",
        f"触发依据：{_phase_label(exam_phase)}（Exam #{exam_id}，得分 {score_txt}，Hake 增益 {hake_txt}，0 分漏块 {zero_rubric_holes} 处）。",
        fmt_hint,
        "",
        "必须补齐的精确失分清单：",
    ]
    for idx, g in enumerate(gaps[:6], start=1):
        parts: list[str] = []
        if g.get("zero_criteria"):
            parts.append("0分漏块: " + " / ".join(g["zero_criteria"][:3]))
        if g.get("missed_points"):
            parts.append("遗漏要点: " + " / ".join(g["missed_points"][:4]))
        if g.get("critical_errors"):
            parts.append("致命误区: " + " / ".join(g["critical_errors"][:3]))
        if not parts and g.get("advice"):
            parts.append(str(g["advice"])[:180])
        detail = "；".join(parts) if parts else f"判定 {g.get('verdict')} ({g.get('points')}/{g.get('max_points')})"
        lines.append(f"{idx}. Q{g['order_no']}《{str(g.get('question_title') or '')[:90]}》— {detail}")

    extra = (extra_instructions or "").strip()
    if extra:
        lines.extend(["", f"补充要求：{extra[:1000]}"])
    return "\n".join(lines)[:3800]


async def build_exam_gap_patch_plan(
    db: AsyncSession,
    workspace_id: int,
    note_id: int,
    *,
    exam_id: int | None = None,
    extra_instructions: str = "",
) -> dict[str, Any]:
    """Build a read-only, zero-cost patch preview & recommended runner from the note's exam gaps."""
    note = await db.scalar(
        select(StudyNote).where(StudyNote.id == int(note_id), StudyNote.workspace_id == workspace_id)
    )
    if note is None:
        raise HTTPException(404, "未找到关联的课程讲义或无权访问。")
    if note.kind != "curriculum":
        raise HTTPException(422, "仅课程精讲支持按考试失分触发增量打补丁。")

    ver = await db.get(StudyNoteVersion, note.current_version_id) if note.current_version_id else None
    content_format = (getattr(ver, "content_format", "markdown") or "markdown") if ver else "markdown"
    summary = await build_note_mastery_loop_summary(db, workspace_id, note.id)

    target_exam_id: int
    target_phase: str | None
    target_score: float | None
    gaps: list[dict[str, Any]]
    zero_holes: int

    if exam_id is not None:
        exam = await db.scalar(
            select(Exam)
            .where(
                Exam.id == int(exam_id),
                Exam.workspace_id == workspace_id,
                Exam.source_note_id == note.id,
                Exam.kind != "practice",
            )
            .options(
                selectinload(Exam.questions).selectinload(ExamQuestion.answer),
                selectinload(Exam.questions).selectinload(ExamQuestion.question),
            )
        )
        if exam is None:
            raise HTTPException(404, "未找到绑定到本讲义的对应正式考试记录。")
        if exam.status != Exam.STATUS_COMPLETED or exam.score is None:
            raise HTTPException(409, "该场考试尚未完成评分，请等待评分结束后再按失分打补丁。")
        gaps, zero_holes = extract_exam_gap_items(exam)
        target_exam_id = int(exam.id)
        target_phase = exam.exam_phase
        target_score = round(float(exam.score), 1) if exam.score is not None else None
    else:
        latest = summary.get("latest_completed_exam")
        if not isinstance(latest, dict):
            raise HTTPException(
                409,
                detail={
                    "code": "NO_EXAM_GAPS_TO_PATCH",
                    "message": "本讲义尚未有已评分的正式学前/学后测记录，请先完成一次闭卷考核。",
                },
            )
        target_exam_id = int(latest["exam_id"])
        target_phase = latest.get("phase")
        target_score = latest.get("score")
        gaps = list(summary.get("latest_gaps") or [])
        zero_holes = int(summary.get("zero_rubric_holes") or 0)

    if not gaps:
        raise HTTPException(
            409,
            detail={
                "code": "NO_EXAM_GAPS_TO_PATCH",
                "message": "该场考试无失分或遗漏项，无需对讲义打补丁。",
            },
        )

    live_tel = get_edge_ws_hub().get_workspace_live_telemetry(workspace_id)
    device_online = bool(live_tel.get("online_wss"))
    has_source_repo = bool((note.source_repo or "").strip())
    if not has_source_repo:
        recommended_runner: Literal["builtin", "cloud_concept", "task_pack"] = "cloud_concept"
    elif device_online:
        recommended_runner = "builtin"
    else:
        recommended_runner = "task_pack"

    ws_row = await db.get(Workspace, workspace_id)
    is_consulting = ws_row is not None and resolve_pack_id_for_workspace(ws_row) == "management-consulting"
    instructions = _compose_patch_instructions(
        note_title=note.title,
        content_format=content_format,
        exam_id=target_exam_id,
        exam_phase=target_phase,
        exam_score=target_score,
        hake_gain=summary.get("hake_gain"),
        zero_rubric_holes=zero_holes,
        gaps=gaps,
        extra_instructions=extra_instructions,
        is_consulting=is_consulting,
    )

    return {
        "note_id": int(note.id),
        "note_title": note.title,
        "content_format": content_format,
        "has_source_repo": has_source_repo,
        "device_online": device_online,
        "recommended_runner_type": recommended_runner,
        "exam_id": target_exam_id,
        "exam_phase": target_phase,
        "exam_score": target_score,
        "hake_gain": summary.get("hake_gain"),
        "zero_rubric_holes": zero_holes,
        "gap_count": len(gaps),
        "gaps": gaps,
        "user_instructions": instructions,
    }


async def create_exam_gap_patch_task(
    db: AsyncSession,
    ws: Workspace,
    note_id: int,
    *,
    exam_id: int | None = None,
    runner_type: Literal["builtin", "cli_adapter", "mcp_pull", "task_pack", "cloud_concept"] | None = None,
    runner_id: str | None = None,
    extra_instructions: str = "",
    session_id: int | None = None,
    is_owner: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    """Explicitly trigger an incremental `update` CurriculumAuthorTask to patch verified exam gaps."""
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式，不允许生成或更新课程精讲。")
    plan = await build_exam_gap_patch_plan(
        db,
        ws.id,
        note_id,
        exam_id=exam_id,
        extra_instructions=extra_instructions,
    )
    eff_runner = runner_type or plan["recommended_runner_type"]
    eff_runner_id = (runner_id or eff_runner).strip()[:64]
    task = await create_author_task(
        db,
        ws,
        mode="update",
        content_format=plan["content_format"],
        note_id=note_id,
        session_id=session_id,
        user_instructions=plan["user_instructions"],
        runner_type=eff_runner,
        runner_id=eff_runner_id,
        is_owner=is_owner,
        commit=commit,
    )
    return {
        "task": task,
        "patch_plan": {
            "exam_id": plan["exam_id"],
            "exam_phase": plan["exam_phase"],
            "exam_score": plan["exam_score"],
            "gap_count": plan["gap_count"],
            "zero_rubric_holes": plan["zero_rubric_holes"],
            "runner_type": eff_runner,
        },
    }


__all__ = [
    "build_exam_gap_patch_plan",
    "create_exam_gap_patch_task",
]
