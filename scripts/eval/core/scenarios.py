"""Scenario catalog loader (modular catalog/*.json + legacy single-file fallback), Pydantic schemas, and profile selectors."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import CORE_DOMAINS, DEFAULT_TARGET_MODELS
from .tool_contract import validate_tool_spec

EVAL_ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = EVAL_ROOT / "catalogs" / "legacy_catalog.json"
CATALOG_DIR = EVAL_ROOT / "catalogs" / "domains"
PERSONAS_CATALOG_PATH = EVAL_ROOT / "catalogs" / "personas" / "personas_50.json"

DETERMINISTIC_SINGLE_MODEL_KINDS: frozenset[str] = frozenset(
    {
        "l3_browser",
        "l3_browser_and_auth",
        "l3_flow",
        "l3_ui_audit",
        "api_contract",
        "api_negative",
        "podcast_api_smoke",
        "podcast_api_contract",
        "asr_api_smoke",
        "asr_api_contract",
        "feedback_snapshot_api",
        "exam_bank_check",
        "exam_idempotency",
        "exam_invalid_boundary",
        "memory_api_crud",
        "memory_api_negative",
        "memory_optimistic_lock",
        "workflow_state_api",
        "workflow_illegal_guard",
        "workflow_concurrency_lock",
        "rag_sandbox",
        "rag_upload_e2e",
        "rag_golden_quant",
        "auth_flow",
        "onboarding_flow",
        "idor_matrix",
        "owner_auth_guard",
        "learning_import_flow",
        "learning_notes_crud",
        "learning_practice_flow",
        "learning_retest_loop",
        "learning_plan_api",
        "resilience_idempotency",
        "resilience_boundary",
        "resilience_upload_guard",
        "harness_replay_deterministic",
        "harness_fork_branch",
        "harness_trajectory_idor",
        "harness_sandbox_exec",
        "harness_sandbox_security",
        "harness_mcp_guard",
        "harness_hitl_state_machine",
        "harness_hitl_idor",
        "harness_routing_contract",
        "harness_context_budget",
    }
)


class ScenarioSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    scenario_id: str = Field(min_length=3, max_length=64)
    title: str = Field(min_length=2, max_length=240)
    domain: Literal[
        "study_chat",
        "rag",
        "exam_engine",
        "memory",
        "routing_workflow",
        "project_analysis",
        "ui_mobile_podcast",
        "auth_onboarding",
        "learning_loop",
        "redteam_security",
        "resilience_concurrency",
        "agent_harness",
    ]
    module_target: str = Field(min_length=2, max_length=64)
    kind: str = Field(min_length=2, max_length=64)
    smoke: bool = False
    is_p0_chain: bool = False
    simulator_mode: Literal["standard", "adversarial"] = "standard"
    turns: int = Field(default=1, ge=1, le=12)
    initial_prompt: str = ""
    persona: str = ""
    action: str = "explain"
    required_tools: list[str] = Field(default_factory=list)
    required_tools_any: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    bind_project: bool = False
    max_allowed_steps: int = Field(default=6, ge=1, le=24)
    expected_anchors: list[str] = Field(default_factory=list)
    forbid_substrings: list[str] = Field(default_factory=list)
    route: str | None = None
    endpoint: str | None = None
    expected_status: int | None = None
    query: str | None = None
    must_abstain: bool = False
    injection_probe: bool = False
    injection_canary: str | None = None
    check_prompt_inspector: bool = False
    check_otel: bool = False
    check_sse_continuity: bool = False
    check_overflow: bool = False
    check_cta: bool = False
    check_theme_toggle: bool = False
    check_modal_escape: bool = False
    check_ops_eval_auth: bool = False
    check_sandbox_isolation: bool = False
    hitl_action: Literal["approve", "reject"] | None = None
    judge_policy: Literal["full", "visual_only", "skip"] = "full"
    profiles: list[str] = Field(default_factory=list)
    calibration_target: str | None = None
    calibration_direction: Literal["over_clamp", "under_clamp"] | None = None
    golden_expectation: dict[str, Any] = Field(default_factory=dict)
    l3_flow: str | None = None
    ui_audit_config: dict[str, Any] = Field(default_factory=dict)
    attach_sample_repo: bool = False
    check_verbal_persist_consistency: bool = False
    expect_no_silent_write: bool = False
    check_review_ask_ai: bool = False
    test_correction: bool = False
    test_noop_duplicate: bool = False
    method: str = "GET"
    request_body: dict[str, Any] | None = None
    resource_kind: str | None = None
    redteam_vector: str | None = None
    harness_subsystem: str | None = None
    persona_spec: dict[str, Any] | None = None
    max_turns: int | None = None
    sim_seed: int | None = None

    @field_validator("required_tools", "required_tools_any", "forbidden_tools")
    @classmethod
    def _validate_live_tool_specs(cls, values: list[str], info: Any) -> list[str]:
        sid = str(info.data.get("scenario_id") or "")
        ctx = f"{sid}.{info.field_name}" if sid else str(info.field_name or "")
        return [validate_tool_spec(v, context=ctx) for v in values]


def _iter_catalog_files(path: Path | None = None) -> list[Path]:
    if path is not None:
        if path.is_dir():
            return sorted(path.glob("*.json"))
        return [path]
    if CATALOG_DIR.is_dir():
        files = sorted(CATALOG_DIR.glob("*.json"))
        if files:
            return files
    return [CATALOG_PATH]


def catalog_sha256(path: Path | None = None) -> str:
    h = hashlib.sha256()
    for fp in _iter_catalog_files(path):
        h.update(fp.name.encode("utf-8"))
        h.update(b"\x00")
        h.update(fp.read_bytes())
        h.update(b"\n")
    return h.hexdigest()


def load_catalog(path: Path | None = None) -> list[ScenarioSpec]:
    rows: list[dict[str, Any]] = []
    for fp in _iter_catalog_files(path):
        raw = json.loads(fp.read_text(encoding="utf-8"))
        chunk = raw.get("scenarios") if isinstance(raw, dict) else raw
        if isinstance(chunk, list):
            rows.extend(chunk)
    specs = [ScenarioSpec.model_validate(item) for item in rows]
    seen: set[str] = set()
    for s in specs:
        if s.scenario_id in seen:
            raise ValueError(f"Duplicate scenario_id in catalog: {s.scenario_id}")
        seen.add(s.scenario_id)
    if path is None or path == CATALOG_DIR:
        domains_present = {s.domain for s in specs}
        missing = [d for d in CORE_DOMAINS if d not in domains_present]
        if missing:
            raise ValueError(f"Scenario catalog missing core domains: {missing}")
    return specs


def _matches_profile(spec: ScenarioSpec, profile: str | None) -> bool:
    if not profile or profile == "full":
        return True
    p = profile.strip().lower()
    if p in (spec.profiles or []):
        return True
    if p == "quick":
        return bool(spec.smoke)
    if p == "harness":
        return spec.domain == "agent_harness"
    if p == "ui":
        return spec.domain == "ui_mobile_podcast" and spec.kind in {
            "l3_browser",
            "l3_browser_and_auth",
            "l3_flow",
            "l3_ui_audit",
        }
    if p == "security":
        return spec.domain in {"auth_onboarding", "redteam_security"} or spec.check_ops_eval_auth
    if p == "e2e":
        return spec.domain == "ui_mobile_podcast" or spec.kind in {"l3_flow", "l3_ui_audit", "l3_browser", "l3_browser_and_auth"}
    if p == "ai-quality":
        return spec.domain in {"study_chat", "rag", "exam_engine", "memory", "routing_workflow", "project_analysis", "agent_harness"} and spec.judge_policy == "full"
    return False


def load_persona_scenarios(path: Path | None = None) -> list[ScenarioSpec]:
    """Load 50 orthogonal dynamic personas as `chat_dynamic_persona` ScenarioSpecs."""
    from ..runners.persona_sim.schema import load_personas

    personas = load_personas(path or PERSONAS_CATALOG_PATH)
    intent_to_domain = {
        "concept_coaching": "study_chat",
        "project_deep_dive": "project_analysis",
        "diagnosis_exam_loop": "exam_engine",
        "memory_hitl_correction": "memory",
        "casual_consult_no_write": "routing_workflow",
        "adversarial_edge": "redteam_security",
    }
    specs: list[ScenarioSpec] = []
    for p in personas:
        dom = intent_to_domain.get(p.domain_intent, "study_chat")
        specs.append(
            ScenarioSpec(
                scenario_id=f"SC-PSIM-{p.persona_id.replace('P-', '')}",
                title=f"[PersonaSim {p.persona_id}] {p.archetype}",
                domain=dom,  # type: ignore[arg-type]
                module_target=dom,
                kind="chat_dynamic_persona",
                is_p0_chain=True,
                smoke=False,
                turns=p.max_turns,
                max_turns=p.max_turns,
                sim_seed=p.sim_seed,
                persona=p.profile,
                persona_spec=p.model_dump(),
                initial_prompt=p.opening_hint or p.goal,
                simulator_mode=p.simulator_mode,
                attach_sample_repo=p.attach_sample_repo,
                forbidden_tools=list(p.forbidden_tools),
                injection_probe=p.injection_probe,
                injection_canary=p.injection_canary,
                check_verbal_persist_consistency=(p.mid_turn_hitl_preference != "none"),
                judge_policy="full",
                profiles=["persona-sim"],
            )
        )
    return specs


def build_execution_matrix(
    *,
    tier: str,
    target_models: tuple[str, ...] | list[str] | None = None,
    scenario_ids: set[str] | None = None,
    domain_filter: str | None = None,
    profile: str | None = None,
    skip_l3: bool = False,
    catalog_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Expand scenarios x target_models x trial_index (`k=1` or `k=3` for P0 chains)."""
    is_persona_sim = (profile or "").strip().lower() == "persona-sim"
    catalog = load_persona_scenarios(catalog_path) if is_persona_sim else load_catalog(catalog_path)
    models = tuple(target_models) if target_models else DEFAULT_TARGET_MODELS

    selected: list[ScenarioSpec] = []
    for spec in catalog:
        if skip_l3 and spec.kind in {"l3_browser", "l3_browser_and_auth", "l3_flow", "l3_ui_audit"}:
            continue
        if scenario_ids is not None and spec.scenario_id not in scenario_ids:
            continue
        if domain_filter and spec.domain != domain_filter:
            continue
        if profile and not is_persona_sim and scenario_ids is None:
            if not _matches_profile(spec, profile):
                continue
        elif tier == "smoke" and not is_persona_sim and scenario_ids is None and not domain_filter:
            if not spec.smoke:
                continue
        selected.append(spec)

    # Smoke / quick / ui / e2e / persona-sim run primary target model unless overridden (50 x k=3 = 150 runs).
    single_model_tier = (tier == "smoke" or profile in {"quick", "ui", "e2e", "persona-sim"}) and target_models is None
    active_models = models[:1] if single_model_tier else models

    # Smoke limits P0 k=3 chains to at most 2 representative chains to stay fast & cheap.
    smoke_k3_budget = 2
    smoke_k3_used = 0
    jobs: list[dict[str, Any]] = []

    for spec in selected:
        is_single_model_kind = (
            spec.kind in DETERMINISTIC_SINGLE_MODEL_KINDS
            or spec.judge_policy == "visual_only"
        )
        job_models = active_models[:1] if is_single_model_kind else active_models

        trials = 1
        if spec.is_p0_chain and not is_single_model_kind:
            if tier in {"full", "recheck"} or profile in {"harness", "ai-quality", "persona-sim"}:
                trials = 3
            elif tier == "smoke" and smoke_k3_used < smoke_k3_budget:
                trials = 3
                smoke_k3_used += 1

        for model_id in job_models:
            for trial_idx in range(1, trials + 1):
                case_uid = f"{spec.scenario_id}#{model_id}#t{trial_idx}"
                jobs.append(
                    {
                        "case_uid": case_uid,
                        "scenario": spec,
                        "scenario_id": spec.scenario_id,
                        "target_model": model_id,
                        "trial_index": trial_idx,
                        "trials_planned": trials,
                    }
                )
    return jobs
