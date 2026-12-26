"""Deterministic cross-run grading result cache keyed by (question_version, answer_sha256, rubric_version, model_fingerprint) (C3)."""
from __future__ import annotations

import hashlib
import json
import logging
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError

from app import db as app_db
from app.models.assessment import AssessmentJudgeCache
from app.ai.eval.rubric_contract import JUDGE_VERSION, AssessmentJudgeError, CriterionScore, DetectedError, Judgement, validate_judgement, validate_rubric
from app.domains.assessment.versions import digest
from app.ai.eval.rubric_judge import JUDGE_PROMPT_VERSION, LEGACY_JUDGE_PROMPT_VERSION
from app.domains.project.runtime_cfg import model_fingerprint

log = logging.getLogger("interviewbuddy.grading_cache")


def build_grading_cache_key(
    *,
    workspace_id: int | None = None,
    question_id: int,
    title: str,
    qtype: str = "open",
    rubric: dict[str, Any],
    answer_text: str,
    cfg: dict[str, Any],
    language: str | None = None,
    question_version: str | None = None,
    sandbox_evidence_hash: str | None = None,
) -> dict[str, str]:
    """Compute canonical 4-tuple + workspace + prompt metadata identifiers for deterministic grading caching."""
    validated_rubric = validate_rubric(rubric)
    qv = str(
        question_version
        or validated_rubric.get("question_version")
        or digest({"question_id": question_id, "title": title, "qtype": qtype})
    )[:64]
    answer_sha256 = hashlib.sha256(answer_text.encode("utf-8")).hexdigest()
    rubric_version = str(validated_rubric.get("rubric_version") or digest(validated_rubric))[:64]
    model_fp = str(model_fingerprint(cfg))[:64]
    prompt_version = LEGACY_JUDGE_PROMPT_VERSION if language is None else JUDGE_PROMPT_VERSION
    lang_tag = str(language or "default")[:16]
    material: dict[str, Any] = {
        "question_version": qv,
        "answer_sha256": answer_sha256,
        "rubric_version": rubric_version,
        "model_fingerprint": model_fp,
        "judge_version": JUDGE_VERSION,
        "prompt_version": prompt_version,
        "language": lang_tag,
    }
    if workspace_id is not None:
        material["workspace_id"] = int(workspace_id)
    if sandbox_evidence_hash:
        material["sandbox_evidence_hash"] = str(sandbox_evidence_hash)[:64]
    cache_key = hashlib.sha256(
        json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "cache_key": cache_key,
        "question_version": qv,
        "answer_sha256": answer_sha256,
        "rubric_version": rubric_version,
        "model_fingerprint": model_fp,
        "judge_version": JUDGE_VERSION,
        "prompt_version": prompt_version,
        "language": lang_tag,
    }


def _rehydrate_judgement(
    cached_result: dict[str, Any],
    raw_response: str | None,
    *,
    rubric: dict[str, Any],
    text: str,
    question_id: int,
    answer_revision_id: int,
) -> dict[str, Any]:
    fields: dict[str, Any]
    if isinstance(raw_response, str) and raw_response.strip():
        fields = json.loads(raw_response)
    else:
        fields = {k: deepcopy(cached_result[k]) for k in Judgement.model_fields if k in cached_result}
        fields["criterion_scores"] = [
            {
                **{k: r[k] for k in CriterionScore.model_fields if k in r},
                "score": r.get("judge_score", r["score"]),
            }
            for r in cached_result["criterion_scores"]
        ]
        fields["critical_errors"] = [
            {k: r[k] for k in DetectedError.model_fields if k in r}
            for r in cached_result.get("critical_errors", [])
        ]
    # Rebind current submission's structural IDs before running full strict validation.
    fields["question_id"] = question_id
    fields["answer_revision_id"] = answer_revision_id
    fields["rubric_version"] = rubric["rubric_version"]
    fields["judge_version"] = JUDGE_VERSION
    return validate_judgement(
        fields,
        rubric=rubric,
        text=text,
        question_id=question_id,
        answer_revision_id=answer_revision_id,
    )


