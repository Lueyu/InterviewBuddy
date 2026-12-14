"""Tests for KNOWN_ISSUES A4 frozen library retrieval evaluation suite."""
from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import pytest

from acceptance import library_quality as lq


def test_library_fixture_sha256_and_stratification():
    fixture = lq.read_fixture()
    assert fixture["version"] == "library-quality-v1"
    assert len(fixture["queries"]) == 72

    counts: dict[str, int] = {}
    q_by_key = {q["key"]: q for q in fixture["corpus"]["questions"]}
    s_by_key = {s["key"]: s for s in fixture["corpus"]["interview_sets"]}
    n_by_key = {n["key"]: n for n in fixture["corpus"]["notes"]}
    for case in fixture["queries"]:
        counts[case["stratum"]] = counts.get(case["stratum"], 0) + 1
        for rel in case["relevant"]:
            assert rel["grade"] in (1, 2, 3)
            assert rel["span"]
            if rel["kind"] == "library_question":
                row = q_by_key[rel["key"]]
                hay = json.dumps(row, ensure_ascii=False)
            elif rel["kind"] == "library_interview_set":
                row = s_by_key[rel["key"]]
                hay = json.dumps(row, ensure_ascii=False)
            else:
                row = n_by_key[rel["key"]]
                hay = row["title"] + "\n" + row["body"][:240]
            assert rel["span"].casefold() in hay.casefold()
    assert counts == {
        "exact_term": 20,
        "colloquial_paraphrase": 20,
        "cross_source_synthesis": 18,
        "unanswerable": 14,
    }


