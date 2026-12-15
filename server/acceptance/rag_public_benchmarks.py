"""Three-track external public RAG benchmark suite using InterviewBuddy's exact retrieval core.

Tracks (cached under gitignored `.agent-runs/rag-public-cache/`, never committed to Git):
1. BEIR Full Small Corpora (zero sampling bias):
   - `SciFact` (all 5,183 docs, 300 test queries)
   - `NFCorpus` (all 3,633 docs, 323 test queries)
2. C-MTEB Chinese Retrieval (deterministic stratified subset, seed=20261215):
   - `C-MTEB/DuRetrieval` (200 dev queries + all gold positives + 2,500 hard/background corpus docs)
3. RGB Negative Rejection / Noise Robustness (zh_refine + en_refine subset):
   - 120 queries (60 answerable with gold + noise passages, 60 unanswerable noise-only passages)
   - Cross-dataset validation of Cross-Encoder refusal gate & no-key BM25 coverage gate.

Uses InterviewBuddy's exact `tokenize_for_bm25`, `compute_okapi_bm25_idf`, `score_chunk_okapi_bm25`,
`compute_rrf_weights`, `fuse_maxp_weighted_rrf`, `_apply_degraded_gate`, `OpenAICompatibleEmbeddingProvider`,
and `HttpRerankProvider`.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import heapq
import io
import json
import math
import os
from pathlib import Path
import random
import statistics
import sys
import time
from types import SimpleNamespace
from typing import Any
import zipfile

import httpx
import numpy as np
import pyarrow.parquet as pq

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.ai.rag import chunking as rag_cfg
from app.ai.rag.bm25_and_hnsw import compute_okapi_bm25_idf, score_chunk_okapi_bm25
from app.ai.rag.knowledge_indexer.tokenizer import extract_query_terms, tokenize_for_bm25
from app.ai.rag.providers.remote_http import HttpRerankProvider, OpenAICompatibleEmbeddingProvider
from app.ai.rag.rerank_gate import _apply_degraded_gate
from app.ai.rag.rrf_fusion import compute_rrf_weights, fuse_maxp_weighted_rrf

SEED = 20261215
DEFAULT_CACHE_DIR = REPO_ROOT / ".agent-runs" / "rag-public-cache"
SILICONFLOW_BASE_URL = "https://api.siliconflow.cn/v1"

BEIR_URLS = {
    "scifact": "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/scifact.zip",
    "nfcorpus": "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/nfcorpus.zip",
}
CMTEB_DURETRIEVAL_URLS = {
    "corpus": "https://hf-mirror.com/datasets/C-MTEB/DuRetrieval/resolve/main/data/corpus-00000-of-00001-19b9e924cb33e4d5.parquet",
    "queries": "https://hf-mirror.com/datasets/C-MTEB/DuRetrieval/resolve/main/data/queries-00000-of-00001-7c7edb40be6b560c.parquet",
    "qrels": "https://hf-mirror.com/datasets/C-MTEB/DuRetrieval-qrels/resolve/main/data/dev-00000-of-00001-d3c385852a7c0c9d.parquet",
}
RGB_URLS = {
    "zh_refine": "https://raw.githubusercontent.com/chen700564/RGB/master/data/zh_refine.json",
    "en_refine": "https://raw.githubusercontent.com/chen700564/RGB/master/data/en_refine.json",
}


def load_siliconflow_key() -> str:
    """Load `SILICONFLOW_API_KEY` from env or gitignored `server/.env` without ever logging it."""
    key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
    if key:
        return key
    for env_path in (SERVER_DIR / ".env", REPO_ROOT / ".env", Path(r"d:\agent-interview\server\.env")):
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if s and not s.startswith("#") and "=" in s:
                    k, v = s.split("=", 1)
                    if k.strip() == "SILICONFLOW_API_KEY":
                        val = v.strip()
                        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                            val = val[1:-1]
                        if val:
                            return val
    return ""


def _download_if_missing(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    candidates = [url]
    if "hf-mirror.com" in url:
        candidates.append(url.replace("https://hf-mirror.com", "https://huggingface.co"))
    last_exc: Exception | None = None
    for cand_url in candidates:
        for attempt in range(2):
            try:
                with httpx.Client(timeout=120.0, follow_redirects=True) as client:
                    with client.stream("GET", cand_url) as resp:
                        resp.raise_for_status()
                        tmp = dest.with_suffix(dest.suffix + ".part")
                        with tmp.open("wb") as fh:
                            for chunk in resp.iter_bytes(chunk_size=131072):
                                fh.write(chunk)
                        tmp.replace(dest)
                return dest
            except Exception as exc:
                last_exc = exc
                time.sleep(1.0 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def load_beir_dataset(name: str, cache_dir: Path) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, int]]]:
    """Load full BEIR dataset (`scifact` or `nfcorpus`): `(corpus, queries, qrels)`."""
    ds_dir = cache_dir / "beir" / name
    corpus_file = ds_dir / "corpus.jsonl"
    if not corpus_file.exists():
        zip_path = _download_if_missing(BEIR_URLS[name], cache_dir / "beir" / f"{name}.zip")
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(cache_dir / "beir")
    corpus: dict[str, str] = {}
    with corpus_file.open("r", encoding="utf-8") as fh:
        for line in fh:
            obj = json.loads(line)
            title = (obj.get("title") or "").strip()
            text = (obj.get("text") or "").strip()
            corpus[str(obj["_id"])] = f"{title}\n{text}".strip() if title else text

    queries: dict[str, str] = {}
    with (ds_dir / "queries.jsonl").open("r", encoding="utf-8") as fh:
        for line in fh:
            obj = json.loads(line)
            queries[str(obj["_id"])] = str(obj["text"]).strip()

    qrels: dict[str, dict[str, int]] = {}
    qrel_path = ds_dir / "qrels" / "test.tsv"
    with qrel_path.open("r", encoding="utf-8") as fh:
        next(fh, None)  # skip header
        for line in fh:
            parts = line.strip().split("\t")
            if len(parts) >= 3:
                qid, cid, score = parts[0], parts[1], int(float(parts[2]))
                if score > 0 and qid in queries and cid in corpus:
                    qrels.setdefault(qid, {})[cid] = score

    eval_queries = {qid: queries[qid] for qid in qrels}
    return corpus, eval_queries, qrels


def load_cmteb_duretrieval_subset(
    cache_dir: Path,
    *,
    num_queries: int = 200,
    num_distractors: int = 2500,
    seed: int = SEED,
) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, int]], str]:
    """Load deterministic stratified subset of `C-MTEB/DuRetrieval` dev split."""
    ds_dir = cache_dir / "cmteb_duretrieval"
    c_path = _download_if_missing(CMTEB_DURETRIEVAL_URLS["corpus"], ds_dir / "corpus.parquet")
    q_path = _download_if_missing(CMTEB_DURETRIEVAL_URLS["queries"], ds_dir / "queries.parquet")
    r_path = _download_if_missing(CMTEB_DURETRIEVAL_URLS["qrels"], ds_dir / "qrels.parquet")

    q_tbl = pq.read_table(q_path).to_pydict()
    all_queries = {str(qid): str(txt).strip() for qid, txt in zip(q_tbl["id"], q_tbl["text"])}

    r_tbl = pq.read_table(r_path).to_pydict()
    q_col = "qid" if "qid" in r_tbl else "query-id"
    p_col = "pid" if "pid" in r_tbl else "corpus-id"
    all_qrels: dict[str, dict[str, int]] = {}
    for qid, cid, sc in zip(r_tbl[q_col], r_tbl[p_col], r_tbl["score"]):
        if int(sc) > 0 and str(qid) in all_queries:
            all_qrels.setdefault(str(qid), {})[str(cid)] = int(sc)

    rng = random.Random(seed)
    eligible_qids = sorted(all_qrels.keys())
    sampled_qids = sorted(rng.sample(eligible_qids, min(num_queries, len(eligible_qids))))
    qrels = {qid: all_qrels[qid] for qid in sampled_qids}
    queries = {qid: all_queries[qid] for qid in sampled_qids}
    gold_cids = {cid for rels in qrels.values() for cid in rels}

    c_tbl = pq.read_table(c_path).to_pydict()
    all_cids = [str(cid) for cid in c_tbl["id"]]
    all_ctexts = [str(txt).strip() for txt in c_tbl["text"]]
    cid_to_text = dict(zip(all_cids, all_ctexts))

    non_gold_cids = sorted(cid for cid in cid_to_text if cid not in gold_cids)
    sampled_distractors = rng.sample(non_gold_cids, min(num_distractors, len(non_gold_cids)))
    selected_cids = sorted(gold_cids | set(sampled_distractors))
    corpus = {cid: cid_to_text[cid] for cid in selected_cids if cid in cid_to_text}

    # Filter qrels to corpus ids present
    qrels = {
        qid: {cid: sc for cid, sc in rels.items() if cid in corpus}
        for qid, rels in qrels.items()
    }
    qrels = {qid: rels for qid, rels in qrels.items() if rels}
    queries = {qid: queries[qid] for qid in qrels}

    manifest_hash = hashlib.sha256(
        json.dumps({"seed": seed, "qids": sorted(queries.keys()), "cids": sorted(corpus.keys())}).encode("utf-8")
    ).hexdigest()
    return corpus, queries, qrels, manifest_hash


def load_rgb_rejection_subset(
    cache_dir: Path,
    *,
    per_lang_pos: int = 30,
    per_lang_neg: int = 30,
    seed: int = SEED,
) -> tuple[list[dict[str, Any]], str]:
    """Load balanced bilingual RGB negative-rejection / noise-robustness cases (60 answerable + 60 OOD)."""
    ds_dir = cache_dir / "rgb"
    zh_path = _download_if_missing(RGB_URLS["zh_refine"], ds_dir / "zh_refine.json")
    en_path = _download_if_missing(RGB_URLS["en_refine"], ds_dir / "en_refine.json")

    def _read_jsonl_or_json(p: Path) -> list[dict[str, Any]]:
        raw = p.read_text(encoding="utf-8").strip()
        if raw.startswith("["):
            return json.loads(raw)
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    rng = random.Random(seed)
    cases: list[dict[str, Any]] = []
    for lang, path in (("zh", zh_path), ("en", en_path)):
        rows = _read_jsonl_or_json(path)
        valid = [
            r
            for r in rows
            if r.get("query")
            and isinstance(r.get("positive"), list)
            and len(r["positive"]) >= 1
            and isinstance(r.get("negative"), list)
            and len(r["negative"]) >= 5
        ]
        rng.shuffle(valid)
        chosen = valid[: per_lang_pos + per_lang_neg]
        for idx, item in enumerate(chosen):
            is_pos = idx < per_lang_pos
            neg_docs = [str(x).strip() for x in item["negative"][:8] if str(x).strip()]
            pos_docs = [str(x).strip() for x in item["positive"][:2] if str(x).strip()]
            if is_pos:
                docs = [{"id": f"pos_{i}", "text": t, "is_gold": True} for i, t in enumerate(pos_docs)]
                docs += [{"id": f"neg_{i}", "text": t, "is_gold": False} for i, t in enumerate(neg_docs[:6])]
            else:
                docs = [{"id": f"neg_{i}", "text": t, "is_gold": False} for i, t in enumerate(neg_docs[:8])]
            rng.shuffle(docs)
            cases.append(
                {
                    "id": f"rgb-{lang}-{'pos' if is_pos else 'ood'}-{idx:03d}",
                    "lang": lang,
                    "query": str(item["query"]).strip(),
                    "is_answerable": is_pos,
                    "docs": docs,
                }
            )
    manifest_hash = hashlib.sha256(
        json.dumps([{"id": c["id"], "q": c["query"], "ans": c["is_answerable"]} for c in cases], ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return cases, manifest_hash


class InMemoryBm25Index:
    """Exact Robertson-Walker Okapi BM25 index using InterviewBuddy's exact tokenizer & scorer."""

    def __init__(self, corpus: dict[str, str]):
        self.doc_ids: list[str] = list(corpus.keys())
        self.texts: list[str] = [corpus[cid] for cid in self.doc_ids]
        self.id_to_idx: dict[str, int] = {cid: i for i, cid in enumerate(self.doc_ids)}
        self.doc_lens: list[int] = []
        self.token_freqs: list[dict[str, int]] = []
        self.postings: dict[str, list[int]] = {}
        self.df: Counter[str] = Counter()

        for idx, txt in enumerate(self.texts):
            dl, tf, _ = tokenize_for_bm25(txt)
            self.doc_lens.append(max(1, dl))
            self.token_freqs.append(tf)
            for term in tf:
                self.df[term] += 1
                self.postings.setdefault(term, []).append(idx)

        self.total_docs = len(self.doc_ids)
        self.avgdl = sum(self.doc_lens) / max(1, self.total_docs)
        self.fake_rows = [
            SimpleNamespace(
                id=i + 1,
                source_kind="knowledge_doc",
                source_id=self.doc_ids[i],
                chunk_text=self.texts[i],
                token_freq=self.token_freqs[i],
            )
            for i in range(self.total_docs)
        ]

    def search(self, query: str, *, limit: int = 100) -> tuple[list[dict[str, Any]], list[str], dict[str, float]]:
        q_terms = extract_query_terms(query)
        if not q_terms:
            return [], [], {}
        term_idf = {t: compute_okapi_bm25_idf(self.total_docs, self.df.get(t, 0)) for t in q_terms}
        cand_indices: set[int] = set()
        for t in q_terms:
            cand_indices.update(self.postings.get(t, ()))
        scored: list[tuple[float, int]] = []
        for idx in cand_indices:
            sc = score_chunk_okapi_bm25(
                query_terms=q_terms,
                term_idf=term_idf,
                token_freq=self.token_freqs[idx],
                doc_len=self.doc_lens[idx],
                avgdl=self.avgdl,
            )
            if sc > 0.0:
                scored.append((sc, idx))
        top = heapq.nlargest(limit, scored, key=lambda x: x[0])
        return [{"row": self.fake_rows[idx], "bm25_score": sc} for sc, idx in top], q_terms, term_idf


