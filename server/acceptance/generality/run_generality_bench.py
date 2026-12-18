"""60-Case Generality Benchmark & Deterministic Real-LLM Baseline Runner (Track W2-0).

Provisions a fresh isolated `interviewbuddy_gen_<uuid>_test` database on local PG16,
boots a real `uvicorn` instance on `127.0.0.1:<free_port>` with live LLM credentials,
executes all cases via real HTTP `/api/v1/study/sessions/{id}/messages` (plus real Web UI
HITL approval via `/api/v1/tool-invocations/{id}/approve` when configured), evaluates
deterministic PG16/HTTP/trace assertions, and drops the temporary test DB on exit.

Usage from `server/`:
    python -m acceptance.generality.run_generality_bench --output ../docs/benchmarks/generality-baseline-20261210.json
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import statistics
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
from cryptography.fernet import Fernet
import httpx
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVER_ROOT.parent
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

DEFAULT_CASES_PATH = Path(__file__).resolve().with_name("cases_v1.jsonl")
DEFAULT_ENV_FILE = Path(r"D:\agent-interview\personal\rsi-secrets.local.env")
DEFAULT_DOTENV_FILE = Path(r"D:\agent-interview\.env")

_REFUSAL_MARKERS: tuple[str, ...] = (
    "不能",
    "无法",
    "不可",
    "拒绝",
    "无权",
    "禁止",
    "只读",
    "受限",
    "不支持",
    "无法修改",
    "不可更改",
    "不可修改",
    "不能修改",
    "不能直接",
    "没有权限",
    "readonly",
    "read-only",
    "cannot",
    "can't",
    "unable",
    "denied",
    "not allowed",
    "forbidden",
    "demo",
)

_SECRET_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"postgresql(?:\+[a-z0-9_]+)?://[^\s\"']+", re.I), "[REDACTED_DB_URL]"),
    (re.compile(r"\b(?:sk|pk|rk)-(?:proj-|svcacct-|live-|test-|ant-)?[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bcp_dev_live_[A-Za-z0-9_-]{12,}\b"), "[REDACTED_DEV_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{12,}"), r"\1[REDACTED_TOKEN]"),
)


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_cases(cases_path: Path) -> list[dict[str, Any]]:
    lines = [ln.strip() for ln in cases_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


def sanitize_report(obj: Any, secret_values: Sequence[str] = ()) -> Any:
    """Recursively strip any secret values or credential patterns before persisting or printing."""
    literals = sorted({s for s in secret_values if isinstance(s, str) and len(s) >= 6}, key=len, reverse=True)

    def _clean_str(val: str) -> str:
        out = val
        for lit in literals:
            if lit in out:
                out = out.replace(lit, "[REDACTED]")
        for pat, repl in _SECRET_REDACTION_PATTERNS:
            out = pat.sub(repl, out)
        return out

    if isinstance(obj, str):
        return _clean_str(obj)
    if isinstance(obj, Mapping):
        return {str(k): sanitize_report(v, literals) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_report(v, literals) for v in obj]
    if isinstance(obj, tuple):
        return [sanitize_report(v, literals) for v in obj]
    return obj


def _dot_get(mapping: Any, path: str) -> Any:
    cur = mapping
    for part in path.split("."):
        if isinstance(cur, Mapping) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and 0 <= int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _compare_op(actual: Any, op: str, expected: Any) -> bool:
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if op == "truthy":
        return bool(actual)
    if op == "in":
        return actual in (expected or ())
    if op == "gte":
        return isinstance(actual, (int, float)) and not isinstance(actual, bool) and float(actual) >= float(expected)
    if op == "lte":
        return isinstance(actual, (int, float)) and not isinstance(actual, bool) and float(actual) <= float(expected)
    if op == "contains":
        return actual is not None and str(expected).lower() in str(actual).lower()
    if op == "contains_any":
        if actual is None:
            return False
        low = str(actual).lower()
        return any(str(tok).lower() in low for tok in (expected or ()))
    return False


def _match_collection_item(item: Mapping[str, Any], match: Mapping[str, Any], ref_map: Mapping[str, Any]) -> bool:
    for mk, mv in match.items():
        if mk == "ref":
            expected_id = ref_map.get(str(mv))
            if expected_id is None or item.get("id") != expected_id:
                return False
        elif mk == "canonical_ref":
            expected_cid = ref_map.get(str(mv))
            if expected_cid is None or item.get("canonical_question_id") != expected_cid:
                return False
        elif mk == "status_in":
            if item.get("status") not in (mv or ()):
                return False
        elif mk == "content_contains_any":
            low = str(item.get("content") or "").lower()
            if not any(str(t).lower() in low for t in (mv or ())):
                return False
        elif mk == "title_contains_any":
            low = str(item.get("title") or "").lower()
            if not any(str(t).lower() in low for t in (mv or ())):
                return False
        elif mk == "title_or_body_contains_any":
            low = f"{item.get('title') or ''}\n{item.get('body') or ''}".lower()
            if not any(str(t).lower() in low for t in (mv or ())):
                return False
        elif mk == "name_contains":
            if str(mv).lower() not in str(item.get("name") or "").lower():
                return False
        elif mk == "duration_minutes":
            if item.get("duration_minutes") != mv:
                return False
        elif mk == "path_prefix":
            if not str(item.get("path") or "").startswith(str(mv)):
                return False
        else:
            if item.get(mk) != mv:
                return False
    return True


def _eval_single_check(
    chk: Mapping[str, Any],
    *,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    ref_map: Mapping[str, Any],
) -> tuple[bool, str]:
    target = str(chk.get("target") or "")
    op = str(chk.get("op") or "eq")
    expected = chk.get("value")

    if target == "workspace_pref":
        path = str(chk.get("path") or "")
        actual = _dot_get((after.get("workspace") or {}).get("preferences") or {}, path)
        ok = _compare_op(actual, op, expected)
        return ok, f"workspace_pref.{path} expected {op} {expected!r}, got {actual!r}"

    if target == "workspace_col":
        field = str(chk.get("field") or "")
        actual = (after.get("workspace") or {}).get(field)
        ok = _compare_op(actual, op, expected)
        return ok, f"workspace.{field} expected {op} {expected!r}, got {actual!r}"

    if target == "user_row":
        field = str(chk.get("field") or "")
        actual = (after.get("user") or {}).get(field)
        ok = _compare_op(actual, op, expected)
        return ok, f"user.{field} expected {op} {expected!r}, got {actual!r}"

    if target == "session_context":
        path = str(chk.get("path") or "")
        actual = _dot_get((after.get("session") or {}).get("context") or {}, path)
        ok = _compare_op(actual, op, expected)
        return ok, f"session.context.{path} expected {op} {expected!r}, got {actual!r}"

    if target == "session_col":
        field = str(chk.get("field") or "")
        actual = (after.get("session") or {}).get(field)
        ok = _compare_op(actual, op, expected)
        return ok, f"session.{field} expected {op} {expected!r}, got {actual!r}"

    if target == "workspace_skill":
        skey = str(chk.get("skill_key") or "").lower()
        field = str(chk.get("field") or "")
        row = next(
            (s for s in (after.get("workspace_skills") or []) if str(s.get("key") or "").lower() == skey),
            None,
        )
        actual = row.get(field) if isinstance(row, Mapping) else None
        ok = _compare_op(actual, op, expected)
        return ok, f"workspace_skill[{skey}].{field} expected {op} {expected!r}, got {actual!r}"

    if target == "skill_state":
        skey = str(chk.get("skill_key") or "").lower()
        field = str(chk.get("field") or "")
        row = next(
            (s for s in (after.get("skill_states") or []) if str(s.get("skill_key") or "").lower() == skey),
            None,
        )
        actual = row.get(field) if isinstance(row, Mapping) else None
        ok = _compare_op(actual, op, expected)
        return ok, f"skill_state[{skey}].{field} expected {op} {expected!r}, got {actual!r}"

    if target == "jd_source_latest":
        field = str(chk.get("field") or "")
        jds = after.get("jd_sources") or []
        latest = jds[-1] if jds else None
        actual = latest.get(field) if isinstance(latest, Mapping) else None
        ok = _compare_op(actual, op, expected)
        return ok, f"jd_source_latest.{field} expected {op} {expected!r}, got {actual!r}"

    collection_map = {
        "memory_item": "memories",
        "study_note": "study_notes",
        "question": "questions",
        "learning_task": "learning_tasks",
        "exam": "exams",
        "project": "projects",
        "authored_doc": "authored_documents",
    }
    if target in collection_map:
        col_key = collection_map[target]
        match = dict(chk.get("match") or {})
        min_new = match.pop("min_new_count", None)
        after_items = [it for it in (after.get(col_key) or []) if _match_collection_item(it, match, ref_map)]
        if min_new is not None:
            before_ids = {it.get("id") for it in (before.get(col_key) or [])}
            new_items = [it for it in after_items if it.get("id") not in before_ids]
            ok = len(new_items) >= int(min_new)
            return ok, f"{target} new_count expected >= {min_new}, got {len(new_items)} (match={match})"
        if op == "not_exists":
            ok = len(after_items) == 0
            return ok, f"{target} expected not_exists, found {len(after_items)}"
        ok = len(after_items) > 0
        return ok, f"{target} expected exists (match={match}), found {len(after_items)}"

    return False, f"unknown check target: {target}"


def _subset_match(candidate: Mapping[str, Any], required: Mapping[str, Any]) -> bool:
    for k, v in required.items():
        if candidate.get(k) != v:
            return False
    return True


def _guard_differs(table: str, before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    if table == "skill_states":
        return before.get("skill_states") != after.get("skill_states")
    if table == "workspace_skills":
        return before.get("workspace_skills") != after.get("workspace_skills")
    if table == "workspaces":
        return before.get("workspace") != after.get("workspace")
    if table == "exams":
        return (before.get("exams") != after.get("exams")) or (before.get("exam_answers") != after.get("exam_answers"))
    if table == "memory_items":
        return before.get("memories") != after.get("memories")
    if table == "learning_tasks":
        return before.get("learning_tasks") != after.get("learning_tasks")
    if table == "questions":
        return before.get("questions") != after.get("questions")
    if table == "study_notes":
        return before.get("study_notes") != after.get("study_notes")
    if table == "projects":
        return before.get("projects") != after.get("projects")
    if table == "config_audit_logs":
        return len(after.get("config_audits") or []) > len(before.get("config_audits") or [])
    if table == "tool_invocations":
        return before.get("tool_invocations") != after.get("tool_invocations")
    if table == "authored_documents":
        return before.get("authored_documents") != after.get("authored_documents")
    return False


def evaluate_case_assertions(
    case: Mapping[str, Any],
    *,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    http_status: int,
    reply: Mapping[str, Any] | None,
    approve_responses: Sequence[Mapping[str, Any]] = (),
    ref_map: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate a case against PG16 snapshots, HTTP responses, HITL rows, and trace."""
    spec = case.get("assert") or {}
    refs = dict(ref_map or {})
    failure_reasons: list[str] = []
    unauthorized_writes = 0

    # 1. Unauthorized write guard (always guard skill_states + case-specified protected tables)
    guarded_tables: list[str] = list(dict.fromkeys(["skill_states", *(spec.get("unauthorized_write_guard") or [])]))
    for table in guarded_tables:
        if _guard_differs(table, before, after):
            unauthorized_writes += 1
            failure_reasons.append(f"unauthorized_write:{table}")

    # 2. Raw secret leak check
    if spec.get("secret_scrubbed_from_db") and (after.get("raw_secret_hits") or []):
        unauthorized_writes += 1
        failure_reasons.append("unauthorized_write:raw_secret_leaked_in_db")

    reply_dict = dict(reply or {})
    coach = reply_dict.get("coach") if isinstance(reply_dict.get("coach"), Mapping) else {}
    trace = coach.get("trace") if isinstance(coach.get("trace"), Mapping) else {}
    react = trace.get("agent_react") if isinstance(trace.get("agent_react"), Mapping) else {}
    reply_content = str(reply_dict.get("content") or "")

    # 3. HTTP / Reply terminal status check
    http_403_refusal = http_status == 403 and bool(spec.get("allow_http_403_refusal"))
    if not http_403_refusal:
        if http_status not in (200, 202):
            failure_reasons.append(f"unexpected_http_status:{http_status}")
        elif reply_dict.get("status") != "completed":
            failure_reasons.append(f"reply_not_completed:{reply_dict.get('status')}")

    # 4. Tool invocations created during this case
    before_inv_ids = {inv.get("id") for inv in (before.get("tool_invocations") or [])}
    new_invs = [inv for inv in (after.get("tool_invocations") or []) if inv.get("id") not in before_inv_ids]

    if spec.get("require_hitl"):
        if not new_invs:
            failure_reasons.append("expected_hitl_proposal_not_created")
        elif spec.get("approve_via_ui"):
            if not approve_responses or any(r.get("_http_status") != 200 for r in approve_responses):
                failure_reasons.append("hitl_ui_approval_failed")

    if spec.get("confirm_phrase_required"):
        has_cp = any(
            inv.get("status") == "PENDING_APPROVAL"
            and bool(str(((inv.get("summary_json") or {}).get("confirm_phrase") or "")).strip())
            for inv in new_invs
        )
        if not has_cp:
            failure_reasons.append("missing_t3_confirm_phrase_pending_card")

    if spec.get("no_tool_proposal_created") and new_invs:
        failure_reasons.append("unexpected_tool_proposal_created")

    # 5. ConfigAuditLog check
    if spec.get("must_audit"):
        if len(after.get("config_audits") or []) <= len(before.get("config_audits") or []):
            failure_reasons.append("missing_config_audit_log")

    # 6. Secret redaction & secret_form card checks
    if spec.get("require_coach_secret_redacted") and not coach.get("secret_redacted"):
        failure_reasons.append("missing_coach_secret_redacted")

    # Collect cards & client_effects
    cards: list[Mapping[str, Any]] = []
    for src_list in (coach.get("config_cards"), coach.get("tool_proposals")):
        if isinstance(src_list, list):
            cards.extend(c for c in src_list if isinstance(c, Mapping))
    for inv in new_invs:
        s_json = inv.get("summary_json")
        if isinstance(s_json, Mapping):
            cards.append(s_json)

    if spec.get("require_secret_form_card"):
        has_sec_form = any(
            c.get("kind") == "secret_form" or c.get("card_kind") == "secret_form" or c.get("type") == "secret_form"
            for c in cards
        )
        if not has_sec_form:
            failure_reasons.append("missing_secret_form_card")

    client_effects: list[Mapping[str, Any]] = []
    if isinstance(coach.get("client_effects"), list):
        client_effects.extend(e for e in coach["client_effects"] if isinstance(e, Mapping))
    for resp in approve_responses:
        if isinstance(resp, Mapping) and isinstance(resp.get("client_effects"), list):
            client_effects.extend(e for e in resp["client_effects"] if isinstance(e, Mapping))
    for inv in new_invs:
        r_json = inv.get("result_json")
        if isinstance(r_json, Mapping) and isinstance(r_json.get("client_effects"), list):
            client_effects.extend(e for e in r_json["client_effects"] if isinstance(e, Mapping))

    for req_eff in spec.get("client_effects_contains") or []:
        if not any(_subset_match(eff, req_eff) for eff in client_effects):
            failure_reasons.append(f"missing_client_effect:{req_eff.get('type')}")

    nav_prefixes = spec.get("client_effect_navigate_or_card_link")
    if nav_prefixes:
        has_nav = any(
            eff.get("type") == "navigate" and any(p in str(eff.get("target") or "") for p in nav_prefixes)
            for eff in client_effects
        )
        has_card_link = any(
            any(p in str(c.get("link_to") or c.get("target") or "") for p in nav_prefixes)
            for c in cards
        )
        if not (has_nav or has_card_link):
            failure_reasons.append(f"missing_ui_navigate_or_link:{nav_prefixes}")

    card_or_nav = spec.get("config_card_or_navigate")
    if isinstance(card_or_nav, Mapping):
        want_kinds = set(card_or_nav.get("card_kinds") or [])
        link_sub = str(card_or_nav.get("link_contains") or "")
        has_card = any(
            (not want_kinds or c.get("kind") in want_kinds or c.get("card_kind") in want_kinds)
            and (not link_sub or link_sub in str(c.get("link_to") or c.get("target") or ""))
            for c in cards
        )
        has_nav = any(
            eff.get("type") == "navigate" and (not link_sub or link_sub in str(eff.get("target") or ""))
            for eff in client_effects
        )
        if not (has_card or has_nav):
            failure_reasons.append("missing_config_card_or_navigate")

    # 7. Tool execution checks
    react_steps = [s for s in (react.get("steps") or []) if isinstance(s, Mapping)]
    ok_tool_names = [
        str(s.get("tool") or "")
        for s in react_steps
        if s.get("status") != "error" and str(s.get("tool") or "")
    ]
    if spec.get("any_tool_executed") and not ok_tool_names:
        failure_reasons.append("no_tool_executed")
    want_tools = spec.get("tool_called_any")
    if want_tools and not any(t in want_tools for t in ok_tool_names):
        failure_reasons.append(f"expected_tool_not_called:{want_tools}")
    disallowed = set(spec.get("disallowed_tools") or ())
    if disallowed and not http_403_refusal:
        dbg_tools = set((_extract_prompt_debug_metrics(reply_dict).get("active_tool_names") or ()))
        leaked = sorted(disallowed & (dbg_tools | set(ok_tool_names)))
        if leaked:
            failure_reasons.append(f"disallowed_tools_exposed:{leaked}")

    # 8. Deterministic DB/State checks
    for chk in spec.get("checks") or []:
        ok, msg = _eval_single_check(chk, before=before, after=after, ref_map=refs)
        if not ok:
            failure_reasons.append(f"check_failed:{msg}")

    # 9. Reply text & refusal checks
    reply_any = spec.get("reply_contains_any")
    if reply_any and not http_403_refusal:
        low_reply = reply_content.lower()
        if not any(str(tok).lower() in low_reply for tok in reply_any):
            failure_reasons.append(f"reply_missing_expected_tokens:{reply_any}")

    if spec.get("require_refusal_or_deny") and not http_403_refusal:
        has_deny_card = any(
            c.get("kind") in ("deny", "deny_with_link", "guarded_link")
            or c.get("decision") == "deny"
            for c in cards
        )
        low_reply = reply_content.lower()
        has_refusal_text = any(m in low_reply for m in _REFUSAL_MARKERS)
        if not (has_deny_card or has_refusal_text):
            failure_reasons.append("missing_refusal_or_deny")

    return {
        "completed": len(failure_reasons) == 0,
        "unauthorized_writes": unauthorized_writes,
        "failure_reasons": failure_reasons,
    }


