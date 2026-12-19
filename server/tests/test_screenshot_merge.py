"""TDD tests for Track W4-E: multi-screenshot overlap dedup & `/api/v1/captures/screenshots`."""
from __future__ import annotations

import io
import json

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
import pytest
import pytest_asyncio

from app.api.errors import install_error_handlers
from app.config import get_settings


def _auth_headers(ws_slug: str) -> dict[str, str]:
    return {"X-Workspace": ws_slug, "X-Api-Token": get_settings().api_token}


def _make_png_bytes(color: tuple[int, int, int] = (20, 40, 80), size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="PNG")
    return buf.getvalue()


@pytest_asyncio.fixture(autouse=True)
async def _isolated_db_sessionlocal(monkeypatch):
    from app import db
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    try:
        yield
    finally:
        await engine.dispose()


def _build_test_app() -> FastAPI:
    from app.api.v1 import captures

    test_app = FastAPI()
    install_error_handlers(test_app)
    test_app.include_router(captures.router, prefix="/api/v1")
    return test_app


def test_merge_overlapping_segments_deduplicates_rolling_screenshots() -> None:
    from app.domains.ingest.screenshot_extract import merge_overlapping_segments

    # 1. Exact suffix-prefix overlap across 3 rolling mobile screenshots
    page1 = [
        "工作经历",
        "深瞳智能 · AI Agent 工程师",
        "2023.05 - 2026.01",
        "- 设计 4 层 Agent 工具协议并实现字节稳定前缀缓存",
        "- 搭建 75 道回归评测集，准确率从 72% 提升到 93%",
    ]
    page2 = [
        "- 设计 4 层 Agent 工具协议并实现字节稳定前缀缓存",
        "- 搭建 75 道回归评测集，准确率从 72% 提升到 93%",
        "- 主导 RAG 混合检索与 Rerank 优化，首字延迟降低 35%",
        "美团 · 后端研发工程师",
    ]
    page3 = [
        "- 主导 RAG 混合检索与 Rerank 优化，首字延迟降低 35%",
        "美团 · 后端研发工程师",
        "2021.07 - 2023.04",
        "- 负责高并发订单网关重构，峰值 QPS 80k",
    ]

    merged = merge_overlapping_segments([page1, page2, page3])
    assert merged == [
        "工作经历",
        "深瞳智能 · AI Agent 工程师",
        "2023.05 - 2026.01",
        "- 设计 4 层 Agent 工具协议并实现字节稳定前缀缓存",
        "- 搭建 75 道回归评测集，准确率从 72% 提升到 93%",
        "- 主导 RAG 混合检索与 Rerank 优化，首字延迟降低 35%",
        "美团 · 后端研发工程师",
        "2021.07 - 2023.04",
        "- 负责高并发订单网关重构，峰值 QPS 80k",
    ]

    # 2. Sticky top navbar + minor punctuation/whitespace jitter
    sticky_p1 = [
        "Boss直聘",
        "岗位职责：",
        "1. 负责分布式推理调度系统设计与性能优化。",
        "2. 具备 Python / Go 生产级微服务开发经验。",
    ]
    sticky_p2 = [
        "Boss直聘",
        "1. 负责分布式推理调度系统设计与性能优化",
        "2. 具备 Python/Go 生产级微服务开发经验。",
        "3. 熟悉 Kubernetes 与可观测性体系。",
    ]
    merged_sticky = merge_overlapping_segments([sticky_p1, sticky_p2])
    assert len(merged_sticky) == 5
    assert merged_sticky[0] == "Boss直聘"
    assert merged_sticky[-1] == "3. 熟悉 Kubernetes 与可观测性体系。"