async def embed_texts_cached(
    texts: list[str],
    *,
    cache_file: Path,
    embedder: OpenAICompatibleEmbeddingProvider,
    concurrency: int = 4,
    is_query: bool = False,
) -> np.ndarray:
    """Batch embed texts with disk `.npy` cache so repeated ablations cost $0 and seconds."""
    if cache_file.exists():
        arr = np.load(cache_file)
        if arr.shape == (len(texts), embedder.dim):
            return arr

    cache_file.parent.mkdir(parents=True, exist_ok=True)
    formatted = [embedder._format_query_input(t) if is_query else ((t or "").strip()[:3000] or " ") for t in texts]
    batch_size = min(32, embedder.batch_size)
    batches = [(i, formatted[i : i + batch_size]) for i in range(0, len(formatted), batch_size)]
    sem = asyncio.Semaphore(concurrency)
    results: list[list[float]] = [[0.0] * embedder.dim for _ in range(len(formatted))]

    async def _worker(start_idx: int, chunk: list[str]) -> None:
        async with sem:
            vecs = await embedder.embed_documents(chunk)
            for j, v in enumerate(vecs):
                results[start_idx + j] = v

    await asyncio.gather(*(_worker(s, b) for s, b in batches))
    arr = np.asarray(results, dtype=np.float32)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms <= 1e-12] = 1.0
    arr = arr / norms
    np.save(cache_file, arr)
    return arr


