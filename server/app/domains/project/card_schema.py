"""Strict Pydantic validation matching docs/schemas/project-card.v1.json and 256 KB guard."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_CARD_BYTES = 256 * 1024
MAX_EXCERPT_LINES = 50
MAX_CARD_TOTAL_EXCERPT_LINES = 300


class CardPayloadTooLargeError(ValueError):
    """Raised when incoming ProjectCard JSON exceeds 256 KB."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CardEvidenceRef(_StrictModel):
    path: str = Field(min_length=1, max_length=512)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    excerpt: str | None = Field(default=None, max_length=8000)

    @field_validator("excerpt")
    @classmethod
    def _excerpt_lines_limit(cls, value: str | None) -> str | None:
        if value is not None and len(value.splitlines()) > MAX_EXCERPT_LINES:
            raise ValueError(f"excerpt 最多允许 {MAX_EXCERPT_LINES} 行")
        return value

    @model_validator(mode="after")
    def _line_order(self) -> CardEvidenceRef:
        if self.line_end < self.line_start:
            raise ValueError("line_end 不能小于 line_start")
        return self


class CardRepo(_StrictModel):
    name: str = Field(min_length=1, max_length=200)
    commit_sha: str = Field(min_length=1, max_length=64)
    branch: str | None = Field(default=None, max_length=160)
    languages: list[str] = Field(default_factory=list, max_length=32)
    file_count: int | None = Field(default=None, ge=0)
    symbol_count: int | None = Field(default=None, ge=0)


class CardModule(_StrictModel):
    key: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    purpose: str = Field(min_length=1, max_length=2000)
    paths: list[str] = Field(default_factory=list, max_length=200)
    dependencies: list[str] = Field(default_factory=list, max_length=200)


class CardDecision(_StrictModel):
    title: str = Field(min_length=1, max_length=240)
    rationale: str = Field(min_length=1, max_length=2000)
    tradeoff: str | None = Field(default=None, max_length=1500)
    citations: list[CardEvidenceRef] = Field(default_factory=list, max_length=12)
    provenance: Literal["repository_observation", "user_statement", "inferred"] = "repository_observation"


class CardWeakPoint(_StrictModel):
    claim: str = Field(min_length=1, max_length=2000)
    kind: Literal["CODE_OBSERVED", "INFERRED", "DOC_CLAIM", "UNASSESSED"] = "CODE_OBSERVED"
    followups: list[str] = Field(min_length=1, max_length=8)
    evidence: list[CardEvidenceRef] = Field(default_factory=list, max_length=12)
    provenance: Literal["repository_observation", "user_statement", "inferred"] = "repository_observation"


class CoverageDimension(_StrictModel):
    dimension: str = Field(min_length=1, max_length=120)
    status: Literal["code_evidenced", "user_stated", "unknown"]
    evidence_count: int = Field(ge=0)
    notes: str | None = Field(default=None, max_length=600)


class CoverageGap(_StrictModel):
    dimension: str = Field(min_length=1, max_length=120)
    suggested_question: str = Field(min_length=1, max_length=600)


class CardCoverage(_StrictModel):
    dimensions: list[CoverageDimension]
    score: float = Field(ge=0.0, le=1.0)
    gaps: list[CoverageGap]


class AnswerabilityGap(_StrictModel):
    question: str = Field(min_length=1, max_length=600)
    dimension: str | None = Field(default=None, max_length=120)
    reason: str = Field(min_length=1, max_length=400)


class CardAnswerability(_StrictModel):
    question_count: int = Field(ge=1, le=100)
    answerable_count: int = Field(ge=0)
    rate: float = Field(ge=0.0, le=1.0)
    target_rate: float = Field(ge=0.0, le=1.0)
    passed: bool
    gaps: list[AnswerabilityGap]


class CardContributor(_StrictModel):
    author: str = Field(max_length=200)
    commits: int = Field(ge=0)


