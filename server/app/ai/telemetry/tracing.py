"""trace / event 辅助 + OpenTelemetry GenAI Span Tree & OTLP/HTTP JSON 导出 (K3/K5)."""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event, Trace, TraceSpan

_HEX_32 = re.compile(r"^[0-9a-f]{32}$")
_HEX_16 = re.compile(r"^[0-9a-f]{16}$")

SPAN_KINDS = frozenset({"INTERNAL", "CLIENT", "SERVER", "LLM", "TOOL", "RETRIEVAL", "ROUTER", "SUBAGENT_LLM", "SUBAGENT_TOOL"})
OTLP_SERVICE_VERSION = "k5-v2"
OTLP_SCOPE_VERSION = "k5-v2"

BATTLE_SPAN_NAMES: tuple[str, ...] = (
    "rag.document_parse",
    "rag.query_rewrite",
    "rag.hybrid_retrieve",
    "rag.cross_encoder_rerank",
    "routing.hybrid_intent",
    "workflow.semantic_signal_eval",
    "memory.async_extract_nli",
)


def derive_otel_trace_id(seed: str | int | None = None) -> str:
    """Return a valid 32-char lowercase hex OTel trace_id (deterministic when seeded)."""
    if isinstance(seed, str):
        cand = seed.strip().lower()
        if _HEX_32.fullmatch(cand):
            return cand
    if seed is None:
        return uuid4().hex
    return hashlib.sha256(f"interviewbuddy-otel-trace:{seed}".encode("utf-8")).hexdigest()[:32]


def derive_otel_span_id(seed: str | int) -> str:
    """Return a deterministic 16-char lowercase hex OTel span_id."""
    if isinstance(seed, str):
        cand = seed.strip().lower()
        if _HEX_16.fullmatch(cand):
            return cand
    return hashlib.sha256(f"interviewbuddy-otel-span:{seed}".encode("utf-8")).hexdigest()[:16]


def new_otel_span_id() -> str:
    """Mint a random 16-char lowercase hex OTel span_id."""
    return uuid4().hex[:16]