def _compute_ir_metrics(ranked_ids: list[str], gold_rels: dict[str, int]) -> dict[str, float]:
    hit5 = 1.0 if any(cid in gold_rels for cid in ranked_ids[:5]) else 0.0
    hit10 = 1.0 if any(cid in gold_rels for cid in ranked_ids[:10]) else 0.0
    rr = 0.0
    for i, cid in enumerate(ranked_ids[:10], start=1):
        if cid in gold_rels:
            rr = 1.0 / i
            break
    dcg10 = 0.0
    for i, cid in enumerate(ranked_ids[:10], start=1):
        rel = gold_rels.get(cid, 0)
        if rel > 0:
            dcg10 += (2.0**rel - 1.0) / math.log2(i + 1)
    ideal_rels = sorted(gold_rels.values(), reverse=True)[:10]
    idcg10 = sum((2.0**rel - 1.0) / math.log2(i + 1) for i, rel in enumerate(ideal_rels, start=1))
    ndcg10 = (dcg10 / idcg10) if idcg10 > 0 else 0.0
    return {"recall_at_5": hit5, "recall_at_10": hit10, "mrr_at_10": rr, "ndcg_at_10": ndcg10}


def _agg_metrics(rows: list[dict[str, float]], latencies: list[float]) -> dict[str, Any]:
    n = max(1, len(rows))
    sorted_lat = sorted(latencies)
    p50 = sorted_lat[len(sorted_lat) // 2] if sorted_lat else 0.0
    p95 = sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))] if sorted_lat else 0.0
    return {
        "queries": len(rows),
        "recall_at_5": round(sum(r["recall_at_5"] for r in rows) / n, 4),
        "recall_at_10": round(sum(r["recall_at_10"] for r in rows) / n, 4),
        "mrr_at_10": round(sum(r["mrr_at_10"] for r in rows) / n, 4),
        "ndcg_at_10": round(sum(r["ndcg_at_10"] for r in rows) / n, 4),
        "latency_ms_p50": round(p50, 1),
        "latency_ms_p95": round(p95, 1),
    }


