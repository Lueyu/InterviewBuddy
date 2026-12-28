"""全仓 17 个生产 Prompt 与工具 Schema 清单装配器（供 `PROMPT_REGISTRY` 惰性加载）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.ai.llm.prompts.fingerprint import LOCALES
from app.ai.llm.prompts.registry import PromptBundleSpec, PromptRegistry

_AUTOPILOT_TASKS: tuple[str, ...] = (
    "plan_modules",
    "analyze_module",
    "verify_cross_module",
    "explain_project_section",
    "extract_memory_candidates",
    "analyze_change_impact",
)

_STUDY_CHAT_ACTIONS: tuple[str, ...] = (
    "explain",
    "mechanism",
    "why",
    "example",
    "simplify",
    "critique",
    "project",
    "improve",
    "jd",
    "diagram",
    "demo",
    "interview",
    "interview_question",
)


def _generation_catalog(locale: str) -> dict[str, str]:
    from app.platform.i18n.generation import _catalog

    return _catalog(locale)  # type: ignore[arg-type]


def _with_lang_variants(raw_prompt: str, *, key_prefix: str = "") -> dict[str, str]:
    from app.platform.i18n.generation import with_output_language

    prefix = f"{key_prefix}:" if key_prefix else ""
    out: dict[str, str] = {f"{prefix}raw": raw_prompt}
    for lang in LOCALES:
        out[f"{prefix}{lang}"] = with_output_language(raw_prompt, lang)  # type: ignore[arg-type]
    return out


# 1. study_chat.system
def _resolve_study_chat_prompts() -> dict[str, Any]:
    from app.domains.study.interview_workflow import ROLE_INSTRUCTIONS
    from app.platform.i18n.core import message
    from app.domains.study.teaching_strategy import teaching_prompt

    out: dict[str, Any] = {f"role:{role}": text for role, text in ROLE_INSTRUCTIONS.items()}
    for lang in LOCALES:
        cat = _generation_catalog(lang)
        for key, value in sorted(cat.items()):
            if key.startswith("study_chat."):
                out[f"{lang}:{key}"] = value
        for key in ("blocks.instructions", "blocks.proactive", "blocks.text_only"):
            out[f"{lang}:{key}"] = message(key, lang)  # type: ignore[arg-type]
        for action in _STUDY_CHAT_ACTIONS:
            out[f"{lang}:teaching.{action}"] = teaching_prompt(action, lang)  # type: ignore[arg-type]
    return out


def _study_chat_prefixes() -> list[str]:
    from app.domains.study.teaching_strategy import teaching_prompt

    prefixes: list[str] = []
    for lang in LOCALES:
        for action in _STUDY_CHAT_ACTIONS:
            prefixes.append(teaching_prompt(action, lang))  # type: ignore[arg-type]
    return prefixes


def _study_chat_markers() -> list[str]:
    from app.platform.i18n.generation import generation_message

    return [generation_message("study_chat.context_contract", lang) for lang in LOCALES]  # type: ignore[arg-type]


# 2. study_chat.visual_tools
def _resolve_visual_tools_prompts() -> dict[str, Any]:
    from app.domains.study.teaching_tools import visual_tools_prompt

    return {lang: visual_tools_prompt(lang) for lang in LOCALES}  # type: ignore[arg-type]


def _resolve_visual_tools() -> Sequence[Mapping[str, Any]]:
    from app.domains.study.teaching_tools import TEACHING_VISUAL_TOOLS

    return TEACHING_VISUAL_TOOLS


# 2b. study_chat.agent_tools
def _resolve_agent_tools_prompts() -> dict[str, Any]:
    from app.ai.harness.tools import agent_tools_prompt

    return {lang: agent_tools_prompt(lang) for lang in LOCALES}  # type: ignore[arg-type]


def _resolve_agent_tools() -> Sequence[Mapping[str, Any]]:
    from app.ai.harness.tools import get_study_chat_native_tools

    return get_study_chat_native_tools()


# 2c. study_chat.intent_router
def _resolve_intent_router_prompts() -> dict[str, Any]:
    from app.ai.harness.routing import FLASH_INTENT_ROUTER_SYSTEM, FlashIntentClassification, load_shared_intent_spec

    spec, _ = load_shared_intent_spec()
    return {
        "flash_system": FLASH_INTENT_ROUTER_SYSTEM,
        "output_schema": FlashIntentClassification.model_json_schema(),
        "shared_rules": spec,
    }


# 3. judge.strict
def _resolve_judge_strict_prompts() -> dict[str, Any]:
    from app.ai.eval.rubric_contract import Judgement
    from app.ai.eval.rubric_judge import STRICT_JUDGE_SYSTEM

    out: dict[str, Any] = _with_lang_variants(STRICT_JUDGE_SYSTEM)
    out["output_schema"] = Judgement.model_json_schema()
    return out


# 4. judge.open_legacy
def _resolve_judge_open_legacy_prompts() -> dict[str, Any]:
    from app.ai.eval.rubric_judge import JUDGE_SYSTEM

    return _with_lang_variants(JUDGE_SYSTEM)


# 5. judge.fill_blank_semantic
def _resolve_fill_blank_semantic_prompts() -> dict[str, Any]:
    from app.domains.assessment.worker import FILL_BLANK_SEMANTIC_SYSTEM

    return _with_lang_variants(FILL_BLANK_SEMANTIC_SYSTEM)


# 6. project.autopilot
def _resolve_project_autopilot_prompts() -> dict[str, Any]:
    from app.domains.project.prompts import system_prompt

    out: dict[str, Any] = {}
    for lang in LOCALES:
        cat = _generation_catalog(lang)
        for key, value in sorted(cat.items()):
            if key.startswith("project.prompt."):
                out[f"{lang}:{key}"] = value
        for task in _AUTOPILOT_TASKS:
            out[f"{lang}:task:{task}"] = system_prompt(task, lang)  # type: ignore[arg-type]
    return out


def _project_autopilot_prefixes() -> list[str]:
    from app.platform.i18n.generation import generation_message

    return [generation_message("project.prompt.system", lang) for lang in LOCALES]  # type: ignore[arg-type]


# 7. project.deep_analysis (frozen historical prompt bundle manifest parity)
_DEEP_ANALYSIS_MAX_INITIAL_FILES = 12
_DEEP_ANALYSIS_MAX_FOLLOWUP_FILES = 8


def _resolve_project_deep_prompts() -> dict[str, Any]:
    from app.platform.i18n.generation import generation_message, with_output_language

    out: dict[str, Any] = {}
    for lang in LOCALES:
        cat = _generation_catalog(lang)
        for key, value in sorted(cat.items()):
            if key.startswith("project.deep."):
                out[f"{lang}:{key}"] = value
        base = generation_message("project.deep.system", lang)  # type: ignore[arg-type]
        stages = {
            "select_files": generation_message("project.deep.select_files", lang).format(limit=_DEEP_ANALYSIS_MAX_INITIAL_FILES),  # type: ignore[arg-type]
            "followup_files": generation_message("project.deep.followup_files", lang).format(limit=_DEEP_ANALYSIS_MAX_FOLLOWUP_FILES),  # type: ignore[arg-type]
            "review_modules": generation_message("project.deep.review_modules", lang),  # type: ignore[arg-type]
            "final_report": generation_message("project.deep.final_report", lang),  # type: ignore[arg-type]
        }
        for stage, instr in stages.items():
            out[f"{lang}:stage:{stage}"] = with_output_language(f"{base}\n{instr}", lang)  # type: ignore[arg-type]
    return out


def _project_deep_prefixes() -> list[str]:
    from app.platform.i18n.generation import generation_message

    return [generation_message("project.deep.system", lang) for lang in LOCALES]  # type: ignore[arg-type]


# 8. exam.live_generation
def _resolve_exam_live_prompts() -> dict[str, Any]:
    from app.domains.assessment.exams import LIVE_EXAM_SYSTEM_PROMPT

    return _with_lang_variants(LIVE_EXAM_SYSTEM_PROMPT)


def _exam_live_prefixes() -> list[str]:
    from app.domains.assessment.exams import LIVE_EXAM_SYSTEM_PROMPT

    return [LIVE_EXAM_SYSTEM_PROMPT]


# 9. exam.deep_diagnosis
def _resolve_exam_deep_diag_prompts() -> dict[str, Any]:
    from app.api.v1.exams import DEEP_DIAG_FIX, DEEP_DIAG_SYSTEM

    out: dict[str, Any] = {}
    out.update(_with_lang_variants(DEEP_DIAG_SYSTEM, key_prefix="system"))
    out.update(_with_lang_variants(DEEP_DIAG_FIX, key_prefix="fix"))
    return out


# 10. question.draft_generation
def _resolve_question_draft_prompts() -> dict[str, Any]:
    from app.domains.bank.question_generation import QUESTION_DRAFT_SYSTEM

    out: dict[str, Any] = _with_lang_variants(QUESTION_DRAFT_SYSTEM, key_prefix="system")
    for lang in LOCALES:
        cat = _generation_catalog(lang)
        for key, value in sorted(cat.items()):
            if key.startswith("draft."):
                out[f"{lang}:{key}"] = value
    return out


# 11. answer.reference_gen
def _resolve_answer_reference_prompts() -> dict[str, Any]:
    from app.domains.bank.answer_gen import LLM_SYSTEM
    from app.ai.harness.context.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT

    base = LLM_SYSTEM + "\n" + SOURCE_AUTHORITY_CONTRACT
    out: dict[str, Any] = {"raw": LLM_SYSTEM}
    out.update(_with_lang_variants(base, key_prefix="contract"))
    return out


def _answer_reference_prefixes() -> list[str]:
    from app.domains.bank.answer_gen import LLM_SYSTEM
    from app.ai.harness.context.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT

    return [LLM_SYSTEM + "\n" + SOURCE_AUTHORITY_CONTRACT]


# 12. podcast.episode
def _resolve_podcast_prompts() -> dict[str, Any]:
    from app.domains.podcast.content import _LANGUAGE_INSTRUCTIONS, _PROMPT

    out: dict[str, Any] = {"base": _PROMPT}
    for lang, instr in sorted(_LANGUAGE_INSTRUCTIONS.items()):
        out[f"lang:{lang}"] = instr
        out[f"full:{lang}"] = _PROMPT + "\n\n" + instr
    return out


def _podcast_prefixes() -> list[str]:
    from app.domains.podcast.content import _PROMPT

    return [_PROMPT]


# 13. teaching.coach
def _resolve_teaching_coach_prompts() -> dict[str, Any]:
    from app.domains.study.seven_step_teaching import HELP_SYSTEM, TEACH_SYSTEM

    out: dict[str, Any] = {}
    out.update(_with_lang_variants(TEACH_SYSTEM, key_prefix="teach"))
    out.update(_with_lang_variants(HELP_SYSTEM, key_prefix="help"))
    return out


# 14. study_notes.summarize
def _resolve_study_notes_prompts() -> dict[str, Any]:
    from app.domains.study.note_compiler.prompts import build_compile_system_prompt
    from app.domains.study.notes import CardBatch
    from app.platform.i18n.core import message

    out: dict[str, Any] = {}
    for lang in LOCALES:
        for profile in ("session", "curriculum", "voice"):
            for mode in ("full", "incremental", "map", "reduce"):
                out[f"note:{profile}:{mode}:{lang}"] = build_compile_system_prompt(profile, mode, lang)  # type: ignore[arg-type]
        out[f"cards:{lang}"] = (
            message("note.cards", lang) + "\n" + message("language", lang)  # type: ignore[arg-type]
        )
    out["card_schema"] = CardBatch.model_json_schema()
    return out


# 15. interview.rewrite
def _resolve_interview_rewrite_prompts() -> dict[str, Any]:
    from app.domains.bank.rewrite import INTERVIEW_REWRITE_SYSTEM

    return _with_lang_variants(INTERVIEW_REWRITE_SYSTEM)


# 16. memory.extract
def _resolve_memory_extract_prompts() -> dict[str, Any]:
    from app.api.v1.memory import MEMORY_EXTRACT_SYSTEM

    return _with_lang_variants(MEMORY_EXTRACT_SYSTEM)


# 17. bank.import_extract
def _resolve_bank_import_extract_prompts() -> dict[str, Any]:
    from app.api.v1.bank import BANK_IMPORT_EXTRACT_SYSTEM

    return _with_lang_variants(BANK_IMPORT_EXTRACT_SYSTEM)


# 18. study_chat.rolling_summary
def _resolve_rolling_summary_prompts() -> dict[str, Any]:
    from app.ai.memory.short_term import ROLLING_SUMMARY_SYSTEM, RollingSummary

    return {
        "system": ROLLING_SUMMARY_SYSTEM,
        "schema": RollingSummary.model_json_schema(),
    }


def register_default_prompts(registry: PromptRegistry) -> PromptRegistry:
    specs = (
        PromptBundleSpec(
            bundle_id="study_chat.system",
            bundle_version="study-chat-prompts-v7",
            category="study_chat",
            description="Study chat system instructions, teaching strategies, and context contract.",
            eval_gates=("A4", "auto_quality"),
            resolve_prompts=_resolve_study_chat_prompts,
            match_prefixes=_study_chat_prefixes,
            match_markers=_study_chat_markers,
        ),
        PromptBundleSpec(
            bundle_id="study_chat.visual_tools",
            bundle_version="interviewbuddy-visual-tools-v5",
            category="tool_schema",
            description="11 declarative visual teaching tool OpenAI function schemas and guidance.",
            eval_gates=("auto_quality",),
            resolve_prompts=_resolve_visual_tools_prompts,
            resolve_tools=_resolve_visual_tools,
        ),
        PromptBundleSpec(
            bundle_id="study_chat.agent_tools",
            bundle_version="interviewbuddy-agent-tools-v6",
            category="tool_schema",
            description="Study chat native tool suite combining visual cards and bounded ReAct workspace evidence tools.",
            eval_gates=("auto_quality",),
            resolve_prompts=_resolve_agent_tools_prompts,
            resolve_tools=_resolve_agent_tools,
        ),
        PromptBundleSpec(
            bundle_id="study_chat.intent_router",
            bundle_version="interviewbuddy-intent-router-v1.2",
            category="router",
            description="Three-tier hybrid intent router prompt, output schema, and shared frontend/backend rules.",
            eval_gates=("routing_b2_eval", "auto_quality"),
            resolve_prompts=_resolve_intent_router_prompts,
        ),
        PromptBundleSpec(
            bundle_id="judge.strict",
            bundle_version="judge-prompt-v4",
            category="judge",
            description="Strict rubric-grounded assessment judge prompt (v3 raw & v4 localized) and Judgement schema.",
            eval_gates=("D1",),
            resolve_prompts=_resolve_judge_strict_prompts,
        ),
        PromptBundleSpec(
            bundle_id="judge.open_legacy",
            bundle_version="judge-open-v1",
            category="judge",
            description="Legacy open-ended question LLM judge prompt.",
            eval_gates=("D1",),
            resolve_prompts=_resolve_judge_open_legacy_prompts,
        ),
        PromptBundleSpec(
            bundle_id="judge.fill_blank_semantic",
            bundle_version="judge-fill-blank-v2",
            category="judge",
            description="Fill-in-the-blank semantic equivalence checker prompt.",
            eval_gates=("D1",),
            resolve_prompts=_resolve_fill_blank_semantic_prompts,
        ),
        PromptBundleSpec(
            bundle_id="project.autopilot",
            bundle_version="project-autopilot-prompts-v3",
            category="project",
            description="Recoverable project autopilot multi-stage prompts across locales.",
            eval_gates=("auto_quality",),
            resolve_prompts=_resolve_project_autopilot_prompts,
            match_prefixes=_project_autopilot_prefixes,
        ),
        PromptBundleSpec(
            bundle_id="project.deep_analysis",
            bundle_version="project-deep-prompts-v2",
            category="project",
            description="Project deep source analysis prompts across stages and locales.",
            eval_gates=("auto_quality",),
            resolve_prompts=_resolve_project_deep_prompts,
            match_prefixes=_project_deep_prefixes,
        ),
        PromptBundleSpec(
            bundle_id="exam.live_generation",
            bundle_version="live-exam-prompts-v5",
            category="exam",
            description="Live multi-format AI interview exam paper generation prompt.",
            eval_gates=("D1",),
            resolve_prompts=_resolve_exam_live_prompts,
            match_prefixes=_exam_live_prefixes,
        ),
        PromptBundleSpec(
            bundle_id="exam.deep_diagnosis",
            bundle_version="exam-deep-diag-v1",
            category="exam",
            description="Exam deep diagnosis report and per-question fix prompts.",
            eval_gates=("D1",),
            resolve_prompts=_resolve_exam_deep_diag_prompts,
        ),
        PromptBundleSpec(
            bundle_id="question.draft_generation",
            bundle_version="question-draft-prompts-v2",
            category="question",
            description="Question workshop draft generation system prompt and draft.* locale templates.",
            eval_gates=("A4",),
            resolve_prompts=_resolve_question_draft_prompts,
        ),
        PromptBundleSpec(
            bundle_id="answer.reference_gen",
            bundle_version="answer-gen-prompts-v2",
            category="answer",
            description="Deep interview reference answer generation prompt with source authority contract.",
            eval_gates=("D1",),
            resolve_prompts=_resolve_answer_reference_prompts,
            match_prefixes=_answer_reference_prefixes,
        ),
        PromptBundleSpec(
            bundle_id="podcast.episode",
            bundle_version="podcast-prompts-v2",
            category="podcast",
            description="Commute podcast script generation prompt and language instructions.",
            eval_gates=(),
            resolve_prompts=_resolve_podcast_prompts,
            match_prefixes=_podcast_prefixes,
        ),
        PromptBundleSpec(
            bundle_id="teaching.coach",
            bundle_version="teaching-prompts-v2",
            category="teaching",
            description="Learning task coach teaching and step-help prompts.",
            eval_gates=(),
            resolve_prompts=_resolve_teaching_coach_prompts,
        ),
        PromptBundleSpec(
            bundle_id="study_notes.summarize",
            bundle_version="study-notes-prompts-v4",
            category="study_notes",
            description="Unified adaptive study-note compiler (single-pass, Map-Reduce, watermark incremental merge) and review card generation prompts.",
            eval_gates=(),
            resolve_prompts=_resolve_study_notes_prompts,
        ),
        PromptBundleSpec(
            bundle_id="interview.rewrite",
            bundle_version="interview-rewrite-prompts-v2",
            category="interview",
            description="Project-grounded interview question rewrite prompt.",
            eval_gates=(),
            resolve_prompts=_resolve_interview_rewrite_prompts,
        ),
        PromptBundleSpec(
            bundle_id="memory.extract",
            bundle_version="memory-extract-prompts-v2",
            category="memory",
            description="Long-term memory candidate extraction prompt from dialogue.",
            eval_gates=(),
            resolve_prompts=_resolve_memory_extract_prompts,
        ),
        PromptBundleSpec(
            bundle_id="bank.import_extract",
            bundle_version="bank-import-extract-v2",
            category="bank",
            description="Interview bank import question extraction prompt.",
            eval_gates=(),
            resolve_prompts=_resolve_bank_import_extract_prompts,
        ),
        PromptBundleSpec(
            bundle_id="study_chat.rolling_summary",
            bundle_version="study-chat-rolling-summary-v1",
            category="study_chat",
            description="C2 structured epoch-chunked Rolling Summary prompt and RollingSummary schema.",
            eval_gates=("auto_quality",),
            resolve_prompts=_resolve_rolling_summary_prompts,
        ),
    )
    for spec in specs:
        registry.register(spec)
    from app.entrypoints.prompt_catalog_wave6 import register_wave6_prompt_bundles

    register_wave6_prompt_bundles(registry)
    return registry


def _create_default_registry() -> PromptRegistry:
    return register_default_prompts(PromptRegistry())
