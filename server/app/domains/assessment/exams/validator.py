"""AI Live 单题严格 Schema + Rubric + 快照三重校验与 `Question` 实体构造器。"""
from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import Text, cast, func, or_, select

from app.platform.i18n.generation import with_output_language
from app.platform.i18n.core import request_language
from app.models import Exam, ExamQuestion, ImportSession, Question, Skill
from app.models.question import SOURCE_GENERATED
from app.domains.assessment.versions import BLANK_PLACEHOLDER_RE, question_snapshot
from app.domains.bank.practice import bank_list_question_clause, is_private_library_question
from app.domains.bank.experienced_pack import owned_question_clause
from app.domains.learning.exposure import exposed_families
from app.ai.llm.adapter import adapter as llm_adapter
from app.ai.llm.adapter import prompt_messages
from app.ai.llm.billing import BillingScope

from app.domains.assessment.exams.normalizer import normalize_live_question_item
from app.domains.assessment.exams.schemas import (
    QuestionFormat,
    CASE_PROPOSAL_TAGS,
    CODE_TAGS,
    InterviewExamConfig,
    LiveExamQuestionSchema,
)

@dataclass(frozen=True)
class LiveValidationOutcome:
    question: Question | None
    error_message: str | None = None
    error_fields: list[str] = field(default_factory=list)
    repairs_applied: list[str] = field(default_factory=list)


async def _resolve_live_skill(session, topic: str) -> Skill | None:
    clean = topic.strip()
    if clean:
        matched = await session.scalar(
            select(Skill).where(
                or_(
                    Skill.key == clean.lower(),
                    Skill.name.icontains(clean, autoescape=True),
                    Skill.key.icontains(clean.lower(), autoescape=True),
                )
            ).order_by(Skill.id).limit(1)
        )
        if matched is not None:
            return matched
    return await session.scalar(select(Skill).order_by(Skill.id).limit(1))


def _build_question_from_live_item(
    item: LiveExamQuestionSchema,
    *,
    workspace_id: int,
    skill: Skill | None,
    config: InterviewExamConfig,
    model_name: str | None,
) -> Question:
    fmt = item.format
    pts = [
        {"title": p.title.strip(), "detail": (p.detail or p.title).strip(), "keywords": [k.strip() for k in p.keywords if k.strip()]}
        for p in item.rubric_points
    ]
    rubric: dict = {"max_points": 5.0, "points": pts, "advice": item.advice.strip()}
    qtype: str = fmt
    options = item.options
    tags: list[str] = ["ai_live", fmt]

    if fmt == "single_choice":
        qtype = "mcq"
        if not options or len(options) < 2 or item.answer_index is None or not (0 <= item.answer_index < len(options)):
            raise ValueError("single_choice requires >=2 options and a valid answer_index")
        rubric["answer_index"] = item.answer_index
    elif fmt == "multi_choice":
        if (
            not options
            or len(options) < 2
            or not item.answer_indices
            or any(not (0 <= i < len(options)) for i in item.answer_indices)
        ):
            raise ValueError("multi_choice requires >=2 options and non-empty valid answer_indices")
        rubric["answer_indices"] = sorted(set(item.answer_indices))
    elif fmt == "fill_blank":
        if not item.blanks:
            raise ValueError("fill_blank requires non-empty blanks")
        found = sorted({int(m.group(1)) for m in BLANK_PLACEHOLDER_RE.finditer(item.title)})
        expected = list(range(len(item.blanks)))
        if found != expected:
            raise ValueError(f"fill_blank placeholders {found} must match blanks indices {expected}")
        rubric["blanks"] = [
            {
                "index": idx,
                "label": b.label.strip(),
                "accepted_keywords": [k.strip() for k in b.accepted_keywords if k.strip()],
                "semantic_hint": b.semantic_hint.strip(),
            }
            for idx, b in enumerate(item.blanks)
        ]
        options = None
    elif fmt == "spot_bug":
        if options is not None:
            cleaned_opts = [str(o).strip() for o in options if isinstance(o, str) and str(o).strip()]
            if len(cleaned_opts) != len(options) or len(cleaned_opts) < 2:
                raise ValueError("spot_bug options must contain >=2 non-empty strings")
            if item.answer_index is None or not (0 <= item.answer_index < len(cleaned_opts)):
                raise ValueError("spot_bug with options requires a valid answer_index")
            options = cleaned_opts
            rubric["answer_index"] = item.answer_index
        elif not any(p.get("keywords") for p in pts):
            raise ValueError("text-only spot_bug requires non-empty rubric keywords")
    elif fmt == "code":
        qtype = "code"
        tags.append("code")
        options = None
    elif fmt == "case_proposal":
        qtype = "case_proposal"
        tags.append("case_proposal")
        options = None
    else:
        qtype = "open"
        options = None

    topic_code = re.sub(r"[^a-zA-Z0-9_-]+", "-", (config.topic or (skill.key if skill else "ai-engineering")).strip().lower()).strip("-")[:60] or "ai-engineering"
    gen_meta = {
        "source": "ai_live",
        "assessment_use": "OFFICIAL" if config.mode == "test" else "PRACTICE_ONLY",
        "topic": config.topic.strip(),
        "model": model_name,
        "format": fmt,
    }
    if item.code_snippet and item.code_snippet.strip():
        gen_meta["code_snippet"] = item.code_snippet.strip()
    if item.code_language and item.code_language.strip():
        gen_meta["code_language"] = item.code_language.strip().lower()[:32]
    if item.starter_code and item.starter_code.strip():
        gen_meta["starter_code"] = item.starter_code.strip()

    escaped_ref = html.escape(item.reference_answer.strip()).replace("\n", "<br>")
    q = Question(
        short_code=f"AI-{uuid4().hex[:10].upper()}",
        workspace_id=workspace_id,
        title=item.title.strip(),
        qtype=qtype,
        topic=topic_code,
        skill_id=skill.id if skill else None,
        difficulty=config.difficulty or item.difficulty,
        options=options,
        answer_html=f"<p>{escaped_ref}</p>",
        rubric=rubric,
        source_type=SOURCE_GENERATED,
        tags=tags,
        generation_meta=gen_meta,
    )
    q.skill = skill
    return q


