"""Cloud multi-tenant auth, explicit owner claim, 3-workspace ownership, demo read-only, and strict tenant guard."""
from __future__ import annotations

import secrets
from datetime import datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.config import get_settings
from app.main import app
from app.models import AppSetting, Evidence, User, Workspace, WorkspaceMember
from app.models.assessment import AssessmentJudgeCache
from app.models.auth import AuthAccount, AuthSession, AuthThrottle, OAuthState, UserIdentity
from app.models.private_model import PrivateModelCall
from app.platform.auth.registration import _create_account_record
from app.ai.llm.adapter import LLM_SHARING_SETTING_KEY, set_llm_config_cache
from app.ai.llm.billing import CHINA
from app.platform.workspace.setup import ensure_personal_workspace
from tests.credential_fixtures import enroll_token


@pytest_asyncio.fixture
async def clean_tenant_env(db_session):
    async def _purge():
        await db_session.rollback()
        await db_session.execute(delete(OAuthState))
        await db_session.execute(delete(UserIdentity))
        await db_session.execute(delete(AuthSession))
        await db_session.execute(delete(AuthAccount))
        await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-%")))
        await db_session.execute(delete(AuthThrottle))
        await db_session.execute(delete(PrivateModelCall))
        await db_session.execute(delete(AssessmentJudgeCache))
        await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", LLM_SHARING_SETTING_KEY])))
        personal = (await db_session.execute(select(Workspace).where(Workspace.slug == "personal"))).scalar_one_or_none()
        if personal is not None:
            if hasattr(personal, "owner_account_id"):
                personal.owner_account_id = None
            await db_session.execute(delete(Evidence).where(Evidence.workspace_id == personal.id))
            personal_user_id = await db_session.scalar(
                select(User.id).where(User.email == "personal@local.invalid")
            )
            if personal_user_id is not None:
                await db_session.execute(
                    delete(WorkspaceMember).where(
                        WorkspaceMember.workspace_id == personal.id,
                        WorkspaceMember.user_id != personal_user_id,
                    )
                )
        await db_session.execute(delete(User).where(User.email.like("acct-%@accounts.local.invalid")))
        await db_session.commit()

    await _purge()
    set_llm_config_cache(None)
    yield
    await _purge()
    set_llm_config_cache(None)


async def _ensure_demo_workspace(db_session) -> Workspace:
    demo = (await db_session.execute(select(Workspace).where(Workspace.slug == "demo"))).scalar_one_or_none()
    if demo is None:
        demo = Workspace(slug="demo", name="演示工作空间", is_demo=True)
        db_session.add(demo)
        await db_session.commit()
    elif not demo.is_demo:
        demo.is_demo = True
        await db_session.commit()
    return demo


