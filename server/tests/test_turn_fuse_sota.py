"""Unit tests for Scheme A: SOTA TurnFuse outer token scaling, timeout alignment, and context-scaled ToolOutputBudget."""
from __future__ import annotations

import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.ai.harness.context.masking import (
    BASE_REACT_TOOL_BUDGET,
    EVIDENCE_TOOL_OUTPUT_BUDGET,
    ToolOutputBudget,
    bound_tool_output,
    derive_tool_output_budget,
    extract_provenance_from_output,
    format_provenance_ref,
    resolve_tool_output_budget,
)
from app.ai.harness.context.untrusted_envelope import source_json
from app.ai.harness.loop import (
    DEFAULT_MAX_SCALED_OUTER_TOKENS,
    DEFAULT_OUTER_MAX_TOTAL_TOKENS,
    DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS,
    PER_TOOL_OUTPUT_BUDGET,
    BoundedReActBudget,
    BoundedReActOutcome,
    TurnFuse,
    execute_react_turn,
    execute_single_agent_tool,
    run_bounded_react_loop,
)
from app.ai.harness.subagents.tree_budget import TreeBudget
from app.ai.harness.tools import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.config import Settings


def test_turn_fuse_tree_budget_and_config_single_source_of_truth():
    assert DEFAULT_OUTER_MAX_TOTAL_TOKENS == 600_000
    assert DEFAULT_MAX_SCALED_OUTER_TOKENS == 2_000_000
    assert TreeBudget().max_tokens == DEFAULT_OUTER_MAX_TOTAL_TOKENS
    assert BoundedReActBudget().max_total_tokens == DEFAULT_OUTER_MAX_TOTAL_TOKENS
    assert PER_TOOL_OUTPUT_BUDGET == BASE_REACT_TOOL_BUDGET
    assert DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS == 90.0

    # Preserves PR #476's 180s default TTFT/stream-idle guard for slow reasoning models
    clean_settings = Settings(_env_file=None)
    assert clean_settings.study_first_content_timeout_seconds == 180


def test_turn_fuse_effective_max_total_tokens_scales_monotonically_with_context_window():
    now = time.monotonic()
    default_fuse = TurnFuse(wall_deadline=now + 600.0)
    assert default_fuse.effective_max_total_tokens(None) == 600_000
    assert default_fuse.effective_max_total_tokens(0) == 600_000
    assert default_fuse.effective_max_total_tokens(-10) == 600_000
    assert default_fuse.effective_max_total_tokens(True) == 600_000  # type: ignore[arg-type]
    assert default_fuse.effective_max_total_tokens(64_000) == 600_000
    assert default_fuse.effective_max_total_tokens(128_000) == 600_000
    assert default_fuse.effective_max_total_tokens(200_000) == 800_000
    assert default_fuse.effective_max_total_tokens(1_000_000) == DEFAULT_MAX_SCALED_OUTER_TOKENS

    # Explicit higher fuse is preserved even above the scaled cap
    high_fuse = TurnFuse(wall_deadline=now + 600.0, max_total_tokens=3_000_000)
    assert high_fuse.effective_max_total_tokens(1_000_000) == 3_000_000

    # Explicit tighter fuse is respected and never exceeds default fuse even for ultra-wide context windows
    tight_fuse = TurnFuse(wall_deadline=now + 600.0, max_total_tokens=50_000)
    assert tight_fuse.effective_max_total_tokens(None) == 50_000
    assert tight_fuse.effective_max_total_tokens(32_000) == 50_000
    assert tight_fuse.effective_max_total_tokens(128_000) == 128_000
    assert tight_fuse.effective_max_total_tokens(3_000_000) == DEFAULT_MAX_SCALED_OUTER_TOKENS
    assert tight_fuse.effective_max_total_tokens(3_000_000) <= default_fuse.effective_max_total_tokens(3_000_000)


def test_derive_tool_output_budget_scales_monotonically_with_context_window():
    assert derive_tool_output_budget(None) == BASE_REACT_TOOL_BUDGET
    assert derive_tool_output_budget(0) == BASE_REACT_TOOL_BUDGET
    assert derive_tool_output_budget(-1) == BASE_REACT_TOOL_BUDGET
    assert derive_tool_output_budget(True) == BASE_REACT_TOOL_BUDGET  # type: ignore[arg-type]
    assert derive_tool_output_budget(32_000) == BASE_REACT_TOOL_BUDGET

    b64 = derive_tool_output_budget(64_000)
    b128 = derive_tool_output_budget(128_000)
    b160 = derive_tool_output_budget(160_000)
    b200 = derive_tool_output_budget(200_000)

    assert b64.max_chars == 12_000
    assert b128.max_chars == 20_000
    assert b160 == EVIDENCE_TOOL_OUTPUT_BUDGET
    assert b200 == EVIDENCE_TOOL_OUTPUT_BUDGET

    for b in (BASE_REACT_TOOL_BUDGET, b64, b128, b160, b200):
        assert b.head_lines + b.tail_lines < b.max_lines

    assert BASE_REACT_TOOL_BUDGET.max_chars < b64.max_chars < b128.max_chars < b160.max_chars

    # resolve_tool_output_budget never shrinks below a caller's larger default_budget
    huge = ToolOutputBudget(max_chars=32_000, max_lines=700, head_lines=500, tail_lines=150)
    assert resolve_tool_output_budget("get_resource", {"kind": "note"}, default_budget=huge) == huge


