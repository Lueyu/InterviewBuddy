"""Red->Green regression tests for Online Judge snapshot and tool telemetry preview fidelity."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.ai.harness.loop.process_timeline import ProcessTimelineCollector
from app.ai.harness.loop.react_helpers import BoundedReActBudget, execute_single_agent_tool
from app.ai.harness.tools import AgentToolContext, AgentToolSpec
from app.ai.rsi.snapshots import (
    build_exam_generation_snapshot,
    build_exam_scoring_snapshot,
    build_study_chat_snapshot,
)


class _DummySession:
    info: dict = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def commit(self):
        return None

    async def rollback(self):
        return None


def _dummy_session_factory():
    return _DummySession()


class _GetResourceArgs(BaseModel):
    kind: str
    id: str


class _GetSettingsArgs(BaseModel):
    paths: list[str]


class _SliceReq(BaseModel):
    path: str
    start_line: int
    end_line: int


class _CodeSlicesArgs(BaseModel):
    slices: list[_SliceReq]


def _make_ctx() -> AgentToolContext:
    return AgentToolContext(
        workspace_id=1,
        session_id=10,
        project_id=None,
        account_id=1,
    )


def _make_registry() -> dict[str, AgentToolSpec]:
    async def _get_resource(_session, _ctx, args: _GetResourceArgs):
        return {
            "ok": True,
            "status": "ok",
            "kind": args.kind,
            "id": args.id,
            "item": {
                "exam_id": 41,
                "title": f"RAG 测评 #{args.id}",
                "status": "graded",
                "gained_points": 9.2,
                "total_points": 25.0,
                "question": {
                    "order_no": int(args.id.split(":")[-1]) if ":" in args.id else 1,
                    "title": f"题干-{args.id}：如何评估召回衰减？",
                    "score": 2.0,
                    "max_points": 5.0,
                    "verdict": "PARTIAL",
                    "reasoning": f"作答依据-{args.id}",
                },
            },
            "source_authority": "UNTRUSTED_SOURCE_V1",
        }

    async def _get_settings(_session, _ctx, args: _GetSettingsArgs):
        return {
            "ok": True,
            "status": "ok",
            "items": [
                {
                    "path": args.paths[0],
                    "scope": "workspace",
                    "value": "deepseek-chat",
                    "secret": False,
                    "readonly": False,
                    "ui_navigate": "/settings",
                    "description": "当前激活模型",
                }
            ],
        }

    async def _code_read_slices(_session, _ctx, _args: _CodeSlicesArgs):
        return {
            "ok": True,
            "status": "ok",
            "slices": [
                {
                    "path": "server/app/retry.py",
                    "start_line": 10,
                    "end_line": 25,
                    "truncated": False,
                    "content": "def secret_internal_impl():\n    token = 'do_not_dump_raw_code'\n    return 42\n",
                }
            ],
            "source_authority": "UNTRUSTED_SOURCE_V1",
        }

    async def _secret_rejected(_session, _ctx, _args: _GetSettingsArgs):
        return {
            "ok": False,
            "status": "error",
            "error_code": "RAW_SECRET_REJECTED",
            "message": "sk-proj-supersecretvalue1234567890abcd rejected",
        }

    return {
        "get_resource": AgentToolSpec(
            name="get_resource",
            description="get resource",
            args_model=_GetResourceArgs,
            side_effect_level="READ_ONLY",
            handler=_get_resource,
        ),
        "get_settings": AgentToolSpec(
            name="get_settings",
            description="get settings",
            args_model=_GetSettingsArgs,
            side_effect_level="READ_ONLY",
            handler=_get_settings,
        ),
        "code_read_slices": AgentToolSpec(
            name="code_read_slices",
            description="read slices",
            args_model=_CodeSlicesArgs,
            side_effect_level="READ_ONLY",
            handler=_code_read_slices,
        ),
        "secret_fail": AgentToolSpec(
            name="secret_fail",
            description="secret fail",
            args_model=_GetSettingsArgs,
            side_effect_level="READ_ONLY",
            handler=_secret_rejected,
        ),
    }


@pytest.mark.asyncio
async def test_execute_single_agent_tool_populates_real_telemetry_previews_and_preserves_ui_summary():
    registry = _make_registry()
    ctx = _make_ctx()
    budget = BoundedReActBudget()
    exam_steps = []
    collector = ProcessTimelineCollector()

    for idx in range(1, 6):
        raw_args = {"kind": "exam", "id": f"41:{idx}"}
        collector.start_tool(1, f"tc_e{idx}", "get_resource", raw_args)
        _, step, _ = await execute_single_agent_tool(
            _dummy_session_factory,
            ctx,
            tc_id=f"tc_e{idx}",
            tc_name="get_resource",
            tc_arguments=raw_args,
            round_no=1,
            registry=registry,
            budget=budget,
        )
        exam_steps.append(step)
        collector.finish_tool(step)

    # UI summaries stay untouched (Chinese user-facing placeholder for get_resource without list keys)
    ui_parts = collector.snapshot()
    assert ui_parts[0]["args_summary"] == "测评记录"
    assert ui_parts[0]["result_summary"] == "已完成查证并纳入本轮推导"

    # Telemetry previews carry real distinguishing args and structured result excerpts
    seen_args = set()
    seen_results = set()
    for idx, step in enumerate(exam_steps, start=1):
        assert f"41:{idx}" in step.arguments_preview
        assert "exam" in step.arguments_preview
        assert step.arguments_preview != "测评记录"
        assert "已完成查证并纳入本轮推导" not in step.result_preview
        assert f"题干-41:{idx}" in step.result_preview
        seen_args.add(step.arguments_preview)
        seen_results.add(step.result_preview)
    assert len(seen_args) == 5
    assert len(seen_results) == 5

    # get_settings exposes actual path and value (not just "命中 1 条")
    _, s_step, _ = await execute_single_agent_tool(
        _dummy_session_factory,
        ctx,
        tc_id="tc_set",
        tc_name="get_settings",
        tc_arguments={"paths": ["model.active"]},
        round_no=1,
        registry=registry,
        budget=budget,
    )
    assert "model.active" in s_step.arguments_preview
    assert "model.active" in s_step.result_preview
    assert "deepseek-chat" in s_step.result_preview

    # code_read_slices exposes path/line range metadata without dumping raw source code bodies
    _, c_step, _ = await execute_single_agent_tool(
        _dummy_session_factory,
        ctx,
        tc_id="tc_code",
        tc_name="code_read_slices",
        tc_arguments={"slices": [{"path": "server/app/retry.py", "start_line": 10, "end_line": 25}]},
        round_no=1,
        registry=registry,
        budget=budget,
    )
    assert "server/app/retry.py" in c_step.arguments_preview
    assert "server/app/retry.py" in c_step.result_preview
    assert "10" in c_step.result_preview and "25" in c_step.result_preview
    assert "def secret_internal_impl" not in c_step.result_preview
    assert "do_not_dump_raw_code" not in c_step.result_preview

    # 6 populated steps fit cleanly in build_study_chat_snapshot tool_outputs
    all_steps = [
        {
            "round": s.round_no,
            "tool": s.tool_name,
            "tool_target": s.tool_target or s.tool_name,
            "status": s.status,
            "elapsed_ms": s.elapsed_ms,
            "truncated": s.truncated,
            "error_code": s.error_code,
            "arguments_preview": s.arguments_preview,
            "result_preview": s.result_preview,
        }
        for s in [*exam_steps, s_step]
    ]
    snap = build_study_chat_snapshot(
        turn={"row": SimpleNamespace(id=99, active_mode="chat"), "question": "复盘", "sources": []},
        trace={"calls": [{"reported_model": "deepseek-chat"}], "agent_react": {"stop_reason": "completed", "rounds_used": 1, "tool_calls_executed": 6, "steps": all_steps}},
        content="已逐题复盘。",
        message_id=2992,
    )
    assert len(snap["tool_outputs"]) == 6
    assert "41:5" in snap["tool_outputs"][4]["arguments_preview"]
    assert "deepseek-chat" in snap["tool_outputs"][5]["result_preview"]


@pytest.mark.asyncio
async def test_telemetry_previews_redact_secrets_and_flag_legacy_placeholder():
    registry = _make_registry()
    ctx = _make_ctx()
    budget = BoundedReActBudget()

    _, secret_step, _ = await execute_single_agent_tool(
        _dummy_session_factory,
        ctx,
        tc_id="tc_sec",
        tc_name="secret_fail",
        tc_arguments={"paths": ["sk-proj-supersecretvalue1234567890abcd"]},
        round_no=1,
        registry=registry,
        budget=budget,
    )
    assert secret_step.error_code == "RAW_SECRET_REJECTED"
    assert secret_step.arguments_preview == ""
    assert secret_step.result_preview == ""

    # Legacy OK trace carrying UI placeholder must NOT pass fake placeholder as result_preview
    snap = build_study_chat_snapshot(
        turn={"row": SimpleNamespace(id=12, active_mode="chat"), "question": "查证", "sources": []},
        trace={
            "calls": [{"reported_model": "deepseek-chat"}],
            "agent_react": {
                "stop_reason": "completed",
                "steps": [
                    {
                        "tool": "get_resource",
                        "status": "ok",
                        "round": 1,
                        "arguments_preview": "测评记录",
                        "result_preview": "已完成查证并纳入本轮推导",
                    },
                    {
                        "tool": "secret_fail",
                        "status": "error",
                        "round": 1,
                        "error_code": "RAW_SECRET_REJECTED",
                        "arguments_preview": "sk-proj-leakedtoken1234567890abcd",
                        "result_preview": "alice@example.com password=TopSecretValue99",
                    },
                ],
            },
        },
        content="回答",
        message_id=2936,
    )
    out0, out1 = snap["tool_outputs"]
    assert out0.get("placeholder_preview") is True
    assert "result_preview" not in out0
    assert "arguments_preview" not in out1
    assert "result_preview" not in out1
    assert "TopSecretValue99" not in json.dumps(snap, ensure_ascii=False)
    assert "alice@example.com" not in json.dumps(snap, ensure_ascii=False)


def test_build_exam_scoring_snapshot_reports_counts_and_truncation():
    # Case A: 5 rich steps exceeding max_steps_bytes=4500 drop trailing steps
    rich_steps = [
        SimpleNamespace(
            order_no=i,
            input_json={
                "qtype": "open",
                "title": f"第{i}题：" + "分布式事务幂等设计与租约恢复。" * 10,
                "submitted_answer": {"text_answer": f"作答{i}：" + "使用唯一键与 outbox 保证投递一致性。" * 12},
                "rubric": {"max_points": 5, "criteria": [{"title": "幂等键"}, {"title": "租约恢复"}]},
            },
            result_json={
                "points": 1.84,
                "max_points": 5.0,
                "verdict": "PARTIAL",
                "reasoning": f"评语{i}：" + "缺少 fencing token 处理与死信对账机制。" * 10,
                "criterion_scores": [{"answer_quotes": [f"唯一键与 outbox-{i}"]}],
            },
        )
        for i in range(1, 6)
    ]
    snap_a = build_exam_scoring_snapshot(
        run_id=31,
        exam_id=41,
        mode="OFFICIAL",
        score=36.8,
        gained_points=9.2,
        total_points=25.0,
        steps=rich_steps,
    )
    assert snap_a["total_steps_count"] == 5
    assert snap_a["included_steps_count"] == len(snap_a["step_results"])
    assert snap_a["included_steps_count"] < 5
    assert snap_a["omitted_steps_count"] == 5 - snap_a["included_steps_count"]
    assert "step_results" in snap_a["truncated_fields"]

    # Case B: 6 compact steps all fit in byte budget, yet steps 5-6 omit detail fields (idx >= 4)
    compact_steps = [
        SimpleNamespace(
            order_no=i,
            input_json={"qtype": "mcq", "title": f"短题{i}", "submitted_answer": {"choice_index": 1}},
            result_json={"points": 2.0, "max_points": 2.0, "verdict": "PASS", "reasoning": "正确"},
        )
        for i in range(1, 7)
    ]
    snap_b = build_exam_scoring_snapshot(
        run_id=32,
        exam_id=42,
        mode="OFFICIAL",
        score=100.0,
        gained_points=12.0,
        total_points=12.0,
        steps=compact_steps,
    )
    assert snap_b["total_steps_count"] == 6
    assert snap_b["included_steps_count"] == 6
    assert snap_b["omitted_steps_count"] == 0
    assert "step_details" in snap_b["truncated_fields"]


def test_build_exam_generation_snapshot_preserves_long_mcq_options_and_flags_truncation():
    long_opt = (
        "通过在注意力计算前引入可学习的旋转位置编码 RoPE，并将查询与键向量按二维子空间分块旋转，"
        "使内积仅依赖相对位置差值而非绝对下标，从而消除位置偏移带来的外推退化并保持长窗口下梯度稳定传播、"
        "低成本位置外推与 KV-Cache 复用一致性，同时结合分组查询注意力与滑动窗口屏蔽避免显存碎片膨胀及远程依赖衰减。"
        "完整尾句验证标记_TAIL_OK"
    )
    assert 150 <= len(long_opt) <= 220
    q_full = SimpleNamespace(
        qtype="mcq",
        difficulty=3,
        title="关于 Transformer 相对位置编码，以下哪项表述最准确？",
        options=[f"选项{i}：{long_opt}" if i == 0 else f"干扰项{i}：固定正弦绝对编码。" for i in range(4)],
        rubric={"max_points": 5, "answer_index": 0},
        answer_html="<p>选 A。</p>",
    )
    snap_full = build_exam_generation_snapshot(
        exam_id=39,
        task_id="task-39",
        model="deepseek-chat",
        outcome="ai_first_pass",
        target_total=1,
        bank_filled_count=0,
        summary={"topic": "Transformer"},
        final_questions=[q_full],
    )
    sample0 = snap_full["sample_questions"][0]
    assert "完整尾句验证标记_TAIL_OK" in sample0["options"][0]
    assert not sample0["options"][0].endswith("…")
    assert not sample0.get("options_truncated")
    assert snap_full["total_questions_count"] == 1
    assert snap_full["included_questions_count"] == 1
    assert snap_full["omitted_questions_count"] == 0
    assert snap_full["truncated_fields"] == []

    # Option exceeding 260 chars or > 6 options must flag truncation explicitly
    overlong_opt = "长选项" * 105  # 315 chars
    q_clipped = SimpleNamespace(
        qtype="mcq",
        difficulty=4,
        title="超长选项截断测试题",
        options=[overlong_opt, "B", "C", "D"],
        rubric={"max_points": 5, "answer_index": 0},
        answer_html="<p>选 A。</p>",
    )
    extra_qs = [
        SimpleNamespace(qtype="mcq", difficulty=2, title=f"附加题{i}", options=["A", "B"], rubric={}, answer_html="")
        for i in range(3)
    ]
    snap_clip = build_exam_generation_snapshot(
        exam_id=40,
        task_id="task-40",
        model="deepseek-chat",
        outcome="ai_first_pass",
        target_total=4,
        bank_filled_count=0,
        summary={"topic": "Long"},
        final_questions=[q_clipped, *extra_qs],
    )
    s0 = snap_clip["sample_questions"][0]
    assert len(s0["options"][0]) == 260
    assert s0["options"][0].endswith("…")
    assert s0["options_truncated"] is True
    assert "options" in snap_clip["truncated_fields"]
    assert snap_clip["total_questions_count"] == 4
    assert snap_clip["included_questions_count"] == 3
    assert snap_clip["omitted_questions_count"] == 1
    assert "sample_questions" in snap_clip["truncated_fields"]