def _normalize_span_id(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    cand = raw.strip().lower()
    if _HEX_16.fullmatch(cand):
        return cand
    return derive_otel_span_id(cand)


def _infer_operation_name(name: str, span_kind: str) -> str:
    low = (name or "").lower()
    kind = (span_kind or "INTERNAL").upper()
    if kind in ("LLM", "SUBAGENT_LLM") or low.startswith(("llm:", "gen_ai.", "subagent.llm")):
        return "chat"
    if kind in ("TOOL", "SUBAGENT_TOOL") or low.startswith(("tool.", "subagent.tool.")):
        return "execute_tool"
    if kind == "RETRIEVAL" or "rag" in low or "retriev" in low:
        return "retrieval"
    if kind == "ROUTER" or "router" in low or low.startswith("routing."):
        return "route"
    return "agent_turn"


def merge_otel_genai_attributes(
    *,
    name: str,
    span_kind: str = "INTERNAL",
    status: str = TraceSpan.STATUS_OK,
    cost_cny: float | None = 0.0,
    detail: Mapping[str, Any] | None = None,
    explicit: Mapping[str, Any] | None = None,
    redact_cost: bool = False,
) -> dict[str, Any]:
    """Build OpenTelemetry GenAI Semantic Conventions attribute map from explicit & legacy fields."""
    attrs: dict[str, Any] = {}
    d = detail if isinstance(detail, Mapping) else {}

    attrs["gen_ai.operation.name"] = _infer_operation_name(name, span_kind)
    if provider := d.get("provider"):
        attrs["gen_ai.system"] = str(provider)
    if model := d.get("model"):
        attrs["gen_ai.request.model"] = str(model)
        attrs["gen_ai.response.model"] = str(model)
    for src_k, attr_k in (
        ("prompt_tokens", "gen_ai.usage.input_tokens"),
        ("completion_tokens", "gen_ai.usage.output_tokens"),
        ("cached_tokens", "gen_ai.usage.cached_tokens"),
        ("cache_creation_tokens", "gen_ai.usage.cache_creation_tokens"),
        ("reasoning_tokens", "gen_ai.usage.reasoning_tokens"),
        ("total_tokens", "gen_ai.usage.total_tokens"),
    ):
        if (val := d.get(src_k)) is not None:
            attrs[attr_k] = int(val)
    if finish_reason := d.get("finish_reason"):
        attrs["gen_ai.response.finish_reasons"] = [str(finish_reason)]

    if tool_name := d.get("tool_name"):
        attrs["tool.name"] = str(tool_name)
    elif (name or "").startswith("tool."):
        attrs["tool.name"] = name.removeprefix("tool.")
    if tool_status := d.get("tool_status"):
        attrs["tool.status"] = str(tool_status)
    if chunk_ids := d.get("chunk_ids"):
        if isinstance(chunk_ids, Sequence) and not isinstance(chunk_ids, (str, bytes)):
            attrs["retrieval.chunk_ids"] = [str(c) for c in chunk_ids[:32]]

    if status == TraceSpan.STATUS_HEALED or d.get("self_healed"):
        attrs["interviewbuddy.self_healed"] = True
    if error_code := d.get("error_code") or d.get("error_kind"):
        attrs["error.type"] = str(error_code)
    if io_sum := d.get("io_summary"):
        attrs["interviewbuddy.io_summary"] = str(io_sum)[:500]
    for src_k, attr_k in (
        ("prompt_bundle_version", "interviewbuddy.prompt_bundle_version"),
        ("prompt_sha256", "interviewbuddy.prompt_sha256"),
        ("tool_schema_sha256", "interviewbuddy.tool_schema_sha256"),
    ):
        if val := d.get(src_k):
            attrs[attr_k] = str(val)
    fz = d.get("four_zone") if isinstance(d.get("four_zone"), Mapping) else {}
    if pbz := (d.get("prefix_break_zone") or fz.get("prefix_break_zone")):
        attrs["interviewbuddy.prefix_break_zone"] = str(pbz)
    for z_k in ("z1_static_sha", "z2_checkpoint_sha", "z3_history_sha"):
        if zv := fz.get(z_k):
            attrs[f"interviewbuddy.{z_k}"] = str(zv)

    if not redact_cost:
        if cost_cny is not None:
            attrs["cost_cny"] = float(cost_cny)
        if (savings := d.get("cache_savings_cny")) is not None:
            attrs["cache_savings_cny"] = float(savings)

    if isinstance(explicit, Mapping):
        for k, v in explicit.items():
            if v is None:
                continue
            if redact_cost and k in {"cost_cny", "cache_savings_cny", "billing_call_id"}:
                continue
            attrs[str(k)] = v

    return {k: v for k, v in attrs.items() if v is not None}


async def start_trace(
    session: AsyncSession,
    workspace_id: int,
    kind: str,
    title: str,
    short_code: str | None = None,
    trigger: str | None = None,
    trigger_ref: str | None = None,
    *,
    otel_trace_id: str | None = None,
    started_at: datetime | None = None,
) -> Trace:
    if not short_code:
        short_code = f"TR-{uuid4().hex[:8].upper()}"
    resolved_otel_id = derive_otel_trace_id(otel_trace_id)
    from app.ai.llm.adapter.telemetry_sink import resolve_workspace_is_eval
    from app.ai.rsi.context import current_rsi_attribution

    rsi_attr = current_rsi_attribution()
    is_eval = await resolve_workspace_is_eval(workspace_id, session=session)
    trace = Trace(
        workspace_id=workspace_id, kind=kind, title=title, short_code=short_code,
        trigger=trigger, trigger_ref=trigger_ref, otel_trace_id=resolved_otel_id,
        release_sha=rsi_attr.release_sha, experiment_id=rsi_attr.experiment_id,
        variant=rsi_attr.variant, is_eval=is_eval,
        **({"started_at": started_at} if started_at is not None else {}),
    )
    session.add(trace)
    await session.flush()
    return trace


def add_span(
    session: AsyncSession,
    trace: Trace,
    name: str,
    duration_ms: int,
    cost_cny: float = 0.0,
    detail: dict | None = None,
    status: str = TraceSpan.STATUS_OK,
    *,
    parent_span_id: str | None = None,
    span_kind: str = "INTERNAL",
    otel_span_id: str | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    attributes: dict[str, Any] | None = None,
) -> TraceSpan:
    dur = max(0, int(duration_ms or 0))
    now_dt = ended_at or datetime.now(timezone.utc)
    start_dt = started_at or (now_dt - timedelta(milliseconds=dur))
    trace_hex = getattr(trace, "otel_trace_id", None) or derive_otel_trace_id(getattr(trace, "id", None) or getattr(trace, "short_code", None))
    span_hex = _normalize_span_id(otel_span_id) or new_otel_span_id()
    parent_hex = _normalize_span_id(parent_span_id)
    norm_kind = (span_kind or "INTERNAL").upper()
    if norm_kind not in SPAN_KINDS:
        norm_kind = "INTERNAL"
    merged_attrs = merge_otel_genai_attributes(
        name=name, span_kind=norm_kind, status=status, cost_cny=cost_cny, detail=detail, explicit=attributes,
    )
    span = TraceSpan(
        trace_id=trace.id, otel_trace_id=trace_hex, otel_span_id=span_hex, parent_span_id=parent_hex,
        span_kind=norm_kind, name=name[:120], duration_ms=dur, cost_cny=cost_cny,
        started_at=start_dt, ended_at=now_dt, attributes=merged_attrs, detail=detail, status=status,
    )
    session.add(span)
    return span


async def finish_trace(
    session: AsyncSession,
    trace: Trace,
    status: str,
    duration_ms: int | None = None,
    cost_cny: float = 0.0,
    fail_reason: str | None = None,
    *,
    finished_at: datetime | None = None,
) -> Trace:
    ended_dt = finished_at or datetime.now(timezone.utc)
    started = trace.__dict__.get("started_at")
    if started is not None:
        if started.tzinfo is None and ended_dt.tzinfo is not None:
            started = started.replace(tzinfo=timezone.utc)
        elif started.tzinfo is not None and ended_dt.tzinfo is None:
            ended_dt = ended_dt.replace(tzinfo=timezone.utc)
        if ended_dt < started:
            ended_dt = started
    if duration_ms is None:
        duration_ms = max(0, int((ended_dt - started).total_seconds() * 1000)) if started is not None else 0
    trace.status = status
    trace.duration_ms = duration_ms
    trace.cost_cny = cost_cny
    trace.fail_reason = fail_reason
    trace.finished_at = ended_dt
    await session.flush()
    return trace


async def emit_event(session: AsyncSession, workspace_id: int, kind: str, payload: dict | None = None, ref_type: str | None = None, ref_id: int | None = None) -> Event:
    event = Event(workspace_id=workspace_id, kind=kind, payload=payload, ref_type=ref_type, ref_id=ref_id)
    session.add(event)
    await session.flush()
    return event


def _datetime_ns(dt: datetime | None, fallback: datetime | None = None) -> int:
    target = dt or fallback or datetime.now(timezone.utc)
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return int(target.timestamp() * 1_000_000_000)


def _otlp_any_value(val: Any) -> dict[str, Any] | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return {"boolValue": val}
    if isinstance(val, int):
        return {"intValue": str(val)}
    if isinstance(val, float):
        if not math.isfinite(val):
            return {"stringValue": str(val)}
        return {"doubleValue": val}
    if isinstance(val, str):
        return {"stringValue": val}
    if isinstance(val, Mapping):
        return {"stringValue": json.dumps(val, ensure_ascii=False, sort_keys=True, default=str)}
    if isinstance(val, Sequence) and not isinstance(val, (bytes, bytearray)):
        items = [x for item in val if (x := _otlp_any_value(item)) is not None]
        return {"arrayValue": {"values": items}}
    return {"stringValue": str(val)}


def serialize_span_node(
    span: TraceSpan,
    *,
    trace_started_at: datetime | None = None,
    fallback_trace_id: str | None = None,
    redact_cost: bool = False,
) -> dict[str, Any]:
    """Serialize a TraceSpan ORM row with OTel GenAI Semantic Conventions & hierarchy fields."""
    detail = dict(span.detail) if isinstance(span.detail, Mapping) else {}
    if redact_cost:
        for priv_key in ("cost_cny", "cache_savings_cny", "billing_call_id", "cost_note"):
            detail.pop(priv_key, None)

    explicit_attrs = span.attributes if isinstance(span.attributes, Mapping) else {}
    cost_val = None if redact_cost else span.cost_cny
    attrs = merge_otel_genai_attributes(
        name=span.name,
        span_kind=getattr(span, "span_kind", None) or "INTERNAL",
        status=span.status,
        cost_cny=cost_val,
        detail=detail,
        explicit=explicit_attrs,
        redact_cost=redact_cost,
    )
    span_hex = _normalize_span_id(getattr(span, "otel_span_id", None)) or derive_otel_span_id(
        f"{getattr(span, 'trace_id', '')}:{getattr(span, 'id', '')}:{span.name}"
    )
    trace_hex = getattr(span, "otel_trace_id", None) or derive_otel_trace_id(
        fallback_trace_id or getattr(span, "trace_id", None)
    )
    parent_hex = _normalize_span_id(getattr(span, "parent_span_id", None))
    started = getattr(span, "started_at", None)
    ended = getattr(span, "ended_at", None)
    offset_ms = 0
    if started is not None and trace_started_at is not None:
        s_utc = started if started.tzinfo else started.replace(tzinfo=timezone.utc)
        t_utc = trace_started_at if trace_started_at.tzinfo else trace_started_at.replace(tzinfo=timezone.utc)
        offset_ms = max(0, int((s_utc - t_utc).total_seconds() * 1000))
    return {
        "id": span.id,
        "name": span.name,
        "status": span.status,
        "duration_ms": span.duration_ms,
        "cost_cny": cost_val,
        "detail": detail or None,
        "otel_trace_id": trace_hex,
        "otel_span_id": span_hex,
        "parent_span_id": parent_hex,
        "span_kind": getattr(span, "span_kind", None) or "INTERNAL",
        "offset_ms": offset_ms,
        "started_at": started.isoformat() if started else None,
        "ended_at": ended.isoformat() if ended else None,
        "attributes": attrs,
    }


def build_span_tree(spans: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Order spans cleanly as DFS pre-order tree and compute hierarchy depth."""
    nodes = [dict(s) for s in spans]
    by_span_id = {n["otel_span_id"]: n for n in nodes if n.get("otel_span_id")}
    children: dict[str | None, list[dict[str, Any]]] = {}
    roots: list[dict[str, Any]] = []
    for n in nodes:
        pid = n.get("parent_span_id")
        if pid and pid in by_span_id and pid != n.get("otel_span_id"):
            children.setdefault(pid, []).append(n)
        else:
            roots.append(n)

    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()

    def _walk(node: dict[str, Any], depth: int) -> None:
        sid = str(node.get("otel_span_id") or node.get("id"))
        if sid in visited:
            return
        visited.add(sid)
        node["depth"] = depth
        ordered.append(node)
        for child in children.get(node.get("otel_span_id"), []):
            _walk(child, depth + 1)

    for r in roots:
        _walk(r, 0)
    for n in nodes:
        sid = str(n.get("otel_span_id") or n.get("id"))
        if sid not in visited:
            _walk(n, 0)
    return ordered


def summarize_trace_cache(spans: Sequence[TraceSpan], *, redact_cost: bool = False) -> dict[str, Any]:
    """Compute honest prefix-cache & self-heal aggregates strictly from persisted spans."""
    prompt_total = 0
    cached_total = 0
    savings_total = 0.0
    has_usage = False
    has_savings = False
    healed_count = 0
    for s in spans:
        attrs = s.attributes if isinstance(s.attributes, Mapping) else {}
        det = s.detail if isinstance(s.detail, Mapping) else {}
        pt = attrs.get("gen_ai.usage.input_tokens")
        if pt is None:
            pt = det.get("prompt_tokens")
        ct = attrs.get("gen_ai.usage.cached_tokens")
        if ct is None:
            ct = det.get("cached_tokens")
        if isinstance(pt, (int, float)) and pt > 0:
            has_usage = True
            prompt_total += int(pt)
        if isinstance(ct, (int, float)) and ct >= 0:
            has_usage = True
            cached_total += int(ct)
        if not redact_cost:
            sv = attrs.get("cache_savings_cny")
            if sv is None:
                sv = det.get("cache_savings_cny")
            if isinstance(sv, (int, float)):
                has_savings = True
                savings_total += float(sv)
        if (
            s.status == TraceSpan.STATUS_HEALED
            or attrs.get("interviewbuddy.self_healed")
            or attrs.get("careerpilot.self_healed")
            or det.get("self_healed")
        ):
            healed_count += 1
    hit_rate = round(cached_total / prompt_total, 4) if has_usage and prompt_total > 0 else None
    return {
        "prompt_tokens": prompt_total if has_usage else None,
        "cached_tokens": cached_total if has_usage else None,
        "cache_hit_rate": hit_rate,
        "cache_savings_cny": round(savings_total, 6) if has_savings and not redact_cost else None,
        "healed_count": healed_count,
    }


def export_trace_otlp(trace: Trace, spans: Sequence[TraceSpan]) -> dict[str, Any]:
    """Serialize Trace + Spans into OTLP/HTTP JSON (`resourceSpans.scopeSpans.spans`)."""
    redact_cost = trace.kind == "project_autopilot"
    trace_hex = derive_otel_trace_id(getattr(trace, "otel_trace_id", None) or trace.id or trace.short_code)
    nodes = build_span_tree(
        [
            serialize_span_node(
                s,
                trace_started_at=trace.started_at,
                fallback_trace_id=trace_hex,
                redact_cost=redact_cost,
            )
            for s in sorted(spans, key=lambda x: x.id or 0)
        ]
    )
    otlp_spans = []
    trace_start_dt = trace.started_at or datetime.now(timezone.utc)
    if trace_start_dt.tzinfo is None:
        trace_start_dt = trace_start_dt.replace(tzinfo=timezone.utc)

    for idx, node in enumerate(nodes):
        start_iso = node.get("started_at")
        end_iso = node.get("ended_at")
        s_dt = datetime.fromisoformat(start_iso) if start_iso else (trace_start_dt + timedelta(milliseconds=idx))
        e_dt = datetime.fromisoformat(end_iso) if end_iso else (s_dt + timedelta(milliseconds=int(node.get("duration_ms") or 0)))
        start_ns = max(0, _datetime_ns(s_dt, fallback=trace_start_dt))
        end_ns = max(start_ns, _datetime_ns(e_dt, fallback=s_dt))
        node_attrs = node.get("attributes") or {}
        otlp_attrs = [
            {"key": k, "value": ov}
            for k, v in sorted(node_attrs.items())
            if (ov := _otlp_any_value(v)) is not None
        ]
        kind_code = 3 if node.get("span_kind") in {"CLIENT", "LLM", "SUBAGENT_LLM"} else 2 if node.get("span_kind") == "SERVER" else 1
        raw_status = str(node.get("status") or "").upper()
        is_error_status = raw_status in {TraceSpan.STATUS_ERROR, "ERROR", "FAILED"}
        status_code = 2 if is_error_status else 1
        status_obj: dict[str, Any] = {"code": status_code}
        if raw_status == TraceSpan.STATUS_HEALED:
            status_obj["message"] = str(node.get("status"))
        elif is_error_status and node_attrs.get("error.type"):
            status_obj["message"] = str(node_attrs["error.type"])
        span_payload: dict[str, Any] = {
            "traceId": trace_hex,
            "spanId": node["otel_span_id"],
            "name": node["name"],
            "kind": kind_code,
            "startTimeUnixNano": str(start_ns),
            "endTimeUnixNano": str(end_ns),
            "attributes": otlp_attrs,
            "status": status_obj,
        }
        if node.get("parent_span_id"):
            span_payload["parentSpanId"] = node["parent_span_id"]
        otlp_spans.append(span_payload)

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "interviewbuddy-server"}},
                        {"key": "service.version", "value": {"stringValue": OTLP_SERVICE_VERSION}},
                        {"key": "interviewbuddy.trace.short_code", "value": {"stringValue": str(trace.short_code)}},
                        {"key": "interviewbuddy.trace.kind", "value": {"stringValue": str(trace.kind)}},
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "interviewbuddy.genai.tracing", "version": OTLP_SCOPE_VERSION},
                        "spans": otlp_spans,
                    }
                ],
            }
        ]
    }


async def push_trace_otlp_http(
    payload: dict[str, Any],
    endpoint_url: str,
    *,
    timeout_seconds: float = 5.0,
) -> dict[str, Any]:
    """POST an OTLP/HTTP JSON trace payload to `/v1/traces` and return HTTP status receipt."""
    parsed = urlparse(endpoint_url)
    target = endpoint_url.rstrip("/")
    if not parsed.path or parsed.path == "/":
        target = f"{target}/v1/traces"
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        resp = await client.post(
            target,
            json=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
    return {
        "status_code": resp.status_code,
        "ok": 200 <= resp.status_code < 300,
        "body": resp.text,
    }

