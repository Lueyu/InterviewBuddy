"""Generic declarative visual teaching tool (`render_visual`) backed by VisualRegistry."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.registry.settings import describe_type_schema
from app.ai.harness.tools.generic.errors import resolve_harness_registry, teaching_error
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.ai.harness.tools.validation import extract_validation_fields
from app.platform.security.chat_secret_guard import SECRET_ERROR_CODES, redact_telemetry_text

_MAX_EXPECTED_SCHEMA_CHARS = 3600


class RenderVisualArgs(StrictToolArgs):
    kind: str = Field(
        min_length=1,
        max_length=64,
        description="Registered visual block kind (e.g. diagram, analogy_card, table, step_stepper, interactive_lab, code_block, chart, micro_check, interview_playbook, formula_breakdown, mindmap).",
    )
    spec: dict[str, Any] = Field(description="Declarative JSON payload matching the visual kind schema.")


_SAFE_VALIDATOR_REASONS: frozenset[str] = frozenset({
    "must be an integer (not bool)",
    "must be a finite number",
    "sources must be a list",
    "layered_architecture requires at least 2 layers",
    "invalid node label",
    "diagram requires at least 2 nodes",
    "non-layered diagram requires at least 1 edge",
    "edge must be [from_idx, to_idx] or [from_idx, to_idx, label]",
    "edge index out of range",
    "edge label invalid",
    "invalid column header",
    "table row length must match columns",
    "table cell too long",
    "highlight_row out of bounds",
    "highlight_col out of bounds",
    "badge coordinates out of bounds",
    "default must be finite",
    "segmented control requires >=2 non-empty options <= 64 chars",
    "segmented default must be a string matching options",
    "toggle default must be bool",
    "slider/knob requires min and max",
    "slider/knob range or default invalid",
    "slider/knob step invalid",
    "when must be a bounded dict",
    "invalid when key",
    "invalid when value",
    "preset lab cannot mix declarative controls or scenarios",
    "interactive_lab requires either preset or declarative controls + scenarios",
    "duplicate control ids",
    "scenario references unknown control id",
    "line number out of bounds",
    "invalid language token",
    "path must be list",
    "invalid metric path segment",
    "accepted_keywords cannot be empty",
    "single_choice requires 2..5 non-empty options",
    "single_choice requires integer answer_index",
    "answer_index out of range",
    "single_choice must not include blanks",
    "fill_blank requires at least 1 blank",
    "blank placeholders must be unique and contiguous from blank_0",
    "red_flags cannot be empty",
    "disallowed LaTeX macro",
})


def _spec_issue(exc: ValidationError, schema: dict[str, Any]) -> str:
    # Extra keys and arbitrary validator messages can echo untrusted model input; only surface static allowlisted reasons.
    fields = schema.get("properties", {})
    issues = []
    for error in exc.errors(include_input=False, include_context=False, include_url=False)[:3]:
        path = error["loc"]
        field = f"spec.{path[0]}" if path and path[0] in fields else "spec"
        err_type = error["type"]
        if err_type == "value_error":
            raw_msg = str(error.get("msg") or "").removeprefix("Value error, ").strip()
            if raw_msg in _SAFE_VALIDATOR_REASONS:
                issues.append(f"{field}: {raw_msg}")
                continue
        issues.append(f"{field} {err_type}")
    allowed = ", ".join(fields)[:180]
    return "，".join(issues) + (f"。spec 只接受 {allowed}。" if allowed else "")


def _reject_nonfinite(const: str) -> None:
    raise ValueError(f"Non-finite JSON constant {const!r}")


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    try:
        loaded = json.loads(raw, parse_constant=_reject_nonfinite)
    except Exception:
        return None
    return dict(loaded) if isinstance(loaded, Mapping) else None


def _bound_expected_schema(schema: Any, *, max_chars: int = _MAX_EXPECTED_SCHEMA_CHARS) -> dict[str, Any] | None:
    if not isinstance(schema, Mapping) or not schema:
        return None
    schema_dict = dict(schema)
    try:
        if len(json.dumps(schema_dict, ensure_ascii=False)) <= max_chars:
            return schema_dict
    except Exception:
        return None
    compact: dict[str, Any] = {}
    if isinstance(schema_dict.get("type"), str):
        compact["type"] = schema_dict["type"]
    if isinstance(schema_dict.get("required"), list):
        compact["required"] = list(schema_dict["required"])[:24]
    props = schema_dict.get("properties")
    if isinstance(props, Mapping):
        compact["properties"] = {
            str(k): (
                {
                    pk: pv
                    for pk, pv in v.items()
                    if pk in ("type", "enum", "default", "minLength", "maxLength", "minItems", "maxItems")
                }
                if isinstance(v, Mapping)
                else str(v)[:80]
            )
            for k, v in list(props.items())[:24]
        }
    elif isinstance(schema_dict.get("kind"), list):
        compact["kind"] = list(schema_dict["kind"])[:24]
    compact["truncated"] = True
    return compact


_TONE_ALIASES: dict[str, str] = {
    "accent": "accent", "blue": "accent", "info": "accent", "primary": "accent", "indigo": "accent",
    "pass": "pass", "green": "pass", "ok": "pass", "success": "pass", "good": "pass",
    "partial": "partial", "yellow": "partial", "amber": "partial", "warn": "partial", "warning": "partial", "medium": "partial",
    "gap": "gap", "red": "gap", "error": "gap", "danger": "gap", "high": "gap", "critical": "gap",
    "neutral": "neutral", "gray": "neutral", "grey": "neutral", "default": "neutral", "muted": "neutral",
}
_PALETTE_ALIASES: dict[str, str] = {
    "accent": "accent", "blue": "accent", "primary": "accent", "indigo": "accent", "neutral": "accent",
    "teal": "teal", "green": "teal", "pass": "teal", "ok": "teal", "success": "teal",
    "amber": "amber", "yellow": "amber", "warn": "amber", "warning": "amber", "partial": "amber",
    "rose": "rose", "red": "rose", "gap": "rose", "error": "rose", "danger": "rose",
}
_DIAGRAM_KIND_ALIASES: dict[str, str] = {
    "layered_architecture": "layered_architecture", "layered": "layered_architecture", "layers": "layered_architecture",
    "architecture": "architecture", "arch": "architecture", "system": "architecture", "component": "architecture",
    "flow": "flow", "flowchart": "flow", "pipeline": "flow", "workflow": "flow", "process": "flow",
    "state": "state", "state_machine": "state", "fsm": "state",
    "sequence": "sequence", "sequence_diagram": "sequence",
    "decision_tree": "decision_tree", "decision": "decision_tree", "tree": "decision_tree",
}


def _norm_tone(raw: Any, default: str = "neutral") -> str:
    return _TONE_ALIASES.get(str(raw or "").strip().lower(), default)


def _norm_palette(raw: Any, default: str = "accent") -> str:
    return _PALETTE_ALIASES.get(str(raw or "").strip().lower(), default)


def _normalize_diagram_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Normalize natural LLM diagram shapes ({id,label,detail} nodes, {from,to,label} edges) into strict DiagramArgs."""
    out = dict(spec)
    title = str(out.get("title") or "").strip()
    if title and not str(out.get("summary") or "").strip():
        out["summary"] = title

    raw_kind = str(out.get("kind") or "").strip().lower()
    if raw_kind in _DIAGRAM_KIND_ALIASES:
        out["kind"] = _DIAGRAM_KIND_ALIASES[raw_kind]
    elif not raw_kind:
        if isinstance(out.get("layers"), list) and out["layers"]:
            out["kind"] = "layered_architecture"
        elif isinstance(out.get("nodes"), list) and any(isinstance(n, Mapping) for n in out["nodes"]):
            out["kind"] = "flow"

    # Normalize layers if provided
    if isinstance(out.get("layers"), list):
        norm_layers: list[dict[str, Any]] = []
        for idx, layer in enumerate(out["layers"][:6]):
            if not isinstance(layer, Mapping):
                continue
            ld = dict(layer)
            ld["level"] = str(ld.get("level") or f"L{idx + 1}").strip()[:24]
            ld["label"] = str(ld.get("label") or ld.get("name") or ld.get("title") or f"Layer {idx + 1}").strip()[:48]
            ld["tone"] = _norm_palette(ld.get("tone") or ld.get("color"))
            raw_lnodes = ld.get("nodes") if isinstance(ld.get("nodes"), list) else []
            norm_lnodes: list[dict[str, Any]] = []
            for n in raw_lnodes[:6]:
                if isinstance(n, str) and n.strip():
                    norm_lnodes.append({"label": n.strip()[:72], "detail": "", "tone": "neutral"})
                elif isinstance(n, Mapping):
                    lbl = str(n.get("label") or n.get("name") or n.get("title") or n.get("id") or "").strip()[:72]
                    if lbl:
                        det = str(n.get("detail") or n.get("description") or n.get("subtitle") or "").strip()[:260]
                        norm_lnodes.append({"label": lbl, "detail": det, "tone": _norm_tone(n.get("tone") or n.get("color"))})
            if norm_lnodes:
                norm_layers.append({"level": ld["level"], "label": ld["label"], "tone": ld["tone"], "nodes": norm_lnodes})
        out["layers"] = norm_layers

    # Normalize nodes: accept either ["A", "B"] or [{id, label, detail, tone}, ...]
    id_to_idx: dict[str, int] = {}
    if isinstance(out.get("nodes"), list):
        str_nodes: list[str] = []
        derived_details: list[dict[str, Any]] = []
        has_rich_detail = False
        for item in out["nodes"][:12]:
            idx = len(str_nodes)
            if isinstance(item, str):
                lbl = item.strip()[:72]
                if not lbl:
                    continue
                str_nodes.append(lbl)
                id_to_idx.setdefault(lbl, idx)
                id_to_idx.setdefault(lbl.lower(), idx)
                derived_details.append({"label": lbl, "detail": "", "tone": "neutral"})
            elif isinstance(item, Mapping):
                lbl = str(item.get("label") or item.get("name") or item.get("title") or item.get("id") or "").strip()[:72]
                if not lbl:
                    continue
                str_nodes.append(lbl)
                raw_id = str(item.get("id") or "").strip()
                if raw_id:
                    id_to_idx[raw_id] = idx
                    id_to_idx.setdefault(raw_id.lower(), idx)
                id_to_idx.setdefault(lbl, idx)
                id_to_idx.setdefault(lbl.lower(), idx)
                det = str(item.get("detail") or item.get("description") or item.get("subtitle") or "").strip()[:260]
                tone = _norm_tone(item.get("tone") or item.get("color"))
                if det or tone != "neutral":
                    has_rich_detail = True
                derived_details.append({"label": lbl, "detail": det, "tone": tone})
        out["nodes"] = str_nodes
        if has_rich_detail and not out.get("node_details"):
            out["node_details"] = derived_details
    if not id_to_idx and isinstance(out.get("layers"), list):
        flat_idx = 0
        for layer in out["layers"]:
            for n in (layer.get("nodes") or []) if isinstance(layer, Mapping) else []:
                lbl = str(n.get("label") or "").strip() if isinstance(n, Mapping) else str(n).strip()
                if lbl:
                    id_to_idx.setdefault(lbl, flat_idx)
                    id_to_idx.setdefault(lbl.lower(), flat_idx)
                    flat_idx += 1

    # Normalize node_details tone aliases & drop harmless extra keys like id (preserve non-Mapping items so Pydantic rejects invalid types)
    if isinstance(out.get("node_details"), list):
        norm_det: list[Any] = []
        for item in out["node_details"][:12]:
            if isinstance(item, Mapping):
                lbl = str(item.get("label") or item.get("name") or item.get("id") or "").strip()[:72]
                if lbl:
                    norm_det.append({
                        "label": lbl,
                        "detail": str(item.get("detail") or item.get("description") or "").strip()[:260],
                        "tone": _norm_tone(item.get("tone") or item.get("color")),
                    })
                else:
                    norm_det.append(item)
            else:
                norm_det.append(item)
        out["node_details"] = norm_det

    # Normalize edges: accept [0, 1, "lbl"], ["idA", "idB", "lbl"], or {from/source, to/target, label}
    def _resolve_endpoint(val: Any) -> Any:
        if type(val) is int:
            return val
        if isinstance(val, str):
            key = val.strip()
            if key in id_to_idx:
                return id_to_idx[key]
            if key.lower() in id_to_idx:
                return id_to_idx[key.lower()]
        return val

    if isinstance(out.get("edges"), list):
        norm_edges: list[Any] = []
        for edge in out["edges"][:24]:
            if isinstance(edge, Mapping):
                src = edge.get("from") if "from" in edge else (edge.get("source") if "source" in edge else (edge.get("src") if "src" in edge else edge.get("start")))
                dst = edge.get("to") if "to" in edge else (edge.get("target") if "target" in edge else (edge.get("dst") if "dst" in edge else edge.get("end")))
                raw_lbl = edge.get("label") if "label" in edge else edge.get("text", "")
                lbl = "" if raw_lbl is None else (raw_lbl.strip()[:100] if isinstance(raw_lbl, str) else raw_lbl)
                norm_edges.append([_resolve_endpoint(src), _resolve_endpoint(dst), lbl])
            elif isinstance(edge, (list, tuple)) and len(edge) in (2, 3):
                if len(edge) == 2:
                    lbl: Any = ""
                else:
                    lbl = edge[2].strip() if isinstance(edge[2], str) else edge[2]
                norm_edges.append([_resolve_endpoint(edge[0]), _resolve_endpoint(edge[1]), lbl])
            else:
                norm_edges.append(edge)
        out["edges"] = norm_edges
    return out


