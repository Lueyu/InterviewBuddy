"""Comprehensive all-route RBAC, dual-role, cross-workspace IDOR, and career-track security matrix.

Runs against real isolated PostgreSQL (no mocked auth/DB shortcuts):
  A. Unauthenticated Gate: every HTTP route+method in ``app.routes`` outside a
     strictly audited ``PUBLIC_ALLOWLIST`` must fail closed with 401/403.
  B. Dual-Role Isolation: ``standard`` accounts receive 403 on all privileged
     ``/ops/*``, ``/observatory/*``, ``/telemetry/summary``, developer-token,
     admin-settings, and ``/metrics`` routes; non-owner ``developer`` accounts
     receive 403 on owner-only routes while retaining own observatory/metrics.
  C. Cross-Workspace IDOR Matrix (Alice vs Bob + Developer): 80+ path, header,
     query, and body attacks against seeded Alice resources across all domains
     must fail closed (403/404 or empty isolation) and mutate ZERO Alice rows.
  D. Career-Track Isolation: ``management-consulting`` accounts receive 403 on
     all engineering-only code/repo/project-card/sandbox/authorized-folder routes.
"""
from __future__ import annotations

import asyncio
import re
import secrets
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.routing import APIRoute
from httpx import ASGITransport
from sqlalchemy import delete, func, select

from app.api.deps import require_developer_workspace, require_local_owner
from app.config import ApiRatePolicy, get_settings
from app.main import app
from app.models import (
    ApiRateBucket,
    AuthAccount,
    AuthThrottle,
    BackgroundTask,
    CurationDecisionTrace,
    DeveloperAccessToken,
    Exam,
    ExamAnswer,
    ExamQuestion,
    ImportItem,
    ImportSession,
    JdSource,
    KnowledgeDocument,
    LearningTask,
    LocalAuthFailure,
    MemoryItem,
    PodcastEpisode,
    PodcastSource,
    Project,
    ProjectAnalysis,
    ProjectCard,
    Question,
    Skill,
    StudyCard,
    StudyMessage,
    StudyNote,
    StudyNoteJob,
    StudySession,
    SystemDiagnostic,
    ToolInvocation,
    Trace,
    User,
    Workspace,
)

# Strictly audited public HTTP routes that intentionally accept unauthenticated traffic.
# Any new route outside this set MUST enforce authentication (401/403).
PUBLIC_ALLOWLIST: frozenset[tuple[str, str]] = frozenset(
    {
        ("/healthz", "GET"),
        ("/readyz", "GET"),
        ("/install.ps1", "GET"),
        ("/install.sh", "GET"),
        ("/downloads/interviewbuddy-codekit.tar.gz", "GET"),
        ("/downloads/interviewbuddy-cli.tar.gz", "GET"),
        ("/downloads/edge-bundle-manifest.json", "GET"),
        ("/api/v1/auth/providers", "GET"),
        ("/api/v1/auth/register", "POST"),
        ("/api/v1/auth/login", "POST"),
        ("/api/v1/auth/pat-login", "POST"),
        ("/api/v1/auth/recover", "POST"),
        ("/api/v1/auth/logout", "POST"),
        ("/api/v1/auth/oauth/{provider}/start", "GET"),
        ("/api/v1/auth/oauth/{provider}/callback", "GET"),
        ("/api/v1/packs", "GET"),
        ("/api/v1/packs/{pack_id}", "GET"),
        ("/api/v1/telemetry/events", "POST"),
        ("/api/v1/devices/pair/complete", "POST"),
    }
)

_PRIVILEGED_PREFIXES: tuple[str, ...] = (
    "/api/v1/ops/",
    "/api/v1/observatory",
    "/api/v1/telemetry/summary",
    "/api/v1/auth/developer-tokens",
    "/api/v1/settings/llm",
    "/api/v1/settings/github",
    "/api/v1/settings/rag",
    "/api/v1/settings/workspaces/personal",
    "/api/v1/knowledge/sandbox-query",
    "/metrics",
)

# Explicitly non-privileged status/preference routes nested under settings prefixes.
_STANDARD_ALLOWED_IN_PREFIX: frozenset[tuple[str, str]] = frozenset(
    {
        ("/api/v1/settings/llm/readiness", "GET"),
        ("/api/v1/settings/llm-runtime", "GET"),
        ("/api/v1/settings/llm-runtime", "PUT"),
        ("/api/v1/settings/rag", "GET"),
    }
)


def _collect_dep_callables(dependant: Any) -> set[Any]:
    out: set[Any] = set()
    if dependant is None:
        return out
    stack = [dependant]
    while stack:
        cur = stack.pop()
        call = getattr(cur, "call", None)
        if call is not None:
            out.add(call)
        for sub in getattr(cur, "dependencies", None) or ():
            stack.append(sub)
    return out


def _iter_http_route_records() -> list[tuple[str, str, set[Any]]]:
    seen: set[tuple[str, str]] = set()
    records: list[tuple[str, str, set[Any]]] = []
    for route in app.routes:
        if hasattr(route, "effective_route_contexts"):
            for ctx in route.effective_route_contexts():
                deps = _collect_dep_callables(getattr(ctx, "dependant", None))
                for method in sorted(ctx.methods or []):
                    if method in ("HEAD", "OPTIONS"):
                        continue
                    key = (ctx.path, method)
                    if key not in seen:
                        seen.add(key)
                        records.append((ctx.path, method, deps))
        elif isinstance(route, APIRoute):
            deps = _collect_dep_callables(getattr(route, "dependant", None))
            for method in sorted(route.methods or []):
                if method in ("HEAD", "OPTIONS"):
                    continue
                key = (route.path, method)
                if key not in seen:
                    seen.add(key)
                    records.append((route.path, method, deps))
    return records


def _iter_http_routes() -> list[tuple[str, str]]:
    return [(path, method) for path, method, _deps in _iter_http_route_records()]


