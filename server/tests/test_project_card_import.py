"""TDD tests for Task B3: ProjectCard v1 import, RAM-only authorized folder, and 403 DEVICE_REQUIRED."""
from __future__ import annotations

import json
from pathlib import Path
import time
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from app.api.deps import get_workspace
from app.db import get_session
from app.models import MemoryItem, Project, Workspace
from app.platform.i18n.core import LanguageMiddleware


def _make_valid_card(*, card_id: str = "card-demo-01", commit_sha: str | None = None, excerpt: str | None = None, secret_in_summary: str | None = None) -> dict:
    sha = commit_sha or ("a" * 40)
    ev = {"path": "src/retriever.py", "line_start": 10, "line_end": 18}
    if excerpt is not None:
        ev["excerpt"] = excerpt
    summary = "RAG pipeline with BM25 and SQLite checkpointing."
    if secret_in_summary:
        summary += f" leak={secret_in_summary}"
    return {
        "card_id": card_id,
        "schema_version": "project-card.v1",
        "phase": "deep",
        "generated_at": "2026-12-10T12:00:00Z",
        "repo": {
            "name": "rag-demo",
            "commit_sha": sha,
            "branch": "main",
            "languages": ["python"],
            "file_count": 12,
            "symbol_count": 48,
        },
        "summary": summary,
        "modules": [
            {"key": "m1", "name": "retriever", "purpose": "Hybrid retrieval", "paths": ["src/retriever.py"], "dependencies": []}
        ],
        "decisions": [
            {
                "title": "Use FTS5 BM25 before vector lookup",
                "rationale": "Keeps local retrieval fast with zero GPU footprint.",
                "tradeoff": "Requires lexical keyword coverage.",
                "citations": [ev],
                "provenance": "repository_observation",
            }
        ],
        "weak_points": [
            {
                "claim": "No explicit retry backoff on external embedding request",
                "kind": "CODE_OBSERVED",
                "followups": ["当 embedding 服务限流时如何退避与降级？"],
                "evidence": [ev],
                "provenance": "repository_observation",
            }
        ],
        "coverage": {
            "dimensions": [{"dimension": "架构", "status": "code_evidenced", "evidence_count": 2, "notes": None}],
            "score": 0.72,
            "gaps": [{"dimension": "个人贡献", "suggested_question": "请描述你主导设计的模块。"}],
        },
        "answerability": {
            "question_count": 30,
            "answerable_count": 28,
            "rate": 0.9333,
            "target_rate": 0.9,
            "passed": True,
            "gaps": [],
        },
        "authorship": {
            "available": True,
            "author_filter": "dev@example.com",
            "total_commits": 10,
            "matching_commits": 8,
            "commit_share": 0.8,
            "primary_paths": ["src/retriever.py"],
            "contributors": [{"author": "dev <dev@example.com>", "commits": 8}],
            "provenance": "repository_observation",
        },
        "risks": [
            {
                "kind": "scale_vs_prototype_mismatch",
                "severity": "medium",
                "summary": "单机 SQLite 原型与简历 10w QPS 陈述存在差异",
                "resume_or_stated": "10w QPS",
                "code_evidence": "sqlite3 local index",
                "advice": "澄清原型边界",
                "provenance": "repository_observation",
            }
        ],
        "narratives": {"one_min": "Built a hybrid retriever.", "three_min": None, "ten_min": None},
        "redaction_report": {
            "secrets_redacted_count": 0,
            "patterns_matched": [],
            "excerpts_included": excerpt is not None,
            "max_excerpt_lines": len(excerpt.splitlines()) if excerpt else 0,
            "byte_size": 2048,
        },
        "provenance": "repository_observation",
    }


def _client(session, workspace):
    from app.api.v1 import project_autopilot, project_cards, projects

    app = FastAPI()
    app.add_middleware(LanguageMiddleware)
    app.include_router(project_cards.router, prefix="/api/v1")
    app.include_router(project_autopilot.router, prefix="/api/v1")
    app.include_router(projects.router, prefix="/api/v1")

    async def _db():
        yield session

    async def _ws():
        return workspace

    app.dependency_overrides[get_session] = _db
    app.dependency_overrides[get_workspace] = _ws
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture/api/v1")