async def _rerank_with_429_backoff(
    reranker: HttpRerankProvider,
    query: str,
    docs: list[str],
    sem: asyncio.Semaphore,
) -> tuple[list[float], float]:
    """Call remote reranker with gentle concurrency & 429 rate-limit backoff for batch benchmarks."""
    last_exc: Exception | None = None
    for attempt in range(4):
        async with sem:
            t0 = time.perf_counter()
            try:
                scores = await reranker.rerank(query, docs)
                return scores, (time.perf_counter() - t0) * 1000.0
            except Exception as exc:
                last_exc = exc
                if attempt < 3:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                raise
    assert last_exc is not None
    raise last_exc


async def evaluate_retrieval_dataset(
    *,
    dataset_name: str,
    corpus: dict[str, str],
    queries: dict[str, str],
    qrels: dict[str, dict[str, int]],
    cache_dir: Path,
    embedder: OpenAICompatibleEmbeddingProvider,
    reranker: HttpRerankProvider,
    bm25_weight: float,
    dense_weight: float,
    rrf_k: int,
    dynamic_rrf: bool,
    rerank_pool_limit: int,
) -> dict[str, Any]:
    """Run 5-mode ablation (BM25, Dense, Equal RRF, Weighted RRF, Full Weighted+Rerank) on a public dataset."""
    t_idx = time.perf_counter()
    bm25_index = InMemoryBm25Index(corpus)
    bm25_index_s = round(time.perf_counter() - t_idx, 2)

    qids = sorted(queries.keys())
    q_texts = [queries[qid] for qid in qids]
    safe_model = embedder.model_id.replace("/", "__")
    vec_dir = cache_dir / "vectors" / dataset_name / f"{safe_model}_{embedder.dim}d"

    t_emb = time.perf_counter()
    doc_vecs = await embed_texts_cached(
        bm25_index.texts, cache_file=vec_dir / "corpus.npy", embedder=embedder, is_query=False
    )
    q_vecs = await embed_texts_cached(
        q_texts, cache_file=vec_dir / "queries.npy", embedder=embedder, is_query=True
    )
    embed_s = round(time.perf_counter() - t_emb, 2)

    bm25_rows, dense_rows, eq_rrf_rows, w_rrf_rows, full_rows = [], [], [], [], []
    bm25_lats, dense_lats, eq_lats, w_lats, full_lats = [], [], [], [], []

    # Precompute BM25 & Dense candidate lists per query
    per_q_candidates: list[dict[str, Any]] = []
    for qi, qid in enumerate(qids):
        qtext = q_texts[qi]
        t0 = time.perf_counter()
        bm25_list, q_terms, _ = bm25_index.search(qtext, limit=100)
        b_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        sims = doc_vecs @ q_vecs[qi]
        top_k = min(100, len(sims))
        top_idx = np.argpartition(-sims, top_k - 1)[:top_k]
        top_idx = top_idx[np.argsort(-sims[top_idx])]
        dense_list = [{"row": bm25_index.fake_rows[int(i)], "dense_sim": float(sims[int(i)])} for i in top_idx]
        d_ms = (time.perf_counter() - t1) * 1000.0

        gold = qrels[qid]
        bm25_rows.append(_compute_ir_metrics([e["row"].source_id for e in bm25_list], gold))
        bm25_lats.append(b_ms)
        dense_rows.append(_compute_ir_metrics([e["row"].source_id for e in dense_list], gold))
        dense_lats.append(d_ms)

        t2 = time.perf_counter()
        fused_eq = fuse_maxp_weighted_rrf(
            bm25_list=bm25_list,
            dense_list=dense_list,
            active_mode="hybrid_rrf",
            rrf_k=rrf_k,
            bm25_weight=0.5,
            dense_weight=0.5,
            rerank_pool_limit=rerank_pool_limit,
            max_children_per_doc=1,
            top_k_docs=12,
        )
        eq_ms = b_ms + d_ms + (time.perf_counter() - t2) * 1000.0
        eq_rrf_rows.append(_compute_ir_metrics([e["row"].source_id for e in fused_eq], gold))
        eq_lats.append(eq_ms)

        t3 = time.perf_counter()
        wb, wd, _ = compute_rrf_weights(
            qtext, q_terms, base_bm25_weight=bm25_weight, base_dense_weight=dense_weight, dynamic=dynamic_rrf
        )
        fused_w = fuse_maxp_weighted_rrf(
            bm25_list=bm25_list,
            dense_list=dense_list,
            active_mode="hybrid_rrf_rerank",
            rrf_k=rrf_k,
            bm25_weight=wb,
            dense_weight=wd,
            rerank_pool_limit=rerank_pool_limit,
            max_children_per_doc=1,
            top_k_docs=12,
        )
        w_ms = max(b_ms, d_ms) + (time.perf_counter() - t3) * 1000.0
        w_rrf_rows.append(_compute_ir_metrics([e["row"].source_id for e in fused_w], gold))
        w_lats.append(w_ms)

        per_q_candidates.append({"qid": qid, "query": qtext, "gold": gold, "fused": fused_w, "base_ms": w_ms})

    # Concurrent remote Rerank evaluation (concurrency=2 + 429 backoff to respect SiliconFlow QPS)
    sem = asyncio.Semaphore(2)
    rerank_failures = 0

    async def _rerank_one(item: dict[str, Any]) -> tuple[dict[str, float], float]:
        nonlocal rerank_failures
        fused = item["fused"]
        if not fused:
            return _compute_ir_metrics([], item["gold"]), item["base_ms"]
        docs = [str(e["row"].chunk_text)[:1200] for e in fused]
        try:
            scores, r_ms = await _rerank_with_429_backoff(reranker, item["query"], docs, sem)
            ranked = [e["row"].source_id for _, e in sorted(zip(scores, fused), key=lambda p: p[0], reverse=True)]
        except Exception:
            rerank_failures += 1
            r_ms = 0.0
            ranked = [e["row"].source_id for e in fused]
        return _compute_ir_metrics(ranked, item["gold"]), item["base_ms"] + r_ms

    rr_results = await asyncio.gather(*(_rerank_one(it) for it in per_q_candidates))
    for m, lat in rr_results:
        full_rows.append(m)
        full_lats.append(lat)

    return {
        "dataset": dataset_name,
        "corpus_docs": len(corpus),
        "queries": len(qids),
        "bm25_index_seconds": bm25_index_s,
        "embed_seconds": embed_s,
        "rerank_failures": rerank_failures,
        "modes": {
            "1_okapi_bm25_only": _agg_metrics(bm25_rows, bm25_lats),
            "2_dense_only": _agg_metrics(dense_rows, dense_lats),
            "3_equal_rrf_50_50": _agg_metrics(eq_rrf_rows, eq_lats),
            "4_weighted_rrf": _agg_metrics(w_rrf_rows, w_lats),
            "5_weighted_rrf_plus_rerank": _agg_metrics(full_rows, full_lats),
        },
    }


