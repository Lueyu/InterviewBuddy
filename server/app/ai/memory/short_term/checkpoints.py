"""Branch-safe session checkpoints, monotonic concurrency guard & single-call Epoch compaction (Slice 1)."""
from __future__ import annotations

import json
import logging
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field, model_validator

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.ai.llm.structured_output import run_structured_completion
from app.ai.memory.short_term.pinned_facts import (
    PinnedFactOp,
    RollingSummary,
    apply_pinned_fact_ops,
    extract_pinned_facts_from_turns,
    load_pinned_facts,
)
from app.ai.memory.short_term.rolling_summary import load_rolling_summary

MAX_SESSION_CHECKPOINTS = 3
COMPACT_TRIGGER_HISTORY_TOKENS = 6_000
COMPACT_RECENT_WINDOW = 8
COMPACT_MIN_OLDER_MESSAGES = 4


class EpochCompactionResult(BaseModel):
    """Single-call unified compaction output combining PinnedFacts delta ops + RollingSummary."""

    pinned_fact_ops: list[PinnedFactOp] = Field(default_factory=list, max_length=16)
    rolling_summary: RollingSummary = Field(default_factory=RollingSummary)

    @model_validator(mode="before")
    @classmethod
    def _clamp_lengths_before_validate(cls, data: Any) -> Any:
        """Deterministically clamp minor LLM list/length overruns so valid JSON never wastes a repair call."""
        if not isinstance(data, Mapping):
            return data
        out = dict(data)
        raw_ops = out.get("pinned_fact_ops")
        if isinstance(raw_ops, list):
            clamped_ops = []
            for item in raw_ops[:16]:
                if isinstance(item, Mapping):
                    op = dict(item)
                    if isinstance(op.get("slot"), str):
                        op["slot"] = op["slot"].strip()[:64]
                    if isinstance(op.get("statement"), str):
                        op["statement"] = op["statement"].strip()[:180]
                    clamped_ops.append(op)
                else:
                    clamped_ops.append(item)
            out["pinned_fact_ops"] = clamped_ops
        raw_rs = out.get("rolling_summary")
        if isinstance(raw_rs, Mapping):
            rs = dict(raw_rs)
            for k, cap in (
                ("topics_covered", 8),
                ("user_mastery_and_gaps", 8),
                ("open_questions", 6),
                ("commitments_and_constraints", 8),
            ):
                if isinstance(rs.get(k), list):
                    rs[k] = [str(x).strip()[:160] for x in rs[k][:cap] if str(x).strip()]
            if isinstance(rs.get("summary_prose"), str):
                rs["summary_prose"] = rs["summary_prose"].strip()[:600]
            out["rolling_summary"] = rs
        return out


EPOCH_COMPACTION_UNIFIED_SYSTEM = (
    "You perform single-call anchored context compaction for a long multi-turn dialogue.\n"
    "Given `existing_pinned_facts`, optional `prior_summary`, and `turns_chunk` (older chronological turns "
    "being compacted out of the verbatim window) plus `recent_turns_preview` (recent turns staying verbatim "
    "so you can spot reversals or refinements immediately), output ONE concise valid JSON object (`EpochCompactionResult`) "
    "containing BOTH `pinned_fact_ops` and `rolling_summary`.\n"
    "Rules for `pinned_fact_ops` (minimal delta operations on durable user constraints):\n"
    "- Pin ONLY user-stated or user-confirmed durable goals, role/hardware/budget/SLA numbers, format rules, "
    "explicit prohibitions/aversions, and decision reversals. Keep each `statement` ultra-concise (<= 80 chars). Never pin unconfirmed assistant speculation.\n"
    "- CRITICAL CATEGORIES:\n"
    "  * `negative_taboo`: explicit prohibitions, dislikes, or bans ('never use X', 'no diagrams', 'avoid online courses'). "
    "Preserve the exact forbidden entity/format verbatim!\n"
    "  * `superseded_decision`: whenever the user reverses or replaces an earlier choice, emit `op='SUPERSEDE'` with "
    "`replaces_slot` set to the old slot key (if any) and state BOTH the new active decision AND the retired choice "
    "(e.g. '改用 PG Outbox，彻底放弃 Redis Streams') so the retired option never resurrects.\n"
    "  * Also supported: `user_identity`, `target_role`, `format_constraint`, `domain_context`, `numeric_constraint`, "
    "`exclusion`, `preference`.\n"
    "- Use concise lowercase snake_case slot keys (<= 64 chars) and preserve every exact number, unit, currency, and proper noun.\n"
    "- Operations: `UPSERT` (add/update), `SUPERSEDE` (invalidate `replaces_slot` and store new constraint), `REMOVE` (cancel slot).\n"
    "Rules for `rolling_summary` (covering ONLY `turns_chunk` merged with `prior_summary`):\n"
    "- Merge prior topics, verified mastery/gaps, unresolved questions, and active commitments concisely.\n"
    "- Respect all reversals and negative taboos; NEVER list retired options as active commitments.\n"
    "- Strict caps (NEVER exceed): `topics_covered` <= 8, `user_mastery_and_gaps` <= 6, `open_questions` <= 5, "
    "`commitments_and_constraints` <= 8, `summary_prose` <= 420 chars.\n"
    "- Output ONLY one valid JSON object matching:\n"
    '{"pinned_fact_ops": [{"op": "UPSERT"|"SUPERSEDE"|"REMOVE", "slot": "snake_case_key", '
    '"category": "negative_taboo|superseded_decision|numeric_constraint|format_constraint|domain_context|target_role|exclusion|preference|user_identity", '
    '"statement": "concise durable fact", "replaces_slot": null|"old_slot", "source_message_id": null|123}], '
    '"rolling_summary": {"covered_until_message_id": 0, "covered_turn_count": 0, '
    '"topics_covered": ["..."], "user_mastery_and_gaps": ["..."], "open_questions": ["..."], '
    '"commitments_and_constraints": ["..."], "summary_prose": "..."}}'
)


