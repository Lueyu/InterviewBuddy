"""Edge-local Deep Code Scan (full + git-diff 1-hop incremental) & Live Code Evidence Subagent.

Invariants:
- Source code stays on the paired host; only grounded L1 citations (`path`, `line_start`, `line_end`, `symbol`)
  and optional privacy-scrubbed L2 bounded excerpts (<= 50 lines/ref, <= 300 lines/card or <= 150 lines/query)
  are returned to the cloud.
- Transient per-RPC `llm_config` (user's own cloud-stored Fernet BYOK or browser BYOK) is kept strictly in memory
  for the single run and is NEVER persisted to disk, keychain, SQLite, or logs.
- Zero fake/static fallback for Deep scans: missing LLM credentials fail closed with `BYOK_KEY_REQUIRED`.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from codekit import MAX_EXCERPT_LINES, build_deep_card, validate_project_card_v1
from codekit.card_builder import MAX_CARD_TOTAL_EXCERPT_LINES, _fit_card_size
from codekit.fast_repo import build_zero_index_repo_map
from codekit.sources import is_safe_source_path

from interviewbuddy_cli.edge_evidence_scope import (
    _GIT_HEX_SHA_RE,  # noqa: F401
    _LIVE_EVIDENCE_SYSTEM_PROMPT,
    _MAX_INCREMENTAL_FILES,  # noqa: F401
    MAX_EVIDENCE_EXCERPT_LINES,
    MAX_EVIDENCE_TOTAL_EXCERPT_LINES,
    _extract_grounded_excerpt,
    _find_zero_index_reverse_impact,  # noqa: F401
    _format_repo_map_text,
    _merge_incremental_card,
    _run_git_lines,  # noqa: F401
    _strip_ref_excerpts,
    build_ephemeral_llm_caller,
    compute_incremental_scope,
)
from interviewbuddy_cli.grill import _grounded_report, _verify_repo_evidence_refs
from interviewbuddy_cli.local_agent import (
    AgentBudgetFuse,
    LocalLlmCaller,
    run_local_deep_research_agent,
    run_local_react_loop,
)
from interviewbuddy_cli.local_agent_tools import LocalAgentContext
from interviewbuddy_cli.privacy_guard import (
    check_privacy_blocklist,
    scrub_outbound_payload,
)
from interviewbuddy_cli.research_sources import ResearchSources
from interviewbuddy_cli.state_db import ensure_ib_layout

DEEP_SCAN_WALL_FUSE_SECONDS = 900.0
DEEP_SCAN_TOKEN_FUSE = 900_000
LIVE_EVIDENCE_WALL_FUSE_SECONDS = 30.0
LIVE_EVIDENCE_TOKEN_FUSE = 45_000
TOOL_TIMEOUT_SECONDS = 15.0


async def run_edge_deep_scan(
    *,
    ib_home: Path,
    repo_root: Path,
    mode: str = "auto",
    base_commit_sha: str | None = None,
    previous_card: Mapping[str, Any] | None = None,
    allow_excerpts: bool = True,
    llm_config: Mapping[str, Any] | None = None,
    llm_caller: LocalLlmCaller | None = None,
    home_dir: Path | None = None,
    max_steps: int | None = None,
    max_wall_seconds: float = DEEP_SCAN_WALL_FUSE_SECONDS,
    max_total_tokens: int = DEEP_SCAN_TOKEN_FUSE,
    tool_timeout_seconds: float = TOOL_TIMEOUT_SECONDS,
    progress_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Run zero-index full or git-diff+1-hop incremental Autonomous Deep Scan locally; never falls back to static card."""
    t0 = time.perf_counter()
    resolved_home = ensure_ib_layout(ib_home)
    resolved_root = Path(repo_root).expanduser().resolve()

    async def _emit(stage: str, detail: str, extra: Mapping[str, Any] | None = None) -> None:
        if progress_callback is None:
            return
        payload = {"stage": stage, "detail": detail, **(dict(extra) if extra else {})}
        try:
            await progress_callback(payload)
        except Exception:
            pass

    chk = check_privacy_blocklist(resolved_root, home_dir=home_dir)
    if not chk.allowed:
        return {"ok": False, "error_code": "PRIVACY_BLOCKLIST", "message": chk.reason}
    if not resolved_root.is_dir():
        return {"ok": False, "error_code": "REPO_NOT_FOUND", "message": f"目录不存在：{resolved_root.name}"}

    caller = llm_caller
    model_name: str | None = "injected" if llm_caller is not None else None
    if caller is None:
        caller, model_name = build_ephemeral_llm_caller(llm_config, max_tokens=8192)
    if caller is None:
        return {
            "ok": False,
            "error_code": "BYOK_KEY_REQUIRED",
            "message": "深度代码扫描需要你自己的模型 API Key（已在「设置 → 模型」加密保存或本次请求自带）；未配置个人 Key，已拒绝降级为静态模板。",
        }

    await _emit("mapping", f"正在测绘仓库目录与 Git 热点：{resolved_root.name}", {"model": model_name or ""})

    def _map_and_scope() -> tuple[dict[str, Any], dict[str, Any]]:
        rmap = build_zero_index_repo_map(resolved_root, max_depth=3, limit=200)
        scope_out = compute_incremental_scope(resolved_root, None, base_commit_sha, home_dir=home_dir)
        return rmap, scope_out

    rmap, scope = await asyncio.to_thread(_map_and_scope)
    repomap_text = _format_repo_map_text(rmap)
    await _emit(
        "mapping",
        f"测绘完成：{int(rmap.get('total') or 0)} 个源码文件 · {len(rmap.get('hotspot_files') or ())} 个近期改动热点",
        {"total_files": int(rmap.get("total") or 0), "model": model_name or ""},
    )

    prev_is_deep = (
        isinstance(previous_card, Mapping)
        and str(previous_card.get("phase") or "").strip().lower() == "deep"
    )
    want_incremental = mode in ("incremental", "auto") and scope["can_incremental"] and prev_is_deep
    if want_incremental and scope["unchanged"]:
        cached_card = dict(previous_card)
        if not allow_excerpts:
            cached_card["decisions"] = _strip_ref_excerpts(list(cached_card.get("decisions") or ()), "citations")
            cached_card["weak_points"] = _strip_ref_excerpts(list(cached_card.get("weak_points") or ()), "evidence")
        await _emit("completed", "代码无变更，命中增量缓存（0 Token）", {"unchanged": True})
        return {
            "ok": True,
            "mode_used": "incremental",
            "unchanged": True,
            "commit_sha": scope["head_sha"],
            "branch": scope["branch"],
            "changed_files": [],
            "impacted_files": [],
            "card": cached_card,
            "llm_calls": 0,
            "tokens_used": 0,
            "model": model_name or "",
            "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }

    eff_mode = "incremental" if (want_incremental and scope["impacted_files"]) else "full"
    impacted_files = list(scope["impacted_files"]) if eff_mode == "incremental" else []
    await _emit(
        "exploring",
        (
            f"启动增量自主深挖（影响 {len(impacted_files)} 个文件）"
            if eff_mode == "incremental"
            else f"启动全量自主深挖：{resolved_root.name}（外层兜底 {int(max_wall_seconds // 60)}m / {max_total_tokens // 1000}k tokens）"
        ),
        {"mode": eff_mode, "impacted_count": len(impacted_files), "model": model_name or ""},
    )

    sources = ResearchSources()
    hint_lines = [f"[Zero-Index RepoMap & Hotspots]\n{repomap_text[:7500]}"] if repomap_text else []
    if eff_mode == "incremental" and impacted_files:
        hint_lines.insert(
            0,
            f"[Incremental Diff Scope]\nChanged files: {scope['changed_files']}\n"
            f"1-hop impacted files to re-audit: {impacted_files}\n"
            "Focus your reads and JSON report on these changed & 1-hop impacted files.",
        )
    attachments = (
        [{"name": "repomap_and_scope.txt", "format": "text", "text": "\n\n".join(hint_lines)}]
        if hint_lines
        else ()
    )

    agent_out = await run_local_deep_research_agent(
        ib_home=resolved_home,
        repo_root=resolved_root,
        attachments=attachments,
        fast_card={"stack": list(rmap.get("languages") or ()), "modules": list(rmap.get("directory_summary") or ())},
        research_sources=sources,
        max_observation_chars=24_000,
        home_dir=home_dir,
        max_steps=max_steps,
        max_wall_seconds=max_wall_seconds,
        max_total_tokens=max_total_tokens,
        tool_timeout_seconds=tool_timeout_seconds,
        llm_caller=caller,
        progress_callback=progress_callback,
    )
    llm_calls = int(agent_out.get("llm_calls") or 0)
    tokens_used = int(agent_out.get("tokens_used") or 0)
    if not agent_out.get("ok") or not isinstance(agent_out.get("report"), dict):
        return {
            "ok": False,
            "error_code": str(agent_out.get("error") or "DEEP_SCAN_FAILED"),
            "message": f"本机深度分析未完成：{agent_out.get('error') or '模型未返回有效结构化结论'}",
            "llm_calls": llm_calls,
            "tokens_used": tokens_used,
        }

    await _emit(
        "grounding",
        f"正在校验行号真实性与脱敏边界（已精读 {int(agent_out.get('files_read_count') or 0)} 个文件）",
        {"files_read_count": int(agent_out.get("files_read_count") or 0), "tokens_used": tokens_used, "llm_calls": llm_calls},
    )
    grounded = _grounded_report(agent_out["report"], list(agent_out.get("trace") or ()), sources)
    if not grounded:
        return {
            "ok": False,
            "error_code": "INSUFFICIENT_GROUNDED_EVIDENCE",
            "message": "本机深度分析结果缺少真实已读取的代码行号证据，已拒绝生成无依据项目卡。",
            "llm_calls": llm_calls,
            "tokens_used": tokens_used,
        }

    # Sanitize & copy-guard LLM-authored modules so they always pass server CardModule schema
    raw_mods = agent_out["report"].get("modules")
    if isinstance(raw_mods, list) and raw_mods:
        clean_mods: list[dict[str, Any]] = []
        for idx, m in enumerate(raw_mods[:40]):
            if not isinstance(m, Mapping):
                continue
            raw_name = sources.prose(str(m.get("name") or "")).strip()[:200]
            name = raw_name or f"module_{idx + 1}"
            key = str(m.get("key") or m.get("module_key") or f"m_{idx + 1}").strip()[:64] or f"m_{idx + 1}"
            raw_purpose = sources.prose(str(m.get("purpose") or "")).strip()[:2000]
            purpose = raw_purpose or f"{name} 核心模块"
            paths = [
                norm
                for p in (m.get("paths") if isinstance(m.get("paths"), list) else [])[:100]
                if (norm := str(p or "").replace("\\", "/").strip().lstrip("/")) and is_safe_source_path(norm)
            ]
            deps = [
                str(d).strip()[:64]
                for d in (m.get("dependencies") if isinstance(m.get("dependencies"), list) else [])[:100]
                if str(d or "").strip()
            ]
            clean_mods.append({"key": key, "name": name, "purpose": purpose, "paths": paths, "dependencies": deps})
        if clean_mods:
            grounded["modules"] = clean_mods

    card = await asyncio.to_thread(
        lambda: build_deep_card(
            resolved_root,
            autopilot_report=grounded,
            allow_excerpts=allow_excerpts,
        )
    )
    if eff_mode == "incremental" and prev_is_deep and isinstance(previous_card, Mapping):
        card = _merge_incremental_card(previous_card, card, impacted_files, allow_excerpts=allow_excerpts)

    grounding = _verify_repo_evidence_refs(resolved_root, card, set())
    card = scrub_outbound_payload(card)
    card = validate_project_card_v1(_fit_card_size(card))
    partial = bool(agent_out.get("partial"))
    await _emit(
        "completed",
        f"深度分析完成（{len(card.get('decisions') or ())} 项架构决策，{len(card.get('weak_points') or ())} 项薄弱点，{tokens_used} tokens）"
        + (" · 已触及安全兜底优雅收口" if partial else ""),
        {"tokens_used": tokens_used, "llm_calls": llm_calls, "files_read_count": int(agent_out.get("files_read_count") or 0)},
    )
    return {
        "ok": True,
        "mode_used": eff_mode,
        "unchanged": False,
        "partial": partial,
        "fuse_reason": agent_out.get("fuse_reason"),
        "files_read_count": int(agent_out.get("files_read_count") or 0),
        "commit_sha": str((card.get("repo") or {}).get("commit_sha") or scope["head_sha"]),
        "branch": (card.get("repo") or {}).get("branch") or scope["branch"],
        "changed_files": list(scope["changed_files"]),
        "impacted_files": impacted_files,
        "card": card,
        "grounding": grounding,
        "llm_calls": llm_calls,
        "tokens_used": tokens_used,
        "model": str(agent_out.get("model") or model_name or ""),
        "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
    }


async def run_edge_evidence_query(
    *,
    ib_home: Path,
    repo_root: Path,
    question: str,
    allow_excerpts: bool = True,
    llm_config: Mapping[str, Any] | None = None,
    llm_caller: LocalLlmCaller | None = None,
    home_dir: Path | None = None,
    max_steps: int | None = None,
    max_wall_seconds: float = LIVE_EVIDENCE_WALL_FUSE_SECONDS,
    max_total_tokens: int = LIVE_EVIDENCE_TOKEN_FUSE,
    tool_timeout_seconds: float = TOOL_TIMEOUT_SECONDS,
    progress_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Zero-index local Evidence Subagent: instant RepoMap + parallel git grep/slices + 100% read-range grounding."""
    t0 = time.perf_counter()
    clean_q = str(question or "").strip()
    if not clean_q:
        return {"ok": False, "error_code": "INVALID_QUESTION", "message": "取证问题不能为空。"}

    resolved_home = ensure_ib_layout(ib_home)
    resolved_root = Path(repo_root).expanduser().resolve()
    chk = check_privacy_blocklist(resolved_root, home_dir=home_dir)
    if not chk.allowed:
        return {"ok": False, "error_code": "PRIVACY_BLOCKLIST", "message": chk.reason}
    if not resolved_root.is_dir():
        return {"ok": False, "error_code": "REPO_NOT_FOUND", "message": f"目录不存在：{resolved_root.name}"}

    caller = llm_caller
    model_name: str | None = "injected" if llm_caller is not None else None
    if caller is None:
        caller, model_name = build_ephemeral_llm_caller(llm_config, max_tokens=4096, disable_thinking=True)
    if caller is None:
        return {
            "ok": False,
            "error_code": "BYOK_KEY_REQUIRED",
            "message": "本机实时代码取证需要你自己的模型 API Key（请在「设置 → 模型」加密保存个人模型 Key）。",
        }

    async def _emit(stage: str, detail: str) -> None:
        if progress_callback is None:
            return
        try:
            await progress_callback({"stage": stage, "detail": detail})
        except Exception:
            pass

    await _emit("mapping", f"正在零索引定位 {resolved_root.name} 目录结构")
    rmap = await asyncio.to_thread(lambda: build_zero_index_repo_map(resolved_root, max_depth=3, limit=160))
    repomap_text = _format_repo_map_text(rmap)
    await _emit("searching", "正在并发检索并精读关键代码证据")

    sources = ResearchSources()
    fuse = AgentBudgetFuse(
        max_wall_seconds=max_wall_seconds,
        max_total_tokens=max_total_tokens,
        tool_timeout_seconds=tool_timeout_seconds,
    )
    ctx = LocalAgentContext(
        ib_home=resolved_home,
        home_dir=home_dir,
        mode="local_cli",
        allow_repair=False,
        allow_shell=False,
        repo_root_override=resolved_root,
        inspect_slice=sources.inspect_slice,
        progress_callback=progress_callback,
    )
    user_prompt = (
        f"Target repository: `{resolved_root.name}`\n"
        f"User question: {clean_q}\n\n"
        f"[Zero-Index RepoMap & Hotspots]\n{repomap_text[:5000]}\n\n"
        "Use parallel `code_search_text` (instant git grep / regex), `code_read_skeletons`, and `code_read_slices` "
        "to verify the exact lines answering this question, then return strict JSON with `answer` and grounded `findings`."
    )
    loop_res = await run_local_react_loop(
        ctx,
        system_prompt=_LIVE_EVIDENCE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        tool_names=("code_search_text", "code_read_skeletons", "code_read_slices", "code_list_tree", "code_git_history"),
        research_sources=sources,
        max_steps=max_steps,
        llm_caller=caller,
        max_tokens=4096,
        max_observation_chars=24_000,
        require_json_final=True,
        repair_schema_hint="(answer, findings)",
        budget_fuse=fuse,
        agent_label="实时取证",
    )
    llm_calls = int(loop_res.get("llm_calls") or 0)
    tokens_used = int(loop_res.get("tokens_used") or 0)
    finalize_err = str(loop_res.get("finalize_error") or "").strip()
    if not loop_res.get("ok") or finalize_err or loop_res.get("generation_mode") == "degraded_no_llm":
        root_cause = finalize_err or str(loop_res.get("error") or "模型调用失败")
        return scrub_outbound_payload(
            {
                "ok": False,
                "error_code": "EVIDENCE_FINALIZE_FAILED",
                "finalize_error": finalize_err or str(loop_res.get("error") or ""),
                "message": f"本机代码取证失败：{root_cause}",
                "llm_calls": llm_calls,
                "tokens_used": tokens_used,
            }
        )

    read_ranges: list[tuple[str, int, int]] = list(fuse.read_ranges) or [
        (str(p).replace("\\", "/").lstrip("/"), int(lo), int(hi))
        for step in (loop_res.get("trace") or ())
        for (p, lo, hi) in (step.get("read_ranges") or ())
    ]
    parsed = loop_res.get("parsed_json") if isinstance(loop_res.get("parsed_json"), Mapping) else {}
    answer = str(parsed.get("answer") or loop_res.get("answer") or "").strip()
    raw_findings = parsed.get("findings") if isinstance(parsed.get("findings"), list) else []

    citations: list[dict[str, Any]] = []
    dropped_ungrounded = 0
    remaining_excerpt_lines = MAX_EVIDENCE_TOTAL_EXCERPT_LINES

    for item in raw_findings[:12]:
        if not isinstance(item, Mapping):
            continue
        rel = str(item.get("path") or "").replace("\\", "/").strip().lstrip("/")
        try:
            ls = int(item.get("line_start") or 0)
            le = int(item.get("line_end") or ls)
        except (TypeError, ValueError):
            dropped_ungrounded += 1
            continue
        if not rel or ls < 1 or le < ls:
            dropped_ungrounded += 1
            continue
        # Strict grounding: cited range MUST be covered by a real `code_read_slices` call in this run!
        if not any(rp == rel and rlo <= ls <= le <= rhi for rp, rlo, rhi in read_ranges):
            dropped_ungrounded += 1
            continue

        entry: dict[str, Any] = {
            "path": rel,
            "line_start": ls,
            "line_end": le,
            "symbol": str(item.get("symbol") or "").strip()[:120],
            "claim": str(scrub_outbound_payload(str(item.get("claim") or "").strip()[:500])),
        }
        if allow_excerpts and remaining_excerpt_lines > 0:
            budget = min(MAX_EVIDENCE_EXCERPT_LINES, remaining_excerpt_lines)
            ex, eff_lo, eff_hi = _extract_grounded_excerpt(
                resolved_root, rel, ls, le, max_lines=budget, home_dir=home_dir
            )
            if ex:
                entry["excerpt"] = ex
                entry["line_start"] = eff_lo
                entry["line_end"] = eff_hi
                remaining_excerpt_lines -= len(ex.splitlines())
        citations.append(entry)

    if not answer.strip() and not citations:
        return scrub_outbound_payload(
            {
                "ok": False,
                "error_code": "EVIDENCE_FINALIZE_FAILED",
                "finalize_error": finalize_err or "EVIDENCE_EMPTY_OUTPUT",
                "message": "本机代码取证失败：模型未返回有效结论或可核验代码引用。",
                "repo": resolved_root.name,
                "dropped_ungrounded_count": dropped_ungrounded,
                "llm_calls": llm_calls,
                "tokens_used": tokens_used,
                "model": str(loop_res.get("model") or model_name or ""),
                "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
            }
        )

    return scrub_outbound_payload(
        {
            "ok": True,
            "repo": resolved_root.name,
            "answer": answer[:2400],
            "citations": citations,
            "dropped_ungrounded_count": dropped_ungrounded,
            "excerpts_included": any(bool(c.get("excerpt")) for c in citations),
            "llm_calls": llm_calls,
            "tokens_used": tokens_used,
            "model": str(loop_res.get("model") or model_name or ""),
            "elapsed_ms": max(0, int(round((time.perf_counter() - t0) * 1000))),
        }
    )


__all__ = [
    "MAX_CARD_TOTAL_EXCERPT_LINES",
    "MAX_EVIDENCE_EXCERPT_LINES",
    "MAX_EVIDENCE_TOTAL_EXCERPT_LINES",
    "MAX_EXCERPT_LINES",
    "build_ephemeral_llm_caller",
    "compute_incremental_scope",
    "run_edge_deep_scan",
    "run_edge_evidence_query",
]
