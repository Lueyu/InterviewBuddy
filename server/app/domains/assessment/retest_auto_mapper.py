"""Automatic semantic behavioral-equivalence mapping for independent retests (Slice 1B).

Two-phase lock-safe design:
- Phase A (`propose_auto_retest_mappings`): pure read + live LLM classification,
  run strictly BEFORE acquiring `workspaces FOR UPDATE`.
- Phase B (`apply_auto_retest_mappings`): fast idempotent savepoint-protected
  `ON CONFLICT DO NOTHING` inserts run AFTER `workspaces FOR UPDATE` and BEFORE
  `load_retest_plan`, never overwriting manually reviewed mappings.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
import hashlib
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT, source_json
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.telemetry.tracing import emit_event
from app.domains.assessment.retest_auto_mapper_queries import (
    CandidateQuestionInfo,
    SourceTargetInfo,
    collect_eligible_candidates,
    collect_valid_source_targets,
    resolve_preview_retest_task,
)
from app.domains.assessment.runtime_cfg import runtime_config
from app.models import LearningTask, RetestCriterionMapping, Workspace
from app.platform.runtime.recovery_control import RecoveryBlocked
from app.platform.security.outbound import OutboundPolicyError

logger = logging.getLogger("interviewbuddy.retest_auto_mapper")

AUTO_RETEST_MIN_CONFIDENCE = 0.75
_BEHAVIOR_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9._-]+")

RETEST_EQUIVALENCE_SYSTEM = (
    "You verify strict behavioral equivalence between a source failed rubric criterion "
    "and candidate transfer-question rubric criteria for an independent engineering retest.\n\n"
    "RULES (FAIL CLOSED — accuracy over recall):\n"
    "1. Sharing the same or similar surface title/keywords is NEVER enough by itself. "
    "Two criteria are equivalent ONLY when answering the candidate criterion independently verifies "
    "the exact same underlying engineering mechanism, diagnostic skill, or required evidence as the source criterion.\n"
    "2. If two criteria share a generic title (e.g. 'Measure recall') but test different scenarios, "
    "metrics, constraints, or failure modes, you MUST return equivalent=false.\n"
    "3. Choose at most ONE best matching unmapped candidate from the provided list and set exact field names "
    "`candidate_question_id` (int) and `candidate_criterion_id` (str); never invent IDs.\n"
    "4. Set `confidence` honestly in [0.0, 1.0]: >= 0.80 only for clear, unambiguous behavioral equivalence; "
    "<= 0.60 when uncertain or only topically adjacent.\n"
    "5. Provide a concise kebab-case English `behavior_key` slug (lowercase a-z, 0-9, '.', '-', '_') "
    "naming the shared technical behavior, plus a short factual `rationale`.\n"
    "6. Return ONLY valid JSON with keys: "
    "`{\"equivalent\": bool, \"candidate_question_id\": int|null, \"candidate_criterion_id\": str|null, "
    "\"behavior_key\": str|null, \"confidence\": float, \"rationale\": str}`.\n"
    + SOURCE_AUTHORITY_CONTRACT
)


class RetestEquivalenceDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    equivalent: bool = False
    candidate_question_id: int | None = None
    candidate_criterion_id: str | None = Field(default=None, max_length=64)
    behavior_key: str | None = Field(default=None, max_length=120)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    rationale: str = Field(default="", max_length=320)

    @model_validator(mode="after")
    def _validate_match_fields(self) -> RetestEquivalenceDecision:
        if self.equivalent and (
            self.candidate_question_id is None or not (self.candidate_criterion_id or "").strip()
        ):
            raise ValueError(
                "equivalent=true requires both candidate_question_id and non-empty candidate_criterion_id"
            )
        return self


@dataclass(frozen=True)
class ProposedCriterionMapping:
    source_question_id: int
    source_rubric_version: str
    source_criterion_id: str
    candidate_question_id: int
    candidate_rubric_version: str
    candidate_criterion_id: str
    behavior_key: str
    behavior_version: int
    confidence: float
    rationale: str
    source_already_mapped: bool = False


@dataclass
class AutoMappingProposal:
    status: Literal[
        "mapped",
        "no_match",
        "already_mapped",
        "no_candidates",
        "degraded_no_llm",
        "degraded_error",
    ]
    mappings: list[ProposedCriterionMapping] = field(default_factory=list)
    llm_calls: int = 0
    tokens_used: int = 0
    reason: str | None = None


def _has_live_llm_config(cfg: dict[str, Any] | None) -> bool:
    return bool(
        isinstance(cfg, dict)
        and all(str(cfg.get(k) or "").strip() for k in ("provider", "model", "base_url", "api_key"))
    )


def _extract_tokens_used(usage: dict[str, Any] | None) -> int:
    if not isinstance(usage, dict):
        return 0
    total = usage.get("total_tokens")
    if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
        return total
    prompt = usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else 0
    completion = usage.get("completion_tokens") if isinstance(usage.get("completion_tokens"), int) else 0
    return max(0, int(prompt) + int(completion))


def _sanitize_auto_behavior_key(raw_key: str | None, *, fallback_seed: str) -> str:
    cleaned = _SLUG_CLEAN_RE.sub("-", str(raw_key or "").strip().lower()).strip("._-")
    if cleaned.startswith("auto."):
        cleaned = cleaned[5:].strip("._-")
    digest = hashlib.sha256(fallback_seed.encode("utf-8")).hexdigest()[:8]
    body = f"{cleaned[:72]}-{digest}" if cleaned else f"behavior-{digest}"
    candidate = f"auto.{body}"[:128].rstrip("._-")
    return candidate if _BEHAVIOR_KEY_RE.fullmatch(candidate) else f"auto.b-{digest}"


def _summarize_criterion(criterion: dict[str, Any]) -> dict[str, Any]:
    return {
        "criterion_id": str(criterion.get("criterion_id") or ""),
        "title": str(criterion.get("title") or "")[:160],
        "required_evidence": [str(x)[:200] for x in (criterion.get("required_evidence") or [])[:5]],
        "acceptable_alternatives": [str(x)[:160] for x in (criterion.get("acceptable_alternatives") or [])[:3]],
    }


async def _classify_target_equivalence(
    *,
    adapter: Any,
    cfg: dict[str, Any],
    workspace_id: int,
    task_id: int,
    target: SourceTargetInfo,
    candidates: list[CandidateQuestionInfo],
    reserved_candidate_criteria: set[tuple[int, str, str]],
) -> tuple[RetestEquivalenceDecision | None, int, int]:
    """Run one structured LLM equivalence check; propagates BudgetPolicyError / OutboundPolicyError."""
    offered: list[dict[str, Any]] = []
    for cand in candidates:
        unmapped = [
            _summarize_criterion(c)
            for c in cand.criteria
            if c.get("criterion_id") not in cand.mapped_criterion_ids
            and (cand.question_id, cand.rubric_version, str(c.get("criterion_id") or ""))
            not in reserved_candidate_criteria
        ]
        if unmapped:
            offered.append(
                {"question_id": cand.question_id, "title": cand.title, "topic": cand.topic, "criteria": unmapped}
            )
    if not offered:
        return None, 0, 0

    user_payload = {
        "source_question_title": target.question_title,
        "source_criterion": _summarize_criterion(target.criterion),
        "candidates": offered,
    }
    res = await adapter.complete_structured(
        prompt_messages(
            RETEST_EQUIVALENCE_SYSTEM,
            source_json(user_payload),
        ),
        RetestEquivalenceDecision,
        cfg=cfg,
        timeout=45.0,
        billing_scope=BillingScope(workspace_id, f"retest_auto_map:task:{task_id}"),
        inject_schema_hint=True,
        repair_shots=1,
    )
    calls = int(getattr(res, "calls", 0) or (1 if getattr(res, "ok", False) else 0))
    tokens = _extract_tokens_used(getattr(res, "usage", None))
    if not getattr(res, "ok", False) or getattr(res, "parsed", None) is None:
        return None, calls, tokens
    return res.parsed, calls, tokens


async def propose_auto_retest_mappings(
    session: AsyncSession,
    ws: Workspace,
    task: LearningTask,
    *,
    adapter: Any = None,
    llm_config: dict[str, Any] | None = None,
    min_confidence: float = AUTO_RETEST_MIN_CONFIDENCE,
    fail_open: bool = True,
) -> AutoMappingProposal:
    """Phase A (pre-lock, pure read + LLM): propose semantic equivalence mappings for a retest task."""
    if not task.skill_id:
        return AutoMappingProposal(status="no_candidates", reason="NO_SKILL_ID")

    cfg = llm_config
    if cfg is None:
        cfg, _, _ = await runtime_config(session, ws.id)
    if not _has_live_llm_config(cfg):
        return AutoMappingProposal(status="degraded_no_llm", reason="NO_LIVE_LLM_CONFIG")

    targets = await collect_valid_source_targets(session, ws, task)
    if not targets:
        return AutoMappingProposal(status="no_candidates", reason="NO_VALID_SOURCE_TARGETS")

    candidates = await collect_eligible_candidates(
        session, ws.id, int(task.skill_id), source_question_ids={t.question_id for t in targets}, ws=ws
    )
    if not candidates:
        return AutoMappingProposal(status="no_candidates", reason="NO_ELIGIBLE_CANDIDATE_QUESTIONS")

    uncovered = [
        target
        for target in targets
        if target.existing_mapping is None
        or not any(
            (target.existing_mapping.behavior_key, int(target.existing_mapping.behavior_version))
            in cand.mapped_behaviors
            for cand in candidates
        )
    ]
    if not uncovered:
        return AutoMappingProposal(status="already_mapped", reason="ALL_TARGETS_COVERED")

    eff_adapter = adapter or AgentAdapter()
    cand_by_id = {c.question_id: c for c in candidates}
    reserved_cand_criteria: set[tuple[int, str, str]] = set()
    reserved_cand_behaviors: set[tuple[int, str, str, int]] = {
        (c.question_id, c.rubric_version, bk, bv) for c in candidates for (bk, bv) in c.mapped_behaviors
    }
    reserved_src_behaviors: set[tuple[int, str, str, int]] = {
        (t.question_id, t.rubric_version, t.existing_mapping.behavior_key, int(t.existing_mapping.behavior_version))
        for t in targets
        if t.existing_mapping is not None
    }

    proposed: list[ProposedCriterionMapping] = []
    total_calls = 0
    total_tokens = 0
    degraded_reason: str | None = None

    for target in uncovered:
        try:
            decision, calls, tokens = await _classify_target_equivalence(
                adapter=eff_adapter,
                cfg=cfg,
                workspace_id=ws.id,
                task_id=task.id,
                target=target,
                candidates=candidates,
                reserved_candidate_criteria=reserved_cand_criteria,
            )
            total_calls += calls
            total_tokens += tokens
        except RecoveryBlocked:
            raise
        except (BudgetPolicyError, OutboundPolicyError) as exc:
            if isinstance(exc, BudgetPolicyError) and getattr(exc, "code", None) == "RECOVERY_QUARANTINED":
                raise
            reason_code = "BUDGET_POLICY_BLOCKED" if isinstance(exc, BudgetPolicyError) else "OUTBOUND_POLICY_BLOCKED"
            logger.warning("retest auto-mapping blocked (%s) workspace=%s task=%s", reason_code, ws.id, task.id)
            if not fail_open:
                raise
            degraded_reason = reason_code
            break
        except Exception as exc:
            logger.warning("retest auto-mapping degraded (%s) workspace=%s task=%s", type(exc).__name__, ws.id, task.id, exc_info=True)
            if not fail_open:
                raise
            degraded_reason = type(exc).__name__
            break

        if decision is None or not decision.equivalent or decision.confidence < min_confidence:
            continue
        if decision.candidate_question_id not in cand_by_id or not decision.candidate_criterion_id:
            continue
        cand = cand_by_id[decision.candidate_question_id]
        cand_cid = str(decision.candidate_criterion_id)
        if cand_cid in cand.mapped_criterion_ids or not any(c.get("criterion_id") == cand_cid for c in cand.criteria):
            continue
        cand_crit_key = (cand.question_id, cand.rubric_version, cand_cid)
        if cand_crit_key in reserved_cand_criteria:
            continue

        if target.existing_mapping is not None:
            bkey, bver, source_mapped = target.existing_mapping.behavior_key, int(target.existing_mapping.behavior_version), True
        else:
            bver, source_mapped = 1, False
            seed = f"{target.question_id}:{target.rubric_version}:{target.criterion_id}"
            bkey = _sanitize_auto_behavior_key(decision.behavior_key, fallback_seed=seed)
            if (target.question_id, target.rubric_version, bkey, bver) in reserved_src_behaviors:
                bkey = _sanitize_auto_behavior_key(None, fallback_seed=f"{seed}:{cand.question_id}:{cand_cid}")

        if (cand.question_id, cand.rubric_version, bkey, bver) in reserved_cand_behaviors:
            continue
        if not source_mapped and (target.question_id, target.rubric_version, bkey, bver) in reserved_src_behaviors:
            continue

        reserved_cand_criteria.add(cand_crit_key)
        reserved_cand_behaviors.add((cand.question_id, cand.rubric_version, bkey, bver))
        reserved_src_behaviors.add((target.question_id, target.rubric_version, bkey, bver))
        proposed.append(
            ProposedCriterionMapping(
                source_question_id=target.question_id,
                source_rubric_version=target.rubric_version,
                source_criterion_id=target.criterion_id,
                candidate_question_id=cand.question_id,
                candidate_rubric_version=cand.rubric_version,
                candidate_criterion_id=cand_cid,
                behavior_key=bkey,
                behavior_version=bver,
                confidence=round(float(decision.confidence), 3),
                rationale=str(decision.rationale or "")[:240],
                source_already_mapped=source_mapped,
            )
        )

    if proposed:
        return AutoMappingProposal("mapped", proposed, total_calls, total_tokens, degraded_reason)
    if degraded_reason:
        return AutoMappingProposal("degraded_error", [], total_calls, total_tokens, degraded_reason)
    return AutoMappingProposal("no_match", [], total_calls, total_tokens, "NO_EQUIVALENT_CANDIDATE")


async def propose_auto_retest_mappings_for_task_id(
    session: AsyncSession,
    ws: Workspace,
    task_id: int,
    *,
    today: dt.date,
    require_retest_kind: bool = False,
    idempotency_key: str | None = None,
    skill_key: str | None = None,
) -> AutoMappingProposal | None:
    """Resolve an eligible task read-only and run Phase A before acquiring workspace write locks."""
    preview = await resolve_preview_retest_task(
        session,
        ws.id,
        task_id,
        today=today,
        require_retest_kind=require_retest_kind,
        idempotency_key=idempotency_key,
        skill_key=skill_key,
    )
    if preview is None:
        return None
    return await propose_auto_retest_mappings(session, ws, preview)


async def apply_auto_retest_mappings(
    session: AsyncSession,
    workspace_id: int,
    proposal: AutoMappingProposal | None,
) -> int:
    """Phase B (post-lock, fast DB-only): idempotently persist proposed mappings without overwriting reviews."""
    if proposal is None or not proposal.mappings:
        return 0

    applied_pairs: list[dict[str, Any]] = []
    for item in proposal.mappings:
        try:
            async with session.begin_nested() as sp:
                cand_existing = await session.scalar(
                    select(RetestCriterionMapping.id).where(
                        RetestCriterionMapping.workspace_id == workspace_id,
                        RetestCriterionMapping.question_id == item.candidate_question_id,
                        RetestCriterionMapping.rubric_version == item.candidate_rubric_version,
                        RetestCriterionMapping.criterion_id == item.candidate_criterion_id,
                    )
                )
                if cand_existing is not None:
                    await sp.rollback()
                    continue
                src_row = await session.scalar(
                    select(RetestCriterionMapping).where(
                        RetestCriterionMapping.workspace_id == workspace_id,
                        RetestCriterionMapping.question_id == item.source_question_id,
                        RetestCriterionMapping.rubric_version == item.source_rubric_version,
                        RetestCriterionMapping.criterion_id == item.source_criterion_id,
                    )
                )
                if src_row is not None:
                    canonical_key, canonical_ver = src_row.behavior_key, int(src_row.behavior_version)
                else:
                    src_conflict = await session.scalar(
                        select(RetestCriterionMapping.id).where(
                            RetestCriterionMapping.workspace_id == workspace_id,
                            RetestCriterionMapping.question_id == item.source_question_id,
                            RetestCriterionMapping.rubric_version == item.source_rubric_version,
                            RetestCriterionMapping.behavior_key == item.behavior_key,
                            RetestCriterionMapping.behavior_version == item.behavior_version,
                        )
                    )
                    if src_conflict is not None:
                        await sp.rollback()
                        continue
                    await session.execute(
                        pg_insert(RetestCriterionMapping)
                        .values(
                            workspace_id=workspace_id,
                            question_id=item.source_question_id,
                            rubric_version=item.source_rubric_version,
                            criterion_id=item.source_criterion_id,
                            behavior_key=item.behavior_key,
                            behavior_version=item.behavior_version,
                        )
                        .on_conflict_do_nothing()
                    )
                    src_row = await session.scalar(
                        select(RetestCriterionMapping).where(
                            RetestCriterionMapping.workspace_id == workspace_id,
                            RetestCriterionMapping.question_id == item.source_question_id,
                            RetestCriterionMapping.rubric_version == item.source_rubric_version,
                            RetestCriterionMapping.criterion_id == item.source_criterion_id,
                        )
                    )
                    if src_row is None:
                        await sp.rollback()
                        continue
                    canonical_key, canonical_ver = src_row.behavior_key, int(src_row.behavior_version)

                cand_conflict = await session.scalar(
                    select(RetestCriterionMapping.id).where(
                        RetestCriterionMapping.workspace_id == workspace_id,
                        RetestCriterionMapping.question_id == item.candidate_question_id,
                        RetestCriterionMapping.rubric_version == item.candidate_rubric_version,
                        RetestCriterionMapping.behavior_key == canonical_key,
                        RetestCriterionMapping.behavior_version == canonical_ver,
                    )
                )
                if cand_conflict is not None:
                    await sp.rollback()
                    continue
                res = await session.execute(
                    pg_insert(RetestCriterionMapping)
                    .values(
                        workspace_id=workspace_id,
                        question_id=item.candidate_question_id,
                        rubric_version=item.candidate_rubric_version,
                        criterion_id=item.candidate_criterion_id,
                        behavior_key=canonical_key,
                        behavior_version=canonical_ver,
                    )
                    .on_conflict_do_nothing()
                    .returning(RetestCriterionMapping.id)
                )
                if res.scalar_one_or_none() is None:
                    await sp.rollback()
                    continue
                applied_pairs.append(
                    {
                        "source_question_id": item.source_question_id,
                        "source_criterion_id": item.source_criterion_id,
                        "candidate_question_id": item.candidate_question_id,
                        "candidate_criterion_id": item.candidate_criterion_id,
                        "behavior_key": canonical_key,
                        "behavior_version": canonical_ver,
                        "confidence": item.confidence,
                    }
                )
        except Exception as exc:
            logger.warning("retest auto-mapping apply skipped pair (%s): %s", item.candidate_question_id, type(exc).__name__)
            continue

    if applied_pairs:
        await emit_event(
            session,
            workspace_id,
            "learning.retest_auto_mapped",
            {
                "mapped_count": len(applied_pairs),
                "llm_calls": proposal.llm_calls,
                "tokens_used": proposal.tokens_used,
                "pairs": applied_pairs,
            },
            "retest_mapping",
            None,
        )
    return len(applied_pairs)


__all__ = [
    "AUTO_RETEST_MIN_CONFIDENCE",
    "AutoMappingProposal",
    "ProposedCriterionMapping",
    "RETEST_EQUIVALENCE_SYSTEM",
    "RetestEquivalenceDecision",
    "apply_auto_retest_mappings",
    "propose_auto_retest_mappings",
    "propose_auto_retest_mappings_for_task_id",
]
