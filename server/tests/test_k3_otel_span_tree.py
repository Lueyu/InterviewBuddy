"""Wave 4 K3 tests: OpenTelemetry GenAI Semantic Conventions, parent_span_id Span Tree & OTLP export."""
from __future__ import annotations

import re

import httpx
import pytest
from app.ai.telemetry.tracing import (
    add_span,
    build_span_tree,
    export_trace_otlp,
    finish_trace,
    serialize_span_node,
    start_trace,
    summarize_trace_cache,
)
from app.main import app
from app.models import DecisionRecord, TraceSpan, Workspace

pytestmark = pytest.mark.usefixtures("enrolled_default_owner")


@pytest.mark.asyncio
async def test_k3_otel_span_tree_hierarchy_otlp_and_observatory_endpoints(
    db_session, test_workspace, enrolled_default_owner
):
    tr = await start_trace(
        db_session,
        test_workspace.id,
        "study_chat",
        "K3 OTel Hierarchy Trace",
        short_code="TR-K3HIER1",
        trigger="user",
    )
    assert tr.otel_trace_id and re.fullmatch(r"[0-9a-f]{32}", tr.otel_trace_id)

    root = add_span(
        db_session,
        tr,
        "turn.study_chat",
        duration_ms=1120,
        cost_cny=0.0024,
        span_kind="INTERNAL",
        detail={"io_summary": "user question -> coaching response"},
    )
    add_span(
        db_session,
        tr,
        "rag.parallel_gather",
        duration_ms=48,
        span_kind="RETRIEVAL",
        parent_span_id=root.otel_span_id,
        detail={"chunk_ids": ["chk_a1_04", "chk_a1_19"]},
    )
    llm_r2 = add_span(
        db_session,
        tr,
        "gen_ai.chat · Round 2",
        duration_ms=290,
        cost_cny=0.0006,
        span_kind="LLM",
        parent_span_id=root.otel_span_id,
        detail={
            "provider": "deepseek",
            "model": "deepseek-chat",
            "prompt_tokens": 2480,
            "completion_tokens": 180,
            "cached_tokens": 1786,
            "total_tokens": 2660,
            "cache_savings_cny": 0.0042,
            "finish_reason": "stop",
        },
    )
    add_span(
        db_session,
        tr,
        "tool.read_file",
        duration_ms=800,
        span_kind="TOOL",
        parent_span_id=llm_r2.otel_span_id,
        status=TraceSpan.STATUS_ERROR,
        detail={"tool_name": "read_file", "tool_status": "error", "error_code": "timeout"},
    )
    add_span(
        db_session,
        tr,
        "gen_ai.chat · Retry",
        duration_ms=185,
        span_kind="LLM",
        parent_span_id=root.otel_span_id,
        status=TraceSpan.STATUS_HEALED,
        detail={"provider": "deepseek", "model": "deepseek-chat", "error_code": "context_length_exceeded"},
    )
    await finish_trace(db_session, tr, "SUCCESS", duration_ms=1120, cost_cny=0.0024)

    dec = DecisionRecord(
        short_code="RT-K3DEC1",
        workspace_id=test_workspace.id,
        trace_id=tr.id,
        question="How does PG Outbox work?",
        chosen="project_coach:project",
        alternatives=[{"text": "coach:explain", "why": "not codebase grounded"}],
        evidence_refs=["tier:rule", "confidence:0.95"],
        rationale="Direct project architecture query",
    )
    db_session.add(dec)

    # Create another workspace trace to verify cross-workspace OTLP isolation
    other_ws = Workspace(slug="k3-other-ws", name="Other Workspace")
    db_session.add(other_ws)
    await db_session.flush()
    other_tr = await start_trace(db_session, other_ws.id, "study_chat", "Other Trace")
    await db_session.commit()

    headers = {
        "X-Workspace": test_workspace.slug,
        "X-API-Token": enrolled_default_owner,
    }
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        list_res = await client.get("/api/v1/observatory/traces", headers=headers)
        assert list_res.status_code == 200
        item = next(x for x in list_res.json()["items"] if x["short_code"] == "TR-K3HIER1")
        assert item["otel_trace_id"] == tr.otel_trace_id
        assert item["span_count"] == 5
        assert item["cached_tokens"] == 1786
        assert item["cache_hit_rate"] == pytest.approx(1786 / 2480, rel=1e-3)
        assert item["cache_savings_cny"] == pytest.approx(0.0042, rel=1e-5)
        assert item["healed_count"] == 1

        det_res = await client.get(f"/api/v1/observatory/traces/{tr.id}", headers=headers)
        assert det_res.status_code == 200
        det = det_res.json()
        assert det["otel_trace_id"] == tr.otel_trace_id
        assert len(det["linked_decisions"]) == 1 and det["linked_decisions"][0]["short_code"] == "RT-K3DEC1"

        spans_by_name = {s["name"]: s for s in det["spans"]}
        assert spans_by_name["turn.study_chat"]["depth"] == 0
        assert spans_by_name["turn.study_chat"]["parent_span_id"] is None
        assert spans_by_name["rag.parallel_gather"]["depth"] == 1
        assert spans_by_name["rag.parallel_gather"]["parent_span_id"] == root.otel_span_id
        assert spans_by_name["rag.parallel_gather"]["attributes"]["retrieval.chunk_ids"] == ["chk_a1_04", "chk_a1_19"]
        assert spans_by_name["gen_ai.chat · Round 2"]["attributes"]["gen_ai.system"] == "deepseek"
        assert spans_by_name["gen_ai.chat · Round 2"]["attributes"]["gen_ai.usage.cached_tokens"] == 1786
        assert spans_by_name["tool.read_file"]["depth"] == 2
        assert spans_by_name["tool.read_file"]["parent_span_id"] == llm_r2.otel_span_id
        assert spans_by_name["gen_ai.chat · Retry"]["attributes"]["interviewbuddy.self_healed"] is True

        otlp_res = await client.get(f"/api/v1/observatory/traces/{tr.id}/otlp", headers=headers)
        assert otlp_res.status_code == 200
        otlp = otlp_res.json()
        otlp_spans = otlp["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert len(otlp_spans) == 5
        otlp_by_name = {s["name"]: s for s in otlp_spans}
        assert otlp_by_name["tool.read_file"]["parentSpanId"] == llm_r2.otel_span_id
        assert otlp_by_name["tool.read_file"]["status"]["code"] == 2
        assert otlp_by_name["gen_ai.chat · Retry"]["status"]["message"] == "HEALED"

        denied = await client.get(f"/api/v1/observatory/traces/{other_tr.id}/otlp", headers=headers)
        assert denied.status_code == 404


@pytest.mark.asyncio
async def test_k3_project_autopilot_redacts_private_costs_and_legacy_flat_spans_work(db_session, test_workspace):
    tr = await start_trace(db_session, test_workspace.id, "project_autopilot", "Private Repo Analysis")
    s1 = add_span(
        db_session,
        tr,
        "extract · attempt 1",
        duration_ms=250,
        cost_cny=0.1234,
        detail={"provider": "anthropic", "model": "claude-sonnet", "cache_savings_cny": 0.05},
    )
    s1.otel_span_id = None
    s1.parent_span_id = None
    s1.attributes = None
    await finish_trace(db_session, tr, "SUCCESS", duration_ms=250, cost_cny=0.1234)
    await db_session.commit()

    node = serialize_span_node(s1, trace_started_at=tr.started_at, fallback_trace_id=tr.otel_trace_id, redact_cost=True)
    assert node["cost_cny"] is None
    assert "cost_cny" not in node["attributes"]
    assert "cache_savings_cny" not in node["attributes"]
    assert re.fullmatch(r"[0-9a-f]{16}", node["otel_span_id"])

    tree = build_span_tree([node])
    assert tree[0]["depth"] == 0

    summary = summarize_trace_cache([s1], redact_cost=True)
    assert summary["cache_savings_cny"] is None

    otlp = export_trace_otlp(tr, [s1])
    attr_keys = {a["key"] for a in otlp["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"]}
    assert "cost_cny" not in attr_keys
    assert "cache_savings_cny" not in attr_keys


@pytest.mark.asyncio
async def test_k3_runtime_study_chat_emits_live_span_tree_with_react_and_healed_retry(
    db_session, test_workspace, enrolled_default_owner, synthetic_model_dns, monkeypatch
):
    import json

    from app.ai.llm import adapter as llm_service
    from app.ai.llm import billing
    from app.api.v1 import study_chat as chat_api
    from app.config import get_settings
    from app.db import get_session
    from app.domains.study import chat as chat_worker
    from app.models import StudyMessage
    from fastapi import BackgroundTasks
    from model_transport_fixtures import install_model_transport
    from sqlalchemy.ext.asyncio import async_sessionmaker

    class _SettingsProxy:
        def __init__(self, base, **overrides):
            self._base = base
            self._overrides = overrides

        def __getattr__(self, name):
            if name in self._overrides:
                return self._overrides[name]
            return getattr(self._base, name)

    async def _cfg():
        return {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "api_key": "sk-k3-live",
        }

    proxy = _SettingsProxy(
        get_settings(),
        private_llm_models=[
            {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "model": "deepseek-chat",
                "input_cny_per_million": "2",
                "output_cny_per_million": "8",
            }
        ],
        private_llm_daily_budget_cny="100",
        private_llm_billing_mode="metered",
    )
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_api, "SessionLocal", factory, raising=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(chat_worker, "get_settings", lambda: proxy)
    monkeypatch.setattr(chat_worker, "get_llm_config", _cfg)
    monkeypatch.setattr(llm_service, "get_settings", lambda: proxy)
    monkeypatch.setattr(billing, "get_settings", lambda: proxy)

    sess = await chat_api.create(
        chat_api.StartSession(mode="flash", title="K3 Live Runtime Trace"),
        db_session,
        test_workspace,
    )

    from app.ai.harness.tools.generic import search_tool as generic_search_tool

    async def fake_retrieve_knowledge_v2(*_args, **_kwargs):
        return {
            "results": [
                {
                    "source_kind": "library_question",
                    "source_id": "Q-K3-1",
                    "title": "Q-K3-1",
                    "excerpt": "pgvector HNSW index parameter sweep " * 20,
                }
            ]
        }

    monkeypatch.setattr(generic_search_tool, "retrieve_knowledge_v2", fake_retrieve_knowledge_v2)

    calls = []

    def react_and_heal_handler(req: httpx.Request) -> httpx.Response:
        calls.append(json.loads(req.content))
        idx = len(calls)
        if idx == 1:
            sse = (
                'data: {"id":"k3-r1","model":"deepseek-chat","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"tc1","type":"function","function":{"name":"query_resources","arguments":"{\\"kind\\":\\"question\\",\\"filters\\":{\\"query\\":\\"pgvector\\"},\\"limit\\":5}"}}]}}]}\n\n'
                'data: {"id":"k3-r1","model":"deepseek-chat","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":140,"completion_tokens":24,"total_tokens":164}}\n\n'
                "data: [DONE]\n\n"
            ).encode("utf-8")
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)
        if idx == 2:
            return httpx.Response(
                400,
                json={"error": {"code": "context_length_exceeded", "message": "too many tokens"}},
            )
        sse = (
            'data: {"id":"k3-r3","model":"deepseek-chat","choices":[{"index":0,"delta":{"content":"Recovered runtime response."}}]}\n\n'
            'data: {"id":"k3-r3","model":"deepseek-chat","choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":180,"completion_tokens":22,"total_tokens":202}}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    install_model_transport(monkeypatch, httpx.MockTransport(react_and_heal_handler))

    sent = await chat_api.send(
        sess["id"],
        chat_api.NewMessage(request_id="k3-live-msg-1", content="帮我从题库检索 pgvector 索引细节"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(sent["assistant_message_id"], 1)

    msg = await db_session.get(StudyMessage, sent["assistant_message_id"])
    await db_session.refresh(msg)
    assert msg.status == "completed"
    assert "Recovered runtime response" in msg.content

    coach_trace = (msg.coach or {}).get("trace") or {}
    trace_db_id = coach_trace.get("trace_db_id")
    assert isinstance(trace_db_id, int)
    assert re.fullmatch(r"[0-9a-f]{32}", str(coach_trace.get("otel_trace_id") or ""))
    assert coach_trace.get("trace_short_code")
    inline_spans = coach_trace.get("spans") or []
    assert len(inline_spans) >= 5

    by_name = {s["name"]: s for s in inline_spans}
    assert "turn.study_chat" in by_name
    root_sid = by_name["turn.study_chat"]["otel_span_id"]
    assert by_name["router.hybrid"]["parent_span_id"] == root_sid
    assert by_name["router.hybrid"]["span_kind"] == "ROUTER"
    assert by_name["rag.parallel_gather"]["parent_span_id"] == root_sid
    assert by_name["rag.memory_context"]["parent_span_id"] == by_name["rag.parallel_gather"]["otel_span_id"]
    assert "tool.query_resources" in by_name
    assert by_name["tool.query_resources"]["span_kind"] == "TOOL"

    healed_spans = [s for s in inline_spans if s["status"] == TraceSpan.STATUS_HEALED]
    assert len(healed_spans) == 1
    assert healed_spans[0]["attributes"].get("interviewbuddy.self_healed") is True

    # Verify DecisionRecord links back to persisted runtime Trace & /observatory APIs work
    async def override_db():
        async with factory() as s:
            yield s

    monkeypatch.setitem(app.dependency_overrides, get_session, override_db)
    headers = {"X-Workspace": test_workspace.slug, "X-Api-Token": enrolled_default_owner}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        detail = await client.get(f"/api/v1/observatory/traces/{trace_db_id}", headers=headers)
        assert detail.status_code == 200, detail.text
        detail_json = detail.json()
        assert detail_json["id"] == trace_db_id
        assert detail_json["linked_decisions"], "router DecisionRecord must link to Trace"
        otlp = await client.get(f"/api/v1/observatory/traces/{trace_db_id}/otlp", headers=headers)
        assert otlp.status_code == 200
        assert len(otlp.json()["resourceSpans"][0]["scopeSpans"][0]["spans"]) == len(inline_spans)


@pytest.mark.asyncio
async def test_k3_persist_trace_links_round_3_and_context_shrink_to_llm_parents(
    db_session,
    test_workspace,
    monkeypatch,
):
    from datetime import datetime, timezone

    from app.domains.study import chat as chat_worker
    from app.models import StudyMessage, StudySession
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)

    sess = StudySession(
        workspace_id=test_workspace.id,
        title="K3 Round 3 Parent Mapping",
        active_mode="free",
    )
    db_session.add(sess)
    await db_session.flush()
    msg = StudyMessage(
        session_id=sess.id,
        request_id="k3-r3-parent-map",
        role="assistant",
        status="generating",
        action="ask",
        content="done",
    )
    db_session.add(msg)
    await db_session.commit()

    trace_payload = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "latency": {"total_ms": 500},
        "hybrid_router": {"route": "free", "source": "rules", "elapsed_ms": 4},
        "calls": [
            {"retry_kind": None, "outcome": "completed", "elapsed_ms": 60, "provider": "deepseek", "requested_model": "deepseek-chat"},
            {"retry_kind": "tool_followup", "outcome": "completed", "elapsed_ms": 70, "provider": "deepseek", "requested_model": "deepseek-chat"},
            {"retry_kind": "react_round_3", "outcome": "failed", "error": "context_length_exceeded", "elapsed_ms": 20, "provider": "deepseek", "requested_model": "deepseek-chat"},
            {"retry_kind": "context_shrink", "outcome": "completed", "elapsed_ms": 80, "provider": "deepseek", "requested_model": "deepseek-chat"},
        ],
        "agent_react": {
            "steps": [
                {"round": 1, "tool": "search_bank", "status": "ok", "elapsed_ms": 15},
                {"round": 2, "tool": "read_note", "status": "ok", "elapsed_ms": 15},
                {"round": 3, "tool": "search_code", "status": "ok", "elapsed_ms": 20},
            ]
        },
    }
    coach: dict = {"mode": "flash"}
    turn = {
        "row": sess,
        "message_id": msg.id,
        "attempt": 1,
        "action": "ask",
        "question": "q",
        "coach": coach,
    }
    await chat_worker._persist_study_chat_otel_trace(turn, trace_payload, status="completed")

    spans = trace_payload["spans"]
    by_name = {s["name"]: s for s in spans}
    round1_llm = by_name["gen_ai.chat · Round 1"]
    round2_llm = by_name["gen_ai.chat · tool_followup"]
    round3_healed = by_name["gen_ai.chat · context_shrink"]
    assert round3_healed["status"] == TraceSpan.STATUS_HEALED
    assert by_name["tool.search_bank"]["parent_span_id"] == round1_llm["otel_span_id"]
    assert by_name["tool.read_note"]["parent_span_id"] == round2_llm["otel_span_id"]
    assert by_name["tool.search_code"]["parent_span_id"] == round3_healed["otel_span_id"]


@pytest.mark.asyncio
async def test_k5_otlp_calibration_all_7_battle_spans_and_push_http(
    db_session,
    test_workspace,
    monkeypatch,
):
    from datetime import datetime, timezone

    from app.ai.telemetry import (
        BATTLE_SPAN_NAMES,
        push_trace_otlp_http,
        record_rag_pipeline_spans,
    )
    from app.domains.study import chat as chat_worker
    from app.models import StudyMessage, StudySession, Trace
    from sqlalchemy.ext.asyncio import async_sessionmaker

    assert len(BATTLE_SPAN_NAMES) == 7
    assert set(BATTLE_SPAN_NAMES) == {
        "rag.document_parse",
        "rag.query_rewrite",
        "rag.hybrid_retrieve",
        "rag.cross_encoder_rerank",
        "routing.hybrid_intent",
        "workflow.semantic_signal_eval",
        "memory.async_extract_nli",
    }

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)

    sess = StudySession(workspace_id=test_workspace.id, title="K5 Battle 1-3 Trace", active_mode="interview")
    db_session.add(sess)
    await db_session.flush()
    msg = StudyMessage(
        session_id=sess.id,
        request_id="k5-battle-all-7",
        role="assistant",
        status="generating",
        action="interview",
        content="ok",
    )
    db_session.add(msg)
    await db_session.commit()

    trace_payload = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "latency": {"finalizing_ms": 920, "hybrid_router_ms": 14, "gather_sources_ms": 88},
        "hybrid_router": {
            "tier_used": "flash_llm",
            "route_mode": "live_llm",
            "confidence": 0.93,
            "cache_hit": False,
            "role": "interviewer",
            "action": "interview",
        },
        "gather_branches": {"memory": 22},
        "document_parse": {"format": "pdf", "page_count": 12, "char_count": 18420, "parser_engine": "pymupdf4llm", "duration_ms": 19},
        "rag_diagnostics": {
            "rewrite_triggered": True,
            "turn_count": 3,
            "bm25_candidates": 24,
            "dense_candidates": 30,
            "rrf_fused": 16,
            "iterative_scan": True,
            "rerank_model": "BAAI/bge-reranker-base",
            "rerank_passed": 5,
            "top_ce_score": 0.9123,
            "stage_timings_ms": {"rewrite_ms": 11.5, "hybrid_ms": 21.0, "rerank_ms": 34.2},
        },
        "memory_nli": {
            "extracted_count": 2,
            "nli_decisions": {"ADD": 1, "SUPERSEDE": 1, "NOOP": 0},
            "duration_ms": 27,
        },
        "calls": [
            {
                "retry_kind": None,
                "outcome": "completed",
                "elapsed_ms": 420,
                "provider": "deepseek",
                "requested_model": "deepseek-chat",
                "usage": {"prompt_tokens": 1200, "completion_tokens": 220, "total_tokens": 1420},
                "cached_tokens": 800,
                "finish_reason": "stop",
            },
            {
                "retry_kind": "artifact_repair",
                "outcome": "failed",
                "error": "schema_mismatch",
                "elapsed_ms": 40,
                "provider": "deepseek",
                "requested_model": "deepseek-chat",
            },
        ],
    }
    coach = {
        "mode": "deep",
        "workflow": {
            "conditional_state": {
                "signal_source": "llm_structured",
                "transition": "ADVANCE_STAGE",
                "signals": {"core_mechanism_depth": "deep", "tradeoff_awareness": "analyzed"},
            }
        },
    }
    turn = {"row": sess, "message_id": msg.id, "attempt": 1, "action": "interview", "question": "Explain HNSW", "coach": coach}
    await chat_worker._persist_study_chat_otel_trace(turn, trace_payload, status="completed")

    spans = trace_payload["spans"]
    by_name = {s["name"]: s for s in spans}
    for required_name in BATTLE_SPAN_NAMES:
        assert required_name in by_name, f"Missing Battle span {required_name}"

    assert by_name["rag.document_parse"]["attributes"]["rag.parser_engine"] == "pymupdf4llm"
    assert by_name["rag.query_rewrite"]["attributes"]["rag.rewritten"] is True
    assert by_name["rag.hybrid_retrieve"]["attributes"]["rag.bm25_hits"] == 24
    assert by_name["rag.cross_encoder_rerank"]["attributes"]["rag.rerank.kept_count"] == 5
    assert by_name["routing.hybrid_intent"]["attributes"]["routing.route_mode"] == "live_llm"
    assert by_name["workflow.semantic_signal_eval"]["attributes"]["workflow.core_mechanism_depth"] == "deep"
    assert by_name["memory.async_extract_nli"]["attributes"]["memory.extracted_count"] == 2

    # Direct helper check for document ingest (A8) + FAILED status code calibration
    tr = await db_session.get(Trace, trace_payload["trace_db_id"])
    assert tr is not None
    extra_rag = record_rag_pipeline_spans(
        db_session,
        tr,
        by_name["turn.study_chat"]["otel_span_id"],
        {"document_parse": {"format": "docx", "page_count": 4, "char_count": 3200, "parser_engine": "python-docx", "status": "FAILED"}},
    )
    assert len(extra_rag) == 1
    assert extra_rag[0].status == "FAILED"
    await db_session.flush()
    await db_session.refresh(tr, ["spans"])

    otlp = export_trace_otlp(tr, tr.spans)
    res_attrs = {a["key"]: a["value"] for a in otlp["resourceSpans"][0]["resource"]["attributes"]}
    assert res_attrs["service.name"] == {"stringValue": "interviewbuddy-server"}
    assert "service.version" in res_attrs
    assert res_attrs["interviewbuddy.trace.short_code"] == {"stringValue": tr.short_code}
    assert res_attrs["interviewbuddy.trace.kind"] == {"stringValue": "study_chat"}

    scope_block = otlp["resourceSpans"][0]["scopeSpans"][0]
    assert scope_block["scope"] == {"name": "interviewbuddy.genai.tracing", "version": "k5-v2"}

    otlp_spans = scope_block["spans"]
    failed_spans = [s for s in otlp_spans if s["status"]["code"] == 2]
    assert len(failed_spans) >= 2, "Both TraceSpan.STATUS_ERROR and FAILED must serialize to OTLP status.code=2"
    for sp in otlp_spans:
        assert re.fullmatch(r"[0-9a-f]{32}", sp["traceId"])
        assert re.fullmatch(r"[0-9a-f]{16}", sp["spanId"])
        if "parentSpanId" in sp:
            assert re.fullmatch(r"[0-9a-f]{16}", sp["parentSpanId"])
        assert sp["kind"] in (1, 2, 3)
        s_ns = int(sp["startTimeUnixNano"])
        e_ns = int(sp["endTimeUnixNano"])
        assert e_ns >= s_ns > 0

    # Verify push_trace_otlp_http POSTs application/json cleanly
    captured: dict = {}

    def _mock_otlp_receiver(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["ct"] = req.headers.get("content-type")
        captured["body"] = req.content
        return httpx.Response(200, json={"partialSuccess": {}})

    real_async_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(_mock_otlp_receiver)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)
    receipt = await push_trace_otlp_http(otlp, "http://127.0.0.1:4318/v1/traces")
    assert receipt["ok"] is True
    assert receipt["status_code"] == 200
    assert captured["url"] == "http://127.0.0.1:4318/v1/traces"
    assert "application/json" in (captured["ct"] or "")


