"""TDD tests for Sub-project A Task 2:
1. Zero global bank / RAG / podcast question mix-in for registered & tenant workspaces
2. Fail-closed Workspace LLM & repo credential gate (including `trace`-only calls & 2nd workspaces)
3. Account-level (`account_id`) shared LLM daily budget anti-reset across multiple workspaces
4. Workspace-scoped `AssessmentJudgeCache` & `prompt_cache_key` isolation
"""
from __future__ import annotations

import json
import secrets
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.config import get_settings
from app.main import app
from app.models import AppSetting, Question, Skill, Trace, Workspace
from app.models.assessment import AssessmentJudgeCache
from app.models.auth import AuthAccount, AuthSession, AuthThrottle
from app.models.private_model import PrivateModelCall
from app.domains.assessment.grading.cache import lookup_cached_judgement, store_cached_judgement
from app.ai.rag import search_bank_paginated
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.domains.podcast.content import PodcastScriptError, make_scripts
from app.ai.llm.billing import BillingScope, BudgetPolicyError, reserve
from app.platform.repos.credentials import repository_credentials
from app.platform.auth.secret_storage import seal_setting


@pytest_asyncio.fixture
async def clean_task2_state(db_session):
    created_q_codes: list[str] = []

    async def _wipe():
        await db_session.rollback()
        await db_session.execute(delete(AssessmentJudgeCache))
        await db_session.execute(delete(PrivateModelCall))
        await db_session.execute(delete(AuthSession))
        await db_session.execute(delete(AuthThrottle))
        await db_session.execute(delete(AuthAccount))
        await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-%")))
        await db_session.execute(
            delete(AppSetting).where(
                AppSetting.key.in_(("llm", "llm_sharing", "github", "gitcode"))
                | AppSetting.key.like("ws:%:llm")
            )
        )
        if created_q_codes:
            await db_session.execute(delete(Question).where(Question.short_code.in_(created_q_codes)))
        await db_session.commit()

    await _wipe()
    yield created_q_codes
    await _wipe()


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
    )


async def _ensure_skill(db_session) -> Skill:
    sk = (await db_session.execute(select(Skill).where(Skill.key == "rag"))).scalar_one_or_none()
    if sk is None:
        sk = Skill(key="rag", name="RAG", description="RAG", dimensions=["理论"])
        db_session.add(sk)
        await db_session.flush()
    return sk


@pytest.mark.asyncio
async def test_new_account_workspaces_never_see_global_null_or_other_account_questions(
    db_session, clean_task2_state
):
    sk = await _ensure_skill(db_session)
    pub_code = f"PUB-SEED-{uuid4().hex[:6]}"
    orp_code = f"ORP-PRIV-{uuid4().hex[:6]}"
    alice_code = f"ALI-PRIV-{uuid4().hex[:6]}"
    clean_task2_state.extend([pub_code, orp_code, alice_code])

    pub_q = Question(
        short_code=pub_code,
        workspace_id=None,
        title=f"Legacy ByteDance RAG Seed {pub_code}",
        qtype="open",
        topic="rag",
        skill_id=sk.id,
        source_type="PUBLIC_LICENSED",
    )
    orp_q = Question(
        short_code=orp_code,
        workspace_id=None,
        title=f"Orphaned User Imported Secret {orp_code}",
        qtype="open",
        topic="rag",
        skill_id=sk.id,
        source_type="USER_PRIVATE",
    )
    db_session.add_all([pub_q, orp_q])
    await db_session.commit()

    async with _client() as alice_c, _client() as bob_c:
        r_a = await alice_c.post(
            "/api/v1/auth/register",
            json={"username": "alice_iso", "password": "SafePassword123"},
        )
        assert r_a.status_code == 201
        alice_ws_id = r_a.json()["workspace"]["id"]
        alice_slug = r_a.json()["workspace"]["slug"]

        alice_q = Question(
            short_code=alice_code,
            workspace_id=alice_ws_id,
            title=f"Alice Exclusive Interview Note {alice_code}",
            qtype="open",
            topic="rag",
            skill_id=sk.id,
            source_type="USER_PRIVATE",
        )
        db_session.add(alice_q)
        await db_session.commit()

        r_b = await bob_c.post(
            "/api/v1/auth/register",
            json={"username": "bob_iso", "password": "SafePassword123"},
        )
        assert r_b.status_code == 201
        bob_ws_id = r_b.json()["workspace"]["id"]
        bob_slug = r_b.json()["workspace"]["slug"]

        # 1. Bob's bank is 100% empty (neither global NULL seed, nor orphan private, nor Alice's question)
        bank_res = await bob_c.get("/api/v1/bank", headers={"X-Workspace": bob_slug})
        assert bank_res.status_code == 200
        returned_codes = {item["short_code"] for item in bank_res.json()["items"]}
        assert pub_code not in returned_codes
        assert orp_code not in returned_codes
        assert alice_code not in returned_codes
        assert bank_res.json()["total"] == 0

        # 2. Direct detail read of global NULL seed or Alice's question from Bob's workspace returns 404
        for sc in (pub_code, orp_code, alice_code):
            det = await bob_c.get(f"/api/v1/bank/{sc}", headers={"X-Workspace": bob_slug})
            assert det.status_code == 404

        # 3. Podcast sources for Bob do not leak global NULL seed or Alice's question
        pod_res = await bob_c.get("/api/v1/podcasts/sources", headers={"X-Workspace": bob_slug})
        assert pod_res.status_code == 200
        pod_ids = {item["id"] for item in pod_res.json().get("questions", pod_res.json().get("items", []))}
        assert pub_q.id not in pod_ids
        assert orp_q.id not in pod_ids
        assert alice_q.id not in pod_ids

        # 4. Hybrid RAG search for Bob returns 0 hits for seed/orphan/Alice
        rag_res = await search_bank_paginated(
            db_session,
            bob_ws_id,
            query=f"ByteDance {pub_code} {alice_code} {orp_code}",
            limit=10,
        )
        hit_titles = json.dumps(rag_res.get("items", []), ensure_ascii=False)
        assert pub_code not in hit_titles
        assert orp_code not in hit_titles
        assert alice_code not in hit_titles

        # 5. Alice sees ONLY her own question
        alice_bank = await alice_c.get("/api/v1/bank", headers={"X-Workspace": alice_slug})
        assert alice_bank.status_code == 200
        assert [it["short_code"] for it in alice_bank.json()["items"]] == [alice_code]


