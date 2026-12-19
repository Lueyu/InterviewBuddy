"""CI-enforced OpenAPI <-> TypeScript API contract drift gate.

Verifies two durable cross-stack invariants:
1. Every frontend HTTP endpoint template & method across ``web/src/api/*.ts``
   (and centralized callers in ``web/src/``) resolves to a real registered
   FastAPI route + HTTP method in ``app.openapi()``.
2. Live PostgreSQL-backed responses for critical product & ops endpoints satisfy
   the required fields, nested object shapes, and nullability declared by the
   corresponding TypeScript interfaces in ``web/src/``.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import delete, select

from app.domains.project.edge_deep_scan import get_edge_scan_job_store
from app.main import app
from app.models import (
    AgentMetric,
    AuthAccount,
    Exam,
    ExamAnswer,
    ExamQuestion,
    MemoryItem,
    Question,
    Skill,
    StudyMessage,
    StudySession,
    TelemetryEvent,
    Workspace,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_SRC = REPO_ROOT / "web" / "src"

# Explicit allowlist ONLY for non-/api/v1 transport URLs if ever invoked by web/.
# Keep empty unless a real non-versioned transport URL (e.g. /healthz) is added.
NON_V1_TRANSPORT_ALLOWLIST: frozenset[tuple[str, str]] = frozenset()

_METHOD_MAP: dict[str, str] = {
    "get": "GET",
    "post": "POST",
    "patch": "PATCH",
    "put": "PUT",
    "del": "DELETE",
    "upload": "POST",
}

_CUSTOM_WRAPPERS: dict[str, str] = {
    "web/src/api/auth.ts": "authJson",
    "web/src/api/knowledge.ts": "kbJson",
    "web/src/api/packs.ts": "packsJson",
}


def _norm_backend_path(path: str) -> str:
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return re.sub(r"\{[^}]+\}", "{}", path)


def _load_openapi_routes() -> tuple[dict[str, set[str]], list[tuple[str, set[str]]]]:
    spec = app.openapi()
    routes: dict[str, set[str]] = {}
    wildcards: list[tuple[str, set[str]]] = []
    http_methods = {"get", "post", "put", "patch", "delete"}
    for path, ops in spec["paths"].items():
        methods = {m.upper() for m in ops if m.lower() in http_methods}
        routes.setdefault(_norm_backend_path(path), set()).update(methods)
        if ":path}" in path:
            wildcards.append((path.split("{", 1)[0], methods))
    return routes, wildcards


def _strip_ts_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return "\n".join(re.sub(r"(^|[\s,;{}()\[\]])//.*$", r"\1", line) for line in src.splitlines())


def _extract_balanced(text: str, open_idx: int, open_ch: str = "(", close_ch: str = ")") -> str:
    depth = 0
    in_str: str | None = None
    esc = False
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return text[open_idx + 1 : i]
        i += 1
    return text[open_idx + 1 : min(n, open_idx + 500)]


def _split_top_args(arg_str: str) -> list[str]:
    args: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str: str | None = None
    esc = False
    for ch in arg_str:
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
                cur.append(ch)
            elif ch in "([{":
                depth += 1
                cur.append(ch)
            elif ch in ")]}":
                depth -= 1
                cur.append(ch)
            elif ch == "," and depth == 0:
                args.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
    if cur:
        args.append("".join(cur).strip())
    return args


def _strip_template_interpolations(raw_tpl: str) -> str:
    out: list[str] = []
    i = 0
    n = len(raw_tpl)
    while i < n:
        if raw_tpl[i] == "$" and i + 1 < n and raw_tpl[i + 1] == "{":
            depth = 1
            j = i + 2
            in_s: str | None = None
            esc = False
            while j < n and depth > 0:
                c = raw_tpl[j]
                if in_s:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == in_s:
                        in_s = None
                else:
                    if c in ("'", '"', "`"):
                        in_s = c
                    elif c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                j += 1
            inner = raw_tpl[i + 2 : j - 1].strip()
            if inner.startswith("sessionPath("):
                out.append("/study/sessions/{}")
            elif re.search(r"buildQuery|tail|query|qs|syncParam|params|search|\?", inner):
                pass
            else:
                out.append("{}")
            i = j
        else:
            out.append(raw_tpl[i])
            i += 1
    return "".join(out)


def _resolve_expr_to_paths(expr: str, rel_file: str) -> list[str]:
    e = expr.strip()
    e = re.sub(r"\bsessionPath\s*\([^)]*\)", "'/study/sessions/{}'", e)
    e = re.sub(r"\bsessionsPath\b", "'/study/sessions'", e)
    if rel_file == "web/src/api/podcasts.ts":
        e = re.sub(r"\bepisode\s*\([^)]*\)", "'/podcasts/episodes/{}'", e)
        e = re.sub(r"\bplaylist\s*\([^)]*\)", "'/podcasts/playlists/{}'", e)
        e = re.sub(r"\broot\b", "'/podcasts'", e)

    # Expand typed finite-union path segments where the backend has literal routes
    if rel_file == "web/src/interview/chat/useChatTurnEngine.ts" and re.search(r"\+\s*operation\b", e):
        out: list[str] = []
        for lit in ("interrupt", "retry"):
            out.extend(_resolve_expr_to_paths(re.sub(r"\boperation\b", f"'{lit}'", e, count=1), rel_file))
        return out

    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str: str | None = None
    esc = False
    for ch in e:
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
                cur.append(ch)
            elif ch in "([{":
                depth += 1
                cur.append(ch)
            elif ch in ")]}":
                depth -= 1
                cur.append(ch)
            elif ch == "+" and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())

    built: list[str] = []
    for p in parts:
        p = p.strip()
        if (p.startswith("'") and p.endswith("'")) or (p.startswith('"') and p.endswith('"')):
            built.append(p[1:-1])
        elif p.startswith("`") and p.endswith("`"):
            built.append(_strip_template_interpolations(p[1:-1]))
        elif re.match(r"^[A-Za-z0-9_.\[\]()!]+$", p):
            if any(k in p.lower() for k in ("params", "query", "qs", "search")):
                continue
            built.append("{}")
        elif p.startswith("(") and "?" in p and ":" in p:
            if "?" in p.split("?", 1)[1]:
                continue
            built.append("{}")
        else:
            return []

    joined = "".join(built).split("?", 1)[0].split("#", 1)[0]
    if not joined.startswith("/"):
        return []
    full = joined if joined.startswith("/api/v1") else "/api/v1" + joined
    if len(full) > 1 and full.endswith("/"):
        full = full[:-1]
    return [full]


def _extract_frontend_http_calls() -> tuple[list[tuple[str, int, str, str, str]], set[str]]:
    """Return list of (rel_file, lineno, caller, method, normalized_path) and touched api files."""
    resolved: list[tuple[str, int, str, str, str]] = []
    api_files_seen: set[str] = set()

    ts_files = sorted(list(WEB_SRC.rglob("*.ts")) + list(WEB_SRC.rglob("*.tsx")))
    for file_path in ts_files:
        rel = str(file_path.relative_to(REPO_ROOT)).replace("\\", "/")
        if "/__tests__/" in rel or rel.endswith(".test.ts") or rel.endswith(".test.tsx"):
            continue
        txt = _strip_ts_comments(file_path.read_text(encoding="utf-8"))

        # 1. api.<method>(...)
        for m in re.finditer(r"\bapi\.(get|post|patch|put|del|upload)\s*(?:<[^>]*>)?\s*\(", txt):
            method = _METHOD_MAP[m.group(1)]
            lineno = txt[: m.start()].count("\n") + 1
            args = _split_top_args(_extract_balanced(txt, m.end() - 1))
            for path in _resolve_expr_to_paths(args[0] if args else "", rel):
                resolved.append((rel, lineno, f"api.{m.group(1)}", method, path))
                if rel.startswith("web/src/api/"):
                    api_files_seen.add(rel)

        # 2. Custom JSON wrappers in web/src/api/
        if rel in _CUSTOM_WRAPPERS:
            fn = _CUSTOM_WRAPPERS[rel]
            for m in re.finditer(rf"\b{fn}\s*(?:<[^>]*>)?\s*\(", txt):
                if f"function {fn}" in txt[max(0, m.start() - 25) : m.end()]:
                    continue
                lineno = txt[: m.start()].count("\n") + 1
                args = _split_top_args(_extract_balanced(txt, m.end() - 1))
                second = args[1] if len(args) > 1 else ""
                mm = re.search(r"method\s*:\s*['\"]([A-Za-z]+)['\"]", second)
                method = mm.group(1).upper() if mm else "GET"
                for path in _resolve_expr_to_paths(args[0] if args else "", rel):
                    resolved.append((rel, lineno, fn, method, path))
                    api_files_seen.add(rel)

        # 3. Direct localFetch(...)
        for m in re.finditer(r"\blocalFetch\s*\(", txt):
            if "function localFetch" in txt[max(0, m.start() - 25) : m.end()]:
                continue
            lineno = txt[: m.start()].count("\n") + 1
            args = _split_top_args(_extract_balanced(txt, m.end() - 1))
            first = args[0] if args else ""
            if first == "path":
                continue
            second = args[1] if len(args) > 1 else ""
            mm = re.search(r"method\s*:\s*['\"]([A-Za-z]+)['\"]", second)
            method = mm.group(1).upper() if mm else "GET"
            for path in _resolve_expr_to_paths(first, rel):
                resolved.append((rel, lineno, "localFetch", method, path))
                if rel.startswith("web/src/api/"):
                    api_files_seen.add(rel)

        # 4. Stream / blob downloads
        for m in re.finditer(r"\b(downloadNativeBlob|readMessageStream)\s*\(", txt):
            fn = m.group(1)
            if f"function {fn}" in txt[max(0, m.start() - 25) : m.end()]:
                continue
            lineno = txt[: m.start()].count("\n") + 1
            args = _split_top_args(_extract_balanced(txt, m.end() - 1))
            for path in _resolve_expr_to_paths(args[0] if args else "", rel):
                resolved.append((rel, lineno, fn, "GET", path))
                if rel.startswith("web/src/api/"):
                    api_files_seen.add(rel)

        # 5. useRead / resourceQuery static endpoints
        for m in re.finditer(r"\b(useRead|resourceQuery)\s*(?:<[^>]*>)?\s*\(", txt):
            if f"function {m.group(1)}" in txt[max(0, m.start() - 25) : m.end()]:
                continue
            lineno = txt[: m.start()].count("\n") + 1
            args = _split_top_args(_extract_balanced(txt, m.end() - 1))
            for path in _resolve_expr_to_paths(args[0] if args else "", rel):
                resolved.append((rel, lineno, m.group(1), "GET", path))

    return resolved, api_files_seen


def _split_ts_object_fields(body: str) -> dict[str, tuple[bool, str]]:
    """Parse top-level fields of a TypeScript interface/inline-object body."""
    cur: list[str] = []
    depth = 0
    entries: list[str] = []
    for ch in body:
        if ch in "{[(":
            depth += 1
            cur.append(ch)
        elif ch in "}])":
            depth -= 1
            cur.append(ch)
        elif ch in ";\n" and depth == 0:
            s = "".join(cur).strip()
            if s and not s.startswith("//"):
                entries.append(s)
            cur = []
        else:
            cur.append(ch)
    if cur:
        s = "".join(cur).strip()
        if s and not s.startswith("//"):
            entries.append(s)

    fields: dict[str, tuple[bool, str]] = {}
    for raw in entries:
        ent = re.sub(r"//.*$", "", raw).strip().rstrip(",;")
        if not ent or ent.startswith("["):
            continue
        m = re.match(r"^['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?\s*(\??)\s*:\s*(.+)$", ent, flags=re.S)
        if m:
            fields[m.group(1)] = (m.group(2) == "?", m.group(3).strip())
    return fields


def _parse_ts_interfaces(files: list[Path]) -> dict[str, dict[str, tuple[bool, str]]]:
    """Parse all `interface Name { ... }` declarations across target TS files."""
    interfaces: dict[str, dict[str, tuple[bool, str]]] = {}
    for file_path in files:
        txt = re.sub(r"/\*.*?\*/", "", file_path.read_text(encoding="utf-8"), flags=re.S)
        for m in re.finditer(r"(?:export\s+)?interface\s+(\w+)(?:\s+extends\s+([\w,\s]+))?\s*\{", txt):
            name = m.group(1)
            bases = [b.strip() for b in (m.group(2) or "").split(",") if b.strip()]
            body = _extract_balanced(txt, m.end() - 1, "{", "}")
            fields: dict[str, tuple[bool, str]] = {}
            for base in bases:
                if base in interfaces:
                    fields.update(interfaces[base])
            fields.update(_split_ts_object_fields(body))
            interfaces[name] = fields
    return interfaces


def _check_primitive_compat(val: Any, ftype: str) -> str | None:
    ft = ftype.strip()
    if val is None:
        if any(tok in ft for tok in ("null", "undefined", "unknown", "any")):
            return None
        return f"got null, TS expects non-null `{ft}`"
    if isinstance(val, bool):
        if any(tok in ft for tok in ("boolean", "true", "false", "unknown", "any")):
            return None
        return f"got bool ({val!r}), TS expects `{ft}`"
    if isinstance(val, (int, float)):
        if any(tok in ft for tok in ("number", "unknown", "any")):
            return None
        return f"got number ({val!r}), TS expects `{ft}`"
    if isinstance(val, str):
        if (
            any(tok in ft for tok in ("string", "'", '"', "unknown", "any"))
            or re.match(r"^[A-Z]\w+$", ft)
        ):
            return None
        return f"got str ({val!r}), TS expects `{ft}`"
    if isinstance(val, list):
        if any(tok in ft for tok in ("[]", "Array<", "ReadonlyArray<", "unknown", "any")):
            return None
        return f"got list(len={len(val)}), TS expects `{ft}`"
    if isinstance(val, dict):
        if (
            ft.startswith("{")
            or "Record<" in ft
            or re.match(r"^[A-Z]\w+", ft)
            or any(tok in ft for tok in ("unknown", "any"))
        ):
            return None
        return f"got object(keys={list(val.keys())[:6]}), TS expects `{ft}`"
    return None


def _validate_against_ts_fields(
    payload: dict[str, Any],
    fields: dict[str, tuple[bool, str]],
    interfaces: dict[str, dict[str, tuple[bool, str]]],
    *,
    prefix: str = "",
    depth: int = 0,
) -> list[str]:
    """Validate payload dict recursively against parsed TypeScript field descriptors."""
    if depth > 4:
        return []
    issues: list[str] = []
    for fname, (optional, ftype) in fields.items():
        path = f"{prefix}.{fname}" if prefix else fname
        if fname not in payload:
            if not optional:
                issues.append(f"missing required `{path}: {ftype}`")
            continue
        val = payload[fname]
        err = _check_primitive_compat(val, ftype)
        if err:
            issues.append(f"`{path}` {err}")
            continue
        if val is None:
            continue

        # Strip `| null` / `| undefined` to inspect nested object or array element schemas
        non_null_parts = [
            p.strip() for p in re.split(r"\s*\|\s*", ftype)
            if p.strip() not in ("null", "undefined")
        ]
        core = non_null_parts[0] if len(non_null_parts) == 1 else ftype.strip()

        if isinstance(val, dict):
            if core.startswith("{") and core.endswith("}"):
                sub_fields = _split_ts_object_fields(core[1:-1])
                if sub_fields:
                    issues.extend(
                        _validate_against_ts_fields(val, sub_fields, interfaces, prefix=path, depth=depth + 1)
                    )
            elif core in interfaces:
                issues.extend(
                    _validate_against_ts_fields(val, interfaces[core], interfaces, prefix=path, depth=depth + 1)
                )
        elif isinstance(val, list) and val and isinstance(val[0], dict):
            elem_type: str | None = None
            if core.endswith("[]"):
                elem_type = core[:-2].strip()
            elif core.startswith("Array<") and core.endswith(">"):
                elem_type = core[6:-1].strip()
            if elem_type:
                if elem_type.startswith("{") and elem_type.endswith("}"):
                    sub_fields = _split_ts_object_fields(elem_type[1:-1])
                    if sub_fields:
                        issues.extend(
                            _validate_against_ts_fields(
                                val[0], sub_fields, interfaces, prefix=f"{path}[0]", depth=depth + 1
                            )
                        )
                elif elem_type in interfaces:
                    issues.extend(
                        _validate_against_ts_fields(
                            val[0], interfaces[elem_type], interfaces, prefix=f"{path}[0]", depth=depth + 1
                        )
                    )
    return issues


def test_frontend_api_routes_resolve_in_openapi() -> None:
    """Every frontend HTTP call in web/src/api/*.ts & web/src/ must exist in FastAPI OpenAPI."""
    backend_routes, wildcards = _load_openapi_routes()
    calls, api_files_seen = _extract_frontend_http_calls()

    assert len(calls) >= 200, f"Parser sanity check failed: only {len(calls)} calls extracted"
    assert len(api_files_seen) >= 13, (
        f"Expected to scan >= 13 modules in web/src/api/, only saw {len(api_files_seen)}: {sorted(api_files_seen)}"
    )

    drifts: list[str] = []
    for rel, lineno, caller, method, path in calls:
        if (method, path) in NON_V1_TRANSPORT_ALLOWLIST:
            continue
        allowed = backend_routes.get(path)
        if allowed is None:
            for pref, wms in wildcards:
                if path.startswith(pref):
                    allowed = wms
                    break
        if allowed is None:
            drifts.append(f"[PATH_NOT_FOUND] {method} {path} via {caller} @ {rel}:{lineno}")
        elif method not in allowed:
            drifts.append(
                f"[METHOD_NOT_ALLOWED] {method} {path} (allowed={sorted(allowed)}) via {caller} @ {rel}:{lineno}"
            )

    assert not drifts, "Frontend <-> OpenAPI route drift detected:\n" + "\n".join(drifts)


@pytest.mark.asyncio
async def test_critical_endpoint_payloads_match_ts_interfaces(db_session, enrolled_default_owner) -> None:
    """Live PG responses for critical endpoints must satisfy parsed TypeScript interfaces."""
    ts_files = sorted((WEB_SRC / "api").glob("*.ts")) + [
        WEB_SRC / "query" / "keys.ts",
        WEB_SRC / "interview" / "settings" / "twinTypes.ts",
        WEB_SRC / "interview" / "chat" / "model.ts",
        WEB_SRC / "interview" / "library" / "WrongBookPanel.tsx",
    ]
    interfaces = _parse_ts_interfaces([p for p in ts_files if p.exists()])
    assert len(interfaces) >= 60

    suffix = uuid4().hex[:8]
    created_ws_ids: list[int] = []
    created_account_ids: list[int] = []
    created_metric_ids: list[int] = []
    created_telem_ids: list[int] = []
    created_exam_ids: list[int] = []

    try:
        # 1. Register a real standard account + workspace via POST /api/v1/auth/register
        async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as std_client:
            reg = await std_client.post(
                "/api/v1/auth/register",
                json={
                    "username": f"contract_std_{suffix}",
                    "password": "ContractStdPass!2026",
                    "display_name": f"ContractStd {suffix}",
                    "account_tier": "standard",
                    "pack_id": "ai-engineering",
                },
            )
            assert reg.status_code in (200, 201), reg.text
            reg_body = reg.json()
            ws_id = int(reg_body["workspace"]["id"])
            ws_slug = str(reg_body["workspace"]["slug"])
            acc_id = int(reg_body["account"]["id"])
            created_ws_ids.append(ws_id)
            created_account_ids.append(acc_id)

            # Seed study session, message, note, memory, question, completed exam (for report + wrongbook)
            study_session = StudySession(
                workspace_id=ws_id,
                title="Contract Study Session",
                status="active",
                context={"project_id": None},
            )
            db_session.add(study_session)
            await db_session.flush()
            db_session.add(
                StudyMessage(
                    session_id=study_session.id,
                    role="assistant",
                    action="chat",
                    request_id=f"req-{suffix}",
                    content="Contract test assistant message.",
                    status="completed",
                    attempt=1,
                )
            )
            db_session.add(
                MemoryItem(
                    workspace_id=ws_id,
                    mtype="ProjectFact",
                    content="Contract memory fact",
                    tier="long_term",
                    source="USER",
                    status="ACTIVE",
                )
            )

            skill = await db_session.scalar(select(Skill).limit(1))
            if skill is None:
                skill = Skill(key=f"rag_{suffix}", name="RAG")
                db_session.add(skill)
                await db_session.flush()

            q = Question(
                workspace_id=ws_id,
                short_code=f"CT-{suffix}",
                title="Explain hybrid retrieval fusion in RAG?",
                qtype="open",
                topic="rag",
                skill_id=skill.id,
                difficulty=2,
                company="TestCo",
                answer_html="Use BM25 + dense vectors fused via RRF.",
                rubric={"rubric_version": "v1", "criteria": [{"criterion_id": "c1", "title": "RRF", "max_score": 5}]},
            )
            db_session.add(q)
            await db_session.flush()

            exam = Exam(
                workspace_id=ws_id,
                title="Contract Check Exam",
                kind="bank_exam",
                status=Exam.STATUS_COMPLETED,
                duration_minutes=30,
                score=40.0,
                completed_at=datetime.now(timezone.utc),
            )
            db_session.add(exam)
            await db_session.flush()
            created_exam_ids.append(exam.id)

            eq = ExamQuestion(
                exam_id=exam.id,
                question_id=q.id,
                order_no=1,
                frozen_snapshot={
                    "title": q.title,
                    "qtype": q.qtype,
                    "short_code": q.short_code,
                    "topic": q.topic,
                    "rubric": q.rubric,
                },
            )
            db_session.add(eq)
            await db_session.flush()
            db_session.add(
                ExamAnswer(
                    exam_question_id=eq.id,
                    text_answer="Partial answer",
                    points=2.0,
                    max_points=5.0,
                    verdict="PARTIAL",
                    feedback={"advice": "Cover RRF weights", "missed_points": ["RRF formula"]},
                )
            )

            # Seed real AgentMetric + TelemetryEvent today so ops/metrics/summary exercises PG SQL aggregation
            metric = AgentMetric(
                kind="study_chat",
                model="contract-test-model",
                provider="openai_compat",
                transport="browser_local",
                duration_ms=420,
                ttft_ms=110,
                prompt_tokens=100,
                completion_tokens=40,
                total_tokens=140,
                cached_tokens=50,
                cost_basis="token_only",
                ok=True,
                stream=True,
                is_eval=False,
            )
            telem = TelemetryEvent(
                client_id=f"contract-client-{suffix}",
                event="page_view",
                page="/chat",
                is_eval=False,
            )
            db_session.add_all([metric, telem])
            await db_session.flush()
            created_metric_ids.append(metric.id)
            created_telem_ids.append(telem.id)
            await db_session.commit()

            owner_headers = {"X-API-Token": enrolled_default_owner, "X-Workspace": "personal"}
            std_headers = {"X-Workspace": ws_slug, "Origin": "http://127.0.0.1"}

            failures: list[str] = []
            async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as owner_client:
                await owner_client.post("/api/v1/settings/workspaces/personal", headers=owner_headers)

                # Seed a real curriculum lesson via the public import endpoint and validate its response shape too
                imp = await std_client.post(
                    "/api/v1/study/curriculum/import",
                    headers=std_headers,
                    json={
                        "external_key": f"contract-lesson-{suffix}",
                        "title": "Contract Curriculum Lesson",
                        "domain_id": "rag",
                        "topic_id": "hybrid-search",
                        "order_no": 1,
                        "body_markdown": "# Hybrid Search\nContract lesson content.",
                    },
                )
                assert imp.status_code == 200, imp.text
                imp_body = imp.json()
                imp_issues = _validate_against_ts_fields(imp_body, interfaces["CurriculumImportResponse"], interfaces)
                if imp_issues:
                    failures.append(
                        "/api/v1/study/curriculum/import vs `CurriculumImportResponse`: " + "; ".join(imp_issues)
                    )
                note_id = int(imp_body["items"][0]["note_id"])

                std_checks: list[tuple[str, str]] = [
                    ("/api/v1/auth/providers", "AuthProvidersResponse"),
                    ("/api/v1/auth/me", "AuthSessionResponse"),
                    ("/api/v1/runtime/capabilities", "RuntimeCapabilitiesPayload"),
                    ("/api/v1/runtime/storage-quota", "StorageQuotaPayload"),
                    ("/api/v1/settings/overview", "SettingsOverview"),
                    ("/api/v1/devices", "DevicesListResponse"),
                    ("/api/v1/sandbox/status", "SandboxStatusResponse"),
                    (f"/api/v1/study/sessions/{study_session.id}", "Session"),
                    ("/api/v1/study/curriculum", "CurriculumListResponse"),
                    ("/api/v1/study/curriculum/progress", "CurriculumProgressResponse"),
                    (f"/api/v1/study/notes/{note_id}", "CurriculumNoteDetail"),
                    (f"/api/v1/exams/{exam.id}/report", "ExamReportData"),
                    ("/api/v1/bank", "BankData"),
                    ("/api/v1/bank?scope=wrong", "WrongBookPayload"),
                    ("/api/v1/library/summary", "LibrarySummaryResponse"),
                    ("/api/v1/memory", "MemoryListResponse"),
                    ("/api/v1/twin/profile", "TwinProfileData"),
                    ("/api/v1/tasks", "TaskCenterListResponse"),
                ]
                owner_checks: list[tuple[str, str]] = [
                    ("/api/v1/auth/me", "AuthSessionResponse"),
                    ("/api/v1/settings/overview", "SettingsOverview"),
                    ("/api/v1/ops/alerts", "OpsAlertsData"),
                    ("/api/v1/ops/http-errors", "OpsHttpErrorsData"),
                    ("/api/v1/ops/metrics/summary?days=14", "OpsSummaryData"),
                    ("/api/v1/ops/health", "OpsHealthData"),
                    ("/api/v1/ops/diagnostics/analytics?days=14", "DiagnosticsAnalyticsData"),
                    ("/api/v1/ops/rsi/overview?days=14", "RsiOverviewData"),
                    ("/api/v1/ops/rsi/ledger?limit=10", "RsiLedgerData"),
                    ("/api/v1/ops/eval/overview?days=30&target=all", "EvalOverviewData"),
                    ("/api/v1/ops/trajectories", "TrajectoryListResponse"),
                ]

                for client_obj, headers, check_list in (
                    (std_client, std_headers, std_checks),
                    (owner_client, owner_headers, owner_checks),
                ):
                    for url, iface_name in check_list:
                        assert iface_name in interfaces, f"Missing TS interface `{iface_name}`"
                        resp = await client_obj.get(url, headers=headers)
                        if resp.status_code != 200:
                            failures.append(f"{url} ({iface_name}): HTTP {resp.status_code} {resp.text[:200]}")
                            continue
                        body = resp.json()
                        assert isinstance(body, dict), f"{url} returned non-object JSON"
                        issues = _validate_against_ts_fields(body, interfaces[iface_name], interfaces)
                        if issues:
                            failures.append(f"{url} vs `{iface_name}`: " + "; ".join(issues))

                        # Spot-check critical serializer semantics
                        if url == "/api/v1/ops/alerts":
                            for idx, mon in enumerate(body.get("monitors") or []):
                                if not (mon.get("monitor") or mon.get("name")):
                                    failures.append(f"/ops/alerts monitors[{idx}] missing monitor/name")
                        elif url == "/api/v1/ops/http-errors":
                            if not isinstance(body.get("counts"), dict):
                                failures.append("/ops/http-errors missing `counts` dict")
                        elif url == "/api/v1/ops/metrics/summary?days=14":
                            signals = body.get("failure_signals") or {}
                            if "ops_trend_users_read" in signals:
                                failures.append(f"/ops/metrics/summary PG GroupingError regressed: {signals}")
                            trend_users = sum(int(row.get("users") or 0) for row in (body.get("trend") or []))
                            if trend_users < 1:
                                failures.append(f"/ops/metrics/summary trend users expected >= 1, got {trend_users}")

            assert not failures, "Backend <-> TypeScript payload contract drift:\n" + "\n".join(failures)
    finally:
        await db_session.rollback()
        if created_exam_ids:
            await db_session.execute(delete(Exam).where(Exam.id.in_(created_exam_ids)))
        if created_metric_ids:
            await db_session.execute(delete(AgentMetric).where(AgentMetric.id.in_(created_metric_ids)))
        if created_telem_ids:
            await db_session.execute(delete(TelemetryEvent).where(TelemetryEvent.id.in_(created_telem_ids)))
        if created_account_ids:
            await db_session.execute(delete(AuthAccount).where(AuthAccount.id.in_(created_account_ids)))
        if created_ws_ids:
            await db_session.execute(delete(Workspace).where(Workspace.id.in_(created_ws_ids)))
        await db_session.commit()


@pytest.mark.asyncio
async def test_contract_regression_device_plugin_validation_and_scan_task_delete(
    db_session, enrolled_default_owner, test_workspace
) -> None:
    """Regression guard for HTTP 500 on invalid plugin patch & DELETE /tasks/scan_* response shape."""
    headers = {"X-API-Token": enrolled_default_owner, "X-Workspace": test_workspace.slug}
    store = get_edge_scan_job_store()
    scan_id = f"scan_contract_{uuid4().hex[:8]}"
    store.register_job(
        scan_id,
        workspace_id=test_workspace.id,
        session_id=None,
        device_id=None,
        repo_alias="demo-repo",
        mode="deep",
    )
    await store.record_completion(
        db_session,
        job_id=scan_id,
        device_id=0,
        workspace_id=test_workspace.id,
        status="failed",
        result={"ok": False, "error_code": "CONTRACT_TEST", "message": "done"},
    )

    try:
        async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            # 1. Invalid types & unknown extra fields must return 422 VALIDATION_ERROR (never 500)
            bad = await client.patch(
                "/api/v1/devices/99999/plugins/demo-plugin",
                headers=headers,
                json={"enabled": "not-a-bool", "unexpected_extra_key": 123},
            )
            assert bad.status_code == 422, f"Expected 422, got {bad.status_code}: {bad.text}"
            err_body = bad.json()
            assert err_body.get("code") == "VALIDATION_ERROR"

            # 2. DELETE /tasks/scan_* must return {deleted, id, mode} expected by web/src/api/client.ts deleteTask
            deleted = await client.delete(f"/api/v1/tasks/{scan_id}", headers=headers)
            assert deleted.status_code == 200, deleted.text
            del_body = deleted.json()
            assert del_body["deleted"] is True
            assert del_body["id"] == scan_id
            assert del_body["task_id"] == scan_id
            assert del_body["mode"] == "discarded"
    finally:
        store.discard_job(scan_id)
