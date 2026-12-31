"""AI Live 组卷单批次流式请求，进度通知仅包含完成数量。"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from app.ai.llm.adapter import adapter as llm_adapter
from app.ai.llm.adapter import prompt_messages
from app.ai.llm.billing import BillingScope
from app.ai.llm.dialect import resolve_dialect
from app.ai.llm.structured_output import (
    _is_endpoint_schema_unsupported,
    _mark_endpoint_schema_unsupported,
    compile_strict_response_format,
    extract_json_text,
)
from app.ai.packs import industry_key_for_pack, resolve_pack_id_for_workspace
from app.ai.telemetry.diagnostics import redact_sensitive_text
from app.domains.assessment.exams import (
    InterviewExamConfig,
    LiveExamPaperSchema,
    QuestionFormat,
    build_live_exam_system_prompt,
    resolve_live_skill_for_pack,
)
from app.domains.assessment.live_tasks.state import _IncrementalQuestionScanner
from app.domains.bank.taxonomy import get_industry_meta, seniority_label
from app.models import Workspace
from app.models.workspace_skill import WorkspaceSkill
from app.platform.i18n.core import request_language
from app.platform.i18n.generation import with_output_language


def _sanitize_grounding_label(raw: Any, *, max_len: int = 80) -> str:
    """Collapse whitespace/newlines and bound length before prompt injection."""
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split())[:max_len]


def _extract_questions_list(raw_content: str) -> list[dict[str, Any]]:
    """Extract question dicts from full JSON or gracefully salvage individual JSON objects."""
    try:
        clean = extract_json_text(raw_content)
        parsed = json.loads(clean)
        if isinstance(parsed, dict) and isinstance(parsed.get("questions"), list):
            return [item for item in parsed["questions"] if isinstance(item, dict)]
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except Exception:
        pass
    # Fallback: salvage valid objects scanned incrementally even if outer JSON was truncated!
    scanner = _IncrementalQuestionScanner()
    return scanner.feed(raw_content)


async def resolve_live_exam_grounding(
    db: Any,
    workspace_id: int,
    topic: str,
    *,
    skill_key: str | None = None,
) -> dict[str, Any]:
    """Read workspace pack/industry/role/skills grounding without mutating DB state."""
    ws = await db.get(Workspace, workspace_id)
    ws_skills = list(
        (
            await db.scalars(
                select(WorkspaceSkill)
                .where(WorkspaceSkill.workspace_id == workspace_id)
                .order_by(WorkspaceSkill.sort_order.asc(), WorkspaceSkill.id.asc())
            )
        ).all()
    )
    if ws is not None:
        from app.domains.authoring.plugin import _hydrate_workspace_overlays

        await _hydrate_workspace_overlays(db, ws.id)
    active_pack_id = resolve_pack_id_for_workspace(ws) if ws is not None else "ai-engineering"
    clean_skill_key = _sanitize_grounding_label(skill_key, max_len=64)
    clean_topic = _sanitize_grounding_label(topic, max_len=120)
    skill = resolve_live_skill_for_pack(
        ws_skills,
        pack_id=active_pack_id,
        skill_key=clean_skill_key,
        topic=clean_topic,
        workspace_id=ws.id if ws is not None else None,
    )
    ind_meta = get_industry_meta(industry_key_for_pack(active_pack_id))
    lang = request_language()
    raw_role = _sanitize_grounding_label(ws.target_role if ws is not None else None)
    role_name = raw_role or ind_meta["role_suggestions"][0]["zh"]
    raw_ob = ws.preferences.get("onboarding") if ws is not None and isinstance(ws.preferences, dict) else None
    ob = raw_ob if isinstance(raw_ob, dict) else {}
    custom_level = _sanitize_grounding_label(ob.get("custom_level_label")) or None
    lvl_name = seniority_label(ws.target_level if ws is not None else None, custom_label=custom_level, lang=lang)
    raw_focus = ob.get("focus_domains")
    ob_focus = [
        cleaned
        for item in (raw_focus if isinstance(raw_focus, list) else [])
        if (cleaned := _sanitize_grounding_label(str(item)))
    ]
    focus_list = (
        [cleaned for row in ws_skills if (cleaned := _sanitize_grounding_label(row.name))][:8]
        if ws_skills
        else (ob_focus[:8] or [d["zh"] for d in ind_meta["focus_directions"][:4]])
    )
    return {
        "pack_id": active_pack_id,
        "industry_label": ind_meta["zh_name"],
        "target_role": role_name,
        "target_level": lvl_name,
        "focus_domains": focus_list,
        "skill_id": skill.id if skill else None,
        "skill_key": skill.key if skill else active_pack_id,
        "skill_name": skill.name if skill else role_name,
    }


async def _stream_single_batch(
    *,
    task_id: str,
    workspace_id: int,
    cfg: dict[str, Any],
    config: InterviewExamConfig,
    skill_name: str,
    batch_mix: dict[QuestionFormat, int],
    avoid_titles: list[str],
    repair_feedback: list[str],
    round_idx: int,
    batch_idx: int,
    remaining_deadline_sec: float,
    on_question_seen: Callable[[], Any],
    grounding: dict[str, Any] | None = None,
    note_exam_ctx: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], Any, dict[str, Any] | None, dict[str, Any]]:
    """Run one streaming LLM call for a bounded batch of questions (with schema/non-stream fallbacks)."""
    batch_total = sum(batch_mix.values())
    g = grounding or {}
    clean_topic = _sanitize_grounding_label(config.topic, max_len=120)
    clean_skill_key = _sanitize_grounding_label(config.skill_key, max_len=64)
    resolved_skill_matched = g.get("skill_id") is not None if grounding is not None else True
    requested_focus = (
        (skill_name if resolved_skill_matched else (clean_topic or clean_skill_key))
        if clean_skill_key
        else (clean_topic or None)
    )
    user_payload: dict[str, Any] = {
        "topic": clean_topic or requested_focus or skill_name,
        **({"focus_domain": requested_focus} if requested_focus else {}),
        **({"skill_key": clean_skill_key} if clean_skill_key else {}),
        "mode": config.mode,
        "difficulty": config.difficulty or 3,
        "total_questions": batch_total,
        "question_mix": dict(batch_mix),
    }
    if g.get("industry_label"):
        user_payload["industry"] = g["industry_label"]
    if g.get("target_role"):
        user_payload["target_role"] = g["target_role"]
    if g.get("target_level"):
        user_payload["seniority"] = g["target_level"]
    if avoid_titles:
        capped_avoid = avoid_titles if len(avoid_titles) <= 24 else list(dict.fromkeys([*avoid_titles[:16], *avoid_titles[-8:]]))
        user_payload["avoid_duplicate_titles"] = capped_avoid
    if note_exam_ctx:
        if note_exam_ctx.get("lesson_excerpt"):
            user_payload["lesson_anchor"] = {
                "note_id": note_exam_ctx["note_id"],
                "title": note_exam_ctx["note_title"],
                "excerpt": note_exam_ctx["lesson_excerpt"],
            }
        if note_exam_ctx.get("exam_phase"):
            user_payload["exam_phase"] = note_exam_ctx["exam_phase"]
    if repair_feedback:
        user_payload["previous_validation_issues_to_fix"] = repair_feedback[-8:]

    effective_focus_domains = [requested_focus] if requested_focus else g.get("focus_domains")
    sys_prompt = build_live_exam_system_prompt(
        batch_mix,
        industry_label=g.get("industry_label"),
        target_role=g.get("target_role"),
        target_level=g.get("target_level"),
        focus_domains=effective_focus_domains,
        focus_topic=requested_focus,
    )
    if note_exam_ctx:
        from app.domains.assessment.exams.note_mastery import build_note_phase_prompt_directive

        note_dir = build_note_phase_prompt_directive(note_exam_ctx)
        if note_dir:
            sys_prompt = f"{sys_prompt}\n\n{note_dir}"
    if repair_feedback:
        sys_prompt += (
            "\nIMPORTANT REPAIR INSTRUCTIONS: You are generating ONLY the missing/replacement items "
            "specified in `question_mix`. Do NOT repeat any title listed in `avoid_duplicate_titles`. "
            "Fix every schema/rubric/blank-slot flaw noted in `previous_validation_issues_to_fix`."
        )

    messages = prompt_messages(
        with_output_language(sys_prompt),
        json.dumps(user_payload, ensure_ascii=False),
    )

    # Give thinking/reasoning models generous output headroom so reasoning_tokens never truncate JSON at 4096
    batch_cfg = dict(cfg)
    recommended_limit = min(12000, max(8192, batch_total * 2000))
    existing_limit = batch_cfg.get("output_limit")
    if not isinstance(existing_limit, int) or existing_limit < recommended_limit:
        batch_cfg["output_limit"] = recommended_limit

    dialect = resolve_dialect(batch_cfg.get("provider"), batch_cfg.get("model"))
    compiled_response_format: dict[str, Any] | None = None
    if dialect.supports_json_schema and not _is_endpoint_schema_unsupported(batch_cfg):
        try:
            compiled_response_format = compile_strict_response_format(LiveExamPaperSchema)
        except Exception:
            compiled_response_format = None

    scanner = _IncrementalQuestionScanner()

    async def handle_content(delta: str) -> None:
        items = scanner.feed(delta)
        for _ in items:
            await on_question_seen()

    per_call_timeout = max(35.0, min(180.0, remaining_deadline_sec))
    scope_tag = f"ai_live_task:{task_id}:r{round_idx}b{batch_idx}"
    t_call = time.monotonic()
    response_format_mode = "json_schema" if compiled_response_format is not None else "json_object"

    res = await llm_adapter.complete(
        messages,
        cfg=batch_cfg,
        json_mode=compiled_response_format is None,
        response_format=compiled_response_format,
        stream=True,
        timeout=per_call_timeout,
        total_timeout=per_call_timeout,
        first_content_timeout=min(90.0, per_call_timeout),
        on_content=handle_content,
        billing_scope=BillingScope(workspace_id, scope_tag),
    )

    # If strict json_schema was rejected by an OpenAI-compatible relay (400 zero-charge), fall back cleanly
    if not res.ok and (res.error or {}).get("schema_rejected") and compiled_response_format is not None:
        _mark_endpoint_schema_unsupported(batch_cfg)
        response_format_mode = "json_object_fallback"
        scanner = _IncrementalQuestionScanner()
        res = await llm_adapter.complete(
            messages,
            cfg=batch_cfg,
            json_mode=True,
            stream=True,
            timeout=per_call_timeout,
            total_timeout=per_call_timeout,
            first_content_timeout=min(90.0, per_call_timeout),
            on_content=handle_content,
            billing_scope=BillingScope(workspace_id, f"{scope_tag}:json_obj"),
        )

    # If streaming returned content OR partially scanned items even before truncation, salvage them!
    raw_items: list[dict[str, Any]] = []
    if res.ok and isinstance(res.content, str) and res.content.strip():
        raw_items = _extract_questions_list(res.content)
    elif scanner.found_count > 0:
        # Salvage already-completed items from a stream that later truncated (e.g., output_truncated)
        raw_items = _extract_questions_list(scanner._buf)
    elif not res.ok and (res.error or {}).get("kind") == "invalid_response" and remaining_deadline_sec > 35:
        # Some OpenAI-compatible relays reject streaming + json_mode; cleanly retry once non-stream.
        res = await llm_adapter.complete(
            messages,
            cfg=batch_cfg,
            json_mode=True,
            stream=False,
            timeout=max(30.0, min(120.0, remaining_deadline_sec)),
            billing_scope=BillingScope(workspace_id, f"{scope_tag}:nonstream"),
        )
        if res.ok and isinstance(res.content, str) and res.content.strip():
            raw_items = _extract_questions_list(res.content)

    call_meta = dict(getattr(res, "meta", None) or {})
    round_trace: dict[str, Any] = {
        "round": round_idx,
        "batch": batch_idx,
        "batch_mix": dict(batch_mix),
        "dialect": dialect.name,
        "response_format_mode": response_format_mode,
        "max_tokens": batch_cfg.get("output_limit"),
        "prompt_bundle_version": call_meta.get("prompt_bundle_version"),
        "prompt_sha256": call_meta.get("prompt_sha256"),
        "messages": messages if round_idx == 0 and batch_idx == 1 else None,
        "http_status": call_meta.get("status"),
        "upstream_request_id": call_meta.get("request_id"),
        "finish_reason": getattr(res, "finish_reason", None) or call_meta.get("finish_reason"),
        "stream_error": call_meta.get("stream_error"),
        "ttft_ms": call_meta.get("first_content_ms"),
        "response_headers_ms": call_meta.get("response_headers_ms"),
        "total_ms": int((time.monotonic() - t_call) * 1000),
        "usage": getattr(res, "usage", None) or call_meta.get("usage"),
        "billing_call_id": call_meta.get("billing_call_id"),
        "cost_cny": call_meta.get("cost_cny"),
        "cost_basis": call_meta.get("cost_basis"),
        "raw_content": redact_sensitive_text(res.content or scanner._buf or ""),
        "extracted_count": len(raw_items),
        "ok": bool(res.ok),
        "error": res.error if not res.ok else None,
    }
    return raw_items, res, (res.error if not res.ok else None), round_trace

