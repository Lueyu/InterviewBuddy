"""Deterministic Markdown section parser & slicer shared by curriculum reader and get_resource."""
from __future__ import annotations

import re
from typing import Any

_HEADING_RE = re.compile(r"^(#{2,3})\s+(.+?)\s*$")
_EXPLICIT_ID_RE = re.compile(r"\s*\{#([A-Za-z0-9][A-Za-z0-9_.-]{0,79})\}\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_ASCII_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _make_section_id(raw_title: str, ordinal: int, seen: set[str]) -> tuple[str, str]:
    explicit = _EXPLICIT_ID_RE.search(raw_title)
    if explicit:
        sec_id = explicit.group(1).strip()
        clean_title = _EXPLICIT_ID_RE.sub("", raw_title).strip()
    else:
        clean_title = raw_title.strip()
        ascii_slug = _ASCII_SLUG_RE.sub("_", clean_title.lower()).strip("_")[:40]
        sec_id = f"sec_{ordinal}_{ascii_slug}" if ascii_slug else f"sec_{ordinal}"
    candidate = sec_id
    suffix = 2
    while candidate in seen:
        candidate = f"{sec_id}_{suffix}"
        suffix += 1
    seen.add(candidate)
    return candidate, clean_title or f"Section {ordinal}"


def extract_sections(markdown: str) -> list[dict[str, Any]]:
    """Extract H2/H3 sections outside fenced code blocks with stable section_id anchors."""
    if not markdown:
        return []
    lines = markdown.splitlines()
    raw_hits: list[tuple[int, int, str, str]] = []
    seen: set[str] = set()
    in_fence = False
    fence_char = ""
    fence_len = 0
    ordinal = 0

    for idx, line in enumerate(lines):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            token = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = token[0]
                fence_len = len(token)
            elif token[0] == fence_char and len(token) >= fence_len:
                in_fence = False
            continue
        if in_fence:
            continue
        m = _HEADING_RE.match(line)
        if not m:
            continue
        ordinal += 1
        level = len(m.group(1))
        sec_id, title = _make_section_id(m.group(2), ordinal, seen)
        raw_hits.append((idx, level, sec_id, title))

    sections: list[dict[str, Any]] = []
    total_lines = len(lines)
    for pos, (start_idx, level, sec_id, title) in enumerate(raw_hits):
        end_idx = total_lines
        for next_idx, next_level, _, _ in raw_hits[pos + 1 :]:
            if next_level <= level:
                end_idx = next_idx
                break
        body = "\n".join(lines[start_idx:end_idx]).strip()
        sections.append(
            {
                "section_id": sec_id,
                "title": title,
                "level": level,
                "start_line": start_idx + 1,
                "end_line": end_idx,
                "char_count": len(body),
            }
        )
    return sections


def build_toc_outline(markdown: str, *, limit: int = 24) -> list[dict[str, str]]:
    """Return compact TOC outline (`[{id, title}]`) safe for ~150-token turn directives."""
    return [
        {"id": sec["section_id"], "title": sec["title"][:80]}
        for sec in extract_sections(markdown)[: max(1, min(limit, 32))]
    ]


def slice_section_by_id(markdown: str, section_id: str) -> dict[str, Any] | None:
    """Slice exact Markdown content for one section_id (case-insensitive exact match)."""
    clean_target = (section_id or "").strip()
    if not clean_target or not markdown:
        return None
    sections = extract_sections(markdown)
    if not sections:
        return None
    lines = markdown.splitlines()
    match_idx = next(
        (i for i, sec in enumerate(sections) if sec["section_id"].lower() == clean_target.lower()),
        None,
    )
    if match_idx is None:
        return None
    sec = sections[match_idx]
    body = "\n".join(lines[sec["start_line"] - 1 : sec["end_line"]]).strip()
    prev_sec = sections[match_idx - 1]["section_id"] if match_idx > 0 else None
    next_sec = sections[match_idx + 1]["section_id"] if match_idx + 1 < len(sections) else None
    return {
        "section_id": sec["section_id"],
        "title": sec["title"],
        "level": sec["level"],
        "body": body,
        "prev_section_id": prev_sec,
        "next_section_id": next_sec,
        "toc": [{"id": s["section_id"], "title": s["title"]} for s in sections[:24]],
    }
