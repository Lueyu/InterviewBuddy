"""模型调用指标持久化与 Prometheus 计数器上报接收器。"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from sqlalchemy import select

_EVAL_CONTEXT: ContextVar[bool] = ContextVar("interviewbuddy_eval_context", default=False)


def current_eval_context() -> bool:
    return bool(_EVAL_CONTEXT.get())


@contextmanager
def eval_context(active: bool = True) -> Iterator[None]:
    token = _EVAL_CONTEXT.set(bool(active))
    try:
        yield
    finally:
        _EVAL_CONTEXT.reset(token)


async def resolve_workspace_is_eval(workspace_id: int | None, session: Any | None = None) -> bool:
    if current_eval_context():
        return True
    if workspace_id is None:
        return False
    try:
        from app.models.workspace import Workspace

        if session is not None and hasattr(session, "scalar"):
            return bool(await session.scalar(select(Workspace.is_eval).where(Workspace.id == workspace_id)))
        from app.db import SessionLocal

        async with SessionLocal() as own:
            return bool(await own.scalar(select(Workspace.is_eval).where(Workspace.id == workspace_id)))
    except Exception:
        return False


def resolve_metric_transport(cfg: dict[str, Any] | None) -> str:
    """Classify the credential/transport path (`browser_local`, `edge_daemon`, `self_hosted_db`, `server_env`)."""
    if not isinstance(cfg, dict):
        return "server_env"
    explicit = str(cfg.get("transport") or "").strip().lower()
    if explicit == "edge_daemon":
        return "edge_daemon"
    storage = str(cfg.get("storage") or "").strip().lower()
    source = str(cfg.get("source") or "").strip().lower()
    if storage == "browser_local" or source == "local_byok":
        return "browser_local"
    if storage == "local_keychain" or source == "edge_daemon":
        return "edge_daemon"
    if source == "byok":
        return "self_hosted_db"
    return "server_env"


async def write_agent_metric(
    *,
    kind: str,
    provider: str | None,
    model: str | None,
    transport: str | None = None,
    duration_ms: int,
    ttft_ms: int | None,
    usage: dict[str, int],
    ok: bool,
    error_kind: str | None,
    finish_reason: str | None,
    stream: bool,
    session: Any | None,
    cost_cny: float | None,
    cost_basis: str,
    billing_call_id: str,
    workspace_id: int | None,
    prompt_bundle_version: str | None = None,
    prompt_sha256: str | None = None,
    tool_schema_sha256: str | None = None,
    cached_tokens: int = 0,
    cache_creation_tokens: int = 0,
    cache_hit_rate: float | None = None,
    cache_savings_cny: float | None = None,
    reasoning_tokens: int | None = None,
    first_reasoning_ms: int | None = None,
    prefix_break_zone: str | None = None,
    expected_cacheable_tokens: int | None = None,
) -> None:
    """写入 agent_metrics 一行。优先复用调用方会话; 否则开独立会话提交。"""
    from app.ai.rsi.context import current_rsi_attribution
    from app.ai.telemetry.http_middleware import current_correlation_id, current_trace_id
    from app.models.metric import AgentMetric

    rsi_attr = current_rsi_attribution()
    is_eval = await resolve_workspace_is_eval(workspace_id, session=session)

    if not is_eval:
        try:
            from app.ai.telemetry.metrics import record_llm_call

            record_llm_call(
                provider=provider,
                model=model,
                kind=kind,
                ok=ok,
                duration_ms=duration_ms,
                ttft_ms=ttft_ms if stream else None,
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                reasoning_tokens=reasoning_tokens,
                cached_tokens=cached_tokens,
                cache_savings_cny=cache_savings_cny,
                error_kind=error_kind,
            )
        except Exception:
            pass

    metric = AgentMetric(
        kind=(kind or "llm")[:48],
        provider=(provider or "")[:48] or None,
        model=(model or "")[:120] or None,
        transport=(transport or "")[:32] or None,
        duration_ms=int(duration_ms),
        ttft_ms=int(ttft_ms) if ttft_ms is not None else None,
        first_reasoning_ms=int(first_reasoning_ms) if first_reasoning_ms is not None else None,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        reasoning_tokens=int(reasoning_tokens) if reasoning_tokens is not None else None,
        total_tokens=usage.get("total_tokens") or 0,
        cached_tokens=max(0, int(cached_tokens or 0)),
        cache_creation_tokens=max(0, int(cache_creation_tokens or 0)),
        expected_cacheable_tokens=int(expected_cacheable_tokens) if expected_cacheable_tokens is not None else None,
        prefix_break_zone=(prefix_break_zone or "")[:32] or None,
        cache_hit_rate=cache_hit_rate,
        cache_savings_cny=cache_savings_cny,
        cost_cny=cost_cny,
        cost_basis=cost_basis,
        billing_call_id=billing_call_id,
        workspace_id=workspace_id,
        is_eval=is_eval,
        ok=bool(ok),
        error_kind=(error_kind or "")[:48] or None,
        finish_reason=(finish_reason or "")[:32] or None,
        stream=bool(stream),
        correlation_id=(current_correlation_id() or "")[:128] or None,
        trace_id=(current_trace_id() or "")[:128] or None,
        prompt_bundle_version=(prompt_bundle_version or "")[:80] or None,
        prompt_sha256=(prompt_sha256 or "")[:64] or None,
        tool_schema_sha256=(tool_schema_sha256 or "")[:64] or None,
        release_sha=rsi_attr.release_sha,
        experiment_id=rsi_attr.experiment_id,
        variant=rsi_attr.variant,
    )
    if session is not None:
        session.add(metric)
        return
    from app.db import SessionLocal

    async with SessionLocal() as own:
        own.add(metric)
        await own.commit()
