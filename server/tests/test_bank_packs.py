"""Tests for `ib-bank/v1` lossless pack import, BYO-AI fenced JSON paste, dedup, and redacted export."""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.domains.bank.pack_bundle import (
    IB_BANK_SCHEMA_VERSION,
    build_markdown_zip,
    parse_ib_bank_payload,
    sanitize_company,
    scan_privacy_violations,
)


def _sample_bundle_dict(slug: str = "pm-growth-sample") -> dict:
    return {
        "schema_version": IB_BANK_SCHEMA_VERSION,
        "pack": {
            "slug": slug,
            "version": "1.0.0",
            "industry_key": "product_strategy",
            "industry_name_zh": "产品与商业",
            "industry_name_en": "Product & Business",
            "title_zh": "AI 产品经理实战题库",
            "summary_zh": "覆盖需求定义、商业化与指标体系",
            "author": "BYO-AI",
        },
        "questions": [
            {
                "short_code": "PM-001",
                "title": "如何为 AI 客服产品设计北极星指标与幻觉护栏指标？",
                "qtype": "open",
                "topic": "指标体系与增长",
                "difficulty": 4,
                "company": "小红书面经(高频)",
                "tags": ["AI产品", "指标设计"],
                "rubric": ["问题解决率与转人工率平衡", "幻觉拒答与误拒双护栏"],
                "answer_markdown": "### 核心思路\n<script>alert(1)</script>先定义任务完成率，再加幻觉率与人工接管率护栏。",
            },
            {
                "short_code": "PM-002",
                "title": "在 SaaS 商业化定价中，哪种计费方式最匹配 Token 成本波动大的 Agent 产品？",
                "qtype": "mcq",
                "topic": "商业化与定价",
                "difficulty": 3,
                "options": [
                    "基础席位费 + 按量额度包混合计费",
                    "永久买断制不限用量",
                    "完全免费靠横幅广告",
                    "仅按页面 PV 计费",
                ],
                "answer_index": 0,
                "rubric": {"answer_index": 0, "advice": "对齐边际算力成本与客户可预测预算。"},
                "answer_markdown": "**标准答案：A**。混合计费兼顾可预测 ARR 与重度用量防亏损。",
            },
        ],
    }


def test_pack_bundle_fenced_ai_json_and_xss_and_company_sanitization() -> None:
    raw_ai_output = "下面是我生成的题库：\n```json\n" + json.dumps(_sample_bundle_dict(), ensure_ascii=False) + "\n```\n可直接导入。"
    bundle = parse_ib_bank_payload(raw_ai_output, for_public=True)
    assert bundle.pack.question_count == 2
    assert bundle.questions[0].company == "社招真实面经（高频）"
    assert "<script>" not in bundle.questions[0].answer_markdown
    assert bundle.questions[1].answer_index == 0
    assert scan_privacy_violations(bundle.questions) == []

    # Real employer 小红书 stays intact while blogger clues get cleaned
    comps, freq, disp = sanitize_company("通用/多公司（作者为福报厂 22 届校招、现做 Agent 并参与招人筛简历） / 小红书")
    assert "小红书" in comps
    assert "福报厂" not in (disp or "")
    assert "作者" not in (disp or "")

    # Markdown ZIP archive contains README + section files
    zbytes = build_markdown_zip(bundle)
    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        names = zf.namelist()
        assert "README.md" in names
        assert any(n.endswith(".md") and n != "README.md" for n in names)


