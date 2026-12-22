"""Regression tests for Edge WSS project pre-retrieval & ReAct live code citation writeback."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.harness.loop.evidence_sync import (
    extract_tool_evidence_sources,
    merge_react_evidence_sources,
    update_evidence_telemetry,
)
from app.ai.harness.loop.react import BoundedReActBudget, run_bounded_react_loop
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.domains.study.project_evidence import collect_project_evidence


def _edge_project(**overrides):
    return SimpleNamespace(
        id=12,
        workspace_id=1,
        name="agent-interview",
        last_commit_sha="66cf1753af3972add523afb6e55e1a2d85596e04",
        last_seen_sha="66cf1753af3972add523afb6e55e1a2d85596e04",
        generation=0,
        latest_valid_analysis_id=None,
        meta={
            "kind": "local_edge",
            "fetch_mode": "edge_wss_deep",
            "source_kind": "edge_wss_deep_card",
            "latest_card_id": "card_623bbc4dfe43df6c",
            "profile": {"stack": "python, typescript"},
        },
        **overrides,
    )


@pytest.mark.asyncio
async def test_edge_project_online_wss_emits_no_false_scope_gaps(monkeypatch):
    monkeypatch.setenv("STUDY_PROJECT_ROOTS", "{}")
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[_edge_project(), None]))
    sources = await collect_project_evidence(
        session, 1, [], 12, "先补 agent-interview 的租约续期静默失败 这条防线", online_wss=True,
    )
    assert not any(s["kind"] == "scope_gap" for s in sources)
    assert any(s["kind"] == "project_profile" and "python" in s["text"] for s in sources)


@pytest.mark.asyncio
async def test_edge_project_offline_emits_honest_edge_offline_gap_with_zh_label(monkeypatch):
    monkeypatch.setenv("STUDY_PROJECT_ROOTS", "{}")
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[_edge_project(), None]))
    sources = await collect_project_evidence(
        session, 1, [], 12, "租约续期失败路径", online_wss=False,
    )
    gaps = [s for s in sources if s["kind"] == "scope_gap"]
    assert len(gaps) == 1
    assert gaps[0]["id"] == "P12:edge-offline"
    assert gaps[0]["label"] == "核验范围说明"
    assert "interviewbuddy daemon start" in gaps[0]["text"]
    assert "未绑定本地目录" not in gaps[0]["text"]


def test_extract_and_merge_edge_query_evidence_clears_superseded_gaps_and_updates_trace():
    raw_out = {
        "ok": True,
        "status": "ok",
        "workflow": "edge_code",
        "action": "query_evidence",
        "transport": "wss",
        "repo": "agent-interview",
        "citations": [
            {
                "path": "server/app/domains/study/chat/generation_lifecycle.py",
                "line_start": 25,
                "line_end": 37,
                "symbol": "_keep_generation_lease",
                "claim": "续期失败仅写 warning 且 publish 返回 False 直接 return",
                "excerpt": "async def _keep_generation_lease(...):\n    ...",
            }
        ],
    }
    extracted = extract_tool_evidence_sources("run_workflow", raw_out, project_id=12)
    assert len(extracted) == 1
    assert extracted[0]["kind"] == "project_code"
    assert extracted[0]["provenance"] == "repository_observation"
    assert extracted[0]["path"] == "server/app/domains/study/chat/generation_lifecycle.py"
    assert (extracted[0]["line_start"], extracted[0]["line_end"]) == (25, 37)

    existing = [
        {"kind": "scope_gap", "id": "P12:no-matches", "label": "核验范围说明", "text": "no matches", "provenance": "scope_limitation"},
        {"kind": "scope_gap", "id": "P12:no-checkout", "label": "核验范围说明", "text": "no checkout", "provenance": "scope_limitation"},
        {"kind": "scope_gap", "id": "P12:no-analysis", "label": "核验范围说明", "text": "no analysis", "provenance": "scope_limitation"},
        {"kind": "scope_gap", "id": "P12:stale-analysis", "label": "核验范围说明", "text": "stale", "provenance": "scope_limitation"},
        {"kind": "project_profile", "id": 12, "label": "项目资料", "text": "python", "provenance": "user_statement"},
    ]
    merged, changed = merge_react_evidence_sources(existing, extracted, project_id=12)
    assert changed is True
    ids = [s["id"] for s in merged]
    assert "P12:no-matches" not in ids
    assert "P12:no-checkout" not in ids
    assert "P12:no-analysis" not in ids
    assert "P12:stale-analysis" in ids
    assert merged[-1]["kind"] == "project_code"

    trace = {
        "evidence": {"status": "not_required", "code_files": 0},
        "conditional_workflow": {"signals": {"code_span_count": 0, "scope_gap_count": 3}},
    }
    update_evidence_telemetry(trace, merged)
    assert trace["evidence"] == {"status": "code_with_version_gap", "code_files": 1}
    assert trace["conditional_workflow"]["signals"]["code_span_count"] == 1
    assert trace["conditional_workflow"]["signals"]["scope_gap_count"] == 1


def test_extract_tool_evidence_sources_handles_code_read_slices_and_ignores_errors():
    assert extract_tool_evidence_sources("run_workflow", {"ok": False, "status": "error", "workflow": "edge_code", "action": "query_evidence"}) == []
    slices_out = {
        "ok": True,
        "status": "ok",
        "transport": "wss",
        "slices": [
            {"path": "src/a.py", "start_line": 10, "end_line": 20, "symbol": "run", "content": "10: def run(): pass"},
            {"path": "src/missing.py", "found": False, "content": ""},
            {"path": "src/redacted.py", "excerpt_omitted": True, "content": "secret"},
        ],
    }
    extracted = extract_tool_evidence_sources("code_read_slices", slices_out, project_id=7)
    assert len(extracted) == 1
    assert extracted[0]["path"] == "src/a.py"
    assert extracted[0]["revision"] == "edge-live"


@pytest.mark.asyncio
async def test_react_loop_collects_evidence_sources_after_self_healed_edge_query(monkeypatch):
    """Mirror chat/448: Round 1 edge_code.query_evidence errors, Round 2 succeeds and populates outcome.evidence_sources."""
    from app.ai.harness.loop import react as react_mod
    from app.ai.harness.tools.registry import AgentToolSpec, StrictToolArgs

    class _FakeWfArgs(StrictToolArgs):
        workflow: str
        action: str
        params: dict = {}

    call_idx = {"n": 0}

    async def _fake_wf_handler(session, ctx, args):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return {"ok": False, "status": "error", "error_code": "EVIDENCE_FINALIZE_FAILED", "message": "FINALIZE_TIMEOUT"}
        return {
            "ok": True,
            "status": "ok",
            "workflow": "edge_code",
            "action": "query_evidence",
            "transport": "wss",
            "repo": "agent-interview",
            "citations": [
                {
                    "path": "server/app/domains/study/chat/generation_lifecycle.py",
                    "line_start": 25,
                    "line_end": 37,
                    "symbol": "_keep_generation_lease",
                    "claim": "续期失败仅写 warning",
                    "excerpt": "async def _keep_generation_lease(): ...",
                }
            ],
        }

    fake_spec = AgentToolSpec(
        name="run_workflow",
        description="fake workflow",
        args_model=_FakeWfArgs,
        side_effect_level="PROPOSAL_WRITE",
        handler=_fake_wf_handler,
    )
    monkeypatch.setattr(react_mod, "get_agent_tool_registry", lambda **kw: {"run_workflow": fake_spec})

    class _DummySessionCtx:
        async def __aenter__(self):
            return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

        async def __aexit__(self, *exc):
            return False

    initial = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(
            ToolCallItem(
                id="tc_1",
                name="run_workflow",
                arguments='{"workflow":"edge_code","action":"query_evidence","params":{"repo":"agent-interview","question":"q1"}}',
            ),
        ),
    )
    followup_round2 = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(
            ToolCallItem(
                id="tc_2",
                name="run_workflow",
                arguments='{"workflow":"edge_code","action":"query_evidence","params":{"repo":"agent-interview","question":"q2"}}',
            ),
        ),
    )
    final_stop = LLMCallResult(ok=True, content="已在 generation_lifecycle.py L25-37 确认。", tool_calls=())
    llm_replies = [followup_round2, final_stop]

    async def _llm_caller(msgs, tools, tool_choice, round_no):
        return llm_replies.pop(0)

    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "先补租约续期失败防线"}],
        tools=[{"type": "function", "function": {"name": "run_workflow"}}],
        llm_caller=_llm_caller,
        session_factory=lambda: _DummySessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=448, message_id=2816, project_id=12),
        budget=BoundedReActBudget(max_rounds=5, max_tool_calls=6),
    )
    assert outcome.stop_reason == "completed"
    assert len(outcome.evidence_sources) == 1
    assert outcome.evidence_sources[0]["path"] == "server/app/domains/study/chat/generation_lifecycle.py"
    assert outcome.evidence_sources[0]["line_start"] == 25
    assert outcome.evidence_sources[0]["line_end"] == 37


@pytest.mark.asyncio
async def test_turn_runner_persists_merged_react_evidence_sources_on_completed():
    """Verify run_turn merges react_outcome.evidence_sources, clears superseded gaps, updates trace, and saves sources."""
    import time
    from app.ai.harness.loop.react_helpers import BoundedReActOutcome
    from app.ai.harness.loop.turn_runner import TurnDomainHooks, TurnStopReason, run_turn

    saved_calls: list[tuple[str, dict]] = []

    async def _fake_save(stage, **kwargs):
        saved_calls.append((stage, kwargs))

    async def _fake_fail(*args, **kwargs):
        raise AssertionError(f"unexpected fail: {args} {kwargs}")

    initial_res = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(
            ToolCallItem(id="tc_1", name="run_workflow", arguments='{"workflow":"edge_code","action":"query_evidence","params":{"question":"lease"}}'),
        ),
        usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
    )
    final_res = LLMCallResult(
        ok=True,
        content="已在 generation_lifecycle.py L25-37 确认。",
        tool_calls=(),
        usage={"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240},
    )

    async def _fake_stream(*args, **kwargs):
        return initial_res, []

    async def _fake_react_turn(*args, **kwargs):
        ev = extract_tool_evidence_sources(
            "run_workflow",
            {
                "ok": True,
                "status": "ok",
                "workflow": "edge_code",
                "action": "query_evidence",
                "transport": "wss",
                "repo": "agent-interview",
                "citations": [
                    {
                        "path": "server/app/domains/study/chat/generation_lifecycle.py",
                        "line_start": 25,
                        "line_end": 37,
                        "symbol": "_keep_generation_lease",
                        "claim": "续期失败仅写 warning",
                        "excerpt": "async def _keep_generation_lease(): ...",
                    }
                ],
            },
            project_id=12,
        )
        outcome = BoundedReActOutcome(
            final_result=final_res,
            final_text=final_res.content,
            rounds_used=1,
            tool_calls_executed=1,
            total_tokens_used=240,
            stop_reason="completed",
            evidence_sources=ev,
        )
        return outcome, [], [], [], final_res.content

    candidate = SimpleNamespace(
        tier="flash",
        config={"provider": "custom", "model": "deepseek-v4-flash"},
        model="deepseek-v4-flash",
        context=32000,
        output_tokens=4000,
        capabilities={"stream", "text"},
        missing_capabilities=lambda req: [],
    )
    ports = SimpleNamespace(
        resolve_llm_config=AsyncMock(return_value={"provider": "custom", "model": "deepseek-v4-flash"}),
        resolve_runtime_prefs=AsyncMock(return_value={"effective_max_output_tokens": 4000}),
        create_llm_adapter=lambda: SimpleNamespace(),
        resolve_session_tools=lambda turn, *a, **kw: ([{"type": "function", "function": {"name": "run_workflow"}}], "fp1"),
        build_tool_session_factory=lambda: None,
        make_cancel_check=lambda **kw: AsyncMock(return_value=False),
        has_active_stream=lambda mid: False,
        publish_live_snapshot=lambda mid, snap: None,
        record_model_call=AsyncMock(),
    )
    hooks = TurnDomainHooks(
        tutoring_profiles_fn=lambda base, settings, mode, intent: ([candidate], {}),
        fit_messages_fn=lambda data, q, system, ctx_len, **kw: [{"role": "system", "content": system}, {"role": "user", "content": q}],
        messages_tokens_fn=lambda msgs, **kw: 200,
        run_stream_attempt_fn=_fake_stream,
        execute_react_turn_fn=_fake_react_turn,
    )
    turn = {
        "mode": "auto",
        "intent": SimpleNamespace(
            role="coach",
            required_capabilities=set(),
            preferred_capabilities=set(),
            preferred_tier="flash",
            reasons=(),
            specialties=set(),
            evidence="not_required",
            code_files=0,
            project_turn=False,
        ),
        "artifact": None,
        "question": "先补租约续期静默失败防线",
        "project_id": 12,
        "sources": [
            {"kind": "scope_gap", "id": "P12:no-checkout", "label": "核验范围说明", "text": "未绑定", "provenance": "scope_limitation"},
            {"kind": "project_profile", "id": 12, "label": "项目资料", "text": "python", "provenance": "user_statement"},
        ],
        "prior": None,
        "coach": {"mode": "auto"},
        "request_data": {"skill_ids": []},
        "proactive_diagram": False,
        "message_id": 2816,
        "attempt": 1,
        "instruction": "coach",
        "row": SimpleNamespace(id=448, workspace_id=1, context={}),
        "submitted_at": time.monotonic(),
    }
    trace = {
        "latency": {},
        "calls": [],
        "preferred_tier": "flash",
        "reason": "",
        "evidence": {"status": "not_required", "code_files": 0},
        "conditional_workflow": {"signals": {"code_span_count": 0, "scope_gap_count": 1}},
    }
    settings = SimpleNamespace(
        study_output_budget=4000,
        study_attempt_timeout_seconds=60.0,
        study_first_content_timeout_seconds=30.0,
    )

    stop = await run_turn(
        turn, settings, time.monotonic() + 120.0, trace, _fake_save, _fake_fail, "zh-CN",
        ports=ports, hooks=hooks,
    )
    assert stop == TurnStopReason.COMPLETED
    completed = [kw for st, kw in saved_calls if st == "completed"]
    assert len(completed) == 1
    persisted_sources = completed[0].get("sources")
    assert isinstance(persisted_sources, list)
    assert any(
        s["kind"] == "project_code" and s["path"] == "server/app/domains/study/chat/generation_lifecycle.py"
        for s in persisted_sources
    )
    assert not any(s["id"] == "P12:no-checkout" for s in persisted_sources)
    assert trace["evidence"] == {"status": "code_available", "code_files": 1}
    assert trace["conditional_workflow"]["signals"] == {"code_span_count": 1, "scope_gap_count": 0}


def test_evidence_sync_hardening_malformed_empty_doc_only_and_project_scoping():
    from app.ai.harness.loop.evidence_sync import (
        merge_react_evidence_with_index_map,
        remap_block_source_indices,
    )

    # Malformed non-list citations/slices & inf/unhashable line numbers never raise
    assert extract_tool_evidence_sources("run_workflow", {"ok": True, "workflow": "edge_code", "action": "query_evidence", "citations": {"bad": 1}}) == []
    assert extract_tool_evidence_sources("run_workflow", {"ok": True, "workflow": "edge_code", "action": "query_evidence", "citations": 123}) == []
    assert extract_tool_evidence_sources("code_read_slices", {"ok": True, "slices": {"bad": 1}}) == []
    # Empty claim + empty excerpt must be dropped rather than fabricating path:ls-le
    assert extract_tool_evidence_sources(
        "run_workflow",
        {"ok": True, "workflow": "edge_code", "action": "query_evidence", "citations": [{"path": "a.py", "line_start": float("inf"), "line_end": [1]}]},
    ) == []
    # Valid citation with non-numeric/inf line_start safely coerces to >= 1
    coerced = extract_tool_evidence_sources(
        "run_workflow",
        {"ok": True, "workflow": "edge_code", "action": "query_evidence", "citations": [{"path": "a.py", "line_start": float("inf"), "line_end": [1], "claim": "ok"}]},
    )
    assert len(coerced) == 1 and coerced[0]["line_start"] == 1 and coerced[0]["line_end"] == 1

    # Doc-only (.md) slice does NOT strip :no-matches code gap or claim code_files > 0
    doc_src = extract_tool_evidence_sources(
        "code_read_slices",
        {"ok": True, "transport": "snapshot", "slices": [{"path": "README.md", "start_line": 1, "end_line": 5, "content": "# doc"}]},
    )
    existing = [
        {"kind": "scope_gap", "id": "P12:no-matches", "text": "no code", "provenance": "scope_limitation"},
        {"kind": "scope_gap", "id": "P99:no-checkout", "text": "other project", "provenance": "scope_limitation"},
        {"kind": "project_profile", "id": 12, "text": "python", "provenance": "user_statement"},
    ]
    merged_doc, changed_doc, map_doc = merge_react_evidence_with_index_map(existing, doc_src, project_id=12)
    assert changed_doc is True
    assert any(s["id"] == "P12:no-matches" for s in merged_doc)
    assert map_doc == {0: 0, 1: 1, 2: 2}

    # Live code for project 12 strips P12 gaps but preserves P99 gaps and remaps visual block indices accurately
    code_src = extract_tool_evidence_sources(
        "run_workflow",
        {
            "ok": True,
            "workflow": "edge_code",
            "action": "query_evidence",
            "transport": "wss",
            "citations": [{"path": "src/app.py", "line_start": 1, "line_end": 10, "claim": "verified"}],
        },
        project_id=12,
    )
    merged_code, changed_code, idx_map = merge_react_evidence_with_index_map(existing, code_src, project_id=12)
    assert changed_code is True
    assert not any(s["id"] == "P12:no-matches" for s in merged_code)
    assert any(s["id"] == "P99:no-checkout" for s in merged_code)
    # Index 2 (project_profile) shifted to index 1; index 0 (stripped gap) dropped; new project_code appended at index 2
    assert idx_map == {1: 0, 2: 1}
    assert merged_code[1]["kind"] == "project_profile"
    assert merged_code[2]["kind"] == "project_code"

    remapped = remap_block_source_indices(
        [
            {"type": "diagram", "basis": "teaching", "sources": [2, 0]},
            {"type": "metric_chart", "points": [["QPS", 3200, 2, ["qps"]]]},
        ],
        idx_map,
    )
    assert remapped[0]["sources"] == [1]
    assert remapped[1]["points"][0][2] == 1


@pytest.mark.asyncio
async def test_turn_runner_remaps_visual_indices_and_keeps_sources_updated_across_artifact_repair():
    """P1 regression: diagram citing pre-ReAct non-code source never shifts onto new project_code, and artifact_repair retry still persists sources."""
    import time
    from app.ai.harness.loop.react_helpers import BoundedReActOutcome
    from app.ai.harness.loop.turn_runner import TurnDomainHooks, TurnStopReason, run_turn
    from app.domains.study.source_verification import sanitize_block_code_provenance

    saved_calls: list[tuple[str, dict]] = []

    async def _fake_save(stage, **kwargs):
        saved_calls.append((stage, kwargs))

    async def _fake_fail(*args, **kwargs):
        raise AssertionError(f"unexpected fail: {args} {kwargs}")

    attempt_no = {"n": 0}

    async def _fake_stream(*args, **kwargs):
        attempt_no["n"] += 1
        if attempt_no["n"] == 1:
            return (
                LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=(ToolCallItem(id="tc_1", name="run_workflow", arguments='{"workflow":"edge_code","action":"query_evidence","params":{"question":"lease"}}'),),
                    usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                ),
                [],
            )
        # Attempt 2 (artifact_repair): returns fenced diagram citing profile at index 0 (already merged) without re-running tools
        return (
            LLMCallResult(
                ok=True,
                content="修复后的图表回答。",
                tool_calls=(),
                usage={"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
            ),
            [],
        )

    async def _fake_react_turn(*args, **kwargs):
        ev = extract_tool_evidence_sources(
            "run_workflow",
            {
                "ok": True,
                "status": "ok",
                "workflow": "edge_code",
                "action": "query_evidence",
                "transport": "wss",
                "repo": "agent-interview",
                "citations": [
                    {
                        "path": "server/app/domains/study/chat/generation_lifecycle.py",
                        "line_start": 25,
                        "line_end": 37,
                        "symbol": "_keep_generation_lease",
                        "claim": "续期失败仅写 warning",
                    }
                ],
            },
            project_id=12,
        )
        # Emit a non-diagram block citing pre-ReAct index 1 (project_profile) so attempt 1 triggers artifact_repair for artifact="diagram"
        tool_blk = {"id": "b1", "type": "table", "title": "对比", "sources": [1]}
        outcome = BoundedReActOutcome(
            final_result=LLMCallResult(ok=True, content="初稿", tool_calls=()),
            final_text="初稿",
            rounds_used=1,
            tool_calls_executed=1,
            total_tokens_used=200,
            stop_reason="completed",
            visual_blocks=[tool_blk],
            evidence_sources=ev,
        )
        return outcome, [tool_blk], [], [], "初稿"

    def _fake_extract_blocks(text, src_list):
        if attempt_no["n"] == 2:
            return text, [{"id": "d2", "type": "diagram", "basis": "teaching", "sources": [0]}]
        return text, []

    candidate = SimpleNamespace(
        tier="flash",
        identity=("custom", "deepseek-v4-flash"),
        config={"provider": "custom", "model": "deepseek-v4-flash"},
        model="deepseek-v4-flash",
        context=32000,
        output_tokens=4000,
        capabilities={"stream", "text"},
        missing_capabilities=lambda req: [],
    )
    ports = SimpleNamespace(
        resolve_llm_config=AsyncMock(return_value={"provider": "custom", "model": "deepseek-v4-flash"}),
        resolve_runtime_prefs=AsyncMock(return_value={"effective_max_output_tokens": 4000}),
        create_llm_adapter=lambda: SimpleNamespace(),
        resolve_session_tools=lambda turn, *a, **kw: ([{"type": "function", "function": {"name": "run_workflow"}}], "fp1"),
        build_tool_session_factory=lambda: None,
        make_cancel_check=lambda **kw: AsyncMock(return_value=False),
        has_active_stream=lambda mid: False,
        publish_live_snapshot=lambda mid, snap: None,
        record_model_call=AsyncMock(),
    )
    hooks = TurnDomainHooks(
        tutoring_profiles_fn=lambda base, settings, mode, intent: ([candidate], {}),
        fit_messages_fn=lambda data, q, system, ctx_len, **kw: [{"role": "system", "content": system}, {"role": "user", "content": q}],
        messages_tokens_fn=lambda msgs, **kw: 200,
        extract_blocks_fn=_fake_extract_blocks,
        sanitize_block_provenance_fn=sanitize_block_code_provenance,
        run_stream_attempt_fn=_fake_stream,
        execute_react_turn_fn=_fake_react_turn,
    )
    turn = {
        "mode": "auto",
        "intent": SimpleNamespace(
            role="coach",
            required_capabilities=set(),
            preferred_capabilities=set(),
            preferred_tier="flash",
            reasons=(),
            specialties=set(),
            evidence="not_required",
            code_files=0,
            project_turn=False,
        ),
        "artifact": "diagram",
        "question": "画图解释租约续期失败",
        "project_id": 12,
        "sources": [
            {"kind": "scope_gap", "id": "P12:no-checkout", "label": "核验范围说明", "text": "未绑定", "provenance": "scope_limitation"},
            {"kind": "project_profile", "id": 12, "label": "项目资料", "text": "python", "provenance": "user_statement"},
        ],
        "prior": None,
        "coach": {"mode": "auto"},
        "request_data": {"skill_ids": []},
        "proactive_diagram": False,
        "message_id": 2816,
        "attempt": 1,
        "instruction": "coach",
        "row": SimpleNamespace(id=448, workspace_id=1, context={}),
        "submitted_at": time.monotonic(),
    }
    trace = {
        "latency": {},
        "calls": [],
        "preferred_tier": "flash",
        "reason": "",
        "evidence": {"status": "not_required", "code_files": 0},
        "conditional_workflow": {"signals": {"code_span_count": 0, "scope_gap_count": 1}},
    }
    settings = SimpleNamespace(
        study_output_budget=4000,
        study_attempt_timeout_seconds=60.0,
        study_first_content_timeout_seconds=30.0,
        study_relay_same_upstream=False,
    )

    stop = await run_turn(
        turn, settings, time.monotonic() + 120.0, trace, _fake_save, _fake_fail, "zh-CN",
        ports=ports, hooks=hooks,
    )
    assert stop == TurnStopReason.COMPLETED
    assert attempt_no["n"] == 2  # artifact_repair triggered on attempt 1 -> completed on attempt 2
    completed = [kw for st, kw in saved_calls if st == "completed"]
    assert len(completed) == 1
    persisted_sources = completed[0].get("sources")
    assert isinstance(persisted_sources, list)
    # Profile stayed at index 0, newly fetched project_code appended at index 1
    assert persisted_sources[0]["kind"] == "project_profile"
    assert persisted_sources[1]["kind"] == "project_code"
    # Diagram citing index 0 (profile) must NOT falsely get code provenance badge
    diag = turn["coach"]["blocks"][0]
    assert diag["sources"] == [0]
    assert diag.get("code_provenance") != "verified_code"