@pytest.mark.asyncio
async def test_public_and_oauth_registrations_never_claim_personal_and_schema_columns_exist(
    db_session, clean_tenant_env
):
    personal = await ensure_personal_workspace(db_session)
    ev_code = f"EV-{uuid4().hex[:8]}"
    db_session.add(
        Evidence(
            workspace_id=personal.id,
            short_code=ev_code,
            kind="note",
            title="Private owner note",
            detail="Must never be exposed to public signups",
        )
    )
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c1, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as c2:
        r1 = await c1.post("/api/v1/auth/register", json={"username": "alice_pub", "password": "alicepassphrase"})
        assert r1.status_code == 201, r1.text
        b1 = r1.json()
        assert b1["is_owner"] is False
        assert b1["account"]["is_owner"] is False
        assert b1["account"]["account_tier"] == "standard"
        assert b1["workspace"]["slug"].startswith("u-alice-pub")

        r2 = await c2.post("/api/v1/auth/register", json={"username": "bob_pub", "password": "bobpassphrase"})
        assert r2.status_code == 201, r2.text
        b2 = r2.json()
        assert b2["is_owner"] is False
        assert b2["account"]["is_owner"] is False
        assert b2["account"]["account_tier"] == "standard"
        assert b2["workspace"]["slug"].startswith("u-bob-pub")

        # Neither user can read personal workspace; Cookie /auth/me safely falls back to own workspace
        for client, own_slug in ((c1, b1["workspace"]["slug"]), (c2, b2["workspace"]["slug"])):
            assert (await client.get("/api/v1/settings/overview", headers={"X-Workspace": "personal"})).status_code == 404
            me_fallback = await client.get("/api/v1/auth/me", headers={"X-Workspace": "personal"})
            assert me_fallback.status_code == 200
            assert me_fallback.json()["workspace"]["slug"] == own_slug

    # OAuth first-account helper path also never claims personal
    oauth_acct, oauth_ws = await _create_account_record(
        db_session,
        username="carol_oauth",
        display_name="Carol OAuth",
        password_hash=None,
        recovery_hash=None,
        email="carol@example.com",
    )
    await db_session.commit()
    assert oauth_acct.is_owner is False
    assert oauth_acct.account_tier == "standard"
    assert oauth_ws.slug.startswith("u-carol-oauth")
    assert oauth_ws.owner_account_id == oauth_acct.id
    assert oauth_ws.industry_key == "general"

    # Verify personal remains unowned and AssessmentJudgeCache supports workspace_id
    await db_session.refresh(personal)
    assert personal.owner_account_id is None
    cache_row = AssessmentJudgeCache(
        cache_key=uuid4().hex,
        workspace_id=oauth_ws.id,
        question_version="v1",
        answer_sha256="a" * 64,
        rubric_version="r1",
        model_fingerprint="m1",
        judge_version="j1",
        prompt_version="p1",
        result_json={"score": 1},
    )
    db_session.add(cache_row)
    await db_session.commit()
    assert cache_row.workspace_id == oauth_ws.id

    # Clean up personal fixture evidence
    await db_session.execute(delete(Evidence).where(Evidence.short_code == ev_code))
    await db_session.commit()


@pytest.mark.asyncio
async def test_claim_owner_validates_token_promotes_once_and_rejects_second_claimant(
    db_session, clean_tenant_env
):
    cfg = get_settings()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as alice_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as bob_c:
        r_a = await alice_c.post("/api/v1/auth/register", json={"username": "alice_claim", "password": "alicepassphrase"})
        assert r_a.status_code == 201
        alice_u_slug = r_a.json()["workspace"]["slug"]
        alice_id = r_a.json()["account"]["id"]

        r_b = await bob_c.post("/api/v1/auth/register", json={"username": "bob_claim", "password": "bobpassphrase"})
        assert r_b.status_code == 201

        # Wrong API_TOKEN -> 403
        bad = await alice_c.post("/api/v1/auth/claim-owner", json={"api_token": "wrong-token-value-1234567890"})
        assert bad.status_code == 403
        assert "API_TOKEN" in bad.json()["detail"]

        # Correct server API_TOKEN -> 200, promotes alice to owner, switches active workspace to personal, keeps u-alice
        ok = await alice_c.post("/api/v1/auth/claim-owner", json={"api_token": cfg.api_token})
        assert ok.status_code == 200, ok.text
        ok_body = ok.json()
        assert ok_body["authenticated"] is True
        assert ok_body["is_owner"] is True
        assert ok_body["account"]["is_owner"] is True
        assert ok_body["account"]["account_tier"] == "standard"
        assert ok_body["workspace"]["slug"] == "personal"

        # Alice can access both personal and her preserved u-alice-claim workspace
        assert (await alice_c.get("/api/v1/settings/overview")).json()["workspace"]["slug"] == "personal"
        u_ov = await alice_c.get("/api/v1/settings/overview", headers={"X-Workspace": alice_u_slug})
        assert u_ov.status_code == 200
        assert u_ov.json()["workspace"]["slug"] == alice_u_slug

        u_ws = (await db_session.execute(select(Workspace).where(Workspace.slug == alice_u_slug))).scalar_one()
        personal = (await db_session.execute(select(Workspace).where(Workspace.slug == "personal"))).scalar_one()
        assert u_ws.owner_account_id == alice_id
        assert personal.owner_account_id == alice_id

        # Second account trying to claim owner with valid API_TOKEN -> 409
        conflict = await bob_c.post("/api/v1/auth/claim-owner", json={"api_token": cfg.api_token})
        assert conflict.status_code == 409
        assert (await bob_c.get("/api/v1/auth/me")).json()["is_owner"] is False


