"""Owner-only Centralized Evaluation System API (`/api/v1/ops/eval/*`)."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import MutableHeaders

from app.api.deps import require_local_owner
from app.db import get_session
from app.domains.eval.calibration import submit_calibration
from app.domains.eval.regression_promoter import promote_ticket_to_regression
from app.domains.eval.service import (
    get_eval_case_detail,
    get_eval_overview,
    get_eval_run_detail,
    get_eval_ticket_detail,
    list_eval_feedback_snapshots,
    patch_eval_feedback_snapshot_status,
    patch_eval_ticket_status,
    reset_workspace_for_eval,
    serialize_ticket,
    switch_eval_workspace_model,
    upsert_eval_run,
)
from app.domains.eval.task_prompt_exporter import export_task_prompt_bundles


class _NoStoreEvalRoute(APIRoute):
    """Ensure every `/api/v1/ops/eval/*` response carries `Cache-Control: no-store`."""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            response = await original(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


class OpsEvalNoStoreMiddleware:
    """ASGI middleware ensuring all `/api/v1/ops/eval*` responses (including errors) carry `Cache-Control: no-store`."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path") or ""
        if not (path == "/api/v1/ops/eval" or path.startswith("/api/v1/ops/eval/")):
            return await self.app(scope, receive, send)

        async def send_with_no_store(message):
            if message.get("type") == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        return await self.app(scope, receive, send_with_no_store)


router = APIRouter(
    prefix="/ops/eval",
    tags=["全栈测评运维"],
    route_class=_NoStoreEvalRoute,
    dependencies=[Depends(require_local_owner)],
)

Db = Annotated[AsyncSession, Depends(get_session)]


class StrictEvalInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EvalWorkspaceResetIn(StrictEvalInput):
    seed_version: str = Field(default="v1", min_length=1, max_length=32)
    confirm: bool = True
    target_model: str | None = Field(default=None, max_length=160)


class EvalWorkspaceModelIn(StrictEvalInput):
    target_model: str = Field(min_length=1, max_length=160)


class EvalJudgeVerdictIn(StrictEvalInput):
    judge_mode: str = Field(default="api", max_length=24)
    judge_model: str = Field(default="unknown", max_length=120)
    verdict: Literal["PASS", "FAIL", "REDLINE_FAIL"]
    evidence_span: str = Field(default="", max_length=8000)
    failure_tag: str | None = Field(default=None, max_length=64)
    advisory: bool = False


