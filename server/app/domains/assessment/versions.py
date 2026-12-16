"""Freeze question meaning at exam creation and append immutable answer revisions."""
import hashlib
import json
import math
import re
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import select

from app.platform.i18n.core import message as localized_message
from app.models import AnswerRevision, ExamAnswer

BLANK_PLACEHOLDER_RE = re.compile(r"\{\{\s*blank_(\d+)\s*\}\}")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def mcq_rubric(raw, options):
    from app.ai.eval.rubric_contract import AssessmentJudgeError

    raw = deepcopy(raw or {})
    index = raw.get("answer_index")
    maximum = raw.get("max_points", 5)
    if (
        not isinstance(options, list)
        or len(options) < 2
        or len(options) > 50
        or type(index) is not int
        or not 0 <= index < len(options)
        or type(maximum) not in (int, float)
        or not math.isfinite(maximum)
        or not 0 < maximum <= 1000
    ):
        raise AssessmentJudgeError("INVALID_RUBRIC", "选择题的正确选项或满分不合法，需要复核评分标准")
    value = {**raw, "answer_index": index, "max_points": float(maximum), "rule_schema_version": "mcq-v1"}
    prior = value.pop("rubric_version", None)
    value["rubric_version"] = "mcq-v1:" + digest(value)[:32]
    if prior is not None and prior != value["rubric_version"]:
        raise AssessmentJudgeError("INVALID_RUBRIC", "选择题评分标准与冻结版本不一致")
    return value


def multi_choice_rubric(raw, options):
    from app.ai.eval.rubric_contract import AssessmentJudgeError

    raw = deepcopy(raw or {})
    indices = raw.get("answer_indices")
    maximum = raw.get("max_points", 5)
    if (
        not isinstance(options, list)
        or len(options) < 2
        or len(options) > 50
        or not isinstance(indices, list)
        or len(indices) == 0
        or any(type(i) is not int or not 0 <= i < len(options) for i in indices)
        or type(maximum) not in (int, float)
        or not math.isfinite(maximum)
        or not 0 < maximum <= 1000
    ):
        raise AssessmentJudgeError("INVALID_RUBRIC", "多选题的正确选项集合或满分不合法，需要复核评分标准")
    normalized = sorted(set(indices))
    value = {
        **raw,
        "answer_indices": normalized,
        "max_points": float(maximum),
        "rule_schema_version": "multi_choice-v1",
    }
    prior = value.pop("rubric_version", None)
    value["rubric_version"] = "multi_choice-v1:" + digest(value)[:32]
    if prior is not None and prior != value["rubric_version"]:
        raise AssessmentJudgeError("INVALID_RUBRIC", "多选题评分标准与冻结版本不一致")
    return value


def fill_blank_rubric(raw, title):
    from app.ai.eval.rubric_contract import AssessmentJudgeError

    raw = deepcopy(raw or {})
    blanks = raw.get("blanks")
    maximum = raw.get("max_points", 5)
    placeholders = [int(m.group(1)) for m in BLANK_PLACEHOLDER_RE.finditer(title or "")]
    if (
        not isinstance(blanks, list)
        or len(blanks) == 0
        or len(blanks) > 12
        or type(maximum) not in (int, float)
        or not math.isfinite(maximum)
        or not 0 < maximum <= 1000
    ):
        raise AssessmentJudgeError("INVALID_RUBRIC", "填空题的槽位或满分不合法，需要复核评分标准")
    if placeholders and sorted(set(placeholders)) != list(range(len(blanks))):
        raise AssessmentJudgeError("INVALID_RUBRIC", "填空题题干占位符必须从 blank_0 连续递增并与标准答案槽位一致")
    normalized_blanks = []
    for idx, item in enumerate(blanks):
        if not isinstance(item, dict):
            raise AssessmentJudgeError("INVALID_RUBRIC", "填空题标准答案条目格式不合法")
        accepted = [
            str(k).strip()
            for k in (item.get("accepted_keywords") or [])
            if isinstance(k, str) and k.strip()
        ]
        if not accepted:
            raise AssessmentJudgeError("INVALID_RUBRIC", f"第 {idx + 1} 个填空缺少可接受关键词")
        normalized_blanks.append({
            "index": idx,
            "label": str(item.get("label") or f"空位 {idx + 1}").strip()[:80],
            "accepted_keywords": accepted,
            "semantic_hint": str(item.get("semantic_hint") or "").strip()[:300],
        })
    value = {
        **raw,
        "blanks": normalized_blanks,
        "max_points": float(maximum),
        "rule_schema_version": "fill_blank-v1",
    }
    prior = value.pop("rubric_version", None)
    value["rubric_version"] = "fill_blank-v1:" + digest(value)[:32]
    if prior is not None and prior != value["rubric_version"]:
        raise AssessmentJudgeError("INVALID_RUBRIC", "填空题评分标准与冻结版本不一致")
    return value


