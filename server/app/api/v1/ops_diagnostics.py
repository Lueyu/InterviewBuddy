"""Owner-only Ops diagnostics analytics, listing, detail, and export routes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_local_owner
from app.api.v1.ops_metrics import _agent_block, _engine_block, _parent_attr, _quality_block
from app.api.v1.ops_trajectory import _feedback_block, _trajectory_block
from app.db import get_session

router = APIRouter()


@router.get("/ops/diagnostics/analytics")
async def ops_diagnostics_analytics(
    days: int = Query(14, ge=1, le=90),
    model: str | None = Query(None, max_length=120),
    category: str | None = Query(None, max_length=48),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only diagnostic analytics: exam funnel, failing fields, repairs, model matrix & Zero-LLM auto-insights."""
    from app.ai.telemetry.analytics import build_diagnostics_analytics

    return await build_diagnostics_analytics(session, days=days, model=model, category=category)


@router.get("/ops/diagnostics")
async def ops_diagnostics_list(
    days: int = Query(14, ge=1, le=90),
    category: str | None = Query(None, max_length=48),
    outcome: str | None = Query(None, max_length=32),
    error_code: str | None = Query(None, max_length=64),
    model: str | None = Query(None, max_length=120),
    search: str | None = Query(None, max_length=120),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=5000),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only paginated diagnostic stream (lightweight list omitting 64KB repro_payload)."""
    from app.ai.telemetry.analytics import list_diagnostics

    return await list_diagnostics(
        session,
        days=days,
        category=category,
        outcome=outcome,
        error_code=error_code,
        model=model,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/ops/diagnostics/export")
async def ops_diagnostics_export(
    format: str = Query("markdown", pattern="^(markdown|json)$"),
    days: int = Query(14, ge=1, le=90),
    include: str | None = Query(None, max_length=200),
    template: str = Query("optimize_prompt", pattern="^(optimize_prompt|fix_bug|perf_review|billing_audit)$"),
    model: str | None = Query(None, max_length=120),
    category: str | None = Query(None, max_length=48),
    download: bool = Query(False),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only batch export of redacted telemetry & diagnostics for an external Coding Agent."""
    from app.ai.telemetry.analytics import export_diagnostics_bundle

    summary_snapshot = {
        "agent": await _parent_attr("_agent_block", _agent_block)(session, days, model),
        "quality": await _parent_attr("_quality_block", _quality_block)(session),
        "engine": await _parent_attr("_engine_block", _engine_block)(session),
        "trajectory": await _parent_attr("_trajectory_block", _trajectory_block)(session, days),
        "feedback": await _parent_attr("_feedback_block", _feedback_block)(session, days),
    }
    content, media_type, filename = await export_diagnostics_bundle(
        session,
        ops_summary_data=summary_snapshot,
        fmt=format,
        days=days,
        include=include,
        template=template,
        model=model,
        category=category,
    )
    headers = {"Cache-Control": "no-store"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return Response(content=content, media_type=media_type, headers=headers)


@router.get("/ops/diagnostics/{diag_id}")
async def ops_diagnostic_detail(
    diag_id: int,
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only full 4-layer redacted diagnostic snapshot with deterministic attribution."""
    from app.ai.telemetry.analytics import get_diagnostic_detail

    detail = await get_diagnostic_detail(session, diag_id)
    if detail is None:
        raise HTTPException(404, detail={"code": "DIAGNOSTIC_NOT_FOUND", "id": diag_id})
    return detail


@router.get("/ops/diagnostics/{diag_id}/export")
async def ops_diagnostic_single_export(
    diag_id: int,
    format: str = Query("markdown", pattern="^(markdown|json|pytest)$"),
    layers: str | None = Query(None, max_length=120),
    include_similar: bool = Query(True),
    include_prompt: bool = Query(True),
    download: bool = Query(False),
    session: AsyncSession = Depends(get_session),
    _owner=Depends(require_local_owner),
):
    """Owner-only single-incident export as Agent-Ready Markdown, JSON, or pytest regression scaffold."""
    from app.ai.telemetry.analytics import export_single_diagnostic

    exported = await export_single_diagnostic(
        session,
        diag_id,
        fmt=format,
        layers=layers,
        include_similar=include_similar,
        include_prompt=include_prompt,
    )
    if exported is None:
        raise HTTPException(404, detail={"code": "DIAGNOSTIC_NOT_FOUND", "id": diag_id})
    content, media_type, filename = exported
    headers = {"Cache-Control": "no-store"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return Response(content=content, media_type=media_type, headers=headers)
