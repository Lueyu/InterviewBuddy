"""Slice 2B TDD tests: DEV-calibrated pruned `ranking.py`, model-aware dense floor, 3-tier decay & fixture hygiene."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.ai.memory.long_term import ranking as ranking_mod
from app.ai.memory.long_term.ranking import (
    _dense_isotropic_floor,
    memory_importance,
    memory_relevance,
    memory_time_decay,
    rank_memories_hybrid,
)
from app.ai.memory.long_term.taxonomy import MEMORY_RECALL_MIN_SCORE
from app.ai.rag.providers import using_rag_providers
from app.models import MemoryItem


class _UnitEmbedder:
    def __init__(self, model_id: str, vec_map: dict[str, list[float]]) -> None:
        self.model_id = model_id
        self.dim = 512
        self._vec_map = vec_map

    def _vec(self, text: str) -> list[float]:
        for k, v in self._vec_map.items():
            if k in text:
                return list(v)
        v = [0.0] * 512
        v[511] = 1.0
        return v

    def embed_query_sync(self, text: str) -> list[float]:
        return self._vec(text)

    def embed_documents_sync(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class _UnitReranker:
    def __init__(self, scores: dict[str, float]) -> None:
        self.model_id = "Qwen/Qwen3-Reranker-4B"
        self._scores = scores

    def rerank_sync(self, query: str, docs: list[str]) -> list[float]:
        del query
        return [self._scores.get(d, 0.0001) for d in docs]


def _basis(idx: int, secondary: float = 0.0) -> list[float]:
    v = [0.0] * 512
    v[idx] = 1.0
    if secondary:
        v[idx + 1] = secondary
    norm = sum(x * x for x in v) ** 0.5
    return [x / norm for x in v]


def test_pruned_ranking_removes_legacy_magic_tables() -> None:
    assert not hasattr(ranking_mod, "_TYPE_IMPORTANCE")
    assert not hasattr(ranking_mod, "_DECAY_PROFILE")
    assert not hasattr(ranking_mod, "_BGE_ISOTROPIC_FLOOR")


def test_model_aware_dense_floor_isolates_bge_from_qwen3() -> None:
    assert _dense_isotropic_floor("BAAI/bge-small-zh-v1.5") == 0.36
    assert _dense_isotropic_floor("BAAI/bge-m3") == 0.36
    assert _dense_isotropic_floor("Qwen/Qwen3-Embedding-4B") == 0.0
    assert _dense_isotropic_floor("") == 0.0


def test_three_tier_durability_decay_and_two_tier_importance_contracts() -> None:
    now = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)
    anchor = MemoryItem(id=1, workspace_id=1, mtype="Identity", content="我是作者", confirmed_at=now - timedelta(days=365))
    durable = MemoryItem(id=2, workspace_id=1, mtype="CareerGoal", content="目标上海 AI Agent", confirmed_at=now - timedelta(days=180))
    tactical = MemoryItem(id=3, workspace_id=1, mtype="Feedback", content="语速偏快", confirmed_at=now - timedelta(days=1))

    assert memory_time_decay(anchor, now=now) >= 0.94
    assert memory_time_decay(durable, now=now) >= 0.85
    assert memory_importance(durable) > memory_importance(tactical)
    # 6-month durable goal still outranks 1-day tactical feedback at equal relevance
    assert memory_importance(durable) * memory_time_decay(durable, now=now) > memory_importance(tactical) * memory_time_decay(tactical, now=now)


def test_qwen3_sub_036_cosine_not_crushed_and_ood_rejected_cleanly() -> None:
    now = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)
    m_rel = MemoryItem(id=10, workspace_id=1, mtype="ProjectDecision", content="采用 Outbox 幂等键防重放", confirmed_at=now)
    m_ood = MemoryItem(id=11, workspace_id=1, mtype="Preference", content="喜欢在周末手冲咖啡", confirmed_at=now)
    m_anchor = MemoryItem(id=12, workspace_id=1, mtype="Identity", tier=MemoryItem.TIER_CORE, content="我是系统作者", confirmed_at=now)

    # Cosine = 0.30 (would be zeroed out under legacy BGE 0.36 floor!)
    v_q = [0.0] * 512
    v_q[0] = 1.0
    v_m = [0.0] * 512
    v_m[0] = 0.30
    v_m[1] = (1.0 - 0.30**2) ** 0.5
    rel_qwen = memory_relevance(
        m_rel,
        "进程强杀防重扣",
        q_vec=v_q,
        row_vec=v_m,
        q_tokens=[],
        ce_prob=None,
        embed_model_id="Qwen/Qwen3-Embedding-4B",
    )
    rel_bge = memory_relevance(
        m_rel,
        "进程强杀防重扣",
        q_vec=v_q,
        row_vec=v_m,
        q_tokens=[],
        ce_prob=None,
        embed_model_id="BAAI/bge-small-zh-v1.5",
    )
    assert rel_qwen > 0.20 and rel_bge == 0.0

    # End-to-end hybrid ranking: relevant >= cutoff, OOD < cutoff, Core anchor >= cutoff
    embedder = _UnitEmbedder("Qwen/Qwen3-Embedding-4B", {"崩溃重放": v_q, "Outbox": v_m})
    reranker = _UnitReranker({m_rel.content: 0.45, m_ood.content: 0.0002, m_anchor.content: 0.0001})
    with using_rag_providers(embedder=embedder, reranker=reranker):
        ranked = rank_memories_hybrid([m_rel, m_ood, m_anchor], "崩溃重放怎么保证不重复扣款", now=now)
    score_by_id = {r.id: s for r, s in ranked}
    assert score_by_id[m_rel.id] >= MEMORY_RECALL_MIN_SCORE
    assert score_by_id[m_anchor.id] >= MEMORY_RECALL_MIN_SCORE
    assert score_by_id[m_ood.id] < MEMORY_RECALL_MIN_SCORE


def test_slice2_fixture_hygiene_and_sha256_locks() -> None:
    fixture_path = Path(__file__).resolve().parents[1] / "acceptance" / "fixtures" / "slice2_memory_v1.json"
    doc = json.loads(fixture_path.read_text(encoding="utf-8"))

    def _sha(obj: object) -> str:
        raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    assert _sha(doc["dev"]) == doc["dev_sha256"]
    assert _sha(doc["blind_test"]) == doc["blind_sha256"]
    assert doc["hygiene"]["persona_overlap"] == []
    assert doc["hygiene"]["max_cross_split_4gram_jaccard"] <= 0.25
    assert doc["hygiene"]["dev_query_count"] == 40
    assert doc["hygiene"]["blind_query_count"] == 60
