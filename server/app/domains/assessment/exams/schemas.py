"""6 题型考试工作空间配置契约、AI Live 出卷 Schema 与多语言系统提示词构造。"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from app.models import Question
from app.platform.i18n.core import request_language

CODE_TAGS = frozenset({"code", "coding", "code-writing", "代码", "代码题", "编程", "编程题"})
CASE_PROPOSAL_TAGS = frozenset(
    {"case_proposal", "case-proposal", "case_study", "案例推演", "方案写作", "案例分析"}
)

QuestionFormat = Literal[
    "single_choice",
    "multi_choice",
    "fill_blank",
    "spot_bug",
    "open",
    "code",
    "case_proposal",
]
QuestionFormatInput = Literal[
    "mcq",
    "single_choice",
    "multi_choice",
    "fill_blank",
    "spot_bug",
    "open",
    "code",
    "case_proposal",
]
CANONICAL_FORMATS: tuple[QuestionFormat, ...] = (
    "single_choice",
    "multi_choice",
    "fill_blank",
    "spot_bug",
    "open",
    "code",
    "case_proposal",
)


def canonical_format(raw: str) -> QuestionFormat:
    return "single_choice" if raw == "mcq" else raw  # type: ignore[return-value]


def answer_format(question: Question) -> str:
    qtype = question.qtype
    if qtype == "mcq":
        return "single_choice"
    if qtype == "case_proposal":
        return "case_proposal"
    if qtype == "open":
        norm_tags = {
            tag.strip().casefold() for tag in (question.tags or []) if isinstance(tag, str)
        }
        if norm_tags & CASE_PROPOSAL_TAGS:
            return "case_proposal"
        if norm_tags & CODE_TAGS:
            return "code"
    return qtype


def localized(zh: str, en: str) -> str:
    return en if request_language() == "en" else zh


def live_paper_origin(generated: int, from_bank: int) -> tuple[str, str]:
    """Display the delivered item sources without changing the requested settings."""
    if not from_bank:
        return (localized("AI 实时出卷", "AI Live"),
                localized(f"AI 生成 {generated} 题", f"AI generated {generated} questions"))
    name = (localized("AI 与题库组卷", "AI + question bank") if generated
            else localized("题库组卷", "Question bank"))
    return name, localized(
        f"AI 生成 {generated} 题，已审核题库补齐 {from_bank} 题",
        f"AI generated {generated} questions, {from_bank} supplied by the reviewed bank",
    )


class InterviewExamConfig(BaseModel):
    mode: Literal["test", "practice"]
    source: Literal["ai_live", "bank", "catalog", "library", "interview_set"]
    origin_session_id: int | None = Field(default=None, ge=1)
    question_types: list[QuestionFormatInput] = Field(default_factory=list, max_length=7)
    question_mix: dict[QuestionFormatInput, int] | None = None
    difficulty: int | None = Field(default=None, ge=1, le=5)
    duration_minutes: int | None = Field(default=None, ge=1, le=240)
    topic: str = Field(default="", max_length=120)
    skill_key: str | None = Field(default=None, max_length=64)
    interview_set_id: str | None = Field(default=None, min_length=1, max_length=120)
    practical_format: Literal["code", "case_proposal"] | None = None
    source_note_id: int | None = Field(default=None, ge=1)
    exam_phase: Literal["pre", "post"] | None = None

    @model_validator(mode="after")
    def check_source(self):
        if self.exam_phase is not None and self.source_note_id is None:
            raise ValueError("exam_phase requires source_note_id")
        if self.exam_phase is not None and self.mode != "test":
            raise ValueError("exam_phase requires formal test mode")
        if self.mode == "test" and self.source not in ("bank", "ai_live"):
            raise ValueError("Only assessment-ready bank or AI live questions can be used in a formal test")
        if (self.source == "interview_set") != (self.interview_set_id is not None):
            raise ValueError("Select one interview set when using that source")
        if self.question_mix is not None:
            normalized_mix: dict[QuestionFormat, int] = {}
            for fmt, qty in self.question_mix.items():
                if not isinstance(qty, int) or qty < 0 or qty > 20:
                    raise ValueError("question_mix counts must be integers between 0 and 20")
                if qty > 0:
                    cfmt = canonical_format(fmt)
                    normalized_mix[cfmt] = normalized_mix.get(cfmt, 0) + qty
            total = sum(normalized_mix.values())
            if total < 1 or total > 20:
                raise ValueError("question_mix total must be between 1 and 20")
            self.question_mix = normalized_mix  # type: ignore[assignment]
            if not self.question_types:
                self.question_types = list(normalized_mix.keys())  # type: ignore[assignment]
        if not self.question_types:
            raise ValueError("Select at least one question type or provide question_mix")
        return self

    def normalized_types(self) -> list[QuestionFormat]:
        seen: list[QuestionFormat] = []
        for raw in self.question_types:
            cfmt = canonical_format(raw)
            if cfmt not in seen:
                seen.append(cfmt)
        return seen

    def target_mix(self, fallback_count: int) -> dict[QuestionFormat, int]:
        if self.question_mix:
            return {canonical_format(k): v for k, v in self.question_mix.items() if v > 0}
        types = self.normalized_types()
        base, rem = divmod(fallback_count, len(types))
        mix: dict[QuestionFormat, int] = {}
        for idx, fmt in enumerate(types):
            qty = base + (1 if idx < rem else 0)
            if qty > 0:
                mix[fmt] = qty
        return mix


class LiveBlankSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=80)
    accepted_keywords: list[str] = Field(min_length=1, max_length=8)
    semantic_hint: str = Field(default="", max_length=300)


class LiveRubricPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=160)
    detail: str = Field(default="", max_length=400)
    keywords: list[str] = Field(default_factory=list, max_length=10)


class LiveCodeTestCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    input_code: str = Field(default="", max_length=8000)
    stdin: str = Field(default="", max_length=8000)
    expected_stdout: str | None = Field(default=None, max_length=8000)
    assert_expr: str | None = Field(default=None, max_length=4000)


class LiveExamQuestionSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: QuestionFormat
    title: str = Field(min_length=6, max_length=2000)
    difficulty: int = Field(default=3, ge=1, le=5)
    options: list[str] | None = None
    answer_index: int | None = None
    answer_indices: list[int] | None = None
    blanks: list[LiveBlankSpec] | None = None
    code_snippet: str | None = Field(default=None, max_length=4000)
    code_language: str | None = Field(default=None, max_length=32)
    starter_code: str | None = Field(default=None, max_length=4000)
    test_cases: list[LiveCodeTestCase] | None = Field(default=None, max_length=20)
    rubric_points: list[LiveRubricPoint] = Field(min_length=1, max_length=8)
    reference_answer: str = Field(min_length=4, max_length=4000)
    advice: str = Field(default="", max_length=600)


class GeneratedExamQuestion(LiveExamQuestionSchema):
    """Only newly generated exams must populate the IDE. Historic items can omit it."""

    model_config = ConfigDict(validate_default=True)

    @model_validator(mode="before")
    @classmethod
    def validate_existing_question(cls, item: Any) -> Any:
        # A typed item can also come from the legacy schema, which permits a missing starter.
        return item.model_dump() if isinstance(item, LiveExamQuestionSchema) else item

    @field_validator("starter_code")
    @classmethod
    def require_code_starter(cls, value: str | None, info: ValidationInfo) -> str | None:
        if info.data.get("format") == "code" and not (value or "").strip():
            raise ValueError("Provide a non-empty function or class skeleton in starter_code, separate from code_snippet")
        return value


class LiveExamPaperSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
    questions: list[GeneratedExamQuestion] = Field(min_length=1, max_length=20)


LIVE_EXAM_SYSTEM_PROMPT = """You are a senior AI Engineer technical interviewer authoring a strictly verifiable multi-format exam paper.
Return a single JSON object matching the exact schema: {"questions": [...]}.
Do NOT include any extra keys outside the exact schema below.

