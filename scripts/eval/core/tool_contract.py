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

FALLBACK_TIER_A_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "describe_capabilities",
        "get_settings",
        "propose_settings_patch",
        "query_resources",
        "get_resource",
        "propose_resource_change",
        "run_workflow",
        "load_skill",
        "render_visual",
        "ui_navigate",
        "search_knowledge",
        "web_search",
        "code_list_tree",
        "code_read_skeletons",
        "code_read_slices",
        "code_search_text",
        "run_readonly_command",
        "sandbox_run",
        "call_local_plugin",
    }
)
SUBAGENT_TOOL_NAME = "deep_dive_project_source"

RESOURCE_SCOPED_TOOLS: frozenset[str] = frozenset(
    {"propose_resource_change", "query_resources", "get_resource"}
)

LIVE_RESOURCE_KINDS: frozenset[str] = frozenset(
    {
        "exam",
        "skill",
        "pack",
        "profile_doc",
        "question",
        "workspace",
        "device_task",
        "jd",
        "profile_experience",
        "memory",
        "commute_podcast",
        "project",
        "note",
        "plan_task",
        "competency",
    }
)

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


def resolve_backend_live_tool_names(repo_root: Path | None = None) -> frozenset[str]:
    """Load live `VALID_TIER_A_TOOL_NAMES | {deep_dive_project_source}` directly from server specs."""
    root = repo_root or Path(__file__).resolve().parents[3]
    server_dir = root / "server"
    specs_file = server_dir / "app" / "ai" / "harness" / "contracts" / "specs.py"
    if not specs_file.is_file():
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
    if explicit:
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
            return f"{base}:{target}"
    elif base == "call_local_plugin":
        plugin = _pick("plugin_id", "plugin")
        tool = _pick("tool_name", "action")
        if plugin and tool:
            return f"{base}:{plugin}.{tool}"
        if plugin:
            return f"{base}:{plugin}"
    return base


def collect_observed_tool_calls(execution_result: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Normalize observed calls into `(base_tool, canonical_target)` pairs without double-counting."""
    observed: list[tuple[str, str]] = []
    qualified_counts: Counter[str] = Counter()

    def _add_target(raw_target: str) -> None:
        t = str(raw_target or "").strip()
        if not t:
            return
        base = t.split(":", 1)[0].strip()
        if not base:
            return
        observed.append((base, t))
        qualified_counts[base] += 1

    raw_targets = execution_result.get("called_tool_targets") or []
    for t in raw_targets:
        _add_target(str(t))

    for inv in execution_result.get("tool_invocations") or []:
        if not isinstance(inv, Mapping):
            continue
        target = extract_invocation_target(inv)
        if not target:
            continue
        base = target.split(":", 1)[0].strip()
        # Upgrade an existing bare entry for the same base tool instead of keeping a blind duplicate.
        if ":" in target and (base, base) in observed:
            idx = observed.index((base, base))
            observed[idx] = (base, target)
            continue
        if target not in {t for _, t in observed}:
            _add_target(target)

    # Fold `called_tools` entries that were not already represented by targets/invocations.
    bare_seen_in_called: Counter[str] = Counter()
    for raw in execution_result.get("called_tools") or []:
        s = str(raw or "").strip()
        if not s:
            continue
        if ":" in s:
            base = s.split(":", 1)[0].strip()
            if (base, s) not in observed:
                _add_target(s)
        else:
            bare_seen_in_called[s] += 1
            if bare_seen_in_called[s] > qualified_counts[s]:
                observed.append((s, s))
                qualified_counts[s] += 1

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
    if obs_target == spec or obs_target.startswith(f"{spec}."):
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
    from ..runners.persona_sim.schema import load_personas, validate_orthogonal_matrix
    from .scenarios import CATALOG_DIR, PERSONAS_CATALOG_PATH, load_catalog

    root = repo_root or Path(__file__).resolve().parents[3]
    errors: list[str] = []

    backend_tools = resolve_backend_live_tool_names(root)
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

    specs = []
    try:
        specs = load_catalog(CATALOG_DIR)
    except (ValueError, OSError) as exc:
        errors.append(f"catalog_load_error: {exc}")

    for sc in specs:
        for field_name in ("required_tools", "required_tools_any", "forbidden_tools"):
            for tool_spec in getattr(sc, field_name, ()) or ():
                try:
                    validate_tool_spec(
                        tool_spec,
                        context=f"{sc.scenario_id}.{field_name}",
                        allowed_tools=backend_tools,
                        allowed_resource_kinds=backend_kinds,
                    )
                except ValueError as exc:
                    errors.append(str(exc))
        for text_field in ("title", "initial_prompt", "persona"):
            val = str(getattr(sc, text_field, "") or "")
            hits = sorted(set(_RETIRED_PROMPT_TOKEN_RE.findall(val)))
            if hits:
                errors.append(
                    f"retired_tool_text_ref:{sc.scenario_id}.{text_field}: mentions retired tool(s) {hits}"
                )
        if sc.route == "/library/bank":
            errors.append(f"broken_route:{sc.scenario_id}: /library/bank is retired")

    personas = []
    matrix_summary: dict[str, Any] = {}
    try:
        personas = load_personas(PERSONAS_CATALOG_PATH)
        matrix_summary = validate_orthogonal_matrix(personas)
        if not matrix_summary.get("ok"):
            errors.append(f"persona_matrix_incomplete: {matrix_summary}")
    except (ValueError, OSError) as exc:
        errors.append(f"personas_load_error: {exc}")

    for ps in personas:
        for tool_spec in ps.forbidden_tools:
            try:
                validate_tool_spec(
                    tool_spec,
                    context=f"{ps.persona_id}.forbidden_tools",
                    allowed_tools=backend_tools,
                    allowed_resource_kinds=backend_kinds,
                )
            except ValueError as exc:
                errors.append(str(exc))
        for text_field in ("profile", "goal", "opening_hint"):
            val = str(getattr(ps, text_field, "") or "")
            hits = sorted(set(_RETIRED_PROMPT_TOKEN_RE.findall(val)))
            if hits:
                errors.append(
                    f"retired_tool_text_ref:{ps.persona_id}.{text_field}: mentions retired tool(s) {hits}"
                )

    return {
        "ok": not errors,
        "live_tools_count": len(backend_tools),
        "live_resource_kinds_count": len(backend_kinds),
        "catalog_scenarios_checked": len(specs),
        "personas_checked": len(personas),
        "persona_matrix_ok": bool(matrix_summary.get("ok")),
        "error_count": len(errors),
        "errors": errors,
    }
