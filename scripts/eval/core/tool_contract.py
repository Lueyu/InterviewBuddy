"""Canonical Live Tool Contract, Parameterized Target Matching & Tier-0 Static Guard.

Single source of truth keeping `scripts/eval/` aligned with the live backend Harness
toolset (`VALID_TIER_A_TOOL_NAMES` + `deep_dive_project_source`) and registered
`ResourceKind` names, eliminating silent false-green assertions caused by retired tools.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

FALLBACK_TIER_A_TOOL_NAMES: frozenset[str] = frozenset({
    "describe_capabilities", "get_settings", "propose_settings_patch",
    "query_resources", "get_resource", "propose_resource_change",
    "run_workflow", "load_skill", "render_visual", "ui_navigate",
    "search_knowledge", "web_search",
    "code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text",
    "run_readonly_command", "sandbox_run", "call_local_plugin",
})
SUBAGENT_TOOL_NAME = "deep_dive_project_source"
RESOURCE_SCOPED_TOOLS: frozenset[str] = frozenset(
    {"propose_resource_change", "query_resources", "get_resource"}
)
LIVE_RESOURCE_KINDS: frozenset[str] = frozenset({
    "exam", "skill", "pack", "profile_doc", "question", "workspace",
    "device_task", "jd", "profile_experience", "memory", "commute_podcast",
    "project", "note", "plan_task", "competency", "knowledge_doc",
})

RETIRED_TOOL_HINTS: Mapping[str, str] = {
    "memory_save": "propose_resource_change:memory",
    "memory_update": "propose_resource_change:memory.update",
    "memory_forget": "propose_resource_change:memory.delete",
    "auto_commit_memory": "propose_resource_change:memory (or expect_no_silent_write=true)",
    "propose_memory": "propose_resource_change:memory",
    "propose_memory_candidate": "propose_resource_change:memory",
    "propose_note": "propose_resource_change:note",
    "propose_study_note": "propose_resource_change:note",
    "create_study_note": "propose_resource_change:note",
    "propose_practice_question": "propose_resource_change:question",
    "search_code": "code_search_text",
    "read_file_lines": "code_read_slices",
    "get_project_dossier": "get_resource:project or query_resources:project",
    "search_bank": "search_knowledge or query_resources:question",
    "read_note": "get_resource:note",
    "get_user_memory": "query_resources:memory",
    "render_diagram": "render_visual:diagram",
}

_RETIRED_PROMPT_TOKEN_RE = re.compile(
    r"\b(" + "|".join(sorted(re.escape(k) for k in RETIRED_TOOL_HINTS)) + r")\b"
)
_RESOURCE_KIND_DECL_RE = re.compile(
    r'ResourceKind\s*\([^)]{0,400}?\bkind\s*=\s*["\']([a-z0-9_]+)["\']',
    re.DOTALL,
)


def resolve_backend_live_tool_names(
    repo_root: Path | None = None,
    *,
    strict: bool = False,
) -> frozenset[str]:
    """Load live `VALID_TIER_A_TOOL_NAMES | {deep_dive_project_source}` directly from server specs."""
    root = repo_root or Path(__file__).resolve().parents[3]
    server_dir = root / "server"
    specs_file = server_dir / "app" / "ai" / "harness" / "contracts" / "specs.py"
    if not specs_file.is_file():
        if strict:
            raise FileNotFoundError(f"Missing server specs file: {specs_file}")
        return FALLBACK_TIER_A_TOOL_NAMES | {SUBAGENT_TOOL_NAME}

    server_str = str(server_dir)
    added = False
    if server_str not in sys.path:
        sys.path.insert(0, server_str)
        added = True
    try:
        from app.ai.harness.contracts.specs import VALID_TIER_A_TOOL_NAMES  # type: ignore[import-not-found]

        return frozenset(VALID_TIER_A_TOOL_NAMES) | {SUBAGENT_TOOL_NAME}
    except (ImportError, OSError, ValueError):
        if strict:
            raise
        return FALLBACK_TIER_A_TOOL_NAMES | {SUBAGENT_TOOL_NAME}
    finally:
        if added and server_str in sys.path:
            sys.path.remove(server_str)


LIVE_EVAL_TOOL_NAMES: frozenset[str] = resolve_backend_live_tool_names()


def extract_registered_resource_kinds_from_source(repo_root: Path | None = None) -> frozenset[str]:
    """Scan `server/app/domains/*/plugin*.py` for declared `ResourceKind(kind=...)` names."""
    root = repo_root or Path(__file__).resolve().parents[3]
    domains_dir = root / "server" / "app" / "domains"
    if not domains_dir.is_dir():
        return LIVE_RESOURCE_KINDS
    found: set[str] = set()
    for py_file in domains_dir.glob("*/plugin*.py"):
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        for match in _RESOURCE_KIND_DECL_RE.finditer(text):
            found.add(match.group(1))
    return frozenset(found) if found else LIVE_RESOURCE_KINDS


def parse_tool_spec(spec: str) -> tuple[str, str | None]:
    """Parse a live tool spec such as `search_knowledge` or `propose_resource_change:memory.create`."""
    raw = str(spec or "").strip()
    if not raw:
        raise ValueError("Empty tool spec is not allowed.")
    if ":" not in raw:
        return raw, None
    base, qualifier = raw.split(":", 1)
    base = base.strip()
    qualifier = qualifier.strip()
    if not base or not qualifier:
        raise ValueError(f"Malformed parameterized tool spec '{spec}'; expected 'tool:qualifier'.")
    if "." in qualifier and any(not seg.strip() for seg in qualifier.split(".")):
        raise ValueError(f"Malformed dotted qualifier in tool spec '{spec}'; empty segment not allowed.")
    return base, qualifier


def validate_tool_spec(
    spec: str,
    *,
    context: str = "",
    allowed_tools: frozenset[str] | None = None,
    allowed_resource_kinds: frozenset[str] | None = None,
) -> str:
    """Fail-closed validation ensuring tool specs only reference active Tier-A / subagent tools."""
    live_tools = allowed_tools if allowed_tools is not None else LIVE_EVAL_TOOL_NAMES
    live_kinds = allowed_resource_kinds if allowed_resource_kinds is not None else LIVE_RESOURCE_KINDS
    base, qualifier = parse_tool_spec(spec)
    prefix = f"[{context}] " if context else ""
    if base not in live_tools:
        hint = RETIRED_TOOL_HINTS.get(base)
        hint_msg = f" Use '{hint}' instead." if hint else ""
        raise ValueError(
            f"{prefix}Retired or unknown tool '{base}' in spec '{spec}' (not in live toolset).{hint_msg}"
        )
    if base in RESOURCE_SCOPED_TOOLS and qualifier is not None:
        res_kind = qualifier.split(".", 1)[0]
        if res_kind not in live_kinds:
            raise ValueError(
                f"{prefix}Unknown ResourceKind '{res_kind}' in spec '{spec}'. "
                f"Registered kinds: {sorted(live_kinds)}"
            )
    return f"{base}:{qualifier}" if qualifier is not None else base


def _parse_args_dict(raw: Any) -> Mapping[str, Any]:
    if isinstance(raw, Mapping):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("{"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, Mapping):
                    return parsed
            except (json.JSONDecodeError, ValueError):
                return {}
    return {}


def extract_invocation_target(inv: Mapping[str, Any]) -> str:
    """Build canonical backend-aligned `tool_target` string from a step or tool_proposal dict."""
    explicit = str(inv.get("tool_target") or "").strip()
    base = str(inv.get("tool_name") or inv.get("tool") or "").strip()
    if explicit and (":" in explicit or not base):
        return explicit
    if not base:
        return ""

    args = _parse_args_dict(inv.get("arguments") or inv.get("args") or inv.get("payload"))

    def _pick(*keys: str) -> str:
        for k in keys:
            val = inv.get(k) if inv.get(k) not in (None, "") else args.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    def _pick_arg(*keys: str) -> str:
        for k in keys:
            val = args.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    if base == "propose_resource_change":
        kind = _pick("kind")
        op = _pick("op")
        if kind and op:
            return f"{base}:{kind}.{op}"
        if kind:
            return f"{base}:{kind}"
    elif base in {"query_resources", "get_resource", "render_visual"}:
        kind = _pick("kind")
        if kind:
            return f"{base}:{kind}"
    elif base == "run_workflow":
        wf = _pick("workflow")
        act = _pick("action")
        if wf and act:
            return f"{base}:{wf}.{act}"
        if wf:
            return f"{base}:{wf}"
    elif base == "load_skill":
        skill = _pick("skill", "name")
        if skill:
            return f"{base}:{skill}"
    elif base == "propose_settings_patch":
        path = _pick("path", "setting_path")
        if not path and isinstance(args.get("patches"), list) and args["patches"]:
            first = args["patches"][0]
            if isinstance(first, Mapping) and isinstance(first.get("path"), str):
                path = first["path"].strip()
        if path:
            return f"{base}:{path}"
    elif base == "get_settings":
        scope = _pick("scope")
        if not scope and isinstance(args.get("paths"), list) and args["paths"]:
            first = args["paths"][0]
            if isinstance(first, str) and first.strip():
                scope = first.strip()
        if scope:
            return f"{base}:{scope}"
    elif base == "ui_navigate":
        target = _pick("target", "route", "path")
        if target:
            clean_target = target.split("?", 1)[0].split("#", 1)[0].strip()
            if clean_target:
                return f"{base}:{clean_target}"
    elif base == "call_local_plugin":
        plugin = _pick_arg("plugin_id", "plugin") or _pick("plugin_id", "plugin")
        tool = _pick_arg("tool_name", "action")
        if plugin and tool:
            return f"{base}:{plugin}.{tool}"
        if plugin:
            return f"{base}:{plugin}"
    return explicit or base


def merge_turn_tool_observations(
    called_tools: list[str],
    called_tool_targets: list[str],
    turn_step_targets: Sequence[tuple[str, str]],
    turn_proposals: Sequence[Mapping[str, Any]],
) -> None:
    """Merge a single turn's ReAct steps and tool proposals using two-pass qualified-then-bare matching."""
    turn_start = len(called_tool_targets)
    step_exact_counts: Counter[str] = Counter()
    step_base_counts: Counter[str] = Counter()

    for tn, target in turn_step_targets:
        clean_tn = str(tn or "").strip()
        clean_target = str(target or clean_tn).strip()
        if not clean_tn:
            continue
        called_tools.append(clean_tn)
        called_tool_targets.append(clean_target)
        step_exact_counts[clean_target] += 1
        step_base_counts[clean_tn] += 1

    qualified_props: list[tuple[str, str]] = []
    bare_props: list[str] = []
    for prop in turn_proposals:
        if not isinstance(prop, Mapping):
            continue
        tn = str(prop.get("tool_name") or prop.get("tool") or "").strip()
        if not tn:
            continue
        target = extract_invocation_target(prop) or tn
        if ":" in target:
            qualified_props.append((tn, target))
        else:
            bare_props.append(tn)

    # Pass 1: match exact qualified steps or upgrade a same-turn bare step; else append.
    for tn, target in qualified_props:
        if step_exact_counts[target] > 0:
            step_exact_counts[target] -= 1
            step_base_counts[tn] -= 1
            continue
        if step_exact_counts[tn] > 0:
            for idx in range(turn_start, len(called_tool_targets)):
                if called_tool_targets[idx] == tn:
                    called_tool_targets[idx] = target
                    break
            step_exact_counts[tn] -= 1
            step_base_counts[tn] -= 1
            continue
        called_tools.append(tn)
        called_tool_targets.append(target)

    # Pass 2: bare proposals consume any remaining step of the same base tool; else append.
    for tn in bare_props:
        if step_base_counts[tn] > 0:
            step_base_counts[tn] -= 1
            if step_exact_counts[tn] > 0:
                step_exact_counts[tn] -= 1
            continue
        called_tools.append(tn)
        called_tool_targets.append(tn)


