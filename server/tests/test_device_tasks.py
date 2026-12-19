"""TDD tests for Wave 3 Track W3-C: 9-kind Device Task Mailbox, pairing, BYOK sync, fencing, and offline degradation."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from app.ai.harness.contracts import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine
from app.config import get_settings
from app.models import ProjectCard, StudyMessage, StudySession
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select


def _auth_headers(ws_slug: str) -> dict[str, str]:
    return {"X-Workspace": ws_slug, "X-Api-Token": get_settings().api_token}


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


@pytest_asyncio.fixture(autouse=True)
async def _isolated_db_and_hook(monkeypatch):
    from app import db, main
    from app.domains.devices.service import lookup_workspace_devices
    from app.platform.runtime.capabilities import set_device_lookup_hook
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(main, "engine", engine)
    set_device_lookup_hook(lookup_workspace_devices)
    try:
        yield
    finally:
        await engine.dispose()


def test_nine_task_kinds_and_strict_param_validation() -> None:
    from app.domains.devices.task_kinds import DEVICE_TASK_KINDS, DeviceTaskKind, validate_task_params
    from pydantic import ValidationError

    assert len(DEVICE_TASK_KINDS) == 9
    expected = {
        "project.scan",
        "project.refresh_card",
        "project.deep_dive",
        "project.git_digest",
        "sandbox.verify_code",
        "sandbox.run_repo_tests",
        "profile.pull",
        "source.import_url",
        "knowledge.search",
    }
    assert {k.value for k in DeviceTaskKind} == expected

    # Valid params pass across all 9 kinds
    assert validate_task_params("project.scan", {"repo": "my-repo"})["repo"] == "my-repo"
    assert validate_task_params("project.refresh_card", {"repo": "my-repo", "phase": "deep"})["phase"] == "deep"
    assert validate_task_params("project.deep_dive", {"repo": "my-repo", "question": "trace retry"})["repo"] == "my-repo"
    assert validate_task_params("project.git_digest", {"repo": "my-repo"})["repo"] == "my-repo"
    assert validate_task_params("sandbox.verify_code", {"code": "print(1)", "language": "python"})["language"] == "python"
    assert validate_task_params("sandbox.run_repo_tests", {"repo": "my-repo", "command_key": "unit"})["command_key"] == "unit"
    assert validate_task_params("profile.pull", {"paths": ["agent.md"]})["paths"] == ["agent.md"]
    assert validate_task_params("source.import_url", {"url": "https://github.com/org/repo"})["url"].startswith("https://")
    assert validate_task_params("knowledge.search", {"query": "retriever", "repo": "my-repo"})["query"] == "retriever"

    # Reject unknown kind, traversal, extra arbitrary fields, file:// / ext:: URLs, arbitrary argv
    with pytest.raises((ValueError, ValidationError)):
        validate_task_params("shell.exec", {"cmd": "rm -rf /"})
    with pytest.raises((ValueError, ValidationError)):
        validate_task_params("project.scan", {"repo": "../etc/passwd"})
    with pytest.raises((ValueError, ValidationError)):
        validate_task_params("sandbox.run_repo_tests", {"repo": "my-repo", "command_key": "unit", "argv": ["sh", "-c", "id"]})
    with pytest.raises((ValueError, ValidationError)):
        validate_task_params("source.import_url", {"url": "file:///etc/passwd"})
    with pytest.raises((ValueError, ValidationError)):
        validate_task_params("source.import_url", {"url": "ext::sh -c id"})


@pytest.mark.asyncio
async def test_pairing_scopes_card_import_revocation_and_byok_handoff(
    db_session, test_workspace, enrolled_default_owner, secrets_key
) -> None:
    from app.ai.llm.model_registry import save_llm_registry
    from app.main import app

    # Seed workspace BYOK key (Plan C source)
    await save_llm_registry(
        {
            "version": 2,
            "default_model_id": "deepseek::deepseek-chat",
            "fast_model_id": "deepseek::deepseek-chat",
            "providers": [
                {
                    "id": "deepseek",
                    "provider": "deepseek",
                    "name": "DeepSeek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-byok-workspace-test-secret-123456",
                    "models": [{"id": "deepseek::deepseek-chat", "model": "deepseek-chat", "enabled": True}],
                }
            ],
        },
        workspace_id=test_workspace.id,
        session=db_session,
        commit=True,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        # 1. Start pairing WITH byok_sync_consented=True -> 6-digit code
        r_start = await client.post("/api/v1/devices/pair/start", json={"byok_sync_consented": True})
        assert r_start.status_code == 200, r_start.text
        pair_data = r_start.json()
        code = pair_data["pairing_code"]
        assert len(code) == 6 and code.isdigit()

        # 2. Complete pairing (unauthenticated user session, uses 6-digit pairing code)
        r_comp = await client.post(
            "/api/v1/devices/pair/complete",
            json={
                "code": code,
                "device_name": "MacBook-Pro",
                "capabilities": ["codekit", "docker", "git", "rg"],
                "repos": [{"alias": "rag-demo", "repo_url": "https://github.com/acme/rag-demo"}],
            },
        )
        assert r_comp.status_code == 200, r_comp.text
        dev_info = r_comp.json()
        dev_token = dev_info["device_token"]
        dev_id = dev_info["device_id"]
        assert dev_token.startswith("ib_dev_")
        assert set(dev_info["scopes"]) >= {"tasks:pull", "tasks:report", "cards:write", "profile:write", "byok:read"}

        # Issuing a credential is not a live WSS connection.
        listing = (await client.get("/api/v1/devices")).json()
        paired = next(item for item in listing["items"] if item["id"] == dev_id)
        assert not paired["online"] and paired["transport"] == "offline" and paired["rtt_ms"] is None
        assert listing["online_count"] == 0

        # Reusing consumed 6-digit code must fail
        r_reuse = await client.post(
            "/api/v1/devices/pair/complete",
            json={"code": code, "device_name": "EvilBox", "capabilities": []},
        )
        assert r_reuse.status_code in {400, 403, 404, 410}

        # 3. Cloud BYOK push (Plan C) is deprecated/disabled — keys stay strictly local
        dev_headers = {"Authorization": f"Bearer {dev_token}"}
        r_byok = await client.get("/api/v1/devices/byok", headers=dev_headers)
        assert r_byok.status_code == 200, r_byok.text
        byok_body = r_byok.json()
        assert byok_body["sync_enabled"] is False
        assert byok_body["deprecated"] is True
        assert byok_body["providers"] == []
        assert "sk-byok-workspace-test-secret-123456" not in r_byok.text

        # 4. Device token can push ProjectCard v1 via `cards:write` scope
        card_payload = {
            "card_id": "card-w3c-01",
            "schema_version": "project-card.v1",
            "phase": "fast",
            "generated_at": "2026-12-10T12:00:00Z",
            "repo": {"name": "rag-demo", "commit_sha": "c" * 40, "branch": "main", "languages": ["python"], "file_count": 3, "symbol_count": 5},
            "summary": "Device pushed fast card.",
            "modules": [],
            "decisions": [],
            "weak_points": [],
            "coverage": {"dimensions": [], "score": 0.5, "gaps": []},
            "answerability": {"question_count": 1, "answerable_count": 1, "rate": 1.0, "target_rate": 0.9, "passed": True, "gaps": []},
            "authorship": {"available": False, "total_commits": 0, "matching_commits": 0, "commit_share": 0.0, "primary_paths": [], "contributors": [], "provenance": "repository_observation"},
            "risks": [],
            "redaction_report": {"secrets_redacted_count": 0, "patterns_matched": [], "excerpts_included": False, "max_excerpt_lines": 0, "byte_size": 512},
            "provenance": "repository_observation",
        }
        r_card = await client.post("/api/v1/project-cards/import", headers=dev_headers, json=card_payload)
        assert r_card.status_code == 200, r_card.text
        imported_card = await db_session.scalar(select(ProjectCard).where(ProjectCard.card_id == "card-w3c-01"))
        assert imported_card is not None and imported_card.device_id == dev_id

        # 5. Revoke device -> immediately invalidates token & clears BYOK consent
        r_rev = await client.post(f"/api/v1/devices/{dev_id}/revoke")
        assert r_rev.status_code == 200, r_rev.text
        assert r_rev.json()["revoked_at"] is not None
        assert r_rev.json()["byok_sync_consented"] is False

        r_byok_after = await client.get("/api/v1/devices/byok", headers=dev_headers)
        assert r_byok_after.status_code == 403
        r_poll_after = await client.get("/api/v1/devices/tasks/next?wait=0", headers=dev_headers)
        assert r_poll_after.status_code == 403
        r_card_after = await client.post("/api/v1/project-cards/import", headers=dev_headers, json=card_payload)
        assert r_card_after.status_code == 403

        # 6. Pairing without BYOK consent must NOT grant `byok:read`
        r_start_no = await client.post("/api/v1/devices/pair/start", json={"byok_sync_consented": False})
        code_no = r_start_no.json()["pairing_code"]
        r_comp_no = await client.post(
            "/api/v1/devices/pair/complete",
            json={"code": code_no, "device_name": "Linux-Box", "capabilities": ["codekit"]},
        )
        assert r_comp_no.status_code == 200
        tok_no = r_comp_no.json()["device_token"]
        assert "byok:read" not in r_comp_no.json()["scopes"]
        r_byok_denied = await client.get("/api/v1/devices/byok", headers={"Authorization": f"Bearer {tok_no}"})
        assert r_byok_denied.status_code == 403


@pytest.mark.asyncio
async def test_mailbox_lease_fencing_ttl_expiry_secret_scrub_and_multi_device_routing(
    db_session, test_workspace, enrolled_default_owner, monkeypatch
) -> None:
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    from app.domains.devices.service import expire_stale_tasks
    from app.main import app
    from app.models.device import DeviceTask

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        # Pair Device A (repo-a) and Device B (repo-b)
        c_a = (await client.post("/api/v1/devices/pair/start", json={})).json()["pairing_code"]
        dev_a = (
            await client.post(
                "/api/v1/devices/pair/complete",
                json={"code": c_a, "device_name": "DevA", "capabilities": ["codekit", "source_disclosure_v1"], "repos": [{"alias": "repo-a"}]},
            )
        ).json()
        c_b = (await client.post("/api/v1/devices/pair/start", json={})).json()["pairing_code"]
        dev_b = (
            await client.post(
                "/api/v1/devices/pair/complete",
                json={"code": c_b, "device_name": "DevB", "capabilities": ["codekit", "source_disclosure_v1"], "repos": [{"alias": "repo-b"}]},
            )
        ).json()

        hdr_a = {"Authorization": f"Bearer {dev_a['device_token']}"}
        hdr_b = {"Authorization": f"Bearer {dev_b['device_token']}"}

        # Multi-device routing: task for repo-b MUST route to DevB, so DevA polling gets None
        r_enq = await client.post(
            "/api/v1/devices/tasks",
            json={"kind": "project.git_digest", "params": {"repo": "repo-b"}},
        )
        assert r_enq.status_code == 200, r_enq.text
        task_b = r_enq.json()
        assert task_b["device_id"] == dev_b["device_id"]

        r_poll_a = await client.get("/api/v1/devices/tasks/next?wait=0", headers=hdr_a)
        assert r_poll_a.status_code == 200 and r_poll_a.json()["task"] is None

        r_poll_b = await client.get("/api/v1/devices/tasks/next?wait=0", headers=hdr_b)
        assert r_poll_b.status_code == 200
        claimed = r_poll_b.json()["task"]
        assert claimed is not None and claimed["id"] == task_b["id"]
        assert claimed["fencing_token"] == 1
        assert claimed["attempt"] == 1
        lease_tok_1 = claimed["lease_token"]

        # Progress heartbeat (awaiting_user_auth with device flow code)
        r_prog = await client.post(
            f"/api/v1/devices/tasks/{claimed['id']}/progress",
            headers=hdr_b,
            json={
                "lease_token": lease_tok_1,
                "fencing_token": 1,
                "status": "awaiting_user_auth",
                "progress": {"verification_uri": "https://github.com/login/device", "user_code": "ABCD-1234"},
            },
        )
        assert r_prog.status_code == 200, r_prog.text
        assert r_prog.json()["status"] == "awaiting_user_auth"

        # Simulate expired 10m lease -> reclaimed with incremented fencing_token=2 & attempt=2
        row_b = await db_session.get(DeviceTask, claimed["id"])
        assert row_b is not None
        row_b.lease_until = datetime.now(timezone.utc) - timedelta(seconds=10)
        await db_session.commit()

        r_reclaim = await client.get("/api/v1/devices/tasks/next?wait=0", headers=hdr_b)
        claimed2 = r_reclaim.json()["task"]
        assert claimed2 is not None and claimed2["fencing_token"] == 2 and claimed2["attempt"] == 2
        lease_tok_2 = claimed2["lease_token"]

        # Old fencing_token=1 MUST fail with 409 conflict
        r_stale = await client.post(
            f"/api/v1/devices/tasks/{claimed['id']}/complete",
            headers=hdr_b,
            json={"lease_token": lease_tok_1, "fencing_token": 1, "result": {"latest_sha": "abc", "summary": "ok"}},
        )
        assert r_stale.status_code == 409

        # Valid complete MUST scrub accidental raw secrets via scrub_chat_secrets
        leaked_secret = "sk-proj-testsecretkey1234567890abcdef"
        r_done = await client.post(
            f"/api/v1/devices/tasks/{claimed['id']}/complete",
            headers=hdr_b,
            json={
                "lease_token": lease_tok_2,
                "fencing_token": 2,
                "result": {"latest_sha": "abc123", "summary": f"Changed auth using {leaked_secret}"},
            },
        )
        assert r_done.status_code == 200, r_done.text
        done_body = r_done.json()
        assert done_body["status"] == "done"
        assert leaked_secret not in json.dumps(done_body)
        assert "[REDACTED_SECRET:" in json.dumps(done_body["result"])

        # 24h TTL expiration sweep marks queued tasks past expires_at as expired
        r_enq_ttl = await client.post(
            "/api/v1/devices/tasks",
            json={"kind": "project.scan", "params": {"repo": "repo-a"}},
        )
        ttl_id = r_enq_ttl.json()["id"]
        ttl_row = await db_session.get(DeviceTask, ttl_id)
        assert ttl_row is not None
        ttl_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        await db_session.commit()

        await expire_stale_tasks(db_session)
        await db_session.commit()
        await db_session.refresh(ttl_row)
        assert ttl_row.status == "expired"


@pytest.mark.asyncio
async def test_devices_plugin_policy_engine_and_authored_sync(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    from app.entrypoints import capability_plugins
    from app.main import app

    reg = capability_plugins.bootstrap_all_plugins(reset=True)
    res_kind = reg.resources.get("device_task")
    assert res_kind is not None
    assert "create" in res_kind.ops and "cancel" in res_kind.ops

    engine = PolicyEngine()
    web_p = PolicyPrincipal(channel="web", is_owner=False, is_demo=False)
    cli_p = PolicyPrincipal(channel="cli", is_owner=False, is_demo=False)
    demo_p = PolicyPrincipal(channel="web", is_owner=False, is_demo=True)
    rt = RuntimeCapabilities(paired_devices=("1",), online_devices=("1",), device_capabilities=frozenset({"codekit", "docker"}))

    # Demo workspace blocked
    d_demo = engine.decide(demo_p, rt, None, (res_kind, res_kind.ops["create"]), {"kind": "project.scan", "params": {"repo": "a"}})
    assert d_demo.kind == "deny" and d_demo.reason_code == "DEMO_READ_ONLY"

    # sandbox.run_repo_tests / profile.pull are T2 -> HITL on web, non-approvable on non-web
    if not reg.packs.all():
        reg.packs.load_default_packs()
    ai_pack = reg.packs.get("ai-engineering")
    mc_pack = reg.packs.get("management-consulting")
    assert ai_pack is not None and mc_pack is not None
    d_t2_cli = engine.decide(cli_p, rt, ai_pack, (res_kind, res_kind.ops["create"]), {"kind": "sandbox.run_repo_tests", "params": {"repo": "a", "command_key": "unit"}})
    assert d_t2_cli.kind == "hitl" and d_t2_cli.risk_tier == "T2" and d_t2_cli.can_approve is False
    d_t2_mc = engine.decide(web_p, rt, mc_pack, (res_kind, res_kind.ops["create"]), {"kind": "sandbox.run_repo_tests", "params": {"repo": "a", "command_key": "unit"}})
    assert d_t2_mc.kind == "deny" and d_t2_mc.reason_code == "PACK_FORBIDDEN"
    d_t2_web = engine.decide(web_p, rt, None, (res_kind, res_kind.ops["create"]), {"kind": "profile.pull", "params": {}})
    assert d_t2_web.kind == "hitl" and d_t2_web.can_approve is True

    # Authored sync API (/api/v1/authored) w/ profile:write device token -> PolicyEngine T2 pending_approval + Web cookie HITL
    from datetime import datetime, timedelta, timezone

    from app.models.auth import AuthSession
    from app.platform.auth.security import SESSION_COOKIE_PLAIN, auth_digest

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        code = (await client.post("/api/v1/devices/pair/start", json={})).json()["pairing_code"]
        dev_tok = (
            await client.post(
                "/api/v1/devices/pair/complete",
                json={"code": code, "device_name": "SyncDev", "capabilities": ["codekit"]},
            )
        ).json()["device_token"]
        hdr = {"Authorization": f"Bearer {dev_tok}"}

        # CLI device PUT queues PolicyEngine T2 proposal (202) WITHOUT mutating AuthoredStore directly
        r_put1 = await client.put("/api/v1/authored/agent.md", headers=hdr, json={"content": "# Agent\nBe concise.", "base_version": 0})
        assert r_put1.status_code == 202, r_put1.text
        body1 = r_put1.json()
        assert body1["status"] == "pending_approval" and body1["invocation_id"]
        assert (await client.get("/api/v1/authored/agent.md", headers=hdr)).status_code == 404

        # Malformed YAML & raw secrets rejected before queuing (422)
        r_bad_yaml = await client.put("/api/v1/authored/settings.yaml", headers=hdr, json={"content": "foo: [unclosed", "base_version": 0})
        assert r_bad_yaml.status_code == 422
        r_secret = await client.put(
            "/api/v1/authored/agent.md",
            headers=hdr,
            json={"content": "api_key=sk-proj-secret1234567890abcdefgh", "base_version": 0},
        )
        assert r_secret.status_code == 422

        # Approve via real Web cookie session -> persists v1 & audit log
        from app.platform.auth.local_credentials import authenticate as _auth_pat

        owner_principal = await _auth_pat(enrolled_default_owner)
        raw_sess = "device_tasks_web_cookie_wave4_safe_12345"
        db_session.add(
            AuthSession(
                token_hash=auth_digest("session", raw_sess),
                account_id=None,
                workspace_slug=test_workspace.slug,
                workspace_id=test_workspace.id,
                is_owner=True,
                auth_method="pat",
                credential_id=owner_principal.credential_id,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
        await db_session.commit()
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers={"Origin": "http://test", "X-Workspace": test_workspace.slug},
            cookies={SESSION_COOKIE_PLAIN: raw_sess},
        ) as web_client:
            r_app = await web_client.post(f"/api/v1/tool-invocations/{body1['invocation_id']}/approve", json={})
            assert r_app.status_code == 200, r_app.text

        # Stale base_version -> 409 conflict
        r_conflict = await client.put("/api/v1/authored/agent.md", headers=hdr, json={"content": "# Agent\nEdit", "base_version": 0})
        assert r_conflict.status_code == 409

        r_list = await client.get("/api/v1/authored", headers=hdr)
        assert r_list.status_code == 200 and any(it["path"] == "agent.md" for it in r_list.json()["items"])
        r_get = await client.get("/api/v1/authored/agent.md", headers=hdr)
        assert r_get.status_code == 200 and r_get.json()["version"] == 1


@pytest.mark.asyncio
async def test_offline_degradation_across_turn_loader_code_bridge_and_sandbox(
    db_session, test_workspace, enrolled_default_owner, monkeypatch
) -> None:
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    from app.domains.project.code_bridge import ProjectCodeSourceBridge
    from app.domains.study.chat import ports as chat_ports
    from app.domains.study.chat import turn_loader
    from app.main import app
    from app.models.device import Device, DeviceTask

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        code = (await client.post("/api/v1/devices/pair/start", json={})).json()["pairing_code"]
        dev = (
            await client.post(
                "/api/v1/devices/pair/complete",
                json={"code": code, "device_name": "ThinkPad", "capabilities": ["codekit", "docker"], "repos": [{"alias": "demo"}]},
            )
        ).json()
        dev_row = await db_session.get(Device, dev["device_id"])
        assert dev_row is not None

        # A recent heartbeat is not an interactive connection. Never queue implicitly.
        payload = {"purpose": "snippet_verify", "code": "print(123)"}
        endpoint = "/api/v1/sandbox/verify"
        stale = await client.post(endpoint, json=payload)
        assert stale.status_code == 403 and stale.json()["code"] == "DEVICE_OFFLINE"

        # CodeSourceBridge routes over live WSS only (no silent mailbox ok=True lie without live WSS)
        from app.domains.devices.ws_hub import get_edge_ws_hub

        hub = get_edge_ws_hub()
        hub.clear()
        bridge = ProjectCodeSourceBridge()
        ctx = SimpleNamespace(workspace_id=test_workspace.id, session_id=None, project_id=None, account_id=None)

        dispatched = []
        async def _ws_send(frame: dict) -> None:
            if frame.get("type") == "rpc_request" and frame.get("method") == "sandbox_run":
                dispatched.append(frame)
                result = {
                    "ok": True, "status": "passed", "test_results": [], "exit_code": 0,
                    "stdout": "123", "stderr": "", "duration_ms": 23, "passed_count": 1,
                    "total_count": 1, "cleaned_up": True,
                } if len(dispatched) == 1 else {}
                hub.handle_rpc_frame(dev_row.id, {
                    "type": "rpc_result", "request_id": frame["request_id"], "result": result,
                })
            if frame.get("type") == "rpc_request" and frame.get("method") == "search_text":
                hub.handle_rpc_frame(
                    dev_row.id,
                    {
                        "type": "rpc_result",
                        "request_id": frame["request_id"],
                        "result": {"matches": [{"path": "app/main.py", "line": 1, "excerpt": "def main():"}]},
                    },
                )

        async def _ws_close(_c: int, _r: str) -> None:
            return None

        conn = await hub.register_connection(
            device_id=dev_row.id, workspace_id=test_workspace.id, account_id=None,
            device_name=dev_row.name, send_json=_ws_send, close_ws=_ws_close,
        )
        await hub.handle_hello(dev_row.id, {"protocol_version": 2, "rpc_methods": ["search_text", "list_tree", "sandbox_run"], "capabilities": ["source_disclosure_v1"]})
        done = await client.post(endpoint, json=payload)
        assert done.status_code == 200 and done.json()["transport"] == "wss"
        assert done.json()["stdout"] == "123" and done.json()["test_results"] == []
        assert done.json()["status"] == "no_test_cases" and done.json()["total_count"] == 0
        assert dispatched[0]["params"]["task_kind"] == "sandbox.verify_code"
        assert dispatched[0]["params"]["purpose"] == "snippet_verify"
        assert set(dispatched[0]["params"]) <= {
            "task_kind", "purpose", "language", "code", "test_cases", "timeout_seconds", "stdin", "read_only_files",
        }
        partial = await client.post(endpoint, json={**payload, "queue_if_offline": True})
        assert partial.status_code == 502 and partial.json()["status"] == "unknown"
        assert len(dispatched) == 2
        wrong = await client.post(endpoint, json={**payload, "device_id": dev_row.id + 1})
        assert wrong.status_code == 403 and len(dispatched) == 2
        cb_on = await bridge.search_text(db_session, ctx, repo="demo", query="main")
        assert cb_on["ok"] is True and cb_on["transport"] == "wss" and len(cb_on["matches"]) == 1
        hub.unregister_connection(dev_row.id, conn.conn_token)
        hub.clear()

        # 2. Mark device offline (>60s ago)
        dev_row.last_seen_at = datetime.now(timezone.utc) - timedelta(seconds=180)
        await db_session.commit()

        # /sandbox/verify -> 403 DEVICE_OFFLINE (and queue_if_offline=True queues task)
        r_verify_off = await client.post("/api/v1/sandbox/verify", json={"purpose": "snippet_verify", "code": "print(123)"})
        assert r_verify_off.status_code == 403
        assert r_verify_off.json()["code"] == "DEVICE_OFFLINE"
        assert r_verify_off.json()["queue_supported"] is True

        r_verify_q = await client.post(
            "/api/v1/sandbox/verify",
            json={"purpose": "snippet_verify", "code": "print(123)", "queue_if_offline": True},
        )
        assert r_verify_q.status_code == 202 and r_verify_q.json()["queued"] is True
        receipt = r_verify_q.json()
        assert receipt["ok"] is False and receipt["pending_execution"] is True
        assert (await client.get(receipt["status_url"])).json()["id"] == receipt["task_id"]

        # CodeSourceBridge offline -> strict fail-closed DEVICE_OFFLINE
        cb_off = await bridge.list_tree(db_session, ctx, repo="demo")
        assert cb_off["ok"] is False and cb_off["error_code"] == "DEVICE_OFFLINE" and cb_off["entries"] == []

        # turn_loader + prompt_composer inject offline status into dynamic tail ONLY (stable prefix untouched!)
        sess = StudySession(
            workspace_id=test_workspace.id,
            title="Offline check",
            context={"topic": "请帮我看下项目代码"},
        )
        db_session.add(sess)
        await db_session.flush()
        u_msg = StudyMessage(session_id=sess.id, role="user", action="explain", content="请帮我看下项目代码", request_id=_uid("u"), status="completed")
        a_msg = StudyMessage(
            session_id=sess.id,
            role="assistant",
            action="explain",
            content="",
            request_id=_uid("a"),
            status="generating",
            attempt=1,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        db_session.add_all([u_msg, a_msg])
        await db_session.commit()

        coach_off: dict = {}
        trace_off: dict = {"calls": [], "latency": {}}
        turn_off = await turn_loader._load_turn(db_session, a_msg.id, 1, coach_off, trace_off)
        assert turn_off is not None
        assert len(turn_off["paired_devices"]) >= 1
        assert turn_off["online_devices"] == ()
        assert turn_off["queued_device_tasks_count"] >= 1
        chat_ports._compose_request(turn_off, trace_off, "zh-CN")
        prefix_off = turn_off["instruction"]
        tail_off = turn_off["request_data"]
        assert tail_off["device_status"]["online"] is False
        assert "device_status_notice" in tail_off.get("turn_directives", {})

        # Mailbox contact alone cannot establish an interactive session.
        from app.domains.devices.pairing import lookup_workspace_devices
        from app.platform.runtime.capabilities import default_device_lookup_hook

        heartbeat = await client.post(
            "/api/v1/devices/heartbeat", headers={"Authorization": f"Bearer {dev['device_token']}"},
            json={"capabilities": ["docker", "codekit"], "repos": [{"alias": "updated"}]},
        )
        assert heartbeat.status_code == 200
        assert heartbeat.json()["online"] is False and heartbeat.json()["transport"] == "offline"
        previous = dev_row.last_seen_at
        await db_session.refresh(dev_row)
        assert dev_row.last_seen_at > previous
        assert dev_row.capabilities_json == ["codekit", "docker"]
        assert dev_row.repos_json[0]["alias"] == "updated"
        for lookup in (lookup_workspace_devices, default_device_lookup_hook):
            status = await lookup(db_session, test_workspace.id, None)
            assert status["online_devices"] == ()
            assert not any(d["online"] for d in status["devices"])

        # Bring device back online -> prefix MUST remain byte-identical, tail updates cleanly!
        conn = await hub.register_connection(
            device_id=dev_row.id, workspace_id=test_workspace.id, account_id=None,
            device_name=dev_row.name, send_json=_ws_send, close_ws=_ws_close,
        )
        coach_on: dict = {}
        trace_on: dict = {"calls": [], "latency": {}}
        try:
            status = await lookup_workspace_devices(db_session, test_workspace.id, None)
            assert status["online_devices"] == (str(dev_row.id),)
            assert next(d for d in status["devices"] if d["id"] == dev_row.id)["online"]
            turn_on = await turn_loader._load_turn(db_session, a_msg.id, 1, coach_on, trace_on)
        finally:
            hub.unregister_connection(dev_row.id, conn.conn_token)
        assert (await lookup_workspace_devices(db_session, test_workspace.id, None))["online_devices"] == ()
        assert turn_on is not None and len(turn_on["online_devices"]) >= 1
        chat_ports._compose_request(turn_on, trace_on, "zh-CN")
        assert turn_on["instruction"] == prefix_off
        assert turn_on["request_data"]["device_status"]["online"] is True

        device_headers = {"Authorization": f"Bearer {dev['device_token']}"}
        assert (await client.get("/api/v1/devices/tasks/next?wait=25", headers=device_headers)).status_code == 422
        claimed = (await client.get("/api/v1/devices/tasks/next", headers=device_headers)).json()["task"]
        row = await db_session.get(DeviceTask, claimed["id"])
        row.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db_session.commit()
        late = await client.post(
            f"{receipt['status_url']}/complete", headers=device_headers,
            json={"lease_token": claimed["lease_token"], "fencing_token": claimed["fencing_token"], "result": {}},
        )
        assert late.status_code == 409
        assert (await client.get("/api/v1/devices/tasks/next", headers=device_headers)).json()["task"] is None
        final = (await client.get(receipt["status_url"])).json()
        assert final["status"] == "failed" and final["result"]["status"] == "unknown"


@pytest.mark.asyncio
async def test_replaced_connection_cannot_steal_newer_slot_or_complete_cancelled_call():
    import asyncio

    from app.domains.devices.ws_hub import EdgeWsHub

    hub = EdgeWsHub()
    closing = asyncio.Event()
    release = asyncio.Event()
    sent = asyncio.Queue()

    async def pause_close(*_):
        closing.set()
        await release.wait()

    async def noop(*_):
        pass

    async def connect(close=noop):
        return await hub.register_connection(device_id=7, workspace_id=9, account_id=None,
                                             device_name="laptop", send_json=sent.put, close_ws=close)

    snippet = {"task_kind": "sandbox.verify_code", "code": "print(1)", "purpose": "snippet_verify"}
    old = await connect(pause_close)
    pending = asyncio.create_task(hub.dispatch_rpc(workspace_id=9, method="sandbox_run", device_id=7, params=snippet))
    old_frame = await asyncio.wait_for(sent.get(), timeout=2)
    replacing = asyncio.create_task(connect())
    await asyncio.wait_for(closing.wait(), timeout=2)
    current = await connect()
    release.set()
    intermediate = await replacing
    assert (await pending)["ok"] is False
    assert hub.is_connected(7, current.conn_token)
    assert not hub.is_connected(7, old.conn_token)
    assert not hub.unregister_connection(7, intermediate.conn_token)
    hub.handle_rpc_frame(7, {"type": "rpc_result", "request_id": old_frame["request_id"], "result": {}})
    fresh = asyncio.create_task(hub.dispatch_rpc(workspace_id=9, method="sandbox_run", device_id=7, params=snippet))
    frame = await asyncio.wait_for(sent.get(), timeout=2)
    fresh.cancel()
    with pytest.raises(asyncio.CancelledError):
        await fresh
    assert frame["request_id"] not in hub._pending_rpcs

@pytest.mark.parametrize("profile,allowed", [("cloud", False), ("self_hosted", True)])
def test_live_source_instructions_follow_deployment_not_just_transport(monkeypatch, profile, allowed):
    from app.domains.study.coach_contract import apply_device_status_context

    monkeypatch.setenv("DEPLOYMENT_PROFILE", profile)
    request, directives = {}, {}
    apply_device_status_context({"online_wss": True, "online_devices": ["1"]}, request, directives)
    assert request["device_status"]["source_transfer_allowed"] is allowed
    notice = directives["device_status_notice"]
    assert "import_url" in notice
    assert ("Never try code_*" in notice) == (not allowed)
    assert ("For authorized repositories" in notice) == allowed
    apply_device_status_context({}, request, directives)
    assert "/settings?tab=devices" in directives["device_status_notice"]
    assert "interviewbuddy daemon start" in directives["device_status_notice"]
