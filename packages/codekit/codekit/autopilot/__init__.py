"""Pure local-first checkpointable project stage DAG engine for codekit."""
from __future__ import annotations

from codekit.autopilot import (
    chunking,
    claim_registry,
    i18n,
    prompts,
    sources,
    stage_splits,
)
from codekit.autopilot.adapter import (
    AgentAdapter,
    BillingScope,
    BudgetPolicyError,
    LLMCallResult,
    OutboundPolicyError,
    prompt_messages,
)
from codekit.autopilot.artifact_reuse import (
    _apply_claim_reviews,
    _impact_input,
    _reusable_module,
    _split_source,
    _validate_refs,
)
from codekit.autopilot.model_client import _ask
from codekit.autopilot.prompts import PROMPT_BUNDLE_VERSION, system_prompt
from codekit.autopilot.runner import _module_fingerprint, execute_stage
from codekit.autopilot.schemas import (
    MODEL_STAGES,
    PIPELINE_VERSION,
    SAFETY_POLICY_VERSION,
    SCHEMA_VERSION,
    SECTIONS,
    Candidate,
    CandidateResponse,
    Claim,
    CrossResponse,
    Explanation,
    FactType,
    ImpactResponse,
    Issue,
    ModulePlan,
    ModuleResponse,
    PathReason,
    PlanResponse,
    Ref,
    RuntimeContext,
    SectionResponse,
    StageError,
    Strict,
    TechnologyUse,
    _claim_contract,
    _json,
    _manifest_partitions,
    _provenance,
    _read_key,
    fingerprint,
)


def plan_steps(context: dict, artifacts: dict[str, dict]) -> list[dict]:
    """Retired static DAG planner stub (replaced by v3 host-native Edge Research & thick ProjectCard v1)."""
    del context, artifacts
    return []


__all__ = [
    "MODEL_STAGES",
    "PIPELINE_VERSION",
    "PROMPT_BUNDLE_VERSION",
    "SAFETY_POLICY_VERSION",
    "SCHEMA_VERSION",
    "SECTIONS",
    "AgentAdapter",
    "BillingScope",
    "BudgetPolicyError",
    "Candidate",
    "CandidateResponse",
    "Claim",
    "CrossResponse",
    "Explanation",
    "FactType",
    "ImpactResponse",
    "Issue",
    "LLMCallResult",
    "ModulePlan",
    "ModuleResponse",
    "OutboundPolicyError",
    "PathReason",
    "PlanResponse",
    "Ref",
    "RuntimeContext",
    "SectionResponse",
    "StageError",
    "Strict",
    "TechnologyUse",
    "_apply_claim_reviews",
    "_ask",
    "_claim_contract",
    "_impact_input",
    "_json",
    "_manifest_partitions",
    "_module_fingerprint",
    "_provenance",
    "_read_key",
    "_reusable_module",
    "_split_source",
    "_validate_refs",
    "chunking",
    "claim_registry",
    "execute_stage",
    "fingerprint",
    "i18n",
    "plan_steps",
    "prompt_messages",
    "prompts",
    "sources",
    "stage_splits",
    "system_prompt",
]
