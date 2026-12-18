"""TDD tests for Task B2 thoroughness evaluators and ProjectCard v1 builder."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest


def _run_git(repo: Path, *args: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _make_sample_repo(tmp_path: Path, *, with_git: bool = True) -> Path:
    repo = tmp_path / "rag_service"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "README.md").write_text(
        "# RAG Evaluation Service\n\nSingle-node prototype using SQLite and FastAPI.\n",
        encoding="utf-8",
    )
    (repo / "src" / "retriever.py").write_text(
        '''"""Hybrid retriever with BM25 and vector fallback."""
from dataclasses import dataclass
import sqlite3

def score_chunks(query: str, chunks: list[str]) -> list[tuple[str, float]]:
    return [(c, float(len(set(query.split()) & set(c.split())))) for c in chunks]

class HybridRetriever:
    def __init__(self, db_path: str) -> None:
        self.conn = sqlite3.connect(db_path)

    def retrieve(self, query: str, top_k: int = 5) -> list[str]:
        rows = self.conn.execute("SELECT text FROM chunks LIMIT ?", (top_k,)).fetchall()
        return [r[0] for r in rows]
''',
        encoding="utf-8",
    )
    (repo / "src" / "retry_worker.py").write_text(
        '''"""Idempotent worker with bounded exponential backoff retry."""
def run_with_retry(fn, max_retries: int = 3):
    for attempt in range(max_retries):
        try:
            return fn()
        except RuntimeError:
            if attempt == max_retries - 1:
                raise
''',
        encoding="utf-8",
    )
    (repo / "tests" / "test_retriever.py").write_text(
        '''def test_score_chunks():
    from src.retriever import score_chunks
    assert score_chunks("rag", ["rag pipeline"])[0][1] == 1.0
''',
        encoding="utf-8",
    )
    (repo / "Dockerfile").write_text("FROM python:3.12-slim\nCMD [\"python\", \"-m\", \"src.retriever\"]\n", encoding="utf-8")

    if with_git:
        import os
        env_a = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Alice Engineer",
            "GIT_AUTHOR_EMAIL": "alice@example.com",
            "GIT_COMMITTER_NAME": "Alice Engineer",
            "GIT_COMMITTER_EMAIL": "alice@example.com",
        }
        env_b = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Bob Reviewer",
            "GIT_AUTHOR_EMAIL": "bob@example.com",
            "GIT_COMMITTER_NAME": "Bob Reviewer",
            "GIT_COMMITTER_EMAIL": "bob@example.com",
        }
        _run_git(repo, "init")
        _run_git(repo, "add", ".")
        _run_git(repo, "commit", "-m", "feat: initial retriever and retry worker", env=env_a)
        (repo / "tests" / "test_retriever.py").write_text(
            '''def test_score_chunks():
    from src.retriever import score_chunks
    assert score_chunks("rag", ["rag pipeline"])[0][1] == 1.0
    assert score_chunks("none", ["rag pipeline"])[0][1] == 0.0
''',
            encoding="utf-8",
        )
        _run_git(repo, "add", "tests/test_retriever.py")
        _run_git(repo, "commit", "-m", "test: add negative case", env=env_b)
    return repo


def test_coverage_matrix_default_and_custom_pack_dimensions() -> None:
    from codekit.coverage import AI_DEFAULT_DIMENSIONS, assess_coverage

    claims = [
        {
            "id": "c1",
            "title": "Hybrid retriever",
            "text": "Combines SQLite FTS/lookup and scoring for module retriever architecture.",
            "kind": "CODE_OBSERVED",
            "citations": [{"path": "src/retriever.py", "line_start": 5, "line_end": 16}],
        },
        {
            "id": "c2",
            "title": "Bounded retry",
            "text": "Retry worker uses bounded idempotent retry for reliability.",
            "kind": "CODE_OBSERVED",
            "citations": [{"path": "src/retry_worker.py", "line_start": 2, "line_end": 9}],
        },
    ]
    cov = assess_coverage(
        modules=[{"name": "retriever", "purpose": "retrieval", "paths": ["src/retriever.py"]}],
        claims=claims,
        weak_points=[],
        user_statements={"背景动机": "解决文档问答召回不稳问题"},
        indexed_paths=["src/retriever.py", "src/retry_worker.py", "tests/test_retriever.py", "Dockerfile"],
    )
    assert len(cov["dimensions"]) == len(AI_DEFAULT_DIMENSIONS)
    by_dim = {d["dimension"]: d for d in cov["dimensions"]}
    assert by_dim["架构"]["status"] == "code_evidenced"
    assert by_dim["可靠性"]["status"] == "code_evidenced"
    assert by_dim["测试"]["status"] == "code_evidenced"
    assert by_dim["上线运维"]["status"] == "code_evidenced"
    assert by_dim["背景动机"]["status"] == "user_stated"
    assert by_dim["个人贡献"]["status"] == "unknown"
    assert any(g["dimension"] == "个人贡献" for g in cov["gaps"])
    assert 0.0 < cov["score"] < 1.0

    custom = assess_coverage(
        modules=[],
        claims=claims,
        weak_points=[],
        dimensions=("问题定义", "分析方法", "关键发现", "客户影响"),
        user_statements={"问题定义": "降低客服响应延迟"},
    )
    assert [d["dimension"] for d in custom["dimensions"]] == ["问题定义", "分析方法", "关键发现", "客户影响"]
    assert custom["dimensions"][0]["status"] == "user_stated"


def test_answerability_30_questions_and_evidenced_only_guard() -> None:
    from codekit.answerability import evaluate_answerability, generate_adversarial_questions
    from codekit.coverage import AI_DEFAULT_DIMENSIONS

    claims = [
        {
            "id": f"c{idx}",
            "title": f"{dim} fact",
            "text": f"Evidenced implementation detail covering {dim} via retriever.py, retry_worker.py, tests, and Dockerfile.",
            "kind": "CODE_OBSERVED",
            "citations": [{"path": "src/retriever.py", "line_start": 1, "line_end": 10}],
            "dimension": dim,
        }
        for idx, dim in enumerate(AI_DEFAULT_DIMENSIONS)
    ]
    questions = generate_adversarial_questions(
        repo_name="rag_service",
        modules=[{"name": "retriever", "purpose": "retrieval pipeline", "paths": ["src/retriever.py"]}],
        claims=claims,
        decisions=[{"title": "SQLite storage", "rationale": "Simple local storage"}],
        coverage=None,
        target_count=30,
    )
    assert len(questions) == 30

    # Without citations (all UNASSESSED / uncited), evidenced-only check must fail!
    uncited_claims = [{**c, "kind": "UNASSESSED", "citations": []} for c in claims]
    bad_eval = evaluate_answerability(questions, claims=uncited_claims, weak_points=[])
    assert bad_eval["question_count"] == 30
    assert bad_eval["rate"] < 0.90
    assert bad_eval["passed"] is False

    # With citations + user_statements covering all dimensions, rate reaches >= 0.90!
    statements = {dim: f"Confirmed detail for {dim}" for dim in AI_DEFAULT_DIMENSIONS}
    good_eval = evaluate_answerability(questions, claims=claims, weak_points=[], user_statements=statements)
    assert good_eval["question_count"] == 30
    assert good_eval["rate"] >= 0.90
    assert good_eval["passed"] is True


def test_consistency_contradiction_detector() -> None:
    from codekit.consistency import detect_contradictions

    claims = [
        {
            "id": "c1",
            "title": "Storage engine",
            "text": "Single-node synchronous prototype using local sqlite3 database without Redis or Kubernetes.",
            "kind": "CODE_OBSERVED",
            "citations": [{"path": "src/retriever.py", "line_start": 1, "line_end": 16}],
        }
    ]
    risks = detect_contradictions(
        resume_claims_or_statements=[
            "主导支撑 10万 QPS 高并发分布式微服务网关，基于 Kubernetes 自动扩缩容与 Redis 集群。",
        ],
        claims=claims,
        index_stats={"indexed_paths": ["src/retriever.py", "README.md"], "has_k8s": False, "has_redis": False, "test_file_count": 0},
    )
    assert len(risks) >= 1
    assert all(r["provenance"] == "repository_observation" for r in risks)
    assert any("10万" in r["summary"] or "并发" in r["summary"] or "QPS" in r["summary"] for r in risks)


def test_git_authorship_analysis_and_non_git_fallback(tmp_path: Path) -> None:
    from codekit.authorship import analyze_git_authorship

    git_repo = _make_sample_repo(tmp_path, with_git=True)
    res = analyze_git_authorship(git_repo, author_email="alice@example.com")
    assert res["available"] is True
    assert res["provenance"] == "repository_observation"
    assert res["total_commits"] == 2
    assert res["matching_commits"] == 1
    assert pytest.approx(res["commit_share"], abs=0.01) == 0.5
    assert res["blame_lines_total"] >= 1
    assert res["blame_lines_authored"] >= 1

    plain_dir = _make_sample_repo(tmp_path / "plain", with_git=False)
    no_git = analyze_git_authorship(plain_dir)
    assert no_git["available"] is False
    assert no_git["provenance"] == "repository_observation"
    assert no_git["total_commits"] == 0


def test_build_fast_and_deep_cards_respect_schema_excerpts_and_size(tmp_path: Path) -> None:
    from codekit.card_builder import MAX_CARD_BYTES, MAX_EXCERPT_LINES, build_deep_card, build_fast_card, validate_project_card_v1

    repo = _make_sample_repo(tmp_path, with_git=True)
    # Inject a fake secret into README to verify redaction report catches it!
    (repo / "src" / "config.py").write_text('API_KEY = "sk-proj-1234567890abcdef1234567890"\n', encoding="utf-8")

    fast = build_fast_card(repo, author_email="alice@example.com", allow_excerpts=False)
    validate_project_card_v1(fast)
    assert fast["schema_version"] == "project-card.v1"
    assert fast["phase"] == "fast"
    assert fast["provenance"] == "repository_observation"
    assert fast["redaction_report"]["excerpts_included"] is False
    assert fast["redaction_report"]["byte_size"] <= MAX_CARD_BYTES
    assert fast["weak_points"]
    assert all("handles core logic" not in item["claim"] for item in fast["weak_points"])
    assert build_deep_card(repo)["phase"] == "fast"
    no_issues = build_deep_card(repo, autopilot_report={"summary": "Observed code", "issues": []})
    assert no_issues["weak_points"] == []
    for wp in fast["weak_points"]:
        for ev in wp["evidence"]:
            assert not ev.get("excerpt")

    # Even if allow_excerpts=True, each excerpt is capped at 12 lines and redacted.
    deep = build_deep_card(
        repo,
        author_email="alice@example.com",
        allow_excerpts=True,
        autopilot_report={
            "summary": "RAG evaluation service with SQLite storage and retry handling.",
            "modules": [
                {"key": "m1", "name": "Retriever", "purpose": "Chunk scoring", "paths": ["src/retriever.py", "src/config.py"]},
            ],
            "claims": [
                {
                    "id": "m1:c1",
                    "title": "SQLite retriever",
                    "text": "Uses sqlite3 and HybridRetriever.",
                    "kind": "CODE_OBSERVED",
                    "citations": [{"path": "src/retriever.py", "start_line": 1, "end_line": 16}],
                }
            ],
            "issues": [
                {
                    "title": "No timeout in sqlite connect",
                    "detail": "Default connect call lacks explicit timeout parameter.",
                    "citations": [{"path": "src/retriever.py", "start_line": 1, "end_line": 16}],
                    "interview_questions": ["如何处理并发写锁冲突？"],
                }
            ],
        },
        user_statements={"背景动机": "用于内部 RAG 效果评估"},
        resume_claims=["支持 10万 QPS 分布式高并发"],
    )
    validate_project_card_v1(deep)
    assert deep["phase"] == "deep"
    assert "sk-proj-1234567890abcdef" not in json.dumps(deep, ensure_ascii=False)
    for wp in deep["weak_points"]:
        for ev in wp["evidence"]:
            if ev.get("excerpt"):
                assert len(ev["excerpt"].splitlines()) <= MAX_EXCERPT_LINES

    # Verify alignment with docs/schemas/project-card.v1.json required properties
    schema_path = Path(__file__).resolve().parents[3] / "docs" / "schemas" / "project-card.v1.json"
    schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
    for req_field in schema_doc["required"]:
        assert req_field in fast
        assert req_field in deep


def test_build_fast_card_prioritizes_source_code_over_github_and_markdown_files(tmp_path: Path) -> None:
    from codekit.card_builder import build_fast_card, validate_project_card_v1

    repo = tmp_path / "monorepo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    for i in range(18):
        (repo / ".github" / "workflows" / f"wf_{i:02d}.yml").write_text(f"name: wf-{i}\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "engine.py").write_text(
        'API_KEY = "sk-proj-1234567890abcdef1234567890"\n'
        "def run_pipeline(items: list[str]) -> int:\n"
        "    return len(items)\n",
        encoding="utf-8",
    )

    card = build_fast_card(repo, allow_excerpts=False)
    validate_project_card_v1(card)
    assert card["repo"]["symbol_count"] >= 1
    assert any("run_pipeline" in wp["claim"] and "src/engine.py" in wp["claim"] for wp in card["weak_points"])
    assert all(".github/" not in wp["claim"] for wp in card["weak_points"])
    assert card["redaction_report"]["secrets_redacted_count"] >= 1
