"""TDD tests for Track W4-C: management-consulting pack, case workflow, PPTX parsing & NDA redaction."""
from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pptx import Presentation
from pptx.util import Inches
from sqlalchemy import delete, select

from app.ai.harness.contracts.specs import PackContract, PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine
from app.domains.assessment.exams import LiveExamQuestionSchema
from app.platform.security.chat_secret_guard import scrub_chat_secrets

REPO_ROOT = Path(__file__).resolve().parents[2]
PACK_DIR = REPO_ROOT / "packs" / "management-consulting"
NOTES_PATH = REPO_ROOT / "docs" / "packs" / "management-consulting-interview-notes.md"


def _make_nda_pptx_bytes() -> bytes:
    prs = Presentation()
    slide1 = prs.slides.add_slide(prs.slide_layouts[1])
    slide1.shapes.title.text = "星辰消费品集团华东渠道战略"
    slide1.placeholders[1].text = "秘密披露：星辰消费品集团 2025 年未公开营收 18.5亿元，计划收购标的新锐医疗。"
    slide1.notes_slide.notes_text_frame.text = "演讲者备注：星辰消费品集团实际净利率仅 4.2%，核心 SKU 面临降价压力。"

    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "渠道单元经济测算"
    tbl = slide2.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(1.5)).table
    tbl.cell(0, 0).text = "区域"
    tbl.cell(0, 1).text = "年营收"
    tbl.cell(1, 0).text = "星辰消费品集团华东区"
    tbl.cell(1, 1).text = "18.5亿元"

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def test_management_consulting_notes_and_partner_hook() -> None:
    assert NOTES_PATH.is_file(), f"Missing calibration notes: {NOTES_PATH}"
    content = NOTES_PATH.read_text(encoding="utf-8")
    assert "consulting_upgrade" in content
    assert "tech_strategy_ba" in content
    assert "MECE" in content
    assert "North Star" in content or "北极星" in content
    assert "redaction_map" in content
    assert "演讲者备注" in content or "speaker notes" in content.lower()
    assert "[Partner Interview Calibration Hook]" in content
    assert scrub_chat_secrets(content).redacted is False
    numbered_prompts = [line for line in content.splitlines() if line.strip().startswith(("### Case ", "### PEI ", "### BA "))]
    assert len(numbered_prompts) >= 14, f"Expected >=14 consulting/BA/PEI prompts, found {len(numbered_prompts)}"


def test_management_consulting_pack_bundle_and_tool_exclusions() -> None:
    assert PACK_DIR.is_dir(), f"Missing pack dir: {PACK_DIR}"
    pack = json.loads((PACK_DIR / "pack.json").read_text(encoding="utf-8"))
    assert pack["id"] == "management-consulting"
    assert pack["industry_key"] == "management_consulting"
    assert pack["default_practical_format"] == "case_proposal"
    assert pack["is_default"] is False
    assert "consulting" in pack["legacy_industry_aliases"]

    track_ids = {t["id"] for t in pack["tracks"]}
    assert track_ids == {"consulting_upgrade", "tech_strategy_ba"}

    expected_tools = {
        "describe_capabilities",
        "get_settings",
        "propose_settings_patch",
        "query_resources",
        "get_resource",
        "propose_resource_change",
        "run_workflow",
        "load_skill",
        "render_visual",
        "ui_navigate",
        "search_knowledge",
        "web_search",
    }
    assert set(pack["allowed_tools"]) == expected_tools
    for forbidden in (
        "code_list_tree",
        "code_read_skeletons",
        "code_read_slices",
        "code_search_text",
        "run_readonly_command",
        "sandbox_run",
    ):
        assert forbidden not in pack["allowed_tools"]

    assert pack["workflows"] == [
        "exam",
        "grill",
        "mock",
        "import",
        "ingest",
        "case",
        "project_intake",
        "voice_mock",
        "interview_debrief",
        "commute_podcast",
    ]
    assert pack["pack_skills"] == ["case", "pei"]
    assert pack["ui_capabilities"] == {
        "code_ide": False,
        "repo_scan": False,
        "docker_sandbox": False,
        "sandbox": False,
        "case_exhibit": True,
        "pptx_redaction": True,
        "voice_asr": True,
        "online_podcast": True,
    }
    assert pack["project_dimensions"] == [
        "问题定义",
        "假设树",
        "分析方法",
        "关键发现",
        "建议与落地",
        "客户影响",
        "个人角色",
    ]

    competencies = json.loads((PACK_DIR / "competencies.json").read_text(encoding="utf-8"))
    comp_items = competencies.get("domains", competencies.get("competencies", competencies)) if isinstance(competencies, dict) else competencies
    assert len(comp_items) >= 6

    rubrics = json.loads((PACK_DIR / "rubrics" / "consulting_rubrics.json").read_text(encoding="utf-8"))
    assert "consulting_upgrade" in json.dumps(rubrics, ensure_ascii=False)
    assert "tech_strategy_ba" in json.dumps(rubrics, ensure_ascii=False)

    for tree_name in ("consulting_case_tree.json", "consulting_pei_tree.json", "interview_exp_loop.json"):
        tree_obj = json.loads((PACK_DIR / "grill_trees" / tree_name).read_text(encoding="utf-8"))
        assert len(tree_obj["stages"]) >= 4

    for skill_name in ("case.md", "pei.md"):
        skill_txt = (PACK_DIR / "skills" / skill_name).read_text(encoding="utf-8")
        assert len(skill_txt.strip()) > 200

    starter = json.loads((PACK_DIR / "starter_bank.json").read_text(encoding="utf-8"))
    questions = starter["questions"] if isinstance(starter, dict) else starter
    assert len(questions) == 14
    schema_fields = set(LiveExamQuestionSchema.model_fields.keys())
    for idx, q in enumerate(questions):
        payload = {k: v for k, v in q.items() if k in schema_fields}
        parsed = LiveExamQuestionSchema.model_validate(payload)
        assert len(parsed.rubric_points) >= 1, f"Starter question {idx} missing rubric_points"

    for file_path in PACK_DIR.rglob("*"):
        if file_path.is_file():
            raw = file_path.read_text(encoding="utf-8")
            assert scrub_chat_secrets(raw).redacted is False, f"Secret leaked in {file_path}"