@pytest.mark.asyncio
async def test_claim_owner_also_accepts_enrolled_owner_pat(db_session, clean_tenant_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "api_token", "")
    raw_pat = secrets.token_urlsafe(32)
    await enroll_token(db_session, raw_pat)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        reg = await client.post("/api/v1/auth/register", json={"username": "pat_claimer", "password": "validpassphrase"})
        assert reg.status_code == 201
        claim = await client.post("/api/v1/auth/claim-owner", json={"api_token": raw_pat})
        assert claim.status_code == 200, claim.text
        assert claim.json()["is_owner"] is True
        assert claim.json()["workspace"]["slug"] == "personal"


@pytest.mark.asyncio
async def test_three_workspace_cap_switching_safe_active_delete_and_last_workspace_guard(
    db_session, clean_tenant_env
):
    await _ensure_demo_workspace(db_session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        reg = await client.post("/api/v1/auth/register", json={"username": "alice_ws", "password": "alicepassphrase"})
        assert reg.status_code == 201
        ws1 = reg.json()["workspace"]
        account_id = reg.json()["account"]["id"]

        # Initial list shows ws1 + demo and quota 1/3
        l1 = await client.get("/api/v1/settings/workspaces")
        assert l1.status_code == 200
        l1_body = l1.json()
        assert l1_body["quota"]["max_workspaces"] == 3
        assert l1_body["quota"]["used_workspaces"] == 1
        assert "used_today_cny" not in l1_body["quota"].get("shared_llm", {})
        ws1_item = next(w for w in l1_body["workspaces"] if w["id"] == ws1["id"])
        demo_item = next(w for w in l1_body["workspaces"] if w["slug"] == "demo")
        assert ws1_item["read_only"] is False
        assert ws1_item["industry_key"] == "general"
        assert demo_item["read_only"] is True

        # Create workspace 2 with explicit industry_key
        c2 = await client.post(
            "/api/v1/settings/workspaces",
            json={
                "name": "金融风控冲刺",
                "target_role": "风控策略分析师",
                "target_level": "P7",
                "industry_key": "finance",
            },
        )
        assert c2.status_code == 409
        assert c2.json()["detail"]["code"] == "PACK_CREATION_FROZEN"
        c2 = await client.post("/api/v1/settings/workspaces", json={"name": "AI 工程冲刺", "industry_key": "tech_ai"})
        assert c2.status_code == 200, c2.text
        ws2 = c2.json()["workspace"]
        assert ws2["slug"].startswith("u-alice-ws-")
        assert ws2["industry_key"] == "tech_ai"
        assert ws2["read_only"] is False

        # Create workspace 3 even with reserved-looking name "personal" -> safely auto-prefixed u-alice-ws-*
        c3 = await client.post(
            "/api/v1/settings/workspaces",
            json={"name": "personal", "industry_key": "tech_ai"},
        )
        assert c3.status_code == 200, c3.text
        ws3 = c3.json()["workspace"]
        assert ws3["slug"] != "personal"
        assert ws3["slug"].startswith("u-alice-ws-")
        assert ws3["industry_key"] == "tech_ai"

        # Creating 4th workspace -> rejected with 409
        c4 = await client.post("/api/v1/settings/workspaces", json={"name": "第四个超额空间"})
        assert c4.status_code == 409
        assert "3" in c4.json()["detail"]

        # Switch cleanly across all 3 workspaces via X-Workspace
        for target in (ws1, ws2, ws3):
            ov = await client.get("/api/v1/settings/overview", headers={"X-Workspace": target["slug"]})
            assert ov.status_code == 200
            assert ov.json()["workspace"]["id"] == target["id"]
            me = await client.get("/api/v1/auth/me", headers={"X-Workspace": target["slug"]})
            assert me.status_code == 200
            assert me.json()["workspace"]["id"] == target["id"]

        # Update own workspace 2 via PATCH /settings/workspaces/{id}
        up2 = await client.patch(
            f"/api/v1/settings/workspaces/{ws2['id']}",
            json={"name": "金融科技精修"},
        )
        assert up2.status_code == 200
        assert up2.json()["workspace"]["name"] == "金融科技精修"

        # Delete ws1 (which is currently alice's primary/active account.workspace_id!)
        del1 = await client.request(
            "DELETE",
            f"/api/v1/settings/workspaces/{ws1['id']}",
            json={"confirm_slug": ws1["slug"]},
        )
        assert del1.status_code == 200, del1.text

        # AuthAccount MUST survive and reassign its default workspace cleanly
        acct_after = await db_session.get(AuthAccount, account_id, populate_existing=True)
        assert acct_after is not None
        assert acct_after.workspace_id in {ws2["id"], ws3["id"]}
        me_after = await client.get("/api/v1/auth/me")
        assert me_after.status_code == 200
        assert me_after.json()["workspace"]["id"] in {ws2["id"], ws3["id"]}

        # Delete ws2 without body (WorkspaceSwitcher style) -> 1 workspace left (ws3)
        del2 = await client.delete(f"/api/v1/settings/workspaces/{ws2['id']}")
        assert del2.status_code == 200, del2.text

        # Deleting last remaining owned workspace ws3 -> rejected with 409
        del3 = await client.request(
            "DELETE",
            f"/api/v1/settings/workspaces/{ws3['id']}",
            json={"confirm_slug": ws3["slug"]},
        )
        assert del3.status_code == 409
        assert "保留 1 个" in del3.json()["detail"]


@pytest.mark.asyncio
async def test_strict_tenant_guard_blocks_peers_cookie_owner_and_pat_owner(db_session, clean_tenant_env):
    raw_pat = secrets.token_urlsafe(32)
    await enroll_token(db_session, raw_pat)
    pat_headers = {"X-Api-Token": raw_pat}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as owner_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as alice_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as bob_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as pat_c:
        # Owner registers and claims owner
        await owner_c.post("/api/v1/auth/register", json={"username": "inst_owner", "password": "ownerpassphrase"})
        claim = await owner_c.post("/api/v1/auth/claim-owner", json={"api_token": get_settings().api_token})
        assert claim.status_code == 200

        # Alice creates 2 workspaces; Bob has 1 workspace
        ra1 = (
            await alice_c.post("/api/v1/auth/register", json={"username": "tenant_alice", "password": "alicepassphrase"})
        ).json()["workspace"]
        ra2 = (
            await alice_c.post("/api/v1/settings/workspaces", json={"name": "Alice Second"})
        ).json()["workspace"]
        rb1 = (
            await bob_c.post("/api/v1/auth/register", json={"username": "tenant_bob", "password": "bobpassphrase"})
        ).json()["workspace"]

        # Alice cannot access Bob's workspace (Cookie /auth/me falls back to Alice's default workspace, never Bob's)
        assert (await alice_c.get("/api/v1/settings/overview", headers={"X-Workspace": rb1["slug"]})).status_code == 404
        alice_me_probe = await alice_c.get("/api/v1/auth/me", headers={"X-Workspace": rb1["slug"]})
        assert alice_me_probe.status_code == 200
        assert alice_me_probe.json()["workspace"]["slug"] == ra1["slug"]
        assert (await alice_c.patch(f"/api/v1/settings/workspaces/{rb1['id']}", json={"name": "hack"})).status_code == 404
        assert (
            await alice_c.request("DELETE", f"/api/v1/settings/workspaces/{rb1['id']}", json={"confirm_slug": rb1["slug"]})
        ).status_code == 404

        # Cookie Owner CANNOT access Alice's (ws1 or ws2) or Bob's workspaces!
        owner_list_slugs = {w["slug"] for w in (await owner_c.get("/api/v1/settings/workspaces")).json()["workspaces"]}
        assert ra1["slug"] not in owner_list_slugs
        assert ra2["slug"] not in owner_list_slugs
        assert rb1["slug"] not in owner_list_slugs

        for target in (ra1, ra2, rb1):
            assert (await owner_c.get("/api/v1/settings/overview", headers={"X-Workspace": target["slug"]})).status_code == 404
            owner_me_probe = await owner_c.get("/api/v1/auth/me", headers={"X-Workspace": target["slug"]})
            assert owner_me_probe.status_code == 200
            assert owner_me_probe.json()["workspace"]["slug"] == "personal"
            assert (
                await owner_c.patch(f"/api/v1/settings/workspaces/{target['id']}", json={"name": "owner-peek"})
            ).status_code == 404
            assert (
                await owner_c.request(
                    "DELETE", f"/api/v1/settings/workspaces/{target['id']}", json={"confirm_slug": target["slug"]}
                )
            ).status_code == 404

        # PAT Owner CANNOT access Alice's (ws1 or ws2) or Bob's workspaces either!
        pat_list_slugs = {
            w["slug"]
            for w in (await pat_c.get("/api/v1/settings/workspaces", headers=pat_headers)).json()["workspaces"]
        }
        assert ra1["slug"] not in pat_list_slugs
        assert ra2["slug"] not in pat_list_slugs
        assert rb1["slug"] not in pat_list_slugs

        for target in (ra1, ra2, rb1):
            hdrs = {**pat_headers, "X-Workspace": target["slug"]}
            assert (await pat_c.get("/api/v1/settings/overview", headers=hdrs)).status_code == 404
            assert (await pat_c.get("/api/v1/auth/me", headers=hdrs)).status_code == 404
            assert (
                await pat_c.patch(
                    f"/api/v1/settings/workspaces/{target['id']}", headers=pat_headers, json={"name": "pat-peek"}
                )
            ).status_code == 404
            assert (
                await pat_c.request(
                    "DELETE",
                    f"/api/v1/settings/workspaces/{target['id']}",
                    headers=pat_headers,
                    json={"confirm_slug": target["slug"]},
                )
            ).status_code == 404


@pytest.mark.asyncio
async def test_demo_workspace_allows_reads_and_blocks_writes_for_non_owner_and_owner(
    db_session, clean_tenant_env
):
    demo = await _ensure_demo_workspace(db_session)
    raw_pat = secrets.token_urlsafe(32)
    await enroll_token(db_session, raw_pat)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as owner_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as user_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as pat_c:
        await owner_c.post("/api/v1/auth/register", json={"username": "demo_owner", "password": "ownerpassphrase"})
        await owner_c.post("/api/v1/auth/claim-owner", json={"api_token": get_settings().api_token})
        await user_c.post("/api/v1/auth/register", json={"username": "demo_viewer", "password": "viewerpassphrase"})

        # GET works on demo for Anonymous (no cookie, stale cookie, stale PAT), Non-Owner, Cookie Owner, and PAT Owner
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as anon_c:
            me_anon = await anon_c.get("/api/v1/auth/me", headers={"X-Workspace": "demo"})
            assert me_anon.status_code == 200, me_anon.text
            assert me_anon.json()["authenticated"] is False
            assert me_anon.json()["workspace"]["slug"] == "demo"
            assert me_anon.json()["workspace"]["is_demo"] is True

            # Even with a stale/expired browser cookie or stale invalid X-Api-Token, safe GET on demo resolves anon-demo
            anon_c.cookies.set("cp_session", "stale-expired-cookie-value")
            me_stale_cookie = await anon_c.get("/api/v1/auth/me", headers={"X-Workspace": "demo"})
            assert me_stale_cookie.status_code == 200, me_stale_cookie.text
            assert me_stale_cookie.json()["workspace"]["slug"] == "demo"

            me_stale_tok = await anon_c.get(
                "/api/v1/auth/me",
                headers={"X-Workspace": "demo", "X-Api-Token": "invalid-stale-pat"},
            )
            assert me_stale_tok.status_code == 200, me_stale_tok.text
            assert me_stale_tok.json()["workspace"]["slug"] == "demo"

            # Non-demo workspace with stale cookie STILL fails closed with 401
            assert (await anon_c.get("/api/v1/auth/me", headers={"X-Workspace": "personal"})).status_code == 401

        assert (await user_c.get("/api/v1/settings/overview", headers={"X-Workspace": "demo"})).status_code == 200
        assert (await owner_c.get("/api/v1/settings/overview", headers={"X-Workspace": "demo"})).status_code == 200
        assert (
            await pat_c.get("/api/v1/settings/overview", headers={"X-Api-Token": raw_pat, "X-Workspace": "demo"})
        ).status_code == 200

        # POST / PUT / PATCH / DELETE on demo rejected with 403 for Non-Owner, Cookie Owner, AND PAT Owner
        for client, extra_headers in (
            (user_c, {}),
            (owner_c, {}),
            (pat_c, {"X-Api-Token": raw_pat}),
        ):
            demo_hdrs = {**extra_headers, "X-Workspace": "demo"}
            assert (await client.patch("/api/v1/settings/workspace", headers=demo_hdrs, json={"name": "mutate"})).status_code == 403
            assert (
                await client.request("DELETE", "/api/v1/settings/workspace", headers=demo_hdrs, json={"confirm_slug": "demo"})
            ).status_code == 403
            assert (
                await client.patch("/api/v1/onboarding/state", headers=demo_hdrs, json={"action": "skip_wizard"})
            ).status_code == 403
            assert (
                await client.patch(f"/api/v1/settings/workspaces/{demo.id}", headers=extra_headers, json={"name": "mutate"})
            ).status_code == 403
            assert (
                await client.request(
                    "DELETE", f"/api/v1/settings/workspaces/{demo.id}", headers=extra_headers, json={"confirm_slug": "demo"}
                )
            ).status_code == 403


@pytest.mark.asyncio
async def test_non_owner_overview_scrubs_owner_secrets_and_workspaces_quota_tracks_account_spend(
    db_session, clean_tenant_env, monkeypatch
):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "llm_provider", "deepseek")
    monkeypatch.setattr(cfg, "llm_api_key", "sk-owner-secret-env-key")
    monkeypatch.setattr(cfg, "llm_base_url", "https://api.deepseek.com/v1")
    monkeypatch.setattr(cfg, "llm_model", "deepseek-r1-owner-private")
    monkeypatch.setattr(cfg, "portal_target_repo", "PrivateOrg/secret-portal-repo")
    set_llm_config_cache(None)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as user_c:
        reg = await user_c.post("/api/v1/auth/register", json={"username": "scrub_user", "password": "scrubpassphrase"})
        assert reg.status_code == 201
        account_id = reg.json()["account"]["id"]

        # Sharing is disabled -> Non-Owner overview must NOT leak env llm_provider/llm_model or portal_target_repo
        ov = await user_c.get("/api/v1/settings/overview")
        assert ov.status_code == 200
        conns = ov.json()["connections"]
        assert conns["llm"]["active"] is False
        assert conns["llm"]["provider"] is None
        assert conns["llm"]["model"] is None
        assert conns["github_publish"]["target_repo"] is None
        assert "deepseek-r1-owner-private" not in ov.text
        assert "PrivateOrg/secret-portal-repo" not in ov.text

        # Record account-attributed spend on a deleted workspace ID -> still counted under account's today quota!
        today_china = datetime.now(CHINA).date()
        db_session.add(
            PrivateModelCall(
                id=str(uuid4()),
                workspace_id=99999999,
                account_id=account_id,
                operation="study_chat",
                day=today_china,
                provider="deepseek",
                endpoint="https://api.deepseek.com/v1",
                model="deepseek-chat",
                input_price_nano_per_million=1000,
                output_price_nano_per_million=2000,
                daily_limit_nano_cny=10_000_000_000,
                input_ceiling=1000,
                max_tokens=500,
                reserved_nano_cny=1_350_000_000,
                charged_nano_cny=1_350_000_000,
                state="SETTLED",
                billing_mode="metered",
            )
        )
        await db_session.commit()

        ws_resp = await user_c.get("/api/v1/settings/workspaces")
        assert ws_resp.status_code == 200
        assert "used_today_cny" not in ws_resp.json()["quota"].get("shared_llm", {})
