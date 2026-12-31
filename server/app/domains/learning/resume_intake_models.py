"""Pydantic schemas, contact PII redaction, and canonical Markdown rendering for Twin Resume Intake."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_CN_MOBILE_RE = re.compile(r"(?<!\d)(?:\+?86[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
_INTL_PHONE_RE = re.compile(r"(?<!\d)\+\d{1,3}[\s-]?\(?\d{2,4}\)?[\s-]?\d{3,4}[\s-]?\d{3,4}(?!\d)")
_CN_ID_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")
_WECHAT_RE = re.compile(r"(?i)(微信号?|wechat|wx)\s*[：:]\s*[A-Za-z0-9_-]{4,32}")


def redact_resume_contacts(text: str) -> tuple[str, int]:
    """Hide emails, phone numbers, WeChat IDs, and national IDs while keeping GitHub/portfolio URLs and metrics."""
    if not text:
        return "", 0
    count = 0

    def _sub(pat: re.Pattern[str], repl: str, src: str) -> str:
        nonlocal count
        out, n = pat.subn(repl, src)
        count += n
        return out

    cleaned = _sub(_EMAIL_RE, "[邮箱已隐藏]", text)
    cleaned = _sub(_CN_ID_RE, "[证件号已隐藏]", cleaned)
    cleaned = _sub(_CN_MOBILE_RE, "[手机号已隐藏]", cleaned)
    cleaned = _sub(_INTL_PHONE_RE, "[电话已隐藏]", cleaned)
    cleaned = _sub(_WECHAT_RE, r"\1：[微信号已隐藏]", cleaned)
    return cleaned, count


class CandidateSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(default="", max_length=120)
    headline: str = Field(default="", max_length=240)
    current_role: str = Field(default="", max_length=160)
    current_company: str = Field(default="", max_length=160)
    location: str = Field(default="", max_length=120)
    years_summary: str = Field(default="", max_length=120)
    target_role_suggestion: str = Field(default="", max_length=160)
    target_level_suggestion: str = Field(default="", max_length=80)
    summary: str = Field(default="", max_length=1500)
    skills: list[str] = Field(default_factory=list, max_length=40)
    languages: list[str] = Field(default_factory=list, max_length=12)


class EducationEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    school: str = Field(default="", max_length=180)
    degree: str = Field(default="", max_length=120)
    major: str = Field(default="", max_length=160)
    period: str = Field(default="", max_length=80)
    location: str = Field(default="", max_length=120)
    gpa_or_notes: str = Field(default="", max_length=200)


class ExperienceEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    company: str = Field(default="", max_length=180)
    role: str = Field(default="", max_length=160)
    period: str = Field(default="", max_length=80)
    location: str = Field(default="", max_length=120)
    employment_type: str = Field(default="", max_length=40)
    summary: str = Field(default="", max_length=1200)
    highlights: list[str] = Field(default_factory=list, max_length=10)
    stack: list[str] = Field(default_factory=list, max_length=20)
    related_project_names: list[str] = Field(default_factory=list, max_length=6)


class ResumeProjectDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=160)
    role: str = Field(default="", max_length=120)
    period: str = Field(default="", max_length=80)
    status_label: str = Field(default="", max_length=60)
    summary: str = Field(default="", max_length=1200)
    responsibilities: str = Field(default="", max_length=1200)
    outcomes: str = Field(default="", max_length=1000)
    stack: list[str] = Field(default_factory=list, max_length=20)
    key_highlights: list[str] = Field(default_factory=list, max_length=8)
    interview_probes: list[str] = Field(default_factory=list, max_length=8)
    related_experience_company: str = Field(default="", max_length=160)


class HonorEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(default="", max_length=180)
    year: str = Field(default="", max_length=40)
    issuer: str = Field(default="", max_length=160)


class ResumeParsedEnvelope(BaseModel):
    """Strict structured output schema for single-pass LLM resume decomposition."""

    model_config = ConfigDict(extra="forbid")

    candidate: CandidateSnapshot
    education: list[EducationEntry] = Field(default_factory=list, max_length=10)
    experiences: list[ExperienceEntry] = Field(default_factory=list, max_length=20)
    projects: list[ResumeProjectDraft] = Field(default_factory=list, max_length=15)
    honors: list[HonorEntry] = Field(default_factory=list, max_length=20)
    weaknesses: list[str] = Field(default_factory=list, max_length=8)


class ResumeCommitExperienceItem(ExperienceEntry):
    promote_to_project: bool = False
    target_project_id: int | None = None


class ResumeCommitProjectItem(ResumeProjectDraft):
    selected: bool = True
    action: Literal["create", "merge", "skip"] = "create"
    target_project_id: int | None = None


class ResumeCommitRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_filename: str = Field(default="resume", max_length=255)
    source_kind: str = Field(default="pdf", max_length=40)
    generation_mode: Literal["llm", "degraded_no_llm"] = "llm"
    model_id: str | None = Field(default=None, max_length=160)
    redacted_contacts: bool = True
    redacted_count: int = Field(default=0, ge=0, le=500)
    page_count: int = Field(default=1, ge=0, le=200)
    apply_target_focus: bool = False
    raw_excerpt: str = Field(default="", max_length=12000)
    candidate: CandidateSnapshot = Field(default_factory=CandidateSnapshot)
    education: list[EducationEntry] = Field(default_factory=list, max_length=10)
    experiences: list[ResumeCommitExperienceItem] = Field(default_factory=list, max_length=20)
    projects: list[ResumeCommitProjectItem] = Field(default_factory=list, max_length=15)
    honors: list[HonorEntry] = Field(default_factory=list, max_length=20)
    weaknesses: list[str] = Field(default_factory=list, max_length=8)


def render_resume_markdown(data: dict[str, Any]) -> str:
    """Render structured resume JSON into clean Markdown for RAG mirroring and inline reading."""
    cand = data.get("candidate") if isinstance(data.get("candidate"), dict) else {}
    name = str(cand.get("name") or "个人简历档案").strip()
    headline = str(cand.get("headline") or "").strip()
    role_bits = [str(cand.get("current_role") or "").strip(), str(cand.get("current_company") or "").strip()]
    role_line = " · ".join(x for x in role_bits if x)
    lines: list[str] = [f"# {name} 个人简历档案"]
    if headline or role_line:
        lines.append(" | ".join(x for x in (headline, role_line) if x))
    if cand.get("summary"):
        lines.append(f"## 个人简介\n{str(cand['summary']).strip()}")
    skills = [str(s).strip() for s in (cand.get("skills") or []) if str(s).strip()]
    if skills:
        lines.append("## 核心技能\n" + " · ".join(skills))
    langs = [str(s).strip() for s in (cand.get("languages") or []) if str(s).strip()]
    if langs:
        lines.append("语言能力：" + " · ".join(langs))

    edus = [e for e in (data.get("education") or []) if isinstance(e, dict)]
    if edus:
        edu_lines = ["## 教育背景"]
        for e in edus:
            head = " · ".join(x for x in (e.get("school"), e.get("degree"), e.get("major")) if x)
            tail = " | ".join(x for x in (e.get("period"), e.get("gpa_or_notes")) if x)
            if head:
                edu_lines.append(f"- **{head}**" + (f"（{tail}）" if tail else ""))
        lines.append("\n".join(edu_lines))

    exps = [e for e in (data.get("experiences") or []) if isinstance(e, dict)]
    if exps:
        exp_lines = ["## 工作与实习经历"]
        for e in exps:
            head = " · ".join(x for x in (e.get("period"), e.get("company"), e.get("role"), e.get("employment_type")) if x)
            if head:
                exp_lines.append(f"### {head}")
            if e.get("summary"):
                exp_lines.append(str(e["summary"]).strip())
            for h in (e.get("highlights") or []):
                if str(h).strip():
                    exp_lines.append(f"- {str(h).strip()}")
            st = [str(s).strip() for s in (e.get("stack") or []) if str(s).strip()]
            if st:
                exp_lines.append(f"技术栈：{' / '.join(st)}")
        lines.append("\n".join(exp_lines))

    projs = [p for p in (data.get("projects") or []) if isinstance(p, dict)]
    if projs:
        proj_lines = ["## 项目经历"]
        for p in projs:
            head = " · ".join(x for x in (p.get("name"), p.get("role"), p.get("status_label"), p.get("period")) if x)
            if head:
                proj_lines.append(f"### {head}")
            if p.get("summary"):
                proj_lines.append(str(p["summary"]).strip())
            if p.get("responsibilities"):
                proj_lines.append(f"- 核心职责：{str(p['responsibilities']).strip()}")
            if p.get("outcomes"):
                proj_lines.append(f"- 量化成果：{str(p['outcomes']).strip()}")
            for h in (p.get("key_highlights") or []):
                if str(h).strip():
                    proj_lines.append(f"- {str(h).strip()}")
            st = [str(s).strip() for s in (p.get("stack") or []) if str(s).strip()]
            if st:
                proj_lines.append(f"技术栈：{' / '.join(st)}")
        lines.append("\n".join(proj_lines))

    honors = [h for h in (data.get("honors") or []) if isinstance(h, dict) and h.get("title")]
    if honors:
        hon_lines = ["## 荣誉与奖项"]
        for h in honors:
            bits = " · ".join(str(x).strip() for x in (h.get("year"), h.get("title"), h.get("issuer")) if str(x or "").strip())
            hon_lines.append(f"- {bits}")
        lines.append("\n".join(hon_lines))

    weaknesses = [str(w).strip() for w in (data.get("weaknesses") or []) if str(w).strip()]
    if weaknesses:
        lines.append("## 面试待补强缺口\n" + "\n".join(f"- {w}" for w in weaknesses))

    raw_excerpt = str(data.get("raw_excerpt") or "").strip()
    if len(lines) <= 2 and raw_excerpt:
        lines.append("## 简历原文摘录\n" + raw_excerpt[:8000])

    return "\n\n".join(part for part in lines if part.strip()).strip()