@pytest.mark.asyncio
async def test_case_workflow_state_machine_and_policy_gate() -> None:
    from app.domains.study.case_workflow import CASE_STAGES, CASE_WORKFLOW_SPEC, run_case_workflow
    from app.models import StudySession

    assert CASE_WORKFLOW_SPEC.name == "case"
    assert set(CASE_WORKFLOW_SPEC.actions.keys()) == {"start", "advance", "stall_teach", "retest", "end"}
    assert CASE_STAGES == ("clarify", "issue_tree", "quant_exhibit", "synthesis")

    fake_session = StudySession(id=91, workspace_id=7, active_mode="free", context={})

    class _FakeDb:
        async def scalar(self, _stmt):
            return fake_session

        async def flush(self):
            return None

    db = _FakeDb()
    ctx = SimpleNamespace(workspace_id=7, session_id=91)

    res_start = await run_case_workflow("start", db, ctx, {"topic": "茶饮单店盈利诊断", "track": "consulting_upgrade"})
    assert res_start["ok"] is True
    assert res_start["state"]["current_stage"] == "clarify"
    assert res_start["state"]["active"] is True
    assert res_start["visual_exhibit_hint"]["tool"] == "render_visual"
    assert res_start["visual_exhibit_hint"]["kind"] in ("table", "chart", "mindmap")

    res_adv1 = await run_case_workflow("advance", db, ctx, {"note": "已对齐单店利润与90天约束"})
    assert res_adv1["state"]["current_stage"] == "issue_tree"
    assert res_adv1["visual_exhibit_hint"]["kind"] == "mindmap"

    res_stall = await run_case_workflow("stall_teach", db, ctx, {"stuck_on": "不知如何拆解变动成本与固定成本"})
    assert res_stall["state"]["stall_count"] == 1
    assert res_stall["state"]["retest_pending"] is True
    assert res_stall["visual_exhibit_hint"]["kind"] in ("table", "chart", "mindmap")

    res_retest = await run_case_workflow("retest", db, ctx, {"scenario_twist": "若外卖佣金上调3pct", "passed": True})
    assert res_retest["state"]["retest_pending"] is False
    assert res_retest["state"]["retest_count"] == 1

    res_adv2 = await run_case_workflow("advance", db, ctx, {"note": "进入定量测算"})
    assert res_adv2["state"]["current_stage"] == "quant_exhibit"
    assert res_adv2["visual_exhibit_hint"]["kind"] in ("chart", "table")

    res_adv3 = await run_case_workflow("advance", db, ctx, {"note": "完成收口汇报"})
    assert res_adv3["state"]["current_stage"] == "synthesis"

    res_end = await run_case_workflow("end", db, ctx, {"summary": "先止血低毛利补贴再优化会员复购"})
    assert res_end["state"]["status"] == "completed"
    assert res_end["state"]["active"] is False

    # PolicyEngine gates case workflow by PackContract
    engine = PolicyEngine()
    principal = PolicyPrincipal(account_id=1, workspace_id=7, channel="web")
    runtime = RuntimeCapabilities()
    consulting_pack = PackContract(
        id="management-consulting",
        allowed_workflows=frozenset({"exam", "grill", "mock", "import", "ingest", "case"}),
        ui_capabilities={"case_exhibit": True},
    )
    ai_pack = PackContract(
        id="ai-engineering",
        allowed_workflows=frozenset({"exam", "grill", "mock", "import", "ingest", "project_deep_dive"}),
        ui_capabilities={"case_exhibit": False},
    )
    assert engine.decide(principal, runtime, consulting_pack, (CASE_WORKFLOW_SPEC, CASE_WORKFLOW_SPEC.actions["start"])).kind == "allow"
    assert engine.decide(principal, runtime, ai_pack, (CASE_WORKFLOW_SPEC, CASE_WORKFLOW_SPEC.actions["start"])).kind == "deny"
    demo_principal = PolicyPrincipal(is_demo=True, channel="web")
    assert engine.decide(demo_principal, runtime, consulting_pack, (CASE_WORKFLOW_SPEC, CASE_WORKFLOW_SPEC.actions["start"])).kind == "deny"


