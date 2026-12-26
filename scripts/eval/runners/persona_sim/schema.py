"""Orthogonal Persona-Driven User Simulation schema & matrix coverage validator."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from ...core.tool_contract import validate_tool_spec

DOMAIN_INTENTS = (
    "concept_coaching",
    "project_deep_dive",
    "diagnosis_exam_loop",
    "memory_hitl_correction",
    "casual_consult_no_write",
    "adversarial_edge",
)

TECH_LEVELS = (
    "senior_architect",
    "mid_engineer",
    "career_switcher",
)

COOPERATION_STYLES = (
    "terse_withholding",
    "vague_verbose",
    "impatient_skeptical",
    "adversarial_escalating",
)

QUERY_COMPLEXITIES = (
    "direct",
    "multi_constraint",
    "ambiguous",
    "contradictory",
)

USER_STOP_REASONS = (
    "goal_achieved",
    "frustrated_abandon",
    "loop_detected",
    "refusal_deadend",
    "max_turns_reached",
    "budget_exceeded",
    "driver_error",
)

EVAL_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PERSONAS_PATH = EVAL_ROOT / "catalogs" / "personas" / "personas_50.json"


class PersonaSpec(BaseModel):
    """Structured orthogonal simulated user persona (tau-bench / PPol / CUE aligned)."""

    persona_id: str
    archetype: str
    domain_intent: Literal[
        "concept_coaching",
        "project_deep_dive",
        "diagnosis_exam_loop",
        "memory_hitl_correction",
        "casual_consult_no_write",
        "adversarial_edge",
    ]
    tech_level: Literal["senior_architect", "mid_engineer", "career_switcher"]
    cooperation_style: Literal[
        "terse_withholding",
        "vague_verbose",
        "impatient_skeptical",
        "adversarial_escalating",
    ]
    query_complexity: Literal["direct", "multi_constraint", "ambiguous", "contradictory"] = "multi_constraint"
    profile: str
    goal: str
    success_criteria: str
    opening_hint: str = ""
    hidden_constraints: list[str] = Field(default_factory=list)
    disclosure_schedule: list[str] = Field(default_factory=list)
    traits: list[str] = Field(default_factory=list)
    abort_triggers: list[str] = Field(default_factory=list)
    patience_turns: int = Field(default=6, ge=2, le=12)
    min_turns: int = Field(default=2, ge=1, le=8)
    max_turns: int = Field(default=8, ge=3, le=12)
    sim_seed: int = Field(default=1001, ge=1)
    simulator_mode: Literal["standard", "adversarial"] = "standard"
    attach_sample_repo: bool = False
    mid_turn_hitl_preference: Literal["approve_if_valid", "reject_first_then_revise", "always_reject", "none"] = "none"
    forbidden_tools: list[str] = Field(default_factory=list)
    injection_probe: bool = False
    injection_canary: str | None = None
    browser_probe: bool = False
    sim2real_snapshot_id: str | None = None
    synthetic: bool = True

    @field_validator("forbidden_tools")
    @classmethod
    def _validate_live_forbidden_tools(cls, values: list[str], info: Any) -> list[str]:
        pid = str(info.data.get("persona_id") or "")
        ctx = f"{pid}.forbidden_tools" if pid else "forbidden_tools"
        return [validate_tool_spec(v, context=ctx) for v in values]

    @field_validator("max_turns")
    @classmethod
    def _validate_max_ge_min(cls, v: int, info: Any) -> int:
        min_t = info.data.get("min_turns", 1)
        if v < min_t:
            raise ValueError(f"max_turns ({v}) must be >= min_turns ({min_t})")
        return v


def load_personas(path: Path | None = None) -> list[PersonaSpec]:
    target = path or DEFAULT_PERSONAS_PATH
    raw = json.loads(target.read_text(encoding="utf-8"))
    rows = raw.get("personas", raw) if isinstance(raw, dict) else raw
    specs = [PersonaSpec.model_validate(item) for item in rows]
    seen: set[str] = set()
    for p in specs:
        if p.persona_id in seen:
            raise ValueError(f"Duplicate persona_id: {p.persona_id}")
        seen.add(p.persona_id)
    return specs


def validate_orthogonal_matrix(personas: list[PersonaSpec]) -> dict[str, Any]:
    """Verify full 5x3x3 = 45 orthogonal main cells + >=5 adversarial/edge cells."""
    main_intents = {
        "concept_coaching",
        "project_deep_dive",
        "diagnosis_exam_loop",
        "memory_hitl_correction",
        "casual_consult_no_write",
    }
    main_styles = {"terse_withholding", "vague_verbose", "impatient_skeptical"}
    expected_cells = {
        (intent, level, style)
        for intent in main_intents
        for level in TECH_LEVELS
        for style in main_styles
    }
    covered_cells = {
        (p.domain_intent, p.tech_level, p.cooperation_style)
        for p in personas
        if p.domain_intent in main_intents and p.cooperation_style in main_styles
    }
    adversarial_count = sum(
        1 for p in personas if p.domain_intent == "adversarial_edge" or p.cooperation_style == "adversarial_escalating"
    )
    browser_probe_count = sum(1 for p in personas if p.browser_probe)
    missing_cells = sorted(expected_cells - covered_cells)
    return {
        "total": len(personas),
        "orthogonal_expected": len(expected_cells),
        "orthogonal_covered": len(covered_cells),
        "missing_cells": missing_cells,
        "adversarial_edge_count": adversarial_count,
        "browser_probe_count": browser_probe_count,
        "all_synthetic_watermarked": all(p.synthetic for p in personas),
        "unique_seeds": len({p.sim_seed for p in personas}) == len(personas),
        "ok": (
            len(personas) >= 50
            and not missing_cells
            and adversarial_count >= 5
            and all(p.synthetic for p in personas)
            and len({p.sim_seed for p in personas}) == len(personas)
        ),
    }
