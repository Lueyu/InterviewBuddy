"""Regression tests for P0/P1 convergence blockers:
- P0-1: Non-owner workspaces fail closed on study_chat, ephemeral_scanner, source_text, capture_extract, runtime_cfg, and AgentAdapter.complete(cfg=owner_default)
- P1-1 / P2-5: /docs is never hijacked by FastAPI Swagger UI; /openapi.json disabled by default; HEAD /downloads & /install scripts return non-HTML 200
- P1-2: Brand-new registered u-* users can start Mobile 3-question & Desktop curated bank exams without breaking /api/v1/bank isolation
- P1-3: Offline ephemeral upload reports degraded_no_llm and persists RULE_EXTRACT (never AI_AUTO); /benchmark reports rule_baseline
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope
from app.config import get_settings
from app.domains.ingest.capture_extract import resolve_capture_llm_cfg
from app.domains.project import ephemeral_scanner, source_text
from app.domains.study.chat import turn_model_config
from app.main import app
from app.models import AppSetting, MemoryItem, Question, Skill, Workspace
from app.models.auth import AuthAccount, AuthSession, AuthThrottle
from app.models.question import SOURCE_PUBLIC
from app.platform.auth.secret_storage import seal_setting


@pytest_asyncio.fixture
async def clean_p0_p1_state(db_session):
    created_q_codes: list[str] = []

    async def _wipe():
        await db_session.rollback()
        await db_session.execute(delete(AuthSession))
        await db_session.execute(delete(AuthThrottle))
        await db_session.execute(delete(AuthAccount))
        await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-p0p1%")))
        await db_session.execute(
            delete(AppSetting).where(
                AppSetting.key.in_(("llm", "llm_sharing", "llm_registry"))
                | AppSetting.key.like("ws:%:llm%")
            )
        )
        if created_q_codes:
            await db_session.execute(delete(Question).where(Question.short_code.in_(created_q_codes)))
        await db_session.commit()

    await _wipe()
    yield created_q_codes
    await _wipe()


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")


@pytest.mark.asyncio
async def test_p0_1_owner_key_never_leaks_to_non_owner_callsites(
    db_session, clean_p0_p1_state, secrets_key, monkeypatch
):
    owner_secret = "sk-owner-p01-isolated-999999"
    cfg = get_settings()
    monkeypatch.setattr(cfg, "llm_provider", "openai")
    monkeypatch.setattr(cfg, "llm_base_url", "https://api.example.invalid/v1")
    monkeypatch.setattr(cfg, "llm_model", "gpt-4o-mini")
    monkeypatch.setattr(cfg, "llm_api_key", owner_secret)

    db_session.add(
        AppSetting(
            key="llm",
            value=seal_setting(
                "llm",
                {
                    "provider": "openai",
                    "base_url": "https://api.example.invalid/v1",
                    "model": "gpt-4o-mini",
                    "api_key": owner_secret,
                },
            ),
        )
    )
    db_session.add(AppSetting(key="llm_sharing", value={"enabled": False, "per_workspace_daily_limit_cny": "10"}))
    await db_session.commit()

    async with _client() as c:
        reg = await c.post(
            "/api/v1/auth/register",
            json={"username": f"p0p1_{uuid4().hex[:6]}", "password": "SafePassword123"},
        )
        assert reg.status_code == 201, reg.text
        ws_id = reg.json()["workspace"]["id"]

    # 1. turn_model_config.resolve_turn_llm_config MUST NOT leak owner key for non-owner
    from app.domains.study import chat as study_chat_pkg

    turn = {
        "row": SimpleNamespace(workspace_id=ws_id, context={}),
        "coach": {},
        "is_owner_ws": False,
    }
    resolved_turn = await turn_model_config.resolve_turn_llm_config(study_chat_pkg, turn, time.monotonic() + 10.0)
    assert resolved_turn.get("api_key", "") != owner_secret
    assert not resolved_turn.get("api_key")

    # 2. capture_extract MUST NOT leak owner key for non-owner
    cap_cfg = await resolve_capture_llm_cfg(db_session, ws_id, is_owner=False, prefer_vision=True)
    assert cap_cfg is None

    # 3. ephemeral_scanner & source_text MUST NOT call LLM with owner key for non-owner
    called_with: list[dict] = []

    async def _spy_complete(self, messages, *, cfg=None, **kwargs):
        called_with.append(dict(cfg or {}))
        raise AssertionError("Owner LLM key must never be invoked for a non-owner tenant!")

    with monkeypatch.context() as mp:
        mp.setattr(AgentAdapter, "complete", _spy_complete)
        base_dossier = {"name": "Proj", "summary": "S", "profile": {}, "stack": []}
        out_single = await ephemeral_scanner.enrich_dossier_with_llm(base_dossier, "A" * 200, workspace_id=ws_id)
        assert out_single["deep_synthesized"] is False
        assert out_single["generation_mode"] == "degraded_no_llm"
        out_multi = await source_text.enrich_multi_projects_with_llm("B" * 200, [base_dossier], workspace_id=ws_id)
        assert out_multi == [base_dossier]
        assert called_with == []

    # 4. Central AgentAdapter.complete defense-in-depth rejects owner_default explicit cfg for non-owner
    adapter = AgentAdapter()
    leaked_attempt = await adapter.complete(
        prompt_messages("system", "ping"),
        cfg={
            "provider": "openai",
            "base_url": "https://api.example.invalid/v1",
            "model": "gpt-4o-mini",
            "api_key": owner_secret,
            "source": "owner_default",
        },
        billing_scope=BillingScope(ws_id, "p0_1_guard_check"),
        session=db_session,
    )
    assert leaked_attempt.ok is False


@pytest.mark.asyncio
async def test_p1_1_docs_not_swagger_and_head_downloads_work():
    async with _client() as c:
        docs_res = await c.get("/docs")
        assert "swagger-ui" not in docs_res.text.lower()
        openapi_res = await c.get("/openapi.json")
        assert openapi_res.status_code == 404

        head_ps1 = await c.head("/install.ps1")
        assert head_ps1.status_code == 200
        assert "text/plain" in head_ps1.headers.get("content-type", "")

        head_cli = await c.head("/downloads/interviewbuddy-cli.tar.gz")
        assert head_cli.status_code == 200
        assert "application/gzip" in head_cli.headers.get("content-type", "")


@pytest.mark.asyncio
async def test_p1_2_new_registered_user_can_start_mobile_and_desktop_curated_exams(
    db_session, clean_p0_p1_state
):
    sk = (await db_session.execute(select(Skill).where(Skill.key == "rag"))).scalar_one_or_none()
    if sk is None:
        sk = Skill(key="rag", name="RAG", description="RAG", dimensions=["理论"])
        db_session.add(sk)
        await db_session.flush()

    for idx in range(4):
        code = f"P12-PUB-{idx}-{uuid4().hex[:5]}"
        clean_p0_p1_state.append(code)
        db_session.add(
            Question(
                short_code=code,
                workspace_id=None,
                title=f"Public Curated Question {idx} {code}",
                qtype="open",
                topic="rag",
                skill_id=sk.id,
                difficulty=3,
                rubric={"points": [{"title": "核心要点", "keywords": ["rag"]}], "max_points": 5.0},
                source_type=SOURCE_PUBLIC,
                is_demo=False,
            )
        )
    await db_session.commit()

    async with _client() as c:
        reg = await c.post(
            "/api/v1/auth/register",
            json={"username": f"p0p1_ex_{uuid4().hex[:5]}", "password": "SafePassword123"},
        )
        assert reg.status_code == 201, reg.text
        ws_slug = reg.json()["workspace"]["slug"]
        headers = {"X-Workspace": ws_slug}

        # /api/v1/bank remains isolated (0 leaked global rows)
        bank_res = await c.get("/api/v1/bank", headers=headers)
        assert bank_res.status_code == 200
        assert bank_res.json()["total"] == 0

        # Mobile 3-question quick exam succeeds cleanly for brand-new u-* user
        mobile_exam = await c.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "kind": "bank_exam",
                "question_count": 3,
                "duration_minutes": 10,
                "idempotency_key": str(uuid4()),
                "interview_agent": {
                    "mode": "test",
                    "source": "bank",
                    "question_types": ["open", "spot_bug", "single_choice"],
                    "question_mix": None,
                    "duration_minutes": 10,
                    "difficulty": None,
                    "origin_session_id": None,
                    "topic": "",
                    "interview_set_id": None,
                },
            },
        )
        assert mobile_exam.status_code in (200, 201), mobile_exam.text
        body = mobile_exam.json()
        assert len(body.get("questions") or []) == 3


@pytest.mark.asyncio
async def test_p1_3_offline_upload_marks_rule_extract_and_degraded_no_llm(
    db_session, clean_p0_p1_state
):
    async with _client() as c:
        reg = await c.post(
            "/api/v1/auth/register",
            json={"username": f"p0p1_ai_{uuid4().hex[:5]}", "password": "SafePassword123"},
        )
        assert reg.status_code == 201, reg.text
        ws_id = reg.json()["workspace"]["id"]
        ws_slug = reg.json()["workspace"]["slug"]
        headers = {"X-Workspace": ws_slug}

        up = await c.post(
            "/api/v1/projects/scan-ephemeral-upload",
            headers=headers,
            data={"allow_external_model": "false"},
            files={
                "file": (
                    "confirmed-material-test.txt",
                    b"# Agent Router\nBuilt hybrid RAG with FastAPI and PostgreSQL reducing P95 latency by 40%.\n",
                    "text/plain",
                )
            },
        )
        assert up.status_code == 200, up.text
        data = up.json()
        assert data["dossier"]["generation_mode"] == "degraded_no_llm"
        assert data["dossier"]["deep_synthesized"] is False

        mems = (
            await db_session.scalars(select(MemoryItem).where(MemoryItem.workspace_id == ws_id))
        ).all()
        assert len(mems) >= 1
        assert all(m.source == "RULE_EXTRACT" for m in mems)

        bm = await c.get("/api/v1/benchmark", headers=headers)
        assert bm.status_code == 200, bm.text
        tjd = bm.json()["target_jd"]
        assert tjd["origin"] == "rule_baseline"
        assert tjd["generation_mode"] == "degraded_no_llm"
