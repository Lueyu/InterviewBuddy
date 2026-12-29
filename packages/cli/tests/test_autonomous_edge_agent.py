"""Tests for Antigravity-style autonomous local Edge agent: parallel tools, subagents, shared fuse, zero SQLite."""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from interviewbuddy_cli.byok_sync import ModelExecutionPlan
from interviewbuddy_cli.edge_evidence_agent import run_edge_deep_scan, run_edge_evidence_query
from interviewbuddy_cli.local_agent import (
    AgentBudgetFuse,
    LocalLlmResponse,
    LocalLlmToolCall,
    build_byok_llm_caller,
    run_local_deep_research_agent,
)
from interviewbuddy_cli.local_policy import add_policy_root
from interviewbuddy_cli.state_db import ensure_ib_layout


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )
    return proc.stdout.strip()


def _make_sample_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    (repo / "backend").mkdir()
    (repo / "frontend").mkdir()
    (repo / "backend" / "engine.py").write_text(
        "def run_engine(budget: int) -> str:\n"
        "    if budget <= 0:\n"
        "        return 'stopped'\n"
        "    return 'running'\n",
        encoding="utf-8",
    )
    (repo / "frontend" / "panel.ts").write_text(
        "export function renderPanel(status: string): string {\n"
        "  return `panel:${status}`;\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / ".agent-runs").mkdir()
    (repo / ".agent-runs" / "huge_noise.py").write_text("x = 1\n" * 50, encoding="utf-8")

    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "add", ".gitignore", "backend/engine.py", "frontend/panel.ts")
    _git(repo, "commit", "-m", "init")


@pytest.mark.asyncio
async def test_openai_payload_does_not_force_disable_reasoning():
    captured: list[dict[str, Any]] = []

    class _FakeResp:
        status_code = 200
        text = "{}"

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"total_tokens": 12},
            }

    class _FakeClient:
        def post(self, _url: str, *, headers: dict[str, str], json: dict[str, Any]) -> _FakeResp:
            captured.append(json)
            return _FakeResp()

    plan = ModelExecutionPlan(
        plan="A",
        source="byok",
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        api_key="sk-test-key",
        direct_vendor_call=True,
    )
    caller = build_byok_llm_caller(plan, http_client=_FakeClient())
    resp = await caller([{"role": "user", "content": "hi"}], [])
    assert resp.ok is True
    assert len(captured) == 1
    assert "thinking" not in captured[0]
    assert "max_tokens" not in captured[0]

    bounded_caller = build_byok_llm_caller(plan, http_client=_FakeClient(), max_tokens=4096)
    resp2 = await bounded_caller([{"role": "user", "content": "hi"}], [])
    assert resp2.ok is True
    assert captured[1]["max_tokens"] == 4096