def spot_bug_rubric(raw, options):
    from app.ai.eval.rubric_contract import AssessmentJudgeError

    raw = deepcopy(raw or {})
    maximum = raw.get("max_points", 5)
    if type(maximum) not in (int, float) or not math.isfinite(maximum) or not 0 < maximum <= 1000:
        raise AssessmentJudgeError("INVALID_RUBRIC", "排错题满分不合法")
    answer_index = raw.get("answer_index")
    if options is not None:
        if (
            not isinstance(options, list)
            or len(options) < 2
            or len(options) > 50
            or any(not isinstance(o, str) or not o.strip() for o in options)
        ):
            raise AssessmentJudgeError("INVALID_RUBRIC", "排错题选项格式不合法，至少需要 2 个非空选项")
        if type(answer_index) is not int or not 0 <= answer_index < len(options):
            raise AssessmentJudgeError("INVALID_RUBRIC", "排错题的正确选项索引不合法")
    else:
        answer_index = None
        points = raw.get("points") or []
        keywords = [k for k in (raw.get("keywords") or []) if isinstance(k, str) and k.strip()]
        has_point_kws = any(
            isinstance(p, dict) and any(isinstance(k, str) and k.strip() for k in (p.get("keywords") or []))
            for p in points
        )
        if not has_point_kws and not keywords:
            raise AssessmentJudgeError("INVALID_RUBRIC", "无选项排错题必须包含非空判分关键词")
    value = {
        **raw,
        "answer_index": answer_index,
        "max_points": float(maximum),
        "rule_schema_version": "spot_bug-v1",
    }
    prior = value.pop("rubric_version", None)
    value["rubric_version"] = "spot_bug-v1:" + digest(value)[:32]
    if prior is not None and prior != value["rubric_version"]:
        raise AssessmentJudgeError("INVALID_RUBRIC", "排错题评分标准与冻结版本不一致")
    return value