def test_privacy_gate_blocks_secrets_and_real_personal_contacts() -> None:
    bad = _sample_bundle_dict("bad-pack")
    bad["questions"][0]["answer_markdown"] = "请联系 real.person@mycorp.cn 或 13987654321，密钥 sk-1234567890abcdefghijklmno"
    bad["questions"][0]["code_snippet"] = "AK = 'LTAI5tAbCdEfGhIjKlMnOpQr'"
    bad["questions"][1]["rubric"] = ["联系 ops@realcorp.io 获取内部秘钥"]
    bundle = parse_ib_bank_payload(json.dumps(bad, ensure_ascii=False), for_public=True)
    hits = scan_privacy_violations(bundle.questions, extra_texts=("含私人邮箱 bob@private.org",))
    assert len(hits) >= 6

    # Slash-separated event handlers and <svg> XSS vectors are stripped
    xss_pack = _sample_bundle_dict("xss-pack")
    xss_pack["questions"][0]["answer_markdown"] = "正常内容 <img src=x/onerror=alert(1)><svg/onload=alert(2)> [click](vbscript:alert(1))"
    cleaned = parse_ib_bank_payload(json.dumps(xss_pack, ensure_ascii=False), for_public=True)
    md = cleaned.questions[0].answer_markdown
    assert "onerror=" not in md.lower()
    assert "<svg" not in md.lower()
    assert "vbscript:" not in md.lower()


@pytest.mark.asyncio
async def test_bank_pack_import_idempotent_subset_and_export_roundtrip(db_session, test_workspace) -> None:
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api.deps import get_workspace
    from app.api.v1 import bank as bank_api
    from app.db import get_session

    test_app = FastAPI()
    test_app.include_router(bank_api.router, prefix="/api/v1")

    async def _override_session():
        yield db_session

    async def _override_ws():
        return test_workspace

    test_app.dependency_overrides[get_session] = _override_session
    test_app.dependency_overrides[get_workspace] = _override_ws

    payload = _sample_bundle_dict("pm-roundtrip")

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as api_client:
        # 1. Dry-run preview returns exact counts without mutating DB
        r_dry = await api_client.post(
            "/api/v1/bank/packs/import",
            json={"raw_json": "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```", "dry_run": True},
        )
        assert r_dry.status_code == 200, r_dry.text
        dry = r_dry.json()
        assert dry["dry_run"] is True
        assert dry["will_insert"] == 2
        assert dry["will_skip"] == 0

        # 2. Subset import (only 1 topic)
        r_sub = await api_client.post(
            "/api/v1/bank/packs/import",
            json={"bundle": payload, "selected_topics": ["指标体系与增长"], "dry_run": False},
        )
        assert r_sub.status_code == 200, r_sub.text
        sub = r_sub.json()
        assert sub["inserted"] == 1
        assert sub["skipped"] == 0

        # 3. Full import skips the already-imported question idempotently and adds only the 2nd
        r_full = await api_client.post(
            "/api/v1/bank/packs/import",
            json={"bundle": payload, "dry_run": False},
        )
        assert r_full.status_code == 200, r_full.text
        full = r_full.json()
        assert full["inserted"] == 1
        assert full["skipped"] == 1

        # 4. Repeat full import inserts 0 and skips 2
        r_repeat = await api_client.post(
            "/api/v1/bank/packs/import",
            json={"bundle": payload, "dry_run": False},
        )
        assert r_repeat.status_code == 200
        assert r_repeat.json()["inserted"] == 0
        assert r_repeat.json()["skipped"] == 2

        # 5. Export back as ib_bank_json and markdown_zip (ensures /bank/export is NOT shadowed by /bank/{short_code})
        r_exp = await api_client.get("/api/v1/bank/export?format=ib_bank_json&scope=mine")
        assert r_exp.status_code == 200, r_exp.text
        exported = r_exp.json()
        assert exported["schema_version"] == IB_BANK_SCHEMA_VERSION
        assert exported["pack"]["question_count"] >= 2
        assert test_workspace.slug not in exported["pack"]["slug"]
        assert test_workspace.name not in exported["pack"]["title_zh"]

        r_zip = await api_client.get("/api/v1/bank/export?format=markdown_zip&scope=mine")
        assert r_zip.status_code == 200
        assert r_zip.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
            assert "README.md" in zf.namelist()
