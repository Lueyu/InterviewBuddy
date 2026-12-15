"""Docker-free `interviewbuddy research` (with `grill` alias), heterogeneous doc streaming & ProjectCard push."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from codekit import build_deep_card, build_fast_card, validate_project_card_v1
from codekit.git_fetch import hardened_git_clone
from codekit.local_library import extract_heterogeneous_document

from interviewbuddy_cli.byok_sync import NoModelKeyError, resolve_model_execution_plan
from interviewbuddy_cli.host_policy import evaluate_host_policy
from interviewbuddy_cli.keychain import KeychainStore
from interviewbuddy_cli.local_agent import LocalLlmCaller, run_local_deep_research_agent
from interviewbuddy_cli.privacy_guard import (
    PrivacyBlocklistError,
    check_privacy_blocklist,
    scrub_outbound_payload,
)
from interviewbuddy_cli.research_sources import ResearchSources
from interviewbuddy_cli.state_db import ensure_ib_layout, repo_index_path


def _verify_repo_evidence_refs(repo_root: Path, card: dict[str, Any], attached_names: set[str]) -> dict[str, int]:
    """Verify every `path:line` citation in `decisions` & `weak_points` points to an existing line on disk."""
    verified = 0
    dropped = 0

    def _filter_refs(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        nonlocal verified, dropped
        kept: list[dict[str, Any]] = []
        for ref in refs:
            rel = str(ref.get("path") or "").strip()
            if not rel:
                dropped += 1
                continue
            if rel in attached_names:
                verified += 1
                kept.append(ref)
                continue
            full = (repo_root / rel).resolve(strict=False)
            if not full.is_file() or (repo_root != full and repo_root not in full.parents):
                dropped += 1
                continue
            try:
                total_lines = max(1, len(full.read_text(encoding="utf-8", errors="ignore").splitlines()))
            except OSError:
                dropped += 1
                continue
            ls = int(ref.get("line_start") or 1)
            le = int(ref.get("line_end") or ls)
            if ls < 1 or ls > total_lines:
                dropped += 1
                continue
            ref["line_end"] = min(max(ls, le), total_lines)
            verified += 1
            kept.append(ref)
        return kept

    for dec in card.get("decisions") or []:
        if isinstance(dec, dict) and isinstance(dec.get("citations"), list):
            dec["citations"] = _filter_refs(dec["citations"])
    for wp in card.get("weak_points") or []:
        if isinstance(wp, dict) and isinstance(wp.get("evidence"), list):
            wp["evidence"] = _filter_refs(wp["evidence"])
    return {"verified_refs": verified, "dropped_hallucinated_refs": dropped}


def _run_coro_sync(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _grounded_report(
    report: dict[str, Any], trace: list[dict[str, Any]], sources: ResearchSources | None = None,
) -> dict[str, Any] | None:
    """Keep only claims citing source ranges actually read during this request."""
    ranges = [span for step in trace for span in step.get("read_ranges", ())]
    prose = (sources or ResearchSources()).prose
    summary = prose(report.get("summary"))
    if not ranges or not summary:
        return None

    def observed(ref: Any) -> bool:
        if not isinstance(ref, dict):
            return False
        start, end = ref.get("line_start"), ref.get("line_end")
        return type(start) is int and type(end) is int and any(
            path == ref.get("path") and lo <= start <= end <= hi for path, lo, hi in ranges
        )

    result: dict[str, Any] = {"summary": summary}
    for key, field in (("decisions", "citations"), ("issues", "evidence")):
        items = report.get(key, [])
        if not isinstance(items, list):
            return None
        kept = []
        for item in items:
            if not isinstance(item, dict) or not (title := prose(item.get("title"))):
                continue
            refs = item.get(field)
            if not isinstance(refs, list) or not refs or not all(observed(ref) for ref in refs):
                continue
            if key == "issues" and not isinstance(item.get("followups", []), list):
                continue
            clean_refs = [{k: r[k] for k in ("path", "line_start", "line_end")} for r in refs]
            # Codekit also understands legacy aliases. Never let them supersede verified evidence.
            clean: dict[str, Any] = {"title": title, field: clean_refs}
            if key == "decisions":
                clean.update(rationale=prose(item.get("rationale")), tradeoff=prose(item.get("tradeoff")))
            else:
                clean.update(
                    detail=prose(item.get("detail")),
                    status="observed" if item.get("status", "observed") == "observed" else "inferred",
                    followups=[q for raw in item.get("followups", ()) if (q := prose(raw))],
                )
            kept.append(clean)
        result[key] = kept
    return result if result["decisions"] or result["issues"] else None


def _synthesize_deep_report_via_byok(
    *,
    ib_home: Path,
    repo_root: Path,
    fast_card: dict[str, Any],
    index_path: Path,
    attachments: list[dict[str, Any]],
    http_client: httpx.Client | None = None,
    home_dir: Path | None = None,
    llm_caller: LocalLlmCaller | None = None,
) -> tuple[dict[str, Any] | None, str, int, dict[str, Any]]:
    """Run real multi-turn Local ReAct Code Analysis Agent via BYOK, or explicitly return `degraded_no_llm`."""
    if llm_caller is None:
        kc = KeychainStore(fallback_path=ib_home / ".credentials")
        try:
            plan = resolve_model_execution_plan(ib_home, kc)
        except NoModelKeyError:
            return None, "degraded_no_llm", 0, {"llm_calls": 0, "agent_steps": 0, "agent_trace": [], "agent_mode": "degraded_no_llm"}
        if not plan.direct_vendor_call or not plan.api_key or not plan.base_url:
            return None, "degraded_no_llm", 0, {"llm_calls": 0, "agent_steps": 0, "agent_trace": [], "agent_mode": "degraded_no_llm"}

    sources = ResearchSources()
    agent_out = _run_coro_sync(
        run_local_deep_research_agent(
            ib_home=ib_home,
            repo_root=repo_root,
            attachments=attachments,
            fast_card=fast_card,
            prebuilt_index=index_path,
            research_sources=sources,
            home_dir=home_dir,
            llm_caller=llm_caller,
            llm_http_client=http_client,
        )
    )
    meta = {
        "llm_calls": int(agent_out.get("llm_calls") or 0),
        "agent_steps": int(agent_out.get("steps") or 0),
        "agent_trace": list(agent_out.get("trace") or ()),
        "agent_mode": "local_react",
    }
    report = agent_out.get("report")
    tokens = int(agent_out.get("tokens_used") or 0)
    if agent_out.get("ok") and isinstance(report, dict):
        grounded = _grounded_report(report, meta["agent_trace"], sources)
        if grounded:
            return grounded, "llm", tokens, meta
        return None, "insufficient_evidence", tokens, meta
    return None, "research_failed", tokens, meta


def run_research(
    target_path_or_url: Path | str,
    *,
    ib_home: Path | str | None = None,
    attach_files: Sequence[Path | str] = (),
    deep: bool = False,
    allow_excerpts: bool = False,
    export_card_path: Path | str | None = None,
    index_db_path: Path | str | None = None,
    home_dir: Path | None = None,
    llm_http_client: httpx.Client | None = None,
    llm_caller: LocalLlmCaller | None = None,
) -> dict[str, Any]:
    """Execute Docker-free host-native repository + heterogeneous document research."""
    started = time.perf_counter()
    resolved_ib = ensure_ib_layout(ib_home)
    run_id = f"res_{uuid4().hex[:12]}"
    scratch_dir = resolved_ib / "scratch" / run_id
    scratch_dir.mkdir(parents=True, exist_ok=True)

    raw_target = str(target_path_or_url).strip()
    is_url = raw_target.startswith(("https://", "http://", "ssh://", "git@"))
    cloned_temp: Path | None = None

    try:
        if is_url:
            host_dec = evaluate_host_policy(raw_target)
            if not host_dec.allowed:
                raise PermissionError(f"{host_dec.reason_code}: {host_dec.message}")
            cloned_temp = scratch_dir / "cloned_repo"
            hardened_git_clone(raw_target, cloned_temp)
            root = cloned_temp
        else:
            chk = check_privacy_blocklist(raw_target, home_dir=home_dir)
            if not chk.allowed:
                raise PrivacyBlocklistError(chk.reason, rule=chk.matched_rule or "privacy_blocklist")
            root = Path(raw_target).expanduser().resolve()
            chk_resolved = check_privacy_blocklist(root, home_dir=home_dir)
            if not chk_resolved.allowed:
                raise PrivacyBlocklistError(chk_resolved.reason, rule=chk_resolved.matched_rule or "privacy_blocklist")
            if not root.is_dir():
                raise ValueError(f"Repository directory does not exist: {target_path_or_url}")

        extracted_attachments: list[dict[str, Any]] = []
        for att in attach_files:
            att_chk = check_privacy_blocklist(att, home_dir=home_dir)
            if not att_chk.allowed:
                raise PrivacyBlocklistError(att_chk.reason, rule=att_chk.matched_rule or "privacy_blocklist")
            att_path = Path(att).expanduser().resolve()
            att_chk2 = check_privacy_blocklist(att_path, home_dir=home_dir)
            if not att_chk2.allowed:
                raise PrivacyBlocklistError(att_chk2.reason, rule=att_chk2.matched_rule or "privacy_blocklist")
            if not att_path.is_file():
                raise ValueError(f"Attached file does not exist: {att}")
            doc_info = extract_heterogeneous_document(att_path, scratch_dir=scratch_dir)
            doc_info["text"] = scrub_outbound_payload(doc_info["text"])
            extracted_attachments.append(doc_info)

        if index_db_path is not None:
            idx_path = Path(index_db_path)
        elif cloned_temp is not None:
            idx_path = scratch_dir / "research.sqlite"
        else:
            idx_path = repo_index_path(resolved_ib, root)
        fast_card = build_fast_card(root, allow_excerpts=allow_excerpts, index_db_path=idx_path)

        generation_mode = "deterministic_fast"
        tokens_used = 0
        agent_meta: dict[str, Any] = {"llm_calls": 0, "agent_steps": 0, "agent_trace": [], "agent_mode": "deterministic_fast"}
        if deep:
            rep, generation_mode, tokens_used, agent_meta = _synthesize_deep_report_via_byok(
                ib_home=resolved_ib,
                repo_root=root,
                fast_card=fast_card,
                index_path=idx_path,
                attachments=extracted_attachments,
                http_client=llm_http_client,
                home_dir=home_dir,
                llm_caller=llm_caller,
            )
            card = fast_card if not rep else build_deep_card(
                root,
                autopilot_report=rep,
                allow_excerpts=allow_excerpts,
                index_db_path=idx_path,
            )
        else:
            card = fast_card

        attached_names = {a["name"] for a in extracted_attachments}
        if extracted_attachments:
            att_purpose = "; ".join(
                f"{a['name']} ({a['format']}, {a['line_count']}L)"
                for a in extracted_attachments[:6]
            )
            card["modules"] = list(card.get("modules") or []) + [
                {
                    "key": "m_attached_docs",
                    "name": "attached_documents",
                    "purpose": scrub_outbound_payload(att_purpose)[:1800] or "Attached technical specifications",
                    "paths": [a["name"] for a in extracted_attachments[:20]],
                    "dependencies": [],
                }
            ]
        if allow_excerpts:
            for a in extracted_attachments[:5]:
                snippet_head = a["text"].partition("\n")[0][:240].strip()
                if not snippet_head:
                    continue
                report = card["redaction_report"]
                report["excerpts_included"] = True
                report["max_excerpt_lines"] = max(1, report["max_excerpt_lines"])
                card["weak_points"] = list(card.get("weak_points") or []) + [
                    {
                        "claim": scrub_outbound_payload(f"[{a['name']}] {snippet_head}"),
                        "kind": "DOC_CLAIM",
                        "followups": [f"结合附件 {a['name']} 与代码实现，验证该设计声明在极端边界下是否成立？"],
                        "evidence": [{"path": a["name"], "line_start": 1, "line_end": 1}],
                        "provenance": "repository_observation",
                    }
                ]

        grounding = _verify_repo_evidence_refs(root, card, attached_names)
        card = scrub_outbound_payload(card)
        card["redaction_report"]["byte_size"] = 1
        card["redaction_report"]["byte_size"] = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
        validate_project_card_v1(card)

        exported_path: Path | None = None
        if export_card_path is not None and (not deep or generation_mode == "llm"):
            target = Path(export_card_path).expanduser().resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
            exported_path = target

        elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        return {
            "card": card,
            "exported_path": str(exported_path) if exported_path else None,
            "preview": build_redaction_preview(card),
            "attachments": [
                {"name": a["name"], "format": a["format"], "size_bytes": a["size_bytes"], "line_count": a["line_count"], "preview": a["text"][:300]}
                for a in extracted_attachments
            ],
            "grounding": grounding,
            "generation_mode": generation_mode,
            "tokens_used": tokens_used,
            "llm_calls": agent_meta["llm_calls"],
            "agent_mode": agent_meta["agent_mode"],
            "agent_steps": agent_meta["agent_steps"],
            "agent_trace": agent_meta["agent_trace"],
            "scratch_dir": str(scratch_dir),
            "elapsed_ms": elapsed_ms,
        }
    finally:
        shutil.rmtree(scratch_dir, ignore_errors=True)


def run_grill(
    repo_path: Path | str,
    *,
    deep: bool = False,
    allow_excerpts: bool = False,
    export_card_path: Path | str | None = None,
    index_db_path: Path | str | None = None,
) -> dict[str, Any]:
    return run_research(
        repo_path,
        deep=deep,
        allow_excerpts=allow_excerpts,
        export_card_path=export_card_path,
        index_db_path=index_db_path,
    )


def build_redaction_preview(card: dict[str, Any]) -> dict[str, Any]:
    repo = card.get("repo") or {}
    report = card.get("redaction_report") or {}
    return {
        "card_id": card.get("card_id"),
        "phase": card.get("phase"),
        "repo_name": repo.get("name"),
        "commit_sha": repo.get("commit_sha"),
        "file_count": repo.get("file_count", 0),
        "excerpts_included": bool(report.get("excerpts_included", False)),
        "max_excerpt_lines": int(report.get("max_excerpt_lines") or 0),
        "secrets_redacted_count": int(report.get("secrets_redacted_count") or 0),
        "patterns_matched": list(report.get("patterns_matched") or ()),
        "byte_size": int(report.get("byte_size") or len(json.dumps(card, ensure_ascii=False).encode("utf-8"))),
        "modules_count": len(card.get("modules") or ()),
        "weak_points_count": len(card.get("weak_points") or ()),
    }


def push_project_card(
    card: dict[str, Any],
    *,
    server_url: str,
    device_token: str,
    confirm_fn: Callable[[dict[str, Any]], bool],
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    scrubbed_card = scrub_outbound_payload(card)
    scrubbed_card["redaction_report"]["byte_size"] = 1
    scrubbed_card["redaction_report"]["byte_size"] = len(json.dumps(scrubbed_card, ensure_ascii=False).encode("utf-8"))
    validate_project_card_v1(scrubbed_card)
    preview = build_redaction_preview(scrubbed_card)
    if not confirm_fn(preview):
        return {"pushed": False, "reason": "cancelled_by_user", "preview": preview}

    own_client = client is None
    http = client or httpx.Client(base_url=server_url.rstrip("/"), timeout=30.0)
    try:
        resp = http.post(
            "/api/v1/project-cards/import",
            headers={"Authorization": f"Bearer {device_token}"},
            json=scrubbed_card,
        )
        resp.raise_for_status()
        return {"pushed": True, "preview": preview, "response": resp.json()}
    finally:
        if own_client:
            http.close()


__all__ = ["build_redaction_preview", "push_project_card", "run_grill", "run_research"]
