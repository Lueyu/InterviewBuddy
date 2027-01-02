"""Unified `ib-bank/v1` portable question-bank schema, sanitizer, privacy gate, and exporter.

Single source of truth shared by:
- InterviewBuddy backend lossless pack import & redacted export (`api/v1/bank_packs.py`)
- Portal & multi-industry OSS bundle publisher (`scripts/portal/build_ib_bundles.py`)
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domains.bank.pack_markdown_export import build_markdown_zip

IB_BANK_SCHEMA_VERSION = "ib-bank/v1"
MAX_BUNDLE_BYTES = 15 * 1024 * 1024  # 15 MiB
MAX_BUNDLE_QUESTIONS = 2000

STANDARD_AI_PILLARS: tuple[str, ...] = (
    "一、工程底子",
    "二、LLM与Agent原理",
    "三、Harness与框架选型",
    "四、评测",
    "五、线上工程化",
    "六、场景与取舍",
    "七、RAG与记忆系统",
    "八、LLM底层原理与推理",
    "九、算法与数据结构",
)

LEGACY_TOPIC_MAP: dict[str, str] = {
    "memory": "七、RAG与记忆系统",
    "eval": "四、评测",
    "turnfuse": "三、Harness与框架选型",
    "rag": "七、RAG与记忆系统",
    "harness": "三、Harness与框架选型",
    "ctx": "七、RAG与记忆系统",
    "infer": "八、LLM底层原理与推理",
    "sys": "五、线上工程化",
    "algo": "九、算法与数据结构",
    "biz": "六、场景与取舍",
}

ALLOWED_QTYPES: frozenset[str] = frozenset({
    "open",
    "behavioral",
    "coding",
    "code",
    "mcq",
    "multi_choice",
    "fill_blank",
    "spot_bug",
    "case_proposal",
})

_SCRIPT_TAG_RE = re.compile(r"<\s*(script|iframe|object|embed|style|svg)[^>]*>[\s\S]*?<\s*/\s*\1\s*>", re.IGNORECASE)
_OPEN_DANGEROUS_TAG_RE = re.compile(r"<\s*(script|iframe|object|embed|style|svg)\b[^>]*>", re.IGNORECASE)
_EVENT_HANDLER_RE = re.compile(r"[\s/]on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
_JS_URI_RE = re.compile(r"(?:javascript|vbscript)\s*:|data\s*:\s*text/html", re.IGNORECASE)

_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|LTAI[A-Za-z0-9]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")

_SAFE_EMAIL_SUFFIXES = (
    "@example.com",
    "@example.org",
    "@ext.example",
    "@company.com",
    "@test.com",
    "@domain.com",
    "@acme.com",
    "@demo.local",
)
_SAFE_PHONES = frozenset({"13800138000", "13812345678", "13900000000", "13912345678", "18800000000"})

_FREQ_SUFFIX_RE = re.compile(r"[（(](高频|真题|必考|通用)[)）]\s*$")
_AUTHOR_CLUE_RE = re.compile(r"通用/多公司[（(][^）)]*作者[^）)]*[)）]")


class BankTaxonomyBucket(BaseModel):
    model_config = ConfigDict(extra="ignore")

    key: str = Field(min_length=1, max_length=120)
    count: int = Field(ge=0)


class BankPackMeta(BaseModel):
    model_config = ConfigDict(extra="ignore")

    slug: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    industry_key: str = Field(default="tech_ai", min_length=1, max_length=64)
    industry_name_zh: str = Field(default="AI 工程", min_length=1, max_length=80)
    industry_name_en: str = Field(default="Tech & AI Engineering", min_length=1, max_length=100)
    pack_id: str | None = Field(default=None, max_length=64)
    title_zh: str = Field(min_length=1, max_length=160)
    title_en: str = Field(default="", max_length=180)
    summary_zh: str = Field(default="", max_length=600)
    summary_en: str = Field(default="", max_length=600)
    license: str = Field(default="CC-BY-NC-SA-4.0", max_length=64)
    author: str = Field(default="Community", max_length=120)
    portal_url: str | None = Field(default=None, max_length=300)
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    question_count: int = Field(default=0, ge=0)
    content_sha256: str = Field(default="", max_length=80)
    taxonomy: list[BankTaxonomyBucket] = Field(default_factory=list)


class BankQuestionItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    short_code: str = Field(min_length=1, max_length=48)
    slug: str = Field(default="", max_length=64)
    content_hash: str = Field(default="", max_length=80)
    title: str = Field(min_length=2, max_length=1200)
    qtype: str = Field(default="open", max_length=24)
    topic: str = Field(default="通用", min_length=1, max_length=120)
    skill_key: str | None = Field(default=None, max_length=64)
    difficulty: int = Field(default=3, ge=1, le=5)
    companies: list[str] = Field(default_factory=list)
    company: str | None = Field(default=None, max_length=160)
    frequency_badge: str | None = Field(default=None, max_length=24)
    tags: list[str] = Field(default_factory=list)
    options: list[str] | None = None
    answer_index: int | None = None
    answer_indices: list[int] | None = None
    blanks: list[dict[str, Any]] | None = None
    code_snippet: str | None = None
    exhibit: dict[str, Any] | None = None
    rubric: Any = None
    answer_markdown: str = Field(default="")
    summary_one_liner: str = Field(default="", max_length=400)
    oral_skeleton: list[str] = Field(default_factory=list)

    @field_validator("qtype", mode="before")
    @classmethod
    def _norm_qtype(cls, v: Any) -> str:
        val = str(v or "open").strip().lower()
        aliases = {
            "single_choice": "mcq",
            "choice": "mcq",
            "multiple_choice": "multi_choice",
            "essay": "open",
            "free_text": "open",
            "case": "case_proposal",
        }
        val = aliases.get(val, val)
        return val if val in ALLOWED_QTYPES else "open"

    @field_validator("difficulty", mode="before")
    @classmethod
    def _clamp_difficulty(cls, v: Any) -> int:
        try:
            n = int(v)
        except (TypeError, ValueError):
            return 3
        return max(1, min(5, n))


class IbBankBundle(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_version: str = Field(default=IB_BANK_SCHEMA_VERSION)
    pack: BankPackMeta
    questions: list[BankQuestionItem] = Field(min_length=1, max_length=MAX_BUNDLE_QUESTIONS)

    @field_validator("schema_version")
    @classmethod
    def _check_version(cls, v: str) -> str:
        if v != IB_BANK_SCHEMA_VERSION:
            raise ValueError(f"Unsupported schema_version: {v!r} (expected {IB_BANK_SCHEMA_VERSION!r})")
        return v


def normalize_title_for_hash(title: str) -> str:
    cleaned = re.sub(r"\s+", "", (title or "").strip().lower())
    return re.sub(r"[？?！!。.,，、：:；;\"'“”‘’()（）\[\]【】]", "", cleaned)


def compute_question_hash(title: str, qtype: str) -> str:
    norm = f"{normalize_title_for_hash(title)}|{(qtype or 'open').strip().lower()}"
    return "sha256:" + hashlib.sha256(norm.encode("utf-8")).hexdigest()


def compute_bundle_sha256(questions: list[BankQuestionItem]) -> str:
    canonical = [
        {
            "content_hash": q.content_hash or compute_question_hash(q.title, q.qtype),
            "title": q.title,
            "qtype": q.qtype,
            "topic": q.topic,
        }
        for q in questions
    ]
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def slugify_code(short_code: str, fallback_idx: int = 1) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", (short_code or "").strip().lower()).strip("-")
    return s[:60] if s else f"q-{fallback_idx}"


def sanitize_markdown(text: str, *, for_public: bool = False) -> str:
    if not text:
        return ""
    out = _SCRIPT_TAG_RE.sub("", text)
    out = _OPEN_DANGEROUS_TAG_RE.sub("", out)
    out = _EVENT_HANDLER_RE.sub("", out)
    out = _JS_URI_RE.sub("blocked:", out)
    if for_public:
        out = out.replace("[本人项目]", "[参考工程案例]")
        out = out.replace("`[本人项目]`", "`[参考工程案例]`")
    return out.strip()


def sanitize_company(raw_company: str | None) -> tuple[list[str], str | None, str | None]:
    """Normalize messy company attribution strings while preserving genuine employer names."""
    if not raw_company:
        return [], None, None
    s = str(raw_company).strip()
    if not s or s in {"无公司", "无", "None", "null"}:
        return [], None, None

    freq: str | None = None
    m = _FREQ_SUFFIX_RE.search(s)
    if m:
        freq = m.group(1)
        if freq == "通用":
            freq = None
        s = s[: m.start()].strip()

    s = _AUTHOR_CLUE_RE.sub("大厂通用", s)
    s = re.sub(r"[（(][^）)]*作者[^）)]*[)）]", "", s).strip()

    parts = [p.strip() for p in re.split(r"[/／、，,]+", s) if p.strip()]
    companies: list[str] = []
    seen: set[str] = set()
    for p in parts:
        p = _FREQ_SUFFIX_RE.sub("", p).strip()
        if not p or p in {"无公司", "无"}:
            continue
        if "小红书面经" in p:
            mapped = "社招真实面经"
        elif p in {"所有公司", "通用", "多公司", "通用/多公司", "大厂通用"}:
            mapped = "大厂通用"
        elif p == "字节":
            mapped = "字节跳动"
        elif p == "阿里":
            mapped = "阿里巴巴"
        else:
            mapped = p
        if mapped not in seen:
            seen.add(mapped)
            companies.append(mapped)

    if not companies:
        return [], freq, None
    display = " / ".join(companies)
    if freq:
        display = f"{display}（{freq}）"
    return companies, freq, display[:160]


def normalize_topic(topic: str | None, *, industry_key: str = "tech_ai") -> str:
    t = (topic or "").strip()
    if not t:
        return STANDARD_AI_PILLARS[0] if industry_key == "tech_ai" else "通用"
    if industry_key == "tech_ai":
        if t in STANDARD_AI_PILLARS:
            return t
        return LEGACY_TOPIC_MAP.get(t.lower(), t)
    return t


def extract_one_liner_and_skeleton(answer_md: str) -> tuple[str, list[str]]:
    """Extract concise takeaway & 30s oral skeleton bullets from structured Markdown answers."""
    one_liner = ""
    skeleton: list[str] = []
    if not answer_md:
        return one_liner, skeleton

    m_tip = re.search(r"\*\*一句话核心直觉\*\*[：:]\s*([^\n]+)", answer_md)
    if m_tip:
        one_liner = re.sub(r"[`*_]", "", m_tip.group(1)).strip()[:240]
    else:
        for line in answer_md.splitlines():
            clean = re.sub(r"^[>#*\-\s]+", "", line).strip()
            if len(clean) >= 18 and not clean.startswith("[!") and not clean.startswith("```"):
                one_liner = re.sub(r"[`*_]", "", clean)[:220]
                break

    m_imp = re.search(
        r"30\s*秒[^*\n]*口述骨架\*\*([\s\S]{0,2200}?)(?:\n\s*\n(?!>)|\n>\s*\[!|\Z)",
        answer_md,
    )
    if m_imp:
        for line in m_imp.group(1).splitlines():
            clean = re.sub(r"^>\s*", "", line).strip()
            if re.match(r"^(?:\d+\.|[-•])\s+", clean):
                skeleton.append(clean[:300])
    return one_liner, skeleton[:6]


def scan_privacy_violations(questions: list[BankQuestionItem], *, extra_texts: tuple[str, ...] = ()) -> list[str]:
    """Fail-closed scanner blocking secrets or real personal contact PII across all exported fields."""
    hits: list[str] = []

    def _scan_blob(label: str, blob: str) -> None:
        if _SECRET_RE.search(blob):
            hits.append(f"{label}: potential secret/token detected")
        for em in _EMAIL_RE.findall(blob):
            low = em.lower()
            if low.endswith(".md") or low.startswith("%@") or any(low.endswith(s) for s in _SAFE_EMAIL_SUFFIXES):
                continue
            hits.append(f"{label}: unexpected email {em}")
        for ph in _PHONE_RE.findall(blob):
            if ph not in _SAFE_PHONES:
                hits.append(f"{label}: unexpected phone {ph}")

    for idx, txt in enumerate(extra_texts, start=1):
        if txt:
            _scan_blob(f"meta-{idx}", str(txt))
    for q in questions:
        serialized = json.dumps(
            q.model_dump(exclude={"content_hash", "slug", "short_code", "qtype", "difficulty", "answer_index", "answer_indices"}),
            ensure_ascii=False,
        )
        _scan_blob(q.short_code, serialized)
    return hits


def sanitize_question_record(
    raw: dict[str, Any],
    *,
    industry_key: str = "tech_ai",
    for_public: bool = False,
    index: int = 1,
) -> BankQuestionItem:
    """Normalize a DB/API/starter_bank question dict into a clean `BankQuestionItem`."""
    short_code = str(raw.get("short_code") or raw.get("id") or f"Q-{index:03d}").strip()[:48]
    raw_title = str(raw.get("title") or "").strip()[:1200]
    title = raw_title if len(raw_title) >= 2 else "未命名题目"
    qtype = str(raw.get("qtype") or raw.get("format") or "open").strip().lower()
    topic = normalize_topic(raw.get("topic") or raw.get("domain"), industry_key=industry_key)

    rubric = raw.get("rubric")
    if rubric is None and raw.get("rubric_points"):
        rubric = {
            "points": raw.get("rubric_points"),
            "advice": raw.get("advice") or "",
        }
    gen_meta = raw.get("generation_meta") or {}
    if not isinstance(gen_meta, dict):
        gen_meta = {}

    answer_md = str(
        raw.get("answer_markdown")
        or raw.get("answer_html")
        or raw.get("reference_answer")
        or raw.get("answer")
        or ""
    )
    answer_md = sanitize_markdown(answer_md, for_public=for_public)

    answer_index = raw.get("answer_index")
    answer_indices = raw.get("answer_indices")
    blanks = raw.get("blanks")
    if isinstance(rubric, dict):
        if answer_index is None and isinstance(rubric.get("answer_index"), int):
            answer_index = rubric["answer_index"]
        if answer_indices is None and isinstance(rubric.get("answer_indices"), list):
            answer_indices = [int(i) for i in rubric["answer_indices"] if isinstance(i, int)]
        if blanks is None and isinstance(rubric.get("blanks"), list):
            blanks = rubric["blanks"]

    code_snippet = raw.get("code_snippet") or gen_meta.get("code_snippet")
    if isinstance(code_snippet, str):
        code_snippet = code_snippet.strip() or None
    else:
        code_snippet = None

    exhibit = raw.get("exhibit") if isinstance(raw.get("exhibit"), dict) else None
    if exhibit is None and isinstance(gen_meta.get("exhibit"), dict):
        exhibit = gen_meta["exhibit"]

    raw_companies = raw.get("companies")
    if isinstance(raw_companies, list) and raw_companies and not raw.get("company"):
        companies, freq, display_company = sanitize_company(" / ".join(str(x) for x in raw_companies))
    else:
        companies, freq, display_company = sanitize_company(raw.get("company"))
    if raw.get("frequency_badge") and not freq:
        freq = str(raw["frequency_badge"])[:24]

    raw_tags = raw.get("tags") or []
    tags: list[str] = []
    seen_tags: set[str] = set()
    for t in raw_tags if isinstance(raw_tags, list) else []:
        ts = str(t).strip()
        if not ts or ts in seen_tags:
            continue
        if industry_key == "tech_ai" and ts.lower() in LEGACY_TOPIC_MAP:
            ts = LEGACY_TOPIC_MAP[ts.lower()]
        if ts not in seen_tags:
            seen_tags.add(ts)
            tags.append(ts)

    one_liner, skeleton = extract_one_liner_and_skeleton(answer_md)
    if raw.get("summary_one_liner"):
        one_liner = str(raw["summary_one_liner"]).strip()[:360]
    if isinstance(raw.get("oral_skeleton"), list) and raw["oral_skeleton"]:
        skeleton = [str(s).strip()[:300] for s in raw["oral_skeleton"] if str(s).strip()][:6]

    options = raw.get("options")
    if isinstance(options, list):
        options = [str(o).strip() for o in options if str(o).strip()] or None
    else:
        options = None

    item = BankQuestionItem(
        short_code=short_code,
        slug=slugify_code(raw.get("slug") or short_code, index),
        title=title,
        qtype=qtype,
        topic=topic,
        skill_key=(str(raw.get("skill_key")).strip()[:64] if raw.get("skill_key") else None),
        difficulty=raw.get("difficulty", 3),
        companies=companies,
        company=display_company,
        frequency_badge=freq,
        tags=tags,
        options=options,
        answer_index=answer_index,
        answer_indices=answer_indices,
        blanks=blanks,
        code_snippet=code_snippet,
        exhibit=exhibit,
        rubric=rubric,
        answer_markdown=answer_md,
        summary_one_liner=one_liner,
        oral_skeleton=skeleton,
    )
    item.content_hash = compute_question_hash(item.title, item.qtype)
    return item


def build_taxonomy_buckets(questions: list[BankQuestionItem], *, industry_key: str = "tech_ai") -> list[BankTaxonomyBucket]:
    counts: dict[str, int] = {}
    for q in questions:
        counts[q.topic] = counts.get(q.topic, 0) + 1
    if industry_key == "tech_ai":
        ordered = [BankTaxonomyBucket(key=p, count=counts.pop(p, 0)) for p in STANDARD_AI_PILLARS if counts.get(p)]
        ordered.extend(BankTaxonomyBucket(key=k, count=v) for k, v in sorted(counts.items()))
        return ordered
    return [BankTaxonomyBucket(key=k, count=v) for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def strip_json_fence(raw_text: str) -> str:
    """Allow pasting ChatGPT/Claude/Gemini outputs wrapped in markdown ```json fences."""
    text = (raw_text or "").strip().lstrip("\ufeff")
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def parse_ib_bank_payload(raw_text: str, *, for_public: bool = False) -> IbBankBundle:
    """Parse and strictly validate an `ib-bank/v1` JSON string (or fenced AI output)."""
    raw_bytes = raw_text.encode("utf-8")
    if len(raw_bytes) > MAX_BUNDLE_BYTES:
        raise ValueError(f"题库包超过大小上限（{MAX_BUNDLE_BYTES // (1024 * 1024)} MB）")
    cleaned = strip_json_fence(raw_text)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 格式无效（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}") from exc
    if not isinstance(data, dict):
        raise ValueError("顶层必须是 JSON 对象（包含 schema_version、pack、questions）")

    # Normalize bare question dicts before strict model validation
    if data.get("schema_version") != IB_BANK_SCHEMA_VERSION:
        raise ValueError(f"仅支持 {IB_BANK_SCHEMA_VERSION} 协议格式，当前为 {data.get('schema_version')!r}")
    pack_raw = data.get("pack")
    qs_raw = data.get("questions")
    if not isinstance(pack_raw, dict) or not isinstance(qs_raw, list) or not qs_raw:
        raise ValueError("缺少 pack 元数据或非空 questions 数组")
    if len(qs_raw) > MAX_BUNDLE_QUESTIONS:
        raise ValueError(f"单次导入题目上限为 {MAX_BUNDLE_QUESTIONS} 题，当前包包含 {len(qs_raw)} 题")

    pack_meta = BankPackMeta.model_validate(pack_raw)
    questions = [
        sanitize_question_record(
            q if isinstance(q, dict) else {},
            industry_key=pack_meta.industry_key,
            for_public=for_public,
            index=i,
        )
        for i, q in enumerate(qs_raw, start=1)
    ]
    pack_meta.question_count = len(questions)
    pack_meta.taxonomy = build_taxonomy_buckets(questions, industry_key=pack_meta.industry_key)
    pack_meta.content_sha256 = compute_bundle_sha256(questions)
    return IbBankBundle(schema_version=IB_BANK_SCHEMA_VERSION, pack=pack_meta, questions=questions)


__all__ = [
    "ALLOWED_QTYPES",
    "BankPackMeta",
    "BankQuestionItem",
    "BankTaxonomyBucket",
    "IB_BANK_SCHEMA_VERSION",
    "IbBankBundle",
    "LEGACY_TOPIC_MAP",
    "MAX_BUNDLE_BYTES",
    "MAX_BUNDLE_QUESTIONS",
    "STANDARD_AI_PILLARS",
    "build_markdown_zip",
    "build_taxonomy_buckets",
    "compute_bundle_sha256",
    "compute_question_hash",
    "extract_one_liner_and_skeleton",
    "normalize_title_for_hash",
    "normalize_topic",
    "parse_ib_bank_payload",
    "sanitize_company",
    "sanitize_markdown",
    "sanitize_question_record",
    "scan_privacy_violations",
    "slugify_code",
    "strip_json_fence",
]