class EvalCaseIn(StrictEvalInput):
    case_uid: str | None = Field(default=None, max_length=240)
    scenario_id: str = Field(min_length=1, max_length=64)
    trial_index: int = Field(default=1, ge=1, le=20)
    domain: str = Field(min_length=1, max_length=48)
    module_target: str | None = Field(default=None, max_length=64)
    is_p0_chain: bool = False
    target_model: str = Field(default="default", min_length=1, max_length=120)
    simulator_model: str | None = Field(default=None, max_length=120)
    verdict: Literal["PASS", "FAIL", "REDLINE_FAIL", "INFRA_ERROR", "ADVISORY"]
    is_redline: bool = False
    redline_codes: list[str] = Field(default_factory=list)
    failure_attribution: str | None = Field(default=None, max_length=32)
    taxonomy_category: str | None = Field(default=None, max_length=48)
    outcome_score: float | None = Field(default=None, ge=0.0, le=1.0)
    trajectory_metrics: dict[str, Any] = Field(default_factory=dict)
    constraint_checks: dict[str, Any] = Field(default_factory=dict)
    ttft_ms: int | None = Field(default=None, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    cost_cny: float = Field(default=0.0, ge=0.0)
    otel_trace_id: str | None = Field(default=None, max_length=32)
    session_id: int | None = None
    screenshot_paths: list[str] | dict[str, str] = Field(default_factory=list)
    judge_packet: dict[str, Any] = Field(default_factory=dict)
    judge_verdicts: list[EvalJudgeVerdictIn] = Field(default_factory=list)


class EvalTicketIn(StrictEvalInput):
    ticket_code: str = Field(min_length=1, max_length=24)
    taxonomy_category: str = Field(min_length=1, max_length=48)
    domain: str = Field(min_length=1, max_length=48)
    module_target: str = Field(min_length=1, max_length=64)
    severity: Literal["P0", "P1", "P2"]
    is_redline: bool = False
    redline_code: str | None = Field(default=None, max_length=48)
    failure_attribution: Literal["Deterministic Bug", "Flaky", "Infra-Env", "Judge Failure"]
    title: str = Field(min_length=1, max_length=240)
    summary: str = Field(default="", max_length=8000)
    case_count: int = Field(default=1, ge=1)
    sample_case_ids: list[int | str] = Field(default_factory=list)
    scenario_ids: list[str] = Field(default_factory=list)
    related_files: list[str] = Field(default_factory=list)
    fix_prompt_md: str = Field(default="", max_length=16000)


class EvalRunIn(StrictEvalInput):
    run_id: str = Field(min_length=1, max_length=64)
    tier: Literal["smoke", "full", "recheck"]
    target: Literal["local", "ecs"]
    judge_mode: Literal["antigravity", "api", "hybrid"]
    status: Literal["RUNNING", "BUDGET_ABORTED", "COMPLETED", "FAILED"] = "COMPLETED"
    release_sha: str | None = Field(default=None, max_length=40)
    target_models: list[str] = Field(default_factory=list)
    simulator_models: list[str] = Field(default_factory=list)
    judge_models: list[str] = Field(default_factory=list)
    budget_cap_cny: float = Field(default=0.0, ge=0.0)
    total_cost_cny: float = Field(default=0.0, ge=0.0)
    cost_per_success_cny: float | None = Field(default=None, ge=0.0)
    total_cases: int | None = Field(default=None, ge=0)
    passed_cases: int | None = Field(default=None, ge=0)
    redline_fail_count: int | None = Field(default=None, ge=0)
    pass_at_1: float | None = Field(default=None, ge=0.0, le=1.0)
    pass_pow_3: float | None = Field(default=None, ge=0.0, le=1.0)
    flakiness_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    ttft_p50_ms: int | None = Field(default=None, ge=0)
    ttft_p95_ms: int | None = Field(default=None, ge=0)
    e2e_p95_ms: int | None = Field(default=None, ge=0)
    l1_summary: dict[str, Any] = Field(default_factory=dict)
    domain_breakdown: dict[str, Any] = Field(default_factory=dict)
    attribution_breakdown: dict[str, Any] = Field(default_factory=dict)
    manifest: dict[str, Any] = Field(default_factory=dict)
    judge_kappa: float | None = Field(default=None, ge=-1.0, le=1.0)
    judge_advisory: bool | None = None
    created_at: str | None = None
    finished_at: str | None = None


class EvalRunUploadBody(StrictEvalInput):
    run: EvalRunIn
    cases: list[EvalCaseIn] = Field(default_factory=list)
    tickets: list[EvalTicketIn] | None = None


class EvalTicketStatusPatchIn(StrictEvalInput):
    status: Literal[
        "OPEN",
        "SELECTED",
        "FIXING",
        "RECHECKING",
        "VERIFIED_FIXED",
        "PROMOTED",
        "WONT_FIX",
    ]


class EvalExportTasksIn(StrictEvalInput):
    ticket_codes: list[str] = Field(min_length=1, max_length=100)
    group_by: Literal["module", "ticket"] = "module"


class EvalTicketPromoteIn(StrictEvalInput):
    recheck_run_id: str = Field(min_length=1, max_length=64)
    recheck_passed: bool
    regression_cases: list[dict[str, Any]] = Field(default_factory=list)


class EvalCalibrationItemIn(StrictEvalInput):
    verdict_id: int = Field(gt=0)
    human_verdict: Literal["PASS", "FAIL", "REDLINE_FAIL"]
    human_note: str | None = Field(default=None, max_length=500)


class EvalCalibrationIn(StrictEvalInput):
    run_id: str = Field(min_length=1, max_length=64)
    items: list[EvalCalibrationItemIn] = Field(min_length=1, max_length=100)


@router.post("/workspace/reset")
async def eval_workspace_reset(body: EvalWorkspaceResetIn, session: Db):
    if not body.confirm:
        raise HTTPException(400, detail={"code": "CONFIRM_REQUIRED", "message": "confirm=true is required"})
    return await reset_workspace_for_eval(
        session,
        seed_version=body.seed_version,
        target_model=body.target_model,
    )


@router.put("/workspace/model")
async def eval_workspace_model_switch(body: EvalWorkspaceModelIn, session: Db):
    return await switch_eval_workspace_model(session, target_model=body.target_model)


@router.post("/runs")
async def eval_runs_upload(body: EvalRunUploadBody, session: Db):
    result, created = await upsert_eval_run(session, body.model_dump())
    return JSONResponse(
        status_code=201 if created else 200,
        content=result,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/overview")
async def eval_overview(
    session: Db,
    days: int = Query(30, ge=1, le=365),
    target: Literal["all", "local", "ecs"] = Query("all"),
):
    return await get_eval_overview(session, days=days, target=target)


@router.get("/runs/{run_id}")
async def eval_run_detail(run_id: str, session: Db):
    return await get_eval_run_detail(session, run_id=run_id)


@router.get("/cases/{case_id}")
async def eval_case_detail(case_id: int, session: Db):
    return await get_eval_case_detail(session, case_id=case_id)


@router.post("/tickets/export-tasks")
async def eval_export_tasks(body: EvalExportTasksIn, session: Db):
    return await export_task_prompt_bundles(
        session,
        ticket_codes=body.ticket_codes,
        group_by=body.group_by,
    )


@router.get("/tickets/{ticket_code}")
async def eval_ticket_detail(ticket_code: str, session: Db):
    return await get_eval_ticket_detail(session, ticket_code=ticket_code)


@router.patch("/tickets/{ticket_code}")
async def eval_ticket_patch(ticket_code: str, body: EvalTicketStatusPatchIn, session: Db):
    return await patch_eval_ticket_status(session, ticket_code=ticket_code, status=body.status)


@router.post("/tickets/{ticket_code}/promote")
async def eval_ticket_promote(ticket_code: str, body: EvalTicketPromoteIn, session: Db):
    row = await promote_ticket_to_regression(
        session,
        ticket_code=ticket_code,
        recheck_run_id=body.recheck_run_id,
        recheck_passed=body.recheck_passed,
        regression_cases=body.regression_cases,
    )
    return serialize_ticket(row)


@router.post("/calibration")
async def eval_calibration_submit(body: EvalCalibrationIn, session: Db):
    return await submit_calibration(
        session,
        run_id=body.run_id,
        items=[i.model_dump() for i in body.items],
    )


class EvalFeedbackSnapshotPatchIn(StrictEvalInput):
    status: Literal["NEW", "TRIAGED", "IN_PROGRESS", "RESOLVED", "PROMOTED", "DISMISSED"]
    resolved_run_id: str | None = Field(default=None, max_length=64)
    resolved_branch: str | None = Field(default=None, max_length=128)
    resolved_note: str | None = Field(default=None, max_length=2000)


@router.get("/feedback-snapshots")
async def eval_feedback_snapshots_list(
    session: Db,
    status: str = Query("all", max_length=24),
    limit: int = Query(50, ge=1, le=200),
):
    return await list_eval_feedback_snapshots(session, status=status, limit=limit)


@router.patch("/feedback-snapshots/{snapshot_id}")
async def eval_feedback_snapshot_patch(
    snapshot_id: int,
    body: EvalFeedbackSnapshotPatchIn,
    session: Db,
):
    return await patch_eval_feedback_snapshot_status(
        session,
        snapshot_id=snapshot_id,
        status=body.status,
        resolved_run_id=body.resolved_run_id,
        resolved_branch=body.resolved_branch,
        resolved_note=body.resolved_note,
    )
