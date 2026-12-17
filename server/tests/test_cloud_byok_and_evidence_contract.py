"""TDD tests for Cloud Fernet BYOK persistence, RAG cloud-managed isolation, and L1/L2 50-line ProjectCard contract."""
from __future__ import annotations

import json
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.domains.project.card_import import import_project_card
from app.domains.project.card_schema import MAX_EXCERPT_LINES, parse_project_card_v1
from app.main import app
from app.models import AppSetting, Workspace
from app.platform.runtime.profile import get_profile_defaults


def _sample_card(*, excerpt: str | None = None, repeat_decisions: int = 1) -> dict:
    decisions = []
    for idx in range(repeat_decisions):
        ref = {"path": f"server/app/mod_{idx}.py", "line_start": 10, "line_end": 55}
        if excerpt is not None:
            ref["excerpt"] = excerpt
        decisions.append(
            {
                "title": f"Architecture decision {idx}",
                "rationale": "Bounded retry and idempotency handling",
                "tradeoff": "Extra state check per turn",
                "citations": [ref],
                "provenance": "repository_observation",
            }
        )
    max_lines = len(excerpt.splitlines()) if excerpt else 0
    return {
        "card_id": "card_edge_50_test",
        "schema_version": "project-card.v1",
        "phase": "deep",
        "generated_at": "2026-12-17T09:00:00Z",
        "repo": {
            "name": "agent-interview",
            "commit_sha": "abc1234567890",
            "branch": "dev",
            "languages": ["python"],
            "file_count": 42,
            "symbol_count": 120,
        },
        "summary": "Grounded deep architecture card.",
        "modules": [
            {
                "key": "m_loop",
                "name": "loop",
                "purpose": "ReAct loop orchestration",
                "paths": ["server/app/mod_0.py"],
                "dependencies": [],
            }
        ],
        "decisions": decisions,
        "weak_points": [
            {
                "claim": "Timeout alignment risk on nested RPCs",
                "kind": "CODE_OBSERVED",
                "followups": ["How do you align outer and inner timeouts?"],
                "evidence": [{"path": "server/app/mod_0.py", "line_start": 10, "line_end": 30}],
                "provenance": "repository_observation",
            }
        ],
        "coverage": {
            "dimensions": [{"dimension": "architecture", "status": "code_evidenced", "evidence_count": 1}],
            "score": 0.9,
            "gaps": [],
        },
        "answerability": {
            "question_count": 1,
            "answerable_count": 1,
            "rate": 1.0,
            "target_rate": 0.8,
            "passed": True,
            "gaps": [],
        },
        "authorship": {
            "available": False,
            "total_commits": 0,
            "matching_commits": 0,
            "commit_share": 0.0,
            "primary_paths": [],
            "contributors": [],
            "provenance": "repository_observation",
        },
        "risks": [],
        "redaction_report": {
            "secrets_redacted_count": 0,
            "patterns_matched": [],
            "excerpts_included": bool(excerpt),
            "max_excerpt_lines": max_lines,
            "byte_size": 1024,
        },
        "provenance": "repository_observation",
    }


def test_cloud_profile_enables_fernet_byok_and_keeps_rag_cloud_managed():
    cloud = get_profile_defaults("cloud")
    local = get_profile_defaults("self_hosted")
    assert cloud.allows_cloud_byok_persistence is True
    assert cloud.allows_rag_provider_override is False
    assert local.allows_cloud_byok_persistence is True
    assert local.allows_rag_provider_override is True


@pytest.mark.asyncio
async def test_cloud_fernet_byok_persists_encrypted_and_survives_cleared_browser(
    monkeypatch, secrets_key, db_session, test_workspace, enrolled_default_owner
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    ws: Workspace = test_workspace
    headers = {"X-Api-Token": enrolled_default_owner, "X-Workspace": ws.slug}
    keys = ("llm_registry", "llm", f"ws:{ws.id}:llm_registry", f"ws:{ws.id}:llm")
    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(keys)))
    await db_session.commit()

    try:
        monkeypatch.setenv("LLM_PROVIDER", "deepseek")
        monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
        monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
        monkeypatch.setenv("LLM_API_KEY", "sk-env-fallback-not-cloud-byok")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Before explicit DB save, platform .env fallback MUST report has_cloud_byok=False
            before_resp = await client.get("/api/v1/settings/models", headers=headers)
            assert before_resp.status_code == 200
            before_body = before_resp.json()
            assert before_body["local_byok_only"] is False
            assert before_body["has_cloud_byok"] is False

            put_resp = await client.put(
                "/api/v1/settings/models/providers/deepseek",
                headers=headers,
                json={
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-fernet-cloud-secret-777",
                    "models": [{"model": "deepseek-chat", "label": "DeepSeek Chat"}],
                },
            )
            assert put_resp.status_code == 200, put_resp.text
            assert "sk-fernet-cloud-secret-777" not in put_resp.text

            # Stored sealed in DB (no plaintext)
            rows = (await db_session.scalars(select(AppSetting))).all()
            reg_row = next((r for r in rows if r.key in ("llm_registry", f"ws:{ws.id}:llm_registry")), None)
            assert reg_row is not None
            raw_db_json = json.dumps(reg_row.value, ensure_ascii=False)
            assert "fernet-v1" in raw_db_json
            assert "sk-fernet-cloud-secret-777" not in raw_db_json

            # Fresh browser (NO X-IB-Local-Model-Config header) still sees the model with has_cloud_byok=True!
            get_resp = await client.get("/api/v1/settings/models", headers=headers)
            assert get_resp.status_code == 200
            body = get_resp.json()
            assert body["local_byok_only"] is False
            assert body["has_cloud_byok"] is True
            assert any(m["model"] == "deepseek-chat" for m in body["models"])
            assert "sk-fernet-cloud-secret-777" not in get_resp.text

            # Deleting the provider leaves an empty llm_registry row — has_cloud_byok MUST flip back to False
            del_resp = await client.delete("/api/v1/settings/models/providers/deepseek", headers=headers)
            assert del_resp.status_code == 200, del_resp.text
            after_del_resp = await client.get("/api/v1/settings/models", headers=headers)
            assert after_del_resp.status_code == 200
            assert after_del_resp.json()["has_cloud_byok"] is False
    finally:
        await db_session.rollback()
        await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(keys)))
        await db_session.commit()


@pytest.mark.asyncio
async def test_cloud_card_import_allows_50_line_scrubbed_excerpt_and_blocks_over_budget(
    monkeypatch, db_session, test_workspace
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    assert MAX_EXCERPT_LINES == 50

    excerpt_45 = "\n".join(f"line_{i} = {i}" for i in range(1, 46))
    card_ok = _sample_card(excerpt=excerpt_45, repeat_decisions=1)
    parsed = parse_project_card_v1(card_ok)
    assert parsed.decisions[0].citations[0].excerpt is not None

    imported = await import_project_card(db_session, test_workspace, card_ok, commit=False)
    assert imported["card_id"] == "card_edge_50_test"

    # Over 50 lines in a single excerpt must fail validation
    excerpt_55 = "\n".join(f"line_{i} = {i}" for i in range(1, 56))
    with pytest.raises(ValueError, match="50"):
        parse_project_card_v1(_sample_card(excerpt=excerpt_55))

    # Over 300 total excerpt lines across one card (7 decisions * 50 = 350 > 300) must fail validation
    excerpt_50 = "\n".join(f"line_{i} = {i}" for i in range(1, 51))
    with pytest.raises(ValueError, match="300"):
        parse_project_card_v1(_sample_card(excerpt=excerpt_50, repeat_decisions=7))
