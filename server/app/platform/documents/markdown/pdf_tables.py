"""Permissive-license multi-format structured Markdown parser for InterviewBuddy Knowledge Base.

All third-party dependencies used here are MIT / Apache-2.0 / BSD licensed:
- PDF: pdfplumber (MIT) for selectable text PDFs (scanned/image PDFs route via Vision LLM API)
- Office / HTML / EPUB / IPYNB / XLSX: MarkItDown (MIT), python-docx (MIT), python-pptx (MIT)
- Source code: Python stdlib `ast` + regex symbol boundaries
"""
from __future__ import annotations

from collections import Counter
import io
from pathlib import PurePosixPath
import re
from typing import Any
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from app.platform.documents.policy import (
    ErrorKind,
    ParseRejected,
    ParserPolicy,
)

_LOCATOR_COMMENT_RE = re.compile(r"<!--\s*cp:loc=([^\n>]+?)\s*-->")
_HEADING_LINE_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_PAGE_NUMBER_ONLY_RE = re.compile(r"^\s*(?:-\s*)?(?:page\s+|第\s*)?\d+(?:\s*(?:/|of|页)\s*\d*\s*)?(?:-\s*)?$", re.IGNORECASE)
_ZIP_CONTAINER_SUFFIXES = frozenset({".docx", ".pptx", ".xlsx", ".epub", ".zip"})

_LANG_BY_SUFFIX: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "jsx",
    ".go": "go",
    ".java": "java",
    ".rs": "rust",
    ".sql": "sql",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".sh": "bash",
    ".ps1": "powershell",
}

