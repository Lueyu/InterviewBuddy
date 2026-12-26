"""Slice 1C regression tests: lock-free billing ledger, reconciled spend fuse,
429/5xx backoff retries, reasoning-model temperature exemptions, per-session prompt
KV-Cache pinning, and explicit embedding-model-mismatch disclosure.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.llm import billing
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope, ledger as billing_ledger
from app.ai.llm.dialect import resolve_dialect
from app.ai.llm.prompts.registry import resolve_effective_prompt
from app.ai.rag import knowledge_v2
from app.ai.rag.bm25_and_hnsw import detect_embedding_model_mismatch
from app.ai.rag.knowledge_indexer import scope_key_for_workspace
from app.ai.rsi.overrides import (
    ActiveTier1Experiment,
    invalidate_experiment_prompt_pins,
    invalidate_override_cache,
    invalidate_session_prompt_pins,
    set_cached_experiments,
)
from app.models import AppSetting, PrivateModelCall, SearchChunk, SearchTermDf, SearchWorkspaceStats
from app.platform.runtime.spend_fuse import (
    CHINA_TZ,
    SPEND_FUSE_SETTING_KEY,
    SpendFuseTrippedError,
    get_spend_fuse_status,
    require_spend_fuse_clear,
)
from model_transport_fixtures import install_model_transport

_SYNTH_CFG = {
    "provider": "openai",
    "base_url": "https://slice1c-llm.invalid/v1",
    "model": "gpt-4o",
    "api_key": "sk-slice1c-synthetic",
}


def test_billing_ledger_no_longer_holds_global_advisory_lock() -> None:
    src = inspect.getsource(billing_ledger)
    assert "pg_advisory_xact_lock" not in src


@pytest.mark.asyncio
async def test_billing_ledger_concurrent_reserves_and_idempotent_settle_without_global_lock(
    db_session, test_workspace, monkeypatch
) -> None:
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(billing, "SessionLocal", factory)
    scopes = [BillingScope(test_workspace.id, f"slice1c:concurrent:{i}") for i in range(6)]
    call_ids = await asyncio.gather(
        *(billing.reserve(sc, _SYNTH_CFG, prompt_messages("s", "u"), 128) for sc in scopes)
    )
    assert len(set(call_ids)) == 6
    # Concurrent settlement on the same call_id remains strictly atomic via row-level FOR UPDATE.
    charges = await asyncio.gather(
        *(billing.settle(call_ids[0], {"prompt_tokens": 100, "completion_tokens": 25}) for _ in range(4))
    )
    assert {c.state for c in charges} == {"SETTLED"}
    async with factory() as verify:
        row = await verify.get(PrivateModelCall, call_ids[0])
        assert row is not None and row.prompt_tokens == 100 and row.completion_tokens == 25


@pytest.mark.asyncio
async def test_spend_fuse_reconciled_zero_billing_default_vs_explicit_limit_and_kill_switch(
    db_session, test_workspace, monkeypatch
) -> None:
    today = datetime.now(CHINA_TZ).date()
    monkeypatch.delenv("SPEND_FUSE_DAILY_LIMIT_CNY", raising=False)
    await db_session.execute(delete(PrivateModelCall).where(PrivateModelCall.day == today))
    await db_session.execute(delete(AppSetting).where(AppSetting.key == SPEND_FUSE_SETTING_KEY))
    await db_session.commit()

    try:
        # 1. Default zero-billing: untripped, daily_limit_cny=None
        st_default = await get_spend_fuse_status(db_session)
        assert st_default.tripped is False
        assert st_default.daily_limit_cny is None

        # 2. Seed ¥12.50 today -> explicit limit ¥10.0 trips; explicit limit ¥40.0 stays clear
        db_session.add(
            PrivateModelCall(
                id=str(uuid4()),
                workspace_id=test_workspace.id,
                operation="slice1c:spend",
                day=today,
                provider="deepseek",
                endpoint="https://api.deepseek.com/v1",
                model="deepseek-chat",
                input_price_nano_per_million=0,
                output_price_nano_per_million=0,
                daily_limit_nano_cny=0,
                input_ceiling=100,
                max_tokens=100,
                reserved_nano_cny=0,
                charged_nano_cny=12_500_000_000,
                state="SETTLED",
                is_eval=False,
            )
        )
        await db_session.commit()

        st_under = await get_spend_fuse_status(db_session, daily_limit_cny=40.0)
        assert st_under.tripped is False
        assert st_under.spent_cny == pytest.approx(12.5)
        assert st_under.daily_limit_cny == 40.0

        monkeypatch.setenv("SPEND_FUSE_DAILY_LIMIT_CNY", "10")
        st_over = await get_spend_fuse_status(db_session)
        assert st_over.tripped is True
        assert st_over.reason == "daily_limit_reached"
        assert "rag_bm25_only" in st_over.degraded_features
        with pytest.raises(SpendFuseTrippedError):
            await require_spend_fuse_clear(db_session, operation="web_search")

        # 3. Fail-closed when explicit limit is active and ledger DB is unreadable
        broken_db = SimpleNamespace(get=AsyncMock(return_value=None), scalar=AsyncMock(side_effect=SQLAlchemyError()))
        st_broken = await get_spend_fuse_status(broken_db)
        assert st_broken.tripped is True
        assert st_broken.reason == "billing_ledger_unavailable"

        # 4. Operator manual kill-switch via AppSetting("spend_fuse") trips even without env limit
        monkeypatch.delenv("SPEND_FUSE_DAILY_LIMIT_CNY", raising=False)
        db_session.add(
            AppSetting(
                key=SPEND_FUSE_SETTING_KEY,
                value={"tripped": True, "reason": "emergency_brake"},
            )
        )
        await db_session.commit()
        st_manual = await get_spend_fuse_status(db_session)
        assert st_manual.tripped is True
        assert st_manual.reason == "emergency_brake"
    finally:
        await db_session.execute(delete(PrivateModelCall).where(PrivateModelCall.day == today))
        await db_session.execute(delete(AppSetting).where(AppSetting.key == SPEND_FUSE_SETTING_KEY))
        await db_session.commit()


@pytest.mark.parametrize(
    ("provider", "model", "thinking", "expect_omitted"),
    [
        ("openai", "o1-preview", None, True),
        ("openai", "o3-mini", None, True),
        ("openai", "o4-mini", None, True),
        ("openai", "gpt-5", None, True),
        ("openai", "gpt-5-mini", None, True),
        ("deepseek", "deepseek-reasoner", None, True),
        ("deepseek", "deepseek-r1", None, True),
        ("custom", "moonshot/kimi-k2.5", None, True),
        ("anthropic", "claude-sonnet-4-5", "enabled", True),
        ("anthropic", "claude-sonnet-4-5", "disabled", False),
        ("openai", "gpt-4o", None, False),
        ("deepseek", "deepseek-chat", None, False),
    ],
)
def test_reasoning_model_temperature_exemptions(
    provider: str, model: str, thinking: str | None, expect_omitted: bool
) -> None:
    dialect = resolve_dialect(provider, model)
    payload: dict = {"model": model, "messages": [{"role": "user", "content": "hi"}], "temperature": 0.2}
    cfg: dict = {"provider": provider, "model": model}
    if thinking is not None:
        cfg["thinking"] = thinking
    dialect.apply_request_options(
        payload,
        cfg=cfg,
        stream=False,
        json_mode=False,
        response_format=None,
        tools=None,
        tool_choice=None,
        reasoning_effort=None,
    )
    assert ("temperature" not in payload) is expect_omitted


@pytest.mark.asyncio
async def test_adapter_retries_transient_429_and_503_with_backoff_and_respects_long_retry_after(
    monkeypatch, mock_private_billing
) -> None:
    from app.ai.llm.adapter import transport as transport_mod

    slept: list[float] = []

    async def _fast_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(transport_mod.asyncio, "sleep", _fast_sleep)

    # 1. Transient 429 -> 503 -> 200 succeeds after 2 retries
    attempts = 0

    def _flaky_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"retry-after": "1"}, json={"error": "rate"})
        if attempts == 2:
            return httpx.Response(503, json={"error": "overloaded"})
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": "recovered"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(_flaky_handler))
    res = await AgentAdapter().complete(prompt_messages("s", "u"), cfg=_SYNTH_CFG)
    assert res.ok is True
    assert res.content == "recovered"
    assert attempts == 3
    assert len(slept) == 2
    assert slept[0] == pytest.approx(1.0)
    assert res.meta["retries"] == 2
    assert res.meta["retry_reasons"] == ["http_429", "http_503"]

    # 2. Long Retry-After (>8s) fails fast without sleeping; max_retries=0 never retries; 400 never retries
    slept.clear()
    long_calls = 0

    def _long_ra(_req: httpx.Request) -> httpx.Response:
        nonlocal long_calls
        long_calls += 1
        return httpx.Response(429, headers={"retry-after": "30"}, json={"error": "quota"})

    install_model_transport(monkeypatch, httpx.MockTransport(_long_ra))
    res_long = await AgentAdapter().complete(prompt_messages("s", "u"), cfg=_SYNTH_CFG)
    assert res_long.ok is False and long_calls == 1 and slept == []

    no_retry_calls = 0

    def _always_503(_req: httpx.Request) -> httpx.Response:
        nonlocal no_retry_calls
        no_retry_calls += 1
        return httpx.Response(503, json={"error": "down"})

    install_model_transport(monkeypatch, httpx.MockTransport(_always_503))
    res_zero = await AgentAdapter().complete(prompt_messages("s", "u"), cfg=_SYNTH_CFG, max_retries=0)
    assert res_zero.ok is False and no_retry_calls == 1 and slept == []


def test_resolve_effective_prompt_pins_override_per_session_for_kv_cache() -> None:
    invalidate_override_cache()
    invalidate_session_prompt_pins()
    try:
        exp_v1 = ActiveTier1Experiment(
            id=901,
            slug="prompt-v1",
            target_domain="prompt",
            status="full_100",
            traffic_pct=100,
            override_payload={"prompts": {"study_chat_system": "CANARY_PROMPT_V1"}},
        )
        set_cached_experiments([exp_v1])

        # Session A starts under V1 -> pinned to CANARY_PROMPT_V1
        turn1_a = resolve_effective_prompt("study_chat_system", "BASE_DEFAULT", workspace_id=7, session_key="sess-A")
        assert turn1_a == "CANARY_PROMPT_V1"

        # Mid-session RSI cache refreshes to V2 (or rolls back) -> Session A MUST keep V1 for KV-Cache!
        exp_v2 = ActiveTier1Experiment(
            id=902,
            slug="prompt-v2",
            target_domain="prompt",
            status="full_100",
            traffic_pct=100,
            override_payload={"prompts": {"study_chat_system": "CANARY_PROMPT_V2"}},
        )
        set_cached_experiments([exp_v2])

        turn2_a = resolve_effective_prompt("study_chat_system", "BASE_DEFAULT", workspace_id=7, session_key="sess-A")
        assert turn2_a == "CANARY_PROMPT_V1"

        # Brand-new Session B picks up V2 immediately.
        turn1_b = resolve_effective_prompt("study_chat_system", "BASE_DEFAULT", workspace_id=7, session_key="sess-B")
        assert turn1_b == "CANARY_PROMPT_V2"

        # Session C started with NO experiment (control) stays on control even if V2 activates mid-session.
        set_cached_experiments([])
        turn1_c = resolve_effective_prompt("study_chat_system", "BASE_DEFAULT", workspace_id=7, session_key="sess-C")
        assert turn1_c == "BASE_DEFAULT"
        set_cached_experiments([exp_v2])
        turn2_c = resolve_effective_prompt("study_chat_system", "BASE_DEFAULT", workspace_id=7, session_key="sess-C")
        assert turn2_c == "BASE_DEFAULT"
    finally:
        invalidate_override_cache()
        invalidate_session_prompt_pins()


@pytest.mark.asyncio
async def test_embedding_model_switch_discloses_dense_mismatch_instead_of_silent_empty(
    db_session, test_workspace, monkeypatch
) -> None:
    scope_key = scope_key_for_workspace(test_workspace.id)
    chunk = SearchChunk(
        workspace_id=test_workspace.id,
        source_kind="knowledge_doc",
        source_id="doc-101",
        chunk_index=0,
        content_sha256="a" * 64,
        title="HNSW Indexing Guide",
        chunk_text="HNSW iterative_scan solves filtered recall drop in pgvector 0.8.",
        segmented_tokens="hnsw iterative_scan filtered recall pgvector",
        doc_len=5,
        token_freq={"hnsw": 1, "iterative_scan": 1, "filtered": 1, "recall": 1, "pgvector": 1},
        embedding_model="BAAI/bge-m3",
        embedding_json=[0.1, 0.2, 0.3, 0.4],
    )
    db_session.add(chunk)
    db_session.add(SearchWorkspaceStats(scope_key=scope_key, chunk_count=1, total_doc_len=5))
    for term in ("hnsw", "iterative_scan", "filtered", "recall", "pgvector"):
        db_session.add(SearchTermDf(scope_key=scope_key, term=term, doc_freq=1))
    await db_session.commit()

    mismatched = await detect_embedding_model_mismatch(
        db_session,
        workspace_id=test_workspace.id,
        include_public=False,
        active_embedding_model="Qwen/Qwen3-Embedding-4B",
    )
    assert mismatched == ["BAAI/bge-m3"]

    class _FakeNewEmbedder:
        model_id = "Qwen/Qwen3-Embedding-4B"
        dim = 4

        async def embed_query(self, _text: str) -> list[float]:
            return [0.1, 0.2, 0.3, 0.4]

    class _FakeReranker:
        model_id = "fake-rerank"

        async def rerank(self, _query: str, texts: list[str]) -> list[float]:
            return [0.9 for _ in texts]

    monkeypatch.setattr(knowledge_v2, "get_embedding_provider", lambda: _FakeNewEmbedder())
    monkeypatch.setattr(knowledge_v2, "get_optional_embedding_provider", lambda: _FakeNewEmbedder())
    monkeypatch.setattr(knowledge_v2, "get_rerank_provider", lambda: _FakeReranker())

    out = await knowledge_v2.retrieve_knowledge_v2(
        db_session,
        workspace_id=test_workspace.id,
        query="HNSW iterative_scan",
        mode="hybrid",
        include_public=False,
        include_debug=True,
        bypass_cache=True,
    )
    assert out["degraded"] is True
    assert out["embedding_model_mismatch"] is True
    assert out["reindex_required"] is True
    assert out["indexed_embedding_models"] == ["BAAI/bge-m3"]
    assert len(out["results"]) == 1  # BM25 fallback still serves results while disclosing mismatch
    diag = out["diagnostics"]
    assert diag["degraded_dense"] is True
    assert diag["embedding_model_mismatch"] is True
    assert diag["stage_counts"]["dense_candidates"] == 0
    assert any("embedding_model_mismatch" in r for r in diag["degraded_reasons"])


@pytest.mark.asyncio
async def test_spend_fuse_explicit_none_not_overridden_on_db_error_and_bool_limit_fails_closed(
    db_session, monkeypatch
) -> None:
    monkeypatch.setenv("SPEND_FUSE_DAILY_LIMIT_CNY", "40")

    class _BrokenSession:
        async def get(self, *_args, **_kwargs):
            raise SQLAlchemyError("db unavailable")

    # Explicit daily_limit_cny=None must stay untripped even if env limit exists and DB errors
    st_none = await get_spend_fuse_status(_BrokenSession(), daily_limit_cny=None)
    assert st_none.tripped is False
    assert st_none.daily_limit_cny is None

    # Boolean daily_limit_cny in AppSetting must fail closed as 0.0 (not float(True)==1.0)
    monkeypatch.delenv("SPEND_FUSE_DAILY_LIMIT_CNY", raising=False)
    await db_session.execute(delete(AppSetting).where(AppSetting.key == SPEND_FUSE_SETTING_KEY))
    db_session.add(AppSetting(key=SPEND_FUSE_SETTING_KEY, value={"daily_limit_cny": True}))
    await db_session.commit()
    try:
        st_bool = await get_spend_fuse_status(db_session)
        assert st_bool.tripped is True
        assert st_bool.daily_limit_cny == 0.0
    finally:
        await db_session.execute(delete(AppSetting).where(AppSetting.key == SPEND_FUSE_SETTING_KEY))
        await db_session.commit()


@pytest.mark.asyncio
async def test_transport_retry_deducts_remaining_timeout_and_clears_stale_call_meta(monkeypatch) -> None:
    from app.ai.llm.adapter import transport as adapter_transport

    assert adapter_transport._compute_retry_delay(0, retry_after=float("nan"), remaining_timeout=30.0) is None
    assert adapter_transport._compute_retry_delay(0, retry_after=True, remaining_timeout=30.0) is None

    seen_timeouts: list[float] = []
    fake_clock = [100.0]

    monkeypatch.setattr(adapter_transport.time, "perf_counter", lambda: fake_clock[0])

    async def _fake_sleep(sec: float) -> None:
        fake_clock[0] += sec

    monkeypatch.setattr(adapter_transport.asyncio, "sleep", _fake_sleep)

    async def _fake_attempt(**kwargs):
        seen_timeouts.append(float(kwargs["timeout"]))
        cm = kwargs["call_meta"]
        if len(seen_timeouts) == 1:
            fake_clock[0] += 18.0
            cm["status"] = 429
            cm["response_headers_ms"] = 18000
            cm["content_type"] = "application/json"
            return {
                "ok": False,
                "error_info": {"kind": "http", "status": 429, "retry_after": 1},
                "content": "",
            }
        return {"ok": False, "error_info": {"kind": "timeout"}, "content": ""}

    monkeypatch.setattr(adapter_transport, "_execute_transport_attempt", _fake_attempt)
    call_meta: dict = {"transport_events": []}
    out = await adapter_transport.execute_transport_call(
        cfg=_SYNTH_CFG,
        headers={},
        payload={},
        tools=None,
        stream=False,
        timeout=30.0,
        total_timeout=None,
        first_content_timeout=None,
        on_content=None,
        on_reasoning=None,
        call_meta=call_meta,
        t0=100.0,
        record_transport_event=None,
        record_response_headers=None,
        max_retries=1,
    )
    assert out["ok"] is False and out["retries"] == 1
    assert len(seen_timeouts) == 2
    assert seen_timeouts[0] == 30.0
    assert seen_timeouts[1] <= 11.5  # 30 - 18s attempt1 - 1s sleep = 11s
    assert "status" not in call_meta
    assert "response_headers_ms" not in call_meta
    assert "content_type" not in call_meta


def test_invalidate_experiment_prompt_pins_unpins_rolled_back_experiment_only() -> None:
    invalidate_override_cache(clear_session_pins=True)
    try:
        exp_a = ActiveTier1Experiment(
            id=911,
            slug="bad-canary",
            target_domain="prompt",
            status="full_100",
            traffic_pct=100,
            override_payload={"prompts": {"study_chat_system": "BAD_CANARY"}},
        )
        exp_b = ActiveTier1Experiment(
            id=912,
            slug="good-canary",
            target_domain="prompt",
            status="full_100",
            traffic_pct=100,
            override_payload={"prompts": {"study_chat_system": "GOOD_CANARY"}},
        )
        set_cached_experiments([exp_a])
        assert resolve_effective_prompt("study_chat_system", "BASE", workspace_id=1, session_key="s-a") == "BAD_CANARY"

        set_cached_experiments([exp_b])
        assert resolve_effective_prompt("study_chat_system", "BASE", workspace_id=1, session_key="s-b") == "GOOD_CANARY"

        # Rolling back exp 911 unpins s-a immediately while preserving s-b's KV-Cache pin!
        set_cached_experiments([])
        removed = invalidate_experiment_prompt_pins(911)
        assert removed == 1
        assert resolve_effective_prompt("study_chat_system", "BASE", workspace_id=1, session_key="s-a") == "BASE"
        assert resolve_effective_prompt("study_chat_system", "BASE", workspace_id=1, session_key="s-b") == "GOOD_CANARY"
    finally:
        invalidate_override_cache(clear_session_pins=True)


def test_dialect_reasoning_tag_and_gpt5_dot_variants() -> None:
    d_or = resolve_dialect("openrouter", "deepseek/deepseek-r1:free")
    p_r1: dict = {"model": "deepseek/deepseek-r1:free", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.3}
    d_or.apply_request_options(
        p_r1,
        cfg={"provider": "openrouter", "model": "deepseek/deepseek-r1:free"},
        stream=False,
        json_mode=False,
        response_format=None,
        tools=None,
        tool_choice=None,
        reasoning_effort=None,
    )
    assert "temperature" not in p_r1

    d_oa = resolve_dialect("openai", "gpt-5.1")
    p_g51: dict = {"model": "gpt-5.1", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.3}
    d_oa.apply_request_options(
        p_g51,
        cfg={"provider": "openai", "model": "gpt-5.1"},
        stream=False,
        json_mode=False,
        response_format=None,
        tools=None,
        tool_choice=None,
        reasoning_effort=None,
    )
    assert "temperature" not in p_g51

    p_g51_none: dict = {
        "model": "gpt-5.1",
        "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0.3,
        "reasoning_effort": "none",
    }
    d_oa.apply_request_options(
        p_g51_none,
        cfg={"provider": "openai", "model": "gpt-5.1"},
        stream=False,
        json_mode=False,
        response_format=None,
        tools=None,
        tool_choice=None,
        reasoning_effort=None,
    )
    assert p_g51_none.get("temperature") == 0.3