def test_bound_tool_output_pagination_hints_and_edge_cases():
    # 1. Multi-line raw text line-truncation includes exact next_start_line and omitted range
    lines = [f"line {i}: value={i}" for i in range(10, 310)]
    obs = bound_tool_output(
        "\n".join(lines),
        path="server/app/demo.py",
        start_line=10,
        end_line=309,
        budget=ToolOutputBudget(max_chars=8_000, max_lines=60, head_lines=35, tail_lines=15),
    )
    assert obs.truncated is True
    assert obs.content.count("tool_output_truncated:") == 1
    assert "ref=server/app/demo.py#L10-L309" in obs.content
    assert "next_start_line=45 (omitted L45-L294)" in obs.content
    assert "do NOT attribute unseen details" in obs.content
    assert len(obs.content) <= 8_000

    # 2. Dual trigger (both orig_lines > max_lines AND candidate > max_chars):
    #    MUST emit a SINGLE clean marker (no duplicate/chopped markers) and non-skipping next_start_line
    mixed_lines = [f"H{i:03d}: short" for i in range(1, 21)] + [f"T{i:03d}: " + ("z" * 40) for i in range(21, 301)]
    dual_obs = bound_tool_output(
        "\n".join(mixed_lines),
        path="server/app/mixed.py",
        start_line=1,
        end_line=300,
        budget=ToolOutputBudget(max_chars=1_200, max_lines=60, head_lines=10, tail_lines=40),
    )
    assert dual_obs.truncated is True
    assert len(dual_obs.content) <= 1_200
    assert dual_obs.content.count("tool_output_truncated:") == 1
    m_dual = re.search(r"next_start_line=(\d+)", dual_obs.content)
    assert m_dual is not None
    dual_next = int(m_dual.group(1))
    head_before_marker = dual_obs.content.split("...[tool_output_truncated:")[0]
    assert f"T{dual_next - 1:03d}:" in head_before_marker or f"H{dual_next - 1:03d}:" in head_before_marker

    # 3. Long ref (>260 chars notice): char-truncation next_start_line NEVER overshoots past actual head
    long_lines = [f"L{i:03d}: " + ("x" * 18) for i in range(1, 201)]
    long_ref_obs = bound_tool_output(
        "\n".join(long_lines),
        source_id="SRC-1234567890",
        path="server/app/ai/harness/subagents/project_deep_dive_controller.py",
        start_line=1,
        end_line=200,
        budget=ToolOutputBudget(max_chars=1_000, max_lines=500, head_lines=300, tail_lines=100),
    )
    assert long_ref_obs.truncated is True
    assert len(long_ref_obs.content) <= 1_000
    assert long_ref_obs.content.count("tool_output_truncated:") == 1
    m_long = re.search(r"next_start_line=(\d+)", long_ref_obs.content)
    assert m_long is not None
    next_ln = int(m_long.group(1))
    shown_head = long_ref_obs.content.split("...[tool_output_truncated:")[0]
    # Every line strictly before next_start_line must actually appear in the shown head (zero skipped lines)
    assert f"L{next_ln - 1:03d}:" in shown_head
    assert next_ln <= 200

    # 4. Single-line JSON output containing escaped literal `\n` strings does NOT falsely inflate next_start_line
    escaped_code_lines = [f'L{i:03d}: s = "a\\nb\\nc\\nd"  # line {i}' for i in range(1, 121)]
    slice_payload = {
        "ok": True,
        "slices": [
            {
                "path": "server/app/ai/harness/loop/turn_fuse.py",
                "start_line": 1,
                "end_line": 120,
                "content": "\n".join(escaped_code_lines),
            }
        ],
    }
    prov = extract_provenance_from_output(slice_payload)
    assert prov == {
        "source_id": None,
        "path": "server/app/ai/harness/loop/turn_fuse.py",
        "start_line": 1,
        "end_line": 120,
    }
    json_obs = bound_tool_output(
        source_json(slice_payload),
        **prov,
        budget=ToolOutputBudget(max_chars=1_200, max_lines=50, head_lines=30, tail_lines=10),
    )
    assert json_obs.truncated is True
    assert len(json_obs.content) <= 1_200
    assert "ref=server/app/ai/harness/loop/turn_fuse.py#L1-L120" in json_obs.content
    m_json = re.search(r"next_start_line=(\d+)", json_obs.content)
    assert m_json is not None
    json_next = int(m_json.group(1))
    json_head = json_obs.content.split("...[tool_output_truncated:")[0]
    assert f"L{json_next - 1:03d}:" in json_head
    assert json_next <= 20  # Must NOT inflate to 40+ from escaped \\n string literals!

    # 5. Disjoint same-file slices keep `path` without fabricating a bridged start_line..end_line range
    disjoint = extract_provenance_from_output({
        "slices": [
            {"path": "a.py", "start_line": 1, "end_line": 20},
            {"path": "a.py", "start_line": 200, "end_line": 260},
        ]
    })
    assert disjoint == {"source_id": None, "path": "a.py", "start_line": None, "end_line": None}

    # 6. Multi-file slices stay unambiguous (do not attach a single-file path)
    multi = extract_provenance_from_output({
        "slices": [
            {"path": "a.py", "start_line": 1, "end_line": 10},
            {"path": "b.py", "start_line": 1, "end_line": 10},
        ]
    })
    assert multi["path"] is None

    # 7. Boolean start_line/end_line never render `#LTrue` in ref or bogus `next_start_line`
    assert format_provenance_ref(path="a.py", start_line=True, end_line=False) == "a.py"  # type: ignore[arg-type]
    bool_obs = bound_tool_output(
        "\n".join(lines),
        path="a.py",
        start_line=True,  # type: ignore[arg-type]
        end_line=False,  # type: ignore[arg-type]
        budget=ToolOutputBudget(max_chars=2_000, max_lines=20, head_lines=10, tail_lines=5),
    )
    assert "#LTrue" not in bool_obs.content
    assert "next_start_line=" not in bool_obs.content

    # 8. Line truncation with inconsistent small end_line never emits next_start_line > end_line
    small_end_obs = bound_tool_output(
        "\n".join(f"row {i}" for i in range(1, 101)),
        path="a.py",
        start_line=10,
        end_line=20,
        budget=ToolOutputBudget(max_chars=8_000, max_lines=50, head_lines=30, tail_lines=10),
    )
    assert "next_start_line=" not in small_end_obs.content


