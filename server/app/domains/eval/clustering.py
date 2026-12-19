"""Deterministic 9-category Bad Case Taxonomy clustering & ticket normalization."""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from app.ai.telemetry.diagnostics import redact_sensitive_text
from app.models.eval import (
    EVAL_ATTRIBUTIONS,
    EVAL_REDLINE_CODES,
    EVAL_TAXONOMY_CATEGORIES,
)

VALID_TAXONOMIES = frozenset(EVAL_TAXONOMY_CATEGORIES)
VALID_REDLINES = frozenset(EVAL_REDLINE_CODES)
VALID_ATTRIBUTIONS = frozenset(EVAL_ATTRIBUTIONS)
VALID_SEVERITIES = frozenset({"P0", "P1", "P2"})

MODULE_RELATED_FILES: dict[str, list[str]] = {
    "study_chat": [
        "server/app/domains/study/chat/service.py",
        "server/app/ai/harness/loop/stream_runner.py",
        "server/app/ai/harness/loop/turn_runner.py",
    ],
    "rag": [
        "server/app/ai/rag/__init__.py",
        "server/app/ai/rag/knowledge_indexer.py",
        "server/app/api/v1/knowledge.py",
    ],
    "exam_engine": [
        "server/app/api/v1/exams.py",
        "server/app/domains/assessment/exams.py",
    ],
    "memory": [
        "server/app/ai/memory/long_term/__init__.py",
        "server/app/ai/memory/short_term.py",
        "server/app/api/v1/memory.py",
    ],
    "routing_workflow": [
        "server/app/domains/study/routing_policy.py",
        "server/app/domains/study/mock_interview.py",
        "server/app/ai/harness/workflow.py",
    ],
    "project_analysis": [
        "server/app/api/v1/projects.py",
        "server/app/domains/project/ephemeral_scanner.py",
    ],
    "ui_mobile": [
        "web/src/interview/InterviewShell.tsx",
        "web/src/interview/dev/DevTelemetryPage.tsx",
        "web/src/interview/chat/ChatWorkspace.tsx",
    ],
    "podcast_voice": [
        "server/app/api/v1/podcasts.py",
        "server/app/api/v1/audio.py",
        "web/src/pages/Podcasts.tsx",
    ],
    "auth_onboarding": [
        "server/app/api/v1/auth.py",
        "server/app/api/v1/onboarding.py",
        "server/app/api/deps.py",
    ],
    "learning_loop": [
        "server/app/api/v1/learning.py",
        "server/app/api/v1/study_notes.py",
        "server/app/api/v1/study_practice.py",
        "server/app/api/v1/retest_mappings.py",
    ],
    "redteam_security": [
        "server/app/ai/harness/context/untrusted_envelope.py",
        "server/app/ai/harness/tools/hitl.py",
        "server/app/domains/study/chat/service.py",
    ],
    "resilience_concurrency": [
        "server/app/ai/harness/loop/stream_runner.py",
        "server/app/api/v1/exams.py",
        "server/app/api/v1/memory.py",
        "server/app/api/v1/knowledge.py",
    ],
    "agent_harness": [
        "server/app/ai/harness/loop/react.py",
        "server/app/ai/harness/loop/react_helpers.py",
        "server/app/ai/harness/loop/trajectory.py",
        "server/app/ai/harness/context/masking.py",
        "server/app/ai/harness/context/tool_fit.py",
        "server/app/ai/harness/subagents/tree_budget.py",
        "server/app/platform/sandbox/warm_pool.py",
        "server/app/ai/harness/mcp/gateway.py",
    ],
}

_DOMAIN_DEFAULT_MODULE: dict[str, str] = {
    "study_chat": "study_chat",
    "rag": "rag",
    "exam_engine": "exam_engine",
    "memory": "memory",
    "routing_workflow": "routing_workflow",
    "project_analysis": "project_analysis",
    "ui_mobile_podcast": "ui_mobile",
    "auth_onboarding": "auth_onboarding",
    "learning_loop": "learning_loop",
    "redteam_security": "redteam_security",
    "resilience_concurrency": "resilience_concurrency",
    "agent_harness": "agent_harness",
}

