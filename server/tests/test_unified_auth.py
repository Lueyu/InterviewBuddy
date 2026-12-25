"""Tests for InterviewBuddy v4.7 unified auth (register, first-owner claim, NIST password, Cookie, CSRF, PAT, recovery)."""
from __future__ import annotations

import asyncio
import secrets

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text

from app.main import app
from app.models.auth import AuthAccount, AuthSession, AuthThrottle, OAuthState, UserIdentity
from tests.credential_fixtures import enroll_token


@pytest_asyncio.fixture
async def clean_auth(db_session):
    await db_session.execute(delete(OAuthState))
    await db_session.execute(delete(UserIdentity))
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(AuthThrottle))
    await db_session.commit()
    yield
    await db_session.rollback()
    await db_session.execute(delete(OAuthState))
    await db_session.execute(delete(UserIdentity))
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(AuthThrottle))
    await db_session.commit()


@pytest.mark.asyncio
async def test_first_registration_claims_personal_as_owner_and_second_is_isolated(db_session, clean_auth):
    from app.config import get_settings

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Providers report no accounts yet
        prov = await client.get("/api/v1/auth/providers")
        assert prov.status_code == 200
        assert prov.json()["has_any_account"] is False
        assert prov.json()["registration_enabled"] is True

        # NIST simplified password: 8+ lowercase phrase without symbols succeeds.
        # Public registration NEVER auto-claims personal or becomes owner!
        reg1 = await client.post(
            "/api/v1/auth/register",
            json={"username": "alice_owner", "password": "simplephrase", "remember_me": True},
        )
        assert reg1.status_code == 201, reg1.text
        body1 = reg1.json()
        assert body1["is_owner"] is False
        assert body1["account"]["is_owner"] is False
        assert body1["account"]["account_tier"] == "standard"
        assert body1["workspace"]["slug"].startswith("u-alice-owner")
        assert body1["requires_onboarding"] is True
        assert len(body1["recovery_code"].replace("-", "")) == 32
        assert "cp_session" in reg1.cookies

        # Before claiming owner, cannot access personal or owner-only endpoints
        assert (await client.get("/api/v1/settings/llm-sharing")).status_code == 403
        assert (await client.get("/api/v1/settings/overview", headers={"X-Workspace": "personal"})).status_code == 404

        # Explicit claim-owner with valid server API_TOKEN promotes alice_owner & attaches personal
        claim = await client.post("/api/v1/auth/claim-owner", json={"api_token": get_settings().api_token})
        assert claim.status_code == 200, claim.text
        claim_body = claim.json()
        assert claim_body["is_owner"] is True
        assert claim_body["account"]["is_owner"] is True
        assert claim_body["account"]["account_tier"] == "standard"
        assert claim_body["workspace"]["slug"] == "personal"

        # Cookie session authenticates /auth/me & /settings/overview as owner on personal
        me1 = await client.get("/api/v1/auth/me")
        assert me1.status_code == 200
        assert me1.json()["account"]["username"] == "alice_owner"
        assert me1.json()["account"]["account_tier"] == "standard"
        assert me1.json()["is_owner"] is True
        assert me1.json()["workspace"]["slug"] == "personal"

        ov1 = await client.get("/api/v1/settings/overview")
        assert ov1.status_code == 200
        assert ov1.json()["workspace"]["slug"] == "personal"

    # Second distinct user gets isolated workspace and cannot access owner endpoints or personal
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client2:
        reg2 = await client2.post(
            "/api/v1/auth/register",
            json={"username": "bob_member", "password": "anotherphrase"},
        )
        assert reg2.status_code == 201, reg2.text
        body2 = reg2.json()
        assert body2["is_owner"] is False
        assert body2["account"]["account_tier"] == "standard"
        assert body2["workspace"]["slug"].startswith("u-bob-member")

        # Cannot touch owner-only LLM sharing setting
        denied_owner = await client2.get("/api/v1/settings/llm-sharing")
        assert denied_owner.status_code == 403

        # Cannot switch into owner's personal workspace
        denied_ws = await client2.get("/api/v1/settings/overview", headers={"X-Workspace": "personal"})
        assert denied_ws.status_code == 404

        # Can read own workspace cleanly
        own_ov = await client2.get("/api/v1/settings/overview")
        assert own_ov.status_code == 200
        assert own_ov.json()["workspace"]["slug"] == body2["workspace"]["slug"]


