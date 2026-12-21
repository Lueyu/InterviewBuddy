"""Local read-only Git log & blame authorship statistics helper (`repository_observation`)."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import subprocess
import sys
from typing import Any


def _run_git(repo_root: Path, *args: str, git_bin: str = "git") -> subprocess.CompletedProcess[str]:
    win_extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    return subprocess.run(
        [git_bin, "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        shell=False,
        **win_extra,
    )


def _matches_author(name: str, email: str, author_email: str | None, author_name: str | None) -> bool:
    if author_email and email.strip().lower() == author_email.strip().lower():
        return True
    if author_name and name.strip().lower() == author_name.strip().lower():
        return True
    return False


def analyze_git_authorship(
    repo_root: str | Path,
    *,
    author_email: str | None = None,
    author_name: str | None = None,
    max_commits: int = 500,
    sample_blame_files: int = 25,
    git_bin: str = "git",
) -> dict[str, Any]:
    """Compute local `git log --author` / `git blame` statistics marked `repository_observation`."""
    root = Path(repo_root).resolve()
    author_filter = author_email or author_name
    base_result: dict[str, Any] = {
        "available": False,
        "author_filter": author_filter,
        "total_commits": 0,
        "matching_commits": 0,
        "commit_share": 0.0,
        "blame_lines_total": None,
        "blame_lines_authored": None,
        "blame_share": None,
        "primary_paths": [],
        "contributors": [],
        "provenance": "repository_observation",
    }
    if not (root / ".git").exists():
        return base_result

    try:
        inside = _run_git(root, "rev-parse", "--is-inside-work-tree", git_bin=git_bin)
    except (OSError, subprocess.SubprocessError):
        return base_result
    if inside.returncode != 0 or inside.stdout.strip().lower() != "true":
        return base_result

    log_proc = _run_git(root, "log", f"-n{max_commits}", "--format=%H%x1f%an%x1f%ae", git_bin=git_bin)
    if log_proc.returncode != 0:
        return base_result

    total_commits = 0
    matching_commits = 0
    counts: Counter[str] = Counter()
    for line in log_proc.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 3:
            continue
        _sha, name, email = parts
        total_commits += 1
        label = f"{name.strip()} <{email.strip()}>".strip()
        counts[label] += 1
        if author_filter and _matches_author(name, email, author_email, author_name):
            matching_commits += 1

    contributors = [{"author": k, "commits": v} for k, v in counts.most_common(15)]
    commit_share = round(matching_commits / total_commits, 4) if (total_commits and author_filter) else 0.0

    primary_paths: list[str] = []
    if author_filter and matching_commits > 0:
        files_proc = _run_git(
            root,
            "log",
            f"-n{max_commits}",
            f"--author={author_filter}",
            "--name-only",
            "--format=",
            git_bin=git_bin,
        )
        if files_proc.returncode == 0:
            path_counts: Counter[str] = Counter(p.strip() for p in files_proc.stdout.splitlines() if p.strip())
            primary_paths = [p for p, _ in path_counts.most_common(20)]

    blame_total: int | None = None
    blame_authored: int | None = None
    blame_share: float | None = None
    if author_filter and total_commits > 0:
        target_files = list(primary_paths[:sample_blame_files])
        if not target_files:
            ls_proc = _run_git(root, "ls-files", git_bin=git_bin)
            if ls_proc.returncode == 0:
                target_files = [p.strip() for p in ls_proc.stdout.splitlines() if p.strip()][:sample_blame_files]
        total_lines = 0
        authored_lines = 0
        for rel in target_files:
            candidate = root / rel
            if not candidate.is_file() or candidate.stat().st_size > 250_000:
                continue
            blame = _run_git(root, "blame", "--line-porcelain", "--", rel, git_bin=git_bin)
            if blame.returncode != 0:
                continue
            cur_name = ""
            cur_email = ""
            for b_line in blame.stdout.splitlines():
                if b_line.startswith("author "):
                    cur_name = b_line[7:]
                elif b_line.startswith("author-mail "):
                    cur_email = b_line[12:].strip().strip("<>")
                elif b_line.startswith("\t"):
                    total_lines += 1
                    if _matches_author(cur_name, cur_email, author_email, author_name):
                        authored_lines += 1
                    cur_name = ""
                    cur_email = ""
        if total_lines > 0:
            blame_total = total_lines
            blame_authored = authored_lines
            blame_share = round(authored_lines / total_lines, 4)

    return {
        "available": True,
        "author_filter": author_filter,
        "total_commits": total_commits,
        "matching_commits": matching_commits,
        "commit_share": commit_share,
        "blame_lines_total": blame_total,
        "blame_lines_authored": blame_authored,
        "blame_share": blame_share,
        "primary_paths": primary_paths,
        "contributors": contributors,
        "provenance": "repository_observation",
    }


__all__ = ["analyze_git_authorship"]
