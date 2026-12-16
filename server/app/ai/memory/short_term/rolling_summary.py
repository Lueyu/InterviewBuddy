"""分代块触发的结构化滚动摘要（Epoch-Chunked Rolling Summary）压缩器（C2/C9）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import logging
import re
from typing import Any

from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.ai.llm.structured_output import run_structured_completion
from app.ai.memory.short_term.pinned_facts import (
    EPOCH_CHUNK_SIZE,
    RECENT_TURN_WINDOW,
    ROLLING_SUMMARY_SYSTEM,
    RollingSummary,
    extract_pinned_facts_from_turns,
    extract_pinned_facts_structured,
    load_pinned_facts,
)

_FALLBACK_TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:/-]{2,32}|[\u4e00-\u9fff]{2,12}")
_FALLBACK_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:ms|s|GB|MB|TB|QPS|RPS|CNY|USD|bps|元|万|亿|字|轮|%|x|倍|k|K|M)")
_SUMMARY_COMMITMENT_CATS = frozenset(
    {
        "numeric_constraint",
        "numeric_sla",
        "domain_context",
        "technical_scope",
        "exclusion",
        "negative_taboo",
        "superseded_decision",
        "rejection",
    }
)


def load_rolling_summary(context: Mapping[str, Any] | None) -> dict[str, Any] | None:
    raw = (context or {}).get("rolling_summary")
    if not isinstance(raw, Mapping):
        return None
    try:
        return RollingSummary.model_validate(raw).model_dump()
    except Exception:
        return None


def _dedupe_extend(dest: list[str], items: Sequence[str], limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in [*dest, *items]:
        cleaned = re.sub(r"\s+", " ", str(raw or "").strip())
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned[:160])
        if len(out) >= limit:
            break
    return out


def summarize_turns_deterministic(
    evicted_turns: Sequence[Mapping[str, Any]],
    *,
    prior_summary: Mapping[str, Any] | None = None,
    pinned_facts: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build or merge a structured RollingSummary without an LLM call."""
    prior = load_rolling_summary({"rolling_summary": prior_summary}) or RollingSummary().model_dump()
    topics: list[str] = list(prior.get("topics_covered") or [])
    mastery_gaps: list[str] = list(prior.get("user_mastery_and_gaps") or [])
    open_qs: list[str] = list(prior.get("open_questions") or [])
    commitments: list[str] = list(prior.get("commitments_and_constraints") or [])

    last_id = int(prior.get("covered_until_message_id") or 0)
    added_turns = 0
    for turn in evicted_turns:
        tid = turn.get("id")
        if isinstance(tid, int) and not isinstance(tid, bool):
            last_id = max(last_id, tid)
        added_turns += 1
        speaker = turn.get("speaker") or turn.get("role") or "user"
        text = re.sub(r"\s+", " ", str(turn.get("text") or turn.get("content") or "").strip())
        if not text:
            continue
        first_clause = text.split("。")[0].split("\n")[0][:120].strip()
        if speaker == "user":
            if "?" in text or "？" in text:
                open_qs = _dedupe_extend(open_qs, [first_clause], 6)
            terms = [m.group(0) for m in _FALLBACK_TERM_RE.finditer(first_clause) if len(m.group(0)) >= 3]
            if terms:
                topics = _dedupe_extend(topics, [", ".join(terms[:3])], 8)
            else:
                topics = _dedupe_extend(topics, [first_clause[:80]], 8)
            nums = _FALLBACK_NUM_RE.findall(text)
            if nums:
                commitments = _dedupe_extend(commitments, [f"{first_clause[:64]} ({'; '.join(nums[:3])})"], 8)
        else:
            if any(k in text for k in ("待加强", "遗漏", "误区", "缺口", "注意", "关键在于", "总结", "结论")):
                mastery_gaps = _dedupe_extend(mastery_gaps, [first_clause[:120]], 8)
            elif first_clause:
                topics = _dedupe_extend(topics, [first_clause[:80]], 8)

    if pinned_facts:
        for f in pinned_facts:
            if f.get("category") in _SUMMARY_COMMITMENT_CATS:
                commitments = _dedupe_extend(commitments, [str(f.get("statement") or "")], 8)

    prose_parts = []
    if topics:
        prose_parts.append("已讨论主题: " + "；".join(topics[:4]))
    if commitments:
        prose_parts.append("关键约束/决策: " + "；".join(commitments[:3]))
    if mastery_gaps:
        prose_parts.append("重点反馈: " + "；".join(mastery_gaps[:3]))
    if open_qs:
        prose_parts.append("待跟进问题: " + "；".join(open_qs[-2:]))
    summary_prose = " | ".join(prose_parts)[:600] or "早期对话摘要已压缩。"

    return RollingSummary(
        covered_until_message_id=last_id,
        covered_turn_count=int(prior.get("covered_turn_count") or 0) + added_turns,
        topics_covered=topics[:8],
        user_mastery_and_gaps=mastery_gaps[:8],
        open_questions=open_qs[:6],
        commitments_and_constraints=commitments[:8],
        summary_prose=summary_prose,
    ).model_dump()


def _child_billing_scope(scope: BillingScope | None, suffix: str) -> BillingScope | None:
    if scope is None:
        return None
    return BillingScope(scope.workspace_id, f"{scope.operation}:{suffix}"[:160])