def _normalize_visual_spec(kind: str, spec: dict[str, Any], args_model: Any = None) -> dict[str, Any]:
    out = dict(spec)
    model_fields = getattr(args_model, "model_fields", None) or {}
    title = str(out.get("title") or "").strip()
    if title and "summary" not in out and (not model_fields or "summary" in model_fields):
        out["summary"] = title
    if kind == "diagram" and (not model_fields or {"nodes", "edges", "kind"} <= set(model_fields)):
        return _normalize_diagram_spec(out)
    if kind in ("chart", "metric_chart") and (not model_fields or "data_origin" in model_fields):
        basis = out.pop("basis", None)
        if "data_origin" not in out and basis is not None:
            out["data_origin"] = basis
        if str(out.get("data_origin") or "").strip().lower() == "illustrative":
            out["data_origin"] = "teaching"
        if isinstance(out.get("points"), list):
            out["points"] = [
                {**dict(pt), "tone": _norm_tone(pt.get("tone"), "accent")} if isinstance(pt, Mapping) else pt
                for pt in out["points"]
            ]
    return out


def validate_render_visual_call(
    kind: str,
    spec: Any,
    sources: list[dict[str, Any]] | None = None,
    position: int = 0,
    *,
    fallback_validator: Any = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Validate `(kind, spec)` via VisualRegistry (or fallback_validator), returning `(block, error_payload)`."""
    reg = resolve_harness_registry()
    clean_kind = str(kind or "").strip()
    if clean_kind.startswith("render_"):
        clean_kind = clean_kind[len("render_") :]

    vis_spec = reg.visuals.resolve(clean_kind) or reg.visuals.resolve(kind)
    available_kinds = [v.kind for v in reg.visuals.all()]

    if vis_spec is None:
        if fallback_validator is not None and clean_kind and isinstance(spec, dict):
            tool_name = kind if str(kind).startswith("render_") else f"render_{clean_kind}"
            block, warn = fallback_validator(tool_name, spec, list(sources or ()), position)
            if block is not None and warn is None:
                return block, None
        return None, teaching_error(
            "UNKNOWN_VISUAL_KIND",
            f"未注册的视觉卡片类型，可用 kind 为 {', '.join(available_kinds)[:300]}。",
            expected_schema={"kind": available_kinds, "spec": "object"},
            suggestions=available_kinds,
            extra={"validation_fields": ["kind"]},
        )

    if not isinstance(spec, dict):
        return None, teaching_error(
            "INVALID_VISUAL_SPEC",
            "视觉卡片参数 `spec` 必须是 JSON 对象。",
            expected_schema=describe_type_schema(vis_spec.args_model),
            suggestions=[f"检查 {vis_spec.kind} 必填字段"],
            extra={"validation_fields": ["spec"]},
        )

    spec = _normalize_visual_spec(vis_spec.kind, spec, vis_spec.args_model)

    try:
        vis_spec.args_model.model_validate(spec)
    except ValidationError as exc:
        schema = describe_type_schema(vis_spec.args_model)
        return None, teaching_error(
            "INVALID_VISUAL_SPEC",
            f"视觉卡片 {vis_spec.kind!r} 参数校验失败。{_spec_issue(exc, schema)} {vis_spec.description[:300]}"[:630],
            expected_schema=schema,
            suggestions=[f"修正 {vis_spec.kind} 字段后重试"],
            extra={"validation_fields": extract_validation_fields(exc)},
        )

    block, warn = vis_spec.validator(vis_spec.kind, spec, list(sources or ()), position)
    if warn or block is None:
        warn_lower = str(warn or "").lower()
        v_fields = ["sources"] if ("source" in warn_lower or "code indices" in warn_lower) else ["spec"]
        return None, teaching_error(
            "VISUAL_VALIDATION_FAILED",
            f"视觉卡片 {vis_spec.kind!r} 校验未通过。{warn or 'invalid_spec'}。{vis_spec.description[:300]}",
            expected_schema=describe_type_schema(vis_spec.args_model),
            suggestions=[f"修正 {vis_spec.kind} 证据引用或结构后重试"],
            extra={"validation_fields": v_fields},
        )
    return block, None


def execute_render_visual_arguments(
    tc_arguments: str | Mapping[str, Any],
    sources: Sequence[Mapping[str, Any]],
    position: int,
    *,
    fallback_validator: Any = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Normalize stringified `spec` or flattened `{kind, ...}` payloads, then run strict validation."""
    parsed: dict[str, Any] | None = None
    if isinstance(tc_arguments, Mapping):
        parsed = dict(tc_arguments)
    elif isinstance(tc_arguments, str):
        parsed = _parse_json_object(tc_arguments)
    if parsed is None:
        reg = resolve_harness_registry()
        available_kinds = [v.kind for v in reg.visuals.all()]
        return None, teaching_error(
            "INVALID_VISUAL_ARGUMENTS",
            'render_visual 参数必须是合法 JSON 对象，格式为 {"kind": "...", "spec": {...}}。',
            expected_schema={"kind": available_kinds, "spec": "object"},
            suggestions=available_kinds,
            extra={"validation_fields": ["<root>"]},
        )

    kind = str(parsed.get("kind") or "").strip()
    if "spec" in parsed:
        raw_spec = parsed.get("spec")
        if isinstance(raw_spec, Mapping):
            norm_spec: Any = dict(raw_spec)
        elif isinstance(raw_spec, str):
            decoded = _parse_json_object(raw_spec)
            norm_spec = decoded if decoded is not None else raw_spec
        else:
            norm_spec = raw_spec
    else:
        flattened = {k: v for k, v in parsed.items() if k != "kind"}
        norm_spec = flattened if flattened else None

    return validate_render_visual_call(
        kind,
        norm_spec,
        [dict(s) for s in sources],
        position,
        fallback_validator=fallback_validator,
    )


def build_visual_rejection(
    tc_name: str,
    tc_arguments: str | Mapping[str, Any],
    warn: Any,
    *,
    exhausted: bool,
) -> tuple[str, str, dict[str, Any], list[str], str, str]:
    """Build bounded LLM rejection payload and redacted telemetry fields for visual schema errors."""
    raw_warn_text = str(warn.get("message") if isinstance(warn, Mapping) else warn or f"validation_failed:{tc_name}")
    err_code = "visual_schema_retry_exhausted" if exhausted else "invalid_visual_schema"
    inner_code = str(warn.get("error_code") or "").strip().upper() if isinstance(warn, Mapping) else ""
    is_secret = inner_code in SECRET_ERROR_CODES or err_code.upper() in SECRET_ERROR_CODES
    validation_fields = extract_validation_fields(warn) if isinstance(warn, Mapping) else []
    warn_text = (
        f"secret_rejected:{tc_name}"
        if is_secret
        else (redact_telemetry_text(raw_warn_text, max_len=640) or f"validation_failed:{tc_name}")
    )

    if exhausted:
        rej_payload: dict[str, Any] = {
            "status": "rejected",
            "error_code": err_code,
            "tool": tc_name,
            "recovery_hint": (
                "Visual schema retry limit reached; deliver prose explanation directly "
                "without calling this visual tool again."
            ),
        }
    else:
        rej_payload = {"status": "rejected", "error_code": err_code, "reason": warn_text}
        if isinstance(warn, Mapping):
            bounded_schema = _bound_expected_schema(warn.get("expected_schema"))
            if bounded_schema is not None:
                rej_payload["expected_schema"] = bounded_schema
            if not is_secret:
                raw_sugg = warn.get("suggestions")
                if isinstance(raw_sugg, Sequence) and not isinstance(raw_sugg, (str, bytes)):
                    sugg = [
                        clean
                        for s in raw_sugg
                        if (clean := redact_telemetry_text(str(s), max_len=200))
                    ][:8]
                    if sugg:
                        rej_payload["suggestions"] = sugg
            if validation_fields:
                rej_payload["validation_fields"] = validation_fields

    if is_secret:
        arg_preview = ""
        res_preview = ""
    else:
        try:
            raw_arg = (
                tc_arguments
                if isinstance(tc_arguments, str)
                else json.dumps(dict(tc_arguments), ensure_ascii=False)
            )
        except Exception:
            raw_arg = str(tc_arguments)
        arg_preview = redact_telemetry_text(raw_arg, max_len=180)
        res_preview = redact_telemetry_text(warn_text, max_len=240)
    return err_code, warn_text, rej_payload, validation_fields, arg_preview, res_preview


async def render_visual_tool(
    _session: AsyncSession,
    _ctx: AgentToolContext,
    args: RenderVisualArgs,
) -> dict[str, Any]:
    block, err = validate_render_visual_call(args.kind, args.spec, sources=[], position=0)
    if err is not None or block is None:
        return err or teaching_error("VISUAL_VALIDATION_FAILED", "Visual validation failed")
    return {
        "ok": True,
        "status": "rendered",
        "kind": str(block.get("type") or args.kind),
        "card_id": block.get("id", "b1"),
        "_ui_visual_block": block,
    }


RENDER_VISUAL_SPEC = AgentToolSpec(
    name="render_visual",
    description=(
        "Render one declarative interactive visual teaching block. Key spec shapes: "
        'diagram={title,summary,kind:"flow"|"architecture"|"layered_architecture"|"state"|"sequence"|"decision_tree",'
        'basis:"teaching"|"project",nodes:["A","B"]|[{id,label,detail?,tone?}],edges:[[0,1,"lbl"]]|[{from,to,label?}],'
        'layers?:[{level,label,tone,nodes:[{label,detail?,tone?}]}],sources:[]}; '
        "table={title,summary,columns:[...],rows:[[...]],highlight_row?,highlight_col?,highlight_label?,verdict?}; "
        "step_stepper={title,summary,steps:[{label,note,state_badge?,payload?,metrics?}]}; "
        "analogy_card={title,summary,core_intuition,analogy,takeaway?}; "
        'chart={title,summary,data_origin:"teaching"|"observed",unit,points:[{label,value}]}; '
        "mindmap={title,summary,root:{label,detail?},branches:[{label,children:[{label,detail?}]}]}; "
        "also code_block, interactive_lab, micro_check, interview_playbook, formula_breakdown. "
        'Teaching diagrams use basis="teaching", sources=[] even when illustrating code; use basis="project" '
        "only with explicit verified numeric source indices."
    ),
    args_model=RenderVisualArgs,
    side_effect_level="READ_ONLY",
    handler=render_visual_tool,
)