EXACT QUESTION OBJECT SCHEMA (every item inside `questions` MUST use ONLY these field names):
- `format` (REQUIRED string): one of "single_choice" | "multi_choice" | "fill_blank" | "spot_bug" | "open" | "code"
- `title` (REQUIRED string, 6..2000 chars): question prompt / stem
- `difficulty` (REQUIRED integer, 1..5): target difficulty
- `options` (array of 4-5 non-empty strings, or null): required for single_choice / multi_choice / spot_bug; MUST be null for fill_blank / open / code
- `answer_index` (integer 0..len(options)-1, or null): required for single_choice / spot_bug; MUST be null for all other formats
- `answer_indices` (sorted array of 2-3 unique integers 0..len(options)-1, or null): required for multi_choice; MUST be null for all other formats
- `blanks` (array of 1-3 objects, or null): required ONLY for fill_blank; each item has ONLY {"label": str, "accepted_keywords": [non-empty str, ...], "semantic_hint": str}; MUST be null for all other formats
- `code_snippet` (string or null): production/code excerpt for spot_bug or code; null otherwise
- `rubric_points` (REQUIRED non-empty array of 1..8 objects): each item has ONLY {"title": str, "detail": str, "keywords": [str, ...]}
- `reference_answer` (REQUIRED string, >= 4 chars): concise canonical answer / explanation
- `advice` (optional string, default ""): study tip for candidates