def question_snapshot(q, standard=None, *, private_library_practice=False):
    from app.ai.eval.rubric_contract import AssessmentJudgeError, compile_rubric

    gen_meta = q.generation_meta or {}
    material = {
        "question_id": q.id,
        "canonical_question_id": q.canonical_question_id or q.id,
        "short_code": q.short_code,
        "title": q.title,
        "qtype": q.qtype,
        "options": deepcopy(q.options),
        "skill_id": q.skill_id,
        "skill_key": q.skill.key if q.skill else None,
        "skill_name": q.skill.name if q.skill else None,
        "difficulty": q.difficulty,
        "answer_html": q.answer_html,
        "role_level": q.level or "目标层级尚未确认",
        "job_standard": deepcopy(standard or {}),
        "project_provenance": deepcopy({
            "generation_id": gen_meta.get("task_id"),
            "issue_targets": (gen_meta.get("input_snapshot") or {}).get("project_issue_targets", []),
            "fact_refs": (gen_meta.get("item") or {}).get("fact_refs", []),
        }),
    }
    if gen_meta.get("code_snippet"):
        material["code_snippet"] = str(gen_meta["code_snippet"])
    if gen_meta.get("code_language"):
        material["code_language"] = str(gen_meta["code_language"])
    if gen_meta.get("starter_code"):
        material["starter_code"] = str(gen_meta["starter_code"])
    raw_test_cases = gen_meta.get("test_cases")
    if isinstance(raw_test_cases, list) and raw_test_cases:
        bounded_cases = [
            deepcopy(tc.model_dump() if hasattr(tc, "model_dump") else tc)
            for tc in raw_test_cases[:20]
            if isinstance(tc, dict) or hasattr(tc, "model_dump")
        ]
        if bounded_cases:
            material["test_cases"] = bounded_cases
    if gen_meta.get("source") == "ai_live":
        material["ai_live"] = True
        material["ai_live_model"] = gen_meta.get("model")

    raw = deepcopy(q.rubric or {})
    if private_library_practice and q.qtype in ("open", "code", "case_proposal") and not raw:
        raw = {"points": [{"title": "作答与论证", "detail": "直接回答本题，并解释关键理由或可验证的做法。"}]}
    if raw.get("review_required"):
        raise HTTPException(409, localized_message("errors.the_question_or_skill_mapping_has_changed_review_the"))
    try:
        if q.qtype in ("open", "code", "case_proposal"):
            material["rubric"] = compile_rubric(
                raw,
                question_id=q.id,
                title=q.title,
                skill_ids=[q.skill_id] if q.skill_id else [],
                role_level=material["role_level"],
                reference_answer=q.answer_html,
            )
        elif q.qtype in ("mcq", "single_choice"):
            material["rubric"] = mcq_rubric(raw, q.options)
        elif q.qtype == "multi_choice":
            material["rubric"] = multi_choice_rubric(raw, q.options)
        elif q.qtype == "fill_blank":
            material["rubric"] = fill_blank_rubric(raw, q.title)
        elif q.qtype == "spot_bug":
            material["rubric"] = spot_bug_rubric(raw, q.options)
        else:
            material["rubric"] = raw
    except AssessmentJudgeError as exc:
        raise HTTPException(409, {"code": "RUBRIC_REVIEW_REQUIRED", "message": str(exc)}) from None
    material["question_version"] = digest(material)
    return material


def answer_payload(answer):
    base = {key: getattr(answer, key, None) for key in ("choice_index", "text_answer", "transcript")}
    structured = getattr(answer, "structured_answer", None)
    if structured is not None:
        base["structured_answer"] = deepcopy(structured)
    return base


async def ensure_revision(session, eq):
    if eq.answer is None:
        eq.answer = ExamAnswer(exam_question_id=eq.id, revision=0)
        session.add(eq.answer)
        await session.flush()
    answer = eq.answer
    row = await session.scalar(
        select(AnswerRevision).where(
            AnswerRevision.exam_question_id == eq.id,
            AnswerRevision.revision == answer.revision,
        )
    )
    payload = answer_payload(answer)
    if row is None:
        row = AnswerRevision(
            exam_question_id=eq.id,
            revision=answer.revision,
            payload=payload,
            content_hash=digest(payload),
        )
        session.add(row)
        await session.flush()
    elif row.content_hash != digest(payload):
        raise HTTPException(409, localized_message("errors.the_submission_version_does_not_match_its_saved_content"))
    return row


def _normalize_structured_answer(qtype: str, options: list, raw_structured, *, answer_format: str | None = None):
    if raw_structured is None:
        return None
    if not isinstance(raw_structured, dict):
        raise HTTPException(422, "structured_answer must be an object")
    if qtype == "multi_choice":
        indices = raw_structured.get("choice_indices")
        if not isinstance(indices, list) or any(
            type(i) is not int or not 0 <= i < len(options) for i in indices
        ):
            raise HTTPException(422, localized_message("errors.this_option_does_not_belong_to_the_question"))
        return {"choice_indices": sorted(set(indices))}
    if qtype == "fill_blank":
        blanks = raw_structured.get("blanks")
        if not isinstance(blanks, list) or len(blanks) > 12 or any(not isinstance(b, str) for b in blanks):
            raise HTTPException(422, "Invalid fill_blank answer slots")
        return {"blanks": [b[:2000] for b in blanks]}
    if qtype == "spot_bug":
        choice_idx = raw_structured.get("choice_index")
        if choice_idx is not None:
            if not options or type(choice_idx) is not int or not 0 <= choice_idx < len(options):
                raise HTTPException(422, localized_message("errors.this_option_does_not_belong_to_the_question"))
        reason = raw_structured.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise HTTPException(422, "spot_bug reason must be text")
        return {
            "choice_index": choice_idx,
            "reason": (reason or "")[:10000],
        }
    if qtype == "case_proposal" or answer_format == "case_proposal":
        framework = str(raw_structured.get("framework") or "mece_case").strip()[:64]
        raw_sections = raw_structured.get("sections")
        if not isinstance(raw_sections, list) or len(raw_sections) > 8:
            raise HTTPException(422, "case_proposal sections must be a list of up to 8 items")
        norm_sections: list[dict] = []
        for idx, sec in enumerate(raw_sections):
            if not isinstance(sec, dict):
                raise HTTPException(422, "case_proposal section must be an object")
            key = str(sec.get("key") or f"s{idx + 1}").strip()[:48]
            title = str(sec.get("title") or f"第 {idx + 1} 部分").strip()[:120]
            body = str(sec.get("body") or "")[:10000]
            norm_sections.append({"key": key, "title": title, "body": body})
        return {"framework": framework, "sections": norm_sections}
    raise HTTPException(422, f"structured_answer is not supported for qtype '{qtype}'")


