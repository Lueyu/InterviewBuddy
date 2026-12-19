"""Office/代码/图像/压缩包多格式结构化 Markdown 提取与大纲锚点清洗。"""
from __future__ import annotations

import ast
import csv
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
from typing import Any
from zipfile import ZipFile

from app.platform.documents.markdown.pdf_tables import (
    _CODE_SYMBOL_RE,
    _HEADING_LINE_RE,
    _LANG_BY_SUFFIX,
    _LOCATOR_COMMENT_RE,
    _ZIP_CONTAINER_SUFFIXES,
    _clean_markdown,
    _parse_pdf,
    _rows_to_gfm_table,
    check_zip_archive,
)
from app.platform.documents.policy import (
    CODE_SUFFIXES,
    IMAGE_SUFFIXES,
    ErrorKind,
    ParseRejected,
    ParseResult,
    ParserPolicy,
)

def _parse_docx(raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    check_zip_archive(raw, policy)
    import docx
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(io.BytesIO(raw))
    blocks: list[str] = []
    table_count = 0
    sec_idx = 0

    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, document)
            txt = (para.text or "").strip()
            if not txt:
                continue
            style_name = (para.style.name if para.style is not None else "").lower()
            if "title" in style_name or style_name.startswith("heading 1") or style_name == "标题 1":
                sec_idx += 1
                blocks.append(f"<!-- cp:loc=章节 {sec_idx} -->\n# {txt}")
            elif style_name.startswith("heading 2") or style_name == "标题 2":
                blocks.append(f"## {txt}")
            elif style_name.startswith("heading 3") or style_name == "标题 3":
                blocks.append(f"### {txt}")
            elif style_name.startswith("heading") or "标题" in style_name:
                blocks.append(f"#### {txt}")
            elif "list" in style_name:
                blocks.append(f"- {txt}")
            elif "code" in style_name:
                blocks.append(f"```\n{txt}\n```")
            else:
                blocks.append(txt)
        elif child.tag == qn("w:tbl"):
            tbl = Table(child, document)
            rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
            md_tbl = _rows_to_gfm_table(rows)
            if md_tbl:
                blocks.append(md_tbl)
                table_count += 1

    final_md = _clean_markdown("\n\n".join(blocks))
    if not final_md:
        raise ParseRejected(ErrorKind.EMPTY, "DOCX 文档中未提取到有效文字。")
    return final_md, {
        "parser": "python-docx-gfm",
        "page_count": max(1, sec_idx or (len(final_md) // 1800 + 1)),
        "table_count": table_count,
    }


def _parse_pptx(raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    check_zip_archive(raw, policy)
    from pptx import Presentation

    prs = Presentation(io.BytesIO(raw))
    slides_md: list[str] = []
    table_count = 0
    slide_count = len(prs.slides)

    for idx, slide in enumerate(prs.slides, start=1):
        parts: list[str] = [f"<!-- cp:loc=幻灯片 {idx} -->"]
        title_txt = ""
        if slide.shapes.title is not None and slide.shapes.title.text:
            title_txt = slide.shapes.title.text.strip()
        parts.append(f"## 幻灯片 {idx}" + (f"：{title_txt}" if title_txt else ""))

        for shape in slide.shapes:
            if shape == slide.shapes.title:
                continue
            if getattr(shape, "has_table", False):
                rows = [[cell.text.strip() for cell in row.cells] for row in shape.table.rows]
                md_tbl = _rows_to_gfm_table(rows)
                if md_tbl:
                    parts.append(md_tbl)
                    table_count += 1
            elif getattr(shape, "has_text_frame", False):
                lines = [p.text.strip() for p in shape.text_frame.paragraphs if p.text and p.text.strip()]
                if lines:
                    parts.append("\n".join(lines))

        if getattr(slide, "has_notes_slide", False):
            try:
                notes_txt = (slide.notes_slide.notes_text_frame.text or "").strip()
            except Exception:
                notes_txt = ""
            if notes_txt:
                parts.append("### 演讲者备注\n" + notes_txt)

        if len(parts) > 2 or title_txt:
            slides_md.append("\n\n".join(parts))

    final_md = _clean_markdown("\n\n".join(slides_md))
    if not final_md:
        raise ParseRejected(ErrorKind.EMPTY, "PPTX 演示文稿中未提取到文字内容。")
    return final_md, {
        "parser": "python-pptx-structured",
        "page_count": max(1, slide_count),
        "table_count": table_count,
    }


def _parse_xlsx_or_xls(suffix: str, raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    if suffix == ".xlsx":
        check_zip_archive(raw, policy)
    from markitdown import MarkItDown

    converter = MarkItDown(enable_plugins=False)
    res = converter.convert_stream(io.BytesIO(raw), file_extension=suffix)
    text = (res.text_content or "").strip()
    if not text:
        raise ParseRejected(ErrorKind.EMPTY, "电子表格中未提取到有效单元格数据。")

    sheet_count = 0
    out_lines: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            sheet_count += 1
            sname = m.group(1).strip()
            out_lines.append(f"<!-- cp:loc=工作表: {sname} -->")
        out_lines.append(line)
    final_md = _clean_markdown("\n".join(out_lines))
    return final_md, {
        "parser": "markitdown-xlsx",
        "page_count": max(1, sheet_count),
        "table_count": max(1, sheet_count),
    }


def _decode_bytes_best_effort(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_csv_or_tsv(suffix: str, raw: bytes) -> tuple[str, dict[str, Any]]:
    text = _decode_bytes_best_effort(raw)
    delim = "\t" if suffix == ".tsv" else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        raise ParseRejected(ErrorKind.EMPTY, "表格文件中未读取到有效数据行。")
    if len(rows) == 1:
        rows.append([""] * len(rows[0]))
    md_tbl = _rows_to_gfm_table(rows)
    return f"<!-- cp:loc=数据表 -->\n{md_tbl}", {
        "parser": "csv-gfm",
        "page_count": 1,
        "table_count": 1,
        "row_count": len(rows),
    }


def _parse_markitdown_generic(suffix: str, raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    if suffix in _ZIP_CONTAINER_SUFFIXES:
        check_zip_archive(raw, policy)
    from markitdown import MarkItDown

    converter = MarkItDown(enable_plugins=False)
    res = converter.convert_stream(io.BytesIO(raw), file_extension=suffix)
    final_md = _clean_markdown(res.text_content or "")
    if not final_md:
        raise ParseRejected(ErrorKind.EMPTY, f"未能从 {suffix} 文档提取到有效内容。")
    return final_md, {
        "parser": f"markitdown{suffix}",
        "page_count": max(1, len(final_md) // 2000 + 1),
    }


def _parse_python_source(text: str) -> str:
    lines = text.splitlines()
    if not lines:
        return ""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return f"<!-- cp:loc=第 1–{len(lines)} 行 -->\n```python\n{text.strip()}\n```"

    blocks: list[str] = []
    covered_until = 0
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            start = getattr(node, "lineno", 1)
            end = getattr(node, "end_lineno", start)
            if start - 1 > covered_until:
                preamble = "\n".join(lines[covered_until : start - 1]).strip()
                if preamble:
                    blocks.append(
                        f"<!-- cp:loc=第 {covered_until + 1}–{start - 1} 行 -->\n```python\n{preamble}\n```"
                    )
            kind = "class" if isinstance(node, ast.ClassDef) else "def"
            snippet = "\n".join(lines[start - 1 : end]).rstrip()
            doc = ast.get_docstring(node) or ""
            doc_summary = f"\n\n{doc.splitlines()[0].strip()}" if doc.strip() else ""
            blocks.append(
                f"<!-- cp:loc=第 {start}–{end} 行 -->\n## {kind} {node.name}{doc_summary}\n\n```python\n{snippet}\n```"
            )
            covered_until = max(covered_until, end)

    if covered_until < len(lines):
        tail = "\n".join(lines[covered_until:]).strip()
        if tail:
            blocks.append(f"<!-- cp:loc=第 {covered_until + 1}–{len(lines)} 行 -->\n```python\n{tail}\n```")
    return "\n\n".join(blocks)


def _parse_code(suffix: str, raw: bytes) -> tuple[str, dict[str, Any]]:
    text = _decode_bytes_best_effort(raw).replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ParseRejected(ErrorKind.EMPTY, "代码文件为空。")
    if suffix == ".py":
        md = _parse_python_source(text)
        return _clean_markdown(md), {"parser": "python-ast", "page_count": 1}

    lang = _LANG_BY_SUFFIX.get(suffix, "")
    lines = text.splitlines()
    symbol_starts: list[tuple[int, str]] = []
    for idx, ln in enumerate(lines):
        m = _CODE_SYMBOL_RE.match(ln.strip())
        if m:
            symbol_starts.append((idx, m.group(1)))

    if not symbol_starts:
        return (
            f"<!-- cp:loc=第 1–{len(lines)} 行 -->\n```{lang}\n{text.strip()}\n```",
            {"parser": f"code-{lang or 'plain'}", "page_count": 1},
        )

    blocks: list[str] = []
    if symbol_starts[0][0] > 0:
        pre = "\n".join(lines[: symbol_starts[0][0]]).strip()
        if pre:
            blocks.append(f"<!-- cp:loc=第 1–{symbol_starts[0][0]} 行 -->\n```{lang}\n{pre}\n```")

    for s_i, (line_idx, sym_name) in enumerate(symbol_starts):
        end_idx = symbol_starts[s_i + 1][0] if (s_i + 1) < len(symbol_starts) else len(lines)
        snippet = "\n".join(lines[line_idx:end_idx]).rstrip()
        blocks.append(
            f"<!-- cp:loc=第 {line_idx + 1}–{end_idx} 行 -->\n## {sym_name}\n\n```{lang}\n{snippet}\n```"
        )
    return _clean_markdown("\n\n".join(blocks)), {"parser": f"code-{lang or 'symbol'}", "page_count": 1}


def _parse_structured_data(suffix: str, raw: bytes) -> tuple[str, dict[str, Any]]:
    text = _decode_bytes_best_effort(raw).strip()
    if not text:
        raise ParseRejected(ErrorKind.EMPTY, "结构化数据文件为空。")
    if suffix == ".json":
        try:
            obj = json.loads(text)
            pretty = json.dumps(obj, ensure_ascii=False, indent=2)
            return f"<!-- cp:loc=JSON 数据 -->\n```json\n{pretty}\n```", {"parser": "json", "page_count": 1}
        except Exception:
            pass
    lang = suffix.lstrip(".")
    return f"<!-- cp:loc={lang.upper()} 数据 -->\n```{lang}\n{text}\n```", {"parser": lang, "page_count": 1}


def _parse_image(raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
            if width <= 0 or height <= 0 or max(width, height) > policy.image_edge or width * height > policy.image_pixels:
                raise ParseRejected(ErrorKind.PIXELS, "图片尺寸或像素超过限制，请缩小后上传。")
    except ParseRejected:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ParseRejected(ErrorKind.PIXELS, "图片尺寸或像素超过限制，请缩小后上传。") from exc

    raise ParseRejected(ErrorKind.OCR, "图片内容需通过支持视觉理解的 Vision LLM 模型解析，请改用视觉模型或粘贴文本。")


def _parse_legacy_office(suffix: str, raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    target_ext = ".pptx" if suffix == ".ppt" else ".docx"
    if not soffice:
        raise ParseRejected(
            ErrorKind.INVALID,
            f"当前环境未安装 LibreOffice，暂无法直接转换旧版二进制 {suffix}；请先另存为 {target_ext} 或 .pdf 后上传。",
        )
    with tempfile.TemporaryDirectory(prefix="cp_office_") as tmpdir:
        src = Path(tmpdir) / f"input{suffix}"
        src.write_bytes(raw)
        proc = subprocess.run(
            [soffice, "--headless", "--convert-to", target_ext.lstrip("."), "--outdir", tmpdir, str(src)],
            capture_output=True,
            timeout=min(25, int(policy.wall_seconds)),
            check=False,
        )
        converted = Path(tmpdir) / f"input{target_ext}"
        if proc.returncode != 0 or not converted.is_file():
            raise ParseRejected(ErrorKind.DECODER, f"旧版 {suffix} 转换失败，请另存为 {target_ext} 后重试。")
        converted_bytes = converted.read_bytes()
    if target_ext == ".pptx":
        return _parse_pptx(converted_bytes, policy)
    return _parse_docx(converted_bytes, policy)


def _parse_zip_bundle(raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    check_zip_archive(raw, policy)
    sections: list[str] = []
    parsed_files = 0
    with ZipFile(io.BytesIO(raw)) as archive:
        names = sorted(e.filename for e in archive.infolist() if not e.is_dir())
        for name in names:
            norm = name.replace("\\", "/")
            base = PurePosixPath(norm).name
            if base.startswith(".") or "/__MACOSX/" in f"/{norm}" or norm.startswith("__MACOSX/"):
                continue
            ext = PurePosixPath(norm).suffix.lower()
            if ext in {".zip", ".ppt", ".doc"} or ext not in policy.suffixes:
                continue
            member_bytes = archive.read(name)
            if not member_bytes:
                continue
            try:
                sub_md, _ = _dispatch_markdown(ext, member_bytes, policy)
            except ParseRejected:
                continue
            if sub_md.strip():
                parsed_files += 1
                sections.append(f"<!-- cp:loc={norm} -->\n# {norm}\n\n{sub_md}")
    final_md = _clean_markdown("\n\n".join(sections))
    if not final_md:
        raise ParseRejected(ErrorKind.EMPTY, "ZIP 压缩包内未找到受支持且包含正文的文件。")
    return final_md, {"parser": "zip-bundle", "page_count": max(1, parsed_files), "bundled_files": parsed_files}


def _dispatch_markdown(suffix: str, raw: bytes, policy: ParserPolicy) -> tuple[str, dict[str, Any]]:
    ext = (suffix or "").lower()
    if ext == ".pdf":
        return _parse_pdf(raw, policy)
    if ext == ".docx":
        return _parse_docx(raw, policy)
    if ext == ".pptx":
        return _parse_pptx(raw, policy)
    if ext in {".xlsx", ".xls"}:
        return _parse_xlsx_or_xls(ext, raw, policy)
    if ext in {".csv", ".tsv"}:
        return _parse_csv_or_tsv(ext, raw)
    if ext in {".html", ".htm", ".epub", ".ipynb"}:
        return _parse_markitdown_generic(ext, raw, policy)
    if ext in CODE_SUFFIXES:
        return _parse_code(ext, raw)
    if ext in {".json", ".jsonl", ".xml", ".yaml", ".yml"}:
        return _parse_structured_data(ext, raw)
    if ext in IMAGE_SUFFIXES:
        return _parse_image(raw, policy)
    if ext in {".ppt", ".doc"}:
        return _parse_legacy_office(ext, raw, policy)
    if ext == ".zip":
        return _parse_zip_bundle(raw, policy)

    # Plain text / Markdown / RST / logs
    text = _clean_markdown(_decode_bytes_best_effort(raw))
    if not text:
        raise ParseRejected(ErrorKind.EMPTY, "没有提取到文字内容。")
    return text, {"parser": "markdown-native", "page_count": max(1, len(text) // 2000 + 1)}


def parse_knowledge_bytes_in_process(suffix: str, raw: bytes, policy: ParserPolicy) -> ParseResult:
    """Convert raw file bytes into structured Markdown + parser telemetry (raises ParseRejected on refusal)."""
    md_text, meta = _dispatch_markdown(suffix, raw, policy)
    if not md_text:
        raise ParseRejected(ErrorKind.EMPTY, "没有提取到文字内容。")
    if policy.reject_long_text and len(md_text) > policy.text_chars:
        raise ParseRejected(ErrorKind.LENGTH, f"正文超过 {policy.text_chars:,} 字符，请拆分后上传。")
    warning = ""
    clipped = md_text[: policy.text_chars]
    if len(md_text) > policy.text_chars:
        warning = f"文档内容较长，已截取前 {policy.text_chars:,} 字符入库。"
    return ParseResult(text=clipped, chars=len(md_text), warning=warning, meta=meta)


def strip_internal_locators(markdown_text: str) -> str:
    """Strip internal `<!-- cp:loc=... -->` markers before displaying Markdown to Standard Users."""
    without = _LOCATOR_COMMENT_RE.sub("", markdown_text or "")
    return _clean_markdown(without)


def extract_outline_from_markdown(markdown_text: str) -> list[dict[str, Any]]:
    """Build clean chapter outline (`[{id, level, title, locator_label}]`) from structured Markdown."""
    outline: list[dict[str, Any]] = []
    current_loc = ""
    in_fence = False
    for line in (markdown_text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        loc_m = _LOCATOR_COMMENT_RE.search(stripped)
        if loc_m:
            current_loc = loc_m.group(1).strip()
            continue
        h_m = _HEADING_LINE_RE.match(stripped)
        if h_m:
            level = len(h_m.group(1))
            title = h_m.group(2).strip()
            if title and len(outline) < 200:
                outline.append(
                    {
                        "id": f"sec-{len(outline) + 1}",
                        "level": level,
                        "title": title[:160],
                        "locator_label": current_loc,
                    }
                )
    return outline
