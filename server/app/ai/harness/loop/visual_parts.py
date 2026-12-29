"""Ordered inline visual part helpers, [[visual:bN]] anchor scrubbing, span mapping, and prose stitching."""
from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from app.ai.harness.tools.visual_blocks import strip_invalid_visual_anchors
from app.ai.llm.stream import strip_dsml_markup

VISUAL_FOLLOWUP_GUIDANCE = (
    "视觉卡片已生成且已达本轮上限，本轮禁止再调用任何 `render_*` 工具；"
    "若你尚未输出图解前的引入正文，请在需要插图的段落之间单独成行写对应占位锚点 `[[visual:<id>]]`（不加反引号）；"
    "若已写完引入正文则紧接卡片自然续写核心结论，不要重复复述卡片内容。"
)
VISUAL_CONTINUE_GUIDANCE = (
    "视觉卡片已就地生成；若你尚未写出引入正文，请在正文中需要插图的位置单独成行写 `[[visual:<id>]]`（不加反引号），"
    "前端会原地替换为交互卡片；若已写出引入正文则紧接卡片自然续写解析，不要重复复述卡片内容。"
    "仅当后续独立小节确实需要第二张图解时再按需调用 `render_visual`，否则直接完成正文回答。"
)

_TRAILING_PARTIAL_ANCHOR_RE = re.compile(
    r"(?:^|\r?\n)[ \t]*(?:\*{1,2}|_{1,2})?(?:\[(?:\[(?:\s*(?:v(?:i(?:s(?:u(?:a(?:l(?:\s*(?::(?:\s*[A-Za-z0-9_-]*(?:\s*\]?)?)?)?)?)?)?)?)?)?)?)?)?)$",
    re.IGNORECASE,
)


def build_visual_tool_payload(block: Mapping[str, Any]) -> dict[str, Any]:
    """Return deterministic tool observation carrying `card_id`, `placement`, and explicit `inline_anchor`."""
    bid = str(block.get("id") or "").strip()
    return {
        "status": "rendered",
        "card_id": bid,
        "type": str(block.get("type") or ""),
        "placement": "inline",
        "inline_anchor": f"[[visual:{bid}]]",
        "hint": (
            f"If writing prose after this tool call, put `[[visual:{bid}]]` on its own line "
            "at the exact spot where this card belongs (no backticks)."
        ),
    }


def hold_back_partial_visual_anchor(text: str) -> str:
    """Trim an incomplete trailing `[[visual:...` prefix while streaming so raw brackets never flicker."""
    if not text or "[" not in text[-36:]:
        return text
    match = _TRAILING_PARTIAL_ANCHOR_RE.search(text)
    if match is None:
        return text
    tail = text[match.start() :]
    if "]]" in tail:
        return text
    return text[: match.start()].rstrip()


def stitch_visual_prose_segments(prior_parts: Sequence[str], tail_text: str) -> str:
    """Join multi-round prose around inline visual calls without false-positive short-prefix drops."""
    cleaned_prior = [p.strip() for p in prior_parts if isinstance(p, str) and p.strip()]
    tail = (tail_text or "").strip()
    if not cleaned_prior:
        return tail
    if not tail:
        return "\n\n".join(cleaned_prior)
    first = cleaned_prior[0]
    if len(first) >= 80 and tail.startswith(first[:80]):
        return tail
    kept = [p for p in cleaned_prior if not (len(p) >= 60 and p in tail)]
    return "\n\n".join([*kept, tail]) if kept else tail


def _utf16_offset_table(text: str) -> list[int] | None:
    """Map Python code-point indices to JS UTF-16 code-unit indices (returns None when ASCII/BMP-only 1:1)."""
    if text.isascii():
        return None
    has_non_bmp = any(ord(ch) > 0xFFFF for ch in text)
    if not has_non_bmp:
        return None
    offsets = [0] * (len(text) + 1)
    u = 0
    for idx, ch in enumerate(text):
        u += 2 if ord(ch) > 0xFFFF else 1
        offsets[idx + 1] = u
    return offsets