async def compact_session_memory_epoch(
    turns: Sequence[Mapping[str, Any]],
    *,
    context: Mapping[str, Any],
    adapter: AgentAdapter | None = None,
    llm_config: Mapping[str, Any] | None = None,
    billing_scope: BillingScope | None = None,
    chunk_size: int = EPOCH_CHUNK_SIZE,
    recent_window: int = RECENT_TURN_WINDOW,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, Any]]:
    """Update pinned_facts and compact any closed epoch chunk of older turns.

    Both structured PinnedFacts extraction and RollingSummary compaction run ONLY at
    Epoch boundaries (``len(uncovered) >= chunk_size``), keeping intra-epoch prefix
    serialization byte-identical for KV-Cache stability.

    Returns ``(pinned_facts, rolling_summary, telemetry)``.
    """
    existing_facts = load_pinned_facts(context)
    pinned_facts, explicit_changed = extract_pinned_facts_from_turns(turns, existing_facts)
    prior_summary = load_rolling_summary(context)
    covered_until = int((prior_summary or {}).get("covered_until_message_id") or 0)

    older_candidates = list(turns[:-recent_window]) if len(turns) > recent_window else []
    uncovered = [
        t
        for t in older_candidates
        if (isinstance(t.get("id"), int) and t["id"] > covered_until) or t.get("id") is None
    ]
    telemetry: dict[str, Any] = {
        "pinned_facts_count": len(pinned_facts),
        "facts_updated": explicit_changed,
        "pinned_facts_mode": "explicit_ops" if explicit_changed else "noop",
        "epoch_compacted": False,
        "compaction_mode": "noop",
        "newly_compacted_turns": 0,
    }
    if len(uncovered) < chunk_size:
        return pinned_facts, prior_summary, telemetry

    compacted_count = (len(uncovered) // chunk_size) * chunk_size
    chunk = uncovered[:compacted_count]

    has_llm = adapter is not None and llm_config is not None and bool(llm_config.get("model"))
    if has_llm:
        # Extract/supersede durable PinnedFacts across the closed epoch chunk plus any newer turns
        # since the prior cursor so reversals are captured right at the epoch boundary before summarizing.
        fact_turns = [
            t
            for t in turns
            if (isinstance(t.get("id"), int) and t["id"] > covered_until) or t.get("id") is None
        ]
        if not fact_turns:
            fact_turns = list(chunk)
        pinned_facts, llm_facts_changed, facts_mode = await extract_pinned_facts_structured(
            fact_turns,
            pinned_facts,
            adapter=adapter,
            llm_config=llm_config,
            billing_scope=_child_billing_scope(billing_scope, "pinned_facts"),
        )
        telemetry["pinned_facts_count"] = len(pinned_facts)
        telemetry["facts_updated"] = explicit_changed or llm_facts_changed
        telemetry["pinned_facts_mode"] = facts_mode
    else:
        telemetry["pinned_facts_mode"] = "offline_noop"

    new_summary: dict[str, Any] | None = None
    if has_llm:
        payload = {
            "prior_summary": prior_summary,
            "pinned_facts": [f["statement"] for f in pinned_facts],
            "turns_chunk": [
                {
                    "id": t.get("id"),
                    "speaker": t.get("speaker") or t.get("role") or "user",
                    "text": str(t.get("text") or t.get("content") or "")[:1200],
                }
                for t in chunk
            ],
        }
        summary_cfg = {**dict(llm_config or {}), "output_limit": int((llm_config or {}).get("output_limit") or 800)}
        if "flash" in str(summary_cfg.get("model") or "").lower():
            summary_cfg["thinking"] = "disabled"
        try:
            res = await run_structured_completion(
                adapter,
                [
                    {"role": "system", "content": ROLLING_SUMMARY_SYSTEM},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                RollingSummary,
                cfg=summary_cfg,
                repair_shots=1,
                billing_scope=billing_scope,
                prompt_bundle="study_chat.rolling_summary",
                span_name="context.rolling_summary",
                timeout=15.0,
            )
            if res.ok and res.parsed is not None:
                parsed = res.parsed.model_dump()
                last_chunk_id = max(
                    (int(t["id"]) for t in chunk if isinstance(t.get("id"), int) and not isinstance(t.get("id"), bool)),
                    default=covered_until,
                )
                # Always advance cursor deterministically from chunk IDs so hallucinated LLM integers cannot freeze future epochs.
                parsed["covered_until_message_id"] = last_chunk_id
                parsed["covered_turn_count"] = int((prior_summary or {}).get("covered_turn_count") or 0) + len(chunk)
                new_summary = RollingSummary.model_validate(parsed).model_dump()
                telemetry["compaction_mode"] = f"llm_{res.mode}"
                telemetry["compaction_usage"] = res.usage
        except (OSError, ValueError, RuntimeError) as exc:
            logging.getLogger(__name__).warning("rolling summary LLM compaction skipped (%s)", type(exc).__name__)
            new_summary = None

    if new_summary is None:
        new_summary = summarize_turns_deterministic(chunk, prior_summary=prior_summary, pinned_facts=pinned_facts)
        telemetry["compaction_mode"] = "deterministic"

    telemetry["epoch_compacted"] = True
    telemetry["newly_compacted_turns"] = len(chunk)
    telemetry["covered_until_message_id"] = new_summary["covered_until_message_id"]
    return pinned_facts, new_summary, telemetry
