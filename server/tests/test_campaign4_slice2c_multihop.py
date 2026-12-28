"""Campaign 4 (Slice 2C + S3) Tests: Zero-ORM Recall Gate, RRF@40/k=20 Shortlist, Score-Aware Diversity & Gated Multi-Hop."""
from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.ai.harness.context.auto_recall import build_turn_auto_recall
from app.ai.llm.billing import BillingScope
from app.ai.memory.long_term.multihop import decompose_multihop_query, rank_memories_with_multihop
from app.ai.memory.long_term.ranking import rank_memories_hybrid
from app.ai.memory.recall_gate import (
    MEMORY_DIVERSITY_MIN_RATIO,
    MEMORY_MAX_PER_SESSION,
    MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
    MEMORY_RECALL_MIN_SCORE,
    MEMORY_RECALL_SECONDARY_MIN_SCORE,
    MEMORY_RERANK_POOL_LIMIT,
    MEMORY_SHORTLIST_RRF_K,
    clean_lexical_coverage,
    rrf_shortlist_indices,
    select_recalled_memories,
)
from app.ai.rag.providers import using_rag_providers
from app.models import MemoryItem


class _DictPort:
    def __init__(self, memories: list[dict[str, Any]]) -> None:
        self._mems = memories

    async def load_active_memories(self, workspace_id: int, *, query: str = "", limit: int = 80) -> list[dict[str, Any]]:
        del workspace_id, query
        return list(self._mems[:limit])

    async def load_mid_session_memory_updates(
        self, workspace_id: int, *, since: datetime, limit: int = 32
    ) -> list[dict[str, Any]]:
        del workspace_id, since
        return list(self._mems[:limit])

    async def expand_one_hop_links(self, workspace_id: int, memory_ids: list[int], *, limit: int = 4) -> list[dict[str, Any]]:
        del workspace_id, memory_ids, limit
        return []

    async def load_recent_exam_misses(self, workspace_id: int, *, since: datetime, limit: int = 3) -> list[dict[str, Any]]:
        del workspace_id, since, limit
        return []


def test_recall_gate_module_has_zero_orm_and_sqlalchemy_imports() -> None:
    path = Path(__file__).resolve().parents[1] / "app" / "ai" / "memory" / "recall_gate.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    forbidden = ("sqlalchemy", "app.models", "app.db", "app.domains", "app.api", "app.entrypoints")
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlalchemy" or alias.name.startswith(forbidden):
                    violations.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "sqlalchemy" or node.module.startswith(forbidden):
                violations.append(node.module)
    assert violations == [], f"Forbidden imports in recall_gate.py: {violations}"


def test_recall_gate_and_auto_recall_have_zero_transitive_orm_or_rag_imports() -> None:
    """Clean subprocess check ensuring recall_gate loads 0 SQLAlchemy/ORM/RAG/jieba and auto_recall loads 0 ORM/RAG/jieba."""
    server_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(server_root)
    code_gate = (
        "import sys; "
        "import app.ai.memory.recall_gate; "
        "bad = sorted(m for m in sys.modules if m == 'sqlalchemy' or m.startswith(('sqlalchemy.', 'app.models', 'app.db', 'app.ai.rag', 'jieba'))); "
        "assert not bad, f'recall_gate loaded forbidden modules: {bad[:15]} (total={len(bad)})'"
    )
    proc_gate = subprocess.run([sys.executable, "-c", code_gate], env=env, capture_output=True, text=True, timeout=15)
    assert proc_gate.returncode == 0, proc_gate.stderr or proc_gate.stdout

    code_auto = (
        "import sys; "
        "import app.ai.harness.context.auto_recall; "
        "bad = sorted(m for m in sys.modules if m.startswith(('app.models', 'app.db', 'app.ai.rag', 'jieba'))); "
        "assert not bad, f'auto_recall loaded ORM/RAG/jieba modules: {bad[:15]} (total={len(bad)})'"
    )
    proc_auto = subprocess.run([sys.executable, "-c", code_auto], env=env, capture_output=True, text=True, timeout=15)
    assert proc_auto.returncode == 0, proc_auto.stderr or proc_auto.stdout