@pytest.mark.asyncio
async def test_project_card_import_idempotent_upsert_and_memories(db_session, test_workspace):
    from app.models import ProjectCard

    card = _make_valid_card()
    async with _client(db_session, test_workspace) as client:
        resp1 = await client.post("/project-cards/import", json=card)
        assert resp1.status_code == 200, resp1.text
        body1 = resp1.json()
        assert body1["card_id"] == "card-demo-01"
        assert body1["commit_sha"] == "a" * 40
        assert body1["imported_memories_count"] >= 1

        # Re-importing same (card_id, commit_sha) must be idempotent
        card_updated = {**card, "summary": "Updated summary after re-run."}
        resp2 = await client.post("/project-cards/import", json=card_updated)
        assert resp2.status_code == 200, resp2.text
        body2 = resp2.json()
        assert body2["id"] == body1["id"]

        # New commit_sha creates distinct card revision
        resp3 = await client.post("/project-cards/import", json=_make_valid_card(commit_sha="b" * 40))
        assert resp3.status_code == 200
        assert resp3.json()["id"] != body1["id"]

        listed = await client.get("/project-cards")
        assert listed.status_code == 200
        assert len(listed.json()["items"]) == 2

        fetched = await client.get(f"/project-cards/{body1['id']}")
        assert fetched.status_code == 200
        assert fetched.json()["card"]["summary"] == "Updated summary after re-run."

    cards = (await db_session.scalars(select(ProjectCard).where(ProjectCard.workspace_id == test_workspace.id))).all()
    assert len(cards) == 2

    memories = (
        await db_session.scalars(
            select(MemoryItem).where(MemoryItem.workspace_id == test_workspace.id, MemoryItem.source == "card_import")
        )
    ).all()
    assert len(memories) >= 1
    assert all((m.meta or {}).get("provenance") == "repository_observation" for m in memories)


@pytest.mark.asyncio
async def test_refresh_preserves_deep_card_attribution_and_retires_missing_claims(db_session, test_workspace):
    from app.domains.project.card_import import import_project_card
    from app.models import ProjectCard

    ws = test_workspace
    project = Project(workspace_id=ws.id, name="Remote", repo_url="https://github.com/one/rag-demo",
                      owner="one", repo="rag-demo", meta={"kind": "github"}, last_seen_sha="a" * 40)
    db_session.add(project)
    await db_session.flush()
    deep = _make_valid_card()
    fast = {**deep, "phase": "fast", "summary": "Fast only", "decisions": [], "weak_points": []}
    original = await import_project_card(db_session, ws, {**fast, "weak_points": deep["weak_points"]}, project=project)
    assert original["imported_memories_count"] == 1
    enriched = await import_project_card(db_session, ws, deep)
    assert enriched["project_id"] == original["project_id"] == project.id
    assert project.meta["kind"] == "github" and project.meta["latest_card_phase"] == "deep"
    saved = await db_session.get(ProjectCard, original["id"])
    before = saved.updated_at
    receipt = await import_project_card(db_session, ws, fast, project=project)
    assert receipt["phase"] == "deep" and saved.updated_at == before
    assert saved.summary == deep["summary"] and saved.card_json["decisions"]

    async def active():
        return (await db_session.scalars(select(MemoryItem).where(
            MemoryItem.workspace_id == ws.id, MemoryItem.status == "ACTIVE",
            MemoryItem.meta["project_id"].as_integer() == project.id,
        ))).all()

    current = {m.mtype: m for m in await active()}
    assert set(current) == {"ProjectUnderstanding", "ProjectDecision", "ProjectIssue"}
    decision = current["ProjectDecision"]
    content = decision.content
    decision.status = MemoryItem.STATUS_DISMISSED
    await db_session.commit()
    await import_project_card(db_session, ws, {**deep, "weak_points": [], "summary": "Revised"})
    assert [m.mtype for m in await active()] == ["ProjectUnderstanding"]
    assert current["ProjectIssue"].status == current["ProjectUnderstanding"].status == "SUPERSEDED"
    assert decision.status == "DISMISSED" and decision.content == content

    unrelated = await import_project_card(db_session, ws, _make_valid_card(card_id="other", commit_sha="b" * 40))
    assert unrelated["project_id"] != project.id
    assert project.last_commit_sha == "a" * 40
    with pytest.raises(ValueError, match="项目卡与当前项目不匹配"):
        await import_project_card(db_session, ws, deep, project=await db_session.get(Project, unrelated["project_id"]))
    assert saved.project_id == project.id


