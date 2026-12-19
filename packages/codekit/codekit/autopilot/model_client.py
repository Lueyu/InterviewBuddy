"""Model stage requester and structured schema validation for codekit.autopilot."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import sys

from pydantic import ValidationError

from codekit.autopilot.adapter import (
    AgentAdapter,
    BillingScope,
    BudgetPolicyError,
    LLMCallResult,
    OutboundPolicyError,
    _estimate_tokens,
    prompt_messages,
)
from codekit.autopilot.i18n import generation_message, saved_language
from codekit.autopilot.prompts import system_prompt
from codekit.autopilot.schemas import (
    Candidate,
    CandidateResponse,
    Claim,
    CrossResponse,
    Explanation,
    ImpactResponse,
    Issue,
    ModulePlan,
    ModuleResponse,
    PathReason,
    PlanResponse,
    Ref,
    SectionResponse,
    StageError,
    _attach_request,
    _json,
    claim_registry,
)
from codekit.sources import redact_value


def _pkg():
    return sys.modules[__package__]


def _validated(model, value):
    try:
        return model.model_validate(value).model_dump()
    except ValidationError as exc:
        fields = set().union(
            *(
                set(m.model_fields)
                for m in (
                    Ref,
                    Claim,
                    Issue,
                    PathReason,
                    ModuleResponse,
                    ModulePlan,
                    PlanResponse,
                    Explanation,
                    CrossResponse,
                    SectionResponse,
                    Candidate,
                    CandidateResponse,
                    ImpactResponse,
                )
            )
        )
        locations = ", ".join(
            ".".join(str(p) if isinstance(p, int) or p in fields else "unknown_field" for p in e["loc"])
            for e in exc.errors()[:5]
        )
        raise StageError("INVALID_SCHEMA", f"模型结构校验失败：{locations}；未保存为有效阶段") from None


async def _ask(task, payload, model, runtime):
    if runtime.transport_mode not in ("json", "sse-v1"):
        raise StageError("CONFIG_CHANGED", "未知的模型传输协议；未发起请求，原检查点保留")
    stage_timeout = runtime.request_timeout
    if runtime.stage_timeout is not None:
        total, io = runtime.stage_timeout, runtime.request_timeout
        if (
            runtime.transport_mode != "sse-v1"
            or type(total) not in (int, float)
            or not 0 < total <= 1200
            or not math.isfinite(total)
            or type(io) not in (int, float)
            or not 0 < io <= total
            or not math.isfinite(io)
        ):
            raise StageError("CONFIG_CHANGED", "阶段总时限配置无效；需显式流式模式且总时限不小于网络闲置时限，未发起请求")
        stage_timeout = total
    cfg = runtime.llm_config
    route_meta = {}
    if "auto_profiles" in cfg:
        synthesis = task in {"analyze_module", "verify_cross_module", "analyze_change_impact", "explain_project_section"}
        tier = "strong" if synthesis or runtime.repair_diagnostic else "flash"
        reason = (
            "校验失败，按诊断修复结构化结果"
            if runtime.repair_diagnostic
            else "分析项目实现与证据"
            if synthesis
            else "整理清单或提取候选记录"
        )
        profiles = cfg["auto_profiles"]
        other = "flash" if tier == "strong" else "strong"
        selected = next(
            (
                name
                for name in (tier, other)
                if all((profiles.get(name) or {}).get(key) for key in ("provider", "api_key", "base_url", "model"))
            ),
            tier,
        )
        if tier != selected:
            reason += "；首选档位未配置，使用另一已配置档位"
        cfg = profiles.get(selected) or {}
        route_meta = {
            "routing_mode": "auto",
            "routing_policy": "project-stage-v2",
            "requested_tier": tier,
            "tier": selected,
            "routing_reason": reason,
        }
    if not all(cfg.get(k) for k in ("provider", "api_key", "base_url", "model")):
        raise StageError("NOT_CONFIGURED", "尚未配置可用的模型服务")
    language = saved_language(runtime.language)
    value = {"task": task, **payload, "output_schema": model.model_json_schema(), "prompt_version": _pkg().PROMPT_BUNDLE_VERSION}
    if runtime.repair_diagnostic:
        value["repair_request"] = {
            "previous_validation_error": runtime.repair_diagnostic[:600],
            "output_strategy": "smaller_response_complete_schema",
            "instructions": generation_message("project.prompt.repair", language),
        }
    system = system_prompt(task, language)
    contract = payload.get("input_contract_version")
    if contract is not None:
        if contract != claim_registry.CONTRACT_VERSION:
            raise StageError("CONFIG_CHANGED", "未知的结论输入契约")
        value["task_prompt_version"] = contract
        system += "\n" + generation_message("project.prompt.source_registry", language)
    user = _json(value)
    input_bytes = len((system + user).encode("utf-8"))
    msgs = prompt_messages(system, user)
    estimate, est_method = _estimate_tokens(msgs)
    meta = {
        **route_meta,
        "task": task,
        "input_chars": len(system) + len(user),
        "input_bytes": input_bytes,
        "input_tokens_estimate": estimate,
        "token_estimate_method": est_method,
        "prompt_version": _pkg().PROMPT_BUNDLE_VERSION,
        "model": cfg["model"],
        "provider": cfg["provider"],
        "repair_requested": bool(runtime.repair_diagnostic),
        "request_started": False,
        "transport_mode": runtime.transport_mode,
        "io_timeout_seconds": runtime.request_timeout,
        "stage_timeout_seconds": stage_timeout,
    }
    if contract is not None:
        meta.update(input_contract_version=contract, task_prompt_version=contract)
    is_reasoning_capable = bool(cfg.get("reasoning") or (cfg.get("capabilities") or {}).get("reasoning"))
    repair_after_truncation = "OUTPUT_TRUNCATED" in str(runtime.repair_diagnostic or "")
    effective_output_limit = (
        max(runtime.output_reserve_tokens, 16384)
        if (is_reasoning_capable or repair_after_truncation)
        else runtime.output_reserve_tokens
    )
    if len(system) + len(user) > runtime.input_chars or (
        runtime.context_tokens and estimate + effective_output_limit > runtime.context_tokens
    ):
        raise StageError(
            "INPUT_TOO_LARGE",
            "阶段请求超过输入预算，需要拆分；未重复发送或静默截断",
            usage={"known": False},
            request_meta=meta,
        )
    adapter = _pkg().AgentAdapter()
    call_meta: dict = {}
    meta["request_started"] = True
    try:
        transport_options = {"stream": True} if runtime.transport_mode == "sse-v1" else {}
        if runtime.stage_timeout is not None:
            transport_options["total_timeout"] = stage_timeout
        result = await asyncio.wait_for(
            adapter.complete(
                msgs,
                cfg={**cfg, "output_limit": effective_output_limit},
                json_mode=True,
                billing_scope=BillingScope(runtime.workspace_id, f"project:{runtime.project_id}:{task}"),
                timeout=runtime.request_timeout,
                meta_sink=call_meta,
                **transport_options,
            ),
            timeout=stage_timeout,
        )
    except TimeoutError:
        meta.update(call_meta)
        raise StageError(
            "REQUEST_TIMEOUT",
            "单次模型请求超时，已完成阶段仍保留",
            request_id=meta.get("request_id"),
            usage={"known": False},
            request_meta=meta,
        ) from None
    except Exception as exc:
        cls_name = type(exc).__name__
        if isinstance(exc, OutboundPolicyError) or cls_name == "OutboundPolicyError":
            meta.update(getattr(exc, "request_meta", None) or call_meta)
            meta["policy_code"] = getattr(exc, "code", "OUTBOUND_BLOCKED")
            raise StageError(meta["policy_code"], str(exc), request_meta=meta) from None
        if isinstance(exc, BudgetPolicyError) or cls_name == "BudgetPolicyError":
            meta.update(getattr(exc, "request_meta", None) or call_meta)
            phase = getattr(exc, "phase", "preflight")
            code = getattr(exc, "code", "BUDGET_EXHAUSTED")
            meta.update(request_started=(phase == "settlement"), billing_phase=phase, policy_code=code)
            raise StageError(
                code,
                str(exc),
                retry_after=getattr(exc, "retry_after", None),
                usage=getattr(exc, "usage", None),
                request_meta=meta,
            ) from None
        raise
    response_meta = dict(result.meta or call_meta)
    if result.finish_reason and "finish_reason" not in response_meta:
        response_meta["finish_reason"] = result.finish_reason
    meta.update(response_meta)
    reported_usage = result.usage or {}
    usage = (
        {
            k: reported_usage[k]
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            if isinstance(reported_usage, dict) and type(reported_usage.get(k)) is int and reported_usage[k] >= 0
        }
        or {"known": False}
    )
    raw_text = result.content
    if isinstance(raw_text, str):
        meta.update(
            output_chars=len(raw_text),
            output_bytes=len(raw_text.encode()),
            output_sha256=hashlib.sha256(raw_text.encode()).hexdigest(),
        )
    reasoning_exhausted = response_meta.get("stream_error") == "empty_content" and (
        int(response_meta.get("reasoning_chars") or 0) > 0
        or (
            isinstance(usage.get("completion_tokens"), int)
            and effective_output_limit > 0
            and usage["completion_tokens"] >= effective_output_limit
        )
    )
    if response_meta.get("finish_reason") == "length" or reasoning_exhausted:
        raise StageError(
            "OUTPUT_TRUNCATED",
            "模型输出被服务端截断，未用不完整结果继续分析",
            request_id=response_meta.get("request_id"),
            usage=usage,
            request_meta=meta,
        )
    if not result.ok or not isinstance(raw_text, str):
        error = result.error or {}
        status, kind = error.get("status"), error.get("kind")
        category = (
            "NOT_CONFIGURED"
            if kind == "configuration"
            else "REQUEST_TIMEOUT"
            if kind == "timeout"
            else "AUTH_BLOCKED"
            if status in (401, 403)
            else "RATE_LIMITED"
            if status == 429
            else "INPUT_TOO_LARGE"
            if status == 413
            else "PROVIDER_5XX"
            if isinstance(status, int) and status >= 500
            else "PROVIDER_REJECTED"
            if isinstance(status, int) and status >= 400
            else "NETWORK_TRANSIENT"
            if kind == "network"
            else "INVALID_SCHEMA"
        )
        raise StageError(
            category,
            f"模型阶段暂未成功（{category}），已完成进度保留",
            error.get("retry_after"),
            error.get("request_id"),
            usage,
            meta,
        )
    try:
        text = raw_text.strip()
        fence = re.fullmatch(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
        parsed = json.loads(fence.group(1) if fence else text)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise StageError("INVALID_SCHEMA", "模型未返回完整 JSON 对象", usage=usage, request_meta=meta, request_id=meta.get("request_id")) from None
    try:
        value = _validated(model, redact_value(parsed))
    except StageError as exc:
        raise _attach_request(exc, usage, meta) from None
    return value, usage, meta


__all__ = [
    "AgentAdapter",
    "BillingScope",
    "BudgetPolicyError",
    "LLMCallResult",
    "OutboundPolicyError",
    "_ask",
    "_estimate_tokens",
    "_pkg",
    "_validated",
    "prompt_messages",
]
