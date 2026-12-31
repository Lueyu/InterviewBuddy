"""Pure Pack rubric resolution, strict LLM output schemas, and deterministic mastery verdict guard."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.ai.harness.registry import get_harness_registry
from app.ai.packs import resolve_pack_id_for_workspace
from app.domains.study.curriculum.srs import ReviewRating
from app.models import Workspace

DEFAULT_REQUIRED_DIMENSIONS: tuple[dict[str, str], ...] = (
    {"key": "mechanism", "label_zh": "核心机制与边界条件", "label_en": "Core Mechanism & Boundaries"},
    {"key": "tradeoffs_or_cost", "label_zh": "方案权衡与成本代价", "label_en": "Trade-offs & Cost"},
    {"key": "verified_metrics_or_bounds", "label_zh": "量化口径或诚实退路", "label_en": "Verified Metrics or Honest Bounds"},
)

MASTERY_JUDGE_SYSTEM = (
    "You are a ruthless senior domain interviewer grading a closed-book 3-question mastery gate.\n"
    "Return ONLY one valid JSON object matching the required JSON schema (no markdown fences, no extra prose).\n"
    "Evaluate the candidate's transcript STRICTLY against the supplied `required_dimensions` and "
    "`reference_cards`.\n"
    "Rules:\n"
    "1. For EVERY required dimension key in `required_dimensions`, emit one item in `dimensions` "
    "with the EXACT same `key`.\n"
    "2. Set `covered=true` ONLY if the candidate explicitly demonstrated concrete, accurate understanding "
    "for that dimension in their own answers. Vague hand-waving or skipping costs/metrics MUST be `covered=false`.\n"
    "3. Copy a short `verbatim_quote` from the candidate's transcript when `covered=true` (empty string if false), "
    "and write a specific, actionable `gap` in Chinese when `covered=false` (empty string if true).\n"
    "4. Provide `raw_score` (0..100 integer) reflecting overall depth and accuracy.\n"
    "5. Provide 0..5 concise Chinese `weak_tags` (e.g. '缺内存与延迟代价', '未说明边界退路') for real gaps only.\n"
    "6. Write a concise, sharp Chinese `summary` (<= 240 chars) naming concrete strengths and gaps."
)


class MasteryDimensionJudgment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64)
    covered: bool
    verbatim_quote: str = Field(max_length=260)
    gap: str = Field(max_length=260)


class MasteryGateLLMOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_score: int = Field(ge=0, le=100)
    dimensions: list[MasteryDimensionJudgment] = Field(min_length=1, max_length=12)
    weak_tags: list[str] = Field(max_length=8)
    summary: str = Field(min_length=1, max_length=600)


class MasteryStartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    note_id: int = Field(gt=0)
    card_id: int | None = Field(default=None, gt=0)


class MasteryRecordTurnArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    round_no: int = Field(ge=1, le=6)
    question_text: str = Field(min_length=1, max_length=1200)
    user_answer: str = Field(min_length=1, max_length=4000)
    probe_focus: str = Field(default="", max_length=160)
    source_fact_checked: bool = False


class MasteryEvaluateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request_id: str | None = Field(default=None, min_length=1, max_length=100)
    transcript_override: str | None = Field(default=None, max_length=8000)


class MasteryPeekArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    card_id: int | None = Field(default=None, gt=0)


class MasteryAbortArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(default="", max_length=200)


CARD_DIMENSION_ALIASES: dict[str, str] = {
    "core_mechanism": "mechanism",
    "principle": "mechanism",
    "code_mechanism": "mechanism",
    "tradeoff": "tradeoffs_or_cost",
    "tradeoffs": "tradeoffs_or_cost",
    "cost": "tradeoffs_or_cost",
    "tradeoffs_and_cost": "tradeoffs_or_cost",
    "metric": "verified_metrics_or_bounds",
    "metrics": "verified_metrics_or_bounds",
    "verified_metrics": "verified_metrics_or_bounds",
    "benchmark": "verified_metrics_or_bounds",
    "bounds": "verified_metrics_or_bounds",
    "failure_mode": "verified_metrics_or_bounds",
    "failure_modes": "verified_metrics_or_bounds",
}

EXTRA_DIMENSION_LABELS: dict[str, tuple[str, str]] = {
    "source_fact_check": ("本机源码事实核验", "Live Source Fact Check"),
    "architecture_tradeoff": ("架构权衡与边界", "Architecture Trade-offs"),
    "latency_budget": ("延迟与吞吐预算", "Latency & Throughput Budget"),
}


def resolve_pack_mastery_rubric(
    ws: Workspace | None,
    *,
    card_required_keys: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Resolve declarative `mastery_rubric` from the workspace's active Domain Pack."""
    from app.ai.packs.overlay import resolve_effective_loaded_pack

    reg = get_harness_registry().packs
    if not reg.ids() and not reg.explicitly_cleared:
        reg.load_default_packs()

    pack_id = resolve_pack_id_for_workspace(ws) if ws is not None else "ai-engineering"
    ws_id = getattr(ws, "id", None) if ws is not None else None
    loaded = resolve_effective_loaded_pack(pack_id, workspace_id=ws_id, registry=reg) or reg.get_loaded(pack_id) or reg.get_default()
    rubric = loaded.manifest.mastery_rubric if loaded is not None else None

    if rubric is not None:
        dims = [
            {"key": d.key, "label_zh": d.label_zh, "label_en": d.label_en}
            for d in rubric.required_dimensions
        ]
        questions_per_gate = int(rubric.questions_per_gate)
        pass_score = int(rubric.pass_score)
        score_cap = int(rubric.missing_dimension_score_cap)
        resolved_pack_id = loaded.manifest.id if loaded is not None else pack_id
    else:
        dims = [dict(d) for d in DEFAULT_REQUIRED_DIMENSIONS]
        questions_per_gate = 3
        pass_score = 80
        score_cap = 60
        resolved_pack_id = pack_id

    by_key = {d["key"]: d for d in dims}
    for raw_key in (str(k).strip() for k in card_required_keys if str(k).strip()):
        canonical = CARD_DIMENSION_ALIASES.get(raw_key.lower(), raw_key)
        if canonical in by_key:
            continue
        if canonical in EXTRA_DIMENSION_LABELS:
            lbl_zh, lbl_en = EXTRA_DIMENSION_LABELS[canonical]
            entry = {"key": canonical, "label_zh": lbl_zh, "label_en": lbl_en}
            dims.append(entry)
            by_key[canonical] = entry

    return {
        "pack_id": resolved_pack_id,
        "questions_per_gate": questions_per_gate,
        "pass_score": pass_score,
        "missing_dimension_score_cap": score_cap,
        "custom_relaxed_rubric": bool(getattr(loaded, "custom_relaxed_rubric", False)),
        "relaxed_rubric_reasons": list(getattr(loaded, "relaxed_rubric_reasons", ())),
        "required_dimensions": dims,
    }


