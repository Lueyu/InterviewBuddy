"""视觉教学工具参数契约前半部：类比卡、架构图、对比表、步骤卡与交互实验室（W4）。"""
from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TOOL_SCHEMAS_VERSION = "interviewbuddy-visual-tools-v5"
MAX_VISUAL_BLOCKS = 11

_BLANK_RE = re.compile(r"\{\{\s*blank_(\d+)\s*\}\}")
_DANGEROUS_LATEX_RE = re.compile(
    r"\\(?:href|url|htmlId|htmlClass|htmlStyle|htmlData|includegraphics|include|input|write|openout|catcode|def|gdef|edef|xdef|global|let|futurelet|newcommand|renewcommand|providecommand)\b",
    re.I,
)
_SAFE_LANG_RE = re.compile(r"^[a-zA-Z0-9_+#.-]{1,24}$")

Tone = Literal["accent", "pass", "partial", "gap", "neutral"]
PaletteTone = Literal["accent", "teal", "amber", "rose"]


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"disallowed JSON constant: {value}")


def _reject_bool_int(v: Any) -> int:
    if type(v) is not int:
        raise ValueError("must be an integer (not bool)")
    return v


def _reject_bool_num(v: Any) -> float:
    if type(v) not in (int, float) or not math.isfinite(float(v)) or abs(float(v)) > 1e12:
        raise ValueError("must be a finite number")
    return float(v)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --------------------------------------------------------------------------- #
# 1. render_analogy_card                                                      #
# --------------------------------------------------------------------------- #


class AnalogyCardArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=600)
    core_intuition: str = Field(min_length=1, max_length=500)
    analogy: str = Field(min_length=1, max_length=320)
    takeaway: str = Field(default="", max_length=240)
    tags: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, v: list[str]) -> list[str]:
        return [item.strip()[:48] for item in v if isinstance(item, str) and item.strip()][:4]


# --------------------------------------------------------------------------- #
# 2. render_diagram                                                           #
# --------------------------------------------------------------------------- #


class DiagramNodeItem(StrictModel):
    label: str = Field(min_length=1, max_length=72)
    detail: str = Field(default="", max_length=260)
    tone: Tone = "neutral"


class DiagramLayer(StrictModel):
    level: str = Field(min_length=1, max_length=24)
    label: str = Field(min_length=1, max_length=48)
    tone: PaletteTone = "accent"
    nodes: list[DiagramNodeItem] = Field(min_length=1, max_length=6)


class DiagramArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=1200)
    kind: Literal["layered_architecture", "architecture", "flow", "state", "sequence", "decision_tree"]
    basis: Literal["teaching", "project", "proposal"] = "teaching"
    nodes: list[str] = Field(default_factory=list, max_length=12)
    node_details: list[DiagramNodeItem] = Field(default_factory=list, max_length=12)
    layers: list[DiagramLayer] = Field(default_factory=list, max_length=6)
    edges: list[list[Any]] = Field(default_factory=list, max_length=24)
    sources: list[int] = Field(default_factory=list, max_length=16)

    @field_validator("sources", mode="before")
    @classmethod
    def _strict_sources(cls, v: Any) -> Any:
        if not isinstance(v, list):
            raise ValueError("sources must be a list")
        return [_reject_bool_int(item) for item in v]

    @model_validator(mode="after")
    def _validate_structure(self) -> "DiagramArgs":
        if self.kind == "layered_architecture" and self.layers:
            if len(self.layers) < 2:
                raise ValueError("layered_architecture requires at least 2 layers")
            flat_nodes = [n.label for layer in self.layers for n in layer.nodes]
            if not self.nodes:
                self.nodes = flat_nodes[:12]
            elif any(not isinstance(n, str) or not 0 < len(n.strip()) <= 72 for n in self.nodes):
                raise ValueError("invalid node label")
        else:
            if not self.nodes and self.node_details:
                self.nodes = [n.label for n in self.node_details]
            if len(self.nodes) < 2:
                raise ValueError("diagram requires at least 2 nodes")
            if any(not isinstance(n, str) or not 0 < len(n.strip()) <= 72 for n in self.nodes):
                raise ValueError("invalid node label")
            if len(self.edges) < 1:
                raise ValueError("non-layered diagram requires at least 1 edge")

        node_count = len(self.nodes)
        cleaned_edges: list[list[Any]] = []
        for edge in self.edges:
            if not isinstance(edge, list) or len(edge) not in (2, 3):
                raise ValueError("edge must be [from_idx, to_idx] or [from_idx, to_idx, label]")
            a = _reject_bool_int(edge[0])
            b = _reject_bool_int(edge[1])
            label = "" if len(edge) == 2 or edge[2] is None else edge[2]
            if not (0 <= a < node_count and 0 <= b < node_count):
                raise ValueError("edge index out of range")
            if not isinstance(label, str) or len(label.strip()) > 100:
                raise ValueError("edge label invalid")
            cleaned_edges.append([a, b, label.strip()])
        self.edges = cleaned_edges
        for ref in self.sources:
            _reject_bool_int(ref)
        return self


