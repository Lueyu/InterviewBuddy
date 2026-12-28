"""Markdown normalization, inline citation grounding, and anti-hallucination verification."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.domains.study.note_compiler.transcript import extract_blocks_text, normalize_for_match
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message

_OUTER_MD_FENCE_RE = re.compile(r"^```(markdown|md)?\s*\n([\s\S]*?)\n```\s*$", re.IGNORECASE)
_H1_TITLE_RE = re.compile(r"^\s*#\s+(.+?)\s*$")
_STRICT_CITE_RE = re.compile(r"\[(?:#|消息\s*|Message\s*)(\d+)\]", re.IGNORECASE)
_SOFT_M_CITE_RE = re.compile(r"\[M(\d+)\]")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")
_STOPWORD_TOKENS = frozenset(
    {
        "系统", "可以", "因为", "所以", "如果", "需要", "使用", "进行", "通过", "问题",
        "方法", "实现", "方式", "情况", "机制", "结构", "内容", "主要", "包括", "需要",
        "the", "and", "for", "with", "this", "that", "from", "into", "when", "what",
        "how", "use", "using", "can", "are", "was", "not", "but", "all",
    }
)


@dataclass(frozen=True)
class CompiledMarkdownResult:
    title: str
    body: str
    sources: list[dict[str, Any]]
    cited_message_ids: list[int]
    stripped_hallucinated_ids: list[int]


def strip_outer_markdown_fence(text: str) -> str:
    """Strip a single outer ```markdown ... ``` fence if the LLM wrapped the whole reply."""
    cleaned = (text or "").strip()
    match = _OUTER_MD_FENCE_RE.match(cleaned)
    if not match:
        return cleaned
    info, inner = match.group(1), match.group(2).strip()
    # Never strip a bare ``` ... ``` pair when inner itself contains code fence delimiters
    # (that means the note merely begins and ends with separate fenced code blocks).
    if not info and "\n```" in inner:
        return cleaned
    return inner


def extract_title_and_body(
    markdown: str,
    *,
    fallback_title: str,
    strip_title_heading: bool = True,
) -> tuple[str, str]:
    """Extract a leading `# Title` line cleanly while preserving the body Markdown."""
    cleaned = strip_outer_markdown_fence(markdown)
    if not cleaned:
        return (fallback_title.strip() or "学习笔记")[:160], ""
    lines = cleaned.splitlines()
    first_non_empty = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first_non_empty is None:
        return (fallback_title.strip() or "学习笔记")[:160], ""
    match = _H1_TITLE_RE.match(lines[first_non_empty])
    if match:
        title = match.group(1).strip().strip("*`")
        title = _STRICT_CITE_RE.sub("", title)
        title = _SOFT_M_CITE_RE.sub("", title).strip()[:160]
        body_lines = lines[first_non_empty + 1 :] if strip_title_heading else lines[first_non_empty:]
        body = "\n".join(body_lines).strip()
        return (title or fallback_title.strip() or "学习笔记")[:160], body
    return (fallback_title.strip() or "学习笔记")[:160], cleaned


def _extract_tokens(text: str, *, drop_stopwords: bool = False) -> set[str]:
    norm = normalize_for_match(text)
    tokens: set[str] = set()
    for match in _TOKEN_RE.findall(norm):
        if len(match) >= 2:
            tokens.add(match)
            # Add 2-char CJK bigrams so partial Chinese phrase overlap works robustly.
            if all("\u4e00" <= ch <= "\u9fff" for ch in match) and len(match) > 2:
                for idx in range(len(match) - 1):
                    tokens.add(match[idx : idx + 2])
    if drop_stopwords:
        return tokens - _STOPWORD_TOKENS
    return tokens


def _best_excerpt_from_entry(entry: Mapping[str, Any], context_text: str, max_len: int = 220) -> str:
    """Pick the highest-overlap real sentence from an active snapshot message as source excerpt."""
    raw_text = str(entry.get("text") or "").strip()
    blocks_text = extract_blocks_text(entry.get("blocks"))
    full = f"{raw_text}\n{blocks_text}".strip() if blocks_text else raw_text
    if not full:
        return ""
    if len(full) <= max_len:
        return full

    ctx_tokens = _extract_tokens(context_text)
    segments = [seg.strip() for seg in re.split(r"(?:\n+|(?<=[。！？.!?])\s*)", full) if seg.strip()]
    if not segments:
        return full[:max_len].rstrip() + "…"

    best_seg = segments[0]
    best_score = -1
    for seg in segments:
        if len(seg) < 4:
            continue
        score = len(_extract_tokens(seg) & ctx_tokens) if ctx_tokens else 0
        if score > best_score:
            best_score = score
            best_seg = seg
    if len(best_seg) > max_len:
        return best_seg[:max_len].rstrip() + "…"
    return best_seg


def _source_from_entry(entry: Mapping[str, Any], context_text: str) -> dict[str, Any]:
    return {
        "session_id": int(entry.get("session_id") or 0),
        "message_id": int(entry["id"]),
        "role": str(entry.get("role") or "assistant"),
        "quote": _best_excerpt_from_entry(entry, context_text) or str(entry.get("text") or "")[:220],
        "materials": list(entry.get("materials") or []),
    }


def finalize_compiled_markdown(
    raw_markdown: str,
    snapshot: Sequence[Mapping[str, Any]],
    *,
    language: Locale = "zh-CN",
    fallback_title: str = "学习笔记",
    require_grounding: bool = True,
    strip_title_heading: bool = True,
    prior_sources: Sequence[Mapping[str, Any]] | None = None,
) -> CompiledMarkdownResult:
    """Normalize Markdown, verify inline message citations, and build grounded sources.

    Raises ValueError with machine-readable prefix when output is empty or completely ungrounded.
    """
    title, body = extract_title_and_body(
        raw_markdown,
        fallback_title=fallback_title,
        strip_title_heading=strip_title_heading,
    )
    if not body:
        raise ValueError("EMPTY_OUTPUT")

    by_id: dict[int, Mapping[str, Any]] = {
        int(item["id"]): item for item in snapshot if isinstance(item.get("id"), int)
    }
    prior_by_id: dict[int, dict[str, Any]] = {}
    for src in prior_sources or []:
        if isinstance(src, Mapping) and isinstance(src.get("message_id"), int):
            prior_by_id[int(src["message_id"])] = dict(src)

    cite_template = localized_message("note.citation", language)
    raw_cited_ids: list[int] = []
    valid_cited_ids: list[int] = []
    stripped_ids: list[int] = []
    context_by_id: dict[int, list[str]] = {}

    def _rewrite_line(line: str) -> str:
        def _replace_strict(match: re.Match[str]) -> str:
            mid = int(match.group(1))
            raw_cited_ids.append(mid)
            if mid in by_id or mid in prior_by_id:
                if mid not in valid_cited_ids:
                    valid_cited_ids.append(mid)
                context_by_id.setdefault(mid, []).append(line)
                return cite_template.format(id=mid)
            if mid not in stripped_ids:
                stripped_ids.append(mid)
            return ""

        def _replace_soft_m(match: re.Match[str]) -> str:
            mid = int(match.group(1))
            # Only treat uppercase [M<id>] as a citation when it matches a real message ID;
            # leave prose/math notation like [M1], [m1], [m2] untouched.
            if mid in by_id or mid in prior_by_id:
                raw_cited_ids.append(mid)
                if mid not in valid_cited_ids:
                    valid_cited_ids.append(mid)
                context_by_id.setdefault(mid, []).append(line)
                return cite_template.format(id=mid)
            return match.group(0)

        updated = _STRICT_CITE_RE.sub(_replace_strict, line)
        updated = _SOFT_M_CITE_RE.sub(_replace_soft_m, updated)
        # Clean dangling spaces caused by stripping invalid citation tokens.
        updated = re.sub(r"[ \t]{2,}", " ", updated).rstrip()
        return updated

    # Preserve fenced code blocks verbatim without rewriting `#123` inside code.
    normalized_lines: list[str] = []
    fence_marker: str | None = None
    for line in body.splitlines():
        stripped = line.lstrip()
        if fence_marker is None:
            if stripped.startswith("```"):
                fence_marker = "```"
                normalized_lines.append(line)
                continue
            if stripped.startswith("~~~"):
                fence_marker = "~~~"
                normalized_lines.append(line)
                continue
            normalized_lines.append(_rewrite_line(line))
        else:
            if stripped.startswith(fence_marker):
                fence_marker = None
            normalized_lines.append(line)
    normalized_body = "\n".join(normalized_lines).strip()
    if not normalized_body:
        raise ValueError("EMPTY_OUTPUT")

    sources: list[dict[str, Any]] = []
    for mid in valid_cited_ids:
        if mid in by_id:
            sources.append(_source_from_entry(by_id[mid], " ".join(context_by_id.get(mid, []))))
        elif mid in prior_by_id:
            sources.append(prior_by_id[mid])

    if require_grounding:
        if raw_cited_ids and not sources:
            # Model emitted citation tags, and EVERY SINGLE ONE pointed to a non-existent message -> fail closed.
            raise ValueError("UNGROUNDED_CITATIONS")
        if not sources:
            # Model omitted inline tags; verify non-stopword lexical grounding before attaching top matches.
            body_tokens = _extract_tokens(normalized_body, drop_stopwords=True)
            scored: list[tuple[int, Mapping[str, Any]]] = []
            for item in snapshot:
                item_text = str(item.get("text") or "") + "\n" + extract_blocks_text(item.get("blocks"))
                item_tokens = _extract_tokens(item_text, drop_stopwords=True)
                min_overlap = 2 if len(item_tokens) >= 3 else 1
                overlap = len(body_tokens & item_tokens)
                if overlap >= min_overlap:
                    scored.append((overlap, item))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            if not scored:
                raise ValueError("UNGROUNDED_CITATIONS")
            for _score, entry in scored[: min(5, len(scored))]:
                sources.append(_source_from_entry(entry, normalized_body))
                mid = int(entry["id"])
                if mid not in valid_cited_ids:
                    valid_cited_ids.append(mid)

    return CompiledMarkdownResult(
        title=title,
        body=normalized_body,
        sources=sources,
        cited_message_ids=valid_cited_ids,
        stripped_hallucinated_ids=stripped_ids,
    )