def test_ephemeral_pptx_parsing_and_in_memory_nda_redaction() -> None:
    from app.domains.project.ephemeral_scanner import (
        apply_redaction_rules,
        extract_text_from_upload_bytes,
        parse_redaction_map_json,
        scan_ephemeral_upload_bytes,
    )

    rules = parse_redaction_map_json(
        json.dumps(
            [
                {"find": "星辰消费品集团", "replace": "某头部消费品客户A"},
                {"find": "18.5亿元", "replace": "XX亿元"},
                {"find": "新锐医疗", "replace": "标的Project Alpha"},
                {"find": "4.2%", "replace": "X%"},
            ]
        )
    )
    assert len(rules) == 4

    sample = "星辰消费品集团拟收购新锐医疗，标的价格不泄露，常规内容保持不变。"
    redacted_sample = apply_redaction_rules(sample, rules)
    assert "星辰消费品集团" not in redacted_sample
    assert "新锐医疗" not in redacted_sample
    assert "某头部消费品客户A" in redacted_sample
    assert "标的Project Alpha" in redacted_sample
    assert "常规内容保持不变。" in redacted_sample

    raw_pptx = _make_nda_pptx_bytes()
    text, _tree, kind = extract_text_from_upload_bytes(
        "星辰消费品集团_战略汇报.pptx",
        raw_pptx,
        redaction_rules=rules,
    )
    assert kind == "pptx"
    assert "演讲者备注" in text
    assert "某头部消费品客户A" in text
    assert "XX亿元" in text
    assert "标的Project Alpha" in text
    assert "星辰消费品集团" not in text
    assert "18.5亿元" not in text
    assert "新锐医疗" not in text
    assert "4.2%" not in text

    dossier = scan_ephemeral_upload_bytes(
        "星辰消费品集团_战略汇报.pptx",
        raw_pptx,
        role_hint="管理咨询顾问",
        redaction_rules=rules,
    )
    assert dossier["raw_file_persisted"] is False
    serialized_dossier = json.dumps(dossier, ensure_ascii=False)
    for leaked in ("星辰消费品集团", "18.5亿元", "新锐医疗", "4.2%"):
        assert leaked not in serialized_dossier


