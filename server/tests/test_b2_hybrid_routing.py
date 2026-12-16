"""Wave 3 B2 / Wave 7 B10 Tests: Shared Intent Contract, Live Flash Tier-2 + Cache, ONNX Offline Fallback & DecisionRecord."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from acceptance.routing_b2_eval import BLIND_CASES, DEFAULT_LIVE_OUTPUT, compute_blind_dataset_sha256
from app.ai.harness import routing as router_mod
from app.ai.harness.routing import (
    SHARED_SPEC_PATH,
    _SEMANTIC_PROTOTYPES,
    FlashIntentClassification,
    HybridRouteDecision,
    RouteDecisionCache,
    clear_route_decision_cache,
    load_shared_intent_spec,
    parse_prompt_shared,
    record_routing_decision,
    route_hybrid_intent,
)
from app.ai.llm.adapter import LLMCallResult
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.api.v1 import study_chat as api
from app.domains.study import chat as worker
from app.models.study_chat import StudyMessage
from app.models.trace import DecisionRecord

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = REPO_ROOT / "server" / "app"
WEB_SHARED_SPEC_PATH = REPO_ROOT / "web" / "src" / "interview" / "chat" / "intent_routing_v1.json"
BENCHMARK_PATH = DEFAULT_LIVE_OUTPUT


def test_b2_frontend_and_backend_shared_intent_spec_byte_parity_and_contracts():
    assert WEB_SHARED_SPEC_PATH.is_file()
    web_bytes = WEB_SHARED_SPEC_PATH.read_bytes().replace(b"\r\n", b"\n")
    srv_bytes = SHARED_SPEC_PATH.read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(web_bytes).hexdigest() == hashlib.sha256(srv_bytes).hexdigest()

    spec, _ = load_shared_intent_spec()
    assert len(spec["contract_cases"]) >= 21
    for case in spec["contract_cases"]:
        parsed = parse_prompt_shared(case["input"])
        assert parsed["role"] == case["expected_role"], f"{case['id']} role mismatch"
        assert parsed["intent"] == case["expected_intent"], f"{case['id']} intent mismatch"
        assert parsed["action"] == case["expected_action"], f"{case['id']} action mismatch"


def test_b10_zero_embed_text_256_in_server_app():
    offenders: list[str] = []
    for py_file in sorted(APP_ROOT.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        if "embed_text_256" in py_file.read_text(encoding="utf-8-sig"):
            offenders.append(str(py_file.relative_to(REPO_ROOT)))
    assert not offenders, f"Forbidden embed_text_256 references found: {offenders}"


def test_b10_route_decision_cache_lru_ttl_and_clear():
    cache = RouteDecisionCache(max_entries=2, ttl_seconds=60.0)
    d1 = HybridRouteDecision(
        role="exam",
        action="explain",
        panel_intent="exam",
        tier_used="flash_llm",
        confidence=0.92,
        needs_clarification=False,
        clarification_options=(),
        matched_rule_id=None,
        rationale="exam intent",
        alternatives=(),
        route_mode="live_llm",
        cache_hit=False,
    )
    d2 = HybridRouteDecision(
        role="resume",
        action="project",
        panel_intent=None,
        tier_used="flash_llm",
        confidence=0.91,
        needs_clarification=False,
        clarification_options=(),
        matched_rule_id=None,
        rationale="project intent",
        alternatives=(),
        route_mode="live_llm",
        cache_hit=False,
    )
    d3 = HybridRouteDecision(
        role="coach",
        action="critique",
        panel_intent=None,
        tier_used="flash_llm",
        confidence=0.88,
        needs_clarification=False,
        clarification_options=(),
        matched_rule_id=None,
        rationale="critique intent",
        alternatives=(),
        route_mode="live_llm",
        cache_hit=False,
    )
    cache.put(("q1", ""), d1)
    cache.put(("q2", ""), d2)
    assert cache.get(("q1", "")) == d1  # promotes q1
    cache.put(("q3", ""), d3)  # evicts LRU q2
    assert cache.get(("q2", "")) is None
    assert cache.get(("q1", "")) == d1
    assert cache.get(("q3", "")) == d3
    assert len(cache) == 2

    cache.clear()
    assert len(cache) == 0
    assert cache.get(("q1", "")) is None

    expired_cache = RouteDecisionCache(max_entries=4, ttl_seconds=0.0)
    expired_cache.put(("q_exp", ""), d1)
    assert expired_cache.get(("q_exp", "")) is None


@pytest.mark.asyncio
async def test_b2_three_tier_router_billing_scope_and_role_override_safety(monkeypatch):
    clear_route_decision_cache()

    # Tier 1: 0ms deterministic rule + CJK/ASCII boundary without spaces
    t1 = await route_hybrid_intent("粘贴一份阿里P6岗位JD帮我对标", selected_role="coach")
    assert t1.tier_used == "deterministic_rule"
    assert t1.route_mode == "deterministic"
    assert t1.cache_hit is False
    assert (t1.role, t1.action, t1.panel_intent, t1.confidence) == ("resume", "jd", "jd", 1.0)

    # Technical tradeoff questions MUST NOT trigger clarification gate (default deterministic fallback when ONNX disabled)
    tech_q = await route_hybrid_intent("写操作时不知道是先更新数据库还是先删缓存？", selected_role="coach")
    assert tech_q.needs_clarification is False
    assert tech_q.route_mode == "deterministic_fallback"
    assert (tech_q.role, tech_q.action, tech_q.panel_intent) == ("coach", "explain", None)

    # Active workflow turn MUST NOT trigger clarification gate even on hesitant phrasing
    wf_q = await route_hybrid_intent(
        "我有点纠结该先组卷考试还是先导入面经",
        selected_role="interviewer",
        workflow_active=True,
    )
    assert wf_q.needs_clarification is False
    assert wf_q.matched_rule_id == "active_workflow"
    assert wf_q.route_mode == "deterministic"

    # Tier 2a: Live Flash structured classifier verifies thinking="disabled", BillingScope & cache hit
    call_count = 0
    captured_kwargs: dict = {}

    async def _fake_complete_structured(self, messages, schema, **kwargs):
        nonlocal call_count
        call_count += 1
        captured_kwargs.update(kwargs)
        return SimpleNamespace(
            ok=True,
            parsed=FlashIntentClassification(
                role="resume",
                action="project",
                panel_intent=None,
                confidence=0.89,
                is_ambiguous=False,
                rationale="User wants to polish project engineering story for interviews.",
            ),
            raw_content="{}",
            usage={"total_tokens": 90},
        )

    monkeypatch.setattr(router_mod.AgentAdapter, "complete_structured", _fake_complete_structured)
    flash_cfg = {
        "provider": "deepseek",
        "model": "deepseek-v4-flash",
        "base_url": "https://api.example.com/v1",
        "api_key": "sk-test",
    }
    t2_flash = await route_hybrid_intent(
        "我写了一个异步任务调度器，想在二面讲出彩一点",
        selected_role="coach",
        workspace_id=42,
        flash_llm_config=flash_cfg,
    )
    assert call_count == 1
    assert t2_flash.tier_used == "flash_llm"
    assert t2_flash.route_mode == "live_llm"
    assert t2_flash.cache_hit is False
    assert (t2_flash.role, t2_flash.action) == ("resume", "project")
    assert captured_kwargs["cfg"].get("thinking") == "disabled"
    assert isinstance(captured_kwargs.get("billing_scope"), BillingScope)
    assert captured_kwargs["billing_scope"].workspace_id == 42
    assert captured_kwargs.get("prompt_bundle") == "study_chat.intent_router"
    assert "total_timeout" not in captured_kwargs or captured_kwargs["total_timeout"] is None

    # Repeat call (with whitespace/case variance) hits RouteDecisionCache without calling LLM again
    t2_cached = await route_hybrid_intent(
        "  我写了一个异步任务调度器，想在二面讲出彩一点  ",
        selected_role="coach",
        workspace_id=42,
        flash_llm_config=flash_cfg,
    )
    assert call_count == 1
    assert t2_cached.tier_used == "flash_llm_cache"
    assert t2_cached.route_mode == "live_llm_cache"
    assert t2_cached.cache_hit is True
    assert (t2_cached.role, t2_cached.action) == ("resume", "project")

    # Clearing cache forces a fresh Tier-2 call
    clear_route_decision_cache()

    # F6 Recovery Quarantine must propagate fail-closed (never swallowed)
    async def _quarantined_structured(self, messages, schema, **kwargs):
        raise BudgetPolicyError("RECOVERY_QUARANTINED", phase="admission")

    monkeypatch.setattr(router_mod.AgentAdapter, "complete_structured", _quarantined_structured)
    with pytest.raises(BudgetPolicyError) as exc_info:
        await route_hybrid_intent(
            "我写了一个异步任务调度器，想在二面讲出彩一点",
            workspace_id=42,
            flash_llm_config=flash_cfg,
        )
    assert exc_info.value.code == "RECOVERY_QUARANTINED"

    # Non-quarantine LLM error honestly falls back to deterministic fallback by default (ONNX disabled)
    async def _failing_structured(self, messages, schema, **kwargs):
        raise RuntimeError("upstream timeout")

    monkeypatch.setattr(router_mod.AgentAdapter, "complete_structured", _failing_structured)
    t2_degraded_default = await route_hybrid_intent(
        "换一种入门新手也能立刻听明白的浅显方式讲一下",
        selected_role="coach",
        flash_llm_config=flash_cfg,
    )
    assert t2_degraded_default.tier_used == "rule_default_fallback"
    assert t2_degraded_default.route_mode == "deterministic_fallback"
    assert t2_degraded_default.cache_hit is False

    # Opt-in local ONNX prototype fallback (`RAG_DISABLE_LOCAL_ONNX=0`, only when fastembed extra is installed)
    import importlib.util
    from app.ai.rag.providers import reset_default_rag_providers

    if importlib.util.find_spec("fastembed") is not None:
        monkeypatch.setenv("RAG_DISABLE_LOCAL_ONNX", "0")
        reset_default_rag_providers()
        try:
            t2_degraded = await route_hybrid_intent(
                "换一种入门新手也能立刻听明白的浅显方式讲一下",
                selected_role="coach",
                flash_llm_config=flash_cfg,
            )
            assert t2_degraded.tier_used == "onnx_prototype_fallback"
            assert t2_degraded.route_mode == "offline_onnx_fallback"
            assert t2_degraded.cache_hit is False
            assert (t2_degraded.role, t2_degraded.action) == ("coach", "simplify")

            # Tier 2b: Offline local ONNX prototype fallback without any LLM config
            t2_proto = await route_hybrid_intent("换一种入门新手也能立刻听明白的浅显方式讲一下", selected_role="coach")
            assert t2_proto.tier_used == "onnx_prototype_fallback"
            assert t2_proto.route_mode == "offline_onnx_fallback"
            assert t2_proto.cache_hit is False
            assert (t2_proto.role, t2_proto.action) == ("coach", "simplify")
        finally:
            monkeypatch.delenv("RAG_DISABLE_LOCAL_ONNX", raising=False)
            reset_default_rag_providers()

    # Tier 3: Pronoun-only underspecified utterance triggers Clarification Gate
    t3 = await route_hybrid_intent("帮我弄一下刚才那个。")
    assert t3.tier_used == "clarification_gate"
    assert t3.route_mode == "clarification"
    assert t3.needs_clarification is True
    assert len(t3.clarification_options) >= 2


@pytest.mark.asyncio
async def test_b2_study_chat_production_flash_wiring_read_only_load_and_observatory_schema(
    monkeypatch, db_session, test_workspace, request
):
    clear_route_decision_cache()
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    import app.db as app_db

    monkeypatch.setattr(app_db, "SessionLocal", factory)

    flash_calls: list[dict] = []
    captured_sys: list[str] = []

    async def _fake_get_llm_config():
        return {
            "provider": "deepseek",
            "model": "deepseek-v4-flash",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-live-wire-test",
        }

    monkeypatch.setattr(worker, "get_llm_config", _fake_get_llm_config)

    class ProductionWiredAdapter:
        active = True

        async def _effective(self):
            return await _fake_get_llm_config()

        async def _effective_for_workspace(self, workspace_id: int):
            return await _fake_get_llm_config()

        async def complete_structured(self, messages, schema, **kwargs):
            flash_calls.append(kwargs)
            return SimpleNamespace(
                ok=True,
                parsed=FlashIntentClassification(
                    role="resume",
                    action="project",
                    panel_intent=None,
                    confidence=0.91,
                    is_ambiguous=False,
                    rationale="Colloquial request to package scheduler work for round-2 interview.",
                ),
                raw_content="{}",
                usage={"total_tokens": 64},
            )

        async def complete(self, messages, *, on_content=None, **kwargs):
            sys_txt = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
            all_txt = "\n".join(str(m.get("content", "")) for m in messages)
            captured_sys.append((sys_txt, all_txt))
            reply_txt = "我们可以按 STAR 结构提炼异步调度器的租约围栏与幂等重放贡献。"
            if on_content:
                await on_content(reply_txt)
            return LLMCallResult(ok=True, content=reply_txt, finish_reason="stop", usage={"total_tokens": 120})

    monkeypatch.setattr(worker, "AgentAdapter", ProductionWiredAdapter)
    monkeypatch.setattr(router_mod, "AgentAdapter", ProductionWiredAdapter)
    # Activate remote semantic prototype gray-zone gating (works in cloud baseline without local ONNX)
    from app.ai.harness.routing import router as router_impl
    from app.ai.rag.providers import reset_default_rag_providers

    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-sf-grayzone-test")
    reset_default_rag_providers()

    async def _gray_zone_proto(_q: str):
        return [(("resume", "project", None), 0.64)]

    monkeypatch.setattr(router_impl, "_score_semantic_prototypes_async", _gray_zone_proto)
    request.addfinalizer(lambda: (monkeypatch.undo(), reset_default_rag_providers()))

    sid = (await api.create(api.StartSession(topic="混合路由全链路测试"), db_session, test_workspace))["id"]
    sent = await api.send(
        sid,
        api.NewMessage(
            request_id="b2-flash-wire-1",
            content="我写了一个异步任务调度引擎，想在二面讲出彩一点",
            agent_role="coach",
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    mid = sent["assistant_message_id"]

    # Verify `_load_turn` is 100% read-only (does NOT insert DecisionRecord or commit)
    probe_coach: dict = {}
    probe_trace: dict = {"calls": [], "latency": {}}
    loaded = await worker._load_turn(db_session, mid, 1, probe_coach, probe_trace)
    assert loaded is not None
    pre_rec = await db_session.scalar(
        select(DecisionRecord).where(DecisionRecord.short_code == f"RT-{mid}-1")
    )
    assert pre_rec is None

    # Full `generate_reply` executes Tier 2a Flash classifier with BillingScope + isolated DecisionRecord
    await worker.generate_reply(mid, 1)

    assert len(flash_calls) == 1
    assert flash_calls[0]["cfg"].get("thinking") == "disabled"
    assert isinstance(flash_calls[0].get("billing_scope"), BillingScope)
    assert flash_calls[0]["billing_scope"].workspace_id == test_workspace.id

    msg = await db_session.scalar(
        select(StudyMessage).where(StudyMessage.id == mid).execution_options(populate_existing=True)
    )
    assert msg is not None and msg.status == "completed"
    trace = (msg.coach or {}).get("trace") or {}
    hr_trace = trace.get("hybrid_router")
    assert hr_trace is not None
    assert hr_trace["tier_used"] == "flash_llm"
    assert hr_trace["role"] == "resume"
    assert hr_trace["action"] == "project"
    assert trace.get("agent_role") == "resume"
    assert captured_sys and "Behave as a resume adviser" in captured_sys[-1][1]

    rec = await db_session.scalar(
        select(DecisionRecord).where(DecisionRecord.id == hr_trace["decision_record_id"])
    )
    assert rec is not None and rec.workspace_id == test_workspace.id
    assert rec.chosen == "resume:project"
    # Verify Observatory.tsx schema compatibility + persisted route_mode & cache_hit
    assert isinstance(rec.evidence_refs, list) and len(rec.evidence_refs) >= 5
    assert all(isinstance(item, str) for item in rec.evidence_refs)
    assert "route_mode:live_llm" in rec.evidence_refs
    assert "cache_hit:false" in rec.evidence_refs
    assert isinstance(rec.alternatives, list)
    assert all(isinstance(a, dict) and "text" in a and "why" in a for a in rec.alternatives)

    # Verify cache_hit=true persists cleanly in DecisionRecord
    cached_dec = HybridRouteDecision(
        role="resume",
        action="project",
        panel_intent=None,
        tier_used="flash_llm_cache",
        confidence=0.91,
        needs_clarification=False,
        clarification_options=(),
        matched_rule_id=None,
        rationale="Cached routing decision.",
        alternatives=(),
        route_mode="live_llm_cache",
        cache_hit=True,
    )
    rec_id2 = await record_routing_decision(
        db_session,
        workspace_id=test_workspace.id,
        message_id=mid,
        attempt=2,
        question="我写了一个异步任务调度引擎，想在二面讲出彩一点",
        decision=cached_dec,
    )
    assert rec_id2 is not None
    rec2 = await db_session.scalar(select(DecisionRecord).where(DecisionRecord.id == rec_id2))
    assert rec2 is not None
    assert "route_mode:live_llm_cache" in rec2.evidence_refs
    assert "cache_hit:true" in rec2.evidence_refs


def test_b10_live_routing_benchmark_zero_leakage_and_receipt_integrity():
    spec, shared_sha = load_shared_intent_spec()
    contract_texts = {c["input"].strip().lower() for c in spec["contract_cases"]}
    proto_texts = {
        p.strip().lower()
        for _r, _a, _pi, phrases in _SEMANTIC_PROTOTYPES
        for p in phrases
    }

    assert len(BLIND_CASES) >= 104
    seen_ids: set[str] = set()
    seen_texts: set[str] = set()
    for case in BLIND_CASES:
        assert case["id"] not in seen_ids, f"Duplicate case id: {case['id']}"
        seen_ids.add(case["id"])
        norm = case["text"].strip().lower()
        assert norm not in seen_texts, f"Duplicate blind text: {case['id']}"
        seen_texts.add(norm)
        assert norm not in contract_texts, f"Leakage: {case['id']} duplicates contract_cases"
        assert norm not in proto_texts, f"Leakage: {case['id']} duplicates _SEMANTIC_PROTOTYPES"

    assert BENCHMARK_PATH.is_file(), f"Missing live B10 benchmark receipt: {BENCHMARK_PATH}"
    frozen = json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))

    assert frozen["live_real_llm"] is True
    assert frozen["mode"] == "live"
    assert frozen["case_count"] == len(BLIND_CASES)
    assert frozen["case_count"] >= 100
    assert frozen["shared_spec_sha256"] == shared_sha
    assert frozen["dataset_sha256"] == compute_blind_dataset_sha256()
    assert frozen["tier_breakdown"]["flash_llm"] > 0
    assert frozen["llm"]["thinking"] == "disabled"

    ov = frozen["overall_metrics"]
    lt = frozen["colloquial_long_tail_metrics"]
    assert ov["hybrid_3tier"]["macro_f1"] >= 0.90
    assert ov["macro_f1_gain"] >= 0.35
    assert lt["macro_f1_gain"] >= 0.50
    assert frozen["clarification_gate_recall"] >= 0.85

    cache_pass = frozen["latency_ms"]["tier2_flash_llm_cache_repeat_pass"]
    assert cache_pass["tested_count"] == frozen["tier_breakdown"]["flash_llm"]
    assert cache_pass["cache_hits"] == cache_pass["tested_count"]
    assert cache_pass["p95"] < 5.0
    assert isinstance(frozen["error_cases"], list)
    assert len(frozen["error_cases"]) == frozen["error_count"]


def test_b10_public_receipt_is_minimal_and_scores_are_reproducible():
    from collections import Counter

    from acceptance.routing_b2_eval import _compute_classification_metrics, _legacy_route, public_live_receipt

    receipt = json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))
    rows = receipt["cases"]
    assert [row["id"] for row in rows] == [case["id"] for case in BLIND_CASES]
    assert all(set(row) == {"id", "hybrid_pred", "tier_used"} for row in rows)
    assert Counter(row["tier_used"] for row in rows) == receipt["tier_breakdown"]
    assert receipt["llm"]["http_network_calls"] >= receipt["tier_breakdown"]["flash_llm"] > 0
    assert receipt["llm"]["repeat_pass_http_calls"] == 0
    pairs = list(zip(BLIND_CASES, rows, strict=True))
    errors = [c["id"] for c, r in pairs if r["hybrid_pred"] != c["gold"]]
    assert receipt["error_cases"] == errors
    ambiguous = [r for c, r in pairs if c["stratum"] == "ambiguous_clarify"]
    recall = sum(r["hybrid_pred"] == "CLARIFY" for r in ambiguous) / len(ambiguous)
    assert receipt["clarification_gate_recall"] == round(recall, 4)

    for scope, subset in (
        ("overall_metrics", pairs),
        ("colloquial_long_tail_metrics", [(c, r) for c, r in pairs if c["stratum"] == "colloquial_long_tail"]),
    ):
        golds = [c["gold"] for c, _ in subset]
        legacy = _compute_classification_metrics(golds, [_legacy_route(c["text"]) for c, _ in subset])
        hybrid = _compute_classification_metrics(golds, [r["hybrid_pred"] for _, r in subset])
        assert receipt[scope] == {
            "legacy_regex": {key: legacy[key] for key in ("accuracy", "macro_f1")},
            "hybrid_3tier": {key: hybrid[key] for key in ("accuracy", "macro_f1")},
            "macro_f1_gain": round(hybrid["macro_f1"] - legacy["macro_f1"], 4),
        }

    # Protect the export against additional raw fields, including nested error details.
    raw = {
        **receipt, "arms": {"text": "omit"}, "llm": {**receipt["llm"], "headers": "omit"},
        "cases": [dict(row, text="omit", rationale="omit") for row in rows],
        "error_cases": [{"id": case_id, "text": "omit"} for case_id in errors],
    }
    assert public_live_receipt(raw) == receipt
    with pytest.raises(ValueError, match="live Flash"):
        public_live_receipt({**raw, "mode": "offline", "live_real_llm": False})
    with pytest.raises(ValueError, match="disabled thinking"):
        public_live_receipt({**raw, "llm": {**raw["llm"], "thinking": "unverified"}})
