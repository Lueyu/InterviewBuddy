"""100% Async Online Sampling Judge Engine with Heterogeneous Model Config & Runaway Fuse (M2).

Evaluates completed `study_chat`, `exam_generation`, and `exam_scoring` outputs asynchronously
in `project_worker` via a single Strict JSON Structured Output call per interaction.
Never blocks or fails user-facing requests.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rsi.context import bind_rsi_attribution, current_rsi_attribution
from app.ai.rsi.judge_rubrics import (
    _CHAT_JUDGE_SYSTEM,
    _EXAM_GEN_JUDGE_SYSTEM,
    _EXAM_SCORING_JUDGE_SYSTEM,
    _VOICE_REPORT_JUDGE_SYSTEM,
    RUBRIC_VERSION_CHAT,
    RUBRIC_VERSION_EXAM_GEN,
    RUBRIC_VERSION_EXAM_SCORING,
    RUBRIC_VERSION_VOICE_REPORT,
    ExamGenJudgeResult,
    ExamScoringJudgeResult,
    StudyChatJudgeResult,
    VoiceReportJudgeResult,
    is_same_model_family,
)
from app.ai.rsi.judge_rubrics import ChatFailureTag as ChatFailureTag
from app.ai.rsi.judge_rubrics import ExamGenFailureTag as ExamGenFailureTag
from app.ai.rsi.judge_rubrics import ExamScoringFailureTag as ExamScoringFailureTag
from app.ai.rsi.judge_rubrics import infer_model_family as infer_model_family
from app.ai.telemetry.diagnostics import record_diagnostic, redact_sensitive_payload
from app.config import get_settings
from app.models.rsi import RsiEvalJob, RsiOnlineEval
from app.models.system_diagnostic import SystemDiagnostic
from app.platform.runtime.failure_signals import FailureCode, record_failure
from app.platform.security.chat_secret_guard import scrub_chat_secrets

LOW_SCORE_DIAGNOSTIC_THRESHOLD = 2.5
DEFAULT_JOB_LEASE_SECONDS = 120

_UTC8 = timezone(timedelta(hours=8))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc8_day_start(now: datetime | None = None) -> datetime:
    cur = (now or _utc_now()).astimezone(_UTC8)
    start_local = cur.replace(hour=0, minute=0, second=0, microsecond=0)
    return start_local.astimezone(timezone.utc)


async def enqueue_rsi_eval_job(
    *,
    target_kind: Literal["study_chat", "exam_generation", "exam_scoring", "voice_report"],
    target_id: str | int,
    workspace_id: int | None,
    payload_snapshot: Mapping[str, Any],
    session: AsyncSession | None = None,
    release_sha: str | None = None,
    experiment_id: int | None = None,
    variant: str | None = None,
) -> int | None:
    """Idempotently enqueue an async Online Judge job (fail-open, redacted snapshot)."""
    settings = get_settings()
    if not settings.rsi_online_judge_enabled:
        return None
    try:
        rsi_attr = current_rsi_attribution()
        resolved_release = (release_sha or rsi_attr.release_sha or "")[:40] or None
        resolved_exp_id = experiment_id if experiment_id is not None else rsi_attr.experiment_id
        resolved_variant = (variant or rsi_attr.variant or "")[:16] or None
        safe_snap = redact_sensitive_payload(dict(payload_snapshot), max_str_bytes=8192)
        if not isinstance(safe_snap, dict):
            safe_snap = {}

        async def _insert(db: AsyncSession) -> int | None:
            from app.ai.llm.adapter.telemetry_sink import resolve_workspace_is_eval

            if await resolve_workspace_is_eval(workspace_id, session=db):
                return None
            stmt = (
                pg_insert(RsiEvalJob)
                .values(
                    target_kind=target_kind,
                    target_id=str(target_id)[:64],
                    workspace_id=workspace_id,
                    is_eval=False,
                    release_sha=resolved_release,
                    experiment_id=resolved_exp_id,
                    variant=resolved_variant,
                    payload_snapshot=safe_snap,
                    status=RsiEvalJob.STATUS_QUEUED,
                    attempts=0,
                    max_attempts=3,
                )
                .on_conflict_do_nothing(constraint="uq_rsi_eval_job_target")
                .returning(RsiEvalJob.id)
            )
            res = await db.execute(stmt)
            row_id = res.scalar_one_or_none()
            return int(row_id) if row_id is not None else None

        if session is not None:
            return await _insert(session)

        from app.db import SessionLocal

        async with SessionLocal.begin() as own:
            return await _insert(own)
    except Exception:
        record_failure(FailureCode.RSI_EVAL_ENQUEUE)
        return None


async def check_judge_safety_fuse(session: AsyncSession, *, now: datetime | None = None) -> dict[str, Any]:
    """Check hourly call volume, daily token cap, and Judge credential availability."""
    settings = get_settings()
    cur = now or _utc_now()
    hour_ago = cur - timedelta(hours=1)
    day_start = _utc8_day_start(cur)

    hourly_calls = int(
        (
            await session.scalar(
                select(func.count(RsiOnlineEval.id)).where(
                    RsiOnlineEval.is_eval.is_(False),
                    RsiOnlineEval.created_at >= hour_ago,
                )
            )
        )
        or 0
    )
    daily_tokens = int(
        (
            await session.scalar(
                select(func.coalesce(func.sum(RsiOnlineEval.total_tokens), 0)).where(
                    RsiOnlineEval.is_eval.is_(False),
                    RsiOnlineEval.created_at >= day_start,
                )
            )
        )
        or 0
    )
    skipped_no_key_jobs = int(
        (
            await session.scalar(
                select(func.count(RsiEvalJob.id)).where(
                    RsiEvalJob.is_eval.is_(False),
                    RsiEvalJob.status == RsiEvalJob.STATUS_SKIPPED_NO_KEY,
                    RsiEvalJob.created_at >= day_start,
                )
            )
        )
        or 0
    )
    judge_cfg, _ = await resolve_judge_llm_config()
    judge_configured = bool(judge_cfg and judge_cfg.get("api_key"))
    judge_source = (
        "dedicated_env"
        if (settings.rsi_judge_model and settings.rsi_judge_api_key and settings.rsi_judge_base_url)
        else ("server_fallback" if judge_configured else "none")
    )
    max_calls = int(settings.rsi_judge_hourly_max_calls)
    max_tokens = int(getattr(settings, "rsi_judge_daily_max_tokens", 2_000_000))
    tripped = hourly_calls >= max_calls or daily_tokens >= max_tokens
    reason = None
    if hourly_calls >= max_calls:
        reason = f"hourly_calls_cap_reached:{hourly_calls}/{max_calls}"
    elif daily_tokens >= max_tokens:
        reason = f"daily_tokens_cap_reached:{daily_tokens}/{max_tokens}"
    return {
        "tripped": tripped,
        "reason": reason,
        "hourly_calls": hourly_calls,
        "hourly_max_calls": max_calls,
        "daily_cost_cny": 0.0,
        "daily_max_cny": None,
        "daily_tokens": daily_tokens,
        "daily_max_tokens": max_tokens,
        "judge_configured": judge_configured,
        "judge_source": judge_source,
        "skipped_no_key_jobs": skipped_no_key_jobs,
    }


async def resolve_judge_llm_config(
    *,
    target_model: str | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Return `(cfg, same_family_judge)` preferring dedicated heterogeneous `RSI_JUDGE_*` config."""
    settings = get_settings()
    output_limit = int(getattr(settings, "rsi_judge_output_limit", 2048))
    if settings.rsi_judge_model and settings.rsi_judge_api_key and settings.rsi_judge_base_url:
        cfg = {
            "provider": settings.rsi_judge_provider or "openai_compat",
            "model": settings.rsi_judge_model,
            "base_url": settings.rsi_judge_base_url,
            "api_key": settings.rsi_judge_api_key,
            "output_limit": output_limit,
        }
        same_family = is_same_model_family(settings.rsi_judge_model, target_model)
        return cfg, same_family

    # Fallback to active strong / default configured model (explicitly flagged as same_family_judge)
    try:
        from app.ai.llm.adapter import get_llm_config

        base_cfg = await get_llm_config()
    except Exception:
        base_cfg = None
    if base_cfg and base_cfg.get("api_key") and base_cfg.get("base_url") and base_cfg.get("model"):
        return {**base_cfg, "output_limit": output_limit}, True
    return None, True


