"""AI Live 单题严格 Schema + Rubric + 快照三重校验与 `Question` 实体构造器。"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from app.ai.harness.registry import get_harness_registry
from app.ai.packs import LoadedPack, load_pack_dir, resolve_packs_root
from app.domains.assessment.exams.normalizer import normalize_live_question_item
from app.domains.assessment.exams.schemas import (
    GeneratedExamQuestion,
    InterviewExamConfig,
    LiveExamQuestionSchema,
    QuestionFormat,
)
from app.domains.assessment.versions import BLANK_PLACEHOLDER_RE, question_snapshot
from app.models import Question, Skill
from app.models.question import SOURCE_GENERATED
from app.models.workspace_skill import WorkspaceSkill


@dataclass(frozen=True)
class LiveValidationOutcome:
    question: Question | None
    error_message: str | None = None
    error_fields: list[str] = field(default_factory=list)
    repairs_applied: list[str] = field(default_factory=list)


# Legacy seed Skill keys map to ai-engineering pack domains ONLY when pack_id == "ai-engineering".
_AI_LEGACY_SEED_SKILL_TO_PACK_DOMAIN: dict[str, str] = {
    "rag": "rag_retrieval",
    "agent": "agent_orchestration",
    "tools": "agent_orchestration",
    "memory": "memory_long_context",
    "eval": "eval_observability",
    "deploy": "eval_observability",
    "backend": "system_architecture",
    "code_implementation": "system_architecture",
    "reliability": "reliability_troubleshooting",
}


def _load_pack_by_id(pack_id: str, *, workspace_id: int | None = None) -> LoadedPack | None:
    """Resolve one LoadedPack strictly by pack_id (with workspace overlay when provided)."""
    if not pack_id:
        return None
    from app.ai.packs.overlay import resolve_effective_loaded_pack

    packs_reg = get_harness_registry().packs
    if not packs_reg.all():
        try:
            packs_reg.load_default_packs()
        except Exception:
            pass
    loaded = resolve_effective_loaded_pack(pack_id, workspace_id=workspace_id, registry=packs_reg) or packs_reg.get_loaded(pack_id)
    if loaded is not None:
        return loaded
    pack_dir = resolve_packs_root() / pack_id
    if pack_dir.is_dir():
        try:
            return load_pack_dir(pack_dir)
        except Exception:
            return None
    return None


def resolve_pack_skill_aliases(
    pack_id: str | None,
    skill_key: str,
    *,
    workspace_id: int | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Map a pack domain key (or legacy AI seed key) to candidate (keys_lower, names_lower) within pack_id."""
    clean_key = " ".join(str(skill_key or "").split()).strip().lower()
    if not clean_key:
        return (), ()

    norm_pack = (pack_id or "").strip().lower()
    candidate_keys: list[str] = [clean_key]
    pack_domain_keys: set[str] = {clean_key}

    if norm_pack == "ai-engineering":
        for legacy_k, dom_k in _AI_LEGACY_SEED_SKILL_TO_PACK_DOMAIN.items():
            if dom_k == clean_key:
                candidate_keys.append(legacy_k)
        mapped_dom = _AI_LEGACY_SEED_SKILL_TO_PACK_DOMAIN.get(clean_key)
        if mapped_dom:
            candidate_keys.append(mapped_dom)
            pack_domain_keys.add(mapped_dom)

    candidate_names: list[str] = []
    loaded = _load_pack_by_id(norm_pack, workspace_id=workspace_id)
    if loaded is not None:
        for dom in loaded.competencies.domains:
            dom_keys = {str(k).strip().lower() for k in (dom.key, dom.id) if k and str(k).strip()}
            if dom_keys & pack_domain_keys:
                candidate_keys.extend(sorted(dom_keys))
                for nm in (dom.name, dom.name_zh, dom.name_en):
                    clean_nm = " ".join(str(nm or "").split()).strip().lower()
                    if clean_nm:
                        candidate_names.append(clean_nm)

    return tuple(dict.fromkeys(candidate_keys)), tuple(dict.fromkeys(candidate_names))


def _resolve_live_skill(skills: list[WorkspaceSkill], topic: str) -> Skill | None:
    """Only attribute a timed paper to one unambiguous workspace skill."""
    clean = topic.strip().casefold()
    if not clean:
        return None
    exact = [row for row in skills if clean in (row.key.casefold(), row.name.casefold())]
    if exact:
        return exact[0].skill if len(exact) == 1 else None
    matches = [row for row in skills if clean in row.name.casefold()]
    return matches[0].skill if len(clean) >= 2 and len(matches) == 1 else None


def resolve_live_skill_for_pack(
    skills: list[WorkspaceSkill],
    *,
    pack_id: str | None,
    skill_key: str | None = None,
    topic: str = "",
    workspace_id: int | None = None,
) -> Skill | None:
    """Resolve one workspace Skill via pack domain aliases before falling back to topic matching."""
    clean_key = " ".join(str(skill_key or "").split()).strip()
    if clean_key:
        candidate_keys, candidate_names = resolve_pack_skill_aliases(pack_id, clean_key, workspace_id=workspace_id)
        for ck in candidate_keys:
            matched = [
                row for row in skills
                if str(getattr(row, "key", "") or "").strip().lower() == ck
                or str(getattr(getattr(row, "skill", None), "key", "") or "").strip().lower() == ck
            ]
            if len(matched) == 1:
                return matched[0].skill
        for cn in candidate_names:
            matched = [
                row for row in skills
                if " ".join(str(getattr(row, "name", "") or "").split()).lower() == cn
                or " ".join(str(getattr(getattr(row, "skill", None), "name", "") or "").split()).lower() == cn
            ]
            if len(matched) == 1:
                return matched[0].skill
    return _resolve_live_skill(skills, topic)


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
    live_generation: bool = False,
) -> LiveValidationOutcome:
    """Normalize and validate a single AI-generated item with structured field diagnostics."""
    repairs: list[str] = []
    try:
        schema = GeneratedExamQuestion if live_generation else LiveExamQuestionSchema
        if not isinstance(raw_item, LiveExamQuestionSchema):
            raw_item, repairs = normalize_live_question_item(raw_item, expected_formats=expected_formats)
        item = schema.model_validate(raw_item)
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
