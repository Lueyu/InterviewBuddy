"""优先级预算装配器与上下文溢出单次自适应缩容重试（D6 Context Shrink Refit）。"""
from __future__ import annotations

from app.ai.memory.short_term.pinned_facts import extract_pinned_facts_from_turns
from collections.abc import Callable, Mapping, Sequence
import json
from typing import Any

from app.ai.memory.short_term.pinned_facts import RECENT_TURN_WINDOW, load_pinned_facts
from app.ai.memory.short_term.rolling_summary import load_rolling_summary, summarize_turns_deterministic
from app.ai.harness.context.untrusted_envelope import source_json

def fit_c2_messages(
    data: Mapping[str, Any],
    question: str,
    instruction: str,
    capacity: int,
    *,
    tools=None,
    language: str = "zh-CN",
    provider: str | None = None,
    model: str | None = None,
    token_counter: Callable[..., int],
    inst_tokens: int,
    tools_tokens: int,
    tail: str,
    shrink_ratio: float | None = None,
    target_prompt_limit: int | None = None,
) -> list[dict[str, Any]]:
    """Budgeted message assembly with never-truncated Pinned Facts & structured Rolling Summary.

    Priority retention order under tight context windows:
    1. System instruction + ``pinned_facts`` (NEVER truncated) + latest user question.
    2. ``rolling_summary`` (structured recap covering evicted earlier turns).
    3. Recent verbatim dialogue turns (newest first; evicted turns fold into ``rolling_summary``).
    4. Retrieved ``materials`` (code/RAG excerpts — trimmed cleanly before sacrificing ``pinned_facts``).
    """
    material = dict(data)
    raw_turns = list(material.pop("turns", []))
    turns = [
        {"id": t.get("id"), "speaker": t.get("speaker", "user"), "text": str(t.get("text") or "")}
        for t in raw_turns
    ]
    raw_materials = [dict(m) for m in (material.get("materials") or []) if isinstance(m, Mapping)]
    if raw_materials:
        material["materials"] = raw_materials

    all_for_facts = [*raw_turns]
    if question.strip():
        all_for_facts.append({"id": None, "speaker": "user", "text": question})
    pinned = extract_pinned_facts_from_turns(all_for_facts, load_pinned_facts(material))[0]
    if pinned:
        material["pinned_facts"] = [{"category": f["category"], "statement": f["statement"]} for f in pinned]

    existing_summary = load_rolling_summary(material)
    evicted_buffer: list[dict[str, Any]] = []

    def render() -> list[dict[str, Any]]:
        envelope = dict(material)
        effective_summary: dict[str, Any] | None = None
        if evicted_buffer:
            effective_summary = summarize_turns_deterministic(
                evicted_buffer,
                prior_summary=existing_summary,
                pinned_facts=pinned,
            )
            envelope["earlier_excerpts"] = [
                {"id": old["id"], "speaker": old["speaker"], "compacted": True}
                for old in evicted_buffer[-12:]
            ]
        elif existing_summary is not None:
            effective_summary = existing_summary

        # Pillar 1 (4-Zone Prefix Layout): When a persisted Epoch checkpoint exists (rolling_summary),
        # freeze PinnedFacts + RollingSummary in Zone 1 (`messages[1]`) rather than volatile tail `messages[-1]`.
        use_zone1_checkpoint = effective_summary is not None
        if use_zone1_checkpoint:
            envelope.pop("pinned_facts", None)
            envelope.pop("rolling_summary", None)
        elif pinned:
            envelope["pinned_facts"] = [{"category": f["category"], "statement": f["statement"]} for f in pinned]

        envelope["recent_turn_ids"] = [t["id"] for t in turns if t.get("id") is not None]
        ctx_json = source_json(envelope)
        final_user = f"<context_materials>\n{ctx_json}\n</context_materials>\n\n{tail}"
        msgs: list[dict[str, Any]] = [{"role": "system", "content": instruction}]
        if use_zone1_checkpoint:
            ckpt_payload: dict[str, Any] = {}
            if pinned:
                ckpt_payload["pinned_facts"] = [
                    {"slot": f["slot"], "category": f["category"], "statement": f["statement"]}
                    for f in pinned
                ]
            ckpt_payload["rolling_summary"] = effective_summary
            msgs.append(
                {
                    "role": "user",
                    "content": f"<epoch_checkpoint>\n{source_json(ckpt_payload, sort_keys=True)}\n</epoch_checkpoint>",
                }
            )
            # Keep strict user/assistant role alternation across all model providers when next turn is user
            if not turns or turns[0].get("speaker") != "assistant":
                msgs.append({"role": "assistant", "content": "[epoch_checkpoint_acknowledged]"})
        for t in turns:
            role = "assistant" if t["speaker"] == "assistant" else "user"
            msgs.append({"role": role, "content": t["text"]})
        msgs.append({"role": "user", "content": final_user})
        return msgs

    effective_capacity = int(capacity * shrink_ratio) if shrink_ratio is not None else capacity
    limit = max(inst_tokens + tools_tokens + 128, effective_capacity - 1500)
    if target_prompt_limit is not None:
        limit = min(limit, max(inst_tokens + tools_tokens + 128, int(target_prompt_limit)))
    is_shrinking = shrink_ratio is not None or target_prompt_limit is not None
    result = render()

    def _tokens(msgs: list[dict[str, Any]]) -> int:
        return token_counter(msgs, tools=tools, provider=provider, model=model)

    min_verbatim_turns = 2 if not is_shrinking else 1
    while _tokens(result) > limit and len(turns) > min_verbatim_turns:
        old = turns.pop(0)
        evicted_buffer.append(old)
        result = render()

    # Next trim verbose RAG/code materials text before truncating structured summary or recent turns.
    if _tokens(result) > limit and material.get("materials"):
        trimmed_mats = []
        for idx, mat in enumerate(material["materials"]):
            if idx >= 4 and len(material["materials"]) > 4:
                continue
            item = dict(mat)
            txt = str(item.get("text") or "")
            item["text"] = txt[: (360 if is_shrinking else 700)]
            trimmed_mats.append(item)
        material["materials"] = trimmed_mats
        result = render()

    if _tokens(result) > limit and is_shrinking and material.get("materials"):
        material["materials"] = [{"kind": m.get("kind"), "label": m.get("label"), "text": str(m.get("text") or "")[:140]} for m in material["materials"][:2]]
        result = render()

    if _tokens(result) > limit:
        cap_turn_chars = 600 if is_shrinking else 1400
        turns = [{**t, "text": t["text"][:cap_turn_chars]} for t in turns[-min_verbatim_turns:]]
        if "earlier_excerpts" in material:
            material["earlier_excerpts"] = (material.get("earlier_excerpts") or [])[-3:]
        result = render()

    return result


def compact_react_messages_for_retry(
    react_messages: Sequence[Mapping[str, Any]],
    *,
    keep_recent_tail: int = 2,
    max_tool_chars: int = 240,
    max_recent_tool_chars: int = 600,
) -> list[dict[str, Any]]:
    """Shrink bulky ReAct tool outputs for a D6 one-shot context-overflow retry.

    Preserves message 0 (system prompt), original user context/question, and pinned facts inside
    ``<context_materials>``, while compacting oversized ``tool`` outputs cleanly.
    """
    copied = [dict(m) for m in react_messages]
    if len(copied) <= 3:
        return copied
    cutoff = max(2, len(copied) - keep_recent_tail)
    out: list[dict[str, Any]] = []
    for idx, msg in enumerate(copied):
        if msg.get("role") == "tool":
            content = str(msg.get("content") or "")
            cap = max_tool_chars if idx < cutoff else max_recent_tool_chars
            if len(content) > cap:
                msg = {
                    **msg,
                    "content": content[:cap] + "\n...[compacted tool observation due to context budget]",
                }
        out.append(msg)
    return out
