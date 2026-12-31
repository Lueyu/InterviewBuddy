"""Pydantic v2 schemas and L0/L1 guardrails for sparse workspace Pack Overlays (ai layer)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.ai.harness.contracts.specs import VALID_TIER_A_TOOL_NAMES
from app.ai.packs.schema import (
    DeliveryHabitSpec,
    LoadedPack,
    PackCompetencyDomain,
    PackGrillTree,
    PackMasteryDimension,
    PackStarterQuestionSpec,
    VoiceMockAgendaBlock,
    _SAFE_ID_RE,
)

# L0 capabilities that an overlay may NEVER escalate from False -> True.
RESTRICTED_CAPABILITIES: frozenset[str] = frozenset({
    "code_ide", "repo_scan", "docker_sandbox", "sandbox", "case_exhibit", "pptx_redaction",
})
ALLOWED_UI_CAPABILITY_KEYS: frozenset[str] = frozenset({
    "code_ide", "repo_scan", "docker_sandbox", "sandbox",
    "case_exhibit", "pptx_redaction", "voice_asr", "online_podcast",
})
OVERLAY_SECTION_KEYS: tuple[str, ...] = (
    "system_prompt_append_zh", "system_prompt_append_en",
    "tools_disable", "workflows_disable", "ui_capabilities_patch",
    "tracks_patch", "competencies_patch", "rubrics_patch", "mastery_rubric_patch",
    "grill_trees_patch", "voice_mock_blueprint_patch", "delivery_habits_patch",
    "asr_hotwords_patch", "project_dimensions_override",
    "starter_bank_additions", "starter_bank_disable", "curriculum_templates",
)
PACK_OVERLAY_EXPECTED_SCHEMA: dict[str, Any] = {
    "schema_version": 1,
    "base_pack_id": "bound official pack id (ai-engineering | management-consulting)",
    "L1_guardrailed": {
        "tools_disable": ["subset of base allowed_tools (disable only, never escalate)"],
        "workflows_disable": ["subset of base workflows"],
        "ui_capabilities_patch": {"online_podcast": "bool (never flip False->True on restricted capabilities)"},
        "competencies_patch": {"weights": {"<key>": "0..100"}, "target_levels": {"<key>": "1.0..5.0"}, "upsert": ["PackCompetencyDomain"], "archive": ["<key>"]},
        "rubrics_patch": {"upsert": [{"id": "<rubric_id>", "weight_overrides": {}, "add_criteria": [], "add_fail_closed_rules": [], "remove_fail_closed_rules": [], "rubric_append_zh": "", "rubric_append_en": ""}]},
        "mastery_rubric_patch": {"pass_score": "20..100 (<60 labels custom_relaxed_rubric=true)", "questions_per_gate": "1..6", "missing_dimension_score_cap": "0..95", "add_dimensions": [{"key": "slug", "label_zh": "中文", "label_en": "EN"}]},
    },
    "L2_free": {
        "system_prompt_append_zh": "string (<=2000 chars)",
        "system_prompt_append_en": "string (<=2000 chars)",
        "tracks_patch": {"<track_id>": {"name_zh": "...", "default_level": "...", "target_role_zh": "...", "focus_domains": [], "keywords": []}},
        "grill_trees_patch": {"upsert": ["PackGrillTree"], "append_probes": {"<tree_id>": {"<stage_id>": ["probe"]}}},
        "voice_mock_blueprint_patch": {"duration_options_minutes": [15, 30], "default_duration_minutes": 30, "min_questions": 6, "calibration_question_count": 2, "interviewer_reply_max_chars": 220, "agenda_blocks": ["VoiceMockAgendaBlock"]},
        "delivery_habits_patch": {"upsert": ["DeliveryHabitSpec"], "disable": ["<habit_id>"]},
        "asr_hotwords_patch": {"add": ["term"], "remove": ["term"]},
        "project_dimensions_override": ["dim1", "dim2"],
        "starter_bank_additions": ["PackStarterQuestionSpec"],
        "starter_bank_disable": ["question id or short_code"],
        "curriculum_templates": [{"id": "slug", "title_zh": "...", "title_en": "...", "kind": "metric_card|valuation|framework|architecture|custom", "focus_prompt_zh": "...", "metrics": ["SSSG"]}],
    },
}


class PackOverlayValidationError(ValueError):
    """Fail-closed overlay validation error carrying structured self-correction metadata."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        expected_schema: dict[str, Any] | None = None,
        suggestions: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.error_code = error_code
        self.message = message
        self.expected_schema = expected_schema or PACK_OVERLAY_EXPECTED_SCHEMA
        self.suggestions = [str(s) for s in suggestions if str(s)]
        super().__init__(message)


class CompetenciesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weights: dict[str, int] = Field(default_factory=dict)
    target_levels: dict[str, float] = Field(default_factory=dict)
    upsert: list[PackCompetencyDomain] = Field(default_factory=list, max_length=16)
    archive: list[str] = Field(default_factory=list, max_length=24)

    @field_validator("weights")
    @classmethod
    def _check_weights(cls, v: dict[str, int]) -> dict[str, int]:
        for k, w in v.items():
            if not str(k).strip() or not (0 <= int(w) <= 100):
                raise ValueError(f"Invalid competency weight {k!r}: {w!r} (must be 0..100)")
        return {str(k).strip(): int(w) for k, w in v.items()}

    @field_validator("target_levels")
    @classmethod
    def _check_levels(cls, v: dict[str, float]) -> dict[str, float]:
        for k, lvl in v.items():
            if not str(k).strip() or not (1.0 <= float(lvl) <= 5.0):
                raise ValueError(f"Invalid target_level {k!r}: {lvl!r} (must be 1.0..5.0)")
        return {str(k).strip(): round(float(lvl), 2) for k, lvl in v.items()}


class PackRubricPatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=64)
    name_zh: str | None = Field(default=None, max_length=200)
    name_en: str | None = Field(default=None, max_length=200)
    weight_overrides: dict[str, int] = Field(default_factory=dict)
    add_dimensions: list[Any] = Field(default_factory=list, max_length=12)
    add_criteria: list[Any] = Field(default_factory=list, max_length=16)
    add_fail_closed_rules: list[str] = Field(default_factory=list, max_length=12)
    remove_fail_closed_rules: list[str] = Field(default_factory=list, max_length=12)
    rubric_append_zh: str = Field(default="", max_length=1500)
    rubric_append_en: str = Field(default="", max_length=1500)


class RubricsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upsert: list[PackRubricPatchItem] = Field(default_factory=list, max_length=12)


class MasteryRubricPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    questions_per_gate: int | None = Field(default=None, ge=1, le=6)
    pass_score: int | None = Field(default=None, ge=20, le=100)
    missing_dimension_score_cap: int | None = Field(default=None, ge=0, le=95)
    add_dimensions: list[PackMasteryDimension] = Field(default_factory=list, max_length=8)


class TrackPatchSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name_zh: str | None = Field(default=None, min_length=1, max_length=160)
    name_en: str | None = Field(default=None, min_length=1, max_length=160)
    description_zh: str | None = Field(default=None, max_length=800)
    description_en: str | None = Field(default=None, max_length=800)
    default_level: str | None = Field(default=None, max_length=32)
    target_role_zh: str | None = Field(default=None, max_length=160)
    target_role_en: str | None = Field(default=None, max_length=160)
    role_suggestions: list[dict[str, str]] | None = None
    focus_directions: list[Any] | None = None
    focus_domains: list[str] | None = None
    keywords: list[str] | None = None


class GrillTreesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upsert: list[PackGrillTree] = Field(default_factory=list, max_length=8)
    append_probes: dict[str, dict[str, list[str]]] = Field(default_factory=dict)


class VoiceMockBlueprintPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    duration_options_minutes: list[int] | None = Field(default=None, min_length=1, max_length=8)
    default_duration_minutes: int | None = Field(default=None, ge=5, le=120)
    min_questions: int | None = Field(default=None, ge=1, le=30)
    per_question_probe_safety_cap: int | None = Field(default=None, ge=1, le=20)
    safety_max_turns: int | None = Field(default=None, ge=1, le=100)
    calibration_question_count: int | None = Field(default=None, ge=0, le=10)
    interviewer_reply_max_chars: int | None = Field(default=None, ge=40, le=600)
    agenda_blocks: list[VoiceMockAgendaBlock] | None = Field(default=None, min_length=1, max_length=12)

    @field_validator("duration_options_minutes")
    @classmethod
    def _check_durations(cls, opts: list[int] | None) -> list[int] | None:
        if opts is None:
            return None
        out: list[int] = []
        for val in opts:
            if type(val) is not int or not (5 <= val <= 120):
                raise ValueError(f"duration_options_minutes entries must be 5..120 ints, got {val!r}")
            if val not in out:
                out.append(val)
        return out

    @field_validator("agenda_blocks")
    @classmethod
    def _check_agenda_blocks(cls, blocks: list[VoiceMockAgendaBlock] | None) -> list[VoiceMockAgendaBlock] | None:
        if blocks is None:
            return None
        seen: set[str] = set()
        for blk in blocks:
            if blk.id in seen:
                raise ValueError(f"Duplicate agenda block id: {blk.id!r}")
            seen.add(blk.id)
        return blocks


class DeliveryHabitsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upsert: list[DeliveryHabitSpec] = Field(default_factory=list, max_length=16)
    disable: list[str] = Field(default_factory=list, max_length=24)


class ListDeltaPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    add: list[str] = Field(default_factory=list, max_length=120)
    remove: list[str] = Field(default_factory=list, max_length=120)


class CurriculumTemplateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=64)
    title_zh: str = Field(min_length=1, max_length=120)
    title_en: str = Field(default="", max_length=120)
    kind: Literal["metric_card", "valuation", "framework", "architecture", "custom"] = "custom"
    focus_prompt_zh: str = Field(default="", max_length=1200)
    metrics: list[str] = Field(default_factory=list, max_length=24)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_ID_RE.match(clean):
            raise ValueError(f"Invalid curriculum template id: {value!r}")
        return clean


