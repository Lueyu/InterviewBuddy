"""Strict Pydantic v2 schemas and loaded bundle model for Tier-B declarative Domain Packs (ai layer)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.ai.harness.contracts.specs import (
    PackContract,
    SkillIndexEntry,
    VALID_TIER_A_TOOL_NAMES,
)

_SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class PackValidationError(ValueError):
    """Fail-closed validation error raised when any Domain Pack violates schema or security rules."""


class PackUiCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code_ide: bool = False
    repo_scan: bool = False
    docker_sandbox: bool = False
    sandbox: bool = False
    case_exhibit: bool = False
    pptx_redaction: bool = False
    voice_asr: bool = True
    online_podcast: bool = True


class PackTrackSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    name_zh: str = Field(min_length=1, max_length=160)
    name_en: str = Field(min_length=1, max_length=160)
    description_zh: str = Field(default="", max_length=800)
    description_en: str = Field(default="", max_length=800)
    default_level: str = Field(default="senior_3_5", max_length=32)
    target_role_zh: str = Field(default="", max_length=160)
    target_role_en: str = Field(default="", max_length=160)
    role_suggestions: list[dict[str, str]] = Field(default_factory=list)
    focus_directions: list[Any] = Field(default_factory=list)
    focus_domains: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    rubric_id: str | None = Field(default=None, max_length=64)
    grill_tree_id: str | None = Field(default=None, max_length=64)

    @field_validator("id")
    @classmethod
    def _validate_track_id(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_ID_RE.match(clean):
            raise ValueError(f"Invalid track id: {value!r}")
        return clean


class VoiceMockAgendaBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    title_zh: str = Field(min_length=1, max_length=160)
    title_en: str = Field(default="", max_length=160)
    target_minutes: int = Field(ge=1, le=90)

    @field_validator("id")
    @classmethod
    def _validate_block_id(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_ID_RE.match(clean):
            raise ValueError(f"Invalid agenda block id: {value!r}")
        return clean


class VoiceMockBlueprint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration_options_minutes: list[int] = Field(min_length=1, max_length=8)
    default_duration_minutes: int = Field(ge=5, le=120)
    min_questions: int = Field(ge=1, le=30)
    per_question_probe_safety_cap: int = Field(ge=1, le=20)
    safety_max_turns: int = Field(ge=1, le=100)
    calibration_question_count: int = Field(ge=0, le=10)
    supports_inline_exhibit: bool = False
    agenda_blocks: list[VoiceMockAgendaBlock] = Field(min_length=1, max_length=12)

    @field_validator("duration_options_minutes")
    @classmethod
    def _validate_durations(cls, opts: list[int]) -> list[int]:
        out: list[int] = []
        for val in opts:
            if type(val) is not int or not (5 <= val <= 120):
                raise ValueError(f"Invalid duration option (5..120 int required): {val!r}")
            if val not in out:
                out.append(val)
        return out

    @model_validator(mode="after")
    def _validate_blueprint(self) -> "VoiceMockBlueprint":
        if self.default_duration_minutes not in self.duration_options_minutes:
            raise ValueError(
                f"default_duration_minutes={self.default_duration_minutes} must be in {self.duration_options_minutes}"
            )
        seen: set[str] = set()
        for blk in self.agenda_blocks:
            if blk.id in seen:
                raise ValueError(f"Duplicate agenda block id: {blk.id!r}")
            seen.add(blk.id)
        return self


class DeliveryHabitSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    title_zh: str = Field(min_length=1, max_length=160)
    title_en: str = Field(default="", max_length=160)
    detect_rule_zh: str = Field(min_length=1, max_length=600)
    applies_to: list[str] = Field(min_length=1, max_length=12)
    fix_hint_zh: str = Field(min_length=1, max_length=600)

    @field_validator("id")
    @classmethod
    def _validate_habit_id(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_ID_RE.match(clean):
            raise ValueError(f"Invalid delivery habit id: {value!r}")
        return clean

    @field_validator("applies_to")
    @classmethod
    def _validate_applies_to(cls, scenes: list[str]) -> list[str]:
        cleaned = [s.strip() for s in scenes if isinstance(s, str) and s.strip()]
        if not cleaned:
            raise ValueError("applies_to must contain at least one non-empty scenario key")
        return list(dict.fromkeys(cleaned))


class DeliveryHabitsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    habits: list[DeliveryHabitSpec] = Field(min_length=1, max_length=24)

    @model_validator(mode="after")
    def _unique_habits(self) -> "DeliveryHabitsFile":
        seen: set[str] = set()
        for h in self.habits:
            if h.id in seen:
                raise ValueError(f"Duplicate delivery habit id: {h.id!r}")
            seen.add(h.id)
        return self


def _validate_safe_rel_path(value: str) -> str:
    clean = value.strip().replace("\\", "/")
    if not clean or clean.startswith("/") or ".." in clean.split("/"):
        raise ValueError(f"Unsafe relative coaching path: {value!r}")
    return clean


class TwinCoachingContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary_evidence_kinds: list[str] = Field(min_length=1, max_length=12)
    delivery_habits_file: str = Field(min_length=1, max_length=200)
    asr_hotwords_file: str = Field(min_length=1, max_length=200)
    interviewer_reply_max_chars: int = Field(ge=40, le=600)
    voice_mock_blueprint: VoiceMockBlueprint

    @field_validator("primary_evidence_kinds")
    @classmethod
    def _clean_evidence_kinds(cls, kinds: list[str]) -> list[str]:
        cleaned = [k.strip() for k in kinds if isinstance(k, str) and k.strip()]
        if not cleaned:
            raise ValueError("primary_evidence_kinds must not be empty")
        return list(dict.fromkeys(cleaned))

    @field_validator("delivery_habits_file", "asr_hotwords_file")
    @classmethod
    def _check_rel_path(cls, value: str) -> str:
        return _validate_safe_rel_path(value)


class PackMasteryDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64)
    label_zh: str = Field(min_length=1, max_length=160)
    label_en: str = Field(default="", max_length=160)

    @field_validator("key")
    @classmethod
    def _validate_dim_key(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_ID_RE.match(clean):
            raise ValueError(f"Invalid mastery rubric dimension key: {value!r}")
        return clean


class PackMasteryRubric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    questions_per_gate: int = Field(default=3, ge=1, le=6)
    pass_score: int = Field(default=80, ge=20, le=100)
    missing_dimension_score_cap: int = Field(default=60, ge=0, le=95)
    required_dimensions: list[PackMasteryDimension] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def _validate_rubric(self) -> "PackMasteryRubric":
        if self.missing_dimension_score_cap >= self.pass_score:
            raise ValueError("missing_dimension_score_cap must be strictly less than pass_score")
        seen: set[str] = set()
        for dim in self.required_dimensions:
            if dim.key in seen:
                raise ValueError(f"Duplicate mastery rubric dimension key: {dim.key!r}")
            seen.add(dim.key)
        return self


class PackManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=2, max_length=64)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    name_zh: str = Field(min_length=1, max_length=160)
    name_en: str = Field(min_length=1, max_length=160)
    description_zh: str = Field(default="", max_length=1200)
    description_en: str = Field(default="", max_length=1200)
    industry_key: str = Field(min_length=1, max_length=64)
    legacy_industry_aliases: list[str] = Field(default_factory=list)
    default_practical_format: Literal["code", "case_proposal"] = "code"
    is_default: bool = False
    tracks: list[PackTrackSpec] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    workflows: list[str] = Field(default_factory=list)
    pack_skills: list[str] = Field(default_factory=list)
    settings_defaults: dict[str, Any] = Field(default_factory=dict)
    ui_capabilities: PackUiCapabilities = Field(default_factory=PackUiCapabilities)
    project_dimensions: list[str] = Field(default_factory=list)
    system_prompt_zh: str = ""
    system_prompt_en: str = ""
    allowed_settings: list[str] | None = None
    allowed_resources: list[str] | None = None
    role_suggestions: list[dict[str, str]] = Field(default_factory=list)
    focus_directions: list[dict[str, str]] = Field(default_factory=list)
    twin_coaching: TwinCoachingContract | None = None
    mastery_rubric: PackMasteryRubric | None = None

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_ID_RE.match(clean):
            raise ValueError(f"Invalid pack id: {value!r}")
        return clean

    @field_validator("allowed_tools")
    @classmethod
    def _validate_allowed_tools(cls, tools: list[str]) -> list[str]:
        invalid = [t for t in tools if t not in VALID_TIER_A_TOOL_NAMES]
        if invalid:
            raise ValueError(
                f"allowed_tools contains unknown or non-Tier-A tools: {invalid!r}. "
                f"Allowed: {sorted(VALID_TIER_A_TOOL_NAMES)}"
            )
        return list(dict.fromkeys(tools))

    @field_validator("pack_skills")
    @classmethod
    def _validate_pack_skills(cls, skills: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in skills:
            clean = raw.strip()
            if not _SAFE_ID_RE.match(clean):
                raise ValueError(f"Invalid pack_skills entry: {raw!r}")
            if clean in seen:
                raise ValueError(f"Duplicate pack_skills entry: {clean!r}")
            seen.add(clean)
            out.append(clean)
        return out

    @field_validator("tracks")
    @classmethod
    def _validate_tracks(cls, tracks: list[PackTrackSpec]) -> list[PackTrackSpec]:
        seen: set[str] = set()
        for t in tracks:
            if t.id in seen:
                raise ValueError(f"Duplicate track id in manifest: {t.id!r}")
            seen.add(t.id)
        return tracks


class PackCompetencyDomain(BaseModel):
    model_config = ConfigDict(extra="allow")

    key: str | None = Field(default=None, max_length=64)
    id: str | None = Field(default=None, max_length=64)
    name_zh: str = Field(default="", max_length=160)
    name_en: str = Field(default="", max_length=160)
    name: str = Field(default="", max_length=160)
    description_zh: str = Field(default="", max_length=800)
    description_en: str = Field(default="", max_length=800)
    description: str = Field(default="", max_length=800)
    dimensions: list[str] = Field(default_factory=list)
    track_ids: list[str] = Field(default_factory=list)
    tracks: list[str] = Field(default_factory=list)
    weight_pct: int | None = Field(default=None, ge=0, le=100)
    default_weight_pct: int | None = Field(default=None, ge=0, le=100)
    target_level: float | None = Field(default=None, ge=1.0, le=5.0)

    @model_validator(mode="after")
    def _ensure_identity(self) -> "PackCompetencyDomain":
        ident = (self.key or self.id or "").strip()
        if not ident:
            raise ValueError("Competency domain requires non-empty 'key' or 'id'")
        if not self.key:
            self.key = ident
        if not (self.name_zh or self.name_en or self.name):
            raise ValueError(f"Competency domain {ident!r} requires a name")
        return self


class PackCompetenciesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    domains: list[PackCompetencyDomain] = Field(min_length=1)


class PackRubricSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=1, max_length=64)
    name_zh: str = Field(default="", max_length=200)
    name_en: str = Field(default="", max_length=200)
    title_zh: str = Field(default="", max_length=200)
    title_en: str = Field(default="", max_length=200)
    tracks: list[str] = Field(default_factory=list)
    track_ids: list[str] = Field(default_factory=list)
    dimensions: list[Any] = Field(default_factory=list)
    criteria: list[Any] = Field(default_factory=list)
    fail_closed_rules: list[str] = Field(default_factory=list)
    rubric_zh: str = ""
    rubric_en: str = ""


class PackRubricFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    rubrics: list[PackRubricSpec] = Field(min_length=1)


class PackGrillStageSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    label_zh: str = Field(min_length=1, max_length=160)
    label_en: str = Field(min_length=1, max_length=160)
    hint_zh: str = Field(default="", max_length=600)
    hint_en: str = Field(default="", max_length=600)
    probes: list[str] = Field(default_factory=list)


class PackGrillTree(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    target: str = Field(default="project", min_length=1, max_length=64)
    track_hints: list[str] = Field(default_factory=list)
    label_zh: str = Field(min_length=1, max_length=160)
    label_en: str = Field(min_length=1, max_length=160)
    stages: list[PackGrillStageSpec] = Field(min_length=1)
    rubric_zh: str = Field(min_length=1)
    rubric_en: str = Field(min_length=1)


class PackStarterQuestionSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = Field(default=None, max_length=64)
    short_code: str | None = Field(default=None, max_length=64)
    title: str = Field(min_length=1, max_length=400)
    qtype: str = Field(default="open", max_length=48)
    format: str | None = Field(default=None, max_length=48)
    difficulty: int = Field(default=3, ge=1, le=5)
    domain: str | None = Field(default=None, max_length=120)
    skill_key: str | None = Field(default=None, max_length=120)
    track_ids: list[str] = Field(default_factory=list)
    tracks: list[str] = Field(default_factory=list)
    prompt_zh: str | None = None
    prompt_en: str | None = None
    body: str | None = None
    rubric: Any = None
    key_points: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    exhibit: dict[str, Any] | None = None
    answer_key: dict[str, Any] | None = None

    @field_validator("exhibit")
    @classmethod
    def _validate_exhibit(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        kind = str(value.get("type") or value.get("kind") or "").strip()
        if kind not in ("table", "chart"):
            raise ValueError(f"exhibit.type must be 'table' or 'chart', got {kind!r}")
        if not str(value.get("title") or "").strip():
            raise ValueError("exhibit requires non-empty title")
        if kind == "table":
            cols = value.get("columns")
            rows = value.get("rows")
            if not isinstance(cols, list) or len(cols) < 2 or not isinstance(rows, list) or not rows:
                raise ValueError("table exhibit requires >=2 columns and >=1 row")
            if any(not isinstance(r, list) or len(r) != len(cols) for r in rows):
                raise ValueError("table exhibit row widths must match columns length")
        else:
            points = value.get("points")
            if not isinstance(points, list) or not points:
                raise ValueError("chart exhibit requires non-empty points list")
        return value


class PackStarterBankFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    questions: list[PackStarterQuestionSpec] = Field(min_length=1)


@dataclass(frozen=True)
class LoadedPack:
    """Validated in-memory representation of a loaded Tier-B Domain Pack."""

    manifest: PackManifest
    root_dir: Path
    competencies: PackCompetenciesFile
    rubrics: tuple[PackRubricSpec, ...]
    grill_trees: tuple[PackGrillTree, ...]
    starter_bank: PackStarterBankFile
    skills: dict[str, SkillIndexEntry] = field(default_factory=dict)
    delivery_habits: DeliveryHabitsFile | None = None
    asr_hotwords: tuple[str, ...] = ()
    overlay_version: int = 0
    overlay_summary: tuple[str, ...] = ()
    custom_relaxed_rubric: bool = False
    relaxed_rubric_reasons: tuple[str, ...] = ()
    curriculum_templates: tuple[dict[str, Any], ...] = ()
    contract: PackContract = field(init=False)

    def __post_init__(self) -> None:
        ui_dump = self.manifest.ui_capabilities.model_dump()
        caps = frozenset(k for k, v in ui_dump.items() if v)
        contract = PackContract(
            id=self.manifest.id,
            name=self.manifest.name_zh or self.manifest.name_en,
            name_zh=self.manifest.name_zh,
            name_en=self.manifest.name_en,
            industry_key=self.manifest.industry_key,
            default_practical_format=self.manifest.default_practical_format,
            allowed_tools=frozenset(self.manifest.allowed_tools),
            allowed_workflows=frozenset(self.manifest.workflows) if self.manifest.workflows else None,
            allowed_settings=frozenset(self.manifest.allowed_settings) if self.manifest.allowed_settings is not None else None,
            allowed_resources=frozenset(self.manifest.allowed_resources) if self.manifest.allowed_resources is not None else None,
            capabilities=caps,
            ui_capabilities=ui_dump,
            settings_defaults=dict(self.manifest.settings_defaults),
            tracks=tuple(t.model_dump() for t in self.manifest.tracks),
            project_dimensions=tuple(self.manifest.project_dimensions),
            pack_skills=tuple(self.manifest.pack_skills),
            system_prompt_zh=self.manifest.system_prompt_zh,
            system_prompt_en=self.manifest.system_prompt_en,
        )
        object.__setattr__(self, "contract", contract)


__all__ = [
    "DeliveryHabitSpec",
    "DeliveryHabitsFile",
    "LoadedPack",
    "PackCompetenciesFile",
    "PackCompetencyDomain",
    "PackGrillStageSpec",
    "PackGrillTree",
    "PackManifest",
    "PackRubricFile",
    "PackRubricSpec",
    "PackStarterBankFile",
    "PackStarterQuestionSpec",
    "PackTrackSpec",
    "PackUiCapabilities",
    "PackValidationError",
    "TwinCoachingContract",
    "VALID_TIER_A_TOOL_NAMES",
    "VoiceMockAgendaBlock",
    "VoiceMockBlueprint",
]
