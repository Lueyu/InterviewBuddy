"""Visual block deduplication, deterministic ordering, and empty-prose recovery helpers."""
from __future__ import annotations

from collections.abc import Callable, Collection
import re
from typing import Any

_VISUAL_ANCHOR_RE = re.compile(
    r"(?:(\*\*|\*|__|_)\s*\[\[\s*visual\s*:\s*([A-Za-z0-9_-]{1,32})\s*\]\]\s*\1"
    r"|\[\[\s*visual\s*:\s*([A-Za-z0-9_-]{1,32})\s*\]\])",
    re.IGNORECASE,
)
_CODE_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def strip_invalid_visual_anchors(text: str, valid_block_ids: Collection[str]) -> str:
    """Remove unknown/duplicate `[[visual:id]]` anchors (and wrappers) outside fenced code blocks; canonicalize valid ones."""
    if not text or "[[" not in text:
        return text
    valid = {str(bid).strip() for bid in valid_block_ids if str(bid).strip()}
    seen_valid: set[str] = set()
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    changed = False
    dropped_standalone = False

    for line in lines:
        fence_match = _CODE_FENCE_RE.match(line)
        if fence_match:
            tok = fence_match.group(1)
            trailing = line[fence_match.end() :].strip()
            if not in_fence:
                in_fence, fence_char, fence_len = True, tok[0], len(tok)
            elif tok[0] == fence_char and len(tok) >= fence_len and not trailing:
                in_fence, fence_char, fence_len = False, "", 0
            out.append(line)
            dropped_standalone = False
            continue
        if in_fence:
            out.append(line)
            continue
        if dropped_standalone and not line.strip():
            # Avoid leaving triple blank lines where a standalone anchor line was removed.
            if out and not out[-1].strip():
                continue
        dropped_standalone = False
        if "[[" not in line:
            out.append(line)
            continue

        def _repl(m: re.Match[str]) -> str:
            bid = (m.group(2) or m.group(3) or "").strip()
            if bid in valid and bid not in seen_valid:
                seen_valid.add(bid)
                return f"[[visual:{bid}]]"
            return ""

        cleaned = _VISUAL_ANCHOR_RE.sub(_repl, line)
        if cleaned != line:
            changed = True
            if not cleaned.strip():
                dropped_standalone = True
                continue
        out.append(cleaned)
    if not changed:
        return text
    return "".join(out).strip()

_VISUAL_PRIORITY: dict[str, int] = {
    "diagram": 0,
    "analogy_card": 1,
    "mindmap": 2,
    "formula_breakdown": 3,
    "code_block": 4,
    "chart": 5,
    "table": 6,
    "step_stepper": 7,
    "interactive_lab": 8,
    "demo": 9,
    "interview_playbook": 10,
    "micro_check": 11,
    "coach_retake_card": 12,
    "jd_battleground_card": 13,
}


def filter_non_visual_tools(tools: list[dict] | None) -> list[dict] | None:
    """Suppress ONLY visual rendering tools (`render_visual` / `render_*`), keeping retrieval/code/memory tools."""
    if tools is None:
        return None
    kept: list[dict] = []
    for item in tools:
        fn = item.get("function") if isinstance(item, dict) and isinstance(item.get("function"), dict) else item
        name = str(fn.get("name") or "") if isinstance(fn, dict) else ""
        if name == "render_visual" or name.startswith("render_"):
            continue
        kept.append(item)
    return kept or None


def _normalize_block_title(title: object) -> str:
    return " ".join(str(title or "").strip().lower().split())


def _dedup_and_order_blocks(
    tool_blocks: list[dict],
    fence_blocks: list[dict],
    *,
    max_blocks: int,
) -> list[dict]:
    """Suppress unsolicited fence_blocks when native tool_blocks ran, deduplicate, and preserve native emission order."""
    from_tools = bool(tool_blocks)
    candidate_blocks = list(tool_blocks) if from_tools else list(fence_blocks)
    deduped: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    for blk in candidate_blocks:
        if not isinstance(blk, dict):
            continue
        b_type = str(blk.get("type") or "")
        norm_title = _normalize_block_title(blk.get("title"))
        if norm_title:
            key = (b_type, norm_title)
            if key in seen_keys:
                continue
            seen_keys.add(key)
        deduped.append(blk)
    capped = deduped[:max_blocks]
    if from_tools:
        # Preserve native tool emission order and existing IDs so inline visual parts and [[visual:bN]] anchors stay aligned.
        used_ids: set[str] = set()
        next_idx = 1
        for block in capped:
            raw_id = str(block.get("id") or "").strip()
            if raw_id and raw_id not in used_ids:
                used_ids.add(raw_id)
                continue
            while f"b{next_idx}" in used_ids:
                next_idx += 1
            block["id"] = f"b{next_idx}"
            used_ids.add(block["id"])
        return capped
    ordered = sorted(
        capped,
        key=lambda b: _VISUAL_PRIORITY.get(str(b.get("type") or ""), 99),
    )
    for pos, block in enumerate(ordered):
        block["id"] = f"b{pos + 1}"
    return ordered


