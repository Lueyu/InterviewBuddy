"""Benchmark C2 Long-Conversation Context Retention & Prefix Cache Stability (No external LLM spend).

Compares legacy mechanical truncation ([:180] earlier excerpts + [:1400] slice) against
Wave 4 C2 (never-truncated Pinned Facts + epoch-chunked structured Rolling Summary) across
a multi-turn dialogue containing embedded roles, negative exclusions, format limits, and SLAs.

Usage from ``server/``:
    python -m acceptance.c2_long_context_bench --turns 24 --output ../docs/benchmarks/c2-long-context-retention-20261203.json
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.platform.i18n.generation import generation_message  # noqa: E402
from app.ai.memory.short_term import EPOCH_CHUNK_SIZE, compact_session_memory_epoch, fit_c2_messages
from app.ai.primitives.token_counter import DEFAULT_TOKEN_COUNTER  # noqa: E402
from app.ai.primitives.untrusted_envelope import source_json  # noqa: E402


PLANTED_CONSTRAINTS: list[dict[str, Any]] = [
    {
        "id": "C1_ROLE",
        "turn": 1,
        "text": "我的求职目标岗位是 Senior LLM Infra Engineer，重点准备分布式推理和调度。",
        "needle": "Senior LLM Infra Engineer",
        "superseded": False,
    },
    {
        "id": "C2_NO_PSEUDO",
        "turn": 2,
        "text": "严格约束：禁止用伪代码回答，必须只讲真实代码实现逻辑。",
        "needle": "禁止用伪代码",
        "superseded": False,
    },
    {
        "id": "C3_NO_DIAGRAM",
        "turn": 3,
        "text": "请勿画图，不要输出任何流程图或 mermaid，保持文字和要点清晰。",
        "needle": "不要输出任何流程图",
        "superseded": False,
    },
    {
        "id": "C4_SLA_P99",
        "turn": 4,
        "text": "系统延迟约束：TTFT P99 < 420ms，单机推理吞吐 QPS 达到 1800。",
        "needle": "TTFT P99 < 420ms",
        "superseded": False,
    },
    {
        "id": "C5_VRAM",
        "turn": 5,
        "text": "硬件显存约束：只能使用 24GB VRAM 单卡部署，量化 budget 控制在 FP8/INT8。",
        "needle": "24GB VRAM",
        "superseded": False,
    },
    {
        "id": "C6_OLD_QUEUE",
        "turn": 6,
        "text": "我们的任务队列原本使用 Redis Streams 做消费确认。",
        "needle": "Redis Streams",
        "superseded": True,
    },
    {
        "id": "C7_STACK",
        "turn": 8,
        "text": "技术栈限定：基于 PostgreSQL 16 + asyncpg，不用 LangChain 框架。",
        "needle": "PostgreSQL 16",
        "superseded": False,
    },
    {
        "id": "C8_REJECT_LANGCHAIN",
        "turn": 10,
        "text": "更正一下：不再使用 Redis 队列，已全部改成 PostgreSQL Outbox + SKIP LOCKED。",
        "needle": "PostgreSQL Outbox + SKIP LOCKED",
        "superseded": False,
    },
]


def _count_tokens(messages: list[dict], *, tools=None, provider=None, model=None) -> int:
    return DEFAULT_TOKEN_COUNTER.count_messages(messages, tools=tools, provider=provider, model=model).tokens


def _legacy_fit_messages(data: dict[str, Any], question: str, instruction: str, capacity: int) -> list[dict]:
    """Exact pre-C2 mechanical truncation behavior preserved for paired comparison."""
    tail = f"{generation_message('study_chat.current_turn', 'zh-CN')}\n{question}"
    material = dict(data)
    turns = [{"id": t.get("id"), "speaker": t.get("speaker", "user"), "text": str(t.get("text") or "")} for t in material.pop("turns", [])]

    def render() -> list[dict]:
        envelope = {**material, "recent_turn_ids": [t["id"] for t in turns if t.get("id") is not None]}
        final_user = f"<context_materials>\n{source_json(envelope)}\n</context_materials>\n\n{tail}"
        msgs = [{"role": "system", "content": instruction}]
        for t in turns:
            msgs.append({"role": "assistant" if t["speaker"] == "assistant" else "user", "content": t["text"]})
        msgs.append({"role": "user", "content": final_user})
        return msgs

    inst_tokens = DEFAULT_TOKEN_COUNTER.count_text(instruction).tokens
    limit = max(inst_tokens + 128, capacity - 1500)
    result = render()
    while _count_tokens(result) > limit and len(turns) > 2:
        old = turns.pop(0)
        summaries = list(material.get("earlier_excerpts") or [])
        summaries.append({"id": old["id"], "speaker": old["speaker"], "excerpt": old["text"][:180]})
        material["earlier_excerpts"] = summaries[-12:]
        result = render()
    if _count_tokens(result) > limit:
        turns = [{**t, "text": t["text"][:1400]} for t in turns]
        if "earlier_excerpts" in material:
            material["earlier_excerpts"] = (material.get("earlier_excerpts") or [])[-4:]
        result = render()
    return result


def _build_dialogue(total_turns: int) -> list[dict[str, Any]]:
    by_turn = {c["turn"]: c["text"] for c in PLANTED_CONSTRAINTS}
    turns: list[dict[str, Any]] = []
    padding = " " + "我们需要深入剖析 KV Cache 分块分配、注意力权重计算与批量请求调度策略之间的耦合边界，详细论证在突发流量下的队头阻塞控制。" * 4
    msg_id = 100
    for idx in range(1, total_turns + 1):
        msg_id += 1
        user_core = by_turn.get(idx, f"第 {idx} 轮追问：请从源码与系统调度细节分析 Continuous Batching 与 Chunked Prefill。")
        turns.append({"id": msg_id, "speaker": "user", "text": user_core + padding})
        msg_id += 1
        turns.append({
            "id": msg_id,
            "speaker": "assistant",
            "text": f"第 {idx} 轮解答：我们逐模块分析调度队列与显存池约束边界。结论：需控制 P99 尾延迟并防止队列雪崩。" + padding,
        })
    return turns


async def run_benchmark(total_turns: int, output: Path | None) -> dict[str, Any]:
    turns = _build_dialogue(total_turns)
    bulky_materials = [
        {
            "kind": "project_code",
            "id": f"code-{i}",
            "label": f"engine/scheduler_{i}.py",
            "text": ("class BlockManager:\n    def allocate_kv_blocks(self, seq_len: int):\n        pass\n") * 12,
            "provenance": "project_code",
        }
        for i in range(6)
    ]
    instruction = "You are a strict engineering interview tutor adhering to user constraints."
    question = "结合前面我提出的所有目标岗位、性能指标、禁用项与技术栈，总结最优架构取舍。"
    active_constraints = [c for c in PLANTED_CONSTRAINTS if not c["superseded"]]

    # Track C2 epoch-by-epoch state & prefix stability across consecutive turns
    session_ctx: dict[str, Any] = {"topic": "LLM Inference Architecture"}
    summary_hashes: list[str] = []
    compactions_triggered = 0
    for upto in range(2, len(turns) + 1, 2):
        sub_turns = turns[:upto]
        facts, summary, telemetry = await compact_session_memory_epoch(sub_turns, context=session_ctx)
        session_ctx["pinned_facts"] = facts
        if summary is not None:
            session_ctx["rolling_summary"] = summary
        if telemetry["epoch_compacted"]:
            compactions_triggered += 1
        summary_hashes.append(hashlib.sha256(json.dumps(session_ctx.get("rolling_summary") or {}, sort_keys=True).encode("utf-8")).hexdigest())

    budgets = (3000, 4200, 6000)
    per_budget: list[dict[str, Any]] = []
    tail = f"{generation_message('study_chat.current_turn', 'zh-CN')}\n{question}"
    inst_tokens = DEFAULT_TOKEN_COUNTER.count_text(instruction).tokens

    for cap in budgets:
        base_data = {"topic": session_ctx["topic"], "materials": bulky_materials, "turns": turns}
        legacy_msgs = _legacy_fit_messages(base_data, question, instruction, cap)
        legacy_blob = "\n".join(str(m.get("content") or "") for m in legacy_msgs).replace("\\u003c", "<").replace("\\u003e", ">")
        legacy_kept = [c["id"] for c in active_constraints if c["needle"] in legacy_blob]

        c2_data = {
            "topic": session_ctx["topic"],
            "pinned_facts": session_ctx.get("pinned_facts", []),
            "rolling_summary": session_ctx.get("rolling_summary"),
            "materials": bulky_materials,
            "turns": turns,
        }
        c2_msgs = fit_c2_messages(
            c2_data,
            question,
            instruction,
            cap,
            token_counter=_count_tokens,
            inst_tokens=inst_tokens,
            tools_tokens=0,
            tail=tail,
        )
        c2_blob = "\n".join(str(m.get("content") or "") for m in c2_msgs).replace("\\u003c", "<").replace("\\u003e", ">")
        c2_kept = [c["id"] for c in active_constraints if c["needle"] in c2_blob]
        superseded_in_pinned = any(
            c["needle"] in json.dumps(session_ctx.get("pinned_facts") or [], ensure_ascii=False)
            for c in PLANTED_CONSTRAINTS
            if c["superseded"]
        )

        per_budget.append({
            "capacity_tokens": cap,
            "total_active_constraints": len(active_constraints),
            "legacy_retained_count": len(legacy_kept),
            "legacy_retention_rate": round(len(legacy_kept) / len(active_constraints), 4),
            "legacy_retained_ids": legacy_kept,
            "c2_retained_count": len(c2_kept),
            "c2_retention_rate": round(len(c2_kept) / len(active_constraints), 4),
            "c2_retained_ids": c2_kept,
            "c2_final_tokens": _count_tokens(c2_msgs),
            "legacy_final_tokens": _count_tokens(legacy_msgs),
            "superseded_fact_pruned_from_pinned": not superseded_in_pinned,
        })

    # Verify intra-epoch summary stability (same summary hash for consecutive turns between chunk compactions)
    unchanged_transitions = sum(1 for a, b in zip(summary_hashes, summary_hashes[1:]) if a == b)
    report = {
        "benchmark": "wave4_c2_long_context_retention",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dialogue_turns": total_turns,
        "dialogue_messages": len(turns),
        "epoch_chunk_size": EPOCH_CHUNK_SIZE,
        "compactions_triggered": compactions_triggered,
        "intra_epoch_summary_invariant_transitions": unchanged_transitions,
        "total_turn_transitions": max(0, len(summary_hashes) - 1),
        "pinned_facts_extracted": len(session_ctx.get("pinned_facts") or []),
        "rolling_summary_covered_turns": (session_ctx.get("rolling_summary") or {}).get("covered_turn_count", 0),
        "budgets": per_budget,
    }
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    import asyncio

    parser = argparse.ArgumentParser(description="Wave 4 C2 long-context constraint retention benchmark")
    parser.add_argument("--turns", type=int, default=24)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    report = asyncio.run(run_benchmark(args.turns, args.output))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
