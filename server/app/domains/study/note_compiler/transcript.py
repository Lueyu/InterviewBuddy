"""Active-branch transcript extraction, signal cleaning, token budgeting, and delta slicing."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.platform.i18n.core import Locale

_MD_NOISE_RE = re.compile(r"[`*_~#>]+")
_PUNCT_SPACE_RE = re.compile(r"[,.:;!?()\[\]{}\"'，。：；！？（）【】“”‘’、]+")
_MAX_ENTRY_CHARS = 12_000
_MAX_MATERIALS_PER_TURN = 6


def extract_blocks_text(blocks: object) -> str:
    """Flatten readable text from structured teaching blocks so notes never miss card content."""
    if not isinstance(blocks, list):
        return ""
    parts: list[str] = []

    def _walk(val: object) -> None:
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned and len(cleaned) >= 2:
                parts.append(cleaned)
        elif isinstance(val, list):
            for item in val[:40]:
                _walk(item)
        elif isinstance(val, dict):
            for key, inner in val.items():
                if key in {
                    "id",
                    "type",
                    "kind",
                    "basis",
                    "sources",
                    "anchor_metadata",
                    "generation_mode",
                    "raw_json",
                }:
                    continue
                _walk(inner)

    _walk(blocks)
    return "\n".join(parts)


def normalize_for_match(text: str) -> str:
    """Normalize Markdown and punctuation for tolerant lexical matching."""
    cleaned = _MD_NOISE_RE.sub("", text or "")
    cleaned = _PUNCT_SPACE_RE.sub(" ", cleaned).lower()
    return " ".join(cleaned.split())


def _compact_material_refs(materials: object) -> list[dict[str, Any]]:
    """Strip bloated retrieval chunk bodies while preserving lightweight provenance references."""
    if not isinstance(materials, list):
        return []
    out: list[dict[str, Any]] = []
    for raw in materials[:_MAX_MATERIALS_PER_TURN]:
        if not isinstance(raw, Mapping):
            continue
        slim: dict[str, Any] = {}
        for key in ("id", "title", "label", "source_kind", "kind", "path", "doc_id"):
            val = raw.get(key)
            if val is not None and str(val).strip():
                slim[key] = val if not isinstance(val, str) else val.strip()[:160]
        if slim:
            out.append(slim)
    return out


def _has_meaningful_content(msg: Any) -> bool:
    text = str(getattr(msg, "content", "") or "").strip()
    coach = getattr(msg, "coach", None)
    blocks = coach.get("blocks") if isinstance(coach, Mapping) else None
    return bool(text or extract_blocks_text(blocks))


def _active_branch_for_bucket(rows: Sequence[Any], *, include_interrupted: bool = False) -> list[Any]:
    """Walk parent_message_id edges from the latest message back to root before filtering empties."""
    if not rows:
        return []
    ordered = sorted(rows, key=lambda m: int(m.id))
    by_id = {int(m.id): m for m in ordered}
    ordered_desc = list(reversed(ordered))
    cursor = ordered[-1]
    lineage: list[Any] = [cursor]
    seen = {int(cursor.id)}

    while True:
        meta = cursor.coach if isinstance(getattr(cursor, "coach", None), Mapping) else {}
        if "parent_message_id" in meta:
            parent_id = meta.get("parent_message_id")
            if not parent_id:
                break
            try:
                pid = int(parent_id)
            except (TypeError, ValueError):
                break
            nxt = by_id.get(pid)
            if nxt is None or int(nxt.id) >= int(cursor.id) or int(nxt.id) in seen:
                break
        else:
            nxt = next((m for m in ordered_desc if int(m.id) < int(cursor.id) and int(m.id) not in seen), None)
            if nxt is None:
                break
        lineage.append(nxt)
        seen.add(int(nxt.id))
        cursor = nxt

    if include_interrupted:
        # Real voice barge-ins skip interrupted rows in parent_message_id (status=='completed' lookup)
        # and link them via voice_context.interrupted_message_id; pull those into the active branch.
        referenced_ids: set[int] = set()
        revised_ids: set[int] = set()
        for msg in lineage:
            coach = getattr(msg, "coach", None)
            if not isinstance(coach, Mapping):
                continue
            vc = coach.get("voice_context")
            if isinstance(vc, Mapping) and vc.get("interrupted_message_id"):
                try:
                    referenced_ids.add(int(vc["interrupted_message_id"]))
                except (TypeError, ValueError):
                    pass
            if coach.get("revision_of"):
                try:
                    revised_ids.add(int(coach["revision_of"]))
                except (TypeError, ValueError):
                    pass

        for msg in ordered:
            mid = int(msg.id)
            if mid in seen or getattr(msg, "status", "completed") != "interrupted":
                continue
            coach = getattr(msg, "coach", None) if isinstance(getattr(msg, "coach", None), Mapping) else {}
            parent_val = coach.get("parent_message_id")
            parent_int: int | None = None
            if parent_val is not None:
                try:
                    parent_int = int(parent_val)
                except (TypeError, ValueError):
                    parent_int = None
            if mid in referenced_ids or (parent_int in seen and mid not in revised_ids):
                lineage.append(msg)
                seen.add(mid)

    lineage.sort(key=lambda m: int(m.id))
    return [m for m in lineage if _has_meaningful_content(m)]


def select_active_branch_messages(
    messages: Sequence[Any],
    *,
    include_interrupted: bool = False,
) -> list[Any]:
    """Filter raw StudyMessage rows down to the chronological active branch per (session, project)."""
    allowed_statuses = {"completed", "interrupted"} if include_interrupted else {"completed"}
    by_bucket: dict[tuple[int, int | None], list[Any]] = {}
    bucket_order: list[tuple[int, int | None]] = []

    for msg in sorted(messages, key=lambda m: int(m.id)):
        status = getattr(msg, "status", "completed")
        if status not in allowed_statuses:
            continue
        sid = int(getattr(msg, "session_id", 0))
        raw_pid = getattr(msg, "project_id", None)
        pid = int(raw_pid) if isinstance(raw_pid, int) else None
        key = (sid, pid)
        if key not in by_bucket:
            by_bucket[key] = []
            bucket_order.append(key)
        by_bucket[key].append(msg)

    active: list[Any] = []
    for key in bucket_order:
        active.extend(_active_branch_for_bucket(by_bucket[key], include_interrupted=include_interrupted))
    active.sort(key=lambda m: int(m.id))
    return active


def build_snapshot_entries(
    messages: Sequence[Any],
    *,
    include_interrupted: bool = False,
    focus_message_id: int | None = None,
    output_language: Locale | None = None,
) -> list[dict[str, Any]]:
    """Build compact canonical snapshot entries from active-branch StudyMessage rows."""
    active_msgs = select_active_branch_messages(messages, include_interrupted=include_interrupted)
    heard_by_msg_id: dict[int, str] = {}
    if include_interrupted:
        for msg in active_msgs:
            coach = getattr(msg, "coach", None)
            vc = coach.get("voice_context") if isinstance(coach, Mapping) else None
            if isinstance(vc, Mapping) and vc.get("interrupted_message_id") and vc.get("spoken_up_to"):
                try:
                    heard_by_msg_id[int(vc["interrupted_message_id"])] = str(vc["spoken_up_to"]).strip()[:400]
                except (TypeError, ValueError):
                    pass

    snapshot: list[dict[str, Any]] = []
    for msg in active_msgs:
        coach = getattr(msg, "coach", None) if isinstance(getattr(msg, "coach", None), Mapping) else {}
        entry: dict[str, Any] = {
            "id": int(msg.id),
            "session_id": int(msg.session_id),
            "role": str(msg.role),
            "text": str(msg.content or ""),
            "materials": _compact_material_refs(getattr(msg, "sources", None)),
        }
        if include_interrupted:
            entry["status"] = str(getattr(msg, "status", "completed"))
        if coach.get("blocks"):
            entry["blocks"] = coach["blocks"]
        if coach.get("revision_of"):
            entry["revision_of"] = coach["revision_of"]
        if int(msg.id) in heard_by_msg_id:
            entry["heard_up_to"] = heard_by_msg_id[int(msg.id)]
        if focus_message_id is not None and int(msg.id) == focus_message_id:
            entry["study_focus"] = True
        snapshot.append(entry)

    if snapshot and output_language == "en":
        snapshot[0]["output_language"] = "en"
    return snapshot


def format_entry_for_llm(entry: Mapping[str, Any], *, language: Locale = "zh-CN") -> str:
    """Render one canonical snapshot entry into compact, high-signal transcript text."""
    msg_id = entry.get("id")
    role = str(entry.get("role") or "user")
    if language == "en":
        speaker = "Learner" if role == "user" else "Tutor"
        focus_label = " [FOCUS]" if entry.get("study_focus") else ""
        heard_prefix = "Heard up to: "
        ref_prefix = "Cited materials: "
    else:
        speaker = "学员" if role == "user" else "导师"
        focus_label = " [FOCUS]" if entry.get("study_focus") else ""
        heard_prefix = "学员听至此处打断："
        ref_prefix = "引用资料："

    body_text = str(entry.get("text") or "").strip()
    blocks_text = extract_blocks_text(entry.get("blocks"))
    combined = f"{body_text}\n{blocks_text}".strip() if blocks_text else body_text
    if len(combined) > _MAX_ENTRY_CHARS:
        combined = combined[:_MAX_ENTRY_CHARS].rstrip() + "\n[...]"

    lines = [f"[M{msg_id}|{speaker}]{focus_label}"]
    if entry.get("heard_up_to"):
        lines.append(f"({heard_prefix}{entry['heard_up_to']})")
    if combined:
        lines.append(combined)

    materials = entry.get("materials")
    if isinstance(materials, list) and materials:
        titles: list[str] = []
        for mat in materials[:4]:
            if isinstance(mat, Mapping):
                label = str(mat.get("title") or mat.get("label") or mat.get("path") or "").strip()
                if label and label not in titles:
                    titles.append(label)
        if titles:
            lines.append(f"[{ref_prefix}{' / '.join(titles)}]")
    return "\n".join(lines)


def count_entry_tokens(entry: Mapping[str, Any], *, language: Locale = "zh-CN", model: str | None = None) -> int:
    """Count token cost of a formatted transcript entry via the offline-safe TokenCounter."""
    formatted = format_entry_for_llm(entry, language=language)
    return int(DEFAULT_TOKEN_COUNTER.count_text(formatted, model=model).tokens) + 8


def estimate_transcript_tokens(
    entries: Sequence[Mapping[str, Any]],
    *,
    language: Locale = "zh-CN",
    model: str | None = None,
) -> int:
    """Estimate total prompt tokens for a sequence of transcript entries."""
    return sum(count_entry_tokens(item, language=language, model=model) for item in entries)


def slice_incremental_entries(
    entries: Sequence[Mapping[str, Any]],
    covered_ids: Sequence[int] | None,
    *,
    session_all_ids: Sequence[int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Split active-branch entries at the watermark covered_ids.

    Returns ``(covered_entries, new_entries, anchor_entry)``.
    Triggers a clean full recompile (``([], list(entries), None)``) whenever no prior covered ID
    survives on the active branch OR previously covered IDs from this session were superseded by a
    mid-session fork/regeneration.
    """
    normalized = [dict(e) for e in entries]
    valid_covered = {int(x) for x in (covered_ids or []) if isinstance(x, int)}
    if not valid_covered or not normalized:
        return [], normalized, None

    entry_ids = [int(e["id"]) for e in normalized if isinstance(e.get("id"), int)]
    active_set = set(entry_ids)
    overlap_ids = [mid for mid in entry_ids if mid in valid_covered]
    if not overlap_ids:
        return [], normalized, None

    # Branch divergence check: if a previously covered message belonging to this session is no
    # longer on the active branch, append-only merge would bake abandoned answers in forever.
    if session_all_ids is not None:
        session_scope = {int(x) for x in session_all_ids if isinstance(x, int)}
        if (valid_covered & session_scope) - active_set:
            return [], normalized, None
    elif entry_ids:
        lo, hi = min(entry_ids), max(entry_ids)
        if any(lo <= cid <= hi and cid not in active_set for cid in valid_covered):
            return [], normalized, None

    watermark = max(overlap_ids)
    covered: list[dict[str, Any]] = []
    new_turns: list[dict[str, Any]] = []
    for item in normalized:
        mid = int(item.get("id") or 0)
        if mid <= watermark:
            covered.append(item)
        else:
            new_turns.append(item)

    anchor = covered[-1] if covered else None
    return covered, new_turns, anchor


