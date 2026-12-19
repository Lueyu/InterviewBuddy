"""Dynamic LLM Starter Question Pack Generator (Sub-project B · Q12).

Zero static built-in question packs: generates 4..10 role-tailored multi-format starter
questions strictly grounded in `(industry_key, target_role, target_level, focus_domains)`
and persists them exclusively to `workspace_id = ws.id` (`origin = 'starter_llm'`).
"""
from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope
from app.ai.packs import (
    industry_key_for_pack,
    pack_allows_capability,
    resolve_pack_default_practical_format,
    resolve_pack_id_for_workspace,
)
from app.domains.assessment.exams import (
    InterviewExamConfig,
    LiveExamPaperSchema,
    LiveExamQuestionSchema,
    QuestionFormat,
    answer_format,
    build_live_exam_system_prompt,
    validate_and_build_live_question,
)
from app.domains.bank.taxonomy import ensure_workspace_skills, get_industry_meta, seniority_label
from app.models import Question, Workspace
from app.platform.i18n.core import request_language
from app.platform.i18n.generation import with_output_language


class _StarterQuestion(LiveExamQuestionSchema):
    focus_domain: str = Field(default="", max_length=120)


class _StarterPaper(LiveExamPaperSchema):
    questions: list[_StarterQuestion] = Field(min_length=1, max_length=10)


def _profile(ws: Workspace) -> tuple:
    ob = (ws.preferences or {}).get("onboarding") or {}
    return (
        resolve_pack_id_for_workspace(ws), ws.industry_key, ws.target_role, ws.target_level,
        tuple(ob.get("focus_domains") or ()), ob.get("custom_level_label"), ob.get("jd_excerpt"),
    )


def _default_starter_mix(
    total: int,
    practical_fmt: QuestionFormat,
    *,
    allow_code_ide: bool = True,
) -> dict[QuestionFormat, int]:
    total = max(4, min(int(total), 10))
    if total == 4:
        return {
            "single_choice": 1,
            "multi_choice": 1,
            "open": 1,
            practical_fmt: 1,
        }
    if total == 5:
        return {
            "single_choice": 1,
            "multi_choice": 1,
            "fill_blank": 1,
            "open": 1,
            practical_fmt: 1,
        }
    # 6..10 questions: cover all active formats permitted by this pack's capabilities.
    if allow_code_ide:
        base: dict[QuestionFormat, int] = {
            "single_choice": 1,
            "multi_choice": 1,
            "fill_blank": 1,
            "spot_bug": 1,
            "open": 1,
            practical_fmt: 1,
        }
    else:
        base = {
            "single_choice": 1,
            "multi_choice": 1,
            "fill_blank": 1,
            "open": 2,
            practical_fmt: 1,
        }
    rem = total - 6
    cycle: tuple[QuestionFormat, ...] = ("single_choice", "open", practical_fmt, "multi_choice")
    for idx in range(rem):
        fmt = cycle[idx % len(cycle)]
        base[fmt] = base.get(fmt, 0) + 1
    return base


def _serialize_starter_question(q: Question) -> dict[str, Any]:
    return {
        "id": q.id,
        "short_code": q.short_code,
        "title": q.title,
        "qtype": q.qtype,
        "format": answer_format(q),
        "difficulty": q.difficulty,
        "skill_key": q.skill.key if q.skill else "",
        "skill_name": q.skill.name if q.skill else (
            "Unassigned skill" if request_language() == "en" else "未归属能力域"
        ),
    }


def _cached_pack(existing: list[Question]) -> dict[str, Any]:
    return {
        "status": "ready",
        "cached": True,
        "generated_count": len(existing),
        "items": [_serialize_starter_question(q) for q in existing],
    }


async def list_starter_pack_items(session: AsyncSession, workspace_id: int) -> list[Question]:
    rows = (
        await session.scalars(
            select(Question)
            .where(
                Question.workspace_id == workspace_id,
                Question.generation_meta["origin"].as_string() == "starter_llm",
            )
            .order_by(Question.id.asc())
        )
    ).all()
    return list(rows)


