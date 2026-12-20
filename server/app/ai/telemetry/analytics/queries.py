"""系统四层诊断记录分页列表与单条详情脱敏查询。"""
from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.ai.telemetry.analytics.attribution import (
    _attribute_diagnostic,
    _estimate_tokens,
    _iso,
    _window_start,
)
from app.ai.telemetry.diagnostics import redact_sensitive_payload, redact_sensitive_text
from app.models.system_diagnostic import SystemDiagnostic


def _serialize_list_item(r: SystemDiagnostic, *, has_repro_payload: bool | None = None) -> dict[str, Any]:
    return {
        "id": r.id,
        "created_at": _iso(r.created_at),
        "category": r.category,
        "outcome": r.outcome,
        "severity": r.severity,
        "correlation_id": r.correlation_id,
        "workspace_id": r.workspace_id,
        "source_task_id": r.source_task_id,
        "error_code": r.error_code,
        "provider": r.provider,
        "model": r.model,
        "prompt_bundle_version": r.prompt_bundle_version,
        "prompt_sha256": r.prompt_sha256,
        "duration_ms": r.duration_ms,
        "ttft_ms": r.ttft_ms,
        "summary": r.summary or {},
        "user_action": r.user_action,
        "user_action_at": _iso(r.user_action_at),
        "has_repro_payload": bool(r.repro_payload) if has_repro_payload is None else bool(has_repro_payload),
    }


