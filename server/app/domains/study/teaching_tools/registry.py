"""11 个视觉教学工具 OpenAI Schema 构建、源码证据校验、块转换与提示词（W4）。"""
from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ValidationError

from app.domains.study.source_verification import is_verified_code_source
from app.domains.study.teaching_tools.schemas_a import (
    AnalogyCardArgs,
    DiagramArgs,
    InteractiveLabArgs,
    StepStepperArgs,
    TableArgs,
    _reject_json_constant,
)
from app.domains.study.teaching_tools.schemas_b import (
    CodeBlockArgs,
    FormulaBreakdownArgs,
    InterviewPlaybookArgs,
    MetricChartArgs,
    MetricPoint,
    MicroCheckArgs,
    MindmapArgs,
)
from app.platform.i18n.core import Locale

_TOOL_REGISTRY: tuple[tuple[str, str, str, type[BaseModel]], ...] = (
    (
        "render_analogy_card",
        "analogy_card",
        "Render a compact intuition & real-world analogy card for clarifying a core concept.",
        AnalogyCardArgs,
    ),
    (
        "render_diagram",
        "diagram",
        'SVG diagram. Set title, summary, kind (state machine="state", flow, sequence, decision_tree, '
        'architecture, layered_architecture), nodes ["A","B"], edges [[0,1,"label"]]. Optional node_details=[{label,detail}]. '
        'basis="project" needs verified code indices. Examples use basis="teaching", sources=[].',
        DiagramArgs,
    ),
    (
        "render_table",
        "table",
        "Render a structured comparison or trade-off matrix with optional recommended row or column (`highlight_row` for option-rows, `highlight_col` for option-columns) and short status badges.",
        TableArgs,
    ),
    (
        "render_step_stepper",
        "step_stepper",
        "Render a step-by-step interactive execution walkthrough with state snapshots and metrics.",
        StepStepperArgs,
    ),
    (
        "render_interactive_lab",
        "interactive_lab",
        "Render a declarative parameter sandbox (preset or controls + lookup scenarios, zero executable JS).",
        InteractiveLabArgs,
    ),
    (
        "render_code_block",
        "code_block",
        "Render an annotated code walkthrough or side-by-side anti-pattern vs fix diff card.",
        CodeBlockArgs,
    ),
    (
        "render_metric_chart",
        "chart",
        "Render an honest bar or line metric chart with mandatory data_origin ('observed' or 'teaching').",
        MetricChartArgs,
    ),
    (
        "render_micro_check",
        "micro_check",
        "Render a 30-second in-chat self-check (single_choice or fill_blank) linked to independent retest.",
        MicroCheckArgs,
    ),
    (
        "render_interview_playbook",
        "interview_playbook",
        "Render a structured interview answer skeleton (30s pitch, layered points, follow-ups, red flags).",
        InterviewPlaybookArgs,
    ),
    (
        "render_formula_breakdown",
        "formula_breakdown",
        "Render a KaTeX math formula with linked symbol breakdown cards.",
        FormulaBreakdownArgs,
    ),
    (
        "render_mindmap",
        "mindmap",
        "Render a deterministic collapsible horizontal concept mindmap.",
        MindmapArgs,
    ),
)

TOOL_BY_NAME: dict[str, tuple[str, type[BaseModel]]] = {
    name: (block_type, schema) for name, block_type, _desc, schema in _TOOL_REGISTRY
}
TOOL_NAME_BY_TYPE: dict[str, str] = {block_type: name for name, block_type, _desc, _schema in _TOOL_REGISTRY}
BLOCK_TYPE_ALIASES: dict[str, str] = {
    "playbook": "interview_playbook",
}
TOOL_NAME_ALIASES: dict[str, str] = {
    "render_playbook": "render_interview_playbook",
}
V4_BLOCK_TYPES = frozenset(TOOL_NAME_BY_TYPE.keys())