class _DummyArgs(StrictToolArgs):
    key: str = "x"


class _DummySessionCM:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def commit(self):
        return None

    async def rollback(self):
        return None


@pytest.mark.asyncio
async def test_execute_single_agent_tool_respects_scaled_tool_output_budget():
    payload_text = "\n".join(f"L{i:03d}: " + ("a" * 45) for i in range(1, 281))  # ~14,500 chars

    async def _handler(_session, _ctx, _args):
        return {"ok": True, "path": "src/big.py", "start_line": 1, "end_line": 280, "content": payload_text}

    registry = {
        "dummy_read": AgentToolSpec(
            name="dummy_read",
            description="Read dummy payload",
            args_model=_DummyArgs,
            side_effect_level="READ_ONLY",
            handler=_handler,
        )
    }
    ctx = AgentToolContext(workspace_id=1, session_id=1, message_id=1)

    # Under default 8k budget, 14.5k payload is truncated with pagination hint
    wire_8k, step_8k, _ = await execute_single_agent_tool(
        _DummySessionCM,
        ctx,
        tc_id="tc-1",
        tc_name="dummy_read",
        tc_arguments={"key": "x"},
        round_no=1,
        registry=registry,
        budget=BoundedReActBudget(),
    )
    assert step_8k.truncated is True
    assert len(wire_8k["content"]) <= BASE_REACT_TOOL_BUDGET.max_chars
    assert "next_start_line=" in wire_8k["content"]

    # Under 128k-derived 20k budget, the same 14.5k payload passes through untruncated
    wire_20k, step_20k, _ = await execute_single_agent_tool(
        _DummySessionCM,
        ctx,
        tc_id="tc-2",
        tc_name="dummy_read",
        tc_arguments={"key": "x"},
        round_no=1,
        registry=registry,
        budget=BoundedReActBudget(tool_output_budget=derive_tool_output_budget(128_000)),
    )
    assert step_20k.truncated is False
    assert "tool_output_truncated" not in wire_20k["content"]


