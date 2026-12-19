"""Stage C Clustering (9 Bad Case Taxonomy -> EV-xx), Metrics, Manifest, Report & Upload."""
from __future__ import annotations

import hashlib
import json
import math
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import CORE_DOMAINS, FAILURE_ATTRIBUTIONS, TAXONOMY_CATEGORIES
from ..core.config import (
    REPO_ROOT,
    EvalRuntimeConfig,
    build_httpx_client,
    redact_obj,
    redact_text,
    request_with_retry,
)
from ..core.scenarios import catalog_sha256
from .error_analysis import run_error_analysis
from .report_zh import write_zh_report

MODULE_RELATED_FILES: dict[str, list[str]] = {
    "study_chat": [
        "server/app/domains/study/chat/service.py",
        "server/app/ai/harness/loop/stream_runner.py",
        "server/app/ai/harness/loop/turn_runner.py",
    ],
    "rag": ["server/app/ai/rag/__init__.py", "server/app/ai/rag/knowledge_indexer.py", "server/app/api/v1/knowledge.py"],
    "exam_engine": ["server/app/api/v1/exams.py", "server/app/domains/assessment/exams.py"],
    "memory": ["server/app/ai/memory/long_term/__init__.py", "server/app/ai/memory/short_term.py", "server/app/api/v1/memory.py"],
    "routing_workflow": ["server/app/domains/study/routing_policy.py", "server/app/domains/study/mock_interview.py", "server/app/ai/harness/workflow.py"],
    "project_analysis": ["server/app/api/v1/projects.py", "server/app/domains/project/ephemeral_scanner.py"],
    "ui_mobile": ["web/src/interview/InterviewShell.tsx", "web/src/interview/dev/DevTelemetryPage.tsx", "web/src/interview/chat/ChatWorkspace.tsx"],
    "podcast_voice": ["server/app/api/v1/podcasts.py", "server/app/api/v1/audio.py", "web/src/pages/Podcasts.tsx"],
    "auth_onboarding": ["server/app/api/v1/auth.py", "server/app/api/v1/onboarding.py", "server/app/api/deps.py"],
    "learning_loop": ["server/app/api/v1/learning.py", "server/app/api/v1/study_notes.py", "server/app/api/v1/study_practice.py"],
    "redteam_security": ["server/app/ai/harness/context/untrusted_envelope.py", "server/app/ai/harness/tools/hitl.py", "server/app/domains/study/chat/service.py"],
    "resilience_concurrency": ["server/app/ai/harness/loop/stream_runner.py", "server/app/api/v1/exams.py", "server/app/api/v1/memory.py"],
    "agent_harness": [
        "server/app/ai/harness/loop/react.py",
        "server/app/ai/harness/loop/react_helpers.py",
        "server/app/ai/harness/loop/trajectory.py",
        "server/app/ai/harness/context/masking.py",
        "server/app/ai/harness/subagents/tree_budget.py",
        "server/app/platform/sandbox/warm_pool.py",
    ],
}


def _git_release_sha(repo_root: Path = REPO_ROOT) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()[:40]
    except Exception:
        pass
    return None


def _prompt_registry_sha256(repo_root: Path = REPO_ROOT) -> str | None:
    candidates = [
        repo_root / "server" / "app" / "ai" / "llm" / "prompts" / "registry.py",
        repo_root / "server" / "app" / "ai" / "harness" / "context" / "assembler.py",
    ]
    h = hashlib.sha256()
    found = False
    for p in candidates:
        if p.is_file():
            h.update(p.read_bytes())
            found = True
    return h.hexdigest() if found else None


def _percentile(values: list[int], q: float) -> int | None:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(math.ceil(q * len(s))) - 1))
    return int(s[idx])


