"""Async structured bidirectional memory extraction for study chat turns (Wave 6 · C8).

Replaces hardcoded regex rule tables with constrained-decoding (`run_structured_completion`)
open-domain extraction across all industries and colloquial expressions. Fails closed (`[]`)
when no LLM adapter/config is provided instead of guessing with brittle regex heuristics.
"""
from __future__ import annotations

from collections.abc import Mapping
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.ai.primitives.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT, source_json
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.structured_output import run_structured_completion
from app.platform.security.outbound import OutboundPolicyError

MEMORY_EXTRACT_VERSION = "c8-v2"

MemoryFactType = Literal[
    "CareerGoal",
    "ProjectDecision",
    "Preference",
    "KnowledgeGapSignal",
    "Feedback",
    "DomainBackground",
]

MEMORY_EXTRACT_SYSTEM = (
    "你是 InterviewBuddy 的跨行业长期记忆结构化提取引擎（memory_extract_v2）。\n"
    "你的任务是从单轮用户发言中识别【值得跨会话长期保留】的个人稳定事实，覆盖任意行业与口语表达"
    "（技术研发、金融量化、医疗临床、法律合规、供应链、产品运营、硬件制造、学术研究等）。\n\n"
    "## 提取规则\n"
    "1. 只提取用户明确透露或隐含确立的长期个人事实，归入以下 6 类 `memory_type`：\n"
    "   - `CareerGoal`: 求职目标岗位、目标行业/公司、目标城市、薪资/职级期望、转岗计划、面试时间表等。\n"
    "   - `ProjectDecision`: 项目架构选型、业务方案决策、本人核心职责边界、团队工具/流程变更等。\n"
    "   - `Preference`: 讲解风格、输出语言/格式偏好、学习节奏、时间约束、禁忌项（如不想要伪代码/纯八股）。\n"
    "   - `KnowledgeGapSignal`: 用户承认薄弱、容易混淆、尚未接触或希望重点补齐的能力/知识点。\n"
    "   - `Feedback`: 真实面试官/主管/评审给用户的具体反馈、评价或改进建议。\n"
    "   - `DomainBackground`: 用户的行业年限、学历/资格背景、所在业务场景、合规/硬件/组织环境约束等。\n"
    "2. 对纯知识提问（如“什么是 RAG？”、“怎么配连接池？”）、寒暄、无长期价值的临时追问，必须返回空数组 `{\"facts\": []}`。\n"
    "3. 同一轮发言若包含多个独立维度事实，可拆分为多条（最多 4 条），避免把无关事实揉成一条。\n"
    "4. `semantic_topic`: 开放域主题标识（小写 snake_case，长度 2-64，如 `career_target_city`、`career_target_role`、"
    "`pref_explanation_style`、`interview_time_window`、`clinical_trial_background`、`proj_message_queue`），"
    "不要局限于固定槽位，应准确刻画该事实所属的具体属性维度，便于后续跨轮语义冲突演化。\n"
    "5. `is_correction`: 当用户在纠正、推翻、更换、缩小或更新先前的决定/目标/偏好/状态（如“不打算…了”、“换成…”、"
    "“其实我不是…而是…”、“现在改成…”、“已经不做…”）时设为 `true`，否则为 `false`。\n"
    "6. `content`: 用简洁、客观的中文或英文陈述句（10-200字）完整保留实体、数字与关键约束，不要照搬冗余口癖。\n"
    "7. `evidence_quote`: 摘录用户原话中最核心的短证据片段（不超过 120 字）。\n"
    "8. `confidence`: 0.0~1.0，表达该事实属于长期稳定背景而非临时假设的确信度。\n"
    "9. 只输出严格符合 JSON Schema 的 JSON 对象 `{\"facts\": [...]}`，不附加任何解释或 Markdown。\n\n"
    + SOURCE_AUTHORITY_CONTRACT
)

_TOPIC_CLEAN_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff_-]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")
_NORM_CONTENT_RE = re.compile(r"[\s\W_]+")
_MIN_EXTRACT_CONFIDENCE = 0.45
_MIN_INPUT_CHARS = 6