def build_degraded_mastery_verdict(
    *,
    run_id: str,
    required_dimensions: list[dict[str, str]],
    peeked: bool,
    evaluated_at_iso: str,
) -> dict[str, Any]:
    """Build an explicit, non-fabricated degraded verdict when no LLM credential is available."""
    return {
        "run_id": run_id,
        "generation_mode": "degraded_no_llm",
        "llm_calls": 0,
        "tokens_used": 0,
        "model": None,
        "raw_score": None,
        "final_score": None,
        "capped": False,
        "capped_reasons": [],
        "missing_dimensions": [],
        "peeked": peeked,
        "verdict": "manual_self_check_required",
        "passed": False,
        "dimensions": [
            {
                "key": d["key"],
                "label_zh": d.get("label_zh") or d["key"],
                "label_en": d.get("label_en") or d["key"],
                "covered": False,
                "verbatim_quote": "",
                "gap": "未配置模型密钥，请对照右侧参考答案人工自评。",
            }
            for d in required_dimensions
        ],
        "weak_tags": [],
        "summary": "当前未配置可用模型密钥，已诚实降级为人工对照参考答案自评，系统不会伪造 AI 分数。",
        "evaluated_at": evaluated_at_iso,
    }


def apply_deterministic_mastery_verdict(
    llm_output: MasteryGateLLMOutput,
    *,
    required_dimensions: list[dict[str, str]],
    pass_score: int,
    missing_dimension_score_cap: int,
    peeked: bool,
) -> dict[str, Any]:
    """Enforce deterministic Python hard cap & verdict on top of structured LLM judgment."""
    raw_score = max(0, min(100, int(llm_output.raw_score)))
    judged_map: dict[str, MasteryDimensionJudgment] = {}
    for item in llm_output.dimensions:
        key = item.key.strip()
        if key and key not in judged_map:
            judged_map[key] = item

    normalized_dims: list[dict[str, Any]] = []
    missing_keys: list[str] = []
    missing_labels_zh: list[str] = []

    for req in required_dimensions:
        key = req["key"]
        label_zh = req.get("label_zh") or key
        label_en = req.get("label_en") or key
        judged = judged_map.get(key)
        covered = bool(judged.covered) if judged is not None else False
        quote = judged.verbatim_quote.strip() if judged is not None else ""
        gap = judged.gap.strip() if judged is not None else ""
        if not covered:
            missing_keys.append(key)
            missing_labels_zh.append(label_zh)
            if not gap:
                gap = f"未覆盖必填维度「{label_zh}」"
        normalized_dims.append(
            {
                "key": key,
                "label_zh": label_zh,
                "label_en": label_en,
                "covered": covered,
                "verbatim_quote": quote,
                "gap": gap,
            }
        )

    capped_reasons: list[str] = [f"missing:{k}" for k in missing_keys]
    if peeked:
        capped_reasons.append("peeked_during_gate")

    capped = bool(capped_reasons)
    if capped:
        final_score = min(raw_score, int(missing_dimension_score_cap))
        verdict: ReviewRating = "again"
    elif raw_score >= int(pass_score):
        final_score = raw_score
        verdict = "good"
    elif raw_score >= int(missing_dimension_score_cap):
        final_score = raw_score
        verdict = "hard"
    else:
        final_score = raw_score
        verdict = "again"

    weak_tags: list[str] = []
    for tag in llm_output.weak_tags:
        clean = tag.strip()[:64]
        if clean and clean not in weak_tags:
            weak_tags.append(clean)
    if verdict == "again":
        for label in missing_labels_zh:
            tag = f"缺{label}"[:64]
            if not any(label in t for t in weak_tags) and tag not in weak_tags:
                weak_tags.append(tag)
        if peeked and "通关中途偷看讲义" not in weak_tags:
            weak_tags.append("通关中途偷看讲义")

    return {
        "raw_score": raw_score,
        "final_score": final_score,
        "capped": capped,
        "capped_reasons": capped_reasons,
        "missing_dimensions": missing_keys,
        "peeked": peeked,
        "verdict": verdict,
        "passed": verdict == "good",
        "dimensions": normalized_dims,
        "weak_tags": weak_tags[:8],
        "summary": llm_output.summary.strip(),
    }
