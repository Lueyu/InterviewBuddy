"""长对话不可截断钉住事实（Pinned Facts）结构化提取、确定性合并器与模型定义（C9）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.ai.llm.structured_output import run_structured_completion

PINNED_FACTS_VERSION = "c9-v2"
EPOCH_CHUNK_SIZE = 6
RECENT_TURN_WINDOW = 6
MAX_PINNED_FACTS = 24
MAX_FACT_CHARS = 180

FactCategory = Literal[
    "user_identity",
    "target_role",
    "format_constraint",
    "domain_context",
    "numeric_constraint",
    "exclusion",
    "negative_taboo",
    "superseded_decision",
    "preference",
    "technical_scope",
    "numeric_sla",
    "rejection",
]


class PinnedFact(BaseModel):
    slot: str = Field(min_length=1, max_length=64)
    category: FactCategory
    statement: str = Field(min_length=1, max_length=MAX_FACT_CHARS)
    source_message_id: int | None = None


class PinnedFactOp(BaseModel):
    op: Literal["UPSERT", "SUPERSEDE", "REMOVE"]
    slot: str = Field(min_length=1, max_length=64)
    category: FactCategory
    statement: str = Field(default="", max_length=MAX_FACT_CHARS)
    replaces_slot: str | None = None
    source_message_id: int | None = None


class PinnedFactDeltaBatch(BaseModel):
    operations: list[PinnedFactOp] = Field(default_factory=list, max_length=12)


class RollingSummary(BaseModel):
    covered_until_message_id: int = 0
    covered_turn_count: int = 0
    topics_covered: list[str] = Field(default_factory=list, max_length=8)
    user_mastery_and_gaps: list[str] = Field(default_factory=list, max_length=8)
    open_questions: list[str] = Field(default_factory=list, max_length=6)
    commitments_and_constraints: list[str] = Field(default_factory=list, max_length=8)
    summary_prose: str = Field(default="", max_length=600)


PINNED_FACTS_EXTRACT_SYSTEM = (
    "You maintain a domain-neutral, non-truncatable set of durable user constraints (PinnedFacts) "
    "for a long multi-turn coaching/advisory dialogue across any industry "
    "(e.g. product management, finance/quant risk, ML systems, backend architecture, operations, design).\n"
    "Given `existing_pinned_facts` and a chronological slice of `dialogue_turns`, emit ONLY the minimal "
    "delta operations (`PinnedFactDeltaBatch`) required to keep PinnedFacts accurate.\n"
    "Extraction rules:\n"
    "- Pin ONLY durable user-stated or user-confirmed goals, role targets, output/format rules, "
    "domain/compliance/environment context, concrete numeric targets/budgets/SLAs/limits, explicit exclusions/rejections, "
    "and lasting preferences.\n"
    "- Understand colloquial, implicit, or indirect phrasing (e.g. casual rejections, mid-dialogue pivots, "
    "implicit length/tone rules) and use assistant turns solely to resolve user references ('option B', 'that tool'). "
    "Never pin unconfirmed assistant suggestions or transient questions.\n"
    "- Operations:\n"
    "  * UPSERT: add a new durable fact or refine an existing slot in place.\n"
    "  * SUPERSEDE: when the user revises, reverses, pivots away from, or replaces a prior pinned fact. "
    "Set `replaces_slot` to the EXACT existing slot key being invalidated and provide the updated constraint in `slot` + `statement`.\n"
    "  * REMOVE: when the user lifts or cancels an existing constraint without a replacement; set `slot` to the EXACT existing slot key.\n"
    "- Categories: target_role, format_constraint, domain_context, numeric_constraint, exclusion, preference "
    "(legacy categories technical_scope, numeric_sla, rejection are also accepted when updating legacy slots).\n"
    "- Use concise, specific lowercase snake_case slot keys (<= 64 chars, e.g. `target_role`, `format_length`, `peak_tps`, "
    "`audit_retention`, `risk_var_limit`) instead of generic category names so distinct constraints do not overwrite one another; "
    "reuse the exact existing slot key when modifying or replacing a fact.\n"
    "- Preserve every exact number, threshold, unit, currency, percentage, metric, and proper noun verbatim in `statement` "
    "(concise <= 160 chars, matching the user's language).\n"
    "- If no durable constraints were added, revised, or removed, return {\"operations\": []}.\n"
    "- Output ONLY one valid JSON object matching:\n"
    '{"operations": [{"op": "UPSERT"|"SUPERSEDE"|"REMOVE", "slot": "specific_snake_case_key", '
    '"category": "target_role|format_constraint|domain_context|numeric_constraint|exclusion|preference", '
    '"statement": "concise durable fact", "replaces_slot": null|"old_slot", "source_message_id": null|123}]}'
)

ROLLING_SUMMARY_SYSTEM = (
    "You maintain a lossless structured Rolling Summary for a multi-turn coaching and advisory dialogue.\n"
    "Given the optional prior RollingSummary, the immutable PinnedFacts constraints, and a closed chronological "
    "chunk of dialogue turns being compacted out of the raw prompt window, produce an updated RollingSummary JSON.\n"
    "Rules:\n"
    "- Merge prior topics, verified mastery/gaps, open unresolved questions, and concrete numbers/decisions.\n"
    "- Preserve every domain entity name, metric, error code, complexity figure, and numeric threshold verbatim.\n"
    "- Respect superseded decisions reflected in PinnedFacts; do not resurrect discarded options as active commitments.\n"
    "- Strict length caps (NEVER exceed — consolidate/merge older entries when adding new ones):\n"
    "  * topics_covered: at most 8 concise strings\n"
    "  * user_mastery_and_gaps: at most 8 concise strings\n"
    "  * open_questions: at most 6 concise strings\n"
    "  * commitments_and_constraints: at most 8 concise strings\n"
    "  * summary_prose: concise prose <= 550 characters\n"
    "- Output ONLY one valid JSON object matching:\n"
    '{"covered_until_message_id": 0, "covered_turn_count": 0, "topics_covered": ["..."], '
    '"user_mastery_and_gaps": ["..."], "open_questions": ["..."], '
    '"commitments_and_constraints": ["..."], "summary_prose": "..."}'
)

_WHITESPACE_RE = re.compile(r"\s+")
_UNDERSCORE_RUN_RE = re.compile(r"_+")


def _clean_statement(text: str) -> str:
    compact = _WHITESPACE_RE.sub(" ", (text or "").strip())
    return compact[:MAX_FACT_CHARS].strip()


def canonicalize_slot(raw_slot: str) -> str:
    """Normalize a PinnedFact slot key deterministically."""
    cleaned = _WHITESPACE_RE.sub(" ", str(raw_slot or "").strip()).lower().replace(" ", "_")
    cleaned = _UNDERSCORE_RUN_RE.sub("_", cleaned).strip("_")
    return cleaned[:64]


def _coerce_message_id(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def load_pinned_facts(context: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    raw = (context or {}).get("pinned_facts")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen_slots: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        try:
            validated = PinnedFact.model_validate(item).model_dump()
        except Exception:
            continue
        slot = canonicalize_slot(validated["slot"])
        if not slot or slot in seen_slots:
            continue
        validated["slot"] = slot
        seen_slots.add(slot)
        out.append(validated)
    return out[:MAX_PINNED_FACTS]


def apply_pinned_fact_ops(
    existing: Sequence[Mapping[str, Any]] | None,
    ops: Sequence[PinnedFactOp | Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Deterministically apply structured PinnedFact delta operations.

    Canonicalizes slot keys, applies UPSERT / SUPERSEDE (removing ``replaces_slot`` cleanly) / REMOVE,
    caps at ``MAX_PINNED_FACTS`` by recency, and outputs facts sorted by canonical slot key so
    serialization stays byte-identical across intra-epoch turns.
    """
    baseline = load_pinned_facts({"pinned_facts": list(existing or [])})
    if not ops:
        return baseline, False

    by_slot: dict[str, dict[str, Any]] = {f["slot"]: dict(f) for f in baseline}
    recency: list[str] = [f["slot"] for f in baseline]

    def _remove_slot(target: str) -> None:
        if target in by_slot:
            by_slot.pop(target, None)
        if target in recency:
            recency.remove(target)

    def _touch_slot(target: str) -> None:
        if target in recency:
            recency.remove(target)
        recency.append(target)

    for raw_op in ops:
        if isinstance(raw_op, PinnedFactOp):
            op = raw_op
        elif isinstance(raw_op, Mapping):
            try:
                op = PinnedFactOp.model_validate(raw_op)
            except Exception:
                continue
        else:
            continue

        slot = canonicalize_slot(op.slot)
        replaces = canonicalize_slot(op.replaces_slot) if op.replaces_slot else ""
        stmt = _clean_statement(op.statement)
        msg_id = _coerce_message_id(op.source_message_id)

        if op.op == "REMOVE":
            if slot:
                _remove_slot(slot)
            if replaces and replaces != slot:
                _remove_slot(replaces)
            continue

        if op.op == "SUPERSEDE":
            if replaces and replaces != slot:
                _remove_slot(replaces)
            if not slot:
                continue
            if not stmt:
                _remove_slot(slot)
                continue
        elif op.op == "UPSERT":
            if not slot or not stmt:
                continue
            if replaces and replaces != slot:
                _remove_slot(replaces)

        prev = by_slot.get(slot)
        effective_msg_id = msg_id
        if effective_msg_id is None and prev is not None and prev.get("statement") == stmt and prev.get("category") == op.category:
            effective_msg_id = _coerce_message_id(prev.get("source_message_id"))

        try:
            entry = PinnedFact(
                slot=slot,
                category=op.category,
                statement=stmt,
                source_message_id=effective_msg_id,
            ).model_dump()
        except Exception:
            continue

        by_slot[slot] = entry
        _touch_slot(slot)

    kept_slots = set(recency[-MAX_PINNED_FACTS:]) if len(recency) > MAX_PINNED_FACTS else set(by_slot.keys())
    result = [by_slot[s] for s in sorted(kept_slots) if s in by_slot]
    changed = result != baseline
    return result, changed


