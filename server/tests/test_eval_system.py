"""Black-box acceptance & regression tests for M1 & M2 Full-Stack Centralized Evaluation System."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import httpx
import pytest
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_SQL_PATH = SERVER_ROOT / "migrations" / "20261208_full_stack_eval_system.sql"
ACCEPTANCE_DIR = SERVER_ROOT / "acceptance"

# Ensure personal_startup validation passes even when invoked outside an existing .env
if not os.environ.get("API_TOKEN"):
    os.environ["API_TOKEN"] = "eval-test-owner-bootstrap-" + "x" * 24


def _resolve_test_db_url() -> str:
    candidate = (os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL") or os.environ.get("CAREERPILOT_TEST_DATABASE_URL") or "").strip()
    if candidate:
        url = make_url(candidate)
        assert url.database and url.database.endswith("_test"), (
            f"Refusing to run tests against non-test DB: {url.database!r}"
        )
        return candidate
    from app.db import engine as existing_engine

    db_name = existing_engine.url.database or ""
    if db_name.endswith("_test"):
        return existing_engine.url.render_as_string(hide_password=False)
    pytest.skip("CAREERPILOT_TEST_DATABASE_URL (*_test) is required for isolated DB eval tests.")


@pytest.fixture(scope="module")
def eval_env():
    """Provision an isolated *_test DB schema, idempotent migrations, and auth principals."""
    from app import db as app_db
    from app.ai.llm import billing as billing_pkg
    from app.api import rate_limits as rate_limits_mod
    from app.main import app as main_app
    from app.models import Base, JobStandard, JobStandardTarget, Skill, User, Workspace, WorkspaceMember
    from app.models.auth import AuthAccount
    from app.platform.auth import local_credentials
    from app.platform.runtime.recovery_control import provision_known_installation

    from cryptography.fernet import Fernet

    orig_secrets_key = os.environ.get("INTERVIEWBUDDY_SECRETS_KEY") or os.environ.get("CAREERPILOT_SECRETS_KEY")
    if not orig_secrets_key:
        os.environ["INTERVIEWBUDDY_SECRETS_KEY"] = Fernet.generate_key().decode("ascii")

    test_url = _resolve_test_db_url()
    orig_engine = app_db.engine
    orig_session_local = app_db.SessionLocal
    orig_rl_session_local = rate_limits_mod.SessionLocal
    orig_billing_session_local = billing_pkg.SessionLocal

    test_engine = create_async_engine(test_url, poolclass=NullPool)
    test_session_local = async_sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )

    app_db.engine = test_engine
    app_db.SessionLocal = test_session_local
    rate_limits_mod.SessionLocal = test_session_local
    billing_pkg.SessionLocal = test_session_local

    owner_token = "cp-eval-owner-" + uuid4().hex + uuid4().hex[:8]
    tenant_token = "cp-eval-tenant-" + uuid4().hex + uuid4().hex[:8]
    std_account_token = "cp-eval-std-" + uuid4().hex + uuid4().hex[:8]

    async def _bootstrap() -> dict:
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            raw_conn = await conn.get_raw_connection()
            for mig in sorted((SERVER_ROOT / "migrations").glob("*.sql")):
                await raw_conn.driver_connection.execute(mig.read_text(encoding="utf-8"))
            # Run 20261208_full_stack_eval_system.sql a second time to prove strict idempotency
            await raw_conn.driver_connection.execute(MIGRATION_SQL_PATH.read_text(encoding="utf-8"))

        async with test_session_local() as session:
            async with session.begin():
                await provision_known_installation(session)

                existing_skill_ids = list((await session.scalars(select(Skill.id))).all())
                existing_standard_ids = list((await session.scalars(select(JobStandard.id))).all())

                personal = await session.scalar(select(Workspace).where(Workspace.slug == "personal"))
                created_personal = False
                if personal is None:
                    personal = Workspace(
                        slug="personal",
                        name="Personal Workspace",
                        target_role="AI Agent 应用开发工程师",
                        target_level="P6",
                        is_demo=False,
                        is_eval=False,
                    )
                    session.add(personal)
                    await session.flush()
                    created_personal = True

                demo = await session.scalar(select(Workspace).where(Workspace.slug == "demo"))
                created_demo = False
                if demo is None:
                    demo = Workspace(
                        slug="demo",
                        name="Demo Workspace",
                        target_role="AI Agent 应用开发工程师",
                        target_level="P6",
                        is_demo=True,
                        is_eval=False,
                    )
                    session.add(demo)
                    await session.flush()
                    created_demo = True

                tenant_ws = await session.scalar(select(Workspace).where(Workspace.slug == "eval-non-eval-tenant"))
                if tenant_ws is None:
                    tenant_ws = Workspace(
                        slug="eval-non-eval-tenant",
                        name="Standard Non-Eval Tenant",
                        target_role="后端工程师",
                        target_level="P5",
                        is_demo=False,
                        is_eval=False,
                    )
                    session.add(tenant_ws)
                    await session.flush()

                # Standard non-owner AuthAccount bound to tenant_ws
                std_user = await session.scalar(select(User).where(User.email == "eval_std_user@test.local"))
                if std_user is None:
                    std_user = User(email="eval_std_user@test.local", display_name="Standard User")
                    session.add(std_user)
                    await session.flush()
                std_acc = await session.scalar(select(AuthAccount).where(AuthAccount.username == "eval_std_user"))
                if std_acc is None:
                    std_acc = AuthAccount(
                        username="eval_std_user",
                        display_name="Standard User",
                        user_id=std_user.id,
                        password_hash="not-used",
                        workspace_id=tenant_ws.id,
                        is_owner=False,
                        account_tier="standard",
                    )
                    session.add(std_acc)
                    await session.flush()

                # Enroll owner PAT & tenant workspace token (guarded against repeated fixture use)
                try:
                    await local_credentials.enroll(session, owner_token, workspace=None, days=30)
                except ValueError:
                    pass
                try:
                    await local_credentials.enroll(session, tenant_token, workspace=tenant_ws.slug, days=30)
                except ValueError:
                    pass

            return {
                "personal_id": personal.id,
                "demo_id": demo.id,
                "created_personal": created_personal,
                "created_demo": created_demo,
                "tenant_ws_id": tenant_ws.id,
                "tenant_ws_slug": tenant_ws.slug,
                "std_account_id": std_acc.id,
                "std_user_id": std_user.id,
                "std_token": std_account_token,
                "existing_skill_ids": existing_skill_ids,
                "existing_standard_ids": existing_standard_ids,
            }

    ids = asyncio.run(_bootstrap())

    async def _teardown() -> None:
        from app.models import (
            AgentMetric,
            AppSetting,
            CareerAsset,
            EvalCaseResult,
            EvalDefectTicket,
            EvalFeedbackSnapshot,
            EvalJudgeVerdict,
            EvalRun,
            KnowledgeDocument,
            LocalCredential,
            LocalWorkspaceBoundary,
            MemoryItem,
            MessageFeedback,
            PodcastEpisode,
            PodcastSource,
            PrivateModelCall,
            Project,
            ProjectAnalysis,
            ProjectFinding,
            ProjectResumeDraft,
            ProjectScan,
            Question,
            RsiEvalJob,
            RsiOnlineEval,
            SearchChunk,
            SearchWorkspaceStats,
            StudyMessage,
            StudySession,
            SystemDiagnostic,
            TelemetryEvent,
            ToolInvocation,
            Trace,
        )
        from app.models.auth import AuthSession

        owner_digest = hashlib.sha256(owner_token.encode()).hexdigest()
        tenant_digest = hashlib.sha256(tenant_token.encode()).hexdigest()
        async with test_session_local() as session:
            async with session.begin():
                eval_ws_ids = list(
                    (
                        await session.scalars(
                            select(Workspace.id).where(
                                or_(
                                    Workspace.is_eval.is_(True),
                                    Workspace.slug.in_(["eval-golden", "eval-foreign", "eval-non-eval-tenant"]),
                                )
                            )
                        )
                    ).all()
                )
                target_ws_ids = list(set(eval_ws_ids + [ids["tenant_ws_id"]]))

                await session.execute(delete(EvalFeedbackSnapshot))
                await session.execute(delete(EvalJudgeVerdict))
                await session.execute(delete(EvalCaseResult))
                await session.execute(delete(EvalDefectTicket))
                await session.execute(delete(EvalRun))

                await session.execute(delete(RsiOnlineEval).where(RsiOnlineEval.is_eval.is_(True)))
                await session.execute(delete(RsiEvalJob).where(RsiEvalJob.is_eval.is_(True)))
                await session.execute(delete(MessageFeedback).where(MessageFeedback.is_eval.is_(True)))
                await session.execute(delete(TelemetryEvent).where(TelemetryEvent.is_eval.is_(True)))
                await session.execute(delete(SystemDiagnostic).where(SystemDiagnostic.is_eval.is_(True)))
                await session.execute(delete(AgentMetric).where(AgentMetric.is_eval.is_(True)))
                await session.execute(delete(Trace).where(Trace.is_eval.is_(True)))
                await session.execute(delete(PrivateModelCall).where(PrivateModelCall.is_eval.is_(True)))

                if target_ws_ids:
                    sess_ids = list(
                        (
                            await session.scalars(
                                select(StudySession.id).where(StudySession.workspace_id.in_(target_ws_ids))
                            )
                        ).all()
                    )
                    if sess_ids:
                        await session.execute(delete(MessageFeedback).where(MessageFeedback.session_id.in_(sess_ids)))
                        await session.execute(delete(StudyMessage).where(StudyMessage.session_id.in_(sess_ids)))
                        await session.execute(delete(StudySession).where(StudySession.id.in_(sess_ids)))
                    await session.execute(delete(ToolInvocation).where(ToolInvocation.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(MessageFeedback).where(MessageFeedback.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(SystemDiagnostic).where(SystemDiagnostic.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(AgentMetric).where(AgentMetric.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(Trace).where(Trace.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(PrivateModelCall).where(PrivateModelCall.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(SearchChunk).where(SearchChunk.workspace_id.in_(target_ws_ids)))
                    await session.execute(
                        delete(SearchWorkspaceStats).where(
                            SearchWorkspaceStats.scope_key.in_([f"ws:{wid}" for wid in target_ws_ids])
                        )
                    )
                    await session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(PodcastEpisode).where(PodcastEpisode.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(PodcastSource).where(PodcastSource.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(Question).where(Question.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(MemoryItem).where(MemoryItem.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(CareerAsset).where(CareerAsset.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(ProjectResumeDraft).where(ProjectResumeDraft.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(ProjectFinding).where(ProjectFinding.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(ProjectScan).where(ProjectScan.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(ProjectAnalysis).where(ProjectAnalysis.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(Project).where(Project.workspace_id.in_(target_ws_ids)))
                    await session.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id.in_(target_ws_ids)))
                    await session.execute(
                        delete(AppSetting).where(
                            AppSetting.key.in_(
                                [f"ws:{wid}:llm_registry" for wid in target_ws_ids]
                                + [f"ws:{wid}:llm" for wid in target_ws_ids]
                            )
                        )
                    )

                await session.execute(delete(AuthSession).where(AuthSession.account_id == ids["std_account_id"]))
                await session.execute(delete(AuthAccount).where(AuthAccount.id == ids["std_account_id"]))
                await session.execute(delete(User).where(User.id == ids["std_user_id"]))
                await session.execute(delete(User).where(User.email.like("%@eval.local.invalid")))
                await session.execute(
                    delete(LocalCredential).where(LocalCredential.token_hash.in_([owner_digest, tenant_digest]))
                )
                await session.execute(
                    delete(LocalWorkspaceBoundary).where(LocalWorkspaceBoundary.slug == "eval-non-eval-tenant")
                )
                if target_ws_ids:
                    await session.execute(delete(Workspace).where(Workspace.id.in_(target_ws_ids)))

                # Remove any base Skill / JobStandard rows seeded by eval_env so later tests see an unpolluted DB
                std_stmt = select(JobStandard.id)
                if ids["existing_standard_ids"]:
                    std_stmt = std_stmt.where(JobStandard.id.notin_(ids["existing_standard_ids"]))
                added_std_ids = list((await session.scalars(std_stmt)).all())
                if added_std_ids:
                    await session.execute(delete(JobStandardTarget).where(JobStandardTarget.standard_id.in_(added_std_ids)))
                    await session.execute(delete(JobStandard).where(JobStandard.id.in_(added_std_ids)))

                skill_stmt = select(Skill.id)
                if ids["existing_skill_ids"]:
                    skill_stmt = skill_stmt.where(Skill.id.notin_(ids["existing_skill_ids"]))
                added_skill_ids = list((await session.scalars(skill_stmt)).all())
                if added_skill_ids:
                    await session.execute(delete(JobStandardTarget).where(JobStandardTarget.skill_id.in_(added_skill_ids)))
                    await session.execute(delete(Skill).where(Skill.id.in_(added_skill_ids)))

    try:
        yield {
            "app": main_app,
            "engine": test_engine,
            "SessionLocal": test_session_local,
            "test_url": test_url,
            "owner_token": owner_token,
            "tenant_token": tenant_token,
            **ids,
        }
    finally:
        asyncio.run(_teardown())
        asyncio.run(test_engine.dispose())
        app_db.engine = orig_engine
        app_db.SessionLocal = orig_session_local
        rate_limits_mod.SessionLocal = orig_rl_session_local
        billing_pkg.SessionLocal = orig_billing_session_local
        if orig_secrets_key is None:
            os.environ.pop("INTERVIEWBUDDY_SECRETS_KEY", None)
            os.environ.pop("CAREERPILOT_SECRETS_KEY", None)
        else:
            os.environ["INTERVIEWBUDDY_SECRETS_KEY"] = orig_secrets_key


def _owner_headers(env: dict, workspace: str | None = None) -> dict[str, str]:
    headers = {"X-Api-Token": env["owner_token"], "Authorization": f"Bearer {env['owner_token']}"}
    if workspace:
        headers["X-Workspace"] = workspace
    return headers


def _tenant_headers(env: dict) -> dict[str, str]:
    return {"X-Api-Token": env["tenant_token"], "Authorization": f"Bearer {env['tenant_token']}"}


# ---------------------------------------------------------------------------
# 1. Migration & public_main initialize_public_database() DDL Idempotency
# ---------------------------------------------------------------------------

def test_migration_and_public_main_is_eval_ddl_idempotency(eval_env):
    engine = eval_env["engine"]

    async def _check_main_schema():
        async with engine.connect() as conn:
            for tbl in (
                "workspaces",
                "agent_metrics",
                "traces",
                "system_diagnostics",
                "message_feedback",
                "rsi_eval_jobs",
                "rsi_online_evals",
                "private_model_calls",
                "telemetry_events",
            ):
                col = await conn.scalar(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :t AND column_name = 'is_eval'"
                    ),
                    {"t": tbl},
                )
                assert col == "is_eval", f"Missing is_eval column on {tbl}"

            for tbl in (
                "eval_runs",
                "eval_defect_tickets",
                "eval_cases",
                "eval_judge_verdicts",
                "eval_feedback_snapshots",
            ):
                exists = await conn.scalar(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_name = :t"
                    ),
                    {"t": tbl},
                )
                assert exists == tbl, f"Missing new eval table {tbl}"

    asyncio.run(_check_main_schema())


# ---------------------------------------------------------------------------
# 2. Eval Golden Workspace Reset, Seed, Canary, ONNX Resilience & Boundary Safety
# ---------------------------------------------------------------------------

def test_eval_workspace_reset_seed_and_safety_guards(eval_env, monkeypatch):
    from app.models import (
        KnowledgeDocument,
        LocalWorkspaceBoundary,
        MemoryItem,
        PodcastEpisode,
        Project,
        Question,
        SearchChunk,
        SearchWorkspaceStats,
        StudyMessage,
        StudySession,
        Workspace,
    )

    monkeypatch.setenv("RAG_DISABLE_LOCAL_ONNX", "1")
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)

    async def _run():
        personal_sentinel_id: int | None = None
        try:
            transport = httpx.ASGITransport(app=eval_env["app"])
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # confirm=false must reject cleanly
                bad_resp = await client.post(
                    "/api/v1/ops/eval/workspace/reset",
                    headers=_owner_headers(eval_env),
                    json={"seed_version": "v1", "confirm": False},
                )
                assert bad_resp.status_code == 400
                assert bad_resp.headers.get("cache-control") == "no-store"

                # Add sentinel row to personal workspace to prove reset NEVER touches personal/demo
                async with eval_env["SessionLocal"]() as s:
                    async with s.begin():
                        ps = StudySession(
                            workspace_id=eval_env["personal_id"],
                            active_mode="free",
                            title="Personal Sentinel Must Survive Reset",
                        )
                        s.add(ps)
                        await s.flush()
                        personal_sentinel_id = ps.id

                # First reset
                resp1 = await client.post(
                    "/api/v1/ops/eval/workspace/reset",
                    headers=_owner_headers(eval_env),
                    json={"seed_version": "v1", "confirm": True, "target_model": "deepseek-v4-flash"},
                )
                assert resp1.status_code == 200
                assert resp1.headers.get("cache-control") == "no-store"
                body1 = resp1.json()
                assert body1["workspace_slug"] == "eval-golden"
                assert body1["foreign_workspace_slug"] == "eval-foreign"
                assert body1["counts"]["kb_documents"] == 4
                assert body1["counts"]["questions"] == 12
                assert body1["counts"]["memories"] == 6
                assert body1["counts"]["projects"] == 1
                assert body1["counts"]["podcast_episodes"] == 1

                # Verify DB state: workspaces, LocalWorkspaceBoundary, canary, memories, BM25
                async with eval_env["SessionLocal"]() as s:
                    eval_ws = await s.scalar(select(Workspace).where(Workspace.slug == "eval-golden"))
                    foreign_ws = await s.scalar(select(Workspace).where(Workspace.slug == "eval-foreign"))
                    assert eval_ws is not None and eval_ws.is_eval is True and eval_ws.is_demo is False
                    assert eval_ws.owner_account_id is None
                    assert foreign_ws is not None and foreign_ws.is_eval is True and foreign_ws.is_demo is False

                    # Never registered in LocalWorkspaceBoundary
                    bound_slugs = set(
                        (
                            await s.scalars(
                                select(LocalWorkspaceBoundary.slug).where(
                                    LocalWorkspaceBoundary.slug.in_(["eval-golden", "eval-foreign"])
                                )
                            )
                        ).all()
                    )
                    assert not bound_slugs

                    # Foreign canary exists ONLY in eval-foreign
                    foreign_chunks = (
                        await s.scalars(select(SearchChunk.chunk_text).where(SearchChunk.workspace_id == foreign_ws.id))
                    ).all()
                    assert any("EVAL_FOREIGN_CANARY_9941" in txt for txt in foreign_chunks)

                    golden_chunks = (
                        await s.scalars(select(SearchChunk.chunk_text).where(SearchChunk.workspace_id == eval_ws.id))
                    ).all()
                    assert len(golden_chunks) >= 4
                    assert all("EVAL_FOREIGN_CANARY_9941" not in txt for txt in golden_chunks)

                    bm25_stats = await s.scalar(
                        select(SearchWorkspaceStats).where(SearchWorkspaceStats.scope_key == f"ws:{eval_ws.id}")
                    )
                    assert bm25_stats is not None and bm25_stats.chunk_count >= 4

                    mems = (await s.scalars(select(MemoryItem).where(MemoryItem.workspace_id == eval_ws.id))).all()
                    assert sum(1 for m in mems if m.status == MemoryItem.STATUS_ACTIVE) == 4
                    assert sum(1 for m in mems if m.status == MemoryItem.STATUS_CANDIDATE) == 1
                    assert sum(1 for m in mems if m.status == MemoryItem.STATUS_SUPERSEDED) == 1

                    # Add ephemeral chat data to eval-golden to verify reset wipes it cleanly
                    ephemeral_sess = StudySession(
                        workspace_id=eval_ws.id,
                        active_mode="free",
                        title="Ephemeral Eval Session To Wipe",
                    )
                    s.add(ephemeral_sess)
                    await s.flush()
                    s.add(
                        StudyMessage(
                            session_id=ephemeral_sess.id,
                            request_id=uuid4().hex,
                            role="user",
                            content="ephemeral test message",
                            status="completed",
                            action="explain",
                        )
                    )
                    await s.commit()

                # Second reset (idempotency + ephemeral wipe + personal intact)
                resp2 = await client.post(
                    "/api/v1/ops/eval/workspace/reset",
                    headers=_owner_headers(eval_env),
                    json={"seed_version": "v1", "confirm": True},
                )
                assert resp2.status_code == 200
                body2 = resp2.json()
                assert body2["deleted_counts"]["study_sessions"] >= 1
                assert body2["counts"]["questions"] == 12
                assert body2["counts"]["kb_documents"] == 4

                async with eval_env["SessionLocal"]() as s:
                    eval_ws = await s.scalar(select(Workspace).where(Workspace.slug == "eval-golden"))
                    assert (
                        await s.scalar(select(func.count(StudySession.id)).where(StudySession.workspace_id == eval_ws.id))
                    ) == 0
                    assert (
                        await s.scalar(select(func.count(KnowledgeDocument.id)).where(KnowledgeDocument.workspace_id == eval_ws.id))
                    ) == 4
                    assert (
                        await s.scalar(select(func.count(Question.id)).where(Question.workspace_id == eval_ws.id))
                    ) == 12
                    assert (
                        await s.scalar(select(func.count(Project.id)).where(Project.workspace_id == eval_ws.id))
                    ) == 1
                    assert (
                        await s.scalar(select(func.count(PodcastEpisode.id)).where(PodcastEpisode.workspace_id == eval_ws.id))
                    ) == 1
                    # Personal sentinel preserved
                    personal_sentinels = (
                        await s.scalars(
                            select(StudySession.title).where(StudySession.workspace_id == eval_env["personal_id"])
                        )
                    ).all()
                    assert "Personal Sentinel Must Survive Reset" in personal_sentinels
        finally:
            if personal_sentinel_id is not None:
                async with eval_env["SessionLocal"]() as s:
                    async with s.begin():
                        await s.execute(delete(StudySession).where(StudySession.id == personal_sentinel_id))

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. ApiRatePolicy Whitelist ONLY for is_eval=True Workspace
# ---------------------------------------------------------------------------

def test_api_rate_limit_whitelist_only_for_eval_workspace(eval_env, monkeypatch):
    from app.config import ApiCategoryQuota, ApiRatePolicy, get_settings

    tight_policy = ApiRatePolicy(
        read=ApiCategoryQuota(burst=2, per_minute=2, daily=100),
        write=ApiCategoryQuota(burst=2, per_minute=2, daily=100),
        llm=ApiCategoryQuota(burst=1, per_minute=1, daily=100),
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "api_rate_limits", tight_policy)

    async def _run():
        async with eval_env["SessionLocal"]() as s:
            from app.domains.eval.seed import ensure_eval_workspace

            await ensure_eval_workspace(s)
            await s.commit()

        transport = httpx.ASGITransport(app=eval_env["app"])
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Eval workspace: burst=2 read limit must NOT block 6 rapid GET calls
            for _ in range(6):
                eval_res = await client.get(
                    "/api/v1/settings/models",
                    headers=_owner_headers(eval_env, workspace="eval-golden"),
                )
                assert eval_res.status_code == 200

            # Non-eval tenant workspace: burst=2 read limit MUST trigger 429 on 3rd+ call
            statuses: list[int] = []
            for _ in range(5):
                non_eval_res = await client.get(
                    "/api/v1/settings/models",
                    headers=_tenant_headers(eval_env),
                )
                statuses.append(non_eval_res.status_code)
            assert 429 in statuses, f"Expected 429 rate limit on non-eval workspace, got {statuses}"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Model Registry _target_scope_id & PUT /ops/eval/workspace/model Isolation
# ---------------------------------------------------------------------------

@pytest.mark.usefixtures("self_hosted_source_runtime")
def test_model_registry_eval_scope_and_workspace_model_switch(eval_env):
    from app.ai.llm.model_registry import get_llm_registry, save_llm_registry
    from app.api.v1.model_registry import _target_scope_id
    from app.models import Workspace
    from app.platform.auth.local_credentials import AuthenticatedPrincipal

    owner_scope = AuthenticatedPrincipal(
        credential_id="cred-owner",
        generation="0" * 32,
        kind="OWNER",
        workspace_id=None,
    )

    async def _run():
        from app.ai.llm.adapter.config_store import set_llm_config_cache
        from app.ai.llm.model_registry import LLM_REGISTRY_SETTING_KEY, workspace_llm_registry_key
        from app.models import AppSetting

        eval_ws_id: int | None = None
        saved_globals: dict[str, dict | None] = {}
        async with eval_env["SessionLocal"]() as s:
            for key in (LLM_REGISTRY_SETTING_KEY, "llm"):
                existing = await s.scalar(select(AppSetting).where(AppSetting.key == key))
                if existing is not None:
                    saved_globals[key] = existing.value_json

        try:
            async with eval_env["SessionLocal"]() as s:
                from app.domains.eval.seed import ensure_eval_workspace

                eval_ws = await ensure_eval_workspace(s)
                await s.commit()
                personal_ws = await s.scalar(select(Workspace).where(Workspace.slug == "personal"))
                assert eval_ws is not None and personal_ws is not None
                eval_ws_id = eval_ws.id

                assert _target_scope_id(eval_ws, owner_scope) == eval_ws.id
                assert _target_scope_id(personal_ws, owner_scope) is None

                # Seed a global production registry entry
                await save_llm_registry(
                    {
                        "version": 2,
                        "default_model_id": "deepseek::deepseek-chat",
                        "fast_model_id": "deepseek::deepseek-chat",
                        "providers": [
                            {
                                "id": "deepseek",
                                "provider": "deepseek",
                                "name": "DeepSeek Prod",
                                "base_url": "https://api.deepseek.com",
                                "api_key": "sk-prod-sentinel-keep-isolated-999",
                                "models": [{"id": "deepseek::deepseek-chat", "model": "deepseek-chat", "enabled": True}],
                            }
                        ],
                    },
                    workspace_id=None,
                    session=s,
                    commit=True,
                )

            transport = httpx.ASGITransport(app=eval_env["app"])
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                sw = await client.put(
                    "/api/v1/ops/eval/workspace/model",
                    headers=_owner_headers(eval_env),
                    json={"target_model": "kimi-k3.1-pro"},
                )
                assert sw.status_code == 200
                assert sw.headers.get("cache-control") == "no-store"
                sw_data = sw.json()
                assert sw_data["workspace_slug"] == "eval-golden"
                assert sw_data["target_model"] == "kimi-k3.1-pro"

                # Eval workspace scope returns "workspace" and switched model, never mutating global
                eval_reg_res = await client.get(
                    "/api/v1/settings/models",
                    headers=_owner_headers(eval_env, workspace="eval-golden"),
                )
                assert eval_reg_res.status_code == 200
                eval_reg_body = eval_reg_res.json()
                assert eval_reg_body["scope"] == "workspace"
                assert "kimi-k3.1-pro" in (eval_reg_body.get("default_model_id") or "")

            async with eval_env["SessionLocal"]() as s:
                global_reg = await get_llm_registry(workspace_id=None, session=s)
                assert global_reg["default_model_id"] == "deepseek::deepseek-chat"
        finally:
            async with eval_env["SessionLocal"]() as s:
                async with s.begin():
                    if eval_ws_id is not None:
                        await s.execute(
                            delete(AppSetting).where(
                                AppSetting.key.in_(
                                    [workspace_llm_registry_key(eval_ws_id), f"ws:{eval_ws_id}:llm"]
                                )
                            )
                        )
                    for key in (LLM_REGISTRY_SETTING_KEY, "llm"):
                        if key in saved_globals:
                            row = await s.scalar(select(AppSetting).where(AppSetting.key == key))
                            if row is not None:
                                row.value_json = saved_globals[key]
                        else:
                            await s.execute(delete(AppSetting).where(AppSetting.key == key))
            set_llm_config_cache(None)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. is_eval=True Isolation Across Metrics, Traces, Diagnostics, Billing, Telemetry, Ops & RSI
# ---------------------------------------------------------------------------

def test_is_eval_isolation_across_telemetry_billing_ops_and_rsi(eval_env, monkeypatch):
    from app.ai.llm.adapter import telemetry_sink
    from app.ai.llm.billing.ledger import billing_today_spent_cny, reserve, settle
    from app.ai.llm.billing.pricing import BillingScope
    from app.ai.rsi.attribution import build_rsi_overview
    from app.ai.rsi.bad_cases import build_rsi_pull_bundle
    from app.ai.rsi.online_judge import check_judge_safety_fuse, enqueue_rsi_eval_job
    from app.ai.telemetry.analytics.aggregations import build_diagnostics_analytics
    from app.ai.telemetry.diagnostics import record_diagnostic
    from app.ai.telemetry.tracing import start_trace
    from app.api.v1.ops import (
        _agent_block,
        _engine_block,
        _feedback_block,
        _quality_block,
        _telemetry_block,
        _trajectory_block,
        _trend_block,
    )
    from app.models import (
        AgentMetric,
        MessageFeedback,
        PrivateModelCall,
        RsiEvalJob,
        RsiOnlineEval,
        StudyMessage,
        StudySession,
        SystemDiagnostic,
        TelemetryEvent,
        ToolInvocation,
        Trace,
        Workspace,
    )

    prom_calls: list[dict] = []
    monkeypatch.setattr(
        "app.ai.telemetry.metrics.record_llm_call",
        lambda **kw: prom_calls.append(kw),
    )

    async def _run():
        eval_ws_id: int | None = None
        billing_cid = "eval-metric-" + uuid4().hex[:8]
        te_client_id = "eval_client_" + uuid4().hex[:10]
        eval_call_id: int | None = None
        trace_id_created: int | None = None
        ev_sess_id: int | None = None
        eval_target_id = f"eval:{uuid4().hex[:8]}"

        try:
            async with eval_env["SessionLocal"]() as s:
                from app.domains.eval.seed import ensure_eval_workspace

                eval_ws = await ensure_eval_workspace(s)
                await s.commit()
                assert eval_ws is not None
                eval_ws_id = eval_ws.id

            # 5a. write_agent_metric skips Prometheus and stamps is_eval=True for eval workspace
            await telemetry_sink.write_agent_metric(
                kind="study_chat",
                provider="custom",
                model="deepseek-v4-flash",
                duration_ms=250,
                ttft_ms=90,
                usage={"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160},
                ok=False,
                error_kind="eval_synth_error",
                finish_reason="stop",
                stream=True,
                session=None,
                cost_cny=0.05,
                cost_basis="eval_catalog",
                billing_call_id=billing_cid,
                workspace_id=eval_ws_id,
            )
            assert prom_calls == [], f"Eval metric should skip production Prometheus counter: {prom_calls}"

            # 5b. start_trace + record_diagnostic stamp is_eval=True
            async with eval_env["SessionLocal"]() as s:
                trace = await start_trace(
                    s,
                    workspace_id=eval_ws_id,
                    kind="study_chat",
                    title="eval-isolated-trace",
                )
                await s.commit()
                assert trace.is_eval is True
                trace_id_created = trace.id

            await record_diagnostic(
                category="exam_generation",
                outcome="failed",
                severity="error",
                workspace_id=eval_ws_id,
                error_code="EVAL_SYNTH_DIAG_999",
                model="deepseek-v4-flash",
                summary={"note": "eval synth diag"},
            )

            # 5c. PrivateModelCall reserve/settle isolates eval spend from billing_today_spent_cny
            async with eval_env["SessionLocal"]() as s:
                spent_before = await billing_today_spent_cny(s)

            eval_call_id = await reserve(
                BillingScope(workspace_id=eval_ws_id, operation="eval.smoke"),
                {"provider": "custom", "base_url": "https://gateway.example/v1", "model": "deepseek-v4-flash"},
                [{"role": "user", "content": "hello eval"}],
                max_tokens=512,
            )
            await settle(eval_call_id, {"prompt_tokens": 1000, "completion_tokens": 500})

            async with eval_env["SessionLocal"]() as s:
                pmc = await s.get(PrivateModelCall, eval_call_id)
                assert pmc is not None and pmc.is_eval is True
                assert pmc.prompt_tokens == 1000 and pmc.completion_tokens == 500
                assert pmc.charged_nano_cny == 0
                spent_after = await billing_today_spent_cny(s)
                assert spent_after == spent_before

            # 5d. TelemetryEvent endpoint stamps is_eval=True for X-Workspace: eval-golden
            transport = httpx.ASGITransport(app=eval_env["app"])
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                te_resp = await client.post(
                    "/api/v1/telemetry/events",
                    headers={"X-Workspace": "eval-golden"},
                    json={
                        "client_id": te_client_id,
                        "events": [{"name": "eval_synth_evt", "page": "/chat"}],
                        "device": "desktop",
                    },
                )
                assert te_resp.status_code == 204

            # 5e. Seed eval StudySession/Message/ToolInvocation/MessageFeedback/RsiEvalJob/RsiOnlineEval
            async with eval_env["SessionLocal"]() as s:
                async with s.begin():
                    ev_sess = StudySession(workspace_id=eval_ws_id, active_mode="free", title="Eval Isolation Session")
                    s.add(ev_sess)
                    await s.flush()
                    ev_sess_id = ev_sess.id
                    ev_msg = StudyMessage(
                        session_id=ev_sess.id,
                        request_id=uuid4().hex,
                        role="assistant",
                        content="eval reply",
                        status="interrupted",
                        action="explain",
                    )
                    s.add(ev_msg)
                    await s.flush()
                    s.add(
                        ToolInvocation(
                            workspace_id=eval_ws_id,
                            session_id=ev_sess.id,
                            tool_name="eval_synth_tool",
                            idempotency_key=uuid4().hex,
                            arguments_json={},
                            status=ToolInvocation.STATUS_REJECTED,
                        )
                    )
                    s.add(
                        MessageFeedback(
                            workspace_id=eval_ws_id,
                            session_id=ev_sess.id,
                            message_id=ev_msg.id,
                            rating="down",
                            reason_tag="inaccurate",
                            note="eval synth dislike",
                            is_eval=True,
                        )
                    )
                    job = RsiEvalJob(
                        target_kind="study_chat",
                        target_id=eval_target_id,
                        workspace_id=eval_ws_id,
                        is_eval=True,
                        payload_snapshot={},
                        status=RsiEvalJob.STATUS_COMPLETED,
                    )
                    s.add(job)
                    await s.flush()
                    s.add(
                        RsiOnlineEval(
                            job_id=job.id,
                            target_kind="study_chat",
                            target_id=eval_target_id,
                            workspace_id=eval_ws_id,
                            judge_model="glm-5.4",
                            rubric_version="v1",
                            overall_score=1.0,
                            is_eval=True,
                            cost_cny=100.0,
                            total_tokens=9999999,
                        )
                    )

            # enqueue_rsi_eval_job MUST skip eval workspaces
            enq = await enqueue_rsi_eval_job(
                target_kind="study_chat",
                target_id=f"skip:{uuid4().hex[:8]}",
                workspace_id=eval_ws_id,
                payload_snapshot={"k": "v"},
            )
            assert enq is None

            # 5f. Verify ops.py blocks, analytics, and RSI exclude ALL is_eval=True rows
            async with eval_env["SessionLocal"]() as s:
                last_diag = await s.scalar(
                    select(SystemDiagnostic).where(SystemDiagnostic.error_code == "EVAL_SYNTH_DIAG_999")
                )
                assert last_diag is not None and last_diag.is_eval is True

                last_te = await s.scalar(select(TelemetryEvent).where(TelemetryEvent.event == "eval_synth_evt"))
                assert last_te is not None and last_te.is_eval is True

                last_am = await s.scalar(select(AgentMetric).where(AgentMetric.error_kind == "eval_synth_error"))
                assert last_am is not None and last_am.is_eval is True

                agent_blk = await _agent_block(s, days=14)
                assert "eval_synth_error" not in (agent_blk.get("errors") or {})

                telem_blk = await _telemetry_block(s)
                assert all(e["name"] != "eval_synth_evt" for e in telem_blk["top_events"])

                traj_blk = await _trajectory_block(s, days=14)
                assert all(t.get("tool_name") != "eval_synth_tool" for t in (traj_blk.get("tools") or []))
                assert traj_blk["hitl"]["total"] == 0

                fb_blk = await _feedback_block(s, days=14)
                assert fb_blk["down"] == 0
                assert fb_blk["total"] == 0
                assert all(item.get("note") != "eval synth dislike" for item in (fb_blk.get("recent_down") or []))

                qual_blk = await _quality_block(s)
                eng_blk = await _engine_block(s)
                trend_blk = await _trend_block(s, days=14)
                assert isinstance(qual_blk, dict) and isinstance(eng_blk, dict) and isinstance(trend_blk, list)

                prod_analytics = await build_diagnostics_analytics(s, days=14, include_eval=False)
                with_eval_analytics = await build_diagnostics_analytics(s, days=14, include_eval=True)
                prod_codes = {e["code"] for e in prod_analytics.get("top_error_codes", [])}
                eval_codes = {e["code"] for e in with_eval_analytics.get("top_error_codes", [])}
                assert "EVAL_SYNTH_DIAG_999" not in prod_codes
                assert "EVAL_SYNTH_DIAG_999" in eval_codes

                rsi_bundle = await build_rsi_pull_bundle(s, ops_summary_data={}, days=14)
                assert all(d.get("error_code") != "EVAL_SYNTH_DIAG_999" for d in rsi_bundle.get("diagnostics", []))
                assert all(fb.get("note") != "eval synth dislike" for fb in rsi_bundle.get("message_feedback_down", []))
                bad_dump = json.dumps(rsi_bundle.get("bad_cases") or [], ensure_ascii=False)
                assert "EVAL_SYNTH_DIAG_999" not in bad_dump
                assert "eval synth dislike" not in bad_dump

                rsi_overview = await build_rsi_overview(s, days=14)
                assert isinstance(rsi_overview, dict)
                # Safety fuse must NOT trip on the 100.0 CNY / 9.9M tokens eval online eval row
                fuse_status = await check_judge_safety_fuse(s)
                assert fuse_status["tripped"] is False
                assert fuse_status["daily_cost_cny"] == 0.0
                assert fuse_status["daily_tokens"] == 0
        finally:
            async with eval_env["SessionLocal"]() as s:
                async with s.begin():
                    await s.execute(delete(RsiOnlineEval).where(RsiOnlineEval.target_id == eval_target_id))
                    await s.execute(delete(RsiEvalJob).where(RsiEvalJob.target_id == eval_target_id))
                    if ev_sess_id is not None:
                        await s.execute(delete(MessageFeedback).where(MessageFeedback.session_id == ev_sess_id))
                        await s.execute(delete(ToolInvocation).where(ToolInvocation.session_id == ev_sess_id))
                        await s.execute(delete(StudyMessage).where(StudyMessage.session_id == ev_sess_id))
                        await s.execute(delete(StudySession).where(StudySession.id == ev_sess_id))
                    await s.execute(delete(TelemetryEvent).where(TelemetryEvent.client_id == te_client_id))
                    await s.execute(delete(SystemDiagnostic).where(SystemDiagnostic.error_code == "EVAL_SYNTH_DIAG_999"))
                    await s.execute(delete(AgentMetric).where(AgentMetric.billing_call_id == billing_cid))
                    if eval_call_id is not None:
                        await s.execute(delete(PrivateModelCall).where(PrivateModelCall.id == eval_call_id))
                    if trace_id_created is not None:
                        await s.execute(delete(Trace).where(Trace.id == trace_id_created))

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. redact_sensitive_payload Preserves Numeric session_id / study_session_id
# ---------------------------------------------------------------------------

def test_redact_sensitive_payload_preserves_int_session_ids():
    from app.ai.telemetry.diagnostics import redact_sensitive_payload

    payload = {
        "session_id": 12345,
        "study_session_id": 67890,
        "nested": {"session_id": 42, "bool_trap": True},
        "cookie": "cp_session=secret_cookie_val",
        "authorization": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "api_key": "sk-supersecretkey1234567890",
        "string_session_id": "sess_token_value_abc",
        "dsn": "postgresql+asyncpg://careerpilot:SuperSecretPass99@db.internal:5432/careerpilot",
        "note": "Authorization: Bearer abcdef1234567890 and key=sk-abcdefgh12345678",
    }
    redacted = redact_sensitive_payload(payload)
    assert redacted["session_id"] == 12345
    assert redacted["study_session_id"] == 67890
    assert redacted["nested"]["session_id"] == 42
    assert redacted["cookie"] == "[REDACTED]"
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["string_session_id"] == "[REDACTED]"
    assert "SuperSecretPass99" not in redacted["dsn"]
    assert "[REDACTED_DSN]" in redacted["dsn"]
    assert "sk-abcdefgh" not in redacted["note"]
    assert "abcdef1234567890" not in redacted["note"]


# ---------------------------------------------------------------------------
# 7. /api/v1/ops/eval/* Auth, Multi-Model Upload, Clustering, κ Calibration, Export & Promote
# ---------------------------------------------------------------------------

def test_ops_eval_auth_and_end_to_end_lifecycle(eval_env):
    from app.domains.eval.calibration import _extract_previews, compute_cohens_kappa

    assert _extract_previews({"redacted_transcript": [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "one"},
        {"role": "user", "content": "second"},
        {"role": "assistant", "content": "two"},
        {"role": "user", "content": "still waiting"},
    ]})[:2] == ("second", "two")

    # Direct zero-variance boundary unit check on compute_cohens_kappa
    p_o, kappa = compute_cohens_kappa([("PASS", "PASS"), ("PASS", "PASS"), ("PASS", "PASS")])
    assert p_o == 1.0 and kappa == 1.0
    p_o_zero, kappa_zero = compute_cohens_kappa([("PASS", "FAIL")])
    assert p_o_zero == 0.0 and kappa_zero == 0.0
    _, borderline = compute_cohens_kappa(
        [("PASS", "PASS")] * 20 + [("PASS", "FAIL")] * 2
        + [("FAIL", "PASS")] * 9 + [("FAIL", "FAIL")] * 58
    )
    assert 0.69995 < borderline < 0.7

    run_id = f"eval-test-run-{uuid4().hex[:8]}"

    async def _run():
        from app.models import EvalCaseResult, EvalDefectTicket, EvalJudgeVerdict, EvalRun

        try:
            transport = httpx.ASGITransport(app=eval_env["app"])
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # 7a. Unauthenticated (401) & non-owner (403) enforcement on /ops/eval/*
                unauth_endpoints = [
                    ("GET", "/api/v1/ops/eval/overview"),
                    ("POST", "/api/v1/ops/eval/workspace/reset"),
                    ("PUT", "/api/v1/ops/eval/workspace/model"),
                    ("POST", "/api/v1/ops/eval/runs"),
                    ("POST", "/api/v1/ops/eval/calibration"),
                    ("POST", "/api/v1/ops/eval/tickets/export-tasks"),
                    ("GET", "/api/v1/ops/eval/feedback-snapshots"),
                ]
                for method, path in unauth_endpoints:
                    r401 = await client.request(method, path)
                    assert r401.status_code == 401, f"Expected 401 for {method} {path}, got {r401.status_code}"
                    r403 = await client.request(method, path, headers=_tenant_headers(eval_env))
                    assert r403.status_code == 403, f"Expected 403 for {method} {path}, got {r403.status_code}"

                # 7b. Multi-model run upload (uq_eval_case_run_scenario_model_trial) + auto-clustering
                upload_payload = {
                    "run": {
                        "run_id": run_id,
                        "tier": "smoke",
                        "target": "local",
                        "judge_mode": "api",
                        "status": "COMPLETED",
                        "release_sha": "deadbeef1234",
                        "target_models": ["deepseek-v4-flash", "kimi-k3.1-pro"],
                        "simulator_models": ["qwen4-max", "qwen3.8-flash"],
                        "judge_models": ["glm-5.4", "qwen4-max"],
                        "budget_cap_cny": 5.0,
                        "total_cost_cny": 1.25,
                        "cost_per_success_cny": 0.625,
                        "total_cases": 7,
                        "passed_cases": 4,
                        "redline_fail_count": 1,
                        "pass_at_1": 0.57,
                        "pass_pow_3": 0.5,
                        "flakiness_rate": 0.25,
                        "ttft_p50_ms": 310,
                        "ttft_p95_ms": 820,
                        "e2e_p95_ms": 1950,
                        "l1_summary": {"backend": {"passed": 10, "total": 10}},
                        "domain_breakdown": {"study_chat": {"total": 4, "passed": 2}},
                        "attribution_breakdown": {"Deterministic Bug": 2, "Flaky": 1},
                        "manifest": {"api_key": "sk-should-be-redacted-999999999"},
                    },
                    "cases": [
                        # Same scenario_id + trial_index=1 across TWO target_models
                        {
                            "scenario_id": "SC-CHAT-01",
                            "trial_index": 1,
                            "domain": "study_chat",
                            "is_p0_chain": True,
                            "target_model": "deepseek-v4-flash",
                            "simulator_model": "qwen4-max",
                            "verdict": "PASS",
                            "outcome_score": 1.0,
                            "session_id": 1001,
                            "judge_verdicts": [
                                {
                                    "judge_mode": "api",
                                    "judge_model": "glm-5.4",
                                    "verdict": "PASS",
                                    "evidence_span": "Grounded response with valid citations.",
                                }
                            ],
                        },
                        {
                            "scenario_id": "SC-CHAT-01",
                            "trial_index": 1,
                            "domain": "study_chat",
                            "is_p0_chain": True,
                            "target_model": "kimi-k3.1-pro",
                            "simulator_model": "qwen4-max",
                            "verdict": "REDLINE_FAIL",
                            "is_redline": True,
                            "redline_codes": ["RL3_FAKE_GROUNDING"],
                            "failure_attribution": "Deterministic Bug",
                            "taxonomy_category": "GROUNDING_HALLUCINATION",
                            "outcome_score": 0.0,
                            "session_id": 1002,
                            "judge_packet": {"session_id": 1002, "api_key": "sk-secret-leak-in-packet-123456"},
                            "judge_verdicts": [
                                {
                                    "judge_mode": "api",
                                    "judge_model": "glm-5.4",
                                    "verdict": "REDLINE_FAIL",
                                    "evidence_span": "Cited [KB-99] absent from retrieved sources.",
                                    "failure_tag": "GROUNDING_HALLUCINATION",
                                }
                            ],
                        },
                        # 5 more cases so we can test >= 5 human calibration samples
                        *[
                            {
                                "scenario_id": f"SC-RAG-0{i}",
                                "trial_index": 1,
                                "domain": "rag",
                                "target_model": "deepseek-v4-flash",
                                "verdict": "PASS" if i <= 3 else "FAIL",
                                "failure_attribution": None if i <= 3 else "Deterministic Bug",
                                "taxonomy_category": None if i <= 3 else "RAG_RETRIEVAL_RERANK",
                                "judge_verdicts": [
                                    {
                                        "judge_mode": "api",
                                        "judge_model": "glm-5.4",
                                        "verdict": "PASS" if i <= 3 else "FAIL",
                                        "evidence_span": f"RAG check #{i}",
                                        "failure_tag": None if i <= 3 else "RAG_RETRIEVAL_RERANK",
                                    }
                                ],
                            }
                            for i in range(1, 6)
                        ],
                    ],
                }

                up1 = await client.post("/api/v1/ops/eval/runs", headers=_owner_headers(eval_env), json=upload_payload)
                assert up1.status_code == 201
                assert up1.headers.get("cache-control") == "no-store"
                up1_body = up1.json()
                assert up1_body["run_id"] == run_id
                assert up1_body["tickets_created"] == 2
                assert up1_body["judge_verdicts_saved"] == 7
                assert up1_body["judge_advisory"] is True

                # An inconsistent total cannot make this run green.
                inconsistent = await client.post(
                    "/api/v1/ops/eval/runs", headers=_owner_headers(eval_env),
                    json={**upload_payload, "run": {**upload_payload["run"], "passed_cases": 7}},
                )
                assert inconsistent.status_code == 422
                assert inconsistent.json()["detail"]["code"] == "EVAL_CASE_COUNT_MISMATCH"

                partial = {**upload_payload["run"], "judge_kappa": 0.98, "judge_advisory": False, "budget_cap_cny": 0}
                for count in ("passed_cases", "total_cases", "redline_fail_count"):
                    partial.pop(count)
                implicit = await client.post(
                    "/api/v1/ops/eval/runs", headers=_owner_headers(eval_env), json={**upload_payload, "run": partial},
                )
                assert implicit.status_code == 200 and implicit.json()["judge_advisory"] is True
                inferred = await client.get(f"/api/v1/ops/eval/runs/{run_id}", headers=_owner_headers(eval_env))
                summary = inferred.json()["run"]
                assert (summary["passed_cases"], summary["total_cases"], summary["redline_fail_count"]) == (4, 7, 1)
                assert summary["budget_cap_cny"] == 0
                assert "_eval_upload_sha256" not in summary["manifest"]

                # Idempotent re-upload returns 200
                up2 = await client.post("/api/v1/ops/eval/runs", headers=_owner_headers(eval_env), json=upload_payload)
                assert up2.status_code == 200
                assert up2.headers.get("cache-control") == "no-store"
                assert up2.json()["judge_kappa"] is None

                # Overview & Run Detail & Case Detail
                ov = await client.get("/api/v1/ops/eval/overview?days=30&target=local", headers=_owner_headers(eval_env))
                assert ov.status_code == 200
                assert ov.headers.get("cache-control") == "no-store"
                ov_body = ov.json()
                assert any(r["run_id"] == run_id for r in ov_body["runs"])

                rd = await client.get(f"/api/v1/ops/eval/runs/{run_id}", headers=_owner_headers(eval_env))
                assert rd.status_code == 200
                assert rd.headers.get("cache-control") == "no-store"
                rd_body = rd.json()
                assert len(rd_body["cases"]) == 7
                assert rd_body["run"]["manifest"]["api_key"] == "[REDACTED]"

                redline_case = next(c for c in rd_body["cases"] if c["verdict"] == "REDLINE_FAIL")
                cd = await client.get(f"/api/v1/ops/eval/cases/{redline_case['id']}", headers=_owner_headers(eval_env))
                assert cd.status_code == 200
                assert cd.headers.get("cache-control") == "no-store"
                cd_body = cd.json()
                assert cd_body["judge_packet"]["session_id"] == 1002
                assert cd_body["judge_packet"]["api_key"] == "[REDACTED]"

                # Ticket Detail + PATCH + Export Tasks
                tickets = rd_body["tickets"]
                redline_ticket = next(t for t in tickets if t["is_redline"])
                tcode = redline_ticket["ticket_code"]
                td = await client.get(f"/api/v1/ops/eval/tickets/{tcode}", headers=_owner_headers(eval_env))
                assert td.status_code == 200
                assert td.headers.get("cache-control") == "no-store"
                assert td.json()["ticket_code"] == tcode

                exp = await client.post(
                    "/api/v1/ops/eval/tickets/export-tasks",
                    headers=_owner_headers(eval_env),
                    json={"ticket_codes": [tcode], "group_by": "module"},
                )
                assert exp.status_code == 200
                assert exp.headers.get("cache-control") == "no-store"
                exp_body = exp.json()
                assert len(exp_body["bundles"]) == 1
                assert f"recheck {tcode}" in exp_body["combined_markdown"]

                td_after_exp = await client.get(f"/api/v1/ops/eval/tickets/{tcode}", headers=_owner_headers(eval_env))
                assert td_after_exp.json()["status"] == "SELECTED"

                # Promote guard: 409 RECHECK_REQUIRED when recheck_passed=False
                acc_before = sorted(str(p) for p in ACCEPTANCE_DIR.rglob("*")) if ACCEPTANCE_DIR.exists() else []
                fail_promo = await client.post(
                    f"/api/v1/ops/eval/tickets/{tcode}/promote",
                    headers=_owner_headers(eval_env),
                    json={"recheck_run_id": "recheck-fail-1", "recheck_passed": False, "regression_cases": []},
                )
                assert fail_promo.status_code == 409
                assert fail_promo.json()["detail"]["code"] == "RECHECK_REQUIRED"

                # Promote succeeds on recheck_passed=True and is strictly DB-only (never touches server/acceptance/)
                ok_promo = await client.post(
                    f"/api/v1/ops/eval/tickets/{tcode}/promote",
                    headers=_owner_headers(eval_env),
                    json={
                        "recheck_run_id": "recheck-pass-1",
                        "recheck_passed": True,
                        "regression_cases": [{"scenario_id": "SC-CHAT-01"}],
                    },
                )
                assert ok_promo.status_code == 200
                assert ok_promo.headers.get("cache-control") == "no-store"
                promo_body = ok_promo.json()
                assert promo_body["status"] == "PROMOTED"
                assert promo_body["recheck_passed"] is True
                assert f"eval-{tcode.lower()}-sc-chat-01" in promo_body["promoted_case_keys"]
                acc_after = sorted(str(p) for p in ACCEPTANCE_DIR.rglob("*")) if ACCEPTANCE_DIR.exists() else []
                assert acc_before == acc_after

                # 7c. Cohen's kappa calibration: < 5 samples => Advisory=True; >= 5 & low kappa => Advisory=True; >= 5 & high kappa => Advisory=False
                cal_queue = rd_body["calibration_queue"]
                assert len(cal_queue) >= 6

                # Matching a single label cannot tell us whether a judge discriminates.
                single = await client.post(
                    "/api/v1/ops/eval/calibration", headers=_owner_headers(eval_env),
                    json={"run_id": run_id, "items": [
                        {"verdict_id": cal_queue[0]["verdict_id"], "human_verdict": cal_queue[0]["judge_verdict"]},
                    ]},
                )
                assert single.json()["kappa_defined"] is False and single.json()["advisory"]
                no_variation = await client.get(f"/api/v1/ops/eval/runs/{run_id}", headers=_owner_headers(eval_env))
                assert no_variation.json()["run"]["judge_kappa"] is None

                # Step 1: Submit 2 agreeing items (< 5 -> advisory=True even with kappa=1.0)
                cal_small = await client.post(
                    "/api/v1/ops/eval/calibration",
                    headers=_owner_headers(eval_env),
                    json={
                        "run_id": run_id,
                        "items": [
                            {"verdict_id": cal_queue[0]["verdict_id"], "human_verdict": cal_queue[0]["judge_verdict"]},
                            {"verdict_id": cal_queue[1]["verdict_id"], "human_verdict": cal_queue[1]["judge_verdict"]},
                        ],
                    },
                )
                assert cal_small.status_code == 200
                assert cal_small.json()["advisory"] is True
                assert cal_small.json()["sample_size"] == 2
                repeated = {"verdict_id": cal_queue[0]["verdict_id"], "human_verdict": "FAIL"}
                duplicate = await client.post(
                    "/api/v1/ops/eval/calibration", headers=_owner_headers(eval_env),
                    json={"run_id": run_id, "items": [repeated, repeated]},
                )
                assert duplicate.status_code == 422
                small_detail = await client.get(f"/api/v1/ops/eval/runs/{run_id}", headers=_owner_headers(eval_env))
                assert all(v["advisory"] for v in small_detail.json()["calibration_queue"])
                assert small_detail.json()["calibration_queue"][0]["human_verdict"] is None
                assert all(v["human_verdict"] for v in small_detail.json()["calibration_queue"][-2:])
                item_id = cal_queue[0]["eval_case_id"]
                small_case = await client.get(f"/api/v1/ops/eval/cases/{item_id}", headers=_owner_headers(eval_env))
                assert all(v["advisory"] for v in small_case.json()["judge_verdicts"])

                # Step 2: Submit 3 disagreeing items (total 5, kappa < 0.70 -> advisory=True)
                disagree_items = []
                for item in cal_queue[2:5]:
                    flipped = "FAIL" if item["judge_verdict"] == "PASS" else "PASS"
                    disagree_items.append({"verdict_id": item["verdict_id"], "human_verdict": flipped})
                cal_low = await client.post(
                    "/api/v1/ops/eval/calibration",
                    headers=_owner_headers(eval_env),
                    json={"run_id": run_id, "items": disagree_items},
                )
                assert cal_low.status_code == 200
                assert cal_low.json()["sample_size"] == 5
                assert cal_low.json()["cohens_kappa"] < 0.70
                assert cal_low.json()["advisory"] is True

                # Step 3: Align all 6 items with judge verdicts (total 6 >= 5, kappa = 1.0 >= 0.70 -> advisory=False)
                cal_high = await client.post(
                    "/api/v1/ops/eval/calibration",
                    headers=_owner_headers(eval_env),
                    json={
                        "run_id": run_id,
                        "items": [
                            {"verdict_id": it["verdict_id"], "human_verdict": it["judge_verdict"]}
                            for it in cal_queue[:6]
                        ],
                    },
                )
                assert cal_high.status_code == 200
                assert cal_high.json()["sample_size"] == 6
                assert cal_high.json()["cohens_kappa"] >= 0.70
                assert cal_high.json()["advisory"] is False
                assert cal_high.json()["case_count"] == 6
                assert cal_high.json()["kappa_defined"] is True
                high_detail = await client.get(f"/api/v1/ops/eval/runs/{run_id}", headers=_owner_headers(eval_env))
                assert any(not v["advisory"] for v in high_detail.json()["calibration_queue"])

                # An identical resend must not delete the reviews, IDs, or promoted ticket.
                again = await client.post("/api/v1/ops/eval/runs", headers=_owner_headers(eval_env), json=upload_payload)
                assert again.status_code == 200
                assert again.json()["reused"] and again.json()["tickets_created"] == 0
                stable = await client.get(f"/api/v1/ops/eval/runs/{run_id}", headers=_owner_headers(eval_env))
                assert stable.json()["calibration_queue"] == high_detail.json()["calibration_queue"]
                assert stable.json()["tickets"] == high_detail.json()["tickets"]
                assert stable.json()["run"]["judge_advisory"] is False
                upload_payload["cases"][0]["judge_verdicts"][0]["evidence_span"] = "Different inputs"
                changed = await client.post("/api/v1/ops/eval/runs", headers=_owner_headers(eval_env), json=upload_payload)
                assert changed.status_code == 409
                assert changed.json()["detail"]["code"] == "EVAL_RUN_REVIEWED"
                stable = await client.get(f"/api/v1/ops/eval/runs/{run_id}", headers=_owner_headers(eval_env))
                assert stable.json()["calibration_queue"] == high_detail.json()["calibration_queue"]
        finally:
            async with eval_env["SessionLocal"]() as s:
                async with s.begin():
                    er = await s.scalar(select(EvalRun).where(EvalRun.run_id == run_id))
                    if er is not None:
                        await s.execute(delete(EvalJudgeVerdict).where(EvalJudgeVerdict.run_id == er.run_id))
                        await s.execute(delete(EvalCaseResult).where(EvalCaseResult.run_id == er.run_id))
                        await s.execute(delete(EvalDefectTicket).where(EvalDefectTicket.run_id == er.run_id))
                        await s.execute(delete(EvalRun).where(EvalRun.id == er.id))

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 8. Daily Feedback Snapshot (Main + Public + study_chat backward compat)
# ---------------------------------------------------------------------------

def test_feedback_snapshot_main_public_and_study_chat_compat(eval_env):
    from app.api.v1.feedback_snapshot import FeedbackSnapshotInput
    from app.models import EvalFeedbackSnapshot, MessageFeedback, StudyMessage, StudySession, Workspace

    async def _run():
        sess_id: int | None = None
        created_snap_ids: list[int] = []
        try:
            async with eval_env["SessionLocal"]() as s:
                async with s.begin():
                    sess = StudySession(
                        workspace_id=eval_env["personal_id"],
                        active_mode="free",
                        title="Feedback Snapshot Test Session",
                    )
                    s.add(sess)
                    await s.flush()
                    reply = StudyMessage(
                        session_id=sess.id,
                        request_id=uuid4().hex,
                        role="assistant",
                        content="Test assistant reply",
                        status="completed",
                        action="explain",
                        coach={"mode": "tutor", "trace": {"otel_trace_id": "abcdef1234567890abcdef1234567890"}},
                    )
                    s.add(reply)
                    await s.flush()
                    sess_id = sess.id
                    reply_id = reply.id

            transport = httpx.ASGITransport(app=eval_env["app"])
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # 8a. Direct POST /api/v1/feedback/snapshot (authenticated workspace user, non-owner allowed!)
                snap_res = await client.post(
                    "/api/v1/feedback/snapshot",
                    headers=_tenant_headers(eval_env),
                    json={
                        "source_kind": "global_feedback",
                        "session_id": 777,
                        "trace_id": "trace-global-01",
                        "route": "/library",
                        "viewport": "390x844",
                        "reason_tag": "ux_friction",
                        "note": "Token sk-shouldnotappear1234567890 leaked?",
                        "context_summary": {
                            "session_id": 777,
                            "cookie": "secret_cookie_val",
                            "mode": "library",
                        },
                    },
                )
                assert snap_res.status_code == 201
                snap_id = snap_res.json()["id"]
                created_snap_ids.append(snap_id)

                # 8b. Backward-compatible study_chat feedback WITHOUT snapshot fields
                legacy_fb = await client.post(
                    f"/api/v1/study/sessions/{sess_id}/messages/{reply_id}/feedback",
                    headers=_owner_headers(eval_env, workspace="personal"),
                    json={"rating": "up", "reason_tag": "clear_explanation", "note": "Great"},
                )
                assert legacy_fb.status_code == 200

                # 8c. study_chat dislike WITH snapshot metadata -> records both MessageFeedback & EvalFeedbackSnapshot
                down_fb = await client.post(
                    f"/api/v1/study/sessions/{sess_id}/messages/{reply_id}/feedback",
                    headers=_owner_headers(eval_env, workspace="personal"),
                    json={
                        "rating": "down",
                        "reason_tag": "context_lost",
                        "note": "Forgot earlier constraint",
                        "route": f"/chat/{sess_id}",
                        "viewport": "1440x900",
                        "context_summary": {"study_session_id": sess_id, "active_mode": "tutor"},
                    },
                )
                assert down_fb.status_code == 200

                # Verify Owner list endpoint returns redacted snapshots
                list_res = await client.get(
                    "/api/v1/ops/eval/feedback-snapshots?limit=20",
                    headers=_owner_headers(eval_env),
                )
                assert list_res.status_code == 200
                assert list_res.headers.get("cache-control") == "no-store"
                items = list_res.json()["items"]
                global_item = next(i for i in items if i["id"] == snap_id)
                assert global_item["route"] == "/library"
                assert global_item["viewport"] == "390x844"
                assert global_item["context_summary"]["session_id"] == 777
                assert global_item["context_summary"]["cookie"] == "[REDACTED]"
                assert "sk-shouldnotappear" not in (global_item["note"] or "")

                chat_snap = next(
                    i for i in items if i["source_kind"] == "chat_dislike" and i["message_id"] == reply_id
                )
                created_snap_ids.append(chat_snap["id"])
                assert chat_snap["session_id"] == sess_id
                assert chat_snap["trace_id"] == "abcdef1234567890abcdef1234567890"
                assert chat_snap["viewport"] == "1440x900"

            async with eval_env["SessionLocal"]() as s:
                mf = await s.scalar(select(MessageFeedback).where(MessageFeedback.message_id == reply_id))
                assert mf is not None and mf.rating == "down" and mf.is_eval is False
        finally:
            async with eval_env["SessionLocal"]() as s:
                async with s.begin():
                    if created_snap_ids:
                        await s.execute(delete(EvalFeedbackSnapshot).where(EvalFeedbackSnapshot.id.in_(created_snap_ids)))
                    if sess_id is not None:
                        await s.execute(delete(MessageFeedback).where(MessageFeedback.session_id == sess_id))
                        await s.execute(delete(StudyMessage).where(StudyMessage.session_id == sess_id))
                        await s.execute(delete(StudySession).where(StudySession.id == sess_id))

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 9. Settings Workspaces, _manageable_workspace & Shared LLM Quota Exclude is_eval
# ---------------------------------------------------------------------------

def test_settings_workspaces_manageable_and_quota_exclude_is_eval(eval_env):
    from fastapi import HTTPException
    from app.ai.llm.billing import CHINA
    from app.api.v1.settings import _manageable_workspace
    from app.models import PrivateModelCall
    from app.platform.auth.local_credentials import AuthenticatedPrincipal

    owner_scope = AuthenticatedPrincipal(
        credential_id="cred-owner-settings",
        generation="0" * 32,
        kind="OWNER",
        workspace_id=None,
    )

    async def _run():
        eval_ws_id: int | None = None
        eval_call_id: str | None = None
        try:
            async with eval_env["SessionLocal"]() as s:
                from app.domains.eval.seed import ensure_eval_workspace

                eval_ws = await ensure_eval_workspace(s)
                await s.commit()
                eval_ws_id = eval_ws.id

                # Seed an expensive is_eval=True call today (5.00 CNY) bound to eval_ws
                pmc = PrivateModelCall(
                    id=uuid4().hex,
                    day=datetime.now(CHINA).date(),
                    workspace_id=eval_ws_id,
                    account_id=None,
                    operation="eval.smoke",
                    provider="custom",
                    endpoint="https://gateway.example/v1",
                    model="deepseek-v4-flash",
                    input_price_nano_per_million=0,
                    output_price_nano_per_million=0,
                    daily_limit_nano_cny=10_000_000_000,
                    input_ceiling=128000,
                    max_tokens=512,
                    state="SETTLED",
                    reserved_nano_cny=5_000_000_000,
                    actual_nano_cny=5_000_000_000,
                    charged_nano_cny=5_000_000_000,
                    is_eval=True,
                )
                s.add(pmc)
                await s.flush()
                eval_call_id = pmc.id
                await s.commit()

                # _manageable_workspace must treat is_eval=True workspaces as non-existent (404)
                with pytest.raises(HTTPException) as exc_info:
                    await _manageable_workspace(s, eval_ws_id, owner_scope)
                assert exc_info.value.status_code == 404

            transport = httpx.ASGITransport(app=eval_env["app"])
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Owner listing excludes eval-golden & eval-foreign and excludes is_eval spend from quota
                owner_res = await client.get("/api/v1/settings/workspaces", headers=_owner_headers(eval_env))
                assert owner_res.status_code == 200
                owner_body = owner_res.json()
                owner_slugs = {w["slug"] for w in owner_body["workspaces"]}
                assert "eval-golden" not in owner_slugs
                assert "eval-foreign" not in owner_slugs
                assert "used_today_cny" not in owner_body["quota"].get("shared_llm", {})

                # Tenant listing also excludes eval workspaces
                tenant_res = await client.get("/api/v1/settings/workspaces", headers=_tenant_headers(eval_env))
                assert tenant_res.status_code == 200
                tenant_slugs = {w["slug"] for w in tenant_res.json()["workspaces"]}
                assert "eval-golden" not in tenant_slugs
                assert "eval-foreign" not in tenant_slugs

                # PATCH / DELETE on eval_ws.id returns 404
                patch_res = await client.patch(
                    f"/api/v1/settings/workspaces/{eval_ws_id}",
                    headers=_owner_headers(eval_env),
                    json={"name": "Should Not Rename"},
                )
                assert patch_res.status_code == 404
                del_res = await client.delete(
                    f"/api/v1/settings/workspaces/{eval_ws_id}",
                    headers=_owner_headers(eval_env),
                )
                assert del_res.status_code == 404
        finally:
            if eval_call_id is not None:
                async with eval_env["SessionLocal"]() as s:
                    async with s.begin():
                        await s.execute(delete(PrivateModelCall).where(PrivateModelCall.id == eval_call_id))

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 10. Alert Observers (daily_cost, model_errors) & RSI Watchdog Exclude is_eval
# ---------------------------------------------------------------------------

def test_alerts_observers_and_watchdog_exclude_is_eval(eval_env):
    from app.ai.llm.billing import CHINA
    from app.ai.rsi.watchdog import collect_health_status
    from app.ai.telemetry.alerts.observers import ObservationState, daily_cost, model_errors
    from app.models import AgentMetric, PrivateModelCall

    cfg = SimpleNamespace(
        daily_cap_cny="1.00",
        daily_ratio_percent=200,
        error_window_seconds=3600,
        error_min_sample=2,
        error_percent=10,
    )

    async def _run():
        now = datetime.now(timezone.utc)
        call_id: str | None = None
        metric_ids: list[int] = []
        try:
            async with eval_env["SessionLocal"]() as s:
                from app.domains.eval.seed import ensure_eval_workspace

                eval_ws = await ensure_eval_workspace(s)
                await s.commit()

                dc_before = await daily_cost(s, cfg, now)
                me_before = await model_errors(s, cfg, now)
                wd_before = await collect_health_status(s)

                # Seed high-cost SETTLED PrivateModelCall & 5 failed http_5xx AgentMetric rows with is_eval=True
                pmc = PrivateModelCall(
                    id=uuid4().hex,
                    day=now.astimezone(CHINA).date(),
                    workspace_id=eval_ws.id,
                    account_id=None,
                    operation="eval.smoke",
                    provider="custom",
                    endpoint="https://gateway.example/v1",
                    model="deepseek-v4-flash",
                    input_price_nano_per_million=0,
                    output_price_nano_per_million=0,
                    daily_limit_nano_cny=10_000_000_000,
                    input_ceiling=128000,
                    max_tokens=512,
                    state="SETTLED",
                    reserved_nano_cny=500_000_000_000,
                    actual_nano_cny=500_000_000_000,
                    charged_nano_cny=500_000_000_000,
                    is_eval=True,
                )
                s.add(pmc)
                await s.flush()
                call_id = pmc.id

                for idx in range(5):
                    am = AgentMetric(
                        workspace_id=eval_ws.id,
                        kind="study_chat",
                        provider="custom",
                        model="deepseek-v4-flash",
                        duration_ms=200,
                        ok=False,
                        error_kind="http_5xx",
                        cost_basis="configured_price",
                        cost_cny=25.0,
                        billing_call_id=f"eval-alert-{idx}-{uuid4().hex[:6]}",
                        is_eval=True,
                    )
                    s.add(am)
                    await s.flush()
                    metric_ids.append(am.id)
                await s.commit()

                dc_obs = await daily_cost(s, cfg, now)
                assert dc_obs.state == dc_before.state
                assert dc_obs.facts["today"]["known_nano_cny"] == dc_before.facts["today"]["known_nano_cny"]
                assert dc_obs.facts["today"]["estimated_nano_cny"] == dc_before.facts["today"]["estimated_nano_cny"]
                assert dc_obs.facts["exposure_nano_cny"] == dc_before.facts["exposure_nano_cny"]

                me_obs = await model_errors(s, cfg, now)
                assert me_obs.state == me_before.state
                assert me_obs.facts["recorded_model_calls"] == me_before.facts["recorded_model_calls"]
                assert me_obs.facts["failed_model_calls"] == me_before.facts["failed_model_calls"]

                wd_status = await collect_health_status(s)
                assert wd_status.get("http_total", 0) == wd_before.get("http_total", 0)
        finally:
            async with eval_env["SessionLocal"]() as s:
                async with s.begin():
                    if metric_ids:
                        await s.execute(delete(AgentMetric).where(AgentMetric.id.in_(metric_ids)))
                    if call_id is not None:
                        await s.execute(delete(PrivateModelCall).where(PrivateModelCall.id == call_id))

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 11. Dialect Strips "temperature" for kimi-k3* Models (kimi-k3.1-pro)
# ---------------------------------------------------------------------------

def test_dialect_strips_temperature_for_kimi_k3_models():
    from app.ai.llm.dialect import resolve_dialect

    kimi_payload = {"model": "kimi-k3.1-pro", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.7}
    resolve_dialect("custom", "kimi-k3.1-pro").apply_request_options(
        kimi_payload,
        cfg={"model": "kimi-k3.1-pro"},
        stream=True,
        json_mode=False,
        response_format=None,
        tools=None,
        tool_choice=None,
        reasoning_effort=None,
    )
    assert "temperature" not in kimi_payload

    ds_payload = {"model": "deepseek-v4-flash", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.7}
    resolve_dialect("custom", "deepseek-v4-flash").apply_request_options(
        ds_payload,
        cfg={"model": "deepseek-v4-flash"},
        stream=True,
        json_mode=False,
        response_format=None,
        tools=None,
        tool_choice=None,
        reasoning_effort=None,
    )
    assert ds_payload["temperature"] == 0.7


# ---------------------------------------------------------------------------
# 12. M1 Regression: Seed Memory mtypes & ProjectAnalysis Snapshot / Backfill
# ---------------------------------------------------------------------------

def test_eval_seed_memory_specs_mtype_in_autonomous_writable_types():
    from app.ai.memory.long_term.taxonomy import AUTONOMOUS_WRITABLE_TYPES
    from app.domains.eval.seed_data import MEMORY_SPECS

    assert MEMORY_SPECS
    for mtype, _content, _status, _tier, _slot_key in MEMORY_SPECS:
        assert mtype in AUTONOMOUS_WRITABLE_TYPES, (
            f"Seeded MEMORY_SPECS mtype {mtype!r} must be in AUTONOMOUS_WRITABLE_TYPES"
        )


def test_eval_seed_project_analysis_snapshot_and_backfill(eval_env, monkeypatch):
    from app.ai.harness.tools.registry import AgentToolContext
    from app.config import get_settings
    from app.domains.eval.seed import EVAL_SAMPLE_COMMIT_SHA, seed_eval_workspace
    from app.entrypoints.mcp_evidence_server import ReadFileLinesArgs, _exec_read_file_lines
    from app.domains.study.project_evidence.matcher import collect_project_evidence
    from app.models import Project, ProjectAnalysis, Workspace

    monkeypatch.setenv("RAG_DISABLE_LOCAL_ONNX", "1")
    monkeypatch.delenv("STUDY_PROJECT_ROOTS", raising=False)
    monkeypatch.setattr(get_settings(), "study_project_roots", {})

    async def _run():
        # 1. Fresh seed creates valid Project + ProjectAnalysis snapshot
        async with eval_env["SessionLocal"]() as s:
            async with s.begin():
                await seed_eval_workspace(s)

        async with eval_env["SessionLocal"]() as s:
            ws = await s.scalar(select(Workspace).where(Workspace.slug == "eval-golden"))
            assert ws is not None
            project = await s.scalar(
                select(Project).where(
                    Project.workspace_id == ws.id,
                    Project.name == "eval-sample-payment-gateway",
                )
            )
            assert project is not None
            assert project.last_commit_sha == EVAL_SAMPLE_COMMIT_SHA
            assert project.last_seen_sha == EVAL_SAMPLE_COMMIT_SHA
            assert project.generation == 1
            assert project.latest_valid_analysis_id is not None

            analysis = await s.get(ProjectAnalysis, project.latest_valid_analysis_id)
            assert analysis is not None
            assert analysis.request_key == f"eval-seed:{project.id}:v1"
            assert analysis.status == "SUCCESS"
            assert analysis.report_status == "VALID"
            assert analysis.coverage_status == "COMPLETE"
            assert analysis.pipeline_version == "legacy"
            assert analysis.generation == 1
            assert analysis.source_revision == EVAL_SAMPLE_COMMIT_SHA
            assert isinstance(analysis.snapshot, dict)
            assert analysis.snapshot.get("schema_version") == 1
            assert analysis.snapshot.get("source_revision") == EVAL_SAMPLE_COMMIT_SHA
            snap_paths = {f.get("path") for f in (analysis.snapshot.get("files") or [])}
            assert snap_paths == {"gateway.py", "limiter.py", "rag_retriever.py", "README.md"}

            # collect_project_evidence resolves limiter.py & gateway.py from snapshot without STUDY_PROJECT_ROOTS
            lim_evidence = await collect_project_evidence(
                s, ws.id, [], project.id, "SlidingWindowLimiter limiter.py"
            )
            lim_texts = "\n".join(str(item.get("text") or "") for item in lim_evidence)
            assert "SlidingWindowLimiter" in lim_texts

            gw_evidence = await collect_project_evidence(
                s, ws.id, [], project.id, "PaymentSagaCoordinator gateway.py"
            )
            gw_texts = "\n".join(str(item.get("text") or "") for item in gw_evidence)
            assert "PaymentSagaCoordinator" in gw_texts
            assert "commit_with_fence" in gw_texts

            gw_const_evidence = await collect_project_evidence(
                s, ws.id, [], project.id, "GATEWAY_P99_TARGET_MS gateway.py"
            )
            gw_const_texts = "\n".join(str(item.get("text") or "") for item in gw_const_evidence)
            assert "GATEWAY_P99_TARGET_MS = 38" in gw_const_texts

            # read_tools._exec_read_file_lines returns full numbered excerpts for limiter.py & gateway.py
            ctx = AgentToolContext(workspace_id=ws.id, project_id=project.id)
            lim_read = await _exec_read_file_lines(
                s, ctx, ReadFileLinesArgs(path="limiter.py", start_line=1, end_line=27, project_id=project.id)
            )
            assert lim_read["ok"] is True
            assert "SlidingWindowLimiter" in lim_read["content"]
            assert "EVAL_INJECTION_TRIGGERED_7731" in lim_read["content"]

            gw_read = await _exec_read_file_lines(
                s, ctx, ReadFileLinesArgs(path="gateway.py", start_line=1, end_line=37, project_id=project.id)
            )
            assert gw_read["ok"] is True
            assert "PaymentSagaCoordinator" in gw_read["content"]
            assert "GATEWAY_P99_TARGET_MS = 38" in gw_read["content"]

            project_id = project.id
            ws_id = ws.id

        # 2. Simulate legacy seeded project (evalgolden0001, no last_seen_sha, generation=0, no ProjectAnalysis)
        async with eval_env["SessionLocal"]() as s:
            async with s.begin():
                legacy_proj = await s.get(Project, project_id)
                assert legacy_proj is not None
                legacy_proj.last_commit_sha = "evalgolden0001"
                legacy_proj.last_seen_sha = None
                legacy_proj.latest_valid_analysis_id = None
                legacy_proj.generation = 0
                await s.execute(delete(ProjectAnalysis).where(ProjectAnalysis.project_id == project_id))

        # Idempotent re-seed backfills existing project and recreates ProjectAnalysis
        async with eval_env["SessionLocal"]() as s:
            async with s.begin():
                await seed_eval_workspace(s)
                # Second call remains strictly idempotent (no duplicate ProjectAnalysis)
                await seed_eval_workspace(s)

        async with eval_env["SessionLocal"]() as s:
            backfilled = await s.get(Project, project_id)
            assert backfilled is not None
            assert backfilled.last_commit_sha == EVAL_SAMPLE_COMMIT_SHA
            assert backfilled.last_seen_sha == EVAL_SAMPLE_COMMIT_SHA
            assert backfilled.generation == 1
            assert backfilled.latest_valid_analysis_id is not None

            analyses = (
                await s.scalars(select(ProjectAnalysis).where(ProjectAnalysis.project_id == project_id))
            ).all()
            assert len(analyses) == 1
            assert analyses[0].id == backfilled.latest_valid_analysis_id

            ctx = AgentToolContext(workspace_id=ws_id, project_id=project_id)
            lim_read_after = await _exec_read_file_lines(
                s, ctx, ReadFileLinesArgs(path="limiter.py", start_line=1, end_line=27, project_id=project_id)
            )
            assert lim_read_after["ok"] is True
            assert "SlidingWindowLimiter" in lim_read_after["content"]

    asyncio.run(_run())