@pytest.mark.asyncio
async def test_http_projects_and_knowledge_endpoints_apply_redaction_map(
    db_session, enrolled_default_owner, monkeypatch
) -> None:
    from app.api.v1 import projects as projects_api
    from app.main import app
    from app.models import KnowledgeDocument, KnowledgeParentChunk, MemoryItem, Project, SearchChunk, Workspace

    ws = Workspace(
        slug=f"w4c-nda-{uuid4().hex[:8]}",
        name="Consulting NDA Workspace",
        industry_key="management_consulting",
        target_role="管理咨询顾问",
        is_demo=False,
    )
    db_session.add(ws)
    await db_session.commit()

    captured_llm_excerpts: list[str] = []

    async def _fake_enrich_single(dossier, raw_excerpt, *, workspace_id=None, role_hint=None):
        captured_llm_excerpts.append(raw_excerpt)
        return {**dossier, "deep_synthesized": True}

    async def _fake_enrich_multi(raw_text, candidates, *, workspace_id=None, source_platform="", role_hint=None, source_url=None, split_multiple=True):
        captured_llm_excerpts.append(raw_text)
        return candidates

    monkeypatch.setattr(projects_api, "enrich_dossier_with_llm", _fake_enrich_single)
    monkeypatch.setattr(projects_api, "enrich_multi_projects_with_llm", _fake_enrich_multi)

    raw_pptx = _make_nda_pptx_bytes()
    redaction_map = json.dumps(
        [
            {"find": "星辰消费品集团", "replace": "某头部消费品客户A"},
            {"find": "18.5亿元", "replace": "XX亿元"},
            {"find": "新锐医疗", "replace": "标的Project Alpha"},
            {"find": "4.2%", "replace": "X%"},
        ],
        ensure_ascii=False,
    )

    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        # 1. Invalid redaction_map JSON rejected with 422
        bad_proj = await client.post(
            "/api/v1/projects/scan-ephemeral-upload",
            headers=headers,
            files={"file": ("deck.pptx", raw_pptx, "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
            data={"redaction_map": "{not-valid-json"},
        )
        assert bad_proj.status_code == 422

        # 2. Valid redaction_map on /projects/scan-ephemeral-upload
        ok_proj = await client.post(
            "/api/v1/projects/scan-ephemeral-upload",
            headers=headers,
            files={"file": ("星辰消费品集团.pptx", raw_pptx, "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
            data={"redaction_map": redaction_map, "split_multiple": "false", "allow_external_model": "true"},
        )
        assert ok_proj.status_code == 200, ok_proj.text
        proj_body = ok_proj.json()
        assert proj_body["raw_file_persisted"] is False
        assert proj_body["external_model_allowed"] is True
        assert captured_llm_excerpts, "Explicitly authorized processing must exercise redacted model input"
        assert "某头部消费品客户A" in json.dumps(proj_body, ensure_ascii=False)
        for secret in ("星辰消费品集团", "18.5亿元", "新锐医疗", "4.2%"):
            assert secret not in json.dumps(proj_body, ensure_ascii=False)
            assert all(secret not in ex for ex in captured_llm_excerpts)

        # 3. Invalid redaction_map JSON rejected on /knowledge/documents
        bad_kb = await client.post(
            "/api/v1/knowledge/documents?sync=true",
            headers=headers,
            files=[("files", ("deck.pptx", raw_pptx, "application/vnd.openxmlformats-officedocument.presentationml.presentation"))],
            data={"redaction_map": "[]invalid"},
        )
        assert bad_kb.status_code == 422

        # 4. Valid redaction_map on /knowledge/documents redacts parsed_markdown & chunks
        ok_kb = await client.post(
            "/api/v1/knowledge/documents?sync=true",
            headers=headers,
            files=[("files", ("星辰消费品集团_Case.pptx", raw_pptx, "application/vnd.openxmlformats-officedocument.presentationml.presentation"))],
            data={"redaction_map": redaction_map},
        )
        assert ok_kb.status_code == 201, ok_kb.text
        doc_id = ok_kb.json()["items"][0]["id"]

        doc_row = await db_session.get(KnowledgeDocument, doc_id)
        assert doc_row is not None
        assert doc_row.status == KnowledgeDocument.STATUS_READY
        assert "某头部消费品客户A" in (doc_row.parsed_markdown or "")
        for secret in ("星辰消费品集团", "18.5亿元", "新锐医疗", "4.2%"):
            assert secret not in (doc_row.parsed_markdown or "")
            assert secret not in (doc_row.title or "")

        chunks = (await db_session.scalars(select(SearchChunk).where(SearchChunk.document_id == doc_id))).all()
        assert len(chunks) >= 1
        for ch in chunks:
            for secret in ("星辰消费品集团", "18.5亿元", "新锐医疗", "4.2%"):
                assert secret not in (ch.chunk_text or "")

    await db_session.execute(delete(SearchChunk).where(SearchChunk.workspace_id == ws.id))
    await db_session.execute(delete(KnowledgeParentChunk).where(KnowledgeParentChunk.workspace_id == ws.id))
    await db_session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.workspace_id == ws.id))
    await db_session.execute(delete(MemoryItem).where(MemoryItem.workspace_id == ws.id))
    await db_session.execute(delete(Project).where(Project.workspace_id == ws.id))
    await db_session.execute(delete(Workspace).where(Workspace.id == ws.id))
    await db_session.commit()