async def generate_tailored_starter_pack(
    session: AsyncSession,
    ws: Workspace,
    *,
    account_id: int | None = None,
    count: int = 6,
    force: bool = False,
) -> dict[str, Any]:
    """Generate (or return existing) LLM-tailored starter question pack for `ws`."""
    existing = await list_starter_pack_items(session, ws.id)
    if existing and not force:
        return _cached_pack(existing)

    adapter = AgentAdapter()
    cfg = await adapter._effective_for_workspace(ws.id)
    if cfg.get("source") == "none" or not all(
        str(cfg.get(k) or "").strip() for k in ("provider", "base_url", "model", "api_key")
    ):
        lang = request_language()
        return {
            "status": "llm_unconfigured",
            "cached": False,
            "generated_count": 0,
            "items": [],
            "message": (
                "Connect an LLM in Settings to generate your tailored starter question pack."
                if lang == "en"
                else "当前工作区尚未配置可用模型；进入工作台连接模型后可随时一键生成专属母题包。"
            ),
        }

    ws_skills = await ensure_workspace_skills(session, ws)
    active_pack_id = resolve_pack_id_for_workspace(ws)
    meta = get_industry_meta(industry_key_for_pack(active_pack_id))
    allow_code_ide = pack_allows_capability(ws, "code_ide")
    practical_fmt: QuestionFormat = (
        "code" if allow_code_ide and resolve_pack_default_practical_format(ws) == "code" else "case_proposal"
    )
    mix = _default_starter_mix(count, practical_fmt, allow_code_ide=allow_code_ide)
    total = sum(mix.values())

    ob = (ws.preferences or {}).get("onboarding") if isinstance(ws.preferences, dict) else {}
    custom_lvl = (ob or {}).get("custom_level_label")
    jd_excerpt = str((ob or {}).get("jd_excerpt") or "").strip()[:2000]
    focus_names = [row.name for row in ws_skills] or [d["zh"] for d in meta["focus_directions"][:4]]
    lvl_label = seniority_label(ws.target_level, custom_label=custom_lvl, lang=request_language())

    exam_cfg = InterviewExamConfig(
        mode="test",
        source="ai_live",
        question_mix=mix,  # type: ignore[arg-type]
        difficulty=3,
        topic=" / ".join(focus_names[:4])[:110],
    )

    user_payload: dict[str, Any] = {
        "purpose": "onboarding_starter_pack",
        "industry_key": meta["key"],
        "industry_name": meta["zh_name"],
        "target_role": (ws.target_role or "").strip() or meta["role_suggestions"][0]["zh"],
        "seniority": lvl_label,
        "learning_directions": focus_names,
        "total_questions": total,
        "question_mix": mix,
    }
    if jd_excerpt:
        user_payload["job_description_excerpt"] = jd_excerpt

    sys_prompt = build_live_exam_system_prompt(
        mix,
        industry_label=meta["zh_name"],
        target_role=user_payload["target_role"],
        target_level=lvl_label,
        focus_domains=focus_names,
    ) + (
        "\nSTARTER PACK EXTENSION: Return exactly total_questions distinct questions. "
        "Each question has one additional string field 'focus_domain'. Copy one exact name "
        "from learning_directions for its primary skill, or use an empty string if ambiguous. "
        "Keep the questions, explanations and rubric points concise."
    )
    messages = prompt_messages(
        with_output_language(sys_prompt),
        json.dumps(user_payload, ensure_ascii=False),
    )

    # The browser supplies no default output ceiling. Include reasoning in the
    # same bounded allowance as a live exam, preserving operator-supplied limits.
    if cfg.get("source") in {"local_byok", "byok"} and "output_limit" not in cfg:
        cfg = {**cfg, "output_limit": min(12000, max(8192, total * 2000))}
    profile = _profile(ws)
    # Release the connection before generation. Revalidate the profile under
    # the workspace lock before publishing this all-or-nothing batch.
    await session.commit()
    res = await adapter.complete_structured(
        messages,
        _StarterPaper,
        cfg=cfg,
        repair_shots=1,
        timeout=95.0,
        billing_scope=BillingScope(
            ws.id,
            f"starter_pack:{uuid4().hex[:8]}",
            account_id=account_id,
        ),
    )
    if not res.ok or res.parsed is None or not res.parsed.questions:
        raise HTTPException(
            status_code=502,
            detail={
                "code": "STARTER_PACK_GENERATION_FAILED",
                "message": "模型未能返回完整有效的题目，本批未保存。请重试，或在工作台更换模型后再生成。",
            },
        )

    await session.refresh(ws, with_for_update=True)
    if _profile(ws) != profile:
        raise HTTPException(status_code=409, detail="备考方向已变更，请按最新方向重新生成。")
    existing = await list_starter_pack_items(session, ws.id)
    if existing and not force:
        return _cached_pack(existing)

    built: list[Question] = []
    for item in res.parsed.questions:
        # Never infer ownership of evidence from the question's position.
        matching = [row for row in ws_skills if row.name == item.focus_domain.strip()]
        domain = matching[0] if len(matching) == 1 else None
        q, _ = validate_and_build_live_question(
            item,
            workspace_id=ws.id,
            skill=domain.skill if domain else None,
            config=exam_cfg,
            model_name=str(cfg.get("model") or ""),
        )
        if q is None:
            break
        q.short_code = f"SP-{uuid4().hex[:9].upper()}"
        q.role = user_payload["target_role"][:120]
        q.level = (ws.target_level or "")[:32]
        q.generation_meta = {
            **(q.generation_meta or {}),
            "source": "starter_llm",
            "origin": "starter_llm",
            "industry_key": meta["key"],
            "pack_id": active_pack_id,
            "target_role": user_payload["target_role"],
            "focus_domain": domain.name if domain else "",
        }
        built.append(q)

    titles = {" ".join(q.title.casefold().split()) for q in built}
    if len(built) != total or len(titles) != total or len(res.parsed.questions) != total:
        raise HTTPException(
            status_code=502,
            detail={
                "code": "STARTER_PACK_VALIDATION_FAILED",
                "message": "题量不足、题目重复或评分标准无效，本批未保存，请重新生成。",
            },
        )

    for q in built:
        session.add(q)
    await session.flush()

    ob_updated = dict((ws.preferences or {}).get('onboarding') or {})
    ob_updated["starter_pack_status"] = "ready"
    ob_updated["starter_pack_count"] = len(existing) + len(built)
    prefs = dict(ws.preferences or {}) if isinstance(ws.preferences, dict) else {}
    prefs["onboarding"] = ob_updated
    ws.preferences = prefs
    session.add(ws)
    await session.commit()

    return {
        "status": "ready",
        "cached": False,
        "generated_count": len(built),
        "items": [_serialize_starter_question(q) for q in built],
    }
