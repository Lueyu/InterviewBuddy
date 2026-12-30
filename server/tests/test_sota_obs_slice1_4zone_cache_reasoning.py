"""Slice 1 SOTA Observability tests: 4-Zone prefix fingerprints, effective KV-Cache Watchdog & reasoning tokens."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.context.zone_fingerprint import (
    compute_four_zone_telemetry,
    refine_prefix_break_zone,
)
from app.ai.harness.loop.stream_runner import record_call_telemetry
from app.ai.llm.adapter import LLMCallResult
from app.ai.llm.dialect import extract_usage_metrics
from app.ai.rsi.attribution import compute_experiment_comparison
from app.ai.rsi.cache_metrics import evaluate_cache_guardrails, summarize_cache_and_reasoning
from app.ai.rsi.watchdog import evaluate_guardrails
from app.ai.telemetry.agent_metrics import summarize_agent
from app.ai.telemetry.chat_trace import persist_chat_otel_trace
from app.ai.telemetry.tracing import merge_otel_genai_attributes
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models import AgentMetric, TraceSpan
from app.models.rsi import RsiExperiment


def test_four_zone_fingerprint_tracks_cross_turn_and_intra_turn_breaks():
    tools = [{"type": "function", "function": {"name": "code_read_slices", "parameters": {"type": "object"}}}]
    sys_msg = {"role": "system", "content": "Stable system instruction " * 80}

    # Turn 1: cold start
    m1 = [sys_msg, {"role": "user", "content": "<context_materials>{}</context_materials>\n\nHello"}]
    fz1 = compute_four_zone_telemetry(m1, tools)
    assert fz1.prefix_break_zone == "cold_start"
    assert fz1.expected_cacheable_tokens == 0
    assert fz1.z1_tokens > 0 and fz1.z4_tail_tokens > 0
    assert fz1.z2_checkpoint_sha is None

    # Turn 2: byte-stable Z1 + Turn 1 verbatim enters Z3 -> expected_cacheable_tokens == Z1
    m2 = [
        sys_msg,
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there!"},
        {"role": "user", "content": "<context_materials>{}</context_materials>\n\nNext Q"},
    ]
    fz2 = compute_four_zone_telemetry(m2, tools, prev_fp=fz1.to_session_fp(), same_turn=False)
    assert fz2.prefix_break_zone == "none"
    assert fz2.z1_static_sha == fz1.z1_static_sha
    assert fz2.expected_cacheable_tokens == fz2.z1_tokens
    assert fz2.z3_msg_count == 2 and fz2.z3_history_sha is not None

    # ReAct Round 2 (same turn): append-only assistant tool_call + tool result -> 100% of Round 1 cacheable
    m2_r2 = [
        *m2,
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "code_read_slices", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "def foo(): return 1"},
    ]
    fz2_r2 = compute_four_zone_telemetry(m2_r2, tools, prev_fp=fz2.to_intra_turn_fp(), same_turn=True)
    assert fz2_r2.prefix_break_zone == "none"
    assert fz2_r2.expected_cacheable_tokens == fz2.full_tokens

    # ReAct Round 3 with ObservationMasker folding older tool output -> z3_observation_masked
    m2_r3_masked = [
        *m2,
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "code_read_slices", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "[observation_masked: round=1 tool=code_read_slices status=ok]"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "function": {"name": "code_read_slices", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": "def bar(): return 2"},
    ]
    fz2_r3 = compute_four_zone_telemetry(m2_r3_masked, tools, prev_fp=fz2_r2.to_intra_turn_fp(), same_turn=True)
    assert fz2_r3.prefix_break_zone == "z3_observation_masked"

    # Context shrink retry -> z3_shrink_refit
    fz_shrink = compute_four_zone_telemetry(m2, tools, prev_fp=fz2.to_intra_turn_fp(), same_turn=True, context_shrink=True)
    assert fz_shrink.prefix_break_zone == "z3_shrink_refit"

    # Zone 1 system drift -> z1_system_or_tools (retains would-have-been-cacheable prefix > 0!)
    m3_z1_drift = [
        {"role": "system", "content": "Mutated system prompt"},
        *m2[1:],
    ]
    fz3_z1 = compute_four_zone_telemetry(
        m3_z1_drift, tools, prev_fp=fz2.to_session_fp(), same_turn=False, provider="deepseek", model="deepseek-chat"
    )
    assert fz3_z1.prefix_break_zone == "z1_system_or_tools"
    assert fz3_z1.expected_cacheable_tokens >= fz2.z1_tokens

    # Provider / model switch -> cold_start with expected_cacheable_tokens == 0
    fz_prev_deepseek = compute_four_zone_telemetry(m1, tools, provider="deepseek", model="deepseek-chat")
    fz_switched_model = compute_four_zone_telemetry(
        m2, tools, prev_fp=fz_prev_deepseek.to_session_fp(), same_turn=False, provider="deepseek", model="deepseek-reasoner"
    )
    assert fz_switched_model.prefix_break_zone == "cold_start"
    assert fz_switched_model.expected_cacheable_tokens == 0

    # Turn-1 user question mentioning `<epoch_checkpoint>` must NOT be misclassified as Zone 2
    m_mention = [sys_msg, {"role": "user", "content": "How does <epoch_checkpoint> work?"}]
    fz_mention = compute_four_zone_telemetry(m_mention, tools)
    assert fz_mention.z2_checkpoint_sha is None and fz_mention.z2_tokens == 0

    # Tool result quoting `[observation_masked` mid-file must NOT inflate obs_masked_count
    m_code_quote = [
        *m2,
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c3", "function": {"name": "code_read_slices", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c3", "content": "line 10: marker = '[observation_masked: example]'"},
    ]
    fz_code_quote = compute_four_zone_telemetry(m_code_quote, tools, prev_fp=fz2.to_intra_turn_fp(), same_turn=True)
    assert fz_code_quote.obs_masked_count == 0
    assert fz_code_quote.prefix_break_zone == "none"

    # Zone 2 Epoch checkpoint added -> z2_epoch_compacted
    m3_epoch = [
        sys_msg,
        {"role": "user", "content": "<epoch_checkpoint>{\"rolling_summary\": \"recap\"}</epoch_checkpoint>"},
        {"role": "assistant", "content": "[epoch_checkpoint_acknowledged]"},
        {"role": "user", "content": "<context_materials>{}</context_materials>\n\nAfter compaction"},
    ]
    fz3_z2 = compute_four_zone_telemetry(m3_epoch, tools, prev_fp=fz2.to_session_fp(), same_turn=False)
    assert fz3_z2.prefix_break_zone == "z2_epoch_compacted"
    assert fz3_z2.z2_checkpoint_sha is not None and fz3_z2.z2_tokens > 0

    # Post-call refinement when provider reports 0 cached on >=1024 expected warm tokens
    assert refine_prefix_break_zone("none", expected_cacheable_tokens=2048, cached_tokens=0, cache_reported=True) == "provider_ttl_or_miss"
    assert refine_prefix_break_zone("none", expected_cacheable_tokens=2048, cached_tokens=1500, cache_reported=True) == "none"
    assert refine_prefix_break_zone("cold_start", expected_cacheable_tokens=0, cached_tokens=0, cache_reported=True) == "cold_start"


def test_extract_usage_metrics_reasoning_tokens_preserves_usage_keys():
    b_u, s_u, c_info = extract_usage_metrics(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 600,
            "total_tokens": 1600,
            "completion_tokens_details": {"reasoning_tokens": 420},
        }
    )
    assert b_u == {"prompt_tokens": 1000, "completion_tokens": 600, "total_tokens": 1600}
    assert s_u == {"prompt_tokens": 1000, "completion_tokens": 600, "total_tokens": 1600}
    assert c_info["reasoning_tokens"] == 420

    _, _, gemini_info = extract_usage_metrics(
        {"prompt_tokens": 500, "completion_tokens": 200, "thoughts_token_count": 150}
    )
    assert gemini_info["reasoning_tokens"] == 150

    _, _, plain_info = extract_usage_metrics({"prompt_tokens": 500, "completion_tokens": 200})
    assert plain_info["reasoning_tokens"] is None


@pytest.mark.asyncio
async def test_sql_and_python_agent_aggregation_parity_for_cache_and_reasoning(db_session, test_workspace, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(cfg, "api_token", "owner-" + uuid4().hex)
    await enroll_token(db_session, cfg.api_token)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def request_db():
        async with factory() as conn:
            yield conn

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    try:
        await db_session.execute(AgentMetric.__table__.delete())
        await db_session.commit()
        rows = [
            AgentMetric(
                kind="study_chat", provider="deepseek", model="deepseek-reasoner", duration_ms=4200,
                ttft_ms=1200, first_reasoning_ms=200, prompt_tokens=3000, completion_tokens=600,
                reasoning_tokens=450, total_tokens=3600, cached_tokens=2000, cache_creation_tokens=300,
                expected_cacheable_tokens=2500, prefix_break_zone="none",
                cost_basis="configured_price", cost_cny=0.01, cache_savings_cny=0.004,
                ok=True, finish_reason="stop", stream=True,
            ),
            AgentMetric(
                kind="study_chat", provider="deepseek", model="deepseek-reasoner", duration_ms=2600,
                ttft_ms=600, first_reasoning_ms=100, prompt_tokens=3000, completion_tokens=400,
                reasoning_tokens=250, total_tokens=3400, cached_tokens=0, cache_creation_tokens=1500,
                expected_cacheable_tokens=2500, prefix_break_zone="z1_system_or_tools",
                cost_basis="configured_price", cost_cny=0.02, cache_savings_cny=0.0,
                ok=True, finish_reason="stop", stream=True,
            ),
        ]
        db_session.add_all(rows)
        await db_session.commit()

        py_summary = summarize_agent(rows)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            resp = await client.get("/ops/metrics/summary", headers={"X-Api-Token": cfg.api_token})
            assert resp.status_code == 200, resp.text
            sql_summary = resp.json()["agent"]

            recent = await client.get("/ops/metrics/recent?limit=5", headers={"X-Api-Token": cfg.api_token})
            assert recent.status_code == 200
            first_item = recent.json()["items"][0]
            assert first_item["reasoning_tokens"] in (250, 450)
            assert first_item["prefix_break_zone"] in ("none", "z1_system_or_tools")
            assert first_item["expected_cacheable_tokens"] == 2500

        # Exact parity between Python summarizer and native PostgreSQL SQL aggregation
        assert sql_summary["cache"]["expected_cacheable_tokens"] == py_summary["cache"]["expected_cacheable_tokens"] == 5000
        assert sql_summary["cache"]["warm_calls"] == py_summary["cache"]["warm_calls"] == 2
        assert sql_summary["cache"]["effective_hit_rate"] == py_summary["cache"]["effective_hit_rate"] == 0.4
        assert sql_summary["cache"]["write_ratio"] == py_summary["cache"]["write_ratio"] == 0.3
        assert sql_summary["cache"]["prefix_break_zones"] == py_summary["cache"]["prefix_break_zones"] == {
            "none": 1,
            "z1_system_or_tools": 1,
        }
        assert sql_summary["reasoning"]["calls"] == py_summary["reasoning"]["calls"] == 2
        assert sql_summary["reasoning"]["total_tokens"] == py_summary["reasoning"]["total_tokens"] == 700
        assert sql_summary["reasoning"]["avg_tokens"] == py_summary["reasoning"]["avg_tokens"] == 350.0
        assert sql_summary["reasoning"]["reasoning_ratio"] == py_summary["reasoning"]["reasoning_ratio"] == 0.7
        assert sql_summary["reasoning"]["p95_first_reasoning_ms"] == py_summary["reasoning"]["p95_first_reasoning_ms"] == 200
        assert sql_summary["reasoning"]["avg_thinking_duration_ms"] == py_summary["reasoning"]["avg_thinking_duration_ms"] == 750
        # TPS uses decode start = min(ttft_ms, first_reasoning_ms):
        # Row 1: 600 / ((4200 - 200) / 1000) = 150.0; Row 2: 400 / ((2600 - 100) / 1000) = 160.0 -> avg 155.0
        assert sql_summary["reasoning"]["avg_output_tps"] == pytest.approx(155.0, abs=0.1)
        assert sql_summary["reasoning"]["avg_output_tps"] == pytest.approx(py_summary["reasoning"]["avg_output_tps"], abs=0.05)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_watchdog_and_rollout_catch_effective_cache_regression_and_signals_ingest(db_session, test_workspace):
    now = datetime.now(timezone.utc)
    exp = RsiExperiment(
        slug=f"cache-reg-{uuid4().hex[:8]}",
        tier=RsiExperiment.TIER_1,
        target_domain="prompt",
        hypothesis="Test KV-cache regression detection in Watchdog",
        status=RsiExperiment.STATUS_CANARY_10,
        traffic_pct=10,
        created_at=now - timedelta(hours=1),
    )
    db_session.add(exp)
    await db_session.flush()

    # Control: 20 warm calls with 80% effective cache hit rate across 3 workspaces
    # Canary: 20 warm calls with 10% effective cache hit rate (drop = -70pp > 20pp threshold) + Z1 breaks
    for i in range(20):
        db_session.add(
            AgentMetric(
                kind="study_chat", provider="deepseek", model="deepseek-chat",
                duration_ms=800, ttft_ms=250, stream=True, ok=True,
                prompt_tokens=3000, completion_tokens=200, total_tokens=3200,
                cached_tokens=2000, expected_cacheable_tokens=2500, prefix_break_zone="none",
                experiment_id=exp.id, variant="control",
                workspace_id=test_workspace.id,
            )
        )
        db_session.add(
            AgentMetric(
                kind="study_chat", provider="deepseek", model="deepseek-chat",
                duration_ms=850, ttft_ms=260, stream=True, ok=True,
                prompt_tokens=3000, completion_tokens=200, total_tokens=3200,
                cached_tokens=250, cache_creation_tokens=1800,
                expected_cacheable_tokens=2500, prefix_break_zone="z1_system_or_tools",
                experiment_id=exp.id, variant="canary",
                workspace_id=test_workspace.id,
                correlation_id=f"sess-{i}",
            )
        )
    await db_session.commit()

    comp = await compute_experiment_comparison(db_session, exp)
    assert comp["control"]["effective_cache_hit_rate"] == pytest.approx(0.8, abs=0.01)
    assert comp["canary"]["effective_cache_hit_rate"] == pytest.approx(0.1, abs=0.01)
    assert comp["deltas"]["effective_cache_hit_rate_pp"] == pytest.approx(-70.0, abs=0.1)

    verdict = evaluate_guardrails(comp, tier=RsiExperiment.TIER_1)
    assert verdict["breached"] is True
    assert any("effective_cache_hit_drop" in r for r in verdict["reasons"])
    assert any("z1_prefix_instability" in r for r in verdict["reasons"])
    assert any("cache_churn_detected" in w for w in verdict["warnings"])

    # Noisy 1-sample control baseline must NOT trigger relative cache drop rollback
    noisy_reasons, _ = evaluate_cache_guardrails(
        {"warm_cache_calls": 20, "effective_cache_hit_rate": 0.78, "prefix_break_zones": {"none": 20}},
        {"effective_cache_hit_rate_pp": -22.0},
        control={"warm_cache_calls": 1, "effective_cache_hit_rate": 1.0},
        cfg={"cache_min_samples": 20, "max_effective_cache_drop_pp": 20.0},
        ws_diversity_blocked=False,
    )
    assert noisy_reasons == []


@pytest.mark.asyncio
async def test_chat_otel_trace_persists_four_zone_and_prompt_fingerprints(db_session, test_workspace):
    from app.models import StudySession

    sess = StudySession(workspace_id=test_workspace.id, title="4-zone trace test", context={})
    db_session.add(sess)
    await db_session.flush()

    trace_dict = {
        "latency": {"finalizing_ms": 950},
        "calls": [
            {
                "provider": "deepseek",
                "requested_model": "deepseek-reasoner",
                "reported_model": "deepseek-reasoner",
                "elapsed_ms": 900,
                "outcome": "completed",
                "four_zone": {
                    "z1_static_sha": "1111222233334444",
                    "z2_checkpoint_sha": None,
                    "z3_history_sha": "aaaabbbbccccdddd",
                    "z1_tokens": 1800,
                    "z2_tokens": 0,
                    "z3_tokens": 600,
                    "z4_tail_tokens": 300,
                    "expected_cacheable_tokens": 2400,
                    "prefix_break_zone": "none",
                },
                "expected_cacheable_tokens": 2400,
                "prefix_break_zone": "none",
            }
        ],
        "four_zone": {
            "z1_static_sha": "1111222233334444",
            "z2_checkpoint_sha": None,
            "z3_history_sha": "aaaabbbbccccdddd",
            "z1_tokens": 1800,
            "z2_tokens": 0,
            "z3_tokens": 600,
            "z4_tail_tokens": 300,
            "expected_cacheable_tokens": 2400,
            "prefix_break_zone": "none",
        },
        "agent_react": {"stop_reason": "completed", "rounds_used": 1, "tool_calls_executed": 0, "steps": []},
    }
    record_call_telemetry(
        trace_dict,
        trace_dict["calls"][0],
        LLMCallResult(
            ok=True,
            content="answer",
            finish_reason="stop",
            usage={"prompt_tokens": 2700, "completion_tokens": 400, "total_tokens": 3100},
            meta={
                "cached_tokens": 2100,
                "cache_creation_tokens": 200,
                "cache_hit_rate": 0.7778,
                "cache_savings_cny": 0.003,
                "reasoning_tokens": 280,
                "first_reasoning_ms": 120,
                "first_content_ms": 620,
                "prompt_bundle_version": "study_chat@v1",
                "prompt_sha256": "p" * 64,
                "tool_schema_sha256": "t" * 64,
                "prefix_break_zone": "none",
                "expected_cacheable_tokens": 2400,
            },
        ),
    )

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    class _Sink:
        def open_session(self):
            return factory()

    await persist_chat_otel_trace(
        {"row": sess, "message_id": 999, "attempt": 1, "action": "explain", "question": "test 4-zone"},
        trace_dict,
        status="completed",
        trace_sink=_Sink(),
    )
    assert trace_dict.get("trace_db_id") is not None
    spans = (
        await db_session.scalars(
            select(TraceSpan).where(TraceSpan.trace_id == trace_dict["trace_db_id"])
        )
    ).all()
    llm_span = next(sp for sp in spans if sp.span_kind == "LLM")
    assert llm_span.detail["prompt_sha256"] == "p" * 64
    assert llm_span.detail["tool_schema_sha256"] == "t" * 64
    assert llm_span.detail["reasoning_tokens"] == 280
    assert llm_span.detail["prefix_break_zone"] == "none"
    assert llm_span.attributes["gen_ai.usage.reasoning_tokens"] == 280
    assert llm_span.attributes["gen_ai.usage.cache_creation_tokens"] == 200
    assert llm_span.attributes["interviewbuddy.prefix_break_zone"] == "none"
    assert llm_span.attributes["interviewbuddy.z1_static_sha"] == "1111222233334444"

    # Quick direct check on merge_otel_genai_attributes for Z2/Z3 hashes
    attrs = merge_otel_genai_attributes(
        name="turn.study_chat",
        span_kind="SERVER",
        detail={"four_zone": {"z1_static_sha": "z1", "z2_checkpoint_sha": "z2", "z3_history_sha": "z3", "prefix_break_zone": "z2_epoch_compacted"}},
    )
    assert attrs["interviewbuddy.z2_checkpoint_sha"] == "z2"
    assert attrs["interviewbuddy.z3_history_sha"] == "z3"
    assert attrs["interviewbuddy.prefix_break_zone"] == "z2_epoch_compacted"


@pytest.mark.asyncio
async def test_slice1_migration_sql_is_idempotent(db_session):
    from pathlib import Path
    from sqlalchemy import text

    mig_path = Path(__file__).resolve().parents[1] / "migrations" / "20261230_sota_obs_slice1_4zone_reasoning.sql"
    sql = mig_path.read_text(encoding="utf-8")
    # Execute twice back-to-back to verify idempotent Expand-Contract safety
    await db_session.execute(text(sql))
    await db_session.execute(text(sql))
    await db_session.commit()
    cols = (
        await db_session.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'agent_metrics'"
            )
        )
    ).scalars().all()
    for expected in ("reasoning_tokens", "first_reasoning_ms", "prefix_break_zone", "expected_cacheable_tokens"):
        assert expected in cols
