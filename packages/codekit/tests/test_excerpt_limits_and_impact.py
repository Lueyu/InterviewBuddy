"""TDD tests for codekit 50-line excerpt budget, 1-hop reverse impact graph, and compact RepoMap."""
from __future__ import annotations

from pathlib import Path
import pytest

from codekit.card_builder import MAX_EXCERPT_LINES, build_deep_card, validate_project_card_v1
from codekit.indexer import RepoStructuralIndex


def test_codekit_excerpt_limit_is_50_and_total_budget_capped(tmp_path: Path):
    assert MAX_EXCERPT_LINES == 50
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    src = "\n".join(f"def step_{i}(x):\n    return x + {i}" for i in range(1, 40))
    (repo / "core.py").write_text(src + "\n", encoding="utf-8")

    # Build a deep card citing 45 lines -> should keep all 45 lines
    report = {
        "summary": "Core state machine implementation.",
        "decisions": [
            {
                "title": "Step pipeline",
                "rationale": "Modular functions",
                "tradeoff": "Boilerplate",
                "citations": [{"path": "core.py", "line_start": 1, "line_end": 45}],
            }
        ],
        "issues": [
            {
                "title": "Missing validation",
                "detail": "Inputs are unchecked",
                "status": "observed",
                "followups": ["How would you validate input ranges?"],
                "evidence": [{"path": "core.py", "line_start": 1, "line_end": 55}],
            }
        ],
    }
    card = build_deep_card(repo, autopilot_report=report, allow_excerpts=True)
    validate_project_card_v1(card)
    dec_ex = card["decisions"][0]["citations"][0]["excerpt"]
    iss_ex = card["weak_points"][0]["evidence"][0]["excerpt"]
    assert len(dec_ex.splitlines()) == 45
    assert len(iss_ex.splitlines()) == 50


def test_indexer_reverse_impact_1hop_and_compact_repomap(tmp_path: Path):
    repo = tmp_path / "graph_repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "app" / "profile.py").write_text(
        "def can_transfer_source() -> bool:\n    return False\n",
        encoding="utf-8",
    )
    (repo / "app" / "ws_hub.py").write_text(
        "from app.profile import can_transfer_source\n\ndef dispatch_rpc():\n    return can_transfer_source()\n",
        encoding="utf-8",
    )
    (repo / "app" / "unrelated.py").write_text(
        "def helper():\n    return 42\n",
        encoding="utf-8",
    )

    idx = RepoStructuralIndex(tmp_path / "idx.sqlite")
    try:
        idx.build_full(repo, commit_sha="sha1", repo_key="graph_repo")
        impacted = idx.find_reverse_impact(["app/profile.py"], limit=20)
        assert "app/profile.py" in impacted
        assert "app/ws_hub.py" in impacted
        assert "app/unrelated.py" not in impacted

        repomap = idx.format_compact_repomap(limit=10, symbols_per_file=5)
        assert "app/profile.py" in repomap
        assert "can_transfer_source" in repomap
        assert "app/ws_hub.py" in repomap
        assert "dispatch_rpc" in repomap
    finally:
        idx.close()