def _build_openai_tools() -> tuple[dict[str, Any], ...]:
    defs: list[dict[str, Any]] = []
    for name, _block_type, description, schema in _TOOL_REGISTRY:
        json_schema = schema.model_json_schema()
        json_schema.pop("title", None)
        defs.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": json_schema,
                },
            }
        )
    return tuple(defs)


# Statically pinned once at import time -> identical prefix bytes across turns.
TEACHING_VISUAL_TOOLS: tuple[dict[str, Any], ...] = _build_openai_tools()


class _DiagramEvidenceError(ValueError):
    """Safe corrective feedback. Only indices from the turn may appear here."""


def _verify_project_sources(refs: list[int], sources: list[dict[str, Any]]) -> None:
    eligible = [
        i for i, src in enumerate(sources)
        if src.get("kind") in ("project_code", "project_test", "project_caller", "code")
        and is_verified_code_source(src)
    ]
    if not eligible:
        raise _DiagramEvidenceError(
            'No verified code indices this turn. Paths and tool results are not indices. '
            'For an illustration only, retry with basis="teaching", sources=[]. '
            'Keep code evidence separate in prose.'
        )
    if any(not 0 <= i < len(sources) for i in refs) or not set(refs).intersection(eligible):
        raise _DiagramEvidenceError(f"Verified code indices: {eligible[:16]}. Cite relevant integers only.")


def _verify_observed_metric(point: MetricPoint, sources: list[dict[str, Any]]) -> None:
    if point.source_ref is None or not 0 <= point.source_ref < len(sources) or not point.path:
        raise ValueError("observed metric requires valid source_ref and JSON path")
    raw_text = sources[point.source_ref].get("text")
    if not isinstance(raw_text, str):
        raise ValueError("observed source missing text")
    data: Any = json.loads(raw_text)
    for key in point.path:
        if isinstance(data, dict) and isinstance(key, str):
            data = data[key]
        elif isinstance(data, list) and type(key) is int and 0 <= key < len(data):
            data = data[key]
        else:
            raise ValueError("observed metric path mismatch")
    if type(data) not in (int, float) or float(data) != float(point.value):
        raise ValueError("observed metric value does not match source evidence")