async def claim_next_rsi_eval_job(
    session: AsyncSession,
    worker_id: str,
    *,
    lease_seconds: int = DEFAULT_JOB_LEASE_SECONDS,
) -> RsiEvalJob | None:
    """Atomically claim one queued or expired-lease Online Judge job with SKIP LOCKED."""
    now = _utc_now()
    stmt = (
        select(RsiEvalJob)
        .where(
            RsiEvalJob.is_eval.is_(False),
            or_(
                RsiEvalJob.status == RsiEvalJob.STATUS_QUEUED,
                (RsiEvalJob.status == RsiEvalJob.STATUS_RUNNING) & (RsiEvalJob.lease_until <= now),
            ),
            RsiEvalJob.attempts < RsiEvalJob.max_attempts,
        )
        .order_by(RsiEvalJob.created_at.asc(), RsiEvalJob.id.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    job = await session.scalar(stmt)
    if job is None:
        return None
    job.status = RsiEvalJob.STATUS_RUNNING
    job.attempts = int(job.attempts or 0) + 1
    job.lease_owner = (worker_id or "worker")[:128]
    job.lease_until = now + timedelta(seconds=lease_seconds)
    job.updated_at = now
    await session.commit()
    return job


async def _load_fenced_job(session: AsyncSession, job_id: int, claimed_owner: str | None) -> RsiEvalJob | None:
    stmt = select(RsiEvalJob).where(RsiEvalJob.id == job_id).with_for_update()
    if claimed_owner is not None:
        stmt = stmt.where(RsiEvalJob.status == RsiEvalJob.STATUS_RUNNING, RsiEvalJob.lease_owner == claimed_owner)
    else:
        stmt = stmt.where(RsiEvalJob.lease_owner.is_(None))
    return await session.scalar(stmt.execution_options(populate_existing=True))


def _rubric_spec_for_kind(target_kind: str) -> tuple[str, str, type[BaseModel]]:
    if target_kind == "exam_generation":
        return RUBRIC_VERSION_EXAM_GEN, _EXAM_GEN_JUDGE_SYSTEM, ExamGenJudgeResult
    if target_kind == "exam_scoring":
        return RUBRIC_VERSION_EXAM_SCORING, _EXAM_SCORING_JUDGE_SYSTEM, ExamScoringJudgeResult
    if target_kind == "voice_report":
        return RUBRIC_VERSION_VOICE_REPORT, _VOICE_REPORT_JUDGE_SYSTEM, VoiceReportJudgeResult
    return RUBRIC_VERSION_CHAT, _CHAT_JUDGE_SYSTEM, StudyChatJudgeResult


def _compute_scores(target_kind: str, parsed: BaseModel) -> tuple[float, dict[str, int]]:
    if isinstance(parsed, StudyChatJudgeResult):
        dims = {
            "groundedness": int(parsed.groundedness),
            "tool_efficiency": int(parsed.tool_efficiency),
            "instruction_following": int(parsed.instruction_following),
            "helpfulness": int(parsed.helpfulness),
        }
        overall = round(
            0.30 * dims["groundedness"]
            + 0.20 * dims["tool_efficiency"]
            + 0.20 * dims["instruction_following"]
            + 0.30 * dims["helpfulness"],
            2,
        )
        return overall, dims
    if isinstance(parsed, ExamGenJudgeResult):
        dims = {
            "clarity": int(parsed.clarity),
            "depth": int(parsed.depth),
            "rubric_rigor": int(parsed.rubric_rigor),
        }
        overall = round((dims["clarity"] + dims["depth"] + dims["rubric_rigor"]) / 3.0, 2)
        return overall, dims
    if isinstance(parsed, ExamScoringJudgeResult):
        dims = {
            "evidence_alignment": int(parsed.evidence_alignment),
            "calibration_consistency": int(parsed.calibration_consistency),
        }
        overall = round((dims["evidence_alignment"] + dims["calibration_consistency"]) / 2.0, 2)
        return overall, dims
    if isinstance(parsed, VoiceReportJudgeResult):
        dims = {
            "transcript_grounding": int(parsed.transcript_grounding),
            "actionable_coaching": int(parsed.actionable_coaching),
            "diagnostic_depth": int(parsed.diagnostic_depth),
        }
        overall = round(
            0.40 * dims["transcript_grounding"]
            + 0.30 * dims["actionable_coaching"]
            + 0.30 * dims["diagnostic_depth"],
            2,
        )
        return overall, dims
    return 3.0, {}


async def evaluate_rsi_job(
    session: AsyncSession,
    job: RsiEvalJob,
    *,
    adapter: Any | None = None,
    cfg_override: dict[str, Any] | None = None,
    same_family_override: bool | None = None,
) -> RsiOnlineEval | None:
    """Execute one claimed Online Judge job with runaway safety fuse & single-call structured rubric."""
    now = _utc_now()
    fuse = await check_judge_safety_fuse(session, now=now)
    if fuse["tripped"]:
        job.status = RsiEvalJob.STATUS_SKIPPED_FUSE
        job.error_message = fuse["reason"]
        job.lease_until = None
        job.updated_at = now
        await session.commit()
        record_failure(FailureCode.RSI_JUDGE_FUSE)
        return None

    job_id, job_ws_id, job_release_sha = job.id, job.workspace_id, job.release_sha
    job_experiment_id, job_variant = job.experiment_id, job.variant
    job_target_kind, job_target_id = job.target_kind, job.target_id
    snap = job.payload_snapshot if isinstance(job.payload_snapshot, dict) else {}
    target_model = str(snap.get("model") or "") or None
    if cfg_override is not None:
        cfg = dict(cfg_override)
        same_family = bool(same_family_override) if same_family_override is not None else False
    else:
        cfg, same_family = await resolve_judge_llm_config(target_model=target_model)

    if not cfg:
        # Explicit terminal status instead of infinite QUEUED spin when cloud has no server-side Judge key.
        job.status = RsiEvalJob.STATUS_SKIPPED_NO_KEY
        job.error_message = "NO_JUDGE_CREDENTIALS"
        job.lease_owner = None
        job.lease_until = None
        job.updated_at = now
        await session.commit()
        return None

    rubric_version, system_prompt, schema_cls = _rubric_spec_for_kind(job.target_kind)
    user_payload = json.dumps(
        {"target_kind": job.target_kind, "target_id": job.target_id, "snapshot": snap},
        ensure_ascii=False,
    )[:18000]
    job_id = int(job.id)
    claimed_owner = job.lease_owner
    job_target_kind = job.target_kind
    job_target_id = job.target_id
    job_ws_id = job.workspace_id
    job_is_eval = bool(getattr(job, "is_eval", False))
    job_release_sha = job.release_sha
    job_exp_id = job.experiment_id
    job_variant = job.variant

    from app.ai.llm.billing import BillingOverride, BillingScope
    from app.models.workspace import Workspace

    effective_ws_id = job_ws_id
    if effective_ws_id is None:
        effective_ws_id = await session.scalar(select(Workspace.id).order_by(Workspace.id.asc()).limit(1))
    # Commit & close transaction BEFORE external LLM I/O so no DB row lock or idle-in-tx connection is held.
    if session.in_transaction():
        await session.commit()

    t0 = time.perf_counter()
    try:
        if adapter is None:
            from app.ai.llm.adapter import AgentAdapter

            adapter = AgentAdapter()

        call_kwargs: dict[str, Any] = {
            "cfg": cfg,
            "repair_shots": 1,
            "timeout": 45.0,
            "stream": False,
            "prompt_bundle": f"rsi.online_judge.{job_target_kind}",
        }
        if effective_ws_id is not None:
            call_kwargs["billing_scope"] = BillingScope(
                int(effective_ws_id),
                f"rsi.online_judge:{job_target_kind}:{job_id}",
            )
            call_kwargs["billing_override"] = BillingOverride(billing_mode="token_only")

        # Keep Judge's own LLM call untagged by experiment_id/variant so it never pollutes Canary TTFT/cost.
        with bind_rsi_attribution(release_sha=job_release_sha, clear_experiment=True):
            structured = await adapter.complete_structured(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_payload},
                ],
                schema_cls,
                **call_kwargs,
            )
    except Exception as exc:
        fenced = await _load_fenced_job(session, job_id, claimed_owner)
        if fenced is None:
            await session.rollback()
            return None
        clean_err = scrub_chat_secrets(str(exc)).scrubbed_text[:240]
        fenced.status = RsiEvalJob.STATUS_FAILED if fenced.attempts >= fenced.max_attempts else RsiEvalJob.STATUS_QUEUED
        fenced.error_message = f"{type(exc).__name__}: {clean_err}"[:200]
        fenced.lease_until = None
        fenced.updated_at = _utc_now()
        await session.commit()
        record_failure(FailureCode.RSI_EVAL_RUN)
        return None

    elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
    if not getattr(structured, "ok", False) or getattr(structured, "parsed", None) is None:
        fenced = await _load_fenced_job(session, job_id, claimed_owner)
        if fenced is None:
            await session.rollback()
            return None
        fenced.status = RsiEvalJob.STATUS_FAILED if fenced.attempts >= fenced.max_attempts else RsiEvalJob.STATUS_QUEUED
        fenced.error_message = str(getattr(structured, "error_kind", None) or "structured_parse_failed")[:200]
        fenced.lease_until = None
        fenced.updated_at = _utc_now()
        await session.commit()
        record_failure(FailureCode.RSI_EVAL_RUN)
        return None

    fenced = await _load_fenced_job(session, job_id, claimed_owner)
    if fenced is None:
        await session.rollback()
        return None

    parsed = structured.parsed
    overall_score, dim_scores = _compute_scores(job_target_kind, parsed)
    tags = [str(t) for t in getattr(parsed, "failure_tags", [])]
    rationale = str(getattr(parsed, "rationale", "") or "")[:500]
    usage = getattr(structured, "usage", None)
    if not isinstance(usage, Mapping):
        last_res = getattr(structured, "last_result", None)
        usage = getattr(last_res, "usage", None) if last_res is not None else None
    prompt_tokens = int(usage.get("prompt_tokens") or 0) if isinstance(usage, Mapping) else 0
    completion_tokens = int(usage.get("completion_tokens") or 0) if isinstance(usage, Mapping) else 0
    total_tokens = (
        int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
        if isinstance(usage, Mapping)
        else 0
    )
    cost_cny = 0.0

    ev = RsiOnlineEval(
        job_id=fenced.id,
        target_kind=job_target_kind,
        target_id=job_target_id,
        workspace_id=job_ws_id,
        is_eval=job_is_eval,
        release_sha=job_release_sha,
        experiment_id=job_exp_id,
        variant=job_variant,
        judge_provider=(str(cfg.get("provider") or "")[:48] or None),
        judge_model=(str(cfg.get("model") or "")[:120] or None),
        same_family_judge=same_family,
        rubric_version=rubric_version,
        overall_score=overall_score,
        dimension_scores=dim_scores,
        failure_tags=tags,
        rationale=rationale,
        cost_cny=cost_cny,
        total_tokens=total_tokens,
        duration_ms=elapsed_ms,
    )
    session.add(ev)
    fenced.status = RsiEvalJob.STATUS_COMPLETED
    fenced.error_message = None
    fenced.lease_until = None
    fenced.updated_at = _utc_now()
    await session.commit()

    if overall_score <= LOW_SCORE_DIAGNOSTIC_THRESHOLD:
        await record_diagnostic(
            category=SystemDiagnostic.CATEGORY_ONLINE_EVAL,
            outcome=SystemDiagnostic.OUTCOME_FAILED,
            severity="warning" if overall_score >= 1.8 else "critical",
            workspace_id=job_ws_id,
            source_task_id=f"rsi_eval:{job_id}",
            error_code=(f"ONLINE_JUDGE_{tags[0].upper()}" if tags else "ONLINE_JUDGE_LOW_SCORE")[:64],
            provider=ev.judge_provider,
            model=target_model or ev.judge_model,
            duration_ms=elapsed_ms,
            release_sha=job_release_sha,
            experiment_id=job_experiment_id,
            variant=job_variant,
            summary={
                "target_kind": job_target_kind,
                "target_id": job_target_id,
                "overall_score": overall_score,
                "dimension_scores": dim_scores,
                "failure_tags": tags,
                "judge_model": ev.judge_model,
                "same_family_judge": same_family,
            },
            repro_payload={
                "input": snap,
                "validation": [{"passed": False, "score": overall_score, "tags": tags, "rationale": rationale}],
            },
        )
    return ev


async def process_next_rsi_eval_job(factory, worker_id: str) -> bool:
    """Claim and process at most one queued Online Judge job. Returns True if a job was handled."""
    settings = get_settings()
    if not settings.rsi_online_judge_enabled:
        return False
    try:
        async with factory() as session:
            job = await claim_next_rsi_eval_job(session, worker_id)
            if job is None:
                return False
            await evaluate_rsi_job(session, job)
            return True
    except Exception:
        record_failure(FailureCode.RSI_EVAL_RUN)
        return False