@pytest.mark.asyncio
async def test_nist_password_rules_block_weak_and_same_as_username(db_session, clean_auth):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Too short (<8)
        r_short = await client.post("/api/v1/auth/register", json={"username": "charlie", "password": "abc1234"})
        assert r_short.status_code == 422

        # Common weak password
        r_weak = await client.post("/api/v1/auth/register", json={"username": "charlie", "password": "password"})
        assert r_weak.status_code == 422

        # Identical to username
        r_same = await client.post("/api/v1/auth/register", json={"username": "charlie99", "password": "charlie99"})
        assert r_same.status_code == 422

        # Simple 8-char passphrase passes (no uppercase/symbol required)
        r_ok = await client.post("/api/v1/auth/register", json={"username": "charlie99", "password": "bluebird"})
        assert r_ok.status_code == 201


@pytest.mark.asyncio
async def test_recovery_code_rotates_and_password_change_revokes_other_sessions(db_session, clean_auth):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c1, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as c2:
        reg = await c1.post("/api/v1/auth/register", json={"username": "diana", "password": "firstpassword"})
        assert reg.status_code == 201
        code1 = reg.json()["recovery_code"]

        # Second device signs in
        login2 = await c2.post("/api/v1/auth/login", json={"username": "diana", "password": "firstpassword"})
        assert login2.status_code == 200
        assert (await c2.get("/api/v1/auth/me")).status_code == 200

        # Device 1 changes password -> device 2 session revoked, device 1 stays alive
        chg = await c1.post(
            "/api/v1/auth/password",
            json={"current_password": "firstpassword", "new_password": "secondpassword"},
        )
        assert chg.status_code == 200
        assert (await c1.get("/api/v1/auth/me")).status_code == 200
        assert (await c2.get("/api/v1/auth/me")).status_code == 401

        # Recovery resets password & rotates recovery code & kicks device 1
        rec = await c2.post(
            "/api/v1/auth/recover",
            json={"username": "diana", "recovery_code": code1.replace("-", " "), "new_password": "thirdpassword"},
        )
        assert rec.status_code == 200
        code2 = rec.json()["recovery_code"]
        assert code2 != code1
        assert (await c1.get("/api/v1/auth/me")).status_code == 401
        assert (await c2.get("/api/v1/auth/me")).status_code == 200

        # Old recovery code no longer works
        reuse = await c1.post(
            "/api/v1/auth/recover",
            json={"username": "diana", "recovery_code": code1, "new_password": "fourthpassword"},
        )
        assert reuse.status_code == 401


@pytest.mark.asyncio
async def test_csrf_blocks_cross_origin_cookie_writes_and_pat_stays_compatible(db_session, clean_auth):
    raw_pat = secrets.token_urlsafe(32)
    await enroll_token(db_session, raw_pat)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Register creates Cookie session
        reg = await client.post("/api/v1/auth/register", json={"username": "evan_sec", "password": "securephrase"})
        assert reg.status_code == 201

        # Cross-origin unsafe request with Cookie must be rejected 403
        csrf_resp = await client.patch(
            "/api/v1/onboarding/state",
            json={"action": "skip_wizard"},
            headers={"Origin": "https://evil.example"},
        )
        assert csrf_resp.status_code == 403

        # Same-origin unsafe request succeeds
        ok_resp = await client.patch(
            "/api/v1/onboarding/state",
            json={"action": "skip_wizard"},
            headers={"Origin": "http://127.0.0.1:8000"},
        )
        assert ok_resp.status_code == 200

        # Logout clears cookie
        out = await client.post("/api/v1/auth/logout")
        assert out.status_code == 200
        assert (await client.get("/api/v1/auth/me")).status_code == 401

        # Legacy PAT header still works 100%
        pat_me = await client.get("/api/v1/auth/me", headers={"X-Api-Token": raw_pat, "X-Workspace": "personal"})
        assert pat_me.status_code == 200
        assert pat_me.json()["auth_method"] == "pat"
        assert pat_me.json()["is_owner"] is True

        # Developer PAT browser login sets cookie session
        pat_login = await client.post("/api/v1/auth/pat-login", json={"workspace": "personal", "token": raw_pat})
        assert pat_login.status_code == 200
        assert "cp_session" in pat_login.cookies
        assert (await client.get("/api/v1/auth/me")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["password", "pat"])