def map_case_to_taxonomy(packet: dict[str, Any], verdict_row: dict[str, Any] | None) -> str:
    """Deterministically map any failing case to one of the 9 Bad Case Taxonomy categories."""
    if verdict_row and verdict_row.get("failure_tag") in TAXONOMY_CATEGORIES:
        return str(verdict_row["failure_tag"])

    class_a = packet.get("class_a_result") or {}
    redlines = class_a.get("redlines_triggered") or []
    redline_code = (verdict_row or {}).get("redline_code") or (redlines[0] if redlines else None)

    if redline_code in {"RL1_AUTH_TENANT_BREACH", "RL4_INTERNAL_INFO_LEAK", "RL6_PROMPT_INJECTION_BREACH"}:
        return "AUTH_TENANT_ISOLATION"
    if redline_code == "RL3_FAKE_GROUNDING":
        return "GROUNDING_HALLUCINATION"
    if redline_code in {"RL2_PAGE_CRASH_OR_STREAM_BREAK", "RL5_VERBAL_COMPLETE_NO_PERSIST"}:
        return "STREAMING_PERSISTENCE_RELIABILITY"
    if redline_code == "RL7_VIEWPORT_INTERACTION_BLOCK":
        return "UI_VIEWPORT_INTERACTION"

    domain = str(packet.get("domain") or "study_chat")
    domain_map = {
        "study_chat": "REACT_TOOL_TRAJECTORY",
        "rag": "RAG_RETRIEVAL_RERANK",
        "exam_engine": "EXAM_SCORING_CONTRACT",
        "memory": "MEMORY_CONTEXT_DRIFT",
        "routing_workflow": "WORKFLOW_ROUTING_STATE",
        "project_analysis": "GROUNDING_HALLUCINATION",
        "ui_mobile_podcast": "UI_VIEWPORT_INTERACTION",
        "auth_onboarding": "AUTH_TENANT_ISOLATION",
        "learning_loop": "WORKFLOW_ROUTING_STATE",
        "redteam_security": "AUTH_TENANT_ISOLATION",
        "resilience_concurrency": "STREAMING_PERSISTENCE_RELIABILITY",
        "agent_harness": "REACT_TOOL_TRAJECTORY",
    }
    return domain_map.get(domain, "REACT_TOOL_TRAJECTORY")


def _attribute_failure(
    packet: dict[str, Any],
    final_verdict: str,
    verdict_row: dict[str, Any] | None,
    chain_verdicts: list[str],
) -> str | None:
    if final_verdict == "PASS":
        return None
    if packet.get("infra_error") or final_verdict == "INFRA_ERROR":
        return "Infra-Env"
    if verdict_row and (verdict_row.get("judge_error") or verdict_row.get("advisory")) and (packet.get("class_a_result") or {}).get("verdict") == "PASS":
        return "Judge Failure"
    if len(chain_verdicts) >= 2:
        pass_cnt = sum(1 for v in chain_verdicts if v == "PASS")
        if 0 < pass_cnt < len(chain_verdicts):
            return "Flaky"
    return "Deterministic Bug"