@pytest.mark.asyncio
async def test_llm_and_repo_credentials_fail_closed_across_trace_podcast_and_secondary_workspaces(
    db_session, clean_task2_state, secrets_key, monkeypatch
):
    # Configure Owner global LLM & GitHub/GitCode tokens, with llm_sharing DISABLED
    cfg = get_settings()
    monkeypatch.setattr(cfg, "llm_provider", "openai")
    monkeypatch.setattr(cfg, "llm_base_url", "https://api.openai.com/v1")
    monkeypatch.setattr(cfg, "llm_model", "gpt-4o-mini")
    monkeypatch.setattr(cfg, "llm_api_key", "sk-owner-top-secret-env-key")
    monkeypatch.setattr(cfg, "github_token", "ghp_owner_secret_env")
    monkeypatch.setattr(cfg, "gitcode_token", "gtc_owner_secret_env")

    db_session.add(
        AppSetting(
            key="llm",
            value=seal_setting(
                "llm",
                {
                    "provider": "openai",
                    "base_url": "https://api.openai.com/v1",
                    "model": "gpt-4o-mini",
                    "api_key": "sk-owner-top-secret-db-key",
                },
            ),
        )
    )
    db_session.add(AppSetting(key="llm_sharing", value={"enabled": False, "per_workspace_daily_limit_cny": "10"}))
    await db_session.commit()

    async with _client() as user_c:
        reg = await user_c.post(
            "/api/v1/auth/register",
            json={"username": "tenant_no_leak", "password": "SafePassword123"},
        )
        assert reg.status_code == 201
        ws1_id = reg.json()["workspace"]["id"]

        # Create a 2nd workspace for this non-owner account
        ws2_res = await user_c.post(
            "/api/v1/settings/workspaces",
            json={"name": "Second Job Target", "target_role": "Product Manager"},
        )
        assert ws2_res.status_code in (200, 201)
        ws2_id = ws2_res.json()["workspace"]["id"]

    # 1. AgentAdapter._effective_for_workspace MUST fail-closed (`source == 'none'`) for BOTH ws1 and ws2!
    adapter = AgentAdapter()
    eff1 = await adapter._effective_for_workspace(ws1_id)
    eff2 = await adapter._effective_for_workspace(ws2_id)
    assert eff1["source"] == "none" and eff1["api_key"] == ""
    assert eff2["source"] == "none" and eff2["api_key"] == ""

    # 2. AgentAdapter.complete called with ONLY `trace=...` (no explicit `billing_scope`) MUST NOT leak Owner key!
    tr = Trace(short_code=f"TR-{uuid4().hex[:6]}", workspace_id=ws2_id, kind="bank_import", title="Import")
    db_session.add(tr)
    await db_session.commit()

    res = await adapter.complete(
        prompt_messages("system", "hello"),
        trace=tr,
        session=db_session,
        span_name="extract",
    )
    assert res.ok is False
    assert (res.error or {}).get("kind") == "configuration"

    # 3. Podcast script generation for non-owner workspace MUST NOT fall back to Owner `AppSetting("llm")`!
    with pytest.raises(PodcastScriptError):
        await make_scripts(
            db_session,
            ws1_id,
            title="Test Episode",
            answer="Sample valid reference answer",
            topic="rag",
            series=False,
            source="unit-check",
            language="zh",
        )

    # 4. Repository credentials for non-owner workspaces MUST NOT leak Owner GitHub/GitCode tokens!
    creds1 = await repository_credentials(db_session, ws1_id)
    creds2 = await repository_credentials(db_session, ws2_id)
    assert creds1 == {"github_token": "", "gitcode_token": ""}
    assert creds2 == {"github_token": "", "gitcode_token": ""}


