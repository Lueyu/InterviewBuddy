"""End-to-end PostgreSQL tests for Plan 3 full-stack MECE 7-domain observability APIs & probes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.mcp.gateway import McpCircuitBreaker
from app.ai.telemetry.metrics import render_prometheus_metrics
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models.checkpoint import AgentCheckpoint
from app.models.knowledge import KnowledgeDocument
from app.models.memory import MemoryItem
from app.models.metric import AgentMetric
from app.models.rsi import MessageFeedback, RsiEvalJob, RsiOnlineEval
from app.models.search_chunk import SearchChunk
from app.models.study_chat import StudyMessage, StudySession
from app.models.system_diagnostic import SystemDiagnostic
from app.models.trace import DecisionRecord, Event, Trace, TraceSpan
from app.models.trajectory import AgentTrajectory
from app.platform.runtime.runtime_probes import (
    record_concurrency_event,
    record_event_loop_lag_ms,
    record_memory_event,
    record_rag_rerank_mode,
    record_security_event,
    record_study_active_peak,
    reset_runtime_probes_for_test,
)
from app.platform.security.chat_secret_guard import redact_telemetry_text, scrub_chat_secrets


async def _setup(db_session, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(cfg, "api_token", "owner-" + uuid4().hex)
    await enroll_token(db_session, cfg.api_token)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def request_db():
        async with factory() as conn:
            yield conn

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    return db_session, cfg


async def _clear_global_ops_tables(db) -> None:
    await db.execute(update(DecisionRecord).values(trace_id=None))
    for model in (
        RsiOnlineEval,
        RsiEvalJob,
        MessageFeedback,
        AgentTrajectory,
        TraceSpan,
        Trace,
        AgentMetric,
        SystemDiagnostic,
        AgentCheckpoint,
        Event,
    ):
        await db.execute(model.__table__.delete())
    await db.commit()


@pytest.mark.asyncio
async def test_plan3_ops_endpoints_require_owner_auth(db_session, test_workspace, monkeypatch):
    _, cfg = await _setup(db_session, monkeypatch)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            for path in (
                "/ops/harness/triage",
                "/ops/cognitive/health",
                "/ops/system/stability",
                "/ops/traces",
            ):
                assert (await client.get(path)).status_code == 401
                ok = await client.get(path, headers={"X-Api-Token": cfg.api_token})
                assert ok.status_code == 200, f"{path}: {ok.text}"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_plan3_full_7_domain_apis_and_probes(db_session, test_workspace, monkeypatch):
    db, cfg = await _setup(db_session, monkeypatch)
    reset_runtime_probes_for_test()
    try:
        await _clear_global_ops_tables(db)
        now = datetime.now(timezone.utc)
        ws_id = test_workspace.id

        # 1. Runtime probes + secret scrub hygiene (telemetry redaction must NOT inflate chat counter)
        record_concurrency_event("study_capacity_429", 2)
        record_concurrency_event("rate_limit_llm_429", 4)
        record_study_active_peak(7)
        record_security_event("outbound_blocked", 1)
        scrub_chat_secrets("my key is sk-proj-1234567890abcdefghij1234")
        redact_telemetry_text("telemetry leak sk-proj-9999999999abcdefghij9999")
        record_memory_event("nli_degraded_no_supersede", 2)
        record_memory_event("epoch_llm_fail_open", 1)
        record_rag_rerank_mode("cross_encoder", 19)
        record_rag_rerank_mode("degraded_bm25", 1)
        record_event_loop_lag_ms(3.2)
        record_event_loop_lag_ms(14.8)
        breaker = McpCircuitBreaker(failure_threshold=2, name="evidence_mcp")
        breaker.record_transport_failure()
        breaker.record_transport_failure()
        assert breaker.state == "OPEN"

        # 2. Seed StudySession + StudyMessage (1 completed with prompt_assembly_snapshot & 4-zone, 1 generating)
        sess = StudySession(workspace_id=ws_id, title="RAG 排障会话")
        db.add(sess)
        await db.flush()
        msg_done = StudyMessage(
            session_id=sess.id,
            request_id="req-" + uuid4().hex[:8],
            role="assistant",
            content="已定位 Z1 断链与路径报错。",
            status="completed",
            action="reply",
            model="deepseek-chat",
            coach={
                "trace": {
                    "generation_mode": "llm",
                    "prompt_assembly_snapshot": {
                        "layer0_blocks": ["system_core", "tool_contracts"],
                        "layer1_injected": ["long_term_memory"],
                        "layer2_tool_pulls": ["code_read_slices"],
                        "skipped_blocks": ["study_plan"],
                    },
                    "calls": [
                        {
                            "model": "deepseek-chat",
                            "prefix_break_zone": "z1_system_or_tools",
                            "cached_tokens": 1200,
                            "four_zone": {
                                "z1_sha": "a4f9c201",
                                "z2_sha": "71d0e44a",
                                "z3_sha": "c904ab11",
                                "expected_cacheable_tokens": 6420,
                            },
                            "prompt_debug": {"call_summary": {"observation_masking_applied": True}},
                        }
                    ],
                }
            },
        )
        msg_active = StudyMessage(
            session_id=sess.id,
            request_id="req-" + uuid4().hex[:8],
            role="assistant",
            content="",
            status="generating",
            action="reply",
            model="deepseek-chat",
            expires_at=now + timedelta(minutes=2),
            coach={"trace": {"generation_mode": "degraded_no_llm"}},
        )
        db.add_all([msg_done, msg_active])
        await db.flush()

        # 3. Seed Trace + Spans (tool error, expected_guard, router, memory NLI, rag, zero_progress_loop)
        otel_hex = uuid4().hex
        sc = "TR-8F2A91"
        tr = Trace(
            short_code=sc,
            workspace_id=ws_id,
            kind="study_chat",
            title="排查 RAG 检索重排与并发锁冲突",
            trigger="api",
            trigger_ref=f"session:{sess.id}:msg:{msg_done.id}",
            status=Trace.STATUS_SUCCESS,
            duration_ms=4820,
            cost_cny=0.012,
            otel_trace_id=otel_hex,
            started_at=now - timedelta(minutes=5),
            finished_at=now - timedelta(minutes=4),
        )
        db.add(tr)
        await db.flush()
        db.add_all([
            TraceSpan(
                trace_id=tr.id, otel_trace_id=otel_hex, span_kind="SERVER", name="turn.study_chat",
                status="OK", duration_ms=4820,
                detail={"stop_reason": "zero_progress_loop", "observation_masking_applied": True},
            ),
            TraceSpan(
                trace_id=tr.id, otel_trace_id=otel_hex, span_kind="ROUTER", name="router.hybrid",
                status="OK", duration_ms=14, detail={"tier": "tier1_fast_rule", "confidence": 0.94},
            ),
            TraceSpan(
                trace_id=tr.id, otel_trace_id=otel_hex, span_kind="TOOL", name="tool.code_read_slices",
                status="ERROR", duration_ms=118,
                detail={"tool_name": "code_read_slices", "tool_status": "error", "error_code": "INVALID_CODE_PATH", "model": "deepseek-chat"},
            ),
            TraceSpan(
                trace_id=tr.id, otel_trace_id=otel_hex, span_kind="TOOL", name="tool.code_read_slices",
                status="ERROR", duration_ms=12,
                detail={"tool_name": "code_read_slices", "tool_status": "error", "error_code": "DEVICE_OFFLINE", "model": "deepseek-chat"},
            ),
            TraceSpan(
                trace_id=tr.id, otel_trace_id=otel_hex, span_kind="INTERNAL", name="memory.nli_resolve",
                status="ERROR", duration_ms=620, detail={"degraded": True},
            ),
            TraceSpan(
                trace_id=tr.id, otel_trace_id=otel_hex, span_kind="RETRIEVAL", name="rag.parallel_gather",
                status="OK", duration_ms=185, detail={"chunks": 4},
            ),
        ])

        # Linked Trajectory + Checkpoint + AgentMetric + Judge Blindspot
        traj = AgentTrajectory(
            short_code="TJ-" + uuid4().hex[:6].upper(),
            workspace_id=ws_id,
            trace_id=tr.id,
            session_id=sess.id,
            message_id=msg_done.id,
            model="deepseek-chat",
            total_steps=2,
            stop_reason="zero_progress_loop",
        )
        cp = AgentCheckpoint(
            checkpoint_id="cp-" + uuid4().hex[:12],
            workspace_id=ws_id,
            session_id=sess.id,
            message_id=msg_done.id,
            thread_key=f"study:{sess.id}",
            status=AgentCheckpoint.STATUS_INTERRUPTED,
            state_json={},
            state_sha256="0" * 64,
        )
        am_ok = AgentMetric(
            kind="llm", provider="deepseek", model="deepseek-chat", duration_ms=1420, ttft_ms=420,
            prompt_tokens=6800, completion_tokens=300, reasoning_tokens=150, total_tokens=7250,
            cached_tokens=1200, expected_cacheable_tokens=6420, prefix_break_zone="z1_system_or_tools",
            cache_hit_rate=0.187, cache_savings_cny=0.004, ok=True, stream=True, trace_id=otel_hex,
        )
        am_err = AgentMetric(
            kind="llm", provider="glm", model="glm-4.5", duration_ms=3100, ttft_ms=2200,
            ok=False, error_kind="rate_limit", finish_reason="reasoning_exhausted", stream=True, trace_id=sc,
        )
        ejob = RsiEvalJob(target_kind="study_chat", target_id=f"msg:{msg_done.id}", workspace_id=ws_id, status="FAILED")
        db.add_all([traj, cp, am_ok, am_err, ejob])
        await db.flush()
        db.add_all([
            RsiOnlineEval(
                job_id=ejob.id, target_kind="study_chat", target_id=f"msg:{msg_done.id}",
                workspace_id=ws_id, judge_model="qwen4-max", rubric_version="v1", overall_score=4.4,
            ),
            MessageFeedback(
                workspace_id=ws_id, session_id=sess.id, message_id=msg_done.id,
                rating="down", reason_tag="inaccurate",
            ),
            MemoryItem(
                workspace_id=ws_id, mtype="StandingRule", content="始终中文回答",
                tier=MemoryItem.TIER_CORE, status=MemoryItem.STATUS_ACTIVE, last_accessed_at=now,
            ),
            MemoryItem(
                workspace_id=ws_id, mtype="ProjectDecision", content="采用 4-Zone 前缀缓存",
                tier=MemoryItem.TIER_LONG_TERM, status=MemoryItem.STATUS_ACTIVE,
                embedding_model="legacy-embed-v1", embedding_json=[0.1, 0.2], last_accessed_at=now,
            ),
            SearchChunk(
                workspace_id=ws_id, source_kind="library_note", source_id="note-1", chunk_index=0,
                content_sha256="a" * 64, chunk_text="PostgreSQL MVCC 快照隔离",
                embedding_model="text-embedding-v4", embedding_json=[0.3, 0.4],
            ),
            KnowledgeDocument(
                workspace_id=ws_id, title="RAG 调优手册", raw_sha256="b" * 64, status=KnowledgeDocument.STATUS_READY,
            ),
            SystemDiagnostic(
                category=SystemDiagnostic.CATEGORY_RAG_MISS, outcome=SystemDiagnostic.OUTCOME_FAILED,
                severity="warning", workspace_id=ws_id, duration_ms=312, error_code="BM25_LOW_COV",
                summary={"query": "MVCC 幻读锁范围", "trace_ref": sc, "rerank_status": "rerank_unavailable"},
            ),
            SystemDiagnostic(
                category=SystemDiagnostic.CATEGORY_ROUTING_LOW_CONF, outcome=SystemDiagnostic.OUTCOME_FAILED,
                severity="info", workspace_id=ws_id, summary={"headline": "低置信路由", "confidence": 0.41, "trace_ref": sc},
            ),
            SystemDiagnostic(
                category="edge_daemon", outcome=SystemDiagnostic.OUTCOME_FAILED,
                severity="warning", workspace_id=ws_id, error_code="EDGE_RPC_TIMEOUT",
                summary={"headline": "Edge WSS 超时"},
            ),
            Event(workspace_id=ws_id, kind="memory.superseded", payload={"reason": "conflict"}),
        ])
        await db.commit()

        headers = {"X-Api-Token": cfg.api_token}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            # --- Tab 1: Harness Triage ---
            r1 = await client.get("/ops/harness/triage?days=14", headers=headers)
            assert r1.status_code == 200, r1.text
            d1 = r1.json()
            assert d1["health_bar"]["db_ok"] is True
            assert d1["tool_triage"]["expected_guard_hidden_count"] >= 1
            assert all(c["error_family"] != "expected_guard" for c in d1["tool_triage"]["clusters"])
            assert any(b["state"] == "OPEN" for b in d1["tool_triage"]["mcp_breakers"])
            assert any(s["trace_ref"] == sc and s["zone"] == "z1_system_or_tools" for s in d1["context_and_routing"]["break_samples"])
            assert d1["context_and_routing"]["routing"]["low_conf_count"] >= 1
            assert d1["turn_fuse_and_subagents"]["checkpoints"]["INTERRUPTED"] >= 1
            assert any(s["trace_ref"] == sc and s["stop_reason"] == "zero_progress_loop" for s in d1["turn_fuse_and_subagents"]["samples"])

            # --- Tab 2: Cognitive Health (Memory & RAG) ---
            r2 = await client.get("/ops/cognitive/health?days=14", headers=headers)
            assert r2.status_code == 200, r2.text
            d2 = r2.json()
            assert d2["memory"]["tiers"]["core"]["ACTIVE"] >= 1
            assert d2["memory"]["tiers"]["long_term"]["ACTIVE"] >= 1
            assert d2["memory"]["nli_summary"]["degraded_no_supersede"] == 2
            assert d2["memory"]["nli_summary"]["epoch_fail_open"] == 1
            nli_pipe = next(p for p in d2["memory"]["pipelines"] if p["name"] == "memory.nli_resolve")
            assert nli_pipe["calls"] == 1 and nli_pipe["sample_trace_ref"] == sc
            assert d2["rag"]["index_coverage"]["total_chunks"] >= 1
            assert d2["rag"]["rerank"]["counts"]["cross_encoder"] == 19
            assert d2["rag"]["rerank"]["counts"]["degraded_bm25"] == 1
            assert d2["rag"]["miss_count"] >= 1 and d2["rag"]["miss_samples"][0]["trace_ref"] == sc

            # --- Tab 3: Fault-filtered Trace Stream & Enriched Trace Detail ---
            r3 = await client.get("/ops/traces?fault=judge_blindspot&q=TR-8F2A91", headers=headers)
            assert r3.status_code == 200, r3.text
            items3 = r3.json()["items"]
            assert len(items3) == 1
            assert {"tool_error", "cache_break", "context_heal", "fuse_loop", "cognitive_fault", "judge_blindspot"}.issubset(
                set(items3[0]["fault_tags"])
            )

            r3d = await client.get(f"/ops/traces/{sc}", headers=headers)
            assert r3d.status_code == 200, r3d.text
            d3 = r3d.json()
            assert d3["prompt_assembly_snapshot"]["skipped_blocks"] == ["study_plan"]
            assert len(d3["four_zone_rounds"]) == 1 and d3["four_zone_rounds"][0]["z1_sha"] == "a4f9c201"
            assert d3["linked_trajectory_id"] == traj.id
            assert d3["judge_eval"]["is_blindspot"] is True and d3["judge_eval"]["overall_score"] == 4.4

            # --- Tab 4: System Stability & Concurrency ---
            r4 = await client.get("/ops/system/stability?days=14", headers=headers)
            assert r4.status_code == 200, r4.text
            d4 = r4.json()
            assert d4["concurrency"]["active_study_turns"] >= 1
            assert d4["concurrency"]["peak_active_study_turns"] == 7
            assert d4["concurrency"]["study_capacity_429"] == 2
            assert d4["concurrency"]["rate_limit_429"]["llm"] == 4
            assert d4["database"]["lock_waits"] >= 0
            assert d4["host"]["event_loop_lag"]["samples"] == 2
            assert d4["queues_and_alerts"]["queues"]["rsi_eval_jobs"]["counts"].get("FAILED", 0) >= 1
            assert d4["edge_fleet"]["recent_error_count"] >= 1
            provs = {p["provider"]: p for p in d4["providers"]}
            assert "deepseek" in provs and "glm" in provs and provs["glm"]["sample_trace_ref"] == sc
            assert d4["security_guardrails"]["degraded_no_llm_count"] >= 1
            assert d4["security_guardrails"]["secret_redacted_count"] == 1  # telemetry redaction excluded!
            assert d4["security_guardrails"]["outbound_blocked_count"] == 1

            # --- Tab 5: RSI Overview blindspot_samples ---
            r5 = await client.get("/ops/rsi/overview?days=14", headers=headers)
            assert r5.status_code == 200, r5.text
            meta_eval = r5.json().get("meta_eval") or {}
            assert meta_eval.get("judge_blindspot_count", 0) >= 1
            assert any(s.get("trace_ref") == sc for s in (meta_eval.get("blindspot_samples") or []))

        # --- Prometheus /metrics extra runtime probe gauges ---
        prom_bytes, _ = await render_prometheus_metrics(db)
        prom_text = prom_bytes.decode("utf-8")
        assert "interviewbuddy_event_loop_lag_p95_ms" in prom_text
        assert 'interviewbuddy_runtime_probe_events_total{group="concurrency",kind="study_capacity_429"} 2.0' in prom_text
        assert 'interviewbuddy_runtime_probe_events_total{group="security",kind="secret_redacted"} 1.0' in prom_text
    finally:
        reset_runtime_probes_for_test()
        app.dependency_overrides.clear()