def _normalize_checkpoint(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    summary = load_rolling_summary({"rolling_summary": raw.get("rolling_summary")})
    raw_cid = raw.get("covered_until_message_id")
    if isinstance(raw_cid, int) and not isinstance(raw_cid, bool) and raw_cid > 0:
        cid = raw_cid
    elif summary is not None and int(summary.get("covered_until_message_id") or 0) > 0:
        cid = int(summary["covered_until_message_id"])
    else:
        return None
    facts = load_pinned_facts({"pinned_facts": raw.get("pinned_facts") or []})
    if summary is not None:
        summary = {**summary, "covered_until_message_id": cid}
    return {
        "covered_until_message_id": cid,
        "pinned_facts": facts,
        "rolling_summary": summary,
    }


def select_branch_checkpoint(
    context: Mapping[str, Any] | None,
    *,
    ancestor_ids: Collection[int] | None = None,
) -> dict[str, Any] | None:
    """Return the newest valid Epoch checkpoint whose anchor exists in the active branch ancestry.

    Prevents forked/regenerated branches from inheriting abandoned-branch summaries or falsely
    filtering out pre-fork messages. Read-compatible with legacy flat `rolling_summary` sessions.
    """
    ctx = context or {}
    ancestors = {int(i) for i in (ancestor_ids or ()) if isinstance(i, int) and not isinstance(i, bool)}

    raw_list = ctx.get("context_checkpoints")
    if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
        valid_entries: list[dict[str, Any]] = []
        for item in raw_list:
            norm = _normalize_checkpoint(item)
            if norm is None:
                continue
            if ancestors and norm["covered_until_message_id"] not in ancestors:
                continue
            valid_entries.append(norm)
        if valid_entries:
            valid_entries.sort(key=lambda c: int(c["covered_until_message_id"]), reverse=True)
            return valid_entries[0]
        # Explicit checkpoints list existed but none matched current branch -> clean branch miss!
        if raw_list:
            return None

    # Read-compat fallback for legacy sessions persisted before `context_checkpoints` existed
    legacy_summary = load_rolling_summary(ctx)
    if legacy_summary is None:
        return None
    legacy_cid = int(legacy_summary.get("covered_until_message_id") or 0)
    if legacy_cid <= 0:
        return None
    if ancestors and legacy_cid not in ancestors:
        return None
    return {
        "covered_until_message_id": legacy_cid,
        "pinned_facts": load_pinned_facts(ctx),
        "rolling_summary": legacy_summary,
    }


def merge_session_checkpoint(
    context: Mapping[str, Any] | None,
    *,
    covered_until_message_id: int,
    pinned_facts: Sequence[Mapping[str, Any]],
    rolling_summary: Mapping[str, Any],
    branch_ancestor_ids: Collection[int] | None = None,
    max_checkpoints: int = MAX_SESSION_CHECKPOINTS,
) -> dict[str, Any]:
    """Persist a branch-safe checkpoint with monotonic concurrency guard and bounded LRU (max 3)."""
    out = dict(context or {})
    incoming_cid = int(covered_until_message_id)
    if incoming_cid <= 0:
        return out

    norm_facts = load_pinned_facts({"pinned_facts": list(pinned_facts or [])})
    norm_summary = load_rolling_summary({"rolling_summary": rolling_summary})
    if norm_summary is None:
        return out
    norm_summary = {**norm_summary, "covered_until_message_id": incoming_cid}
    new_entry = {
        "covered_until_message_id": incoming_cid,
        "pinned_facts": norm_facts,
        "rolling_summary": norm_summary,
    }

    # Load existing checkpoints (seeding from legacy fields if needed)
    existing: list[dict[str, Any]] = []
    raw_list = out.get("context_checkpoints")
    if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
        for item in raw_list:
            norm = _normalize_checkpoint(item)
            if norm is not None:
                existing.append(norm)
    elif (legacy := select_branch_checkpoint(out)) is not None:
        existing.append(legacy)

    ancestors = {int(i) for i in (branch_ancestor_ids or ()) if isinstance(i, int) and not isinstance(i, bool)}
    # Monotonic same-branch concurrency guard: never regress active cursor if a newer writeback already landed
    same_branch_max = 0
    for ck in existing:
        ck_id = int(ck["covered_until_message_id"])
        if not ancestors or ck_id in ancestors:
            same_branch_max = max(same_branch_max, ck_id)
    if same_branch_max > incoming_cid:
        # Stale out-of-order writeback on the same branch -> keep existing active state unchanged!
        out["context_checkpoints"] = existing[-max_checkpoints:]
        return out

    deduped = [ck for ck in existing if int(ck["covered_until_message_id"]) != incoming_cid]
    deduped.append(new_entry)
    bounded = deduped[-max(1, int(max_checkpoints)) :]
    out["context_checkpoints"] = bounded
    # Mirror to top-level fields for backward compatibility with read-only telemetry
    out["pinned_facts"] = norm_facts
    out["rolling_summary"] = norm_summary
    return out


def _estimate_turns_tokens(turns: Sequence[Mapping[str, Any]]) -> int:
    total = 0
    for t in turns:
        txt = str(t.get("text") or t.get("content") or "")
        if txt:
            total += int(DEFAULT_TOKEN_COUNTER.count_text(txt).tokens) + 4
    return total


def should_trigger_epoch_compaction(
    turns: Sequence[Mapping[str, Any]],
    *,
    context: Mapping[str, Any],
    trigger_tokens: int = COMPACT_TRIGGER_HISTORY_TOKENS,
    recent_window: int = COMPACT_RECENT_WINDOW,
    context_capacity: int | None = None,
    ancestor_ids: Collection[int] | None = None,
) -> tuple[bool, list[dict[str, Any]], dict[str, Any] | None, int]:
    """Check Tier-0 vs Tier-2 watermark without calling any LLM.

    Returns `(should_compact, chunk_to_compact, active_prior_ckpt, uncompacted_tokens)`.
    """
    derived_ancestors = (
        {int(i) for i in ancestor_ids if isinstance(i, int) and not isinstance(i, bool)}
        if ancestor_ids is not None
        else {int(t["id"]) for t in turns if isinstance(t.get("id"), int) and not isinstance(t.get("id"), bool)}
    )
    active_ckpt = select_branch_checkpoint(context, ancestor_ids=derived_ancestors)
    covered_until = int(active_ckpt["covered_until_message_id"]) if active_ckpt else 0
    uncompacted = [
        dict(t)
        for t in turns
        if (isinstance(t.get("id"), int) and not isinstance(t.get("id"), bool) and int(t["id"]) > covered_until)
        or t.get("id") is None
    ]
    uncompacted_tokens = _estimate_turns_tokens(uncompacted)
    eff_trigger = int(trigger_tokens)
    if context_capacity is not None and context_capacity > 0:
        eff_trigger = min(eff_trigger, max(1_200, int(context_capacity * 0.40)))

    if uncompacted_tokens < eff_trigger:
        return False, [], active_ckpt, uncompacted_tokens
    if len(uncompacted) <= recent_window:
        return False, [], active_ckpt, uncompacted_tokens
    chunk = uncompacted[:-recent_window]
    if len(chunk) < COMPACT_MIN_OLDER_MESSAGES:
        return False, [], active_ckpt, uncompacted_tokens
    return True, chunk, active_ckpt, uncompacted_tokens


async def compact_session_memory_epoch_v2(
    turns: Sequence[Mapping[str, Any]],
    *,
    context: Mapping[str, Any],
    adapter: AgentAdapter | None = None,
    llm_config: Mapping[str, Any] | None = None,
    billing_scope: BillingScope | None = None,
    trigger_tokens: int = COMPACT_TRIGGER_HISTORY_TOKENS,
    recent_window: int = COMPACT_RECENT_WINDOW,
    context_capacity: int | None = None,
    ancestor_ids: Collection[int] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, Any]]:
    """Token-watermark-gated, single-call, fail-open Epoch compaction (Candidate D Pillars 2 & 3)."""
    should_run, chunk, active_ckpt, uncompacted_tokens = should_trigger_epoch_compaction(
        turns,
        context=context,
        trigger_tokens=trigger_tokens,
        recent_window=recent_window,
        context_capacity=context_capacity,
        ancestor_ids=ancestor_ids,
    )
    prior_facts = list(active_ckpt.get("pinned_facts") or []) if active_ckpt else load_pinned_facts(context)
    prior_summary = active_ckpt.get("rolling_summary") if active_ckpt else None
    pinned_facts, explicit_changed = extract_pinned_facts_from_turns(turns, prior_facts)

    telemetry: dict[str, Any] = {
        "version": "slice1-v2",
        "uncompacted_tokens": uncompacted_tokens,
        "trigger_tokens": trigger_tokens,
        "pinned_facts_count": len(pinned_facts),
        "facts_updated": explicit_changed,
        "epoch_compacted": False,
        "compaction_mode": "noop",
        "llm_calls": 0,
        "newly_compacted_turns": 0,
    }
    if not should_run:
        return pinned_facts, prior_summary, telemetry

    has_llm = adapter is not None and llm_config is not None and bool(llm_config.get("model"))
    if not has_llm:
        telemetry["compaction_mode"] = "offline_noop"
        return pinned_facts, prior_summary, telemetry

    covered_until = int((prior_summary or {}).get("covered_until_message_id") or 0)
    last_chunk_id = max(
        (int(t["id"]) for t in chunk if isinstance(t.get("id"), int) and not isinstance(t.get("id"), bool)),
        default=covered_until,
    )
    recent_preview = [
        {
            "id": t.get("id"),
            "speaker": t.get("speaker") or t.get("role") or "user",
            "text": str(t.get("text") or t.get("content") or "")[:600],
        }
        for t in turns[-recent_window:]
    ]
    payload = {
        "existing_pinned_facts": pinned_facts,
        "prior_summary": prior_summary,
        "turns_chunk": [
            {
                "id": t.get("id"),
                "speaker": t.get("speaker") or t.get("role") or "user",
                "text": str(t.get("text") or t.get("content") or "")[:1400],
            }
            for t in chunk
        ],
        "recent_turns_preview": recent_preview,
    }
    cfg = {
        **dict(llm_config or {}),
        "output_limit": max(2400, int((llm_config or {}).get("output_limit") or 2400)),
        "thinking": "disabled",
        "enable_thinking": False,
    }
    try:
        res = await run_structured_completion(
            adapter,
            [
                {"role": "system", "content": EPOCH_COMPACTION_UNIFIED_SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            EpochCompactionResult,
            cfg=cfg,
            repair_shots=1,
            billing_scope=billing_scope,
            prompt_bundle="study_chat.epoch_compaction_v2",
            span_name="context.epoch_compaction_v2",
            timeout=20.0,
        )
        telemetry["llm_calls"] = int(res.calls or 1)
        telemetry["compaction_usage"] = res.usage
        if res.ok and res.parsed is not None:
            merged_facts, llm_facts_changed = apply_pinned_fact_ops(pinned_facts, res.parsed.pinned_fact_ops)
            parsed_summary = res.parsed.rolling_summary.model_dump()
            # Deterministic backend cursor advance (LLM integer can never corrupt cursor!)
            parsed_summary["covered_until_message_id"] = last_chunk_id
            parsed_summary["covered_turn_count"] = int((prior_summary or {}).get("covered_turn_count") or 0) + len(chunk)
            validated_summary = RollingSummary.model_validate(parsed_summary).model_dump()
            telemetry.update(
                pinned_facts_count=len(merged_facts),
                facts_updated=explicit_changed or llm_facts_changed,
                epoch_compacted=True,
                compaction_mode=f"llm_unified_{res.mode}",
                newly_compacted_turns=len(chunk),
                covered_until_message_id=last_chunk_id,
            )
            return merged_facts, validated_summary, telemetry
    except (OSError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning("unified epoch compaction skipped fail-open (%s)", type(exc).__name__)

    # Fail-open: never advance cursor or pollute state with regex fallback on transient upstream failure
    telemetry["compaction_mode"] = "llm_fail_open"
    from app.platform.runtime.runtime_probes import record_memory_event

    record_memory_event("epoch_llm_fail_open")
    return pinned_facts, prior_summary, telemetry
