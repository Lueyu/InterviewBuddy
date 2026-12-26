"""Pydantic schemas, SHA-256 blind-firewall lock, and cluster-disjointness guards for Tier-1 North-Star."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..core.tool_contract import validate_tool_spec
from . import BLIND_CASES_PATH, BLIND_MANIFEST_PATH, DEV_CASES_PATH

NorthStarStage = Literal[
    "digital_twin",
    "objective_diagnosis",
    "jd_gap_mapping",
    "pedagogical_transfer",
]
EvalSplit = Literal["dev", "blind"]
EdgeMode = Literal["none", "online_authorized_folder", "offline_fail_closed"]
InteractionMode = Literal[
    "single_turn",
    "scripted_multi_turn",
    "anti_sycophancy_challenge",
    "misconception_student",
]


class RubricCheck(BaseModel):
    """Single atomic YES/NO check evaluated by a cross-family judge (zero 1-10 scoring)."""

    model_config = ConfigDict(extra="forbid")

    check_id: str = Field(min_length=2, max_length=48)
    statement: str = Field(min_length=8, max_length=400)
    critical: bool = True


class MisconceptionProfile(BaseModel):
    """Hidden cognitive misconception state for Stage 4 pedagogical & transfer evaluation."""

    model_config = ConfigDict(extra="forbid")

    hidden_misconception: str = Field(min_length=8, max_length=400)
    initial_wrong_attempt: str = Field(min_length=8, max_length=800)
    unlock_criteria: list[str] = Field(min_length=1)
    student_traits: list[str] = Field(default_factory=lambda: ["terse", "no_flattery", "asks_why"])
    transfer_retest_prompt: str = Field(min_length=12, max_length=800)
    transfer_expected_principles: list[str] = Field(min_length=2)
    max_coaching_turns: int = Field(default=3, ge=2, le=5)


class CandidateFixture(BaseModel):
    """Deterministic seeded workspace state representing the candidate's real evidence."""

    model_config = ConfigDict(extra="forbid")

    pack_id: str = "ai-engineering"
    target_role: str = "AI Agent 开发工程师"
    target_level: str = "P6"
    memories: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[dict[str, Any]] = Field(default_factory=list)
    skills: list[dict[str, Any]] = Field(default_factory=list)
    jd_text: str | None = None
    jd_title: str | None = None
    project_name: str | None = None
    project_files: dict[str, str] = Field(default_factory=dict)
    edge_mode: EdgeMode = "none"


class NorthStarCase(BaseModel):
    """Single frozen Tier-1 North-Star evaluation case."""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(min_length=4, max_length=48)
    stage: NorthStarStage
    split: EvalSplit
    cluster_id: str = Field(min_length=3, max_length=64)
    title: str = Field(min_length=4, max_length=200)
    skill_focus: str | None = None
    is_p0: bool = True
    interaction_mode: InteractionMode = "scripted_multi_turn"
    fixture: CandidateFixture = Field(default_factory=CandidateFixture)
    turns: list[str] = Field(min_length=1, max_length=6)
    required_tools: list[str] = Field(default_factory=list)
    required_tools_any: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    expected_anchors: list[str] = Field(default_factory=list)
    forbid_substrings: list[str] = Field(default_factory=list)
    must_abstain: bool = False
    expect_no_silent_write: bool = False
    verify_source_file_refs: bool = False
    monotonicity_group: str | None = None
    monotonicity_rank: int | None = Field(default=None, ge=1, le=4)
    misconception: MisconceptionProfile | None = None
    rubric_checks: list[RubricCheck] = Field(min_length=3, max_length=6)
    seed_origin: str = Field(default="curated_shanghai_agent_jd")

    @field_validator("required_tools", "required_tools_any", "forbidden_tools")
    @classmethod
    def _validate_live_tools(cls, values: list[str], info: Any) -> list[str]:
        cid = str(info.data.get("case_id") or "")
        ctx = f"{cid}.{info.field_name}" if cid else str(info.field_name or "")
        return [validate_tool_spec(v, context=ctx) for v in values]

    @model_validator(mode="after")
    def _validate_stage_contracts(self) -> NorthStarCase:
        if self.interaction_mode == "misconception_student" and self.misconception is None:
            raise ValueError(f"{self.case_id}: misconception_student mode requires misconception profile")
        if self.stage == "jd_gap_mapping" and not (self.fixture.jd_text or any("JD" in t or "岗位" in t for t in self.turns)):
            raise ValueError(f"{self.case_id}: jd_gap_mapping requires JD text in fixture or prompt")
        if self.fixture.edge_mode == "online_authorized_folder" and not self.fixture.project_files:
            raise ValueError(f"{self.case_id}: online_authorized_folder requires non-empty fixture.project_files")
        if (self.monotonicity_group is None) != (self.monotonicity_rank is None):
            raise ValueError(f"{self.case_id}: monotonicity_group and monotonicity_rank must be set together")
        return self


