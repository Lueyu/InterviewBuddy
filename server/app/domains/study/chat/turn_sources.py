"""Parallel evidence collection for one turn with isolated read sessions."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from sqlalchemy import select

from app.domains.study.chat.channels import PROJECT_EVIDENCE_TIMEOUT_SECONDS
from app.domains.study.chat.nl_context_resolver import fetch_inline_url_sources
from app.domains.study.chat.turn_memory import (
    _fetch_turn_memory,
    _load_project_dossier_summary,
    _readonly_gather_session,
)
from app.models.jd import JdSource
from app.platform.i18n.core import message as localized_message


async def _gather_sources(session, turn, timeout, save):
    """Collect project code evidence, active memories, and optional JD concurrently using isolated sessions."""
    from app.domains.study.project_evidence import collect_project_evidence

    gather_started = time.perf_counter()
    question = turn["question"]
    action = turn["action"]
    project_id = turn["project_id"]
    row = turn["row"]
    history = turn["history"]
    prior = turn["prior"]
    sources = turn["sources"]
    isolate_import = bool(turn.get("isolate_new_project_import"))
    project_task = (
        not isolate_import
        and (
            action in ("project", "improve")
            or bool(turn.get("nl_bound_project_id"))
            or (
                project_id
                and (
                    action in ("mechanism", "diagram", "why", "interview")
                    or any(s in ("grill", "mianjing", "review", "repo", "sysdesign", "project", "star", "postmortem") for s in (turn.get("active_skills") or ()))
                    or re.search(r"项目|代码|文件|调用链|project|source code|file|call chain", question, re.I)
                )
            )
        )
    )
    is_voice_companion = bool(turn.get("is_voice_companion"))
    need_project_fetch = bool(project_task and project_id)
    need_dossier_fetch = bool(
        not isolate_import
        and (turn.get("project_relevant") or is_voice_companion)
        and turn.get("has_unarchived_projects")
        and not turn.get("nl_ambiguous_projects")
    )
    need_voice_cards_fetch = bool(is_voice_companion and not isolate_import)
    need_jd_fetch = action == "jd" or is_voice_companion
    exam_review = turn.get("exam_review") if isinstance(turn.get("exam_review"), dict) else None
    need_exam_fetch = bool(exam_review and isinstance(exam_review.get("exam_id"), int))
    concurrent_branches = (
        1
        + int(need_project_fetch)
        + int(need_dossier_fetch)
        + int(need_voice_cards_fetch)
        + int(need_jd_fetch)
        + int(need_exam_fetch)
    )
    use_parallel = concurrent_branches > 1

    if project_task:
        await save("retrieving")
        subject = question
        if len(question) < 24:
            previous_questions = [m.content[:200] for m in history[1:5] if m.role == "user"]
            subject = " ".join([question, *previous_questions[:2]])

    skill_ids = row.context.get("skill_ids", [])

    async def _fetch_project():
        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            edge_kwargs = {"online_wss": True} if turn.get("online_wss") else {}
            return await asyncio.wait_for(
                collect_project_evidence(sub, row.workspace_id, skill_ids, project_id, subject, **edge_kwargs),
                timeout=min(PROJECT_EVIDENCE_TIMEOUT_SECONDS, timeout),
            )

    async def _fetch_memory_and_tail():
        from app.domains.study.coach_contract import load_twin_turn_tail_context

        layered = await _fetch_turn_memory(session, turn, use_parallel=use_parallel)
        recalled_ids_inner = [
            int(mid)
            for mid in ((layered or {}).get("recalled_ids") or [])
            if isinstance(mid, int) and not isinstance(mid, bool)
        ]
        core_ids_inner = [
            int(mid)
            for mid in ((layered or {}).get("core_ids") or [])
            if isinstance(mid, int) and not isinstance(mid, bool)
        ]
        seed_ids = recalled_ids_inner or core_ids_inner[:3]
        t_tail = time.perf_counter()
        try:
            async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
                tail = await load_twin_turn_tail_context(
                    sub, row, question, preloaded_memory_ids=seed_ids, exclude_project_context=isolate_import
                )
        finally:
            branch_timings["twin_tail"] = round((time.perf_counter() - t_tail) * 1000, 2)
        return layered, tail

    async def _fetch_dossier():
        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            return await _load_project_dossier_summary(sub, row.workspace_id, project_id=project_id)

    async def _fetch_jd():
        from app.domains.study.voice.companion import load_active_workspace_jd

        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            if is_voice_companion:
                return await load_active_workspace_jd(sub, row.workspace_id)
            stmt = select(JdSource).where(JdSource.workspace_id == row.workspace_id)
            return await sub.scalar(stmt.order_by(JdSource.created_at.desc(), JdSource.id.desc()).limit(1))

    async def _fetch_voice_cards():
        from app.domains.study.voice.companion import load_voice_companion_project_cards

        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            return await load_voice_companion_project_cards(sub, row.workspace_id, project_id=project_id)

    async def _fetch_exam():
        from app.domains.study.exam_context import load_exam_review_sources

        items = exam_review.get("items") if isinstance(exam_review.get("items"), list) and exam_review["items"] else [exam_review]
        async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
            merged_excerpts: list[dict[str, Any]] = []
            seen_refs: set[tuple[Any, Any]] = set()
            for item in items[:4]:
                eid = item.get("exam_id") if isinstance(item, dict) else None
                if not isinstance(eid, int) or eid <= 0:
                    continue
                part = await load_exam_review_sources(
                    sub,
                    row.workspace_id,
                    eid,
                    order_no=item.get("order_no"),
                    rubric_criterion=item.get("rubric_criterion"),
                )
                for src in part:
                    ref_key = (src.get("kind"), src.get("id"))
                    if ref_key not in seen_refs:
                        seen_refs.add(ref_key)
                        merged_excerpts.append(src)
            return merged_excerpts

    branch_timings: dict[str, float] = {}

    async def _timed_branch(branch_key: str, coro):
        t0 = time.perf_counter()
        try:
            return await coro
        finally:
            branch_timings[branch_key] = round((time.perf_counter() - t0) * 1000, 2)

    tasks: dict[str, Any] = {
        "memory": _timed_branch("memory", _fetch_memory_and_tail()),
    }
    if need_project_fetch:
        tasks["project"] = _timed_branch("project", _fetch_project())
    if need_dossier_fetch:
        tasks["dossier"] = _timed_branch("dossier", _fetch_dossier())
    if need_voice_cards_fetch:
        tasks["voice_cards"] = _timed_branch("voice_cards", _fetch_voice_cards())
    if need_jd_fetch:
        tasks["jd"] = _timed_branch("jd", _fetch_jd())
    if need_exam_fetch:
        tasks["exam"] = _timed_branch("exam", _fetch_exam())
    if "http://" in question.lower() or "https://" in question.lower():
        tasks["inline_urls"] = _timed_branch("inline_urls", fetch_inline_url_sources(question, skip_repo_urls=turn.get("skip_repo_urls")))

    keys = list(tasks)
    if len(keys) == 1:
        results = {keys[0]: await tasks[keys[0]]}
    else:
        raw_results = await asyncio.gather(*(tasks[k] for k in keys))
        results = dict(zip(keys, raw_results))

    if project_task:
        if need_project_fetch:
            found = results["project"]
            turn["sources"] = [s for s in sources if not s["kind"].startswith("project_")] + found[:16]
        else:
            sources.append({"kind": "project_gap", "id": 0, "label": localized_message("project.missing_label"),
                            "text": localized_message("project.select"), "provenance": "scope"})
    elif prior and not isolate_import:
        # Carry the exact previous citations when continuing in the same project.
        sources.extend(s for s in prior.sources or [] if (s["kind"].startswith("project_") or s["kind"] == "scope_gap") and
                       project_id and s not in sources)

    sources = turn["sources"]
    memory_layered, twin_tail_result = results["memory"] or ({}, {})
    memory_layered = memory_layered or {}
    core_memories = memory_layered.get("core_memories") or []
    memory_excerpts = memory_layered.get("recalled_excerpts") or []
    if memory_layered.get("retrieval_meta"):
        turn["memory_retrieval_meta"] = memory_layered["retrieval_meta"]
    if core_memories:
        turn["core_memories"] = core_memories
    if memory_excerpts:
        sources.extend(memory_excerpts)
    all_mem_ids = memory_layered.get("all_memory_ids") or [m["id"] for m in memory_excerpts if m.get("id")]
    recalled_ids_list = [
        int(mid) for mid in (memory_layered.get("recalled_ids") or [])
        if isinstance(mid, int) and not isinstance(mid, bool)
    ]
    core_ids_list = [
        int(mid) for mid in (memory_layered.get("core_ids") or [])
        if isinstance(mid, int) and not isinstance(mid, bool)
    ]
    trace_obj = turn["coach"].setdefault("trace", {})
    trace_obj["memory_context"] = {
        "injected_count": len(core_memories) + len(memory_excerpts),
        "core_count": len(core_memories),
        "core_tokens": int(memory_layered.get("core_tokens") or 0),
        "core_ids": core_ids_list,
        "recalled_ids": recalled_ids_list,
        "memory_ids": all_mem_ids,
        "deduped_auto_recall": True,
    }
    if need_jd_fetch:
        jd = results["jd"]
        if jd:
            sources.append({"kind": "jd", "id": jd.id, "label": jd.title, "text": jd.raw_text[:3500],
                            "date": jd.created_at.isoformat(), "provenance": "imported_jd"})
    if need_exam_fetch:
        exam_excerpts = results.get("exam") or []
        if exam_excerpts:
            sources.extend(exam_excerpts)
        trace_obj["exam_context"] = {
            "exam_id": exam_review.get("exam_id"), "order_no": exam_review.get("order_no"),
            "review_mode": exam_review.get("review_mode", "direct"), "injected_count": len(exam_excerpts),
        }
    if "dossier" in results and results["dossier"]:
        turn["project_dossier_summary"] = results["dossier"]
    if "voice_cards" in results and results["voice_cards"]:
        turn["voice_companion_project_cards"] = results["voice_cards"]
    if "inline_urls" in results and results["inline_urls"]:
        sources.extend(results["inline_urls"])
    if isinstance(twin_tail_result, dict):
        turn.update(twin_tail_result)
    gather_ms = round((time.perf_counter() - gather_started) * 1000, 2)
    trace_obj.setdefault("latency", {})["gather_sources_ms"] = gather_ms
    trace_obj["gather_mode"] = "parallel" if use_parallel else "single"
    trace_obj["gather_branches"] = branch_timings