def chunk_entries_by_token_budget(
    entries: Sequence[Mapping[str, Any]],
    *,
    max_chunk_tokens: int,
    overlap_turns: int = 1,
    language: Locale = "zh-CN",
    model: str | None = None,
) -> list[list[dict[str, Any]]]:
    """Partition long transcripts into token-bounded chunks preserving Q&A boundaries with overlap."""
    items = [dict(e) for e in entries]
    if not items:
        return []
    budget = max(1500, int(max_chunk_tokens))
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_tokens = 0

    for item in items:
        item_tokens = count_entry_tokens(item, language=language, model=model)
        # Prefer starting a new chunk on a user turn once past 75% of budget to keep Q&A intact.
        is_good_boundary = (
            item.get("role") == "user"
            and bool(current)
            and current_tokens >= int(budget * 0.75)
        )
        exceeds_budget = bool(current) and (current_tokens + item_tokens > budget)
        if is_good_boundary or exceeds_budget:
            chunks.append(current)
            tail = current[-overlap_turns:] if overlap_turns > 0 else []
            tail_tokens = sum(count_entry_tokens(x, language=language, model=model) for x in tail)
            if tail and (tail_tokens + item_tokens > budget):
                tail = []
                tail_tokens = 0
            current = [*tail, item]
            current_tokens = tail_tokens + item_tokens
        else:
            current.append(item)
            current_tokens += item_tokens

    if current:
        chunks.append(current)
    return chunks
