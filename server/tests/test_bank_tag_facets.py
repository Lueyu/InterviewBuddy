"""Unit tests for canonical 9-pillar tag facets, multi-tag filtering, and interactive lesson lookup."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.domains.bank.tag_facets import (
    PILLAR_ORDER,
    build_tag_filter_clauses,
    compute_tag_facets,
    lookup_related_lesson,
    normalize_selected_tags,
    resolve_lesson_code,
)
from app.models import Question, StudyNote, StudyNoteVersion, Workspace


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