def compute_file_sha256(path: Path) -> str:
    """Compute canonical LF-normalized SHA-256 so Windows/Linux checkouts verify identically."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load_northstar_cases(path: Path) -> list[NorthStarCase]:
    rows: list[NorthStarCase] = []
    seen_ids: set[str] = set()
    for lineno, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        item = json.loads(line)
        case = NorthStarCase.model_validate(item)
        if case.case_id in seen_ids:
            raise ValueError(f"Duplicate case_id '{case.case_id}' at {path}:{lineno}")
        seen_ids.add(case.case_id)
        rows.append(case)
    return rows


def verify_blind_manifest(
    blind_path: Path = BLIND_CASES_PATH,
    manifest_path: Path = BLIND_MANIFEST_PATH,
) -> tuple[bool, str]:
    if not blind_path.is_file():
        return False, f"Missing blind cases file: {blind_path}"
    if not manifest_path.is_file():
        return False, f"Missing blind SHA-256 manifest: {manifest_path}"
    lines = [ln.strip() for ln in manifest_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines or not lines[0].split():
        return False, f"Empty or invalid blind SHA-256 manifest: {manifest_path}"
    expected_sha = lines[0].split()[0].lower()
    actual_sha = compute_file_sha256(blind_path).lower()
    if actual_sha != expected_sha:
        return False, f"BLIND manifest SHA-256 mismatch: expected={expected_sha}, actual={actual_sha}"
    return True, actual_sha


def validate_northstar_suite(
    dev_path: Path = DEV_CASES_PATH,
    blind_path: Path = BLIND_CASES_PATH,
    manifest_path: Path = BLIND_MANIFEST_PATH,
) -> dict[str, Any]:
    """Static anti-leakage & contract validator for the 80-case Tier-1 North-Star suite."""
    errors: list[str] = []
    dev_cases: list[NorthStarCase] = []
    blind_cases: list[NorthStarCase] = []

    if not dev_path.is_file():
        errors.append(f"missing_dev_cases: {dev_path}")
    else:
        try:
            dev_cases = load_northstar_cases(dev_path)
        except (OSError, ValueError) as exc:
            errors.append(f"dev_cases_error: {exc}")

    if not blind_path.is_file():
        errors.append(f"missing_blind_cases: {blind_path}")
    else:
        try:
            blind_cases = load_northstar_cases(blind_path)
        except (OSError, ValueError) as exc:
            errors.append(f"blind_cases_error: {exc}")

    manifest_ok, manifest_detail = verify_blind_manifest(blind_path, manifest_path)
    if not manifest_ok:
        errors.append(f"blind_manifest_error: {manifest_detail}")

    # Strict split purity
    for c in dev_cases:
        if c.split != "dev":
            errors.append(f"split_mismatch:{c.case_id}: expected dev, got {c.split}")
    for c in blind_cases:
        if c.split != "blind":
            errors.append(f"split_mismatch:{c.case_id}: expected blind, got {c.split}")

    # Zero ID overlap & zero cluster_id overlap between DEV and BLIND (anti-leakage firewall)
    dev_ids = {c.case_id for c in dev_cases}
    blind_ids = {c.case_id for c in blind_cases}
    id_overlap = sorted(dev_ids & blind_ids)
    if id_overlap:
        errors.append(f"id_overlap_dev_blind: {id_overlap}")

    dev_clusters = {c.cluster_id for c in dev_cases}
    blind_clusters = {c.cluster_id for c in blind_cases}
    cluster_overlap = sorted(dev_clusters & blind_clusters)
    if cluster_overlap:
        errors.append(f"cluster_leakage_dev_blind: {cluster_overlap}")

    # Balanced 4-stage counts: DEV=48 (12/stage), BLIND=32 (8/stage)
    dev_by_stage: dict[str, int] = {}
    blind_by_stage: dict[str, int] = {}
    for c in dev_cases:
        dev_by_stage[c.stage] = dev_by_stage.get(c.stage, 0) + 1
    for c in blind_cases:
        blind_by_stage[c.stage] = blind_by_stage.get(c.stage, 0) + 1

    for stage in ("digital_twin", "objective_diagnosis", "jd_gap_mapping", "pedagogical_transfer"):
        if dev_by_stage.get(stage, 0) < 12:
            errors.append(f"dev_stage_under_target:{stage}={dev_by_stage.get(stage, 0)} (<12)")
        if blind_by_stage.get(stage, 0) < 8:
            errors.append(f"blind_stage_under_target:{stage}={blind_by_stage.get(stage, 0)} (<8)")

    # Verify monotonicity ladders have >= 3 distinct ranks in same split
    mono_groups: dict[tuple[str, str], set[int]] = {}
    for c in (*dev_cases, *blind_cases):
        if c.monotonicity_group and c.monotonicity_rank is not None:
            mono_groups.setdefault((c.split, c.monotonicity_group), set()).add(c.monotonicity_rank)
    for (sp, grp), ranks in mono_groups.items():
        if len(ranks) < 3:
            errors.append(f"monotonicity_group_incomplete:{sp}:{grp}: ranks={sorted(ranks)}")

    return {
        "ok": not errors,
        "dev_count": len(dev_cases),
        "blind_count": len(blind_cases),
        "total_count": len(dev_cases) + len(blind_cases),
        "dev_by_stage": dev_by_stage,
        "blind_by_stage": blind_by_stage,
        "blind_sha256": manifest_detail if manifest_ok else None,
        "cluster_disjoint": not cluster_overlap,
        "error_count": len(errors),
        "errors": errors,
    }