@pytest.mark.asyncio
async def test_execute_react_turn_wires_context_scaled_fuse_and_settings_fallback():
    captured_budget: list[BoundedReActBudget] = []

    async def _fake_react_loop(**kwargs):
        captured_budget.append(kwargs["budget"])
        return BoundedReActOutcome(
            final_result=LLMCallResult(ok=True, content="done"),
            final_text="done",
            rounds_used=1,
            tool_calls_executed=0,
            total_tokens_used=100,
            stop_reason="completed",
        )

    fake_ports = SimpleNamespace(
        build_tool_session_factory=lambda: _DummySessionCM,
        has_active_stream=lambda _mid: False,
        publish_live_snapshot=lambda _mid, _snap: None,
        publish_live_delta=None,
        make_cancel_check=None,
    )
    fake_turn = {
        "row": SimpleNamespace(id=1, workspace_id=1),
        "artifact": "chat",
        "request_data": {},
        "coach": {},
    }
    fake_selected = SimpleNamespace(tier="strong", context=200_000, output_tokens=8_000)
    fake_settings = SimpleNamespace(
        web_search_max_calls_per_turn=None,
        study_first_content_timeout_seconds=180,
        subagent_max_concurrent=5,
    )
    initial = LLMCallResult(
        ok=True,
        content="",
        tool_calls=[ToolCallItem(id="c1", name="code_list_tree", arguments="{}")],
    )

    async def _noop_save():
        return None

    with patch("app.ai.harness.loop.react_executor.run_bounded_react_loop", new=AsyncMock(side_effect=_fake_react_loop)):
        await execute_react_turn(
            turn=fake_turn,
            result=initial,
            messages=[{"role": "user", "content": "hi"}],
            call_tools=[],
            sources=[],
            text_only_request=False,
            message_id=1,
            attempt=1,
            index=0,
            selected=fake_selected,
            cfg={"provider": "qwen", "model": "qwen-max"},
            model="qwen-max",
            allowance=8_000,
            missing=[],
            deadline=time.monotonic() + 300.0,
            settings=fake_settings,
            adapter=SimpleNamespace(),
            trace={"calls": []},
            save=_noop_save,
            budget_ref=[8_000],
            ports=fake_ports,
        )

    assert len(captured_budget) == 1
    b = captured_budget[0]
    assert b.max_total_tokens == 800_000  # 200_000 * 4
    assert b.tool_output_budget == EVIDENCE_TOOL_OUTPUT_BUDGET
    assert b.max_concurrent_subagents == 5


@pytest.mark.asyncio
async def test_react_loop_scales_masker_watermark_with_tool_output_budget():
    """Verify ObservationMasker watermark scales with `tool_output_budget` so 128k models keep Prefix KV-Cache hot."""
    async def _run_with_budget(tool_budget: ToolOutputBudget) -> list[dict]:
        seen_msgs_round2: list[dict] = []
        call_no = 0

        async def _fake_llm(msgs, _tools, _tc, _round_no):
            nonlocal call_no
            call_no += 1
            if call_no == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=[ToolCallItem(id="c2", name="code_list_tree", arguments='{"path_prefix":"b"}')],
                )
            seen_msgs_round2.extend(msgs)
            return LLMCallResult(ok=True, content="final answer")

        async def _fake_exec(_sf, _ctx, *, tc_id, tc_name, round_no, **_kw):
            from app.ai.harness.loop.react_helpers import ReActStepRecord

            content = f"path=mod_{round_no}.py\n" + ("v" * 6_000)
            return (
                {"role": "tool", "tool_call_id": tc_id, "content": content},
                ReActStepRecord(
                    round_no=round_no,
                    tool_call_id=tc_id,
                    tool_name=tc_name,
                    side_effect_level="READ_ONLY",
                    status="ok",
                    elapsed_ms=1.0,
                ),
                None,
            )

        ctx = AgentToolContext(workspace_id=1, session_id=1, message_id=1)
        initial = LLMCallResult(
            ok=True,
            content="",
            tool_calls=[ToolCallItem(id="c1", name="code_list_tree", arguments='{"path_prefix":"a"}')],
        )
        await run_bounded_react_loop(
            initial_result=initial,
            base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
            tools=[{"type": "function", "function": {"name": "code_list_tree", "parameters": {"type": "object"}}}],
            llm_caller=_fake_llm,
            session_factory=_DummySessionCM,
            ctx=ctx,
            budget=BoundedReActBudget(tool_output_budget=tool_budget),
            tool_executor=_fake_exec,
        )
        return [m for m in seen_msgs_round2 if m.get("role") == "tool"]

    # Total obs = 12,000 chars across rounds 1 & 2:
    # - Under default 8k budget (watermark=8k), round 1 gets masked on round 2 LLM call
    tools_8k = await _run_with_budget(BASE_REACT_TOOL_BUDGET)
    assert tools_8k[0]["content"].startswith("[observation_masked ")

    # - Under 128k-derived 20k budget (watermark=20k), round 1 stays verbatim (KV-Cache hot!)
    tools_20k = await _run_with_budget(derive_tool_output_budget(128_000))
    assert not tools_20k[0]["content"].startswith("[observation_masked ")


