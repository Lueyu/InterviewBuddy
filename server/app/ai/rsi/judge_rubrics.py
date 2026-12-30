"""Online Judge rubric schemas, prompts, and cross-family model classification (M2/M5)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RUBRIC_VERSION_CHAT = "rsi-chat-judge-v1"
RUBRIC_VERSION_EXAM_GEN = "rsi-examgen-judge-v1"
RUBRIC_VERSION_EXAM_SCORING = "rsi-scoring-judge-v1"
RUBRIC_VERSION_VOICE_REPORT = "rsi-voice-report-judge-v1"

ChatFailureTag = Literal[
    "hallucination",
    "ignored_sources",
    "redundant_tools",
    "missed_tool",
    "mode_violation",
    "shallow_answer",
    "format_broken",
]

ExamGenFailureTag = Literal[
    "ambiguous_stem",
    "weak_rubric",
    "difficulty_mismatch",
    "duplicate_concept",
    "format_broken",
]

ExamScoringFailureTag = Literal[
    "score_drift",
    "missing_evidence_quote",
    "over_strict",
    "over_lenient",
    "verdict_mismatch",
]

VoiceReportFailureTag = Literal[
    "ungrounded_claim",
    "missing_code_evidence",
    "generic_advice",
    "score_mismatch",
    "format_broken",
]


class StudyChatJudgeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    groundedness: int = Field(ge=1, le=5)
    tool_efficiency: int = Field(ge=1, le=5)
    instruction_following: int = Field(ge=1, le=5)
    helpfulness: int = Field(ge=1, le=5)
    failure_tags: list[ChatFailureTag] = Field(default_factory=list, max_length=6)
    rationale: str = Field(min_length=1, max_length=600)


class ExamGenJudgeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clarity: int = Field(ge=1, le=5)
    depth: int = Field(ge=1, le=5)
    rubric_rigor: int = Field(ge=1, le=5)
    failure_tags: list[ExamGenFailureTag] = Field(default_factory=list, max_length=5)
    rationale: str = Field(min_length=1, max_length=600)


class ExamScoringJudgeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_alignment: int = Field(ge=1, le=5)
    calibration_consistency: int = Field(ge=1, le=5)
    failure_tags: list[ExamScoringFailureTag] = Field(default_factory=list, max_length=5)
    rationale: str = Field(min_length=1, max_length=600)


class VoiceReportJudgeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transcript_grounding: int = Field(ge=1, le=5)
    actionable_coaching: int = Field(ge=1, le=5)
    diagnostic_depth: int = Field(ge=1, le=5)
    failure_tags: list[VoiceReportFailureTag] = Field(default_factory=list, max_length=5)
    rationale: str = Field(min_length=1, max_length=600)


_FAMILY_PREFIXES: tuple[tuple[str, str], ...] = (
    ("deepseek", "deepseek"),
    ("qwen", "qwen"),
    ("qwq", "qwen"),
    ("glm", "glm"),
    ("chatglm", "glm"),
    ("kimi", "kimi"),
    ("moonshot", "kimi"),
    ("claude", "claude"),
    ("gpt", "gpt"),
    ("chatgpt", "gpt"),
    ("o1", "gpt"),
    ("o3", "gpt"),
    ("o4", "gpt"),
    ("gemini", "gemini"),
    ("doubao", "doubao"),
    ("seed", "doubao"),
    ("minimax", "minimax"),
    ("abab", "minimax"),
    ("hunyuan", "hunyuan"),
    ("hy3", "hunyuan"),
    ("hy4", "hunyuan"),
)


def infer_model_family(model_name: str | None) -> str | None:
    """Normalize vendor-prefixed model names into canonical model families for cross-family checks."""
    raw = str(model_name or "").strip().lower()
    if not raw:
        return None
    leaf = raw.rsplit("/", 1)[-1].strip()
    if not leaf:
        return None
    for prefix, family in _FAMILY_PREFIXES:
        if leaf.startswith(prefix):
            return family
    return leaf.split("-", 1)[0].split("_", 1)[0] or leaf


def is_same_model_family(judge_model: str | None, target_model: str | None) -> bool:
    """Return True when judge and target belong to the same underlying model family."""
    jf = infer_model_family(judge_model)
    tf = infer_model_family(target_model)
    if not jf or not tf:
        return False
    return jf == tf


_CHAT_JUDGE_SYSTEM = (
    "You are an independent strict AI engineering quality auditor for InterviewBuddy. "
    "Evaluate the assistant reply across 4 dimensions on a 1-5 integer scale: "
    "groundedness (faithfulness to ALL supplied context — check evidence_excerpts, tool_outputs, AND injected_context "
    "[pinned_profile_card, auto_recall, core_memories, project_dossiers, curriculum_summary] — with zero fabricated claims; "
    "penalize and tag 'hallucination' if the reply claims verbatim verification for lines omitted by truncated tool outputs "
    "or attributes unseen/fabricated details not present in any supplied context or tool output; "
    "when a tool_outputs entry has placeholder_preview=true (legacy trace missing a real preview), NEVER tag 'hallucination' "
    "or penalize groundedness solely because that legacy tool preview is absent), "
    "tool_efficiency (no redundant tool loops, avoided schema/parameter tool errors, called tools when needed, "
    "check react.included_tool_outputs_count and react.omitted_tool_outputs_count before claiming missing tool calls, "
    "and consider elapsed_ms / truncated tool outputs — do NOT award 5 when slow redundant retries or truncated calls forced missing evidence; "
    "do NOT penalize expected policy/device-offline/auth guard blocks), "
    "instruction_following (followed mode/role/protocol constraints; do NOT tag 'format_broken' solely for trailing ellipsis "
    "or mid-sentence cutoff when reply_truncated=true, as that indicates snapshot length capping), "
    "helpfulness (clear, actionable, technically sound). "
    "Keep rationale concise (<=300 chars). Return ONLY valid JSON matching the schema."
)

_EXAM_GEN_JUDGE_SYSTEM = (
    "You are an independent strict exam quality auditor. Evaluate the generated exam snapshot "
    "across 3 dimensions (1-5 integer scale): clarity (unambiguous stems & options; check options_truncated=true, "
    "omitted_questions_count, and truncated_fields first — NEVER penalize 'format_broken' or clipped option text "
    "caused by snapshot capping), depth (authentic engineering signal), rubric_rigor (objective, gradable scoring criteria; "
    "for deterministic MCQ/TF/fill_blank questions with rubric.has_answer_index=true, concise key-point rubrics are expected — "
    "do NOT demand open-ended multi-tier point weights on deterministic objective questions). "
    "Keep rationale concise (<=300 chars). Return ONLY valid JSON matching the schema."
)

_EXAM_SCORING_JUDGE_SYSTEM = (
    "You are an independent strict grading calibration auditor. Review the official grading summary "
    "against question rubrics and evaluate evidence_alignment (scores justified by answer quotes) "
    "and calibration_consistency (1-5 integer scale). Before checking arithmetic, reconcile "
    "gained_points/total_points against total_steps_count, included_steps_count, omitted_steps_count, "
    "and truncated_fields ('step_results' / 'step_details') — NEVER allege a total/step arithmetic mismatch "
    "when steps or details were omitted by snapshot byte limits. When auditing single-criterion partial credit "
    "against a whole-question verdict, apply InterviewBuddy's deterministic threshold: "
    "PARTIAL (>= 0.4 score ratio) vs WRONG (< 0.4 score ratio). "
    "Keep rationale concise (<=300 chars). Return ONLY valid JSON matching the schema."
)

_VOICE_REPORT_JUDGE_SYSTEM = (
    "You are an independent strict mock-interview battle-report auditor. Evaluate the generated voice "
    "interview report across 3 dimensions (1-5 integer scale): transcript_grounding (grounded in real "
    "candidate quotes and project/KB evidence without fabrication), actionable_coaching (concrete drills "
    "and follow-up fixes), and diagnostic_depth (pinpoints engineering root gaps). Keep rationale "
    "concise (<=300 chars). Return ONLY valid JSON matching the schema."
)