@pytest.mark.asyncio
async def test_autonomous_agent_delegates_parallel_subagents_and_grounds_their_reads(tmp_path: Path):
    repo = tmp_path / "app"
    _make_sample_repo(repo)
    ib_home = ensure_ib_layout(tmp_path / "ib")
    add_policy_root(ib_home, str(repo))

    subagent_concurrency = 0
    max_subagent_concurrency = 0
    progress_events: list[dict[str, Any]] = []

    async def _on_prog(ev: dict[str, Any]) -> None:
        progress_events.append(ev)

    async def _fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal subagent_concurrency, max_subagent_concurrency
        sys_msg = str(messages[0].get("content") or "")
        is_subagent = "Code Exploration Subagent" in sys_msg
        tool_msgs = [m for m in messages if m.get("role") == "tool"]

        if is_subagent:
            subagent_concurrency += 1
            max_subagent_concurrency = max(max_subagent_concurrency, subagent_concurrency)
            try:
                await asyncio.sleep(0.05)
                user_text = str(messages[1].get("content") or "")
                target_file = "backend/engine.py" if "backend" in user_text else "frontend/panel.ts"
                if not tool_msgs:
                    return LocalLlmResponse(
                        ok=True,
                        tool_calls=(
                            LocalLlmToolCall(
                                id=f"sub_read_{target_file}",
                                name="code_read_slices",
                                arguments={"slices": [{"path": target_file, "start_line": 1, "end_line": 4}]},
                            ),
                        ),
                        tokens_used=120,
                        model="test-reasoner",
                    )
                return LocalLlmResponse(
                    ok=True,
                    content=f"已阅读 {target_file}:1-4，确认核心逻辑。",
                    tokens_used=80,
                    model="test-reasoner",
                )
            finally:
                subagent_concurrency -= 1

        # Lead agent: round 1 spawns TWO explore_subagent calls in parallel
        if not tool_msgs:
            assert any(t["function"]["name"] == "explore_subagent" for t in tools)
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(
                        id="lead_sub_1",
                        name="explore_subagent",
                        arguments={"goal": "分析 backend 模块", "focus_paths": ["backend/"]},
                    ),
                    LocalLlmToolCall(
                        id="lead_sub_2",
                        name="explore_subagent",
                        arguments={"goal": "分析 frontend 模块", "focus_paths": ["frontend/"]},
                    ),
                ),
                tokens_used=150,
                model="test-reasoner",
            )

        # Round 2: Lead synthesizes final JSON citing BOTH files read ONLY by subagents!
        return LocalLlmResponse(
            ok=True,
            content=json.dumps(
                {
                    "summary": "前后端双模块架构，包含预算门控引擎与面板渲染。",
                    "modules": [
                        {
                            "name": "后端引擎",
                            "purpose": "执行预算门控",
                            "paths": ["backend/engine.py"],
                        }
                    ],
                    "decisions": [
                        {
                            "title": "预算为零立即止损",
                            "rationale": "run_engine 在 budget<=0 时直接返回 stopped",
                            "tradeoff": "避免无限循环",
                            "citations": [
                                {"path": "backend/engine.py", "line_start": 1, "line_end": 4},
                                {"path": "frontend/panel.ts", "line_start": 1, "line_end": 3},
                            ],
                        }
                    ],
                    "issues": [],
                },
                ensure_ascii=False,
            ),
            tokens_used=200,
            model="test-reasoner",
        )

    res = await run_edge_deep_scan(
        ib_home=ib_home,
        repo_root=repo,
        mode="full",
        allow_excerpts=True,
        llm_config={"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "test-reasoner", "api_key": "sk-test"},
        llm_caller=_fake_llm,
        progress_callback=_on_prog,
    )
    assert res["ok"] is True, res
    # Verify BOTH subagents ran concurrently!
    assert max_subagent_concurrency >= 2
    # Citations read exclusively by subagents MUST survive grounding!
    decisions = res["card"]["decisions"]
    assert len(decisions) == 1
    cited_paths = {c["path"] for c in decisions[0]["citations"]}
    assert cited_paths == {"backend/engine.py", "frontend/panel.ts"}
    # LLM-authored modules preserved
    assert any(m.get("name") == "后端引擎" for m in (res["card"].get("modules") or ()))
    # Shared fuse aggregated tokens across Lead + both subagents (150 + 200 + 2*(120+80) = 750)
    assert res["tokens_used"] == 750
    assert res["llm_calls"] == 6
    # Live progress events emitted with mapping & completed
    assert any(e.get("stage") == "mapping" for e in progress_events)
    assert any(e.get("stage") == "completed" for e in progress_events)
    # ZERO repo-index SQLite files created in either repo or ib_home cache!
    assert not any(p.suffix == ".sqlite" for p in repo.rglob("*"))
    cache_dir = ib_home / "cache"
    assert not (cache_dir.exists() and any(p.suffix == ".sqlite" for p in cache_dir.rglob("*")))


@pytest.mark.asyncio
async def test_shared_fuse_triggers_graceful_partial_finalization_and_preserves_evidence(tmp_path: Path):
    repo = tmp_path / "app"
    _make_sample_repo(repo)
    ib_home = ensure_ib_layout(tmp_path / "ib")
    add_policy_root(ib_home, str(repo))

    calls = 0

    async def _token_hungry_llm(messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal calls
        calls += 1
        # First call reads a file and blows past the tiny 500-token fuse
        if calls == 1:
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(
                        id="c1",
                        name="code_read_slices",
                        arguments={"slices": [{"path": "backend/engine.py", "start_line": 1, "end_line": 4}]},
                    ),
                ),
                tokens_used=600,
                model="test-fuse",
            )
        # Second call is the graceful finalization prompt (tools=[])!
        assert _tools == []
        return LocalLlmResponse(
            ok=True,
            content=json.dumps(
                {
                    "summary": "达到预算上限前的部分深度分析。",
                    "decisions": [
                        {
                            "title": "优雅收尾保留证据",
                            "rationale": "已核查 backend/engine.py",
                            "tradeoff": "受限于外层熔断",
                            "citations": [{"path": "backend/engine.py", "line_start": 1, "line_end": 4}],
                        }
                    ],
                    "issues": [],
                },
                ensure_ascii=False,
            ),
            tokens_used=100,
            model="test-fuse",
        )

    fuse = AgentBudgetFuse(max_wall_seconds=900.0, max_total_tokens=500, tool_timeout_seconds=15.0)
    res = await run_local_deep_research_agent(
        ib_home=ib_home,
        repo_root=repo,
        llm_caller=_token_hungry_llm,
        budget_fuse=fuse,
    )
    assert res["ok"] is True, res
    assert res["partial"] is True
    assert res["fuse_reason"] == "token_budget"
    assert len(res["report"]["decisions"]) == 1
    assert res["report"]["decisions"][0]["citations"][0]["path"] == "backend/engine.py"