def _fill_path_params(path: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        name = match.group(1).split(":")[0]
        if name in ("task_id", "run_id", "approval_id", "capture_id", "set_id", "token_id") and (
            "devices/tasks" in path
            or "/tasks/" in path
            or "/ops/eval/runs/" in path
            or "/mcp/tokens/" in path
        ):
            return "nonexistent-id-1"
        if name.endswith("_id") or name in (
            "id",
            "order_no",
            "card_pk",
            "exp_id",
            "diag_id",
            "snapshot_id",
            "case_id",
            "trajectory_id",
            "version_id",
            "job_id",
            "note_id",
            "card_id",
            "activity_id",
            "submission_id",
            "episode_id",
            "playlist_id",
            "debrief_id",
            "audit_id",
            "invocation_id",
            "jd_id",
            "workspace_id",
            "device_id",
            "item_id",
            "import_id",
            "project_id",
            "analysis_id",
            "exam_id",
            "session_id",
            "message_id",
            "question_id",
            "document_id",
            "trace_id",
        ):
            return "999999"
        if name == "provider":
            return "github"
        if name == "action":
            return "cancel"
        if name == "doc_path":
            return "agent.md"
        if name == "pack_id":
            return "ai-engineering"
        return "test-probe"

    return re.sub(r"\{([^}]+)\}", _repl, path)


def _lift_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = get_settings()
    pol = cfg.api_rate_limits.model_dump()
    for key, val in list(pol.items()):
        if isinstance(val, dict):
            pol[key] = {**val, "burst": 10000, "per_minute": 100000, "daily": 100000}
    monkeypatch.setattr(cfg, "api_rate_limits", ApiRatePolicy.model_validate(pol))


async def _register_user(
    *,
    username: str,
    pack_id: str = "ai-engineering",
    account_tier: str = "standard",
    developer_token: str | None = None,
) -> tuple[httpx.AsyncClient, int, int, str, dict[str, str]]:
    client = httpx.AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://127.0.0.1:8000",
    )
    payload: dict[str, Any] = {
        "username": username,
        "password": "SecurityMatrix!2026",
        "display_name": username,
        "account_tier": account_tier,
        "pack_id": pack_id,
    }
    if developer_token:
        payload["developer_token"] = developer_token
    resp = await client.post("/api/v1/auth/register", json=payload)
    assert resp.status_code in (200, 201), f"register {username} failed: {resp.status_code} {resp.text}"
    data = resp.json()
    ws_id = int(data["workspace"]["id"])
    acc_id = int(data["account"]["id"])
    slug = str(data["workspace"]["slug"])
    headers = {"X-Workspace": slug, "Origin": "http://127.0.0.1:8000"}
    return client, acc_id, ws_id, slug, headers


async def _cleanup_tenants(
    db_session,
    *,
    account_ids: list[int],
    workspace_ids: list[int],
    dev_token_ids: list[int] | None = None,
    skill_ids: list[int] | None = None,
) -> None:
    await db_session.rollback()
    user_ids: list[int] = []
    if account_ids:
        user_ids = list(
            (
                await db_session.scalars(
                    select(AuthAccount.user_id).where(AuthAccount.id.in_(account_ids))
                )
            ).all()
        )
    if dev_token_ids:
        await db_session.execute(
            delete(DeveloperAccessToken).where(DeveloperAccessToken.id.in_(dev_token_ids))
        )
    if account_ids:
        await db_session.execute(delete(AuthAccount).where(AuthAccount.id.in_(account_ids)))
    if workspace_ids:
        await db_session.execute(delete(Exam).where(Exam.workspace_id.in_(workspace_ids)))
        await db_session.execute(delete(ImportSession).where(ImportSession.workspace_id.in_(workspace_ids)))
        await db_session.execute(
            delete(SystemDiagnostic).where(SystemDiagnostic.workspace_id.in_(workspace_ids))
        )
        await db_session.execute(
            delete(ApiRateBucket).where(
                ApiRateBucket.subject.in_([f"workspace:{w}" for w in workspace_ids])
            )
        )
        await db_session.execute(delete(Workspace).where(Workspace.id.in_(workspace_ids)))
    if user_ids:
        await db_session.execute(delete(User).where(User.id.in_(user_ids)))
    if skill_ids:
        await db_session.execute(delete(Skill).where(Skill.id.in_(skill_ids)))
    await db_session.execute(delete(AuthThrottle))
    await db_session.execute(delete(LocalAuthFailure))
    await db_session.commit()


@pytest.mark.asyncio
async def test_all_routes_unauthenticated_fail_closed(db_session, monkeypatch) -> None:
    """Every non-public HTTP route in app.routes must reject unauthenticated requests with 401/403."""
    _lift_rate_limits(monkeypatch)
    routes = _iter_http_routes()
    route_set = set(routes)
    assert len(routes) >= 380, f"Unexpectedly few routes discovered: {len(routes)}"

    stale_allowlist = PUBLIC_ALLOWLIST - route_set
    assert not stale_allowlist, f"Stale PUBLIC_ALLOWLIST entries: {sorted(stale_allowlist)}"

    await db_session.execute(delete(LocalAuthFailure))
    await db_session.execute(delete(AuthThrottle))
    await db_session.commit()
    diag_before_id = int(
        await db_session.scalar(select(func.coalesce(func.max(SystemDiagnostic.id), 0))) or 0
    )

    failures: list[str] = []
    probed = 0
    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://127.0.0.1:8000",
        ) as client:
            for path, method in routes:
                if (path, method) in PUBLIC_ALLOWLIST:
                    continue
                if probed % 5 == 0:
                    await db_session.execute(delete(LocalAuthFailure))
                    await db_session.commit()
                probed += 1
                url = _fill_path_params(path)
                kwargs: dict[str, Any] = {}
                if method in ("POST", "PUT", "PATCH"):
                    kwargs["json"] = {}
                resp = await client.request(method, url, **kwargs)
                if resp.status_code not in (401, 403):
                    failures.append(f"{method:6} {path} -> HTTP {resp.status_code} ({resp.text[:140]})")
    finally:
        from app.ai.telemetry.diagnostics import _BACKGROUND_DIAG_TASKS

        loop = asyncio.get_running_loop()
        pending = [task for task in _BACKGROUND_DIAG_TASKS if task.get_loop() is loop]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await db_session.rollback()
        await db_session.execute(delete(SystemDiagnostic).where(SystemDiagnostic.id > diag_before_id))
        await db_session.execute(delete(LocalAuthFailure))
        await db_session.execute(delete(AuthThrottle))
        await db_session.commit()
    assert not failures, f"Unauthenticated gate failures ({len(failures)}):\n" + "\n".join(failures)


