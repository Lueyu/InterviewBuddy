"""Unit tests for canonical 9-pillar tag facets, multi-tag filtering, and interactive lesson lookup."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from app.api.deps import require_auth
from app.api.v1 import bank as bank_router
from app.db import get_session
from app.domains.bank import experienced_pack
from app.domains.bank.tag_facets import (
    PILLAR_ORDER,
    build_tag_filter_clauses,
    compute_tag_facets,
    lookup_related_lesson,
    normalize_selected_tags,
    resolve_lesson_code,
)
from app.domains.study import answer_guides
from app.entrypoints import seed
from app.models import Question, StudyNote, StudyNoteVersion, StudySession, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.runtime.recovery_control import provision_known_installation


def test_normalize_selected_tags_dedupes_and_trims():
    assert normalize_selected_tags(" 一、工程底子 ", ["一、工程底子", "FastAPI流式与背压", "", "  "]) == [
        "一、工程底子",
        "FastAPI流式与背压",
    ]


def test_resolve_lesson_code_explicit_and_fallback():
    q_explicit = Question(
        short_code="T-01",
        title="FastAPI",
        topic="一、工程底子",
        tags=["一、工程底子", "FastAPI流式与背压"],
        generation_meta={"lesson_code": "L01"},
    )
    assert resolve_lesson_code(q_explicit) == "L01"

    q_fallback = Question(
        short_code="T-02",
        title="Judge",
        topic="四、评测",
        tags=["四、评测", "裁判模型与偏差校准"],
        generation_meta={},
    )
    assert resolve_lesson_code(q_fallback) == "L15"


@pytest.mark.asyncio
async def test_tag_facets_and_multi_tag_filter_and_lesson_lookup(db_session):
    ws = Workspace(slug="tag-facet-test", name="Tag Facet Test")
    db_session.add(ws)
    await db_session.flush()

    q1 = Question(
        short_code="TF-001",
        workspace_id=ws.id,
        title="FastAPI SSE 背压与断连取消",
        topic="一、工程底子",
        tags=["一、工程底子", "五、线上工程化", "FastAPI流式与背压"],
        generation_meta={"lesson_code": "L01"},
    )
    q2 = Question(
        short_code="TF-002",
        workspace_id=ws.id,
        title="LLM-as-a-Judge 位置与长度偏置校准",
        topic="四、评测",
        tags=["四、评测", "五、线上工程化", "裁判模型与偏差校准"],
        generation_meta={"lesson_code": "L15"},
    )
    db_session.add_all([q1, q2])
    await db_session.flush()

    note = StudyNote(
        workspace_id=ws.id,
        title="L01 · FastAPI SSE 流式输出",
        kind="curriculum",
        external_key="bank-tutor-L01",
    )
    db_session.add(note)
    await db_session.flush()
    ver = StudyNoteVersion(
        note_id=note.id,
        title=note.title,
        body="<!doctype html><html></html>",
        content_format="html_explorable",
        author="agent",
        sources=[],
        session_ids=[],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id
    await db_session.flush()

    facets = await compute_tag_facets(db_session, Question.workspace_id == ws.id)
    pillar_names = [f["name"] for f in facets if f["kind"] == "pillar"]
    assert pillar_names == ["一、工程底子", "四、评测", "五、线上工程化"]
    assert all(p in PILLAR_ORDER for p in pillar_names)
    ops_facet = next(f for f in facets if f["name"] == "五、线上工程化")
    assert ops_facet["count"] == 2

    dialect = db_session.bind.dialect.name
    clauses = build_tag_filter_clauses(["五、线上工程化", "FastAPI流式与背压"], dialect_name=dialect)
    matched = (
        await db_session.scalars(select(Question.short_code).where(Question.workspace_id == ws.id, *clauses))
    ).all()
    assert matched == ["TF-001"]

    lesson = await lookup_related_lesson(db_session, ws.id, q1)
    assert lesson is not None
    assert lesson["lesson_code"] == "L01"
    assert lesson["note_id"] == note.id
    assert lesson["content_format"] == "html_explorable"
    assert lesson["study_session_id"] is None

    # Cross-workspace isolation and hidden study session filtering
    other_ws = Workspace(slug="tag-facet-other", name="Other Workspace")
    db_session.add(other_ws)
    await db_session.flush()
    assert await lookup_related_lesson(db_session, other_ws.id, q1) is None

    hidden_sess = StudySession(
        workspace_id=ws.id,
        title="Hidden session",
        hidden_at=datetime.now(timezone.utc),
    )
    db_session.add(hidden_sess)
    await db_session.flush()
    note.last_study_session_id = hidden_sess.id
    await db_session.flush()
    lesson_hidden = await lookup_related_lesson(db_session, ws.id, q1)
    assert lesson_hidden is not None and lesson_hidden["study_session_id"] is None

    visible_sess = StudySession(workspace_id=ws.id, title="Visible session")
    db_session.add(visible_sess)
    await db_session.flush()
    note.last_study_session_id = visible_sess.id
    await db_session.flush()
    lesson_visible = await lookup_related_lesson(db_session, ws.id, q1)
    assert lesson_visible is not None and lesson_visible["study_session_id"] == visible_sess.id

    # HTTP integration: /bank?tags=... and /bank/{short_code}
    async def session_dep():
        yield db_session

    app = FastAPI()
    app.include_router(bank_router.router)
    app.dependency_overrides[get_session] = session_dep
    app.dependency_overrides[require_auth] = lambda: AuthenticatedPrincipal("fixture", "fixture", "OWNER", None)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/bank",
            params=[("tags", "五、线上工程化"), ("tags", "FastAPI流式与背压")],
            headers={"X-Workspace": ws.slug},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert [item["short_code"] for item in body["items"]] == ["TF-001"]
        assert any(f["name"] == "五、线上工程化" and f["kind"] == "pillar" for f in body["facets"]["tags"])

        detail = await client.get("/bank/TF-001", headers={"X-Workspace": ws.slug})
        assert detail.status_code == 200
        assert detail.json()["related_lesson"]["note_id"] == note.id
        assert detail.json()["related_lesson"]["study_session_id"] == visible_sess.id


def test_curation_meta_preserves_public_original_and_catalog_membership():
    originals = experienced_pack.original_identities()
    code = "rag-001"
    title, topic = originals[code]
    curated = Question(
        short_code=code,
        title=title,
        topic=topic,
        qtype="open",
        source_type="PUBLIC_LICENSED",
        is_demo=False,
        generation_meta={
            "curation_version": "2026-12-30-tech-tutor-v2",
            "answer_format": "tech_tutor_md_v2",
            "lesson_code": "L18",
            "legacy_topic": "rag",
            "legacy_tags": ["RAG"],
        },
    )
    assert answer_guides.for_question(curated) is not None
    assert answer_guides.example_for(curated) is not None

    # Non-curation generation_meta (e.g. authored pack / generated question) stays excluded
    curated.generation_meta = {"pack": "other_pack", "curation_version": "v2"}
    assert answer_guides.for_question(curated) is None
    assert answer_guides.example_for(curated) is None


@pytest.mark.asyncio
async def test_seed_upgrades_legacy_public_rows_and_preserves_experienced_answers(db_session, monkeypatch, tmp_path):
    schema = "seed_upgrade_" + uuid4().hex
    async with db_session.bind.begin() as conn:
        await conn.execute(CreateSchema(schema))
    engine = create_async_engine(
        db_session.bind.url,
        poolclass=NullPool,
        connect_args={"server_settings": {"search_path": schema}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        async with engine.begin() as conn:
            migration = Path(__file__).resolve().parents[1] / "migrations/20261128_recovery_control.sql"
            await conn.exec_driver_sql(migration.read_text(encoding="utf-8"))
        async with factory.begin() as session:
            await provision_known_installation(session)

        catalog = tmp_path / "catalog"
        catalog.mkdir()
        (catalog / "rag.json").write_text(
            json.dumps({
                "key": "rag",
                "name": "RAG",
                "order": 1,
                "focus": "检索",
                "questions": [{
                    "code": "EXP-UP-01",
                    "level": "mid",
                    "title": "混合检索如何调权？",
                    "skill": "rag",
                    "tags": ["旧标签"],
                    "answer": "旧版回答",
                    "followups": [
                        {"question": "追问1", "answer": "答1"},
                        {"question": "追问2", "answer": "答2"},
                    ],
                    "criteria": ["要点一", "要点二", "要点三"],
                }],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        bank_json = tmp_path / "bank.json"
        bank_json.write_text(
            json.dumps({
                "questions": [{
                    "id": "LEG-UP-01",
                    "topic": "rag",
                    "title": "Hybrid RAG 召回如何融合？",
                    "tags": ["RAG"],
                    "html": "<p>旧 HTML</p>",
                }]
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        legacy_domains = tmp_path / "legacy_domains.json"
        legacy_domains.write_text(json.dumps({"rag": {"mid": ["LEG-UP-01"], "senior": []}}), encoding="utf-8")

        monkeypatch.setattr(seed, "engine", engine)
        monkeypatch.setattr(seed, "SessionLocal", factory)
        monkeypatch.setattr(seed, "BANK_PATH", bank_json)
        monkeypatch.setattr(experienced_pack, "CATALOG_PATH", catalog)
        monkeypatch.setattr(experienced_pack, "LEGACY_DOMAINS_PATH", legacy_domains)

        # 1) Initial seed with legacy 8-code topic & legacy experienced tags
        await seed.seed()
        async with factory() as session:
            exp_row = await session.scalar(select(Question).where(Question.short_code == "EXP-UP-01"))
            exp_row.answer_html = "### 已升级的 ECS Markdown 精讲"
            await session.commit()

        # 2) Upgrade seed files to 9-pillar taxonomy + Markdown answer
        bank_json.write_text(
            json.dumps({
                "questions": [{
                    "id": "LEG-UP-01",
                    "topic": "七、RAG与记忆系统",
                    "title": "Hybrid RAG 召回如何融合？",
                    "tags": ["七、RAG与记忆系统", "混合检索与重排融合"],
                    "html": "> [!TIP]\n> 新版 Markdown 精讲",
                }]
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (catalog / "rag.json").write_text(
            json.dumps({
                "key": "rag",
                "name": "RAG",
                "order": 1,
                "focus": "检索",
                "questions": [{
                    "code": "EXP-UP-01",
                    "level": "mid",
                    "title": "混合检索如何调权？",
                    "skill": "rag",
                    "tags": ["七、RAG与记忆系统", "混合检索与重排融合"],
                    "answer": "旧版回答",
                    "followups": [
                        {"question": "追问1", "answer": "答1"},
                        {"question": "追问2", "answer": "答2"},
                    ],
                    "criteria": ["要点一", "要点二", "要点三"],
                }],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        await seed.seed()

        async with factory() as session:
            leg_row = await session.scalar(select(Question).where(Question.short_code == "LEG-UP-01"))
            exp_row = await session.scalar(select(Question).where(Question.short_code == "EXP-UP-01"))
            assert leg_row.topic == "七、RAG与记忆系统"
            assert leg_row.tags == ["七、RAG与记忆系统", "混合检索与重排融合"]
            assert leg_row.answer_html.startswith("> [!TIP]")
            assert exp_row.tags == ["七、RAG与记忆系统", "混合检索与重排融合"]
            # Must NOT overwrite already-curated experienced_bank answer_html
            assert exp_row.answer_html == "### 已升级的 ECS Markdown 精讲"
    finally:
        await engine.dispose()
        async with db_session.bind.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