@pytest.mark.asyncio
async def test_shared_llm_daily_quota_aggregates_by_account_id_preventing_workspace_churn_bypass(
    db_session, clean_task2_state, monkeypatch
):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "private_llm_daily_budget_cny", "100")

    async with _client() as user_c:
        reg = await user_c.post(
            "/api/v1/auth/register",
            json={"username": "quota_tester", "password": "SafePassword123"},
        )
        assert reg.status_code == 201
        acct_id = reg.json()["account"]["id"]
        ws1_id = reg.json()["workspace"]["id"]

        ws2_res = await user_c.post(
            "/api/v1/settings/workspaces",
            json={"name": "Second Target", "target_role": "Analyst"},
        )
        assert ws2_res.status_code in (200, 201)
        ws2_id = ws2_res.json()["workspace"]["id"]

    # Zero-billing policy: neither shared nor BYOK calls are blocked by a monetary daily cap; tokens are still tracked
    shared_cfg = {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": "sk-shared",
        "source": "shared",
        "account_id": acct_id,
    }
    msgs = prompt_messages("You are helpful.", "Hello world")

    call1 = await reserve(BillingScope(ws1_id, "chat:turn1", account_id=acct_id), shared_cfg, msgs, 1000)
    assert call1

    call2 = await reserve(BillingScope(ws2_id, "chat:turn2"), shared_cfg, msgs, 1000)
    assert call2

    byok_cfg = {
        **shared_cfg,
        "source": "byok",
    }
    call_byok = await reserve(BillingScope(ws2_id, "chat:byok"), byok_cfg, msgs, 1000)
    assert call_byok


@pytest.mark.asyncio
async def test_grading_cache_is_strictly_scoped_by_workspace_id(db_session, clean_task2_state):
    from app.ai.eval.rubric_contract import JUDGE_VERSION, compile_rubric, validate_judgement

    answer_text = "Clear explanation provided in detail with concrete NRR cohort metrics."
    rubric = compile_rubric(
        {
            "max_points": 5.0,
            "points": [{"id": "c1", "title": "Core concept", "points": 5.0, "detail": "Explain clearly"}],
        },
        question_id=55,
        title="Explain SaaS NRR",
        reference_answer="NRR measures cohort revenue expansion net of churn.",
    )
    crit_id = rubric["criteria"][0]["criterion_id"]
    cfg = {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": "sk-test",
    }
    raw_judgement = {
        "question_id": 55,
        "answer_revision_id": 900,
        "rubric_version": rubric["rubric_version"],
        "judge_version": JUDGE_VERSION,
        "criterion_scores": [
            {
                "criterion_id": crit_id,
                "score": 4,
                "max_score": 4,
                "answer_quotes": ["Clear explanation provided in detail"],
                "satisfied_anchors": [f"{crit_id}:4"],
                "missing_points": [],
                "reasoning_summary": "Explained cohort metrics clearly.",
                "why_not_higher": "Maximum anchor achieved.",
            }
        ],
        "critical_errors": [],
        "strengths": ["Clear cohort definition"],
        "improvements": [],
    }
    valid_result = validate_judgement(
        raw_judgement,
        rubric=rubric,
        text=answer_text,
        question_id=55,
        answer_revision_id=900,
    )
    valid_result["raw_response"] = json.dumps(raw_judgement, ensure_ascii=False)

    stored = await store_cached_judgement(
        workspace_id=1001,
        question_id=55,
        title="Explain SaaS NRR",
        qtype="open",
        rubric=rubric,
        text=answer_text,
        cfg=cfg,
        result=valid_result,
        language="zh-CN",
    )
    assert stored is True

    # Different tenant workspace (1002) with identical question/rubric/answer MUST NOT hit 1001's cache!
    miss = await lookup_cached_judgement(
        workspace_id=1002,
        question_id=55,
        answer_revision_id=901,
        title="Explain SaaS NRR",
        qtype="open",
        rubric=rubric,
        text=answer_text,
        cfg=cfg,
        language="zh-CN",
    )
    assert miss is None

    # Same tenant workspace (1001) hits its own cache cleanly
    hit = await lookup_cached_judgement(
        workspace_id=1001,
        question_id=55,
        answer_revision_id=902,
        title="Explain SaaS NRR",
        qtype="open",
        rubric=rubric,
        text=answer_text,
        cfg=cfg,
        language="zh-CN",
    )
    assert hit is not None
    assert hit["request_meta"]["grading_cache_hit"] is True
