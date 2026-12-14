"""AI Live 出卷原始 JSON 单题结构容错清洗与归一化器。"""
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

from app.domains.assessment.exams.schemas import (
    QuestionFormat,
    CANONICAL_FORMATS,
    _FORMAT_ALIASES,
    _KNOWN_BLANK_SPEC_KEYS,
    _KNOWN_LIVE_QUESTION_KEYS,
    _KNOWN_RUBRIC_POINT_KEYS,
    _coerce_option_index,
)

def normalize_live_question_item(
    raw_item: Mapping[str, Any],
    *,
    expected_formats: list[QuestionFormat] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Deterministically normalize harmless LLM formatting variance before strict schema validation.

    Never relaxes core grading correctness (option count, answer index bounds, fill_blank slot
    consistency, or open/code rubric requirements). Returns (normalized_dict, repairs_applied).
    """
    repairs: list[str] = []
    data: dict[str, Any] = dict(raw_item)

    # 1. Alias `format`
    if not data.get("format"):
        for alias in ("question_type", "qtype", "type", "question_format"):
            if data.get(alias):
                data["format"] = data[alias]
                repairs.append(f"alias:{alias}->format")
                break
        else:
            if expected_formats and len(expected_formats) == 1:
                data["format"] = expected_formats[0]
                repairs.append("infer:single_expected_format")
    if isinstance(data.get("format"), str):
        raw_fmt = data["format"].strip().lower().replace("-", "_").replace(" ", "_")
        mapped_fmt = _FORMAT_ALIASES.get(raw_fmt)
        if mapped_fmt and mapped_fmt != data["format"]:
            data["format"] = mapped_fmt
            repairs.append(f"alias:format:{raw_fmt}->{mapped_fmt}")

    # 2. Alias `title`
    if not data.get("title"):
        for alias in ("question", "stem", "prompt", "question_text", "content"):
            if isinstance(data.get(alias), str) and data[alias].strip():
                data["title"] = data[alias]
                repairs.append(f"alias:{alias}->title")
                break

    # 3. Alias `code_snippet`
    if data.get("code_snippet") is None:
        for alias in ("code", "snippet", "code_block", "case_context", "case_exhibit", "background_data"):
            if isinstance(data.get(alias), str) and data[alias].strip():
                data["code_snippet"] = data[alias]
                repairs.append(f"alias:{alias}->code_snippet")
                break

    # 4. Difficulty coercion
    raw_diff = data.get("difficulty")
    if isinstance(raw_diff, str) and raw_diff.strip().isdigit():
        data["difficulty"] = max(1, min(5, int(raw_diff.strip())))
        repairs.append("coerce:difficulty")
    elif raw_diff is None or isinstance(raw_diff, bool) or not isinstance(raw_diff, int):
        if raw_diff is not None:
            repairs.append("coerce:difficulty_default")
        data["difficulty"] = 3
    elif not (1 <= raw_diff <= 5):
        data["difficulty"] = max(1, min(5, raw_diff))
        repairs.append("clamp:difficulty")

    # 5. Alias & clean `options`
    if data.get("options") is None:
        for alias in ("choices", "option_list", "candidates"):
            if data.get(alias) is not None:
                data["options"] = data[alias]
                repairs.append(f"alias:{alias}->options")
                break
    raw_opts = data.get("options")
    clean_opts: list[str] | None = None
    if isinstance(raw_opts, list):
        clean_opts = [str(o).strip() for o in raw_opts if o is not None and str(o).strip()]
        if clean_opts != raw_opts:
            repairs.append("clean:options")
        data["options"] = clean_opts if clean_opts else None
    elif isinstance(raw_opts, dict):
        # e.g., {"A": "...", "B": "..."}
        ordered_vals = [str(v).strip() for _, v in sorted(raw_opts.items(), key=lambda kv: str(kv[0])) if str(v).strip()]
        if ordered_vals:
            clean_opts = ordered_vals
            data["options"] = ordered_vals
            repairs.append("coerce:options_dict_to_list")

    # 6. answer_index / answer_indices coercion
    fmt = data.get("format")
    if data.get("answer_index") is None and fmt in ("single_choice", "spot_bug"):
        for alias in ("answer", "correct_answer", "correct_index", "correct_option"):
            if data.get(alias) is not None:
                coerced = _coerce_option_index(data[alias], clean_opts)
                if coerced is not None:
                    data["answer_index"] = coerced
                    repairs.append(f"alias:{alias}->answer_index")
                    break
    elif data.get("answer_index") is not None and not isinstance(data["answer_index"], int):
        coerced = _coerce_option_index(data["answer_index"], clean_opts)
        if coerced is not None:
            data["answer_index"] = coerced
            repairs.append("coerce:answer_index")

    if fmt == "multi_choice":
        raw_indices = data.get("answer_indices")
        if raw_indices is None:
            for alias in ("answers", "correct_answers", "correct_indices", "answer"):
                if data.get(alias) is not None:
                    raw_indices = data[alias]
                    repairs.append(f"alias:{alias}->answer_indices")
                    break
        if isinstance(raw_indices, str):
            parts = [p.strip() for p in re.split(r"[,，;\s]+", raw_indices) if p.strip()]
            coerced_list = [c for p in parts if (c := _coerce_option_index(p, clean_opts)) is not None]
            if coerced_list:
                data["answer_indices"] = sorted(set(coerced_list))
                repairs.append("coerce:answer_indices_str")
        elif isinstance(raw_indices, list):
            coerced_list = []
            changed = False
            for item_idx in raw_indices:
                c = _coerce_option_index(item_idx, clean_opts)
                if c is not None:
                    if type(item_idx) is not int or item_idx != c:
                        changed = True
                    coerced_list.append(c)
            if coerced_list:
                dedup = sorted(set(coerced_list))
                if changed or dedup != raw_indices:
                    repairs.append("coerce:answer_indices")
                data["answer_indices"] = dedup

    # 7. fill_blank normalization (spaced placeholders & 1-based -> 0-based shift)
    if fmt == "fill_blank":
        raw_blanks = data.get("blanks")
        if isinstance(raw_blanks, list):
            norm_blanks = []
            for b_idx, b in enumerate(raw_blanks):
                if isinstance(b, str) and b.strip():
                    norm_blanks.append({
                        "label": f"空位 {b_idx + 1}",
                        "accepted_keywords": [b.strip()],
                        "semantic_hint": "",
                    })
                    repairs.append("coerce:blank_str_to_obj")
                elif isinstance(b, list):
                    kws = [str(x).strip() for x in b if x is not None and str(x).strip()]
                    if kws:
                        norm_blanks.append({
                            "label": f"空位 {b_idx + 1}",
                            "accepted_keywords": kws,
                            "semantic_hint": "",
                        })
                        repairs.append("coerce:blank_list_to_obj")
                elif isinstance(b, Mapping):
                    bd = dict(b)
                    if not bd.get("accepted_keywords"):
                        for alias in ("keywords", "answers", "accepted_answers", "answer"):
                            v = bd.get(alias)
                            if isinstance(v, list) and v:
                                bd["accepted_keywords"] = [str(x).strip() for x in v if str(x).strip()]
                                repairs.append(f"alias:blank.{alias}->accepted_keywords")
                                break
                            if isinstance(v, str) and v.strip():
                                bd["accepted_keywords"] = [v.strip()]
                                repairs.append(f"alias:blank.{alias}->accepted_keywords")
                                break
                    if not bd.get("label"):
                        bd["label"] = f"空位 {b_idx + 1}"
                        repairs.append("fill_default:blank.label")
                    extra_b = [k for k in bd.keys() if k not in _KNOWN_BLANK_SPEC_KEYS]
                    for ek in extra_b:
                        bd.pop(ek, None)
                        repairs.append(f"strip_extra:blank.{ek}")
                    norm_blanks.append(bd)
            data["blanks"] = norm_blanks

        title_str = data.get("title")
        blanks_list = data.get("blanks")
        if isinstance(title_str, str) and isinstance(blanks_list, list) and blanks_list:
            found_indices = sorted({int(m.group(1)) for m in BLANK_PLACEHOLDER_RE.finditer(title_str)})
            expected_1based = list(range(1, len(blanks_list) + 1))
            if found_indices == expected_1based:
                data["title"] = BLANK_PLACEHOLDER_RE.sub(
                    lambda m: f"{{{{blank_{int(m.group(1)) - 1}}}}}",
                    title_str,
                )
                repairs.append("shift:fill_blank_1based")
            elif found_indices == list(range(len(blanks_list))):
                compact_title = BLANK_PLACEHOLDER_RE.sub(
                    lambda m: f"{{{{blank_{int(m.group(1))}}}}}",
                    title_str,
                )
                if compact_title != title_str:
                    data["title"] = compact_title
                    repairs.append("clean:fill_blank_spaces")

    # 8. Alias `reference_answer`
    if not isinstance(data.get("reference_answer"), str) or len(data["reference_answer"].strip()) < 4:
        for alias in ("explanation", "analysis", "answer_explanation", "solution", "canonical_answer", "rationale"):
            cand = data.get(alias)
            if isinstance(cand, str) and len(cand.strip()) >= 4:
                data["reference_answer"] = cand.strip()
                repairs.append(f"alias:{alias}->reference_answer")
                break

    # 9. Alias & normalize `rubric_points`
    if not data.get("rubric_points"):
        for alias in ("rubric", "scoring_points", "grading_points", "key_points", "points"):
            val = data.get(alias)
            if isinstance(val, list) and val:
                data["rubric_points"] = val
                repairs.append(f"alias:{alias}->rubric_points")
                break
            if isinstance(val, Mapping) and isinstance(val.get("points"), list) and val["points"]:
                data["rubric_points"] = val["points"]
                repairs.append(f"alias:{alias}.points->rubric_points")
                break
    raw_rp = data.get("rubric_points")
    if isinstance(raw_rp, list):
        norm_rp = []
        for p in raw_rp[:8]:
            if isinstance(p, str) and p.strip():
                s = p.strip()
                norm_rp.append({"title": s[:160], "detail": s[:400], "keywords": []})
                repairs.append("coerce:rubric_point_str")
            elif isinstance(p, Mapping):
                pd = dict(p)
                if not pd.get("title"):
                    for alias in ("point", "name", "criterion", "label", "detail"):
                        if isinstance(pd.get(alias), str) and pd[alias].strip():
                            pd["title"] = pd[alias].strip()[:160]
                            repairs.append(f"alias:rubric_point.{alias}->title")
                            break
                if isinstance(pd.get("keywords"), str):
                    pd["keywords"] = [k.strip() for k in re.split(r"[,，;]+", pd["keywords"]) if k.strip()][:10]
                    repairs.append("coerce:rubric_point.keywords_str")
                elif pd.get("keywords") is None:
                    pd["keywords"] = []
                if pd.get("detail") is None:
                    pd["detail"] = ""
                for ek in [k for k in pd.keys() if k not in _KNOWN_RUBRIC_POINT_KEYS]:
                    pd.pop(ek, None)
                    repairs.append(f"strip_extra:rubric_point.{ek}")
                norm_rp.append(pd)
        data["rubric_points"] = norm_rp

    # 10. Nullify format-irrelevant fields to keep schema clean
    if fmt == "single_choice":
        data["answer_indices"] = None
        data["blanks"] = None
    elif fmt == "multi_choice":
        data["answer_index"] = None
        data["blanks"] = None
    elif fmt == "fill_blank":
        data["options"] = None
        data["answer_index"] = None
        data["answer_indices"] = None
    elif fmt == "spot_bug":
        data["answer_indices"] = None
        data["blanks"] = None
    elif fmt in ("open", "code", "case_proposal"):
        data["options"] = None
        data["answer_index"] = None
        data["answer_indices"] = None
        data["blanks"] = None

    # 11. Objective-question non-core defaults (ONLY if core answer is already valid!)
    opts_list = data.get("options") if isinstance(data.get("options"), list) else None
    if fmt in ("single_choice", "spot_bug") and opts_list and len(opts_list) >= 2:
        ai = data.get("answer_index")
        if type(ai) is int and 0 <= ai < len(opts_list):
            if not isinstance(data.get("reference_answer"), str) or len(data["reference_answer"].strip()) < 4:
                data["reference_answer"] = f"正确选项 {chr(65 + ai)}：{opts_list[ai]}"[:4000]
                repairs.append("fill_default:objective_reference_answer")
            if not data.get("rubric_points"):
                data["rubric_points"] = [{
                    "title": "正确选项判定",
                    "detail": f"正确答案为选项 {chr(65 + ai)}：{opts_list[ai]}"[:400],
                    "keywords": [],
                }]
                repairs.append("fill_default:objective_rubric")
    elif fmt == "multi_choice" and opts_list and len(opts_list) >= 2:
        ais = data.get("answer_indices")
        if isinstance(ais, list) and ais and all(type(i) is int and 0 <= i < len(opts_list) for i in ais):
            letters = "、".join(chr(65 + i) for i in sorted(set(ais)))
            if not isinstance(data.get("reference_answer"), str) or len(data["reference_answer"].strip()) < 4:
                data["reference_answer"] = f"正确选项集合：{letters}"
                repairs.append("fill_default:objective_reference_answer")
            if not data.get("rubric_points"):
                data["rubric_points"] = [{
                    "title": "多选正确集合",
                    "detail": f"正确答案为选项 {letters}",
                    "keywords": [],
                }]
                repairs.append("fill_default:objective_rubric")
    elif fmt == "fill_blank":
        blanks_val = data.get("blanks")
        if isinstance(blanks_val, list) and blanks_val and all(
            isinstance(b, Mapping) and isinstance(b.get("accepted_keywords"), list) and b["accepted_keywords"]
            for b in blanks_val
        ):
            summary_kws = [str(b["accepted_keywords"][0]) for b in blanks_val]
            if not isinstance(data.get("reference_answer"), str) or len(data["reference_answer"].strip()) < 4:
                data["reference_answer"] = "参考填空：" + " / ".join(summary_kws)
                repairs.append("fill_default:objective_reference_answer")
            if not data.get("rubric_points"):
                data["rubric_points"] = [
                    {
                        "title": f"{b.get('label') or f'空位 {i + 1}'} 准确填答"[:160],
                        "detail": "可接受关键词：" + "、".join(str(k) for k in b["accepted_keywords"][:5]),
                        "keywords": [str(k) for k in b["accepted_keywords"][:5]],
                    }
                    for i, b in enumerate(blanks_val[:6])
                ]
                repairs.append("fill_default:objective_rubric")

    if data.get("advice") is None:
        data["advice"] = ""

    # 12. Strip unknown extra top-level keys (preserves strict extra="forbid" on LiveExamQuestionSchema)
    for extra_key in [k for k in data.keys() if k not in _KNOWN_LIVE_QUESTION_KEYS]:
        data.pop(extra_key, None)
        repairs.append(f"strip_extra:{extra_key}")

    return data, repairs

