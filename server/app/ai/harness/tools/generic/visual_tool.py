"""Generic declarative visual teaching tool (`render_visual`) backed by VisualRegistry."""
from __future__ import annotations

from typing import Any

from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.registry.settings import describe_type_schema
from app.ai.harness.tools.generic.errors import resolve_harness_registry, teaching_error
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs


class RenderVisualArgs(StrictToolArgs):
    kind: str = Field(
        min_length=1,
        max_length=64,
        description="Registered visual block kind (e.g. diagram, analogy_card, table, step_stepper, interactive_lab, code_block, chart, micro_check, interview_playbook, formula_breakdown, mindmap).",
    )
    spec: dict[str, Any] = Field(description="Declarative JSON payload matching the visual kind schema.")


def _spec_issue(exc: ValidationError, schema: dict[str, Any]) -> str:
    # Extra keys and validator messages can echo arbitrary model input into the trace.
    fields = schema.get("properties", {})
    issues = []
    for error in exc.errors(include_input=False, include_context=False, include_url=False)[:3]:
        path = error["loc"]
        field = f"spec.{path[0]}" if path and path[0] in fields else "spec"
        issues.append(f"{field} {error['type']}")
    allowed = ", ".join(fields)[:180]
    return "，".join(issues) + (f"。spec 只接受 {allowed}。" if allowed else "")


def validate_render_visual_call(
    kind: str,
    spec: dict[str, Any],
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
        if fallback_validator is not None:
            tool_name = kind if str(kind).startswith("render_") else f"render_{clean_kind}"
            block, warn = fallback_validator(tool_name, spec, list(sources or ()), position)
            if block is not None and warn is None:
                return block, None
        return None, teaching_error(
            "UNKNOWN_VISUAL_KIND",
            f"未注册的视觉卡片类型，可用 kind 为 {', '.join(available_kinds)[:300]}。",
            expected_schema={"kind": available_kinds, "spec": "object"},
            suggestions=available_kinds,
        )

    if not isinstance(spec, dict):
        return None, teaching_error(
            "INVALID_VISUAL_SPEC",
            "视觉卡片参数 `spec` 必须是 JSON 对象。",
            expected_schema=describe_type_schema(vis_spec.args_model),
            suggestions=[f"检查 {vis_spec.kind} 必填字段"],
        )

    try:
        vis_spec.args_model.model_validate(spec)
    except ValidationError as exc:
        schema = describe_type_schema(vis_spec.args_model)
        return None, teaching_error(
            "INVALID_VISUAL_SPEC",
            f"视觉卡片 {vis_spec.kind!r} 参数校验失败。{_spec_issue(exc, schema)} {vis_spec.description[:300]}"[:630],
            expected_schema=schema,
            suggestions=[f"修正 {vis_spec.kind} 字段后重试"],
        )

    block, warn = vis_spec.validator(vis_spec.kind, spec, list(sources or ()), position)
    if warn or block is None:
        return None, teaching_error(
            "VISUAL_VALIDATION_FAILED",
            f"视觉卡片 {vis_spec.kind!r} 校验未通过。{warn or 'invalid_spec'}。{vis_spec.description[:300]}",
            expected_schema=describe_type_schema(vis_spec.args_model),
            suggestions=[f"修正 {vis_spec.kind} 证据引用或结构后重试"],
        )
    return block, None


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
        "Render one declarative interactive visual teaching block (diagram, analogy_card, table, "
        "step_stepper, interactive_lab, code_block, chart, micro_check, interview_playbook, "
        'formula_breakdown, mindmap). Teaching diagrams use spec.basis="teaching", sources=[] '
        'even when illustrating code. Use basis="project" only with explicit verified numeric '
        'source indices, never inferred from tool calls, paths or line numbers.'
    ),
    args_model=RenderVisualArgs,
    side_effect_level="READ_ONLY",
    handler=render_visual_tool,
)
