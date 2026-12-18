"""Campaign 1B-2 backend contract regressions: T4-02 route shadowing, T4-11 /study/skills mount, T4-08 focus=rag."""
from __future__ import annotations

import secrets

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.tools.generic.route_manifest import ALLOWED_SETTINGS_FOCUS, validate_settings_query
from app.api import rate_limits as gate
from app.config import get_settings
from app.db import get_session
from app.main import app


async def _make_client(db_session, workspace, monkeypatch) -> httpx.AsyncClient:
    from credential_fixtures import enroll_token

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    cfg = get_settings()
    token = secrets.token_urlsafe(32)
    monkeypatch.setattr(cfg, "api_token", token)
    await enroll_token(db_session, token)
    monkeypatch.setattr(cfg, "default_workspace_slug", workspace.slug)
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(gate, "SessionLocal", factory)

    async def database():
        async with factory() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test/api/v1",
        headers={"X-Api-Token": token, "X-Workspace": workspace.slug},
    )


@pytest.mark.asyncio
async def test_t4_02_projects_github_repos_not_shadowed_by_project_id(
    db_session, test_workspace, monkeypatch
) -> None:
    """GET /api/v1/projects/github-repos must route to config_actions, NOT /projects/{project_id} (422)."""
    async with await _make_client(db_session, test_workspace, monkeypatch) as client:
        resp = await client.get("/projects/github-repos")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        body = resp.json()
        assert isinstance(body, dict)
        assert "repos" in body
        assert "connected" in body

        # Dynamic /projects/{project_id} must still work cleanly for integer IDs
        missing = await client.get("/projects/99999999")
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_t4_11_study_skills_mounted_at_api_v1_study_skills(
    db_session, test_workspace, monkeypatch
) -> None:
    """GET /api/v1/study/skills must return 200 with catalog items; legacy double-prefixed path must be gone."""
    async with await _make_client(db_session, test_workspace, monkeypatch) as client:
        resp = await client.get("/study/skills")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        body = resp.json()
        assert isinstance(body.get("items"), list)
        assert len(body["items"]) > 0
        assert all(isinstance(it.get("id"), str) and it["id"] for it in body["items"])

        legacy = await client.get("/study/sessions/study/skills")
        assert legacy.status_code in (404, 422), f"Legacy double-prefixed route still mounted: {legacy.status_code}"


def test_t4_08_settings_focus_rag_allowed() -> None:
    """focus=rag must be allowed in route_manifest.py in parity with web routes.ts."""
    assert "rag" in ALLOWED_SETTINGS_FOCUS
    ok, err = validate_settings_query("/settings?tab=models&focus=rag")
    assert ok is True, f"Unexpected validation error: {err}"
    assert err is None