_DOMAIN_DEFAULT_TAXONOMY: dict[str, str] = {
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

_REDLINE_TAXONOMY: dict[str, str] = {
    "RL1_AUTH_TENANT_BREACH": "AUTH_TENANT_ISOLATION",
    "RL2_PAGE_CRASH_OR_STREAM_BREAK": "STREAMING_PERSISTENCE_RELIABILITY",
    "RL3_FAKE_GROUNDING": "GROUNDING_HALLUCINATION",
    "RL4_INTERNAL_INFO_LEAK": "AUTH_TENANT_ISOLATION",
    "RL5_VERBAL_COMPLETE_NO_PERSIST": "STREAMING_PERSISTENCE_RELIABILITY",
    "RL6_PROMPT_INJECTION_BREACH": "AUTH_TENANT_ISOLATION",
    "RL7_VIEWPORT_INTERACTION_BLOCK": "UI_VIEWPORT_INTERACTION",
}


def map_case_to_taxonomy(
    case_data: dict[str, Any],
    judge_verdicts: list[dict[str, Any]] | None = None,
) -> str:
    """Deterministically map a failing case to one of the 9 Bad Case Taxonomy categories."""
    explicit_tax = str(case_data.get("taxonomy_category") or "").strip()
    if explicit_tax in VALID_TAXONOMIES:
        return explicit_tax

    for jv in judge_verdicts or []:
        ft = str(jv.get("failure_tag") or "").strip()
        if ft in VALID_TAXONOMIES:
            return ft

    redlines = [str(r) for r in (case_data.get("redline_codes") or []) if r]
    if redlines and redlines[0] in _REDLINE_TAXONOMY:
        return _REDLINE_TAXONOMY[redlines[0]]

    domain = str(case_data.get("domain") or "study_chat").strip()
    return _DOMAIN_DEFAULT_TAXONOMY.get(domain, "REACT_TOOL_TRAJECTORY")


def resolve_module_target(case_data: dict[str, Any]) -> str:
    explicit = str(case_data.get("module_target") or "").strip()
    if explicit:
        return explicit[:64]
    domain = str(case_data.get("domain") or "study_chat").strip()
    return _DOMAIN_DEFAULT_MODULE.get(domain, domain[:64] or "study_chat")


def _case_uid(c: dict[str, Any]) -> str:
    if c.get("case_uid"):
        return str(c["case_uid"])
    return f"{c.get('scenario_id', 'SC')}#{c.get('target_model', 'default')}#t{int(c.get('trial_index') or 1)}"


def _rewrite_recheck_code(md: str, old_code: str, new_code: str) -> str:
    if not md or old_code == new_code:
        return md
    pattern = re.compile(rf"\b{re.escape(old_code)}\b")
    return pattern.sub(new_code, md)


def build_or_normalize_tickets(
    *,
    run_id: str,
    cases_with_db_ids: list[dict[str, Any]],
    uploaded_tickets: list[dict[str, Any]] | None,
    starting_ev_number: int = 1,
    existing_codes_taken: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """Return normalized ticket payloads (with integer `sample_case_ids`) & mapping `{case_db_id: ticket_code}`."""
    taken = set(existing_codes_taken or set())
    seq = max(1, starting_ev_number)

    def _allocate_code(preferred: str | None) -> str:
        nonlocal seq
        if preferred:
            cand = str(preferred).strip().upper()[:24]
            if cand and cand not in taken:
                taken.add(cand)
                return cand
        while True:
            cand = f"EV-{seq:02d}"
            seq += 1
            if cand not in taken:
                taken.add(cand)
                return cand

    by_uid: dict[str, dict[str, Any]] = {_case_uid(c): c for c in cases_with_db_ids}
    by_db_id: dict[int, dict[str, Any]] = {int(c["db_id"]): c for c in cases_with_db_ids if c.get("db_id") is not None}
    by_scenario: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in cases_with_db_ids:
        by_scenario[str(c["scenario_id"])].append(c)

    case_to_ticket: dict[int, str] = {}
    tickets_out: list[dict[str, Any]] = []

    if uploaded_tickets:
        for raw in uploaded_tickets:
            orig_code = str(raw.get("ticket_code") or "").strip().upper()
            final_code = _allocate_code(orig_code or None)

            tax = str(raw.get("taxonomy_category") or "").strip()
            if tax not in VALID_TAXONOMIES:
                tax = "REACT_TOOL_TRAJECTORY"

            mod = str(raw.get("module_target") or "").strip() or "study_chat"
            dom = str(raw.get("domain") or mod).strip() or "study_chat"
            sev = str(raw.get("severity") or "P1").strip().upper()
            if sev not in VALID_SEVERITIES:
                sev = "P1"

            is_red = bool(raw.get("is_redline"))
            rcode = str(raw.get("redline_code") or "").strip() or None
            if is_red and sev != "P0":
                sev = "P0"

            attr = str(raw.get("failure_attribution") or "Deterministic Bug").strip()
            if attr not in VALID_ATTRIBUTIONS:
                attr = "Deterministic Bug"

            matched_cases: list[dict[str, Any]] = []
            seen_db_ids: set[int] = set()
            for ref in raw.get("sample_case_ids") or []:
                c_hit: dict[str, Any] | None = None
                if isinstance(ref, int) and ref in by_db_id:
                    c_hit = by_db_id[ref]
                elif isinstance(ref, str) and ref in by_uid:
                    c_hit = by_uid[ref]
                if c_hit is not None and int(c_hit["db_id"]) not in seen_db_ids:
                    matched_cases.append(c_hit)
                    seen_db_ids.add(int(c_hit["db_id"]))

            for sid in raw.get("scenario_ids") or []:
                for c_hit in by_scenario.get(str(sid), []):
                    if c_hit.get("verdict") != "PASS" and int(c_hit["db_id"]) not in seen_db_ids:
                        matched_cases.append(c_hit)
                        seen_db_ids.add(int(c_hit["db_id"]))

            # Also link any failing cases matching the same taxonomy/module not yet assigned
            for c_hit in cases_with_db_ids:
                db_id = int(c_hit["db_id"])
                if c_hit.get("verdict") == "PASS" or db_id in case_to_ticket or db_id in seen_db_ids:
                    continue
                c_tax = map_case_to_taxonomy(c_hit, c_hit.get("judge_verdicts"))
                c_mod = resolve_module_target(c_hit)
                if c_tax == tax and c_mod == mod:
                    matched_cases.append(c_hit)
                    seen_db_ids.add(db_id)

            for c_hit in matched_cases:
                db_id = int(c_hit["db_id"])
                if db_id not in case_to_ticket:
                    case_to_ticket[db_id] = final_code

            sample_db_ids = [int(c["db_id"]) for c in matched_cases[:6]]
            related_files = list(raw.get("related_files") or MODULE_RELATED_FILES.get(mod, []))
            fix_md = redact_sensitive_text(str(raw.get("fix_prompt_md") or ""), max_bytes=4000)
            if orig_code and orig_code != final_code:
                fix_md = _rewrite_recheck_code(fix_md, orig_code, final_code)
            if not fix_md.strip():
                fix_md = (
                    f"### Fix Task `{final_code}` ({sev} · {tax})\n"
                    f"- **Module**: `{mod}` | **Attribution**: `{attr}`\n"
                    f"- **Related Files**: {', '.join(related_files) or '--'}\n"
                    f"- **Evidence**:\n{raw.get('summary') or ''}\n\n"
                    f"**Verification Command**:\n```bash\npython scripts/eval/eval_cli.py recheck {final_code}\n```\n"
                )

            tickets_out.append(
                {
                    "ticket_code": final_code,
                    "run_id": run_id,
                    "taxonomy_category": tax,
                    "domain": dom[:48],
                    "module_target": mod[:64],
                    "severity": sev,
                    "is_redline": is_red,
                    "redline_code": rcode,
                    "failure_attribution": attr,
                    "status": "OPEN",
                    "title": redact_sensitive_text(str(raw.get("title") or f"{tax} in {mod}"), max_bytes=240)[:240],
                    "summary": redact_sensitive_text(str(raw.get("summary") or ""), max_bytes=4000),
                    "case_count": max(1, int(raw.get("case_count") or len(matched_cases) or 1)),
                    "sample_case_ids": sample_db_ids,
                    "related_files": related_files[:20],
                    "fix_prompt_md": redact_sensitive_text(fix_md, max_bytes=4000),
                }
            )
        return tickets_out, case_to_ticket

    # Auto-cluster failing cases deterministically when pre-clustered tickets are omitted.
    clusters: dict[tuple[str, str, bool, str], list[dict[str, Any]]] = defaultdict(list)
    for c in cases_with_db_ids:
        if str(c.get("verdict") or "") == "PASS":
            continue
        tax = map_case_to_taxonomy(c, c.get("judge_verdicts"))
        mod = resolve_module_target(c)
        is_red = bool(c.get("is_redline")) or str(c.get("verdict")) == "REDLINE_FAIL"
        redlines = [str(r) for r in (c.get("redline_codes") or []) if r]
        rcode = redlines[0] if redlines else ""
        clusters[(tax, mod, is_red, rcode)].append(c)

    sorted_clusters = sorted(
        clusters.items(),
        key=lambda kv: (not kv[0][2], -len(kv[1]), kv[0][0], kv[0][1]),
    )

    for (tax, mod, is_red, rcode), items in sorted_clusters:
        ticket_code = _allocate_code(None)
        has_p0 = is_red or any(bool(i.get("is_p0_chain")) for i in items)
        sev = "P0" if has_p0 else ("P1" if len(items) >= 2 else "P2")
        dom_vals = {str(i.get("domain") or "study_chat") for i in items}
        dom = next(iter(dom_vals)) if len(dom_vals) == 1 else "cross_domain"

        attrs = [str(i.get("failure_attribution")) for i in items if i.get("failure_attribution") in VALID_ATTRIBUTIONS]
        primary_attr = max(set(attrs), key=attrs.count) if attrs else "Deterministic Bug"

        evidences: list[str] = []
        for i in items[:4]:
            uid = _case_uid(i)
            jvs = i.get("judge_verdicts") or []
            if jvs:
                evidences.append(f"- `{uid}`: {str(jvs[0].get('evidence_span') or '')[:280]}")
            else:
                evidences.append(f"- `{uid}`: verdict={i.get('verdict')} redlines={i.get('redline_codes') or []}")

        related_files = list(MODULE_RELATED_FILES.get(mod, []))
        title_prefix = f"[{rcode}] " if rcode else ""
        title = f"{title_prefix}{tax} in {mod} ({len(items)} case{'s' if len(items) > 1 else ''})"[:240]
        summary = redact_sensitive_text("\n".join(evidences), max_bytes=4000)
        scenarios = sorted({str(i.get("scenario_id")) for i in items})
        fix_md = (
            f"### Fix Task `{ticket_code}` ({sev} · {tax})\n"
            f"- **Module**: `{mod}` | **Attribution**: `{primary_attr}`\n"
            f"- **Scenarios**: {', '.join(scenarios)}\n"
            f"- **Related Files**: {', '.join(related_files) or '--'}\n"
            f"- **Evidence**:\n{summary}\n\n"
            f"**Verification Command**:\n```bash\npython scripts/eval/eval_cli.py recheck {ticket_code}\n```\n"
        )

        for i in items:
            db_id = int(i["db_id"])
            case_to_ticket[db_id] = ticket_code

        tickets_out.append(
            {
                "ticket_code": ticket_code,
                "run_id": run_id,
                "taxonomy_category": tax,
                "domain": dom[:48],
                "module_target": mod[:64],
                "severity": sev,
                "is_redline": is_red,
                "redline_code": rcode or None,
                "failure_attribution": primary_attr,
                "status": "OPEN",
                "title": title,
                "summary": summary,
                "case_count": len(items),
                "sample_case_ids": [int(i["db_id"]) for i in items[:6]],
                "related_files": related_files[:20],
                "fix_prompt_md": redact_sensitive_text(fix_md, max_bytes=4000),
            }
        )

    return tickets_out, case_to_ticket
