"""版面感知 Small-to-Big 父子切块构建器（标题栈面包屑、表格完整性保留、代码块切分与重叠滑窗）。"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re

from app.ai.rag.knowledge_indexer.tokenizer import (
    _HEADING_RE,
    _LOCATOR_RE,
    _SENTENCE_SPLIT_RE,
    _TABLE_SEP_RE,
    count_tokens,
    tokenize_for_bm25,
)

DEFAULT_PARENT_TARGET_TOKENS = 900
DEFAULT_CHILD_TARGET_TOKENS = 220
DEFAULT_CHILD_OVERLAP_TOKENS = 40

@dataclass(slots=True)
class ParentChunkSpec:
    parent_index: int
    section_path: str
    locator_label: str
    body_markdown: str
    char_count: int
    token_count: int = 0


@dataclass(slots=True)
class ChildChunkSpec:
    chunk_index: int
    parent_index: int
    locator_label: str
    contextual_header: str
    title: str
    raw_body: str
    chunk_text: str
    content_sha256: str
    doc_len: int
    token_freq: dict[str, int]
    segmented_tokens: str
    token_count: int = 0


@dataclass(slots=True)
class _SemanticBlock:
    kind: str  # "prose" | "code" | "table"
    section_path: str
    locator_label: str
    text: str
    table_header: str = ""
    table_rows: list[str] | None = None


def _parse_markdown_blocks(doc_title: str, markdown_text: str) -> list[_SemanticBlock]:
    lines = (markdown_text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    headings: dict[int, str] = {}
    current_loc = ""
    blocks: list[_SemanticBlock] = []

    i = 0
    n = len(lines)

    def _current_section() -> str:
        parts = [headings[lv] for lv in sorted(headings) if headings.get(lv)]
        return " > ".join(parts) if parts else doc_title

    while i < n:
        line = lines[i]
        stripped = line.strip()

        loc_m = _LOCATOR_RE.search(stripped)
        if loc_m:
            current_loc = loc_m.group(1).strip()
            remainder = _LOCATOR_RE.sub("", line).strip()
            if not remainder:
                i += 1
                continue
            line = remainder
            stripped = remainder

        if not stripped:
            i += 1
            continue

        # 1. Fenced code block (` ``` ` or ` ~~~ `)
        if stripped.startswith(("```", "~~~")):
            fence_marker = stripped[:3]
            code_lines = [line]
            i += 1
            while i < n:
                code_lines.append(lines[i])
                if lines[i].strip().startswith(fence_marker):
                    i += 1
                    break
                i += 1
            blocks.append(
                _SemanticBlock(
                    kind="code",
                    section_path=_current_section(),
                    locator_label=current_loc,
                    text="\n".join(code_lines).strip(),
                )
            )
            continue

        # 2. Heading line
        h_m = _HEADING_RE.match(stripped)
        if h_m:
            lvl = len(h_m.group(1))
            h_title = _LOCATOR_RE.sub("", h_m.group(2)).strip()
            headings[lvl] = h_title
            for deeper in [k for k in list(headings) if k > lvl]:
                del headings[deeper]
            i += 1
            continue

        # 3. GFM Markdown table (`| col | col |` followed by `| --- | --- |`)
        if "|" in stripped and (i + 1) < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            header_two_lines = f"{lines[i].strip()}\n{lines[i + 1].strip()}"
            data_rows: list[str] = []
            i += 2
            while i < n:
                row_cand = lines[i].strip()
                if not row_cand or _LOCATOR_RE.search(row_cand) or "|" not in row_cand or _HEADING_RE.match(row_cand):
                    break
                data_rows.append(row_cand)
                i += 1
            full_tbl = header_two_lines + ("\n" + "\n".join(data_rows) if data_rows else "")
            blocks.append(
                _SemanticBlock(
                    kind="table",
                    section_path=_current_section(),
                    locator_label=current_loc,
                    text=full_tbl,
                    table_header=header_two_lines,
                    table_rows=data_rows,
                )
            )
            continue

        # 4. Regular prose paragraph
        para_lines = [line]
        i += 1
        while i < n:
            nxt = lines[i]
            nxt_s = nxt.strip()
            if (
                not nxt_s
                or _LOCATOR_RE.search(nxt_s)
                or nxt_s.startswith(("```", "~~~"))
                or _HEADING_RE.match(nxt_s)
                or ("|" in nxt_s and (i + 1) < n and _TABLE_SEP_RE.match(lines[i + 1].strip()))
            ):
                break
            para_lines.append(nxt)
            i += 1
        para_txt = _LOCATOR_RE.sub("", "\n".join(para_lines)).strip()
        if para_txt:
            blocks.append(
                _SemanticBlock(
                    kind="prose",
                    section_path=_current_section(),
                    locator_label=current_loc,
                    text=para_txt,
                )
            )

    return blocks


def _split_oversized_table(header: str, rows: list[str], max_tokens: int) -> list[str]:
    if not rows:
        return [header]
    slices: list[str] = []
    cur_rows: list[str] = []
    header_toks = count_tokens(header)
    cur_toks = header_toks
    for row in rows:
        row_toks = count_tokens(row) + 1
        projected = cur_toks + row_toks
        if cur_rows and projected > max_tokens:
            slices.append(header + "\n" + "\n".join(cur_rows))
            cur_rows = [row]
            cur_toks = header_toks + row_toks
        else:
            cur_rows.append(row)
            cur_toks = projected
    if cur_rows:
        slices.append(header + "\n" + "\n".join(cur_rows))
    return slices


def _split_long_span_by_tokens(text_span: str, target_tokens: int, overlap_tokens: int) -> list[str]:
    """Hard fallback for punctuation-free oversized spans while respecting token budget."""
    pieces: list[str] = []
    step_tokens = max(16, target_tokens - max(0, overlap_tokens))
    # Approximate char-per-token density on this span for fast linear slicing
    total_toks = max(1, count_tokens(text_span))
    chars_per_tok = max(0.8, len(text_span) / total_toks)
    step_chars = max(16, int(step_tokens * chars_per_tok))
    win_chars = max(step_chars, int(target_tokens * chars_per_tok))
    off = 0
    n = len(text_span)
    while off < n:
        end = min(n, off + win_chars)
        cand = text_span[off:end].strip()
        while len(cand) > 24 and count_tokens(cand) > target_tokens + 12:
            end = max(off + 24, int(off + (end - off) * 0.85))
            cand = text_span[off:end].strip()
        if cand:
            pieces.append(cand)
        if end >= n:
            break
        off = max(off + 1, end - int(max(0, overlap_tokens) * chars_per_tok))
    return pieces


def _split_prose_with_overlap(
    text_body: str,
    *,
    target_tokens: int = DEFAULT_CHILD_TARGET_TOKENS,
    overlap_tokens: int = DEFAULT_CHILD_OVERLAP_TOKENS,
) -> list[str]:
    clean = text_body.strip()
    if not clean:
        return []
    if count_tokens(clean) <= target_tokens + 24:
        return [clean]

    raw_units = [u.strip() for u in _SENTENCE_SPLIT_RE.split(clean) if u.strip()]
    units: list[str] = []
    for u in raw_units:
        if count_tokens(u) <= target_tokens:
            units.append(u)
        else:
            sub_parts = [s.strip() for s in re.split(r"(?<=[，；,;])\s*", u) if s.strip()]
            buf = ""
            for sp in sub_parts:
                cand_buf = sp if not buf else f"{buf} {sp}"
                if count_tokens(cand_buf) <= target_tokens:
                    buf = cand_buf
                else:
                    if buf:
                        units.append(buf)
                    if count_tokens(sp) <= target_tokens:
                        buf = sp
                    else:
                        units.extend(_split_long_span_by_tokens(sp, target_tokens, overlap_tokens))
                        buf = ""
            if buf:
                units.append(buf)

    chunks: list[str] = []
    cur: list[str] = []
    cur_toks = 0

    for unit in units:
        u_toks = count_tokens(unit)
        sep_toks = 1 if cur else 0
        if cur and (cur_toks + sep_toks + u_toks) > target_tokens:
            joined = " ".join(cur).strip()
            chunks.append(joined)
            carry: list[str] = []
            carry_toks = 0
            max_carry = max(overlap_tokens, int(overlap_tokens * 1.5))
            for prev_u in reversed(cur):
                pt = count_tokens(prev_u)
                if (carry_toks + pt) > max_carry:
                    break
                carry.insert(0, prev_u)
                carry_toks += pt
                if carry_toks >= overlap_tokens:
                    break
            if not carry and joined and overlap_tokens > 0:
                tail_seed = _split_long_span_by_tokens(joined[-max(32, overlap_tokens * 4) :], overlap_tokens, 0)
                if tail_seed:
                    carry = [tail_seed[-1]]
            cur = carry + [unit]
            cur_toks = count_tokens(" ".join(cur))
        else:
            cur.append(unit)
            cur_toks += sep_toks + u_toks

    if cur:
        tail = " ".join(cur).strip()
        if tail and (not chunks or tail != chunks[-1]):
            chunks.append(tail)
    return chunks


def _split_code_block(code_text: str, max_tokens: int) -> list[str]:
    if count_tokens(code_text) <= max_tokens:
        return [code_text]
    lines = code_text.splitlines()
    first = lines[0] if lines and lines[0].strip().startswith(("```", "~~~")) else "```"
    closing = "~~~" if first.startswith("~~~") else "```"
    body_lines = lines[1:-1] if (len(lines) >= 2 and lines[-1].strip().startswith(("```", "~~~"))) else lines[1:]
    fence_toks = count_tokens(first) + count_tokens(closing) + 2
    out: list[str] = []
    cur: list[str] = []
    cur_toks = fence_toks
    for ln in body_lines:
        ln_toks = count_tokens(ln) + 1
        if cur and (cur_toks + ln_toks) > max_tokens:
            out.append(first + "\n" + "\n".join(cur) + "\n" + closing)
            cur = [ln]
            cur_toks = fence_toks + ln_toks
        else:
            cur.append(ln)
            cur_toks += ln_toks
    if cur:
        out.append(first + "\n" + "\n".join(cur) + "\n" + closing)
    return out


def build_small_to_big_chunks(
    *,
    doc_title: str,
    markdown_text: str,
    parent_target_tokens: int | None = None,
    child_target_tokens: int | None = None,
    child_overlap_tokens: int | None = None,
    parent_target_chars: int | None = None,
    child_target_chars: int | None = None,
    child_overlap_chars: int | None = None,
) -> tuple[list[ParentChunkSpec], list[ChildChunkSpec]]:
    """Build token-budgeted Small-to-Big `(parents, children)` preserving code fences, table headers & overlap."""
    p_budget = (
        int(parent_target_tokens)
        if parent_target_tokens is not None
        else (max(120, int(parent_target_chars * 0.6)) if parent_target_chars is not None else DEFAULT_PARENT_TARGET_TOKENS)
    )
    c_budget = (
        int(child_target_tokens)
        if child_target_tokens is not None
        else (max(64, int(child_target_chars * 0.65)) if child_target_chars is not None else DEFAULT_CHILD_TARGET_TOKENS)
    )
    c_overlap = (
        int(child_overlap_tokens)
        if child_overlap_tokens is not None
        else (max(0, int(child_overlap_chars * 0.65)) if child_overlap_chars is not None else DEFAULT_CHILD_OVERLAP_TOKENS)
    )
    clean_title = (doc_title or "未命名资料").strip()
    blocks = _parse_markdown_blocks(clean_title, markdown_text)
    if not blocks:
        return [], []

    # Step 1: Normalize blocks that individually exceed `p_budget` tokens
    expanded_blocks: list[_SemanticBlock] = []
    for blk in blocks:
        blk_toks = count_tokens(blk.text)
        if blk.kind == "table" and blk_toks > p_budget:
            for tbl_slice in _split_oversized_table(blk.table_header, blk.table_rows or [], p_budget):
                slice_lines = tbl_slice.splitlines()
                expanded_blocks.append(
                    _SemanticBlock(
                        kind="table",
                        section_path=blk.section_path,
                        locator_label=blk.locator_label,
                        text=tbl_slice,
                        table_header=blk.table_header,
                        table_rows=slice_lines[2:],
                    )
                )
        elif blk.kind == "code" and blk_toks > p_budget:
            for code_slice in _split_code_block(blk.text, p_budget):
                expanded_blocks.append(
                    _SemanticBlock(
                        kind="code",
                        section_path=blk.section_path,
                        locator_label=blk.locator_label,
                        text=code_slice,
                    )
                )
        elif blk.kind == "prose" and blk_toks > p_budget:
            for prose_slice in _split_prose_with_overlap(
                blk.text, target_tokens=max(120, p_budget - 80), overlap_tokens=max(24, c_overlap + 16)
            ):
                expanded_blocks.append(
                    _SemanticBlock(
                        kind="prose",
                        section_path=blk.section_path,
                        locator_label=blk.locator_label,
                        text=prose_slice,
                    )
                )
        else:
            expanded_blocks.append(blk)

    # Step 2: Group contiguous blocks sharing `(section_path, locator_label)` into Parent chunks (~900 tokens)
    parent_groups: list[list[_SemanticBlock]] = []
    cur_group: list[_SemanticBlock] = []
    cur_toks = 0

    for blk in expanded_blocks:
        same_ctx = (
            not cur_group
            or (
                cur_group[-1].section_path == blk.section_path
                and (not blk.locator_label or cur_group[-1].locator_label == blk.locator_label)
            )
        )
        blk_toks = count_tokens(blk.text)
        projected = cur_toks + (2 if cur_group else 0) + blk_toks
        if cur_group and (not same_ctx or projected > p_budget):
            parent_groups.append(cur_group)
            cur_group = [blk]
            cur_toks = blk_toks
        else:
            cur_group.append(blk)
            cur_toks = projected
    if cur_group:
        parent_groups.append(cur_group)

    parents: list[ParentChunkSpec] = []
    children: list[ChildChunkSpec] = []

    for p_idx, grp in enumerate(parent_groups):
        sec_path = grp[0].section_path or clean_title
        loc_label = next((b.locator_label for b in grp if b.locator_label), "")
        sec_leaf = sec_path.split(" > ")[-1] if sec_path else clean_title
        body_parts = [b.text for b in grp]
        parent_md = f"### {sec_leaf}\n\n" + "\n\n".join(body_parts) if sec_leaf != clean_title else "\n\n".join(body_parts)
        parents.append(
            ParentChunkSpec(
                parent_index=p_idx,
                section_path=sec_path,
                locator_label=loc_label,
                body_markdown=parent_md,
                char_count=len(parent_md),
                token_count=count_tokens(parent_md),
            )
        )

        ctx_bits = [f"文档: {clean_title}"]
        if loc_label:
            ctx_bits.append(f"位置: {loc_label}")
        if sec_path and sec_path != clean_title:
            ctx_bits.append(f"章节: {sec_path}")
        ctx_header = "[" + " | ".join(ctx_bits) + "]"

        raw_child_bodies: list[tuple[str, str]] = []
        prose_acc: list[str] = []
        prose_loc = loc_label

        def _flush_prose_acc(cur_loc: str, bodies: list[tuple[str, str]] = raw_child_bodies) -> None:
            nonlocal prose_acc
            if not prose_acc:
                return
            joined_prose = "\n\n".join(prose_acc)
            for piece in _split_prose_with_overlap(
                joined_prose, target_tokens=c_budget, overlap_tokens=c_overlap
            ):
                bodies.append((cur_loc, piece))
            prose_acc = []

        for blk in grp:
            b_loc = blk.locator_label or loc_label
            if blk.kind == "table":
                _flush_prose_acc(prose_loc)
                tbl_budget = max(c_budget + 60, count_tokens(blk.table_header) + 80)
                for tbl_child in _split_oversized_table(blk.table_header, blk.table_rows or [], tbl_budget):
                    raw_child_bodies.append((b_loc, tbl_child))
            elif blk.kind == "code":
                _flush_prose_acc(prose_loc)
                for code_child in _split_code_block(blk.text, c_budget + 80):
                    raw_child_bodies.append((b_loc, code_child))
            else:
                prose_loc = b_loc
                prose_acc.append(blk.text)

        _flush_prose_acc(prose_loc)

        for c_loc, raw_body in raw_child_bodies:
            c_idx = len(children)
            full_chunk_text = f"{ctx_header}\n{raw_body}"
            sha = hashlib.sha256(full_chunk_text.encode("utf-8")).hexdigest()
            d_len, t_freq, seg_toks = tokenize_for_bm25(f"{clean_title} {sec_path} {raw_body}")
            children.append(
                ChildChunkSpec(
                    chunk_index=c_idx,
                    parent_index=p_idx,
                    locator_label=c_loc,
                    contextual_header=ctx_header,
                    title=f"{clean_title} — {sec_leaf}" if sec_leaf != clean_title else clean_title,
                    raw_body=raw_body,
                    chunk_text=full_chunk_text,
                    content_sha256=sha,
                    doc_len=d_len,
                    token_freq=t_freq,
                    segmented_tokens=seg_toks,
                    token_count=count_tokens(full_chunk_text),
                )
            )

    return parents, children