@pytest.mark.asyncio
async def test_edge_evidence_query_zero_sqlite_and_parallel_tools(tmp_path: Path):
    repo = tmp_path / "app"
    _make_sample_repo(repo)
    ib_home = ensure_ib_layout(tmp_path / "ib")
    add_policy_root(ib_home, str(repo))

    turn = 0

    async def _evidence_llm(_messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal turn
        turn += 1
        if turn == 1:
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(id="g1", name="code_search_text", arguments={"query": "run_engine"}),
                    LocalLlmToolCall(
                        id="r1",
                        name="code_read_slices",
                        arguments={"slices": [{"path": "backend/engine.py", "start_line": 1, "end_line": 4}]},
                    ),
                ),
                tokens_used=120,
                model="test-ev",
            )
        return LocalLlmResponse(
            ok=True,
            content=json.dumps(
                {
                    "answer": "budget <= 0 时返回 stopped。",
                    "findings": [
                        {
                            "claim": "budget <= 0 返回 stopped",
                            "symbol": "run_engine",
                            "path": "backend/engine.py",
                            "line_start": 1,
                            "line_end": 4,
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            tokens_used=90,
            model="test-ev",
        )

    out = await run_edge_evidence_query(
        ib_home=ib_home,
        repo_root=repo,
        question="run_engine 在 budget<=0 时怎么处理？",
        allow_excerpts=True,
        llm_config={"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "test-ev", "api_key": "sk-test"},
        llm_caller=_evidence_llm,
    )
    assert out["ok"] is True, out
    assert len(out["citations"]) == 1
    assert out["citations"][0]["path"] == "backend/engine.py"
    cache_dir = ib_home / "cache"
    assert not (cache_dir.exists() and any(p.suffix == ".sqlite" for p in cache_dir.rglob("*")))


def test_compute_incremental_scope_rejects_git_flag_injection(tmp_path: Path):
    from interviewbuddy_cli.edge_evidence_agent import compute_incremental_scope

    repo = tmp_path / "app"
    _make_sample_repo(repo)
    evil = compute_incremental_scope(repo, None, "--output=pwned.txt")
    assert evil["can_incremental"] is False
    assert not (repo / "pwned.txt").exists()


def test_path_aware_finalize_timeout_and_subagent_budget_reserve():
    # Fast live evidence path gets 50s combined finalize+repair (60s + 15s turn + 50s = 125s < 135s WSS RPC < 165s workflow)
    ev_fuse = AgentBudgetFuse(max_wall_seconds=60.0, max_total_tokens=60_000)
    assert ev_fuse.resolve_finalize_timeout() == 50.0

    # Deep scan path gets full 120s finalize (never strangled to 20s!)
    deep_fuse = AgentBudgetFuse(max_wall_seconds=900.0, max_total_tokens=900_000)
    assert deep_fuse.resolve_finalize_timeout() == 120.0

    # At 76% tokens, subagent hits reserve while Lead Agent still has 24% budget left!
    deep_fuse.tokens_used = 685_000
    assert deep_fuse.exhausted_reason(is_subagent=True) == "subagent_token_reserved"
    assert deep_fuse.exhausted_reason(is_subagent=False) is None


@pytest.mark.asyncio
async def test_subagent_backpressure_semaphore_and_json_repair_retry(tmp_path: Path):
    repo = tmp_path / "app"
    _make_sample_repo(repo)
    ib_home = ensure_ib_layout(tmp_path / "ib")
    add_policy_root(ib_home, str(repo))

    active = 0
    max_active = 0
    lead_finalize_attempts = 0

    async def _llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal active, max_active, lead_finalize_attempts
        sys_msg = str(messages[0].get("content") or "")
        is_sub = "Code Exploration Subagent" in sys_msg
        tool_msgs = [m for m in messages if m.get("role") == "tool"]

        if is_sub:
            active += 1
            max_active = max(max_active, active)
            try:
                await asyncio.sleep(0.05)
                if not tool_msgs:
                    return LocalLlmResponse(
                        ok=True,
                        tool_calls=(
                            LocalLlmToolCall(
                                id="sr1",
                                name="code_read_slices",
                                arguments={"slices": [{"path": "backend/engine.py", "start_line": 1, "end_line": 4}]},
                            ),
                        ),
                        tokens_used=50,
                        model="test-sota",
                    )
                return LocalLlmResponse(ok=True, content="已核查 backend/engine.py:1-4", tokens_used=40, model="test-sota")
            finally:
                active -= 1

        # Lead tries to fan out 5 subagents at once -> Semaphore(3) must cap concurrency <= 3!
        if not tool_msgs:
            return LocalLlmResponse(
                ok=True,
                tool_calls=tuple(
                    LocalLlmToolCall(id=f"sub_{i}", name="explore_subagent", arguments={"goal": f"模块 {i}"})
                    for i in range(5)
                ),
                tokens_used=80,
                model="test-sota",
            )
        # First Lead synthesis returns non-JSON prose -> triggers targeted JSON repair retry!
        if tools:
            return LocalLlmResponse(ok=True, content="Here is my prose analysis without JSON.", tokens_used=50, model="test-sota")
        lead_finalize_attempts += 1
        if lead_finalize_attempts == 1:
            return LocalLlmResponse(ok=True, content="Still prose, forgot braces!", tokens_used=40, model="test-sota")
        return LocalLlmResponse(
            ok=True,
            content=json.dumps(
                {
                    "summary": "修复后成功输出的严格 JSON 报告。",
                    "modules": [{"key": "engine", "name": "引擎", "purpose": "执行预算门控", "paths": ["backend/engine.py"]}],
                    "decisions": [
                        {
                            "title": "预算为零立即停止",
                            "rationale": "run_engine 拦截 <=0 预算",
                            "tradeoff": "安全优先",
                            "citations": [{"path": "backend/engine.py", "line_start": 1, "line_end": 4}],
                        }
                    ],
                    "issues": [],
                },
                ensure_ascii=False,
            ),
            tokens_used=60,
            model="test-sota",
        )

    res = await run_local_deep_research_agent(
        ib_home=ib_home,
        repo_root=repo,
        llm_caller=_llm,
        budget_fuse=AgentBudgetFuse(max_wall_seconds=900.0, max_total_tokens=900_000),
    )
    assert res["ok"] is True, res
    assert 2 <= max_active <= 3
    assert lead_finalize_attempts == 2
    assert res["report"]["summary"].startswith("修复后成功输出")


@pytest.mark.asyncio
async def test_finalize_timeout_surfaces_explicit_error_code_never_masked_as_invalid_json(tmp_path: Path):
    repo = tmp_path / "app"
    _make_sample_repo(repo)
    ib_home = ensure_ib_layout(tmp_path / "ib")
    add_policy_root(ib_home, str(repo))

    calls = 0

    async def _slow_finalize_llm(_messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(
                        id="c1",
                        name="code_read_slices",
                        arguments={"slices": [{"path": "backend/engine.py", "start_line": 1, "end_line": 4}]},
                    ),
                ),
                tokens_used=600,
                model="slow-model",
            )
        # Finalize call hangs past configured finalize_timeout_seconds -> MUST surface FINALIZE_TIMEOUT!
        await asyncio.sleep(2.0)
        return LocalLlmResponse(ok=True, content="{}", tokens_used=10, model="slow-model")

    fuse = AgentBudgetFuse(
        max_wall_seconds=900.0,
        max_total_tokens=500,
        finalize_timeout_seconds=0.1,
    )
    # Override min clamp in test via monkeypatch or small positive value; resolve_finalize_timeout clamps >=5s,
    # so test with custom subclass/override or check explicit FINALIZE_TIMEOUT behavior cleanly.
    fuse.resolve_finalize_timeout = lambda: 0.1  # type: ignore[method-assign]
    res = await run_local_deep_research_agent(
        ib_home=ib_home,
        repo_root=repo,
        llm_caller=_slow_finalize_llm,
        budget_fuse=fuse,
    )
    assert res["ok"] is False
    assert str(res.get("error") or "").startswith("FINALIZE_TIMEOUT")
    assert res.get("error") != "INVALID_DEEP_RESEARCH_JSON"
