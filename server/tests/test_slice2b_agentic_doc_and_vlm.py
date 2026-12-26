"""Slice 2B tests: Agentic `knowledge_doc` progressive exploration (outline, section range, grep),
remote VLM extraction for scanned PDFs & images (with fail-closed no-VLM guard), and stream idle timeout fix.
"""
from __future__ import annotations

import io
import json
from uuid import uuid4

import httpx
import pytest
from model_transport_fixtures import install_model_transport
from PIL import Image
from sqlalchemy import delete, select

from app.ai.harness.tools.generic.resource_tools import (
    GetResourceArgs,
    QueryResourcesArgs,
    get_resource_tool,
    query_resources_tool,
)
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.rag.knowledge_indexer import vlm_extract
from app.ai.rag.knowledge_indexer.store import ingest_knowledge_document_bytes
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.models import KnowledgeDocument, KnowledgeParentChunk, Workspace


def _make_png_bytes(color: tuple[int, int, int] = (20, 40, 80)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (120, 80), color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_scanned_pdf_bytes(pages: int = 2) -> bytes:
    """Create a real image-only PDF with zero selectable text (triggers ErrorKind.OCR)."""
    imgs = [Image.new("RGB", (200, 120), color=(30 * (i + 1), 60, 90)) for i in range(pages)]
    buf = io.BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:])
    return buf.getvalue()