async def lookup_cached_judgement(
    *,
    workspace_id: int | None = None,
    question_id: int,
    answer_revision_id: int,
    title: str,
    qtype: str = "open",
    rubric: dict[str, Any],
    text: str,
    cfg: dict[str, Any],
    language: str | None = None,
    question_version: str | None = None,
    sandbox_evidence_hash: str | None = None,
    factory=None,
) -> dict[str, Any] | None:
    """Return validated cached judgement with 0 model calls if an exact workspace + 4-tuple match exists."""
    if not isinstance(text, str) or not text.strip():
        return None
    if not all(cfg.get(k) for k in ("provider", "model", "base_url", "api_key")):
        return None
    try:
        key_info = build_grading_cache_key(
            workspace_id=workspace_id,
            question_id=question_id,
            title=title,
            qtype=qtype,
            rubric=rubric,
            answer_text=text,
            cfg=cfg,
            language=language,
            question_version=question_version,
            sandbox_evidence_hash=sandbox_evidence_hash,
        )
    except Exception:
        return None

    session_factory = factory or app_db.SessionLocal
    ws_clause = (
        AssessmentJudgeCache.workspace_id == int(workspace_id)
        if workspace_id is not None
        else AssessmentJudgeCache.workspace_id.is_(None)
    )
    try:
        async with session_factory() as db:
            row = (
                await db.execute(
                    select(AssessmentJudgeCache).where(
                        AssessmentJudgeCache.cache_key == key_info["cache_key"],
                        ws_clause,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            cached_raw = row.raw_response
            validated = _rehydrate_judgement(
                row.result_json,
                cached_raw,
                rubric=validate_rubric(rubric),
                text=text,
                question_id=question_id,
                answer_revision_id=answer_revision_id,
            )
            await db.execute(
                update(AssessmentJudgeCache)
                .where(AssessmentJudgeCache.id == row.id)
                .values(
                    hit_count=AssessmentJudgeCache.hit_count + 1,
                    last_hit_at=datetime.now(timezone.utc),
                )
            )
            await db.commit()
    except (AssessmentJudgeError, ValueError, TypeError, KeyError, SQLAlchemyError, OSError, TimeoutError) as exc:
        log.debug("grading cache lookup skipped: %s", type(exc).__name__)
        return None

    adapted_raw: str | None = None
    if isinstance(cached_raw, str):
        try:
            raw_obj = json.loads(cached_raw)
            if isinstance(raw_obj, dict):
                raw_obj["answer_revision_id"] = answer_revision_id
                adapted_raw = json.dumps(raw_obj, ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError):
            adapted_raw = None

    return {
        **validated,
        "usage": {
            "model_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cached_tokens": 0,
        },
        "request_meta": {
            "request_started": False,
            "grading_cache_hit": True,
            "grading_cache_key": key_info["cache_key"],
            "question_version": key_info["question_version"],
            "rubric_version": key_info["rubric_version"],
            "model_fingerprint": key_info["model_fingerprint"],
            "prompt_version": key_info["prompt_version"],
            "judge_version": JUDGE_VERSION,
        },
        "raw_response": adapted_raw,
    }


async def store_cached_judgement(
    *,
    workspace_id: int | None = None,
    question_id: int,
    title: str,
    qtype: str = "open",
    rubric: dict[str, Any],
    text: str,
    cfg: dict[str, Any],
    result: dict[str, Any],
    language: str | None = None,
    question_version: str | None = None,
    sandbox_evidence_hash: str | None = None,
    factory=None,
) -> bool:
    """Persist a strictly validated judgement into `assessment_judge_cache` idempotently."""
    if not isinstance(text, str) or not text.strip():
        return False
    if result.get("validation_status") != "VALID":
        return False
    if (result.get("request_meta") or {}).get("grading_cache_hit"):
        return False
    try:
        key_info = build_grading_cache_key(
            workspace_id=workspace_id,
            question_id=question_id,
            title=title,
            qtype=qtype,
            rubric=rubric,
            answer_text=text,
            cfg=cfg,
            language=language,
            question_version=question_version,
            sandbox_evidence_hash=sandbox_evidence_hash,
        )
    except Exception:
        return False

    storable = {
        k: v
        for k, v in result.items()
        if k not in ("usage", "request_meta", "raw_response")
    }
    raw_response = result.get("raw_response") if isinstance(result.get("raw_response"), str) else None
    session_factory = factory or app_db.SessionLocal
    try:
        async with session_factory() as db:
            stmt = (
                pg_insert(AssessmentJudgeCache)
                .values(
                    cache_key=key_info["cache_key"],
                    workspace_id=int(workspace_id) if workspace_id is not None else None,
                    question_version=key_info["question_version"],
                    answer_sha256=key_info["answer_sha256"],
                    rubric_version=key_info["rubric_version"],
                    model_fingerprint=key_info["model_fingerprint"],
                    judge_version=key_info["judge_version"],
                    prompt_version=key_info["prompt_version"],
                    language=key_info["language"],
                    result_json=storable,
                    raw_response=raw_response,
                    hit_count=0,
                )
                .on_conflict_do_nothing(index_elements=["cache_key"])
            )
            await db.execute(stmt)
            await db.commit()
        return True
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        log.debug("grading cache store skipped: %s", type(exc).__name__)
        return False