_CODE_SYMBOL_RE = re.compile(
    r"^(?:export\s+(?:default\s+)?)?"
    r"(?:async\s+)?(?:function|class|interface|type|enum|func|struct|impl|trait|public\s+class|CREATE\s+(?:TABLE|INDEX|VIEW|FUNCTION))\s+"
    r"([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)


def _clean_markdown(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"([A-Za-z0-9])\\_([A-Za-z0-9])", r"\1_\2", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{4,}", "\n\n\n", text).strip()


def check_zip_archive(raw: bytes, policy: ParserPolicy) -> None:
    """Validate ZIP/OOXML archives against entry count, expansion ratio, CRC, and path traversal."""
    msg = "压缩包或 Office 文档解包体积、条目或压缩比例超过安全上限，请拆分后上传。"
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > policy.zip_entries or sum(e.file_size for e in entries) > policy.expanded_bytes:
                raise ParseRejected(ErrorKind.ARCHIVE, msg)
            seen: set[str] = set()
            for entry in entries:
                norm_name = entry.filename.replace("\\", "/")
                path = PurePosixPath(norm_name)
                if (
                    entry.flag_bits & 1
                    or entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                    or entry.file_size > max(1, entry.compress_size) * policy.compression_ratio
                    or path.is_absolute()
                    or ".." in path.parts
                    or ":" in norm_name
                    or norm_name in seen
                ):
                    raise ParseRejected(ErrorKind.ARCHIVE, msg)
                seen.add(norm_name)
            actual = 0
            for entry in entries:
                if entry.is_dir():
                    continue
                with archive.open(entry) as member:
                    while chunk := member.read(min(65536, policy.expanded_bytes - actual + 1)):
                        actual += len(chunk)
                        if actual > policy.expanded_bytes:
                            raise ParseRejected(ErrorKind.ARCHIVE, msg)
    except ParseRejected:
        raise
    except (BadZipFile, RuntimeError, NotImplementedError, EOFError, OSError) as exc:
        raise ParseRejected(ErrorKind.ARCHIVE, "压缩容器损坏或已加密，请重新保存后再上传。") from exc


def _rows_to_gfm_table(rows: list[list[Any]]) -> str:
    cleaned_rows: list[list[str]] = []
    max_cols = 0
    for row in rows:
        if not row:
            continue
        cells = [re.sub(r"\s+", " ", str(cell or "")).replace("|", "\\|").strip() for cell in row]
        if any(cells):
            cleaned_rows.append(cells)
            max_cols = max(max_cols, len(cells))
    if not cleaned_rows or max_cols == 0:
        return ""
    padded = [r + [""] * (max_cols - len(r)) for r in cleaned_rows]
    header = padded[0]
    sep = ["---"] * max_cols
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(sep) + " |",
    ]
    for data_row in padded[1:]:
        lines.append("| " + " | ".join(data_row) + " |")
    return "\n".join(lines)


def _char_in_any_bbox(ch: dict[str, Any], bboxes: list[tuple[float, float, float, float]]) -> bool:
    if not bboxes:
        return False
    cx = 0.5 * (float(ch.get("x0", 0.0)) + float(ch.get("x1", 0.0)))
    cy = 0.5 * (float(ch.get("top", 0.0)) + float(ch.get("bottom", 0.0)))
    for x0, top, x1, bottom in bboxes:
        if (x0 - 1.5) <= cx <= (x1 + 1.5) and (top - 1.5) <= cy <= (bottom + 1.5):
            return True
    return False


def _assemble_line_text(chars: list[dict[str, Any]]) -> tuple[str, float, float, float, bool]:
    ordered = sorted(chars, key=lambda c: float(c.get("x0", 0.0)))
    pieces: list[str] = []
    prev_x1: float | None = None
    sizes: list[float] = []
    mono_votes = 0
    for ch in ordered:
        txt = str(ch.get("text") or "")
        if not txt:
            continue
        sz = float(ch.get("size") or 10.0)
        x0 = float(ch.get("x0") or 0.0)
        x1 = float(ch.get("x1") or x0)
        if prev_x1 is not None and (x0 - prev_x1) > max(1.8, sz * 0.24):
            if pieces and not pieces[-1].endswith(" ") and not txt.startswith(" "):
                pieces.append(" ")
        pieces.append(txt)
        prev_x1 = max(prev_x1 or x1, x1)
        if txt.strip():
            sizes.append(sz)
            fname = str(ch.get("fontname") or "").lower()
            if any(k in fname for k in ("mono", "courier", "consolas", "menlo", "fira", "code")):
                mono_votes += 1
    raw_line = "".join(pieces).strip()
    avg_size = (sum(sizes) / len(sizes)) if sizes else 10.0
    min_x0 = float(ordered[0].get("x0", 0.0)) if ordered else 0.0
    max_x1 = max((float(c.get("x1", 0.0)) for c in ordered), default=min_x0)
    is_mono = bool(sizes) and (mono_votes / len(sizes) >= 0.65)
    return raw_line, avg_size, min_x0, max_x1, is_mono


def _group_pdf_chars_into_lines(chars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not chars:
        return []
    sorted_chars = sorted(chars, key=lambda c: (round(float(c.get("top", 0.0)), 1), float(c.get("x0", 0.0))))
    buckets: list[list[dict[str, Any]]] = []
    bucket_tops: list[float] = []
    for ch in sorted_chars:
        top = float(ch.get("top", 0.0))
        sz = float(ch.get("size") or 10.0)
        tol = max(2.8, sz * 0.35)
        if buckets and abs(top - bucket_tops[-1]) <= tol:
            buckets[-1].append(ch)
        else:
            buckets.append([ch])
            bucket_tops.append(top)
    lines: list[dict[str, Any]] = []
    for top, bucket in zip(bucket_tops, buckets):
        text, size, x0, x1, is_mono = _assemble_line_text(bucket)
        if text:
            lines.append({"top": top, "text": text, "size": size, "x0": x0, "x1": x1, "is_mono": is_mono})
    return lines


def _order_two_column_lines(lines: list[dict[str, Any]], page_width: float) -> list[dict[str, Any]]:
    if len(lines) < 8 or page_width < 400:
        return lines
    mid_left = page_width * 0.48
    mid_right = page_width * 0.50
    left = [ln for ln in lines if ln["x1"] <= mid_left]
    right = [ln for ln in lines if ln["x0"] >= mid_right]
    spanning = [ln for ln in lines if ln not in left and ln not in right]
    if len(left) >= 3 and len(right) >= 3 and len(spanning) <= max(2, int(0.25 * len(lines))):
        first_col_top = min(left[0]["top"], right[0]["top"])
        top_headers = [ln for ln in spanning if ln["top"] < first_col_top]
        bottom_notes = [ln for ln in spanning if ln["top"] >= first_col_top]
        return (
            sorted(top_headers, key=lambda x: x["top"])
            + sorted(left, key=lambda x: x["top"])
            + sorted(right, key=lambda x: x["top"])
            + sorted(bottom_notes, key=lambda x: x["top"])
        )
    return lines


def _parse_pdf(raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    from pypdf import PdfReader
    import pdfplumber

    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        raise ParseRejected(ErrorKind.DECODER, "PDF 已加密，请解密后重试。")
    total_pages = len(reader.pages)
    if total_pages > policy.pdf_pages:
        raise ParseRejected(ErrorKind.PAGES, f"PDF 超过 {policy.pdf_pages} 页，请拆分后再上传。")

    out_blocks: list[str] = []
    scanned_pages = 0
    table_count = 0

    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        size_counter: Counter[float] = Counter()
        for sample_page in pdf.pages[: min(len(pdf.pages), 25)]:
            for ch in sample_page.chars:
                txt = str(ch.get("text") or "").strip()
                sz = round(float(ch.get("size") or 0.0), 1)
                if txt and sz > 1.0:
                    size_counter[sz] += len(txt)
        body_size = size_counter.most_common(1)[0][0] if size_counter else 10.5

        for idx, page in enumerate(pdf.pages, start=1):
            page_blocks: list[tuple[float, str]] = []
            bboxes: list[tuple[float, float, float, float]] = []
            try:
                found_tables = page.find_tables() or []
            except Exception:
                found_tables = []

            for tbl in found_tables:
                try:
                    extracted = tbl.extract() or []
                except Exception:
                    extracted = []
                non_empty_rows = [r for r in extracted if r and any(str(c or "").strip() for c in r)]
                if len(non_empty_rows) >= 2 and max((len(r) for r in non_empty_rows), default=0) >= 2:
                    md_tbl = _rows_to_gfm_table(non_empty_rows)
                    if md_tbl:
                        bbox = tuple(float(v) for v in tbl.bbox)
                        bboxes.append(bbox)  # type: ignore[arg-type]
                        page_blocks.append((bbox[1], md_tbl))
                        table_count += 1

            filtered_chars = [ch for ch in page.chars if not _char_in_any_bbox(ch, bboxes)]
            raw_lines = _group_pdf_chars_into_lines(filtered_chars)
            ordered_lines = _order_two_column_lines(raw_lines, float(page.width or 595.0))

            # Convert lines into headings, fenced code blocks, and merged prose paragraphs
            prose_items: list[tuple[float, str]] = []
            code_buf: list[str] = []
            code_top = 0.0
            para_buf = ""
            para_top = 0.0
            prev_top = 0.0

            def _flush_para(top_val: float, items: list[tuple[float, str]] = prose_items) -> None:
                nonlocal para_buf
                if para_buf.strip():
                    items.append((top_val, para_buf.strip()))
                para_buf = ""

            def _flush_code(top_val: float, items: list[tuple[float, str]] = prose_items) -> None:
                nonlocal code_buf
                if code_buf:
                    items.append((top_val, "```\n" + "\n".join(code_buf) + "\n```"))
                code_buf = []

            for ln in ordered_lines:
                txt = ln["text"]
                if _PAGE_NUMBER_ONLY_RE.match(txt) and len(ordered_lines) > 2:
                    continue
                ratio = ln["size"] / max(body_size, 1.0)
                is_heading = len(txt) <= 140 and ratio >= 1.11 and not txt.endswith(("。", ".", ";", "；", ","))
                if ln["is_mono"] and not is_heading:
                    _flush_para(para_top)
                    if not code_buf:
                        code_top = ln["top"]
                    code_buf.append(txt)
                    prev_top = ln["top"]
                    continue

                _flush_code(code_top)
                if is_heading:
                    _flush_para(para_top)
                    if ratio >= 1.65:
                        prefix = "#"
                    elif ratio >= 1.25:
                        prefix = "##"
                    else:
                        prefix = "###"
                    clean_heading = re.sub(r"^#+\s*", "", txt).strip()
                    prose_items.append((ln["top"], f"{prefix} {clean_heading}"))
                    prev_top = ln["top"]
                    continue

                # Bullet or numbered list item starts a new line
                if re.match(r"^(?:[-*•▪◦]|\d+[.)、])\s+", txt):
                    _flush_para(para_top)
                    para_top = ln["top"]
                    para_buf = re.sub(r"^[•▪◦]\s+", "- ", txt)
                    _flush_para(para_top)
                    prev_top = ln["top"]
                    continue

                if not para_buf:
                    para_top = ln["top"]
                    para_buf = txt
                else:
                    vgap = abs(ln["top"] - prev_top)
                    if vgap > max(body_size * 1.75, 18.0):
                        _flush_para(para_top)
                        para_top = ln["top"]
                        para_buf = txt
                    elif para_buf.endswith("-") and para_buf[-2:-1].isalpha() and txt[:1].islower():
                        para_buf = para_buf[:-1] + txt
                    elif re.search(r"[\u4e00-\u9fff]$", para_buf) and re.match(r"^[\u4e00-\u9fff]", txt):
                        para_buf += txt
                    else:
                        para_buf += " " + txt
                prev_top = ln["top"]

            _flush_code(code_top)
            _flush_para(para_top)

            merged_page = [text_part for _, text_part in sorted(page_blocks + prose_items, key=lambda x: x[0])]
            page_text = "\n\n".join(merged_page).strip()
            non_ws_chars = len(re.sub(r"\s+", "", page_text))

            # Scanned / image-only pages require Vision LLM API instead of local ONNX OCR
            if non_ws_chars < 30:
                scanned_pages += 1

            if page_text:
                out_blocks.append(f"<!-- cp:loc=第 {idx} 页 -->\n{page_text}")

    final_md = _clean_markdown("\n\n".join(out_blocks))
    if not final_md:
        if scanned_pages > 0:
            raise ParseRejected(
                ErrorKind.OCR,
                "检测到扫描版或纯图片 PDF，请使用支持视觉理解的 Vision LLM 模型解析，或上传可选中文字的 PDF。",
            )
        raise ParseRejected(ErrorKind.EMPTY, "未能从 PDF 提取有效文字内容。")
    return final_md, {
        "parser": "pdfplumber",
        "page_count": total_pages,
        "ocr_pages": 0,
        "scanned_pages": scanned_pages,
        "table_count": table_count,
        "body_font_pt": body_size,
    }