def _to_block(tool_name: str, parsed: BaseModel, sources: list[dict[str, Any]], position: int) -> dict[str, Any]:
    bid = f"b{position + 1}"
    if isinstance(parsed, AnalogyCardArgs):
        return {
            "id": bid,
            "type": "analogy_card",
            "tool": tool_name,
            "layout": "compact",
            "title": parsed.title,
            "summary": parsed.summary,
            "core_intuition": parsed.core_intuition,
            "analogy": parsed.analogy,
            "takeaway": parsed.takeaway,
            "tags": parsed.tags,
        }
    if isinstance(parsed, DiagramArgs):
        if parsed.basis == "project":
            _verify_project_sources(parsed.sources, sources)
        elif any(not 0 <= i < len(sources) for i in parsed.sources):
            raise ValueError("diagram source index out of range")
        is_wide = parsed.kind == "layered_architecture" or bool(parsed.layers) or len(parsed.nodes) > 5
        return {
            "id": bid,
            "type": "diagram",
            "tool": tool_name,
            "layout": "wide" if is_wide else "compact",
            "kind": parsed.kind,
            "basis": parsed.basis,
            "title": parsed.title,
            "summary": parsed.summary,
            "nodes": parsed.nodes,
            "node_details": [n.model_dump() for n in parsed.node_details],
            "layers": [layer.model_dump() for layer in parsed.layers],
            "edges": parsed.edges,
            "sources": parsed.sources,
        }
    if isinstance(parsed, TableArgs):
        return {
            "id": bid,
            "type": "table",
            "tool": tool_name,
            "layout": "compact" if len(parsed.columns) <= 3 else "wide",
            "title": parsed.title,
            "summary": parsed.summary,
            "columns": parsed.columns,
            "rows": parsed.rows,
            "highlight_row": parsed.highlight_row,
            "highlight_col": parsed.highlight_col,
            "highlight_label": parsed.highlight_label,
            "verdict": parsed.verdict,
            "badges": [b.model_dump() for b in parsed.badges],
        }
    if isinstance(parsed, StepStepperArgs):
        return {
            "id": bid,
            "type": "step_stepper",
            "tool": tool_name,
            "layout": "wide",
            "title": parsed.title,
            "summary": parsed.summary,
            "steps": [s.model_dump() for s in parsed.steps],
        }
    if isinstance(parsed, InteractiveLabArgs):
        if parsed.preset is not None and not parsed.controls:
            return {
                "id": bid,
                "type": "demo",
                "tool": tool_name,
                "layout": "wide",
                "title": parsed.title,
                "summary": parsed.summary,
                "preset": parsed.preset,
            }
        return {
            "id": bid,
            "type": "interactive_lab",
            "tool": tool_name,
            "layout": "wide",
            "title": parsed.title,
            "summary": parsed.summary,
            "preset": parsed.preset,
            "controls": [c.model_dump() for c in parsed.controls],
            "scenarios": [s.model_dump() for s in parsed.scenarios],
            "default_outcome": parsed.default_outcome,
            "default_metrics": [m.model_dump() for m in parsed.default_metrics],
        }
    if isinstance(parsed, CodeBlockArgs):
        max_len = max((len(line.code) for line in parsed.lines), default=0)
        is_wide = len(parsed.lines) > 12 or max_len > 72
        return {
            "id": bid,
            "type": "code_block",
            "tool": tool_name,
            "layout": "wide" if is_wide else "compact",
            "title": parsed.title,
            "summary": parsed.summary,
            "language": parsed.language,
            "mode": parsed.mode,
            "lines": [line.model_dump() for line in parsed.lines],
            "footnote": parsed.footnote,
        }
    if isinstance(parsed, MetricChartArgs):
        if parsed.data_origin == "observed":
            for pt in parsed.points:
                _verify_observed_metric(pt, sources)
        else:
            for pt in parsed.points:
                if pt.source_ref is not None or pt.path:
                    raise ValueError("teaching metric chart cannot cite observed source_ref/path")
        legacy_points = [
            ([pt.label, pt.value, pt.source_ref, pt.path] if parsed.data_origin == "observed" else [pt.label, pt.value])
            for pt in parsed.points
        ]
        return {
            "id": bid,
            "type": "chart",
            "tool": tool_name,
            "layout": "wide" if len(parsed.points) > 5 else "compact",
            "title": parsed.title,
            "summary": parsed.summary,
            "basis": parsed.data_origin,
            "data_origin": parsed.data_origin,
            "chart_kind": parsed.chart_kind,
            "unit": parsed.unit,
            "points": legacy_points,
            "series_points": [pt.model_dump() for pt in parsed.points],
            "footnote": parsed.footnote,
        }
    if isinstance(parsed, MicroCheckArgs):
        is_compact = parsed.kind == "single_choice" and len(parsed.options) <= 3 and len(parsed.prompt) <= 140
        return {
            "id": bid,
            "type": "micro_check",
            "tool": tool_name,
            "layout": "compact" if is_compact else "wide",
            "title": parsed.title,
            "summary": parsed.summary,
            "kind": parsed.kind,
            "prompt": parsed.prompt,
            "options": parsed.options,
            "answer_index": parsed.answer_index,
            "blanks": [b.model_dump() for b in parsed.blanks],
            "explanation": parsed.explanation,
            "retest_topic": parsed.retest_topic,
        }
    if isinstance(parsed, InterviewPlaybookArgs):
        is_compact = len(parsed.follow_ups) == 0 and len(parsed.answer_layers) <= 3
        return {
            "id": bid,
            "type": "interview_playbook",
            "tool": tool_name,
            "layout": "compact" if is_compact else "wide",
            "title": parsed.title,
            "summary": parsed.summary,
            "opening_pitch": parsed.opening_pitch,
            "answer_layers": [layer.model_dump() for layer in parsed.answer_layers],
            "follow_ups": [fu.model_dump() for fu in parsed.follow_ups],
            "red_flags": parsed.red_flags,
        }
    if isinstance(parsed, FormulaBreakdownArgs):
        return {
            "id": bid,
            "type": "formula_breakdown",
            "tool": tool_name,
            "layout": "compact" if len(parsed.terms) <= 3 else "wide",
            "title": parsed.title,
            "summary": parsed.summary,
            "latex": parsed.latex,
            "terms": [t.model_dump() for t in parsed.terms],
            "footnote": parsed.footnote,
        }
    if isinstance(parsed, MindmapArgs):
        return {
            "id": bid,
            "type": "mindmap",
            "tool": tool_name,
            "layout": "wide",
            "title": parsed.title,
            "summary": parsed.summary,
            "root": parsed.root.model_dump(),
            "branches": [b.model_dump() for b in parsed.branches],
        }
    raise ValueError(f"unsupported tool {tool_name}")