@pytest.mark.asyncio
async def test_k5_observatory_dual_role_gating_standard_403_and_cross_tenant_developer_isolation(
    db_session,
    test_workspace,
    enrolled_default_owner,
):
    from app.platform.auth.developer_tokens import issue_developer_token

    _, dev_tok_1 = await issue_developer_token(db_session, note="K5 Dev 1", days=7)
    _, dev_tok_2 = await issue_developer_token(db_session, note="K5 Dev 2", days=7)
    await db_session.commit()

    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as std_client,
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as dev1_client,
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as dev2_client,
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as owner_client,
    ):
        r_std = await std_client.post(
            "/api/v1/auth/register",
            json={"username": "k5_std_user", "password": "k5-safe-password-2026", "account_tier": "standard"},
        )
        assert r_std.status_code == 201, r_std.text
        std_ws_id = r_std.json()["workspace"]["id"]

        r_dev1 = await dev1_client.post(
            "/api/v1/auth/register",
            json={
                "username": "k5_dev_one",
                "password": "k5-safe-password-2026",
                "account_tier": "developer",
                "developer_token": dev_tok_1,
            },
        )
        assert r_dev1.status_code == 201, r_dev1.text
        dev1_ws_id = r_dev1.json()["workspace"]["id"]
        dev1_ws_slug = r_dev1.json()["workspace"]["slug"]

        r_dev2 = await dev2_client.post(
            "/api/v1/auth/register",
            json={
                "username": "k5_dev_two",
                "password": "k5-safe-password-2026",
                "account_tier": "developer",
                "developer_token": dev_tok_2,
            },
        )
        assert r_dev2.status_code == 201, r_dev2.text

        std_tr = await start_trace(db_session, std_ws_id, "study_chat", "Std Trace")
        dev1_tr = await start_trace(db_session, dev1_ws_id, "study_chat", "Dev1 Trace")
        add_span(db_session, dev1_tr, "turn.study_chat", duration_ms=10, span_kind="SERVER")
        owner_tr = await start_trace(db_session, test_workspace.id, "study_chat", "Owner Trace")
        add_span(db_session, owner_tr, "turn.study_chat", duration_ms=10, span_kind="SERVER")
        await db_session.commit()

        # 1. Standard account receives 403 DEVELOPER_TIER_REQUIRED on ALL observatory endpoints
        for path in (
            "/api/v1/observatory",
            "/api/v1/observatory/traces",
            f"/api/v1/observatory/traces/{std_tr.id}",
            f"/api/v1/observatory/traces/{std_tr.id}/otlp",
        ):
            res = await std_client.get(path)
            assert res.status_code == 403, f"Expected 403 for standard on {path}, got {res.status_code}"
            assert res.json()["detail"]["code"] == "DEVELOPER_TIER_REQUIRED"

        # 2. Own-workspace developer retains full access
        for path in (
            "/api/v1/observatory",
            "/api/v1/observatory/traces",
            f"/api/v1/observatory/traces/{dev1_tr.id}",
            f"/api/v1/observatory/traces/{dev1_tr.id}/otlp",
        ):
            res = await dev1_client.get(path)
            assert res.status_code == 200, f"Expected 200 for own-workspace dev on {path}: {res.text}"

        # 3. Cross-tenant developer receives 403/404 on dev1's trace & workspace
        cross_trace = await dev2_client.get(f"/api/v1/observatory/traces/{dev1_tr.id}")
        assert cross_trace.status_code in (403, 404)
        cross_otlp = await dev2_client.get(f"/api/v1/observatory/traces/{dev1_tr.id}/otlp")
        assert cross_otlp.status_code in (403, 404)
        cross_ws = await dev2_client.get("/api/v1/observatory/traces", headers={"X-Workspace": dev1_ws_slug})
        assert cross_ws.status_code in (403, 404)

        # 4. Owner PAT retains full access on owner workspace
        owner_headers = {"X-Workspace": test_workspace.slug, "X-API-Token": enrolled_default_owner}
        for path in (
            "/api/v1/observatory",
            "/api/v1/observatory/traces",
            f"/api/v1/observatory/traces/{owner_tr.id}",
            f"/api/v1/observatory/traces/{owner_tr.id}/otlp",
        ):
            res = await owner_client.get(path, headers=owner_headers)
            assert res.status_code == 200, f"Expected 200 for owner PAT on {path}: {res.text}"



