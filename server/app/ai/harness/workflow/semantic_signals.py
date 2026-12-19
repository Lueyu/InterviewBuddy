"""Domain-agnostic structured semantic signal extractor for mock interview turns (B9).

Replaces backend-jargon keyword regexes with a lightweight schema-validated LLM
classifier (`mock_semantic_signal_v1`) plus a fail-closed, domain-neutral structural
fallback when no LLM is configured or the upstream call fails.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.structured_output import run_structured_completion

logger = logging.getLogger(__name__)

MOCK_SEMANTIC_SIGNAL_VERSION = "b9-v1"

MOCK_SEMANTIC_SIGNAL_SYSTEM = (
    "You are a domain-agnostic interview response evaluator (`mock_semantic_signal_v1`). "
    "Evaluate candidate answers fairly across ANY profession or industry: Algorithms/ML, "
    "Product Management, Finance/Risk Control, Backend Systems, Frontend Architecture, "
    "Data/Analytics, Operations, Design, or Behavioral/Leadership.\n\n"
    "Output ONLY one valid JSON object matching the exact schema fields:\n"
    "- is_clarifying_question (bool): True ONLY when the CURRENT turn is primarily asking the "
    "interviewer to clarify problem scope, constraints, assumptions, user segment, metrics, or "
    "prerequisites before answering. False if the candidate gave a substantive answer or is "
    "simply expressing confusion / asking for a hint.\n"
    "- is_stuck_or_asking_hint (bool): True when the CURRENT turn expresses being stuck, blank, "
    "unsure, asking for a hint/direction, or confessing lack of knowledge of the topic or "
    "trade-offs. False when the candidate attempts a real substantive answer.\n"
    "- core_mechanism_depth ('none' | 'surface' | 'adequate' | 'deep'): Judge CUMULATIVE "
    "substance across `prior_stage_answers` PLUS the current `answer_text` relative to the "
    "interview stage and `question_context`:\n"
    "  * 'none': No valid domain mechanism, methodology, workflow, analytical framework, or "
    "concrete action (e.g., stuck, pure clarifying question, empty negation, or off-topic).\n"
    "  * 'surface': High-level slogans, vague goals, or unexplained buzzwords without concrete "
    "how/why steps, causal links, metrics, or execution details.\n"
    "  * 'adequate': Explains concrete, domain-appropriate mechanisms, steps, formulation, "
    "metrics, architecture, or STAR actions with clear causal logic.\n"
    "  * 'deep': Multi-layered concrete mechanics PLUS quantitative bounds, operational "
    "verification, edge cases, or second-order effects.\n"
    "- tradeoff_awareness ('none' | 'mentioned' | 'analyzed'): Judge CUMULATIVE awareness of "
    "genuine trade-offs, costs, risks, limitations, or failure/edge boundaries across "
    "`prior_stage_answers` PLUS current `answer_text`:\n"
    "  * 'none': No genuine trade-off, cost, downside, risk, or boundary condition explained.\n"
    "  * 'mentioned': Briefly names a downside, cost, or risk without explaining how to balance "
    "or mitigate it.\n"
    "  * 'analyzed': Clearly explains concrete trade-offs/costs/risks (e.g. precision vs recall, "
    "growth vs margin/cannibalization, latency vs consistency, customer friction vs fraud loss, "
    "bundle size vs interactivity) AND how to balance, mitigate, or degrade safely.\n"
    "- ready_for_early_advance (bool): True ONLY when is_clarifying_question is false, "
    "is_stuck_or_asking_hint is false, core_mechanism_depth is 'adequate' or 'deep', and "
    "tradeoff_awareness is 'analyzed' (or stage 0/1 intro is complete and crisp).\n"
    "- missing_angle_hint (str, <=140 chars): Concise domain-specific missing dimension to probe "
    "next, or empty string if complete.\n"
    "- coaching_note_zh (str, <=180 chars): Natural, encouraging 1-sentence Chinese coaching note "
    "for the candidate. NEVER mention internal enum names, state codes, or system jargon.\n"
    "- coaching_note_en (str, <=180 chars): Natural, encouraging 1-sentence English coaching note "
    "for the candidate. NEVER mention internal enum names, state codes, or system jargon.\n"
    "- confidence (float 0.0-1.0): Your calibrated confidence.\n\n"
    "CRITICAL ADVERSARIAL & NEGATION GUARD:\n"
    "1. If the candidate denies knowing concepts or trade-offs (e.g. '我不懂幂等和事务，不知道有什么权衡和代价', "
    "'I don't know how VaR or stress testing works, nor the tradeoffs'), you MUST output "
    "is_stuck_or_asking_hint=true, core_mechanism_depth='none', tradeoff_awareness='none', "
    "ready_for_early_advance=false.\n"
    "2. Keyword stuffing or hollow buzzword listing without explanation (e.g. '这里需要考虑权衡、代价和各种风险，用一下缓存和模型') "
    "MUST NOT be rated 'adequate'/'deep' or 'analyzed' — rate core_mechanism_depth as 'none' or 'surface' "
    "and tradeoff_awareness as 'none'.\n"
    "3. Evaluate every industry equally — strong PM, ML, Finance, Frontend, or Behavioral answers "
    "with concrete mechanisms and analyzed trade-offs earn 'adequate'/'deep' and 'analyzed' "
    "even with zero backend terminology."
)

# Strictly domain-neutral structural cues for offline / failure fallback only.
_FALLBACK_STUCK_EXACT_RE = re.compile(
    r"^(?:(?:我|这题|这块|这个问题)?(?:完全|真的|实在)?(?:没思路|不会答?|不太会|答不上来|卡住了|想不出来|忘了|不懂|不知道怎么答|不知道)|"
    r"(?:能|可以|麻烦|请)?给(?:我)?(?:一点|个|点)?(?:提示|方向|思路|脚手架)(?:吗|吧)?|"
    r"(?:i(?:'m|\s+am)\s+stuck|no\s+idea|i\s+don'?t\s+know|not\s+sure\s+how\s+to\s+answer|"
    r"can\s+i\s+get\s+a\s+hint|give\s+me\s+a\s+hint))[。！？!?.,\s]*$",
    re.I,
)

_FALLBACK_NEGATION_STUCK_RE = re.compile(
    r"(?:我(?:完全|真的|实在)?(?:不懂|不太懂|不了解|不会|不知道).{0,32}(?:不知道|不会|没思路|怎么答|是什么|怎么选|不太清楚)|"
    r"(?:i\s+(?:don'?t|do\s+not)\s+(?:know|understand).{0,40}(?:don'?t\s+know|no\s+idea|not\s+sure|what\s+the\s+trade|how\s+to)))",
    re.I,
)

_FALLBACK_CLARIFY_INTENT_RE = re.compile(
    r"(?:请问|想先?确认|先确认|怎么理解|题意|是指|范围|前提|约束|边界|目标|假设|背景|需要考虑|面向哪|"
    r"clarify|scope|constraints?|assumptions?|requirements?|target|should\s+i\s+assume|what\s+is\s+the\s+(?:goal|scope|budget|scale))",
    re.I,
)


class MockAnswerSemanticSignals(BaseModel):
    """Structured semantic assessment emitted by the LLM or structural fallback."""

    model_config = ConfigDict(extra="forbid")

    is_clarifying_question: bool
    is_stuck_or_asking_hint: bool
    core_mechanism_depth: Literal["none", "surface", "adequate", "deep"]
    tradeoff_awareness: Literal["none", "mentioned", "analyzed"]
    ready_for_early_advance: bool
    missing_angle_hint: str = Field(default="", max_length=140)
    coaching_note_zh: str = Field(default="", max_length=180)
    coaching_note_en: str = Field(default="", max_length=180)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)


def fallback_structural_signals(answer_text: str) -> MockAnswerSemanticSignals:
    """Honest, domain-neutral fail-closed fallback when LLM is unavailable.

    Zero domain-jargon regexes: only detects empty/ultra-short inputs, explicit
    stuck/ignorance statements, or short clarifying questions ending with `?`/`？`.
    All other inputs default to `core_mechanism_depth='surface', tradeoff_awareness='none'`
    so bounded deterministic follow-ups remain fail-closed.
    """
    clean = (answer_text or "").strip()
    non_ws_len = len(re.sub(r"\s+", "", clean))
    ends_with_q = clean.endswith(("?", "？"))

    if _FALLBACK_STUCK_EXACT_RE.match(clean) or _FALLBACK_NEGATION_STUCK_RE.search(clean):
        return MockAnswerSemanticSignals(
            is_clarifying_question=False,
            is_stuck_or_asking_hint=True,
            core_mechanism_depth="none",
            tradeoff_awareness="none",
            ready_for_early_advance=False,
            missing_angle_hint="",
            coaching_note_zh="先别着急，我们按关键拆解步骤给你一个方向提示，再接着作答。",
            coaching_note_en="No worries — let's use a structured directional hint to get started.",
            confidence=0.6,
        )

    if ends_with_q and 0 < non_ws_len <= 90 and _FALLBACK_CLARIFY_INTENT_RE.search(clean):
        return MockAnswerSemanticSignals(
            is_clarifying_question=True,
            is_stuck_or_asking_hint=False,
            core_mechanism_depth="none",
            tradeoff_awareness="none",
            ready_for_early_advance=False,
            missing_angle_hint="",
            coaching_note_zh="很好的前置确认，先为你明确题目边界，再继续展开回答。",
            coaching_note_en="Good scoping question — clarifying assumptions before you present your answer.",
            confidence=0.65,
        )

    if non_ws_len < 12:
        return MockAnswerSemanticSignals(
            is_clarifying_question=False,
            is_stuck_or_asking_hint=True,
            core_mechanism_depth="none",
            tradeoff_awareness="none",
            ready_for_early_advance=False,
            missing_angle_hint="",
            coaching_note_zh="当前回答偏简短，先给你一个拆解思路，补充展开后会更有说服力。",
            coaching_note_en="Your answer is very brief — here is a quick scaffold so you can expand it.",
            confidence=0.55,
        )

    return MockAnswerSemanticSignals(
        is_clarifying_question=False,
        is_stuck_or_asking_hint=False,
        core_mechanism_depth="surface",
        tradeoff_awareness="none",
        ready_for_early_advance=False,
        missing_angle_hint="",
        coaching_note_zh="已收到你的思路，接下来围绕关键机制与方案取舍做一次针对性追问。",
        coaching_note_en="Got your initial approach — next we'll probe key mechanisms and trade-offs.",
        confidence=0.4,
    )


async def extract_mock_semantic_signals(
    answer_text: str,
    *,
    step_index: int,
    step_name: str,
    question_context: str = "",
    prior_stage_answers: Sequence[str] = (),
    adapter: AgentAdapter | None = None,
    llm_config: Mapping[str, Any] | None = None,
    billing_scope: BillingScope | None = None,
) -> tuple[MockAnswerSemanticSignals, str]:
    """Extract domain-agnostic semantic signals via structured LLM output with fail-closed fallback."""
    if not llm_config or not str(llm_config.get("model") or "").strip():
        return fallback_structural_signals(answer_text), "fallback_structural"
    if adapter is None and not (
        str(llm_config.get("api_key") or "").strip() and str(llm_config.get("base_url") or "").strip()
    ):
        return fallback_structural_signals(answer_text), "fallback_structural"

    effective_cfg = dict(llm_config)
    model_lower = str(effective_cfg.get("model") or "").strip().lower()
    if "flash" in model_lower or "thinking" not in effective_cfg:
        effective_cfg["thinking"] = "disabled"
    effective_cfg["output_limit"] = min(int(effective_cfg.get("output_limit") or 420), 600)

    payload = {
        "prompt_version": MOCK_SEMANTIC_SIGNAL_VERSION,
        "step_index": int(step_index),
        "step_name": str(step_name or ""),
        "question_context": str(question_context or "")[:1200],
        "prior_stage_answers": [str(a)[:1000] for a in list(prior_stage_answers)[-3:]],
        "answer_text": str(answer_text or "")[:2400],
    }

    client = adapter if adapter is not None else AgentAdapter()
    try:
        res = await run_structured_completion(
            client,
            [
                {"role": "system", "content": MOCK_SEMANTIC_SIGNAL_SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            MockAnswerSemanticSignals,
            cfg=effective_cfg,
            repair_shots=1,
            billing_scope=billing_scope,
            prompt_bundle="study_chat.mock_semantic_signal_v1",
            span_name="workflow.mock_semantic_signals",
            timeout=12.0,
        )
        if res.ok and res.parsed is not None:
            return res.parsed, "llm_structured"
        logger.warning("mock semantic signal extraction returned unusable result (ok=%s)", res.ok)
    except BudgetPolicyError as exc:
        if getattr(exc, "code", "") == "RECOVERY_QUARANTINED":
            raise
        logger.warning("mock semantic signal extraction fell back (%s)", exc.code)
    except Exception as exc:
        logger.warning("mock semantic signal extraction fell back (%s)", type(exc).__name__)

    return fallback_structural_signals(answer_text), "fallback_structural"
