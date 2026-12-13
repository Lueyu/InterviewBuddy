"""Tests for dual-track Workspace BYOK / Shared Default LLM & Onboarding/Checklist state persistence."""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.main import app
from app.models import AppSetting
from app.models.auth import AuthAccount, AuthSession, AuthThrottle, OAuthState, UserIdentity
from app.ai.llm.adapter import LLM_SHARING_SETTING_KEY, get_workspace_llm_config, set_llm_config_cache


@pytest_asyncio.fixture
async def clean_state(db_session):
    await db_session.execute(delete(OAuthState))
    await db_session.execute(delete(UserIdentity))
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(AuthThrottle))
    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", LLM_SHARING_SETTING_KEY])))
    await db_session.commit()
    set_llm_config_cache(None)
    yield
    await db_session.rollback()
    await db_session.execute(delete(OAuthState))
    await db_session.execute(delete(UserIdentity))
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(AuthThrottle))
    await db_session.execute(delete(AppSetting).where(AppSetting.key.like("ws:%:llm")))
    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", LLM_SHARING_SETTING_KEY])))
    await db_session.commit()
    set_llm_config_cache(None)


@pytest.mark.asyncio
async def test_dual_track_workspace_byok_and_owner_sharing_toggle(db_session, clean_state, secrets_key, monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    # Skip outbound DNS check for synthetic HTTPS URLs in test
    from app.api.v1 import settings as settings_mod
    from app.config import get_settings

    async def _noop_validate(url: str) -> None:
        return None

    monkeypatch.setattr(settings_mod, "validate_model_url", _noop_validate)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as owner_c, AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8000"
    ) as user_c:
        # 1. Owner registers, explicitly claims Owner via API_TOKEN, and sets global LLM
        r1 = await owner_c.post("/api/v1/auth/register", json={"username": "owner_llm", "password": "ownerpassword"})
        assert r1.status_code == 201
        claim = await owner_c.post("/api/v1/auth/claim-owner", json={"api_token": get_settings().api_token})
        assert claim.status_code == 200
        put_global = await owner_c.put(
            "/api/v1/settings/llm",
            json={
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "api_key": "sk-owner-global-key-12345",
            },
        )
        assert put_global.status_code == 200

        # 2. Second user registers; sharing is OFF by default -> user has source="none"
        r2 = await user_c.post("/api/v1/auth/register", json={"username": "member_llm", "password": "memberpassword"})
        assert r2.status_code == 201
        user_ws_id = r2.json()["workspace"]["id"]

        u_llm0 = await user_c.get("/api/v1/settings/workspace-llm")
        assert u_llm0.status_code == 200
        assert u_llm0.json()["active"] is False
        assert u_llm0.json()["source"] == "none"

        # 3. Owner enables shared default model -> member automatically sees source="shared" (no CNY budget field)
        sh = await owner_c.put(
            "/api/v1/settings/llm-sharing",
            json={"enabled": True},
        )
        assert sh.status_code == 200
        u_llm1 = await user_c.get("/api/v1/settings/workspace-llm")
        assert u_llm1.status_code == 200
        assert u_llm1.json()["active"] is True
        assert u_llm1.json()["source"] == "shared"
        assert "daily_limit_cny" not in u_llm1.json()

        # 4. Member configures workspace BYOK -> overrides shared default and stays encrypted
        put_byok = await user_c.put(
            "/api/v1/settings/workspace-llm",
            json={
                "provider": "openai",
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-4o-mini",
                "api_key": "sk-member-private-key-999",
            },
        )
        assert put_byok.status_code == 200
        assert put_byok.json()["source"] == "byok"
        assert put_byok.json()["has_byok"] is True
        assert "sk-member-private-key-999" not in put_byok.text

        resolved = await get_workspace_llm_config(user_ws_id, is_owner=False)
        assert resolved["source"] == "byok"
        assert resolved["model"] == "gpt-4o-mini"
        assert resolved["api_key"] == "sk-member-private-key-999"

        # 5. Member removes BYOK -> falls back to shared default
        del_byok = await user_c.delete("/api/v1/settings/workspace-llm")
        assert del_byok.status_code == 200
        assert del_byok.json()["source"] == "shared"


