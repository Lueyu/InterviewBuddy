"""TDD tests for Sub-project B Task 1:
- 8 all-industry taxonomy & 5 universal seniority tiers (zero static starter packs)
- `workspace_skills` per-workspace competency trees
- Lossless 1:1 clone migration for legacy workspaces preserving Evidence & SkillState
- Isolated custom dimensions & JD recalibration per workspace
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete, select

from app.main import app
from app.models import Evidence, JobStandard, JobStandardTarget, Skill, SkillState, User, Workspace
from app.models.auth import AuthAccount, AuthSession, AuthThrottle


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
    )


@pytest.mark.asyncio
async def test_industry_taxonomy_has_two_placeholders_and_legacy_fallback():
    from app.domains.bank.taxonomy import (
        INDUSTRIES,
        SENIORITY_LEVELS,
        get_industry_meta,
        normalize_industry_key,
    )

    assert len(INDUSTRIES) == 2
    expected_keys = {"tech_ai", "management_consulting"}
    assert {item["key"] for item in INDUSTRIES} == expected_keys
    assert len(SENIORITY_LEVELS) == 5

    tech = get_industry_meta("tech_ai")
    mc = get_industry_meta("management_consulting")
    assert tech["default_practical_format"] == "code"
    assert tech["show_repo_connector"] is True
    assert mc["default_practical_format"] == "case_proposal"
    assert mc["show_repo_connector"] is False

    # Backward compatibility: legacy `finance_consulting` maps cleanly to `management_consulting`
    assert normalize_industry_key("finance_consulting") == "management_consulting"
    assert get_industry_meta("finance_consulting")["key"] == "management_consulting"
    assert get_industry_meta("finance_consulting")["default_practical_format"] == "case_proposal"

    # Other historical industry keys smoothly fallback without raising errors
    for legacy_non_tech in (
        "finance",
        "product",
        "product_design",
        "marketing_sales",
        "public_education",
        "healthcare_bio",
        "medical",
        "hardware_supply",
        "corporate_functions",
        "law",
        "design",
    ):
        assert normalize_industry_key(legacy_non_tech) == "management_consulting"
        assert get_industry_meta(legacy_non_tech)["key"] == "management_consulting"

    for default_key in (None, "", "general", "unknown_future_key"):
        assert normalize_industry_key(default_key) == "tech_ai"
        assert get_industry_meta(default_key)["key"] == "tech_ai"


@pytest.mark.asyncio
async def test_legacy_workspace_clones_eight_skills_losslessly_and_preserves_evidence(db_session):
    from app.models.workspace_skill import WorkspaceSkill
    from app.domains.assessment.competency import recompute_skill_states
    from app.domains.bank.taxonomy import ensure_workspace_skills

    # Ensure at least 2 legacy AI skills + seed standard exist
    rag = (await db_session.execute(select(Skill).where(Skill.key == "rag"))).scalar_one_or_none()
    if rag is None:
        rag = Skill(key="rag", name="RAG 与知识检索", description="RAG", dimensions=["理论"])
        db_session.add(rag)
    agent = (await db_session.execute(select(Skill).where(Skill.key == "agent"))).scalar_one_or_none()
    if agent is None:
        agent = Skill(key="agent", name="Agent 架构与编排", description="Agent", dimensions=["理论"])
        db_session.add(agent)
    await db_session.flush()

    created_std = False
    std = (
        await db_session.execute(
            select(JobStandard).where(JobStandard.role == "AI Agent 应用开发工程师", JobStandard.is_seed.is_(True))
        )
    ).scalar_one_or_none()
    if std is None:
        created_std = True
        std = JobStandard(role="AI Agent 应用开发工程师", level="P6", version="seed-test", is_seed=True)
        db_session.add(std)
        await db_session.flush()
        db_session.add_all(
            [
                JobStandardTarget(standard_id=std.id, skill_id=rag.id, weight_pct=50, target_level=4.0),
                JobStandardTarget(standard_id=std.id, skill_id=agent.id, weight_pct=50, target_level=4.0),
            ]
        )
        await db_session.flush()

    legacy_ws = Workspace(
        slug=f"legacy-ai-{uuid4().hex[:8]}",
        name="Legacy AI Workspace",
        target_role="AI Agent 应用开发工程师",
        target_level="P6",
        industry_key="tech_ai",
        is_demo=False,
    )
    db_session.add(legacy_ws)
    await db_session.flush()

    # Record 3 independent valid EXAM_ANSWER evidences on `rag` BEFORE workspace_skills clone
    now = datetime.now(timezone.utc)
    for idx in range(1, 4):
        db_session.add(
            Evidence(
                short_code=f"EV-LEG-{uuid4().hex[:6]}-{idx}",
                workspace_id=legacy_ws.id,
                skill_id=rag.id,
                kind="EXAM_ANSWER",
                title=f"Q{idx}",
                grade="OBSERVED_UNCALIBRATED",
                support=0.0,
                occurred_at=now,
                meta={
                    "assessed": True,
                    "assessment_mode": "OFFICIAL",
                    "independent": True,
                    "assistance": {},
                    "question_id": 8000 + idx,
                    "canonical_question_id": 8000 + idx,
                    "exam_id": 900 + idx,
                    "exam_question_id": 9000 + idx,
                    "judge_version": "judge-v2",
                    "validation_status": "VALID",
                    "qtype": "open",
                    "score": 4.2,
                    "max_points": 5.0,
                },
            )
        )
    await db_session.commit()

    ws_skills = await ensure_workspace_skills(db_session, legacy_ws)
    keys = {ws_sk.key for ws_sk in ws_skills}
    assert "rag" in keys and "agent" in keys

    states = await recompute_skill_states(db_session, legacy_ws.id)
    rag_state = next(s for s in states if s.skill_id == rag.id)
    assert rag_state.evidence_coverage == 3
    assert rag_state.estimated_level == 4.2

    await db_session.execute(delete(WorkspaceSkill).where(WorkspaceSkill.workspace_id == legacy_ws.id))
    await db_session.execute(delete(Evidence).where(Evidence.workspace_id == legacy_ws.id))
    await db_session.execute(delete(SkillState).where(SkillState.workspace_id == legacy_ws.id))
    await db_session.execute(delete(Workspace).where(Workspace.id == legacy_ws.id))
    if created_std:
        await db_session.execute(delete(JobStandardTarget).where(JobStandardTarget.standard_id == std.id))
        await db_session.execute(delete(JobStandard).where(JobStandard.id == std.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_non_ai_workspace_gets_isolated_custom_competency_tree_without_polluting_other_workspaces(
    db_session,
):
    await db_session.rollback()
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthThrottle))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-%")))
    await db_session.commit()

    async with _client() as fin_c, _client() as edu_c:
        r1 = await fin_c.post(
            "/api/v1/auth/register",
            json={"username": "fin_candidate", "password": "SafePassword123"},
        )
        assert r1.status_code == 201
        fin_slug = r1.json()["workspace"]["slug"]

        # Legacy `finance_consulting` normalizes cleanly to `management_consulting`
        p1 = await fin_c.patch(
            "/api/v1/onboarding/state",
            headers={"X-Workspace": fin_slug},
            json={
                "action": "save_profile",
                "industry_key": "finance_consulting",
                "target_role": "管理咨询顾问",
                "target_level": "senior_3_5",
                "focus_domains": ["MECE 商业案例拆解", "财务三表与估值建模", "市场规模测算 (Sizing)"],
            },
        )
        assert p1.status_code == 409
        assert p1.json()["detail"]["code"] == "PACK_CREATION_FROZEN"
        # Seed legacy profile dimensions rather than creating a frozen industry through HTTP.
        from app.domains.bank.taxonomy import sync_workspace_skills_from_profile
        legacy_fin = await db_session.scalar(select(Workspace).where(Workspace.slug == fin_slug))
        legacy_fin.industry_key = "management_consulting"
        legacy_fin.pack_id = "management-consulting"
        await sync_workspace_skills_from_profile(db_session, legacy_fin, focus_domains=["MECE 商业案例拆解", "财务三表与估值建模", "市场规模测算 (Sizing)"])
        await db_session.commit()

        r2 = await edu_c.post(
            "/api/v1/auth/register",
            json={"username": "edu_candidate", "password": "SafePassword123"},
        )
        assert r2.status_code == 201
        edu_slug = r2.json()["workspace"]["slug"]
        frozen_edu = await edu_c.patch(
            "/api/v1/onboarding/state",
            headers={"X-Workspace": edu_slug},
            json={
                "action": "save_profile",
                "industry_key": "public_education",
                "target_role": "选调生综合岗",
                "target_level": "junior_1_3",
                "focus_domains": ["申论对策与公文写作", "组织协调与应急处突"],
            },
        )

        assert frozen_edu.status_code == 409
        legacy_edu = await db_session.scalar(select(Workspace).where(Workspace.slug == edu_slug))
        legacy_edu.industry_key = "management_consulting"
        legacy_edu.pack_id = "management-consulting"
        await sync_workspace_skills_from_profile(db_session, legacy_edu, focus_domains=["申论对策与公文写作", "组织协调与应急处突"])
        await db_session.commit()

        # Verify benchmark & profile for Finance candidate ONLY show Finance competency tree (sum weights = 100)
        bench_fin = await fin_c.get("/api/v1/benchmark", headers={"X-Workspace": fin_slug})
        assert bench_fin.status_code == 200
        fin_names = [row["skill"]["name"] for row in bench_fin.json()["rows"]]
        assert fin_names == ["MECE 商业案例拆解", "财务三表与估值建模", "市场规模测算 (Sizing)"]
        assert sum(row["weight_pct"] for row in bench_fin.json()["rows"]) == 100
        assert "RAG 与知识检索" not in fin_names

        # Verify Education candidate sees ONLY Civil Service competency tree
        prof_edu = await edu_c.get("/api/v1/profile", headers={"X-Workspace": edu_slug})
        assert prof_edu.status_code == 200
        edu_names = [d["name"] for d in prof_edu.json()["domains"]]
        assert edu_names == ["申论对策与公文写作", "组织协调与应急处突"]

    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-%")))
    await db_session.execute(delete(User).where(User.email.like("acct-%@accounts.local.invalid")))
    await db_session.commit()
