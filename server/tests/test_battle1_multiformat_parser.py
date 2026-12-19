"""TDD tests for Battle 1 Permissive Multi-Format Structured Markdown Parser (H4 Extension)."""
from __future__ import annotations

import io
import json
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from docx import Document
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfReader
import xlsxwriter

from app.platform.documents.markdown import (
    extract_outline_from_markdown,
    parse_knowledge_bytes_in_process,
    strip_internal_locators,
)
from app.platform.documents.policy import KNOWLEDGE_POLICY, PERSONAL_POLICY, PUBLIC_POLICY, ErrorKind, ParseRejected
from app.platform.documents.runner import parse_document


def _make_structured_pdf_bytes() -> bytes:
    """Create a real multi-page PDF with font-size hierarchy (# / ##) and a 2x2 table via reportlab or raw PDF."""
    # Build minimal valid 2-page PDF using PDF operators (Helvetica 22pt title, 16pt H2, 11pt body + page 2)
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()

    def _add_page(stream_ops: bytes) -> None:
        page = writer.add_blank_page(width=595, height=842)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
        )
        content = DecodedStreamObject()
        content.set_data(stream_ops)
        page[NameObject("/Contents")] = writer._add_object(content)

    # Page 1: Title (22pt), Section (15pt), and several body lines (10pt) so median body font is 10pt
    p1_ops = (
        b"BT /F1 22 Tf 50 780 Td (Distributed Consensus Architecture) Tj ET\n"
        b"BT /F1 15 Tf 50 740 Td (Leader Election Protocol) Tj ET\n"
        b"BT /F1 10 Tf 50 710 Td (Followers start randomized election timers between 150ms and 300ms.) Tj ET\n"
        b"BT /F1 10 Tf 50 692 Td (When a timer expires without heartbeats the node increments currentTerm.) Tj ET\n"
        b"BT /F1 10 Tf 50 674 Td (Split votes resolve quickly via randomized backoff intervals.) Tj ET\n"
        b"BT /F1 10 Tf 50 656 Td (Committed log entries survive any minority node crash.) Tj ET\n"
    )
    _add_page(p1_ops)

    # Page 2: Section (15pt) + body lines (10pt)
    p2_ops = (
        b"BT /F1 15 Tf 50 760 Td (Log Compaction and Snapshots) Tj ET\n"
        b"BT /F1 10 Tf 50 730 Td (InstallSnapshot RPC transfers state machine checkpoints to lagging followers.) Tj ET\n"
        b"BT /F1 10 Tf 50 712 Td (Prefix log entries before lastIncludedIndex are safely discarded.) Tj ET\n"
    )
    _add_page(p2_ops)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_scanned_pdf_bytes() -> bytes:
    """Create a PDF page containing only a rasterized image with text (0 selectable chars)."""
    img = Image.new("RGB", (900, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Draw large crisp ASCII text using PIL's built-in scalable font (`font_size`)
    draw.text((40, 80), "REDIS CLUSTER SLOT 16384", fill=(0, 0, 0), font_size=44)
    pdf_buf = io.BytesIO()
    img.save(pdf_buf, format="PDF", resolution=150.0)
    return pdf_buf.getvalue()


def _make_pptx_bytes() -> bytes:
    prs = Presentation()
    slide_layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(slide_layout)
    slide.shapes.title.text = "Kafka Partition Rebalance"
    slide.placeholders[1].text = "CooperativeStickyAssignor avoids stop-the-world consumer pauses."
    notes_slide = slide.notes_slide
    notes_slide.notes_text_frame.text = "Speaker note: highlight incremental rebalance protocol in Kafka 2.4+."

    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "Broker Throughput Matrix"
    tbl_shape = slide2.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(1.5))
    tbl = tbl_shape.table
    tbl.cell(0, 0).text = "Acks Mode"
    tbl.cell(0, 1).text = "Durability"
    tbl.cell(1, 0).text = "acks=all"
    tbl.cell(1, 1).text = "Zero committed data loss with min.insync.replicas=2"

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _make_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet("Q3_SaaS_Metrics")
    ws.write_row(0, 0, ["Metric", "Target", "Actual"])
    ws.write_row(1, 0, ["Net Dollar Retention", "115%", "122%"])
    ws.write_row(2, 0, ["CAC Payback Months", "14", "11"])
    wb.close()
    return buf.getvalue()


def _make_docx_bytes() -> bytes:
    doc = Document()
    doc.add_heading("PostgreSQL MVCC Internals", level=1)
    doc.add_heading("Tuple Visibility Rules", level=2)
    doc.add_paragraph("xmin and xmax transaction IDs govern snapshot isolation visibility.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Parameter"
    table.cell(0, 1).text = "Purpose"
    table.cell(1, 0).text = "autovacuum_naptime"
    table.cell(1, 1).text = "Controls wakeup interval for dead tuple reclamation"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_pdf_heading_hierarchy_and_page_locators():
    raw = _make_structured_pdf_bytes()
    res = parse_document(".pdf", raw, KNOWLEDGE_POLICY)
    assert res.ok, res.error
    assert "# Distributed Consensus Architecture" in res.text
    assert "## Leader Election Protocol" in res.text
    assert "## Log Compaction and Snapshots" in res.text
    assert "<!-- cp:loc=第 1 页 -->" in res.text
    assert "<!-- cp:loc=第 2 页 -->" in res.text
    assert res.meta is not None
    assert res.meta.get("page_count") == 2

    outline = extract_outline_from_markdown(res.text)
    assert any("Leader Election Protocol" in item["title"] and item["locator_label"] == "第 1 页" for item in outline)

    clean_user_md = strip_internal_locators(res.text)
    assert "cp:loc=" not in clean_user_md
    assert "Distributed Consensus Architecture" in clean_user_md


def test_scanned_pdf_returns_vision_llm_ocr_hint():
    from app.platform.documents import worker

    raw = _make_scanned_pdf_bytes()
    reader = PdfReader(io.BytesIO(raw))
    assert len(reader.pages) == 1

    res = worker.extract(".pdf", raw, KNOWLEDGE_POLICY)
    assert not res.ok
    assert res.kind == ErrorKind.OCR
    assert "Vision LLM" in res.error


def test_pptx_slides_speaker_notes_and_tables_preserved():
    raw = _make_pptx_bytes()
    res = parse_document(".pptx", raw, KNOWLEDGE_POLICY)
    assert res.ok, res.error
    assert "幻灯片 1" in res.text
    assert "CooperativeStickyAssignor" in res.text
    assert "incremental rebalance" in res.text
    assert "acks=all" in res.text
    assert "|" in res.text


def test_xlsx_docx_csv_html_ipynb_python_and_zip_formats():
    # XLSX
    xlsx_res = parse_document(".xlsx", _make_xlsx_bytes(), KNOWLEDGE_POLICY)
    assert xlsx_res.ok, xlsx_res.error
    assert "Q3_SaaS_Metrics" in xlsx_res.text
    assert "Net Dollar Retention" in xlsx_res.text
    assert "122%" in xlsx_res.text
    assert "|" in xlsx_res.text

    # DOCX
    docx_res = parse_document(".docx", _make_docx_bytes(), KNOWLEDGE_POLICY)
    assert docx_res.ok, docx_res.error
    assert "# PostgreSQL MVCC Internals" in docx_res.text
    assert "## Tuple Visibility Rules" in docx_res.text
    assert "autovacuum_naptime" in docx_res.text
    assert "|" in docx_res.text

    # CSV
    csv_raw = "Service,P99_ms,SLO\nauth-gateway,18,50\nrag-reranker,42,100\n".encode("utf-8")
    csv_res = parse_document(".csv", csv_raw, KNOWLEDGE_POLICY)
    assert csv_res.ok, csv_res.error
    assert "| Service | P99_ms | SLO |" in csv_res.text
    assert "| --- | --- | --- |" in csv_res.text

    # HTML
    html_raw = b"<html><body><h1>HNSW Tuning</h1><table><tr><th>Param</th><th>Effect</th></tr><tr><td>ef_search</td><td>Recall vs Latency</td></tr></table></body></html>"
    html_res = parse_document(".html", html_raw, KNOWLEDGE_POLICY)
    assert html_res.ok, html_res.error
    assert "HNSW Tuning" in html_res.text
    assert "ef_search" in html_res.text

    # IPYNB
    nb = {
        "cells": [
            {"cell_type": "markdown", "metadata": {}, "source": ["# Attention Scaling\n", "FlashAttention tiling."]},
            {"cell_type": "code", "execution_count": 1, "metadata": {}, "outputs": [], "source": ["def scaled_dot_product(q, k):\n", "    return q @ k.T\n"]},
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    nb_res = parse_document(".ipynb", json.dumps(nb).encode("utf-8"), KNOWLEDGE_POLICY)
    assert nb_res.ok, nb_res.error
    assert "Attention Scaling" in nb_res.text
    assert "scaled_dot_product" in nb_res.text

    # Python AST
    py_raw = (
        "class RaftNode:\n"
        "    \"\"\"Manages replicated log entries.\"\"\"\n"
        "    def append_entries(self, term: int) -> bool:\n"
        "        return term >= 0\n\n"
        "def compute_quorum(n: int) -> int:\n"
        "    return (n // 2) + 1\n"
    ).encode("utf-8")
    py_res = parse_document(".py", py_raw, KNOWLEDGE_POLICY)
    assert py_res.ok, py_res.error
    assert "RaftNode" in py_res.text
    assert "compute_quorum" in py_res.text
    assert "<!-- cp:loc=第 " in py_res.text
    assert "```python" in py_res.text

    # ZIP bundle with safe files
    zbuf = io.BytesIO()
    with ZipFile(zbuf, "w", ZIP_DEFLATED) as zf:
        zf.writestr("docs/overview.md", "# Service Mesh\nmTLS zero-trust transport.")
        zf.writestr("src/retry.py", "def backoff(attempt: int) -> float:\n    return 0.1 * (2 ** attempt)\n")
    zip_res = parse_document(".zip", zbuf.getvalue(), KNOWLEDGE_POLICY)
    assert zip_res.ok, zip_res.error
    assert "Service Mesh" in zip_res.text
    assert "backoff" in zip_res.text


def test_legacy_binary_ppt_without_soffice_returns_guidance_and_policies_stay_isolated(monkeypatch):
    import shutil

    monkeypatch.setattr(shutil, "which", lambda *_: None)
    with pytest.raises(ParseRejected):
        parse_knowledge_bytes_in_process(".ppt", b"\xd0\xcf\x11\xe0legacy", KNOWLEDGE_POLICY)

    # PERSONAL_POLICY and PUBLIC_POLICY remain untouched in limits & allowed suffixes
    assert ".pptx" not in PERSONAL_POLICY.suffixes
    assert ".pptx" not in PUBLIC_POLICY.suffixes
    assert PERSONAL_POLICY.pdf_pages == 30
    assert KNOWLEDGE_POLICY.pdf_pages == 300
