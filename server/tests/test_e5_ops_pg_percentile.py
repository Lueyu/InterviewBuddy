"""E5 regression tests: PostgreSQL native percentile_disc & cohort SQL pushdown for _agent_block."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, insert
from sqlalchemy.dialects import postgresql

from app.ai.telemetry.agent_metrics import percentile, summarize_agent
from app.api.v1 import ops
from app.api.v1.ops_agent_agg import (
    agent_where_clauses,
    build_by_model_query,
    build_by_transport_query,
    build_cohort_query,
    build_errors_query,
    build_finish_reasons_query,
    build_overview_query,
)
from app.models import AgentMetric
from app.platform.runtime import failure_signals as signals


def _compile_pg(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_sql_queries_compile_to_postgres_percentile_disc_without_limit_5001():
    """Unit check (no DB required): every aggregation query uses PG ordered-set SQL and zero LIMIT 5001."""
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    filters = agent_where_clauses(14, None, window_start=lambda d: now - timedelta(days=d))

    overview_sql = _compile_pg(build_overview_query(filters))
    by_model_sql = _compile_pg(build_by_model_query(filters))
    by_transport_sql = _compile_pg(build_by_transport_query(filters))
    by_prompt_sql = _compile_pg(build_cohort_query(filters, AgentMetric.prompt_bundle_version, "unversioned", 12))
    by_release_sql = _compile_pg(build_cohort_query(filters, AgentMetric.release_sha, "unknown", 10))
    errors_sql = _compile_pg(build_errors_query(filters))
    finish_sql = _compile_pg(build_finish_reasons_query(filters))

    for sql in (overview_sql, by_model_sql, by_transport_sql, by_prompt_sql, by_release_sql):
        assert "percentile_disc" in sql.lower(), sql
        assert "within group" in sql.lower(), sql
        assert "filter (where" in sql.lower(), sql
        assert "5001" not in sql, sql

    assert "array[" in overview_sql.lower(), overview_sql
    assert "mode() within group" in by_model_sql.lower(), by_model_sql
    assert "limit 12" in errors_sql.lower(), errors_sql
    assert "limit 8" in finish_sql.lower(), finish_sql
    assert "limit 10" in by_model_sql.lower(), by_model_sql
    assert "limit 12" in by_prompt_sql.lower(), by_prompt_sql
    assert "limit 10" in by_release_sql.lower(), by_release_sql


@pytest.mark.asyncio
async def test_agent_block_fallback_on_broken_session_records_failure():
    execute_called = False

    class _NestedTx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class BrokenSession:
        def begin_nested(self):
            return _NestedTx()

        async def execute(self, *args, **kwargs):
            nonlocal execute_called
            execute_called = True
            raise RuntimeError("synthetic-broken-db")

    before = signals.failure_snapshot()["counts"][signals.FailureCode.OPS_AGENT]
    res = await ops._agent_block(BrokenSession(), days=14)
    after = signals.failure_snapshot()["counts"][signals.FailureCode.OPS_AGENT]
    assert execute_called is True
    assert res == {**summarize_agent([]), "unavailable": True}
    assert after == before + 1


def _assert_summary_parity(sql_res: dict, mem_res: dict) -> None:
    """Deep exact parity comparison between SQL-pushed _agent_block and in-memory summarize_agent."""
    assert set(sql_res.keys()) == set(mem_res.keys())
    for key in (
        "calls",
        "truncated",
        "ok_rate",
        "errors",
        "latency_ms",
        "ttft_ms",
        "tokens",
        "cache_hit_rate",
        "unknown_cost_calls",
        "cost_basis",
        "stream_share",
    ):
        assert sql_res[key] == mem_res[key], f"Mismatch in {key}: sql={sql_res[key]!r} vs mem={mem_res[key]!r}"

    assert sql_res["cache"]["cached_tokens"] == mem_res["cache"]["cached_tokens"]
    assert sql_res["cache"]["cache_creation_tokens"] == mem_res["cache"]["cache_creation_tokens"]
    assert sql_res["cache"]["hit_rate"] == mem_res["cache"]["hit_rate"]
    assert sql_res["cache"]["savings_cny"] == pytest.approx(mem_res["cache"]["savings_cny"], abs=1e-9)
    assert sql_res["cache_savings_cny"] == pytest.approx(mem_res["cache_savings_cny"], abs=1e-9)
    assert sql_res["configured_cost_cny"] == pytest.approx(mem_res["configured_cost_cny"], abs=1e-9)
    if mem_res["cost_estimate_cny"] is None:
        assert sql_res["cost_estimate_cny"] is None
    else:
        assert sql_res["cost_estimate_cny"] == pytest.approx(mem_res["cost_estimate_cny"], abs=1e-9)

    assert sorted(sql_res["finish_reasons"], key=lambda r: (-r["count"], r["name"])) == sorted(
        mem_res["finish_reasons"], key=lambda r: (-r["count"], r["name"])
    )

    def _compare_list(field: str, key_col: str, cost_fields: tuple[str, ...] = ()):
        s_items = sorted(sql_res[field], key=lambda item: (-item["calls"], item[key_col]))
        m_items = sorted(mem_res[field], key=lambda item: (-item["calls"], item[key_col]))
        assert len(s_items) == len(m_items), f"{field} length mismatch: {len(s_items)} vs {len(m_items)}"
        for s_row, m_row in zip(s_items, m_items):
            assert set(s_row.keys()) == set(m_row.keys())
            for k in m_row:
                if k in cost_fields:
                    if m_row[k] is None:
                        assert s_row[k] is None, f"{field}[{m_row[key_col]}].{k}"
                    else:
                        assert s_row[k] == pytest.approx(m_row[k], abs=1e-6), f"{field}[{m_row[key_col]}].{k}"
                else:
                    assert s_row[k] == m_row[k], f"{field}[{m_row[key_col]}].{k}: {s_row[k]!r} != {m_row[k]!r}"

    _compare_list("by_model", "model", cost_fields=("cost_cny", "configured_cost_cny"))
    _compare_list("by_transport", "transport")
    _compare_list("by_prompt_version", "prompt_bundle_version", cost_fields=("configured_cost_cny",))
    _compare_list("by_release_sha", "release_sha", cost_fields=("configured_cost_cny",))


@pytest.mark.asyncio
async def test_sql_agent_block_exact_parity_with_summarize_agent(db_session):
    """Real PostgreSQL parity across diverse datasets, filters, windows, and edge cases."""
    await db_session.execute(AgentMetric.__table__.delete())
    await db_session.commit()

    now = datetime.now(timezone.utc)
    rows = [
        # Model A (4 rows): mixed transports (mode = byok_user), mixed stream, zero ttft, configured_price
        AgentMetric(
            kind="llm", provider="gateway", model="model-alpha", transport="byok_user",
            duration_ms=100, ttft_ms=0, prompt_tokens=200, completion_tokens=50, total_tokens=250,
            cached_tokens=100, cache_creation_tokens=20, cache_savings_cny=0.00012,
            cost_basis="configured_price", cost_cny=0.001, ok=True, finish_reason="stop", stream=True,
            prompt_bundle_version="v1.0", release_sha="sha-aaa", created_at=now - timedelta(hours=1),
        ),
        AgentMetric(
            kind="llm", provider="gateway", model="model-alpha", transport="byok_user",
            duration_ms=250, ttft_ms=80, prompt_tokens=300, completion_tokens=80, total_tokens=380,
            cached_tokens=150, cache_creation_tokens=0, cache_savings_cny=0.00018,
            cost_basis="configured_price", cost_cny=0.002, ok=True, finish_reason="stop", stream=True,
            prompt_bundle_version="v1.0", release_sha="sha-aaa", created_at=now - timedelta(hours=2),
        ),
        AgentMetric(
            kind="llm", provider="gateway", model="model-alpha", transport="byok_user",
            duration_ms=400, ttft_ms=90, prompt_tokens=100, completion_tokens=40, total_tokens=140,
            cached_tokens=0, cache_creation_tokens=10, cache_savings_cny=0.0,
            cost_basis="configured_price", cost_cny=0.0015, ok=False, error_kind="timeout", finish_reason="",
            stream=True, prompt_bundle_version="v1.0", release_sha="sha-aaa", created_at=now - timedelta(hours=3),
        ),
        AgentMetric(
            kind="llm", provider="gateway", model="model-alpha", transport="server_env",
            duration_ms=1200, ttft_ms=7300, prompt_tokens=400, completion_tokens=100, total_tokens=500,
            cached_tokens=200, cache_creation_tokens=0, cache_savings_cny=0.00025,
            cost_basis="configured_price", cost_cny=0.003, ok=True, finish_reason="length", stream=False,
            prompt_bundle_version="v1.1", release_sha="sha-aaa", created_at=now - timedelta(hours=4),
        ),
        # Model B (3 rows): partial pricing (configured_price + token_only + configured_price w/ None cost)
        AgentMetric(
            kind="llm", provider="gateway", model="model-beta", transport="edge_local",
            duration_ms=500, ttft_ms=45, prompt_tokens=500, completion_tokens=100, total_tokens=600,
            cached_tokens=250, cache_creation_tokens=50, cache_savings_cny=0.0005,
            cost_basis="configured_price", cost_cny=0.004, ok=True, finish_reason="stop", stream=True,
            prompt_bundle_version="v1.1", release_sha="sha-bbb", created_at=now - timedelta(hours=5),
        ),
        AgentMetric(
            kind="llm", provider="gateway", model="model-beta", transport="edge_local",
            duration_ms=650, ttft_ms=None, prompt_tokens=0, completion_tokens=0, total_tokens=0,
            cached_tokens=0, cache_creation_tokens=0, cache_savings_cny=None,
            cost_basis="token_only", cost_cny=None, ok=False, error_kind="rate_limit", finish_reason=None,
            stream=True, prompt_bundle_version="", release_sha="", created_at=now - timedelta(hours=6),
        ),
        AgentMetric(
            kind="llm", provider="fixture", billing_call_id="bill-override-1", model="model-beta", transport="",
            duration_ms=800, ttft_ms=150, prompt_tokens=100, completion_tokens=20, total_tokens=120,
            cached_tokens=0, cache_creation_tokens=0, cache_savings_cny=None,
            cost_basis="configured_price", cost_cny=None, ok=True, finish_reason="tool_calls", stream=True,
            prompt_bundle_version=None, release_sha=None, created_at=now - timedelta(hours=7),
        ),
        # Unknown model (2 rows: None and "") -> token_only basis
        AgentMetric(
            kind="llm", provider="gateway", model=None, transport=None,
            duration_ms=0, ttft_ms=300, prompt_tokens=50, completion_tokens=10, total_tokens=60,
            cached_tokens=10, cache_creation_tokens=0, cache_savings_cny=None,
            cost_basis="token_only", cost_cny=None, ok=True, finish_reason="stop", stream=False,
            prompt_bundle_version="v1.0", release_sha="sha-bbb", created_at=now - timedelta(hours=8),
        ),
        AgentMetric(
            kind="llm", provider="gateway", model="", transport=None,
            duration_ms=150, ttft_ms=60, prompt_tokens=50, completion_tokens=10, total_tokens=60,
            cached_tokens=0, cache_creation_tokens=0, cache_savings_cny=None,
            cost_basis="token_only", cost_cny=None, ok=False, error_kind="timeout", finish_reason=None,
            stream=True, prompt_bundle_version="v1.0", release_sha="sha-bbb", created_at=now - timedelta(hours=9),
        ),
        # Excluded rows (must NOT affect 14-day production summary):
        # 1) is_eval=True
        AgentMetric(
            kind="llm", provider="gateway", model="model-eval", duration_ms=9999, ok=False,
            error_kind="eval_err", is_eval=True, created_at=now - timedelta(hours=1),
        ),
        # 2) fixture without billing_call_id
        AgentMetric(
            kind="llm", provider="fixture", billing_call_id=None, model="model-fixture", duration_ms=8888,
            ok=False, error_kind="fixture_err", created_at=now - timedelta(hours=1),
        ),
        # 3) older than 14 days (should appear only when days=60)
        AgentMetric(
            kind="llm", provider="gateway", model="model-old", transport="server_env",
            duration_ms=3333, ttft_ms=222, prompt_tokens=90, completion_tokens=10, total_tokens=100,
            cost_basis="configured_price", cost_cny=0.01, ok=True, finish_reason="stop", stream=True,
            prompt_bundle_version="v0.9", release_sha="sha-old", created_at=now - timedelta(days=35),
        ),
    ]
    db_session.add_all(rows)
    await db_session.commit()

    # Verify exact parity across default window, model filters, unknown model, empty filter, and wide window
    for days, model_filter in (
        (14, None),
        (14, "model-alpha"),
        (14, "model-beta"),
        (14, "unknown"),
        (14, "nonexistent-model"),
        (60, None),
    ):
        expected_rows = (await db_session.execute(ops._agent_query(days, model_filter))).scalars().all()
        expected = summarize_agent(expected_rows, truncated=False)
        actual = await ops._agent_block(db_session, days=days, model=model_filter)
        _assert_summary_parity(actual, expected)


@pytest.mark.asyncio
async def test_sql_agent_block_discrete_nearest_rank_and_empty_window(db_session):
    """Explicitly lock PG percentile_disc nearest-rank semantics: [80,90]->p50=80, [300,450,1200]->p95=1200, [0]->0."""
    await db_session.execute(AgentMetric.__table__.delete())
    await db_session.commit()

    empty = await ops._agent_block(db_session, days=14)
    assert empty == summarize_agent([], truncated=False)
    assert empty["truncated"] is False

    db_session.add_all(
        [
            AgentMetric(kind="llm", provider="gateway", model="m1", duration_ms=1200, ttft_ms=300, stream=False, ok=True),
            AgentMetric(kind="llm", provider="gateway", model="m2", duration_ms=300, ttft_ms=80, stream=True, ok=True),
            AgentMetric(kind="llm", provider="gateway", model="m2", duration_ms=450, ttft_ms=90, stream=True, ok=True),
        ]
    )
    await db_session.commit()
    res = await ops._agent_block(db_session, days=14)
    assert res["latency_ms"] == {"p50": 450, "p95": 1200, "p99": 1200, "avg": (300 + 450 + 1200) // 3}
    assert res["ttft_ms"] == {"p50": 80, "p95": 90, "count": 2}

    await db_session.execute(AgentMetric.__table__.delete())
    db_session.add(AgentMetric(kind="llm", provider="gateway", model="m0", duration_ms=0, ttft_ms=0, stream=True, ok=True))
    await db_session.commit()
    zero_res = await ops._agent_block(db_session, days=14)
    assert zero_res["latency_ms"] == {"p50": 0, "p95": 0, "p99": 0, "avg": 0}
    assert zero_res["ttft_ms"] == {"p50": 0, "p95": 0, "count": 1}


@pytest.mark.asyncio
async def test_sql_agent_block_scale_over_5050_rows_uses_pg_percentile_disc_and_no_limit_5001(db_session):
    """Scale & O(1)-memory check: > 5,050 rows aggregated natively in Postgres without LIMIT 5001."""
    await db_session.execute(AgentMetric.__table__.delete())
    await db_session.commit()

    total_rows = 5120
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    payload = []
    durations: list[int] = []
    ttfts: list[int] = []
    for i in range(1, total_rows + 1):
        dur = (i * 17) % 2000 + 10
        is_stream = i % 2 == 0
        ttft = ((i * 13) % 500) if is_stream else 9999
        ok = i % 10 != 0
        durations.append(dur)
        if is_stream:
            ttfts.append(ttft)
        payload.append(
            {
                "kind": "llm",
                "provider": "gateway",
                "model": "scale-pro" if i % 3 else "scale-flash",
                "transport": "byok_user" if i % 4 else "server_env",
                "duration_ms": dur,
                "ttft_ms": ttft,
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
                "cached_tokens": 25,
                "cache_creation_tokens": 5,
                "cache_savings_cny": 0.0001,
                "cost_basis": "configured_price",
                "cost_cny": 0.001,
                "ok": ok,
                "error_kind": None if ok else "timeout",
                "finish_reason": "stop" if ok else None,
                "stream": is_stream,
                "prompt_bundle_version": "v2.0" if i % 5 else "v1.9",
                "release_sha": "sha-scale-1",
                "is_eval": False,
                "created_at": now,
            }
        )

    await db_session.execute(insert(AgentMetric.__table__), payload)
    await db_session.commit()

    executed_sql: list[str] = []
    sync_engine = db_session.bind.sync_engine

    def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        executed_sql.append(statement)

    event.listen(sync_engine, "before_cursor_execute", _capture_sql)
    try:
        result = await ops._agent_block(db_session, days=14)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture_sql)

    assert executed_sql, "Expected SQL statements to be executed"
    assert any("percentile_disc" in s.lower() and "within group" in s.lower() for s in executed_sql), executed_sql
    assert all("5001" not in s for s in executed_sql), f"Unexpected LIMIT 5001 row scan: {executed_sql}"
    assert all("select agent_metrics.id, agent_metrics.kind" not in s.lower() for s in executed_sql), executed_sql

    assert result["calls"] == total_rows
    assert result["truncated"] is False
    assert result["ok_rate"] == 90.0
    assert result["errors"] == {"timeout": total_rows // 10}
    assert result["latency_ms"] == {
        "p50": percentile(durations, 0.5),
        "p95": percentile(durations, 0.95),
        "p99": percentile(durations, 0.99),
        "avg": sum(durations) // total_rows,
    }
    assert result["ttft_ms"] == {
        "p50": percentile(ttfts, 0.5),
        "p95": percentile(ttfts, 0.95),
        "count": len(ttfts),
    }
    assert result["tokens"] == {
        "prompt": 100 * total_rows,
        "completion": 50 * total_rows,
        "total": 150 * total_rows,
    }
    assert result["cache_hit_rate"] == 0.25
    assert result["cost_basis"] == "configured_price"
    assert result["cost_estimate_cny"] == pytest.approx(0.001 * total_rows, abs=1e-6)
    assert result["unknown_cost_calls"] == 0
    assert result["stream_share"] == 50.0
    assert len(result["by_model"]) == 2
    assert sum(m["calls"] for m in result["by_model"]) == total_rows
    assert result["by_model"][0]["primary_transport"] == "byok_user"
