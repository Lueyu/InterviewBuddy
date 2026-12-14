"""4-Stage Hybrid RAG Ablation Evaluator on Frozen A4 Benchmark (KNOWN_ISSUES A1).

Runs all 4 retrieval stages against the SHA-256-locked 72-query `library_quality_v1.json`
fixture in an isolated PostgreSQL `*_test` database (`pgvector` HNSW + `jieba` `tsvector`),
enforcing `block_outbound_network()` and recording Recall@5/@12, MRR, NDCG@5/@12,
span_hit_rate, unanswerable_empty_precision, and p50/p95 latency deltas.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from acceptance.library_quality import (  # noqa: E402
    FIXTURE_SHA256,
    _drop_isolated_db,
    _prepare_isolated_db,
    _scrub_provider_env,
    block_outbound_network,
    read_fixture,
    seed_fixture_corpus,
)
from app.ai.rag import RetrievalMode, sync_workspace_library_chunks, using_retrieval_mode
from app.domains.study.context_snapshot import library_sources  # noqa: E402

STAGES: tuple[RetrievalMode, ...] = (
    "lexical",
    "chunked_bm25",
    "hybrid_rrf",
    "hybrid_rrf_rerank",
)


async def run_four_stage_ablation_in_session(session, fixture: dict | None = None) -> dict:
    """Seed A4 corpus once and measure all 4 stages identically (zero external I/O)."""
    loaded = fixture or read_fixture()
    ws_id, key_by_item, foreign_items = await seed_fixture_corpus(session, loaded)

    # Pre-warm versioned search_chunks index once in current transaction (flush only so pytest rollback stays clean!)
    sync_stats = await sync_workspace_library_chunks(session, ws_id)
    await session.flush()

    from time import perf_counter
    from acceptance.library_quality import aggregate_metrics, score_query_result

    stage_results: dict[str, dict] = {}
    from app.ai.llm.adapter.telemetry_sink import eval_context

    with eval_context(), block_outbound_network():
        for stage in STAGES:
            rows = []
            with using_retrieval_mode(stage):
                for case in loaded["queries"]:
                    t0 = perf_counter()
                    res = await library_sources(session, ws_id, case["query"])
                    elapsed_ms = (perf_counter() - t0) * 1000.0
                    rows.append(
                        score_query_result(
                            case,
                            res["sources"],
                            key_by_item,
                            foreign_items,
                            elapsed_ms,
                        )
                    )
            agg = aggregate_metrics(rows, loaded)
            stage_results[stage] = agg

    lex = stage_results["lexical"]["overall"]
    final = stage_results["hybrid_rrf_rerank"]["overall"]

    summary_table = []
    for stage in STAGES:
        ov = stage_results[stage]["overall"]
        by_st = stage_results[stage]["by_stratum"]
        summary_table.append(
            {
                "stage": stage,
                "recall_at_5": round(ov["recall_at"]["5"]["macro"], 4),
                "recall_at_12": round(ov["recall_at"]["12"]["macro"], 4),
                "pooled_recall_at_12": round(ov["recall_at"]["12"]["pooled"], 4),
                "mrr": round(ov["mrr"], 4),
                "ndcg_at_5": round(ov["ndcg_at"]["5"], 4),
                "ndcg_at_12": round(ov["ndcg_at"]["12"], 4),
                "exact_term_recall_at_12": round(by_st["exact_term"]["recall_at"]["12"]["macro"], 4),
                "colloquial_recall_at_12": round(by_st["colloquial_paraphrase"]["recall_at"]["12"]["macro"], 4),
                "cross_source_recall_at_12": round(by_st["cross_source_synthesis"]["recall_at"]["12"]["macro"], 4),
                "unanswerable_empty_precision": round(ov["unanswerable_empty_precision"], 4),
                "span_hit_rate": round(ov["span_hit_rate"], 4) if ov["span_hit_rate"] is not None else None,
                "foreign_workspace_leak_count": ov["foreign_workspace_leak_count"],
                "latency_ms_p50": ov["latency_ms_p50"],
                "latency_ms_p95": ov["latency_ms_p95"],
            }
        )

    return {
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "benchmark": "rag_a1_four_stage_ablation_v1",
        "fixture": "library_quality_v1.json",
        "fixture_sha256": FIXTURE_SHA256,
        "index_sync": sync_stats,
        "ablation_table": summary_table,
        "gain_over_lexical_baseline": {
            "recall_at_5_delta": round(
                final["recall_at"]["5"]["macro"] - lex["recall_at"]["5"]["macro"], 4
            ),
            "recall_at_12_delta": round(
                final["recall_at"]["12"]["macro"] - lex["recall_at"]["12"]["macro"], 4
            ),
            "mrr_delta": round(final["mrr"] - lex["mrr"], 4),
            "ndcg_at_12_delta": round(final["ndcg_at"]["12"] - lex["ndcg_at"]["12"], 4),
            "colloquial_recall_at_12_delta": round(
                stage_results["hybrid_rrf_rerank"]["by_stratum"]["colloquial_paraphrase"]["recall_at"]["12"]["macro"]
                - stage_results["lexical"]["by_stratum"]["colloquial_paraphrase"]["recall_at"]["12"]["macro"],
                4,
            ),
            "unanswerable_empty_precision_delta": round(
                final["unanswerable_empty_precision"] - lex["unanswerable_empty_precision"], 4
            ),
        },
        "stages_detail": stage_results,
    }


async def _cli_async(base_db_url: str, out_path: Path) -> int:
    _scrub_provider_env()
    test_db_url, admin_dsn, db_name = await _prepare_isolated_db(base_db_url, SERVER_DIR)
    engine = create_async_engine(test_db_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            report = await run_four_stage_ablation_in_session(session)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report["ablation_table"], ensure_ascii=False, indent=2))
        print("Gain over lexical:", json.dumps(report["gain_over_lexical_baseline"], ensure_ascii=False))
        return 0
    finally:
        await engine.dispose()
        await _drop_isolated_db(admin_dsn, db_name)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    return asyncio.run(_cli_async(args.database_url, args.out))


if __name__ == "__main__":
    raise SystemExit(main())