class CardAuthorship(_StrictModel):
    available: bool
    author_filter: str | None = Field(default=None, max_length=200)
    total_commits: int = Field(ge=0)
    matching_commits: int = Field(ge=0)
    commit_share: float = Field(ge=0.0, le=1.0)
    blame_lines_total: int | None = Field(default=None, ge=0)
    blame_lines_authored: int | None = Field(default=None, ge=0)
    blame_share: float | None = Field(default=None, ge=0.0, le=1.0)
    primary_paths: list[str] = Field(default_factory=list, max_length=30)
    contributors: list[CardContributor] = Field(default_factory=list, max_length=30)
    provenance: Literal["repository_observation"]


class CardRisk(_StrictModel):
    kind: str = Field(min_length=1, max_length=80)
    severity: Literal["low", "medium", "high"]
    summary: str = Field(min_length=1, max_length=1500)
    resume_or_stated: str | None = Field(default=None, max_length=1000)
    code_evidence: str | None = Field(default=None, max_length=1000)
    advice: str | None = Field(default=None, max_length=1000)
    provenance: Literal["repository_observation"]


class CardNarratives(_StrictModel):
    one_min: str | None = Field(default=None, max_length=3000)
    three_min: str | None = Field(default=None, max_length=8000)
    ten_min: str | None = Field(default=None, max_length=16000)


class CardRedactionReport(_StrictModel):
    secrets_redacted_count: int = Field(ge=0)
    patterns_matched: list[str] = Field(default_factory=list, max_length=50)
    excerpts_included: bool
    max_excerpt_lines: int = Field(ge=0, le=MAX_EXCERPT_LINES)
    byte_size: int = Field(ge=1, le=MAX_CARD_BYTES)


class ProjectCardV1(_StrictModel):
    card_id: str = Field(min_length=1, max_length=128)
    schema_version: Literal["project-card.v1"]
    phase: Literal["fast", "deep"]
    generated_at: str = Field(min_length=1, max_length=64)
    repo: CardRepo
    summary: str = Field(min_length=1, max_length=8000)
    modules: list[CardModule] = Field(default_factory=list, max_length=120)
    decisions: list[CardDecision] = Field(default_factory=list, max_length=80)
    weak_points: list[CardWeakPoint] = Field(default_factory=list, max_length=100)
    coverage: CardCoverage
    answerability: CardAnswerability
    authorship: CardAuthorship
    risks: list[CardRisk] = Field(default_factory=list, max_length=60)
    narratives: CardNarratives | None = None
    redaction_report: CardRedactionReport
    provenance: Literal["repository_observation"]

    @model_validator(mode="after")
    def _total_excerpt_lines_budget(self) -> ProjectCardV1:
        total = 0
        for dec in self.decisions:
            for ref in dec.citations:
                if ref.excerpt:
                    total += len(ref.excerpt.splitlines())
        for wp in self.weak_points:
            for ref in wp.evidence:
                if ref.excerpt:
                    total += len(ref.excerpt.splitlines())
        if total > MAX_CARD_TOTAL_EXCERPT_LINES:
            raise ValueError(
                f"ProjectCard 摘录总行数 {total} 超过预算上限 {MAX_CARD_TOTAL_EXCERPT_LINES} 行"
            )
        return self


def validate_card_payload_bytes(raw_bytes: bytes | int) -> int:
    size = raw_bytes if isinstance(raw_bytes, int) else len(raw_bytes)
    if size > MAX_CARD_BYTES:
        raise CardPayloadTooLargeError(f"ProjectCard 体积 {size} 字节超过上限 {MAX_CARD_BYTES} 字节（256 KB）")
    return size


def parse_project_card_v1(raw: dict) -> ProjectCardV1:
    encoded = json.dumps(raw, ensure_ascii=False).encode("utf-8")
    validate_card_payload_bytes(encoded)
    return ProjectCardV1.model_validate(raw)