class PackOverlayPatch(BaseModel):
    """Sparse declarative Strategic Merge Patch stored at `packs/<base_pack_id>/overlay.json`."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    base_pack_id: str = Field(min_length=2, max_length=64)
    updated_note: str = Field(default="", max_length=300)
    tools_disable: list[str] = Field(default_factory=list, max_length=32)
    workflows_disable: list[str] = Field(default_factory=list, max_length=16)
    ui_capabilities_patch: dict[str, bool] = Field(default_factory=dict)
    competencies_patch: CompetenciesPatch | None = None
    rubrics_patch: RubricsPatch | None = None
    mastery_rubric_patch: MasteryRubricPatch | None = None
    system_prompt_append_zh: str = Field(default="", max_length=2000)
    system_prompt_append_en: str = Field(default="", max_length=2000)
    tracks_patch: dict[str, TrackPatchSpec] = Field(default_factory=dict)
    grill_trees_patch: GrillTreesPatch | None = None
    voice_mock_blueprint_patch: VoiceMockBlueprintPatch | None = None
    delivery_habits_patch: DeliveryHabitsPatch | None = None
    asr_hotwords_patch: ListDeltaPatch | None = None
    project_dimensions_override: list[str] | None = Field(default=None, max_length=16)
    starter_bank_additions: list[PackStarterQuestionSpec] = Field(default_factory=list, max_length=30)
    starter_bank_disable: list[str] = Field(default_factory=list, max_length=30)
    curriculum_templates: list[CurriculumTemplateSpec] = Field(default_factory=list, max_length=16)

    @field_validator("base_pack_id")
    @classmethod
    def _check_pack_id(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_ID_RE.match(clean):
            raise ValueError(f"Invalid base_pack_id: {value!r}")
        return clean

    @field_validator("tracks_patch")
    @classmethod
    def _check_track_ids(cls, v: dict[str, TrackPatchSpec]) -> dict[str, TrackPatchSpec]:
        for tid in v:
            if not _SAFE_ID_RE.match(str(tid).strip()):
                raise ValueError(f"Invalid track id in tracks_patch: {tid!r}")
        return v


def enforce_overlay_guardrails(base: LoadedPack, overlay: PackOverlayPatch) -> None:
    if overlay.base_pack_id != base.manifest.id:
        raise PackOverlayValidationError(
            "PACK_OVERLAY_BASE_MISMATCH",
            f"补丁目标包 {overlay.base_pack_id!r} 与当前工作区绑定包 {base.manifest.id!r} 不一致。",
            suggestions=[f"请将 base_pack_id 设为 {base.manifest.id!r}。"],
        )
    base_tools = set(base.manifest.allowed_tools)
    invalid_tools = [t for t in overlay.tools_disable if t not in VALID_TIER_A_TOOL_NAMES]
    if invalid_tools:
        raise PackOverlayValidationError(
            "PACK_OVERLAY_INVALID_TOOL",
            f"tools_disable 包含非法或非 Tier-A 工具：{invalid_tools}",
            suggestions=[f"仅可禁用当前官方包已声明的工具：{sorted(base_tools)}"],
        )
    unknown_workflows = [w for w in overlay.workflows_disable if base.manifest.workflows and w not in base.manifest.workflows]
    if unknown_workflows:
        raise PackOverlayValidationError(
            "PACK_OVERLAY_INVALID_WORKFLOW",
            f"workflows_disable 包含未在官方包中声明的工作流：{unknown_workflows}",
            suggestions=[f"可选工作流：{list(base.manifest.workflows)}"],
        )
    base_caps = base.manifest.ui_capabilities.model_dump()
    for cap_key, wanted in overlay.ui_capabilities_patch.items():
        if cap_key not in ALLOWED_UI_CAPABILITY_KEYS:
            raise PackOverlayValidationError(
                "PACK_OVERLAY_UNKNOWN_CAPABILITY",
                f"未知的 ui_capabilities 键：{cap_key!r}。",
                suggestions=[f"合法键：{sorted(ALLOWED_UI_CAPABILITY_KEYS)}"],
            )
        if wanted is True and not bool(base_caps.get(cap_key, False)) and cap_key in RESTRICTED_CAPABILITIES:
            raise PackOverlayValidationError(
                "PACK_OVERLAY_CAPABILITY_ESCALATION_DENIED",
                f"L0 安全天花板拦截：官方包 {base.manifest.id!r} 未开放 {cap_key!r}，禁止通过 /pack Overlay 反向提权开启。",
                suggestions=["Overlay 仅支持在官方能力天花板内裁剪（禁用），不可越权开启代码仓、IDE 或沙箱能力。"],
            )
    if overlay.mastery_rubric_patch is not None:
        base_mr = base.manifest.mastery_rubric
        eff_pass = overlay.mastery_rubric_patch.pass_score if overlay.mastery_rubric_patch.pass_score is not None else (base_mr.pass_score if base_mr else 80)
        eff_cap = (
            overlay.mastery_rubric_patch.missing_dimension_score_cap
            if overlay.mastery_rubric_patch.missing_dimension_score_cap is not None
            else (base_mr.missing_dimension_score_cap if base_mr else 60)
        )
        if eff_cap >= eff_pass:
            raise PackOverlayValidationError(
                "PACK_OVERLAY_INVALID_MASTERY_RUBRIC",
                f"缺维分数封顶 ({eff_cap}) 必须严格低于过关分 ({eff_pass})。",
                suggestions=[f"请将 missing_dimension_score_cap 调低到 < {eff_pass}。"],
            )


def validate_pack_overlay(base: LoadedPack, raw_payload: Mapping[str, Any] | PackOverlayPatch) -> PackOverlayPatch:
    if isinstance(raw_payload, PackOverlayPatch):
        overlay = raw_payload
    else:
        data = dict(raw_payload)
        data.setdefault("schema_version", 1)
        data.setdefault("base_pack_id", base.manifest.id)
        for forbidden_key in ("allowed_tools_add", "enable_tools", "add_tools", "allowed_tools", "privacy_guard", "id"):
            if forbidden_key in data:
                raise PackOverlayValidationError(
                    "PACK_OVERLAY_L0_FORBIDDEN_FIELD",
                    f"L0 安全边界禁止直接覆写或提权字段 {forbidden_key!r}。",
                    suggestions=["工具权限仅允许通过 tools_disable 收敛子集；不可修改包 id、隐私黑名单或反向添加工具。"],
                )
        try:
            overlay = PackOverlayPatch.model_validate(data)
        except ValidationError as exc:
            raise PackOverlayValidationError(
                "PACK_OVERLAY_SCHEMA_INVALID",
                f"Pack Overlay 字段校验失败：{exc.errors()[0].get('msg') if exc.errors() else exc}",
                suggestions=["请核对 expected_schema 中的字段名、取值范围与类型，仅传入允许的稀疏补丁键。"],
            ) from exc
    enforce_overlay_guardrails(base, overlay)
    return overlay


def assess_overlay_relaxation(base: LoadedPack, overlay: PackOverlayPatch | None) -> tuple[bool, list[str]]:
    """Decision 2A: detect weakened pass thresholds or removed red-flag rules and label honestly."""
    if overlay is None:
        return False, []
    reasons: list[str] = []
    mrp = overlay.mastery_rubric_patch
    if mrp is not None:
        base_pass = base.manifest.mastery_rubric.pass_score if base.manifest.mastery_rubric else 80
        if mrp.pass_score is not None and (mrp.pass_score < 60 or base_pass - mrp.pass_score >= 20):
            reasons.append(f"过关门槛从 {base_pass} 下调至 {mrp.pass_score}")
        if mrp.missing_dimension_score_cap is not None and mrp.missing_dimension_score_cap >= 75:
            reasons.append(f"缺维分数封顶放宽至 {mrp.missing_dimension_score_cap}")
    if overlay.rubrics_patch is not None:
        base_by_id = {r.id: set(r.fail_closed_rules) for r in base.rubrics}
        for item in overlay.rubrics_patch.upsert:
            removed = [r for r in item.remove_fail_closed_rules if r in base_by_id.get(item.id, set())]
            if removed:
                reasons.append(f"评分标尺 {item.id} 移除了 {len(removed)} 条红线约束")
    return bool(reasons), reasons


def is_overlay_empty(overlay: PackOverlayPatch | None) -> bool:
    if overlay is None:
        return True
    blank = PackOverlayPatch(base_pack_id=overlay.base_pack_id).model_dump(mode="json")
    cur = overlay.model_dump(mode="json")
    blank.pop("updated_note", None)
    cur.pop("updated_note", None)
    return cur == blank


def summarize_pack_overlay(base: LoadedPack, overlay: PackOverlayPatch | None) -> list[dict[str, Any]]:
    if overlay is None or is_overlay_empty(overlay):
        return []
    items: list[dict[str, Any]] = []
    if overlay.system_prompt_append_zh.strip() or overlay.system_prompt_append_en.strip():
        items.append({"key": "system_prompt", "label_zh": "面试官风格已追加", "label_en": "Interviewer style appended"})
    if overlay.tools_disable:
        items.append({"key": "tools_disable", "label_zh": f"已裁剪工具 {len(overlay.tools_disable)} 项", "label_en": f"{len(overlay.tools_disable)} tool(s) disabled"})
    if overlay.workflows_disable:
        items.append({"key": "workflows_disable", "label_zh": f"已关闭工作流 {len(overlay.workflows_disable)} 项", "label_en": f"{len(overlay.workflows_disable)} workflow(s) disabled"})
    if overlay.ui_capabilities_patch:
        items.append({"key": "ui_capabilities", "label_zh": f"能力开关 {len(overlay.ui_capabilities_patch)} 项", "label_en": f"{len(overlay.ui_capabilities_patch)} capability toggle(s)"})
    if overlay.tracks_patch:
        items.append({"key": "tracks", "label_zh": f"子轨定制 {len(overlay.tracks_patch)} 项", "label_en": f"{len(overlay.tracks_patch)} track(s) customized"})
    if overlay.competencies_patch:
        cp = overlay.competencies_patch
        cnt = len(cp.weights) + len(cp.target_levels) + len(cp.upsert) + len(cp.archive)
        if cnt:
            items.append({"key": "competencies", "label_zh": f"能力域微调 {cnt} 项", "label_en": f"{cnt} competency tweak(s)"})
    if overlay.rubrics_patch and overlay.rubrics_patch.upsert:
        items.append({"key": "rubrics", "label_zh": f"Rubric 已自定义 ({len(overlay.rubrics_patch.upsert)})", "label_en": f"Rubrics customized ({len(overlay.rubrics_patch.upsert)})"})
    if overlay.mastery_rubric_patch:
        items.append({"key": "mastery_rubric", "label_zh": "精讲过关门槛已微调", "label_en": "Mastery gate tuned"})
    if overlay.grill_trees_patch and (overlay.grill_trees_patch.upsert or overlay.grill_trees_patch.append_probes):
        items.append({"key": "grill_trees", "label_zh": "追问树已扩展", "label_en": "Grill trees extended"})
    if overlay.voice_mock_blueprint_patch:
        items.append({"key": "voice_mock", "label_zh": "语音面蓝图已定制", "label_en": "Voice mock blueprint customized"})
    if overlay.delivery_habits_patch and (overlay.delivery_habits_patch.upsert or overlay.delivery_habits_patch.disable):
        dh = overlay.delivery_habits_patch
        items.append({"key": "delivery_habits", "label_zh": f"表达盯防 +{len(dh.upsert)}/-{len(dh.disable)}", "label_en": f"Delivery habits +{len(dh.upsert)}/-{len(dh.disable)}"})
    if overlay.asr_hotwords_patch and (overlay.asr_hotwords_patch.add or overlay.asr_hotwords_patch.remove):
        hw = overlay.asr_hotwords_patch
        items.append({"key": "asr_hotwords", "label_zh": f"热词 +{len(hw.add)}" + (f"/-{len(hw.remove)}" if hw.remove else ""), "label_en": f"Hotwords +{len(hw.add)}" + (f"/-{len(hw.remove)}" if hw.remove else "")})
    if overlay.project_dimensions_override is not None:
        items.append({"key": "project_dimensions", "label_zh": "项目维度已自定义", "label_en": "Project dimensions customized"})
    if overlay.starter_bank_additions or overlay.starter_bank_disable:
        items.append({"key": "starter_bank", "label_zh": f"种子题 +{len(overlay.starter_bank_additions)}/-{len(overlay.starter_bank_disable)}", "label_en": f"Starter bank +{len(overlay.starter_bank_additions)}/-{len(overlay.starter_bank_disable)}"})
    if overlay.curriculum_templates:
        items.append({"key": "curriculum_templates", "label_zh": f"精讲模板 +{len(overlay.curriculum_templates)}", "label_en": f"Curriculum templates +{len(overlay.curriculum_templates)}"})
    relaxed, _reasons = assess_overlay_relaxation(base, overlay)
    if relaxed:
        items.append({"key": "custom_relaxed_rubric", "label_zh": "自定义宽松口径", "label_en": "Custom Relaxed Rubric", "tone": "warn"})
    return items


def build_mid_session_overlay_directive(base: LoadedPack, overlay: PackOverlayPatch | None, version: int) -> str:
    """Compact dynamic tail notice for KV-Cache-safe mid-session /pack updates (never mutates messages[0])."""
    if overlay is None or is_overlay_empty(overlay):
        return f"Workspace /pack overlay for {base.manifest.id} was reset to official defaults (v{version}). Follow base pack rules immediately."
    parts: list[str] = [f"Updated workspace /pack overlay for {base.manifest.id} (v{version}):"]
    if badges := [item["label_zh"] for item in summarize_pack_overlay(base, overlay)]:
        parts.append("Active changes: " + ", ".join(badges))
    if overlay.system_prompt_append_zh.strip():
        parts.append(f"Additional style/rules (ZH): {overlay.system_prompt_append_zh.strip()[:600]}")
    if overlay.system_prompt_append_en.strip():
        parts.append(f"Additional style/rules (EN): {overlay.system_prompt_append_en.strip()[:600]}")
    relaxed, reasons = assess_overlay_relaxation(base, overlay)
    if relaxed:
        parts.append(f"Note: custom_relaxed_rubric=true ({'; '.join(reasons)}) — label evaluations transparently.")
    return "\n".join(parts)


__all__ = [
    "ALLOWED_UI_CAPABILITY_KEYS", "CompetenciesPatch", "CurriculumTemplateSpec", "DeliveryHabitsPatch",
    "GrillTreesPatch", "ListDeltaPatch", "MasteryRubricPatch", "OVERLAY_SECTION_KEYS",
    "PACK_OVERLAY_EXPECTED_SCHEMA", "PackOverlayPatch", "PackOverlayValidationError", "PackRubricPatchItem",
    "RESTRICTED_CAPABILITIES", "RubricsPatch", "TrackPatchSpec", "VoiceMockBlueprintPatch",
    "assess_overlay_relaxation", "build_mid_session_overlay_directive", "enforce_overlay_guardrails",
    "is_overlay_empty", "summarize_pack_overlay", "validate_pack_overlay",
]