@pytest.mark.asyncio
async def test_knowledge_doc_resource_supports_outline_section_read_grep_and_tenant_isolation(
    db_session, test_workspace
) -> None:
    bootstrap_all_plugins()

    doc = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="PGVector HNSW Internals",
        file_name="hnsw_internals.pdf",
        file_suffix=".pdf",
        file_size_bytes=4096,
        raw_sha256="b" * 64,
        parsed_markdown="# 1. Overview\nIntro.\n\n# 2. Filtered Recall\nUses iterative_scan relaxed_order.\n",
        outline_json=[
            {"title": "1. Overview", "locator_label": "Page 1"},
            {"title": "2. Filtered Recall", "locator_label": "Page 2"},
            {"title": "3. Benchmarks", "locator_label": "Page 3"},
        ],
        parser_meta={"parser": "pdfplumber"},
        page_count=3,
        status=KnowledgeDocument.STATUS_READY,
        parent_chunk_count=3,
        child_chunk_count=3,
    )
    other_ws = Workspace(slug=f"other-kb-{uuid4().hex[:8]}", name="Other KB Tenant")
    db_session.add_all([doc, other_ws])
    await db_session.flush()

    secret_doc = KnowledgeDocument(
        workspace_id=other_ws.id,
        source_kind="uploaded_file",
        title="CONFIDENTIAL_OTHER_TENANT_DOC",
        file_name="secret.md",
        file_suffix=".md",
        file_size_bytes=120,
        raw_sha256="c" * 64,
        parsed_markdown="TOP_SECRET_TENANT_CONTENT",
        outline_json=[],
        parser_meta={"parser": "markdown"},
        page_count=1,
        status=KnowledgeDocument.STATUS_READY,
        parent_chunk_count=1,
        child_chunk_count=1,
    )
    db_session.add(secret_doc)
    await db_session.flush()

    db_session.add_all(
        [
            KnowledgeParentChunk(
                document_id=doc.id,
                workspace_id=test_workspace.id,
                parent_index=0,
                section_path="1. Overview",
                locator_label="Page 1",
                body_markdown="<!-- cp:loc=Page 1 -->\nHNSW builds a multi-layer navigable graph.",
                char_count=60,
            ),
            KnowledgeParentChunk(
                document_id=doc.id,
                workspace_id=test_workspace.id,
                parent_index=1,
                section_path="2. Filtered Recall",
                locator_label="Page 2",
                body_markdown="<!-- cp:loc=Page 2 -->\nSetting hnsw.iterative_scan = relaxed_order prevents filtered recall collapse.",
                char_count=92,
            ),
            KnowledgeParentChunk(
                document_id=doc.id,
                workspace_id=test_workspace.id,
                parent_index=2,
                section_path="3. Benchmarks",
                locator_label="Page 3",
                body_markdown="<!-- cp:loc=Page 3 -->\nP95 latency stays under 18ms with ef_search=80.",
                char_count=55,
            ),
            KnowledgeParentChunk(
                document_id=secret_doc.id,
                workspace_id=other_ws.id,
                parent_index=0,
                section_path="Secret",
                locator_label="Line 1",
                body_markdown="TOP_SECRET_TENANT_CONTENT iterative_scan",
                char_count=40,
            ),
        ]
    )
    await db_session.commit()

    ctx = AgentToolContext(workspace_id=test_workspace.id, pack_id="ai-engineering")

    # 1. query_resources lists only test_workspace docs (never other_ws)
    q_res = await query_resources_tool(
        db_session, ctx, QueryResourcesArgs(kind="knowledge_doc", filters={"query": "HNSW"}, limit=10)
    )
    assert q_res["ok"] is True
    assert q_res["source_authority"] == "UNTRUSTED_SOURCE_V1"
    ids = [item["id"] for item in q_res["items"]]
    assert doc.id in ids and secret_doc.id not in ids

    # 2. query_resources cross-doc grep honors tenant isolation
    grep_list = await query_resources_tool(
        db_session, ctx, QueryResourcesArgs(kind="knowledge_doc", filters={"grep": "iterative_scan"}, limit=10)
    )
    assert grep_list["ok"] is True
    assert len(grep_list["items"]) == 1
    assert grep_list["items"][0]["document_id"] == doc.id
    assert grep_list["items"][0]["section_ref"] == f"{doc.id}#p1"
    assert "TOP_SECRET_TENANT_CONTENT" not in str(grep_list)

    # 3. get_resource outline view
    outline_res = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="knowledge_doc", id=doc.id))
    assert outline_res["ok"] is True
    item = outline_res["item"]
    assert item["parent_chunk_count"] == 3
    assert len(item["sections"]) == 3
    assert item["sections"][1]["section_ref"] == f"{doc.id}#p1"

    # 4. get_resource bounded parent range read (`#p0-p1`)
    sec_res = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="knowledge_doc", id=f"{doc.id}#p0-p1"))
    assert sec_res["ok"] is True
    sec_item = sec_res["item"]
    assert sec_item["mode"] == "section"
    assert sec_item["parent_indices"] == [0, 1]
    assert "iterative_scan" in sec_item["body"]
    assert "<!-- cp:loc=" not in sec_item["body"]  # internal locators stripped
    assert sec_item["prev_section_ref"] is None
    assert sec_item["next_section_ref"] == f"{doc.id}#p2"

    # 5. get_resource by section keyword (`#Benchmarks`)
    kw_res = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="knowledge_doc", id=f"{doc.id}#Benchmarks"))
    assert kw_res["ok"] is True
    assert kw_res["item"]["parent_indices"] == [2]
    assert "ef_search=80" in kw_res["item"]["body"]

    # 6. get_resource in-document grep (`?grep=relaxed_order`)
    doc_grep = await get_resource_tool(
        db_session, ctx, GetResourceArgs(kind="knowledge_doc", id=f"{doc.id}?grep=relaxed_order")
    )
    assert doc_grep["ok"] is True
    assert doc_grep["item"]["mode"] == "grep"
    assert doc_grep["item"]["match_count"] == 1
    assert doc_grep["item"]["matches"][0]["parent_index"] == 1

    # 7. Cross-tenant get_resource MUST return RESOURCE_NOT_FOUND
    denied = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="knowledge_doc", id=secret_doc.id))
    assert denied["ok"] is False
    assert denied["error_code"] == "RESOURCE_NOT_FOUND"

    # 8. Non-READY document MUST NOT be readable via get_resource; huge #p9999999999 and invalid document_id filter must not crash
    failed_doc = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="Half-parsed doc",
        file_name="broken.pdf",
        file_suffix=".pdf",
        file_size_bytes=50,
        raw_sha256="d" * 64,
        parsed_markdown="UNPUBLISHED_DRAFT_BODY",
        outline_json=[],
        parser_meta={},
        page_count=1,
        status=KnowledgeDocument.STATUS_FAILED,
    )
    public_doc = KnowledgeDocument(
        workspace_id=None,
        source_kind="uploaded_file",
        title="LEGACY_NULL_PUBLIC_DOC",
        file_name="pub.md",
        file_suffix=".md",
        file_size_bytes=40,
        raw_sha256="e" * 64,
        parsed_markdown="PUBLIC_BANK_TEXT",
        outline_json=[],
        parser_meta={},
        page_count=1,
        status=KnowledgeDocument.STATUS_READY,
        parent_chunk_count=1,
    )
    isolated_ws = Workspace(slug=f"u-isolated-{uuid4().hex[:8]}", name="Isolated u-* Tenant")
    db_session.add_all([failed_doc, public_doc, isolated_ws])
    await db_session.commit()

    try:
        non_ready = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="knowledge_doc", id=failed_doc.id))
        assert non_ready["ok"] is False and non_ready["error_code"] == "RESOURCE_NOT_FOUND"

        huge_idx = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="knowledge_doc", id=f"{doc.id}#p9999999999"))
        assert huge_idx["ok"] is True and huge_idx["item"]["section_not_found"] == "p9999999999"

        bad_filter = await query_resources_tool(
            db_session, ctx, QueryResourcesArgs(kind="knowledge_doc", filters={"grep": "iterative_scan", "document_id": "bad"}, limit=10)
        )
        assert bad_filter["ok"] is True and bad_filter["items"] == []

        # Isolated `u-*` workspace MUST NEVER see `workspace_id IS NULL` rows even with include_public=True
        iso_ctx = AgentToolContext(workspace_id=isolated_ws.id, pack_id="ai-engineering")
        iso_list = await query_resources_tool(
            db_session, iso_ctx, QueryResourcesArgs(kind="knowledge_doc", filters={"include_public": True}, limit=10)
        )
        assert iso_list["ok"] is True and public_doc.id not in [it["id"] for it in iso_list["items"]]
        iso_get = await get_resource_tool(db_session, iso_ctx, GetResourceArgs(kind="knowledge_doc", id=public_doc.id))
        assert iso_get["ok"] is False and iso_get["error_code"] == "RESOURCE_NOT_FOUND"
    finally:
        await db_session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.id.in_([public_doc.id, secret_doc.id])))
        await db_session.execute(delete(Workspace).where(Workspace.id.in_([other_ws.id, isolated_ws.id])))
        await db_session.commit()


