"""Campaign 1B-1 Security, Tenant & Dual-Role Isolation regression suite (T1-01..T1-10)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.mcp import authenticate_mcp_bearer, issue_mcp_token
from app.ai.llm.adapter import (
    AgentAdapter,
    LLMCallResult,
    LLM_SHARING_SETTING_KEY,
    set_llm_config_cache,
    workspace_llm_setting_key,
)
from app.ai.llm.billing import BillingScope
from app.ai.rag import pipeline as rag_pipeline
from app.ai.rag import query_rewriter
from app.ai.rag.settings_store import RAG_SETTING_KEY, _resolve_input_params
from app.ai.telemetry.diagnostics import redact_sensitive_text
from app.api import errors as api_errors
from app.api import input_boundary
from app.api import rate_limits as rate_limits_mod
from app.config import ApiRatePolicy, get_settings
from app.db import get_session
from app.domains.bank import rewrite as bank_rewrite
from app.domains.devices.pairing import complete_pairing, start_pairing
from app.domains.study import import_staging, notes as study_notes
from app.main import app
from app.models import (
    ApiRateBucket,
    AppSetting,
    AuthAccount,
    AuthSession,
    AuthThrottle,
    DecisionRecord,
    DeveloperAccessToken,
    OAuthState,
    StudySession,
    Trace,
    TraceSpan,
    User,
    UserIdentity,
    Workspace,
)
from app.platform.auth import oauth as oauth_mod
from app.platform.auth.developer_tokens import issue_developer_token
from app.platform.auth.secret_storage import seal_setting
from app.platform.auth.security import auth_digest
from app.platform.runtime.profile import get_profile_defaults
from app.platform.security.chat_secret_guard import redact_telemetry_text, scrub_chat_secrets
from credential_fixtures import enroll_token


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


@pytest_asyncio.fixture
async def clean_auth_and_llm(db_session):
    async def _wipe() -> None:
        await db_session.rollback()
        await db_session.execute(delete(OAuthState))
        await db_session.execute(delete(UserIdentity))
        await db_session.execute(delete(AuthSession))
        await db_session.execute(delete(DeveloperAccessToken))
        await db_session.execute(delete(AuthThrottle))
        await db_session.execute(delete(AuthAccount))
        await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-%")))
        await db_session.execute(
            delete(AppSetting).where(
                AppSetting.key.in_(("llm", LLM_SHARING_SETTING_KEY, RAG_SETTING_KEY))
                | AppSetting.key.like("ws:%:llm")
            )
        )
        await db_session.commit()
        set_llm_config_cache(None)

    await _wipe()
    yield
    await _wipe()


# ---------------------------------------------------------------------------
# T1-01: workspace-llm/test blocks shared key exfiltration & BYOK hijacking
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t1_01_workspace_llm_test_blocks_shared_key_exfil_and_hijack(
    db_session, clean_auth_and_llm, secrets_key, monkeypatch
):
    from app.api.v1 import settings as settings_mod

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    monkeypatch.setattr(settings_mod, "validate_model_url", AsyncMock(return_value=None))
    complete_mock = AsyncMock(return_value=LLMCallResult(ok=True, content="OK"))
    monkeypatch.setattr(settings_mod.adapter, "complete", complete_mock)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as owner_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as tenant_c:
        assert (await owner_c.post("/api/v1/auth/register", json={"username": "t101_owner", "password": "OwnerPassword99"})).status_code == 201
        assert (await owner_c.post("/api/v1/auth/claim-owner", json={"api_token": get_settings().api_token})).status_code == 200
        assert (
            await owner_c.put(
                "/api/v1/settings/llm",
                json={
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-owner-shared-secret-8888",
                },
            )
        ).status_code == 200
        assert (await owner_c.put("/api/v1/settings/llm-sharing", json={"enabled": True})).status_code == 200

        reg_t = await tenant_c.post("/api/v1/auth/register", json={"username": "t101_tenant", "password": "TenantPassword99"})
        assert reg_t.status_code == 201
        tenant_ws_id = reg_t.json()["workspace"]["id"]

        # 1. Tenant changing base_url without supplying a new api_key MUST be blocked (no SSRF key leak!)
        exfil = await tenant_c.post(
            "/api/v1/settings/workspace-llm/test",
            json={"base_url": "https://attacker.invalid/v1", "model": "probe"},
        )
        assert exfil.status_code == 200
        exfil_body = exfil.json()
        assert exfil_body["ok"] is False
        assert exfil_body["saved"] is False
        assert exfil_body["error_detail"]["code"] == "LLM_ENDPOINT_KEY_REQUIRED"
        assert complete_mock.await_count == 0

        # 2. Tenant cannot reuse or save Owner's "shared" key via save_on_success=True
        hijack = await tenant_c.post(
            "/api/v1/settings/workspace-llm/test",
            json={"save_on_success": True},
        )
        assert hijack.status_code == 200
        hijack_body = hijack.json()
        assert hijack_body["ok"] is False
        assert hijack_body["saved"] is False
        assert hijack_body["error_detail"]["code"] == "LLM_NOT_CONFIGURED"
        assert complete_mock.await_count == 0
        assert await db_session.get(AppSetting, workspace_llm_setting_key(tenant_ws_id)) is None

        # 3. Tenant providing own BYOK key succeeds & saves; subsequent endpoint change without key is blocked
        own_ok = await tenant_c.post(
            "/api/v1/settings/workspace-llm/test",
            json={
                "provider": "openai",
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-4o-mini",
                "api_key": "sk-tenant-own-key-1234",
                "save_on_success": True,
            },
        )
        assert own_ok.status_code == 200
        assert own_ok.json()["ok"] is True
        assert own_ok.json()["saved"] is True
        assert complete_mock.await_count == 1
        assert complete_mock.call_args.kwargs["cfg"]["api_key"] == "sk-tenant-own-key-1234"

        byok_shift = await tenant_c.post(
            "/api/v1/settings/workspace-llm/test",
            json={"base_url": "https://other.invalid/v1"},
        )
        assert byok_shift.json()["ok"] is False
        assert byok_shift.json()["error_detail"]["code"] == "LLM_ENDPOINT_KEY_REQUIRED"
        assert complete_mock.await_count == 1

        # 4. Owner with owner_default cannot seal global key via save_on_success without explicit api_key
        owner_probe = await owner_c.post(
            "/api/v1/settings/workspace-llm/test",
            json={"model": "deepseek-reasoner", "save_on_success": True},
        )
        assert owner_probe.status_code == 200
        assert owner_probe.json()["ok"] is True
        assert owner_probe.json()["saved"] is False


# ---------------------------------------------------------------------------
# T1-02: Global /settings/rag owner guard & exact SiliconFlow host validation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t1_02_rag_settings_owner_guard_and_exact_host_validation(
    db_session, clean_auth_and_llm, secrets_key, monkeypatch
):
    local_defaults = replace(get_profile_defaults(), topology="self_hosted")
    monkeypatch.setattr("app.ai.rag.settings_store.get_profile_defaults", lambda: local_defaults)
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-env-siliconflow-secret-7777")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as tenant_c:
        reg = await tenant_c.post("/api/v1/auth/register", json={"username": "t102_std", "password": "StdPassword99"})
        assert reg.status_code == 201

        # Standard user GET /settings/rag returns 200 read-only without leaking key mask or base_url
        get_res = await tenant_c.get("/api/v1/settings/rag")
        assert get_res.status_code == 200, get_res.text
        body = get_res.json()
        assert body["editable"] is False
        assert "api_key_masked" not in body
        assert "base_url" not in body
        assert "sk-env" not in str(body)

        # Standard user mutations/probes MUST be forbidden (403)
        assert (await tenant_c.put("/api/v1/settings/rag", json={"api_key": "sk-attacker"})).status_code == 403
        assert (await tenant_c.delete("/api/v1/settings/rag")).status_code == 403
        assert (await tenant_c.post("/api/v1/settings/rag/test", json={"api_key": "sk-attacker"})).status_code == 403

    # Exact host/origin check in _resolve_input_params: no prev_key or env_key leak to spoofed hosts
    stored = {
        "mode": "remote",
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key": "sk-stored-sf-secret-9999",
        "embedding_model": "Qwen/Qwen3-Embedding-4B",
        "embedding_dim": 512,
        "rerank_model": "Qwen/Qwen3-Reranker-4B",
    }
    _, k_spoof1, _, _, _ = _resolve_input_params(
        stored,
        api_key=None,
        base_url="https://evil.example/siliconflow/v1",
        embedding_model=None,
        rerank_model=None,
        embedding_dim=None,
    )
    assert k_spoof1 == ""

    _, k_spoof2, _, _, _ = _resolve_input_params(
        None,
        api_key=None,
        base_url="https://api.siliconflow.cn.evil.example/v1",
        embedding_model=None,
        rerank_model=None,
        embedding_dim=None,
    )
    assert k_spoof2 == ""

    # Same-origin SiliconFlow reuse still works
    _, k_same, _, _, _ = _resolve_input_params(
        stored,
        api_key=None,
        base_url=None,
        embedding_model=None,
        rerank_model="BAAI/bge-reranker-v2-m3",
        embedding_dim=None,
    )
    assert k_same == "sk-stored-sf-secret-9999"


# ---------------------------------------------------------------------------
# T1-03: MCP Owner PAT workspace isolation & cookie account_id binding
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t1_03_mcp_owner_pat_isolation_and_cookie_account_binding(
    db_session, test_workspace, clean_auth_and_llm
):
    from fastapi import HTTPException

    owner_pat = f"pat_owner_{uuid4().hex}"
    await enroll_token(db_session, owner_pat)

    tenant_ws = Workspace(slug=_uid("u-mcp-tenant"), name="Tenant WS", pack_id="ai-engineering")
    db_session.add(tenant_ws)
    await db_session.flush()
    tenant_user = User(email=f"{_uid('t103')}@example.com", display_name="Tenant")
    db_session.add(tenant_user)
    await db_session.flush()
    tenant_acct = AuthAccount(
        username=_uid("t103u"),
        display_name="Tenant User",
        user_id=tenant_user.id,
        workspace_id=tenant_ws.id,
        is_owner=False,
    )
    db_session.add(tenant_acct)
    await db_session.flush()
    tenant_ws.owner_account_id = tenant_acct.id
    await db_session.commit()

    # Owner PAT MUST NOT resolve tenant workspace!
    with pytest.raises(HTTPException) as exc_tenant:
        await authenticate_mcp_bearer(owner_pat, session=db_session, workspace_id_override=tenant_ws.id)
    assert exc_tenant.value.status_code == 401

    # Owner PAT MUST resolve owner/non-tenant workspace!
    ok_principal = await authenticate_mcp_bearer(owner_pat, session=db_session, workspace_id_override=test_workspace.id)
    assert ok_principal.workspace_id == test_workspace.id
    assert ok_principal.is_owner is True

    # Cookie account minting & cross-account revoke protection via /api/v1/mcp/tokens
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c1, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as c2:
        r1 = await c1.post("/api/v1/auth/register", json={"username": "t103_cookie1", "password": "CookiePassword99"})
        assert r1.status_code == 201
        acct1_id = r1.json()["account"]["id"]
        ws1_id = r1.json()["workspace"]["id"]

        minted = await c1.post("/api/v1/mcp/tokens", json={"scopes": ["mcp:read"], "label": "Cookie Token"})
        assert minted.status_code == 201, minted.text
        assert minted.json()["account_id"] == acct1_id

        # Second non-owner cookie account placed in same workspace MUST NOT revoke acct1's token (403)
        r2 = await c2.post("/api/v1/auth/register", json={"username": "t103_cookie2", "password": "CookiePassword99"})
        assert r2.status_code == 201
        acct2_id = r2.json()["account"]["id"]
        acct2_row = await db_session.get(AuthAccount, acct2_id)
        assert acct2_row is not None
        acct2_row.workspace_id = ws1_id
        await db_session.commit()

        foreign_tok_id = minted.json()["id"]
        rev = await c2.post(f"/api/v1/mcp/tokens/{foreign_tok_id}/revoke")
        assert rev.status_code == 403


# ---------------------------------------------------------------------------
# T1-04: Workspace-scoped LLM resolution across RAG rewriter & callers
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t1_04_workspace_scoped_llm_in_rag_rewriter_and_callers(
    db_session, clean_auth_and_llm, secrets_key, monkeypatch
):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "llm_provider", "openai")
    monkeypatch.setattr(cfg, "llm_base_url", "https://api.openai.com/v1")
    monkeypatch.setattr(cfg, "llm_model", "gpt-4o-mini")
    monkeypatch.setattr(cfg, "llm_api_key", "sk-owner-global-never-leak")
    db_session.add(AppSetting(key=LLM_SHARING_SETTING_KEY, value={"enabled": False}))
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as tenant_c:
        reg = await tenant_c.post("/api/v1/auth/register", json={"username": "t104_tenant", "password": "TenantPassword99"})
        assert reg.status_code == 201
        tenant_ws_id = reg.json()["workspace"]["id"]
        tenant_ws = await db_session.get(Workspace, tenant_ws_id)
        assert tenant_ws is not None

        # 1. query_rewriter with non-owner workspace_id MUST NOT call Owner's global LLM
        called_llm = False

        async def _fail_if_called(*_a, **_kw):
            nonlocal called_llm
            called_llm = True
            raise AssertionError("Owner LLM should not be invoked for isolated tenant")

        monkeypatch.setattr(AgentAdapter, "complete_structured", _fail_if_called)
        rw = await query_rewriter.rewrite_conversational_query(
            "那它的内存开销呢？",
            prior_turns=[{"role": "user", "content": "解释 pgvector HNSW 索引"}],
            workspace_id=tenant_ws_id,
            is_owner=False,
            session=db_session,
        )
        assert called_llm is False
        assert rw.method == "entity_carryover"

        # 2. pipeline.retrieve_library_hybrid disables allow_llm_rewrite when spend_fuse_tripped
        seen_allow: list[bool] = []

        async def _fake_v2(session, **kwargs):
            seen_allow.append(bool(kwargs.get("allow_llm_rewrite")))
            return {"results": [], "retrieval_confidence": "none"}

        monkeypatch.setattr(rag_pipeline, "is_spend_fuse_tripped", AsyncMock(return_value=True))
        monkeypatch.setattr(rag_pipeline, "_ensure_unindexed_fixtures_mirrored_if_needed", AsyncMock(return_value=None))
        monkeypatch.setattr(rag_pipeline, "retrieve_knowledge_v2", _fake_v2)
        await rag_pipeline.retrieve_library_hybrid(
            db_session,
            tenant_ws_id,
            "pgvector HNSW 参数调优",
            is_owner=False,
        )
        assert seen_allow == [False]

        # 3. import_staging._resolve_import_llm_cfg fails closed for non-owner
        ss = StudySession(workspace_id=tenant_ws_id, title="Staging Isolation")
        db_session.add(ss)
        await db_session.commit()
        imp_cfg = await import_staging._resolve_import_llm_cfg(db_session, tenant_ws, ss, is_owner=False)
        assert not (imp_cfg and imp_cfg.get("api_key"))

        # 4. study_notes.generate_note / generate_cards fail closed for non-owner billing_scope
        with pytest.raises(study_notes.GenerationError):
            await study_notes.generate_note(
                [{"id": 1, "session_id": ss.id, "role": "user", "text": "hello", "materials": []}],
                billing_scope=BillingScope(tenant_ws_id, "test:note"),
            )
        with pytest.raises(study_notes.GenerationError):
            await study_notes.generate_cards(
                "note body",
                billing_scope=BillingScope(tenant_ws_id, "test:cards"),
            )

        # 5. bank.rewrite.rewrite_interview_questions fails closed for non-owner billing_scope
        rewritten, reason = await bank_rewrite.rewrite_interview_questions(
            "Proj",
            [{"item_id": 1, "question": "q?", "allowed_fact_refs": ["F1"]}],
            {"F1": {"provenance": "user_statement", "text": "did X"}},
            billing_scope=BillingScope(tenant_ws_id, "test:rewrite"),
        )
        assert rewritten == {} and reason == "model_unavailable"

        # 6. memory.import_dialog MUST NOT pass Owner's global cfg to persist_extracted_candidates
        from app.api.v1 import memory as memory_api

        captured_nli: list[dict | None] = []
        orig_persist = memory_api.persist_extracted_candidates

        async def _spy_persist(*args, **kwargs):
            captured_nli.append(kwargs.get("llm_config"))
            return await orig_persist(*args, **kwargs)

        monkeypatch.setattr(memory_api, "_extract_memories", AsyncMock(return_value=[]))
        monkeypatch.setattr(memory_api, "persist_extracted_candidates", _spy_persist)
        mem_res = await tenant_c.post("/api/v1/memory/import-dialog", json={"text": "我擅长 Go 与分布式缓存"})
        assert mem_res.status_code == 200
        assert captured_nli == [None]

        # 7. client.py fail-closed on explicit source="shared" when sharing is disabled
        res_shared = await AgentAdapter().complete(
            [{"role": "user", "content": "hi"}],
            cfg={
                "provider": "openai",
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-4o-mini",
                "api_key": "sk-owner-global-never-leak",
                "source": "shared",
            },
            billing_scope=BillingScope(tenant_ws_id, "test:shared_guard"),
            session=db_session,
        )
        assert res_shared.ok is False
        assert (res_shared.error or {}).get("kind") == "configuration"


# ---------------------------------------------------------------------------
# T1-06: GET /api/v1/settings/export gates traces/trace_spans/decisions
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t1_06_settings_export_gates_developer_diagnostics(
    db_session, test_workspace, enrolled_default_owner, clean_auth_and_llm
):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as tenant_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as owner_c:
        reg = await tenant_c.post("/api/v1/auth/register", json={"username": "t106_std", "password": "StdPassword99"})
        assert reg.status_code == 201
        tenant_ws_id = reg.json()["workspace"]["id"]

        tr = Trace(short_code=_uid("TR"), workspace_id=tenant_ws_id, kind="chat", title="Internal Trace")
        db_session.add(tr)
        await db_session.flush()
        db_session.add(TraceSpan(trace_id=tr.id, name="llm_span", status="SUCCESS"))
        db_session.add(
            DecisionRecord(
                short_code=_uid("DR"),
                workspace_id=tenant_ws_id,
                trace_id=tr.id,
                question="route?",
                chosen="rag",
                alternatives=[],
                evidence_refs=[],
                rationale="internal",
            )
        )
        await db_session.commit()

        # Standard user export omits developer diagnostics
        std_exp = await tenant_c.get("/api/v1/settings/export")
        assert std_exp.status_code == 200
        std_data = json.loads(std_exp.content.decode("utf-8"))
        assert "workspace" in std_data and "memory" in std_data and "exams" in std_data
        assert "traces" not in std_data
        assert "trace_spans" not in std_data
        assert "decisions" not in std_data

        # Owner PAT export retains traces/trace_spans/decisions
        owner_exp = await owner_c.get(
            "/api/v1/settings/export",
            headers={"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": test_workspace.slug},
        )
        assert owner_exp.status_code == 200
        owner_data = json.loads(owner_exp.content.decode("utf-8"))
        assert "traces" in owner_data
        assert "trace_spans" in owner_data
        assert "decisions" in owner_data


# ---------------------------------------------------------------------------
# T1-07: OAuth CSRF cookie & cross-account developer_token_id isolation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t1_07_oauth_csrf_cookie_and_cross_account_dev_token_block(
    db_session, clean_auth_and_llm, monkeypatch
):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "gid-t107")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "gsec-t107")
    monkeypatch.setenv("WECHAT_APP_ID", "wx-t107")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wxsec-t107")
    get_settings.cache_clear()

    def _mock_oauth_http(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(200, json={"access_token": "gtok"})
        if url.startswith("https://openidconnect.googleapis.com/v1/userinfo"):
            return httpx.Response(200, json={"sub": "g-sub-t107", "email": "t107@example.com", "name": "T107"})
        if url.startswith("https://api.weixin.qq.com/sns/oauth2/access_token"):
            return httpx.Response(200, json={"access_token": "wxtok", "openid": "wx-open-t107", "unionid": "wx-u-t107"})
        if url.startswith("https://api.weixin.qq.com/sns/userinfo"):
            return httpx.Response(200, json={"nickname": "WX-T107", "unionid": "wx-u-t107"})
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_oauth_http))
    orig_complete = oauth_mod.complete_oauth_callback

    async def _patched_complete(session, provider, **kwargs):
        kwargs["http_client"] = mock_client
        return await orig_complete(session, provider, **kwargs)

    from app.api.v1 import auth as auth_router_mod

    monkeypatch.setattr(auth_router_mod, "complete_oauth_callback", _patched_complete)

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000", follow_redirects=False) as attacker_c, AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000", follow_redirects=False
        ) as victim_c:
            # 1. Start sets HttpOnly SameSite=Lax browser-bound state cookie; cross-browser callback without cookie fails
            s0 = await attacker_c.get("/api/v1/auth/oauth/google/start?format=json")
            assert s0.status_code == 200
            set_cookie_hdr = s0.headers.get("set-cookie", "").lower()
            assert "cp_oauth_state=" in set_cookie_hdr
            assert "httponly" in set_cookie_hdr
            assert "samesite=lax" in set_cookie_hdr

            csrf_cb = await victim_c.get(f"/api/v1/auth/oauth/google/callback?code=fake&state={s0.json()['state']}")
            assert csrf_cb.status_code == 302
            assert "oauth_error=" in csrf_cb.headers["location"]
            assert "cp_session" not in csrf_cb.cookies

            # 2. Cross-account link session mismatch MUST return 403 and NEVER copy victim's developer_token_id
            # Create Developer victim (Account A) with valid DeveloperAccessToken
            dev_tok_row, raw_dev_tok = await issue_developer_token(db_session, note="t107-dev", days=7)
            await db_session.commit()
            reg_dev = await victim_c.post(
                "/api/v1/auth/register",
                json={
                    "username": "t107_dev_victim",
                    "password": "DevVictimPassword99",
                    "account_tier": "developer",
                    "developer_token": raw_dev_tok,
                },
            )
            assert reg_dev.status_code == 201

            # Create Standard attacker (Account B) and start intent=link
            reg_att = await attacker_c.post(
                "/api/v1/auth/register",
                json={"username": "t107_attacker", "password": "AttackerPassword99"},
            )
            assert reg_att.status_code == 201
            att_acct_id = reg_att.json()["account"]["id"]
            link_start = await attacker_c.get("/api/v1/auth/oauth/wechat/start?intent=link&format=json")
            assert link_start.status_code == 200
            link_state = link_start.json()["state"]

            # Even if attacker's oauth_state cookie were somehow present in victim's browser alongside victim's cp_session:
            victim_c.cookies.set("cp_oauth_state", auth_digest("oauth-cookie", link_state))
            hijack_cb = await victim_c.get(f"/api/v1/auth/oauth/wechat/callback?code=wxcode&state={link_state}")
            assert hijack_cb.status_code == 403

            # Verify no AuthSession for attacker ever received dev_tok_row.id, and WeChat wasn't linked to attacker
            att_dev_sess = await db_session.scalar(
                select(AuthSession).where(
                    AuthSession.account_id == att_acct_id,
                    AuthSession.developer_token_id.is_not(None),
                )
            )
            assert att_dev_sess is None
            att_wx = await db_session.scalar(
                select(UserIdentity).where(UserIdentity.account_id == att_acct_id, UserIdentity.provider == "wechat")
            )
            assert att_wx is None
    finally:
        await mock_client.aclose()
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# T1-08: Sanitize HTTP 500 detail, benchmark JD error, captures validation error
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t1_08_error_500_benchmark_and_captures_no_raw_leak(
    db_session, test_workspace, enrolled_default_owner, monkeypatch
):
    from app.api.v1 import benchmark as benchmark_api

    # 1. error_payload on status 500 NEVER echoes raw exception detail
    secret_exc = "FATAL_SQL_CRED_postgres://admin:topsecret@10.0.0.9/prod"
    payload_500 = api_errors.error_payload({"headers": []}, 500, secret_exc)
    assert payload_500["detail"] == {"code": "INTERNAL_ERROR", "message": payload_500["message"]}
    assert secret_exc not in json.dumps(payload_500, ensure_ascii=False)

    # 2. benchmark /benchmark/jd hides raw exception string and logs only exception class name
    monkeypatch.setattr(benchmark_api, "parse_jd", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError(secret_exc)))
    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": test_workspace.slug}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000", headers=headers) as client:
        res_jd = await client.post(
            "/api/v1/benchmark/jd",
            json={"text": "Senior AI Agent Engineer JD: build multi-agent RAG harness, distributed systems, evaluation pipelines."},
        )
        assert res_jd.status_code == 500
        assert secret_exc not in res_jd.text
        assert res_jd.json()["detail"] == {"code": "INTERNAL_ERROR", "message": res_jd.json()["message"]}

        # 3. captures invalid payload does NOT echo raw input_value from Pydantic str(exc)
        secret_input = "SECRET_CAPTURE_INPUT_SENTINEL_9988"
        res_cap = await client.post(
            "/api/v1/captures",
            content=json.dumps({"target_kind": secret_input, "text": "hello"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert res_cap.status_code == 422
        assert isinstance(res_cap.json()["detail"], list)
        assert secret_input not in res_cap.text


# ---------------------------------------------------------------------------
# T1-09: Rate limits dual-auth + LLM_ROUTES, input_boundary 4MB, bounded upload
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t1_09_rate_limits_dual_auth_input_boundary_and_bounded_upload(
    db_session, test_workspace, enrolled_default_owner, monkeypatch
):
    from app.api.v1 import projects as projects_api

    # 1. LLM_ROUTES classification
    assert rate_limits_mod.categories_for("POST", "/api/v1/captures") == ("write", "llm")
    assert rate_limits_mod.categories_for("POST", "/api/v1/captures/screenshots") == ("write", "llm")
    assert rate_limits_mod.categories_for("POST", "/api/v1/study/sessions/42/import-materials") == ("write", "llm")

    # 2. JsonInputBoundary 4MB limit on /api/v1/study/curriculum/import
    assert input_boundary.json_input_limit(
        {"type": "http", "method": "POST", "path": "/api/v1/study/curriculum/import"}
    ) == 4 * 1024 * 1024

    # 3. Custom dual-auth routes are rate-limited (device token AND web auth)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    cfg = get_settings()
    monkeypatch.setattr(rate_limits_mod, "SessionLocal", factory)
    tight_policy = ApiRatePolicy.model_validate({
        "read": {"burst": 10, "per_minute": 10, "daily": 100},
        "write": {"burst": 1, "per_minute": 1, "daily": 100},
        "llm": {"burst": 1, "per_minute": 1, "daily": 100},
    })
    monkeypatch.setattr(cfg, "api_rate_limits", tight_policy)

    # Create a paired device with capture:write scope
    pair_info = await start_pairing(
        db_session,
        workspace_id=test_workspace.id,
        account_id=None,
        byok_sync_consented=False,
    )
    paired = await complete_pairing(
        db_session,
        code=pair_info["pairing_code"],
        device_name="RateLimitExt",
        client_type="extension",
        capabilities=["browser_extension"],
    )
    await db_session.commit()
    ext_token = paired["device_token"]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # First call consumes burst=1 on workspace; second MUST be 429 (not bypass!)
        r1 = await client.post(
            "/api/v1/captures",
            headers={"Authorization": f"Bearer {ext_token}"},
            json={"capture_id": "cap_rl_1", "url": "https://example.com/a", "text": "hello world"},
        )
        assert r1.status_code == 200, r1.text
        r2 = await client.post(
            "/api/v1/captures",
            headers={"Authorization": f"Bearer {ext_token}"},
            json={"capture_id": "cap_rl_2", "url": "https://example.com/b", "text": "hello world"},
        )
        assert r2.status_code == 429, r2.text

        # Also verify /api/v1/study/curriculum/import & /api/v1/project-cards/import are subject to rate limits (429!)
        r_curr = await client.post(
            "/api/v1/study/curriculum/import",
            headers={"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": test_workspace.slug},
            json={"title": "blocked"},
        )
        assert r_curr.status_code == 429, r_curr.text

        r_card = await client.post(
            "/api/v1/project-cards/import",
            headers={"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": test_workspace.slug},
            json={"schema_version": "project_card.v1"},
        )
        assert r_card.status_code == 429, r_card.text

        # Clear workspace rate bucket and relax policy for bounded upload check
        await db_session.execute(delete(ApiRateBucket).where(ApiRateBucket.subject == f"workspace:{test_workspace.id}"))
        await db_session.commit()
        relaxed = ApiRatePolicy.model_validate({
            "read": {"burst": 50, "per_minute": 50, "daily": 1000},
            "write": {"burst": 50, "per_minute": 50, "daily": 1000},
            "llm": {"burst": 50, "per_minute": 50, "daily": 1000},
        })
        monkeypatch.setattr(cfg, "api_rate_limits", relaxed)

        # 4. Bounded read on /api/v1/projects/scan-ephemeral-upload returns 413 when > MAX_UPLOAD_BYTES
        monkeypatch.setattr(projects_api, "MAX_UPLOAD_BYTES", 64, raising=False)
        oversized = await client.post(
            "/api/v1/projects/scan-ephemeral-upload",
            headers={"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": test_workspace.slug},
            files={"file": ("big.txt", b"A" * 128, "text/plain")},
        )
        assert oversized.status_code == 413, oversized.text


# ---------------------------------------------------------------------------
# T1-10: diagnostics & chat_secret_guard redact cp_dev_live_/ib_dev_/ibd_/ib_mcp_
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "token",
    [
        "cp_dev_live_AbCdEf0123456789xyz",
        "ib_dev_AbCdEf0123456789xyz",
        "ibd_AbCdEf0123456789xyz",
        "ib_mcp_AbCdEf0123456789xyz",
    ],
)
def test_t1_10_secret_redaction_covers_ib_tokens(token: str) -> None:
    sample = f"debug header leaked token {token} in log"
    diag_redacted = redact_sensitive_text(sample)
    assert token not in diag_redacted

    chat_res = scrub_chat_secrets(sample)
    assert chat_res.redacted is True
    assert token not in chat_res.scrubbed_text

    tel_redacted = redact_telemetry_text(sample)
    assert token not in tel_redacted