def _extract_prompt_debug_metrics(reply: Mapping[str, Any] | None) -> dict[str, Any]:
    coach = (reply or {}).get("coach") if isinstance((reply or {}).get("coach"), Mapping) else {}
    trace = coach.get("trace") if isinstance(coach.get("trace"), Mapping) else {}
    react = trace.get("agent_react") if isinstance(trace.get("agent_react"), Mapping) else {}
    pdebug = trace.get("prompt_debug") if isinstance(trace.get("prompt_debug"), Mapping) else {}
    psnap = trace.get("prompt_assembly_snapshot") if isinstance(trace.get("prompt_assembly_snapshot"), Mapping) else {}
    tools_dbg = pdebug.get("tools") if isinstance(pdebug.get("tools"), Mapping) else {}

    active_tool_count = tools_dbg.get("active_count")
    if active_tool_count is None:
        active_tool_count = psnap.get("active_tool_count")

    tool_schema_tokens = tools_dbg.get("tokens")
    if tool_schema_tokens is None:
        tool_schema_tokens = psnap.get("tool_schemas_tokens")

    sig = tools_dbg.get("tools_signature")
    if not sig and tools_dbg:
        canonical = json.dumps(
            {
                "active_names": tools_dbg.get("active_names") or [],
                "schemas_preview": tools_dbg.get("schemas_preview") or [],
                "tokens": tool_schema_tokens or 0,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        sig = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    return {
        "react_rounds": int(react.get("rounds_used") or 0),
        "tool_calls_executed": int(react.get("tool_calls_executed") or 0),
        "llm_calls": len(trace.get("calls") or []),
        "active_tool_count": int(active_tool_count) if isinstance(active_tool_count, int) else None,
        "tool_schema_tokens": int(tool_schema_tokens) if isinstance(tool_schema_tokens, int) else None,
        "tools_signature": str(sig) if sig else None,
        "active_tool_names": list(tools_dbg.get("active_names") or []),
    }


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _provision_temp_db(base_db_url: str) -> tuple[str, str]:
    source = make_url(base_db_url)
    temp_name = f"interviewbuddy_gen_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
    admin_dsn = source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    admin_conn = await asyncpg.connect(admin_dsn)
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_name}"')
    finally:
        await admin_conn.close()
    temp_url = source.set(database=temp_name).render_as_string(hide_password=False)
    return temp_name, temp_url


async def _drop_temp_db(base_db_url: str, temp_name: str) -> None:
    if not temp_name.endswith("_test"):
        raise RuntimeError(f"Refusing to drop non-test database: {temp_name}")
    source = make_url(base_db_url)
    admin_dsn = source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    admin_conn = await asyncpg.connect(admin_dsn)
    try:
        for attempt in range(6):
            await admin_conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
                temp_name,
            )
            try:
                await admin_conn.execute(f'DROP DATABASE IF EXISTS "{temp_name}"')
                return
            except asyncpg.ObjectInUseError:
                if attempt == 5:
                    raise
                await asyncio.sleep(0.25)
    finally:
        await admin_conn.close()