def test_clean_lexical_coverage_blocks_short_english_stopword_substring_traps() -> None:
    # Distractor contains 'in', 'on', 'at', 'may' inside unrelated words ("thinking", "month", "Saturday").
    distractor = "Thinking about going out next month on Saturday with friends."
    relevant = "My hiking trip in Yosemite lasted 6 hours."
    q = "How many hours did my hiking trip in Yosemite take?"
    assert clean_lexical_coverage(q, distractor) == 0.0
    assert clean_lexical_coverage(q, relevant) >= 0.6


def test_rrf_shortlist_indices_prevents_lexical_swamping_and_respects_top_n() -> None:
    # Item 0 is the strongest dense match (0.85) with 0 lexical overlap; items 1..40 are weak dense distractors.
    cos_scores = [0.85] + [0.20 + 0.001 * i for i in range(40)]
    lex_scores = [0.0] + [1.0 for _ in range(40)]
    selected = rrf_shortlist_indices(cos_scores, lex_scores, top_n=32)
    assert len(selected) == 32
    assert 0 in selected, "Top dense semantic match must stay inside RRF@32 shortlist"


def test_select_recalled_memories_two_stage_gate_and_anchor_isolation() -> None:
    # 1. OOD query: top non-anchor item (0.14) < primary (0.16) -> must abstain cleanly even if Identity anchor is 0.36!
    anchor = {"id": 1, "mtype": "Identity", "session_id": "core"}
    weak1 = {"id": 2, "mtype": "EpisodicNote", "session_id": "s1"}
    weak2 = {"id": 3, "mtype": "EpisodicNote", "session_id": "s2"}
    kept, filtered = select_recalled_memories(
        [(anchor, 0.36), (weak1, 0.14), (weak2, 0.11)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=5,
        bypass_item_fn=lambda m: m["mtype"] == "Identity",
    )
    assert [m["id"] for m, _ in kept] == [1]
    assert len(filtered) == 2
    assert all("below_primary_threshold" in reason for _, _, reason in filtered)

    # 2. In-domain multi-session query: top1 (0.62 >= 0.16) unlocks secondary support (0.11 >= 0.10)
    #    while rejecting orthogonal noise floor (0.80 * sqrt(0.01) * 1.12 = 0.0896 < 0.10)!
    strong = {"id": 10, "mtype": "EpisodicNote", "session_id": "s1"}
    sec_ok = {"id": 11, "mtype": "EpisodicNote", "session_id": "s2"}
    sec_drop = {"id": 12, "mtype": "Preference", "session_id": "s3"}
    kept2, filtered2 = select_recalled_memories(
        [(strong, 0.62), (sec_ok, 0.11), (sec_drop, 0.0896)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=5,
    )
    assert [m["id"] for m, _ in kept2] == [10, 11]
    assert [(m["id"], reason) for m, _, reason in filtered2] == [(12, f"below_secondary_threshold:{MEMORY_RECALL_SECONDARY_MIN_SCORE}")]


def test_select_recalled_memories_soft_per_session_cap_and_overflow_backfill() -> None:
    s1_a = {"id": 1, "session_id": "sess_A"}
    s1_b = {"id": 2, "session_id": "sess_A"}
    s1_c = {"id": 3, "session_id": "sess_A"}
    s2_a = {"id": 4, "session_id": "sess_B"}
    s3_a = {"id": 5, "session_id": "sess_C"}

    # With max_items=4 and max_per_session=2, s1_c is deferred so sess_B and sess_C enter Top-4!
    kept, _ = select_recalled_memories(
        [(s1_a, 0.80), (s1_b, 0.70), (s1_c, 0.60), (s2_a, 0.30), (s3_a, 0.22)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=4,
        max_per_session=MEMORY_MAX_PER_SESSION,
    )
    assert [m["id"] for m, _ in kept] == [1, 2, 4, 5]

    # When total distinct passing items <= max_items (max_items=5), deferred s1_c backfills slot #5 cleanly.
    kept_full, _ = select_recalled_memories(
        [(s1_a, 0.80), (s1_b, 0.70), (s1_c, 0.60), (s2_a, 0.30), (s3_a, 0.22)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=5,
        max_per_session=MEMORY_MAX_PER_SESSION,
    )
    assert [m["id"] for m, _ in kept_full] == [1, 2, 4, 5, 3]


def test_select_recalled_memories_score_aware_diversity_blocks_weak_noise_eviction() -> None:
    s1_a = {"id": 1, "session_id": "sess_A"}
    s1_b = {"id": 2, "session_id": "sess_A"}
    s1_c = {"id": 3, "session_id": "sess_A"}
    s2_rel = {"id": 4, "session_id": "sess_B"}
    s3_noise = {"id": 5, "session_id": "sess_C"}

    # Relevant cross-session clue (0.35 >= 0.68 * 0.35) gets diversity priority,
    # while weak cross-session noise (0.11 < 0.68 * 0.35) CANNOT evict high-scoring same-session evidence (0.68).
    kept, _ = select_recalled_memories(
        [(s1_a, 0.82), (s1_b, 0.75), (s1_c, 0.68), (s2_rel, 0.35), (s3_noise, 0.11)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=4,
        max_per_session=MEMORY_MAX_PER_SESSION,
        diversity_min_ratio=MEMORY_DIVERSITY_MIN_RATIO,
    )
    assert [m["id"] for m, _ in kept] == [1, 2, 4, 3]

    # Exact boundary (`score == deferred * min_ratio`) still grants cross-session diversity priority.
    kept_eq, _ = select_recalled_memories(
        [(s1_a, 0.90), (s1_b, 0.85), (s1_c, 0.80), (s2_rel, 0.28)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=3,
        max_per_session=MEMORY_MAX_PER_SESSION,
        diversity_min_ratio=0.35,
    )
    assert [m["id"] for m, _ in kept_eq] == [1, 2, 4]

    # diversity_min_ratio=0.0 degrades cleanly to pure soft session cap; NaN/out-of-range ratios clamp safely.
    kept_zero, _ = select_recalled_memories(
        [(s1_a, 0.82), (s1_b, 0.75), (s1_c, 0.68), (s3_noise, 0.11)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=3,
        max_per_session=MEMORY_MAX_PER_SESSION,
        diversity_min_ratio=0.0,
    )
    assert [m["id"] for m, _ in kept_zero] == [1, 2, 5]

    kept_nan, _ = select_recalled_memories(
        [(s1_a, 0.82), (s1_b, 0.75), (s1_c, 0.68), (s3_noise, 0.11)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=3,
        max_per_session=MEMORY_MAX_PER_SESSION,
        diversity_min_ratio=float("nan"),
    )
    assert [m["id"] for m, _ in kept_nan] == [1, 2, 5]

    # Multiple deferred same-session items draining against weak cross-session noise respect max_items strictly.
    s1_d = {"id": 6, "session_id": "sess_A"}
    kept_multi, _ = select_recalled_memories(
        [(s1_a, 0.90), (s1_b, 0.85), (s1_c, 0.80), (s1_d, 0.75), (s3_noise, 0.11)],
        primary_cutoff=MEMORY_RECALL_MIN_SCORE,
        secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE,
        max_items=4,
        max_per_session=MEMORY_MAX_PER_SESSION,
        diversity_min_ratio=0.35,
    )
    assert [m["id"] for m, _ in kept_multi] == [1, 2, 3, 6]


def test_rrf_shortlist_uses_k20_pool40_defaults() -> None:
    assert MEMORY_RERANK_POOL_LIMIT == 40
    assert MEMORY_SHORTLIST_RRF_K == 20.0
    cos_scores = [0.90] + [0.20 + 0.001 * i for i in range(49)]
    lex_scores = [0.0] + [1.0 for _ in range(49)]
    selected = rrf_shortlist_indices(cos_scores, lex_scores)
    assert len(selected) == 40
    assert 0 in selected


@pytest.mark.asyncio
async def test_rank_memories_with_multihop_zero_overhead_on_confident_query_and_rescues_uncertain() -> None:
    now = datetime.now(timezone.utc)
    m1 = MemoryItem(id=1, workspace_id=1, mtype="EpisodicNote", content="Replaced spark plugs on May 2", created_at=now)
    m2 = MemoryItem(id=2, workspace_id=1, mtype="EpisodicNote", content="Ran 10k marathon on May 19", created_at=now)

    # 1. Confident query (top1 = 0.55 >= 0.20): decomposer MUST NOT be called!
    decomp_calls = 0

    async def _fail_if_called(q: str) -> tuple[list[str], str | None]:
        nonlocal decomp_calls
        decomp_calls += 1
        return [q], None

    def _confident_ranker(rows, q: str):
        del q
        return [(rows[0], 0.55), (rows[1], 0.12)]

    ranked_fast, meta_fast = await rank_memories_with_multihop(
        [m1, m2],
        "When did I replace spark plugs?",
        enable_decompose=True,
        uncertainty_ceiling=MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
        ranker_fn=_confident_ranker,
        decomposer_fn=_fail_if_called,
    )
    assert decomp_calls == 0
    assert meta_fast["triggered"] is False
    assert [r.id for r, _ in ranked_fast] == [1, 2]

    # 2. Uncertain composite query (top1 = 0.11 < 0.20): decomposer fires and rescues both events with 0.92 damping!
    seen_fetches: list[str] = []
    active_fetches = 0
    max_concurrent_fetches = 0

    async def _decomp(q: str) -> tuple[list[str], str | None]:
        del q
        return ["date I replaced spark plugs", "date I ran 10k marathon"], None

    async def _fetch(sq: str) -> list[MemoryItem]:
        nonlocal active_fetches, max_concurrent_fetches
        active_fetches += 1
        max_concurrent_fetches = max(max_concurrent_fetches, active_fetches)
        await asyncio.sleep(0.01)
        seen_fetches.append(sq)
        active_fetches -= 1
        return [m1, m2]

    def _sub_ranker(rows, q: str):
        if "spark plugs" in q and "marathon" in q:
            return [(rows[0], 0.11), (rows[1], 0.09)]
        if "spark plugs" in q:
            return [(rows[0], 0.80), (rows[1], 0.02)]
        return [(rows[1], 0.75), (rows[0], 0.02)]

    ranked_mh, meta_mh = await rank_memories_with_multihop(
        [m1, m2],
        "How many days between spark plugs and marathon?",
        enable_decompose=True,
        uncertainty_ceiling=MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
        ranker_fn=_sub_ranker,
        decomposer_fn=_decomp,
        fetch_subquery_rows_fn=_fetch,
    )
    assert meta_mh["triggered"] is True
    assert len(meta_mh["sub_queries"]) == 2
    assert meta_mh["promoted_count"] >= 2
    assert len(seen_fetches) == 2
    assert max_concurrent_fetches == 1, "DB candidate fetches must stay sequential on shared AsyncSession"
    scores = {r.id: s for r, s in ranked_mh}
    assert scores[1] == pytest.approx(0.92 * 0.80, abs=1e-4)
    assert scores[2] == pytest.approx(0.92 * 0.75, abs=1e-4)

    # 3. Fail-open when planner times out: preserves base ranking cleanly.
    async def _timeout_decomp(q: str) -> tuple[list[str], str | None]:
        del q
        return [], "planner_timeout"

    ranked_fb, meta_fb = await rank_memories_with_multihop(
        [m1, m2],
        "How many days between spark plugs and marathon?",
        enable_decompose=True,
        ranker_fn=_sub_ranker,
        decomposer_fn=_timeout_decomp,
    )
    assert meta_fb["triggered"] is True
    assert meta_fb["degraded_reason"] == "planner_timeout"
    assert [s for _, s in ranked_fb] == [0.11, 0.09]


@pytest.mark.asyncio
async def test_auto_recall_two_stage_gate_rescues_secondary_and_respects_session_cap() -> None:
    now = datetime.now(timezone.utc)
    store = _DictPort(
        memories=[
            {"id": 1, "mtype": "ProjectDecision", "content": "PG16 HNSW primary anchor", "source": "USER", "tier": "long_term", "importance": 0.9, "meta": {"session_id": "s1"}, "updated_at": now, "created_at": now, "semantic_score": 0.72},
            {"id": 2, "mtype": "ProjectDecision", "content": "PG16 same session second note", "source": "USER", "tier": "long_term", "importance": 0.8, "meta": {"session_id": "s1"}, "updated_at": now, "created_at": now, "semantic_score": 0.61},
            {"id": 3, "mtype": "ProjectDecision", "content": "PG16 same session third note", "source": "USER", "tier": "long_term", "importance": 0.8, "meta": {"session_id": "s1"}, "updated_at": now, "created_at": now, "semantic_score": 0.55},
            {"id": 4, "mtype": "ProjectIssue", "content": "WAL flush spike p99 190ms secondary clue", "source": "USER", "tier": "long_term", "importance": 0.8, "meta": {"session_id": "s2"}, "updated_at": now, "created_at": now, "semantic_score": 0.11},
            {"id": 5, "mtype": "Preference", "content": "Dark theme terminal preference", "source": "USER", "tier": "long_term", "importance": 0.8, "meta": {"session_id": "s3"}, "updated_at": now, "created_at": now, "semantic_score": 0.05},
        ]
    )
    res = await build_turn_auto_recall(
        store,
        workspace_id=1,
        query="总结向量库方案和写入瓶颈",
        session_created_at=now - timedelta(minutes=5),
        limit_memories=3,
    )
    ids = [m["id"] for m in res.memories]
    # Primary (1), second in s1 (2), and secondary clue from s2 (4, score=0.11 >= 0.10) beat 3rd chunk of s1 (3); OOD item (5, 0.05 < 0.10) dropped!
    assert ids == [1, 2, 4]


@pytest.mark.asyncio
async def test_auto_recall_non_core_anchor_does_not_unlock_secondary_recall_on_ood() -> None:
    now = datetime.now(timezone.utc)
    store = _DictPort(
        memories=[
            {"id": 1, "mtype": "Identity", "content": "User background anchor", "source": "USER", "tier": "long_term", "importance": 1.0, "meta": {}, "updated_at": now, "created_at": now, "semantic_score": 0.40},
            {"id": 2, "mtype": "EpisodicNote", "content": "Unrelated dinner note", "source": "USER", "tier": "long_term", "importance": 0.7, "meta": {}, "updated_at": now, "created_at": now, "semantic_score": 0.12},
        ]
    )
    res = await build_turn_auto_recall(
        store,
        workspace_id=1,
        query="TCP three-way handshake rationale",
        session_created_at=now - timedelta(minutes=5),
        limit_memories=3,
    )
    # Identity anchor (0.40) may match itself, but MUST NOT drop secondary cutoff to 0.10 for unrelated item 2 (0.12 < 0.16).
    assert 2 not in [m["id"] for m in res.memories]


@pytest.mark.asyncio
async def test_decompose_multihop_query_tenant_isolation_billing_scope_and_byok_model(monkeypatch) -> None:
    import app.ai.llm.adapter as adapter_mod
    import app.config as cfg_mod

    global_cfg_called = False

    async def _forbid_global_cfg():
        nonlocal global_cfg_called
        global_cfg_called = True
        return {"provider": "openai", "api_key": "leaked-owner-key", "base_url": "https://owner.invalid/v1", "model": "owner-m"}

    async def _empty_ws_cfg(ws_id, *, is_owner=True, session=None, slot="primary"):
        del ws_id, is_owner, session
        assert slot == "fast"
        return {}

    monkeypatch.setattr(adapter_mod, "get_llm_config", _forbid_global_cfg)
    monkeypatch.setattr(adapter_mod, "get_workspace_llm_config", _empty_ws_cfg)

    subs, reason = await decompose_multihop_query(
        "Compare my PG16 storage decision and WAL write bottleneck",
        workspace_id=42,
        is_owner=False,
    )
    assert subs == []
    assert reason == "no_llm_config"
    assert global_cfg_called is False, "Non-owner workspace must never fall back to global get_llm_config()"

    # Verify tenant BYOK model is preserved (never overwritten by server study_flash_model) and BillingScope propagates.
    captured: dict[str, Any] = {}

    async def _byok_ws_cfg(ws_id, *, is_owner=True, session=None, slot="primary"):
        del ws_id, is_owner, session
        captured["slot"] = slot
        return {
            "provider": "openai",
            "api_key": "tenant-byok-key",
            "base_url": "https://tenant-byok.invalid/v1",
            "model": "tenant-custom-fast-model",
            "source": "byok",
        }

    class _FakeAdapter:
        async def complete_structured(self, messages, schema, *, cfg, billing_scope=None, **kwargs):
            del messages, schema, kwargs
            captured["cfg"] = dict(cfg)
            captured["billing_scope"] = billing_scope
            parsed = SimpleNamespace(is_multihop=True, sub_queries=["PG16 storage decision", "WAL write bottleneck"])
            return SimpleNamespace(ok=True, parsed=parsed, error_code=None)

    monkeypatch.setattr(adapter_mod, "get_workspace_llm_config", _byok_ws_cfg)
    monkeypatch.setattr(adapter_mod, "AgentAdapter", _FakeAdapter)
    monkeypatch.setattr(
        cfg_mod,
        "get_settings",
        lambda: SimpleNamespace(default_workspace_slug="personal", study_flash_model="server-only-flash-model"),
    )

    scope = BillingScope(42, "memory_multihop:99")
    subs2, reason2 = await decompose_multihop_query(
        "Compare my PG16 storage decision and WAL write bottleneck",
        workspace_id=42,
        is_owner=False,
        billing_scope=scope,
    )
    assert reason2 is None
    assert subs2 == ["PG16 storage decision", "WAL write bottleneck"]
    assert captured["slot"] == "fast"
    assert captured["cfg"]["model"] == "tenant-custom-fast-model"
    assert captured["billing_scope"] is scope


def test_rank_memories_hybrid_uses_rrf40_shortlist_without_stopword_swamping() -> None:
    now = datetime.now(timezone.utc)
    # Construct 46 memories: #0 is exact dense match (no English stopwords), #1..#45 are stopword-heavy distractors.
    rows = [
        MemoryItem(id=1, workspace_id=1, mtype="EpisodicNote", content="Yosemite summit altitude 3000m", created_at=now),
    ] + [
        MemoryItem(
            id=i + 2,
            workspace_id=1,
            mtype="EpisodicNote",
            content=f"Distractor {i} in on at may did about talking thinking going Saturday",
            created_at=now,
        )
        for i in range(45)
    ]

    class _Emb:
        model_id = "Qwen/Qwen3-Embedding-4B"
        dim = 4

        def embed_query_sync(self, text: str) -> list[float]:
            del text
            return [1.0, 0.0, 0.0, 0.0]

        def embed_documents_sync(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0, 0.0, 0.0] if "Yosemite" in t else [0.0, 1.0, 0.0, 0.0] for t in texts]

    seen_rerank_docs: list[str] = []

    class _RR:
        model_id = "Qwen/Qwen3-Reranker-4B"

        def rerank_sync(self, query: str, docs: list[str]) -> list[float]:
            del query
            seen_rerank_docs.extend(docs)
            return [0.95 if "Yosemite" in d else 0.01 for d in docs]

    with using_rag_providers(embedder=_Emb(), reranker=_RR()):
        ranked = rank_memories_hybrid(rows, "How high did I climb in Yosemite on Saturday?", now=now)

    assert len(seen_rerank_docs) == MEMORY_RERANK_POOL_LIMIT
    assert any("Yosemite" in d for d in seen_rerank_docs)
    assert ranked[0][0].id == 1
    assert ranked[0][1] >= MEMORY_RECALL_MIN_SCORE