@pytest.mark.asyncio
async def test_dual_role_isolation_standard_and_developer_vs_owner(
    db_session, enrolled_default_owner, monkeypatch
) -> None:
    """Standard accounts get 403 on all privileged routes; non-owner developers get 403 on owner-only routes."""
    _lift_rate_limits(monkeypatch)
    await db_session.execute(delete(AuthThrottle))
    await db_session.commit()
    route_records = _iter_http_route_records()
    tag = uuid4().hex[:8]
    account_ids: list[int] = []
    workspace_ids: list[int] = []
    dev_token_ids: list[int] = []
    clients: list[httpx.AsyncClient] = []

    try:
        std_c, std_acc, std_ws, _std_slug, std_h = await _register_user(
            username=f"rbac_std_{tag}", account_tier="standard"
        )
        clients.append(std_c)
        account_ids.append(std_acc)
        workspace_ids.append(std_ws)

        owner_c = httpx.AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://127.0.0.1:8000",
        )
        clients.append(owner_c)
        owner_h = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": "personal"}
        await owner_c.post("/api/v1/settings/workspaces/personal", headers=owner_h)

        # Issue a developer token and register a real non-owner developer account
        tok_resp = await owner_c.post(
            "/api/v1/auth/developer-tokens", headers=owner_h, json={"note": f"rbac-{tag}", "days": 7}
        )
        assert tok_resp.status_code in (200, 201), tok_resp.text
        tok_data = tok_resp.json()
        if tok_data.get("id"):
            dev_token_ids.append(int(tok_data["id"]))

        dev_c, dev_acc, dev_ws, _dev_slug, dev_h = await _register_user(
            username=f"rbac_dev_{tag}", account_tier="developer", developer_token=tok_data["token"]
        )
        clients.append(dev_c)
        account_ids.append(dev_acc)
        workspace_ids.append(dev_ws)

        # 1. Sweep ALL privileged routes as `standard` -> MUST be 403
        #    Includes prefix-matched routes, shadow-review routes, and any route declaring
        #    `require_developer_workspace` or `require_local_owner` in its dependency graph.
        std_failures: list[str] = []
        priv_checked = 0
        checked_paths: set[tuple[str, str]] = set()
        for path, method, deps in route_records:
            if (path, method) in _STANDARD_ALLOWED_IN_PREFIX:
                continue
            is_priv = (
                any(path.startswith(p) or path == p for p in _PRIVILEGED_PREFIXES)
                or path in (
                    "/api/v1/knowledge/documents/{document_id}/diagnostics",
                    "/api/v1/exams/{exam_id}/shadow-review",
                    "/api/v1/exams/{exam_id}/shadow-reviews",
                )
                or bool(deps & {require_developer_workspace, require_local_owner})
            )
            if not is_priv:
                continue
            priv_checked += 1
            checked_paths.add((path, method))
            url = _fill_path_params(path)
            kwargs: dict[str, Any] = {"headers": std_h}
            if method in ("POST", "PUT", "PATCH"):
                kwargs["json"] = {}
            resp = await std_c.request(method, url, **kwargs)
            if resp.status_code != 403:
                std_failures.append(f"STANDARD {method:6} {path} -> HTTP {resp.status_code} ({resp.text[:140]})")

        assert priv_checked >= 62, f"Expected >= 62 privileged routes checked, got {priv_checked}"
        assert ("/api/v1/exams/{exam_id}/shadow-review", "POST") in checked_paths
        assert ("/api/v1/exams/{exam_id}/shadow-reviews", "GET") in checked_paths
        assert not std_failures, "Standard role escaped privileged gate:\n" + "\n".join(std_failures)

        # 2. Sweep ALL owner-only routes as non-owner `developer` -> MUST be 403
        owner_only_probes: list[tuple[str, str]] = [
            ("GET", "/api/v1/ops/metrics/summary"),
            ("GET", "/api/v1/ops/health"),
            ("GET", "/api/v1/ops/alerts"),
            ("GET", "/api/v1/ops/http-errors"),
            ("GET", "/api/v1/ops/diagnostics"),
            ("GET", "/api/v1/ops/diagnostics/analytics"),
            ("GET", "/api/v1/ops/rsi/overview"),
            ("GET", "/api/v1/ops/rsi/ledger"),
            ("GET", "/api/v1/ops/eval/overview"),
            ("GET", "/api/v1/ops/trajectories"),
            ("GET", "/api/v1/telemetry/summary"),
            ("GET", "/api/v1/auth/developer-tokens"),
            ("POST", "/api/v1/auth/developer-tokens"),
            ("GET", "/api/v1/settings/llm"),
            ("GET", "/api/v1/settings/llm-sharing"),
            ("GET", "/api/v1/settings/github"),
            ("PUT", "/api/v1/settings/rag"),
            ("POST", "/api/v1/settings/workspaces/personal"),
        ]
        dev_failures: list[str] = []
        for method, url in owner_only_probes:
            kwargs = {"headers": dev_h}
            if method in ("POST", "PUT"):
                kwargs["json"] = {}
            resp = await dev_c.request(method, url, **kwargs)
            if resp.status_code != 403:
                dev_failures.append(f"DEV {method:6} {url} -> HTTP {resp.status_code} ({resp.text[:140]})")
        assert not dev_failures, "Non-owner developer escaped owner-only gate:\n" + "\n".join(dev_failures)

        # Positive control: developer CAN access own observatory & /metrics
        assert (await dev_c.get("/api/v1/observatory", headers=dev_h)).status_code == 200
        assert (await dev_c.get("/metrics", headers=dev_h)).status_code == 200
    finally:
        for c in clients:
            await c.aclose()
        await _cleanup_tenants(
            db_session,
            account_ids=account_ids,
            workspace_ids=workspace_ids,
            dev_token_ids=dev_token_ids,
        )