@pytest.mark.parametrize("stage", ["admission", "route"])
@pytest.mark.parametrize("commit_logout", [True, False])
async def test_cookie_check_racing_logout_respects_committed_state(
    db_session, clean_auth, test_workspace, monkeypatch, method, stage, commit_logout,
):
    from app.api import rate_limits
    from app.platform.auth.security import auth_digest

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:18000") as client:
        if method == "pat":
            token = secrets.token_urlsafe(32)
            await enroll_token(db_session, token, workspace=test_workspace.slug)
            response = await client.post("/api/v1/auth/pat-login", json={"workspace": test_workspace.slug, "token": token})
            assert response.status_code == 200
        else:
            response = await client.post(
                "/api/v1/auth/register",
                json={"username": "pending_logout", "password": "separatephrases"},
            )
            assert response.status_code == 201
        token_hash = auth_digest("session", client.cookies["cp_session"])
        # Hold logout's DELETE open until the other connection really tries to touch this row.
        match = AuthSession.token_hash == token_hash
        deleting = asyncio.Event()

        async def start_logout():
            assert (await db_session.execute(delete(AuthSession).where(match))).rowcount == 1
            deleting.set()

        if stage == "admission":
            await start_logout()
        else:
            admit = rate_limits.admit

            async def logout_after_admission(*args, **kwargs):
                await admit(*args, **kwargs)
                await start_logout()

            monkeypatch.setattr(rate_limits, "admit", logout_after_admission)

        request = asyncio.create_task(client.get("/api/v1/tasks"))
        try:
            async with asyncio.timeout(10):
                await deleting.wait()
                while not await db_session.scalar(text(
                    "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE NOT granted "
                    "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
                )):
                    assert not request.done()
                    await asyncio.sleep(0.01)
            if commit_logout:
                await db_session.commit()
            else:
                await db_session.rollback()
            result = await asyncio.wait_for(request, 10)
            assert result.status_code == (401 if commit_logout else 200)
            remaining = await db_session.scalar(select(AuthSession).where(match))
            if commit_logout:
                assert remaining is None
                assert (await client.get("/api/v1/auth/me")).status_code == 401
            else:
                assert remaining.last_seen_at > remaining.created_at
        finally:
            await db_session.rollback()
            if not request.done():
                request.cancel()
            await asyncio.gather(request, return_exceptions=True)


@pytest.mark.asyncio
async def test_login_rate_limit_returns_429_with_retry_after(db_session, clean_auth):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        await client.post("/api/v1/auth/register", json={"username": "throttle_me", "password": "goodpassword"})
        await client.post("/api/v1/auth/logout")
        last_status = 0
        retry_hdr = None
        for _ in range(12):
            resp = await client.post("/api/v1/auth/login", json={"username": "throttle_me", "password": "wrongpassword"})
            last_status = resp.status_code
            if last_status == 429:
                retry_hdr = resp.headers.get("retry-after")
                break
        assert last_status == 429
        assert retry_hdr is not None and int(retry_hdr) >= 1


@pytest.mark.asyncio
async def test_production_scrypt_parameters_and_roundtrip(monkeypatch):
    """Guard that test-only scrypt acceleration never weakens production scrypt(n=2**16, r=8, p=2)."""
    import inspect

    from app.platform.auth import security

    prod_fn = getattr(security, "_PROD_SCRYPT_HEX", security._scrypt_hex)
    src = inspect.getsource(prod_fn)
    assert "n=2**16" in src and "r=8" in src and "p=2" in src
    monkeypatch.setattr(security, "_scrypt_hex", prod_fn)
    hashed = await security.hash_password("production-cost-check-pass")
    assert await security.verify_password("production-cost-check-pass", hashed) is True
    assert await security.verify_password("wrong-password-check", hashed) is False
