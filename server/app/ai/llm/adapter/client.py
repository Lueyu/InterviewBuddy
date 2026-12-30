"""无状态 AgentAdapter 模型网关核心编排器：预算预留、方言注入、指纹追踪与原子结算（C7）。"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import math
import sys
import time
from typing import Any

from sqlalchemy import select

from app.ai.llm.adapter.config_store import get_workspace_llm_config
from app.ai.llm.adapter.replay_transport import current_replay_transport
from app.ai.llm.adapter.telemetry_sink import write_agent_metric
from app.ai.llm.adapter.transport import build_transport_hooks, execute_transport_call
from app.ai.llm.adapter.types import LLMCallResult, normalize_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.dialect import resolve_dialect
from app.ai.llm import prompts as _prompts_pkg
from app.config import MAX_STUDY_TIMEOUT_SECONDS
from app.platform.errors import classify_llm_error
from app.platform.runtime.failure_signals import FailureCode, record_failure
from app.platform.security.outbound import OutboundPolicyError

_ORIG_RESOLVE_CALL_FINGERPRINT = _prompts_pkg.resolve_call_fingerprint

def _pkg():
    return sys.modules[__package__]

class AgentAdapter:
    """Stateless LLM gateway adapter. Every call owns its isolated diagnostic state."""

    async def _effective(self) -> dict[str, Any]:
        return await _pkg().get_llm_config()

    async def _effective_for_workspace(self, workspace_id: int, *, session: Any = None) -> dict[str, Any]:
        from app.ai.llm.workspace_resolver import resolve_workspace_owner_context

        default_slug = getattr(_pkg().get_settings(), "default_workspace_slug", "personal")
        is_owner, account_id = await resolve_workspace_owner_context(
            session, workspace_id, default_slug=default_slug
        )
        resolved = await get_workspace_llm_config(workspace_id, is_owner=is_owner, session=session)
        if account_id is not None and "account_id" not in resolved:
            resolved = {**resolved, "account_id": account_id}
        return resolved

    @property
    def active(self) -> bool:
        """同步快捷判断: 优先检查当前请求级本机 BYOK, 再查缓存或 env。"""
        from app.platform.runtime.local_byok import resolve_local_byok_llm

        if resolve_local_byok_llm() is not None:
            return True
        cfg = _pkg()._CACHE
        if cfg is None:
            s = _pkg().get_settings()
            return bool(s.llm_provider and s.llm_api_key)
        return bool(cfg.get("provider") and cfg.get("api_key"))


    async def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        cfg: dict[str, Any] | None = None,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: str | Mapping[str, Any] | None = None,
        json_mode: bool = False,
        response_format: Mapping[str, Any] | None = None,
        timeout: float = 60.0,
        trace: Any = None,
        session: Any = None,
        span_name: str | None = None,
        reasoning_effort: str | None = None,
        stream: bool = False,
        total_timeout: float | None = None,
        first_content_timeout: float | None = None,
        on_content=None,
        on_reasoning=None,
        billing_scope: BillingScope | None = None,
        billing_override: Any = None,
        meta_sink: dict[str, Any] | None = None,
        prompt_bundle: str | None = None,
        cache_prefix: bool = True,
        prompt_cache_key: str | None = None,
        max_tokens: int | None = None,
        max_retries: int | None = None,
    ) -> LLMCallResult:
        """Send a native multi-turn messages sequence and return an immutable LLMCallResult."""
        call_meta: dict[str, Any] = meta_sink if meta_sink is not None else {}
        call_meta.clear()
        if billing_scope is None and trace is not None and getattr(trace, "workspace_id", None) is not None:
            billing_scope = BillingScope(trace.workspace_id, f"trace:{trace.id}:{span_name or 'llm'}")
        if billing_scope is not None:
            call_meta["workspace_id"] = billing_scope.workspace_id
        replay_transport = (cfg.get("_replay_transport") if isinstance(cfg, Mapping) else None) or current_replay_transport()
        if cfg is None:
            if replay_transport is not None and getattr(replay_transport, "should_short_circuit", False):
                cfg = {}
            else:
                ws_id = billing_scope.workspace_id if billing_scope is not None else None
                effective_fn = getattr(self._effective, "__func__", self._effective)
                if ws_id is not None and effective_fn is _DEFAULT_ADAPTER_EFFECTIVE:
                    cfg = await self._effective_for_workspace(ws_id, session=session)
                else:
                    cfg = await self._effective()
                if replay_transport is None and isinstance(cfg, Mapping):
                    replay_transport = cfg.get("_replay_transport") or current_replay_transport()
        elif isinstance(cfg, Mapping) and billing_scope is not None and billing_scope.workspace_id is not None:
            cfg_source = str(cfg.get("source") or "").strip().lower()
            effective_fn = getattr(self._effective, "__func__", self._effective)
            if cfg_source in ("owner_default", "db", "env", "global", "shared") and effective_fn is _DEFAULT_ADAPTER_EFFECTIVE:
                from app.ai.llm.adapter.config_store import get_llm_sharing_config
                from app.ai.llm.workspace_resolver import resolve_workspace_owner_context
                from app.db import SessionLocal as _client_session_factory
                from app.models.workspace import Workspace as _Workspace
                from app.platform.auth.local_credentials import tenant_workspace_ids as _tenant_ws_ids

                default_slug = getattr(_pkg().get_settings(), "default_workspace_slug", "personal")
                is_owner_ws, acct_id = await resolve_workspace_owner_context(
                    session, billing_scope.workspace_id, default_slug=default_slug
                )
                is_unowned_local_custom = False
                if not is_owner_ws and acct_id is None:
                    async def _is_unowned_local(db):
                        ws_row = await db.get(_Workspace, billing_scope.workspace_id)
                        if ws_row is None or ws_row.is_demo or (ws_row.slug or "").startswith("u-") or ws_row.owner_account_id is not None:
                            return False
                        isolated = await db.scalar(
                            select(_Workspace.id).where(
                                _Workspace.id == billing_scope.workspace_id,
                                _Workspace.id.in_(_tenant_ws_ids()),
                            )
                        )
                        return isolated is None
                    if session is not None:
                        is_unowned_local_custom = await _is_unowned_local(session)
                    else:
                        async with _client_session_factory() as _chk_sess:
                            is_unowned_local_custom = await _is_unowned_local(_chk_sess)
                if not is_owner_ws and not is_unowned_local_custom:
                    try:
                        sharing_ok = bool((await get_llm_sharing_config(session=session if hasattr(session, "execute") else None)).get("enabled"))
                    except Exception:
                        sharing_ok = False
                    if not sharing_ok:
                        cfg = {"source": "none", "api_key": ""}
        try:
            wire_messages = normalize_messages(messages)
        except ValueError:
            return LLMCallResult(ok=False, error={"kind": "configuration"}, meta=call_meta)

        if replay_transport is not None and getattr(replay_transport, "should_short_circuit", False):
            try:
                _fp_fn = _pkg().resolve_call_fingerprint
                if _fp_fn is _ORIG_RESOLVE_CALL_FINGERPRINT:
                    _fp_fn = _prompts_pkg.resolve_call_fingerprint
                fp = _fp_fn(
                    wire_messages,
                    tools,
                    explicit_bundle=prompt_bundle,
                    span_name=span_name,
                )
                rp_bundle_ver: str = fp.bundle_version
                rp_prompt_sha: str | None = fp.prompt_sha256
                rp_tool_sha: str | None = fp.tool_schema_sha256
            except Exception:
                rp_bundle_ver = "unregistered"
                rp_prompt_sha = None
                rp_tool_sha = None
            return await replay_transport.complete_from_replay(
                wire_messages,
                tools=tools,
                tool_choice=tool_choice,
                call_meta=call_meta,
                prompt_bundle_version=rp_bundle_ver,
                prompt_sha256=rp_prompt_sha,
                tool_schema_sha256=rp_tool_sha,
                stream=stream,
                on_content=on_content,
            )

        if not (cfg.get("provider") and str(cfg.get("api_key") or "").strip() and cfg.get("base_url")):
            return LLMCallResult(ok=False, error={"kind": "configuration"}, meta=call_meta)
        if total_timeout is not None and (
            not stream
            or type(total_timeout) not in (int, float)
            or not 0 < total_timeout <= MAX_STUDY_TIMEOUT_SECONDS
            or not math.isfinite(total_timeout)
        ):
            return LLMCallResult(ok=False, error={"kind": "configuration"}, meta=call_meta)
        if first_content_timeout is not None and (
            not stream
            or type(first_content_timeout) not in (int, float)
            or not 0 < first_content_timeout <= MAX_STUDY_TIMEOUT_SECONDS
            or not math.isfinite(first_content_timeout)
        ):
            return LLMCallResult(ok=False, error={"kind": "configuration"}, meta=call_meta)
        if response_format is not None and not isinstance(response_format, Mapping):
            return LLMCallResult(ok=False, error={"kind": "configuration"}, meta=call_meta)
        if tools is not None and (
            not isinstance(tools, Sequence)
            or isinstance(tools, (str, bytes))
            or len(tools) == 0
            or len(tools) > 64
            or any(not isinstance(t, Mapping) for t in tools)
        ):
            return LLMCallResult(ok=False, error={"kind": "configuration"}, meta=call_meta)

        raw_api_key = str(cfg.get("api_key") or "").strip()
        if any(not 33 <= ord(ch) <= 126 for ch in raw_api_key):
            return LLMCallResult(ok=False, error={"kind": "http", "status": 401, "upstream_code": "invalid_api_key", "upstream_message": "Invalid non-ASCII API key"}, meta=call_meta)
        headers = {"Authorization": f"Bearer {raw_api_key}"}
        payload: dict[str, Any] = {
            "model": cfg.get("model") or "",
            "messages": wire_messages,
            "temperature": 0.2,
        }
        if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0:
            payload["max_tokens"] = min(max_tokens, 32000)
        else:
            payload["max_tokens"] = cfg.get("output_limit", _pkg().get_settings().private_llm_max_output_tokens)
        if billing_scope is None and trace is not None and getattr(trace, "workspace_id", None) is not None:
            billing_scope = BillingScope(trace.workspace_id, f"trace:{trace.id}:{span_name or 'llm'}")
        if billing_scope is not None:
            call_meta["workspace_id"] = billing_scope.workspace_id
        effective_pck = prompt_cache_key
        if billing_scope is not None:
            raw_pck = prompt_cache_key or cfg.get("prompt_cache_key")
            if isinstance(raw_pck, str) and raw_pck.strip():
                prefix = f"ws:{billing_scope.workspace_id}:"
                effective_pck = raw_pck.strip() if raw_pck.strip().startswith(prefix) else f"{prefix}{raw_pck.strip()}"
        dialect = resolve_dialect(cfg.get("provider"), cfg.get("model"))
        dialect_meta = dialect.apply_request_options(
            payload,
            cfg=cfg,
            stream=stream,
            json_mode=json_mode,
            response_format=response_format,
            tools=tools,
            tool_choice=tool_choice,
            reasoning_effort=reasoning_effort,
            cache_prefix=cache_prefix,
            prompt_cache_key=effective_pck,
        )

        try:
            _fp_fn = _pkg().resolve_call_fingerprint
            if _fp_fn is _ORIG_RESOLVE_CALL_FINGERPRINT:
                _fp_fn = _prompts_pkg.resolve_call_fingerprint
            fp = _fp_fn(
                wire_messages,
                tools,
                explicit_bundle=prompt_bundle,
                span_name=span_name,
            )
            prompt_bundle_version: str = fp.bundle_version
            prompt_sha256: str | None = fp.prompt_sha256
            tool_schema_sha256: str | None = fp.tool_schema_sha256
        except Exception:
            prompt_bundle_version = 'unregistered'
            prompt_sha256 = None
            tool_schema_sha256 = None

        t0_ref = [time.perf_counter()]
        retries = 0
        call_meta.update(
            transport_phase="request_not_yet_traced",
            response_headers_received=False,
            response_body_complete=False,
            transport_events=[],
            prompt_bundle_version=prompt_bundle_version,
            prompt_sha256=prompt_sha256,
            cache_control_applied=bool(dialect_meta.get("cache_control_applied")),
        )
        if dialect_meta.get("cache_breakpoints"):
            call_meta["cache_breakpoints"] = dialect_meta["cache_breakpoints"]
        if dialect_meta.get("prompt_cache_key"):
            call_meta["prompt_cache_key"] = dialect_meta["prompt_cache_key"]
        if tool_schema_sha256 is not None:
            call_meta["tool_schema_sha256"] = tool_schema_sha256
        record_transport_event, record_response_headers = build_transport_hooks(call_meta, t0_ref)

        is_edge_daemon = str(cfg.get("transport") or "") == "edge_daemon"
        if not is_edge_daemon:
            try:
                _pkg().ModelOutboundPolicy.deployment().endpoint(cfg['base_url'])
            except OutboundPolicyError as exc:
                exc.request_meta = dict(call_meta)
                raise
        try:
            call_id = await _pkg().reserve(
                billing_scope,
                cfg,
                wire_messages,
                payload['max_tokens'],
                tools=tools,
                billing_override=billing_override,
            )
        except BudgetPolicyError as exc:
            exc.request_meta = dict(call_meta)
            raise
        call_meta['billing_call_id'] = call_id

        t0 = time.perf_counter()
        t0_ref[0] = t0
        ok = False
        content_out = None
        tool_calls_out = ()
        validated_usage = None
        billing_usage = None
        cache_info: dict[str, Any] = {'cached_tokens': 0, 'cache_creation_tokens': 0, 'cache_hit_rate': None, 'cache_reported': False}
        error_info = None
        upstream_error_info = None
        outbound_reason_code = None
        outcome_sink: dict[str, Any] = {}
        try:
            outcome = await execute_transport_call(
                cfg=cfg, headers=headers, payload=payload, tools=tools, stream=stream, timeout=timeout,
                total_timeout=total_timeout, first_content_timeout=first_content_timeout, on_content=on_content,
                on_reasoning=on_reasoning, call_meta=call_meta, t0=t0, record_transport_event=record_transport_event,
                record_response_headers=record_response_headers, outcome_sink=outcome_sink, max_retries=max_retries,
            )
            retries = int(outcome.get('retries') or 0)
            ok, content_out, tool_calls_out = outcome['ok'], outcome['content_out'], outcome['tool_calls_out']
            validated_usage, billing_usage, cache_info = outcome['validated_usage'], outcome['billing_usage'], outcome['cache_info']
            error_info, upstream_error_info, outbound_reason_code = outcome['error_info'], outcome['upstream_error_info'], outcome['outbound_reason_code']
        except OutboundPolicyError as exc:
            outbound_reason_code = getattr(exc, 'reason_code', 'MODEL_OUTBOUND_POLICY')
            error_info = {'kind': 'outbound_policy', 'code': 'MODEL_OUTBOUND_POLICY'}
            raise
        except asyncio.CancelledError:
            error_info = {'kind': 'cancelled'}
            raise
        finally:
            if validated_usage is None and outcome_sink.get('validated_usage') is not None:
                validated_usage = outcome_sink['validated_usage']
            if billing_usage is None and outcome_sink.get('billing_usage') is not None:
                billing_usage = outcome_sink['billing_usage']
            if not cache_info.get('cache_reported') and isinstance(outcome_sink.get('cache_info'), dict):
                cache_info = outcome_sink['cache_info']
            duration_ms = int((time.perf_counter() - t0) * 1000)
            usage_for_metric = validated_usage or {}
            total_tokens = usage_for_metric.get("total_tokens") or 0
            has_output = (
                bool(ok and (content_out or tool_calls_out))
                or "first_content_ms" in call_meta
                or "first_tool_call_ms" in call_meta
                or bool(call_meta.get("output_chars"))
            )
            rejected_before_exec = bool(
                error_info
                and (error_info.get("schema_rejected") or error_info.get("tools_rejected") or error_info.get("max_tokens_rejected"))
                and not has_output
                and billing_usage is None
            )
            settlement = asyncio.create_task(
                _pkg().settle(
                    call_id,
                    billing_usage,
                    has_output=has_output,
                    rejected_before_execution=rejected_before_exec,
                )
            )
            try:
                charge = await asyncio.shield(settlement)
            except BudgetPolicyError as exc:
                call_meta.update(billing_phase="settlement", billing_call_id=call_id, cost_basis="unknown")
                error_info = {"kind": "billing_settlement", "code": exc.code}
                exc.usage = {k: v for k, v in (billing_usage or {}).items() if type(v) is int and v >= 0}
                exc.request_meta = dict(call_meta)
                raise
            except asyncio.CancelledError:
                charge = await settlement
                raise
            cost_val = charge.actual_nano_cny / 1_000_000_000 if charge.actual_nano_cny is not None else None
            savings_nano = getattr(charge, "cache_savings_nano_cny", 0) or 0
            cache_savings_cny = (
                round(savings_nano / 1_000_000_000, 9)
                if getattr(charge, "billing_mode", "metered") == "metered" and cost_val is not None
                else None
            )
            if getattr(charge, "billing_mode", "metered") == "token_only":
                cost_basis = "token_only"
            else:
                cost_basis = "configured_price" if cost_val is not None else "unknown"
            cached_tokens_val, cache_creation_val = int(cache_info.get("cached_tokens") or 0), int(cache_info.get("cache_creation_tokens") or 0)
            cache_hit_rate_val, rt_raw, fr_raw = cache_info.get("cache_hit_rate"), cache_info.get("reasoning_tokens"), call_meta.get("first_reasoning_ms")
            reasoning_tokens_val = int(rt_raw) if isinstance(rt_raw, int) and not isinstance(rt_raw, bool) and rt_raw >= 0 else None
            first_reasoning_ms_val = int(fr_raw) if isinstance(fr_raw, (int, float)) and not isinstance(fr_raw, bool) and fr_raw >= 0 else None
            fz_ctx = cfg.get("_four_zone_ctx") if isinstance(cfg.get("_four_zone_ctx"), Mapping) else None
            raw_exp = fz_ctx.get("expected_cacheable_tokens") if fz_ctx else None
            prompt_processed = bool(ok) or int(usage_for_metric.get("prompt_tokens") or 0) > 0
            caching_eligible = prompt_processed and bool(cache_prefix) and (bool(getattr(dialect, "supports_prefix_cache", False)) or bool(cache_info.get("cache_reported")))
            exp_cacheable_val = int(raw_exp) if caching_eligible and isinstance(raw_exp, int) and not isinstance(raw_exp, bool) else None
            from app.ai.harness.context.zone_fingerprint import refine_prefix_break_zone
            raw_pbz = str(fz_ctx.get("prefix_break_zone")) if (fz_ctx and fz_ctx.get("prefix_break_zone")) else None
            prefix_break_zone_val = (
                refine_prefix_break_zone(raw_pbz, expected_cacheable_tokens=exp_cacheable_val, cached_tokens=cached_tokens_val, cache_reported=bool(cache_info.get("cache_reported")))
                if caching_eligible else (raw_pbz if prompt_processed else None)
            )
            call_meta.update(
                cost_cny=cost_val, cost_basis=cost_basis, billing_state=charge.state,
                cached_tokens=cached_tokens_val, cache_creation_tokens=cache_creation_val,
                cache_hit_rate=cache_hit_rate_val, cache_savings_cny=cache_savings_cny,
                reasoning_tokens=reasoning_tokens_val, prefix_break_zone=prefix_break_zone_val,
                expected_cacheable_tokens=exp_cacheable_val,
            )
            if validated_usage is not None:
                call_meta["usage"] = validated_usage
            if error_info is not None:
                if error_info.get("kind") != "cancelled":
                    if outbound_reason_code:
                        classified_code = outbound_reason_code
                    else:
                        classified_code, _, _ = classify_llm_error(
                            error_info,
                            cfg=cfg,
                            upstream_error=upstream_error_info,
                            stream_error=call_meta.get("stream_error"),
                        )
                    call_meta["error_code"] = classified_code
                call_meta["error"] = error_info
            ttft_ms = (
                min((call_meta[k] for k in ("first_content_ms", "first_tool_call_ms") if call_meta.get(k) is not None),
                    default=None)
                if stream
                else call_meta.get("response_headers_ms")
            )
            from app.ai.llm.adapter.telemetry_sink import resolve_metric_transport

            metric_transport = resolve_metric_transport(cfg)
            if trace is not None and session is not None:
                try:
                    from app.ai.telemetry.tracing import add_span

                    detail = {
                        "agent": True, "provider": cfg.get("provider"), "model": cfg.get("model") or "",
                        "transport": metric_transport, "total_tokens": total_tokens,
                        "prompt_tokens": usage_for_metric.get("prompt_tokens"),
                        "completion_tokens": usage_for_metric.get("completion_tokens"),
                        "reasoning_tokens": reasoning_tokens_val, "first_reasoning_ms": first_reasoning_ms_val,
                        "cached_tokens": cached_tokens_val, "cache_creation_tokens": cache_creation_val,
                        "expected_cacheable_tokens": exp_cacheable_val, "prefix_break_zone": prefix_break_zone_val,
                        "cache_hit_rate": cache_hit_rate_val, "cache_savings_cny": cache_savings_cny,
                        "retry": retries, "ok": ok, "cost_note": cost_basis, "billing_call_id": call_id,
                        "prompt_bundle_version": prompt_bundle_version, "prompt_sha256": prompt_sha256,
                    }
                    if tool_schema_sha256 is not None:
                        detail["tool_schema_sha256"] = tool_schema_sha256
                    add_span(
                        session,
                        trace,
                        span_name or f"llm:{cfg.get('model') or 'unknown'}",
                        duration_ms=duration_ms,
                        cost_cny=cost_val or 0.0,
                        detail=detail,
                        status="OK" if ok else "ERROR",
                    )
                except Exception:
                    record_failure(FailureCode.SPAN_WRITE)
            metric_error = (error_info or {}).get("kind")
            if metric_error == "http":
                _st = (error_info or {}).get("status_code") or (error_info or {}).get("status")
                metric_error = "http_5xx" if (isinstance(_st, int) and _st >= 500) else "http_4xx"
            if not ok and not metric_error:
                metric_error = "unclassified"
            stream_code = call_meta.get("stream_error")
            if metric_error and isinstance(stream_code, str) and stream_code.isidentifier() and len(stream_code) <= 32:
                metric_error = f"{metric_error}:{stream_code}"
            try:
                await self._record_metric(
                    kind=span_name or "llm", provider=cfg.get("provider"), model=cfg.get("model"),
                    transport=metric_transport, duration_ms=duration_ms, ttft_ms=ttft_ms,
                    usage=usage_for_metric, ok=ok, error_kind=metric_error,
                    finish_reason=call_meta.get("finish_reason"), stream=bool(stream), session=session,
                    cost_cny=cost_val, cost_basis=cost_basis, billing_call_id=call_id,
                    workspace_id=billing_scope.workspace_id if billing_scope else None,
                    prompt_bundle_version=prompt_bundle_version, prompt_sha256=prompt_sha256,
                    tool_schema_sha256=tool_schema_sha256, cached_tokens=cached_tokens_val,
                    cache_creation_tokens=cache_creation_val, cache_hit_rate=cache_hit_rate_val,
                    cache_savings_cny=cache_savings_cny, reasoning_tokens=reasoning_tokens_val,
                    first_reasoning_ms=first_reasoning_ms_val, prefix_break_zone=prefix_break_zone_val,
                    expected_cacheable_tokens=exp_cacheable_val,
                )
            except Exception:
                record_failure(FailureCode.METRIC_WRITE)

        return LLMCallResult(
            ok=ok,
            content=content_out if ok else None,
            tool_calls=tool_calls_out if ok else (),
            finish_reason=call_meta.get("finish_reason"),
            usage=validated_usage,
            error=None if ok else error_info,
            meta=call_meta,
            upstream_error=None if ok else upstream_error_info,
        )


    async def complete_structured(
        self,
        messages: Sequence[Mapping[str, Any]],
        schema: type[Any],
        *,
        cfg: dict[str, Any] | None = None,
        repair_shots: int = 0,
        billing_scope: BillingScope | None = None,
        prompt_bundle: str | None = None,
        **kwargs: Any,
    ):
        """Schema-constrained completion (`json_schema` strict -> `json_object` + optional repair, B8)."""
        from app.ai.llm.structured_output import run_structured_completion

        return await run_structured_completion(
            self,
            messages,
            schema,
            cfg=cfg,
            repair_shots=repair_shots,
            billing_scope=billing_scope,
            prompt_bundle=prompt_bundle,
            **kwargs,
        )


    async def _record_metric(self, **kwargs: Any) -> None:
        """写入 agent_metrics 一行。优先复用调用方会话; 否则开独立会话提交。"""
        await write_agent_metric(**kwargs)


_DEFAULT_ADAPTER_EFFECTIVE = AgentAdapter._effective
adapter = AgentAdapter()