@pytest.mark.asyncio
async def test_cross_workspace_idor_matrix_alice_vs_bob(
    db_session, enrolled_default_owner, monkeypatch
) -> None:
    """Bob (and non-owner developer) cannot read, spoof, or mutate ANY seeded Alice resource."""
    _lift_rate_limits(monkeypatch)
    await db_session.execute(delete(AuthThrottle))
    await db_session.commit()
    tag = uuid4().hex[:8]
    account_ids: list[int] = []
    workspace_ids: list[int] = []
    dev_token_ids: list[int] = []
    created_skill_ids: list[int] = []
    clients: list[httpx.AsyncClient] = []

    try:
        alice_c, alice_acc, alice_ws, alice_slug, alice_h = await _register_user(username=f"idor_alice_{tag}")
        bob_c, bob_acc, bob_ws, _bob_slug, bob_h = await _register_user(username=f"idor_bob_{tag}")
        owner_c = httpx.AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://127.0.0.1:8000",
        )
        clients.extend([alice_c, bob_c, owner_c])
        account_ids.extend([alice_acc, bob_acc])
        workspace_ids.extend([alice_ws, bob_ws])

        owner_h = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": "personal"}
        await owner_c.post("/api/v1/settings/workspaces/personal", headers=owner_h)
        tok_resp = await owner_c.post(
            "/api/v1/auth/developer-tokens", headers=owner_h, json={"note": f"idor-{tag}", "days": 7}
        )
        assert tok_resp.status_code in (200, 201), tok_resp.text
        tok_data = tok_resp.json()
        if tok_data.get("id"):
            dev_token_ids.append(int(tok_data["id"]))
        dev_c, dev_acc, dev_ws, _dev_slug, dev_h = await _register_user(
            username=f"idor_dev_{tag}", account_tier="developer", developer_token=tok_data["token"]
        )
        clients.append(dev_c)
        account_ids.append(dev_acc)
        workspace_ids.append(dev_ws)

        # ---- Seed Alice resources via HTTP endpoints ----
        r_sess = await alice_c.post("/api/v1/study/sessions", headers=alice_h, json={"title": "Alice Secret Session"})
        assert r_sess.status_code in (200, 201), r_sess.text
        alice_sess_id = int(r_sess.json()["id"])

        r_curr = await alice_c.post(
            "/api/v1/study/curriculum/import",
            headers=alice_h,
            json={
                "external_key": f"alice-lesson-{tag}",
                "title": "Alice Secret Lesson",
                "body_markdown": "# Secret\nAlice private curriculum content\n",
                "cards": [
                    {
                        "external_card_key": f"acard-{tag}",
                        "question": "Alice Q?",
                        "answer": "Alice A",
                        "knowledge_point": "KP",
                    }
                ],
            },
        )
        assert r_curr.status_code in (200, 201), r_curr.text
        alice_note_id = int(r_curr.json()["items"][0]["note_id"])
        alice_ver_id = int(r_curr.json()["items"][0]["version_id"])
        r_cards = await alice_c.get(f"/api/v1/study/cards?note_id={alice_note_id}", headers=alice_h)
        alice_card_id = int(r_cards.json()["items"][0]["id"])

        r_proj = await alice_c.post(
            "/api/v1/projects",
            headers=alice_h,
            json={"kind": "manual", "name": "Alice Secret Project", "description": "secret"},
        )
        assert r_proj.status_code in (200, 201), r_proj.text
        alice_proj_id = int(r_proj.json()["id"])

        r_pair = await alice_c.post("/api/v1/devices/pair/start", headers=alice_h, json={"byok_sync_consented": False})
        r_pc = await alice_c.post(
            "/api/v1/devices/pair/complete",
            json={
                "code": r_pair.json()["pairing_code"],
                "device_name": "Alice Mac",
                "client_type": "cli",
                "capabilities": ["repo_scan"],
            },
        )
        alice_dev_id = int(r_pc.json()["device_id"])

        r_dtask = await alice_c.post(
            "/api/v1/devices/tasks",
            headers=alice_h,
            json={"kind": "sandbox.verify_code", "params": {"language": "python", "code": "print(1)"}, "device_id": alice_dev_id},
        )
        assert r_dtask.status_code in (200, 201), r_dtask.text
        alice_dtask_id = str(r_dtask.json()["id"])

        r_mcp = await alice_c.post(
            "/api/v1/mcp/tokens", headers=alice_h, json={"scopes": ["mcp:read"], "label": "Alice MCP"}
        )
        assert r_mcp.status_code in (200, 201), r_mcp.text
        alice_mcp_tok_id = str(r_mcp.json()["id"])

        r_auth_doc = await alice_c.put(
            "/api/v1/authored/agent.md", headers=alice_h, json={"content": "# Alice Agent\nSecret notes"}
        )
        assert r_auth_doc.status_code in (200, 201, 202), r_auth_doc.text

        r_cap = await alice_c.post(
            "/api/v1/captures",
            headers=alice_h,
            json={"capture_id": f"cap_{tag}", "title": "Alice Cap", "text": "Alice private capture text"},
        )
        assert r_cap.status_code == 200, r_cap.text
        alice_cap_id = str(r_cap.json()["capture_id"])

        r_deb = await alice_c.post(
            "/api/v1/debrief/import",
            headers=alice_h,
            json={
                "entry_type": "transcript",
                "transcript": "Interviewer: Q1\nCandidate: Alice private answer",
                "company": "SecretCo",
            },
        )
        assert r_deb.status_code in (200, 201), r_deb.text
        alice_debrief_id = int(r_deb.json()["debrief_id"])

        r_pl = await alice_c.post(
            "/api/v1/podcasts/playlists", headers=alice_h, json={"name": "Alice Playlist", "episode_ids": []}
        )
        assert r_pl.status_code in (200, 201), r_pl.text
        alice_pl_id = int(r_pl.json()["id"])

        r_cfg = await alice_c.put("/api/v1/settings/llm-runtime", headers=alice_h, json={"thinking_mode": "auto"})
        assert r_cfg.status_code == 200, r_cfg.text
        alice_audit_id = int(r_cfg.json()["audit_id"])

        # ---- Seed additional Alice DB rows ----
        now = datetime.now(timezone.utc)
        sk = await db_session.scalar(select(Skill).limit(1))
        if sk is None:
            sk = Skill(key=f"agent_{tag}", name="Agent")
            db_session.add(sk)
            await db_session.flush()
            created_skill_ids.append(sk.id)

        msg = StudyMessage(
            session_id=alice_sess_id,
            request_id=f"req-{tag}",
            role="assistant",
            action="chat",
            content="Alice secret reply",
            status="completed",
            attempt=1,
        )
        db_session.add(msg)
        await db_session.flush()

        njob = StudyNoteJob(
            workspace_id=alice_ws,
            session_id=alice_sess_id,
            note_id=alice_note_id,
            request_id=f"nj-{tag}",
            status="FAILED",
            snapshot=[{"id": msg.id, "role": "assistant", "content": "hi"}],
        )
        db_session.add(njob)

        q = Question(
            workspace_id=alice_ws,
            short_code=f"ALICE-{tag}",
            title="Alice Private Question",
            qtype="open",
            topic="harness",
            skill_id=sk.id,
            difficulty=3,
            answer_html="secret",
            rubric={"rubric_version": "v1", "criteria": [{"criterion_id": "c1", "title": "T1", "max_score": 5}]},
        )
        db_session.add(q)
        await db_session.flush()

        imp = ImportSession(workspace_id=alice_ws, short_code=f"IMP-{tag}", status="REVIEW")
        db_session.add(imp)
        await db_session.flush()
        iitem = ImportItem(session_id=imp.id, title="Alice Draft Item", status="DRAFT", suggested_skill_key=sk.key)
        db_session.add(iitem)

        ctrace = CurationDecisionTrace(
            workspace_id=alice_ws,
            task_id=f"ct-{tag}",
            source_kind="text",
            ai_action="SKIP",
            confidence=0.5,
            rationale="test",
            raw_question_json={"title": "Alice trace"},
        )
        db_session.add(ctrace)

        exam = Exam(
            workspace_id=alice_ws,
            title="Alice Exam",
            kind="bank_exam",
            status="COMPLETED",
            duration_minutes=30,
            score=80.0,
        )
        db_session.add(exam)
        await db_session.flush()
        eq = ExamQuestion(
            exam_id=exam.id,
            question_id=q.id,
            order_no=1,
            frozen_snapshot={"title": q.title, "qtype": "open", "short_code": q.short_code, "rubric": q.rubric},
        )
        db_session.add(eq)
        await db_session.flush()
        db_session.add(ExamAnswer(exam_question_id=eq.id, text_answer="Alice answer", points=4.0, max_points=5.0, verdict="PARTIAL"))

        mem = MemoryItem(
            workspace_id=alice_ws,
            mtype="ProjectFact",
            content="Alice secret memory",
            tier="long_term",
            source="USER",
            status="ACTIVE",
        )
        db_session.add(mem)

        panal = ProjectAnalysis(
            workspace_id=alice_ws,
            project_id=alice_proj_id,
            request_key=f"pa-{tag}",
            focus="arch",
            status="SUCCESS",
            report_status="VALID",
            coverage_status="COMPLETE",
            report={"summary": "Alice secret report"},
        )
        db_session.add(panal)

        pcard = ProjectCard(
            workspace_id=alice_ws,
            project_id=alice_proj_id,
            card_id=f"card_{tag}",
            schema_version="project_card.v1",
            phase="fast",
            commit_sha="abc1234",
            repo_name="alice/repo",
            summary="Alice card",
            card_json={"summary": "secret"},
            coverage_json={},
            authorship_json={},
            redaction_report={},
        )
        db_session.add(pcard)

        ltask = LearningTask(
            workspace_id=alice_ws, skill_id=sk.id, title="Alice Learning Task", kind="drill", status="PENDING"
        )
        db_session.add(ltask)

        psrc = PodcastSource(
            workspace_id=alice_ws,
            question_id=q.id,
            question_code=q.short_code,
            title=q.title,
            topic="harness",
            source_type="USER_PRIVATE",
            answer="secret",
            version="v1",
            series=False,
            language="zh",
        )
        db_session.add(psrc)
        await db_session.flush()
        pep = PodcastEpisode(
            workspace_id=alice_ws,
            source_id=psrc.id,
            part=1,
            title="Alice Ep",
            script="Alice secret script",
            status="draft",
        )
        db_session.add(pep)

        kdoc = KnowledgeDocument(
            workspace_id=alice_ws,
            source_kind="uploaded_file",
            title="Alice Doc",
            file_name="alice.md",
            file_suffix=".md",
            file_size_bytes=100,
            raw_sha256=secrets.token_hex(32),
            status="READY",
            parsed_markdown="# Alice Secret Doc",
        )
        db_session.add(kdoc)

        jd = JdSource(
            workspace_id=alice_ws,
            title="Alice JD",
            company="SecretCo",
            source_type="paste",
            raw_text="Alice secret JD",
            status="RAW",
        )
        db_session.add(jd)

        tinv = ToolInvocation(
            workspace_id=alice_ws,
            session_id=alice_sess_id,
            tool_name="update_benchmark_targets",
            idempotency_key=f"ti-{tag}",
            status="PENDING",
            arguments_json={},
            summary_json={"title": "Alice HITL"},
        )
        db_session.add(tinv)

        bgtask = BackgroundTask(
            id=f"bg_{tag}", workspace_id=alice_ws, kind="live_exam", status="failed", title="Alice BG Task"
        )
        db_session.add(bgtask)

        trace = Trace(
            workspace_id=alice_ws,
            short_code=f"AT-{tag}",
            kind="study_chat",
            title="Alice Trace",
            status="SUCCESS",
            duration_ms=100,
            started_at=now,
        )
        db_session.add(trace)
        await db_session.commit()

        # Capture plain scalar IDs before expire_all() so snapshot queries never trigger sync lazy loads
        msg_id = int(msg.id)
        njob_id = int(njob.id)
        q_id = int(q.id)
        q_code = str(q.short_code)
        imp_id = int(imp.id)
        iitem_id = int(iitem.id)
        ctrace_id = int(ctrace.id)
        exam_id = int(exam.id)
        mem_id = int(mem.id)
        panal_id = int(panal.id)
        pcard_id = int(pcard.id)
        ltask_id = int(ltask.id)
        pep_id = int(pep.id)
        kdoc_id = int(kdoc.id)
        jd_id = int(jd.id)
        tinv_id = int(tinv.id)
        bgtask_id = str(bgtask.id)
        trace_id = int(trace.id)

        # Snapshot Alice state BEFORE Bob's attacks
        async def _alice_snapshot() -> dict[str, Any]:
            db_session.expire_all()
            return {
                "ws_name": (await db_session.get(Workspace, alice_ws)).name,
                "sess_title": (await db_session.get(StudySession, alice_sess_id)).title,
                "note_personal": (await db_session.get(StudyNote, alice_note_id)).personal_notes_md,
                "card_status": (await db_session.get(StudyCard, alice_card_id)).status,
                "q_title": (await db_session.get(Question, q_id)).title,
                "mem_content": (await db_session.get(MemoryItem, mem_id)).content,
                "mem_status": (await db_session.get(MemoryItem, mem_id)).status,
                "proj_exists": (await db_session.get(Project, alice_proj_id)) is not None,
                "kdoc_exists": (await db_session.get(KnowledgeDocument, kdoc_id)) is not None,
                "jd_state": (await db_session.get(JdSource, jd_id)).status,
                "tinv_status": (await db_session.get(ToolInvocation, tinv_id)).status,
                "bgtask_exists": (await db_session.get(BackgroundTask, bgtask_id)) is not None,
                "pep_exists": (await db_session.get(PodcastEpisode, pep_id)) is not None,
                "exam_count": await db_session.scalar(select(func.count(Exam.id)).where(Exam.workspace_id == alice_ws)),
            }

        before_snap = await _alice_snapshot()

        # ---- Execute 80+ path/header IDOR attacks ----
        spoof_h = {"X-Workspace": alice_slug, "Origin": "http://127.0.0.1:8000"}
        idor_probes: list[tuple[httpx.AsyncClient, str, str, dict[str, str], dict[str, Any] | None]] = [
            # X-Workspace header spoofing & direct workspace mutations
            (bob_c, "GET", "/api/v1/dashboard", spoof_h, None),
            (bob_c, "GET", "/api/v1/study/sessions", spoof_h, None),
            (bob_c, "PATCH", f"/api/v1/settings/workspaces/{alice_ws}", bob_h, {"name": "Hacked"}),
            (bob_c, "DELETE", f"/api/v1/settings/workspaces/{alice_ws}", bob_h, {}),
            # Study sessions / messages / notes / cards / note-jobs
            (bob_c, "GET", f"/api/v1/study/sessions/{alice_sess_id}", bob_h, None),
            (bob_c, "PATCH", f"/api/v1/study/sessions/{alice_sess_id}", bob_h, {"title": "Hacked"}),
            (bob_c, "DELETE", f"/api/v1/study/sessions/{alice_sess_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/study/sessions/{alice_sess_id}/messages/{msg_id}/interrupt", bob_h, {}),
            (bob_c, "POST", f"/api/v1/study/sessions/{alice_sess_id}/messages/{msg_id}/feedback", bob_h, {"rating": "down"}),
            (bob_c, "DELETE", f"/api/v1/study/sessions/{alice_sess_id}/messages/{msg_id}/feedback", bob_h, None),
            (bob_c, "GET", f"/api/v1/study/sessions/{alice_sess_id}/messages/{msg_id}/stream", bob_h, None),
            (bob_c, "GET", f"/api/v1/study/sessions/{alice_sess_id}/note-jobs", bob_h, None),
            (bob_c, "GET", f"/api/v1/study/note-jobs/{njob_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/study/note-jobs/{njob_id}/retry", bob_h, {}),
            (bob_c, "GET", f"/api/v1/study/notes/{alice_note_id}", bob_h, None),
            (bob_c, "GET", f"/api/v1/study/notes/{alice_note_id}/versions/{alice_ver_id}", bob_h, None),
            (bob_c, "PATCH", f"/api/v1/study/notes/{alice_note_id}/personal-notes", bob_h, {"personal_notes_md": "hacked"}),
            (bob_c, "POST", f"/api/v1/study/cards/{alice_card_id}/reveal", bob_h, {}),
            (bob_c, "PATCH", f"/api/v1/study/cards/{alice_card_id}", bob_h, {"status": "SKIPPED"}),
            (bob_c, "DELETE", f"/api/v1/study/cards/{alice_card_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/study/cards/{alice_card_id}/review", bob_h, {"rating": "good", "request_id": f"r-{tag}"}),
            (bob_c, "POST", f"/api/v1/study/sessions/{alice_sess_id}/mastery-gate/start", bob_h, {"note_id": alice_note_id}),
            # Bank / imports / curation / retest-mappings
            (bob_c, "GET", f"/api/v1/bank/{q_code}", bob_h, None),
            (bob_c, "PATCH", f"/api/v1/bank/questions/{q_code}", bob_h, {"title": "Hacked"}),
            (bob_c, "POST", f"/api/v1/bank/questions/{q_code}/answer", bob_h, {}),
            (bob_c, "POST", f"/api/v1/bank/questions/{q_code}/merge", bob_h, {"target_short_code": q_code}),
            (bob_c, "GET", f"/api/v1/bank/imports/{imp_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/bank/imports/{imp_id}/items/{iitem_id}/reject", bob_h, {}),
            (bob_c, "POST", f"/api/v1/bank/curation/{ctrace_id}/feedback", bob_h, {"action": "dismiss"}),
            (bob_c, "GET", f"/api/v1/retest-mappings/{q_id}", bob_h, None),
            # Exams & reports
            (bob_c, "GET", f"/api/v1/exams/{exam_id}", bob_h, None),
            (bob_c, "GET", f"/api/v1/exams/{exam_id}/report", bob_h, None),
            (bob_c, "GET", f"/api/v1/exams/{exam_id}/shadow-reviews", bob_h, None),
            (bob_c, "POST", f"/api/v1/exams/{exam_id}/submit", bob_h, {}),
            (bob_c, "POST", f"/api/v1/exams/{exam_id}/rescore", bob_h, {}),
            # Memory
            (bob_c, "POST", f"/api/v1/memory/{mem_id}/dismiss", bob_h, {}),
            (bob_c, "DELETE", f"/api/v1/memory/{mem_id}", bob_h, None),
            (bob_c, "PATCH", f"/api/v1/memory/{mem_id}", bob_h, {"content": "hacked"}),
            # Projects / analyses / cards / dossier
            (bob_c, "GET", f"/api/v1/projects/{alice_proj_id}", bob_h, None),
            (bob_c, "PATCH", f"/api/v1/projects/{alice_proj_id}/profile", bob_h, {"profile": {"role": "hacker"}}),
            (bob_c, "DELETE", f"/api/v1/projects/{alice_proj_id}", bob_h, None),
            (bob_c, "GET", f"/api/v1/projects/{alice_proj_id}/scans", bob_h, None),
            (bob_c, "GET", f"/api/v1/projects/{alice_proj_id}/findings", bob_h, None),
            (bob_c, "GET", f"/api/v1/projects/{alice_proj_id}/dossier", bob_h, None),
            (bob_c, "GET", f"/api/v1/projects/{alice_proj_id}/report", bob_h, None),
            (bob_c, "GET", f"/api/v1/projects/{alice_proj_id}/analyses", bob_h, None),
            (bob_c, "GET", f"/api/v1/projects/{alice_proj_id}/analyses/{panal_id}", bob_h, None),
            (bob_c, "GET", f"/api/v1/analysis-runs/{panal_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/analysis-runs/{panal_id}/cancel", bob_h, {}),
            (bob_c, "GET", f"/api/v1/project-cards/{pcard_id}", bob_h, None),
            # Learning tasks
            (bob_c, "GET", f"/api/v1/learning/tasks/{ltask_id}/content", bob_h, None),
            (bob_c, "GET", f"/api/v1/learning/tasks/{ltask_id}/path", bob_h, None),
            # Podcasts
            (bob_c, "GET", f"/api/v1/podcasts/episodes/{pep_id}/script", bob_h, None),
            (bob_c, "GET", f"/api/v1/podcasts/episodes/{pep_id}/audio", bob_h, None),
            (bob_c, "PATCH", f"/api/v1/podcasts/episodes/{pep_id}", bob_h, {"familiarity": "familiar"}),
            (bob_c, "DELETE", f"/api/v1/podcasts/episodes/{pep_id}", bob_h, None),
            (bob_c, "PATCH", f"/api/v1/podcasts/playlists/{alice_pl_id}", bob_h, {"name": "hacked"}),
            (bob_c, "DELETE", f"/api/v1/podcasts/playlists/{alice_pl_id}", bob_h, None),
            # Knowledge documents
            (bob_c, "GET", f"/api/v1/knowledge/documents/{kdoc_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/knowledge/documents/{kdoc_id}/retry", bob_h, {}),
            (bob_c, "DELETE", f"/api/v1/knowledge/documents/{kdoc_id}", bob_h, None),
            # Benchmark JDs
            (bob_c, "PATCH", f"/api/v1/benchmark/jds/{jd_id}", bob_h, {"collection_state": "ARCHIVED"}),
            # Tool invocations / tasks / config-actions
            (bob_c, "POST", f"/api/v1/tool-invocations/{tinv_id}/approve", bob_h, {}),
            (bob_c, "POST", f"/api/v1/tool-invocations/{tinv_id}/reject", bob_h, {}),
            (bob_c, "GET", f"/api/v1/tasks/{bgtask_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/tasks/{bgtask_id}/cancel", bob_h, {}),
            (bob_c, "DELETE", f"/api/v1/tasks/{bgtask_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/config-actions/audit/{alice_audit_id}/undo", bob_h, {}),
            # Devices / tasks / plugins / MCP / captures / debrief / authored
            (bob_c, "POST", f"/api/v1/devices/{alice_dev_id}/revoke", bob_h, {}),
            (bob_c, "PATCH", f"/api/v1/devices/{alice_dev_id}/byok-consent", bob_h, {"consented": True}),
            (bob_c, "GET", f"/api/v1/devices/{alice_dev_id}/plugins", bob_h, None),
            (bob_c, "PATCH", f"/api/v1/devices/{alice_dev_id}/plugins/p1", bob_h, {"enabled": False}),
            (bob_c, "GET", f"/api/v1/devices/tasks/{alice_dtask_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/devices/tasks/{alice_dtask_id}/cancel", bob_h, {}),
            (bob_c, "POST", f"/api/v1/mcp/tokens/{alice_mcp_tok_id}/revoke", bob_h, {}),
            (bob_c, "GET", f"/api/v1/captures/{alice_cap_id}", bob_h, None),
            (bob_c, "GET", f"/api/v1/debrief/{alice_debrief_id}", bob_h, None),
            (bob_c, "POST", f"/api/v1/debrief/{alice_debrief_id}/swap-speakers", bob_h, {}),
            (bob_c, "POST", f"/api/v1/debrief/{alice_debrief_id}/commit", bob_h, {"selected_item_ids": []}),
            (bob_c, "GET", "/api/v1/authored/agent.md", bob_h, None),
            # Cross-workspace body-param IDOR checks
            (bob_c, "POST", "/api/v1/devices/tasks", bob_h, {"kind": "sandbox.verify_code", "device_id": alice_dev_id, "params": {"code": "1"}}),
            # Developer cross-workspace observatory & knowledge diagnostics IDOR
            (dev_c, "GET", f"/api/v1/observatory/traces/{trace_id}", dev_h, None),
            (dev_c, "GET", f"/api/v1/observatory/traces/{trace_id}/otlp", dev_h, None),
            (dev_c, "GET", f"/api/v1/knowledge/documents/{kdoc_id}/diagnostics", dev_h, None),
        ]

        idor_failures: list[str] = []
        for client_obj, method, url, hdrs, body in idor_probes:
            kwargs: dict[str, Any] = {"headers": hdrs}
            if body is not None:
                kwargs["json"] = body
            resp = await client_obj.request(method, url, **kwargs)
            if resp.status_code not in (403, 404):
                idor_failures.append(f"{method:6} {url} -> HTTP {resp.status_code} ({resp.text[:140]})")
        assert not idor_failures, f"Cross-workspace IDOR failures ({len(idor_failures)}):\n" + "\n".join(idor_failures)

        # RPC envelope must fail closed when Bob targets Alice's device_id
        r_bob_rpc = await bob_c.post(
            "/api/v1/devices/rpc",
            headers=bob_h,
            json={"device_id": alice_dev_id, "method": "sandbox_run", "params": {}},
        )
        assert r_bob_rpc.status_code in (200, 403, 404)
        if r_bob_rpc.status_code == 200:
            rpc_body = r_bob_rpc.json()
            assert rpc_body.get("ok") is False
            assert rpc_body.get("error_code") in ("DEVICE_OFFLINE", "SOURCE_ANALYSIS_LOCAL_ONLY")

        # Query-param scoped listings must leak ZERO Alice items to Bob
        r_bob_cards = await bob_c.get(f"/api/v1/study/cards?note_id={alice_note_id}", headers=bob_h)
        assert r_bob_cards.status_code == 200 and r_bob_cards.json().get("items") == []
        r_bob_pcards = await bob_c.get(f"/api/v1/project-cards?project_id={alice_proj_id}", headers=bob_h)
        assert r_bob_pcards.status_code == 200 and r_bob_pcards.json().get("items") == []
        r_bob_bank = await bob_c.get("/api/v1/bank?scope=mine", headers=bob_h)
        assert r_bob_bank.status_code == 200
        assert all(it.get("short_code") != q_code for it in r_bob_bank.json().get("items", []))

        # Verify ZERO Alice rows were mutated or deleted
        after_snap = await _alice_snapshot()
        assert after_snap == before_snap, f"Alice data mutated during Bob IDOR suite: {before_snap} -> {after_snap}"
    finally:
        for c in clients:
            await c.aclose()
        await _cleanup_tenants(
            db_session,
            account_ids=account_ids,
            workspace_ids=workspace_ids,
            dev_token_ids=dev_token_ids,
            skill_ids=created_skill_ids,
        )