def test_derive_observation_mask_watermark_and_keep_recent_scale_with_context():
    from app.ai.harness.context.masking import (
        derive_observation_keep_recent_rounds,
        derive_observation_mask_watermark_chars,
    )
    from app.ai.harness.subagents.runtime import build_subagent_react_budget

    assert derive_observation_mask_watermark_chars(None) == BASE_REACT_TOOL_BUDGET.max_chars
    assert derive_observation_mask_watermark_chars(32_000) == 24_000
    assert derive_observation_mask_watermark_chars(128_000, derive_tool_output_budget(128_000)) == 76_800
    assert derive_observation_mask_watermark_chars(256_000, derive_tool_output_budget(256_000)) == 153_600
    assert derive_observation_mask_watermark_chars(1_000_000, EVIDENCE_TOOL_OUTPUT_BUDGET) == 160_000
    assert derive_observation_keep_recent_rounds(None) == 1
    assert derive_observation_keep_recent_rounds(32_000) == 1
    assert derive_observation_keep_recent_rounds(64_000) == 2
    assert derive_observation_keep_recent_rounds(128_000) == 2

    sub_budget = build_subagent_react_budget(
        TreeBudget(max_tokens=192_000),
        cfg={"model": "qwen3.8-flash", "context_window": 128_000},
    )
    assert sub_budget.context_window_tokens == 128_000
    assert sub_budget.tool_output_budget == derive_tool_output_budget(128_000)


@pytest.mark.asyncio
async def test_epoch_persisted_compaction_keeps_subsequent_prefix_cache_hot_and_allows_evicted_reread():
    """S1 SOTA invariants:
    1. Once an Epoch compaction folds old rounds, placeholders are persisted into `working_messages`
       so subsequent rounds drop below the watermark and stay 100% append-only (zero per-round cache bust).
    2. A tool call whose observation was evicted by Epoch compaction is released from `seen_tool_signatures`
       for 1 bounded re-read instead of dying with `duplicate_or_rejected_round`, while a 2nd repeat is still blocked.
    """
    seen_tool_snapshots: list[list[str]] = []
    exec_log: list[str] = []

    async def _fake_exec(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, **_kw):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        exec_log.append(f"r{round_no}:{tc_id}:{tc_arguments}")
        body = f"path={tc_id}.py RRF_K=20\n" + ("x" * 5_200)
        return (
            {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": body},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def _fake_llm(msgs, _tools, _tc, round_no):
        seen_tool_snapshots.append([m["content"] for m in msgs if m.get("role") == "tool"])
        if round_no == 1:
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c2", name="code_read_slices", arguments='{"path":"b.py"}')])
        if round_no == 2:
            # Round 1+2 total 10,400 chars >= 10,000 watermark -> Epoch 1 folds c1 & persists it.
            # Now Round 3 reads a small new file c3; total unmasked is c2 (5200) + c3 (5200) -> wait, use 3000-char c3 via same exec?
            # Even better: watermark=10_000, c1+c2=10_400 triggers Epoch 1; after persisting c1, unmasked=5_200.
            # Now re-read evicted a.py (c1's exact signature!) -> MUST succeed (not duplicate_skipped)!
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c3_reread_a", name="code_read_slices", arguments='{"path":"a.py"}')])
        if round_no == 3:
            # Round 4 reads another distinct file while c2 is still verbatim if below watermark, or verify c1 stays byte-identical.
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c4", name="code_read_slices", arguments='{"path":"c.py"}')])
        return LLMCallResult(ok=True, content="RRF_K=20 verified", finish_reason="stop")

    # Watermark=10_000 with 5_200-char tool outputs -> Round 2 (10_400) triggers Epoch 1 folding c1.
    # For Round 3, re-reading evicted a.py MUST execute cleanly instead of terminating with duplicate_or_rejected_round!
    base_msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "audit"}]
    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True, content="", tool_calls=[ToolCallItem(id="c1", name="code_read_slices", arguments='{"path":"a.py"}')]
        ),
        base_messages=base_msgs,
        tools=[{"type": "function", "function": {"name": "code_read_slices", "parameters": {"type": "object"}}}],
        llm_caller=_fake_llm,
        session_factory=_DummySessionCM,
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(observation_mask_watermark_chars=10_000),
        tool_executor=_fake_exec,
    )
    assert outcome.stop_reason == "completed"
    # Round 2 snapshot: c1 was folded by Epoch 1
    assert seen_tool_snapshots[1][0].startswith("[observation_masked round=1 ")
    # Round 3 re-read of evicted `a.py` executed cleanly (not duplicate_skipped!)
    assert outcome.steps[2].status == "ok" and outcome.steps[2].tool_call_id == "c3_reread_a"
    assert len(exec_log) == 4
    # Prefix KV-Cache byte invariance: Epoch 1's folded placeholder for c1 stayed byte-identical in rounds 2, 3, 4!
    assert seen_tool_snapshots[2][0] == seen_tool_snapshots[1][0]
    assert seen_tool_snapshots[3][0] == seen_tool_snapshots[1][0]


