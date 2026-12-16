"""Content fidelity at the memory prompt boundary, using a real workspace and counter."""
import json
from datetime import datetime, timezone

import pytest

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.memory.long_term import build_layered_memory_context, build_memory_context, get_user_memory
from app.models import MemoryItem


def memory(workspace_id: int, content: str, mtype: str = "CareerGoal") -> MemoryItem:
    return MemoryItem(
        workspace_id=workspace_id,
        mtype=mtype,
        content=content,
        status=MemoryItem.STATUS_ACTIVE,
        tier=MemoryItem.TIER_CORE,
        source="USER",
        confirmed_at=datetime.now(timezone.utc),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [500, 750])
async def test_confirmed_memory_keeps_correction_and_marks_omitted_text(db_session, test_workspace, budget):
    start, end = "目标起初是数据分析。", "最后更正为平台开发，代号松岚。"
    text = start + "".join(f"第{i}次练习需要确认数据口径与复核日期。" for i in range(80)) + end
    row = memory(test_workspace.id, text)
    db_session.add(row)
    await db_session.flush()

    layered = await build_layered_memory_context(db_session, test_workspace.id, recall_token_budget=budget)
    flat = await build_memory_context(db_session, test_workspace.id, token_budget=budget)
    assert layered["recalled_ids"] == [row.id]
    for (item,) in (flat, layered["recalled_excerpts"]):
        payload = json.loads(item["text"])
        assert payload["content"].startswith(start) and payload["content"].endswith(end)
        assert payload["content_truncated"] is True and "省略" in payload["content"]
        assert payload["memory_id"] == row.id and payload["provenance"] == "user_statement"
        assert DEFAULT_TOKEN_COUNTER.count_text(json.dumps(item, ensure_ascii=False)).tokens <= budget

    # The read-only tool can still recover evidence from the omitted middle.
    result = await get_user_memory(db_session, test_workspace.id, limit=1)
    assert result["items"][0]["content"] == text
    assert not result["items"][0].get("content_truncated")
    assert row.content == text
    row.status = MemoryItem.STATUS_DISMISSED
    await db_session.flush()
    assert not (await build_layered_memory_context(db_session, test_workspace.id))["all_memory_ids"]
    assert not (await get_user_memory(db_session, test_workspace.id))["items"]


@pytest.mark.asyncio
async def test_first_item_cannot_overrun_layer_limits_or_lose_tail_inside_escaped_json(db_session, test_workspace):
    anchor = memory(test_workspace.id, "称呼：" + "雨" * 500 + "，请改称我小林。", "Identity")
    goal = memory(test_workspace.id, "记录开头" + '\\"\n' * 480 + "末尾补充")
    db_session.add_all([anchor, goal])
    await db_session.flush()

    result = await build_layered_memory_context(
        db_session, test_workspace.id, core_token_budget=250, recall_token_budget=500,
    )
    assert result["core_ids"] == [anchor.id] and result["recalled_ids"] == [goal.id]
    assert result["core_memories"][0]["content"].endswith("小林。")
    assert result["core_memories"][0]["content_truncated"] is True
    assert 0 < result["core_tokens"] <= 250
    item, = result["recalled_excerpts"]
    assert json.loads(item["text"])["content"].endswith("末尾补充")
    assert DEFAULT_TOKEN_COUNTER.count_text(json.dumps(item, ensure_ascii=False)).tokens <= 500
    empty = await build_layered_memory_context(
        db_session, test_workspace.id, core_token_budget=0, recall_token_budget=0,
    )
    assert empty["core_tokens"] == 0 and empty["all_memory_ids"] == []


@pytest.mark.asyncio
async def test_fitting_content_is_not_marked_as_partial(db_session, test_workspace):
    text = "更偏好结合一次故障讲解。"
    row = memory(test_workspace.id, text)
    db_session.add(row)
    await db_session.flush()
    result = await build_layered_memory_context(db_session, test_workspace.id)
    item, = result["recalled_excerpts"]
    payload = json.loads(item["text"])
    assert payload["content"] == text and not payload.get("content_truncated")


@pytest.mark.asyncio
async def test_multi_match_excerpts_keep_both_ends_and_report_partial_content(db_session, test_workspace):
    text = "初始记录：" + "项目复盘。" * 200 + "更新记录。"
    db_session.add_all([memory(test_workspace.id, text), memory(test_workspace.id, "我要准备系统设计。")])
    await db_session.flush()
    result = await get_user_memory(db_session, test_workspace.id)
    assert result["total_active"] == result["returned"] == 2
    assert result["truncated"]
    partial, = [item["content"] for item in result["items"] if item.get("content_truncated")]
    assert len(partial) <= 900 and partial.startswith("初始记录") and partial.endswith("更新记录。")
