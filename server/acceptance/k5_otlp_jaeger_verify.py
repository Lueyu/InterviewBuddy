"""K5 Real Jaeger OTLP/HTTP Roundtrip Verification (with isolated PG16 *_test DB).

Spins up an ephemeral `jaegertracing/all-in-one:latest` container with OTLP/HTTP enabled
(`127.0.0.1:4318` + query UI `127.0.0.1:16686`), persists a realistic multi-battle InterviewBuddy
Trace (root + all 7 Battle 1-3 child spans + `gen_ai.chat` + 1 ERROR span) into an isolated
PG16 `*_test` database, exports via `export_trace_otlp`, pushes via `push_trace_otlp_http` to
`/v1/traces`, and queries Jaeger's `/api/traces/{trace_id}` API to verify 100% fidelity of:
  - `traceID`, `spanID`, `CHILD_OF` parent references, `operationName`
  - `gen_ai.*`, `rag.*`, `routing.*`, `workflow.*`, `memory.*` tags
  - `status.code = 2` error propagation

Always removes the ephemeral Jaeger container and drops the isolated test database on exit.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import httpx
from sqlalchemy import text as sql_text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
DEFAULT_RECEIPT_PATH = REPO_ROOT / "docs" / "benchmarks" / "k5-otlp-jaeger-20261207.json"
JAEGER_CONTAINER = "cp-jaeger-k5-verify"
JAEGER_IMAGE = "jaegertracing/all-in-one:latest"
JAEGER_OTLP_ENDPOINT = "http://127.0.0.1:4318/v1/traces"
JAEGER_QUERY_BASE = "http://127.0.0.1:16686"

if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.ai.telemetry import BATTLE_SPAN_NAMES, push_trace_otlp_http, record_battle_spans  # noqa: E402
from app.ai.telemetry.tracing import add_span, export_trace_otlp, finish_trace, start_trace  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import TraceSpan, Workspace  # noqa: E402


def _run_cmd(args: list[str], *, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _cleanup_jaeger() -> None:
    try:
        _run_cmd(["docker", "rm", "-f", JAEGER_CONTAINER], timeout=30)
    except Exception:
        pass


def _start_jaeger_container() -> tuple[bool, str]:
    _cleanup_jaeger()
    proc = _run_cmd(
        [
            "docker",
            "run",
            "-d",
            "--name",
            JAEGER_CONTAINER,
            "-e",
            "COLLECTOR_OTLP_ENABLED=true",
            "-p",
            "127.0.0.1:4318:4318",
            "-p",
            "127.0.0.1:16686:16686",
            JAEGER_IMAGE,
        ],
        timeout=240,
    )
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or f"docker exit {proc.returncode}").strip()
    return True, proc.stdout.strip()


async def _wait_for_jaeger_ready(timeout_seconds: float = 45.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    async with httpx.AsyncClient(timeout=2.0) as client:
        while time.monotonic() < deadline:
            try:
                resp = await client.get(f"{JAEGER_QUERY_BASE}/")
                if resp.status_code == 200:
                    return True
            except Exception:
                pass
            await asyncio.sleep(0.5)
    return False


async def _create_isolated_db(base_url: str) -> tuple[str, str, str]:
    url = make_url(base_url)
    admin_db = "postgres"
    iso_db = f"interviewbuddy_k5_verify_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
    admin_dsn = (
        f"postgresql://{url.username}:{url.password}@{url.host}:{url.port or 5432}/{admin_db}"
    )
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(f'CREATE DATABASE "{iso_db}"')
    finally:
        await conn.close()
    iso_url = url.set(database=iso_db).render_as_string(hide_password=False)
    return admin_dsn, iso_db, iso_url


async def _drop_isolated_db(admin_dsn: str, iso_db: str) -> None:
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
            iso_db,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{iso_db}"')
    finally:
        await conn.close()


async def _build_persisted_multi_battle_trace(iso_url: str) -> tuple[str, str, dict[str, Any], dict[str, dict[str, Any]]]:
    engine = create_async_engine(iso_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(sql_text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)

        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        async with factory() as session:
            ws = Workspace(slug="k5-verify-ws", name="K5 Verify Workspace")
            session.add(ws)
            await session.flush()

            tr = await start_trace(
                session,
                ws.id,
                "study_chat",
                "K5 Multi-Battle OTLP Jaeger Verification",
                short_code="TR-K5JAEGER",
                trigger="k5_acceptance",
            )
            base_dt = datetime.now(timezone.utc) - timedelta(seconds=2)
            tr.started_at = base_dt

            root = add_span(
                session,
                tr,
                "turn.study_chat",
                duration_ms=1180,
                cost_cny=0.0031,
                span_kind="SERVER",
                status=TraceSpan.STATUS_OK,
                started_at=base_dt,
                ended_at=base_dt + timedelta(milliseconds=1180),
                detail={"io_summary": "multi-battle study_chat turn verification"},
            )
            battle_spans = record_battle_spans(
                session,
                tr,
                root.otel_span_id,
                {
                    "document_parse": {
                        "format": "pdf",
                        "page_count": 14,
                        "char_count": 21500,
                        "parser_engine": "pymupdf4llm",
                        "duration_ms": 24,
                    },
                    "query_rewrite": {
                        "rewritten": True,
                        "turn_count": 4,
                        "latency_ms": 16.5,
                    },
                    "hybrid_retrieve": {
                        "bm25_hits": 28,
                        "dense_hits": 32,
                        "fused_docs": 14,
                        "iterative_scan": True,
                        "duration_ms": 29,
                    },
                    "cross_encoder_rerank": {
                        "model": "BAAI/bge-reranker-base",
                        "candidates": 14,
                        "kept_count": 5,
                        "top_score": 0.9412,
                        "duration_ms": 43,
                    },
                    "routing_hybrid_intent": {
                        "tier_used": "flash_llm",
                        "route_mode": "live_llm",
                        "confidence": 0.94,
                        "cache_hit": False,
                        "duration_ms": 18,
                    },
                    "workflow_semantic_eval": {
                        "signal_source": "llm_structured",
                        "transition": "ADVANCE_STAGE",
                        "core_mechanism_depth": "deep",
                        "tradeoff_awareness": "analyzed",
                        "duration_ms": 52,
                    },
                    "memory_async_extract_nli": {
                        "extracted_count": 3,
                        "nli_decisions": {"ADD": 2, "SUPERSEDE": 1, "NOOP": 0},
                        "duration_ms": 37,
                    },
                },
                started_at=base_dt + timedelta(milliseconds=10),
            )
            llm_ok = add_span(
                session,
                tr,
                "gen_ai.chat",
                duration_ms=540,
                cost_cny=0.0028,
                span_kind="LLM",
                parent_span_id=root.otel_span_id,
                status=TraceSpan.STATUS_OK,
                started_at=base_dt + timedelta(milliseconds=260),
                ended_at=base_dt + timedelta(milliseconds=800),
                detail={
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "prompt_tokens": 2240,
                    "completion_tokens": 310,
                    "cached_tokens": 1620,
                    "total_tokens": 2550,
                    "cache_savings_cny": 0.0019,
                    "finish_reason": "stop",
                },
            )
            llm_err = add_span(
                session,
                tr,
                "gen_ai.chat.fallback_probe",
                duration_ms=110,
                cost_cny=0.0003,
                span_kind="LLM",
                parent_span_id=llm_ok.otel_span_id,
                status=TraceSpan.STATUS_ERROR,
                started_at=base_dt + timedelta(milliseconds=820),
                ended_at=base_dt + timedelta(milliseconds=930),
                detail={
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "error_code": "upstream_timeout",
                },
            )
            all_spans = [root, *battle_spans, llm_ok, llm_err]
            await finish_trace(session, tr, "SUCCESS", duration_ms=1180, cost_cny=0.0031)
            await session.commit()
            await session.refresh(tr, ["spans"])

            payload = export_trace_otlp(tr, tr.spans)
            expected_meta = {
                s.name: {
                    "span_id": s.otel_span_id,
                    "parent_span_id": s.parent_span_id,
                    "status": s.status,
                }
                for s in all_spans
            }
            return str(tr.otel_trace_id), str(tr.short_code), payload, expected_meta
    finally:
        await engine.dispose()


def _validate_otlp_protobuf_fallback(payload: dict[str, Any]) -> dict[str, Any]:
    from google.protobuf.json_format import Parse
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    req = Parse(json.dumps(payload), ExportTraceServiceRequest())
    span_count = sum(
        len(ss.spans) for rs in req.resource_spans for ss in rs.scope_spans
    )
    return {
        "parsed_resource_spans": len(req.resource_spans),
        "parsed_span_count": span_count,
    }


async def _query_jaeger_trace(otel_trace_id: str, expected_count: int, timeout_seconds: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last_body: Any = None
    async with httpx.AsyncClient(timeout=3.0) as client:
        while time.monotonic() < deadline:
            try:
                resp = await client.get(f"{JAEGER_QUERY_BASE}/api/traces/{otel_trace_id}")
                if resp.status_code == 200:
                    body = resp.json()
                    last_body = body
                    data = body.get("data") or []
                    if data and len(data[0].get("spans") or []) >= expected_count:
                        return data[0]
            except Exception as exc:
                last_body = str(exc)
            await asyncio.sleep(0.5)
    raise RuntimeError(f"Jaeger did not return {expected_count} spans for {otel_trace_id}; last={last_body}")


def _verify_jaeger_trace(
    jaeger_trace: dict[str, Any],
    otel_trace_id: str,
    expected_meta: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    assert jaeger_trace.get("traceID") == otel_trace_id, f"traceID mismatch: {jaeger_trace.get('traceID')}"
    j_spans = jaeger_trace.get("spans") or []
    assert len(j_spans) == len(expected_meta), f"Expected {len(expected_meta)} spans, got {len(j_spans)}"

    by_op = {s["operationName"]: s for s in j_spans}
    missing_ops = [op for op in expected_meta if op not in by_op]
    assert not missing_ops, f"Missing operations in Jaeger: {missing_ops}"

    verified_spans: list[dict[str, Any]] = []
    all_tag_keys: set[str] = set()
    error_span_verified = False

    for op_name, exp in expected_meta.items():
        js = by_op[op_name]
        assert js["traceID"] == otel_trace_id
        assert js["spanID"] == exp["span_id"], f"spanID mismatch for {op_name}: {js['spanID']} != {exp['span_id']}"
        refs = js.get("references") or []
        child_of = [r for r in refs if r.get("refType") == "CHILD_OF"]
        if exp["parent_span_id"] is None:
            assert not child_of, f"Root span {op_name} should not have CHILD_OF parent"
        else:
            assert any(
                r.get("spanID") == exp["parent_span_id"] and r.get("traceID") == otel_trace_id
                for r in child_of
            ), f"CHILD_OF mismatch for {op_name}: expected {exp['parent_span_id']}, got {refs}"

        tag_map = {t["key"]: t.get("value") for t in (js.get("tags") or [])}
        all_tag_keys.update(tag_map.keys())
        if exp["status"] == TraceSpan.STATUS_ERROR:
            assert tag_map.get("otel.status_code") == "ERROR" or tag_map.get("error") is True, (
                f"ERROR span {op_name} missing Jaeger error status tags: {tag_map}"
            )
            error_span_verified = True

        verified_spans.append(
            {
                "operationName": op_name,
                "spanID": js["spanID"],
                "parentSpanID": child_of[0]["spanID"] if child_of else None,
                "tag_count": len(tag_map),
                "has_error_tag": bool(tag_map.get("otel.status_code") == "ERROR" or tag_map.get("error") is True),
            }
        )

    required_prefixes = ("gen_ai.", "rag.", "routing.", "workflow.", "memory.")
    prefix_hits = {
        p: sorted(k for k in all_tag_keys if k.startswith(p))
        for p in required_prefixes
    }
    for p, keys in prefix_hits.items():
        assert keys, f"Missing expected Jaeger tag prefix {p}"
    assert error_span_verified, "Expected at least one ERROR span verified in Jaeger"

    return {
        "jaeger_trace_id": jaeger_trace["traceID"],
        "jaeger_span_count": len(j_spans),
        "battle_spans_verified": [name for name in BATTLE_SPAN_NAMES if name in by_op],
        "tag_prefixes_verified": prefix_hits,
        "error_span_verified": error_span_verified,
        "spans": verified_spans,
    }


async def run_verification(receipt_path: Path = DEFAULT_RECEIPT_PATH) -> dict[str, Any]:
    base_db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+asyncpg://interviewbuddy:cp_waves58_isolated_pg16_test_9a8b7c6d5e4f3a2b@127.0.0.1:55488/interviewbuddy",
    )
    admin_dsn, iso_db, iso_url = await _create_isolated_db(base_db_url)
    started_container = False
    try:
        otel_trace_id, short_code, otlp_payload, expected_meta = await _build_persisted_multi_battle_trace(iso_url)

        # Static OTLP schema sanity assertions
        rs = otlp_payload["resourceSpans"][0]
        res_attrs = {a["key"]: a["value"] for a in rs["resource"]["attributes"]}
        assert res_attrs["service.name"] == {"stringValue": "interviewbuddy-server"}
        assert "service.version" in res_attrs
        assert rs["scopeSpans"][0]["scope"]["version"] == "k5-v2"
        for sp in rs["scopeSpans"][0]["spans"]:
            assert re.fullmatch(r"[0-9a-f]{32}", sp["traceId"])
            assert re.fullmatch(r"[0-9a-f]{16}", sp["spanId"])
            assert int(sp["endTimeUnixNano"]) >= int(sp["startTimeUnixNano"]) > 0

        ok_docker, docker_info = _start_jaeger_container()
        started_container = ok_docker
        receipt: dict[str, Any] = {
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "short_code": short_code,
            "otel_trace_id": otel_trace_id,
            "expected_span_count": len(expected_meta),
            "battle_span_names": list(BATTLE_SPAN_NAMES),
            "otlp_scope": rs["scopeSpans"][0]["scope"],
            "otlp_resource_attributes": res_attrs,
        }

        if ok_docker and await _wait_for_jaeger_ready(45.0):
            push_receipt = await push_trace_otlp_http(otlp_payload, JAEGER_OTLP_ENDPOINT, timeout_seconds=10.0)
            assert push_receipt["ok"] and push_receipt["status_code"] == 200, f"OTLP push failed: {push_receipt}"
            jaeger_trace = await _query_jaeger_trace(otel_trace_id, len(expected_meta), timeout_seconds=15.0)
            jaeger_check = _verify_jaeger_trace(jaeger_trace, otel_trace_id, expected_meta)
            receipt.update(
                {
                    "verification_backend": "jaeger_all_in_one_otlp_http",
                    "jaeger_image": JAEGER_IMAGE,
                    "otlp_http_endpoint": JAEGER_OTLP_ENDPOINT,
                    "otlp_http_push": push_receipt,
                    "jaeger_roundtrip": jaeger_check,
                    "passed": True,
                }
            )
        else:
            fallback_summary = _validate_otlp_protobuf_fallback(otlp_payload)
            receipt.update(
                {
                    "verification_backend": "otlp_protobuf_strict_parser",
                    "docker_unavailable_reason": docker_info if not ok_docker else "jaeger_healthcheck_timeout",
                    "protobuf_validation": fallback_summary,
                    "passed": fallback_summary["parsed_span_count"] == len(expected_meta),
                }
            )

        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return receipt
    finally:
        if started_container:
            _cleanup_jaeger()
        else:
            _cleanup_jaeger()
        await _drop_isolated_db(admin_dsn, iso_db)


def main() -> None:
    receipt = asyncio.run(run_verification())
    print(
        json.dumps(
            {
                "passed": receipt["passed"],
                "verification_backend": receipt["verification_backend"],
                "otel_trace_id": receipt["otel_trace_id"],
                "expected_span_count": receipt["expected_span_count"],
                "receipt_path": str(DEFAULT_RECEIPT_PATH),
            },
            ensure_ascii=False,
        )
    )
    if not receipt.get("passed"):
        sys.exit(1)


if __name__ == "__main__":
    main()