def map_text_part_spans(
    out: list[dict[str, Any]],
    text_indices: list[int],
    final_content: str,
    *,
    valid_visual_ids: Collection[str] | None = None,
) -> list[tuple[int, int, int]] | None:
    """Resolve monotonic `(out_idx, utf16_start, utf16_end)` slices of `final_content` for multi-segment text parts."""
    cursor = 0
    spans: list[tuple[int, int, int]] = []
    valid_ids = {str(b).strip() for b in (valid_visual_ids or ()) if str(b).strip()}
    for out_idx in text_indices:
        raw_chunk = str(out[out_idx].get("text") or "").strip()
        if not raw_chunk:
            return None
        chunk = raw_chunk
        pos = final_content.find(chunk, cursor)
        if pos < 0:
            cleaned_chunk = strip_invalid_visual_anchors(strip_dsml_markup(raw_chunk)[0], valid_ids).strip()
            if not cleaned_chunk:
                return None
            pos = final_content.find(cleaned_chunk, cursor)
            if pos < 0:
                return None
            chunk = cleaned_chunk
        end = pos + len(chunk)
        spans.append((out_idx, pos, end))
        cursor = end
    if not spans:
        return None
    first_idx, first_start, first_end = spans[0]
    if first_start > 0 and final_content[:first_start].strip():
        spans[0] = (first_idx, 0, first_end)
    for i in range(1, len(spans)):
        prev_end = spans[i - 1][2]
        cur_idx, cur_start, cur_end = spans[i]
        if cur_start > prev_end and final_content[prev_end:cur_start].strip():
            trimmed_start = prev_end
            while trimmed_start < cur_start and final_content[trimmed_start] in "\r\n":
                trimmed_start += 1
            spans[i] = (cur_idx, trimmed_start, cur_end)
    last_idx, last_start, last_end = spans[-1]
    if last_end < len(final_content) and final_content[last_end:].strip():
        spans[-1] = (last_idx, last_start, len(final_content))
    utf16_map = _utf16_offset_table(final_content)
    if utf16_map is None:
        return spans
    return [(idx, utf16_map[s], utf16_map[e]) for idx, s, e in spans]


def assign_unique_visual_block_id(
    block: Mapping[str, Any],
    existing_blocks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Ensure a visual block has a non-empty ID that never collides with already recorded blocks."""
    used = {str(b.get("id") or "").strip() for b in existing_blocks if isinstance(b, Mapping)}
    used.discard("")
    raw_id = str(block.get("id") or "").strip()
    if raw_id and raw_id not in used:
        return dict(block)
    next_idx = 1
    while f"b{next_idx}" in used:
        next_idx += 1
    updated = dict(block)
    updated["id"] = f"b{next_idx}"
    return updated


def build_visual_part_entry(
    round_no: int,
    block: Mapping[str, Any],
    *,
    tool_call_id: str | None = None,
) -> dict[str, Any] | None:
    """Create a canonical Plan C `visual` part entry carrying live block payload."""
    block_id = str(block.get("id") or "").strip()
    if not block_id:
        return None
    entry: dict[str, Any] = {
        "id": f"visual:{block_id}",
        "kind": "visual",
        "round": int(round_no),
        "status": "done",
        "block_id": block_id,
        "block_type": str(block.get("type") or ""),
        "block": dict(block),
    }
    if tool_call_id:
        entry["tool_call_id"] = str(tool_call_id)
    return entry


def reconcile_visual_part_items(
    items: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    final_blocks: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Prune suppressed visual parts and refresh metadata against final validated blocks."""
    blocks_by_id = {
        bid: b
        for b in final_blocks
        if isinstance(b, Mapping) and (bid := str(b.get("id") or "").strip())
    }
    kept: list[dict[str, Any]] = []
    for it in items:
        if it.get("kind") != "visual":
            kept.append(it)
            continue
        matched = blocks_by_id.get(str(it.get("block_id") or "").strip())
        if matched is None:
            by_id.pop(str(it.get("id") or ""), None)
            continue
        it["block_type"] = str(matched.get("type") or it.get("block_type") or "")
        it["block"] = dict(matched)
        kept.append(it)
    return kept


def resolve_visual_followup_guidance(
    *,
    visual_count: int,
    max_visual_blocks: int,
    visual_followup_retries: int,
    max_visual_followup_retries: int,
) -> str:
    """Select cap-enforcing or inline-continuation guidance after a visual-only round."""
    if visual_count >= max_visual_blocks or visual_followup_retries >= max_visual_followup_retries:
        return VISUAL_FOLLOWUP_GUIDANCE
    return VISUAL_CONTINUE_GUIDANCE


def resolve_visual_followup_action(
    *,
    has_new_visual: bool,
    visual_count: int,
    max_visual_blocks: int,
    visual_followup_retries: int,
    max_visual_followup_retries: int,
    has_content: bool,
) -> str:
    """Decide whether to run another visual round, break cleanly, or force prose-only completion."""
    if (
        has_new_visual
        and visual_count < max_visual_blocks
        and visual_followup_retries < max_visual_followup_retries
    ):
        return "continue_visual"
    return "break" if has_content else "exhaust_prose_only"


__all__ = [
    "VISUAL_CONTINUE_GUIDANCE",
    "VISUAL_FOLLOWUP_GUIDANCE",
    "assign_unique_visual_block_id",
    "build_visual_part_entry",
    "build_visual_tool_payload",
    "hold_back_partial_visual_anchor",
    "map_text_part_spans",
    "reconcile_visual_part_items",
    "resolve_visual_followup_action",
    "resolve_visual_followup_guidance",
    "stitch_visual_prose_segments",
    "strip_invalid_visual_anchors",
]