async def save_revision(session, eq, req):
    current = eq.answer
    number = current.revision if current else 0
    snapshot = eq.creation_snapshot or eq.frozen_snapshot or {}
    qtype = snapshot.get("qtype", eq.question.qtype)
    ans_fmt = snapshot.get("answer_format")
    options = snapshot.get("options", eq.question.options) or []

    payload = {key: getattr(req, key, None) for key in ("choice_index", "text_answer", "transcript")}
    if (ans_fmt or qtype) in ("code", "coding") and snapshot.get("starter_code"):
        # Older clients also autosave the template on first render.
        starter = snapshot["starter_code"].replace("\r\n", "\n").strip()
        if (payload["text_answer"] or "").replace("\r\n", "\n").strip() == starter:
            payload["text_answer"] = ""
    raw_structured = getattr(req, "structured_answer", None)
    if raw_structured is not None:
        normalized_structured = _normalize_structured_answer(
            qtype, options, raw_structured, answer_format=ans_fmt
        )
        payload["structured_answer"] = normalized_structured
        if qtype == "spot_bug" and payload["choice_index"] is None and normalized_structured.get("choice_index") is not None:
            payload["choice_index"] = normalized_structured["choice_index"]
        if qtype == "spot_bug" and not payload["text_answer"] and normalized_structured.get("reason"):
            payload["text_answer"] = normalized_structured["reason"]
        if (
            (qtype == "case_proposal" or ans_fmt == "case_proposal")
            and not (payload["text_answer"] or "").strip()
            and normalized_structured.get("sections")
        ):
            composed = "\n\n".join(
                f"【{sec['title']}】\n{sec['body'].strip()}"
                for sec in normalized_structured["sections"]
                if sec.get("body") and sec["body"].strip()
            )
            if composed:
                payload["text_answer"] = composed[:30000]

    if payload["choice_index"] is not None:
        allowed_choice_qtypes = ("mcq", "single_choice", "spot_bug")
        if qtype not in allowed_choice_qtypes or not 0 <= payload["choice_index"] < len(options):
            raise HTTPException(422, localized_message("errors.this_option_does_not_belong_to_the_question"))

    expected = getattr(req, "expected_revision", None)
    if current and answer_payload(current) == payload:
        return current
    if expected is not None and expected != number or current is not None and expected is None and number > 0:
        raise HTTPException(
            409,
            {
                "code": "ANSWER_REVISION_CONFLICT",
                "message": localized_message("errors.the_answer_changed_elsewhere_keep_your_edits_and_choose"),
                "server_revision": number,
            },
        )
    if current is None:
        current = ExamAnswer(
            exam_question_id=eq.id,
            revision=0,
            max_points=(snapshot.get("rubric") or eq.question.rubric or {}).get("max_points", 5),
        )
        session.add(current)
        eq.answer = current
    else:
        await ensure_revision(session, eq)
    current.choice_index = payload["choice_index"]
    current.text_answer = payload["text_answer"]
    current.transcript = payload["transcript"]
    current.structured_answer = payload.get("structured_answer")
    current.revision = number + 1
    session.add(
        AnswerRevision(
            exam_question_id=eq.id,
            revision=current.revision,
            payload=payload,
            content_hash=digest(payload),
        )
    )
    await session.flush()
    return current