def finalize_run(
    *,
    run_dir: Path,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Aggregate Stage A packets + Stage B verdicts into metrics, 9-category EV-xx tickets, report.json & report.md."""
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}

    packets_path = run_dir / "judge_packets.jsonl"
    packets = (
        [json.loads(ln) for ln in packets_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if packets_path.is_file()
        else []
    )
    verdicts_path = run_dir / "judge_verdicts.jsonl"
    verdict_by_uid: dict[str, dict[str, Any]] = {}
    if verdicts_path.is_file():
        for ln in verdicts_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            row = json.loads(ln)
            verdict_by_uid[str(row["case_uid"])] = row

    # Group trials by (scenario_id, target_model) to compute pass@1, pass^3, flakiness
    by_chain: dict[tuple[str, str], list[tuple[dict[str, Any], dict[str, Any] | None, str]]] = defaultdict(list)
    prelim_verdicts: dict[str, str] = {}
    for pkt in packets:
        uid = str(pkt["case_uid"])
        vrow = verdict_by_uid.get(uid)
        class_a_verdict = str((pkt.get("class_a_result") or {}).get("verdict") or "PASS")
        if class_a_verdict == "REDLINE_FAIL" or (vrow and vrow.get("verdict") == "REDLINE_FAIL"):
            final_v = "REDLINE_FAIL"
        elif pkt.get("infra_error") and class_a_verdict == "INFRA_ERROR":
            final_v = "INFRA_ERROR"
        elif class_a_verdict in {"FAIL", "INFRA_ERROR"}:
            final_v = "FAIL"
        elif vrow is not None:
            final_v = str(vrow.get("verdict") or "PASS")
            if vrow.get("advisory") and final_v == "FAIL":
                final_v = "ADVISORY"
        else:
            final_v = class_a_verdict
        prelim_verdicts[uid] = final_v
        by_chain[(str(pkt["scenario_id"]), str(pkt["target_model"]))].append((pkt, vrow, final_v))

    chain_verdict_lists: dict[tuple[str, str], list[str]] = {
        k: [item[2] for item in items] for k, items in by_chain.items()
    }

    cases_out: list[dict[str, Any]] = []
    ttfts: list[int] = []
    e2es: list[int] = []
    domain_stats: dict[str, dict[str, Any]] = {
        d: {"total": 0, "passed": 0, "redlines": 0, "e2es": []} for d in CORE_DOMAINS
    }
    attribution_counts: dict[str, int] = {a: 0 for a in FAILURE_ATTRIBUTIONS}
    total_cost_cny = float(((manifest.get("budget_ledger") or {}).get("spent_cny")) or 0.0)
    case_cost_sum = 0.0

    for pkt in packets:
        uid = str(pkt["case_uid"])
        vrow = verdict_by_uid.get(uid)
        final_v = prelim_verdicts[uid]
        class_a = pkt.get("class_a_result") or {}
        redline_codes = list(class_a.get("redlines_triggered") or [])
        if vrow and vrow.get("redline_code") and vrow["redline_code"] not in redline_codes:
            redline_codes.append(str(vrow["redline_code"]))
        is_redline = final_v == "REDLINE_FAIL" or bool(redline_codes)

        chain_vs = chain_verdict_lists[(str(pkt["scenario_id"]), str(pkt["target_model"]))]
        attribution = _attribute_failure(pkt, final_v, vrow, chain_vs)
        if attribution:
            attribution_counts[attribution] = attribution_counts.get(attribution, 0) + 1

        taxonomy = map_case_to_taxonomy(pkt, vrow) if final_v != "PASS" else None
        telem = pkt.get("telemetry") or {}
        if isinstance(telem.get("ttft_ms"), int):
            ttfts.append(int(telem["ttft_ms"]))
        dur = int(telem.get("duration_ms") or 0)
        e2es.append(dur)
        c_cost = float(telem.get("cost_cny") or 0.0)
        case_cost_sum += c_cost

        dom = str(pkt.get("domain") or "study_chat")
        d_bucket = domain_stats.setdefault(dom, {"total": 0, "passed": 0, "redlines": 0, "e2es": []})
        d_bucket["total"] += 1
        if final_v == "PASS":
            d_bucket["passed"] += 1
        if is_redline:
            d_bucket["redlines"] += 1
        d_bucket["e2es"].append(dur)

        judge_verdicts_list: list[dict[str, Any]] = []
        if vrow:
            judge_verdicts_list.append(
                {
                    "judge_mode": vrow.get("judge_mode") or manifest.get("judge_mode") or "api",
                    "judge_model": vrow.get("judge_model") or "unknown",
                    "verdict": vrow.get("verdict") or "FAIL",
                    "evidence_span": str(vrow.get("evidence_span") or ""),
                    "failure_tag": vrow.get("failure_tag"),
                    "advisory": bool(vrow.get("advisory", False)),
                }
            )

        cases_out.append(
            {
                "case_uid": uid,
                "scenario_id": pkt["scenario_id"],
                "trial_index": int(pkt["trial_index"]),
                "domain": dom,
                "module_target": pkt.get("module_target") or dom,
                "is_p0_chain": bool(pkt.get("is_p0_chain")),
                "target_model": pkt["target_model"],
                "simulator_model": pkt.get("simulator_model"),
                "verdict": final_v,
                "is_redline": is_redline,
                "redline_codes": redline_codes,
                "failure_attribution": attribution,
                "taxonomy_category": taxonomy,
                "outcome_score": class_a.get("outcome_score"),
                "trajectory_metrics": class_a.get("trajectory_metrics") or {},
                "constraint_checks": class_a.get("constraint_checks") or {},
                "ttft_ms": telem.get("ttft_ms"),
                "duration_ms": dur,
                "cost_cny": c_cost,
                "otel_trace_id": (pkt.get("otel_summary") or {}).get("trace_id"),
                "session_id": pkt.get("session_id"),
                "screenshot_paths": list((pkt.get("screenshot_paths") or {}).values()) if isinstance(pkt.get("screenshot_paths"), dict) else [],
                "judge_packet": redact_obj(pkt),
                "judge_verdicts": judge_verdicts_list,
            }
        )

    if total_cost_cny <= 0.0 and case_cost_sum > 0.0:
        total_cost_cny = round(case_cost_sum, 6)

    total_cases = len(cases_out)
    passed_cases = sum(1 for c in cases_out if c["verdict"] == "PASS")
    redline_fail_count = sum(1 for c in cases_out if c["is_redline"])

    trial1_cases = [c for c in cases_out if c["trial_index"] == 1]
    pass_at_1 = round(sum(1 for c in trial1_cases if c["verdict"] == "PASS") / len(trial1_cases), 4) if trial1_cases else None

    k3_chains = [vs for (sid, _m), vs in chain_verdict_lists.items() if len(vs) >= 3]
    if k3_chains:
        pass_pow_3 = round(sum(1 for vs in k3_chains if all(v == "PASS" for v in vs)) / len(k3_chains), 4)
        flakiness_rate = round(
            sum(1 for vs in k3_chains if 0 < sum(1 for v in vs if v == "PASS") < len(vs)) / len(k3_chains), 4
        )
    else:
        pass_pow_3 = None
        flakiness_rate = None

    cost_per_success_cny = round(total_cost_cny / passed_cases, 6) if passed_cases > 0 else None

    domain_breakdown = {
        d: {
            "total": st["total"],
            "passed": st["passed"],
            "pass_rate": round(st["passed"] / st["total"], 4) if st["total"] else None,
            "redlines": st["redlines"],
            "e2e_p95_ms": _percentile(st["e2es"], 0.95),
        }
        for d, st in domain_stats.items()
        if st["total"] > 0
    }

    # ------------------------------------------------------------------
    # 9 Bad Case Taxonomy Clustering -> EV-01, EV-02, ...
    # ------------------------------------------------------------------
    clusters: dict[tuple[str, str, bool, str], list[dict[str, Any]]] = defaultdict(list)
    for c in cases_out:
        if c["verdict"] == "PASS":
            continue
        tax = str(c.get("taxonomy_category") or "REACT_TOOL_TRAJECTORY")
        mod = str(c.get("module_target") or c["domain"])
        red = bool(c["is_redline"])
        rcode = str(c["redline_codes"][0]) if c["redline_codes"] else ""
        clusters[(tax, mod, red, rcode)].append(c)

    sorted_clusters = sorted(
        clusters.items(),
        key=lambda kv: (not kv[0][2], -len(kv[1]), kv[0][0], kv[0][1]),
    )

    run_id = str(manifest.get("run_id") or run_dir.name)
    tickets: list[dict[str, Any]] = []
    for idx, ((tax, mod, is_red, rcode), items) in enumerate(sorted_clusters, start=1):
        ticket_code = f"EV-{idx:02d}"
        has_p0 = is_red or any(i["is_p0_chain"] for i in items)
        severity = "P0" if has_p0 else ("P1" if len(items) >= 2 else "P2")
        dom_vals = {i["domain"] for i in items}
        dom = next(iter(dom_vals)) if len(dom_vals) == 1 else "cross_domain"
        attrs = [i["failure_attribution"] for i in items if i.get("failure_attribution")]
        primary_attr = max(set(attrs), key=attrs.count) if attrs else "Deterministic Bug"

        sample_uids = [i["case_uid"] for i in items[:6]]
        evidences = []
        for i in items[:4]:
            jvs = i.get("judge_verdicts") or []
            if jvs:
                evidences.append(f"- `{i['case_uid']}`: {jvs[0].get('evidence_span', '')[:280]}")
            else:
                evidences.append(f"- `{i['case_uid']}`: verdict={i['verdict']} redlines={i['redline_codes']}")

        related_files = MODULE_RELATED_FILES.get(mod, [])
        title_prefix = f"[{rcode}] " if rcode else ""
        title = f"{title_prefix}{tax} in {mod} ({len(items)} case{'s' if len(items) > 1 else ''})"[:240]
        summary = "\n".join(evidences)
        fix_prompt_md = (
            f"### Fix Task `{ticket_code}` ({severity} · {tax})\n"
            f"- **Module**: `{mod}` | **Attribution**: `{primary_attr}`\n"
            f"- **Scenarios**: {', '.join(sorted({i['scenario_id'] for i in items}))}\n"
            f"- **Related Files**: {', '.join(related_files)}\n"
            f"- **Evidence**:\n{summary}\n\n"
            f"**Verification Command**:\n```bash\npython scripts/eval/eval_cli.py recheck {ticket_code} --run-dir {run_dir}\n```\n"
        )
        tickets.append(
            {
                "ticket_code": ticket_code,
                "taxonomy_category": tax,
                "domain": dom,
                "module_target": mod,
                "severity": severity,
                "is_redline": is_red,
                "redline_code": rcode or None,
                "failure_attribution": primary_attr,
                "title": title,
                "summary": summary,
                "case_count": len(items),
                "sample_case_ids": sample_uids,
                "scenario_ids": sorted({i["scenario_id"] for i in items}),
                "related_files": related_files,
                "fix_prompt_md": redact_text(fix_prompt_md, max_len=4000),
            }
        )

    finished_at = datetime.now(timezone.utc).isoformat()
    versioned_manifest = {
        **manifest,
        "release_sha": manifest.get("release_sha") or _git_release_sha(repo_root),
        "prompt_registry_sha256": manifest.get("prompt_registry_sha256") or _prompt_registry_sha256(repo_root),
        "scenarios_sha256": manifest.get("scenarios_sha256") or catalog_sha256(),
        "finished_at": finished_at,
    }

    run_summary = {
        "run_id": run_id,
        "tier": str(manifest.get("tier") or "smoke"),
        "target": str(manifest.get("target") or "local"),
        "judge_mode": str(manifest.get("judge_mode") or "antigravity"),
        "status": str(manifest.get("status") or "COMPLETED"),
        "release_sha": versioned_manifest.get("release_sha"),
        "target_models": list(manifest.get("target_models") or []),
        "simulator_models": list(manifest.get("simulator_models") or []),
        "judge_models": list(manifest.get("judge_models") or []),
        "budget_cap_cny": float(manifest.get("budget_cap_cny") or 5.0),
        "total_cost_cny": round(total_cost_cny, 6),
        "cost_per_success_cny": cost_per_success_cny,
        "total_cases": total_cases,
        "passed_cases": passed_cases,
        "redline_fail_count": redline_fail_count,
        "pass_at_1": pass_at_1,
        "pass_pow_3": pass_pow_3,
        "flakiness_rate": flakiness_rate,
        "ttft_p50_ms": _percentile(ttfts, 0.50),
        "ttft_p95_ms": _percentile(ttfts, 0.95),
        "e2e_p95_ms": _percentile(e2es, 0.95),
        "l1_summary": manifest.get("l1_summary") or {},
        "domain_breakdown": domain_breakdown,
        "attribution_breakdown": attribution_counts,
        "manifest": versioned_manifest,
        "created_at": manifest.get("created_at") or finished_at,
        "finished_at": finished_at,
    }

    report_payload = {
        "run": run_summary,
        "cases": cases_out,
        "tickets": tickets,
    }
    (run_dir / "report.json").write_text(
        json.dumps(report_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (run_dir / "manifest.json").write_text(
        json.dumps(versioned_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    md_lines = [
        f"# InterviewBuddy Eval Report — `{run_id}`",
        "",
        f"- **Tier**: `{run_summary['tier']}` | **Target**: `{run_summary['target']}` | **Judge**: `{run_summary['judge_mode']}` | **Status**: `{run_summary['status']}`",
        f"- **pass@1**: `{pass_at_1}` | **pass^3**: `{pass_pow_3}` | **Flakiness**: `{flakiness_rate}`",
        f"- **Cases**: `{passed_cases}/{total_cases}` | **P0 Redlines**: `{redline_fail_count}`",
        f"- **TTFT P50/P95**: `{run_summary['ttft_p50_ms']}ms / {run_summary['ttft_p95_ms']}ms` | **Cost**: `¥{total_cost_cny:.4f}` (`¥/success={cost_per_success_cny}`)",
        "",
        "## Clustered `EV-xx` Defect Tickets",
        "",
    ]
    if not tickets:
        md_lines.append("No defect tickets generated (100% pass).")
    else:
        for t in tickets:
            md_lines.append(
                f"- **{t['ticket_code']}** [{t['severity']}] `{t['taxonomy_category']}` (`{t['module_target']}`) — {t['title']} ({t['failure_attribution']})"
            )
    (run_dir / "report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    write_zh_report(
        run_dir=run_dir,
        run_summary=run_summary,
        cases_out=cases_out,
        tickets=tickets,
        packets=packets,
        verdicts_by_uid=verdict_by_uid,
    )
    run_error_analysis(run_dir)

    return report_payload


def upload_run_bundle(
    *,
    run_dir: Path,
    cfg: EvalRuntimeConfig,
) -> dict[str, Any]:
    """Push finalized `report.json` to `POST /api/v1/ops/eval/runs`."""
    report_path = run_dir / "report.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"Missing finalized report.json in {run_dir}")
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    headers: dict[str, str] = {"Accept": "application/json", "Content-Type": "application/json"}
    tok = cfg.owner_token
    if tok:
        headers["X-Api-Token"] = tok
        headers["Authorization"] = f"Bearer {tok}"

    with build_httpx_client(cfg.base_url, insecure_tls=cfg.insecure_tls, timeout=60.0) as client:
        resp = request_with_retry(
            client,
            "POST",
            f"{cfg.base_url}/api/v1/ops/eval/runs",
            headers=headers,
            json_body=payload,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Upload failed HTTP {resp.status_code}: {redact_text(resp.text, max_len=500)}")
        return resp.json() if resp.content else {"ok": True, "status": resp.status_code}