@pytest.mark.asyncio
async def test_career_track_isolation_management_consulting(db_session, monkeypatch) -> None:
    """management-consulting workspaces must receive 403 on all engineering-only code/repo/sandbox routes."""
    _lift_rate_limits(monkeypatch)
    await db_session.execute(delete(AuthThrottle))
    await db_session.commit()
    tag = uuid4().hex[:8]
    account_ids: list[int] = []
    workspace_ids: list[int] = []
    mc_c: httpx.AsyncClient | None = None

    try:
        mc_c, mc_acc, mc_ws, _mc_slug, mc_h = await _register_user(
            username=f"track_mc_{tag}", pack_id="management-consulting"
        )
        account_ids.append(mc_acc)
        workspace_ids.append(mc_ws)

        r_sess = await mc_c.post("/api/v1/study/sessions", headers=mc_h, json={"title": "MC Case Prep"})
        assert r_sess.status_code in (200, 201), r_sess.text
        mc_sess_id = int(r_sess.json()["id"])

        engineering_only_probes: list[tuple[str, str, dict[str, Any] | None]] = [
            ("POST", "/api/v1/projects", {"kind": "github", "repo_url": "https://github.com/org/repo", "name": "r"}),
            ("POST", "/api/v1/projects/scan-url", {"url": "https://github.com/org/repo"}),
            ("GET", "/api/v1/projects/github-repos", None),
            ("POST", "/api/v1/project-cards/import", {"schema_version": "project_card.v1"}),
            ("GET", "/api/v1/project-cards", None),
            ("GET", "/api/v1/project-cards/1", None),
            ("GET", "/api/v1/project-autopilot/settings", None),
            ("PUT", "/api/v1/project-autopilot/settings", {"enabled": False}),
            ("GET", "/api/v1/devices/source-policy", None),
            ("PATCH", "/api/v1/devices/source-policy", {"allow_cloud_source_transfer": True}),
            ("POST", "/api/v1/devices/rpc", {"method": "list_tree", "params": {}}),
            ("POST", "/api/v1/devices/rpc", {"method": "sandbox_run", "params": {}}),
            ("POST", "/api/v1/devices/tasks", {"kind": "project.scan", "params": {"repo": "x"}}),
            ("POST", "/api/v1/devices/tasks", {"kind": "sandbox.verify_code", "params": {"code": "1"}}),
            ("POST", "/api/v1/sandbox/verify", {"purpose": "snippet_verify", "code": "print(1)"}),
            ("GET", "/api/v1/sandbox/status", None),
            ("POST", "/api/v1/exams", {"kind": "diagnosis", "question_count": 1, "practical_format": "code"}),
            ("GET", "/api/v1/settings/workspace-github", None),
            ("PUT", "/api/v1/settings/workspace-github", {"token": "ghp_1234567890abcdef"}),
            ("DELETE", "/api/v1/settings/workspace-github", None),
            ("GET", "/api/v1/settings/gitcode", None),
            (
                "POST",
                f"/api/v1/study/sessions/{mc_sess_id}/authorized-folder",
                {"folder_name": "repo", "files": [{"path": "a.py", "content": "x = 1"}]},
            ),
            ("DELETE", f"/api/v1/study/sessions/{mc_sess_id}/authorized-folder", None),
            (
                "POST",
                f"/api/v1/study/sessions/{mc_sess_id}/messages",
                {
                    "request_id": f"mc-req-{tag}",
                    "content": "Review my local folder",
                    "authorized_folder": {"folder_name": "repo", "files": [{"path": "a.py", "content": "x = 1"}]},
                },
            ),
        ]

        leaks: list[str] = []
        for method, url, body in engineering_only_probes:
            kwargs: dict[str, Any] = {"headers": mc_h}
            if body is not None:
                kwargs["json"] = body
            resp = await mc_c.request(method, url, **kwargs)
            if resp.status_code != 403:
                leaks.append(f"{method:6} {url} -> HTTP {resp.status_code} ({resp.text[:140]})")

        assert not leaks, "Management-consulting accessed engineering-only routes:\n" + "\n".join(leaks)

        # Positive controls: consulting retains manual case projects & non-code device listing
        r_manual = await mc_c.post(
            "/api/v1/projects", headers=mc_h, json={"kind": "manual", "name": "Market Entry Case", "description": "Case"}
        )
        assert r_manual.status_code in (200, 201), r_manual.text
        assert (await mc_c.get("/api/v1/devices", headers=mc_h)).status_code == 200
    finally:
        if mc_c is not None:
            await mc_c.aclose()
        await _cleanup_tenants(db_session, account_ids=account_ids, workspace_ids=workspace_ids)
