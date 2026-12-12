"""Tests for codekit.indexer (SQLite FTS5 + symbol/call graph) and codekit.semantic (artifact-only vectors)."""
from __future__ import annotations

from pathlib import Path

import pytest

from codekit.indexer import RepoStructuralIndex
from codekit.semantic import ArtifactSemanticIndex


def _sample_repo(root: Path) -> None:
    (root / "app").mkdir(parents=True, exist_ok=True)
    (root / "web").mkdir(parents=True, exist_ok=True)
    (root / "cmd").mkdir(parents=True, exist_ok=True)

    (root / "app" / "service.py").write_text(
        "from app.store import load_record\n\n"
        "def handle_request(item_id: int) -> dict:\n"
        "    rec = load_record(item_id)\n"
        "    return rec\n",
        encoding="utf-8",
    )
    (root / "app" / "store.py").write_text(
        "class RecordStore:\n"
        "    def fetch(self, item_id: int) -> dict:\n"
        "        return {'id': item_id}\n\n"
        "def load_record(item_id: int) -> dict:\n"
        "    return RecordStore().fetch(item_id)\n",
        encoding="utf-8",
    )
    (root / "web" / "client.ts").write_text(
        "import { fetchUser } from './api';\n\n"
        "export function renderDashboard(id: string): void {\n"
        "  fetchUser(id);\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "cmd" / "main.go").write_text(
        "package main\n"
        'import "fmt"\n\n'
        "func StartServer() {\n"
        '    fmt.Println("ok")\n'
        "}\n",
        encoding="utf-8",
    )


def test_structural_index_fts5_symbols_edges_and_incremental_delta(tmp_path: Path):
    repo = tmp_path / "repo"
    _sample_repo(repo)
    index_dir = tmp_path / "index"
    sha1 = "a" * 40
    db_v1 = index_dir / f"sample@{sha1}.sqlite"

    idx = RepoStructuralIndex(db_v1)
    stats1 = idx.build_full(repo, commit_sha=sha1, repo_key="sample")
    assert stats1["files_indexed"] == 4
    assert stats1["symbols_indexed"] >= 5

    defs = idx.find_definitions("load_record")
    assert len(defs) == 1
    assert defs[0]["path"] == "app/store.py"
    assert defs[0]["kind"] == "function"

    ts_defs = idx.find_definitions("renderDashboard")
    assert len(ts_defs) == 1 and ts_defs[0]["path"] == "web/client.ts"

    go_defs = idx.find_definitions("StartServer")
    assert len(go_defs) == 1 and go_defs[0]["path"] == "cmd/main.go"

    callers = idx.find_callers("load_record")
    assert any(c["src_path"] == "app/service.py" and c["src_symbol"] == "handle_request" for c in callers)

    imports = idx.get_imports("app/service.py")
    assert any("app.store" in imp["dst_name"] or "app/store.py" in (imp["dst_path"] or "") for imp in imports)

    fts_hits = idx.search("RecordStore")
    assert any(h["path"] == "app/store.py" for h in fts_hits)

    repo_map = idx.get_repo_map(limit=10)
    assert len(repo_map) == 4
    idx.close()

    # Incremental update to sha2: modify app/service.py and delete cmd/main.go
    sha2 = "b" * 40
    (repo / "app" / "service.py").write_text(
        "from app.store import load_record\n\n"
        "def dispatch_v2(item_id: int) -> dict:\n"
        "    return load_record(item_id)\n",
        encoding="utf-8",
    )
    (repo / "cmd" / "main.go").unlink()

    db_v2 = index_dir / f"sample@{sha2}.sqlite"
    idx2 = RepoStructuralIndex.clone_for_delta(db_v1, db_v2)
    stats2 = idx2.update_incremental(
        repo,
        previous_sha=sha1,
        target_sha=sha2,
        changed_paths=["app/service.py"],
        deleted_paths=["cmd/main.go"],
    )
    assert stats2["updated"] == 1
    assert stats2["deleted"] == 1
    assert idx2.find_definitions("dispatch_v2")[0]["path"] == "app/service.py"
    assert idx2.find_definitions("handle_request") == []
    assert idx2.find_definitions("StartServer") == []
    assert idx2.find_definitions("load_record")[0]["path"] == "app/store.py"
    idx2.close()


