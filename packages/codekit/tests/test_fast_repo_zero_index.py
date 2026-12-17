"""Tests for zero-index git-aware fast repository scanning, grep, and RepoMap."""
from __future__ import annotations

import subprocess
from pathlib import Path

from codekit.card_builder import build_deep_card
from codekit.fast_repo import (
    build_zero_index_repo_map,
    fast_grep_repo,
    list_repo_safe_files,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )
    return proc.stdout.strip()


def _init_repo_with_gitignore(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / ".gitignore").write_text(".agent-runs/\n*.log\nignored_dir/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "router.py").write_text(
        "def dispatch_rpc(method: str) -> str:\n"
        "    # flag test: -v --verbose\n"
        "    return f'rpc:{method}'\n",
        encoding="utf-8",
    )
    (repo / "src" / "helper.py").write_text(
        "def compute_score(x: int) -> int:\n"
        "    return x * 2\n",
        encoding="utf-8",
    )
    # Untracked but NOT ignored -> MUST be visible
    (repo / "src" / "new_feature.py").write_text(
        "def new_feature_entry() -> bool:\n"
        "    return True\n",
        encoding="utf-8",
    )
    # Ignored giant noise tree -> MUST be excluded!
    (repo / ".agent-runs" / "run-1").mkdir(parents=True)
    for idx in range(15):
        (repo / ".agent-runs" / "run-1" / f"trace_{idx}.py").write_text(
            "def dispatch_rpc():\n    return 'noise'\n",
            encoding="utf-8",
        )
    (repo / "ignored_dir").mkdir()
    (repo / "ignored_dir" / "junk.py").write_text("dispatch_rpc = 1\n", encoding="utf-8")
    (repo / "debug.log").write_text("dispatch_rpc in log\n", encoding="utf-8")
    # Secret file -> MUST be excluded even if tracked/untracked
    (repo / ".env").write_text("API_KEY=sk-secret-value-123456\n", encoding="utf-8")

    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "add", ".gitignore", "src/router.py", "src/helper.py")
    _git(repo, "commit", "-m", "initial commit")


def test_list_repo_safe_files_respects_gitignore_and_includes_untracked_code(tmp_path: Path):
    repo = tmp_path / "repo"
    _init_repo_with_gitignore(repo)

    entries, truncated = list_repo_safe_files(repo)
    files = [rel for rel, _p, _sz in entries]
    assert truncated is False
    assert "src/router.py" in files
    assert "src/helper.py" in files
    assert "src/new_feature.py" in files
    assert not any(f.startswith(".agent-runs/") for f in files)
    assert not any(f.startswith("ignored_dir/") for f in files)
    assert "debug.log" not in files
    assert ".env" not in files


def test_fast_grep_repo_literal_regex_and_flag_injection_safety(tmp_path: Path):
    repo = tmp_path / "repo"
    _init_repo_with_gitignore(repo)

    # Literal match excludes ignored files
    res = fast_grep_repo(repo, "dispatch_rpc")
    assert res["ok"] is True
    hits = res["matches"]
    hit_paths = {h["path"] for h in hits}
    assert hit_paths == {"src/router.py"}
    assert hits[0]["line"] == 1

    # Flag-like query starting with '-' MUST NOT trigger git grep option parsing!
    flag_res = fast_grep_repo(repo, "-v --verbose")
    assert flag_res["ok"] is True
    flag_hits = flag_res["matches"]
    assert len(flag_hits) == 1
    assert flag_hits[0]["path"] == "src/router.py"
    assert flag_hits[0]["line"] == 2

    # Regex search
    regex_res = fast_grep_repo(repo, r"def\s+compute_\w+", is_regex=True)
    assert regex_res["ok"] is True
    regex_hits = regex_res["matches"]
    assert len(regex_hits) == 1
    assert regex_hits[0]["path"] == "src/helper.py"


def test_zero_index_repo_map_and_deep_card_create_zero_sqlite_files(tmp_path: Path):
    repo = tmp_path / "repo"
    _init_repo_with_gitignore(repo)

    rm = build_zero_index_repo_map(repo)
    assert rm["total"] >= 3
    entry_paths = [e["path"] for e in rm["entries"]]
    assert "src/router.py" in entry_paths
    sym_map = {s["path"]: s["symbols"] for s in rm["symbol_hints"]}
    assert "dispatch_rpc" in sym_map.get("src/router.py", [])
    assert not any(p.suffix in (".sqlite", ".db") for p in repo.rglob("*"))

    card = build_deep_card(
        repo,
        autopilot_report={
            "summary": "路由调度器。",
            "decisions": [
                {
                    "title": "统一 RPC 入口",
                    "rationale": "dispatch_rpc 负责分发方法",
                    "tradeoff": "简单直观",
                    "citations": [{"path": "src/router.py", "line_start": 1, "line_end": 3}],
                }
            ],
            "issues": [],
        },
    )
    assert card["phase"] == "deep"
    assert card["repo"]["file_count"] >= 3
    assert len(card["decisions"]) == 1
    # Zero SQLite files created inside repo!
    assert not any(p.suffix in (".sqlite", ".db") for p in repo.rglob("*"))


def test_fast_repo_rejects_traversal_pathspec_and_sanitizes_malformed_modules(tmp_path: Path):
    repo = tmp_path / "repo"
    _init_repo_with_gitignore(repo)
    (tmp_path / "outside.py").write_text("SECRET = 1\n", encoding="utf-8")

    # Traversal and colon pathspec magic MUST be rejected
    assert list_repo_safe_files(repo, path_prefix="../../etc") == ([], False)
    assert list_repo_safe_files(repo, path_prefix=":(glob)*") == ([], False)
    assert fast_grep_repo(repo, "SECRET", path_prefix="..")["matches"] == []
    assert fast_grep_repo(repo, "dispatch_rpc", path_prefix=":(top)src")["matches"] == []

    # Malformed LLM modules (non-dict, empty purpose, blocked path) must sanitize cleanly
    card = build_deep_card(
        repo,
        autopilot_report={
            "summary": "健壮性测试。",
            "modules": [
                "not-a-dict",
                {"key": "k" * 100, "name": "Router", "purpose": "", "paths": ["src/router.py", ".env"]},
            ],
            "decisions": [
                {
                    "title": "决策",
                    "rationale": "原因",
                    "citations": [{"path": "src/router.py", "line_start": 1, "line_end": 3}],
                }
            ],
            "issues": [],
        },
    )
    assert len(card["modules"]) == 1
    assert len(card["modules"][0]["key"]) <= 64
    assert card["modules"][0]["purpose"]
    assert card["modules"][0]["paths"] == ["src/router.py"]
