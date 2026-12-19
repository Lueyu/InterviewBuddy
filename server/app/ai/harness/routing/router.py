"""三级混合意图路由主引擎（Tier-1 确定性规则 -> Tier-2 真轻量 LLM+TTL/LRU 缓存 / 离线 ONNX 原型回退 -> Tier-3 澄清门，B10）。"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import replace
import logging
import os
import re
import sys
import threading
import time
from typing import Any
from uuid import uuid4

from app.ai.harness.routing.spec_loader import (
    CLARIFICATION_CONFIDENCE_FLOOR,
    FLASH_INTENT_ROUTER_SYSTEM,
    FlashIntentClassification,
    HybridRouteDecision,
    parse_prompt_shared,
)
from app.ai.harness.routing.vector_tier import (
    _INTENT_HUMAN_LABELS,
    _UNDERSPECIFIED_RE,
    _detect_multi_workflow_conflict,
    _format_alt,
    _score_semantic_prototypes_async,
)
from app.ai.llm.adapter import prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.telemetry.http_middleware import get_logger

logger = logging.getLogger(__name__)


def _log_router_degraded(stage: str, exc: BaseException) -> None:
    get_logger("interviewbuddy.intent_router").warning("intent_router.degraded", stage=stage, reason_code=type(exc).__name__)

ROUTE_CACHE_MAX_ENTRIES = 512
ROUTE_CACHE_TTL_SECONDS = 600.0
_WS_COLLAPSE_RE = re.compile(r"\s+")


def _normalize_cache_key(question: str, locked_role: str | None) -> tuple[str, str]:
    q_norm = _WS_COLLAPSE_RE.sub(" ", (question or "").strip()).casefold()
    return (q_norm, locked_role or "")


class RouteDecisionCache:
    """Bounded thread-safe TTL + LRU cache for Tier-2 live Flash LLM routing decisions."""

    def __init__(
        self,
        *,
        max_entries: int = ROUTE_CACHE_MAX_ENTRIES,
        ttl_seconds: float = ROUTE_CACHE_TTL_SECONDS,
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        self._ttl_seconds = max(0.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], tuple[float, HybridRouteDecision]] = OrderedDict()

    def get(self, key: tuple[str, str]) -> HybridRouteDecision | None:
        now = time.monotonic()
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return None
            expires_at, decision = item
            if now >= expires_at:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return decision

    def put(self, key: tuple[str, str], decision: HybridRouteDecision) -> None:
        expires_at = time.monotonic() + self._ttl_seconds
        with self._lock:
            self._entries[key] = (expires_at, decision)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


_ROUTE_DECISION_CACHE = RouteDecisionCache()


def clear_route_decision_cache() -> None:
    """Clear the process-level Tier-2 Flash route decision cache (used in tests and benchmarks)."""
    _ROUTE_DECISION_CACHE.clear()


def _semantic_prototype_mode() -> str:
    """Return active semantic prototype backend: `'http'`, `'onnx'`, or `'disabled'`."""
    try:
        from app.ai.rag.providers import get_embedding_provider

        provider = get_embedding_provider()
        cls_name = type(provider).__name__.lower()
        if "onnx" in cls_name or "fastembed" in cls_name:
            return "onnx"
        if (
            "http" in cls_name
            or "openai" in cls_name
            or "siliconflow" in cls_name
            or "remote" in cls_name
            or bool(getattr(provider, "base_url", None))
        ):
            return "http"
        return "http"
    except Exception:
        return "disabled"


def _is_http_embedding_provider() -> bool:
    mode = _semantic_prototype_mode()
    if mode == "http":
        return True
    if mode == "onnx":
        return False
    kind = os.environ.get("RAG_EMBEDDING_PROVIDER", "").strip().lower()
    return kind in {"http", "siliconflow"}


def _pkg():
    return sys.modules[__package__]

async def route_hybrid_intent(
    question: str,
    *,
    explicit_action: str = "explain",
    selected_role: str | None = None,
    workflow_active: bool = False,
    workspace_id: int | None = None,
    billing_scope: BillingScope | None = None,
    flash_llm_config: dict[str, Any] | None = None,
    flash_config_loader: Callable[[], Awaitable[dict[str, Any] | None]] | None = None,
) -> HybridRouteDecision:
    """Execute 3-tier hybrid intent routing:
    Tier 1 (0ms Deterministic Rules) -> Tier 2 (Flash / Calibrated Semantic Classifier) -> Tier 3 (Clarification Gate).
    """
    clean_q = (question or "").strip()

    # Active structured workflows (e.g. mock interview stages) and explicit UI actions
    # always take the 0ms deterministic fast-path and are NEVER hijacked by clarification gates.
    if workflow_active or explicit_action != "explain":
        rule_tag = "active_workflow" if workflow_active else f"explicit_action:{explicit_action}"
        return HybridRouteDecision(
            role=selected_role or "coach",
            action=explicit_action,
            panel_intent=None,
            tier_used="deterministic_rule",
            confidence=1.0,
            needs_clarification=False,
            clarification_options=(),
            matched_rule_id=rule_tag,
            rationale=f"Authoritative caller context ({rule_tag}) honoured at 0ms.",
            alternatives=(),
            route_mode="deterministic",
            cache_hit=False,
        )

    # Multi-workflow hesitation check BEFORE single-rule match so "不确定先组卷考试还是先做模拟面试"
    # asks a clarifying question instead of blindly picking whichever regex came first.
    conflicting_workflows = _detect_multi_workflow_conflict(clean_q)
    if conflicting_workflows:
        opts = tuple(_INTENT_HUMAN_LABELS[k] for k in conflicting_workflows[:3])
        return HybridRouteDecision(
            role=selected_role if selected_role not in (None, "coach") else "coach",
            action="explain",
            panel_intent=None,
            tier_used="clarification_gate",
            confidence=0.42,
            needs_clarification=True,
            clarification_options=opts,
            matched_rule_id=None,
            rationale="User explicitly hesitated between multiple distinct product workflows; requesting disambiguation.",
            alternatives=tuple(_format_alt(k, 0.45) for k in conflicting_workflows[:3]),
            route_mode="clarification",
            cache_hit=False,
        )

    # Frontend sends `agent_role="coach"` even when the user did NOT lock a role.
    # Treat `"coach"` as unpinned unless explicitly selected via `/coach`.
    locked_role = selected_role if selected_role not in (None, "coach") else None
    t1 = parse_prompt_shared(clean_q, selected_role=locked_role)
    if t1.get("manual_role"):
        locked_role = t1["manual_role"]

    if t1["kind"] == "select":
        return HybridRouteDecision(
            role=t1["role"],
            action="explain",
            panel_intent=t1["intent"],
            tier_used="deterministic_rule",
            confidence=1.0,
            needs_clarification=False,
            clarification_options=(),
            matched_rule_id=f"slash_select:{t1['role']}",
            rationale="Explicit slash role command.",
            alternatives=(),
            route_mode="deterministic",
            cache_hit=False,
        )

    effective_q = (t1.get("content") or clean_q).strip() or clean_q

    if t1["rule_id"] is not None or t1["action"] != "explain":
        return HybridRouteDecision(
            role=locked_role or t1["role"],
            action=t1["action"],
            panel_intent=t1["intent"],
            tier_used="deterministic_rule",
            confidence=1.0,
            needs_clarification=False,
            clarification_options=(),
            matched_rule_id=t1["rule_id"] or f"teaching_action:{t1['action']}",
            rationale=f"Matched shared deterministic rule ({t1['rule_id'] or t1['action']}).",
            alternatives=(),
            route_mode="deterministic",
            cache_hit=False,
        )

    # Pronoun-only / targetless utterances trigger Tier 3 Clarification Gate
    if _UNDERSPECIFIED_RE.match(effective_q):
        return HybridRouteDecision(
            role=locked_role or "coach",
            action="explain",
            panel_intent=None,
            tier_used="clarification_gate",
            confidence=0.25,
            needs_clarification=True,
            clarification_options=(
                "核心技术概念与机制精讲（Concept Coaching）",
                "作答逻辑挑刺与点评（Critique）",
                "多轮追问模拟面试（Mock Interview）",
            ),
            matched_rule_id=None,
            rationale="Utterance is pronoun-only / underspecified without an actionable subject or target workflow.",
            alternatives=(
                _format_alt(("coach", "explain", None), 0.25),
                _format_alt(("coach", "critique", None), 0.22),
            ),
            route_mode="clarification",
            cache_hit=False,
        )

    # Tier 2a: Check bounded TTL+LRU cache & invoke live lightweight Flash LLM.
    # - Explicit `flash_llm_config` always invokes live Flash (benchmarks & direct callers).
    # - When semantic prototypes are active (remote SiliconFlow or opted-in local ONNX), gate
    #   lazy `flash_config_loader` on the gray zone [CLARIFICATION_CONFIDENCE_FLOOR=0.55, 0.78)
    #   so ordinary Q&A incurs 0 extra LLM calls while remote scoring errors escalate to Flash.
    # - When no embedding provider is configured (`proto_mode == "disabled"`), lazy
    #   `flash_config_loader` stays at 0 extra LLM calls (Tier-1 rules + honest deterministic
    #   fallback) so ordinary chat turns never double latency/cost or hijack selected models.
    proto_mode = _semantic_prototype_mode()
    ranked_pre: list[tuple[tuple[str, str, str | None], float]] | None = None
    should_try_llm = flash_llm_config is not None
    if not should_try_llm and flash_config_loader is not None:
        if proto_mode == "disabled":
            ranked_pre = []
            should_try_llm = False
        else:
            try:
                ranked_pre = await _score_semantic_prototypes_async(effective_q)
                top_proto_score = ranked_pre[0][1] if ranked_pre else 0.0
                should_try_llm = CLARIFICATION_CONFIDENCE_FLOOR <= top_proto_score < 0.78
            except Exception as exc:
                logger.warning("intent_router semantic prototype pre-scoring failed (%s)", type(exc).__name__)
                ranked_pre = []
                proto_mode = "disabled"
                should_try_llm = True

    cache_key = _normalize_cache_key(effective_q, locked_role)
    if should_try_llm:
        cached_decision = _ROUTE_DECISION_CACHE.get(cache_key)
        if cached_decision is not None:
            return replace(
                cached_decision,
                tier_used="flash_llm_cache",
                route_mode="live_llm_cache",
                cache_hit=True,
            )

        effective_flash_cfg = flash_llm_config
        if effective_flash_cfg is None and flash_config_loader is not None:
            try:
                effective_flash_cfg = await flash_config_loader()
            except BudgetPolicyError as exc:
                if getattr(exc, "code", "") == "RECOVERY_QUARANTINED":
                    raise
                logger.warning("intent_router flash_config_loader budget error (%s)", exc.code)
            except Exception as exc:
                logger.warning("intent_router flash_config_loader failed (%s)", type(exc).__name__)

        # Tier 2a: Live Lightweight Flash LLM Strict-Schema Classifier (thinking="disabled")
        if (
            effective_flash_cfg
            and effective_flash_cfg.get("api_key")
            and effective_flash_cfg.get("base_url")
            and effective_flash_cfg.get("model")
        ):
            effective_scope = billing_scope
            if effective_scope is None and workspace_id is not None:
                effective_scope = BillingScope(workspace_id, f"intent_router:{uuid4().hex[:12]}")
            req_timeout = float(effective_flash_cfg.get("timeout") or 4.5)
            call_cfg = {
                **effective_flash_cfg,
                "output_limit": int(effective_flash_cfg.get("output_limit") or 120),
                "thinking": "disabled",
            }
            try:
                adapter = _pkg().AgentAdapter()
                structured = await asyncio.wait_for(
                    adapter.complete_structured(
                        prompt_messages(FLASH_INTENT_ROUTER_SYSTEM, effective_q[:600]),
                        FlashIntentClassification,
                        cfg=call_cfg,
                        repair_shots=0,
                        timeout=req_timeout,
                        stream=False,
                        billing_scope=effective_scope,
                        prompt_bundle="study_chat.intent_router",
                    ),
                    timeout=req_timeout + 0.6,
                )
                if structured.ok and structured.parsed is not None:
                    parsed: FlashIntentClassification = structured.parsed
                    rationale_text = (parsed.rationale or "").strip() or "Classified by lightweight Flash intent router."
                    cand_key = (parsed.role, parsed.action, parsed.panel_intent)
                    if parsed.is_ambiguous or parsed.confidence < CLARIFICATION_CONFIDENCE_FLOOR:
                        try:
                            from app.ai.telemetry.diagnostics import record_diagnostic
                            from app.models.system_diagnostic import SystemDiagnostic

                            await record_diagnostic(
                                category=SystemDiagnostic.CATEGORY_ROUTING_LOW_CONF,
                                outcome=SystemDiagnostic.OUTCOME_FAILED,
                                severity="info",
                                workspace_id=workspace_id,
                                error_code="ROUTING_CLARIFICATION_GATE",
                                model=effective_flash_cfg.get("model"),
                                summary={
                                    "tier_used": "clarification_gate",
                                    "source": "flash_llm",
                                    "confidence": round(parsed.confidence, 4),
                                    "is_ambiguous": bool(parsed.is_ambiguous),
                                    "candidate": f"{parsed.role}:{parsed.action}",
                                },
                                repro_payload={
                                    "input": {"query": clean_q[:400], "locked_role": locked_role},
                                    "context": {"rationale": parsed.rationale},
                                },
                            )
                        except Exception as exc:
                            _log_router_degraded("flash_clarification_diagnostic", exc)
                        first_opt = _INTENT_HUMAN_LABELS.get(cand_key, "核心技术概念与机制精讲（Concept Coaching）")
                        second_opt = (
                            "作答逻辑挑刺与点评（Critique）"
                            if first_opt == "核心技术概念与机制精讲（Concept Coaching）"
                            else "核心技术概念与机制精讲（Concept Coaching）"
                        )
                        return HybridRouteDecision(
                            role=locked_role or "coach",
                            action="explain",
                            panel_intent=None,
                            tier_used="clarification_gate",
                            confidence=round(parsed.confidence, 4),
                            needs_clarification=True,
                            clarification_options=(first_opt, second_opt),
                            matched_rule_id=None,
                            rationale=rationale_text,
                            alternatives=(_format_alt(cand_key, parsed.confidence),),
                            route_mode="clarification",
                            cache_hit=False,
                        )
                    decision = HybridRouteDecision(
                        role=locked_role or parsed.role,
                        action=parsed.action,
                        panel_intent=parsed.panel_intent,
                        tier_used="flash_llm",
                        confidence=round(parsed.confidence, 4),
                        needs_clarification=False,
                        clarification_options=(),
                        matched_rule_id=None,
                        rationale=rationale_text,
                        alternatives=(),
                        route_mode="live_llm",
                        cache_hit=False,
                    )
                    _ROUTE_DECISION_CACHE.put(cache_key, decision)
                    return decision
                logger.warning("intent_router flash_llm returned unusable result (ok=%s)", structured.ok)
            except BudgetPolicyError as exc:
                if getattr(exc, "code", "") == "RECOVERY_QUARANTINED":
                    raise
                logger.warning("intent_router flash_llm degraded on budget policy (%s)", exc.code)
            except Exception as exc:
                logger.warning("intent_router flash_llm degraded to semantic prototype fallback (%s)", type(exc).__name__)

    # Tier 2b: Honest Semantic Prototype Fallback (HTTP embedding provider, opt-in local ONNX, or deterministic fallback)
    if proto_mode == "http":
        proto_source_label = "http_prototype_fallback"
        proto_match_tier = "http_prototype_match"
        proto_match_mode = "http_prototype_match"
        proto_fallback_tier = "http_prototype_fallback"
        proto_fallback_mode = "http_prototype_fallback"
        proto_desc = "HTTP semantic prototype"
    elif proto_mode == "onnx":
        proto_source_label = "onnx_prototype_fallback"
        proto_match_tier = "onnx_prototype_fallback"
        proto_match_mode = "offline_onnx_fallback"
        proto_fallback_tier = "onnx_prototype_fallback"
        proto_fallback_mode = "offline_onnx_fallback"
        proto_desc = "offline local ONNX"
    else:
        proto_source_label = "rule_default_fallback"
        proto_match_tier = "rule_default_fallback"
        proto_match_mode = "deterministic_fallback"
        proto_fallback_tier = "rule_default_fallback"
        proto_fallback_mode = "deterministic_fallback"
        proto_desc = "rule default (no embedding provider)"

    if proto_mode == "disabled":
        ranked = []
    elif ranked_pre is not None:
        ranked = ranked_pre
    else:
        try:
            ranked = await _score_semantic_prototypes_async(effective_q)
        except Exception as exc:
            logger.warning("intent_router semantic prototype scoring failed (%s)", type(exc).__name__)
            ranked = []
            proto_fallback_tier = "rule_default_fallback"
            proto_fallback_mode = "deterministic_fallback"
    if ranked and ranked[0][1] >= CLARIFICATION_CONFIDENCE_FLOOR:
        best_key, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else 0.0
        if second_score >= CLARIFICATION_CONFIDENCE_FLOOR and (best_score - second_score) < 0.04:
            k2 = ranked[1][0]
            try:
                from app.ai.telemetry.diagnostics import record_diagnostic
                from app.models.system_diagnostic import SystemDiagnostic

                await record_diagnostic(
                    category=SystemDiagnostic.CATEGORY_ROUTING_LOW_CONF,
                    outcome=SystemDiagnostic.OUTCOME_FAILED,
                    severity="info",
                    workspace_id=workspace_id,
                    error_code="ROUTING_PROTOTYPE_TIE",
                    summary={
                        "tier_used": "clarification_gate",
                        "source": proto_source_label,
                        "confidence": round(best_score, 4),
                        "top2_gap": round(best_score - second_score, 4),
                    },
                    repro_payload={
                        "input": {"query": clean_q[:400], "locked_role": locked_role},
                        "context": {"candidates": [f"{best_key[0]}:{best_key[1]}", f"{k2[0]}:{k2[1]}"]},
                    },
                )
            except Exception as exc:
                _log_router_degraded("prototype_tie_diagnostic", exc)
            return HybridRouteDecision(
                role=locked_role or "coach",
                action="explain",
                panel_intent=None,
                tier_used="clarification_gate",
                confidence=round(best_score, 4),
                needs_clarification=True,
                clarification_options=(
                    _INTENT_HUMAN_LABELS.get(best_key, f"{best_key[0]}:{best_key[1]}"),
                    _INTENT_HUMAN_LABELS.get(k2, f"{k2[0]}:{k2[1]}"),
                ),
                matched_rule_id=None,
                rationale=f"Top-2 {proto_desc} workflow prototypes have near-identical confidence; asking user to clarify.",
                alternatives=tuple(_format_alt(k, sc) for k, sc in ranked[:3]),
                route_mode="clarification",
                cache_hit=False,
            )
        return HybridRouteDecision(
            role=locked_role or best_key[0],
            action=best_key[1],
            panel_intent=best_key[2],
            tier_used=proto_match_tier,
            confidence=round(best_score, 4),
            needs_clarification=False,
            clarification_options=(),
            matched_rule_id=None,
            rationale=f"{proto_desc} prototype classified colloquial intent ({best_key[0]}:{best_key[1]}).",
            alternatives=tuple(_format_alt(k, sc) for k, sc in ranked[1:3]),
            route_mode=proto_match_mode,
            cache_hit=False,
        )

    # Fallback default clean conceptual explanation (`coach:explain`)
    return HybridRouteDecision(
        role=locked_role or "coach",
        action="explain",
        panel_intent=None,
        tier_used=proto_fallback_tier,
        confidence=0.85,
        needs_clarification=False,
        clarification_options=(),
        matched_rule_id="default_concept_explain",
        rationale=f"Direct conceptual or domain question routed to default coach explanation via {proto_desc} fallback.",
        alternatives=tuple(_format_alt(k, sc) for k, sc in ranked[:2] if sc >= 0.20),
        route_mode=proto_fallback_mode,
        cache_hit=False,
    )


def align_decision_with_effective_turn(
    decision: HybridRouteDecision,
    *,
    effective_role: str,
    effective_action: str,
) -> HybridRouteDecision:
    """Ensure persisted `DecisionRecord` reflects post-continuation effective `(role, action)`."""
    if decision.role == effective_role and decision.action == effective_action:
        return decision
    return replace(decision, role=effective_role, action=effective_action)


def format_router_tail_hint(decision: HybridRouteDecision | None) -> str | None:
    """Return a compact, non-blocking prompt-tail intent hint (never gates tools or blocks replies)."""
    if decision is None or decision.needs_clarification or decision.confidence < 0.72:
        return None
    if decision.matched_rule_id == "default_concept_explain" and not decision.panel_intent:
        return None
    panel_part = f", panel_intent={decision.panel_intent}" if decision.panel_intent else ""
    return (
        f"[Non-blocking router hint: role={decision.role}, action={decision.action}"
        f"{panel_part} — all generic session tools remain available.]"
    )