def _recover_block_summary_prose(
    blocks: list[dict],
    proposal_blocks: list[dict],
) -> str:
    """Build fallback prose from block titles/summaries when DSML stripping or visual-only tools leave empty text."""
    summary_src = [*blocks, *proposal_blocks]
    summary_parts = []
    for b in summary_src[:3]:
        b_title = str(b.get("title") or "").strip()
        b_summary = str(b.get("summary") or b.get("rationale") or "").strip()
        if b_title and b_summary:
            summary_parts.append(f"**{b_title}**：{b_summary}")
        elif b_title:
            summary_parts.append(f"**{b_title}**")
    return "\n\n".join(summary_parts)


def assemble_study_blocks_and_prose(
    *,
    raw_text: str,
    sources: list,
    tool_blocks: list[dict],
    proposal_blocks: list[dict],
    text_only_request: bool,
    max_blocks: int,
    extract_blocks_fn: Callable[[str, list], tuple[str, list[dict]]],
    strip_dsml_fn: Callable[[str], tuple[str, bool]],
    trace: dict,
    initial_dsml_stripped: bool = False,
    meta: dict | None = None,
    react_outcome: Any = None,
    validate_retake_card_fn: Callable[..., tuple[dict | None, str | None]] | None = None,
    sanitize_block_provenance_fn: Callable[[dict, list], dict] | None = None,
) -> tuple[str, str, list[dict]]:
    """Sanitize DSML, extract/dedup/order visual blocks, and recover summary prose if empty."""
    cleaned_raw, raw_dsml_stripped = strip_dsml_fn(raw_text)
    if (
        initial_dsml_stripped
        or raw_dsml_stripped
        or (meta or {}).get("dsml_stripped")
        or (react_outcome is not None and ((react_outcome.final_result.meta or {}).get("dsml_stripped")))
    ):
        trace["dsml_stripped"] = True
    content, fence_blocks = extract_blocks_fn(cleaned_raw, sources)
    blocks = [] if text_only_request else _dedup_and_order_blocks(tool_blocks, fence_blocks, max_blocks=max_blocks)
    if blocks:
        coach_ctx = (trace or {}).get("coach_context") if isinstance(trace, dict) else {}
        if not isinstance(coach_ctx, dict):
            coach_ctx = {}
        if not coach_ctx:
            for src in sources or ():
                if isinstance(src, dict) and src.get("kind") in ("coach_context", "turn_context"):
                    coach_ctx = src
                    break
        turn_sources = list(sources or ())
        trusted_expand = bool(coach_ctx.get("trusted_user_expand") is True)
        retake_cards_emitted = 0
        validated_blocks: list[dict] = []
        for blk in blocks:
            bkind = str(blk.get("type") or blk.get("kind") or "")
            if bkind == "coach_retake_card":
                if retake_cards_emitted >= 1:
                    trace["coach_retake_suppressed"] = True
                    continue
                if validate_retake_card_fn is not None:
                    payload = blk["data"] if isinstance(blk.get("data"), dict) else blk
                    cleaned, err = validate_retake_card_fn(
                        payload,
                        user_answer=str(coach_ctx.get("user_answer") or ""),
                        pack_id=str(coach_ctx.get("pack_id") or "ai-engineering"),
                        coach_feedback=str(coach_ctx.get("coach_feedback") or "on"),
                        auto_retake_count=int(coach_ctx.get("auto_retake_count") or 0),
                        force_retake=trusted_expand,
                        trusted_user_expand=trusted_expand,
                        sources=turn_sources,
                        workspace_id=coach_ctx.get("workspace_id"),
                    )
                    if err or cleaned is None:
                        trace["coach_retake_suppressed"] = True
                        continue
                    retake_cards_emitted += 1
                    if isinstance(blk.get("data"), dict):
                        blk = {**blk, "data": cleaned, "force_retake": bool(trusted_expand)}
                    else:
                        blk = {**blk, **cleaned, "force_retake": bool(trusted_expand)}
                else:
                    retake_cards_emitted += 1
            elif sanitize_block_provenance_fn is not None:
                blk = sanitize_block_provenance_fn(blk, turn_sources)
            validated_blocks.append(blk)
        blocks = validated_blocks
    if blocks:
        trace["visual_tools"] = [b.get("tool") or b.get("type") for b in blocks]
    if proposal_blocks:
        trace["proposal_tools"] = [b.get("tool_name") or b.get("type") for b in proposal_blocks]
    valid_ids = {str(b.get("id") or "").strip() for b in blocks if isinstance(b, dict) and str(b.get("id") or "").strip()}
    content = strip_invalid_visual_anchors(content, valid_ids)
    if not content.strip() and (blocks or proposal_blocks):
        content = _recover_block_summary_prose(blocks, proposal_blocks)
        if content and trace.get("dsml_stripped"):
            trace["dsml_block_summary_recovered"] = True
    return cleaned_raw, content, blocks


dedup_and_order_blocks = _dedup_and_order_blocks
recover_block_summary_prose = _recover_block_summary_prose

__all__ = [
    "_VISUAL_PRIORITY",
    "_dedup_and_order_blocks",
    "_normalize_block_title",
    "_recover_block_summary_prose",
    "assemble_study_blocks_and_prose",
    "dedup_and_order_blocks",
    "filter_non_visual_tools",
    "recover_block_summary_prose",
    "strip_invalid_visual_anchors",
]
