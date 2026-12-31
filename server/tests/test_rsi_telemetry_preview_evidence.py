"""Red->Green regression tests for fp:telemetry-preview-evidence-drop."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.ai.harness.loop.react_helpers import BoundedReActBudget, execute_single_agent_tool
from app.ai.harness.loop.telemetry_preview import (
    MAX_TELEMETRY_RESULT_CHARS,
    format_tool_result_telemetry,
)
from app.ai.harness.tools import AgentToolContext, AgentToolSpec
from app.ai.rsi.snapshots import _TOOL_OUTPUTS_MAX_BYTES, build_study_chat_snapshot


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


class _GetResourceArgs(BaseModel):
    kind: str
    id: str


def _make_question_detail_payload() -> dict:
    # Mirrors serialize_question() + get_bank_question_detail() (20+ keys, options/rubric/answer_summary after key 12).
    return {
        "id": 3016,
        "short_code": "RAG-MULTI-01",
        "url": "/library/questions?code=RAG-MULTI-01",
        "workspace_id": 1,
        "title": "关于混合检索与重排序，以下哪些说法正确？（多选）",
        "qtype": "multi_choice",
        "topic": "RAG",
        "skill_key": "rag_rerank",
        "difficulty": 3,
        "company": "DemoCo",
        "source_type": "bank",
        "tags": ["rag", "rerank"],
        "canonical_question_id": 88,
        "options": [
            "A. BM25 只适合精确关键词匹配，无法结合向量检索",
            "B. RRF 可在不校准原始分值量纲的情况下融合多路召回结果",
            "C. Cross-Encoder 重排序延迟通常低于双塔向量点积",
            "D. 对 Top-K 候选做重排序可提升最终上下文相关性",
        ],
        "rubric": {
            "max_points": 4,
            "answer_indices": [0, 1, 3],
            "criteria": ["准确选出 A/B/D", "辨析 RRF 与 Cross-Encoder 特性"],
        },
        "answer_html": "<p>正确答案：ABD。" + ("详解HTML冗余片段。" * 30) + "</p>",
        "answer_summary": "正确答案：ABD。B 选项描述 RRF 无需量纲校准正确；C 中 Cross-Encoder 延迟高于双塔。",
        "related_lesson": {"note_id": 12, "title": "RAG 混合检索", "url": "/chat/1?study_note=12&tab=read"},
        "keywords": ["BM25", "RRF", "Cross-Encoder"],
        "role": "ai_engineer",
        "level": "senior",
        "occurred_on": "2026-12-01",
        "source_authority": "UNTRUSTED_SOURCE_V1",
        "raw_json": {"should_never_leak": True},
        "raw_content": "must_strip_raw_content",
        "html": "<div>must_strip_html</div>",
    }


def _make_daily_plan_payload() -> dict:
    days = []
    for offset in range(7):
        days.append(
            {
                "date": f"2026-12-{25 + offset:02d}",
                "is_today": offset == 0,
                "minutes": 90,
                "capacity_minutes": 120,
                "items": [
                    {
                        "key": f"day{offset}:item{idx}",
                        "title": f"第{offset}天任务{idx}：分布式检索与熔断复盘练习题精讲",
                        "kind": "practice",
                        "source": "sprint",
                        "stage": "sprint_week1",
                        "minutes": 25,
                        "status": "pending",
                        "task_id": 100 + offset * 10 + idx,
                        "criteria": "完成复盘并输出核心权衡笔记与至少两条可验证指标",
                        "url": f"/plan?day={offset}&item={idx}",
                    }
                    for idx in range(7)
                ],
            }
        )
    return {
        "items": days,
        "total": 7,
        "today": "2026-12-25",
        "target_date": "2026-12-25",
        "days_window": 7,
        "deadline": "2027-01-31",
        "daily_minutes": 120,
        "overdue_count": 1,
        "completed_count": 4,
        "total_plan_items": 28,
        "due_retests": [{"task_id": 501, "title": "RAG 复测", "url": "/exams?task=501"}],
        "due_srs": {
            "total": 12,
            "by_topic": [{"note_id": 9, "note_title": "Hybrid Search", "due_count": 5, "url": "/cards?note=9"}],
        },
        "recommended_lessons": [{"note_id": 9, "title": "Hybrid Search", "due_srs_count": 5}],
        "sprint_timeline": {"phase": "intensive", "days_left": 37},
    }


def test_question_detail_preserves_evidence_fields_and_excludes_noisy_html() -> None:
    payload = _make_question_detail_payload()
    preview = format_tool_result_telemetry("get_resource", payload, status="ok")

    assert "options" in preview
    assert "B. RRF 可在不校准原始分值量纲的情况下融合多路召回结果" in preview
    assert "rubric" in preview
    assert "answer_indices" in preview
    assert "answer_summary" in preview
    assert "正确答案：ABD" in preview
    assert "must_strip_raw_content" not in preview
    assert "must_strip_html" not in preview
    assert "should_never_leak" not in preview
    assert "source_authority" not in preview
    assert len(preview) <= MAX_TELEMETRY_RESULT_CHARS


@pytest.mark.asyncio
async def test_truncated_daily_plan_and_question_flag_preview_truncated_honestly() -> None:
    plan_payload = _make_daily_plan_payload()
    q_payload = _make_question_detail_payload()

    async def _get_resource(_session, _ctx, args: _GetResourceArgs):
        return plan_payload if args.kind == "daily_plan" else q_payload

    registry = {
        "get_resource": AgentToolSpec(
            name="get_resource",
            description="get resource",
            args_model=_GetResourceArgs,
            side_effect_level="READ_ONLY",
            handler=_get_resource,
        )
    }
    ctx = AgentToolContext(workspace_id=1, session_id=10, project_id=None, account_id=1)
    budget = BoundedReActBudget()

    _, plan_step, _ = await execute_single_agent_tool(
        lambda: _DummySession(),
        ctx,
        tc_id="tc_plan",
        tc_name="get_resource",
        tc_arguments={"kind": "daily_plan", "id": "today"},
        round_no=1,
        registry=registry,
        budget=budget,
    )
    _, q_step, _ = await execute_single_agent_tool(
        lambda: _DummySession(),
        ctx,
        tc_id="tc_q",
        tc_name="get_resource",
        tc_arguments={"kind": "question", "id": "3016"},
        round_no=1,
        registry=registry,
        budget=budget,
    )
    # Also test a legacy trace step cut mid-JSON without explicit preview_truncated flag
    legacy_cut_preview = json.dumps({"ok": True, "items": [{"title": "x" * 900}]}, ensure_ascii=False)[:700]

    snap = build_study_chat_snapshot(
        turn={"row": SimpleNamespace(id=1, active_mode="chat"), "question": "查题与计划", "sources": []},
        trace={
            "calls": [{"reported_model": "deepseek-chat"}],
            "agent_react": {
                "stop_reason": "completed",
                "steps": [
                    {
                        "tool": plan_step.tool_name,
                        "tool_target": plan_step.tool_target,
                        "status": plan_step.status,
                        "round": 1,
                        "elapsed_ms": plan_step.elapsed_ms,
                        "truncated": plan_step.truncated,
                        "arguments_preview": plan_step.arguments_preview,
                        "result_preview": plan_step.result_preview,
                    },
                    {
                        "tool": q_step.tool_name,
                        "tool_target": q_step.tool_target,
                        "status": q_step.status,
                        "round": 1,
                        "elapsed_ms": q_step.elapsed_ms,
                        "truncated": q_step.truncated,
                        "arguments_preview": q_step.arguments_preview,
                        "result_preview": q_step.result_preview,
                    },
                    {
                        "tool": "query_resources",
                        "tool_target": "query_resources:daily_plan",
                        "status": "ok",
                        "round": 1,
                        "elapsed_ms": 50,
                        "truncated": False,
                        "result_preview": legacy_cut_preview,
                    },
                ],
            },
        },
        content="回答完成",
        message_id=3038,
    )

    out_plan, out_q, out_legacy = snap["tool_outputs"]
    assert out_plan.get("preview_truncated") is True or out_plan["truncated"] is True
    assert out_q.get("preview_truncated") is True or out_q["truncated"] is True
    assert out_legacy.get("preview_truncated") is True or out_legacy["truncated"] is True
    # Must preserve actual LLM-context truncated=False separately when bounded.truncated is False
    assert out_plan["truncated"] is plan_step.truncated
    assert out_q["truncated"] is q_step.truncated
    assert out_legacy["truncated"] is False


def test_secret_redaction_and_code_body_stripping_remain_intact() -> None:
    secret_key = "sk-proj-supersecretvalue1234567890abcd"
    assert format_tool_result_telemetry(
        "get_settings",
        {"ok": False, "error_code": "RAW_SECRET_REJECTED", "message": secret_key},
        status="error",
        error_code="RAW_SECRET_REJECTED",
    ) == ""
    assert format_tool_result_telemetry(
        "get_settings",
        {"ok": False, "error_code": "SECRET_FORM_REQUIRED", "message": secret_key},
        status="error",
        error_code="SECRET_FORM_REQUIRED",
    ) == ""

    redacted = format_tool_result_telemetry(
        "get_resource",
        {"ok": True, "options": [f"leak={secret_key}"], "answer_summary": "alice@example.com"},
        status="ok",
    )
    assert secret_key not in redacted
    assert "alice@example.com" not in redacted

    code_prev = format_tool_result_telemetry(
        "code_read_slices",
        {
            "ok": True,
            "slices": [
                {
                    "path": "server/app/secret_mod.py",
                    "start_line": 1,
                    "end_line": 12,
                    "content": "def internal():\n    return 'DO_NOT_LEAK_BODY'\n",
                }
            ],
        },
        status="ok",
    )
    assert "server/app/secret_mod.py" in code_prev
    assert "DO_NOT_LEAK_BODY" not in code_prev
    assert "lines" in code_prev


def test_six_full_max_previews_respect_tool_outputs_max_bytes() -> None:
    assert MAX_TELEMETRY_RESULT_CHARS >= 1400
    full_preview = json.dumps({"ok": True, "data": "a" * (MAX_TELEMETRY_RESULT_CHARS + 200)}, ensure_ascii=False)
    clipped_preview = format_tool_result_telemetry("get_resource", full_preview, status="ok")
    assert len(clipped_preview) == MAX_TELEMETRY_RESULT_CHARS

    # 6 max-length ASCII previews and 6 max-length CJK previews must both respect _TOOL_OUTPUTS_MAX_BYTES
    for fill_char in ("x", "测"):
        long_str = fill_char * (MAX_TELEMETRY_RESULT_CHARS + 200)
        steps = [
            {
                "tool": "get_resource",
                "tool_target": f"get_resource:question:{i}",
                "status": "ok",
                "round": 1,
                "elapsed_ms": 20,
                "truncated": False,
                "arguments_preview": f'{{"kind":"question","id":"{i}"}}',
                "result_preview": long_str,
            }
            for i in range(6)
        ]
        snap = build_study_chat_snapshot(
            turn={"row": SimpleNamespace(id=2, active_mode="chat"), "question": "批量查题", "sources": []},
            trace={"calls": [{"reported_model": "deepseek-chat"}], "agent_react": {"steps": steps}},
            content="汇总",
            message_id=3099,
        )
        serialized_bytes = len(json.dumps(snap["tool_outputs"], ensure_ascii=False).encode("utf-8"))
        assert serialized_bytes <= _TOOL_OUTPUTS_MAX_BYTES
        assert snap["react"]["included_tool_outputs_count"] + snap["react"]["omitted_tool_outputs_count"] == 6
        assert all(item.get("preview_truncated") is True for item in snap["tool_outputs"])
        assert all(len(item["result_preview"]) <= MAX_TELEMETRY_RESULT_CHARS for item in snap["tool_outputs"])