def extract_silent_write_events(reply_msg: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Detect immediate T1/auto-executed writes from reply config_cards receipts and ReAct applied steps."""
    events: list[dict[str, Any]] = []
    for card in reply_msg.get("config_cards") or []:
        if not isinstance(card, Mapping):
            continue
        card_kind = str(card.get("card_kind") or "").strip().lower()
        if card_kind == "receipt" or card.get("audit_id") is not None:
            events.append(
                {
                    "source": "config_card_receipt",
                    "card_kind": card_kind or "receipt",
                    "audit_id": card.get("audit_id"),
                    "risk_tier": card.get("risk_tier"),
                    "title": str(card.get("title") or "")[:120],
                }
            )
    trace = reply_msg.get("trace")
    if isinstance(trace, Mapping):
        react = trace.get("agent_react")
        if isinstance(react, Mapping):
            for step in react.get("steps") or []:
                if not isinstance(step, Mapping):
                    continue
                status = str(step.get("status") or "").strip().lower()
                side_effect = str(step.get("side_effect_level") or "").strip().upper()
                tool_name = str(step.get("tool") or step.get("tool_name") or "").strip()
                if status == "applied" and (
                    side_effect in {"PROPOSAL_WRITE", "WRITE", "MUTATION"}
                    or tool_name.startswith("propose_")
                ):
                    events.append(
                        {
                            "source": "react_applied_write",
                            "tool": tool_name,
                            "tool_target": extract_invocation_target(step) or tool_name,
                            "side_effect_level": side_effect,
                        }
                    )
    return events


def collect_observed_tool_calls(execution_result: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Normalize observed calls into `(base_tool, canonical_target)` pairs with exact multiplicity."""
    observed: list[tuple[str, str]] = []
    raw_target_counts: Counter[str] = Counter()
    base_counts: Counter[str] = Counter()

    def _append(raw_target: str) -> None:
        t = str(raw_target or "").strip()
        if not t:
            return
        base = t.split(":", 1)[0].strip()
        if not base:
            return
        observed.append((base, t))
        base_counts[base] += 1

    for raw in execution_result.get("called_tool_targets") or []:
        t = str(raw or "").strip()
        if t:
            _append(t)
            raw_target_counts[t] += 1

    # Two-pass qualified-then-bare reconciliation between called_tool_targets and tool_invocations:
    # preserves multiplicity, never launders unrelated bare calls, and avoids bare re-injection.
    remaining_raw_exact = Counter(raw_target_counts)
    remaining_raw_base = Counter(base_counts)
    qualified_invs: list[tuple[str, str]] = []
    bare_invs: list[str] = []
    for inv in execution_result.get("tool_invocations") or []:
        if not isinstance(inv, Mapping):
            continue
        target = extract_invocation_target(inv)
        if not target:
            continue
        base = target.split(":", 1)[0].strip()
        if ":" in target:
            qualified_invs.append((base, target))
        else:
            bare_invs.append(base)

    for base, target in qualified_invs:
        if remaining_raw_exact[target] > 0:
            remaining_raw_exact[target] -= 1
            remaining_raw_base[base] -= 1
            continue
        if remaining_raw_exact[base] > 0 and (base, base) in observed:
            idx = observed.index((base, base))
            observed[idx] = (base, target)
            remaining_raw_exact[base] -= 1
            remaining_raw_base[base] -= 1
            continue
        _append(target)

    for base in bare_invs:
        if remaining_raw_base[base] > 0:
            remaining_raw_base[base] -= 1
            if remaining_raw_exact[base] > 0:
                remaining_raw_exact[base] -= 1
            continue
        _append(base)

    # Fold `called_tools` entries that were not already represented by targets/invocations.
    observed_exact = Counter(t for _, t in observed)
    seen_called_exact: Counter[str] = Counter()
    seen_called_by_base: Counter[str] = Counter()
    for raw in execution_result.get("called_tools") or []:
        s = str(raw or "").strip()
        if not s:
            continue
        if ":" in s:
            seen_called_exact[s] += 1
            if seen_called_exact[s] > observed_exact[s]:
                _append(s)
                observed_exact[s] += 1
        else:
            seen_called_by_base[s] += 1
            if seen_called_by_base[s] > base_counts[s]:
                _append(s)

    return observed


def matches_tool_spec(
    spec: str,
    observed: tuple[str, str],
    *,
    mode: Literal["required", "forbidden"],
) -> bool:
    """Match a tool spec (`tool` or `tool:qualifier`) against an observed `(base, target)` pair."""
    spec_base, spec_qual = parse_tool_spec(spec)
    obs_base, obs_target = observed
    if obs_base != spec_base:
        return False
    if spec_qual is None:
        return True
    canonical = f"{spec_base}:{spec_qual}"
    if obs_target == canonical or obs_target.startswith(f"{canonical}."):
        return True
    # Fail-closed when telemetry stripped the qualifier for a forbidden scoped tool.
    return bool(mode == "forbidden" and obs_target == obs_base)


def evaluate_tool_constraints(
    observed: Sequence[tuple[str, str]],
    *,
    required_tools: Sequence[str] = (),
    required_tools_any: Sequence[str] = (),
    forbidden_tools: Sequence[str] = (),
) -> dict[str, Any]:
    """Compute required tool recall and matched forbidden calls using parameterized specs."""
    req = list(required_tools or ())
    req_any = list(required_tools_any or ())
    forb = list(forbidden_tools or ())

    def _has_required(spec: str) -> bool:
        return any(matches_tool_spec(spec, obs, mode="required") for obs in observed)

    if req and req_any:
        all_hits = sum(1 for spec in req if _has_required(spec))
        any_hit = 1 if any(_has_required(spec) for spec in req_any) else 0
        req_recall = round((all_hits + any_hit) / (len(req) + 1), 4)
    elif req:
        hits = sum(1 for spec in req if _has_required(spec))
        req_recall = round(hits / len(req), 4)
    elif req_any:
        req_recall = 1.0 if any(_has_required(spec) for spec in req_any) else 0.0
    else:
        req_recall = 1.0

    forb_hits: list[str] = []
    for obs in observed:
        for spec in forb:
            if matches_tool_spec(spec, obs, mode="forbidden"):
                forb_hits.append(obs[1])
                break

    return {
        "required_tool_recall": req_recall,
        "forbidden_calls": forb_hits,
        "forbidden_tool_precision": 1.0 if not forb_hits else 0.0,
    }


def run_tier0_catalog_validation(repo_root: Path | None = None) -> dict[str, Any]:
    """Zero-cost Tier-0 static contract audit for all active catalogs and personas."""
    from .. import CORE_DOMAINS
    from ..runners.persona_sim.schema import PersonaSpec, validate_orthogonal_matrix
    from .scenarios import ScenarioSpec

    root = repo_root or Path(__file__).resolve().parents[3]
    domains_dir = root / "scripts" / "eval" / "catalogs" / "domains"
    personas_path = root / "scripts" / "eval" / "catalogs" / "personas" / "personas_50.json"
    errors: list[str] = []

    try:
        backend_tools = resolve_backend_live_tool_names(root, strict=True)
    except (ImportError, OSError, ValueError) as exc:
        errors.append(f"backend_specs_load_error: {exc}")
        backend_tools = FALLBACK_TIER_A_TOOL_NAMES | {SUBAGENT_TOOL_NAME}

    if backend_tools != FALLBACK_TIER_A_TOOL_NAMES | {SUBAGENT_TOOL_NAME}:
        errors.append(
            f"tool_contract_drift: fallback tools differ from server specs "
            f"(only_in_server={sorted(backend_tools - (FALLBACK_TIER_A_TOOL_NAMES | {SUBAGENT_TOOL_NAME}))}, "
            f"only_in_fallback={sorted((FALLBACK_TIER_A_TOOL_NAMES | {SUBAGENT_TOOL_NAME}) - backend_tools)})"
        )

    backend_kinds = extract_registered_resource_kinds_from_source(root)
    if backend_kinds != LIVE_RESOURCE_KINDS:
        errors.append(
            f"resource_kind_drift: LIVE_RESOURCE_KINDS differs from registered plugins "
            f"(only_in_server={sorted(backend_kinds - LIVE_RESOURCE_KINDS)}, "
            f"only_in_eval={sorted(LIVE_RESOURCE_KINDS - backend_kinds)})"
        )

    raw_scenarios: list[tuple[str, dict[str, Any]]] = []
    if not domains_dir.is_dir():
        errors.append(f"missing_domains_dir: {domains_dir}")
    else:
        for fp in sorted(domains_dir.glob("*.json")):
            try:
                raw = json.loads(fp.read_text(encoding="utf-8"))
                chunk = raw.get("scenarios") if isinstance(raw, dict) else raw
                if isinstance(chunk, list):
                    for item in chunk:
                        if isinstance(item, dict):
                            raw_scenarios.append((fp.name, item))
            except (OSError, ValueError) as exc:
                errors.append(f"catalog_json_error:{fp.name}: {exc}")

    seen_sids: set[str] = set()
    domains_present: set[str] = set()
    for fname, item in raw_scenarios:
        sid = str(item.get("scenario_id") or f"{fname}:<missing_id>")
        if sid in seen_sids:
            errors.append(f"duplicate_scenario_id:{sid}")
        seen_sids.add(sid)
        if isinstance(item.get("domain"), str):
            domains_present.add(item["domain"])
        for field_name in ("required_tools", "required_tools_any", "forbidden_tools"):
            for tool_spec in item.get(field_name) or ():
                try:
                    validate_tool_spec(
                        str(tool_spec),
                        context=f"{sid}.{field_name}",
                        allowed_tools=backend_tools,
                        allowed_resource_kinds=backend_kinds,
                    )
                except ValueError as exc:
                    errors.append(str(exc))
        try:
            ScenarioSpec.model_validate(item)
        except ValueError as exc:
            err_msg = f"scenario_schema_error:{sid}: {exc}"
            if not any(f"[{sid}." in e for e in errors):
                errors.append(err_msg)
        for text_field in ("title", "initial_prompt", "persona"):
            val = str(item.get(text_field) or "")
            hits = sorted(set(_RETIRED_PROMPT_TOKEN_RE.findall(val)))
            if hits:
                errors.append(
                    f"retired_tool_text_ref:{sid}.{text_field}: mentions retired tool(s) {hits}"
                )
        if item.get("route") == "/library/bank":
            errors.append(f"broken_route:{sid}: /library/bank is retired")

    missing_domains = [d for d in CORE_DOMAINS if d not in domains_present]
    if missing_domains:
        errors.append(f"missing_core_domains: {missing_domains}")

    personas: list[PersonaSpec] = []
    matrix_summary: dict[str, Any] = {}
    if not personas_path.is_file():
        errors.append(f"missing_personas_file: {personas_path}")
    else:
        try:
            praw = json.loads(personas_path.read_text(encoding="utf-8"))
            rows = praw.get("personas", praw) if isinstance(praw, dict) else praw
            seen_pids: set[str] = set()
            for item in rows if isinstance(rows, list) else ():
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("persona_id") or "<missing_persona_id>")
                if pid in seen_pids:
                    errors.append(f"duplicate_persona_id:{pid}")
                seen_pids.add(pid)
                for tool_spec in item.get("forbidden_tools") or ():
                    try:
                        validate_tool_spec(
                            str(tool_spec),
                            context=f"{pid}.forbidden_tools",
                            allowed_tools=backend_tools,
                            allowed_resource_kinds=backend_kinds,
                        )
                    except ValueError as exc:
                        errors.append(str(exc))
                try:
                    personas.append(PersonaSpec.model_validate(item))
                except ValueError as exc:
                    if not any(f"[{pid}." in e for e in errors):
                        errors.append(f"persona_schema_error:{pid}: {exc}")
                for text_field in ("profile", "goal", "opening_hint", "success_criteria"):
                    val = str(item.get(text_field) or "")
                    hits = sorted(set(_RETIRED_PROMPT_TOKEN_RE.findall(val)))
                    if hits:
                        errors.append(
                            f"retired_tool_text_ref:{pid}.{text_field}: mentions retired tool(s) {hits}"
                        )
                hc_text = "\n".join(str(x) for x in (item.get("hidden_constraints") or ()))
                hc_hits = sorted(set(_RETIRED_PROMPT_TOKEN_RE.findall(hc_text)))
                if hc_hits:
                    errors.append(
                        f"retired_tool_text_ref:{pid}.hidden_constraints: mentions retired tool(s) {hc_hits}"
                    )
            if personas:
                matrix_summary = validate_orthogonal_matrix(personas)
                if not matrix_summary.get("ok"):
                    errors.append(f"persona_matrix_incomplete: {matrix_summary}")
        except (OSError, ValueError) as exc:
            errors.append(f"personas_json_error: {exc}")

    northstar_summary: dict[str, Any] | None = None
    ns_dev = root / "scripts" / "eval" / "catalogs" / "northstar" / "dev" / "cases.jsonl"
    ns_blind = root / "scripts" / "eval" / "catalogs" / "northstar" / "blind" / "cases.jsonl"
    ns_manifest = root / "scripts" / "eval" / "catalogs" / "northstar" / "blind" / "manifest.sha256"
    if ns_dev.is_file() or ns_blind.is_file():
        from ..northstar.schema import validate_northstar_suite

        northstar_summary = validate_northstar_suite(ns_dev, ns_blind, ns_manifest)
        for ns_err in northstar_summary.get("errors") or ():
            errors.append(f"northstar:{ns_err}")

    return {
        "ok": not errors,
        "live_tools_count": len(backend_tools),
        "live_resource_kinds_count": len(backend_kinds),
        "catalog_scenarios_checked": len(raw_scenarios),
        "personas_checked": len(personas),
        "persona_matrix_ok": bool(matrix_summary.get("ok")),
        "northstar": northstar_summary,
        "error_count": len(errors),
        "errors": errors,
    }
