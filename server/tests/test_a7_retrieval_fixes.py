"""Regression tests for KNOWN_ISSUES A7 retrieval fixes."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event

from app.models import (
    ImportItem,
    ImportSession,
    StudyNote,
    StudyNoteVersion,
    StudySession,
)
from app.domains.study import project_evidence as evidence
from app.domains.study.context_snapshot import library_sources
from app.domains.study.evidence_search import Search

REVISION = "d" * 40


def _source_file(path: str, content: str) -> dict:
    raw = content.encode("utf-8")
    return {
        "source_id": f"src:{path}",
        "project_id": 3,
        "workspace_id": 5,
        "path": path,
        "content": content,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "source_revision": REVISION,
        "truncated": False,
        "line_count": len(content.splitlines()),
    }


def _project():
    return SimpleNamespace(
        id=3,
        workspace_id=5,
        name="Fixture repo",
        owner="fixture",
        repo="repo",
        generation=2,
        last_seen_sha=REVISION,
        meta={},
    )


def test_prose_camelcase_identifier_boosts_without_hard_zeroing_other_signals():
    search = Search.from_question("结合 FastAPI 与 WorkerQueue 解释项目里的任务重试策略")
    assert not search.required_identifiers
    assert search.soft_identifiers
    # Line lacks FastAPI/WorkerQueue but matches retry concept + snake/camel token.
    assert search.score("export function retryPolicy() { return 2; }") > 0
    # Line with exact soft identifier gets higher bonus.
    assert search.score("class WorkerQueue:\n    def retryPolicy(self): pass") > search.score(
        "export function retryPolicy() { return 2; }"
    )


def test_explicit_backticked_or_call_identifier_still_prevents_fabrication():
    search_backtick = Search.from_question("项目里的 `missing_store` 怎么重试")
    assert search_backtick.required_identifiers
    assert search_backtick.score("export function retryPolicy() { return 2; }") == 0

    search_backtick_short = Search.from_question("`retry` 如何处理？")
    assert search_backtick_short.score("export function retryPolicy() { return 2; }") == 0

    search_call = Search.from_question("项目里调用 missing_store() 怎么重试")
    assert search_call.required_identifiers
    assert search_call.score("export function retryPolicy() { return 2; }") == 0

    search_dotted = Search.from_question("项目里 store.missingMethod 怎么重试")
    assert search_dotted.required_identifiers
    assert search_dotted.score("export function retryPolicy() { return 2; }") == 0

    search_exact = Search.from_question("解释 `retry_policy`")
    assert search_exact.score("export function retryPolicy() { return 2; }") > 0


def test_checkout_content_prefilter_finds_target_beyond_top_100_filenames(tmp_path):
    for i in range(135):
        p = tmp_path / f"a_noise_{i:03d}.py"
        p.write_text(f"def placeholder_{i}():\n    return {i}\n", encoding="utf-8")
    target = tmp_path / "z_deep_helper.py"
    target.write_text(
        "def clock_guard():\n    # 雪花时钟回拨检查\n    return True\n",
        encoding="utf-8",
    )
    search = Search.from_question("为什么写入前需要雪花时钟回拨检查？")
    files, limitations = evidence._read_checkout(tmp_path, search, hints=set())
    assert "z_deep_helper.py" in files
    assert "file shortlist limited to 100 paths" not in limitations


def test_snapshot_content_prefilter_finds_target_beyond_max_snapshot_files():
    files = [_source_file(f"pkg/a_noise_{i:03d}.py", "def noop(): return None") for i in range(285)]
    files.append(_source_file("pkg/z_target.py", "def clock_guard():  # 雪花时钟回拨检查\n    return True"))
    registry = {row["source_id"]: row for row in files}
    analysis = SimpleNamespace(
        id=11,
        source_revision=REVISION,
        generation=2,
        pipeline_version="v2",
        coverage_status="PARTIAL",
        snapshot={
            "files": files,
            "source_registry": registry,
            "provenance": {"workspace_id": 5, "project_id": 3},
        },
        report={},
    )
    found = evidence.snapshot_excerpts(analysis, _project(), ["为什么写入前需要雪花时钟回拨检查？"])
    assert found and found[0]["path"] == "pkg/z_target.py"
    assert found[0]["symbol"] == "clock_guard"


@pytest.mark.asyncio
async def test_library_sources_pushes_interview_sets_and_notes_to_sql(db_session, test_workspace):
    db, ws = db_session, test_workspace
    huge_paste = "X" * 20000
    for idx in range(18):
        matched = idx in (3, 7, 11, 12, 13, 14, 15, 16)
        title = f"HNSW 向量索引面经 #{idx}" if matched else f"前端 CSS 布局面经 #{idx}"
        imp = ImportSession(
            short_code=f"IM-A7-{idx}-{uuid4().hex[:6]}",
            workspace_id=ws.id,
            paste_text=huge_paste,
            status=ImportSession.STATUS_APPROVED,
            meta={
                "interview_sets": [
                    {
                        "id": f"set-{idx}",
                        "title": title,
                        "project_name": "AgentRAG" if matched else "WebUI",
                        "questions": [{"title": f"聊聊 {title} 的调优"}],
                    }
                ]
            },
        )
        db.add(imp)
        await db.flush()
        db.add(ImportItem(session_id=imp.id, title=f"Draft item {idx}"))

    for idx in range(12):
        matched = idx in (2, 5, 8, 10, 11)
        sess = StudySession(
            workspace_id=ws.id,
            title=f"Note topic {idx}",
            status="active",
            context={"topic": f"Note topic {idx}", "skill_ids": [], "sources": []},
        )
        db.add(sess)
        await db.flush()
        note = StudyNote(
            workspace_id=ws.id,
            origin_session_id=sess.id,
            title=f"HNSW 调参笔记 #{idx}" if matched else f"无关笔记 #{idx}",
        )
        db.add(note)
        await db.flush()
        body = ("HNSW efSearch 和 M 参数权衡 " + "Y" * 500) if matched else ("无关正文 " + "Z" * 500)
        ver = StudyNoteVersion(
            note_id=note.id,
            title=note.title,
            body=body,
            author="user",
            sources=[],
            session_ids=[sess.id],
            coverage=[],
        )
        db.add(ver)
        await db.flush()
        note.current_version_id = ver.id
    await db.flush()

    executed_sql: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    sync_engine = db.bind.sync_engine
    event.listen(sync_engine, "before_cursor_execute", _capture)
    try:
        result = await library_sources(db, ws.id, "查一下资料库里关于 HNSW 的面经和学习资料")
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture)

    summary = json.loads(result["sources"][0]["text"])
    assert summary["面经套题命中"] == 8
    assert summary["学习资料命中"] == 5
    sets = [s for s in result["sources"] if s["kind"] == "library_interview_set"]
    notes = [s for s in result["sources"] if s["kind"] == "library_note"]
    assert len(sets) == 6
    assert len(notes) == 3
    assert all(len(json.loads(n["text"])["摘录"]) <= 240 for n in notes)
    # Must never select paste_text or eagerly load import_items during library search.
    joined_sql = "\n".join(executed_sql).lower()
    assert "import_items" not in joined_sql
    assert "paste_text" not in joined_sql
    assert "search_chunks" in joined_sql

    # Lexical mode fallback also preserves A7 SQL pushdown invariants
    from app.ai.rag import using_retrieval_mode

    lexical_sql: list[str] = []

    def _capture_lex(conn, cursor, statement, parameters, context, executemany):
        lexical_sql.append(statement)

    event.listen(sync_engine, "before_cursor_execute", _capture_lex)
    try:
        with using_retrieval_mode("lexical"):
            await library_sources(db, ws.id, "查一下资料库里关于 HNSW 的面经和学习资料")
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture_lex)
    lex_joined = "\n".join(lexical_sql).lower()
    assert "limit 6" in lex_joined
    assert "left(coalesce(study_note_versions.plain_text, study_note_versions.body)" in lex_joined


@pytest.mark.asyncio
async def test_library_sources_escapes_ilike_wildcards_in_interview_sets(db_session, test_workspace):
    db, ws = db_session, test_workspace
    imp_literal = ImportSession(
        short_code=f"IM-ESC-1-{uuid4().hex[:6]}",
        workspace_id=ws.id,
        status=ImportSession.STATUS_APPROVED,
        meta={"interview_sets": [{"id": "lit", "title": "100%_exact_token", "questions": []}]},
    )
    imp_noise = ImportSession(
        short_code=f"IM-ESC-2-{uuid4().hex[:6]}",
        workspace_id=ws.id,
        status=ImportSession.STATUS_APPROVED,
        meta={"interview_sets": [{"id": "noise", "title": "100XXexactXtoken", "questions": []}]},
    )
    db.add_all([imp_literal, imp_noise])
    await db.flush()
    result = await library_sources(db, ws.id, "查一下资料库里的 exact_token 面经")
    sets = [s for s in result["sources"] if s["kind"] == "library_interview_set"]
    assert [s["id"] for s in sets] == ["lit"]


@pytest.mark.asyncio
async def test_library_sources_handles_empty_terms_malformed_jsonb_null_note_and_tenant_isolation(
    db_session, test_workspace
):
    from app.models import Workspace

    db, ws = db_session, test_workspace
    other = Workspace(slug=f"other-a7-{uuid4().hex[:6]}", name="Other Workspace")
    db.add(other)
    await db.flush()

    db.add_all([
        ImportSession(short_code=f"IM-NULL-{uuid4().hex[:6]}", workspace_id=ws.id, status="APPROVED", meta=None),
        ImportSession(
            short_code=f"IM-JNULL-{uuid4().hex[:6]}", workspace_id=ws.id, status="APPROVED",
            meta={"interview_sets": None},
        ),
        ImportSession(
            short_code=f"IM-SCALAR-{uuid4().hex[:6]}", workspace_id=ws.id, status="APPROVED",
            meta={"interview_sets": "not-an-array"},
        ),
        ImportSession(
            short_code=f"IM-MIXED-{uuid4().hex[:6]}", workspace_id=ws.id, status="APPROVED",
            meta={
                "interview_sets": [
                    "not-an-object",
                    {"id": "null-q", "title": "RAG 混合检索面经", "questions": None},
                    {"id": "bad-q", "title": "RAG 混合检索面经2", "questions": ["bad-item", {"title": "OK"}]},
                ]
            },
        ),
        ImportSession(
            short_code=f"IM-OTHER-{uuid4().hex[:6]}", workspace_id=other.id, status="APPROVED",
            meta={"interview_sets": [{"id": "foreign-set", "title": "RAG 外租户面经", "questions": []}]},
        ),
    ])

    sess_null = StudySession(workspace_id=ws.id, title="Null note", status="active", context={})
    sess_other = StudySession(workspace_id=other.id, title="Other note", status="active", context={})
    db.add_all([sess_null, sess_other])
    await db.flush()
    db.add(StudyNote(workspace_id=ws.id, origin_session_id=sess_null.id, title="RAG 无版本笔记", current_version_id=None))
    other_note = StudyNote(workspace_id=other.id, origin_session_id=sess_other.id, title="RAG 外租户笔记")
    db.add(other_note)
    await db.flush()
    other_ver = StudyNoteVersion(
        note_id=other_note.id, title=other_note.title, body="RAG 外租户正文",
        author="user", sources=[], session_ids=[sess_other.id], coverage=[],
    )
    db.add(other_ver)
    await db.flush()
    other_note.current_version_id = other_ver.id
    await db.flush()

    # Empty terms (browse mode) + malformed JSONB + null current_version_id + tenant isolation.
    browse = await library_sources(db, ws.id, "看看我的资料库里有什么")
    browse_ids = {s["id"] for s in browse["sources"] if s["kind"] == "library_interview_set"}
    assert {"null-q", "bad-q"} <= browse_ids
    assert "foreign-set" not in browse_ids
    assert not any(s["kind"] == "library_note" and s["id"] == other_note.id for s in browse["sources"])

    # Term search with malformed questions: None must not crash PG jsonb_array_elements.
    filtered = await library_sources(db, ws.id, "查一下资料库里的 RAG 面经和笔记")
    filtered_ids = {s["id"] for s in filtered["sources"] if s["kind"] == "library_interview_set"}
    assert {"null-q", "bad-q"} == filtered_ids
    assert not any(s["kind"] == "library_note" and s["id"] == other_note.id for s in filtered["sources"])
