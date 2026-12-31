"""Transport-agnostic 5-stage Antigravity-grade Curriculum Author Engine.

Shared by:
1. Edge Daemon / CLI (`builtin` runner against local repository + BYOK LLM)
2. Cloud Backend (`concept_cloud` mode against Knowledge Library + Workspace BYOK/Server LLM)

Enforces strict anti-fake invariants:
- No template faking LLM: missing caller explicitly returns `generation_mode="degraded_no_llm"`.
- Ground-truth disk evidence ledger with 1-based line numbers + deterministic re-anchoring.
- Constant Prefix KV-Cache across Outline + Passes A/B/C/D + targeted self-healing repairs.
- Outer physical wall-clock and token fuses only.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import time
from typing import Any, Literal

from codekit.curriculum_author_prompts import (
    AUTHOR_SYSTEM_PROMPT,
    build_incremental_section_update_instruction,
    build_outline_instruction,
    build_pass_a_instruction,
    build_pass_b_instruction,
    build_pass_c_instruction,
    build_pass_d_cards_instruction,
    build_recon_prompt,
    build_repair_instruction,
    build_shared_context_message,
)
from codekit.curriculum_consulting_prompts import (
    CONSULTING_AUTHOR_SYSTEM_PROMPT,
    is_consulting_personalization,
)
from codekit.curriculum_blocks import parse_markdown_blocks
from codekit.curriculum_fuse import OuterFuseGuard, extract_json_object as _extract_json
from codekit.curriculum_tools import collect_repo_benchmarks, read_numbered_slice
from codekit.curriculum_validator import (
    auto_reanchor_code_walkthroughs,
    detect_lesson_drift,
    merge_updated_sections,
    sanitize_lesson_for_cloud_policy,
    validate_curriculum_lesson,
)
from codekit.fast_repo import build_zero_index_repo_map, fast_grep_repo

_OUTER_MD_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n([\s\S]*?)\n```\s*$", re.IGNORECASE)
_TOKEN_KEYWORDS_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")


@dataclass(frozen=True)
class AuthorLlmReply:
    ok: bool
    content: str = ""
    tokens_used: int = 0
    model: str = ""
    error: str | None = None
    error_code: str | None = None
    finish_reason: str | None = None
    reasoning_chars: int = 0


AuthorLlmCallable = Callable[[list[dict[str, Any]], int | None], Awaitable[AuthorLlmReply]]
AuthorProgressCallback = Callable[[str, str, int, dict[str, Any]], Awaitable[None]]


@dataclass
class AuthorEngineTelemetry:
    generation_mode: Literal["real_llm", "degraded_no_llm"] = "real_llm"
    llm_calls: int = 0
    tokens_used: int = 0
    repair_rounds: int = 0
    reanchored_blocks: int = 0
    model: str = ""
    elapsed_s: float = 0.0
    stage_timings: dict[str, float] = field(default_factory=dict)
    fuse_stopped: str | None = None


def _unwrap_markdown(raw: str) -> str:
    text = (raw or "").strip()
    m = _OUTER_MD_FENCE_RE.match(text)
    if m:
        return m.group(1).strip()
    return text


def _extract_h2_section_map(markdown: str) -> dict[str, str]:
    parsed = parse_markdown_blocks(markdown)
    lines = parsed["lines"]
    out: dict[str, str] = {}
    for sec in parsed["sections"]:
        if sec["level"] == 2:
            out[sec["section_id"]] = "\n".join(lines[sec["start_idx"] : sec["end_idx"]]).strip()
    return out


def _compact_walkthroughs_for_prompt(section_md: str) -> str:
    """Replace bulky verbatim code bodies with `__HYDRATE_FROM_DISK__` inside update prompts."""
    parsed = parse_markdown_blocks(section_md)
    lines = list(parsed["lines"])
    for blk in reversed(parsed["blocks"]):
        if blk["kind"] != "code-walkthrough":
            continue
        obj = deepcopy(blk["obj"])
        if isinstance(obj.get("code_ref"), dict) and obj["code_ref"].get("path"):
            obj["code"] = "__HYDRATE_FROM_DISK__"
            lines[blk["fence_start_idx"] : blk["fence_end_idx"] + 1] = [
                "```code-walkthrough",
                *json.dumps(obj, ensure_ascii=False, indent=2).splitlines(),
                "```",
            ]
    return "\n".join(lines)


async def _emit(cb: AuthorProgressCallback | None, stage: str, message: str, pct: int, extra: dict[str, Any] | None = None) -> None:
    if cb is not None:
        await cb(stage, message, pct, extra or {})


async def author_curriculum_lesson(
    *,
    llm_caller: AuthorLlmCallable | None,
    mode: Literal["create", "update", "concept_cloud"],
    topic: str,
    external_key: str,
    domain_id: str | None = None,
    topic_id: str | None = None,
    order_no: int | None = None,
    source_repo: str | None = None,
    repo_root: Path | str | None = None,
    library_chunks: list[dict[str, Any]] | None = None,
    personalization_packet: dict[str, Any] | None = None,
    existing_lesson: dict[str, Any] | None = None,
    focus_paths: list[str] | None = None,
    user_instructions: str = "",
    base_sha: str | None = None,
    source_disclosure_allowed: bool = True,
    progress_cb: AuthorProgressCallback | None = None,
    fuse: Any | None = None,
    wall_fuse_seconds: float = 600.0,
    token_fuse: int = 900_000,
    max_repair_rounds: int | None = None,
    max_parallel_passes: int = 4,
) -> dict[str, Any]:
    """Run the full 5-stage curriculum authoring pipeline governed by a single outer TurnFuse."""
    t0 = time.monotonic()
    telemetry = AuthorEngineTelemetry()
    pers = personalization_packet or {}

    if llm_caller is None:
        telemetry.generation_mode = "degraded_no_llm"
        telemetry.elapsed_s = round(time.monotonic() - t0, 2)
        return {
            "ok": False,
            "generation_mode": "degraded_no_llm",
            "error": "No available LLM credentials/caller configured for curriculum authoring (degraded_no_llm).",
            "lesson": None,
            "validation": {"ok": False, "errors": ["degraded_no_llm"]},
            "drift_report": None,
            "stale_memory_proposals": [],
            "telemetry": telemetry.__dict__,
        }

    resolved_root = Path(repo_root).resolve() if repo_root is not None else None
    val_mode: Literal["repo_lesson", "concept_lesson", "capstone", "plan_doc"] = (
        "concept_lesson" if (mode == "concept_cloud" or resolved_root is None) else "repo_lesson"
    )

    guard = OuterFuseGuard(fuse=fuse, started_at=t0, fallback_wall_seconds=wall_fuse_seconds, fallback_token_fuse=token_fuse)

    async def check_fuse() -> str | None:
        if reason := await guard.check(telemetry.tokens_used):
            telemetry.fuse_stopped = reason
            return reason
        return None

    sem = asyncio.Semaphore(max(1, min(int(max_parallel_passes), 4)))

    async def call_llm(messages: list[dict[str, Any]], max_tokens: int | None = None) -> AuthorLlmReply:
        if reason := await check_fuse():
            return AuthorLlmReply(ok=False, error=f"Outer fuse triggered: {reason}", error_code=reason)
        async with sem:
            if reason := await check_fuse():
                return AuthorLlmReply(ok=False, error=f"Outer fuse triggered: {reason}", error_code=reason)
            rem = guard.remaining_wall_seconds()
            if rem <= 0.5:
                telemetry.fuse_stopped = "wall_timeout"
                return AuthorLlmReply(ok=False, error="Outer wall fuse exhausted", error_code="wall_timeout")
            try:
                reply = await asyncio.wait_for(llm_caller(messages, max_tokens), timeout=rem)
            except TimeoutError:
                telemetry.fuse_stopped = "wall_timeout"
                return AuthorLlmReply(ok=False, error=f"LLM call exceeded remaining outer wall fuse ({rem:.1f}s)", error_code="wall_timeout")
        telemetry.llm_calls += 1
        telemetry.tokens_used += max(0, int(reply.tokens_used or 0))
        if reply.model:
            telemetry.model = reply.model
        return reply

    # ── Stage 1: Ground-Truth Evidence Collection & Drift Detection ───────────
    s1_t0 = time.monotonic()
    await _emit(progress_cb, "recon", "探测源码/知识库证据与漂移状态", 10)
    drift_report: dict[str, Any] | None = None
    selected_paths: list[str] = [p.strip().replace("\\", "/") for p in (focus_paths or []) if p and p.strip()]
    benchmark_candidates: list[str] = []

    if mode == "update" and existing_lesson and resolved_root is not None:
        drift_report = detect_lesson_drift(existing_lesson, resolved_root, base_sha=base_sha)
        for p in drift_report.get("referenced_files") or []:
            if p not in selected_paths:
                selected_paths.append(p)

    if resolved_root is not None:
        repo_map = build_zero_index_repo_map(resolved_root, max_depth=3, limit=180)
        grep_hits: list[dict[str, Any]] = []
        search_terms = [w for w in _TOKEN_KEYWORDS_RE.findall(f"{topic} {external_key}") if len(w) >= 3][:4]
        for term in search_terms:
            res = fast_grep_repo(resolved_root, term, limit=15)
            for m in res.get("matches") or []:
                grep_hits.append({"term": term, "path": m.get("path"), "line": m.get("line"), "text": str(m.get("text") or "")[:120]})

        if len(selected_paths) < 5:
            recon_msgs = build_recon_prompt(
                topic=topic,
                user_instructions=user_instructions,
                repo_map=repo_map,
                grep_hits=grep_hits,
                focus_paths=selected_paths,
                personalization_summary={"target_role": pers.get("target_role"), "level": pers.get("level")},
            )
            recon_reply = await call_llm(recon_msgs)
            if recon_reply.ok:
                recon_obj = _extract_json(recon_reply.content) or {}
                for item in recon_obj.get("selected_files") or []:
                    if isinstance(item, dict) and item.get("path"):
                        p = str(item["path"]).strip().replace("\\", "/")
                        if p not in selected_paths:
                            selected_paths.append(p)
                benchmark_candidates = [str(x) for x in (recon_obj.get("benchmark_files") or []) if isinstance(x, str)]

        if not selected_paths:
            for hit in grep_hits:
                p = str(hit.get("path") or "")
                if p and p not in selected_paths:
                    selected_paths.append(p)
                if len(selected_paths) >= 8:
                    break

        code_slices: list[dict[str, Any]] = []
        for rel in selected_paths[:12]:
            sl = read_numbered_slice(resolved_root, rel, start_line=1, max_lines=180)
            if sl is not None:
                code_slices.append(sl)
        benchmarks = collect_repo_benchmarks(resolved_root, benchmark_candidates, topic)
        evidence_ledger: dict[str, Any] = {
            "repo_root_name": source_repo or resolved_root.name,
            "code_slices": code_slices,
            "benchmarks": benchmarks,
            "library_chunks": (library_chunks or [])[:12],
        }
    else:
        evidence_ledger = {
            "repo_root_name": source_repo or "",
            "code_slices": [],
            "benchmarks": [],
            "library_chunks": (library_chunks or [])[:20],
        }
    telemetry.stage_timings["recon_s"] = round(time.monotonic() - s1_t0, 2)

    # Constant Prefix shared across Outline, Passes A/B/C/D, and Repairs for KV-Cache hits!
    system_prompt = (
        CONSULTING_AUTHOR_SYSTEM_PROMPT
        if is_consulting_personalization(pers)
        else AUTHOR_SYSTEM_PROMPT
    )
    shared_prefix: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        build_shared_context_message(
            mode=mode,
            topic=topic,
            external_key=external_key,
            domain_id=domain_id,
            topic_id=topic_id,
            source_repo=source_repo,
            user_instructions=user_instructions,
            personalization_packet=pers,
            evidence_ledger=evidence_ledger,
        ),
    ]

    # ── Stage 2 & 3: Outline + Multi-Section Drafting (or Surgical Update) ────
    s2_t0 = time.monotonic()
    stale_memory_proposals: list[dict[str, Any]] = []
    lesson: dict[str, Any]

    if mode == "update" and existing_lesson:
        await _emit(progress_cb, "update_plan", "定位漂移章节并制定最小增量改写计划", 25)
        lesson = deepcopy(existing_lesson)
        lesson, pre_adj = auto_reanchor_code_walkthroughs(lesson, resolved_root)
        telemetry.reanchored_blocks += len(pre_adj)
        if resolved_root is not None:
            drift_report = detect_lesson_drift(lesson, resolved_root, base_sha=base_sha)

        existing_secs = _extract_h2_section_map(str(lesson.get("body_markdown") or ""))
        target_sids = list((drift_report or {}).get("drifted_section_ids") or [])
        if not target_sids:
            # No code drift, refresh code_flow + interview/retake personalization when user asked to update
            for cand in ("code_flow", "interview", "pitfalls"):
                if cand in existing_secs:
                    target_sids.append(cand)
            if not target_sids and existing_secs:
                target_sids = [next(iter(existing_secs.keys()))]
        # Always check if coach_retake_card section should reflect fresh habits/memories
        if pers.get("pinned_habits") or pers.get("weakness_signals"):
            for sid, content in existing_secs.items():
                if "coach_retake_card" in content and sid not in target_sids:
                    target_sids.append(sid)

        updated_map: dict[str, str] = {}
        err_by_sec: dict[str, list[str]] = {}
        for item in ((drift_report or {}).get("validation") or {}).get("error_items") or []:
            sid = item.get("section_id")
            if sid:
                err_by_sec.setdefault(sid, []).append(item["message"])

        valid_targets = [sid for sid in target_sids if sid in existing_secs]
        await _emit(progress_cb, "draft_update", f"并发增量更新 {len(valid_targets)} 个漂移/个性化章节", 42)

        async def _update_one(sid: str) -> tuple[str, AuthorLlmReply]:
            reasons = err_by_sec.get(sid) or ["对齐最新源码与个人学习画像"]
            upd_msg = build_incremental_section_update_instruction(
                section_id=sid,
                existing_section_md=_compact_walkthroughs_for_prompt(existing_secs[sid]),
                drift_reasons=reasons,
                user_instructions=user_instructions,
            )
            return sid, await call_llm([*shared_prefix, {"role": "user", "content": upd_msg}])

        outline_stub = json.dumps({"title": lesson.get("title"), "updated_sections": valid_targets}, ensure_ascii=False)
        cards_coro = call_llm(
            [*shared_prefix, {"role": "user", "content": build_pass_d_cards_instruction(external_key=external_key, outline_json=outline_stub, existing_cards=lesson.get("cards") or [])}],
        )
        gathered = await asyncio.gather(*(_update_one(sid) for sid in valid_targets), cards_coro)
        upd_results = gathered[:-1]
        cards_reply = gathered[-1]
        for sid, reply in upd_results:
            if reply.ok and reply.content.strip():
                updated_map[sid] = _unwrap_markdown(reply.content)

        if updated_map:
            lesson["body_markdown"] = merge_updated_sections(str(lesson.get("body_markdown") or ""), updated_map)

        await _emit(progress_cb, "draft_cards", "合并更新后的 SRS 闪卡并审计陈旧记忆", 78)
        if cards_reply.ok:
            cards_obj = _extract_json(cards_reply.content) or {}
            if isinstance(cards_obj.get("cards"), list) and cards_obj["cards"]:
                old_by_key = {str(c.get("external_card_key")): c for c in (lesson.get("cards") or []) if isinstance(c, dict) and c.get("external_card_key")}
                new_cards = [c for c in cards_obj["cards"] if isinstance(c, dict)]
                new_keys = {str(c.get("external_card_key")) for c in new_cards}
                for old_k, old_c in old_by_key.items():
                    if old_k not in new_keys:
                        new_cards.append(old_c)
                lesson["cards"] = new_cards[:40]
            if isinstance(cards_obj.get("stale_memory_proposals"), list):
                stale_memory_proposals = [p for p in cards_obj["stale_memory_proposals"] if isinstance(p, dict)]
    else:
        await _emit(progress_cb, "outline", "规划五段式精讲大纲并预热前缀缓存", 22)
        outline_reply = await call_llm([*shared_prefix, {"role": "user", "content": build_outline_instruction(mode=mode)}])
        if not outline_reply.ok:
            telemetry.elapsed_s = round(time.monotonic() - t0, 2)
            return {
                "ok": False,
                "generation_mode": "real_llm",
                "error": f"Outline generation failed: {outline_reply.error}",
                "lesson": None,
                "validation": {"ok": False, "errors": [outline_reply.error or "outline_failed"]},
                "drift_report": drift_report,
                "stale_memory_proposals": [],
                "telemetry": telemetry.__dict__,
            }
        outline_obj = _extract_json(outline_reply.content) or {"title": topic}
        if isinstance(outline_obj.get("stale_memory_proposals"), list):
            stale_memory_proposals.extend(p for p in outline_obj["stale_memory_proposals"] if isinstance(p, dict))
        outline_json = json.dumps(outline_obj, ensure_ascii=False, indent=2)

        # Prefix KV-Cache is now warm from Stage 2 outline -> fan out 4 independent passes in parallel!
        await _emit(progress_cb, "draft_parallel", "四路并行撰写痛点原理、源码走读、踩坑面试与 SRS 闪卡（共享热前缀缓存）", 45)
        rep_a, rep_b, rep_c, rep_d = await asyncio.gather(
            call_llm([*shared_prefix, {"role": "user", "content": build_pass_a_instruction(outline_json, mode=mode)}]),
            call_llm([*shared_prefix, {"role": "user", "content": build_pass_b_instruction(outline_json, mode=mode)}]),
            call_llm([*shared_prefix, {"role": "user", "content": build_pass_c_instruction(outline_json)}]),
            call_llm([*shared_prefix, {"role": "user", "content": build_pass_d_cards_instruction(external_key=external_key, outline_json=outline_json)}]),
        )

        for label, rep in (("pass_a", rep_a), ("pass_b", rep_b), ("pass_c", rep_c), ("pass_d", rep_d)):
            if not rep.ok:
                telemetry.elapsed_s = round(time.monotonic() - t0, 2)
                return {
                    "ok": False,
                    "generation_mode": "real_llm",
                    "error": f"Drafting {label} failed: {rep.error}",
                    "lesson": None,
                    "validation": {"ok": False, "errors": [rep.error or f"{label}_failed"]},
                    "drift_report": drift_report,
                    "stale_memory_proposals": stale_memory_proposals,
                    "telemetry": telemetry.__dict__,
                }

        cards_obj = _extract_json(rep_d.content) or {}
        if isinstance(cards_obj.get("stale_memory_proposals"), list):
            seen_ids = {(p.get("memory_id"), p.get("memory_key")) for p in stale_memory_proposals}
            for p in cards_obj["stale_memory_proposals"]:
                if isinstance(p, dict) and (p.get("memory_id"), p.get("memory_key")) not in seen_ids:
                    stale_memory_proposals.append(p)
                    seen_ids.add((p.get("memory_id"), p.get("memory_key")))

        body_parts = [_unwrap_markdown(rep_a.content), _unwrap_markdown(rep_b.content), _unwrap_markdown(rep_c.content)]
        lesson = {
            "external_key": external_key,
            "title": str(outline_obj.get("title") or topic)[:160],
            "domain_id": domain_id,
            "topic_id": str(topic_id or external_key)[:80],
            "order_no": order_no,
            "source_repo": source_repo,
            "body_markdown": "\n\n---\n\n".join(p for p in body_parts if p).strip() + "\n",
            "cards": [c for c in (cards_obj.get("cards") or []) if isinstance(c, dict)][:40],
        }
    telemetry.stage_timings["draft_s"] = round(time.monotonic() - s2_t0, 2)

    # ── Stage 4: Deterministic Auto-Reanchor + Validate + Self-Healing Loop ───
    s4_t0 = time.monotonic()
    await _emit(progress_cb, "verify", "执行磁盘源码逐行校验与区块合规检查", 86)
    lesson, adj = auto_reanchor_code_walkthroughs(lesson, resolved_root)
    telemetry.reanchored_blocks += len(adj)
    validation = validate_curriculum_lesson(lesson, resolved_root, mode=val_mode, check_disk=resolved_root is not None)

    seen_err_sigs: set[tuple[str, ...]] = set()
    r_idx = 0
    while not validation["ok"]:
        if max_repair_rounds is not None and r_idx >= max(0, int(max_repair_rounds)):
            break
        if await check_fuse() is not None:
            break
        cur_err_sig = tuple(sorted(str(e) for e in (validation.get("errors") or [])))
        if cur_err_sig in seen_err_sigs:
            telemetry.fuse_stopped = "zero_progress"
            break
        seen_err_sigs.add(cur_err_sig)
        telemetry.repair_rounds += 1
        await _emit(
            progress_cb,
            "repair",
            f"第 {r_idx + 1} 轮定点自愈修复（剩余 {len(validation['errors'])} 项校验错误）",
            min(96, 88 + r_idx * 4),
            {"error_count": len(validation["errors"])},
        )
        r_idx += 1
        sec_map = _extract_h2_section_map(str(lesson.get("body_markdown") or ""))
        errs_by_sec: dict[str, list[str]] = {}
        global_errs: list[str] = []
        for it in validation["error_items"]:
            sid = it.get("section_id")
            if sid and (sid == "__cards__" or sid in sec_map):
                errs_by_sec.setdefault(sid, []).append(it["message"])
            else:
                global_errs.append(it["message"])

        # Attach global missing-block errors to the most natural target section
        if global_errs and sec_map:
            fallback_sid = list(sec_map.keys())[-1]
            errs_by_sec.setdefault(fallback_sid, []).extend(global_errs)

        repaired_sections: dict[str, str] = {}

        async def _repair_one(sid: str, cur_content: str, msgs: list[str]) -> tuple[str, AuthorLlmReply]:
            rep_prompt = build_repair_instruction(section_id=sid, current_content=cur_content, error_messages=msgs)
            return sid, await call_llm([*shared_prefix, {"role": "user", "content": rep_prompt}])

        cards_json = json.dumps(lesson.get("cards") or [], ensure_ascii=False, indent=2)
        repair_items = [
            (sid, cards_json if sid == "__cards__" else sec_map[sid], msgs)
            for sid, msgs in errs_by_sec.items() if sid == "__cards__" or sid in sec_map
        ]
        for sid, rep in await asyncio.gather(*(_repair_one(s, c, m) for s, c, m in repair_items)):
            if not rep.ok:
                continue
            if sid == "__cards__":
                parsed_c = _extract_json(rep.content) or {}
                if isinstance(parsed_c.get("cards"), list) and parsed_c["cards"]:
                    repaired_cards = [c for c in parsed_c["cards"] if isinstance(c, dict)]
                    if mode == "update" and isinstance(existing_lesson, dict):
                        seen_keys = {str(c.get("external_card_key") or "") for c in repaired_cards}
                        for pc in existing_lesson.get("cards") or []:
                            if isinstance(pc, dict) and pc.get("external_card_key") and str(pc["external_card_key"]) not in seen_keys:
                                repaired_cards.append(pc)
                    lesson["cards"] = repaired_cards[:40]
            elif rep.content.strip():
                repaired_sections[sid] = _unwrap_markdown(rep.content)

        if repaired_sections:
            lesson["body_markdown"] = merge_updated_sections(str(lesson.get("body_markdown") or ""), repaired_sections)
        lesson, adj2 = auto_reanchor_code_walkthroughs(lesson, resolved_root)
        telemetry.reanchored_blocks += len(adj2)
        validation = validate_curriculum_lesson(lesson, resolved_root, mode=val_mode, check_disk=resolved_root is not None)
    telemetry.stage_timings["verify_repair_s"] = round(time.monotonic() - s4_t0, 2)

    # ── Stage 5: Privacy Sanitization & Final Receipt ─────────────────────────
    await _emit(progress_cb, "finalize", "执行隐私脱敏与交付物封装", 96)
    sanitized = sanitize_lesson_for_cloud_policy(lesson, source_disclosure_allowed=source_disclosure_allowed)
    validation = validate_curriculum_lesson(
        sanitized,
        resolved_root,
        mode=val_mode,
        check_disk=resolved_root is not None,
        allow_redacted_code=not source_disclosure_allowed,
    )
    telemetry.elapsed_s = round(time.monotonic() - t0, 2)

    return {
        "ok": bool(validation["ok"]),
        "generation_mode": "real_llm",
        "error": None if validation["ok"] else f"Validation failed with {len(validation['errors'])} error(s).",
        "lesson": sanitized,
        "validation": validation,
        "drift_report": drift_report,
        "stale_memory_proposals": stale_memory_proposals,
        "telemetry": telemetry.__dict__,
    }


__all__ = [
    "AuthorEngineTelemetry",
    "AuthorLlmCallable",
    "AuthorLlmReply",
    "AuthorProgressCallback",
    "author_curriculum_lesson",
]
