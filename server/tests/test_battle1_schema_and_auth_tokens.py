"""TDD tests for Battle 1 Schema + Owner-Issued Developer Tokens & Role-Split Auth."""
from __future__ import annotations

import secrets

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, text

from app.main import app
from app.models.auth import AuthAccount, AuthSession, AuthThrottle, OAuthState, UserIdentity
from credential_fixtures import enroll_token


@pytest_asyncio.fixture
async def clean_auth_state(db_session):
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
async def test_battle1_schema_tables_and_columns_exist(db_session):
    """Verify idempotent schema columns & tables for Battle 1 KB, BM25 DF, and Developer Tokens."""
    tables = {
        r[0]
        for r in (
            await db_session.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public'"
                )
            )
        ).all()
    }
    assert {
        "developer_access_tokens",
        "knowledge_documents",
        "knowledge_parent_chunks",
        "search_chunks",
        "search_term_df",
        "search_workspace_stats",
    } <= tables

    auth_cols = {
        r[0]
        for r in (
            await db_session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'auth_accounts'"
                )
            )
        ).all()
    }
    assert "account_tier" in auth_cols

    sess_cols = {
        r[0]
        for r in (
            await db_session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'auth_sessions'"
                )
            )
        ).all()
    }
    assert "developer_token_id" in sess_cols


@pytest.mark.asyncio
async def test_developer_account_registration_login_and_revocation_lifecycle(
    db_session, clean_auth_state
):
    """Standard accounts register freely; Developer accounts require an Owner-issued token at signup & login."""
    owner_pat = f"owner-pat-{secrets.token_urlsafe(28)}"
    await enroll_token(db_session, owner_pat)
    owner_headers = {"Authorization": f"Bearer {owner_pat}"}
    transport = ASGITransport(app=app)

    # 1. Owner issues a developer access token via Owner-only API
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as owner_client:
        unauth_res = await owner_client.post(
            "/api/v1/auth/developer-tokens", json={"note": "hack", "days": 30}
        )
        assert unauth_res.status_code in (401, 403)

        issue_res = await owner_client.post(
            "/api/v1/auth/developer-tokens",
            headers=owner_headers,
            json={"note": "Lueyu local dev", "days": 90},
        )
        assert issue_res.status_code == 201, issue_res.text
        issued = issue_res.json()
        dev_token = issued["token"]
        dev_token_id = issued["id"]
        assert dev_token.startswith("cp_dev_live_")

        list_res = await owner_client.get(
            "/api/v1/auth/developer-tokens", headers=owner_headers
        )
        assert list_res.status_code == 200
        assert any(item["id"] == dev_token_id for item in list_res.json()["items"])

    # 2. Standard User registers WITHOUT any developer token -> succeeds with account_tier == "standard"
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as std_client:
        r_std = await std_client.post(
            "/api/v1/auth/register",
            json={
                "username": "alice_jobseeker",
                "password": "my-safe-passphrase-2026",
                "account_tier": "standard",
            },
        )
        assert r_std.status_code == 201, r_std.text
        std_data = r_std.json()
        assert std_data["account"]["account_tier"] == "standard"

        me_std = await std_client.get("/api/v1/auth/me")
        assert me_std.status_code == 200
        assert me_std.json()["account"]["account_tier"] == "standard"

    # 3. Developer registration WITHOUT token or WITH forged token -> rejected 403
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as bad_dev_client:
        r_missing = await bad_dev_client.post(
            "/api/v1/auth/register",
            json={
                "username": "bob_dev_wannabe",
                "password": "my-safe-passphrase-2026",
                "account_tier": "developer",
            },
        )
        assert r_missing.status_code == 403

        r_forged = await bad_dev_client.post(
            "/api/v1/auth/register",
            json={
                "username": "bob_dev_wannabe",
                "password": "my-safe-passphrase-2026",
                "account_tier": "developer",
                "developer_token": "cp_dev_live_FORGED000000000000000000",
            },
        )
        assert r_forged.status_code == 403

    # 4. Developer registration WITH valid Owner-issued token -> succeeds & binds token
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as dev_client:
        r_dev = await dev_client.post(
            "/api/v1/auth/register",
            json={
                "username": "lueyu_dev",
                "password": "dev-strong-passphrase-2026",
                "account_tier": "developer",
                "developer_token": dev_token,
            },
        )
        assert r_dev.status_code == 201, r_dev.text
        dev_data = r_dev.json()
        assert dev_data["account"]["account_tier"] == "developer"

        async with AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as reuse_client:
            r_reuse = await reuse_client.post(
                "/api/v1/auth/register",
                json={
                    "username": "mallory_reuse",
                    "password": "dev-strong-passphrase-2026",
                    "account_tier": "developer",
                    "developer_token": dev_token,
                },
            )
            assert r_reuse.status_code == 403

    # 5. Developer login requires the developer token (password alone is rejected with 403)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as dev_login_client:
        r_no_tok = await dev_login_client.post(
            "/api/v1/auth/login",
            json={"username": "lueyu_dev", "password": "dev-strong-passphrase-2026"},
        )
        assert r_no_tok.status_code == 403
        assert "DEV_TOKEN" in r_no_tok.text

        r_ok_tok = await dev_login_client.post(
            "/api/v1/auth/login",
            json={
                "username": "lueyu_dev",
                "password": "dev-strong-passphrase-2026",
                "developer_token": dev_token,
            },
        )
        assert r_ok_tok.status_code == 200, r_ok_tok.text
        assert r_ok_tok.json()["account"]["account_tier"] == "developer"

        assert (await dev_login_client.get("/api/v1/auth/me")).status_code == 200

        before = await dev_login_client.get("/api/v1/auth/providers")
        assert before.json()["session_cookie_present"] is True

        # 6. Owner revokes the developer token -> active session is immediately rejected!
        async with AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as owner_client:
            rev = await owner_client.post(
                f"/api/v1/auth/developer-tokens/{dev_token_id}/revoke",
                headers=owner_headers,
            )
            assert rev.status_code == 200
            assert rev.json()["status"] == "REVOKED"

        after = await dev_login_client.get("/api/v1/auth/providers")
        assert after.json()["session_cookie_present"] is False
        assert after.headers["cache-control"] == "no-store"
        after_rev = await dev_login_client.get("/api/v1/auth/me")
        assert after_rev.status_code in (401, 403)

        login_after_rev = await dev_login_client.post(
            "/api/v1/auth/login",
            json={
                "username": "lueyu_dev",
                "password": "dev-strong-passphrase-2026",
                "developer_token": dev_token,
            },
        )
        assert login_after_rev.status_code == 403
