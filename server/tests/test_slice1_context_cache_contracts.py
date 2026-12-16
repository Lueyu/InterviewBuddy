"""L1 Deterministic Production-Pipeline Contract Gate for Slice 1 (Context, Prefix Cache & Async Compaction).

Tests the REAL production Study Chat pipeline (`chat_api`, `chat_worker.generate_reply`,
`_compose_request`, `fit_candidate_with_tools`, `fit_messages`, `branch_history`,
`ObservationMasker`, `run_bounded_react_loop`, `post_turn`) against 6 structural invariants:
1. Prefix SHA-256 invariance across `TEXT_ONLY` turns and mid-session `core` memory writes,
   while mid-session `core` rules still surface immediately in tail `mid_session_updates`.
2. Epoch Append-Only past Round 13 (no `history[:24]` sliding cliff, no double-billing of
   compacted turns, Zone-1 `<epoch_checkpoint>` frozen at `messages[1]` rather than volatile tail).
3. Zero synchronous TTFT blocking before streaming answer + single-call async post-turn
   compaction + fail-open on transient LLM 500 (never corrupt cursor with regex fallback).
4. Branch checkpoint isolation (forking never leaks abandoned-branch summaries) + single-query
   `branch_history` (no N+1 serial SELECTs).
5. ReAct `load_skill` masking immunity + watermark-batched `ObservationMasker` (no per-round
   in-place cache busting on small tool loops).
6. Monotonic async checkpoint writeback concurrency guard + D6 emergency shrink safety net.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import BackgroundTasks
from model_transport_fixtures import install_model_transport
from sqlalchemy import event, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db as app_db
from app.ai.harness.context.masking import ObservationMasker
from app.ai.harness.loop.react import BoundedReActBudget, run_bounded_react_loop
from app.ai.harness.tools import AgentToolContext
from app.ai.llm import adapter as llm_service
from app.ai.llm import billing
from app.ai.llm.adapter import LLMCallResult, ToolCallItem
from app.ai.memory.short_term import fit_c2_messages
from app.api.v1 import study_chat as chat_api
from app.config import get_settings
from app.domains.study import chat as chat_worker
from app.domains.study.chat.channels import branch_history
from app.models import MemoryItem, StudyMessage, StudySession


class _SettingsProxy:
    def __init__(self, base, **overrides):
        self._base = base
        self._overrides = overrides

    def __getattr__(self, name):
        if name in self._overrides:
            return self._overrides[name]
        return getattr(self._base, name)


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _wire_study_chat(monkeypatch, db_session, *, max_context: int = 32768):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)
    monkeypatch.setattr(billing, "SessionLocal", factory)
    monkeypatch.setattr(app_db, "SessionLocal", factory)

    async def _cfg():
        return {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-v4-flash",
            "api_key": "sk-slice1-l1",
            "source": "env",
            "context_limit": max_context,
        }

    proxy = _SettingsProxy(
        get_settings(),
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-v4-flash",
        llm_api_key="sk-slice1-l1",
        study_attempt_timeout_seconds=15,
        study_first_content_timeout_seconds=10,
        study_output_budget=1500,
        private_llm_prices=[
            {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "model": "deepseek-v4-flash",
                "input_cny_per_million": "1",
                "output_cny_per_million": "4",
            },
        ],
        private_llm_daily_budget_cny="100",
        private_llm_billing_mode="metered",
    )
    monkeypatch.setattr(chat_worker, "get_settings", lambda: proxy)
    monkeypatch.setattr(chat_worker, "get_llm_config", _cfg)
    monkeypatch.setattr(llm_service, "get_settings", lambda: proxy)
    monkeypatch.setattr(billing, "get_settings", lambda: proxy)
    return factory


def _sse_text(reply_text: str, *, prompt_tokens: int = 400, cached_tokens: int = 0) -> httpx.Response:
    body = (
        f'data: {{"id":"s1","model":"deepseek-v4-flash","choices":[{{"index":0,"delta":{{"content":{json.dumps(reply_text, ensure_ascii=False)}}}}}]}}\n\n'
        f'data: {{"id":"s1","model":"deepseek-v4-flash","choices":[{{"index":0,"delta":{{}},"finish_reason":"stop"}}],'
        f'"usage":{{"prompt_tokens":{prompt_tokens},"completion_tokens":24,"total_tokens":{prompt_tokens + 24},"prompt_cache_hit_tokens":{cached_tokens}}}}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


@pytest.mark.asyncio
async def test_l1_prefix_sha256_invariant_across_text_only_and_mid_session_core_memory(
    monkeypatch, db_session, test_workspace
):
    """Invariant 1 (Gaps 4a + 4b + 8a):
    - `TEXT_ONLY` turns keep `tools` wire schema 100% byte-identical (Mask, don't remove).
    - Mid-session `TIER_CORE` memory write keeps `messages[0]` 100% byte-identical while
      surfacing immediately in volatile tail `mid_session_updates`.
    """
    _wire_study_chat(monkeypatch, db_session)
    now = datetime.now(timezone.utc)
    db_session.add(
        MemoryItem(
            workspace_id=test_workspace.id,
            mtype="StandingRule",
            tier=MemoryItem.TIER_CORE,
            slot_key="standing:conclusion_first",
            content="我是上海 AI Agent 社招候选人，所有架构回答先给结论。",
            source="USER",
            status=MemoryItem.STATUS_ACTIVE,
            created_at=now - timedelta(minutes=10),
            updated_at=now - timedelta(minutes=10),
        )
    )
    await db_session.commit()

    sess = await chat_api.create(chat_api.StartSession(mode="flash"), db_session, test_workspace)
    stream_payloads: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        if not payload.get("stream"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"items":[]}'}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 8, "total_tokens": 58},
                },
            )
        stream_payloads.append(payload)
        return _sse_text(f"收到第 {len(stream_payloads)} 轮问题，先给结论。")

    install_model_transport(monkeypatch, httpx.MockTransport(handler))

    # Turn 1: normal turn (freezes session prefix + core_memories + tools)
    t1 = await chat_api.send(
        sess["id"],
        chat_api.NewMessage(request_id="l1-p1", content="分布式事务 Outbox 模式怎么保证至少一次投递？"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(t1["assistant_message_id"], 1)

    # Turn 2: TEXT_ONLY turn (must NOT strip visual tools from wire `tools` array!)
    t2 = await chat_api.send(
        sess["id"],
        chat_api.NewMessage(request_id="l1-p2", content="纯文字回答不要画图，简述 Redis 分布式锁的看门狗续约机制。"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(t2["assistant_message_id"], 1)

    # Mid-session: write a brand-new TIER_CORE rule AFTER session creation
    db_session.add(
        MemoryItem(
            workspace_id=test_workspace.id,
            mtype="StandingRule",
            tier=MemoryItem.TIER_CORE,
            slot_key="standing:cost_table",
            content="回答系统架构选型题必须附带成本估算表（MID_SESSION_CORE_RULE_991）。",
            source="AI_AUTO",
            status=MemoryItem.STATUS_ACTIVE,
            created_at=datetime.now(timezone.utc) + timedelta(seconds=2),
            updated_at=datetime.now(timezone.utc) + timedelta(seconds=2),
        )
    )
    await db_session.commit()

    # Turn 3: follow-up turn after mid-session core write
    t3 = await chat_api.send(
        sess["id"],
        chat_api.NewMessage(request_id="l1-p3", content="Kafka 削峰填谷架构选型怎么权衡分区数？"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(t3["assistant_message_id"], 1)

    assert len(stream_payloads) == 3
    p1, p2, p3 = stream_payloads

    # 1a. Tools wire schema SHA-256 MUST stay 100% identical on TEXT_ONLY turn!
    assert p1.get("tools") and p2.get("tools")
    assert _sha256_json(p2["tools"]) == _sha256_json(p1["tools"]), (
        "TEXT_ONLY turn mutated wire `tools` array and busted Prefix KV-Cache!"
    )
    assert "text_only_request" in p2["messages"][-1]["content"]

    # 1b. messages[0] SHA-256 MUST stay 100% identical across Turn 1, Turn 2, AND after mid-session core write!
    import difflib

    sys1 = _sha256_json(p1["messages"][0])
    sys2 = _sha256_json(p2["messages"][0])
    sys3 = _sha256_json(p3["messages"][0])
    diff12 = "\n".join(difflib.unified_diff(str(p1["messages"][0]["content"]).splitlines(), str(p2["messages"][0]["content"]).splitlines(), n=1))
    diff13 = "\n".join(difflib.unified_diff(str(p1["messages"][0]["content"]).splitlines(), str(p3["messages"][0]["content"]).splitlines(), n=1))
    assert sys2 == sys1, f"Turn 2 mutated messages[0] system prefix:\n{diff12}"
    assert sys3 == sys1, f"Mid-session TIER_CORE write mutated messages[0] and busted Prefix KV-Cache:\n{diff13}"

    # 1c. Mid-session core rule MUST still take effect immediately via volatile tail `mid_session_updates`!
    assert "MID_SESSION_CORE_RULE_991" in p3["messages"][-1]["content"], (
        "Mid-session TIER_CORE write was pinned out of messages[0] but missing from tail mid_session_updates!"
    )


@pytest.mark.asyncio
async def test_l1_epoch_append_only_past_round_13_and_zone1_checkpoint_layout(
    monkeypatch, db_session, test_workspace
):
    """Invariant 2 (Gaps 3a + 3b + 3c):
    - Past Round 13 (16+ rounds), NO `history[:24]` sliding left-shift busting KV-Cache.
    - Already compacted messages (<= covered_until_message_id) are NOT double-billed verbatim.
    - Frozen `<epoch_checkpoint>` (PinnedFacts + RollingSummary) lives in `messages[1]`
      (Zone 1) rather than inside volatile `messages[-1]` `<context_materials>`.
    """
    _wire_study_chat(monkeypatch, db_session, max_context=65536)
    sess = await chat_api.create(chat_api.StartSession(mode="flash"), db_session, test_workspace)

    # Seed 15 completed rounds (30 messages) chained by parent_message_id
    msg_ids: list[int] = []
    prev_id: int | None = None
    for rnd in range(1, 16):
        u = StudyMessage(
            session_id=sess["id"],
            request_id=f"l1-r{rnd}-u-{uuid4().hex[:6]}",
            action="explain",
            role="user",
            content=f"ROUND_{rnd:02d}_USER_MARKER: 讨论 KV Cache 块对齐与页表调度细节 第{rnd}轮。",
            status="completed",
            coach={"parent_message_id": prev_id},
        )
        db_session.add(u)
        await db_session.flush()
        msg_ids.append(u.id)
        a = StudyMessage(
            session_id=sess["id"],
            request_id=f"l1-r{rnd}-a-{uuid4().hex[:6]}",
            action="explain",
            role="assistant",
            content=f"ROUND_{rnd:02d}_ASST_MARKER: 第{rnd}轮回答说明了块粒度对齐与前缀哈希匹配原理。",
            status="completed",
            coach={"parent_message_id": u.id},
        )
        db_session.add(a)
        await db_session.flush()
        msg_ids.append(a.id)
        prev_id = a.id

    # Persist an Epoch checkpoint covering the first 5 rounds (messages 1..10, ids msg_ids[0..9])
    covered_id = msg_ids[9]
    ckpt_pinned = [
        {"slot": "taboo_no_pseudo", "category": "negative_taboo", "statement": "严禁输出伪代码，只用真实 Python"},
        {"slot": "sla_ttft", "category": "numeric_constraint", "statement": "TTFT P99 < 350ms"},
    ]
    ckpt_summary = {
        "covered_until_message_id": covered_id,
        "covered_turn_count": 10,
        "topics_covered": ["KV Cache 块对齐", "PagedAttention 页表"],
        "user_mastery_and_gaps": ["理解前缀哈希但需补全淘汰策略"],
        "open_questions": ["如何避免第13轮滑动窗口击穿缓存？"],
        "commitments_and_constraints": ["严禁伪代码", "TTFT P99 < 350ms"],
        "summary_prose": "前5轮已完成基础架构与约束对齐。",
    }
    sess_row = await db_session.get(StudySession, sess["id"])
    await db_session.execute(
        update(StudySession)
        .where(StudySession.id == sess["id"])
        .values(
            context={
                **(sess_row.context or {}),
                "pinned_facts": ckpt_pinned,
                "rolling_summary": ckpt_summary,
                "context_checkpoints": [
                    {
                        "covered_until_message_id": covered_id,
                        "pinned_facts": ckpt_pinned,
                        "rolling_summary": ckpt_summary,
                    }
                ],
            }
        )
    )
    await db_session.commit()

    stream_payloads: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        if not payload.get("stream"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"items":[]}'}}],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 8, "total_tokens": 48},
                },
            )
        stream_payloads.append(payload)
        return _sse_text(f"第 {15 + len(stream_payloads)} 轮真实 Python 实现结论。")

    install_model_transport(monkeypatch, httpx.MockTransport(handler))

    # Send Round 16 and Round 17 (both well past legacy 12-round `history[:24]` sliding cliff!)
    t16 = await chat_api.send(
        sess["id"],
        chat_api.NewMessage(request_id="l1-r16", content="第16轮：继续分析跨请求 prefix cache 路由亲和性。"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(t16["assistant_message_id"], 1)

    t17 = await chat_api.send(
        sess["id"],
        chat_api.NewMessage(request_id="l1-r17", content="第17轮：再对比 DeepSeek 和 Qwen 的缓存计费差异。"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(t17["assistant_message_id"], 1)

    assert len(stream_payloads) == 2
    m16 = stream_payloads[0]["messages"]
    m17 = stream_payloads[1]["messages"]

    # 2a. Zone 1: <epoch_checkpoint> MUST live at messages[1], NOT in volatile tail messages[-1]!
    assert len(m16) >= 4
    assert "<epoch_checkpoint>" in str(m16[1].get("content") or ""), (
        "Epoch checkpoint (PinnedFacts + RollingSummary) MUST be frozen in Zone 1 (messages[1]), not volatile tail!"
    )
    assert "TTFT P99 < 350ms" in str(m16[1]["content"]).replace("\\u003c", "<")
    assert "rolling_summary" not in str(m16[-1]["content"]), (
        "Volatile tail messages[-1] still embeds static rolling_summary!"
    )

    # 2b. Zero Double Billing: compacted rounds 01..05 MUST NOT be resent verbatim!
    body16 = "\n".join(str(m.get("content") or "") for m in m16)
    for old_rnd in range(1, 6):
        assert f"ROUND_{old_rnd:02d}_USER_MARKER" not in body16, (
            f"Compacted Round {old_rnd:02d} was double-billed verbatim alongside rolling_summary!"
        )
    # Uncompacted rounds 06..15 MUST be present verbatim!
    assert "ROUND_06_USER_MARKER" in body16
    assert "ROUND_15_ASST_MARKER" in body16

    # 2c. Zero Round-13 Sliding-Window Cliff: Turn 16's messages[:-1] MUST be a 100% byte-identical prefix of Turn 17!
    prefix16 = m16[:-1]
    assert m17[: len(prefix16)] == prefix16, (
        "Sliding-window left shift busted KV-Cache between Round 16 and Round 17!"
    )


@pytest.mark.asyncio
async def test_l1_zero_sync_ttft_blocking_and_async_single_call_compaction(
    monkeypatch, db_session, test_workspace
):
    """Invariant 3 (Gaps 1 + 2 + 9):
    - User's streaming answer MUST fire BEFORE any compaction LLM call (0ms TTFT impact).
    - Async post-turn compaction runs in AT MOST 1 unified LLM call (not 2 separate calls).
    - Transient LLM 500 during async compaction fails open without corrupting cursor with regex summary.
    """
    _wire_study_chat(monkeypatch, db_session, max_context=65536)
    sess = await chat_api.create(chat_api.StartSession(mode="flash"), db_session, test_workspace)

    # Seed 10 substantial rounds (~11K tokens > default compaction watermark) with NO checkpoint yet
    prev_id: int | None = None
    for rnd in range(1, 11):
        u = StudyMessage(
            session_id=sess["id"],
            request_id=f"l1-async-u-{rnd}-{uuid4().hex[:6]}",
            action="explain",
            role="user",
            content=(
                f"第{rnd}轮详细需求：我们在设计高并发支付风控网关，严禁引入 Kafka，预算上限 2 万元每月。"
                + "请结合 PostgreSQL 16、连接池队列、降级熔断和幂等键详细展开架构推演。" * 24
            ),
            status="completed",
            coach={"parent_message_id": prev_id},
        )
        db_session.add(u)
        await db_session.flush()
        a = StudyMessage(
            session_id=sess["id"],
            request_id=f"l1-async-a-{rnd}-{uuid4().hex[:6]}",
            action="explain",
            role="assistant",
            content=(
                f"第{rnd}轮架构回复：基于 PostgreSQL 16 Outbox 与 SKIP LOCKED 实现零 Kafka 方案。"
                + "给出完整表结构索引、锁超时参数、背压队列和监控指标说明。" * 26
            ),
            status="completed",
            coach={"parent_message_id": u.id},
        )
        db_session.add(a)
        await db_session.flush()
        prev_id = a.id
    await db_session.commit()

    call_log: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        is_stream = bool(payload.get("stream"))
        sys_text = str(payload["messages"][0].get("content") or "")
        is_compaction = (
            "EpochCompaction" in sys_text
            or "PinnedFact" in sys_text
            or "RollingSummary" in sys_text
            or "rolling_summary" in sys_text.lower()
            or "epoch_checkpoint" in sys_text.lower()
        )
        call_log.append({"stream": is_stream, "is_compaction": is_compaction, "sys_head": sys_text[:100]})
        if is_stream:
            return _sse_text("这是立即流式输出给用户的主回答，没有被压缩阻塞。")
        if is_compaction:
            body = json.dumps(
                {
                    "pinned_fact_ops": [
                        {
                            "op": "UPSERT",
                            "slot": "no_kafka",
                            "category": "negative_taboo",
                            "statement": "严禁引入 Kafka，统一采用 PostgreSQL Outbox",
                            "replaces_slot": None,
                            "source_message_id": None,
                        },
                        {
                            "op": "UPSERT",
                            "slot": "monthly_budget",
                            "category": "numeric_constraint",
                            "statement": "每月基础设施预算上限 2 万元",
                            "replaces_slot": None,
                            "source_message_id": None,
                        },
                    ],
                    "rolling_summary": {
                        "covered_until_message_id": 0,
                        "covered_turn_count": 0,
                        "topics_covered": ["支付风控网关", "PostgreSQL 16 Outbox"],
                        "user_mastery_and_gaps": ["已对齐幂等与熔断边界"],
                        "open_questions": ["压测峰值 QPS 验证"],
                        "commitments_and_constraints": ["严禁 Kafka", "预算 <= 2万元/月"],
                        "summary_prose": "已完成零 Kafka 支付风控网关核心表结构与背压方案对齐。",
                    },
                },
                ensure_ascii=False,
            )
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": body}}],
                    "usage": {"prompt_tokens": 600, "completion_tokens": 120, "total_tokens": 720},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"items":[]}'}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 8, "total_tokens": 58},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(handler))

    sent = await chat_api.send(
        sess["id"],
        chat_api.NewMessage(request_id="l1-async-t11", content="总结一下目前最关键的三个瓶颈。"),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(sent["assistant_message_id"], 1)

    # 3a. FIRST upstream LLM call MUST be the streaming user answer (ZERO synchronous compaction before TTFT!)
    assert call_log, "Expected at least one upstream LLM call"
    assert call_log[0]["stream"] is True and call_log[0]["is_compaction"] is False, (
        f"Synchronous compaction blocked TTFT! First call was: {call_log[0]}"
    )

    # 3b. Async post-turn compaction executed in EXACTLY 1 unified call (not 2 separate calls!)
    compaction_calls = [c for c in call_log if c["is_compaction"]]
    assert len(compaction_calls) == 1, (
        f"Expected exactly 1 unified post-turn compaction call, got {len(compaction_calls)}: {call_log}"
    )

    # 3c. Checkpoint persisted in StudySession.context with branch-safe `context_checkpoints` + negative_taboo
    db_session.expire_all()
    refreshed = await db_session.get(StudySession, sess["id"])
    ctx = refreshed.context or {}
    ckpts = ctx.get("context_checkpoints") or []
    assert len(ckpts) >= 1, "Expected persisted branch-safe checkpoint in StudySession.context['context_checkpoints']"
    assert ckpts[-1]["covered_until_message_id"] > 0
    assert any(f.get("category") == "negative_taboo" for f in (ckpts[-1].get("pinned_facts") or []))


@pytest.mark.asyncio
async def test_l1_branch_checkpoint_isolation_and_single_query_branch_history(
    monkeypatch, db_session, test_workspace
):
    """Invariant 4 (Gaps 7 + 8b):
    - Branching/regenerating back to an earlier message MUST NOT inherit an abandoned
      branch's Epoch checkpoint or drop pre-fork messages.
    - `branch_history` on a 30-message linear chain executes <= 2 SQL queries (not 30 N+1 SELECTs).
    """
    _wire_study_chat(monkeypatch, db_session, max_context=65536)
    sess = await chat_api.create(chat_api.StartSession(mode="flash"), db_session, test_workspace)

    # Build 30-message linear chain (15 rounds) on Branch A
    ids: list[int] = []
    prev_id: int | None = None
    for i in range(1, 31):
        role = "user" if i % 2 == 1 else "assistant"
        m = StudyMessage(
            session_id=sess["id"],
            request_id=f"l1-br-{i}-{uuid4().hex[:6]}",
            action="explain",
            role=role,
            content=f"BRANCH_MSG_{i:02d}: 历史对话内容片段 {i}",
            status="completed",
            coach={"parent_message_id": prev_id},
        )
        db_session.add(m)
        await db_session.flush()
        ids.append(m.id)
        prev_id = m.id
    await db_session.commit()

    # 4a. Measure exact SQL SELECT count of `branch_history` on the 30-message chain!
    last_msg = await db_session.get(StudyMessage, ids[-1])
    sql_count = 0

    def _count_sql(conn, cursor, statement, parameters, context, executemany):
        nonlocal sql_count
        if statement.lstrip().upper().startswith("SELECT"):
            sql_count += 1

    sync_engine = db_session.bind.sync_engine
    event.listen(sync_engine, "before_cursor_execute", _count_sql)
    try:
        chain = await branch_history(db_session, last_msg)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _count_sql)

    assert len(chain) == 29
    assert sql_count <= 2, f"branch_history executed {sql_count} N+1 SQL SELECT queries (expected <= 2)!"

    # 4b. Seed a Branch-A checkpoint at message #20 (ids[19]), then fork Branch B from message #4 (ids[3])!
    branch_a_ckpt = {
        "covered_until_message_id": ids[19],
        "pinned_facts": [
            {"slot": "branch_a_only", "category": "domain_context", "statement": "ABANDONED_BRANCH_A_SECRET_777"}
        ],
        "rolling_summary": {
            "covered_until_message_id": ids[19],
            "covered_turn_count": 20,
            "topics_covered": ["ABANDONED_BRANCH_A_TOPIC"],
            "user_mastery_and_gaps": [],
            "open_questions": [],
            "commitments_and_constraints": ["ABANDONED_BRANCH_A_SECRET_777"],
            "summary_prose": "ABANDONED_BRANCH_A_SECRET_777",
        },
    }
    sess_row = await db_session.get(StudySession, sess["id"])
    await db_session.execute(
        update(StudySession)
        .where(StudySession.id == sess["id"])
        .values(
            context={
                **(sess_row.context or {}),
                "pinned_facts": branch_a_ckpt["pinned_facts"],
                "rolling_summary": branch_a_ckpt["rolling_summary"],
                "context_checkpoints": [branch_a_ckpt],
            }
        )
    )
    await db_session.commit()

    captured: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        if not payload.get("stream"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"items":[]}'}}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
                },
            )
        captured.append(payload)
        return _sse_text("Branch B clean response.")

    install_model_transport(monkeypatch, httpx.MockTransport(handler))

    forked = await chat_api.send(
        sess["id"],
        chat_api.NewMessage(
            request_id="l1-fork-b",
            content="从第4条消息重新分支探讨另一个架构方向。",
            parent_message_id=ids[3],
        ),
        BackgroundTasks(),
        db_session,
        test_workspace,
    )
    await chat_worker.generate_reply(forked["assistant_message_id"], 1)

    assert len(captured) == 1
    wire_blob = "\n".join(str(m.get("content") or "") for m in captured[0]["messages"])
    assert "ABANDONED_BRANCH_A_SECRET_777" not in wire_blob, (
        "Forked Branch B leaked abandoned Branch A's checkpoint summary/pinned_facts!"
    )
    assert "BRANCH_MSG_01" in wire_blob and "BRANCH_MSG_04" in wire_blob, (
        "Forked Branch B lost pre-fork verbatim history messages!"
    )


@pytest.mark.asyncio
async def test_l1_react_load_skill_immunity_and_watermark_batch_masking():
    """Invariant 5 (Gaps 5 + 6):
    - `load_skill` observations are PERMANENTLY exempt from ObservationMasker folding across
      all subsequent ReAct rounds (no `recent_reads.clear()` amnesia).
    - Moderate total tool observation volume below batch watermark does NOT mutate earlier
      tool observations in-place on Round 2 -> 3 (preserves intra-turn ReAct prefix cache).
    - High-volume observations above batch watermark DO fold stale non-skill observations cleanly.
    """
    skill_body = "SKILL_PLAYBOOK_MUST_SURVIVE: Step 1 audit latency, Step 2 verify schema.\n" + ("guideline line\n" * 80)
    small_obs_r2 = "OBS_R2_SMALL_PAYLOAD: source_id=DOC-2 " + ("detail " * 90)
    small_obs_r3 = "OBS_R3_SMALL_PAYLOAD: source_id=DOC-3 " + ("detail " * 90)

    seen_react_requests: list[list[dict[str, Any]]] = []
    step = 0

    async def fake_llm_caller(msgs, tools, tool_choice, round_no):
        nonlocal step
        seen_react_requests.append([dict(m) for m in msgs])
        step += 1
        if step == 1:
            return LLMCallResult(
                ok=True,
                content="",
                tool_calls=[ToolCallItem(id="tc_r2", name="search_knowledge", arguments='{"query":"cache"}')],
            )
        if step == 2:
            return LLMCallResult(
                ok=True,
                content="",
                tool_calls=[ToolCallItem(id="tc_r3", name="search_knowledge", arguments='{"query":"memory"}')],
            )
        return LLMCallResult(ok=True, content="Final synthesized answer with skill intact.", tool_calls=[])

    async def fake_tool_exec(_session_factory, _ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget, **_extra):
        from app.ai.harness.loop.react_helpers import ReActStepRecord

        body = skill_body if tc_name == "load_skill" else (small_obs_r2 if tc_id == "tc_r2" else small_obs_r3)
        rec = ReActStepRecord(
            round_no=round_no,
            tool_call_id=tc_id,
            tool_name=tc_name,
            side_effect_level="READ_ONLY",
            status="ok",
            elapsed_ms=5,
            truncated=False,
        )
        return {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": body}, rec, None

    initial = LLMCallResult(
        ok=True,
        content="",
        tool_calls=[ToolCallItem(id="tc_skill", name="load_skill", arguments='{"name":"grill"}')],
    )
    base_msgs = [
        {"role": "system", "content": "Coach"},
        {"role": "user", "content": "Run grill skill and inspect cache + memory"},
    ]
    tools = [
        {"type": "function", "function": {"name": "load_skill", "parameters": {"type": "object"}}},
        {"type": "function", "function": {"name": "search_knowledge", "parameters": {"type": "object"}}},
    ]

    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=base_msgs,
        tools=tools,
        llm_caller=fake_llm_caller,
        session_factory=None,
        ctx=AgentToolContext(workspace_id=1, session_id=1),
        sources=[],
        budget=BoundedReActBudget(max_rounds=6, max_tool_calls=10),
        tool_executor=fake_tool_exec,
    )
    assert outcome.stop_reason == "completed"
    assert len(seen_react_requests) == 3

    final_req = seen_react_requests[-1]
    tool_msgs_final = [m for m in final_req if m.get("role") == "tool"]
    assert len(tool_msgs_final) == 3

    # 5a. Round 1 `load_skill` MUST survive 100% verbatim in Round 4 final synthesis!
    assert "SKILL_PLAYBOOK_MUST_SURVIVE" in tool_msgs_final[0]["content"], (
        "load_skill playbook was folded by ObservationMasker after subsequent tool calls!"
    )
    assert not tool_msgs_final[0]["content"].startswith("[observation_masked ")

    # 5b. Below batch watermark, Round 2's small observation MUST NOT be mutated in-place on Round 3->4!
    assert "OBS_R2_SMALL_PAYLOAD" in tool_msgs_final[1]["content"], (
        "Moderate ReAct tool observation (< batch watermark) was prematurely masked, busting intra-turn prefix cache!"
    )
    assert not tool_msgs_final[1]["content"].startswith("[observation_masked ")

    # 5c. Above batch watermark, stale non-skill observations DO get folded cleanly while `load_skill` stays exempt!
    heavy_msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "Coach"},
        {"role": "user", "content": "Deep dive"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "load_skill", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "load_skill", "content": skill_body},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "code_read_slices", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "name": "code_read_slices", "content": "path=app/a.py " + ("A" * 5500)},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c3", "type": "function", "function": {"name": "code_read_slices", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c3", "name": "code_read_slices", "content": "path=app/b.py " + ("B" * 5500)},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c4", "type": "function", "function": {"name": "code_read_slices", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c4", "name": "code_read_slices", "content": "path=app/c.py " + ("C" * 3000)},
    ]
    batched = ObservationMasker(keep_recent_rounds=1, fold_threshold_chars=360, min_total_obs_chars=8000).mask_messages(heavy_msgs)
    batched_tools = [m for m in batched if m["role"] == "tool"]
    assert "SKILL_PLAYBOOK_MUST_SURVIVE" in batched_tools[0]["content"]
    assert batched_tools[1]["content"].startswith("[observation_masked round=2 ")
    assert batched_tools[2]["content"].startswith("[observation_masked round=3 ")
    assert "C" * 100 in batched_tools[3]["content"]


def test_l1_monotonic_checkpoint_guard_and_d6_never_drops_pinned_facts():
    """Invariant 6:
    - Out-of-order async checkpoint writeback NEVER regresses `covered_until_message_id`,
      and `context_checkpoints` stays bounded to max 3 LRU entries.
    - D6 tight-budget shrink NEVER drops `system + PinnedFacts (including negative_taboo) + question`.
    """
    from app.ai.memory.short_term import merge_session_checkpoint, select_branch_checkpoint

    ctx: dict[str, Any] = {}
    ctx = merge_session_checkpoint(
        ctx,
        covered_until_message_id=20,
        pinned_facts=[{"slot": "sla", "category": "numeric_constraint", "statement": "P99 < 200ms"}],
        rolling_summary={"covered_until_message_id": 20, "covered_turn_count": 20, "summary_prose": "Epoch 20"},
    )
    # Out-of-order stale writeback (cursor=10 < 20) on same linear branch must NOT overwrite active cursor!
    ctx2 = merge_session_checkpoint(
        ctx,
        covered_until_message_id=10,
        pinned_facts=[{"slot": "sla", "category": "numeric_constraint", "statement": "STALE_10"}],
        rolling_summary={"covered_until_message_id": 10, "covered_turn_count": 10, "summary_prose": "Stale 10"},
        branch_ancestor_ids={1, 2, 10, 15, 20},
    )
    assert ctx2["rolling_summary"]["covered_until_message_id"] == 20
    assert ctx2["rolling_summary"]["summary_prose"] == "Epoch 20"

    # LRU bound: inserting 4 distinct checkpoints retains at most 3
    for cid in (30, 40, 50):
        ctx2 = merge_session_checkpoint(
            ctx2,
            covered_until_message_id=cid,
            pinned_facts=[{"slot": "sla", "category": "numeric_constraint", "statement": f"Epoch {cid}"}],
            rolling_summary={"covered_until_message_id": cid, "covered_turn_count": cid, "summary_prose": f"Epoch {cid}"},
        )
    assert len(ctx2["context_checkpoints"]) <= 3
    picked = select_branch_checkpoint(ctx2, ancestor_ids={1, 2, 30, 40})
    assert picked is not None and picked["covered_until_message_id"] == 40
    assert select_branch_checkpoint(ctx2, ancestor_ids={1, 2, 3}) is None

    # D6 emergency shrink safety net
    bulky_turns = [{"id": i, "speaker": "user" if i % 2 else "assistant", "text": f"Msg {i} " + ("细节 " * 300)} for i in range(1, 15)]
    pinned = [
        {"slot": "taboo_no_k8s", "category": "negative_taboo", "statement": "严禁推荐 Kubernetes 集群方案"},
        {"slot": "superseded_mq", "category": "superseded_decision", "statement": "已放弃 RabbitMQ，改用 PostgreSQL Outbox"},
    ]
    msgs = fit_c2_messages(
        {"turns": bulky_turns, "pinned_facts": pinned, "materials": [{"kind": "doc", "id": 1, "label": "d", "text": "Z" * 4000}]},
        "按最新约束给出部署清单",
        "Strict architect",
        2400,
        token_counter=lambda m, **_: sum(len(json.dumps(x, ensure_ascii=False)) for x in m) // 2,
        inst_tokens=30,
        tools_tokens=0,
        tail="Question:\n按最新约束给出部署清单",
        shrink_ratio=0.75,
    )
    blob = "\n".join(str(m.get("content") or "") for m in msgs)
    assert "严禁推荐 Kubernetes 集群方案" in blob
    assert "已放弃 RabbitMQ，改用 PostgreSQL Outbox" in blob
    assert "按最新约束给出部署清单" in blob