async def list_diagnostics(
    session: AsyncSession,
    *,
    days: int = 14,
    category: str | None = None,
    outcome: str | None = None,
    error_code: str | None = None,
    model: str | None = None,
    search: str | None = None,
    limit: int = 50,
    offset: int = 0,
    include_eval: bool = False,
) -> dict[str, Any]:
    """Return lightweight paginated diagnostic items (omits 64KB repro_payload for fast list loads)."""
    cutoff = _window_start(days)
    filters = [SystemDiagnostic.created_at >= cutoff]
    if not include_eval:
        filters.append(SystemDiagnostic.is_eval.is_(False))
    if category and category.strip() and category.strip().lower() != "all":
        filters.append(SystemDiagnostic.category == category.strip())
    if outcome and outcome.strip() and outcome.strip().lower() != "all":
        filters.append(SystemDiagnostic.outcome == outcome.strip())
    if error_code and error_code.strip():
        filters.append(SystemDiagnostic.error_code == error_code.strip())
    if model and model.strip() and model.strip().lower() != "all":
        filters.append(SystemDiagnostic.model == model.strip())
    if search and search.strip():
        needle = f"%{search.strip()}%"
        filters.append(
            or_(
                SystemDiagnostic.error_code.ilike(needle),
                SystemDiagnostic.model.ilike(needle),
                SystemDiagnostic.source_task_id.ilike(needle),
                SystemDiagnostic.correlation_id.ilike(needle),
                SystemDiagnostic.category.ilike(needle),
                SystemDiagnostic.outcome.ilike(needle),
            )
        )

    total = int(
        (await session.execute(select(func.count(SystemDiagnostic.id)).where(*filters))).scalar() or 0
    )
    has_repro_expr = and_(
        SystemDiagnostic.repro_payload.is_not(None),
        func.jsonb_typeof(SystemDiagnostic.repro_payload) != "null",
        SystemDiagnostic.repro_payload != text("'{}'::jsonb"),
        SystemDiagnostic.repro_payload != text("'[]'::jsonb"),
    )
    rows = (
        await session.execute(
            select(SystemDiagnostic, has_repro_expr.label("has_repro"))
            .options(defer(SystemDiagnostic.repro_payload))
            .where(*filters)
            .order_by(SystemDiagnostic.id.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [_serialize_list_item(r, has_repro_payload=bool(has_repro)) for r, has_repro in rows],
    }


def _format_diagnostic_detail(row: SystemDiagnostic, similar_count: int) -> dict[str, Any]:
    safe_summary = redact_sensitive_payload(row.summary or {})
    safe_repro = redact_sensitive_payload(row.repro_payload or {})
    attribution = _attribute_diagnostic(row)
    payload_text = json.dumps(safe_repro, ensure_ascii=False)
    return {
        **_serialize_list_item(row),
        "base_url": redact_sensitive_text(row.base_url_host or "") if row.base_url_host else None,
        "summary": safe_summary,
        "repro_payload": safe_repro,
        "similar_count_14d": similar_count,
        "attribution": attribution,
        "estimated_tokens": _estimate_tokens(payload_text),
    }


async def get_diagnostic_detail(
    session: AsyncSession, diag_id: int, *, include_eval: bool = False
) -> dict[str, Any] | None:
    """Return full 4-layer redacted diagnostic snapshot + deterministic attribution + 14d similar count."""
    row = await session.get(SystemDiagnostic, diag_id, populate_existing=True)
    if row is None or (not include_eval and getattr(row, "is_eval", False)):
        return None

    similar_filters = [
        SystemDiagnostic.created_at >= _window_start(14),
        SystemDiagnostic.category == row.category,
    ]
    if not include_eval:
        similar_filters.append(SystemDiagnostic.is_eval.is_(False))
    if row.error_code:
        similar_filters.append(SystemDiagnostic.error_code == row.error_code)
    else:
        similar_filters.append(SystemDiagnostic.outcome == row.outcome)

    similar_count = int(
        (await session.execute(select(func.count(SystemDiagnostic.id)).where(*similar_filters))).scalar() or 0
    )
    return _format_diagnostic_detail(row, similar_count)


async def get_diagnostic_details_batch(
    session: AsyncSession, diag_ids: Sequence[int], *, include_eval: bool = False
) -> list[dict[str, Any]]:
    """Batch-hydrate multiple diagnostics in 2 SQL queries (eliminates 2N N+1 in bundle export)."""
    ordered_ids = [int(i) for i in dict.fromkeys(diag_ids)]
    if not ordered_ids:
        return []
    filters = [SystemDiagnostic.id.in_(ordered_ids)]
    if not include_eval:
        filters.append(SystemDiagnostic.is_eval.is_(False))
    rows_by_id = {
        r.id: r
        for r in (
            await session.scalars(
                select(SystemDiagnostic).where(*filters).execution_options(populate_existing=True)
            )
        ).all()
    }
    ordered_rows = [rows_by_id[i] for i in ordered_ids if i in rows_by_id]
    if not ordered_rows:
        return []

    err_keys = {(r.category, r.error_code) for r in ordered_rows if r.error_code}
    out_keys = {(r.category, r.outcome) for r in ordered_rows if not r.error_code}
    group_predicates = [
        *(
            and_(SystemDiagnostic.category == cat, SystemDiagnostic.error_code == err)
            for cat, err in err_keys
        ),
        *(
            and_(SystemDiagnostic.category == cat, SystemDiagnostic.outcome == out)
            for cat, out in out_keys
        ),
    ]
    similar_filters = [SystemDiagnostic.created_at >= _window_start(14), or_(*group_predicates)]
    if not include_eval:
        similar_filters.append(SystemDiagnostic.is_eval.is_(False))
    grouped = (
        await session.execute(
            select(
                SystemDiagnostic.category,
                SystemDiagnostic.error_code,
                SystemDiagnostic.outcome,
                func.count(SystemDiagnostic.id),
            )
            .where(*similar_filters)
            .group_by(SystemDiagnostic.category, SystemDiagnostic.error_code, SystemDiagnostic.outcome)
        )
    ).all()
    err_counts: dict[tuple[str, str], int] = {}
    out_counts: dict[tuple[str, str], int] = {}
    for cat, err, out, cnt in grouped:
        c = int(cnt or 0)
        if err:
            err_counts[(cat, err)] = err_counts.get((cat, err), 0) + c
        out_counts[(cat, out)] = out_counts.get((cat, out), 0) + c

    return [
        _format_diagnostic_detail(
            r,
            err_counts.get((r.category, r.error_code), 0) if r.error_code else out_counts.get((r.category, r.outcome), 0),
        )
        for r in ordered_rows
    ]