def validate_visual_tool_call(
    name: str,
    raw_arguments: str | dict[str, Any],
    sources: list[dict[str, Any]] | None,
    position: int,
) -> tuple[dict[str, Any] | None, str | None]:
    """Strictly validate one LLM visual tool call. Invalid calls return (None, warning_code)."""
    entry = TOOL_BY_NAME.get(name)
    if entry is None:
        return None, f"unknown_tool:{name[:40]}"
    _block_type, schema = entry
    try:
        if isinstance(raw_arguments, str):
            if len(raw_arguments) > 32768:
                return None, f"payload_too_large:{name}"
            args_dict = json.loads(raw_arguments, parse_constant=_reject_json_constant)
        elif isinstance(raw_arguments, dict):
            args_dict = raw_arguments
        else:
            return None, f"invalid_arguments_type:{name}"
        if not isinstance(args_dict, dict):
            return None, f"arguments_not_object:{name}"
        parsed = schema.model_validate(args_dict)
        block = _to_block(name, parsed, sources or [], position)
        return block, None
    except _DiagramEvidenceError as exc:
        return None, str(exc)
    except (ValueError, KeyError, TypeError, ValidationError, json.JSONDecodeError):
        return None, f"validation_failed:{name}"


def normalize_v4_block(raw: dict[str, Any], sources: list[dict[str, Any]], position: int) -> dict[str, Any]:
    """Validate a v4 block object from a `study-blocks` fence (fallback path)."""
    if not isinstance(raw, dict):
        raise ValueError("block must be object")
    tool_name = raw.get("tool")
    if isinstance(tool_name, str):
        tool_name = TOOL_NAME_ALIASES.get(tool_name.strip(), tool_name.strip())
    if isinstance(tool_name, str) and tool_name in TOOL_BY_NAME:
        payload = {k: v for k, v in raw.items() if k not in ("tool", "type", "id", "layout")}
    else:
        kind = raw.get("type")
        if isinstance(kind, str):
            kind = BLOCK_TYPE_ALIASES.get(kind.strip(), kind.strip())
        if not isinstance(kind, str) or kind not in TOOL_NAME_BY_TYPE:
            raise ValueError("unsupported v4 block type")
        tool_name = TOOL_NAME_BY_TYPE[kind]
        payload = {k: v for k, v in raw.items() if k not in ("type", "tool", "id", "layout")}
        # Allow `basis` alias for `data_origin` in v4 chart fallback
        if tool_name == "render_metric_chart" and "data_origin" not in payload and "basis" in payload:
            payload["data_origin"] = payload.pop("basis")
    block, err = validate_visual_tool_call(tool_name, payload, sources, position)
    if err or block is None:
        raise ValueError(err or "invalid v4 block")
    return block


