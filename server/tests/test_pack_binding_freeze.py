"""D1 boundaries use persisted workspace binding, never registry warm-up state."""
from types import SimpleNamespace
from uuid import uuid4
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from app.ai.packs import PackRegistry, resolve_pack_id_for_workspace
from app.ai.harness.registry import get_harness_registry
from app.main import app
from app.models import Exam, Question, Workspace

LEGACY_NON_AI = ("management_consulting", "management-consulting", "finance_consulting", "finance", "consulting",
                 "product_design", "product", "marketing_sales", "public_education", "healthcare_bio", "medical",
                 "hardware_supply", "corporate_functions", "law", "design")

def registries():
    cold, warm = PackRegistry(), PackRegistry()
    warm.load_default_packs()
    return cold, warm

@pytest.mark.parametrize("industry", LEGACY_NON_AI)
def test_legacy_default_binding_matches_existing_migration_in_both_registry_states(industry):
    ws = SimpleNamespace(pack_id="ai-engineering", industry_key=industry)
    before = vars(ws).copy()
    assert [resolve_pack_id_for_workspace(ws, registry=r) for r in registries()] == ["management-consulting"] * 2
    assert vars(ws) == before

@pytest.mark.parametrize("pack,industry", [("ai-engineering", "tech_ai"), ("ai-engineering", "general"),
    ("ai-engineering", "legacy_retail"), ("management-consulting", "tech_ai"), ("existing-custom", "finance")])
def test_explicit_and_non_consulting_history_are_not_reclassified(pack, industry):
    ws = SimpleNamespace(pack_id=pack, industry_key=industry)
    assert [resolve_pack_id_for_workspace(ws, registry=r) for r in registries()] == [pack] * 2
    # A pack ID supplied as a string is an explicit selection; legacy inference
    # only applies to a workspace object retaining both persisted fields.
    assert [resolve_pack_id_for_workspace("ai-engineering", industry_key="finance", registry=r)
            for r in registries()] == ["ai-engineering"] * 2

@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("stored_pack", ["custom.frozen", "custom.legacy"])
async def test_frozen_custom_pack_new_exam_is_rejected_before_creation(db_session, enrolled_default_owner, monkeypatch, warm, stored_pack):
    reg = PackRegistry()
    if warm:
        reg.load_default_packs()
    monkeypatch.setattr(get_harness_registry(), "packs", reg)
    ws = Workspace(slug="custom-freeze-" + uuid4().hex[:10], name="Frozen custom pack", industry_key="finance_consulting", pack_id=stored_pack)
    db_session.add(ws)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/exams", headers=headers, json={"kind": "bank_exam", "question_count": 1})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PACK_CREATION_FROZEN"
    assert await db_session.scalar(select(func.count(Exam.id)).where(Exam.workspace_id == ws.id)) == 0
    assert ws.industry_key == "finance_consulting" and ws.pack_id == stored_pack


@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [False, True])
async def test_active_consulting_pack_allows_new_exam_creation(db_session, enrolled_default_owner, monkeypatch, warm):
    reg = PackRegistry()
    if warm:
        reg.load_default_packs()
    monkeypatch.setattr(get_harness_registry(), "packs", reg)
    ws = Workspace(slug="consult-active-" + uuid4().hex[:10], name="Active consulting", industry_key="management_consulting", pack_id="management-consulting")
    db_session.add(ws)
    await db_session.flush()
    q = Question(
        workspace_id=ws.id,
        short_code="MC-" + uuid4().hex[:12],
        title="某零售品牌毛利下滑 MECE 拆解",
        qtype="case_proposal",
        topic="profitability",
        rubric={
            "points": [
                {
                    "title": "MECE 利润拆解",
                    "detail": "从收入与成本两端互斥穷举拆解毛利下滑来源。",
                }
            ]
        },
        answer_html="按收入与成本拆解。",
    )
    db_session.add(q)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/exams",
            headers=headers,
            json={"kind": "bank_exam", "question_count": 1, "question_ids": [q.id]},
        )
        assert response.status_code in (200, 201), response.text
        started = await client.post(f"/api/v1/exams/{response.json()['id']}/start", headers=headers)
    assert started.status_code == 200, started.text
    assert started.json()["questions"][0]["short_code"] == q.short_code

@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["settings", "onboarding"])
async def test_explicit_ai_selection_syncs_industry_and_allows_new_exam(db_session, enrolled_default_owner, entry):
    ws = Workspace(slug="explicit-ai-" + uuid4().hex[:10], name="Explicit choice", industry_key="finance_consulting")
    db_session.add(ws)
    await db_session.flush()
    q = Question(workspace_id=ws.id, short_code="AI-" + uuid4().hex[:12], title="Explain idempotency", qtype="mcq", topic="reliability", options=["Reuse one stable key", "Use a new key each retry"], rubric={"answer_index": 0, "max_points": 5}, answer_html="Use a stable key and persist the result.")
    db_session.add(q)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        url = "/api/v1/settings/workspace" if entry == "settings" else "/api/v1/onboarding/state"
        body = {"pack_id": "ai-engineering"}
        if entry == "onboarding":
            body["action"] = "save_profile"
        selected = await client.patch(url, headers=headers, json=body)
        assert selected.status_code == 200, selected.text
        await db_session.refresh(ws)
        assert ws.pack_id == "ai-engineering" and ws.industry_key == "tech_ai"
        created = await client.post("/api/v1/exams", headers=headers,
            json={"kind": "bank_exam", "question_count": 1, "question_ids": [q.id]})
        assert created.status_code in (200, 201), created.text
        started = await client.post(f"/api/v1/exams/{created.json()['id']}/start", headers=headers)
        assert started.status_code == 200, started.text
        assert started.json()["questions"][0]["short_code"] == q.short_code