@pytest.mark.asyncio
async def test_onboarding_wizard_tour_and_checklist_lifecycle(db_session, clean_state):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        reg = await client.post("/api/v1/auth/register", json={"username": "onboard_user", "password": "validpassword"})
        assert reg.status_code == 201

        # Fresh registered account always starts with should_show_wizard=True, should_show_tour=False
        s0 = await client.get("/api/v1/onboarding/state")
        assert s0.status_code == 200
        d0 = s0.json()
        assert d0["onboarding"]["should_show_wizard"] is True
        assert d0["onboarding"]["should_show_tour"] is False
        assert d0["onboarding"]["total_steps"] == 5
        assert d0["onboarding"]["account_registered"] is True
        assert d0["onboarding"]["steps_status"]["account"] is True
        assert d0["checklist"]["total_count"] == 4

        # Step 4 / 5 metadata transitions: experience import & optional device pairing code
        s_exp = await client.patch(
            "/api/v1/onboarding/state",
            json={"action": "mark_experience_imported", "experience_summary": "RAG Gateway Repo"},
        )
        assert s_exp.status_code == 200
        assert s_exp.json()["onboarding"]["experience_imported"] is True

        s_pair = await client.patch("/api/v1/onboarding/state", json={"action": "init_device_pair"})
        assert s_pair.status_code == 200
        pair_code = s_pair.json()["onboarding"]["pairing_code"]
        assert isinstance(pair_code, str) and len(pair_code) == 6 and pair_code.isdigit()
        issued = s_pair.json()["onboarding"]["pairing"]
        assert issued["byok_sync_consented"] is False
        assert f"pair {pair_code} --server" in issued["cli_command_powershell"]
        assert issued["expires_in_seconds"] > 0
        state = (await client.get("/api/v1/onboarding/state")).json()["onboarding"]
        assert state["pairing_code"] is None and "pairing" not in state
        body = {"code": pair_code, "device_name": "Onboarding test", "capabilities": ["codekit"]}
        paired = await client.post("/api/v1/devices/pair/complete", json=body)
        assert paired.status_code == 200 and paired.json()["device_id"]
        assert (await client.post("/api/v1/devices/pair/complete", json=body)).status_code >= 400

        s_skip_dev = await client.patch("/api/v1/onboarding/state", json={"action": "skip_device_pair"})
        assert s_skip_dev.status_code == 200
        assert s_skip_dev.json()["onboarding"]["device_step_skipped_at"] is not None

        # Step 2: Save target role, level & focus domains
        s1 = await client.patch(
            "/api/v1/onboarding/state",
            json={
                "action": "save_profile",
                "target_role": "AI Agent 架构师",
                "target_level": "P7",
                "focus_domains": ["rag", "harness", "ctx"],
            },
        )
        assert s1.status_code == 200
        assert s1.json()["workspace"]["target_role"] == "AI Agent 架构师"
        assert s1.json()["workspace"]["target_level"] == "P7"
        assert s1.json()["onboarding"]["focus_domains"] == ["rag", "harness", "ctx"]
        assert s1.json()["checklist"]["role_configured"] is True

        # Complete wizard -> unlocks Spotlight Tour automatically
        s2 = await client.patch("/api/v1/onboarding/state", json={"action": "complete_wizard"})
        assert s2.status_code == 200
        assert s2.json()["onboarding"]["should_show_wizard"] is False
        assert s2.json()["onboarding"]["should_show_tour"] is True

        # Complete tour -> hides tour, keeps checklist visible
        s3 = await client.patch("/api/v1/onboarding/state", json={"action": "complete_tour"})
        assert s3.status_code == 200
        assert s3.json()["onboarding"]["should_show_tour"] is False
        assert s3.json()["onboarding"]["show_checklist"] is True

        # Dismiss checklist -> hides checklist permanently
        s4 = await client.patch("/api/v1/onboarding/state", json={"action": "dismiss_checklist"})
        assert s4.status_code == 200
        assert s4.json()["onboarding"]["show_checklist"] is False

        # Replay tour via Cmd+K / Settings -> re-enables should_show_tour
        s5 = await client.patch("/api/v1/onboarding/state", json={"action": "replay_tour"})
        assert s5.status_code == 200
        assert s5.json()["onboarding"]["should_show_tour"] is True

        # Replay wizard -> re-enables should_show_wizard
        s6 = await client.patch("/api/v1/onboarding/state", json={"action": "replay_wizard"})
        assert s6.status_code == 200
        assert s6.json()["onboarding"]["should_show_wizard"] is True