# --------------------------------------------------------------------------- #
# 3. render_table                                                             #
# --------------------------------------------------------------------------- #


class TableBadge(StrictModel):
    row: int = Field(ge=0)
    col: int = Field(ge=0)
    tone: Tone = "neutral"

    @field_validator("row", "col", mode="before")
    @classmethod
    def _strict_int(cls, v: Any) -> int:
        return _reject_bool_int(v)


class TableArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=600)
    columns: list[str] = Field(min_length=2, max_length=6)
    rows: list[list[str]] = Field(min_length=1, max_length=12)
    highlight_row: int | None = None
    highlight_col: int | None = None
    highlight_label: str = Field(default="", max_length=24)
    verdict: str = Field(default="", max_length=320)
    badges: list[TableBadge] = Field(default_factory=list, max_length=24)

    @field_validator("highlight_row", "highlight_col", mode="before")
    @classmethod
    def _strict_highlight_index(cls, v: Any) -> int | None:
        if v is None:
            return None
        return _reject_bool_int(v)

    @model_validator(mode="after")
    def _check_matrix(self) -> "TableArgs":
        cols = len(self.columns)
        if any(not c.strip() or len(c.strip()) > 48 for c in self.columns):
            raise ValueError("invalid column header")
        for r in self.rows:
            if len(r) != cols:
                raise ValueError("table row length must match columns")
            if any(len(cell) > 160 for cell in r):
                raise ValueError("table cell too long")
        if self.highlight_row is not None:
            _reject_bool_int(self.highlight_row)
            if not 0 <= self.highlight_row < len(self.rows):
                raise ValueError("highlight_row out of bounds")
        if self.highlight_col is not None:
            _reject_bool_int(self.highlight_col)
            if not 0 <= self.highlight_col < cols:
                raise ValueError("highlight_col out of bounds")
        for b in self.badges:
            if not (0 <= b.row < len(self.rows) and 0 <= b.col < cols):
                raise ValueError("badge coordinates out of bounds")
        return self


# --------------------------------------------------------------------------- #
# 4. render_step_stepper                                                      #
# --------------------------------------------------------------------------- #


class StepMetric(StrictModel):
    label: str = Field(min_length=1, max_length=40)
    value: str = Field(min_length=1, max_length=48)
    tone: Tone = "neutral"


class StepItem(StrictModel):
    label: str = Field(min_length=1, max_length=64)
    state_badge: str = Field(default="", max_length=32)
    payload: str = Field(default="", max_length=360)
    metrics: list[StepMetric] = Field(default_factory=list, max_length=4)
    note: str = Field(min_length=1, max_length=320)


class StepStepperArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=600)
    steps: list[StepItem] = Field(min_length=2, max_length=8)


# --------------------------------------------------------------------------- #
# 5. render_interactive_lab                                                   #
# --------------------------------------------------------------------------- #


