"""Slice 1 tests: curriculum import idempotency, personal notes isolation, section slicing,
T1 dual-side cloud source opt-in, symbol drift-healing, and Zone 3 Prefix KV Cache invariance.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.harness.context.assembler import compose_context_request
from app.ai.harness.contracts.specs import RuntimeCapabilities
from app.ai.harness.tools.toolset import ToolsetComposer
from app.ai.packs.loader import load_packs_from_dir, resolve_packs_root
from app.domains.config_control.cloud_source_policy import (
    apply_cloud_source_transfer_setting,
    get_cloud_source_transfer_setting,
)
from app.domains.project import code_bridge
from app.domains.study.curriculum import (
    CurriculumCardIn,
    CurriculumLessonIn,
    PersonalNotesPatchIn,
    extract_sections,
    import_curriculum_items,
    list_curriculum_lessons,
    slice_section_by_id,
    update_personal_notes,
)
from app.domains.study.plugin_resources import get_note_res, list_notes_res
from app.models.study_notes import StudyCard, StudyNote


SAMPLE_MD = """# Hybrid RAG v2

## 1. 故障现场 {#step1_failure}

纯向量在过滤场景下会静默漏召回。

```python
# This comment inside code block must NOT be parsed as a heading
## Not a section
```

## 2. 方案权衡矩阵 {#step2_tradeoffs}

对比纯 BM25、纯 HNSW 与 Hybrid RRF + Cross-Encoder。

## 3. HNSW 迭代扫描 {#step3_hnsw}