STRICT FORMAT RULES:
1. single_choice: `format`="single_choice", 4 clear options in `options`, integer `answer_index` (0-3), `answer_indices`: null, `blanks`: null, `code_snippet`: null, >=1 `rubric_points`, non-empty `reference_answer`.
2. multi_choice: `format`="multi_choice", 4-5 clear options in `options`, `answer_indices` with 2-3 valid sorted indices, `answer_index`: null, `blanks`: null, `code_snippet`: null.
3. fill_blank: `format`="fill_blank", `title` MUST contain 0-based consecutive slot tokens `{{blank_0}}`, `{{blank_1}}`, ... matching `blanks` length (1-3 slots); each blank has `label` and non-empty `accepted_keywords`; `options`: null, `answer_index`: null, `answer_indices`: null.
4. spot_bug: `format`="spot_bug", provide a realistic production/code defect in `code_snippet`, 4 diagnostic options in `options`, exact `answer_index` (0-3), concise `rubric_points` with keywords; `answer_indices`: null, `blanks`: null.
5. open: `format`="open", scenario/architecture open question with 2-4 concrete `rubric_points` (title + detail + keywords) and thorough `reference_answer`; `options`/`answer_index`/`answer_indices`/`blanks`/`code_snippet`: null.
6. code: `format`="code", concrete engineering coding/state-machine task with 2-4 `rubric_points` and clean `reference_answer`; `options`/`answer_index`/`answer_indices`/`blanks`: null.
Every question MUST match the exact requested counts per format in `question_mix` and stay strictly grounded in real AI engineering practice."""

LIVE_EXAM_FORMAT_EXAMPLES: dict[QuestionFormat, dict[str, Any]] = {
    "single_choice": {
        "format": "single_choice",
        "title": "在多步 ReAct Agent 循环中，以下哪项最能防止工具调用陷入死循环且失控消耗 token？",
        "difficulty": 3,
        "options": [
            "同时限制最大迭代步数、累计 token 上限与墙钟超时，并对重复工具调用去重",
            "仅提高 temperature 以增加模型探索随机性",
            "忽略工具报错并让模型无限重试直到成功",
            "每次迭代清空全部历史消息仅保留最后一条工具输出",
        ],
        "answer_index": 0,
        "answer_indices": None,
        "blanks": None,
        "code_snippet": None,
        "rubric_points": [
            {
                "title": "三重有界预算控制",
                "detail": "通过步数、token 与时间三重硬边界加重复调用检测避免死循环。",
                "keywords": ["最大步数", "token 上限", "超时"],
            }
        ],
        "reference_answer": "应同时设置最大步数、token 预算与总超时三重上限，并检测重复无效调用。",
        "advice": "结合生产可观测性与熔断策略记忆。",
    },
    "multi_choice": {
        "format": "multi_choice",
        "title": "关于混合检索（BM25 + 向量检索）与 Rerank 的生产落地，以下哪些做法是正确的？",
        "difficulty": 3,
        "options": [
            "使用 RRF 或加权融合两路召回结果以兼顾精确关键词与语义匹配",
            "在 Top-K 粗排后引入 Cross-Encoder 重排提升 Top-5 精度",
            "按文档逻辑结构分块并保留父级上下文元数据",
            "完全去掉词汇检索，只依赖单一小维度向量索引",
        ],
        "answer_index": None,
        "answer_indices": [0, 1, 2],
        "blanks": None,
        "code_snippet": None,
        "rubric_points": [
            {
                "title": "多路召回与重排协同",
                "detail": "结合关键词与语义召回、结构化分块与精排。",
                "keywords": ["RRF", "Cross-Encoder", "结构化分块"],
            }
        ],
        "reference_answer": "正确选项为 A、B、C：融合检索、重排与结构化分块共同决定召回精度。",
        "advice": "注意区分召回阶段与精排阶段的延迟预算。",
    },
    "fill_blank": {
        "format": "fill_blank",
        "title": "在有界 Agent 架构中，为保证流式响应的可控性，通常用 {{blank_0}} 衡量首字响应延迟，并通过 {{blank_1}} 防止单轮生成无限制消耗输出额度。",
        "difficulty": 3,
        "options": None,
        "answer_index": None,
        "answer_indices": None,
        "blanks": [
            {"label": "首字延迟指标", "accepted_keywords": ["TTFT", "首字延迟", "Time To First Token"], "semantic_hint": "首个有效内容 token 到达耗时"},
            {"label": "输出上限参数", "accepted_keywords": ["max_tokens", "输出上限", "token预算"], "semantic_hint": "限制单次补全最大输出长度的参数"},
        ],
        "code_snippet": None,
        "rubric_points": [
            {
                "title": "延迟与预算控制指标",
                "detail": "准确区分 TTFT 与 max_tokens 预算控制。",
                "keywords": ["TTFT", "max_tokens"],
            }
        ],
        "reference_answer": "第 1 空为 TTFT（首字延迟），第 2 空为 max_tokens（输出 token 上限）。",
        "advice": "注意占位符必须从 {{blank_0}} 连续编号。",
    },
    "spot_bug": {
        "format": "spot_bug",
        "title": "以下异步 LLM 扣费结算代码在客户端断流取消时会产生什么生产故障？",
        "difficulty": 4,
        "options": [
            "CancelledError 中断 finally 中的 settle()，导致实际扣费未落库且预留额度悬挂",
            "await settle() 会在正常成功时重复执行两次",
            "httpx 无法在 async def 中发送 POST 请求",
            "JSON 解析器会自动回滚上游供应商账单",
        ],
        "answer_index": 0,
        "answer_indices": None,
        "blanks": None,
        "code_snippet": "try:\n    res = await call_llm(messages)\nfinally:\n    await settle(call_id, res.usage)",
        "rubric_points": [
            {
                "title": "取消传播导致漏结算",
                "detail": "未使用 asyncio.shield 保护结算任务，取消信号会打断 settle 落库。",
                "keywords": ["asyncio.shield", "CancelledError", "结算"],
            }
        ],
        "reference_answer": "客户端取消会触发 CancelledError 直接中断未 shield 的 settle()，造成漏账或预留悬挂。",
        "advice": "异步清理中的资金/状态落库需考虑 shield 与幂等性。",
    },
    "open": {
        "format": "open",
        "title": "请设计一套面向生产环境的 LLM 结构化输出保障方案，兼顾不支持原生 json_schema 的模型网关与高通过率要求。",
        "difficulty": 4,
        "options": None,
        "answer_index": None,
        "answer_indices": None,
        "blanks": None,
        "code_snippet": None,
        "rubric_points": [
            {"title": "方言路由与降级缓存", "detail": "按模型能力选择 strict json_schema 或 json_object，并对 400 拒绝做负缓存。", "keywords": ["dialect", "json_schema", "负缓存"]},
            {"title": "前置规范化与定向修复", "detail": "剥离无害冗余字段并映射常见别名，将完整字段错误回传做有限轮定向修补。", "keywords": ["规范化", "Pydantic", "定向修复"]},
        ],
        "reference_answer": "通过方言能力路由 + 显式字段契约 Prompt + 无损前置规范化 + 严格 Schema/Rubric 终验与有限轮定向补修构成多层保障。",
        "advice": "结合真实线上失败日志讨论可观测指标。",
    },
    "code": {
        "format": "code",
        "title": "请用 Python 实现一个轻量级异步滑动窗口限流器 `SlidingWindowLimiter`，支持按 key 限制每秒最多 N 次请求，且协程并发安全。",
        "difficulty": 4,
        "options": None,
        "answer_index": None,
        "answer_indices": None,
        "blanks": None,
        "code_snippet": "limiter = SlidingWindowLimiter(10)\nallowed = await limiter.allow('tenant')",
        "code_language": "python",
        "starter_code": "class SlidingWindowLimiter:\n    def __init__(self, limit: int, window_sec: float = 1.0):\n        ...\n    async def allow(self, key: str) -> bool:\n        ...",
        "rubric_points": [
            {"title": "时间窗口裁剪", "detail": "使用单调时钟 time.monotonic() 与 deque 高效淘汰过期时间戳。", "keywords": ["monotonic", "deque", "滑动窗口"]},
            {"title": "并发安全与边界", "detail": "防止协程竞态并正确处理 limit<=0 或高并发边界。", "keywords": ["Lock", "竞态", "边界"]},
        ],
        "reference_answer": "使用 time.monotonic() + defaultdict(deque) + asyncio.Lock 维护窗口内时间戳队列，淘汰过期项后判断长度 < limit 即放行。",
        "advice": "注意避免使用会受系统校时影响的 time.time()。",
    },
    "case_proposal": {
        "format": "case_proposal",
        "title": "某企业服务 SaaS 华东区季度净收入留存率（NRR）从 112% 下滑至 94%，请结合给定经营数据完成根因拆解与 90 天止跌增长方案。",
        "difficulty": 4,
        "options": None,
        "answer_index": None,
        "answer_indices": None,
        "blanks": None,
        "code_snippet": "背景数据：存量客户续约率下降 9pct，其中 50-200 人腰部客户流失占 72%；核心协作模块周活跃率由 64% 跌至 41%。",
        "rubric_points": [
            {
                "title": "MECE 指标拆解与流失归因",
                "detail": "从客群分层、功能激活与续约漏斗定位腰部客户使用率塌陷根因。",
                "keywords": ["腰部客户", "周活跃率", "续约漏斗"],
            },
            {
                "title": "90 天可执行干预方案与量化指标",
                "detail": "提出客户成功健康度预警、关键场景激活引导与季度北极星验收指标。",
                "keywords": ["健康度预警", "激活引导", "NRR"],
            },
        ],
        "reference_answer": "1) 诊断界定：腰部客群首月关键协作模块未激活导致到期流失；2) 方案落地：建立使用率低于 50% 自动预警 + CSM 30 天驻场剧本 + 续约分层激励；3) 验收：腰部周活恢复 >=60%、NRR 重回 >=105%。",
        "advice": "建议按「核心诊断 → 结构化拆解 → 落地方案与衡量指标」三段式作答。",
    },
}


def build_live_exam_system_prompt(
    batch_mix: Mapping[QuestionFormat, int],
    *,
    industry_label: str | None = None,
    target_role: str | None = None,
    target_level: str | None = None,
    focus_domains: list[str] | None = None,
    focus_topic: str | None = None,
) -> str:
    """Append role/industry grounding and concise valid JSON examples for requested formats.

    Preserves LIVE_EXAM_SYSTEM_PROMPT as exact prefix for prompt_registry fingerprinting.
    """
    extra_sections: list[str] = []
    if industry_label or target_role or "case_proposal" in batch_mix:
        role_desc = f"{industry_label or 'All-Industry'} · {target_role or 'Target Role'} ({target_level or 'Senior'})"
        focus_desc = ", ".join(focus_domains) if focus_domains else "domain core competencies"
        extra_sections.append(
            "ROLE & FORMAT EXTENSION (AUTHORITATIVE OVERRIDE FOR DOMAIN GROUNDING):\n"
            f"- Author every question strictly as a senior interviewer for: {role_desc}.\n"
            f"- Focus strictly on these domains: {focus_desc}. Do NOT ask AI/coding questions unless relevant to `{role_desc}`.\n"
            "- Additional supported format `case_proposal` (structured business/policy/clinical/domain case analysis & proposal writing): "
            "`format`=\"case_proposal\", realistic case prompt in `title`, optional case exhibit/data in `code_snippet` (or null), "
            "`options`: null, `answer_index`: null, `answer_indices`: null, `blanks`: null, 2-4 concrete `rubric_points`, and thorough `reference_answer`."
        )
    if focus_topic and (clean_focus := " ".join(focus_topic.split())[:120]):
        extra_sections.append(
            f"FOCUSED DOMAIN REQUIREMENT: Every single question in `questions` MUST strictly test `{clean_focus}`. "
            "Do NOT drift to unrelated domains or topics."
        )
    formats = [fmt for fmt, qty in batch_mix.items() if qty > 0 and fmt in LIVE_EXAM_FORMAT_EXAMPLES]
    if formats:
        if "code" in formats:
            extra_sections.append(
                "Additional fields for every `code` item are part of the exact schema. "
                "Set `code_language` to the requested language. Put a non-empty solution-free skeleton "
                "(signatures and placeholders only, no Markdown fences) in `starter_code` for the IDE. "
                "Use `code_snippet` only for a separate exhibit or call example, or set it to null."
            )
        if any(f in formats for f in ("single_choice", "multi_choice", "spot_bug")):
            extra_sections.append(
                "For choice questions, `answer_index` / `answer_indices` remain 0-based integers, "
                "but in `reference_answer` prose ALWAYS refer to options by uppercase letters (A, B, C, ...) rather than 0-based numbers."
            )
        examples = {"questions": [LIVE_EXAM_FORMAT_EXAMPLES[fmt] for fmt in formats]}
        extra_sections.append(
            "VALID JSON EXAMPLE FOR REQUESTED FORMAT(S) (match keys and types strictly):\n"
            + json.dumps(examples, ensure_ascii=False)
        )
    if not extra_sections:
        return LIVE_EXAM_SYSTEM_PROMPT
    return LIVE_EXAM_SYSTEM_PROMPT + "\n\n" + "\n\n".join(extra_sections)


_KNOWN_LIVE_QUESTION_KEYS = frozenset({
    "format",
    "title",
    "difficulty",
    "options",
    "answer_index",
    "answer_indices",
    "blanks",
    "code_snippet",
    "code_language",
    "starter_code",
    "test_cases",
    "rubric_points",
    "reference_answer",
    "advice",
})
_KNOWN_RUBRIC_POINT_KEYS = frozenset({"title", "detail", "keywords"})
_KNOWN_BLANK_SPEC_KEYS = frozenset({"label", "accepted_keywords", "semantic_hint"})
_FORMAT_ALIASES: dict[str, QuestionFormat] = {
    "single_choice": "single_choice",
    "mcq": "single_choice",
    "single": "single_choice",
    "choice": "single_choice",
    "multi_choice": "multi_choice",
    "multiple_choice": "multi_choice",
    "multi": "multi_choice",
    "fill_blank": "fill_blank",
    "fill_in_blank": "fill_blank",
    "fill_in_the_blank": "fill_blank",
    "blank": "fill_blank",
    "spot_bug": "spot_bug",
    "debug": "spot_bug",
    "bug_fix": "spot_bug",
    "open": "open",
    "open_ended": "open",
    "short_answer": "open",
    "essay": "open",
    "code": "code",
    "coding": "code",
    "programming": "code",
    "case_proposal": "case_proposal",
    "case": "case_proposal",
    "case_study": "case_proposal",
    "proposal": "case_proposal",
}


def _coerce_option_index(val: Any, options: list[str] | None) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        if s.isdigit():
            return int(s)
        letter_match = re.match(r"^([A-Za-z])(?:[.)、:\s]|$)", s)
        if letter_match:
            idx = ord(letter_match.group(1).upper()) - ord("A")
            if 0 <= idx < 26:
                return idx
        if options:
            for idx, opt in enumerate(options):
                if opt.strip() == s:
                    return idx
    return None


CODE_IDE_ONLY_FORMATS: frozenset[str] = frozenset({"code", "spot_bug"})


def require_exam_pack_capabilities(
    ws: Any,
    *,
    practical_format: str | None = None,
    config: InterviewExamConfig | None = None,
) -> None:
    """Enforce declarative `code_ide` pack capability on exam requests & live configs."""
    from app.ai.packs import require_pack_capability

    if practical_format == "code":
        require_pack_capability(ws, "code_ide")
    if config is None:
        return
    if getattr(config, "practical_format", None) == "code":
        require_pack_capability(ws, "code_ide")
    if any(fmt in CODE_IDE_ONLY_FORMATS for fmt in config.normalized_types()):
        require_pack_capability(ws, "code_ide")
    if config.question_mix and any(int(config.question_mix.get(fmt) or 0) > 0 for fmt in CODE_IDE_ONLY_FORMATS):
        require_pack_capability(ws, "code_ide")