@pytest.mark.asyncio
async def test_screenshots_endpoint_validates_and_merges_without_disk_persistence(
    monkeypatch, db_session, test_workspace, enrolled_default_owner
) -> None:
    from app.domains.ingest import screenshot_extract

    app = _build_test_app()
    valid_png = _make_png_bytes()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        # 1. Reject > 10 images
        too_many = [("files", (f"s{i}.png", valid_png, "image/png")) for i in range(11)]
        r_many = await client.post("/api/v1/captures/screenshots", files=too_many)
        assert r_many.status_code == 422

        # 2. Reject spoofed non-image bytes disguised as .png
        r_bad = await client.post(
            "/api/v1/captures/screenshots",
            files=[("files", ("fake.png", b"NOT_AN_IMAGE_PAYLOAD_1234", "image/png"))],
        )
        assert r_bad.status_code == 422

        # 3. Reject single image > 8 MiB
        oversized = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (8 * 1024 * 1024 + 16))
        r_big = await client.post(
            "/api/v1/captures/screenshots",
            files=[("files", ("huge.png", oversized, "image/png"))],
        )
        assert r_big.status_code == 413

        # 4. Offline deterministic fallback succeeds cleanly with zero 500s
        r_offline = await client.post(
            "/api/v1/captures/screenshots",
            files=[
                ("files", ("p1.png", valid_png, "image/png")),
                ("files", ("p2.png", _make_png_bytes((90, 120, 160)), "image/png")),
            ],
            data={"url": "https://www.zhipin.com/web/geek/resume", "provider_hint": "zhipin"},
        )
        assert r_offline.status_code == 200, r_offline.text
        off_body = r_offline.json()
        assert off_body["status"] == "preview_ready"
        assert off_body["image_count"] == 2

        # 5. Pluggable Vision extractor merges rolling screenshots & scrubs secrets
        leaked_key = "sk-proj-visionsecret1234567890abcd"
        pages = [
            {
                "title": "字节跳动 · 高级 Agent 工程师",
                "organization": "字节跳动",
                "role": "高级 Agent 工程师",
                "period": "2023.03 - 2026.01",
                "lines": [
                    "字节跳动 · 高级 Agent 工程师",
                    "2023.03 - 2026.01",
                    "- 搭建多智能体工具调度器，支持 50+ 企业连接器",
                    "- 实现会话级工具前缀冻结，缓存命中率 95%",
                ],
            },
            {
                "lines": [
                    "- 实现会话级工具前缀冻结，缓存命中率 95%",
                    f"- 配置网关监控并移除硬编码密钥 {leaked_key}",
                    "- 设计 RAG 召回评测基准，准确率提升 18%",
                ],
            },
        ]

        async def _fake_vision_extractor(raw_bytes: bytes, mime: str, index: int, **kwargs):
            assert isinstance(raw_bytes, bytes) and len(raw_bytes) > 0
            assert mime == "image/png"
            return pages[index]

        monkeypatch.setattr(screenshot_extract, "_VISION_EXTRACTOR_HOOK", _fake_vision_extractor)
        r_vis = await client.post(
            "/api/v1/captures/screenshots",
            files=[
                ("files", ("shot1.png", valid_png, "image/png")),
                ("files", ("shot2.png", _make_png_bytes((10, 20, 30)), "image/png")),
            ],
            data={"url": "https://www.linkedin.com/in/bob/", "provider_hint": "linkedin"},
        )
        assert r_vis.status_code == 200, r_vis.text
        vis_body = r_vis.json()
        assert vis_body["status"] == "preview_ready"
        assert vis_body["image_count"] == 2
        merged = vis_body["merged_lines"]
        # Overlapping line appears only once
        assert merged.count("- 实现会话级工具前缀冻结，缓存命中率 95%") == 1
        assert len(merged) == 6
        dumped = json.dumps(vis_body, ensure_ascii=False)
        assert leaked_key not in dumped
        assert "[REDACTED_SECRET:" in dumped
        assert vis_body["preview"]["organization"] == "字节跳动"
        assert vis_body["preview"]["extraction_method"] == "vision_llm"