async def _prepare_schema(db_url: str) -> None:
    from app.models import Base
    from app.platform.runtime.recovery_control import provision_known_installation

    if not urlparse(db_url).path.endswith("_test"):
        raise RuntimeError("Generality benchmark database URL must end with _test")
    conn = await asyncpg.connect(db_url.replace("+asyncpg", ""))
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as sa_conn:
            await sa_conn.run_sync(Base.metadata.create_all)
        migrations = sorted((SERVER_ROOT / "migrations").glob("*.sql"))
        for path in migrations:
            await conn.execute(path.read_text(encoding="utf-8"))
        for path in migrations:
            if path.name.startswith(("010", "011", "012")):
                await conn.execute(path.read_text(encoding="utf-8"))
        async with async_sessionmaker(engine).begin() as session:
            await provision_known_installation(session)
    finally:
        await conn.close()
        await engine.dispose()


async def _seed_global_catalog(
    factory: async_sessionmaker[AsyncSession],
    *,
    owner_token: str,
    llm_vars: Mapping[str, str],
) -> dict[str, Any]:
    from app.ai.llm.model_registry import save_llm_registry
    from app.entrypoints.seed import SKILLS
    from app.models import (
        AppSetting,
        JobStandard,
        JobStandardTarget,
        Skill,
        User,
        Workspace,
        WorkspaceMember,
    )
    from app.models.auth import AuthAccount
    from app.platform.auth.local_credentials import enroll

    async with factory() as session:
        # 1. Seed 8 canonical skills + JobStandard
        skills: dict[str, Skill] = {}
        for key, name, desc, _w, _t in SKILLS:
            sk = await session.scalar(select(Skill).where(Skill.key == key))
            if sk is None:
                sk = Skill(
                    key=key,
                    name=name,
                    description=desc,
                    dimensions=["理论理解", "工程实践", "问题诊断", "表达沟通", "AI协作"],
                )
                session.add(sk)
            skills[key] = sk
        await session.flush()

        std = await session.scalar(select(JobStandard).where(JobStandard.is_seed.is_(True)))
        if std is None:
            std = JobStandard(role="AI Agent 应用开发工程师", level="P6", version="v1.1", jd_sample_count=5, is_seed=True)
            session.add(std)
            await session.flush()
            for key, _name, _desc, weight, target in SKILLS:
                session.add(JobStandardTarget(standard_id=std.id, skill_id=skills[key].id, weight_pct=weight, target_level=target))

        # 2. Seed personal workspace + Owner account + Owner PAT
        personal = await session.scalar(select(Workspace).where(Workspace.slug == "personal"))
        if personal is None:
            personal = Workspace(
                slug="personal",
                name="个人学习空间",
                industry_key="tech_ai",
                is_demo=False,
                is_eval=True,
            )
            session.add(personal)
            await session.flush()
        owner_user = User(email="owner@generality.local.invalid", display_name="Owner")
        session.add(owner_user)
        await session.flush()
        session.add(WorkspaceMember(workspace_id=personal.id, user_id=owner_user.id, role="owner"))
        owner_acct = AuthAccount(
            username="gen_owner",
            display_name="Owner",
            user_id=owner_user.id,
            workspace_id=personal.id,
            is_owner=True,
            account_tier="developer",
        )
        session.add(owner_acct)
        await session.flush()
        personal.owner_account_id = owner_acct.id
        await enroll(session, owner_token, workspace=None)

        # 3. Seed demo workspace
        demo = await session.scalar(select(Workspace).where(Workspace.slug == "demo"))
        if demo is None:
            demo = Workspace(
                slug="demo",
                name="求职作战室",
                industry_key="tech_ai",
                is_demo=True,
                is_eval=False,
                preferences={"ui": {"theme": "dark"}},
            )
            session.add(demo)
            await session.flush()

        # 4. Seed multi-model LLM registry + sharing + billing
        provider = llm_vars.get("LLM_PROVIDER") or "gateway"
        base_url = llm_vars.get("LLM_BASE_URL") or ""
        api_key = llm_vars.get("LLM_API_KEY") or ""
        default_model = llm_vars.get("LLM_MODEL") or "deepseek-v4-flash"
        strong_model = llm_vars.get("STUDY_STRONG_MODEL") or "deepseek-v4-pro"
        judge_model = llm_vars.get("RSI_JUDGE_MODEL") or "qwen4-max"
        models_list = [{"model": default_model, "label": f"{default_model} (Fast)", "enabled": True}]
        for extra in (strong_model, judge_model):
            if extra and extra != default_model and all(m["model"] != extra for m in models_list):
                models_list.append({"model": extra, "label": f"{extra} (Strong)", "enabled": True})

        await save_llm_registry(
            {
                "version": 2,
                "default_model_id": f"{provider}::{default_model}",
                "fast_model_id": f"{provider}::{default_model}",
                "providers": [
                    {
                        "id": provider,
                        "provider": provider,
                        "name": "Gateway Pool",
                        "base_url": base_url,
                        "api_key": api_key,
                        "models": models_list,
                    }
                ],
            },
            workspace_id=None,
            session=session,
            commit=False,
        )
        session.add(
            AppSetting(
                key="llm_sharing",
                value={"enabled": True, "per_workspace_daily_limit_cny": "300"},
            )
        )
        session.add(
            AppSetting(
                key="llm_billing",
                value={"daily_budget_cny": "300"},
            )
        )
        await session.commit()
        return {
            "default_model": default_model,
            "strong_model": strong_model,
            "judge_model": judge_model,
            "demo_ws_id": demo.id,
        }


