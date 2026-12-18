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