def visual_tools_prompt(language: Locale | None = None) -> str:
    """Static cache-friendly prompt instructing LLM to use `render_visual(kind, spec)` (default 0, cap 1-2)."""
    if language == "en":
        return (
            "Visual Teaching Tool (default 0; hard cap 1-2 per turn): Call `render_visual(kind, spec)` "
            "with one of the 11 declarative kinds (`analogy_card`, `diagram`, `table`, `step_stepper`, "
            "`interactive_lab`, `code_block`, `metric_chart`, `micro_check`, `interview_playbook`, "
            "`formula_breakdown`, `mindmap`). Default to 0 calls: answer directly in airy Markdown for "
            "normal tables, short code snippets, and bullet points. Call `render_visual` at most 1-2 times "
            "ONLY when a diagram, step walkthrough, analogy card, or formula breakdown makes a hard mechanism "
            "noticeably easier to grasp than prose alone. Visual craft & inline placement rules when calling "
            "`render_visual`: (1) match kind to concept (use `diagram(kind='sequence')` for crash/timing windows, "
            "`architecture`/`layered_architecture` for layers/dataflow, `step_stepper` for multi-step algorithms, "
            "`analogy_card` for plain-language intuition, `formula_breakdown` for equations); (2) keep labels "
            "ultra-short (<=4 English words per node, 4-7 nodes total, concise numbered action/failure edge "
            "labels—never stuff prose paragraphs into nodes); (3) inline placement & anchor: each visual tool "
            "returns `inline_anchor` (e.g. `[[visual:b1]]`). Either write the lead-in paragraph before calling "
            "`render_visual`, OR place `[[visual:b1]]` on its own line in your final prose right where the "
            "visual belongs (e.g. right after the lead-in sentence), then continue referencing its numbered steps "
            "immediately below; never repeat the same anchor twice and never mention the syntax to the user. "
            "Never emit Mermaid fences or executable JS. For `metric_chart`, set `data_origin='teaching'` for "
            "illustrative numbers and `'observed'` only when matching cited sources."
        )
    return (
        "视觉教学工具（默认 0 项，每轮硬上限 1–2 项）：通过统一工具 `render_visual(kind, spec)` 渲染 "
        "11 种声明式教学组件（`analogy_card` / `diagram` / `table` / `step_stepper` / `interactive_lab` / "
        "`code_block` / `metric_chart` / `micro_check` / `interview_playbook` / `formula_breakdown` / `mindmap`）。"
        "默认不调用（0 项）：常规表格、短代码片段、要点列表直接用留白清晰的纯 Markdown 输出，零额外往返延迟。"
        "仅当架构/时序图、步进演练、人话类比卡或公式拆解能把抽象机制讲得比纯文字明显更直观时，才按需调用 1–2 次；"
        "严禁把普通文字、常规表格或短代码硬包装进 `table` 或 `code_block`。调用 `render_visual` 时必须遵守高质量画图与随文内嵌规范："
        "① 按教学目的选对组件（故障/崩溃时间窗用 `diagram(kind='sequence')`，系统分层/数据流用 `diagram(kind='architecture')` 或 `layered_architecture`，"
        "算法步骤用 `step_stepper`，生活化直觉用 `analogy_card`，公式逐项释义用 `formula_breakdown`）；"
        "② 极简留白标签——每个图节点名控制在 ≤10 个中文字，整图 4–7 个核心节点，边标签用带序号的短动宾词标清动作或故障点"
        "（如 `① 原子写库`、`④ 崩溃重发窗口`），严禁把一整句话塞进节点框；"
        "③ 随文嵌入与图文强呼应——图卡默认渲染在调用或锚点所在段落位置，而不是强制置顶。每次 `render_visual` 返回结果都会附带 `inline_anchor`（如 `[[visual:b1]]`）；"
        "若你在调用工具前尚未输出引出句，请在最终正文中该图应该出现的那一行单独放上 `[[visual:b1]]`（紧跟引出句之后、展开拆解之前），"
        "不要重复写同一锚点，也不要向学习者解释该占位符；紧接着按序号引用图中关键步骤讲透因果，绝不孤立甩图。"
        "禁止输出 Mermaid 代码块或可执行 JS；调用 `metric_chart` 时，教学示意数字必须声明 `data_origin='teaching'`，仅严格来自引用来源时才用 `'observed'`。"
    )