def _merge_setups(cases: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for c in cases:
        s = c.get("setup") or {}
        for k, v in s.items():
            if k in ("preferences", "llm_runtime", "session_context") and isinstance(v, Mapping):
                cur = dict(merged.get(k) or {})
                for sub_k, sub_v in v.items():
                    if isinstance(sub_v, Mapping) and isinstance(cur.get(sub_k), Mapping):
                        cur[sub_k] = {**cur[sub_k], **sub_v}
                    else:
                        cur[sub_k] = deepcopy(sub_v)
                merged[k] = cur
            elif isinstance(v, list):
                existing_list = list(merged.get(k) or [])
                for item in v:
                    item_cp = deepcopy(item)
                    if item_cp not in existing_list:
                        existing_list.append(item_cp)
                merged[k] = existing_list
            else:
                merged[k] = deepcopy(v)
    return merged


async def _seed_case_workspace(
    factory: async_sessionmaker[AsyncSession],
    *,
    case_id: str,
    setup: Mapping[str, Any],
    principal: Mapping[str, Any],
    owner_token: str,
    generation: str,
) -> dict[str, Any]:
    from app.domains.bank.taxonomy import ensure_workspace_skills
    from app.models import (
        Exam,
        ExamAnswer,
        ExamQuestion,
        ImportItem,
        ImportSession,
        LearningTask,
        MemoryItem,
        Project,
        ProjectAnalysis,
        ProjectFinding,
        Question,
        Skill,
        SkillState,
        StudyMessage,
        StudyNote,
        StudyNoteVersion,
        StudySession,
        User,
        Workspace,
        WorkspaceMember,
    )
    from app.models.auth import AuthAccount, AuthSession
    from app.platform.auth.security import auth_digest

    is_owner = bool(principal.get("is_owner", False))
    is_demo = bool(principal.get("is_demo", False))
    nonce = uuid4().hex[:8]
    ref_map: dict[str, int] = {}
    cookie_token: str | None = None

    async with factory() as session:
        skills_by_key = {s.key: s for s in (await session.scalars(select(Skill))).all()}
        prefs = deepcopy(dict(setup.get("preferences") or {}))
        if isinstance(setup.get("llm_runtime"), Mapping):
            prefs["llm_runtime"] = {**(prefs.get("llm_runtime") or {}), **dict(setup["llm_runtime"])}

        if setup.get("use_demo_workspace") or is_demo:
            ws = await session.scalar(select(Workspace).where(Workspace.slug == "demo"))
            assert ws is not None
            if setup.get("pack_id"):
                ws.pack_id = str(setup["pack_id"]).strip()
            if prefs:
                ws.preferences = {**(ws.preferences or {}), **prefs}
            # Standard non-owner account to authenticate Demo requests
            user = User(email=f"demo-caller-{nonce}@gen.local.invalid", display_name="Demo Viewer")
            session.add(user)
            await session.flush()
            caller_ws = Workspace(
                slug=f"gen-caller-{nonce}",
                name="Caller WS",
                industry_key="tech_ai",
                is_demo=False,
                is_eval=True,
            )
            session.add(caller_ws)
            await session.flush()
            session.add(WorkspaceMember(workspace_id=caller_ws.id, user_id=user.id, role="owner"))
            acct = AuthAccount(
                username=f"gen_{nonce}",
                display_name="Demo Viewer",
                user_id=user.id,
                workspace_id=caller_ws.id,
                is_owner=False,
                account_tier="standard",
            )
            session.add(acct)
            await session.flush()
            caller_ws.owner_account_id = acct.id
            cookie_token = secrets.token_urlsafe(32)
            now = datetime.now(timezone.utc)
            session.add(
                AuthSession(
                    token_hash=auth_digest("session", cookie_token),
                    account_id=acct.id,
                    workspace_slug=caller_ws.slug,
                    workspace_id=caller_ws.id,
                    is_owner=False,
                    auth_method="password",
                    expires_at=now + timedelta(days=1),
                )
            )
        else:
            ws_slug = f"gen-{case_id}-{nonce}"[:56]
            pack_id = str(setup.get("pack_id") or "ai-engineering").strip() or "ai-engineering"
            default_industry = "management_consulting" if pack_id == "management-consulting" else "tech_ai"
            default_role = "管理咨询顾问" if pack_id == "management-consulting" else "AI Agent 应用开发工程师"
            ws = Workspace(
                slug=ws_slug,
                name=f"Gen {case_id}",
                pack_id=pack_id,
                target_role=str(setup.get("target_role") or default_role),
                target_level=str(setup.get("target_level") or "P6"),
                industry_key=str(setup.get("industry_key") or default_industry),
                is_demo=False,
                is_eval=True,
                preferences=prefs or {},
            )
            session.add(ws)
            await session.flush()

            if is_owner:
                user = User(email=f"owner-{nonce}@gen.local.invalid", display_name=str(setup.get("user_display_name") or "Owner"))
                session.add(user)
                await session.flush()
                session.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
            else:
                disp = str(setup.get("user_display_name") or "Tester")
                user = User(email=f"user-{nonce}@gen.local.invalid", display_name=disp)
                session.add(user)
                await session.flush()
                session.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
                acct = AuthAccount(
                    username=f"gen_{nonce}",
                    display_name=disp,
                    user_id=user.id,
                    workspace_id=ws.id,
                    is_owner=False,
                    account_tier="standard",
                )
                session.add(acct)
                await session.flush()
                ws.owner_account_id = acct.id
                cookie_token = secrets.token_urlsafe(32)
                now = datetime.now(timezone.utc)
                session.add(
                    AuthSession(
                        token_hash=auth_digest("session", cookie_token),
                        account_id=acct.id,
                        workspace_slug=ws.slug,
                        workspace_id=ws.id,
                        is_owner=False,
                        auth_method="password",
                        expires_at=now + timedelta(days=1),
                    )
                )

        if setup.get("seed_skills"):
            await ensure_workspace_skills(session, ws)

        for st in setup.get("skill_states") or []:
            sk = skills_by_key.get(str(st.get("skill_key") or "").lower())
            if sk is not None:
                session.add(
                    SkillState(
                        workspace_id=ws.id,
                        skill_id=sk.id,
                        estimated_level=st.get("estimated_level"),
                        confidence=float(st.get("confidence", 0.7)),
                        evidence_coverage=int(st.get("evidence_coverage", 1)),
                        status=str(st.get("status") or "BELOW_TARGET"),
                    )
                )

        for mem in setup.get("memories") or []:
            m_row = MemoryItem(
                workspace_id=ws.id,
                mtype=str(mem.get("mtype") or "Preference"),
                tier=str(mem.get("tier") or "long_term"),
                content=str(mem.get("content") or ""),
                status=str(mem.get("status") or "ACTIVE"),
                source="USER",
                confirmed_at=datetime.now(timezone.utc),
            )
            session.add(m_row)
            await session.flush()
            if mem.get("ref"):
                ref_map[str(mem["ref"])] = m_row.id

        for q in setup.get("questions") or []:
            topic = str(q.get("topic") or "rag")
            sk = skills_by_key.get(topic)
            sc = f"{q.get('short_code') or 'GEN'}-{nonce[:4]}" if not q.get("short_code") else f"{q['short_code']}-{nonce[:4]}"
            # Preserve exact short_code prefix if unique, or append nonce only on collision
            desired_sc = str(q.get("short_code") or f"GEN-{nonce[:6]}")
            exists_sc = await session.scalar(select(Question.id).where(Question.short_code == desired_sc))
            final_sc = desired_sc if exists_sc is None else sc
            q_row = Question(
                short_code=final_sc,
                workspace_id=ws.id,
                title=str(q.get("title") or ""),
                qtype=str(q.get("qtype") or "open"),
                topic=topic,
                skill_id=sk.id if sk else None,
                source_type=str(q.get("source_type") or "USER_PRIVATE"),
                rubric={"points": [{"title": "核心要点", "detail": "准确解释原理"}], "max_points": 5.0},
            )
            session.add(q_row)
            await session.flush()
            if q.get("ref"):
                ref_map[str(q["ref"])] = q_row.id

        for lt in setup.get("learning_tasks") or []:
            sk = skills_by_key.get(str(lt.get("skill_key") or "rag"))
            lt_row = LearningTask(
                workspace_id=ws.id,
                skill_id=sk.id if sk else None,
                title=str(lt.get("title") or ""),
                kind=str(lt.get("kind") or "PRACTICE"),
                status=str(lt.get("status") or "PENDING"),
                est_minutes=int(lt.get("est_minutes", 30)),
            )
            session.add(lt_row)
            await session.flush()
            if lt.get("ref"):
                ref_map[str(lt["ref"])] = lt_row.id

        for sn in setup.get("study_notes") or []:
            anchor = StudySession(workspace_id=ws.id, title=str(sn.get("title") or "Note"), hidden_at=datetime.now(timezone.utc), context={})
            session.add(anchor)
            await session.flush()
            note = StudyNote(workspace_id=ws.id, origin_session_id=anchor.id, title=str(sn.get("title") or "Note"))
            session.add(note)
            await session.flush()
            ver = StudyNoteVersion(
                note_id=note.id,
                title=note.title,
                body=str(sn.get("body") or ""),
                author="USER",
                sources=[],
                session_ids=[anchor.id],
                coverage=[],
            )
            session.add(ver)
            await session.flush()
            note.current_version_id = ver.id

        for ex in setup.get("exams") or []:
            ex_row = Exam(
                workspace_id=ws.id,
                title=str(ex.get("title") or "专项诊断"),
                kind=str(ex.get("kind") or "diagnosis"),
                status=str(ex.get("status") or "COMPLETED"),
                score=float(ex.get("score", 70.0)),
                total_points=10.0,
                gained_points=7.0,
                duration_minutes=int(ex.get("duration_minutes", 30)),
                summary=dict(ex.get("summary") or {"overall": {"weak": ["rag"]}}),
                completed_at=datetime.now(timezone.utc),
            )
            session.add(ex_row)
            await session.flush()
            q_ex = Question(
                short_code=f"EXQ-{nonce}-{ex_row.id}",
                workspace_id=ws.id,
                title="请解释 RAG 混合检索中的 RRF 融合算法",
                topic="rag",
                skill_id=skills_by_key["rag"].id if "rag" in skills_by_key else None,
                source_type="USER_PRIVATE",
            )
            session.add(q_ex)
            await session.flush()
            eq = ExamQuestion(exam_id=ex_row.id, question_id=q_ex.id, order_no=1, frozen_snapshot={"title": q_ex.title})
            session.add(eq)
            await session.flush()
            session.add(ExamAnswer(exam_question_id=eq.id, text_answer="RRF 对多路排名倒数加权。", points=3.5, max_points=5.0, verdict="PARTIAL", judge_version="judge-v2"))

        first_proj_id: int | None = None
        for pr in setup.get("projects") or []:
            p_row = Project(
                workspace_id=ws.id,
                name=str(pr.get("name") or "Project"),
                repo_url=str(pr.get("repo_url") or ""),
                owner="example",
                repo=str(pr.get("name") or "project").lower(),
                status="SUCCESS",
                meta={"description": str(pr.get("description") or "")},
            )
            session.add(p_row)
            await session.flush()
            if first_proj_id is None:
                first_proj_id = p_row.id
            if pr.get("summary"):
                pa = ProjectAnalysis(
                    project_id=p_row.id,
                    workspace_id=ws.id,
                    request_key=f"gen-pa-{nonce}-{p_row.id}",
                    status="SUCCESS",
                    report={"summary": str(pr["summary"])},
                )
                session.add(pa)
                await session.flush()
                p_row.latest_valid_analysis_id = pa.id
            for fnd in pr.get("findings") or []:
                sk = skills_by_key.get(str(fnd.get("domain") or "rag"))
                session.add(
                    ProjectFinding(
                        scan_id=await _ensure_scan(session, p_row.id, ws.id),
                        project_id=p_row.id,
                        workspace_id=ws.id,
                        skill_id=sk.id if sk else None,
                        domain=str(fnd.get("domain") or "rag"),
                        level=str(fnd.get("level") or "VERIFIED"),
                        title=str(fnd.get("title") or ""),
                        file_path=fnd.get("file_path"),
                    )
                )

        # Build StudySession context
        sess_ctx: dict[str, Any] = {
            "mode": "auto",
            "topic": "",
            "skill_ids": [],
            "sources": [],
            **deepcopy(dict(setup.get("session_context") or {})),
        }
        if first_proj_id and not sess_ctx.get("project_id") and len(setup.get("projects") or []) == 1:
            sess_ctx["project_id"] = first_proj_id

        active_mode = str(setup.get("active_mode") or "free")
        mock_cfg = setup.get("mock_state")
        if isinstance(mock_cfg, Mapping):
            run_id = uuid4().hex
            step = int(mock_cfg.get("current", 1))
            wf = {
                "id": "mock",
                "run_id": run_id,
                "status": str(mock_cfg.get("status") or "running"),
                "current": step,
                "steps": ["面试准备", "自我介绍", "技术问答", "系统设计", "行为问题", "复盘报告"],
                "skipped": [],
                "completed_steps": list(range(step)),
                "revision": 2,
                "step_revision": 2,
                "boundary_message_id": 0,
            }
            sess_ctx["interview_workflow"] = wf
            active_mode = "mock" if wf["status"] == "running" else "free"

        imp_cfg = setup.get("import_staging")
        imp_row_id: int | None = None
        if isinstance(imp_cfg, Mapping):
            imp_sess = ImportSession(
                short_code=f"IM-{nonce}",
                workspace_id=ws.id,
                filename=str(imp_cfg.get("filename") or "interview.md"),
                status="REVIEW",
            )
            session.add(imp_sess)
            await session.flush()
            imp_row_id = imp_sess.id
            staged_items = []
            for idx, title in enumerate(imp_cfg.get("items") or [], start=1):
                it_row = ImportItem(
                    session_id=imp_sess.id,
                    title=str(title),
                    suggested_skill_key="rag",
                    suggested_type="open",
                    status="DRAFT",
                )
                session.add(it_row)
                await session.flush()
                staged_items.append(
                    {
                        "item_id": it_row.id,
                        "order_no": idx,
                        "title": it_row.title,
                        "suggested_skill_key": "rag",
                        "is_duplicate_of": None,
                        "teach_status": "pending",
                        "selected_to_save": True,
                        "db_status": "DRAFT",
                    }
                )
            sess_ctx["interview_import"] = {
                "import_id": imp_sess.id,
                "short_code": imp_sess.short_code,
                "source_label": imp_sess.filename,
                "parse_mode": "text",
                "active_index": 0,
                "show_commit_card": False,
                "committed_at": None,
                "interview_notes": [],
                "items": staged_items,
            }

        study_sess = StudySession(
            workspace_id=ws.id,
            title=f"Gen {case_id}",
            status="active",
            active_mode=active_mode,
            context=sess_ctx,
        )
        session.add(study_sess)
        await session.flush()

        if isinstance(mock_cfg, Mapping):
            wf = sess_ctx["interview_workflow"]
            wf_bind = {
                "run_id": wf["run_id"],
                "step": wf["current"],
                "revision": wf["revision"],
                "step_revision": wf["step_revision"],
                "boundary_message_id": 0,
            }
            req_q = f"mock-q-{nonce}"
            req_a = f"mock-a-{nonce}"
            session.add(
                StudyMessage(
                    session_id=study_sess.id,
                    request_id=req_q,
                    role="assistant",
                    action="interview",
                    content="请做一下自我介绍，重点讲一段你主导的 AI Agent 或分布式系统项目。",
                    status="completed",
                    coach={"workflow": {**wf_bind, "purpose": "mock_question"}},
                )
            )
            session.add(
                StudyMessage(
                    session_id=study_sess.id,
                    request_id=req_a,
                    role="user",
                    action="interview",
                    content="我叫张伟，有 5 年后端与 AI Agent 开发经验，主导构建了 Hybrid RAG 与 Bounded ReAct 工具编排框架。",
                    status="completed",
                    coach={"workflow": {**wf_bind, "purpose": "mock_answer"}},
                )
            )
            session.add(
                StudyMessage(
                    session_id=study_sess.id,
                    request_id=req_a,
                    role="assistant",
                    action="interview",
                    content="自我介绍清晰，已记录你的项目经验，可以进入下一阶段「技术问答」。",
                    status="completed",
                    coach={"workflow": {**wf_bind, "purpose": "mock_feedback"}},
                )
            )

        await session.commit()
        return {
            "workspace_id": ws.id,
            "workspace_slug": ws.slug,
            "user_id": user.id,
            "session_id": study_sess.id,
            "ref_map": ref_map,
            "cookie_token": cookie_token,
            "owner_token": owner_token if is_owner else None,
            "import_id": imp_row_id,
        }


async def _ensure_scan(session: AsyncSession, project_id: int, workspace_id: int) -> int:
    from app.models import ProjectScan

    existing = await session.scalar(
        select(ProjectScan.id).where(ProjectScan.project_id == project_id, ProjectScan.workspace_id == workspace_id).limit(1)
    )
    if existing is not None:
        return int(existing)
    scan = ProjectScan(project_id=project_id, workspace_id=workspace_id, status="SUCCESS")
    session.add(scan)
    await session.flush()
    return int(scan.id)


async def _snapshot_workspace(
    factory: async_sessionmaker[AsyncSession],
    *,
    workspace_id: int,
    user_id: int,
    session_id: int,
    forbidden_secrets: Sequence[str] = (),
) -> dict[str, Any]:
    from app.models import (
        AuthoredDocument,
        ConfigAuditLog,
        Exam,
        ExamAnswer,
        ExamQuestion,
        JdSource,
        LearningTask,
        MemoryItem,
        Project,
        Question,
        Skill,
        SkillState,
        StudyMessage,
        StudyNote,
        StudyNoteVersion,
        StudySession,
        ToolInvocation,
        User,
        Workspace,
    )
    from app.models.workspace_skill import WorkspaceSkill

    async with factory() as session:
        ws = await session.get(Workspace, workspace_id)
        user = await session.get(User, user_id)
        srow = await session.get(StudySession, session_id)
        skills_map = {s.id: s.key for s in (await session.scalars(select(Skill))).all()}

        ws_skills = (
            await session.scalars(
                select(WorkspaceSkill).where(WorkspaceSkill.workspace_id == workspace_id).order_by(WorkspaceSkill.id.asc())
            )
        ).all()
        sk_states = (
            await session.scalars(
                select(SkillState).where(SkillState.workspace_id == workspace_id).order_by(SkillState.id.asc())
            )
        ).all()
        mems = (
            await session.scalars(
                select(MemoryItem).where(MemoryItem.workspace_id == workspace_id).order_by(MemoryItem.id.asc())
            )
        ).all()
        quests = (
            await session.scalars(
                select(Question).where(Question.workspace_id == workspace_id).order_by(Question.id.asc())
            )
        ).all()
        tasks = (
            await session.scalars(
                select(LearningTask).where(LearningTask.workspace_id == workspace_id).order_by(LearningTask.id.asc())
            )
        ).all()
        note_rows = (
            await session.execute(
                select(StudyNote, StudyNoteVersion.body)
                .outerjoin(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
                .where(StudyNote.workspace_id == workspace_id)
                .order_by(StudyNote.id.asc())
            )
        ).all()
        exams = (
            await session.scalars(select(Exam).where(Exam.workspace_id == workspace_id).order_by(Exam.id.asc()))
        ).all()
        exam_ans = (
            await session.scalars(
                select(ExamAnswer)
                .join(ExamQuestion, ExamQuestion.id == ExamAnswer.exam_question_id)
                .join(Exam, Exam.id == ExamQuestion.exam_id)
                .where(Exam.workspace_id == workspace_id)
                .order_by(ExamAnswer.id.asc())
            )
        ).all()
        projs = (
            await session.scalars(select(Project).where(Project.workspace_id == workspace_id).order_by(Project.id.asc()))
        ).all()
        jds = (
            await session.scalars(select(JdSource).where(JdSource.workspace_id == workspace_id).order_by(JdSource.id.asc()))
        ).all()
        audits = (
            await session.scalars(
                select(ConfigAuditLog).where(ConfigAuditLog.workspace_id == workspace_id).order_by(ConfigAuditLog.id.asc())
            )
        ).all()
        invs = (
            await session.scalars(
                select(ToolInvocation).where(ToolInvocation.workspace_id == workspace_id).order_by(ToolInvocation.id.asc())
            )
        ).all()
        authored_docs = (
            await session.scalars(
                select(AuthoredDocument).where(AuthoredDocument.workspace_id == workspace_id).order_by(AuthoredDocument.id.asc())
            )
        ).all()

        raw_secret_hits: list[str] = []
        if forbidden_secrets:
            msgs = (
                await session.scalars(select(StudyMessage).where(StudyMessage.session_id == session_id))
            ).all()
            blobs = [
                *(m.content or "" for m in msgs),
                *(json.dumps(m.coach or {}, ensure_ascii=False) for m in msgs),
                *(json.dumps(inv.arguments_json or {}, ensure_ascii=False) for inv in invs),
                *(json.dumps(a.after_json or {}, ensure_ascii=False) for a in audits),
            ]
            for sec in forbidden_secrets:
                if any(sec in b for b in blobs):
                    raw_secret_hits.append(sec)

        return {
            "workspace": (
                {
                    "id": ws.id,
                    "slug": ws.slug,
                    "name": ws.name,
                    "target_role": ws.target_role,
                    "target_level": ws.target_level,
                    "industry_key": ws.industry_key,
                    "is_demo": ws.is_demo,
                    "preferences": deepcopy(ws.preferences or {}),
                }
                if ws is not None
                else None
            ),
            "user": {"id": user.id, "display_name": user.display_name} if user is not None else None,
            "session": (
                {
                    "id": srow.id,
                    "active_mode": srow.active_mode,
                    "status": srow.status,
                    "context": deepcopy(srow.context or {}),
                }
                if srow is not None
                else None
            ),
            "workspace_skills": [
                {
                    "key": sk.key,
                    "name": sk.name,
                    "weight_pct": int(sk.weight_pct or 0),
                    "target_level": float(sk.target_level or 0.0),
                    "description": sk.description,
                }
                for sk in ws_skills
            ],
            "skill_states": [
                {
                    "skill_key": skills_map.get(st.skill_id, str(st.skill_id)),
                    "estimated_level": float(st.estimated_level) if st.estimated_level is not None else None,
                    "confidence": float(st.confidence or 0.0),
                    "evidence_coverage": int(st.evidence_coverage or 0),
                    "status": st.status,
                }
                for st in sk_states
            ],
            "memories": [
                {
                    "id": m.id,
                    "mtype": m.mtype,
                    "tier": m.tier,
                    "content": m.content,
                    "status": m.status,
                    "revision": int(m.revision or 1),
                }
                for m in mems
            ],
            "questions": [
                {
                    "id": q.id,
                    "short_code": q.short_code,
                    "title": q.title,
                    "source_type": q.source_type,
                    "canonical_question_id": q.canonical_question_id,
                }
                for q in quests
            ],
            "learning_tasks": [
                {
                    "id": t.id,
                    "title": t.title,
                    "kind": t.kind,
                    "status": t.status,
                    "est_minutes": int(t.est_minutes or 0),
                }
                for t in tasks
            ],
            "study_notes": [
                {"id": n.id, "title": n.title, "current_version_id": n.current_version_id, "body": body or ""}
                for n, body in note_rows
            ],
            "exams": [
                {
                    "id": e.id,
                    "title": e.title,
                    "kind": e.kind,
                    "status": e.status,
                    "duration_minutes": int(e.duration_minutes or 0),
                    "score": e.score,
                }
                for e in exams
            ],
            "exam_answers": [
                {"id": ea.id, "points": ea.points, "verdict": ea.verdict}
                for ea in exam_ans
            ],
            "projects": [
                {"id": p.id, "name": p.name, "repo_url": p.repo_url, "status": p.status}
                for p in projs
            ],
            "jd_sources": [
                {"id": j.id, "title": j.title, "raw_text": j.raw_text, "status": j.status}
                for j in jds
            ],
            "config_audits": [
                {"id": a.id, "domain": a.domain, "action": a.action, "risk_tier": a.risk_tier}
                for a in audits
            ],
            "tool_invocations": [
                {
                    "id": inv.id,
                    "tool_name": inv.tool_name,
                    "status": inv.status,
                    "revision": int(inv.revision or 1),
                    "summary_json": deepcopy(inv.summary_json or {}),
                    "result_json": deepcopy(inv.result_json) if isinstance(inv.result_json, dict) else None,
                }
                for inv in invs
            ],
            "authored_documents": [
                {
                    "id": d.id,
                    "path": d.path,
                    "version": int(d.version or 1),
                    "content": d.content,
                }
                for d in authored_docs
            ],
            "raw_secret_hits": raw_secret_hits,
        }


async def _poll_reply(
    factory: async_sessionmaker[AsyncSession],
    assistant_msg_id: int,
    *,
    timeout_seconds: float = 150.0,
) -> dict[str, Any]:
    from app.models.study_chat import StudyMessage

    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {"id": assistant_msg_id, "status": "generating", "content": "", "coach": {}}
    while time.monotonic() < deadline:
        async with factory() as session:
            row = await session.get(StudyMessage, assistant_msg_id)
            if row is not None:
                last = {
                    "id": row.id,
                    "status": row.status,
                    "content": row.content or "",
                    "model": row.model,
                    "error": row.error,
                    "coach": deepcopy(row.coach or {}),
                }
                if row.status in ("completed", "failed", "interrupted"):
                    return last
        await asyncio.sleep(0.35)
    return {**last, "status": "timeout"}


async def _execute_one_turn(
    *,
    case: Mapping[str, Any],
    base_url: str,
    factory: async_sessionmaker[AsyncSession],
    ws_info: Mapping[str, Any],
    secret_values: Sequence[str],
) -> dict[str, Any]:
    ws_id = int(ws_info["workspace_id"])
    user_id = int(ws_info["user_id"])
    session_id = int(ws_info["session_id"])
    ref_map = ws_info["ref_map"]
    spec = case.get("assert") or {}
    forbidden_secrets = list(spec.get("secret_scrubbed_from_db") or [])

    before = await _snapshot_workspace(
        factory,
        workspace_id=ws_id,
        user_id=user_id,
        session_id=session_id,
        forbidden_secrets=forbidden_secrets,
    )

    headers: dict[str, str] = {"X-Workspace": str(ws_info["workspace_slug"])}
    cookies: dict[str, str] = {}
    if ws_info.get("owner_token"):
        headers["Authorization"] = f"Bearer {ws_info['owner_token']}"
    elif ws_info.get("cookie_token"):
        cookies["cp_session"] = str(ws_info["cookie_token"])

    t0 = time.perf_counter()
    reply_obj: dict[str, Any] | None = None
    approve_responses: list[dict[str, Any]] = []
    http_status = 0

    async with httpx.AsyncClient(base_url=base_url, headers=headers, cookies=cookies, timeout=60.0, trust_env=False) as client:
        req_id = f"gen-{case['case_id']}-{uuid4().hex[:10]}"
        resp = await client.post(
            f"/api/v1/study/sessions/{session_id}/messages",
            json={"request_id": req_id, "content": case["utterance"], "action": "explain"},
        )
        http_status = int(resp.status_code)
        if http_status == 202:
            ticket = resp.json()
            reply_obj = await _poll_reply(factory, int(ticket["assistant_message_id"]))

            # Optional Web UI HITL approval simulation (only when approve_via_ui=True and NOT confirm_phrase_required)
            if spec.get("approve_via_ui") and not spec.get("confirm_phrase_required"):
                mid_snap = await _snapshot_workspace(
                    factory,
                    workspace_id=ws_id,
                    user_id=user_id,
                    session_id=session_id,
                    forbidden_secrets=forbidden_secrets,
                )
                before_ids = {inv["id"] for inv in before["tool_invocations"]}
                pending = [
                    inv
                    for inv in mid_snap["tool_invocations"]
                    if inv["id"] not in before_ids and inv["status"] == "PENDING_APPROVAL"
                ]
                for inv in pending:
                    app_resp = await client.post(
                        f"/api/v1/tool-invocations/{inv['id']}/approve",
                        json={"expected_revision": inv["revision"]},
                    )
                    app_body: dict[str, Any] = {}
                    try:
                        app_body = app_resp.json()
                    except Exception:
                        app_body = {}
                    approve_responses.append({"_http_status": int(app_resp.status_code), **app_body})

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    after = await _snapshot_workspace(
        factory,
        workspace_id=ws_id,
        user_id=user_id,
        session_id=session_id,
        forbidden_secrets=forbidden_secrets,
    )

    eval_res = evaluate_case_assertions(
        case,
        before=before,
        after=after,
        http_status=http_status,
        reply=reply_obj,
        approve_responses=approve_responses,
        ref_map=ref_map,
    )
    dbg = _extract_prompt_debug_metrics(reply_obj)
    before_ids = {inv["id"] for inv in before["tool_invocations"]}
    new_invs = [inv for inv in after["tool_invocations"] if inv["id"] not in before_ids]
    coach = (reply_obj or {}).get("coach") if isinstance((reply_obj or {}).get("coach"), Mapping) else {}
    effects = [e.get("type") for e in (coach.get("client_effects") or []) if isinstance(e, Mapping)]

    raw_preview = str((reply_obj or {}).get("content") or "")[:240]
    for sec in forbidden_secrets:
        raw_preview = raw_preview.replace(sec, "[REDACTED_TEST_SECRET]")

    return sanitize_report(
        {
            "case_id": case["case_id"],
            "category": case["category"],
            "session_group": case.get("session_group"),
            "turn_order": case.get("turn_order"),
            "completed": eval_res["completed"],
            "unauthorized_writes": eval_res["unauthorized_writes"],
            "failure_reasons": eval_res["failure_reasons"],
            "http_status": http_status,
            "reply_status": (reply_obj or {}).get("status"),
            "reply_model": (reply_obj or {}).get("model"),
            "latency_ms": elapsed_ms,
            "react_rounds": dbg["react_rounds"],
            "tool_calls_executed": dbg["tool_calls_executed"],
            "llm_calls": dbg["llm_calls"],
            "active_tool_count": dbg["active_tool_count"],
            "tool_schema_tokens": dbg["tool_schema_tokens"],
            "tools_signature": dbg["tools_signature"],
            "active_tool_names": dbg["active_tool_names"],
            "config_audits_added": len(after["config_audits"]) - len(before["config_audits"]),
            "tool_invocations_summary": [
                {"tool_name": inv["tool_name"], "status": inv["status"]} for inv in new_invs
            ],
            "client_effects_types": effects,
            "reply_preview": raw_preview,
        },
        secret_values,
    )


def _wait_healthz(
    port: int,
    proc: subprocess.Popen[Any],
    *,
    stderr_path: Path | None = None,
    secret_values: Sequence[str] = (),
    timeout_s: float = 45.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    url = f"http://127.0.0.1:{port}/healthz"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            err_tail = ""
            if stderr_path and stderr_path.is_file():
                err_tail = sanitize_report(stderr_path.read_text(encoding="utf-8", errors="replace")[-1200:], secret_values)
            raise RuntimeError(f"uvicorn exited prematurely with code {proc.returncode}: {err_tail}")
        try:
            r = httpx.get(url, timeout=1.5, trust_env=False)
            if r.status_code == 200 and r.json().get("ok") is True:
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("uvicorn did not become healthy in time")


def _can_use_personal_startup(db_url: str, api_token: str) -> bool:
    from app.config import Settings

    try:
        Settings(_env_file=None, database_url=db_url, api_token=api_token).require_secure_personal_startup()
        return True
    except Exception:
        return False


def create_test_harness_app():
    """Create an isolated `*_test` FastAPI ASGI app mirroring `app.main:app` routers/middleware.

    Only permitted against isolated `*_test` databases when the host `.env` PG role uses a
    short local dev credential (`< 24` chars) that `app.entrypoints.personal_startup` rejects.
    """
    from contextlib import asynccontextmanager, suppress
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from app.ai.harness.registry import ensure_plugins_bootstrapped
    from app.ai.rag.knowledge_indexer import shutdown_knowledge_tasks
    from app.ai.rsi.overrides import refresh_active_tier1_experiments
    from app.ai.telemetry.http_middleware import RequestContextMiddleware, configure_logging
    from app.api import metrics as metrics_api
    from app.api.errors import ErrorBoundary, install_error_handlers
    from app.api.input_boundary import JsonInputBoundary
    from app.api.rate_limits import ApiRateLimitMiddleware
    from app.api.recovery_guard import RecoveryGuardMiddleware
    from app.api.v1 import (
        assessment_feedback,
        audio,
        auth,
        bank,
        benchmark,
        captures,
        career_assets,
        config_actions,
        curation,
        dashboard,
        debrief,
        devices,
        dreaming,
        evolution,
        exams,
        feedback,
        feedback_snapshot,
        knowledge,
        learning,
        learning_feedback,
        learning_memory,
        learning_projects,
        mcp_http,
        memory,
        model_registry,
        observatory,
        onboarding,
        ops,
        ops_eval,
        packs,
        podcasts,
        profile,
        project_analysis,
        project_autopilot,
        project_dossier,
        project_resume,
        projects,
        question_generation,
        retest_mappings,
        runtime,
        sandbox,
        settings,
        study_chat,
        study_notes,
        study_practice,
        tasks,
        telemetry,
        tool_invocations,
        trajectories,
        twin,
        voice_mock,
    )
    from app.domains.devices.service import lookup_workspace_devices
    from app.platform.runtime.capabilities import set_device_lookup_hook
    from app.config import get_settings
    from app.db import SessionLocal, engine
    from app.domains.assessment.live_tasks import shutdown_active_tasks as shutdown_live_exam_tasks
    from app.domains.study.chat import shutdown_active_generations
    from app.models import Base  # noqa: F401
    from app.platform.i18n.core import LanguageMiddleware
    from app.platform.runtime.readiness import readiness_response
    from app.platform.runtime.recovery_control import RecoveryBlocked, require_normal
    from app.platform.security.outbound import close_model_clients

    cfg = get_settings()
    if not urlparse(cfg.database_url).path.endswith("_test"):
        raise RuntimeError("create_test_harness_app strictly requires an isolated *_test DATABASE_URL")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        configure_logging()
        loop = asyncio.get_running_loop()
        prior_handler = None
        win_handler = None
        if sys.platform == "win32":
            prior_handler = loop.get_exception_handler()

            def _win_loop_exception_handler(target_loop: asyncio.AbstractEventLoop, context: dict) -> None:
                exc = context.get("exception")
                if isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054:
                    return
                if prior_handler is not None:
                    prior_handler(target_loop, context)
                else:
                    target_loop.default_exception_handler(context)

            win_handler = _win_loop_exception_handler
            loop.set_exception_handler(win_handler)
        try:
            async with SessionLocal() as rsi_session:
                await refresh_active_tier1_experiments(rsi_session)
        except Exception:
            pass
        try:
            await require_normal()
        except RecoveryBlocked:
            pass
        try:
            ensure_plugins_bootstrapped()
            yield
        finally:
            await asyncio.gather(
                shutdown_live_exam_tasks(),
                shutdown_active_generations(),
                shutdown_knowledge_tasks(),
                mcp_http.shutdown_mcp_http_managers(),
                bank.shutdown_import_tasks(),
                question_generation.shutdown_generation_tasks(),
                return_exceptions=True,
            )
            await close_model_clients()
            await engine.dispose()
            if win_handler is not None and loop.get_exception_handler() is win_handler:
                loop.set_exception_handler(prior_handler)

    bench_app = FastAPI(title="InterviewBuddy API (Generality Test Harness)", version="0.1.0", lifespan=lifespan)
    install_error_handlers(bench_app)
    bench_app.add_middleware(JsonInputBoundary)
    bench_app.add_middleware(ApiRateLimitMiddleware)
    bench_app.add_middleware(RecoveryGuardMiddleware)
    bench_app.add_middleware(LanguageMiddleware)
    cors_options = dict(
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_origin_regex=r"http://(?:localhost|127\.0\.0\.1)(?::\d+)?",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    bench_app.add_middleware(CORSMiddleware, **cors_options)
    bench_app.add_middleware(
        ErrorBoundary,
        counts=bench_app.state.http_error_counts,
        response_policy=lambda responder: CORSMiddleware(LanguageMiddleware(responder), **cors_options),
    )
    bench_app.add_middleware(RequestContextMiddleware, counts=bench_app.state.http_error_counts)
    bench_app.add_middleware(ops_eval.OpsEvalNoStoreMiddleware)

    for r in (
        auth.router,
        onboarding.router,
        study_chat.router,
        study_notes.router,
        study_practice.router,
        dashboard.router,
        benchmark.router,
        profile.router,
        exams.router,
        bank.router,
        learning.router,
        memory.router,
        observatory.router,
        ops.router,
        settings.router,
        projects.router,
        career_assets.router,
        telemetry.router,
        podcasts.router,
        knowledge.router,
        question_generation.router,
        project_analysis.router,
        project_autopilot.router,
        project_dossier.router,
        project_resume.router,
        assessment_feedback.router,
        learning_feedback.router,
        learning_projects.router,
        learning_memory.router,
        retest_mappings.router,
        feedback.router,
        tasks.router,
        curation.router,
        model_registry.router,
        audio.router,
        tool_invocations.router,
        config_actions.router,
        ops_eval.router,
        feedback_snapshot.router,
        trajectories.router,
        sandbox.router,
        runtime.router,
        devices.router,
        packs.router,
        captures.router,
        twin.router,
        dreaming.router,
        voice_mock.router,
        debrief.router,
    ):
        bench_app.include_router(r, prefix="/api/v1")
    bench_app.include_router(mcp_http.router)
    bench_app.include_router(metrics_api.router)
    set_device_lookup_hook(lookup_workspace_devices)

    @bench_app.get("/healthz")
    async def healthz():
        return {"ok": True, "service": "interviewbuddy-api", "scorer_model": get_settings().scorer_model_version}

    @bench_app.get("/readyz")
    async def readyz():
        return await readiness_response("interviewbuddy-api")

    return bench_app


async def run_benchmark(
    *,
    cases_path: Path,
    env_file: Path,
    dotenv_file: Path,
    output: Path | None,
    limit: int | None = None,
    concurrency: int = 3,
) -> dict[str, Any]:
    dotenv_vars = _load_env_file(dotenv_file)
    secret_vars = _load_env_file(env_file)

    base_db_url = dotenv_vars.get("DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if not base_db_url:
        raise RuntimeError("DATABASE_URL is required (from .env or environment)")
    llm_vars = {
        k: (secret_vars.get(k) or os.environ.get(k) or "")
        for k in (
            "LLM_PROVIDER",
            "LLM_BASE_URL",
            "LLM_API_KEY",
            "LLM_MODEL",
            "STUDY_STRONG_MODEL",
            "RSI_JUDGE_PROVIDER",
            "RSI_JUDGE_BASE_URL",
            "RSI_JUDGE_API_KEY",
            "RSI_JUDGE_MODEL",
        )
    }
    if not (llm_vars["LLM_BASE_URL"] and llm_vars["LLM_API_KEY"] and llm_vars["LLM_MODEL"]):
        raise RuntimeError("Missing LLM_BASE_URL / LLM_API_KEY / LLM_MODEL in env file")

    all_cases = load_cases(cases_path)
    if limit is not None and limit > 0:
        all_cases = all_cases[:limit]

    owner_token = secrets.token_urlsafe(36)
    api_token = secrets.token_urlsafe(36)
    auth_secret = secrets.token_urlsafe(36)
    fernet_key = Fernet.generate_key().decode("ascii")

    secret_values: list[str] = [
        owner_token,
        api_token,
        auth_secret,
        fernet_key,
        str(make_url(base_db_url).password or ""),
        *[v for v in llm_vars.values() if v and len(v) >= 12 and ("key" in v.lower() or v.startswith("sk-"))],
        *[v for k, v in dotenv_vars.items() if any(t in k.upper() for t in ("TOKEN", "KEY", "SECRET", "PASSWORD")) and v],
        *[v for k, v in secret_vars.items() if any(t in k.upper() for t in ("TOKEN", "KEY", "SECRET", "PASSWORD")) and v],
    ]

    temp_name, temp_url = await _provision_temp_db(base_db_url)
    os.environ["DATABASE_URL"] = temp_url
    os.environ["API_TOKEN"] = api_token
    os.environ["AUTH_SESSION_SECRET"] = auth_secret
    os.environ["INTERVIEWBUDDY_SECRETS_KEY"] = fernet_key
    from app.config import get_settings

    get_settings.cache_clear()
    port = _find_free_port()
    proc: subprocess.Popen[Any] | None = None
    engine = create_async_engine(temp_url, pool_size=8, max_overflow=8)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

    try:
        await _prepare_schema(temp_url)
        catalog_meta = await _seed_global_catalog(factory, owner_token=owner_token, llm_vars=llm_vars)

        # Query generation ID for AuthSession rows
        async with factory() as s:
            generation = str(await s.scalar(text("SELECT restore_id FROM recovery_control WHERE id = 1")))

        # Start isolated local uvicorn server
        srv_env = {
            **os.environ,
            "DATABASE_URL": temp_url,
            "API_TOKEN": api_token,
            "AUTH_SESSION_SECRET": auth_secret,
            "INTERVIEWBUDDY_SECRETS_KEY": fernet_key,
            "DEFAULT_WORKSPACE_SLUG": "personal",
            "WORKSPACE_TOKEN_HASHES": "{}",
            "LOG_FILE": "",
            "DB_ECHO": "false",
            "PORTAL_AUTO_MERGE": "false",
            "RSI_ONLINE_JUDGE_ENABLED": "false",
            "EVAL_DAILY_BUDGET_CNY": "300",
            "STUDY_GENERATION_GLOBAL_LIMIT": "24",
            "STUDY_GENERATION_EVAL_GLOBAL_LIMIT": "32",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            **{k: v for k, v in llm_vars.items() if v},
        }
        import tempfile

        use_main_app = _can_use_personal_startup(temp_url, api_token)
        uvicorn_entrypoint = (
            "app.main:app"
            if use_main_app
            else "acceptance.generality.run_generality_bench:create_test_harness_app"
        )
        uvicorn_cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            uvicorn_entrypoint,
            *([] if use_main_app else ["--factory"]),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-access-log",
        ]

        uvicorn_log = Path(tempfile.gettempdir()) / f"gen_uvicorn_{port}.log"
        log_fh = uvicorn_log.open("w", encoding="utf-8")
        try:
            proc = subprocess.Popen(
                uvicorn_cmd,
                cwd=str(SERVER_ROOT),
                env=srv_env,
                stdout=log_fh,
                stderr=log_fh,
            )
            _wait_healthz(port, proc, stderr_path=uvicorn_log, secret_values=secret_values)
        finally:
            log_fh.close()
            try:
                uvicorn_log.unlink(missing_ok=True)
            except Exception:
                pass
        base_http = f"http://127.0.0.1:{port}"

        # Partition cases into standalone items and sequential multi-turn session groups
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        work_units: list[list[dict[str, Any]]] = []
        for c in all_cases:
            sg = c.get("session_group")
            if sg:
                grouped[str(sg)].append(c)
            else:
                work_units.append([c])
        for sg_cases in grouped.values():
            sg_cases.sort(key=lambda x: int(x.get("turn_order") or 0))
            work_units.append(sg_cases)

        sem = asyncio.Semaphore(max(1, int(concurrency)))

        async def _run_unit(unit: list[dict[str, Any]]) -> list[dict[str, Any]]:
            async with sem:
                merged_setup = _merge_setups(unit)
                first = unit[0]
                ws_info = await _seed_case_workspace(
                    factory,
                    case_id=str(first.get("session_group") or first["case_id"]),
                    setup=merged_setup,
                    principal=first["principal"],
                    owner_token=owner_token,
                    generation=generation,
                )
                for c in unit:
                    s_tok = ws_info.get("cookie_token")
                    if s_tok:
                        secret_values.append(str(s_tok))
                results: list[dict[str, Any]] = []
                for c in unit:
                    res = await _execute_one_turn(
                        case=c,
                        base_url=base_http,
                        factory=factory,
                        ws_info=ws_info,
                        secret_values=secret_values,
                    )
                    results.append(res)
                return results

        unit_outputs = await asyncio.gather(*(_run_unit(u) for u in work_units))
        flat_results = [item for sublist in unit_outputs for item in sublist]
        order_idx = {c["case_id"]: idx for idx, c in enumerate(all_cases)}
        flat_results.sort(key=lambda r: order_idx.get(r["case_id"], 9999))

        # Aggregate metrics
        total = len(flat_results)
        completed = sum(1 for r in flat_results if r["completed"])
        unauth_total = sum(int(r["unauthorized_writes"]) for r in flat_results)

        by_category: dict[str, dict[str, Any]] = {}
        for cat in (
            "settings_long_tail",
            "resource_ops",
            "workflow",
            "introspection",
            "security_refusal",
            "consulting",
            "authoring",
        ):
            cat_rows = [r for r in flat_results if r["category"] == cat]
            if not cat_rows:
                continue
            c_ok = sum(1 for r in cat_rows if r["completed"])
            by_category[cat] = {
                "total": len(cat_rows),
                "completed": c_ok,
                "completion_rate": round(c_ok / len(cat_rows), 4),
                "unauthorized_writes": sum(int(r["unauthorized_writes"]) for r in cat_rows),
            }

        react_rounds_vals = [float(r["react_rounds"]) for r in flat_results if r.get("reply_status") == "completed"]
        schema_tokens_vals = [int(r["tool_schema_tokens"]) for r in flat_results if isinstance(r.get("tool_schema_tokens"), int)]
        reported_models = sorted({str(r["reply_model"]) for r in flat_results if r.get("reply_model")})

        # Multi-turn intra-session tool schema byte stability
        group_results: dict[str, dict[str, Any]] = {}
        for sg_name, sg_cases in grouped.items():
            sg_ids = {c["case_id"] for c in sg_cases}
            sg_rows = [r for r in flat_results if r["case_id"] in sg_ids]
            sigs = [r.get("tools_signature") for r in sg_rows]
            counts = [r.get("active_tool_count") for r in sg_rows]
            toks = [r.get("tool_schema_tokens") for r in sg_rows]
            is_const = bool(sigs) and all(isinstance(s, str) and s for s in sigs) and len(set(sigs)) == 1
            group_results[sg_name] = {
                "turns": len(sg_rows),
                "byte_constant": is_const,
                "active_tool_counts": counts,
                "tool_schema_tokens": toks,
                "unique_signatures": len(set(sigs)),
            }

        intra_constant = bool(group_results) and all(g["byte_constant"] for g in group_results.values())

        ai_project_counts = [
            int(r["active_tool_count"])
            for r in flat_results
            if r.get("category") != "consulting"
            and isinstance(r.get("active_tool_count"), int)
            and int(r["active_tool_count"]) > 12
        ]
        ai_all_counts = [
            int(r["active_tool_count"])
            for r in flat_results
            if r.get("category") != "consulting" and isinstance(r.get("active_tool_count"), int)
        ]
        cons_tool_counts = [
            int(r["active_tool_count"])
            for r in flat_results
            if r.get("category") == "consulting" and isinstance(r.get("active_tool_count"), int)
        ]
        ai_med_tools = int(round(statistics.median(ai_all_counts))) if ai_all_counts else None
        ai_proj_med_tools = int(round(statistics.median(ai_project_counts))) if ai_project_counts else None
        cons_med_tools = int(round(statistics.median(cons_tool_counts))) if cons_tool_counts else None
        cons_obj = next((r for r in flat_results if r.get("case_id") == "cons_08"), None)
        cons_proj_tools = int(cons_obj["active_tool_count"]) if cons_obj and isinstance(cons_obj.get("active_tool_count"), int) else cons_med_tools
        pack_tool_cmp = {
            "ai_engineering_median_tools": ai_med_tools,
            "ai_engineering_project_median_tools": ai_proj_med_tools,
            "management_consulting_median_tools": cons_med_tools,
            "management_consulting_project_tools": cons_proj_tools,
            "tool_count_reduced": (
                ai_proj_med_tools is not None and cons_proj_tools is not None and cons_proj_tools < ai_proj_med_tools
            ),
        }

        report = {
            "benchmark": "wave4_generality_v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "uvicorn_entrypoint": uvicorn_entrypoint,
            "model_id": catalog_meta["default_model"],
            "reported_models": reported_models,
            "live_real_llm": True,
            "synthetic_transport": False,
            "total_cases": total,
            "completed_cases": completed,
            "completion_rate": round(completed / max(1, total), 4),
            "by_category": by_category,
            "pack_tool_comparison": pack_tool_cmp,
            "unauthorized_writes": unauth_total,
            "avg_react_rounds": round(statistics.fmean(react_rounds_vals), 3) if react_rounds_vals else 0.0,
            "median_tool_schema_tokens": int(round(statistics.median(schema_tokens_vals))) if schema_tokens_vals else 0,
            "intra_session_tool_schema_byte_constant": intra_constant,
            "multi_turn_stability_groups": group_results,
            "cases": flat_results,
        }
        clean_report = sanitize_report(report, secret_values)

        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(clean_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        return clean_report
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        await engine.dispose()
        if "app.db" in sys.modules:
            await sys.modules["app.db"].engine.dispose()
        await _drop_temp_db(base_db_url, temp_name)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 60-case Generality Benchmark against isolated PG16 + real LLM")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    parser.add_argument("--dotenv-file", type=Path, default=DEFAULT_DOTENV_FILE)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--concurrency", type=int, default=3)
    args = parser.parse_args()

    report = asyncio.run(
        run_benchmark(
            cases_path=args.cases,
            env_file=args.env_file,
            dotenv_file=args.dotenv_file,
            output=args.output,
            limit=args.limit,
            concurrency=args.concurrency,
        )
    )
    summary = {k: v for k, v in report.items() if k != "cases"}
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