@pytest.mark.asyncio
async def test_epoch_persisted_compaction_stops_per_round_prefix_mutation_after_epoch():
    """After Epoch 1 persists folded placeholders, subsequent round below watermark MUST NOT mutate prior round."""
    seen_snapshots: list[list[str]] = []

    async def _fake_exec(_sf, _ctx, *, tc_id, tc_name, round_no, **_kw):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        # Round 1: 7000 chars, Round 2: 2000 chars (total 9000 >= 8500 -> Epoch 1 folds Round 1!).
        # After persisting Round 1, unmasked = 2000 chars.
        # Round 3: 2000 chars (unmasked = 4000 < 8500 -> MUST stay append-only; Round 2 MUST remain verbatim!).
        size = 7_000 if round_no == 1 else 2_000
        return (
            {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": f"r={round_no} " + ("z" * size)},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def _fake_llm(msgs, _tools, _tc, round_no):
        seen_snapshots.append([m["content"] for m in msgs if m.get("role") == "tool"])
        if round_no == 1:
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c2", name="code_read_slices", arguments='{"p":2}')])
        if round_no == 2:
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c3", name="code_read_slices", arguments='{"p":3}')])
        return LLMCallResult(ok=True, content="done", finish_reason="stop")

    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True, content="", tool_calls=[ToolCallItem(id="c1", name="code_read_slices", arguments='{"p":1}')]
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        tools=[{"type": "function", "function": {"name": "code_read_slices", "parameters": {"type": "object"}}}],
        llm_caller=_fake_llm,
        session_factory=_DummySessionCM,
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(observation_mask_watermark_chars=8_500),
        tool_executor=_fake_exec,
    )
    assert outcome.stop_reason == "completed"
    # Round 2 crossed 8500 -> Epoch 1 folded c1, kept c2 verbatim
    assert seen_snapshots[1][0].startswith("[observation_masked round=1 ")
    assert seen_snapshots[1][1].startswith("r=2 ")
    # Round 3 stayed below 8500 after Epoch 1 persisted c1 -> BOTH c1 AND c2 remained 100% byte-identical (hot KV-Cache!)
    assert seen_snapshots[2][0] == seen_snapshots[1][0]
    assert seen_snapshots[2][1] == seen_snapshots[1][1]
    assert seen_snapshots[2][2].startswith("r=3 ")


@pytest.mark.asyncio
async def test_synthesis_reserve_window_triggers_graceful_wrapup_before_hard_deadline():
    """Long turns entering final synthesis reserve window force tool_choice='none' wrap-up instead of empty discard."""
    from app.ai.harness.loop.budget_guard import should_enter_synthesis_reserve

    now = time.monotonic()
    assert should_enter_synthesis_reserve(now + 10.0, 120.0, now=now) is True
    assert should_enter_synthesis_reserve(now + 25.0, 120.0, now=now) is False
    # Short wall budgets (<30s) and already-expired deadlines keep strict fail-closed semantics
    assert should_enter_synthesis_reserve(now + 2.0, 10.0, now=now) is False
    assert should_enter_synthesis_reserve(now - 0.1, 120.0, now=now) is False

    seen_tool_choices: list[str | None] = []

    async def _fake_exec(_sf, _ctx, *, tc_id, tc_name, round_no, **_kw):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        return (
            {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": "verified constant X=42"},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def _fake_llm(_msgs, _tools, tool_choice, _round_no):
        seen_tool_choices.append(tool_choice)
        return LLMCallResult(ok=True, content="Synthesized summary: X=42", finish_reason="stop")

    # Simulate a turn that began with 120s budget and has entered its final 8s synthesis reserve window.
    real_rem = __import__("app.ai.harness.loop.budget_guard", fromlist=["remaining_wall_seconds"]).remaining_wall_seconds
    rem_calls = 0

    def _mock_rem(deadline, *, now=None):
        nonlocal rem_calls
        rem_calls += 1
        return 120.0 if rem_calls == 1 else real_rem(deadline, now=now)

    with patch("app.ai.harness.loop.react._bg.remaining_wall_seconds", side_effect=_mock_rem):
        outcome = await run_bounded_react_loop(
            initial_result=LLMCallResult(
                ok=True, content="", tool_calls=[ToolCallItem(id="c1", name="code_read_slices", arguments='{"p":1}')]
            ),
            base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "find X"}],
            tools=[{"type": "function", "function": {"name": "code_read_slices", "parameters": {"type": "object"}}}],
            llm_caller=_fake_llm,
            session_factory=_DummySessionCM,
            ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
            budget=BoundedReActBudget(),
            wall_deadline=time.monotonic() + 8.0,  # Inside final 15s reserve window of 120s budget
            tool_executor=_fake_exec,
        )
    assert outcome.stop_reason == "wall_time_exhausted"
    assert seen_tool_choices == ["none"]
    assert "X=42" in outcome.final_text


@pytest.mark.asyncio
async def test_s1_review_p1_regressions_reused_call_ids_reread_cap_resume_and_synthesis_timeout():
    """Cover all 4 PR #522 review P1 findings + 2nd repeat block + <32k subagent context window."""
    from app.ai.harness.subagents.runtime import resolve_subagent_context_window

    # 1) P1-1 + P2-2: Provider reuses tool_call_id="call_0" across rounds; Epoch folds Round 1 (sig_A)
    #    while keeping Round 2 (sig_B). sig_A MUST get 1 re-read (2nd repeat blocked) while sig_B stays seen!
    exec_calls: list[tuple[str, str]] = []

    async def _exec_reused(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, **_kw):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        exec_calls.append((tc_id, str(tc_arguments)))
        return (
            {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": f"data:{tc_arguments}:" + ("x" * 6_000)},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def _llm_reused(_msgs, _tools, _tc, round_no):
        if round_no == 1:
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="call_0", name="code_read_slices", arguments='{"p":"B"}')])
        if round_no == 2:
            # Round 1 (A) was evicted, Round 2 (B) is still verbatim -> A must succeed, B must be duplicate_skipped!
            return LLMCallResult(ok=True, content="", tool_calls=[
                ToolCallItem(id="call_0", name="code_read_slices", arguments='{"p":"A"}'),
                ToolCallItem(id="call_1", name="code_read_slices", arguments='{"p":"B"}'),
            ])
        if round_no == 3:
            # 2nd re-read of A (now again live/evicted, max_rereads_per_sig=1 exhausted) MUST be blocked!
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="call_0", name="code_read_slices", arguments='{"p":"A"}')])
        return LLMCallResult(ok=True, content="done", finish_reason="stop")

    out_reused = await run_bounded_react_loop(
        initial_result=LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="call_0", name="code_read_slices", arguments='{"p":"A"}')]),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        tools=[{"type": "function", "function": {"name": "code_read_slices", "parameters": {"type": "object"}}}],
        llm_caller=_llm_reused,
        session_factory=_DummySessionCM,
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(observation_mask_watermark_chars=10_000),
        tool_executor=_exec_reused,
    )
    assert out_reused.stop_reason == "duplicate_or_rejected_round"
    # Executed: Round 1 A, Round 2 B, Round 3 re-read A (B skipped in Round 3, 2nd re-read A skipped in Round 4)
    assert [a for _, a in exec_calls] == ['{"p":"A"}', '{"p":"B"}', '{"p":"A"}']

    # 2) P1-2: resume_state persists Epoch compaction before resumed LLM call AND rebuilds sig map for evicted re-read
    resume_snaps: list[list[str]] = []

    async def _llm_resume(msgs, _tools, _tc, round_no):
        resume_snaps.append([m["content"] for m in msgs if m.get("role") == "tool"])
        if len(resume_snaps) == 1:
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c_re", name="code_read_slices", arguments='{"p":"old"}')])
        return LLMCallResult(ok=True, content="resumed ok", finish_reason="stop")

    resumed_working = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "code_read_slices", "arguments": '{"p":"old"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "code_read_slices", "content": "old=" + ("a" * 6_000)},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "code_read_slices", "arguments": '{"p":"mid"}'}}]},
        {"role": "tool", "tool_call_id": "c2", "name": "code_read_slices", "content": "mid=" + ("b" * 5_000)},
    ]
    resume_exec: list[str] = []

    async def _exec_resume(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, **_kw):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        resume_exec.append(str(tc_arguments))
        return (
            {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": "reread_small"},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    out_resume = await run_bounded_react_loop(
        initial_result=None,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        tools=[{"type": "function", "function": {"name": "code_read_slices", "parameters": {"type": "object"}}}],
        llm_caller=_llm_resume,
        session_factory=_DummySessionCM,
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(observation_mask_watermark_chars=9_000),
        tool_executor=_exec_resume,
        resume_state={
            "messages_history": resumed_working,
            "rounds_used": 2,
            "tool_calls_executed": 2,
            "non_visual_tool_calls_executed": 2,
            "total_tokens": 100,
            "budget_tokens": 100,
            "base_prompt_tokens": 10,
            "seen_tool_signatures": [["code_read_slices", '{"p":"old"}'], ["code_read_slices", '{"p":"mid"}']],
            "tool_name_counts": {"code_read_slices": 2},
        },
    )
    assert out_resume.stop_reason == "completed"
    assert resume_exec == ['{"p":"old"}'], "Evicted pre-resume signature must be allowed 1 re-read"
    # Resumed call 1 folded c1 and persisted it; call 2 stayed below watermark so c1 & c2 remained byte-identical!
    assert resume_snaps[0][0].startswith("[observation_masked round=1 ")
    assert resume_snaps[1][0] == resume_snaps[0][0]
    assert resume_snaps[1][1] == resume_snaps[0][1]

    # 3) P1-4: Synthesis wrap-up timing out must preserve `wall_time_exhausted` instead of `llm_error`
    real_rem = __import__("app.ai.harness.loop.budget_guard", fromlist=["remaining_wall_seconds"]).remaining_wall_seconds
    rem_calls = 0

    def _mock_rem(deadline, *, now=None):
        nonlocal rem_calls
        rem_calls += 1
        return 120.0 if rem_calls == 1 else real_rem(deadline, now=now)

    async def _llm_timeout(_msgs, _tools, _tc, _round_no):
        return LLMCallResult(ok=False, error={"kind": "timeout"})

    with patch("app.ai.harness.loop.react._bg.remaining_wall_seconds", side_effect=_mock_rem):
        out_to = await run_bounded_react_loop(
            initial_result=LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c1", name="code_read_slices", arguments='{"p":1}')]),
            base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
            tools=[{"type": "function", "function": {"name": "code_read_slices", "parameters": {"type": "object"}}}],
            llm_caller=_llm_timeout,
            session_factory=_DummySessionCM,
            ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
            budget=BoundedReActBudget(),
            wall_deadline=time.monotonic() + 8.0,
            tool_executor=_exec_resume,
        )
    assert out_to.stop_reason == "wall_time_exhausted"

    # 4) P1-3: Subagent context window respects explicit <32k settings without silently inflating to 128k
    small_settings = SimpleNamespace(study_flash_context=16_000, study_strong_context=32_000)
    with patch("app.config.get_settings", return_value=small_settings):
        assert resolve_subagent_context_window(None, model="qwen3-flash", model_slot="fast") == 16_000
        assert resolve_subagent_context_window(None, model="qwen4-max", model_slot="primary_fallback") == 32_000
        assert resolve_subagent_context_window({"context_window": 24_000, "model": "qwen4-max"}) == 24_000

    # 5) Round 2 P1: A prior `status="duplicate_skipped"` stub must NEVER poison `has_live_unmasked`
    #    and block re-reading an evicted observation after Epoch 1 folds Round 1's real observation.
    stub_exec: list[str] = []

    async def _exec_stub_case(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, **_kw):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        stub_exec.append(f"r{round_no}:{tc_arguments}")
        return (
            {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": f"body:{tc_arguments}:" + ("q" * 6_000)},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def _llm_stub_case(_msgs, _tools, _tc, round_no):
        if round_no == 1:
            return LLMCallResult(ok=True, content="", tool_calls=[
                ToolCallItem(id="c2_b", name="code_read_slices", arguments='{"p":"B"}'),
                ToolCallItem(id="c2_a_dup", name="code_read_slices", arguments='{"p":"A"}'),
            ])
        if round_no == 2:
            # Round 1's A was folded by Epoch 1; c2_a_dup was only a duplicate_skipped stub -> re-read A MUST execute!
            return LLMCallResult(ok=True, content="", tool_calls=[
                ToolCallItem(id="c3_a_reread", name="code_read_slices", arguments='{"p":"A"}'),
            ])
        return LLMCallResult(ok=True, content="recovered ok", finish_reason="stop")

    out_stub = await run_bounded_react_loop(
        initial_result=LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c1_a", name="code_read_slices", arguments='{"p":"A"}')]),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        tools=[{"type": "function", "function": {"name": "code_read_slices", "parameters": {"type": "object"}}}],
        llm_caller=_llm_stub_case,
        session_factory=_DummySessionCM,
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(observation_mask_watermark_chars=10_000),
        tool_executor=_exec_stub_case,
    )
    assert out_stub.stop_reason == "completed"
    assert stub_exec == ['r1:{"p":"A"}', 'r2:{"p":"B"}', 'r3:{"p":"A"}']