@pytest.mark.asyncio
async def test_remote_vlm_fails_closed_without_vision_model_and_extracts_images_and_scanned_pdfs(
    db_session, test_workspace, monkeypatch, mock_private_billing
) -> None:
    png_bytes = _make_png_bytes((20, 80, 140))

    # 1. Without a vision-capable model configured, image upload fails closed with ocr_unavailable (0 LLM calls)
    async def _no_vision_cfg(*_args, **_kwargs):
        return None, None

    monkeypatch.setattr(vlm_extract, "_resolve_vision_cfg", _no_vision_cfg)
    failed_doc = await ingest_knowledge_document_bytes(
        db_session,
        workspace_id=test_workspace.id,
        file_name="architecture_diagram.png",
        raw_bytes=png_bytes,
    )
    assert failed_doc.status == KnowledgeDocument.STATUS_FAILED
    assert failed_doc.error_code == "ocr_unavailable"

    # 2. With a real Vision-capable model configured, image upload invokes multimodal AgentAdapter and indexes Markdown
    vision_cfg = {
        "provider": "openai",
        "base_url": "https://slice2b-vlm.invalid/v1",
        "model": "gpt-4o",
        "api_key": "sk-slice2b-vision-synthetic",
        "vision": True,
    }

    async def _has_vision_cfg(*_args, **_kwargs):
        return vision_cfg, None

    monkeypatch.setattr(vlm_extract, "_resolve_vision_cfg", _has_vision_cfg)

    captured_requests: list[dict] = []

    def _vlm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        user_parts = body["messages"][-1]["content"]
        prompt_str = next(p["text"] for p in user_parts if p["type"] == "text")
        image_url = next(p["image_url"]["url"] for p in user_parts if p["type"] == "image_url")
        assert image_url.startswith(("data:image/jpeg;base64,", "data:image/png;base64,"))
        if "formula_board.png" in prompt_str:
            md = "# Attention Scaling\n\n$$\\text{Attention}(Q,K,V) = \\text{softmax}\\left(\\frac{QK^T}{\\sqrt{d_k}}\\right)V$$"
        else:
            md = f"Extracted content for {prompt_str}: Distributed Raft leader election & WAL fsync."
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": md}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 180, "completion_tokens": 45, "total_tokens": 225},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(_vlm_handler))

    img_doc = await ingest_knowledge_document_bytes(
        db_session,
        workspace_id=test_workspace.id,
        file_name="formula_board.png",
        raw_bytes=png_bytes,
    )
    assert img_doc.status == KnowledgeDocument.STATUS_READY
    assert img_doc.parser_meta["parser"] == "remote_vlm"
    assert img_doc.parser_meta["vlm_model"] == "gpt-4o"
    assert "Attention(Q,K,V)" in img_doc.parsed_markdown or "\\text{Attention}" in img_doc.parsed_markdown
    assert len(captured_requests) == 1

    # 3. Scanned 2-page PDF triggers ErrorKind.OCR -> pypdfium2 renders both pages -> 2 real VLM calls -> READY
    pdf_bytes = _make_scanned_pdf_bytes(pages=2)
    try:
        from pypdf import PdfReader as _PdfReader  # noqa: F401
        has_pypdf = True
    except Exception:
        has_pypdf = False
    if not has_pypdf:
        from app.ai.rag.knowledge_indexer import store as store_mod
        from app.platform.documents.policy import ErrorKind, ParseResult

        async def _ocr_pdf(_suffix: str, _raw: bytes, _policy):
            return ParseResult(error="检测到扫描版或纯图片 PDF", kind=ErrorKind.OCR)

        monkeypatch.setattr(store_mod, "parse_document_async", _ocr_pdf)

    pdf_doc = await ingest_knowledge_document_bytes(
        db_session,
        workspace_id=test_workspace.id,
        file_name="scanned_raft_notes.pdf",
        raw_bytes=pdf_bytes,
    )
    assert pdf_doc.status == KnowledgeDocument.STATUS_READY
    assert pdf_doc.parser_meta["parser"] == "remote_vlm"
    assert pdf_doc.parser_meta["page_count"] == 2
    assert pdf_doc.parser_meta["vlm_pages_extracted"] == 2
    assert "第 1 页" in pdf_doc.parsed_markdown and "第 2 页" in pdf_doc.parsed_markdown
    assert "Raft leader election" in pdf_doc.parsed_markdown
    assert len(captured_requests) == 3  # 1 image + 2 PDF pages

    chunks = (
        await db_session.scalars(
            select(KnowledgeParentChunk).where(KnowledgeParentChunk.document_id == pdf_doc.id)
        )
    ).all()
    assert len(chunks) >= 1

    # 4. Corrupted image bytes fail closed cleanly without raising unhandled exceptions
    corrupt_doc = await ingest_knowledge_document_bytes(
        db_session,
        workspace_id=test_workspace.id,
        file_name="corrupt.png",
        raw_bytes=b"NOT_A_REAL_PNG_FILE",
    )
    assert corrupt_doc.status == KnowledgeDocument.STATUS_FAILED


