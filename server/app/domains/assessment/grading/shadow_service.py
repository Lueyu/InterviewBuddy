"""测评只读影子复核（Shadow Judge）服务与离线对比 CLI（D5）。"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.eval.rubric_contract import JUDGE_VERSION
from app.ai.eval.rubric_judge import JUDGE_PROMPT_VERSION
from app.ai.eval.shadow_metrics import MAX_STORED_SHADOW_REVIEWS, summarize_shadow_deltas

from app.models import ExamQuestion


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _submitted_answer_payload(eq: ExamQuestion) -> dict[str, Any]:
    snap = eq.frozen_snapshot or {}
    if isinstance(snap.get("submitted_answer"), dict):
        return deepcopy(snap["submitted_answer"])
    ans = eq.answer
    if ans is None:
        return {}
    return {
        "choice_index": ans.choice_index,
        "text_answer": ans.text_answer,
        "structured_answer": deepcopy(ans.structured_answer) if ans.structured_answer else None,
    }


def _question_obj(eq: ExamQuestion) -> SimpleNamespace:
    snap = eq.frozen_snapshot or eq.creation_snapshot
    if snap:
        rubric = dict(snap.get("rubric") or {})
        skill_name = snap.get("skill_name")
        skill_key = snap.get("skill_key")
        if not rubric and eq.question is not None and eq.question.rubric:
            rubric = dict(eq.question.rubric)
        if not skill_name and eq.question is not None and eq.question.skill:
            skill_name = eq.question.skill.name
            skill_key = eq.question.skill.key
        return SimpleNamespace(
            id=snap.get("question_id", eq.question_id),
            short_code=snap.get("short_code", ""),
            title=snap.get("title", ""),
            qtype=snap.get("qtype", "open"),
            rubric=rubric,
            skill_key=skill_key,
            skill_name=skill_name,
        )
    q = eq.question
    return SimpleNamespace(
        id=q.id,
        short_code=q.short_code,
        title=q.title,
        qtype=q.qtype,
        rubric=dict(q.rubric or {}),
        skill_key=q.skill.key if q.skill else None,
        skill_name=q.skill.name if q.skill else None,
    )


def build_shadow_claim_payload(
    eq: Any,
    *,
    answer_revision_id: int,
    language: str = "zh-CN",
) -> dict[str, Any]:
    """Assemble a read-only evaluation payload even if frozen_snapshot is missing/legacy."""
    from app.domains.assessment.versions import question_snapshot

    base_snap = eq.frozen_snapshot or eq.creation_snapshot
    if base_snap:
        payload = deepcopy(base_snap)
    elif eq.question is not None:
        payload = deepcopy(question_snapshot(eq.question))
    else:
        raise ValueError(f"Question material missing for exam_question={eq.id}")

    q_meta = _question_obj(eq)
    payload.setdefault("question_id", q_meta.id)
    payload.setdefault("short_code", q_meta.short_code)
    payload.setdefault("title", q_meta.title)
    payload.setdefault("qtype", q_meta.qtype)
    payload.setdefault("rubric", q_meta.rubric)
    if eq.question is not None and eq.question.options is not None:
        payload.setdefault("options", deepcopy(eq.question.options))
    payload.setdefault("skill_name", q_meta.skill_name)
    payload.setdefault("skill_key", q_meta.skill_key)
    payload["submitted_answer"] = _submitted_answer_payload(eq)
    payload["answer_revision_id"] = answer_revision_id
    payload.setdefault("generation_language", language)
    # Mark explicitly as read-only shadow so grading helpers never confuse with OFFICIAL publication.
    payload["shadow_review"] = True
    return payload


async def run_shadow_exam_review(
    session: AsyncSession,
    workspace: Any,
    exam_id: int,
    *,
    route: str = "default",
    language: str = "zh-CN",
    cfg_override: dict[str, Any] | None = None,
    use_cache: bool = False,
) -> dict[str, Any]:
    """Run read-only shadow re-evaluation of an exam without mutating official scores or mastery.

    Supports historical exams blocked by ``CONFIG_CHANGED`` or ``NON_OFFICIAL_PUBLICATION``.
    Records an audit ``Trace(kind="assessment_shadow_review")`` and appends a bounded metadata
    summary onto ``Exam.summary["shadow_reviews"]`` while preserving official score fields.
    """
    from app.models import Exam, ScoringRun
    from app.domains.assessment.versions import ensure_revision
    from app.domains.assessment.worker import evaluate
    from app.domains.project.runtime_cfg import model_fingerprint
    from app.domains.assessment.runtime_cfg import runtime_config
    from app.ai.telemetry.tracing import add_span, finish_trace, start_trace

    exam = await session.scalar(
        select(Exam).where(Exam.id == exam_id, Exam.workspace_id == workspace.id)
    )
    if exam is None:
        raise LookupError("exam_not_found")
    if exam.status not in (
        Exam.STATUS_COMPLETED,
        Exam.STATUS_SCORING_FAILED,
        "NEEDS_REVIEW",
        "SCORING_RETRY_WAIT",
        "FROZEN",
    ):
        raise ValueError("exam_not_ready_for_shadow_review")

    route_effective = route
    if cfg_override is not None:
        cfg = dict(cfg_override)
    else:
        from app.domains.assessment.jobs import scoring_config

        base_cfg, _, _ = await runtime_config(session, workspace.id)
        cfg = scoring_config(base_cfg, route)

    run = (
        await session.get(ScoringRun, exam.active_scoring_run_id)
        if getattr(exam, "active_scoring_run_id", None)
        else None
    )
    current_fp = model_fingerprint(cfg)
    config_changed = bool(
        run is not None
        and (
            (run.model_fingerprint and run.model_fingerprint != current_fp)
            or (run.judge_version and run.judge_version != JUDGE_VERSION)
        )
    )
    non_official = bool(
        exam.status == "NEEDS_REVIEW"
        or (run is not None and run.mode not in ("OFFICIAL", "PRACTICE"))
    )

    trace = await start_trace(
        session,
        workspace.id,
        "assessment_shadow_review",
        f"影子复核：{exam.title}",
        trigger="manual",
        trigger_ref=f"exam:{exam.id}",
    )

    items: list[dict[str, Any]] = []
    # Collect immutable payloads and optional existing revisions cleanly before LLM calls.
    ordered_questions = sorted(exam.questions, key=lambda q: q.order_no)
    eval_inputs: list[tuple[ExamQuestion, SimpleNamespace, dict[str, Any]]] = []
    for eq in ordered_questions:
        rev = await ensure_revision(session, eq)
        q_meta = _question_obj(eq)
        payload = build_shadow_claim_payload(eq, answer_revision_id=rev.id, language=language)
        eval_inputs.append((eq, q_meta, payload))

    # Release read-phase transaction locks before issuing potentially slow LLM calls.
    await session.flush()

    shadow_run_id = 0
    for eq, q_meta, payload in eval_inputs:
        claim = SimpleNamespace(
            workspace_id=workspace.id,
            run_id=shadow_run_id,
            step_id=eq.id,
            exam_id=exam.id,
            payload=payload,
        )
        t_q = datetime.now(timezone.utc)
        res = await evaluate(claim, cfg, repair=None, use_cache=use_cache)
        elapsed_ms = max(0, int((datetime.now(timezone.utc) - t_q).total_seconds() * 1000))
        add_span(
            session,
            trace,
            f"shadow.q{eq.order_no}",
            duration_ms=elapsed_ms,
            detail={
                "order_no": eq.order_no,
                "qtype": q_meta.qtype,
                "span_kind": "LLM" if q_meta.qtype in ("open", "code") else "INTERNAL",
                "shadow_points": res.get("points"),
                "max_points": res.get("max_points"),
                "verdict": res.get("verdict"),
                "model": cfg.get("model"),
                "provider": cfg.get("provider"),
            },
        )
        ans = eq.answer
        official_pts = float(ans.points) if (ans is not None and ans.points is not None) else None
        shadow_pts = float(res["points"]) if res.get("points") is not None else None
        delta_pts = round(shadow_pts - official_pts, 2) if (shadow_pts is not None and official_pts is not None) else None
        official_verdict = ans.verdict if ans is not None else None
        shadow_verdict = res.get("verdict")
        items.append({
            "order_no": eq.order_no,
            "exam_question_id": eq.id,
            "short_code": q_meta.short_code,
            "title": q_meta.title,
            "qtype": q_meta.qtype,
            "skill_name": q_meta.skill_name,
            "max_points": res.get("max_points"),
            "official_points": official_pts,
            "shadow_points": shadow_pts,
            "delta_points": delta_pts,
            "official_verdict": official_verdict,
            "shadow_verdict": shadow_verdict,
            "verdict_agreement": (official_verdict == shadow_verdict) if official_verdict else None,
            "official_judge_version": ans.judge_version if ans is not None else None,
            "shadow_judge_version": res.get("judge_version", JUDGE_VERSION),
            "reasoning": res.get("reasoning"),
            "hit_points": res.get("hit", []),
            "missed_points": res.get("missing", []),
            "request_meta": {
                k: v
                for k, v in (res.get("request_meta") or {}).items()
                if k in ("reported_model", "elapsed_ms", "prompt_version", "request_id", "grading_cache_hit")
            },
        })

    metrics = summarize_shadow_deltas(items)
    review_id = f"shadow-{uuid4().hex[:10]}"
    record = {
        "review_id": review_id,
        "mode": "READ_ONLY_SHADOW",
        "official_unchanged": True,
        "exam_id": exam.id,
        "exam_title": exam.title,
        "exam_status": exam.status,
        "official_exam_score": exam.score,
        "created_at": _utcnow_iso(),
        "route": route,
        "route_effective": route_effective,
        "provider": cfg.get("provider"),
        "model": cfg.get("model"),
        "judge_version": JUDGE_VERSION,
        "prompt_version": JUDGE_PROMPT_VERSION,
        "model_fingerprint": current_fp,
        "config_changed_detected": config_changed,
        "non_official_source": non_official,
        "trace_id": trace.id,
        "metrics": metrics,
        "questions": items,
    }

    await finish_trace(session, trace, "SUCCESS")
    existing_summary = dict(exam.summary or {})
    history = [r for r in (existing_summary.get("shadow_reviews") or []) if isinstance(r, dict)]
    history.append({
        k: v
        for k, v in record.items()
        if k != "questions"
    } | {"questions": items})
    existing_summary["shadow_reviews"] = history[-MAX_STORED_SHADOW_REVIEWS:]
    # CRITICAL INVARIANT: Only assign `exam.summary`; NEVER touch `exam.score`, `exam.status`, `exam.gained_points`, or `ExamAnswer`.
    exam.summary = existing_summary
    return record


async def list_shadow_reviews(
    session: AsyncSession,
    workspace: Any,
    exam_id: int,
) -> dict[str, Any]:
    from app.models import Exam

    exam = await session.scalar(
        select(Exam).where(Exam.id == exam_id, Exam.workspace_id == workspace.id)
    )
    if exam is None:
        raise LookupError("exam_not_found")
    reviews = [r for r in ((exam.summary or {}).get("shadow_reviews") or []) if isinstance(r, dict)]
    return {
        "exam_id": exam.id,
        "official_score": exam.score,
        "official_status": exam.status,
        "official_unchanged": True,
        "reviews": list(reversed(reviews)),
    }


def main() -> int:
    import asyncio
    import sys

    server_dir = str(Path(__file__).resolve().parents[4])
    if server_dir not in sys.path:
        sys.path.insert(0, server_dir)
    from acceptance import judge_meta_eval as d1

    parser = argparse.ArgumentParser(description="Wave 4 D5 Shadow Judge CLI (read-only)")
    parser.add_argument("--benchmark-golden", action="store_true", help="Run read-only comparison on D1 36-case golden set")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    if args.benchmark_golden:
        golden = d1.load_golden_set()
        cases = golden["cases"]
        baseline_id = f"{golden['dataset_id']}:{golden['_sha256'][:12]}"
        rows = []
        for c in cases:
            syn = d1.build_canonical_judgement(c)
            validated = d1.validate_judgement(
                syn,
                rubric=c["rubric"],
                text=c["answer_text"],
                question_id=c["question_id"],
                answer_revision_id=c["answer_revision_id"],
                calibration_baseline=baseline_id,
            )
            gt = c["human_ground_truth"]
            rows.append({
                "question_id": c["question_id"],
                "max_points": 100.0,
                "official_points": float(gt["overall_score"]),
                "shadow_points": float(validated["overall_score"]),
                "official_verdict": gt["verdict"],
                "shadow_verdict": validated["verdict"],
            })
        summary = summarize_shadow_deltas(rows)
        payload = {
            "benchmark": "wave4_d5_shadow_judge_cli",
            "mode": "READ_ONLY_SHADOW",
            "generated_at": _utcnow_iso(),
            "metrics": summary,
        }
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