def validate_and_build_live_question_detailed(
    raw_item: dict | LiveExamQuestionSchema,
    *,
    workspace_id: int,
    skill: Skill | None,
    config: InterviewExamConfig,
    model_name: str | None,
    expected_formats: list[QuestionFormat] | None = None,
) -> LiveValidationOutcome:
    """Normalize and validate a single AI-generated item with structured field diagnostics."""
    repairs: list[str] = []
    try:
        if isinstance(raw_item, LiveExamQuestionSchema):
            item = raw_item
        else:
            normalized, repairs = normalize_live_question_item(raw_item, expected_formats=expected_formats)
            item = LiveExamQuestionSchema.model_validate(normalized)
        q = _build_question_from_live_item(
            item,
            workspace_id=workspace_id,
            skill=skill,
            config=config,
            model_name=model_name,
        )
        q.id = 0
        question_snapshot(q)
        q.id = None  # type: ignore[assignment]
        return LiveValidationOutcome(question=q, repairs_applied=repairs)
    except ValidationError as exc:
        fields: list[str] = []
        parts: list[str] = []
        for err in exc.errors()[:10]:
            loc = ".".join(str(p) for p in err.get("loc", ())) or "item"
            etype = str(err.get("type") or "invalid")
            fields.append(f"{loc}:{etype}")
            parts.append(f"{loc}: {err.get('msg')}")
        return LiveValidationOutcome(
            question=None,
            error_message="; ".join(parts)[:1000],
            error_fields=fields,
            repairs_applied=repairs,
        )
    except Exception as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        detail_str = str(detail)[:1000]
        err_tag = "rubric_validation"
        if "fill_blank placeholders" in detail_str:
            err_tag = "fill_blank:placeholder_mismatch"
        elif "single_choice" in detail_str:
            err_tag = "single_choice:options_or_answer"
        elif "multi_choice" in detail_str:
            err_tag = "multi_choice:options_or_answers"
        elif "spot_bug" in detail_str:
            err_tag = "spot_bug:options_or_keywords"
        return LiveValidationOutcome(
            question=None,
            error_message=detail_str,
            error_fields=[err_tag],
            repairs_applied=repairs,
        )


def validate_and_build_live_question(
    raw_item: dict | LiveExamQuestionSchema,
    *,
    workspace_id: int,
    skill: Skill | None,
    config: InterviewExamConfig,
    model_name: str | None,
) -> tuple[Question | None, str | None]:
    """Validate a single AI-generated item against LiveExamQuestionSchema, Rubric, and snapshot rules."""
    outcome = validate_and_build_live_question_detailed(
        raw_item,
        workspace_id=workspace_id,
        skill=skill,
        config=config,
        model_name=model_name,
    )
    return outcome.question, outcome.error_message

