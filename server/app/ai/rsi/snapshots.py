"""Bounded, secret-scrubbed payload snapshot builders for all 4 Online Judge surfaces (ai layer)."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from app.ai.harness.loop.telemetry_preview import MAX_TELEMETRY_RESULT_CHARS
from app.ai.rsi._snapshot_redact import (
    _bounded_list_by_bytes,
    _clean_text,
    _sanitize_bounded_obj,
)
from app.platform.security.chat_secret_guard import (
    SECRET_ERROR_CODES,
    redact_telemetry_text,
)

_LEGACY_PLACEHOLDER_RESULT = "已完成查证并纳入本轮推导"
_MCQ_OPTION_LIMIT = 260
_TOOL_OUTPUTS_MAX_BYTES = 9600


def _looks_truncated_preview(res_prev: str) -> bool:
    if not res_prev:
        return False
    if res_prev.endswith("…") or '"_preview_truncated":true' in res_prev:
        return True
    if res_prev[:1] in ("{", "["):
        try:
            json.loads(res_prev)
        except ValueError:
            return True
    return False


def _summarize_rubric(rubric: Any) -> dict[str, Any]:
    if not isinstance(rubric, Mapping):
        return {}
    out: dict[str, Any] = {}
    if rubric.get("max_points") is not None:
        out["max_points"] = rubric.get("max_points")
    criteria = rubric.get("criteria")
    if isinstance(criteria, list) and criteria:
        titles = [
            _clean_text(c.get("title") if isinstance(c, Mapping) else c, limit=100)
            for c in criteria[:5]
        ]
        titles = [t for t in titles if t]
        if titles:
            out["criteria"] = titles
    points = rubric.get("rubric_points") or rubric.get("points")
    if not out.get("criteria") and isinstance(points, list) and points:
        titles = [
            _clean_text(p.get("title") if isinstance(p, Mapping) else p, limit=100)
            for p in points[:5]
        ]
        titles = [t for t in titles if t]
        if titles:
            out["criteria"] = titles
    if rubric.get("answer_index") is not None:
        out["has_answer_index"] = True
    if isinstance(rubric.get("answer_indices"), list) and rubric.get("answer_indices"):
        out["answer_indices_count"] = len(rubric["answer_indices"])
    if isinstance(rubric.get("blanks"), list) and rubric.get("blanks"):
        out["blanks_count"] = len(rubric["blanks"])
    return out


def _extract_submitted_answer_excerpt(submitted: Any, *, limit: int = 320) -> str:
    if not isinstance(submitted, Mapping):
        return ""
    sa = submitted.get("structured_answer")
    if isinstance(sa, Mapping):
        if isinstance(sa.get("sections"), list) and sa["sections"]:
            parts: list[str] = []
            for sec in sa["sections"][:4]:
                if isinstance(sec, Mapping):
                    title = _clean_text(sec.get("title") or sec.get("heading"), limit=60)
                    body = _clean_text(sec.get("body") or sec.get("content"), limit=120)
                    if not body:
                        continue
                    parts.append(f"{title}: {body}" if title else body)
                else:
                    val = _clean_text(sec, limit=120)
                    if val:
                        parts.append(val)
            joined = " | ".join(parts)
            if joined:
                return _clean_text(joined, limit=limit)
        if isinstance(sa.get("blanks"), list) and sa["blanks"]:
            joined = " | ".join(_clean_text(v, limit=80) for v in sa["blanks"][:6])
            if joined.strip():
                return _clean_text(joined, limit=limit)
        if "choice_indices" in sa:
            return _clean_text(f"choices={sa.get('choice_indices')}", limit=limit)
        if sa.get("choice_index") is not None or sa.get("reason"):
            return _clean_text(f"choice={sa.get('choice_index')} {sa.get('reason') or ''}", limit=limit)
    for key in ("text_answer", "transcript"):
        val = _clean_text(submitted.get(key), limit=limit)
        if val:
            return val
    if submitted.get("choice_index") is not None:
        return f"choice_index={submitted.get('choice_index')}"
    return ""


def build_exam_generation_snapshot(
    *,
    exam_id: int,
    task_id: str,
    model: str | None,
    outcome: str,
    target_total: int,
    bank_filled_count: int,
    summary: Mapping[str, Any],
    final_questions: Sequence[Any],
    bank_filled_questions: Sequence[Any] = (),
    max_sample_bytes: int = 6000,
) -> dict[str, Any]:
    """Build bounded exam_generation Online Judge snapshot with real question stems/options/rubrics."""
    bank_obj_ids = {id(q) for q in bank_filled_questions}
    all_questions = list(final_questions)
    raw_samples: list[dict[str, Any]] = []
    for q in all_questions[:3]:
        item: dict[str, Any] = {
            "format": str(getattr(q, "qtype", "") or ""),
            "difficulty": getattr(q, "difficulty", None),
            "title": _clean_text(getattr(q, "title", ""), limit=320),
            "origin": "bank_backfill" if id(q) in bank_obj_ids else "ai_live",
        }
        opts = getattr(q, "options", None)
        if isinstance(opts, list) and opts:
            cleaned_opts: list[str] = []
            opts_truncated = len(opts) > 6
            for o in opts[:6]:
                full_opt = _clean_text(o, limit=16_000)
                if len(full_opt) > _MCQ_OPTION_LIMIT:
                    cleaned_opts.append(full_opt[: _MCQ_OPTION_LIMIT - 1] + "…")
                    opts_truncated = True
                else:
                    cleaned_opts.append(full_opt)
            item["options"] = cleaned_opts
            if opts_truncated:
                item["options_truncated"] = True
        rubric_summary = _summarize_rubric(getattr(q, "rubric", None))
        if rubric_summary:
            item["rubric"] = rubric_summary
        ref = _clean_text(getattr(q, "answer_html", ""), limit=200, strip_html=True)
        if ref:
            item["reference_excerpt"] = ref
        raw_samples.append(item)

    bounded_samples = _bounded_list_by_bytes(raw_samples, max_bytes=max_sample_bytes)
    omitted_questions_count = max(0, len(all_questions) - len(bounded_samples))
    truncated_fields: list[str] = []
    if any(bool(s.get("options_truncated")) for s in bounded_samples):
        truncated_fields.append("options")
    if omitted_questions_count > 0:
        truncated_fields.append("sample_questions")

    return {
        "exam_id": exam_id,
        "task_id": task_id,
        "model": model,
        "outcome": outcome,
        "target_total": target_total,
        "bank_filled_count": bank_filled_count,
        "total_questions_count": len(all_questions),
        "included_questions_count": len(bounded_samples),
        "omitted_questions_count": omitted_questions_count,
        "truncated_fields": truncated_fields,
        "summary": _sanitize_bounded_obj(dict(summary), max_bytes=1200),
        "sample_questions": bounded_samples,
    }


def build_exam_scoring_snapshot(
    *,
    run_id: Any,
    exam_id: int,
    mode: str,
    score: float | None,
    gained_points: float | None,
    total_points: float | None,
    steps: Sequence[Any],
    max_steps_bytes: int = 4500,
) -> dict[str, Any]:
    """Build bounded exam_scoring Online Judge snapshot with stems, user answers, rubrics & rationales."""
    all_steps = list(steps)
    enriched: list[dict[str, Any]] = []
    for idx, step in enumerate(all_steps[:12]):
        res = getattr(step, "result_json", None) or {}
        inp = getattr(step, "input_json", None) or {}
        entry: dict[str, Any] = {
            "order_no": getattr(step, "order_no", idx + 1),
            "points": res.get("points"),
            "max_points": res.get("max_points"),
            "verdict": res.get("verdict"),
        }
        if idx < 4:
            if inp.get("qtype"):
                entry["qtype"] = str(inp.get("qtype"))[:32]
            stem = _clean_text(inp.get("title"), limit=260)
            if stem:
                entry["question_stem"] = stem
            ans = _extract_submitted_answer_excerpt(inp.get("submitted_answer"), limit=300)
            if ans:
                entry["user_answer_excerpt"] = ans
            rubric = _summarize_rubric(inp.get("rubric"))
            if rubric:
                entry["rubric"] = rubric
            rationale = _clean_text(
                res.get("reasoning") or res.get("judge_reasoning") or res.get("advice"),
                limit=260,
            )
            if rationale:
                entry["rationale_excerpt"] = rationale
            quotes: list[str] = []
            for cs in (res.get("criterion_scores") or [])[:4]:
                if isinstance(cs, Mapping):
                    for q_txt in (cs.get("answer_quotes") or [])[:2]:
                        cleaned = _clean_text(q_txt, limit=100)
                        if cleaned and len(quotes) < 2:
                            quotes.append(cleaned)
            if quotes:
                entry["evidence_quotes"] = quotes
        enriched.append(entry)

    bounded_steps = _bounded_list_by_bytes(enriched, max_bytes=max_steps_bytes)
    omitted_steps_count = max(0, len(all_steps) - len(bounded_steps))
    truncated_fields: list[str] = []
    if omitted_steps_count > 0:
        truncated_fields.append("step_results")
    if len(bounded_steps) > 4:
        truncated_fields.append("step_details")

    return {
        "run_id": str(run_id),
        "exam_id": exam_id,
        "mode": mode,
        "score": score,
        "gained_points": gained_points,
        "total_points": total_points,
        "total_steps_count": len(all_steps),
        "included_steps_count": len(bounded_steps),
        "omitted_steps_count": omitted_steps_count,
        "truncated_fields": truncated_fields,
        "step_results": bounded_steps,
    }


def build_voice_report_snapshot(
    *,
    exam_id: int,
    model: str | None,
    score: int | None,
    summary: str,
    answered_turns: Sequence[Mapping[str, Any]],
    report: Mapping[str, Any],
    rag_matches: Sequence[Mapping[str, Any]] = (),
    pack_id: str | None = None,
) -> dict[str, Any]:
    """Build bounded voice_report Online Judge snapshot with real transcript turns & cited evidence."""
    turn_excerpts = _bounded_list_by_bytes(
        [
            {
                "turn_index": t.get("turn_index"),
                "question": _clean_text(t.get("question") or t.get("title"), limit=160),
                "transcript": _clean_text(t.get("transcript"), limit=260),
                "assisted": bool(t.get("assisted", False)),
            }
            for t in list(answered_turns)[:4]
            if isinstance(t, Mapping)
        ],
        max_bytes=2200,
    )
    cited_evidence: list[dict[str, Any]] = []
    for dim in (report.get("dimension_scores") or [])[:4]:
        if isinstance(dim, Mapping) and str(dim.get("evidence_quote") or "").strip():
            cited_evidence.append(
                {
                    "kind": "dimension",
                    "label": _clean_text(dim.get("label") or dim.get("key"), limit=48),
                    "score": dim.get("score"),
                    "quote": _clean_text(dim.get("evidence_quote"), limit=120),
                }
            )
    for sk in (report.get("skill_assessments") or [])[:3]:
        if isinstance(sk, Mapping) and str(sk.get("evidence_quote") or "").strip():
            cited_evidence.append(
                {
                    "kind": "skill",
                    "label": _clean_text(sk.get("skill_name") or sk.get("skill_key"), limit=48),
                    "verdict": sk.get("verdict"),
                    "quote": _clean_text(sk.get("evidence_quote"), limit=120),
                }
            )
    coaching_titles = [
        _clean_text(cp.get("title"), limit=80)
        for cp in (report.get("coaching_plan") or [])[:3]
        if isinstance(cp, Mapping) and cp.get("title")
    ]
    rag_titles = [
        _clean_text(m.get("title"), limit=80)
        for m in list(rag_matches)[:3]
        if isinstance(m, Mapping) and m.get("title")
    ]
    return {
        "exam_id": exam_id,
        "pack_id": pack_id,
        "model": model,
        "score": score,
        "readiness_level": report.get("readiness_level"),
        "summary": _clean_text(summary, limit=600),
        "turns": len(answered_turns),
        "transcript_turns": turn_excerpts,
        "cited_evidence": _bounded_list_by_bytes(cited_evidence, max_bytes=1400),
        "coaching_plan_titles": coaching_titles,
        "rag_reference_titles": rag_titles,
    }


def build_study_chat_snapshot(
    *,
    turn: Mapping[str, Any],
    trace: Mapping[str, Any],
    content: str,
    message_id: int,
) -> dict[str, Any]:
    """Build bounded study_chat Online Judge snapshot with source excerpts, tool outputs & device_status."""
    row = turn.get("row")
    calls = [c for c in (trace.get("calls") or []) if isinstance(c, Mapping)]
    last_call = calls[-1] if calls else {}
    react = trace.get("agent_react") if isinstance(trace.get("agent_react"), Mapping) else {}
    steps = [s for s in (react.get("steps") or []) if isinstance(s, Mapping)]
    err_steps = [s for s in steps if s.get("status") == "error"]
    sources = [s for s in (turn.get("sources") or []) if isinstance(s, Mapping)]

    evidence_excerpts = _bounded_list_by_bytes(
        [
            {
                "kind": str(s.get("kind") or "")[:40],
                "label": _clean_text(s.get("label") or s.get("title") or s.get("kind"), limit=80),
                "excerpt": _clean_text(s.get("text") or s.get("excerpt") or s.get("content"), limit=260),
            }
            for s in sources[:6]
        ],
        max_bytes=2000,
    )
    total_tool_elapsed_ms = sum(max(0, int(round(float(s.get("elapsed_ms") or 0)))) for s in steps)
    truncated_tool_count = sum(1 for s in steps if bool(s.get("truncated")))
    tool_outputs: list[dict[str, Any]] = []
    for s in steps[:6]:
        err_code = str(s.get("error_code") or "").strip()
        elapsed_ms = int(round(float(s.get("elapsed_ms") or 0)))
        was_truncated = bool(s.get("truncated"))
        item: dict[str, Any] = {
            "tool": s.get("tool"),
            "tool_target": s.get("tool_target") or s.get("tool"),
            "status": s.get("status"),
            "round": s.get("round"),
            "elapsed_ms": elapsed_ms,
            "truncated": was_truncated,
        }
        if err_code:
            item["error_code"] = err_code
        if err_code.upper() not in SECRET_ERROR_CODES:
            arg_prev = redact_telemetry_text(s.get("arguments_preview"), max_len=180)
            res_prev_full = redact_telemetry_text(s.get("result_preview"), max_len=MAX_TELEMETRY_RESULT_CHARS + 1)
            snap_clipped = len(res_prev_full) > MAX_TELEMETRY_RESULT_CHARS
            res_prev = (res_prev_full[: max(1, MAX_TELEMETRY_RESULT_CHARS - 1)] + "…") if snap_clipped else res_prev_full
            preview_truncated = bool(s.get("preview_truncated")) or snap_clipped or _looks_truncated_preview(res_prev)
            if arg_prev:
                item["arguments_preview"] = arg_prev
            tool_name_str = str(s.get("tool") or "")
            is_placeholder = res_prev == _LEGACY_PLACEHOLDER_RESULT or (
                not res_prev
                and s.get("status") == "ok"
                and not tool_name_str.startswith("render_")
                and tool_name_str != "update_plan"
            )
            if is_placeholder:
                item["placeholder_preview"] = True
            elif res_prev:
                item["result_preview"] = res_prev
                if preview_truncated:
                    item["preview_truncated"] = True
        tool_outputs.append(item)

    bounded_tool_outputs = _bounded_list_by_bytes(tool_outputs, max_bytes=_TOOL_OUTPUTS_MAX_BYTES)
    omitted_tool_outputs_count = max(0, len(steps) - len(bounded_tool_outputs))

    paired = tuple(turn.get("paired_devices") or ())
    online = turn.get("online_devices")
    device_status = {
        "online_wss": bool(turn.get("online_wss", False)),
        "paired_count": len(paired),
        "online_count": len(online or ()),
        "policy_mode": str(turn.get("policy_mode") or "workspace"),
        "authorized_roots_count": len(turn.get("authorized_roots") or ()),
        "managed_repos_count": len(turn.get("managed_repos") or ()),
    }

    coach_obj = turn.get("coach") if isinstance(turn.get("coach"), Mapping) else {}
    sc_raw = coach_obj.get("study_context") if isinstance(coach_obj.get("study_context"), Mapping) else None
    study_ctx_snap = (
        {
            "note_id": sc_raw.get("note_id"),
            "note_title": _clean_text(sc_raw.get("note_title"), limit=120),
            "active_section_id": _clean_text(sc_raw.get("active_section_id"), limit=80),
            "selected_excerpt": _clean_text(sc_raw.get("selected_excerpt"), limit=260),
        }
        if sc_raw
        else None
    )

    injected_context: dict[str, Any] = {}
    pinned_card = _clean_text(turn.get("pinned_profile_card"), limit=1000)
    if pinned_card:
        injected_context["pinned_profile_card"] = pinned_card
    auto_recall = _clean_text(turn.get("auto_recall_text"), limit=600)
    if auto_recall:
        injected_context["auto_recall"] = auto_recall
    raw_core = turn.get("core_memories")
    if isinstance(raw_core, Sequence) and not isinstance(raw_core, (str, bytes)):
        core_items = _bounded_list_by_bytes(
            [{"type": _clean_text(m.get("type") or m.get("memory_type") or m.get("kind"), limit=40), "content": _clean_text(m.get("content") or m.get("text") or m.get("summary"), limit=180)} for m in list(raw_core)[:4] if isinstance(m, Mapping)],
            max_bytes=700,
        )
        if core_items:
            injected_context["core_memories"] = core_items
    raw_dossiers = turn.get("project_dossier_summary")
    if isinstance(raw_dossiers, Sequence) and not isinstance(raw_dossiers, (str, bytes)):
        dossier_rows: list[dict[str, Any]] = []
        for d in list(raw_dossiers)[:3]:
            if not isinstance(d, Mapping):
                continue
            raw_f = d.get("findings")
            f_seq = list(raw_f)[:3] if (isinstance(raw_f, Sequence) and not isinstance(raw_f, (str, bytes))) else []
            dossier_rows.append({
                "name": _clean_text(d.get("name"), limit=80),
                "summary": _clean_text(d.get("summary") or d.get("description"), limit=200),
                "findings": [_clean_text(f.get("title"), limit=80) for f in f_seq if isinstance(f, Mapping) and f.get("title")],
            })
        dossier_items = _bounded_list_by_bytes(dossier_rows, max_bytes=700)
        if dossier_items:
            injected_context["project_dossiers"] = dossier_items
    if isinstance(turn.get("curriculum_summary"), Mapping):
        curr_snap = _sanitize_bounded_obj(turn.get("curriculum_summary"), max_bytes=350)
        if curr_snap:
            injected_context["curriculum_summary"] = curr_snap
    raw_atts = coach_obj.get("context_attachments")
    if isinstance(raw_atts, Sequence) and not isinstance(raw_atts, (str, bytes)):
        att_rows = [
            {"filename": _clean_text(a.get("filename") or a.get("name"), limit=80), "kind": _clean_text(a.get("kind"), limit=32), "excerpt": _clean_text(a.get("text") or a.get("content") or a.get("summary"), limit=240)}
            for a in list(raw_atts)[:4] if isinstance(a, Mapping)
        ]
        if att_items := _bounded_list_by_bytes(att_rows, max_bytes=1200):
            injected_context["context_attachments"] = att_items
    raw_imgs = turn.get("ephemeral_image_attachments") or coach_obj.get("image_attachments")
    if isinstance(raw_imgs, Sequence) and not isinstance(raw_imgs, (str, bytes)) and len(raw_imgs) > 0:
        injected_context["image_attachments"] = [_clean_text(im.get("filename") or "image", limit=80) for im in list(raw_imgs)[:4] if isinstance(im, Mapping)] or [f"{len(raw_imgs)} image(s)"]
    raw_turns = (turn.get("request_data") or {}).get("turns") if isinstance(turn.get("request_data"), Mapping) else turn.get("turns")
    if isinstance(raw_turns, Sequence) and not isinstance(raw_turns, (str, bytes)):
        prior_rows = [{"speaker": _clean_text(t.get("speaker") or t.get("role"), limit=16), "text": _clean_text(t.get("text") or t.get("content"), limit=200)} for t in list(raw_turns)[-2:] if isinstance(t, Mapping)]
        if prior_items := _bounded_list_by_bytes(prior_rows, max_bytes=800):
            injected_context["prior_turns"] = prior_items

    # Keep reply <= 2500 chars (<= 7500 UTF-8 bytes) so enqueue_rsi_eval_job's 8192B cap never silently truncates CJK replies.
    scrubbed_full = _clean_text(content, limit=16_000)
    reply_total_chars = len(scrubbed_full)
    reply_truncated = reply_total_chars > 2500
    reply_text = (scrubbed_full[:2499] + "…") if reply_truncated else scrubbed_full

    return {
        "session_id": getattr(row, "id", None),
        "message_id": message_id,
        "pack_id": turn.get("pack_id"),
        "action": turn.get("action"),
        "active_mode": "free" if getattr(row, "active_mode", None) in (None, "project") else getattr(row, "active_mode", None),
        "model": last_call.get("reported_model") or last_call.get("requested_model"),
        "question": _clean_text(turn.get("question"), limit=1000),
        "reply": reply_text,
        "reply_total_chars": reply_total_chars,
        "reply_truncated": reply_truncated,
        "source_count": len(sources),
        "source_labels": [_clean_text(s.get("label") or s.get("kind"), limit=80) for s in sources[:8]],
        "evidence_excerpts": evidence_excerpts,
        "tool_outputs": bounded_tool_outputs,
        "device_status": device_status,
        **({"study_context": study_ctx_snap} if study_ctx_snap else {}),
        "react": {
            "stop_reason": react.get("stop_reason"),
            "rounds_used": react.get("rounds_used"),
            "tool_calls_executed": react.get("tool_calls_executed"),
            "tool_error_count": len(err_steps),
            "total_tool_elapsed_ms": total_tool_elapsed_ms,
            "truncated_tool_count": truncated_tool_count,
            "included_tool_outputs_count": len(bounded_tool_outputs),
            "omitted_tool_outputs_count": omitted_tool_outputs_count,
            "tool_errors": [
                {
                    "tool": s.get("tool"),
                    "tool_target": s.get("tool_target") or s.get("tool"),
                    "error_code": s.get("error_code"),
                    "validation_fields": list(s.get("validation_fields") or ())[:4],
                    "round": s.get("round"),
                }
                for s in err_steps[:8]
            ],
        },
        "rag_diagnostics": (
            _sanitize_bounded_obj(trace.get("rag_diagnostics"), max_bytes=1500)
            if trace.get("rag_diagnostics") is not None
            else None
        ),
        **({"injected_context": injected_context} if injected_context else {}),
    }


__all__ = [
    "build_exam_generation_snapshot",
    "build_exam_scoring_snapshot",
    "build_study_chat_snapshot",
    "build_voice_report_snapshot",
]