@pytest.mark.asyncio
async def test_project_card_import_scrubs_secrets_and_rejects_oversized_or_long_excerpts(db_session, test_workspace):
    from app.models import ProjectCard

    secret = "sk-proj-abc1234567890xyz9876543210"
    card_with_secret = _make_valid_card(card_id="card-secret", secret_in_summary=secret)
    async with _client(db_session, test_workspace) as client:
        ok_resp = await client.post("/project-cards/import", json=card_with_secret)
        assert ok_resp.status_code == 200
        card_row = await db_session.get(ProjectCard, ok_resp.json()["id"])
        assert secret not in json.dumps(card_row.card_json, ensure_ascii=False)

        # Reject > 12 lines excerpt
        bad_excerpt = "\n".join(f"line {i}" for i in range(13))
        too_many_lines = await client.post("/project-cards/import", json=_make_valid_card(excerpt=bad_excerpt))
        assert too_many_lines.status_code == 422

        # Reject > 256 KB payload
        huge_card = _make_valid_card(card_id="card-huge")
        huge_card["decisions"].append({"title": "Big", "rationale": "x" * 265_000, "provenance": "repository_observation"})
        too_large = await client.post("/project-cards/import", json=huge_card)
        assert too_large.status_code in (413, 422)


@pytest.mark.asyncio
async def test_project_card_import_respects_demo_readonly_and_device_required_403(db_session, test_workspace):
    demo_ws = Workspace(slug=f"demo-ro-{uuid4().hex[:8]}", name="Demo", is_demo=True)
    db_session.add(demo_ws)
    proj = Project(
        workspace_id=test_workspace.id,
        name="Remote Repo",
        owner="fixture",
        repo="repo",
        repo_url="https://github.com/fixture/repo",
    )
    db_session.add(proj)
    await db_session.commit()

    async with _client(db_session, demo_ws) as demo_client:
        denied = await demo_client.post("/project-cards/import", json=_make_valid_card())
        assert denied.status_code == 403

    async with _client(db_session, test_workspace) as client:
        for path in (
            f"/projects/{proj.id}/ai-scan",
            f"/projects/{proj.id}/reanalyze",
            f"/projects/{proj.id}/resync",
            f"/projects/{proj.id}/check-updates",
        ):
            res = await client.post(path, json={"acknowledge_source_transfer": True})
            assert res.status_code == 403, f"{path} returned {res.status_code}: {res.text}"
            detail = res.json().get("detail") or res.json()
            assert detail["code"] == "DEVICE_REQUIRED"
            assert detail["ui_navigate"] == "/settings?tab=devices"

        # Read endpoints remain functional!
        assert (await client.get("/projects")).status_code == 200
        assert (await client.get(f"/projects/{proj.id}/report")).status_code == 200
        assert (await client.get("/memory-candidates")).status_code == 200


def test_authorized_folder_is_strictly_ram_only_and_cleans_legacy_files(tmp_path: Path, monkeypatch) -> None:
    from app.domains.study import authorized_folder

    legacy_dir = tmp_path / "legacy_auth_folders"
    legacy_dir.mkdir()
    monkeypatch.setattr(authorized_folder, "_LEGACY_FOLDER_DIR", legacy_dir)
    authorized_folder._RAM_FOLDERS.clear()

    meta = authorized_folder.save_authorized_folder(
        1,
        2,
        "local-repo",
        [{"path": "src/main.py", "content": "TOKEN = 'sk-proj-1234567890abcdef12345678'\nprint('ok')\n"}],
    )
    assert meta["file_count"] == 1
    assert authorized_folder.has_authorized_folder(1, 2) is True
    # Zero disk writes for the saved RAM-only folder!
    assert list(legacy_dir.iterdir()) == []

    found = authorized_folder.search_authorized_folder_files(1, 2, query="print")
    assert found["hits"] if "hits" in found else found["items"]
    assert "[REDACTED]" in authorized_folder.read_authorized_folder_lines(1, 2, path="src/main.py")["content"]

    legacy_file = legacy_dir / "ws_1_sess_99.json"
    legacy_file.write_text('{"files": []}', encoding="utf-8")
    swept = authorized_folder.sweep_expired_authorized_folders(ttl_seconds=0)
    assert swept >= 2
    assert not legacy_file.exists()
    assert authorized_folder.has_authorized_folder(1, 2) is False