class ExtractedMemoryFact(BaseModel):
    """One durable open-domain user memory fact extracted from a chat turn."""

    model_config = ConfigDict(extra="forbid")

    memory_type: MemoryFactType
    content: str = Field(min_length=2, max_length=300)
    semantic_topic: str = Field(min_length=2, max_length=96)
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    is_correction: bool = False
    evidence_quote: str = Field(default="", max_length=200)

    @field_validator("content", mode="before")
    @classmethod
    def _clean_content(cls, value: Any) -> str:
        cleaned = re.sub(r"\s+", " ", str(value or "").strip())
        return cleaned[:300]

    @field_validator("semantic_topic", mode="before")
    @classmethod
    def _clean_topic(cls, value: Any) -> str:
        raw = str(value or "").strip().casefold()
        cleaned = _MULTI_UNDERSCORE_RE.sub("_", _TOPIC_CLEAN_RE.sub("_", raw)).strip("_-")
        return (cleaned or "general_fact")[:96]

    @field_validator("evidence_quote", mode="before")
    @classmethod
    def _clean_quote(cls, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "").strip())[:200]


class MemoryExtractionBatch(BaseModel):
    """Structured extraction batch (capped at 4 high-signal facts per turn)."""

    model_config = ConfigDict(extra="forbid")

    facts: list[ExtractedMemoryFact] = Field(default_factory=list, max_length=4)


def _normalize_dedupe_key(text: str) -> str:
    return _NORM_CONTENT_RE.sub("", (text or "").casefold())


async def extract_turn_memories_structured(
    user_text: str,
    *,
    adapter: AgentAdapter | None = None,
    llm_config: Mapping[str, Any] | None = None,
    billing_scope: BillingScope | None = None,
    timeout: float = 15.0,
) -> list[dict[str, Any]]:
    """Extract open-domain durable memory candidates via constrained LLM decoding.

    Fails closed (`[]`) on trivial short inputs (< 6 chars) or when `adapter` / `llm_config`
    is unavailable. Never falls back to hardcoded regex extraction tables.
    """
    cleaned = (user_text or "").strip()
    if len(cleaned) < _MIN_INPUT_CHARS:
        return []
    if adapter is None or llm_config is None or not str(llm_config.get("model") or "").strip():
        return []

    extract_cfg: dict[str, Any] = {
        **dict(llm_config),
        "thinking": "disabled",
        "output_limit": min(int(llm_config.get("output_limit") or 800), 800),
    }
    messages = prompt_messages(
        MEMORY_EXTRACT_SYSTEM,
        source_json({"user_message": cleaned[:4000]}),
    )

    try:
        res = await run_structured_completion(
            adapter,
            messages,
            MemoryExtractionBatch,
            cfg=extract_cfg,
            repair_shots=1,
            billing_scope=billing_scope,
            prompt_bundle="memory.extract_v2",
            span_name="memory.extract_structured",
            reasoning_effort="none",
            timeout=timeout,
        )
    except (BudgetPolicyError, OutboundPolicyError):
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "structured memory extraction failed (%s)", type(exc).__name__
        )
        return []

    if not res.ok or res.parsed is None:
        return []

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for fact in res.parsed.facts:
        content = fact.content.strip()[:240]
        if len(content) < 4 or fact.confidence < _MIN_EXTRACT_CONFIDENCE:
            continue
        key = (fact.memory_type, _normalize_dedupe_key(content))
        if not key[1] or key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "mtype": fact.memory_type,
                "memory_type": fact.memory_type,
                "content": content,
                "semantic_topic": fact.semantic_topic,
                "slot": fact.semantic_topic,
                "confidence": round(float(fact.confidence), 4),
                "is_correction": bool(fact.is_correction),
                "evidence_quote": fact.evidence_quote,
                "extractor_version": MEMORY_EXTRACT_VERSION,
            }
        )
        if len(out) >= 4:
            break
    return out
