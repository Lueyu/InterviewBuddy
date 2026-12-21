"""Tests for GET /api/v1/library/summary aggregated endpoint and workspace isolation."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api import rate_limits as gate
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models import (
    Exam,
    ImportSession,
    MemoryItem,
    Project,
    Question,
    StudySession,
    Workspace,
)
from app.models.curation_trace import CurationDecisionTrace
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastSource
from app.models.study_notes import StudyNote, StudyNoteVersion


async def _make_client(db_session, workspace, monkeypatch):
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
async def test_library_summary_aggregates_counts_notes_and_podcasts_with_isolation(
    db_session, test_workspace, monkeypatch
):
    other_ws = Workspace(slug="test-other-" + uuid4().hex, name="Other Workspace", is_demo=False)
    db_session.add(other_ws)
    await db_session.flush()

    try:
        # 1. Memories: 1 core, 1 long_term, 1 WorkingFocus (excluded), 1 DISMISSED (excluded), 1 other_ws (excluded)
        db_session.add_all(
            [
                MemoryItem(workspace_id=test_workspace.id, mtype="Identity", tier="core", content="AI Agent Engineer", status="ACTIVE"),
                MemoryItem(workspace_id=test_workspace.id, mtype="CareerGoal", tier="long_term", content="Shanghai Senior Agent", status="ACTIVE"),
                MemoryItem(workspace_id=test_workspace.id, mtype="WorkingFocus", tier="short_term", content="Temp focus", status="ACTIVE"),
                MemoryItem(workspace_id=test_workspace.id, mtype="Preference", tier="long_term", content="Dismissed", status="DISMISSED"),
                MemoryItem(workspace_id=other_ws.id, mtype="Identity", tier="core", content="Other ws", status="ACTIVE"),
            ]
        )

        # 2. Projects: 1 active, 1 archived (excluded), 1 other_ws (excluded)
        db_session.add_all(
            [
                Project(workspace_id=test_workspace.id, name="Active Proj", repo_url="", owner="", repo="", branch="", status="NEVER"),
                Project(
                    workspace_id=test_workspace.id,
                    name="Archived Proj",
                    repo_url="",
                    owner="",
                    repo="",
                    branch="",
                    status="NEVER",
                    archived_at=datetime.now(timezone.utc),
                ),
                Project(workspace_id=other_ws.id, name="Other Proj", repo_url="", owner="", repo="", branch="", status="NEVER"),
            ]
        )

        # 3. Private questions & curation traces (1 admitted active, 1 admitted archived -> excluded)
        q_active = Question(
            workspace_id=test_workspace.id,
            short_code=f"LIB-{uuid4().hex[:8]}",
            title="How does hybrid RAG work?",
            qtype="open",
            topic="rag",
            difficulty=3,
            source_type="USER_PRIVATE",
        )
        q_archived = Question(
            workspace_id=test_workspace.id,
            short_code=f"LIB-{uuid4().hex[:8]}",
            title="Archived curated question",
            qtype="open",
            topic="rag",
            difficulty=3,
            source_type="USER_PRIVATE",
            generation_meta={"archived": True},
        )
        db_session.add_all([q_active, q_archived])
        await db_session.flush()

        db_session.add_all(
            [
                CurationDecisionTrace(
                    workspace_id=test_workspace.id,
                    task_id="t1",
                    source_kind="text",
                    ai_action="ADMIT",
                    admitted_question_id=q_active.id,
                    explicit_reward=0,
                ),
                CurationDecisionTrace(
                    workspace_id=test_workspace.id,
                    task_id="t2",
                    source_kind="text",
                    ai_action="ADMIT",
                    admitted_question_id=q_archived.id,
                    explicit_reward=0,
                ),
            ]
        )

        # 4. Interview sets in ImportSession.meta
        db_session.add(
            ImportSession(
                short_code=f"IM-{uuid4().hex[:8]}",
                workspace_id=test_workspace.id,
                status=ImportSession.STATUS_APPROVED,
                meta={"interview_sets": [{"id": "s1", "title": "Round 1"}, {"id": "s2", "title": "Round 2"}]},
            )
        )

        # 5. Study notes (with current version) + 1 unversioned note (excluded)
        sess1 = StudySession(workspace_id=test_workspace.id, title="RAG Study 1")
        sess2 = StudySession(workspace_id=test_workspace.id, title="RAG Study 2")
        sess3 = StudySession(workspace_id=test_workspace.id, title="RAG Study 3")
        db_session.add_all([sess1, sess2, sess3])
        await db_session.flush()
        note1 = StudyNote(workspace_id=test_workspace.id, origin_session_id=sess1.id, title="Hybrid RAG 调优")
        note2 = StudyNote(workspace_id=test_workspace.id, origin_session_id=sess2.id, title="Outbox 幂等设计")
        note_empty = StudyNote(workspace_id=test_workspace.id, origin_session_id=sess3.id, title="Draft without version")
        db_session.add_all([note1, note2, note_empty])
        await db_session.flush()
        v1 = StudyNoteVersion(
            note_id=note1.id, title=note1.title, body="body 1", author="ai", model="m",
            sources=[], session_ids=[sess1.id], coverage=[],
        )
        v2 = StudyNoteVersion(
            note_id=note2.id, title=note2.title, body="body 2", author="ai", model="m",
            sources=[], session_ids=[sess2.id], coverage=[],
        )
        db_session.add_all([v1, v2])
        await db_session.flush()
        note1.current_version_id = v1.id
        note2.current_version_id = v2.id

        # 6. Podcast episodes: 1 ready (previewable), 1 script_failed (not previewable)
        ps = PodcastSource(
            workspace_id=test_workspace.id,
            question_id=q_active.id,
            question_code=q_active.short_code,
            title=q_active.title,
            topic=q_active.topic,
            source_type=q_active.source_type,
            answer="Hybrid RAG answer",
            version="v1",
            series=False,
        )
        db_session.add(ps)
        await db_session.flush()
        db_session.add_all(
            [
                PodcastEpisode(
                    workspace_id=test_workspace.id,
                    source_id=ps.id,
                    part=1,
                    title="RAG 通勤讲解",
                    status=EpisodeStatus.READY,
                    duration_seconds=180,
                    position_seconds=30,
                ),
                PodcastEpisode(
                    workspace_id=test_workspace.id,
                    source_id=ps.id,
                    part=2,
                    title="Failed script",
                    status=EpisodeStatus.SCRIPT_FAILED,
                    duration_seconds=0,
                    position_seconds=0,
                ),
            ]
        )

        # 7. Exams: 1 diagnosis exam in test_workspace
        db_session.add(
            Exam(
                workspace_id=test_workspace.id,
                title="Diagnosis #1",
                kind=Exam.KIND_DIAGNOSIS,
                status=Exam.STATUS_COMPLETED,
            )
        )
        await db_session.commit()

        async with await _make_client(db_session, test_workspace, monkeypatch) as client:
            res = await client.get("/library/summary")
            assert res.status_code == 200, res.text
            assert res.headers.get("cache-control") == "private, no-store"
            body = res.json()

            # Compare with individual endpoints for exact parity
            bank_res = await client.get("/bank?limit=1")
            assert bank_res.status_code == 200
            expected_questions = bank_res.json()["total"]

            counts = body["counts"]
            assert counts["memory"] == 2
            assert counts["core_memory"] == 1
            assert counts["projects"] == 1
            assert counts["questions"] == expected_questions
            assert counts["admitted_notes"] == 1
            assert counts["interview_sets"] == 2
            assert counts["notes"] == 3
            assert counts["study_notes"] == 2
            assert counts["podcasts_previewable"] == 1
            assert counts["materials"] == 3
            assert counts["history"] == 1

            assert set(body["recent_note_titles"]) == {"Hybrid RAG 调优", "Outbox 幂等设计"}
            source_ids = {s["source_id"] for s in body["sources"]}
            assert f"NOTE-{note1.id}" in source_ids
            assert f"NOTE-{note2.id}" in source_ids
            assert any(s["kind"] == "project" and s["title"] == "Active Proj" for s in body["sources"])
            assert "SET-s1" in source_ids and "SET-s2" in source_ids
            assert not any(s["title"] == "Other Proj" for s in body["sources"])
            assert body["audio_capabilities"] == {"tts_configured": False, "asr_configured": False}
            assert len(body["podcasts"]["episodes"]) == 2
            assert body["podcasts"]["playlists"] == []
    finally:
        await db_session.rollback()
        await db_session.execute(delete(Workspace).where(Workspace.id == other_ws.id))
        await db_session.commit()


def test_library_summary_memory_tier_and_durability_rules():
    """Verify durable/core memory classification matches LongTermMemorySection.tsx."""
    from app.api.v1.library import _is_durable_memory, _resolve_memory_tier

    assert _resolve_memory_tier("Identity", None) == "core"
    assert _resolve_memory_tier("StandingRule", None) == "core"
    assert _resolve_memory_tier("WorkingFocus", None) == "short_term"
    assert _resolve_memory_tier("CareerGoal", None) == "long_term"
    assert _resolve_memory_tier("Preference", "core") == "core"

    assert _is_durable_memory("Identity", None, "ACTIVE") == (True, True)
    assert _is_durable_memory("CareerGoal", "long_term", "ACTIVE") == (True, False)
    assert _is_durable_memory("WorkingFocus", "short_term", "ACTIVE") == (False, False)
    assert _is_durable_memory("Identity", "core", "DISMISSED") == (False, False)
    assert _is_durable_memory("CareerGoal", "long_term", "SUPERSEDED") == (False, False)


@pytest.mark.asyncio
async def test_library_summary_endpoint_unit_payload_shape(monkeypatch):
    """Verify get_library_summary aggregates counts, titles, podcasts, and private headers cleanly."""
    from types import SimpleNamespace

    from fastapi import Response

    from app.api.v1 import library as lib_mod

    class _FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

        def __iter__(self):
            return iter(self._rows)

    class _FakeSession:
        def __init__(self):
            self._execute_calls = [
                _FakeResult([
                    ("Identity", "core", "ACTIVE", "目标上海 AI Agent 社招"),
                    ("CareerGoal", "long_term", "ACTIVE", "先结论后展开"),
                    ("WorkingFocus", "short_term", "ACTIVE", "临时焦点"),
                    ("Preference", "long_term", "DISMISSED", "已忽略"),
                ]),
                _FakeResult([
                    (11, "RAG 调优", None),
                    (12, "Outbox 幂等", None),
                ]),
                _FakeResult([
                    (21, "Agent Gateway", None, None),
                ]),
                _FakeResult([("row1",), ("row2",)]),
                _FakeResult([
                    SimpleNamespace(
                        id=101,
                        title="00 · AI Agent 作战计划",
                        order_no=0,
                        mastery_status="IN_PROGRESS",
                        last_study_session_id=9,
                    ),
                ]),
                _FakeResult([
                    (101, lib_mod.datetime(2020, 1, 1, tzinfo=lib_mod.timezone.utc), 1),
                    (101, None, 0),
                ]),
            ]
            self._scalar_calls = [2, 15, 3, 4]
            self._scalars_calls = [
                _FakeResult([{"archived": False}, {"archived": True}, None]),
                _FakeResult([{"interview_sets": [{"id": "s1", "title": "字节一面"}, {"id": "s2"}]}]),
            ]

        async def execute(self, _stmt):
            return self._execute_calls.pop(0)

        async def scalar(self, _stmt):
            return self._scalar_calls.pop(0)

        async def scalars(self, _stmt):
            return self._scalars_calls.pop(0)

        def begin_nested(self):
            class _Savepoint:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, _exc_type, _exc, _tb):
                    return False

            return _Savepoint()

    fake_episodes = [
        {"id": 1, "title": "Ep 1", "status": "ready", "duration_seconds": 120, "position_seconds": 20},
        {"id": 2, "title": "Ep 2", "status": "script_failed", "duration_seconds": 0, "position_seconds": 0},
    ]
    idx = {"n": 0}

    def _fake_payload(*_args):
        ep = fake_episodes[idx["n"]]
        idx["n"] += 1
        return ep

    async def _fake_playlists(_session, _ws_id, _ids):
        return []

    async def _fake_audio(_session, _ws):
        return {"tts_configured": True, "asr_configured": False}

    async def _fake_wrong_count(_session, _ws_id):
        return 3

    async def _fake_dream_report(_session, _ws):
        return {
            "date_shanghai": "2026-12-18",
            "tool_proposal": {
                "status": "PENDING_APPROVAL",
                "arguments": {"proposals": [{"action": "create_memory"}, {"action": "create_memory"}]},
            },
        }

    monkeypatch.setattr(lib_mod.podcast_library, "episode_payload", _fake_payload)
    monkeypatch.setattr(lib_mod.podcast_library, "list_playlists", _fake_playlists)
    monkeypatch.setattr(lib_mod, "_safe_audio_capabilities", _fake_audio)
    monkeypatch.setattr(lib_mod, "count_unresolved_wrong_questions", _fake_wrong_count)
    monkeypatch.setattr(lib_mod, "get_latest_dream_report", _fake_dream_report)

    resp = Response()
    ws = SimpleNamespace(id=7, is_demo=False, slug="personal")
    out = await lib_mod.get_library_summary(response=resp, ws=ws, session=_FakeSession())

    assert resp.headers.get("cache-control") == "private, no-store"
    assert out["counts"] == {
        "memory": 2,
        "core_memory": 1,
        "projects": 2,
        "questions": 15,
        "wrong_questions": 3,
        "admitted_notes": 2,
        "interview_sets": 2,
        "notes": 4,
        "study_notes": 3,
        "curriculum_lessons": 1,
        "podcasts_previewable": 1,
        "materials": 4,
        "history": 4,
        "dream_pending": 2,
    }
    assert out["curriculum"] == {
        "total_lessons": 1,
        "mastered_lessons": 0,
        "in_progress_lessons": 1,
        "due_cards": 1,
        "weak_cards": 1,
        "next_lesson_id": 101,
        "next_lesson_title": "00 · AI Agent 作战计划",
        "next_lesson_order_no": 0,
        "last_study_session_id": 9,
    }
    assert out["latest_memory_preview"] == "目标上海 AI Agent 社招"
    assert out["dream_last_date"] == "2026-12-18"
    assert out["recent_note_titles"] == ["RAG 调优", "Outbox 幂等"]
    assert [s["source_id"] for s in out["sources"]] == ["NOTE-11", "NOTE-12", "PROJ-21", "SET-s1", "SET-s2"]
    assert out["audio_capabilities"] == {"tts_configured": True, "asr_configured": False}
    assert len(out["podcasts"]["episodes"]) == 2

