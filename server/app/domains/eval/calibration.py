"""3-minute human arbitration queue & Cohen's kappa calibration."""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.telemetry.diagnostics import redact_sensitive_text
from app.models.eval import EvalCaseResult, EvalJudgeVerdict, EvalRun

KAPPA_THRESHOLD = 0.70
MIN_CALIBRATION_SAMPLES = 5
CALIBRATION_QUEUE_LIMIT = 12
VERDICT_LABELS: tuple[str, ...] = ("PASS", "FAIL", "REDLINE_FAIL")


def compute_cohens_kappa(pairs: Sequence[tuple[str, str]]) -> tuple[float, float]:
    """Compute `(observed_agreement, cohens_kappa)` for `(judge_verdict, human_verdict)` pairs.

    The numeric zero-variance convention is not a measured coefficient.
    """
    n = len(pairs)
    if n == 0:
        return 0.0, 0.0

    agree = sum(1 for j, h in pairs if j == h)
    p_o = agree / n

    judge_counts = Counter(j for j, _ in pairs)
    human_counts = Counter(h for _, h in pairs)
    matched_by_chance = sum(count * human_counts[label] for label, count in judge_counts.items())
    if matched_by_chance == n * n:
        # Legacy numeric convention. A constant label provides no calibration evidence.
        return p_o, 1.0
    # Keep the exact counts until the division. Never threshold a display-rounded value.
    return p_o, (agree * n - matched_by_chance) / (n * n - matched_by_chance)


def needs_review(verdict: EvalJudgeVerdict, run_advisory: bool) -> bool:
    # Preserve each judge's original confidence flag through repeated human reviews.
    return run_advisory or verdict.advisory or (
        verdict.human_verdict is not None and verdict.human_verdict != verdict.verdict
    )


def _extract_previews(judge_packet: dict[str, Any]) -> tuple[str | None, str | None, bool | None]:
    if not isinstance(judge_packet, dict):
        return None, None, None
    transcript = judge_packet.get("redacted_transcript") or judge_packet.get("transcript") or []
    prompt_preview: str | None = None
    assistant_preview: str | None = None
    current_user: str | None = None
    if isinstance(transcript, list):
        for turn in transcript:
            if not isinstance(turn, dict):
                continue
            role = turn.get("role")
            content = str(turn.get("content") or "").strip()
            if role == "user":
                current_user = content or None
            elif role == "assistant" and content:
                prompt_preview = current_user
                assistant_preview = redact_sensitive_text(content, max_bytes=320)[:320]
    if prompt_preview:
        prompt_preview = redact_sensitive_text(prompt_preview, max_bytes=320)[:320]
    class_a = judge_packet.get("class_a_result")
    class_a_passed: bool | None = None
    if isinstance(class_a, dict) and "passed" in class_a:
        class_a_passed = bool(class_a.get("passed"))
    return prompt_preview, assistant_preview, class_a_passed