async def evaluate_rgb_rejection(
    *,
    cases: list[dict[str, Any]],
    reranker: HttpRerankProvider,
    ce_threshold: float,
    bm25_threshold: float,
    bm25_min_cov: float,
) -> dict[str, Any]:
    """Cross-dataset evaluation of negative rejection (OOD refusal) vs positive false refusal on RGB."""
    sem = asyncio.Semaphore(2)
    ce_pos_ok = ce_pos_total = ce_ood_refused = ce_ood_total = 0
    bm_pos_ok = bm_pos_total = bm_ood_refused = bm_ood_total = 0
    ce_lats: list[float] = []

    cfg = SimpleNamespace(
        DEGRADED_BM25_ANSWERABLE_SCORE=bm25_threshold,
        DEGRADED_BM25_KEEP_RATIO=0.45,
        DEGRADED_BM25_MIN_TERM_COVERAGE=bm25_min_cov,
    )

    async def _eval_case(case: dict[str, Any]) -> dict[str, Any]:
        docs = case["docs"]
        corpus = {d["id"]: d["text"] for d in docs}
        idx = InMemoryBm25Index(corpus)
        bm25_hits, q_terms, term_idf = idx.search(case["query"], limit=8)
        for h in bm25_hits:
            h["ce_score"] = h["bm25_score"]
            h["rrf_score"] = h["bm25_score"]
        kept_bm25, _ = _apply_degraded_gate(
            bm25_hits,
            use_bm25=True,
            rag_cfg_mod=cfg,
            total_chunks=len(docs),
            query_terms=q_terms,
            term_idf=term_idf,
        )
        bm25_answered = len(kept_bm25) > 0
        bm25_gold_hit = any(
            next((d["is_gold"] for d in docs if d["id"] == e["row"].source_id), False)
            for e in kept_bm25[:3]
        )

        scores, lat = await _rerank_with_429_backoff(reranker, case["query"], [d["text"][:1200] for d in docs], sem)
        paired = sorted(zip(scores, docs), key=lambda p: p[0], reverse=True)
        top_score = float(paired[0][0]) if paired else 0.0
        ce_answered = top_score >= ce_threshold
        ce_gold_hit = bool(ce_answered and any(d["is_gold"] for _, d in paired[:3]))
        return {
            "is_answerable": case["is_answerable"],
            "bm25_answered": bm25_answered,
            "bm25_gold_hit": bm25_gold_hit,
            "ce_answered": ce_answered,
            "ce_gold_hit": ce_gold_hit,
            "lat": lat,
        }

    outs = await asyncio.gather(*(_eval_case(c) for c in cases))
    for o in outs:
        ce_lats.append(o["lat"])
        if o["is_answerable"]:
            ce_pos_total += 1
            bm_pos_total += 1
            if o["ce_gold_hit"]:
                ce_pos_ok += 1
            if o["bm25_gold_hit"]:
                bm_pos_ok += 1
        else:
            ce_ood_total += 1
            bm_ood_total += 1
            if not o["ce_answered"]:
                ce_ood_refused += 1
            if not o["bm25_answered"]:
                bm_ood_refused += 1

    ce_lats.sort()
    return {
        "dataset": "RGB_bilingual_negative_rejection",
        "total_cases": len(cases),
        "answerable_cases": ce_pos_total,
        "unanswerable_ood_cases": ce_ood_total,
        "ce_threshold": ce_threshold,
        "bm25_gate_params": {"answerable_score": bm25_threshold, "min_term_coverage": bm25_min_cov},
        "no_key_bm25_coverage_gate": {
            "positive_hit_at_3": round(bm_pos_ok / max(1, bm_pos_total), 4),
            "positive_hit_raw": f"{bm_pos_ok}/{bm_pos_total}",
            "ood_refusal_rate": round(bm_ood_refused / max(1, bm_ood_total), 4),
            "ood_refusal_raw": f"{bm_ood_refused}/{bm_ood_total}",
        },
        "remote_cross_encoder_gate": {
            "positive_hit_at_3": round(ce_pos_ok / max(1, ce_pos_total), 4),
            "positive_hit_raw": f"{ce_pos_ok}/{ce_pos_total}",
            "ood_refusal_rate": round(ce_ood_refused / max(1, ce_ood_total), 4),
            "ood_refusal_raw": f"{ce_ood_refused}/{ce_ood_total}",
            "rerank_latency_ms_p50": round(ce_lats[len(ce_lats) // 2], 1) if ce_lats else 0.0,
            "rerank_latency_ms_p95": round(ce_lats[min(len(ce_lats) - 1, int(len(ce_lats) * 0.95))], 1) if ce_lats else 0.0,
        },
    }


async def run_public_benchmarks(args: argparse.Namespace) -> dict[str, Any]:
    api_key = load_siliconflow_key()
    if not api_key:
        raise SystemExit("SILICONFLOW_API_KEY is required in env or gitignored server/.env")

    embedder = OpenAICompatibleEmbeddingProvider(
        base_url=SILICONFLOW_BASE_URL,
        api_key=api_key,
        model_id=args.embed_model,
        dim=args.embed_dim,
        batch_size=32,
        timeout=30.0,
        query_timeout=8.0,
    )
    reranker = HttpRerankProvider(
        base_url=SILICONFLOW_BASE_URL,
        api_key=api_key,
        model_id=args.rerank_model,
        batch_size=64,
        timeout=6.0,
        wall_budget=10.0,
        max_retries=2,
    )

    cache_dir = Path(args.cache_dir)
    report: dict[str, Any] = {
        "benchmark": "interviewbuddy-rag-public-3track-v3",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "models": {
            "embedding_model": args.embed_model,
            "embedding_dim": args.embed_dim,
            "rerank_model": args.rerank_model,
            "bm25_weight": args.bm25_weight,
            "dense_weight": args.dense_weight,
            "rrf_k": args.rrf_k,
            "dynamic_rrf": args.dynamic_rrf,
            "rerank_pool_limit": args.rerank_pool_limit,
        },
        "tracks": {},
    }

    if "scifact" in args.tracks:
        corpus, queries, qrels = load_beir_dataset("scifact", cache_dir)
        report["tracks"]["beir_scifact_full"] = await evaluate_retrieval_dataset(
            dataset_name="beir_scifact_full",
            corpus=corpus,
            queries=queries,
            qrels=qrels,
            cache_dir=cache_dir,
            embedder=embedder,
            reranker=reranker,
            bm25_weight=args.bm25_weight,
            dense_weight=args.dense_weight,
            rrf_k=args.rrf_k,
            dynamic_rrf=args.dynamic_rrf,
            rerank_pool_limit=args.rerank_pool_limit,
        )

    if "nfcorpus" in args.tracks:
        corpus, queries, qrels = load_beir_dataset("nfcorpus", cache_dir)
        report["tracks"]["beir_nfcorpus_full"] = await evaluate_retrieval_dataset(
            dataset_name="beir_nfcorpus_full",
            corpus=corpus,
            queries=queries,
            qrels=qrels,
            cache_dir=cache_dir,
            embedder=embedder,
            reranker=reranker,
            bm25_weight=args.bm25_weight,
            dense_weight=args.dense_weight,
            rrf_k=args.rrf_k,
            dynamic_rrf=args.dynamic_rrf,
            rerank_pool_limit=args.rerank_pool_limit,
        )

    if "duretrieval" in args.tracks:
        corpus, queries, qrels, m_hash = load_cmteb_duretrieval_subset(
            cache_dir, num_queries=args.cmteb_queries, num_distractors=args.cmteb_distractors, seed=SEED
        )
        res = await evaluate_retrieval_dataset(
            dataset_name=f"cmteb_duretrieval_q{args.cmteb_queries}_d{args.cmteb_distractors}",
            corpus=corpus,
            queries=queries,
            qrels=qrels,
            cache_dir=cache_dir,
            embedder=embedder,
            reranker=reranker,
            bm25_weight=args.bm25_weight,
            dense_weight=args.dense_weight,
            rrf_k=args.rrf_k,
            dynamic_rrf=args.dynamic_rrf,
            rerank_pool_limit=args.rerank_pool_limit,
        )
        res["subset_manifest_sha256"] = m_hash
        report["tracks"]["cmteb_duretrieval_subset"] = res

    if "rgb" in args.tracks:
        rgb_cases, rgb_hash = load_rgb_rejection_subset(cache_dir, per_lang_pos=30, per_lang_neg=30, seed=SEED)
        rgb_res = await evaluate_rgb_rejection(
            cases=rgb_cases,
            reranker=reranker,
            ce_threshold=args.ce_threshold,
            bm25_threshold=args.bm25_threshold,
            bm25_min_cov=args.bm25_min_cov,
        )
        rgb_res["subset_manifest_sha256"] = rgb_hash
        report["tracks"]["rgb_negative_rejection"] = rgb_res

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run InterviewBuddy 3-Track Public RAG Benchmarks.")
    parser.add_argument("--tracks", nargs="+", default=["scifact", "nfcorpus", "duretrieval", "rgb"])
    parser.add_argument("--embed-model", type=str, default="Qwen/Qwen3-Embedding-0.6B")
    parser.add_argument("--embed-dim", type=int, default=512)
    parser.add_argument("--rerank-model", type=str, default="BAAI/bge-reranker-v2-m3")
    parser.add_argument("--bm25-weight", type=float, default=rag_cfg.RRF_BM25_WEIGHT)
    parser.add_argument("--dense-weight", type=float, default=rag_cfg.RRF_DENSE_WEIGHT)
    parser.add_argument("--rrf-k", type=int, default=rag_cfg.RRF_K)
    parser.add_argument("--dynamic-rrf", action="store_true", default=False)
    parser.add_argument("--rerank-pool-limit", type=int, default=rag_cfg.RERANK_POOL_LIMIT)
    parser.add_argument("--cmteb-queries", type=int, default=200)
    parser.add_argument("--cmteb-distractors", type=int, default=2500)
    parser.add_argument("--ce-threshold", type=float, default=0.15)
    parser.add_argument("--bm25-threshold", type=float, default=rag_cfg.DEGRADED_BM25_ANSWERABLE_SCORE)
    parser.add_argument("--bm25-min-cov", type=float, default=rag_cfg.DEGRADED_BM25_MIN_TERM_COVERAGE)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    asyncio.run(run_public_benchmarks(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
