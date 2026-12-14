"""REST API endpoints for M2 Elastic 30-Min Voice Mock & Battle Report."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace
from app.db import get_session
from app.domains.study.plugin import (
    PLATFORM_VOICE_DAILY_MOCK_HARD_LIMIT,
    compute_effective_voice_daily_limit,
    get_voice_personal_daily_mock_limit,
    resolve_voice_daily_mock_policy,
    run_guarded_voice_mock_action,
)
from app.domains.study import voice_mock_workflow as _vmw
from app.domains.study.voice_mock_workflow import (
    build_voice_mock_battle_report,
)
from app.domains.study.voice_session import VoiceConflict, current_query
from app.models import Exam, StudySession, Workspace

Db = Annotated[AsyncSession, Depends(get_session)]
Owner = Annotated[Workspace, Depends(get_workspace)]

router = APIRouter(prefix="/voice-mock", tags=["voice-mock"])


def _build_ctx(ws: Workspace) -> SimpleNamespace:
    principal = getattr(ws, "_auth_principal", None)
    is_owner = bool(principal.is_owner) if principal is not None else bool(ws.owner_account_id is None)
    personal_limit = get_voice_personal_daily_mock_limit(getattr(ws, "preferences", None))
    platform_hard = (
        PLATFORM_VOICE_DAILY_MOCK_HARD_LIMIT
        if _vmw.get_profile_defaults().daily_spend_fuse_cny is not None
        else None
    )
    eff_limit, _, _ = compute_effective_voice_daily_limit(
        platform_hard_limit=platform_hard,
        personal_limit=personal_limit,
    )
    settings_values: dict[str, Any] = {
        "voice.platform_hard_limit": platform_hard,
        "voice.personal_daily_mock_limit": personal_limit,
        "voice.effective_daily_mock_limit": eff_limit,
    }
    if eff_limit is not None:
        settings_values["voice.daily_mock_limit"] = eff_limit
    return SimpleNamespace(
        workspace_id=ws.id,
        is_owner=is_owner,
        is_demo=bool(ws.is_demo or ws.slug == "demo"),
        channel="web",
        pack_id=getattr(ws, "pack_id", None),
        account_tier=getattr(principal, "account_tier", "standard") if principal is not None else "standard",
        settings_values=settings_values,
    )


def _guard_mutating(ws: Workspace) -> None:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(status_code=403, detail="演示工作区仅支持只读浏览。")


class VoiceMockStartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: int | None = None
    duration_minutes: int | None = Field(default=None, ge=10, le=60)
    pressure: Literal["gentle", "normal", "realistic"] = "normal"
    fast_8q: bool = False
    calibration_question_count: int | None = Field(default=None, ge=0, le=5)


class VoiceMockTurnBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_id: str = Field(min_length=1, max_length=96, pattern=r"^[a-zA-Z0-9_-]+$")
    expected_version: int = Field(ge=0)
    transcript: str = Field(default="", max_length=12000)
    raw_transcript: str = Field(default="", max_length=12000)
    corrections: list[dict[str, Any]] = Field(default_factory=list)
    elapsed_seconds: float = Field(default=0.0, ge=0.0)
    asr_seconds: float = Field(default=0.0, ge=0.0)
    tts_chars: int = Field(default=0, ge=0)


class VoiceMockPauseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    elapsed_seconds: float = Field(default=0.0, ge=0.0)


class VoiceMockConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmations: list[dict[str, Any]] = Field(default_factory=list)


async def _dispatch_with_http_errors(action: str, session: AsyncSession, ws: Workspace, payload: dict[str, Any]) -> dict[str, Any]:
    from app.ai.eval.rubric_contract import AssessmentJudgeError

    _guard_mutating(ws)
    try:
        res = await run_guarded_voice_mock_action(action, session, _build_ctx(ws), payload)
        await session.commit()
        return res
    except VoiceConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AssessmentJudgeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404 if "not found" in str(exc) else 422, detail=str(exc)) from exc


@router.get("/current")
async def current_voice_mock(ws: Owner, session: Db) -> dict[str, Any]:
    if ws.is_demo or ws.slug == "demo":
        return {"ok": True, "read_only": True, "session_id": None}
    current = await session.scalar(current_query(ws.id))
    if not current:
        policy = await resolve_voice_daily_mock_policy(session, ws.id, ws=ws)
        return {
            "ok": True,
            "session_id": None,
            "platform_hard_limit": policy["platform_hard_limit"],
            "personal_limit": policy["personal_limit"],
            "effective_limit": policy["effective_limit"],
            "used_today": policy["used_today"],
            "clamped_by_platform": policy["clamped_by_platform"],
            "limit_source": policy["limit_source"],
            "quota": policy,
        }
    return await voice_mock_status(current.id, ws, session)


@router.post("/start")
async def start_voice_mock(body: VoiceMockStartBody, ws: Owner, session: Db) -> dict[str, Any]:
    return await _dispatch_with_http_errors("start", session, ws, body.model_dump())


@router.post("/{session_id}/turn")
async def voice_mock_turn(session_id: int, body: VoiceMockTurnBody, ws: Owner, session: Db) -> dict[str, Any]:
    return await _dispatch_with_http_errors("turn", session, ws, {"session_id": session_id, **body.model_dump()})


@router.post("/{session_id}/stuck")
async def voice_mock_stuck(session_id: int, body: VoiceMockTurnBody, ws: Owner, session: Db) -> dict[str, Any]:
    return await _dispatch_with_http_errors("stuck", session, ws, {"session_id": session_id, **body.model_dump()})


@router.post("/{session_id}/extend")
async def voice_mock_extend(session_id: int, ws: Owner, session: Db) -> dict[str, Any]:
    return await _dispatch_with_http_errors("extend", session, ws, {"session_id": session_id})


@router.post("/{session_id}/pause")
async def voice_mock_pause(session_id: int, ws: Owner, session: Db, body: VoiceMockPauseBody | None = None) -> dict[str, Any]:
    return await _dispatch_with_http_errors(
        "pause", session, ws, {"session_id": session_id, "elapsed_seconds": body.elapsed_seconds if body else 0.0}
    )


@router.post("/{session_id}/resume")
async def voice_mock_resume(session_id: int, ws: Owner, session: Db) -> dict[str, Any]:
    return await _dispatch_with_http_errors("resume", session, ws, {"session_id": session_id})


@router.post("/{session_id}/finish")
async def voice_mock_finish(session_id: int, ws: Owner, session: Db) -> dict[str, Any]:
    return await _dispatch_with_http_errors("finish", session, ws, {"session_id": session_id})


@router.post("/{session_id}/confirm-transcript")
async def voice_mock_confirm_transcript(
    session_id: int, body: VoiceMockConfirmBody, ws: Owner, session: Db
) -> dict[str, Any]:
    return await _dispatch_with_http_errors(
        "confirm_transcript", session, ws, {"session_id": session_id, "confirmations": body.confirmations}
    )


@router.get("/{session_id}/status")
async def voice_mock_status(session_id: int, ws: Owner, session: Db) -> dict[str, Any]:
    try:
        return await run_guarded_voice_mock_action("status", session, _build_ctx(ws), {"session_id": session_id})
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{session_id}/report")
async def voice_mock_report(session_id: int, ws: Owner, session: Db) -> dict[str, Any]:
    sess_row = await session.get(StudySession, session_id)
    if sess_row is None or sess_row.workspace_id != ws.id:
        raise HTTPException(status_code=404, detail="Voice mock session not found")
    vm = (sess_row.context or {}).get("voice_mock") or {}
    exam_row = await session.get(Exam, int(vm.get("exam_id") or 0))
    if exam_row is None or exam_row.workspace_id != ws.id:
        raise HTTPException(status_code=404, detail="Linked voice mock exam not found")
    report = await build_voice_mock_battle_report(session, ws, sess_row, exam_row)
    return {"ok": True, "battle_report": report}


@router.get("/by-exam/{exam_id}/report")
async def voice_mock_report_by_exam(exam_id: int, ws: Owner, session: Db) -> dict[str, Any]:
    from sqlalchemy import select

    exam_row = await session.get(Exam, exam_id)
    if exam_row is None or exam_row.workspace_id != ws.id or exam_row.kind != Exam.KIND_VOICE_MOCK:
        raise HTTPException(status_code=404, detail="Voice mock exam not found")
    cfg = exam_row.interview_config if isinstance(exam_row.interview_config, dict) else {}
    summary = exam_row.summary if isinstance(exam_row.summary, dict) else {}
    sid = cfg.get("voice_session_id") or summary.get("session_id")
    sess_row = await session.get(StudySession, int(sid)) if sid else None
    if sess_row is None or sess_row.workspace_id != ws.id:
        sess_row = await session.scalar(
            select(StudySession)
            .where(
                StudySession.workspace_id == ws.id,
                StudySession.context["voice_mock"]["exam_id"].astext == str(exam_row.id),
            )
            .order_by(StudySession.id.desc())
            .limit(1)
        )
    if sess_row is not None:
        report = await build_voice_mock_battle_report(session, ws, sess_row, exam_row)
        return {"ok": True, "session_id": sess_row.id, "exam_id": exam_row.id, "battle_report": report}
    saved = summary.get("voice_battle_report") if isinstance(summary.get("voice_battle_report"), dict) else None
    if saved is not None:
        return {"ok": True, "session_id": saved.get("session_id"), "exam_id": exam_row.id, "battle_report": saved}
    raise HTTPException(status_code=404, detail="Voice mock report not found")


@router.post("/{session_id}/regenerate-report")
async def voice_mock_regenerate_report(session_id: int, ws: Owner, session: Db) -> dict[str, Any]:
    return await _dispatch_with_http_errors("regenerate_report", session, ws, {"session_id": session_id})


@router.post("/{session_id}/retest-batch")
async def voice_mock_retest_batch(session_id: int, ws: Owner, session: Db) -> dict[str, Any]:
    _guard_mutating(ws)
    raise HTTPException(status_code=409, detail="语音练习未发布正式评分，不能生成正式复测计划。")