class LabControl(StrictModel):
    id: str = Field(min_length=1, max_length=32, pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    label: str = Field(min_length=1, max_length=64)
    kind: Literal["segmented", "slider", "toggle", "knob"]
    options: list[str] = Field(default_factory=list, max_length=6)
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit: str = Field(default="", max_length=16)
    default: str | int | float | bool

    @field_validator("min", "max", "step", mode="before")
    @classmethod
    def _strict_bounds(cls, v: Any) -> float | None:
        if v is None:
            return None
        return _reject_bool_num(v)

    @field_validator("default", mode="before")
    @classmethod
    def _strict_default(cls, v: Any) -> Any:
        if type(v) in (int, float) and (not math.isfinite(float(v)) or abs(float(v)) > 1e12):
            raise ValueError("default must be finite")
        return v

    @model_validator(mode="after")
    def _validate_control(self) -> "LabControl":
        if self.kind == "segmented":
            cleaned_opts = [o.strip() for o in self.options if isinstance(o, str) and 0 < len(o.strip()) <= 64]
            if len(cleaned_opts) != len(self.options) or len(cleaned_opts) < 2:
                raise ValueError("segmented control requires >=2 non-empty options <= 64 chars")
            self.options = cleaned_opts
            if type(self.default) is not str or self.default not in self.options:
                raise ValueError("segmented default must be a string matching options")
        elif self.kind == "toggle":
            if type(self.default) is not bool:
                raise ValueError("toggle default must be bool")
        else:
            if self.min is None or self.max is None:
                raise ValueError("slider/knob requires min and max")
            lo = _reject_bool_num(self.min)
            hi = _reject_bool_num(self.max)
            val = _reject_bool_num(self.default)
            if not lo < hi or not lo <= val <= hi:
                raise ValueError("slider/knob range or default invalid")
            if self.step is not None:
                st = _reject_bool_num(self.step)
                if st <= 0 or st > (hi - lo):
                    raise ValueError("slider/knob step invalid")
        return self


class LabScenario(StrictModel):
    when: dict[str, str | int | float | bool] = Field(default_factory=dict)
    outcome: str = Field(min_length=1, max_length=360)
    metrics: list[StepMetric] = Field(min_length=1, max_length=4)

    @field_validator("when", mode="before")
    @classmethod
    def _validate_when(cls, v: Any) -> Any:
        if not isinstance(v, dict) or len(v) > 8:
            raise ValueError("when must be a bounded dict")
        cleaned: dict[str, Any] = {}
        for k, val in v.items():
            if not isinstance(k, str) or not 0 < len(k.strip()) <= 32:
                raise ValueError("invalid when key")
            if type(val) is bool:
                cleaned[k.strip()] = val
            elif type(val) in (int, float):
                cleaned[k.strip()] = _reject_bool_num(val)
            elif isinstance(val, str) and len(val) <= 64:
                cleaned[k.strip()] = val.strip()
            else:
                raise ValueError("invalid when value")
        return cleaned


class InteractiveLabArgs(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=600)
    preset: Literal["chunk", "retry", "checkpoint", "queue"] | None = None
    controls: list[LabControl] = Field(default_factory=list, max_length=4)
    scenarios: list[LabScenario] = Field(default_factory=list, max_length=24)
    default_outcome: str = Field(default="", max_length=360)
    default_metrics: list[StepMetric] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def _check_mode(self) -> "InteractiveLabArgs":
        if self.preset is not None:
            if self.controls or self.scenarios:
                raise ValueError("preset lab cannot mix declarative controls or scenarios")
            return self
        if not self.controls or not self.scenarios:
            raise ValueError("interactive_lab requires either preset or declarative controls + scenarios")
        ids = [c.id for c in self.controls]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate control ids")
        valid_ids = set(ids)
        for sc in self.scenarios:
            if any(k not in valid_ids for k in sc.when):
                raise ValueError("scenario references unknown control id")
        return self