设置 `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` 防止小工作区零召回。
"""


def test_markdown_section_parser_ignores_code_fences_and_slices_accurately():
    sections = extract_sections(SAMPLE_MD)
    assert [s["section_id"] for s in sections] == ["step1_failure", "step2_tradeoffs", "step3_hnsw"]
    assert sections[0]["title"] == "1. 故障现场"
    sliced = slice_section_by_id(SAMPLE_MD, "step3_hnsw")
    assert sliced is not None
    assert "relaxed_order" in sliced["body"]
    assert sliced["prev_section_id"] == "step2_tradeoffs"
    assert sliced["next_section_id"] is None


def test_domain_packs_load_mastery_rubric_declaratively():
    packs = {p.manifest.id: p for p in load_packs_from_dir(resolve_packs_root())}
    ai_rubric = packs["ai-engineering"].manifest.mastery_rubric
    mc_rubric = packs["management-consulting"].manifest.mastery_rubric
    assert ai_rubric is not None and ai_rubric.missing_dimension_score_cap == 60
    assert [d.key for d in ai_rubric.required_dimensions] == [
        "mechanism",
        "tradeoffs_or_cost",
        "verified_metrics_or_bounds",
    ]
    assert mc_rubric is not None
    assert "mece_structure" in [d.key for d in mc_rubric.required_dimensions]


@pytest.mark.asyncio
async def test_curriculum_import_idempotent_and_preserves_personal_notes_and_srs(db_session, test_workspace):
    lesson = CurriculumLessonIn(
        external_key="d4_hybrid_rag_v2",
        title="Hybrid RAG v2：BM25 × HNSW",
        domain_id="d4_rag_retrieval",
        topic_id="d4_hybrid_rag_v2",
        order_no=4,
        source_repo="InterviewBuddy",
        body_markdown=SAMPLE_MD,
        cards=[
            CurriculumCardIn(
                external_card_key="hnsw_relaxed_order",
                question="为什么必须设 relaxed_order？",
                answer="防止多租户过滤后候选不足 Top-K。",
                knowledge_point="pgvector iterative_scan",
                card_kind="code_mechanism",
                requires_dimensions=["mechanism", "tradeoffs_or_cost"],
            )
        ],
    )
    res1 = await import_curriculum_items(db_session, test_workspace, [lesson])
    assert res1["imported"] == 1 and res1["updated"] == 0
    note_id = res1["items"][0]["note_id"]

    # Add personal notes and advance SRS card progress.
    await update_personal_notes(
        db_session,
        test_workspace,
        note_id,
        PersonalNotesPatchIn(personal_notes_md="我自己的口述要点：先讲过滤漏召回，再讲延迟账。"),
    )
    from sqlalchemy import select

    card = await db_session.scalar(select(StudyCard).where(StudyCard.note_id == note_id))
    assert card is not None
    card.stage = 2
    card.interval_days = 7
    card.streak = 2
    card.lapses = 1
    card.weak_tags = ["missing_cost"]
    await db_session.commit()

    # Re-import updated lesson body -> must append version while preserving personal_notes_md & SRS fields!
    lesson_v2 = lesson.model_copy(update={"body_markdown": SAMPLE_MD + "\n补充：超时自动降级 RRF。"})
    res2 = await import_curriculum_items(db_session, test_workspace, [lesson_v2])
    assert res2["updated"] == 1 and res2["imported"] == 0

    note_after = await db_session.get(StudyNote, note_id)
    assert note_after is not None
    assert "我自己的口述要点" in note_after.personal_notes_md

    card_after = await db_session.scalar(select(StudyCard).where(StudyCard.note_id == note_id))
    assert card_after is not None
    assert card_after.stage == 2 and card_after.interval_days == 7 and card_after.lapses == 1
    assert card_after.weak_tags == ["missing_cost"]

    # Verify list_curriculum_lessons & resource section slicing
    listing = await list_curriculum_lessons(db_session, test_workspace.id)
    assert len(listing["items"]) == 1 and listing["items"][0]["has_personal_notes"] is True

    ctx = SimpleNamespace(workspace_id=test_workspace.id)
    cur_list = await list_notes_res(db_session, ctx, {"kind": "curriculum"})
    assert len(cur_list) == 1 and cur_list[0]["external_key"] == "d4_hybrid_rag_v2"

    sec = await get_note_res(db_session, ctx, f"{note_id}#step3_hnsw")
    assert sec is not None and sec["section_id"] == "step3_hnsw" and "relaxed_order" in sec["body"]


@pytest.mark.asyncio
async def test_cloud_source_opt_in_fail_closed_by_default_and_heals_symbol_drift(db_session, test_workspace, monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    assert get_cloud_source_transfer_setting(test_workspace) is False

    # Default cloud: ToolsetComposer omits raw code tools; CodeSourceBridge fails closed.
    composer = ToolsetComposer()
    cloud_rt_off = RuntimeCapabilities(web_search_enabled=True, cloud_source_transfer_enabled=False)
    off_names = [s.name for s in composer.compose_specs(cloud_rt_off)]
    assert "code_read_slices" not in off_names

    denied = await code_bridge.ProjectCodeSourceBridge().read_slices(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        slices=[{"path": "server/app/ai/rag/bm25_and_hnsw.py", "start_line": 244, "end_line": 255, "symbol": "_stage1b_pgvector_hnsw"}],
    )
    assert denied["error_code"] == "SOURCE_ANALYSIS_LOCAL_ONLY"

    # Explicit workspace opt-in unlocks constant toolset + read_symbol_slice drift-healing RPC!
    apply_cloud_source_transfer_setting(test_workspace, True)
    await db_session.commit()
    assert get_cloud_source_transfer_setting(test_workspace) is True

    cloud_rt_on = RuntimeCapabilities(web_search_enabled=True, cloud_source_transfer_enabled=True)
    on_names = [s.name for s in composer.compose_specs(cloud_rt_on)]
    assert "code_read_slices" in on_names

    fake_hub = SimpleNamespace(
        has_live_connection=lambda _ws: True,
        dispatch_rpc=AsyncMock(
            return_value={
                "ok": True,
                "result": {
                    "path": "server/app/ai/rag/bm25_and_hnsw.py",
                    "symbol": "_stage1b_pgvector_hnsw",
                    "start_line": 260,
                    "end_line": 261,
                    "content": "def _stage1b_pgvector_hnsw():\n    pass",
                },
            }
        ),
    )
    monkeypatch.setattr(code_bridge, "get_edge_ws_hub", lambda: fake_hub)
    ok_res = await code_bridge.ProjectCodeSourceBridge().read_slices(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        repo="InterviewBuddy",
        slices=[{"path": "server/app/ai/rag/bm25_and_hnsw.py", "start_line": 244, "end_line": 255, "symbol": "_stage1b_pgvector_hnsw"}],
    )
    assert ok_res["ok"] is True
    assert fake_hub.dispatch_rpc.call_args.kwargs["method"] == "read_symbol_slice"
    assert fake_hub.dispatch_rpc.call_args.kwargs["allow_cloud_source_opt_in"] is True
    assert fake_hub.dispatch_rpc.call_args.kwargs["params"]["symbol"] == "_stage1b_pgvector_hnsw"


def test_study_context_lands_in_zone3_tail_without_mutating_system_prefix():
    from app.ai.harness.registry import ensure_plugins_bootstrapped

    ensure_plugins_bootstrapped()

    def _make_turn():
        return {
            "session_id": 1,
            "workspace_id": 1,
            "context": {"pack_id": "ai-engineering"},
            "history": [],
            "sources": [],
            "coach": {},
            "action": "explain",
            "question": "讲一下 HNSW 迭代扫描",
            "agent_role": "tutor",
        }

    t1 = _make_turn()
    compose_context_request(t1, {}, "zh-CN")
    sys1 = t1["instruction"]

    t2 = {
        **_make_turn(),
        "study_context": {
            "note_id": 42,
            "note_title": "Hybrid RAG v2",
            "active_section_id": "step3_hnsw",
            "toc_outline": [{"id": "step3_hnsw", "title": "HNSW 迭代扫描"}],
            "selected_excerpt": "SET LOCAL hnsw.iterative_scan = 'relaxed_order'",
            "code_ref": {"repo": "InterviewBuddy", "path": "server/app/ai/rag/bm25_and_hnsw.py", "symbol": "_stage1b_pgvector_hnsw", "start_line": 244, "end_line": 255},
            "action": "explain_with_live_source",
        },
    }
    compose_context_request(t2, {}, "zh-CN")
    assert t2["instruction"] == sys1  # 100% byte-identical Prefix KV Cache!
    td = t2["request_data"]["turn_directives"]
    assert "study_pane_context" in td
    assert td["study_pane_context"]["lesson"]["note_id"] == 42
    assert "code_read_slices" in td["study_pane_context"]["guidance"]


@pytest.mark.asyncio
async def test_cloud_turn_context_and_tool_fit_forward_cloud_source_opt_in(
    db_session, test_workspace, monkeypatch
):
    from app.ai.harness.context.tool_fit import fit_candidate_with_tools
    from app.ai.harness.registry import ensure_plugins_bootstrapped
    from app.domains.devices.service import load_turn_device_context

    ensure_plugins_bootstrapped()
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    candidate = SimpleNamespace(
        config={"provider": "openai", "model": "gpt-4o-mini"},
        context=32000,
        output_tokens=2048,
    )

    # 1. Default OFF under DEPLOYMENT_PROFILE=cloud
    ctx_off = await load_turn_device_context(
        db_session,
        workspace_id=test_workspace.id,
        account_id=None,
        is_demo=False,
        sess_ctx={},
    )
    assert ctx_off["cloud_source_transfer_enabled"] is False
    turn_off = {
        "workspace_id": test_workspace.id,
        "pack_id": "ai-engineering",
        "row": SimpleNamespace(workspace_id=test_workspace.id, context={}),
        **ctx_off,
    }
    _, _, tools_off = fit_candidate_with_tools(
        candidate,
        "system",
        4096,
        turn=turn_off,
        request_data={},
        question="读本机源码讲透",
        coach={},
        artifact=None,
        proactive_diagram=False,
        text_only_request=False,
        language="zh-CN",
        use_tools=True,
        fit_meta={},
    )
    names_off = [t["function"]["name"] for t in (tools_off or [])]
    assert "code_read_slices" not in names_off
    assert "run_readonly_command" not in names_off

    # 2. Explicit workspace opt-in ON -> code_* tools exposed, run_readonly_command stays local-only
    apply_cloud_source_transfer_setting(test_workspace, True)
    await db_session.commit()

    ctx_on = await load_turn_device_context(
        db_session,
        workspace_id=test_workspace.id,
        account_id=None,
        is_demo=False,
        sess_ctx={},
    )
    assert ctx_on["cloud_source_transfer_enabled"] is True
    turn_on = {
        "workspace_id": test_workspace.id,
        "pack_id": "ai-engineering",
        "row": SimpleNamespace(workspace_id=test_workspace.id, context={}),
        **ctx_on,
    }
    _, _, tools_on = fit_candidate_with_tools(
        candidate,
        "system",
        4096,
        turn=turn_on,
        request_data={},
        question="读本机源码讲透",
        coach={},
        artifact=None,
        proactive_diagram=False,
        text_only_request=False,
        language="zh-CN",
        use_tools=True,
        fit_meta={},
    )
    names_on = [t["function"]["name"] for t in (tools_on or [])]
    assert "code_read_slices" in names_on
    assert "code_list_tree" in names_on
    assert "run_readonly_command" not in names_on


@pytest.mark.asyncio
async def test_curriculum_import_endpoint_returns_422_and_dedupes_cards(
    db_session, test_workspace, monkeypatch
):
    import secrets

    import httpx
    from credential_fixtures import enroll_token
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.api import rate_limits as gate
    from app.config import get_settings
    from app.db import get_session
    from app.main import app

    # Duplicate external_card_key inside one lesson must upsert cleanly instead of IntegrityError
    dup_lesson = CurriculumLessonIn(
        external_key="dup-card-lesson-01",
        title="重复卡片键去重验证",
        body_markdown="## 1. 概述 {#sec_intro}\n内容。",
        cards=[
            CurriculumCardIn(
                external_card_key="same-key",
                question="旧问题",
                answer="旧答案",
                knowledge_point="点A",
            ),
            CurriculumCardIn(
                external_card_key="same-key",
                question="新问题",
                answer="新答案",
                knowledge_point="点B",
            ),
        ],
    )
    res = await import_curriculum_items(db_session, test_workspace, [dup_lesson])
    assert res["imported"] == 1
    assert res["items"][0]["cards_created"] == 1
    assert res["items"][0]["cards_updated"] == 1

    # Invalid HTTP payloads must return 422 (never 500)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    cfg = get_settings()
    token = secrets.token_urlsafe(32)
    monkeypatch.setattr(cfg, "api_token", token)
    await enroll_token(db_session, token)
    monkeypatch.setattr(cfg, "default_workspace_slug", test_workspace.slug)
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(gate, "SessionLocal", factory)

    async def _db_override():
        async with factory() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, _db_override)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver/api/v1",
        headers={"X-API-Token": token},
    ) as client:
        bad_single = await client.post("/study/curriculum/import", json={"body_markdown": "missing title"})
        assert bad_single.status_code == 422, bad_single.text

        bad_batch = await client.post("/study/curriculum/import", json={"items": []})
        assert bad_batch.status_code == 422, bad_batch.text

        # Real PostgreSQL/asyncpg DBAPIError regression (fp=94275e3fe9c1d28d):
        # 1) CJK >80 external_key + NUL bytes in all text & JSONB fields + valid emoji must persist cleanly (create + update)
        long_cjk_key = "课程体系_深度学习与检索增强架构专题_" + ("测" * 70)
        assert 80 < len(long_cjk_key) <= 120
        http_payload = {
            "external_key": f"{long_cjk_key}\u0000",
            "title": "第 1 讲\u0000：混合检索精讲 😀",
            "domain_id": "d4_rag\u0000",
            "topic_id": "\u0000   ",
            "source_repo": "InterviewBuddy\u0000",
            "body_markdown": "## 1. 核心原理 {#s1}\n\n带零字节\u0000和表情😀的真实落库内容。",
            "cards": [
                {
                    "external_card_key": "pg_nul_card_1\u0000",
                    "question": "为什么 PG 拒绝 NUL\u0000？",
                    "answer": "TEXT 与 JSONB 均不允许 \\u0000\u0000，但保留 😀。",
                    "knowledge_point": "PG UTF-8\u0000",
                    "card_kind": "failure_mode",
                    "requires_dimensions": ["mechanism\u0000", "tradeoffs_or_cost"],
                }
            ],
        }
        create_resp = await client.post("/study/curriculum/import", json=http_payload)
        assert create_resp.status_code == 200, create_resp.text
        assert create_resp.json()["imported"] == 1
        assert create_resp.json()["items"][0]["cards_created"] == 1

        # Second POST updates both existing StudyNote and existing StudyCard cleanly in PostgreSQL
        http_payload["title"] = "第 1 讲更新\u0000 😀"
        http_payload["cards"][0]["answer"] = "更新后的答案\u0000 😀"
        update_resp = await client.post("/study/curriculum/import", json=http_payload)
        assert update_resp.status_code == 200, update_resp.text
        assert update_resp.json()["updated"] == 1
        assert update_resp.json()["items"][0]["cards_updated"] == 1

        note_id = update_resp.json()["items"][0]["note_id"]
        async with factory() as verify_db:
            persisted_note = await verify_db.get(StudyNote, note_id)
        assert persisted_note is not None
        assert persisted_note.topic_id is not None and len(persisted_note.topic_id) <= 80
        assert "\x00" not in persisted_note.title and "😀" in persisted_note.title

        # Explicit topic_id > 80 and NUL-only required fields must return HTTP 422 (never 500)
        bad_topic = await client.post(
            "/study/curriculum/import",
            json={"external_key": "ok-key", "topic_id": "t" * 81, "title": "标题", "body_markdown": "内容"},
        )
        assert bad_topic.status_code == 422, bad_topic.text

        bad_nul_title = await client.post(
            "/study/curriculum/import",
            json={"external_key": "ok-key-2", "title": "\u0000  ", "body_markdown": "内容"},
        )
        assert bad_nul_title.status_code == 422, bad_nul_title.text

    # Direct service-level lone UTF-16 surrogate must also persist cleanly in real PostgreSQL
    surrogate_lesson = CurriculumLessonIn(
        external_key="pg_surrogate_" + ("s" * 80),
        title="孤立代理\ud800清洗",
        body_markdown="## 1. 边界 {#s_sur}\n\n孤立代理\udfff会被剥离，正常😀保留。",
        cards=[
            CurriculumCardIn(
                external_card_key="pg_sur_card_1",
                question="代理对\ud800？",
                answer="清洗后\udfff可落库😀。",
                knowledge_point="UTF-8\ud800",
                requires_dimensions=("mechanism\ud800",),
            )
        ],
    )
    sur_res = await import_curriculum_items(db_session, test_workspace, [surrogate_lesson])
    assert sur_res["imported"] == 1
    assert sur_res["items"][0]["cards_created"] == 1