async def build_calibration_queue(
    session: AsyncSession,
    *,
    run_id: str,
    limit: int = CALIBRATION_QUEUE_LIMIT,
    run_advisory: bool = True,
) -> list[dict[str, Any]]:
    """Select up to `limit` stratified judge verdicts for 3-minute human arbitration.

    Priority order:
    1. `advisory=True` disagreement / low-confidence verdicts
    2. `REDLINE_FAIL` and `FAIL` verdicts
    3. `PASS` verdicts (stratified balance)
    """
    rows = (
        await session.execute(
            select(EvalJudgeVerdict, EvalCaseResult)
            .join(EvalCaseResult, EvalJudgeVerdict.eval_case_id == EvalCaseResult.id)
            .where(EvalJudgeVerdict.run_id == run_id)
            .order_by(EvalJudgeVerdict.id.asc())
        )
    ).all()

    if not rows:
        return []

    adv_bucket: list[tuple[EvalJudgeVerdict, EvalCaseResult]] = []
    redline_bucket: list[tuple[EvalJudgeVerdict, EvalCaseResult]] = []
    fail_bucket: list[tuple[EvalJudgeVerdict, EvalCaseResult]] = []
    pass_bucket: list[tuple[EvalJudgeVerdict, EvalCaseResult]] = []
    reviewed: list[tuple[EvalJudgeVerdict, EvalCaseResult]] = []

    for jv, case in rows:
        if jv.human_verdict is not None:
            reviewed.append((jv, case))
        elif jv.advisory:
            adv_bucket.append((jv, case))
        elif jv.verdict == "REDLINE_FAIL":
            redline_bucket.append((jv, case))
        elif jv.verdict == "FAIL":
            fail_bucket.append((jv, case))
        else:
            pass_bucket.append((jv, case))

    selected: list[tuple[EvalJudgeVerdict, EvalCaseResult]] = []
    seen_ids: set[int] = set()

    def _take(bucket: list[tuple[EvalJudgeVerdict, EvalCaseResult]], cap: int) -> None:
        for pair in bucket:
            if len(selected) >= limit or cap <= 0:
                break
            if pair[0].id in seen_ids:
                continue
            selected.append(pair)
            seen_ids.add(pair[0].id)
            cap -= 1

    # Prioritize advisory, then failures/redlines, then balanced passes, then fill remainder.
    _take(adv_bucket, limit)
    _take(redline_bucket, max(2, limit // 3))
    _take(fail_bucket, max(3, limit // 2))
    _take(pass_bucket, max(2, limit // 4))
    # Otherwise the same first page can block review of the rest of a run forever.
    for b in (redline_bucket, fail_bucket, pass_bucket, reviewed):
        _take(b, limit)

    out: list[dict[str, Any]] = []
    for jv, case in selected:
        p_prev, a_prev, class_a_ok = _extract_previews(case.judge_packet or {})
        out.append(
            {
                "verdict_id": jv.id,
                "eval_case_id": case.id,
                "scenario_id": case.scenario_id,
                "domain": case.domain,
                "target_model": case.target_model,
                "trial_index": case.trial_index,
                "judge_mode": jv.judge_mode,
                "judge_model": jv.judge_model,
                "judge_verdict": jv.verdict,
                "evidence_span": jv.evidence_span,
                "failure_tag": jv.failure_tag,
                "advisory": needs_review(jv, run_advisory),
                "human_verdict": jv.human_verdict,
                "human_note": jv.human_note,
                "screenshot_paths": case.screenshot_paths,
                "prompt_preview": p_prev,
                "assistant_preview": a_prev,
                "class_a_passed": class_a_ok,
            }
        )
    return out


async def submit_calibration(
    session: AsyncSession,
    *,
    run_id: str,
    items: list[dict[str, Any]],
    calibrated_by: str = "owner",
) -> dict[str, Any]:
    """Persist human arbitration verdicts, compute Cohen's κ, and update `eval_runs` advisory state."""
    run = await session.scalar(select(EvalRun).where(EvalRun.run_id == run_id).with_for_update())
    if run is None:
        raise HTTPException(404, detail={"code": "EVAL_RUN_NOT_FOUND", "run_id": run_id})

    if not items:
        raise HTTPException(422, detail={"code": "CALIBRATION_ITEMS_REQUIRED", "message": "At least one item is required"})

    verdict_ids = [int(i["verdict_id"]) for i in items]
    if len(set(verdict_ids)) != len(verdict_ids):
        raise HTTPException(422, detail={"code": "DUPLICATE_CALIBRATION_VERDICT"})
    verdict_rows = list(
        (
            await session.scalars(
                select(EvalJudgeVerdict).where(
                    EvalJudgeVerdict.run_id == run_id,
                    EvalJudgeVerdict.id.in_(verdict_ids),
                )
            )
        ).all()
    )
    by_id = {row.id: row for row in verdict_rows}
    missing = [vid for vid in verdict_ids if vid not in by_id]
    if missing:
        raise HTTPException(
            404,
            detail={"code": "EVAL_VERDICT_NOT_FOUND", "run_id": run_id, "missing_verdict_ids": missing},
        )

    now_utc = datetime.now(timezone.utc)
    for item in items:
        row = by_id[int(item["verdict_id"])]
        row.human_verdict = str(item["human_verdict"])
        note = item.get("human_note")
        row.human_note = redact_sensitive_text(str(note).strip(), max_bytes=500)[:500] if note else None
        row.calibrated_by = calibrated_by[:64]
        row.calibrated_at = now_utc

    await session.flush()

    all_verdicts = list(
        (
            await session.scalars(
                select(EvalJudgeVerdict).where(EvalJudgeVerdict.run_id == run_id)
            )
        ).all()
    )
    reviewed = [v for v in all_verdicts if v.human_verdict in VERDICT_LABELS]
    pairs = [(v.verdict, v.human_verdict) for v in reviewed]
    p_o, kappa = compute_cohens_kappa(pairs)
    case_count = len({v.eval_case_id for v in reviewed})
    defined = len({label for pair in pairs for label in pair}) > 1
    advisory = not defined or case_count < MIN_CALIBRATION_SAMPLES or kappa < KAPPA_THRESHOLD
    run.judge_kappa = kappa if defined else None
    run.judge_advisory = advisory

    await session.commit()
    return {
        "run_id": run_id,
        "sample_size": len(pairs),
        "case_count": case_count,
        "minimum_cases": MIN_CALIBRATION_SAMPLES,
        "kappa_defined": defined,
        "observed_agreement": p_o,
        "cohens_kappa": kappa,
        "advisory": advisory,
        "threshold": KAPPA_THRESHOLD,
    }