@pytest.mark.asyncio
async def test_resolve_vision_cfg_enforces_non_owner_isolation(db_session, monkeypatch) -> None:
    iso_ws = Workspace(slug=f"u-vlm-{uuid4().hex[:8]}", name="Standard Tenant")
    db_session.add(iso_ws)
    await db_session.flush()

    seen_calls: list[tuple[str, bool]] = []

    async def _fake_resolve(ws_id: int, *, slot: str = "primary", is_owner: bool = True, session=None):
        seen_calls.append((slot, is_owner))
        return {
            "provider": "openai",
            "model": "gpt-4o",
            "api_key": "sk-owner-secret",
            "source": "owner_default",
            "vision": True,
        }

    async def _sharing_off(*_args, **_kwargs):
        return {"enabled": False}

    monkeypatch.setattr(vlm_extract, "resolve_effective_llm_config", _fake_resolve)
    monkeypatch.setattr(vlm_extract, "get_llm_sharing_config", _sharing_off)

    cfg, _acct = await vlm_extract._resolve_vision_cfg(db_session, iso_ws.id)
    assert cfg is None
    assert seen_calls == [("primary", False), ("fast", False)]


def test_turn_runner_honors_configured_180s_stream_idle_timeout() -> None:
    import inspect

    from app.ai.harness.loop import turn_runner
    from app.ai.harness.loop.turn_fuse import TurnFuse

    src = inspect.getsource(turn_runner)
    assert "min(DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, cfg_idle)" not in src
    assert "max(1.0, cfg_idle)" in src

    fuse = TurnFuse(wall_deadline=1000.0 + 300.0, stream_idle_timeout=180.0)
    assert fuse.effective_stream_idle_timeout(now=1000.0) == pytest.approx(180.0)
    assert fuse.effective_stream_idle_timeout(now=1250.0) == pytest.approx(50.0)


def test_rrf_fusion_preserves_complementary_bm25_tail_when_dense_returns_filler_chunks() -> None:
    """Long-doc dense filler chunks must never evict the doc's BM25 #1 deep-tail chunk from the rerank pool."""
    from types import SimpleNamespace

    from app.ai.rag.rrf_fusion import fuse_maxp_weighted_rrf

    tail_row = SimpleNamespace(id=999, source_kind="library_note", source_id="10", chunk_index=103)
    filler_rows = [
        SimpleNamespace(id=100 + i, source_kind="library_note", source_id="10", chunk_index=i)
        for i in range(10)
    ]
    q_row = SimpleNamespace(id=500, source_kind="library_question", source_id="20", chunk_index=0)

    bm25_list = [{"row": tail_row, "bm25_score": 18.5}, {"row": q_row, "bm25_score": 8.2}]
    dense_list = [{"row": q_row, "dense_sim": 0.232}] + [{"row": r, "dense_sim": 0.0076} for r in filler_rows]

    for mode in ("hybrid_rrf_rerank", "hybrid_rrf"):
        fused = fuse_maxp_weighted_rrf(
            bm25_list=bm25_list,
            dense_list=dense_list,
            active_mode=mode,
            rrf_k=20,
            bm25_weight=0.35,
            dense_weight=0.65,
            rerank_pool_limit=16,
            max_children_per_doc=2,
            top_k_docs=24,
            max_per_source_kind=8,
        )
        fused_ids = [int(e["row"].id) for e in fused]
        assert 999 in fused_ids, f"BM25 #1 deep-tail chunk must enter fused pool in mode={mode}"

