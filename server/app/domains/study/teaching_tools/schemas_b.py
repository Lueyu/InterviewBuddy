"""视觉教学工具参数契约后半部：代码批注、指标图表、微测验、面试剧本、公式拆解与思维导图（W4）。"""
from __future__ import annotations

from app.domains.study.teaching_tools.schemas_a import _reject_bool_int
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator


from app.domains.study.teaching_tools.schemas_a import (
    PaletteTone,
    StrictModel,
    Tone,
    _BLANK_RE,
    _DANGEROUS_LATEX_RE,
    _SAFE_LANG_RE,
    _reject_bool_num,
)

class CodeLine(StrictModel):
    no: int | None = None
    code: str = Field(max_length=240)
    kind: Literal["context", "add", "del"] = "context"
    annotation: str = Field(default="", max_length=160)

    @field_validator("no", mode="before")
    @classmethod
    def _strict_no(cls, v: Any) -> int | None:
        if v is None:
            return None
        n = _reject_bool_int(v)
        if n < 1 or n > 99999:
            raise ValueError("line number out of bounds")
        return n


class CodeBlockArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=600)
    language: str = Field(default="python", min_length=1, max_length=24)
    mode: Literal["annotated", "diff"] = "annotated"
    lines: list[CodeLine] = Field(min_length=1, max_length=40)
    footnote: str = Field(default="", max_length=280)

    @field_validator("language")
    @classmethod
    def _safe_lang(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not _SAFE_LANG_RE.match(cleaned):
            raise ValueError("invalid language token")
        return cleaned


# --------------------------------------------------------------------------- #
# 7. render_metric_chart                                                      #
# --------------------------------------------------------------------------- #


class MetricPoint(StrictModel):
    label: str = Field(min_length=1, max_length=70)
    value: float
    delta: str = Field(default="", max_length=32)
    tone: Tone = "accent"
    source_ref: int | None = None
    path: list[str | int] = Field(default_factory=list, max_length=6)

    @field_validator("value", mode="before")
    @classmethod
    def _strict_val(cls, v: Any) -> float:
        return _reject_bool_num(v)

    @field_validator("source_ref", mode="before")
    @classmethod
    def _strict_ref(cls, v: Any) -> int | None:
        if v is None:
            return None
        return _reject_bool_int(v)

    @field_validator("path", mode="before")
    @classmethod
    def _strict_path(cls, v: Any) -> Any:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("path must be list")
        cleaned: list[str | int] = []
        for item in v:
            if type(item) is int and item >= 0:
                cleaned.append(item)
            elif isinstance(item, str) and 0 < len(item.strip()) <= 100:
                cleaned.append(item.strip())
            else:
                raise ValueError("invalid metric path segment")
        return cleaned


class MetricChartArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=600)
    data_origin: Literal["observed", "teaching"]
    chart_kind: Literal["bar", "line"] = "bar"
    unit: str = Field(min_length=1, max_length=25)
    points: list[MetricPoint] = Field(min_length=1, max_length=12)
    footnote: str = Field(default="", max_length=280)


# --------------------------------------------------------------------------- #
# 8. render_micro_check                                                       #
# --------------------------------------------------------------------------- #


class MicroBlank(StrictModel):
    label: str = Field(default="", max_length=48)
    accepted_keywords: list[str] = Field(min_length=1, max_length=6)

    @field_validator("accepted_keywords")
    @classmethod
    def _non_empty_kws(cls, v: list[str]) -> list[str]:
        cleaned = [k.strip()[:64] for k in v if isinstance(k, str) and k.strip()]
        if not cleaned:
            raise ValueError("accepted_keywords cannot be empty")
        return cleaned


class MicroCheckArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=400)
    kind: Literal["single_choice", "fill_blank"]
    prompt: str = Field(min_length=1, max_length=600)
    options: list[str] = Field(default_factory=list, max_length=5)
    answer_index: int | None = None
    blanks: list[MicroBlank] = Field(default_factory=list, max_length=4)
    explanation: str = Field(min_length=1, max_length=500)
    retest_topic: str = Field(default="", max_length=120)

    @field_validator("answer_index", mode="before")
    @classmethod
    def _strict_answer_idx(cls, v: Any) -> int | None:
        if v is None:
            return None
        return _reject_bool_int(v)

    @model_validator(mode="after")
    def _check_format(self) -> "MicroCheckArgs":
        if self.kind == "single_choice":
            if len(self.options) < 2 or any(not o.strip() or len(o) > 200 for o in self.options):
                raise ValueError("single_choice requires 2..5 non-empty options")
            if self.answer_index is None or type(self.answer_index) is not int:
                raise ValueError("single_choice requires integer answer_index")
            if not 0 <= self.answer_index < len(self.options):
                raise ValueError("answer_index out of range")
            if self.blanks:
                raise ValueError("single_choice must not include blanks")
        else:
            if not self.blanks:
                raise ValueError("fill_blank requires at least 1 blank")
            placeholders = [int(m.group(1)) for m in _BLANK_RE.finditer(self.prompt)]
            if placeholders and sorted(placeholders) != list(range(len(self.blanks))):
                raise ValueError("blank placeholders must be unique and contiguous from blank_0")
        return self


# --------------------------------------------------------------------------- #
# 9. render_interview_playbook                                                #
# --------------------------------------------------------------------------- #


class PlaybookLayer(StrictModel):
    tag: str = Field(min_length=1, max_length=32)
    content: str = Field(min_length=1, max_length=280)


class PlaybookFollowUp(StrictModel):
    question: str = Field(min_length=1, max_length=200)
    key_point: str = Field(min_length=1, max_length=280)


class InterviewPlaybookArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=400)
    opening_pitch: str = Field(min_length=1, max_length=400)
    answer_layers: list[PlaybookLayer] = Field(min_length=2, max_length=5)
    follow_ups: list[PlaybookFollowUp] = Field(default_factory=list, max_length=4)
    red_flags: list[str] = Field(min_length=1, max_length=4)

    @field_validator("red_flags")
    @classmethod
    def _clean_flags(cls, v: list[str]) -> list[str]:
        cleaned = [item.strip()[:220] for item in v if isinstance(item, str) and item.strip()]
        if not cleaned:
            raise ValueError("red_flags cannot be empty")
        return cleaned


# --------------------------------------------------------------------------- #
# 10. render_formula_breakdown                                                #
# --------------------------------------------------------------------------- #


class FormulaTerm(StrictModel):
    symbol: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=64)
    explanation: str = Field(min_length=1, max_length=240)
    tone: PaletteTone = "accent"


class FormulaBreakdownArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=400)
    latex: str = Field(min_length=1, max_length=600)
    terms: list[FormulaTerm] = Field(min_length=1, max_length=6)
    footnote: str = Field(default="", max_length=240)

    @field_validator("latex")
    @classmethod
    def _safe_latex(cls, v: str) -> str:
        if _DANGEROUS_LATEX_RE.search(v):
            raise ValueError("disallowed LaTeX macro")
        return v


# --------------------------------------------------------------------------- #
# 11. render_mindmap                                                          #
# --------------------------------------------------------------------------- #


class MindmapNode(StrictModel):
    label: str = Field(min_length=1, max_length=64)
    detail: str = Field(default="", max_length=240)


class MindmapBranch(StrictModel):
    label: str = Field(min_length=1, max_length=56)
    detail: str = Field(default="", max_length=240)
    tone: PaletteTone = "accent"
    children: list[MindmapNode] = Field(min_length=1, max_length=6)


class MindmapArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=500)
    root: MindmapNode
    branches: list[MindmapBranch] = Field(min_length=2, max_length=6)