def _fake_embed_v1(texts: list[str]) -> list[list[float]]:
    vecs: list[list[float]] = []
    for t in texts:
        low = t.lower()
        vecs.append([
            1.0 if "cache" in low or "缓存" in low else 0.1,
            1.0 if "auth" in low or "鉴权" in low else 0.1,
            1.0 if "queue" in low or "队列" in low else 0.1,
        ])
    return vecs


def _fake_embed_v2(texts: list[str]) -> list[list[float]]:
    vecs: list[list[float]] = []
    for t in texts:
        low = t.lower()
        vecs.append([
            1.0 if "cache" in low or "缓存" in low else 0.0,
            1.0 if "auth" in low or "鉴权" in low else 0.0,
            1.0 if "queue" in low or "队列" in low else 0.0,
            0.5,
        ])
    return vecs


def test_semantic_index_only_embeds_artifacts_and_auto_reindexes_on_model_change(tmp_path: Path):
    db_path = tmp_path / "semantic.sqlite"
    sem = ArtifactSemanticIndex(db_path)

    with pytest.raises(ValueError, match="raw_source|artifact"):
        sem.upsert_artifacts(
            [{"artifact_id": "raw1", "kind": "raw_source", "text": "def foo(): pass"}],
            embed_fn=_fake_embed_v1,
            embedding_model_id="embed-v1",
            dim=3,
        )

    artifacts = [
        {"artifact_id": "m1", "kind": "module_summary", "text": "Redis cache layer with TTL eviction", "citations": [{"path": "cache.py", "line_start": 1, "line_end": 10}]},
        {"artifact_id": "c1", "kind": "cited_claim", "text": "JWT auth middleware verifies session tokens", "citations": [{"path": "auth.py", "line_start": 5, "line_end": 20}]},
        {"artifact_id": "q1", "kind": "qa", "text": "How does the background queue lease fence stale workers?", "citations": []},
    ]
    count = sem.upsert_artifacts(artifacts, embed_fn=_fake_embed_v1, embedding_model_id="embed-v1", dim=3)
    assert count == 3
    meta = sem.metadata()
    assert meta["embedding_model_id"] == "embed-v1"
    assert meta["dim"] == 3

    hits = sem.search("JWT auth token", embed_fn=_fake_embed_v1, embedding_model_id="embed-v1", dim=3, top_k=2)
    assert hits[0]["artifact_id"] == "c1"
    assert hits[0]["score"] > hits[1]["score"]

    # Switching model ID/dim automatically re-embeds all stored artifacts
    hits_v2 = sem.search("Redis cache", embed_fn=_fake_embed_v2, embedding_model_id="embed-v2", dim=4, top_k=2)
    assert hits_v2[0]["artifact_id"] == "m1"
    meta2 = sem.metadata()
    assert meta2["embedding_model_id"] == "embed-v2"
    assert meta2["dim"] == 4
    sem.close()


def test_build_full_single_pass_redaction_and_batch_index(tmp_path: Path):
    repo = tmp_path / "repo_redact"
    repo.mkdir()
    (repo / "cfg.py").write_text(
        'API_KEY = "sk-test1234567890abcdef123456"\n'
        'URL = "https://alice:supersecret@example.com/repo"\n'
        "def load_cfg() -> str:\n"
        "    return API_KEY\n",
        encoding="utf-8",
    )
    (repo / "clean.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    db_path = tmp_path / "batch.sqlite"
    idx = RepoStructuralIndex(db_path)
    try:
        stats = idx.build_full(repo, commit_sha="c" * 40, repo_key="repo_redact")
        assert stats["files_indexed"] == 2
        assert stats["symbols_indexed"] == 2
        assert stats["secrets_redacted_count"] >= 2
        assert "secret_token" in stats["patterns_matched"]
        hits = idx.search("load_cfg")
        assert any(h["path"] == "cfg.py" for h in hits)
        row = idx._conn.execute("SELECT content_excerpt FROM files_fts WHERE path = ?", ("cfg.py",)).fetchone()
        assert row is not None
        assert "sk-test1234567890abcdef123456" not in row["content_excerpt"]
        assert "supersecret" not in row["content_excerpt"]
    finally:
        idx.close()