def test_library_fixture_rejects_tampered_sha256(tmp_path):
    tampered = tmp_path / "tampered.json"
    tampered.write_text('{"format": 1, "queries": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        lq.read_fixture(tampered)


@pytest.mark.asyncio
async def test_block_outbound_network_rejects_sync_and_async_non_loopback():
    assert not lq._is_loopback_address(("", 443))
    with lq.block_outbound_network():
        with pytest.raises(RuntimeError, match="Outbound network blocked"):
            socket.create_connection(("8.8.8.8", 443), timeout=1)
        with pytest.raises(RuntimeError, match="Outbound async network blocked"):
            await asyncio.open_connection("192.0.2.1", 80)


def test_metric_math_recall_mrr_ndcg_leaks_and_aggregation():
    case_pos = {
        "id": "T-1",
        "stratum": "exact_term",
        "query": "q",
        "relevant": [
            {"kind": "library_question", "key": "k1", "grade": 3, "span": "HNSW"},
            {"kind": "library_note", "key": "n1", "grade": 2, "span": "RRF"},
        ],
    }
    key_map = {
        ("library_question", "1"): "noise",
        ("library_question", "2"): "k1",
        ("library_note", "3"): "n1",
    }
    foreign_items = {("library_question", "99")}
    sources = [
        {"kind": "library_summary", "id": 0, "text": json.dumps({"检索词": ["hnsw"]})},
        {"kind": "library_question", "id": 1, "text": "unrelated"},
        {"kind": "library_question", "id": 2, "text": "pgvector HNSW tuning"},
        {"kind": "library_note", "id": 3, "text": "Hybrid RRF k=60"},
        {"kind": "library_question", "id": 99, "text": "foreign secret"},
    ]
    row = lq.score_query_result(case_pos, sources, key_map, foreign_items, 1.5)
    assert row["recall_at"]["5"] == 1.0
    assert row["recall_at"]["12"] == 1.0
    assert row["reciprocal_rank"] == pytest.approx(0.5)
    assert row["span_hits"] == 2
    assert row["foreign_leaks"] == 1
    assert 0.5 < row["ndcg_at"]["5"] < 1.0

    case_neg_ok = {"id": "T-2", "stratum": "unanswerable", "query": "missing", "relevant": []}
    neg_ok = lq.score_query_result(
        case_neg_ok,
        [{"kind": "library_summary", "id": 0, "text": json.dumps({"提示": "无命中"})}],
        key_map,
        foreign_items,
        0.5,
    )
    assert neg_ok["unanswerable_empty_ok"] is True

    case_neg_fp = {"id": "T-3", "stratum": "unanswerable", "query": "missing2", "relevant": []}
    neg_fp = lq.score_query_result(
        case_neg_fp,
        [
            {"kind": "library_summary", "id": 0, "text": json.dumps({})},
            {"kind": "library_question", "id": 1, "text": "false positive"},
        ],
        key_map,
        foreign_items,
        4.5,
    )
    assert neg_fp["unanswerable_empty_ok"] is False

    agg = lq.aggregate_metrics([row, neg_ok, neg_fp], {"queries": [case_pos, case_neg_ok, case_neg_fp]})
    assert agg["overall"]["foreign_workspace_leak_count"] == 1
    assert agg["overall"]["unanswerable_empty_precision"] == 0.5
    assert agg["overall"]["latency_ms_p50"] == 1.5
    assert agg["overall"]["latency_ms_p95"] == 4.5
    assert agg["by_source_kind"]["library_question"]["hits"] == 1
    assert agg["by_source_kind"]["library_note"]["hits"] == 1


@pytest.mark.asyncio
async def test_library_miss_diagnostics_stay_in_the_eval_database(db_session, monkeypatch):
    """A miss must never try the process default, even before the eval workspace commits."""
    from sqlalchemy import select
    from app import db
    from app.ai.llm.adapter.telemetry_sink import current_eval_context
    from app.ai.rag import pipeline
    from app.models.system_diagnostic import SystemDiagnostic

    workspace_ids = []
    default_writes = []

    class ForbiddenFactory:
        def begin(self):
            default_writes.append(True)
            raise AssertionError("attempt to write outside the isolated database")

    async def miss(*args, **kwargs):
        workspace_ids.append(kwargs["workspace_id"])
        return {"results": [], "diagnostics": {"corpus_stats": {"chunk_count": 1}}}

    monkeypatch.setattr(db, "SessionLocal", ForbiddenFactory())
    monkeypatch.setattr(pipeline, "retrieve_knowledge_v2", miss)
    fixture = lq.read_fixture()
    case = next(q for q in fixture["queries"] if q["stratum"] == "unanswerable")
    fixture = {**fixture, "queries": [case], "corpus": dict.fromkeys(fixture["corpus"], ())}
    before = current_eval_context()
    await lq.evaluate_library_suite(db_session, fixture, library_sources_fn=pipeline.retrieve_library_hybrid)
    assert not default_writes
    assert len(workspace_ids) == 1
    assert current_eval_context() == before
    diag = await db_session.scalar(
        select(SystemDiagnostic)
        .where(SystemDiagnostic.error_code == "RAG_ABSTAINED_OR_EMPTY", SystemDiagnostic.workspace_id == workspace_ids[0])
        .order_by(SystemDiagnostic.id.desc()).limit(1)
    )
    assert diag and diag.is_eval and diag.repro_payload["input"]["query"]


@pytest.mark.asyncio
async def test_evaluate_library_suite_against_isolated_pg(db_session, monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("fastembed")
    from app.ai.rag.providers import reset_default_rag_providers

    monkeypatch.setenv("RAG_DISABLE_LOCAL_ONNX", "0")
    reset_default_rag_providers()
    try:
        fixture = lq.read_fixture()
        result = await lq.evaluate_library_suite(db_session, fixture)
        overall = result["metrics"]["overall"]
        by_stratum = result["metrics"]["by_stratum"]

        assert overall["count"] == 72
        assert overall["positives"] == 58
        assert overall["unanswerable"] == 14
        assert overall["foreign_workspace_leak_count"] == 0
        assert overall["unanswerable_empty_precision"] >= 0.85
        assert by_stratum["exact_term"]["recall_at"]["12"]["macro"] >= 0.85
        assert overall["mrr"] > 0.5
    finally:
        monkeypatch.undo()
        reset_default_rag_providers()


def test_committed_baseline_report_matches_frozen_fixture():
    repo_root = Path(__file__).resolve().parents[2]
    report_path = repo_root / "docs" / "benchmarks" / "library-retrieval-baseline-20261201.json"
    assert report_path.is_file(), f"Missing baseline benchmark artifact: {report_path}"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["fixture_sha256"] == lq.FIXTURE_SHA256
    assert report["candidate"]["library"]["overall"]["foreign_workspace_leak_count"] == 0
    assert report["candidate"]["library"]["overall"]["count"] == 72
    assert "baseline" in report and "delta_candidate_minus_baseline" in report