def extract_pinned_facts_from_turns(
    turns: Sequence[Mapping[str, Any]],
    existing: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Non-blocking deterministic helper preserving validated existing facts and applying explicit structured ops.

    Regex-based constraint guessing is removed (C9). Structured LLM extraction runs asynchronously
    at epoch boundaries via ``extract_pinned_facts_structured``.
    """
    baseline = load_pinned_facts({"pinned_facts": list(existing or [])})
    explicit_ops: list[PinnedFactOp | Mapping[str, Any]] = []
    for turn in turns:
        raw_ops = turn.get("pinned_fact_ops")
        if isinstance(raw_ops, Sequence) and not isinstance(raw_ops, (str, bytes)):
            for item in raw_ops:
                if isinstance(item, (PinnedFactOp, Mapping)):
                    explicit_ops.append(item)
    if not explicit_ops:
        return baseline, False
    return apply_pinned_fact_ops(baseline, explicit_ops)


async def extract_pinned_facts_structured(
    turns: Sequence[Mapping[str, Any]],
    existing: Sequence[Mapping[str, Any]] | None = None,
    *,
    adapter: AgentAdapter | None = None,
    llm_config: Mapping[str, Any] | None = None,
    billing_scope: BillingScope | None = None,
) -> tuple[list[dict[str, Any]], bool, str]:
    """Extract and merge PinnedFacts via schema-constrained LLM completion + deterministic merger."""
    baseline = load_pinned_facts({"pinned_facts": list(existing or [])})
    if adapter is None or llm_config is None or not llm_config.get("model"):
        return baseline, False, "offline_noop"

    dialogue_turns = [
        {
            "id": _coerce_message_id(t.get("id")),
            "speaker": t.get("speaker") or t.get("role") or "user",
            "text": str(t.get("text") or t.get("content") or "")[:1200],
        }
        for t in turns
        if str(t.get("text") or t.get("content") or "").strip()
    ]
    if not any(t["speaker"] == "user" for t in dialogue_turns):
        return baseline, False, "offline_noop"

    extract_cfg: dict[str, Any] = {
        **dict(llm_config),
        "output_limit": int(llm_config.get("output_limit") or 700),
    }
    model_name = str(extract_cfg.get("model") or "").lower()
    if "flash" in model_name:
        extract_cfg["thinking"] = "disabled"
    else:
        extract_cfg.setdefault("thinking", "disabled")

    payload = {
        "existing_pinned_facts": baseline,
        "dialogue_turns": dialogue_turns,
    }
    try:
        res = await run_structured_completion(
            adapter,
            [
                {"role": "system", "content": PINNED_FACTS_EXTRACT_SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            PinnedFactDeltaBatch,
            cfg=extract_cfg,
            repair_shots=1,
            billing_scope=billing_scope,
            prompt_bundle="study_chat.pinned_facts_extract",
            span_name="context.pinned_facts_extract",
            timeout=15.0,
        )
        if res.ok and res.parsed is not None:
            updated, changed = apply_pinned_fact_ops(baseline, res.parsed.operations)
            return updated, changed, f"llm_{res.mode}"
    except (OSError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning("pinned facts LLM extraction skipped (%s)", type(exc).__name__)

    return baseline, False, "llm_fallback_noop"
